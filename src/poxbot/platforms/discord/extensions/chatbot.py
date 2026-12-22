from __future__ import annotations

import asyncio
import contextlib
import re
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from discord import (
    AllowedMentions,
    Interaction,
    Message,
    app_commands,
)
from discord.abc import Messageable
from discord.ext import commands

from ....application import PoxBot
from ....persistence.models.guild_settings_v2 import GuildConfigV2
from ....services.ai import LLMManager
from ....shared.utils.embed import EmbedFactory
from ....shared.utils.keyed_lock import KeyedLockPool


class ChatbotCog(commands.Cog):
    chatbot_group = app_commands.Group(
        name='chatbot',
        description=app_commands.locale_str('command.chatbot.description'),
    )

    def __init__(self, bot: PoxBot):
        self.bot = bot

        # ------------------------------------------------------------------
        # AI
        # ------------------------------------------------------------------

        token_cfg = bot.settings.token_config
        api_key_str = None

        if token_cfg and hasattr(token_cfg, 'openrouter_api_key'):
            api_key_str = token_cfg.openrouter_api_key.get_secret_value()

        self.llm_manager = LLMManager(
            bot,
            bot.settings.token_config,
            api_key=api_key_str,
        )

        self.history: OrderedDict[int, deque[dict[str, Any]]] = OrderedDict()
        self.history_limit = 25
        self.history_channel_limit = 256
        self.history_ttl_seconds = 86_400.0
        self._history_last_access: dict[int, float] = {}

        # ------------------------------------------------------------------
        # Runtime state
        # ------------------------------------------------------------------

        self.cooldowns: OrderedDict[int, float] = OrderedDict()
        self.cooldown_seconds = 8.0
        self.cooldown_max_users = 10_000
        self.cooldown_sweep_interval = 60.0
        self._next_cooldown_sweep = 0.0
        self.locks: KeyedLockPool[int] = KeyedLockPool()

        self.trigger_patterns = [
            re.compile(r"\b(pox|p0x38)('s)?(\s+bot|bot)?\b"),
        ]

        self.database = bot.database.guild

    # ======================================================================
    # AI message formatting / history
    # ======================================================================

    async def format_discord_message(
        self,
        message: Message,
    ) -> dict[str, Any]:
        message_content = message.content.strip() if message.content else ''

        if message_content and self.bot.user:
            message_content = message_content.replace(
                f'<@{self.bot.user.id}> ',
                '',
            ).replace(
                f'<@!{self.bot.user.id}> ',
                '',
            )

        role_type = 'assistant' if message.author == self.bot.user else 'user'

        formatted_message_author = message.author.display_name

        formatted_message_content = (
            message_content if message_content else 'Empty message'
        )

        if message.attachments:
            attachments = ', '.join(
                attachment.filename for attachment in message.attachments
            )

            formatted_message_content = (
                f'{message_content} *includes attachments: {attachments}*'
            )

        if message.reference and isinstance(message.reference.resolved, Message):
            ref_msg = message.reference.resolved

            ref_author = (
                'You'
                if ref_msg.author == self.bot.user
                else ref_msg.author.display_name
            )

            role_content = (
                f'[{formatted_message_author} -> {ref_author}]'
                f'{formatted_message_content}'
            )

        elif message.mention_everyone:
            role_content = (
                f'[{formatted_message_author} -> @everyone] {formatted_message_content}'
            )

        elif len(message.mentions) == 1 and self.bot.user in message.mentions:
            role_content = (
                f'[{formatted_message_author} -> You] {formatted_message_content}'
            )

        else:
            role_content = f'[{formatted_message_author}] {formatted_message_content}'

        return {
            'role': role_type,
            'content': role_content,
        }

    def _trace_span(self, name: str, **attributes):
        if self.bot.metrics is None:
            return contextlib.nullcontext()

        return self.bot.metrics.span_async(name, **attributes)

    def _sanitize_history_item(
        self,
        item: Any,
    ) -> dict[str, Any]:
        if not isinstance(item, dict):
            return {
                'role': 'assistant',
                'content': str(item),
            }

        role = str(item.get('role', 'assistant'))
        content = item.get('content', '')

        if asyncio.iscoroutine(content):
            content = '<coroutine>'

        return {
            'role': role,
            'content': str(content),
        }

    async def populate_channel_cache(
        self,
        channel: Messageable,
    ) -> None:
        channel_id = getattr(channel, 'id', 0)

        if channel_id == 0:
            return

        now = asyncio.get_running_loop().time()
        self._prune_history(now, protected=channel_id)

        history = self.history.get(channel_id)
        if history is None:
            history = deque(maxlen=self.history_limit)
            self.history[channel_id] = history
        else:
            self.history.move_to_end(channel_id)

        self._history_last_access[channel_id] = now
        self._prune_history(now, protected=channel_id)

    def _prune_history(
        self,
        now: float,
        *,
        protected: int | None = None,
    ) -> None:
        expires_before = now - self.history_ttl_seconds

        for channel_id in tuple(self.history):
            if channel_id == protected or self.locks.is_active(channel_id):
                continue

            last_access = self._history_last_access.get(channel_id, 0.0)
            if last_access <= expires_before:
                self.history.pop(channel_id, None)
                self._history_last_access.pop(channel_id, None)

        while len(self.history) > self.history_channel_limit:
            for channel_id in self.history:
                if channel_id != protected and not self.locks.is_active(channel_id):
                    self.history.pop(channel_id, None)
                    self._history_last_access.pop(channel_id, None)
                    break
            else:
                break

    def _prune_cooldowns(self, now: float) -> None:
        if (
            len(self.cooldowns) <= self.cooldown_max_users
            and now < self._next_cooldown_sweep
        ):
            return

        self._next_cooldown_sweep = now + self.cooldown_sweep_interval
        expires_before = now - self.cooldown_seconds

        while self.cooldowns:
            _, timestamp = next(iter(self.cooldowns.items()))
            if timestamp > expires_before:
                break
            self.cooldowns.popitem(last=False)

        while len(self.cooldowns) > self.cooldown_max_users:
            self.cooldowns.popitem(last=False)

    @asynccontextmanager
    async def _hold_channel(self, channel_id: int) -> AsyncGenerator[None, None]:
        try:
            async with self.locks.hold(channel_id):
                yield
        finally:
            self._prune_history(asyncio.get_running_loop().time())

    # ======================================================================
    # AI response
    # ======================================================================

    async def respond(
        self,
        message: Message,
        provider: str,
        model: str,
        include_history: bool = False,
    ) -> None:
        async with self._trace_span(
            'chatbot.respond',
            **{
                'poxbot.chatbot.provider': provider,
                'poxbot.chatbot.model': model,
                'poxbot.chatbot.history_enabled': include_history,
                'poxbot.chatbot.input_length': len(message.content),
                'poxbot.chatbot.attachment_count': len(message.attachments),
                'poxbot.chatbot.source': ('guild' if message.guild else 'dm'),
            },
        ):
            await self._respond(
                message,
                provider,
                model,
                include_history,
            )

    async def _respond(
        self,
        message: Message,
        provider: str,
        model: str,
        include_history: bool = False,
    ) -> None:
        if not self.bot.user:
            raise RuntimeError('Bot user is not set')

        now = asyncio.get_running_loop().time()
        self._prune_cooldowns(now)

        user_cd = self.cooldowns.get(message.author.id)

        if user_cd is not None:
            cooldown_left = self.cooldown_seconds - (now - user_cd)

            if cooldown_left > 0:
                remaining = max(
                    1,
                    round(cooldown_left),
                )

                with contextlib.suppress(Exception):
                    await message.reply(
                        (
                            'You are on cooldown. '
                            f'Please retry after {remaining} seconds'
                        ),
                        allowed_mentions=AllowedMentions.none(),
                    )

                return

        async with self._hold_channel(message.channel.id):
            await self.populate_channel_cache(message.channel)

            async with self._trace_span('chatbot.history.populate'):
                await self.populate_channel_cache(message.channel)

            channel_history = self.history[message.channel.id]

            messages = [
                {
                    'role': 'system',
                    'content': 'You are a helpful assistant.',
                },
            ]

            async with self._trace_span('chatbot.message.format'):
                current_msg_data = self._sanitize_history_item(
                    await self.format_discord_message(message),
                )

            is_duplicate = any(
                h['content'] == current_msg_data['content']
                and h['role'] == current_msg_data['role']
                for h in channel_history
            )

            if not is_duplicate:
                channel_history.append(
                    current_msg_data,
                )

            if include_history:
                messages.extend(
                    self._sanitize_history_item(data) for data in channel_history
                )
            else:
                messages.append(current_msg_data)

            self.cooldowns[message.author.id] = asyncio.get_running_loop().time()
            self.cooldowns.move_to_end(message.author.id)
            while len(self.cooldowns) > self.cooldown_max_users:
                self.cooldowns.popitem(last=False)

            output = ''

            async with message.channel.typing():
                try:
                    input_payload = {
                        'provider': provider,
                        'model': model,
                        'query': messages,
                    }

                    async with self.llm_manager.generate_response(
                        input_payload,
                    ) as chunk:
                        output += chunk

                except Exception as e:
                    locale = (
                        message.guild.preferred_locale.value if message.guild else 'en'
                    )
                    embed = EmbedFactory.create(
                        await self.bot.get_embed_color(message.author.id),
                        title=self.bot.internal_translator.T(
                            'error.embeds.generic.title',
                            locale,
                        ),
                        description=str(e),
                    )

                    self.bot.logger.exception(
                        'Failed to generate response',
                    )

                    await message.channel.send(
                        embed=embed,
                        allowed_mentions=AllowedMentions.none(),
                    )
                    return

                output = output.strip()

                if not output:
                    raise RuntimeError(
                        'AI returned an empty response.',
                    )

                output = output.replace(
                    '{author_name}',
                    message.author.display_name or 'User',
                )

                output = output.replace(
                    '{author_mention}',
                    message.author.mention,
                )

                is_reply = output.startswith('[REPLY]')
                send_content = output[7:] if is_reply else output

                chunk_count = max(1, (len(send_content) + 1999) // 2000)

                async with self._trace_span(
                    'chatbot.response.send',
                    **{
                        'poxbot.chatbot.response.length': len(send_content),
                        'poxbot.chatbot.response.chunks': chunk_count,
                        'poxbot.chatbot.response.is_reply': is_reply,
                    },
                ):
                    if len(send_content) > 2000:
                        chunks = [
                            send_content[i : i + 2000]
                            for i in range(0, len(send_content), 2000)
                        ]

                        for chunk in chunks:
                            if is_reply:
                                await message.reply(
                                    chunk,
                                    allowed_mentions=AllowedMentions.none(),
                                )
                            else:
                                await message.channel.send(
                                    chunk,
                                    allowed_mentions=AllowedMentions.none(),
                                )

                    elif is_reply:
                        await message.reply(
                            send_content,
                            allowed_mentions=AllowedMentions.none(),
                        )

                    else:
                        await message.channel.send(
                            send_content,
                            allowed_mentions=AllowedMentions.none(),
                        )

                channel_history.append(
                    self._sanitize_history_item(
                        {
                            'role': 'assistant',
                            'content': output,
                        },
                    ),
                )

    # ======================================================================
    # Trigger handling
    # ======================================================================

    def is_matching(self, text: str) -> bool:
        return any(pattern.search(text) for pattern in self.trigger_patterns)

    def _is_triggered(self, message: Message) -> bool:
        if not self.bot.user:
            return False

        if self.bot.user in message.mentions and not message.mention_everyone:
            return True

        return self.is_matching(message.content)

    # ======================================================================
    # Message listener
    # ======================================================================

    @commands.Cog.listener()
    async def on_message(self, message: Message) -> None:
        if message.author.bot or not message.guild or not self.bot.user:
            return

        if not self.database:
            return

        if message.content.startswith(
            self.bot.settings.bot_config.bot_prefix,
        ):
            return

        guild_settings = await self.database.get_config(
            message.guild.id,
        )

        chatbot = guild_settings.chatbot

        if not chatbot.enabled or not self._is_triggered(message):
            return

        member = message.guild.me or message.guild.get_member(
            self.bot.user.id,
        )

        if not member:
            return

        permissions = message.channel.permissions_for(member)

        if not permissions.send_messages:
            return

        await self.respond(
            message=message,
            provider=self.bot.settings.llm_config.provider_type,
            model=self.bot.settings.llm_config.model_id,
            include_history=permissions.read_message_history,
        )

    # ======================================================================
    # /chatbot status
    # ======================================================================

    @chatbot_group.command(
        name='status',
        description=app_commands.locale_str('command.chatbot.status.description'),
    )
    @app_commands.guild_only()
    async def chatbot_status(
        self,
        interaction: Interaction,
    ) -> None:
        if not self.database or not interaction.guild:
            await interaction.response.send_message(
                'This command can only be used in a server.',
                ephemeral=True,
            )
            return

        config = await self.database.get_config(
            interaction.guild.id,
        )

        chatbot = config.chatbot

        await interaction.response.send_message(
            (
                '**Chatbot**\n'
                f'Enabled: `{chatbot.enabled}`\n'
                f'Provider: `{self.bot.settings.llm_config.provider_type}`\n'
                f'Model: `{self.bot.settings.llm_config.model_id}`'
            ),
            ephemeral=True,
        )

    # ======================================================================
    # /chatbot clear_history
    # ======================================================================

    @chatbot_group.command(
        name='clear_history',
        description=app_commands.locale_str(
            'command.chatbot.clear_history.description',
        ),
    )
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def chatbot_clear_history(
        self,
        interaction: Interaction,
    ) -> None:
        if not interaction.guild:
            await interaction.response.send_message(
                'This command can only be used in a server.',
                ephemeral=True,
            )
            return

        channel_ids = {channel.id for channel in interaction.guild.channels}

        # Remove cached history for this server.
        for channel_id in channel_ids:
            self.history.pop(channel_id, None)
            self._history_last_access.pop(channel_id, None)

        await interaction.response.send_message(
            'Cleared AI conversation history.',
            ephemeral=True,
        )

    # ======================================================================
    # /chatbot toggle
    # ======================================================================

    @chatbot_group.command(
        name='toggle',
        description=app_commands.locale_str('command.chatbot.toggle.description'),
    )
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def chatbot_toggle(
        self,
        interaction: Interaction,
    ) -> None:
        if not self.database or not interaction.guild:
            await interaction.response.send_message(
                'This command can only be used in a server.',
                ephemeral=True,
            )
            return

        def toggle_chatbot(
            config: GuildConfigV2,
        ) -> tuple[bool, str | None]:
            config.chatbot.enabled = not config.chatbot.enabled
            return config.chatbot.enabled, None

        _, enabled, _ = await self.database.mutate_config(
            interaction.guild.id,
            toggle_chatbot,
        )

        state = 'enabled' if enabled else 'disabled'

        await interaction.response.send_message(
            f'Chatbot has been **{state}**.',
            ephemeral=True,
        )


async def setup(bot: PoxBot) -> None:
    await bot.add_cog(ChatbotCog(bot))
