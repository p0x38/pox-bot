import asyncio
from time import perf_counter
from typing import TYPE_CHECKING

from discord import (
    AllowedMentions,
    Color,
    Embed,
    Forbidden,
    Guild,
    HTTPException,
    Message,
    NotFound,
    TextChannel,
    Webhook,
)

from ....features.moderation.models import ModerationAction
from ....persistence.models.guild_settings_v2 import (
    GlobalChatDeliveryType,
    GuildConfigV2,
)
from .utils import (
    GLOBAL_CHAT_DISPATCH_CONCURRENCY,
    _censor_display_name,
    _censor_server_name,
    escape_broadcast_mentions,
)

if TYPE_CHECKING:
    from .service import GlobalChatService


class GlobalChatDelivery:
    def __init__(self, service: GlobalChatService):
        self.service = service
        self.bot = service.bot
        self.logger = service.logger
        self.webhook_cache: dict[int, Webhook] = {}

    async def send_audit_log(
        self,
        guild_id: int,
        *,
        title: str,
        description: str,
        color: Color | None = None,
        fields: dict[str, str] | None = None,
        channel_id: int | None = None,
    ) -> None:
        database = self.bot.database.guild
        try:
            if channel_id is None:
                if database is None:
                    return

                config = await database.get_config(guild_id)
                if not config.logs.enabled:
                    return

                channel_id = config.logs.channel_id

            if channel_id is None:
                return

            channel = self.bot.get_channel(channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(channel_id)

            if not isinstance(channel, TextChannel):
                self.logger.warning(
                    'Global-chat audit channel %s is not a text channel',
                    channel_id,
                )
                return

            embed = Embed(
                title=title,
                description=description,
                color=color or Color.blurple(),
            )
            for name, value in (fields or {}).items():
                embed.add_field(name=name, value=value, inline=False)

            await channel.send(
                embed=embed,
                allowed_mentions=AllowedMentions.none(),
            )
        except (Forbidden, NotFound) as error:
            self.logger.warning(
                'Could not send global-chat audit log for guild %s: %s',
                guild_id,
                error,
            )
        except HTTPException:
            self.logger.exception(
                'Failed to send global-chat audit log for guild %s',
                guild_id,
            )
        except Exception:
            self.logger.exception(
                'Unexpected error while sending global-chat audit log for guild %s',
                guild_id,
            )

    async def get_or_create_webhook(self, channel: TextChannel) -> Webhook | None:
        if channel.id in self.webhook_cache:
            return self.webhook_cache[channel.id]

        try:
            webhooks = await channel.webhooks()
            for wh in webhooks:
                if wh.user == self.bot.user:
                    self.webhook_cache[channel.id] = wh
                    return wh

            new_wh = await channel.create_webhook(
                name='p0x38bot_globalchat_webhook',
                reason='Create a webhook for sending global chat messages',
            )
            self.webhook_cache[channel.id] = new_wh
        except (Forbidden, HTTPException):
            return None
        else:
            return new_wh

    async def _dispatch_to_guild(
        self,
        guild: Guild,
        original: Message,
        *,
        embed: Embed,
        content_text: str,
        safe_display_name: str,
        server_name: str,
        reply_replicas: dict[int, tuple[int, int]],
    ) -> None:
        database = self.bot.database.guild
        config = await database.get_config(guild.id) if database else None

        if config is None:
            return

        global_feat = config.global_chat
        if not global_feat.enabled or not global_feat.channel_id:
            return

        channel = guild.get_channel(global_feat.channel_id)
        if not isinstance(channel, TextChannel):
            return

        files = []
        for attachment in original.attachments:
            if not attachment.content_type:
                continue

            if not attachment.content_type.startswith(
                ('image', 'video', 'audio'),
            ):
                continue

            try:
                files.append(
                    await attachment.to_file(
                        spoiler=attachment.is_spoiler(),
                    ),
                )
            except (HTTPException, Forbidden, NotFound):
                continue

        sent_message: Message | None = None

        try:
            permissions = channel.permissions_for(guild.me)
            reply_replica = reply_replicas.get(guild.id)
            reply_message_id = (
                reply_replica[1]
                if reply_replica is not None and reply_replica[0] == channel.id
                else None
            )

            if (
                reply_message_id is not None
                and permissions.send_messages
                and permissions.read_message_history
            ):
                bot_kwargs = {
                    'embed': embed,
                    'silent': global_feat.silent,
                    'allowed_mentions': AllowedMentions.none(),
                    'reference': channel.get_partial_message(reply_message_id),
                    'mention_author': False,
                }

                if files:
                    bot_kwargs['files'] = files

                sent_message = await channel.send(**bot_kwargs)
            elif global_feat.message_delivery_type == GlobalChatDeliveryType.webhook:
                if not (permissions.send_messages and permissions.manage_webhooks):
                    return

                webhook = await self.get_or_create_webhook(channel)
                if not webhook:
                    return

                webhook_kwargs = {
                    'username': f'{safe_display_name} ({server_name})'[:80],
                    'avatar_url': original.author.display_avatar.url,
                    'wait': True,
                    'content': content_text,
                    'silent': global_feat.silent,
                    'allowed_mentions': AllowedMentions.none(),
                }

                if files:
                    webhook_kwargs['files'] = files

                sent_message = await webhook.send(**webhook_kwargs)
            else:
                if not permissions.send_messages:
                    return

                bot_kwargs = {
                    'embed': embed,
                    'silent': global_feat.silent,
                    'allowed_mentions': AllowedMentions.none(),
                }

                if files:
                    bot_kwargs['files'] = files

                sent_message = await channel.send(**bot_kwargs)

            if sent_message is not None and database:
                await database.save_global_chat_message_reference(
                    origin_message_id=original.id,
                    replica_message_id=sent_message.id,
                    replica_guild_id=guild.id,
                    replica_channel_id=channel.id,
                )
        except NotFound:
            self.webhook_cache.pop(channel.id, None)
            await self.send_audit_log(
                guild.id,
                title='Global-chat relay failed',
                description='The destination channel or webhook was not found.',
                color=Color.red(),
                fields={
                    'Origin guild ID': str(original.guild.id)
                    if original.guild
                    else 'Unknown',
                    'Origin message ID': str(original.id),
                },
            )
        except Forbidden:
            await self.send_audit_log(
                guild.id,
                title='Global-chat relay failed',
                description='The bot lacks permission to relay this message.',
                color=Color.red(),
                fields={
                    'Origin message ID': str(original.id),
                },
            )
            self.service.record_counter(
                name='poxbot_global_chat_broadcast_errors_total',
                description=(
                    'Total number of API errors encountered while relaying messages'
                ),
                labels={'error_type': 'forbidden'},
            )
        except HTTPException as error:
            await self.send_audit_log(
                guild.id,
                title='Global-chat relay failed',
                description=f'Discord returned HTTP status {error.status}.',
                color=Color.red(),
                fields={
                    'Origin guild ID': str(original.guild.id)
                    if original.guild
                    else 'Unknown',
                    'Origin message ID': str(original.id),
                },
            )
            self.service.record_counter(
                name='poxbot_global_chat_broadcast_errors_total',
                description=(
                    'Total number of API errors encounteredwhile relaying messages'
                ),
                labels={'error_type': f'http_{error.status}'},
            )

    async def broadcast_global_message(
        self,
        original: Message,
        *,
        config: GuildConfigV2 | None = None,
        approved: bool = False,
    ):
        if not original.guild:
            return
        original_guild = original.guild
        server_name = _censor_server_name(
            original_guild.name,
            self.bot.resources.profanity_filter.is_profane,
        )

        if not approved:
            is_whitelisted = (
                config is not None
                and original.author.id in config.global_chat.whitelisted_user_ids
            )

            if not approved and not is_whitelisted:
                moderation_result = await self.service.moderation.moderate_message(
                    original,
                    config=config,
                )

                if moderation_result.action != ModerationAction.ALLOW:
                    self.service.record_counter(
                        name='poxbot_global_chat_messages_total',
                        description=(
                            'Total count of messages sent to the global chat system'
                        ),
                        labels={
                            'status': 'filtered',
                        },
                    )
                    self.logger.warning(
                        'Held global chat message %s in guild %s for moderation: %s',
                        original.id,
                        original_guild.id,
                        ', '.join(moderation_result.reason_codes),
                    )
                    if (
                        moderation_result.action == ModerationAction.REVIEW
                        and self.bot.database.guild
                    ):
                        database = self.bot.database.guild
                        await database.create_global_chat_moderation_case(
                            message_id=original.id,
                            guild_id=original_guild.id,
                            channel_id=original.channel.id,
                            author_id=original.author.id,
                            reason_codes=list(moderation_result.reason_codes),
                            message_fingerprint=(
                                self.service.moderation._message_fingerprint(original)
                            ),
                        )
                    await self.service.moderation._send_moderation_notice(
                        original, moderation_result
                    )
                    await self.send_audit_log(
                        original_guild.id,
                        title='Global chat moderation',
                        description=(
                            'A message was held for review.'
                            if moderation_result.action == ModerationAction.REVIEW
                            else 'A message was blocked by moderation.'
                        ),
                        color=(
                            Color.orange()
                            if moderation_result.action == ModerationAction.REVIEW
                            else Color.red()
                        ),
                        fields={
                            'Author ID': str(original.author.id),
                            'Message': original.jump_url,
                            'Action': moderation_result.action.name,
                            'Reasons': (
                                ', '.join(moderation_result.reason_codes) or 'Unknown'
                            ),
                        },
                    )
                    return

        profile = (
            await self.bot.database.user.get_full_profile(original.author.id)
            if self.bot.database.user
            else None
        )
        display_name = (
            getattr(profile, 'nickname', original.author.display_name)
            if profile
            else original.author.display_name
        )
        safe_display_name = _censor_display_name(
            display_name,
            self.bot.resources.profanity_filter.is_profane,
        )

        description_text = escape_broadcast_mentions(original.content)

        content_text = await self.service.moderation.censor_urls(description_text)

        if not description_text:
            if original.attachments:
                description_text = (
                    f'User sent {len(original.attachments)} attachment(s).'
                )
            else:
                return

        embed = Embed(
            description=content_text,
            color=Color.green(),
            timestamp=original.created_at,
        )
        embed.set_author(
            name=safe_display_name,
            icon_url=original.author.display_avatar.url,
        )
        embed.set_footer(text=f'Sent from {server_name}')

        if not embed.description:
            if original.attachments:
                embed.description = self.bot.internal_translator.T(
                    'command.global_chat.texts.including_attachments_no_text',
                    original.guild.preferred_locale,
                    count=len(original.attachments),
                )
            else:
                return
        else:
            if original.attachments:
                embed.description += f'\n\n ({
                    self.bot.internal_translator.T(
                        "command.global_chat.texts.including_attachments",
                        original.guild.preferred_locale,
                        count=len(original.attachments),
                    )
                })'

        database = self.bot.database.guild
        reply_replicas: dict[int, tuple[int, int]] = {}
        reference = original.reference

        if database:
            if reference and reference.message_id:
                parent_origin_message_id = (
                    await database.get_global_chat_origin_message_id(
                        reference.message_id,
                    )
                )
                if parent_origin_message_id is not None:
                    reply_replicas = await database.get_global_chat_replicas(
                        parent_origin_message_id,
                    )

            await database.save_global_chat_message_reference(
                origin_message_id=original.id,
                replica_message_id=original.id,
                replica_guild_id=original_guild.id,
                replica_channel_id=original.channel.id,
            )

        start_time = perf_counter()
        self.service.record_counter(
            name='poxbot_global_chat_messages_total',
            description='Total count of messages sent to the global chat system',
            labels={'status': 'broadcasted'},
        )

        async def _dispatch_broadcast():
            guilds = [
                guild for guild in self.bot.guilds if guild.id != original_guild.id
            ]
            guild_iterator = iter(guilds)
            semaphore = asyncio.Semaphore(GLOBAL_CHAT_DISPATCH_CONCURRENCY)

            async def worker() -> None:
                while (guild := next(guild_iterator, None)) is not None:
                    async with semaphore:
                        try:
                            if self.bot.metrics:
                                async with self.bot.metrics.span_async(
                                    'global_chat.delivery',
                                    **{
                                        'poxbot.global_chat.destination_guild_id': str(
                                            guild.id
                                        ),
                                    },
                                ):
                                    await self._dispatch_to_guild(
                                        guild,
                                        original,
                                        embed=embed,
                                        content_text=content_text,
                                        safe_display_name=safe_display_name,
                                        server_name=server_name,
                                        reply_replicas=reply_replicas,
                                    )
                            else:
                                await self._dispatch_to_guild(
                                    guild,
                                    original,
                                    embed=embed,
                                    content_text=content_text,
                                    safe_display_name=safe_display_name,
                                    server_name=server_name,
                                    reply_replicas=reply_replicas,
                                )
                        except Exception:
                            self.logger.exception(
                                'Failed to broadcast message %s to guild %s',
                                original.id,
                                guild.id,
                            )

            worker_count = min(
                GLOBAL_CHAT_DISPATCH_CONCURRENCY,
                len(guilds),
            )
            await asyncio.gather(
                *(worker() for _ in range(worker_count)),
            )

        destination_count = max(0, len(self.bot.guilds) - 1)

        if self.bot.metrics:
            async with self.bot.metrics.span_async(
                'global_chat.broadcast',
                **{
                    'poxbot.global_chat.origin_guild_id': str(original.guild.id),
                    'poxbot.global_chat.destination_count': destination_count,
                    'poxbot.global_chat.attachment_count': len(original.attachments),
                    'poxbot.global_chat.is_reply': reference is not None,
                },
            ):
                await _dispatch_broadcast()
        else:
            await _dispatch_broadcast()

        broadcast_duration = perf_counter() - start_time
        if self.bot.metrics:
            self.bot.metrics.record_histogram(
                name='poxbot_global_chat_broadcast_duration_seconds',
                description=(
                    'The time taken to relay a single global chat message'
                    'to all connected guilds in seconds'
                ),
                value=broadcast_duration,
            )
