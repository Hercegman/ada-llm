import asyncio
from pathlib import Path

import pytest

from ada_llm.config import Settings
from ada_llm.storage import LocalStore, check_key, make_store


def test_local_store_round_trip(tmp_path: Path):
    store = LocalStore(str(tmp_path))
    asyncio.run(store.put("tenant-a/catalogue.csv", b"data"))
    asyncio.run(store.put("tenant-a/catalogue.csv", b"newer"))
    assert asyncio.run(store.get("tenant-a/catalogue.csv")) == b"newer"
    assert [p.name for p in (tmp_path / "tenant-a").iterdir()] == ["catalogue.csv"]
    with pytest.raises(FileNotFoundError):
        asyncio.run(store.get("tenant-a/missing.csv"))


@pytest.mark.parametrize(
    "key", ["../etc/passwd", "a/../../b", "/absolute", "a//b", "", "UPPER/x.csv", "a b.csv"]
)
def test_unsafe_keys_are_refused(key: str, tmp_path: Path):
    with pytest.raises(ValueError, match="Unsafe object key"):
        check_key(key)
    with pytest.raises(ValueError, match="Unsafe object key"):
        asyncio.run(LocalStore(str(tmp_path)).put(key, b"x"))


def test_store_selection(tmp_path: Path):
    local = make_store(Settings(_env_file=None, uploads_dir=str(tmp_path)))
    assert isinstance(local, LocalStore)
