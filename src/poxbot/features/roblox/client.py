from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal

import aiohttp

from ...core.cache import Cache
from .apis.assets import RobloxAssetsAPI
from .apis.catalog import RobloxCatalogAPI
from .apis.games import RobloxGamesAPI
from .apis.groups import RobloxGroupsAPI
from .exceptions import RobloxAPIError, RobloxRateLimitError

AvatarType = Literal['avatar', 'bust', 'headshot']


@dataclass(frozen=True, slots=True)
class RobloxUser:
    user_id: int
    username: str
    display_name: str
    avatar_url: str | None = None
    requested_username: str | None = None

    @property
    def profile_url(self) -> str:
        return f'https://www.roblox.com/users/{self.user_id}/profile'


@dataclass(frozen=True, slots=True)
class RobloxUserProfile:
    user_id: int
    username: str
    display_name: str
    description: str
    created: datetime | None
    is_banned: bool

    @property
    def profile_url(self) -> str:
        return f'https://www.roblox.com/users/{self.user_id}/profile'


class RobloxClient:
    USERS_API = 'https://users.roblox.com'
    THUMBNAILS_API = 'https://thumbnails.roblox.com'

    MAX_BATCH_SIZE = 100

    AVATAR_ENDPOINTS: ClassVar[dict[AvatarType, str]] = {
        'avatar': '/v1/users/avatar',
        'bust': '/v1/users/avatar-bust',
        'headshot': '/v1/users/avatar-headshot',
    }

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cache: Cache | None = None,
        *,
        cache_ttl: float = 300.0,
        open_cloud_api_key: str | None = None,
    ) -> None:
        if cache_ttl < 0:
            raise ValueError('cache_ttl must not be negative')

        self._session = session
        self._cache = cache
        self._cache_ttl = cache_ttl

        self._open_cloud_api_key = open_cloud_api_key

        self.groups = RobloxGroupsAPI(self)
        self.games = RobloxGamesAPI(self)
        self.catalog = RobloxCatalogAPI(self)
        self.assets = RobloxAssetsAPI(self)

    @staticmethod
    def _validate_id(value: int, name: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f'{name} must be a positive integer')

    def _cache_get[T](
        self,
        key: str,
        expected_type: type[T],
    ) -> T | None:
        if self._cache is None:
            return None

        value = self._cache.get(key)

        return value if isinstance(value, expected_type) else None

    def _cache_set(self, key: str, value: object) -> None:
        if self._cache is not None:
            self._cache.set(
                key,
                value,
                ttl=self._cache_ttl,
            )

    @staticmethod
    def _user_cache_key(username: str) -> str:
        return f'roblox:user:{username.casefold()}'

    @staticmethod
    def _profile_cache_key(user_id: int) -> str:
        return f'roblox:profile:{user_id}'

    @staticmethod
    def _thumbnail_cache_key(
        user_id: int,
        avatar_type: AvatarType,
        size: tuple[int, int],
    ) -> str:
        return f'roblox:thumbnail:{avatar_type}:{size[0]}x{size[1]}:{user_id}'

    async def _request(
        self,
        method: str,
        base_url: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        request_headers = {'User-Agent': 'pox-bot'}
        if headers:
            request_headers.update(headers)

        async with self._session.request(
            method,
            f'{base_url}{path}',
            params=params,
            json=body,
            headers=request_headers,
        ) as response:
            try:
                payload: Any = await response.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                payload = await response.text()

            if response.status >= 400:
                detail = (
                    payload.get('errors', payload)
                    if isinstance(payload, dict)
                    else payload
                )

                message = f'Roblox API returned HTTP {response.status}: {detail}'

                error_type = (
                    RobloxRateLimitError if response.status == 429 else RobloxAPIError
                )

                raise error_type(
                    response.status,
                    message,
                    retry_after=response.headers.get('Retry-After'),
                )

            if not isinstance(payload, dict):
                raise RobloxAPIError(
                    response.status,
                    'Roblox returned an unexpected response format.',
                )

            return payload

    @staticmethod
    def _parse_user(data: dict[str, Any]) -> RobloxUser:
        try:
            username = data['name']

            return RobloxUser(
                user_id=int(data['id']),
                username=username,
                display_name=data.get('displayName') or username,
                requested_username=data.get('requestedUsername'),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RobloxAPIError(
                200,
                'Roblox returned an invalid user record.',
            ) from exc

    async def search_users(
        self,
        keyword: str,
        *,
        limit: int = 25,
        cursor: str | None = None,
    ) -> list[RobloxUser]:
        if not keyword.strip():
            return []

        if limit not in (10, 25, 50, 100):
            raise ValueError('limit must be 10, 25, 50, or 100')

        params: dict[str, Any] = {
            'keyword': keyword,
            'limit': limit,
        }

        if cursor:
            params['cursor'] = cursor

        payload = await self._request(
            'GET',
            self.USERS_API,
            '/v1/users/search',
            params=params,
        )

        records = payload.get('data', [])

        if not isinstance(records, list):
            raise RobloxAPIError(
                200,
                'Roblox returned an invalid user search result.',
            )

        return [
            self._parse_user(record) for record in records if isinstance(record, dict)
        ]

    async def get_users_by_usernames(
        self,
        usernames: Sequence[str],
    ) -> list[RobloxUser]:
        unique_names: dict[str, str] = {}

        for username in usernames:
            normalized = username.strip()

            if normalized:
                unique_names.setdefault(
                    normalized.casefold(),
                    normalized,
                )

        if not unique_names:
            return []

        names = list(unique_names.values())
        results: list[RobloxUser] = []

        for offset in range(0, len(names), self.MAX_BATCH_SIZE):
            batch = names[offset : offset + self.MAX_BATCH_SIZE]

            payload = await self._request(
                'POST',
                self.USERS_API,
                '/v1/usernames/users',
                body={
                    'usernames': batch,
                    'excludeBannedUsers': False,
                },
            )

            records = payload.get('data', [])

            if not isinstance(records, list):
                raise RobloxAPIError(
                    200,
                    'Roblox returned an invalid username lookup result.',
                )

            results.extend(
                self._parse_user(record)
                for record in records
                if isinstance(record, dict)
            )

        return results

    async def get_user_by_username(
        self,
        username: str,
    ) -> RobloxUser | None:
        username = username.strip()

        if not username:
            return None

        cached = self._cache_get(
            self._user_cache_key(username),
            RobloxUser,
        )

        if cached is not None:
            return cached

        users = await self.get_users_by_usernames([username])

        if not users:
            return None

        user = users[0]

        self._cache_user(user)
        self._cache_user(user, username)

        return user

    def _cache_user(
        self,
        user: RobloxUser,
        *aliases: str,
    ) -> None:
        self._cache_set(
            self._user_cache_key(user.username),
            user,
        )

        if user.requested_username:
            self._cache_set(
                self._user_cache_key(user.requested_username),
                user,
            )

        for alias in aliases:
            self._cache_set(
                self._user_cache_key(alias),
                user,
            )

    async def get_user_profile(
        self,
        user_id: int,
    ) -> RobloxUserProfile:
        self._validate_id(user_id, 'user_id')

        cache_key = self._profile_cache_key(user_id)

        cached = self._cache_get(cache_key, RobloxUserProfile)

        if cached is not None:
            return cached

        payload = await self._request(
            'GET',
            self.USERS_API,
            f'/v1/users/{user_id}',
        )

        created_value = payload.get('created')
        created: datetime | None = None

        if isinstance(created_value, str):
            created = datetime.fromisoformat(
                created_value.replace('Z', '+00:00'),
            )

            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)

        username = payload['name']

        profile = RobloxUserProfile(
            user_id=int(payload['id']),
            username=username,
            display_name=payload.get('displayName') or username,
            description=payload.get('description') or '',
            created=created,
            is_banned=bool(payload.get('isBanned', False)),
        )

        self._cache_set(cache_key, profile)

        self._cache_user(
            RobloxUser(
                user_id=profile.user_id,
                username=profile.username,
                display_name=profile.display_name,
            ),
        )

        return profile

    async def get_avatar_thumbnails(
        self,
        user_ids: Sequence[int],
        *,
        avatar_type: AvatarType = 'avatar',
        size: tuple[int, int] = (420, 420),
    ) -> dict[int, str]:
        width, height = size

        if width <= 0 or height <= 0:
            raise ValueError('Thumbnail dimensions must be positive')

        unique_ids = list(dict.fromkeys(user_ids))

        for user_id in unique_ids:
            self._validate_id(user_id, 'user_id')

        if not unique_ids:
            return {}

        results: dict[int, str] = {}
        missing: list[int] = []

        for user_id in unique_ids:
            cache_key = self._thumbnail_cache_key(
                user_id,
                avatar_type,
                size,
            )

            cached = self._cache_get(cache_key, str)

            if cached is not None:
                results[user_id] = cached
            else:
                missing.append(user_id)

        for offset in range(0, len(missing), self.MAX_BATCH_SIZE):
            batch = missing[offset : offset + self.MAX_BATCH_SIZE]

            payload = await self._request(
                'GET',
                self.THUMBNAILS_API,
                self.AVATAR_ENDPOINTS[avatar_type],
                params={
                    'userIds': ','.join(map(str, batch)),
                    'size': f'{width}x{height}',
                    'format': 'Png',
                    'isCircular': 'false',
                },
            )

            records = payload.get('data', [])

            if not isinstance(records, list):
                raise RobloxAPIError(
                    200,
                    'Roblox returned an invalid thumbnail result.',
                )

            for record in records:
                if not isinstance(record, dict):
                    continue

                if record.get('state') != 'Completed':
                    continue

                user_id = record.get('targetId')
                image_url = record.get('imageUrl')

                if not isinstance(user_id, int) or not isinstance(image_url, str):
                    continue

                results[user_id] = image_url

                self._cache_set(
                    self._thumbnail_cache_key(
                        user_id,
                        avatar_type,
                        size,
                    ),
                    image_url,
                )

        return results

    async def get_avatar_thumbnail(
        self,
        user_id: int,
        *,
        avatar_type: AvatarType = 'avatar',
        size: tuple[int, int] = (420, 420),
    ) -> str | None:
        thumbnails = await self.get_avatar_thumbnails(
            [user_id],
            avatar_type=avatar_type,
            size=size,
        )

        return thumbnails.get(user_id)

    async def resolve_users(
        self,
        usernames: Sequence[str],
    ) -> list[RobloxUser]:
        unique_names: dict[str, str] = {}

        for username in usernames:
            normalized = username.strip()

            if normalized:
                unique_names.setdefault(
                    normalized.casefold(),
                    normalized,
                )

        if not unique_names:
            return []

        resolved: dict[str, RobloxUser] = {}
        missing: list[str] = []

        for key, username in unique_names.items():
            cached = self._cache_get(
                self._user_cache_key(username),
                RobloxUser,
            )

            if cached is not None:
                resolved[key] = cached
            else:
                missing.append(username)

        for offset in range(0, len(missing), self.MAX_BATCH_SIZE):
            batch = missing[offset : offset + self.MAX_BATCH_SIZE]

            users = await self.get_users_by_usernames(batch)

            if not users:
                continue

            thumbnails = await self.get_avatar_thumbnails(
                [user.user_id for user in users],
                avatar_type='avatar',
                size=(420, 420),
            )

            for record in users:
                user = RobloxUser(
                    user_id=record.user_id,
                    username=record.username,
                    display_name=record.display_name,
                    avatar_url=thumbnails.get(record.user_id),
                    requested_username=record.requested_username,
                )

                keys = {user.username.casefold()}

                if user.requested_username:
                    keys.add(user.requested_username.casefold())

                for key in keys:
                    resolved[key] = user

                self._cache_user(user)

        return [resolved[key] for key in unique_names if key in resolved]
