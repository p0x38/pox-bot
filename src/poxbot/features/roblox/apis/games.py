from __future__ import annotations

from typing import Any

from ..exceptions import RobloxAPIError
from .base import RobloxDomainAPI


class RobloxGamesAPI(RobloxDomainAPI):
    BASE_URL = 'https://games.roblox.com'
    THUMBNAILS_API = 'https://thumbnails.roblox.com'
    UNIVERSES_API = 'https://apis.roblox.com'

    MAX_BATCH_SIZE = 50

    @staticmethod
    def _validate_id(value: int, name: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f'{name} must be a positive integer')

    async def get(self, universe_id: int) -> dict[str, Any] | None:
        games = await self.get_many([universe_id])
        return games[0] if games else None

    async def get_many(
        self,
        universe_ids: list[int],
    ) -> list[dict[str, Any]]:
        unique_ids = list(dict.fromkeys(universe_ids))

        for universe_id in unique_ids:
            self._validate_id(universe_id, 'universe_id')

        results: list[dict[str, Any]] = []

        for offset in range(0, len(unique_ids), self.MAX_BATCH_SIZE):
            batch = unique_ids[offset : offset + self.MAX_BATCH_SIZE]

            payload = await self._get(
                '/v1/games',
                params={
                    'universeIds': ','.join(map(str, batch)),
                },
            )

            records = payload.get('data', [])

            if isinstance(records, list):
                results.extend(record for record in records if isinstance(record, dict))

        return results

    async def get_user_games(
        self,
        user_id: int,
        *,
        limit: int = 50,
        cursor: str | None = None,
        sort_order: str = 'Asc',
    ) -> dict[str, Any]:
        self._validate_id(user_id, 'user_id')

        if limit not in (10, 25, 50):
            raise ValueError('limit must be 10, 25, or 50')

        params: dict[str, Any] = {
            'accessFilter': 'Public',
            'limit': limit,
            'sortOrder': sort_order,
        }

        if cursor:
            params['cursor'] = cursor

        return await self._get(
            f'/v2/users/{user_id}/games',
            params=params,
        )

    async def get_group_games(
        self,
        group_id: int,
        *,
        limit: int = 50,
        cursor: str | None = None,
        sort_order: str = 'Asc',
    ) -> dict[str, Any]:
        self._validate_id(group_id, 'group_id')

        if limit not in (10, 25, 50):
            raise ValueError('limit must be 10, 25, or 50')

        params: dict[str, Any] = {
            'accessFilter': 'Public',
            'limit': limit,
            'sortOrder': sort_order,
        }

        if cursor:
            params['cursor'] = cursor

        return await self._get(
            f'/v2/groups/{group_id}/gamesV2',
            params=params,
        )

    async def get_thumbnails(
        self,
        universe_ids: list[int],
        *,
        count_per_universe: int = 1,
        size: str = '768x432',
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(universe_ids))

        for universe_id in unique_ids:
            self._validate_id(universe_id, 'universe_id')

        if not 1 <= count_per_universe <= 10:
            raise ValueError('count_per_universe must be between 1 and 10')

        results: list[dict[str, Any]] = []

        for offset in range(0, len(unique_ids), 100):
            batch = unique_ids[offset : offset + 100]

            payload = await self._client._request(
                'GET',
                self.THUMBNAILS_API,
                '/v1/games/multiget/thumbnails',
                params={
                    'universeIds': ','.join(map(str, batch)),
                    'countPerUniverse': count_per_universe,
                    'size': size,
                    'format': 'Png',
                    'isCircular': 'false',
                },
            )

            records = payload.get('data', [])

            if isinstance(records, list):
                results.extend(record for record in records if isinstance(record, dict))

        return {'data': results}

    async def get_icons(
        self,
        universe_ids: list[int],
        *,
        size: str = '512x512',
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(universe_ids))

        for universe_id in unique_ids:
            self._validate_id(universe_id, 'universe_id')

        results: list[dict[str, Any]] = []

        for offset in range(0, len(unique_ids), 100):
            batch = unique_ids[offset : offset + 100]

            payload = await self._client._request(
                'GET',
                self.THUMBNAILS_API,
                '/v1/games/icons',
                params={
                    'universeIds': ','.join(map(str, batch)),
                    'size': size,
                    'format': 'Png',
                    'isCircular': 'false',
                },
            )

            records = payload.get('data', [])

            if isinstance(records, list):
                results.extend(record for record in records if isinstance(record, dict))

        return {'data': results}

    async def get_universe_from_place(
        self,
        place_id: int,
    ) -> int:
        self._validate_id(place_id, 'place_id')

        payload = await self._client._request(
            'GET',
            self.UNIVERSES_API,
            f'/universes/v1/places/{place_id}/universe',
        )

        universe_id = payload.get('universeId')

        if (
            isinstance(universe_id, bool)
            or not isinstance(universe_id, int)
            or universe_id <= 0
        ):
            raise RobloxAPIError(
                200,
                'Roblox did not return a valid universe ID.',
            )

        return universe_id
