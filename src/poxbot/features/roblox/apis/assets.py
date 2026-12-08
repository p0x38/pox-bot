from __future__ import annotations

import json
from typing import Any, Literal

import aiohttp

from ..exceptions import RobloxAPIError
from .base import RobloxDomainAPI

CreatorStoreCategory = Literal[
    'Audio',
    'Model',
    'Decal',
    'Plugin',
    'MeshPart',
    'Video',
    'FontFamily',
]


class RobloxAssetsAPI(RobloxDomainAPI):
    BASE_URL = 'https://apis.roblox.com'

    async def search_creator_store(
        self,
        category: CreatorStoreCategory,
        *,
        query: str = '',
        user_id: int | None = None,
        group_id: int | None = None,
        page_token: str | None = None,
        page_number: int | None = None,
        max_page_size: int = 25,
        sort_category: str = 'Relevance',
        sort_direction: str = 'None',
    ) -> dict[str, Any]:
        if user_id is not None and group_id is not None:
            raise ValueError('Specify either user_id or group_id, not both')

        if page_token is not None and page_number is not None:
            raise ValueError('Specify either page_token or page_number')

        if not 1 <= max_page_size <= 100:
            raise ValueError('max_page_size must be between 1 and 100')

        params: dict[str, Any] = {
            'searchCategoryType': category,
            'maxPageSize': max_page_size,
            'sortCategory': sort_category,
            'sortDirection': sort_direction,
        }

        if query:
            params['query'] = query

        if user_id is not None:
            self._validate_id(user_id, 'user_id')
            params['userId'] = user_id

        if group_id is not None:
            self._validate_id(group_id, 'group_id')
            params['groupId'] = group_id

        if page_token is not None:
            params['pageToken'] = page_token

        if page_number is not None:
            if page_number < 0:
                raise ValueError('page_number must be non-negative')
            params['pageNumber'] = page_number

        return await self._request_json(
            'GET',
            '/toolbox-service/v2/assets:search',
            params=params,
            optional_api_key=True,
        )

    async def get_creator_store_asset(
        self,
        asset_id: int,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')

        return await self._request_json(
            'GET',
            f'/toolbox-service/v2/assets/{asset_id}',
            optional_api_key=True,
        )

    async def get_metadata(
        self,
        asset_id: int,
        *,
        read_mask: str | None = None,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')

        params = {'readMask': read_mask} if read_mask is not None else None

        return await self._request_json(
            'GET',
            f'/assets/v1/assets/{asset_id}',
            params=params,
            open_cloud=True,
        )

    async def get_version(
        self,
        asset_id: int,
        version_number: int,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')
        self._validate_id(version_number, 'version_number')

        return await self._request_json(
            'GET',
            f'/assets/v1/assets/{asset_id}/versions/{version_number}',
            open_cloud=True,
        )

    async def get_versions(
        self,
        asset_id: int,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')

        return await self._request_json(
            'GET',
            f'/assets/v1/assets/{asset_id}/versions',
            open_cloud=True,
        )

    async def get_content(
        self,
        asset_id: int,
        *,
        version_number: int | None = None,
    ) -> bytes:
        self._validate_id(asset_id, 'asset_id')

        path = f'/asset-delivery-api/v1/assetId/{asset_id}'

        if version_number is not None:
            self._validate_id(version_number, 'version_number')
            path += f'/version/{version_number}'

        api_key = self._require_api_key()

        async with self._client._session.get(
            f'{self.BASE_URL}{path}',
            headers={'x-api-key': api_key},
        ) as response:
            if response.status >= 400:
                raise RobloxAPIError(
                    response.status,
                    f'Asset retrieval failed with HTTP {response.status}.',
                    retry_after=response.headers.get('Retry-After'),
                )

            return await response.read()

    async def create_asset(
        self,
        metadata: dict[str, Any],
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> dict[str, Any]:
        return await self._upload(
            'POST',
            '/assets/v1/assets',
            metadata,
            content,
            filename=filename,
            content_type=content_type,
        )

    async def update_asset(
        self,
        asset_id: int,
        metadata: dict[str, Any],
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> dict[str, Any]:
        self._validate_id(asset_id, 'asset_id')

        return await self._upload(
            'PATCH',
            f'/assets/v1/assets/{asset_id}',
            metadata,
            content,
            filename=filename,
            content_type=content_type,
        )

    async def get_operation(
        self,
        operation_id: str,
    ) -> dict[str, Any]:
        if not operation_id.strip():
            raise ValueError('operation_id must not be empty')

        return await self._request_json(
            'GET',
            f'/assets/v1/operations/{operation_id}',
            open_cloud=True,
        )

    def _require_api_key(self) -> str:
        api_key = self._client._open_cloud_api_key

        if not api_key:
            raise RobloxAPIError(
                401,
                'This operation requires a Roblox Open Cloud API key.',
            )

        return api_key

    async def _upload(
        self,
        method: str,
        path: str,
        metadata: dict[str, Any],
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> dict[str, Any]:
        if not content:
            raise ValueError('Asset content must not be empty')

        form = aiohttp.FormData()

        form.add_field(
            'request',
            json.dumps(metadata),
            content_type='application/json',
        )

        form.add_field(
            'fileContent',
            content,
            filename=filename,
            content_type=content_type,
        )

        async with self._client._session.request(
            method,
            f'{self.BASE_URL}{path}',
            headers={'x-api-key': self._require_api_key()},
            data=form,
        ) as response:
            try:
                payload: Any = await response.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                payload = await response.text()

            if response.status >= 400:
                raise RobloxAPIError(
                    response.status,
                    f'Asset upload failed: {payload}',
                    retry_after=response.headers.get('Retry-After'),
                )

            if not isinstance(payload, dict):
                raise RobloxAPIError(
                    response.status,
                    'Roblox returned an invalid asset operation response.',
                )

            return payload
