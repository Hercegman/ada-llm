"""Ingestion against the real Compose database: make up && make test-int.

Each test uses its own throwaway tenants and deletes them afterwards.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from ada_llm.config import get_settings
from ada_llm.ingest import store
from ada_llm.ingest.__main__ import main as ingest_cli
from ada_llm.ingest.pipeline import ingest
from ada_llm.ingest.store import Source
from ada_llm.migrate import migrate
from helpers import ROW, make_csv

pytestmark = pytest.mark.integration

DSN = get_settings().database_url


def rows(count: int, **changes: str) -> list[dict[str, str]]:
    return [{**ROW, "source_id": str(n), "title": f"Title {n}", **changes} for n in range(count)]


def run(work: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    async def scoped() -> Any:
        async with await psycopg.AsyncConnection.connect(DSN) as conn:
            return await work(conn)

    return asyncio.run(scoped())


def query(sql: str, *params: object) -> list[tuple]:
    with psycopg.connect(DSN) as conn:
        return conn.execute(sql, params).fetchall()


def load(
    tenant: str,
    data: bytes,
    *,
    prune: bool = False,
    location: str = "memory.csv",
    max_delete_ratio: float = 1.0,
):
    source = Source(tenant, "csv", location, prune)
    return run(lambda conn: ingest(conn, source, data, max_delete_ratio=max_delete_ratio))


def snapshot(tenant: str) -> list[tuple]:
    """Every stored row with the hidden xmin, which changes on any write to the row."""
    return query(
        "SELECT i.xmin::text, i.source_id, i.title, i.package, i.updated_at "
        "FROM catalogue_items i JOIN tenants t ON t.id = i.tenant_id "
        "WHERE t.slug = %s ORDER BY i.source_id",
        tenant,
    )


@pytest.fixture(scope="module", autouse=True)
def _schema() -> None:
    migrate(DSN)


@pytest.fixture
def tenants() -> Iterator[Callable[[], str]]:
    made: list[str] = []

    def new() -> str:
        made.append(f"test-{uuid.uuid4().hex[:12]}")
        return made[-1]

    yield new
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM tenants WHERE slug = ANY(%s)", (made,))


def test_migrate_is_idempotent():
    assert migrate(DSN) == []


def test_second_run_writes_nothing(tenants):
    tenant = tenants()
    data = make_csv(rows(25))
    first = load(tenant, data)
    assert (first.status, first.stats.inserted, first.stats.writes) == ("loaded", 25, 25)
    before = snapshot(tenant)

    second = load(tenant, data)
    assert second.stats.unchanged == 25
    assert second.stats.writes == 0
    assert snapshot(tenant) == before
    assert "Writes: 0" in second.report


def test_changed_and_new_rows_are_the_only_writes(tenants):
    tenant = tenants()
    load(tenant, make_csv(rows(10)))
    before = {row[1]: row for row in snapshot(tenant)}

    changed = rows(11)
    changed[3]["package"] = "basic"
    outcome = load(tenant, make_csv(changed))
    assert (outcome.stats.inserted, outcome.stats.updated, outcome.stats.unchanged) == (1, 1, 9)

    after = {row[1]: row for row in snapshot(tenant)}
    assert after["3"][3] == "basic"
    assert {key for key in before if before[key] != after[key]} == {"3"}


def test_prune_deletes_rows_missing_from_a_full_source(tenants):
    tenant = tenants()
    load(tenant, make_csv(rows(10)), prune=True)
    kept = load(tenant, make_csv(rows(6)))
    assert kept.stats.deleted == 0
    assert len(snapshot(tenant)) == 10

    pruned = load(tenant, make_csv(rows(6)), prune=True)
    assert pruned.stats.deleted == 4
    assert [row[1] for row in snapshot(tenant)] == ["0", "1", "2", "3", "4", "5"]


def test_prune_touches_only_rows_of_its_own_source(tenants):
    tenant = tenants()
    movies = [{**row, "source_id": f"m{row['source_id']}"} for row in rows(5)]
    load(tenant, make_csv(rows(5)), prune=True, location="series.csv")
    load(tenant, make_csv(movies), location="movies.csv")
    before = snapshot(tenant)
    assert len(before) == 10

    # Reloading the pruning source must not delete or rewrite the other source's rows.
    again = load(tenant, make_csv(rows(5)), prune=True, location="series.csv")
    assert again.stats.writes == 0
    assert snapshot(tenant) == before


def test_prune_guard_refuses_a_truncated_file(tenants):
    tenant = tenants()
    load(tenant, make_csv(rows(10)), prune=True)
    before = snapshot(tenant)

    refused = load(tenant, make_csv(rows(3)), prune=True, max_delete_ratio=0.5)
    assert refused.status == "rejected"
    assert "would delete 7 of its 10" in refused.report
    assert snapshot(tenant) == before

    allowed = load(tenant, make_csv(rows(6)), prune=True, max_delete_ratio=0.5)
    assert allowed.stats.deleted == 4


def test_forget_removes_a_source_and_only_its_rows(tenants):
    tenant = tenants()
    movies = [{**row, "source_id": f"m{row['source_id']}"} for row in rows(4)]
    load(tenant, make_csv(rows(5)), location="series.csv")
    load(tenant, make_csv(movies), location="movies.csv")

    forget = lambda location: run(  # noqa: E731
        lambda conn: store.forget_source(conn, Source(tenant, "csv", location))
    )
    assert forget("series.csv") == 5
    assert forget("series.csv") is None
    assert [row[1] for row in snapshot(tenant)] == ["m0", "m1", "m2", "m3"]


def test_broken_file_is_rejected_and_changes_nothing(tenants):
    tenant = tenants()
    load(tenant, make_csv(rows(5)))
    before = snapshot(tenant)

    broken = rows(8, package="basic")
    broken[2]["kind"] = "podcast"
    outcome = load(tenant, make_csv(broken))
    assert outcome.status == "rejected"
    assert "line 6, kind:" in outcome.report
    assert snapshot(tenant) == before

    runs = query(
        "SELECT r.status, r.problems FROM ingest_runs r JOIN tenants t ON t.id = r.tenant_id "
        "WHERE t.slug = %s ORDER BY r.id",
        tenant,
    )
    assert runs == [("loaded", 0), ("rejected", 1)]


def test_tenants_with_the_same_source_ids_stay_separate(tenants):
    one, two = tenants(), tenants()
    load(one, make_csv(rows(4, package="basic")))
    load(two, make_csv(rows(7, package="premium")))
    assert {row[3] for row in snapshot(one)} == {"basic"}
    assert len(snapshot(one)) == 4
    assert len(snapshot(two)) == 7

    load(two, make_csv(rows(2, package="premium")), prune=True)
    assert len(snapshot(one)) == 4


def test_pii_is_scrubbed_before_storage(tenants):
    tenant = tenants()
    dirty = rows(2, description="Mail fan@example.org or call +385 91 234 5678.")
    outcome = load(tenant, make_csv(dirty))
    assert outcome.pii == {"EMAIL": 2, "PHONE": 2}
    stored = query(
        "SELECT DISTINCT i.description FROM catalogue_items i "
        "JOIN tenants t ON t.id = i.tenant_id WHERE t.slug = %s",
        tenant,
    )
    assert stored == [("Mail [EMAIL] or call [PHONE].",)]
    assert load(tenant, make_csv(dirty)).stats.writes == 0


def test_backfill_rescrubs_rows_stored_before_a_rule_existed(tenants):
    tenant = tenants()
    load(tenant, make_csv(rows(3)))
    # Simulate a row stored before the email rule existed.
    with psycopg.connect(DSN) as conn:
        conn.execute(
            "UPDATE catalogue_items SET description = 'Mail old@example.org' "
            "WHERE source_id = '1' AND tenant_id = (SELECT id FROM tenants WHERE slug = %s)",
            (tenant,),
        )

    async def backfill(conn: psycopg.AsyncConnection):
        tenant_id = await store.find_tenant(conn, tenant)
        async with conn.transaction():
            return await store.rescrub(conn, tenant_id)

    assert run(backfill) == (3, 1, {"EMAIL": 1})
    assert run(backfill) == (3, 0, {})


def test_cli_backfill_is_logged(tenants, capsys):
    tenant = tenants()
    load(tenant, make_csv(rows(3)))
    assert ingest_cli(["backfill", "--tenant", tenant]) == 0
    assert "3 rows checked, 0 rewritten" in capsys.readouterr().out
    logged = query(
        "SELECT r.kind, r.status, r.rows_total FROM ingest_runs r "
        "JOIN tenants t ON t.id = r.tenant_id WHERE t.slug = %s ORDER BY r.id DESC LIMIT 1",
        tenant,
    )
    assert logged == [("backfill", "backfilled", 3)]


def test_sync_survives_a_source_the_database_rejects(tenants, tmp_path: Path, capsys, monkeypatch):
    good, bad = tenants(), tenants()
    good_path, bad_path = tmp_path / "good.csv", tmp_path / "bad.csv"
    good_path.write_bytes(make_csv(rows(2)))
    bad_path.write_bytes(make_csv(rows(2)))
    assert ingest_cli(["load", "--tenant", good, "--csv", str(good_path)]) == 0
    assert ingest_cli(["load", "--tenant", bad, "--csv", str(bad_path)]) == 0

    # Make the database reject one source after validation passed.
    real_upsert = store.upsert_rows
    bad_id = run(lambda conn: store.find_tenant(conn, bad))

    async def failing_upsert(conn, tenant_id, *args, **kwargs):
        if tenant_id == bad_id:
            await conn.execute("SELECT 1 / 0")
        return await real_upsert(conn, tenant_id, *args, **kwargs)

    monkeypatch.setattr(store, "upsert_rows", failing_upsert)
    bad_path.write_bytes(make_csv(rows(10)))
    good_path.write_bytes(make_csv(rows(3)))
    capsys.readouterr()
    assert ingest_cli(["sync"]) == 1
    assert "FAILED" in capsys.readouterr().err
    assert len(snapshot(good)) == 3
    assert len(snapshot(bad)) == 2
    last = query(
        "SELECT r.status FROM ingest_runs r JOIN tenants t ON t.id = r.tenant_id "
        "WHERE t.slug = %s ORDER BY r.id DESC LIMIT 1",
        bad,
    )
    assert last == [("failed",)]


def test_cli_load_sync_and_failed_source(tenants, tmp_path: Path, capsys):
    tenant = tenants()
    path = tmp_path / "catalogue.csv"
    path.write_bytes(make_csv(rows(5)))
    base = ["load", "--tenant", tenant, "--csv", str(path)]

    assert ingest_cli([*base, "--dry-run"]) == 0
    assert snapshot(tenant) == []
    assert ingest_cli(["load", "--tenant", tenant, "--csv", str(path), "--dry-run"]) == 0
    assert ingest_cli(base) == 0
    assert len(snapshot(tenant)) == 5

    path.write_bytes(make_csv(rows(6)))
    assert ingest_cli(["sync", "--tenant", tenant]) == 0
    assert len(snapshot(tenant)) == 6

    path.write_bytes(make_csv(rows(6, kind="podcast")))
    assert ingest_cli(["sync", "--tenant", tenant]) == 1
    assert "REJECTED" in capsys.readouterr().out
    assert len(snapshot(tenant)) == 6

    path.unlink()
    assert ingest_cli(["sync", "--tenant", tenant]) == 1
    assert "FAILED" in capsys.readouterr().err
    statuses = query(
        "SELECT r.status FROM ingest_runs r JOIN tenants t ON t.id = r.tenant_id "
        "WHERE t.slug = %s ORDER BY r.id",
        tenant,
    )
    assert [status for (status,) in statuses] == ["loaded", "loaded", "rejected", "failed"]
