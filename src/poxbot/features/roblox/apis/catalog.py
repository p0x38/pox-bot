from __future__ import annotations

from typing import Any, Literal

from .base import RobloxDomainAPI

CreatorType = Literal[1, 2]


class RobloxCatalogAPI(RobloxDomainAPI):
    BASE_URL = 'https://catalog.roblox.com'

    async def search(
        self,
        keyword: str,
        *,
        limit: int = 30,
        category: int | None = None,
        subcategory: int | None = None,
        creator_type: CreatorType | None = None,
        creator_target_id: int | None = None,
        sort_type: int = 0,
        sort_aggregation: int = 5,
        min_price: int | None = None,
        max_price: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        if limit not in (10, 28, 30):
            raise ValueError('limit must be 10, 28, or 30')

        if creator_type is not None and creator_target_id is None:
            raise ValueError('creator_target_id is required with creator_type')

        if creator_target_id is not None and creator_type is None:
            raise ValueError('creator_type is required with creator_target_id')

        params: dict[str, Any] = {
            'Keyword': keyword,
            'Limit': limit,
            'SortType': sort_type,
            'SortAggregation': sort_aggregation,
        }

        optional_params = {
            'Category': category,
            'Subcategory': subcategory,
            'CreatorType': creator_type,
            'CreatorTargetId': creator_target_id,
            'MinPrice': min_price,
            'MaxPrice': max_price,
            'Cursor': cursor,
        }

        params.update(
            {key: value for key, value in optional_params.items() if value is not None},
        )

        return await self._get(
            '/v1/search/items/details',
            params=params,
        )

    async def get_favorite_count(
        self,
        asset_id: int,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')

        return await self._get(
            f'/v1/favorites/assets/{asset_id}/count',
        )

    async def get_asset_bundles(
        self,
        asset_id: int,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')

        return await self._get(
            f'/v2/assets/{asset_id}/bundles',
        )

    async def get_bundle(
        self,
        bundle_id: int,
    ) -> dict[str, Any]:
        self._validate_id(bundle_id, 'bundle_id')

        return await self._get(
            f'/v1/bundles/{bundle_id}/details',
        )
