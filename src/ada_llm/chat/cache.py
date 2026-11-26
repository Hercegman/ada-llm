"""Response cache. The same question against the same catalogue gets the stored answer.

The key includes everything that can change the answer: tenant, question, model,
prompt version and a fingerprint of the tenant's catalogue. When the catalogue
changes the fingerprint changes, so stale answers are never served.
"""

import hashlib
import json
from typing import Protocol

import psycopg


class Cache(Protocol):
    async def get(self, key: str) -> dict | None: ...

    async def set(self, key: str, value: dict) -> None: ...


class NoCache:
    async def get(self, key: str) -> dict | None:
        return None

    async def set(self, key: str, value: dict) -> None:
        return None


class MemoryCache:
    """In-process cache for tests."""

    def __init__(self) -> None:
        self.store: dict[str, dict] = {}

    async def get(self, key: str) -> dict | None:
        return self.store.get(key)

    async def set(self, key: str, value: dict) -> None:
        self.store[key] = value


class RedisCache:
    """A cache outage must never break chat: every error is treated as a miss."""

    def __init__(self, url: str, ttl_s: int) -> None:
        import redis.asyncio as redis

        self._errors = (redis.RedisError, OSError)
        self._client = redis.from_url(url, socket_timeout=1.0, socket_connect_timeout=1.0)
        self._ttl_s = ttl_s

    async def get(self, key: str) -> dict | None:
        try:
            raw = await self._client.get(key)
        except self._errors:
            return None
        return json.loads(raw) if raw else None

    async def set(self, key: str, value: dict) -> None:
        try:
            await self._client.set(key, json.dumps(value), ex=self._ttl_s)
        except self._errors:
            return


async def catalogue_fingerprint(conn: psycopg.AsyncConnection, tenant_id: int) -> str:
    cur = await conn.execute(
        "SELECT count(*), coalesce(max(updated_at)::text, '') FROM catalogue_items "
        "WHERE tenant_id = %s",
        (tenant_id,),
    )
    count, latest = await cur.fetchone()  # type: ignore[misc]
    return f"{count}:{latest}"


def cache_key(*parts: object) -> str:
    joined = "\x1f".join(str(part) for part in parts)
    return "ada:chat:" + hashlib.sha256(joined.encode()).hexdigest()
