from typing import cast

from discord import Color, Embed, Interaction, app_commands
from discord.ext import commands

from ....application import PoxBot
from ....features.roblox.client import (
    AvatarType,
    RobloxAPIError,
    RobloxClient,
)
from ....infrastructure.logger import get_logger


class RobloxAPICog(commands.Cog):
    def __init__(self, bot: PoxBot):
        self.logger = get_logger(
            __name__,
            prefix='RobloxCog',
            extension='roblox_api',
            display_name='RobloxAPICog',
        )
        self.bot: PoxBot = bot

        session = bot.resources.session

        if session is None:
            raise RuntimeError("ResourceManager has not been initialized.")

        self._client = RobloxClient(
            session,
            bot.resources.cache,
            cache_ttl=300,
        )

    group = app_commands.Group(
        name='roblox',
        description=app_commands.locale_str('command.roblox.description'),
        allowed_contexts=app_commands.AppCommandContext(
            guild=True,
            dm_channel=True,
            private_channel=True,
        ),
    )

    async def _send_api_error(
        self,
        interaction: Interaction,
        error: Exception,
        locale: str,
    ):
        if isinstance(error, RobloxAPIError):
            message_keys = {
                400: "error.http.400",
                403: "error.custom.roblox_forbidden",
                404: "error.custom.roblox_user_not_found",
                429: "error.http.429",
                500: "error.http.500",
            }

            key = message_keys.get(error.status_code)

            if key is not None:
                description = self.bot.internal_translator.T(key, locale)
            else:
                description = self.bot.internal_translator.T(
                    "error.exceptions.Unknown",
                    locale,
                    {"e": str(error)},
                )
        else:
            description = self.bot.internal_translator.T(
                "error.exceptions.Unknown",
                locale,
                {"e": str(error)},
            )

        self.logger.error(
            "Roblox API operation failed: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )

        return await interaction.followup.send(
            embed=Embed(
                color=Color.red(),
                description=description,
            ),
        )

    async def roblox_username_autocomplete(
        self,
        _interaction: Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if not current.strip():
            return []

        try:
            users = await self._client.search_users(
                current,
                limit=25,
            )
        except Exception as exc:
            self.logger.warning(
                "Roblox username autocomplete failed: %s",
                exc,
            )
            return []

        return [
            app_commands.Choice(
                name=f"{user.display_name} (@{user.username})",
                value=user.username,
            )
            for user in users[:25]
        ]

    @group.command(
        name="user_avatar",
        description=app_commands.locale_str("command.roblox.avatar.description"),
    )
    @app_commands.choices(
        render_type=[
            app_commands.Choice(
                name=app_commands.locale_str(
                    "command.roblox.avatar.parameters.bust"
                ),
                value="bust",
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    "command.roblox.avatar.parameters.avatar"
                ),
                value="avatar",
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    "command.roblox.avatar.parameters.headshot"
                ),
                value="headshot",
            ),
        ],
    )
    @app_commands.autocomplete(username=roblox_username_autocomplete)
    async def get_user_avatar(
        self,
        interaction: Interaction,
        username: str,
        render_type: str,
    ):
        await interaction.response.defer()
        loc = await self.bot.get_locale(interaction)

        try:
            user = await self._client.get_user_by_username(username)

            if user is None:
                description = self.bot.internal_translator.T(
                    "error.custom.roblox_user_not_found",
                    loc,
                    {"username": username},
                )

                return await interaction.followup.send(
                    embed=Embed(
                        color=Color.red(),
                        description=description,
                    ),
                )

            avatar_url = await self._client.get_avatar_thumbnail(
                user.user_id,
                avatar_type=cast(AvatarType, render_type),
                size=(420, 420),
            )

            if avatar_url is None:
                return await interaction.followup.send(
                    self.bot.internal_translator.T(
                        "error.custom.roblox_failed_retrieve_avatar",
                        loc,
                        {"username": username},
                    ),
                )

        except Exception as exc:
            return await self._send_api_error(
                interaction,
                exc,
                str(loc),
            )

        embed = Embed(
            title=self.bot.internal_translator.T(
                "command.roblox.avatar.embeds.default.title",
                loc,
                {"username": user.username},
            ),
        )

        embed.set_author(
            name=interaction.user.name,
            icon_url=interaction.user.display_avatar.url,
        )

        embed.set_image(url=avatar_url)

        return await interaction.followup.send(embed=embed)

    @group.command(
        name="user",
        description=app_commands.locale_str("command.roblox.user.description"),
    )
    @app_commands.autocomplete(username=roblox_username_autocomplete)
    async def roblox_get_user(
        self,
        interaction: Interaction,
        username: str,
    ):
        loc = (
            await self.bot.database.settings.get_locale(interaction)
            if self.bot.database.settings
            else interaction.locale
        )

        await interaction.response.defer(thinking=True)

        try:
            user = await self._client.get_user_by_username(username)

            if user is None:
                description = self.bot.internal_translator.T(
                    "error.custom.roblox_user_not_found",
                    loc,
                    {"username": username},
                )

                return await interaction.followup.send(
                    embed=Embed(description=description),
                )

            profile = await self._client.get_user_profile(user.user_id)

        except Exception as exc:
            return await self._send_api_error(
                interaction,
                exc,
                str(loc),
            )

        image_url: str | None = None

        try:
            image_url = await self._client.get_avatar_thumbnail(
                profile.user_id,
                avatar_type="avatar",
                size=(420, 420),
            )
        except Exception as exc:
            self.logger.warning(
                "Failed to retrieve Roblox avatar thumbnail for %s: %s",
                profile.user_id,
                exc,
            )

        rows = {
            "label.roblox_user_id": profile.user_id,
            "label.roblox_user_name": profile.username,
            "label.roblox_user_display": profile.display_name,
            "label.roblox_user_banned": self.bot.internal_translator.T(
                "text.boolean.true",
                loc,
            )
            if profile.is_banned
            else self.bot.internal_translator.T(
                "text.boolean.false",
                loc,
            ),
            "label.roblox_user_created": (
                profile.created.strftime("%Y-%m-%d %H:%M:%S UTC")
                if profile.created is not None
                else "Unknown"
            ),
        }

        embed = Embed(
            title=self.bot.internal_translator.T(
                "command.roblox.user.embeds.default.title",
                loc,
                {"username": profile.username},
            ),
            description=profile.description,
        )

        for name, value in rows.items():
            embed.add_field(
                name=self.bot.internal_translator.T(name, loc),
                value=value,
                inline=True,
            )

        if image_url:
            embed.set_thumbnail(url=image_url)

        return await interaction.followup.send(embed=embed)


async def setup(bot):
    await bot.add_cog(RobloxAPICog(bot))
