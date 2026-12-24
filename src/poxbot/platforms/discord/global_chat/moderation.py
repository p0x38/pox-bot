from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
from typing import TYPE_CHECKING

import tldextract
from discord import (
    AllowedMentions,
    Color,
    Embed,
    Forbidden,
    HTTPException,
    Message,
    NotFound,
)

from ....features.moderation import GlobalChatModerator
from ....features.moderation.global_chat_filter import (
    FilterAction as ContentFilterAction,
)
from ....features.moderation.global_chat_filter import (
    GlobalChatContentFilter,
    extract_message_text,
)
from ....features.moderation.manager import MAX_IMAGE_BYTES, MAX_TOTAL_IMAGE_BYTES
from ....features.moderation.models import (
    ModerationAction,
    ModerationEvidence,
    ModerationReason,
    ModerationResult,
    combine_results,
)
from ....features.moderation.normalization import normalize_text
from ....features.moderation.patterns import DISALLOWED_CONTENT_RE
from ....persistence.models.guild_settings_v2 import GuildConfigV2, ProfanityFilter
from ....persistence.models.pydantic.blacklisted_item import BlacklistItem

if TYPE_CHECKING:
    from ....application.bot import PoxBot


class GlobalChatModeration:
    def __init__(
        self,
        bot: PoxBot,
        logger,
        *,
        moderator: GlobalChatModerator | None = None,
        content_filter: GlobalChatContentFilter | None = None,
        attachment_read_timeout: float = 10.0,
    ):
        self.bot = bot
        self.logger = logger

        self.whitelisted_domains = {
            domain.strip().casefold().rstrip('.')
            for domain in bot.constants.whitelisted_domains
            if domain.strip()
        }
        self.blacklisted_domains = bot.constants.blacklisted_domains

        if moderator is None:
            self.moderator = GlobalChatModerator(
                url_extractor=bot.resources.url_extractor,
                blacklisted_domains=self.blacklisted_domains,
            )
        else:
            self.moderator = moderator
        self.content_filter = (
            content_filter
            if content_filter is not None
            else GlobalChatContentFilter(blocked_patterns=(DISALLOWED_CONTENT_RE,))
        )
        if attachment_read_timeout <= 0:
            raise ValueError('Attachment read timeout must be positive')
        self.attachment_read_timeout = attachment_read_timeout

    def load_catalog(self, threat_data: dict) -> None:
        self.moderator.load_catalog(threat_data)

    async def censor_urls(self, text: str) -> str:
        text = unicodedata.normalize('NFKC', text)
        text = re.sub(r'[\u200b-\u200f\uFEFF\u202a-\u202e]', '', text)

        found = (
            self.bot.resources.url_extractor.find_urls(
                text,
                only_unique=True,
                check_dns=False,
                get_indices=True,
                with_schema_only=False,
            )
            or []
        )

        for item in reversed(found):
            if isinstance(item, tuple) and len(item) == 2:
                url, (start, end) = item

                ext = tldextract.extract(url)

                hostname = (
                    '.'.join(
                        part for part in (ext.subdomain, ext.domain, ext.suffix) if part
                    )
                    .casefold()
                    .rstrip('.')
                )

                domain = f'{ext.domain}.{ext.suffix}'.casefold().rstrip('.')

                if any(
                    hostname == allowed_domain
                    or hostname.endswith(f'.{allowed_domain}')
                    for allowed_domain in self.whitelisted_domains
                ):
                    continue

                dummy_item = BlacklistItem({'value': domain})

                if dummy_item in self.blacklisted_domains:
                    actual_item = next(
                        (x for x in self.blacklisted_domains if x == dummy_item), None
                    )
                    if actual_item:
                        reason_names = ', '.join(
                            [
                                (r[0] if isinstance(r, tuple) else r).value
                                for r in actual_item.reasons
                            ]
                        )
                        censor_replacement = f'[URL Blocked: {reason_names}]'
                        self.logger.warning('Blocked %s; %s', domain, reason_names)
                    else:
                        censor_replacement = '[URL]'

                    text = text[:start] + censor_replacement + text[end:]
                    continue

                text = text[:start] + '[URL]' + text[end:]

        return text

    async def get_moderation_warning(self, flagged_data: dict, locale: str):
        flagged = [cat for cat, val in flagged_data.items() if val]
        descriptions = []

        for cat in flagged:
            key = f'texts.moderation.categories.{cat}'
            descriptions.append(self.bot.internal_translator.T(key, locale))

        if not descriptions:
            return self.bot.internal_translator.T(
                'text.moderation.moderation.format',
                locale,
                count=0,
            )

        combined = self.bot.internal_translator.T(
            'text.moderation.moderation.format',
            locale,
            count=len(descriptions),
            content=descriptions[0],
            first=descriptions[0],
            last=descriptions[-1],
            list=', '.join(descriptions[:-1]),
        )

        return self.bot.internal_translator.T(
            'text.moderation.flagged_message',
            locale,
            {'categories': combined},
        )

    def _moderate_content(self, text: str) -> ModerationResult:
        result = self.content_filter.inspect(text)
        if not result.findings:
            return ModerationResult.allow()

        reason_map = {
            'blocked_term': (
                ModerationReason.DISALLOWED_CONTENT,
                'Disallowed language was detected in the message',
            ),
            'ip_address': (
                ModerationReason.PERSONAL_INFORMATION,
                'Potential personal information was detected in the message',
            ),
            'email_address': (
                ModerationReason.PERSONAL_INFORMATION,
                'Potential personal information was detected in the message',
            ),
            'possible_phone_number': (
                ModerationReason.PERSONAL_INFORMATION,
                'Potential personal information was detected in the message',
            ),
            'possible_coordinates': (
                ModerationReason.PERSONAL_INFORMATION,
                'Potential personal information was detected in the message',
            ),
            'blocked_domain': (
                ModerationReason.BLOCKED_DOMAIN,
                'A blocked domain was detected in the message',
            ),
        }
        evidence: list[ModerationEvidence] = []
        for finding in result.findings:
            reason_code, description = reason_map.get(
                finding.code,
                (
                    ModerationReason.INDICATOR_MATCH,
                    'A content moderation indicator matched',
                ),
            )
            evidence.append(
                ModerationEvidence(
                    reason_code=reason_code,
                    description=description,
                    match_type='content_filter',
                    action=(
                        ModerationAction.BLOCK
                        if finding.action is ContentFilterAction.BLOCK
                        else ModerationAction.REVIEW
                    ),
                ),
            )

        action = (
            ModerationAction.BLOCK
            if result.action is ContentFilterAction.BLOCK
            else ModerationAction.REVIEW
        )
        return ModerationResult(action=action, evidence=tuple(evidence))

    async def moderate_message(
        self,
        message: Message,
        *,
        config: GuildConfigV2 | None = None,
        whitelist_bypass: bool = False,
    ) -> ModerationResult:
        message_text = extract_message_text(message)
        text_result = combine_results(
            self.moderator.moderate_text(
                message_text,
                include_policy_rules=not whitelist_bypass,
            ),
            self._moderate_content(message_text),
        )
        if config and config.filtering.enabled:
            sub_feats = config.filtering.filters

            profanity = sub_feats.get('profanity')

            if (
                profanity
                and profanity.enabled
                and isinstance(profanity, ProfanityFilter)
                and profanity.use_in_globalchat
                and not whitelist_bypass
                and message.guild
                and self.bot.resources.profanity_filter.is_profane(
                    normalize_text(message.content),
                )
            ):
                text_result = combine_results(
                    text_result,
                    ModerationResult.block(
                        ModerationReason.PROFANITY,
                        'Message contains profanity',
                    ),
                )

        if text_result.action == ModerationAction.BLOCK:
            return text_result

        image_data: list[bytes] = []
        total_size = 0
        try:
            async with asyncio.timeout(self.attachment_read_timeout):
                for attachment in message.attachments:
                    if (
                        not attachment.content_type
                        or not attachment.content_type.startswith(('image/',))
                    ):
                        continue

                    if (
                        attachment.size > MAX_IMAGE_BYTES
                        or total_size + attachment.size > MAX_TOTAL_IMAGE_BYTES
                    ):
                        return combine_results(
                            text_result,
                            ModerationResult.review(
                                ModerationReason.ATTACHMENT_SIZE_LIMIT,
                                'Image attachments exceed moderation size limits',
                            ),
                        )

                    data = await attachment.read()

                    if (
                        len(data) > MAX_IMAGE_BYTES
                        or total_size + len(data) > MAX_TOTAL_IMAGE_BYTES
                    ):
                        return combine_results(
                            text_result,
                            ModerationResult.review(
                                ModerationReason.ATTACHMENT_SIZE_LIMIT,
                                'Image attachments exceed moderation size limits',
                            ),
                        )
                    total_size += len(data)
                    image_data.append(data)
        except (HTTPException, TimeoutError):
            return combine_results(
                text_result,
                ModerationResult.review(
                    ModerationReason.ATTACHMENT_READ_FAILED,
                    'Image attachment could not be inspected',
                ),
            )

        uninspected_media = any(
            attachment.content_type
            and attachment.content_type.casefold().startswith(('audio/', 'video/'))
            for attachment in message.attachments
        )
        media_result = (
            ModerationResult.review(
                ModerationReason.ATTACHMENT_NOT_INSPECTED,
                'Audio and video attachments require manual review',
            )
            if uninspected_media
            else ModerationResult.allow()
        )

        if not image_data:
            return combine_results(text_result, media_result)

        image_result = await asyncio.to_thread(
            self.moderator.moderate_images,
            image_data,
        )
        return combine_results(text_result, image_result, media_result)

    def get_moderation_reason_labels(
        self,
        reason_codes: tuple[str, ...] | list[str],
        locale: str,
    ) -> list[str]:
        reason_labels = []
        for reason_code in reason_codes:
            try:
                reason = ModerationReason(reason_code)
            except ValueError:
                reason = ModerationReason.INDICATOR_MATCH

            reason_labels.append(
                self.bot.internal_translator.T(
                    f'text.moderation.global_chat.reasons.{reason.value}',
                    locale,
                ),
            )

        return reason_labels

    def get_moderation_notice(self, result: ModerationResult, locale: str) -> Embed:
        reason_labels = self.get_moderation_reason_labels(
            result.reason_codes,
            locale,
        )
        if not reason_labels:
            reason_labels = self.get_moderation_reason_labels(
                [],
                locale,
            )

        action_key = 'review' if result.action == ModerationAction.REVIEW else 'blocked'
        separator = '、' if locale.lower().startswith('ja') else '; '
        return Embed(
            title=self.bot.internal_translator.T(
                f'text.moderation.global_chat.{action_key}.title',
                locale,
            ),
            description=self.bot.internal_translator.T(
                f'text.moderation.global_chat.{action_key}.description',
                locale,
                reasons=separator.join(reason_labels),
            ),
            color=(
                Color.orange()
                if result.action == ModerationAction.REVIEW
                else Color.red()
            ),
        )

    async def _send_moderation_notice(
        self,
        message: Message,
        result: ModerationResult,
    ) -> None:
        if not message.guild:
            return

        notice = self.get_moderation_notice(
            result,
            str(message.guild.preferred_locale),
        )
        try:
            await message.reply(
                embed=notice,
                delete_after=10.0,
                mention_author=False,
                allowed_mentions=AllowedMentions.none(),
            )
        except (Forbidden, NotFound) as error:
            self.logger.warning(
                'Could not send moderation notice for message %s in guild %s: %s',
                message.id,
                message.guild.id,
                error,
            )
        except HTTPException:
            self.logger.exception(
                'Failed to send moderation notice for message %s in guild %s',
                message.id,
                message.guild.id,
            )

    @staticmethod
    def _message_fingerprint(message: Message) -> str:
        snapshot = [
            message.content,
            [
                (attachment.id, attachment.filename, attachment.size)
                for attachment in message.attachments
            ],
        ]
        return hashlib.sha256(
            json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')).encode(),
        ).hexdigest()
