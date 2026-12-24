import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

import pytest
from discord import Message
from urlextract import URLExtract

from poxbot.features.moderation import (
    GlobalChatModerator,
    ModerationAction,
    ModerationReason,
    ModerationResult,
)
from poxbot.features.moderation.global_chat_filter import GlobalChatContentFilter
from poxbot.platforms.discord.global_chat.moderation import GlobalChatModeration

if TYPE_CHECKING:
    from poxbot.application.bot import PoxBot


class _Attachment:
    def __init__(
        self,
        *,
        content_type: str,
        data: bytes = b'',
        delay: float = 0,
    ) -> None:
        self.content_type = content_type
        self.filename = 'fixture.bin'
        self.description = None
        self.size = len(data)
        self.data = data
        self.delay = delay

    async def read(self) -> bytes:
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.data


def _moderation(
    *,
    moderator: GlobalChatModerator | None = None,
    content_filter: GlobalChatContentFilter | None = None,
    attachment_read_timeout: float = 10.0,
) -> GlobalChatModeration:
    bot = cast(
        'PoxBot',
        SimpleNamespace(
            constants=SimpleNamespace(
                whitelisted_domains=set(),
                blacklisted_domains=set(),
            ),
            resources=SimpleNamespace(
                url_extractor=URLExtract(),
                profanity_filter=SimpleNamespace(is_profane=lambda _: False),
            ),
        ),
    )
    return GlobalChatModeration(
        bot,
        Mock(),
        moderator=moderator,
        content_filter=content_filter,
        attachment_read_timeout=attachment_read_timeout,
    )


def _message(content: str = '', *, attachments: tuple[object, ...] = ()) -> Message:
    return cast(
        Message,
        SimpleNamespace(
            content=content,
            embeds=(),
            attachments=attachments,
            stickers=(),
            poll=None,
            guild=None,
        ),
    )


def _run_moderation(
    content: str = '',
    *,
    attachments: tuple[object, ...] = (),
    whitelist_bypass: bool = False,
    moderation: GlobalChatModeration | None = None,
) -> ModerationResult:
    instance = moderation or _moderation()
    return asyncio.run(
        instance.moderate_message(
            _message(content, attachments=attachments),
            whitelist_bypass=whitelist_bypass,
        ),
    )


def test_clean_message_can_be_moderated_without_a_live_bot_or_discord_client():
    result = _run_moderation('Hello global chat!')

    assert result.action is ModerationAction.ALLOW


def test_mass_mentions_are_blocked_by_the_discord_moderation_adapter():
    result = _run_moderation('@everyone please read this')

    assert result.action is ModerationAction.BLOCK
    assert result.reason_codes == (ModerationReason.MASS_MENTION.value,)


def test_whitelist_bypass_does_not_disable_personal_information_checks():
    result = _run_moderation(
        'Contact me at example@example.com',
        whitelist_bypass=True,
    )

    assert result.action is ModerationAction.BLOCK
    assert result.reason_codes == (ModerationReason.PERSONAL_INFORMATION.value,)


def test_audio_attachments_are_held_for_manual_review():
    result = _run_moderation(
        attachments=(_Attachment(content_type='audio/mpeg', data=b'audio'),),
    )

    assert result.action is ModerationAction.REVIEW
    assert result.reason_codes == (ModerationReason.ATTACHMENT_NOT_INSPECTED.value,)


def test_undecodable_image_attachments_are_held_for_manual_review():
    result = _run_moderation(
        attachments=(_Attachment(content_type='image/png', data=b'not an image'),),
    )

    assert result.action is ModerationAction.REVIEW
    assert result.reason_codes == (ModerationReason.IMAGE_DECODE_FAILED.value,)


def test_slow_attachment_reads_use_the_injected_timeout():
    moderation = _moderation(attachment_read_timeout=0.001)
    result = _run_moderation(
        attachments=(
            _Attachment(content_type='image/png', data=b'', delay=0.05),
        ),
        moderation=moderation,
    )

    assert result.action is ModerationAction.REVIEW
    assert result.reason_codes == (ModerationReason.ATTACHMENT_READ_FAILED.value,)


def test_custom_content_filter_can_be_injected_for_isolated_tests():
    moderation = _moderation(
        content_filter=GlobalChatContentFilter(blocked_terms=('ci-marker',)),
    )
    result = _run_moderation(
        'This contains ci-marker.',
        moderation=moderation,
    )

    assert result.action is ModerationAction.BLOCK
    assert result.reason_codes == (ModerationReason.DISALLOWED_CONTENT.value,)


def test_attachment_timeout_must_be_positive():
    with pytest.raises(ValueError, match='must be positive'):
        _moderation(attachment_read_timeout=0)
