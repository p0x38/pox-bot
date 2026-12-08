from __future__ import annotations

from typing import Any

from .base import RobloxDomainAPI


class RobloxGroupsAPI(RobloxDomainAPI):
    BASE_URL = 'https://groups.roblox.com'
    THUMBNAILS_API = 'https://thumbnails.roblox.com'
    OPEN_CLOUD_API = 'https://apis.roblox.com'

    @staticmethod
    def _validate_id(value: int, name: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f'{name} must be a positive integer')

    async def search(
        self,
        keyword: str,
        *,
        limit: int = 10,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        if not keyword.strip():
            return {}

        if not 1 <= limit <= 100:
            raise ValueError('limit must be between 1 and 100')

        params: dict[str, Any] = {
            'keyword': keyword,
            'limit': limit,
        }

        if cursor:
            params['cursor'] = cursor

        return await self._get(
            '/v1/groups/search',
            params=params,
        )

    async def get(self, group_id: int) -> dict[str, Any]:
        self._validate_id(group_id, 'group_id')

        return await self._get(
            f'/v1/groups/{group_id}',
        )

    async def get_roles(self, group_id: int) -> dict[str, Any]:
        self._validate_id(group_id, 'group_id')

        return await self._get(
            f'/v1/groups/{group_id}/roles',
        )

    async def get_members(
        self,
        group_id: int,
        *,
        limit: int = 50,
        cursor: str | None = None,
        role_id: int | None = None,
        sort_order: str = 'Asc',
    ) -> dict[str, Any]:
        self._validate_id(group_id, 'group_id')

        if not 1 <= limit <= 100:
            raise ValueError('limit must be between 1 and 100')

        params: dict[str, Any] = {
            'limit': limit,
            'sortOrder': sort_order,
        }

        if cursor:
            params['cursor'] = cursor

        if role_id is not None:
            self._validate_id(role_id, 'role_id')
            params['roleId'] = role_id

        return await self._get(
            f'/v1/groups/{group_id}/users',
            params=params,
        )

    async def get_user_groups(
        self,
        user_id: int,
    ) -> dict[str, Any]:
        self._validate_id(user_id, 'user_id')

        return await self._get(
            f'/v2/users/{user_id}/groups/roles',
        )

    async def get_icons(
        self,
        group_ids: list[int],
        *,
        size: str = '420x420',
    ) -> dict[str, Any]:
        for group_id in group_ids:
            self._validate_id(group_id, 'group_id')

        if not group_ids:
            return {'data': []}

        return await self._client._request(
            'GET',
            self.THUMBNAILS_API,
            '/v1/groups/icons',
            params={
                'groupIds': ','.join(map(str, dict.fromkeys(group_ids))),
                'size': size,
                'format': 'Png',
                'isCircular': 'false',
            },
        )
