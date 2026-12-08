from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..exceptions import RobloxAPIError

if TYPE_CHECKING:
    from ..client import RobloxClient


class RobloxDomainAPI:  # ruff: ignore[class-as-data-structure]
    BASE_URL: str

    def __init__(self, client: RobloxClient) -> None:
        self._client = client

    @staticmethod
    def _validate_id(value: int, name: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f'{name} must be a positive integer')

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        open_cloud: bool = False,
        optional_api_key: bool = False,
    ) -> dict[str, Any]:
        headers: dict[str, str] | None = None

        if open_cloud or optional_api_key:
            api_key = self._client._open_cloud_api_key

            if open_cloud and not api_key:
                raise RobloxAPIError(
                    401,
                    'This operation requires a Roblox Open Cloud API key.',
                )

            if api_key:
                headers = {'x-api-key': api_key}

        return await self._client._request(
            method,
            base_url or self.BASE_URL,
            path,
            params=params,
            body=body,
            headers=headers,
        )

    async def _get(
        self,
        path: str,
        *,
        base_url: str | None = None,
        params: dict[str, Any] | None = None,
        open_cloud: bool = False,
        optional_api_key: bool = False,
    ) -> dict[str, Any]:
        return await self._request_json(
            'GET',
            path,
            base_url=base_url,
            params=params,
            open_cloud=open_cloud,
            optional_api_key=optional_api_key,
        )
