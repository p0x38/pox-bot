import re
import unicodedata
from collections import deque
from collections.abc import Callable
from time import perf_counter

from poxbot.features.moderation.normalization import normalize_text
from poxbot.features.moderation.patterns import (
    SERVER_NAME_ABUSE_RE as _SERVER_NAME_ABUSE_RE,
)

CUSTOM_EMOJI_RE = re.compile(r'<a?:[a-zA-Z0-9_]{2,32}:\d{15,22}>')
_EMOJI_BASE = r'[\U0001F300-\U0001F3FA\U0001F400-\U0001FAFF\u2600-\u27BF]'
UNICODE_EMOJI_RE = re.compile(
    r'(?:'
    r'[0-9#*]\uFE0F?\u20E3'
    r'|[\U0001F1E6-\U0001F1FF]{2}'
    rf'|{_EMOJI_BASE}(?:\uFE0F)?(?:[\U0001F3FB-\U0001F3FF])?'
    rf'(?:\u200D{_EMOJI_BASE}(?:\uFE0F)?(?:[\U0001F3FB-\U0001F3FF])?)*'
    r')',
)

MIN_EMOJIS_FOR_SPAM = 2
MIN_EMOJI_CONTENT_PERCENT = 66
REPEATED_EMOJI_WINDOW_SECONDS = 2
REPEATED_EMOJI_MESSAGE_LIMIT = 5
EMOJI_SPAM_HISTORY_CLEANUP_SECONDS = 60
CENSORED_SERVER_NAME = '[Censored Server]'
CENSORED_USER_NAME = '[Censored User]'
GLOBAL_CHAT_DISPATCH_CONCURRENCY = 5

EmojiMatch = tuple[int, int, str]


def _find_emojis(text: str) -> list[EmojiMatch]:
    matches = [
        (match.start(), match.end(), match.group())
        for pattern in (CUSTOM_EMOJI_RE, UNICODE_EMOJI_RE)
        for match in pattern.finditer(text)
    ]
    return sorted(matches)


def _is_emoji_spam(text: str, matches: list[EmojiMatch]) -> bool:
    emoji_count = len(matches)
    if emoji_count < MIN_EMOJIS_FOR_SPAM:
        return False

    content_length = emoji_count
    position = 0
    for start, end, _ in matches:
        content_length += sum(
            not character.isspace() for character in text[position:start]
        )
        position = end

    content_length += sum(not character.isspace() for character in text[position:])
    return emoji_count * 100 >= content_length * MIN_EMOJI_CONTENT_PERCENT


def _sanitize_display_name(
    name: str,
    is_profane: Callable[[str], bool],
    *,
    max_length: int,
    censored_name: str,
    empty_name: str,
) -> str:
    cleaned = unicodedata.normalize('NFKC', name)
    cleaned = re.sub(r'[\u200b-\u200f\uFEFF\u202a-\u202e]', '', cleaned)
    cleaned = CUSTOM_EMOJI_RE.sub('', cleaned)
    cleaned = UNICODE_EMOJI_RE.sub('', cleaned)
    cleaned = ' '.join(cleaned.split()).strip()
    if not cleaned:
        return empty_name

    normalized_name = normalize_text(cleaned)
    if _SERVER_NAME_ABUSE_RE.search(normalized_name) or is_profane(normalized_name):
        return censored_name

    if len(cleaned) > max_length:
        return cleaned[: max_length - 1].rstrip() + '…'
    return cleaned


def _censor_server_name(
    name: str,
    is_profane: Callable[[str], bool],
    *,
    max_length: int = 32,
) -> str:
    return _sanitize_display_name(
        name,
        is_profane,
        max_length=max_length,
        censored_name=CENSORED_SERVER_NAME,
        empty_name='Unknown Server',
    )


def _censor_display_name(
    name: str,
    is_profane: Callable[[str], bool],
    *,
    max_length: int = 32,
) -> str:
    return _sanitize_display_name(
        name,
        is_profane,
        max_length=max_length,
        censored_name=CENSORED_USER_NAME,
        empty_name='Unknown User',
    )


def escape_broadcast_mentions(content: str) -> str:
    return re.sub(
        r'@(everyone|here)\b',
        lambda match: f'@\u200b{match.group(1)}',
        content,
        flags=re.IGNORECASE,
    )


class EmojiSpamTracker:
    def __init__(self):
        self._messages: dict[
            tuple[int, int],
            deque[tuple[float, frozenset[str]]],
        ] = {}
        self._next_cleanup_at = 0.0

    def is_spamming(
        self,
        key: tuple[int, int],
        emojis: list[str],
        *,
        now: float | None = None,
    ) -> bool:
        if not emojis:
            return False

        current_time = perf_counter() if now is None else now
        if current_time >= self._next_cleanup_at:
            for tracked_key, tracked_messages in tuple(self._messages.items()):
                while (
                    tracked_messages
                    and current_time - tracked_messages[0][0]
                    > REPEATED_EMOJI_WINDOW_SECONDS
                ):
                    tracked_messages.popleft()
                if not tracked_messages:
                    del self._messages[tracked_key]
            self._next_cleanup_at = current_time + EMOJI_SPAM_HISTORY_CLEANUP_SECONDS

        messages = self._messages.setdefault(key, deque())
        while (
            messages and current_time - messages[0][0] > REPEATED_EMOJI_WINDOW_SECONDS
        ):
            messages.popleft()

        messages.append((current_time, frozenset(emojis)))
        return any(
            sum(emoji in message_emojis for _, message_emojis in messages)
            >= REPEATED_EMOJI_MESSAGE_LIMIT
            for emoji in set(emojis)
        )
