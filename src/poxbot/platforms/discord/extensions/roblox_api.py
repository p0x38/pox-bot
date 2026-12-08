from typing import Any, cast

from discord import Color, Embed, Interaction, app_commands
from discord.ext import commands

from ....application import PoxBot
from ....features.roblox.apis.assets import CreatorStoreCategory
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
            raise RuntimeError('ResourceManager has not been initialized.')

        api_key = bot.settings.token_config.roblox_open_cloud_api_key.get_secret_value()

        self._client = RobloxClient(
            session,
            bot.resources.cache,
            cache_ttl=300,
            open_cloud_api_key=api_key or None,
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

    user_commands = app_commands.Group(
        name='user',
        description=app_commands.locale_str('command.roblox.user.description'),
    )

    group_commands = app_commands.Group(
        name='group',
        description=app_commands.locale_str('command.roblox.group.description'),
    )

    game_commands = app_commands.Group(
        name='game',
        description=app_commands.locale_str('command.roblox.game.description'),
    )

    item_commands = app_commands.Group(
        name='item',
        description=app_commands.locale_str('command.roblox.item.description'),
    )

    asset_commands = app_commands.Group(
        name='asset',
        description=app_commands.locale_str('command.roblox.asset.description'),
    )

    for subgroup in (
        user_commands,
        group_commands,
        game_commands,
        item_commands,
        asset_commands,
    ):
        group.add_command(subgroup)

    @staticmethod
    def _records(payload: dict[str, Any]) -> list[dict[str, Any]]:
        containers = [payload]

        data = payload.get('data')

        if isinstance(data, dict):
            containers.append(data)

        for container in containers:
            for key in (
                'data',
                'groups',
                'roles',
                'groupRoles',
                'members',
                'games',
                'items',
                'assets',
                'assetVersions',
                'bundles',
            ):
                records = container.get(key)

                if isinstance(records, list):
                    return [record for record in records if isinstance(record, dict)]

        return []

    @staticmethod
    def _object(payload: dict[str, Any]) -> dict[str, Any]:
        data = payload.get('data')

        return data if isinstance(data, dict) else payload

    @staticmethod
    def _text(value: object, limit: int = 1024) -> str:
        if value is None:
            return 'Unknown'

        result = str(value)

        if len(result) > limit:
            return result[: limit - 3] + '...'

        return result

    @staticmethod
    def _number(value: object) -> str:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return 'Unknown'

        try:
            return f'{int(value):,}'
        except (ValueError, OverflowError):
            return 'Unknown'

    async def _send_not_found(
        self,
        interaction: Interaction,
        description: str,
    ):
        return await interaction.followup.send(
            embed=Embed(
                color=Color.red(),
                description=description,
            ),
        )

    async def _send_game_list(
        self,
        interaction: Interaction,
        payload: dict[str, Any],
        title: str,
        limit: int,
    ):
        records = self._records(payload)

        if not records:
            return await self._send_not_found(
                interaction,
                'No public experiences found.',
            )

        embed = Embed(
            title=title,
            color=Color.blue(),
        )

        for game in records[:limit]:
            universe_id = game.get('id')
            place_id = game.get('rootPlaceId')

            embed.add_field(
                name=self._text(game.get('name')),
                value=(
                    f'Universe ID: `{universe_id}`\n'
                    f'Playing: `{self._number(game.get("playing"))}`\n'
                    f'Visits: `{self._number(game.get("visits"))}`\n'
                    f'[Open experience]'
                    f'(https://www.roblox.com/games/{place_id})'
                ),
                inline=False,
            )

        return await interaction.followup.send(embed=embed)

    async def _send_game_detail(
        self,
        interaction: Interaction,
        universe_id: int,
    ):
        game = await self._client.games.get(universe_id)

        if game is None:
            return await self._send_not_found(
                interaction,
                'Experience not found.',
            )

        game = self._object(game)

        creator = game.get('creator') or {}
        place_id = game.get('rootPlaceId')

        embed = Embed(
            title=self._text(game.get('name')),
            description=game.get('description') or 'No description.',
            color=Color.blue(),
        )

        if place_id:
            embed.url = f'https://www.roblox.com/games/{place_id}'

        embed.add_field(
            name='Universe ID',
            value=f'`{universe_id}`',
        )

        embed.add_field(
            name='Place ID',
            value=f'`{self._text(place_id)}`',
        )

        embed.add_field(
            name='Creator',
            value=self._text(creator.get('name'))
            if isinstance(creator, dict)
            else self._text(creator),
        )

        embed.add_field(
            name='Playing',
            value=self._number(game.get('playing')),
        )

        embed.add_field(
            name='Visits',
            value=self._number(game.get('visits')),
        )

        embed.add_field(
            name='Max players',
            value=self._number(game.get('maxPlayers')),
        )

        icon_payload = await self._client.games.get_icons([universe_id])
        icons = self._records(icon_payload)

        if icons and icons[0].get('imageUrl'):
            embed.set_thumbnail(url=icons[0]['imageUrl'])

        return await interaction.followup.send(embed=embed)

    async def _send_api_error(
        self,
        interaction: Interaction,
        error: Exception,
        locale: str,
    ):
        if isinstance(error, RobloxAPIError):
            message_keys = {
                400: 'error.http.400',
                403: 'error.custom.roblox_forbidden',
                404: 'error.custom.roblox_user_not_found',
                429: 'error.http.429',
                500: 'error.http.500',
            }

            key = message_keys.get(error.status_code)

            if key is not None:
                description = self.bot.internal_translator.T(key, locale)
            else:
                description = self.bot.internal_translator.T(
                    'error.exceptions.Unknown',
                    locale,
                    {'e': str(error)},
                )
        else:
            description = self.bot.internal_translator.T(
                'error.exceptions.Unknown',
                locale,
                {'e': str(error)},
            )

        self.logger.error(
            'Roblox API operation failed: %s',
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
                'Roblox username autocomplete failed: %s',
                exc,
            )
            return []

        return [
            app_commands.Choice(
                name=f'{user.display_name} (@{user.username})',
                value=user.username,
            )
            for user in users[:25]
        ]

    @user_commands.command(
        name='avatar',
        description=app_commands.locale_str('command.roblox.user.avatar.description'),
    )
    @app_commands.choices(
        render_type=[
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.user.avatar.parameters.bust'
                ),
                value='bust',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.user.avatar.parameters.avatar'
                ),
                value='avatar',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.user.avatar.parameters.headshot'
                ),
                value='headshot',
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
                    'error.custom.roblox_user_not_found',
                    loc,
                    {'username': username},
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
                        'error.custom.roblox_failed_retrieve_avatar',
                        loc,
                        {'username': username},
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
                'command.roblox.user.avatar.embeds.default.title',
                loc,
                {'username': user.username},
            ),
        )

        embed.set_author(
            name=interaction.user.name,
            icon_url=interaction.user.display_avatar.url,
        )

        embed.set_image(url=avatar_url)

        return await interaction.followup.send(embed=embed)

    @user_commands.command(
        name='profile',
        description=app_commands.locale_str('command.roblox.user.info.description'),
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
                    'error.custom.roblox_user_not_found',
                    loc,
                    {'username': username},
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
                avatar_type='avatar',
                size=(420, 420),
            )
        except Exception as exc:
            self.logger.warning(
                'Failed to retrieve Roblox avatar thumbnail for %s: %s',
                profile.user_id,
                exc,
            )

        rows = {
            'label.roblox_user_id': profile.user_id,
            'label.roblox_user_name': profile.username,
            'label.roblox_user_display': profile.display_name,
            'label.roblox_user_banned': self.bot.internal_translator.T(
                'text.boolean.true',
                loc,
            )
            if profile.is_banned
            else self.bot.internal_translator.T(
                'text.boolean.false',
                loc,
            ),
            'label.roblox_user_created': (
                profile.created.strftime('%Y-%m-%d %H:%M:%S UTC')
                if profile.created is not None
                else 'Unknown'
            ),
        }

        embed = Embed(
            title=self.bot.internal_translator.T(
                'command.roblox.user.profile.embeds.default.title',
                loc,
                {'username': profile.username},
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

    @user_commands.command(
        name='info',
        description=app_commands.locale_str('command.roblox.user.info.description'),
    )
    @app_commands.autocomplete(username=roblox_username_autocomplete)
    async def user_info(
        self,
        interaction: Interaction,
        username: str,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            user = await self._client.get_user_by_username(username)

            if user is None:
                return await self._send_not_found(
                    interaction,
                    self.bot.internal_translator.T(
                        'error.custom.roblox_user_not_found',
                        loc,
                        {'username': username},
                    ),
                )

            embed = Embed(
                title=user.display_name,
                url=user.profile_url,
                color=Color.blue(),
            )

            embed.add_field(
                name='Username',
                value=f'`@{user.username}`',
            )

            embed.add_field(
                name='User ID',
                value=f'`{user.user_id}`',
            )

            embed.add_field(
                name='Display name',
                value=self._text(user.display_name),
            )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @user_commands.command(
        name='search',
        description=app_commands.locale_str('command.roblox.user.search.description'),
    )
    async def user_search(
        self,
        interaction: Interaction,
        keyword: str,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            users = await self._client.search_users(
                keyword,
                limit=25,
            )

            if not users:
                return await self._send_not_found(
                    interaction,
                    'No Roblox users found.',
                )

            embed = Embed(
                title=f'Roblox users: {keyword}',
                color=Color.blue(),
            )

            for user in users[:10]:
                embed.add_field(
                    name=self._text(user.display_name),
                    value=(
                        f'Username: `@{user.username}`\n'
                        f'ID: `{user.user_id}`\n'
                        f'[View profile]({user.profile_url})'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @user_commands.command(
        name='groups',
        description=app_commands.locale_str('command.roblox.user.groups.description'),
    )
    @app_commands.autocomplete(username=roblox_username_autocomplete)
    async def user_groups(
        self,
        interaction: Interaction,
        username: str,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            user = await self._client.get_user_by_username(username)

            if user is None:
                return await self._send_not_found(
                    interaction,
                    'Roblox user not found.',
                )

            payload = await self._client.groups.get_user_groups(user.user_id)
            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    f'{user.username} does not appear to belong to any groups.',
                )

            embed = Embed(
                title=f"{user.display_name}'s groups",
                url=user.profile_url,
                color=Color.blue(),
            )

            for record in records[:15]:
                group = record.get('group') or {}
                role = record.get('role') or {}

                group_id = group.get('id')

                embed.add_field(
                    name=self._text(group.get('name')),
                    value=(
                        f'Group ID: `{group_id}`\n'
                        f'Role: {self._text(role.get("name"))}\n'
                        f'Rank: `{self._text(role.get("rank"))}`\n'
                        f'[View group]'
                        f'(https://www.roblox.com/groups/{group_id})'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @group_commands.command(
        name='search',
        description=app_commands.locale_str('command.roblox.group.search.description'),
    )
    async def group_search(
        self,
        interaction: Interaction,
        keyword: str,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.groups.search(keyword, limit=10)
            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No groups found.',
                )

            embed = Embed(
                title=f'Roblox groups: {keyword}',
                color=Color.blue(),
            )

            for record in records[:10]:
                group_id = record.get('id')

                embed.add_field(
                    name=self._text(record.get('name')),
                    value=(
                        f'ID: `{group_id}`\n'
                        f'Members: `{self._number(record.get("memberCount"))}`\n'
                        f'[View group]'
                        f'(https://www.roblox.com/groups/{group_id})'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @group_commands.command(
        name='info',
        description=app_commands.locale_str('command.roblox.group.info.description'),
    )
    async def group_info(
        self,
        interaction: Interaction,
        group_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.groups.get(group_id)
            data = self._object(payload)

            owner = data.get('owner') or {}
            shout = data.get('shout') or {}

            embed = Embed(
                title=self._text(data.get('name')),
                description=data.get('description') or 'No description.',
                url=f'https://www.roblox.com/groups/{group_id}',
                color=Color.blue(),
            )

            embed.add_field(name='Group ID', value=f'`{group_id}`')
            embed.add_field(
                name='Members',
                value=self._number(data.get('memberCount')),
            )
            embed.add_field(
                name='Owner',
                value=self._text(
                    owner.get('username') or owner.get('name')
                    if isinstance(owner, dict)
                    else owner
                ),
            )
            embed.add_field(
                name='Verified',
                value='Yes' if data.get('hasVerifiedBadge') else 'No',
            )

            if isinstance(shout, dict) and shout.get('body'):
                embed.add_field(
                    name='Shout',
                    value=self._text(shout['body']),
                    inline=False,
                )

            icons = self._records(await self._client.groups.get_icons([group_id]))

            if icons and icons[0].get('imageUrl'):
                embed.set_thumbnail(url=icons[0]['imageUrl'])

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @group_commands.command(
        name='members',
        description=app_commands.locale_str('command.roblox.group.members.description'),
    )
    async def group_members(
        self,
        interaction: Interaction,
        group_id: app_commands.Range[int, 1],
        limit: app_commands.Range[int, 1, 10] = 10,
        role_id: int | None = None,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.groups.get_members(
                group_id,
                limit=limit,
                role_id=role_id,
            )

            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No group members found.',
                )

            embed = Embed(
                title=f'Group {group_id} members',
                url=f'https://www.roblox.com/groups/{group_id}',
                color=Color.blue(),
            )

            for record in records[:limit]:
                user = record.get('user') or {}
                role = record.get('role') or {}

                username = user.get('username', 'Unknown')
                display_name = user.get('displayName') or username

                embed.add_field(
                    name=self._text(display_name),
                    value=(
                        f'Username: `@{self._text(username)}`\n'
                        f'User ID: `{user.get("userId", user.get("id", "Unknown"))}`\n'
                        f'Role: {self._text(role.get("name"))}\n'
                        f'Rank: `{self._text(role.get("rank"))}`'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @group_commands.command(
        name='roles',
        description=app_commands.locale_str('command.roblox.group.roles.description'),
    )
    async def group_roles(
        self,
        interaction: Interaction,
        group_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.groups.get_roles(group_id)
            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No group roles found.',
                )

            embed = Embed(
                title=f'Group {group_id} roles',
                url=f'https://www.roblox.com/groups/{group_id}',
                color=Color.blue(),
            )

            for role in records[:20]:
                embed.add_field(
                    name=self._text(role.get('name')),
                    value=(
                        f'Role ID: `{role.get("id", "Unknown")}`\n'
                        f'Rank: `{role.get("rank", "Unknown")}`'
                    ),
                    inline=True,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @group_commands.command(
        name='games',
        description=app_commands.locale_str('command.roblox.group.games.description'),
    )
    async def group_games(
        self,
        interaction: Interaction,
        group_id: app_commands.Range[int, 1],
        limit: app_commands.Range[int, 1, 10] = 10,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.games.get_group_games(
                group_id,
                limit=10,
            )

            return await self._send_game_list(
                interaction,
                payload,
                f'Group {group_id} experiences',
                limit,
            )

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @game_commands.command(
        name='info',
        description=app_commands.locale_str('command.roblox.game.info.description'),
    )
    async def game_info(
        self,
        interaction: Interaction,
        universe_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            return await self._send_game_detail(
                interaction,
                universe_id,
            )
        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @game_commands.command(
        name='place',
        description=app_commands.locale_str('command.roblox.game.place.description'),
    )
    async def game_from_place(
        self,
        interaction: Interaction,
        place_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            universe_id = await self._client.games.get_universe_from_place(
                place_id,
            )

            return await self._send_game_detail(
                interaction,
                universe_id,
            )

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @game_commands.command(
        name='user',
        description=app_commands.locale_str('command.roblox.game.user.description'),
    )
    async def games_by_user(
        self,
        interaction: Interaction,
        user_id: app_commands.Range[int, 1],
        limit: app_commands.Range[int, 1, 10] = 10,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.games.get_user_games(
                user_id,
                limit=10,
            )

            return await self._send_game_list(
                interaction,
                payload,
                f'Public experiences by user {user_id}',
                limit,
            )

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @game_commands.command(
        name='group',
        description=app_commands.locale_str('command.roblox.game.group.description'),
    )
    async def games_by_group(
        self,
        interaction: Interaction,
        group_id: app_commands.Range[int, 1],
        limit: app_commands.Range[int, 1, 10] = 10,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.games.get_group_games(
                group_id,
                limit=10,
            )

            return await self._send_game_list(
                interaction,
                payload,
                f'Public experiences by group {group_id}',
                limit,
            )

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @item_commands.command(
        name='search',
        description=app_commands.locale_str('command.roblox.item.search.description'),
    )
    async def item_search(
        self,
        interaction: Interaction,
        keyword: str,
        limit: app_commands.Range[int, 1, 10] = 10,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.catalog.search(
                keyword,
                limit=10,
            )

            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No marketplace items found.',
                )

            embed = Embed(
                title=f'Marketplace: {keyword}',
                color=Color.blue(),
            )

            for item in records[:limit]:
                item_id = item.get('id')

                price = item.get('price')
                price_text = self._number(price) if price is not None else 'Offsale'
                item_type = self._text(item.get('assetType') or item.get('itemType'))

                embed.add_field(
                    name=self._text(item.get('name')),
                    value=(
                        f'ID: `{item_id}`\n'
                        f'Type: {item_type}\n'
                        f'Creator: {self._text(item.get("creatorName"))}\n'
                        f'Price: `{price_text}` Robux\n'
                        f'[View item](https://www.roblox.com/catalog/{item_id})'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @item_commands.command(
        name='bundle',
        description=app_commands.locale_str('command.roblox.item.bundle.description'),
    )
    async def item_bundle(
        self,
        interaction: Interaction,
        bundle_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.catalog.get_bundle(bundle_id)
            data = self._object(payload)

            embed = Embed(
                title=self._text(data.get('name')),
                description=data.get('description') or 'No description.',
                url=f'https://www.roblox.com/bundles/{bundle_id}',
                color=Color.blue(),
            )

            embed.add_field(
                name='Bundle ID',
                value=f'`{bundle_id}`',
            )

            items = data.get('items', [])

            if isinstance(items, list) and items:
                names = [
                    self._text(item.get('name'), 100)
                    for item in items[:15]
                    if isinstance(item, dict)
                ]

                embed.add_field(
                    name='Contents',
                    value='\n'.join(names)[:1024] or 'Unknown',
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @item_commands.command(
        name='bundles',
        description=app_commands.locale_str('command.roblox.item.bundles.description'),
    )
    async def item_bundles(
        self,
        interaction: Interaction,
        asset_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.catalog.get_asset_bundles(asset_id)
            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No bundles contain this asset.',
                )

            embed = Embed(
                title=f'Bundles containing asset {asset_id}',
                color=Color.blue(),
            )

            for bundle in records[:10]:
                bundle_id = bundle.get('id')

                embed.add_field(
                    name=self._text(bundle.get('name')),
                    value=(
                        f'ID: `{bundle_id}`\n'
                        f'[View bundle]'
                        f'(https://www.roblox.com/bundles/{bundle_id})'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @item_commands.command(
        name='favorites',
        description=app_commands.locale_str(
            'command.roblox.item.favorites.description'
        ),
    )
    async def item_favorites(
        self,
        interaction: Interaction,
        asset_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.catalog.get_favorite_count(asset_id)
            data = self._object(payload)

            count = data.get('favoritesCount', data.get('count'))

            embed = Embed(
                title='Marketplace favorites',
                description=(
                    f'Asset `{asset_id}` has **{self._number(count)}** favorites.'
                ),
                url=f'https://www.roblox.com/catalog/{asset_id}',
                color=Color.blue(),
            )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @asset_commands.command(
        name='search',
        description=app_commands.locale_str('command.roblox.asset.search.description'),
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.model'
                ),
                value='Model',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.audio'
                ),
                value='Audio',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.decal'
                ),
                value='Decal',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.plugin'
                ),
                value='Plugin',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.meshpart'
                ),
                value='MeshPart',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.video'
                ),
                value='Video',
            ),
            app_commands.Choice(
                name=app_commands.locale_str(
                    'command.roblox.asset.search.choices.category.font'
                ),
                value='FontFamily',
            ),
        ],
    )
    async def asset_search(
        self,
        interaction: Interaction,
        keyword: str,
        category: str,
        limit: app_commands.Range[int, 1, 10] = 10,
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.assets.search_creator_store(
                cast(CreatorStoreCategory, category),
                query=keyword,
                max_page_size=limit,
            )

            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No Creator Store assets found.',
                )

            embed = Embed(
                title=f'Creator Store: {keyword}',
                color=Color.blue(),
            )

            for asset in records[:limit]:
                asset_id = asset.get('id')

                creator = asset.get('creator') or {}

                creator_name = (
                    creator.get('name', 'Unknown')
                    if isinstance(creator, dict)
                    else creator
                )

                embed.add_field(
                    name=self._text(asset.get('name')),
                    value=(
                        f'Asset ID: `{asset_id}`\n'
                        f'Creator: {self._text(creator_name)}\n'
                        f'[View Creator Store]'
                        f'(https://create.roblox.com/store/asset/{asset_id})'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @asset_commands.command(
        name='info',
        description=app_commands.locale_str('command.roblox.asset.info.description'),
    )
    async def asset_info(
        self,
        interaction: Interaction,
        asset_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.assets.get_creator_store_asset(asset_id)
            data = self._object(payload)

            creator = data.get('creator') or {}

            creator_name = (
                creator.get('name', 'Unknown') if isinstance(creator, dict) else creator
            )

            embed = Embed(
                title=self._text(data.get('name')),
                description=data.get('description') or 'No description.',
                url=f'https://create.roblox.com/store/asset/{asset_id}',
                color=Color.blue(),
            )

            embed.add_field(
                name='Asset ID',
                value=f'`{asset_id}`',
            )

            embed.add_field(
                name='Asset type',
                value=self._text(data.get('assetTypeId')),
            )

            embed.add_field(
                name='Creator',
                value=self._text(creator_name),
            )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @asset_commands.command(
        name='metadata',
        description=app_commands.locale_str(
            'command.roblox.asset.metadata.description'
        ),
    )
    async def asset_metadata(
        self,
        interaction: Interaction,
        asset_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.assets.get_metadata(asset_id)
            data = self._object(payload)

            embed = Embed(
                title=f'Open Cloud asset {asset_id}',
                color=Color.blue(),
            )

            embed.add_field(
                name='Asset type',
                value=self._text(data.get('assetType')),
            )

            embed.add_field(
                name='Creation time',
                value=self._text(data.get('creationTime')),
            )

            embed.add_field(
                name='Description',
                value=self._text(data.get('description')),
                inline=False,
            )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)

    @asset_commands.command(
        name='versions',
        description=app_commands.locale_str(
            'command.roblox.asset.versions.description'
        ),
    )
    async def asset_versions(
        self,
        interaction: Interaction,
        asset_id: app_commands.Range[int, 1],
    ):
        await interaction.response.defer(thinking=True)
        loc = str(await self.bot.get_locale(interaction))

        try:
            payload = await self._client.assets.get_versions(asset_id)
            records = self._records(payload)

            if not records:
                return await self._send_not_found(
                    interaction,
                    'No asset versions found.',
                )

            embed = Embed(
                title=f'Asset {asset_id} versions',
                color=Color.blue(),
            )

            for version in records[:10]:
                embed.add_field(
                    name=f'Version {version.get("versionNumber", "Unknown")}',
                    value=(
                        f'Version ID: '
                        f'`{version.get("assetVersionId", "Unknown")}`\n'
                        f'Created: {self._text(version.get("createTime"))}'
                    ),
                    inline=False,
                )

            return await interaction.followup.send(embed=embed)

        except Exception as exc:
            return await self._send_api_error(interaction, exc, loc)


async def setup(bot):
    await bot.add_cog(RobloxAPICog(bot))
