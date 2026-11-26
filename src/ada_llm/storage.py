"""Object storage for uploaded catalogue files.

The API keeps the original upload, so a load can be repeated or audited later.
Storage sits behind a two-method interface with two backends:

- a local directory (default): a volume in Compose or Kubernetes,
- any S3-compatible service: set ADA_S3_ENDPOINT and the keys.
"""

import asyncio
import io
import re
from pathlib import Path
from typing import Protocol

from ada_llm.config import Settings

_SAFE_KEY = re.compile(r"[a-z0-9][a-z0-9._/-]{0,200}")


def check_key(key: str) -> str:
    """Keys are built from validated parts, but a path escape must be impossible."""
    if not _SAFE_KEY.fullmatch(key) or ".." in key or "//" in key:
        raise ValueError(f"Unsafe object key: {key!r}")
    return key


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...

    async def get(self, key: str) -> bytes: ...


class LocalStore:
    def __init__(self, root: str) -> None:
        self._root = Path(root)

    def _path(self, key: str) -> Path:
        return self._root / check_key(key)

    async def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        partial.write_bytes(data)
        partial.replace(path)  # atomic: a reader never sees half a file

    async def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()


class S3Store:
    """Any S3-compatible endpoint. The client is blocking, so calls run in a thread."""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, bucket: str, secure: bool):
        from minio import Minio

        self._client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)
        self._bucket = bucket
        self._ready = False

    def _ensure_bucket(self) -> None:
        if not self._ready:
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
            self._ready = True

    def _put(self, key: str, data: bytes) -> None:
        self._ensure_bucket()
        self._client.put_object(
            self._bucket, check_key(key), io.BytesIO(data), len(data), content_type="text/csv"
        )

    def _get(self, key: str) -> bytes:
        response = self._client.get_object(self._bucket, check_key(key))
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    async def put(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(self._put, key, data)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._get, key)


def make_store(settings: Settings) -> ObjectStore:
    if settings.s3_endpoint:
        return S3Store(
            settings.s3_endpoint,
            settings.s3_access_key,
            settings.s3_secret_key,
            settings.s3_bucket,
            settings.s3_secure,
        )
    return LocalStore(settings.uploads_dir)
