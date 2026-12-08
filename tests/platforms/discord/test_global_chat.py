import pytest

from poxbot.platforms.discord.extensions import global_chat
from poxbot.platforms.discord.extensions.global_chat import (
    CENSORED_SERVER_NAME,
    CENSORED_USER_NAME,
    EmojiSpamTracker,
)


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('😀😀', True),
        ('😀😀x', True),
        ('😀😀xx', False),
        ('🥶 \n 🦠', True),
        ('hello 😀', False),
        ('😀', False),
        ('<:wave:12345678901234567><:wave:12345678901234567>', True),
        ('👩🏽\u200d🚒', False),
        ('🇯🇵', False),
    ],
)
def test_emoji_spam_uses_emoji_content_ratio(text: str, expected: bool):
    matches = global_chat._find_emojis(text)

    assert global_chat._is_emoji_spam(text, matches) is expected


def test_repeated_emoji_messages_are_spam_within_two_seconds():
    tracker = EmojiSpamTracker()
    key = (1, 2)

    for timestamp in (0, 0.4, 0.8, 1.2):
        assert tracker.is_spamming(key, ['😀'], now=timestamp) is False

    assert tracker.is_spamming(key, ['😀'], now=1.6) is True


def test_repeated_emoji_rule_requires_same_emoji_and_respects_window():
    tracker = EmojiSpamTracker()
    key = (1, 2)

    for timestamp, emoji in enumerate(('😀', '😃', '😄', '😁', '😆')):
        assert tracker.is_spamming(key, [emoji], now=timestamp / 4) is False

    assert tracker.is_spamming(key, ['😀'], now=2.1) is False
    assert tracker.is_spamming((1, 3), ['😀'], now=2.2) is False


@pytest.mark.parametrize(
    'name',
    [
        'NEGA',
        'n.e.g.a',
        'n i g a',
        'negazins',
        'white monkey',
        'white-monkey',
        'black monkey',
        'N******',
        '\U0001d579\U0001d570\U0001d572\U0001d56c',
    ],
)
def test_server_name_censors_abusive_terms_and_variants(name: str):
    assert (
        global_chat._censor_server_name(name, lambda _: False) == CENSORED_SERVER_NAME
    )


def test_server_name_uses_existing_profanity_check_and_avoids_partial_matches():
    checked_names = []

    def is_profane(name: str) -> bool:
        checked_names.append(name)
        return name == 'damn server'

    assert (
        global_chat._censor_server_name('Damn Server', is_profane)
        == CENSORED_SERVER_NAME
    )
    assert (
        global_chat._censor_server_name('Negative Space', is_profane)
        == 'Negative Space'
    )
    assert checked_names == ['damn server', 'negative space']


def test_display_names_strip_emojis_normalize_spacing_and_obey_length_limits():
    assert (
        global_chat._censor_server_name(
            '  My <:cool:12345678901234567> 🥶 Guild  ',
            lambda _: False,
        )
        == 'My Guild'
    )
    assert global_chat._censor_server_name('🥶', lambda _: False) == 'Unknown Server'
    assert global_chat._censor_server_name('A' * 40, lambda _: False) == (
        'A' * 31 + '…'
    )
    assert (
        global_chat._censor_display_name('N******', lambda _: False)
        == CENSORED_USER_NAME
    )
