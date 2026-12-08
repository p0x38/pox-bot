from __future__ import annotations

from typing import Any, cast

import pytest
from aiohttp import ClientSession

from poxbot.core.cache import Cache
from poxbot.features.roblox.client import RobloxClient, RobloxUser


class FakeResponse:
    def __init__(
        self,
        payload: dict[str, Any],
        status: int = 200,
    ) -> None:
        self.payload = payload
        self.status = status
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self, *, content_type: str | None = None) -> dict[str, Any]:
        return self.payload

    async def text(self) -> str:
        return str(self.payload)


class FakeSession:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.requests.append(
            {
                'method': method,
                'url': url,
                'params': params,
                'json': json,
                'headers': headers,
            },
        )

        if url.endswith('/v1/usernames/users'):
            return FakeResponse(
                {
                    'data': [
                        {
                            'id': 156,
                            'name': 'builderman',
                            'displayName': 'builderman',
                            'requestedUsername': 'builderman',
                        },
                    ],
                },
            )

        if url.endswith('/v1/users/avatar'):
            return FakeResponse({'data': []})

        raise AssertionError(f'Unexpected request: {method} {url}')


@pytest.mark.asyncio
async def test_resolve_user_without_thumbnail() -> None:
    session = FakeSession()
    cache = Cache()

    client = RobloxClient(
        cast(ClientSession, session),
        cache,
    )

    users = await client.resolve_users(
        ['builderman'],
    )

    assert users == [
        RobloxUser(
            user_id=156,
            username='builderman',
            display_name='builderman',
            avatar_url=None,
            requested_username='builderman',
        ),
    ]

    assert len(session.requests) == 2


@pytest.mark.asyncio
async def test_resolve_users_deduplicates_case_insensitively() -> None:
    session = FakeSession()

    client = RobloxClient(
        cast(ClientSession, session),
        Cache(),
    )

    users = await client.resolve_users(
        ['builderman', 'BUILDERMAN', ' builderman '],
    )

    assert len(users) == 1
    assert users[0].user_id == 156

    assert len(session.requests) == 2


@pytest.mark.asyncio
async def test_resolve_users_uses_cache() -> None:
    session = FakeSession()

    client = RobloxClient(
        cast(ClientSession, session),
        Cache(),
    )

    first = await client.resolve_users(['builderman'])
    request_count = len(session.requests)

    second = await client.resolve_users(['builderman'])

    assert first == second
    assert len(session.requests) == request_count
