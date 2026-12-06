import random
from collections import Counter

import discord
from aiocache import cached
from discord import (
    Embed,
    Forbidden,
    Interaction,
    TextChannel,
    app_commands,
)
from discord.ext import commands

from ....application import PoxBot


class MessageCog(commands.Cog):
    def __init__(self, bot):
        self.bot: PoxBot = bot

    group = app_commands.Group(
        name='message',
        description=app_commands.locale_str('command.message.description'),
    )

    @group.command(
        name='say',
        description=app_commands.locale_str('command.message.say.description'),
    )
    @app_commands.guild_only()
    async def say_something(self, ctx: Interaction, *, msg: str):
        await ctx.response.send_message(f'{msg}')

    @group.command(
        name='send',
        description=app_commands.locale_str('command.message.send.description'),
    )
    @app_commands.checks.cooldown(1, 3.0, key=lambda i: i.user.id)
    @app_commands.guild_only()
    async def send_message(
        self,
        interaction: Interaction,
        channel: TextChannel,
        message: str,
    ):
        try:
            await channel.send(f'{message}\nSent by {interaction.user.name}')
        except Forbidden:
            return await interaction.response.send_message(
                'Failed to send: I do not have permission to send it.',
            )
        except Exception:
            raise

    @group.command(
        name='purge',
        description=app_commands.locale_str(
            'command.message.purge.description',
        ),
    )
    @app_commands.describe(
        limit=app_commands.locale_str(
            'command.message.purge.parameters.limit',
        ),
        all_messages=app_commands.locale_str(
            'command.message.purge.parameters.all_messages',
        ),
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def purge_messages(
        self,
        interaction: Interaction,
        limit: app_commands.Range[int, 1, 100] = 100,
        all_messages: bool = False,
    ):
        channel = interaction.channel

        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                'This command can only be used in a text channel.',
                ephemeral=True,
            )
            return

        if all_messages and not interaction.permissions.manage_channels:
            await interaction.response.send_message(
                'You need the Manage Channels permissions to purge the entire channel.',
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        response_message = await interaction.original_response()

        deleted = await channel.purge(
            limit=None if all_messages else limit,
            before=response_message,
        )

        response = f'Deleted {len(deleted)} messages.'

        if all_messages and deleted:
            user_counts = Counter(message.author.name for message in deleted)

            breakdown = '\n'.join(
                f'- {user}: {count}' for user, count in user_counts.items()
            )

            response = f'{response}\n\n{breakdown}'

        chunks: list[str] = []
        current_chunk = ''

        for line in response.splitlines():
            if len(current_chunk) + len(line) + 1 > 1900:
                if current_chunk:
                    chunks.append(current_chunk)
                current_chunk = line
            else:
                current_chunk = f'{current_chunk}\n{line}' if current_chunk else line

        if current_chunk:
            chunks.append(current_chunk)

        for chunk in chunks:
            await interaction.followup.send(chunk)

    @cached(120)
    @group.command(
        name='last_sent',
        description=app_commands.locale_str('command.message.last_sent.description'),
    )
    @app_commands.guild_only()
    async def fetch_last_message(self, interaction: Interaction):
        loc = await self.bot.get_locale(interaction)
        await interaction.response.defer()
        message = None
        if isinstance(interaction.channel, discord.TextChannel):
            message = interaction.channel.last_message

        embed = Embed(
            title=self.bot.internal_translator.T(
                'command.message.last_sent.embeds.default.title',
                loc,
            ),
        )

        if message:
            embed.title = self.bot.internal_translator.T(
                'command.message.last_sent.embeds.default.sent_title',
                loc,
                channel_name=(
                    interaction.channel.name
                    if isinstance(interaction.channel, discord.TextChannel)
                    else self.bot.internal_translator.T(
                        'command.message.placeholders.not_text_channel',
                        loc,
                    )
                ),
                author_name=message.author.name,
            )
            embed.description = message.content
            embed.set_footer(text=f'Message ID: {message.id}')
            embed.color = discord.Color.green()

            return await interaction.followup.send(embed=embed)
        embed.description = 'No messages found in this channel.'
        embed.color = discord.Color.red()

        return await interaction.followup.send(embed=embed)

    @cached(240)
    @group.command(
        name='first_sent',
        description=app_commands.locale_str('command.message.first_sent.description'),
    )
    @app_commands.guild_only()
    async def fetch_first_message(self, interaction: Interaction):
        loc = await self.bot.get_locale(interaction)
        await interaction.response.defer()
        message = None
        if isinstance(interaction.channel, discord.TextChannel):
            async for msg in interaction.channel.history(limit=1, oldest_first=True):
                message = msg

        embed = Embed(
            title=self.bot.internal_translator.T(
                'command.message.first_sent.embeds.default.title',
                loc,
            ),
        )

        if message:
            embed.title = self.bot.internal_translator.T(
                'command.message.first_sent.embeds.default.sent_title',
                loc,
                channel_name=(
                    interaction.channel.name
                    if isinstance(interaction.channel, discord.TextChannel)
                    else self.bot.internal_translator.T(
                        'command.message.placeholders.not_text_channel',
                        loc,
                    )
                ),
                author_name=message.author.name,
            )
            embed.description = message.content
            embed.set_footer(text=f'Message ID: {message.id}')
            embed.color = discord.Color.purple()

            return await interaction.followup.send(embed=embed)
        embed.description = 'No messages found in this channel.'
        embed.color = discord.Color.red()

        return await interaction.followup.send(embed=embed)

    @cached(60)
    @group.command(
        name='message_count',
        description=app_commands.locale_str(
            'command.message.message_count.description'
        ),
    )
    @app_commands.guild_only()
    async def count_messages_in_channel(self, interaction: Interaction):
        await interaction.response.defer()
        message_count = 0

        if isinstance(interaction.channel, discord.TextChannel):
            # Using history with limit=None to count all messages
            async for _ in interaction.channel.history(limit=None):
                message_count += 1

        return await interaction.followup.send(
            f'There are {message_count} messages in this channel.',
        )

    @cached(60)
    @group.command(
        name='get_random_message',
        description=app_commands.locale_str(
            'command.message.get_random_message.description',
        ),
    )
    @app_commands.guild_only()
    async def fetch_random_message(self, interaction: Interaction):
        loc = await self.bot.get_locale(interaction)
        await interaction.response.defer()
        messages = []

        if isinstance(interaction.channel, discord.TextChannel):
            messages.extend(
                [message async for message in interaction.channel.history(limit=1000)]
            )

        embed = Embed(
            title=self.bot.internal_translator.T(
                'command.message.get_random_message.embeds.default.title',
                loc,
            ),
        )

        if messages:
            random_message = random.choice(messages)
            embed.title = self.bot.internal_translator.T(
                'command.message.get_random_message.embeds.default.message_title',
                loc,
                author_name=random_message.author.name,
            )
            embed.description = random_message.content
            embed.set_footer(text=f'Message ID: {random_message.id}')
            embed.color = discord.Color.blue()

            return await interaction.followup.send(embed=embed)
        embed.description = 'No messages found in this channel.'
        embed.color = discord.Color.red()

        return await interaction.followup.send(embed=embed)


async def setup(bot):
    await bot.add_cog(MessageCog(bot))
