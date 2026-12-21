from discord import Interaction, InteractionType, app_commands

from ..infrastructure.logger.context import start_request


class ModerationCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: Interaction) -> bool:
        checker = getattr(interaction.client, 'is_bot_banned', None)

        if checker is None or not await checker(interaction.user.id):
            return True

        translator = getattr(interaction.client, 'internal_translator', None)
        key = 'error.custom.user_restricted_from_using_commands'

        message = (
            translator.T(key, interaction.locale.value)
            if translator is not None
            else key
        )

        if message == key:
            message = 'You are restricted from using this bot.'

        await interaction.response.send_message(
            message,
            ephemeral=True,
        )
        return False

    async def _call(self, interaction: Interaction) -> None:
        if interaction.type is InteractionType.autocomplete:
            await super()._call(interaction)
            return

        request_id = start_request()

        command = interaction.command
        metrics = getattr(interaction.client, 'metrics', None)

        if command is None or metrics is None:
            await super()._call(interaction)
            return

        command_name = getattr(command, 'qualified_name', command.name)

        attributes = {
            'poxbot.request.id': request_id,
            'poxbot.discord.command.name': command_name,
            'poxbot.discord.command.kind': type(command).__name__,
            'poxbot.discord.interaction.id': str(interaction.id),
            'poxbot.discord.guild.id': (
                str(interaction.guild_id) if interaction.guild_id is not None else None
            ),
            'poxbot.discord.channel.id': (
                str(interaction.channel_id)
                if interaction.channel_id is not None
                else None
            ),
            'poxbot.discord.locale': interaction.locale.value,
        }

        async with metrics.span_async(
            'discord.command.execute',
            **attributes,
        ):
            await super()._call(interaction)
