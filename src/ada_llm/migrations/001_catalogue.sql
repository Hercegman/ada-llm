-- Phase 1: tenants, catalogue rows, registered sources and the ingest run log.

-- Also in db/init for the Compose database. Repeated here so any database works.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE tenants (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug       text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    name       text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE catalogue_sources (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id  bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    kind       text NOT NULL CHECK (kind IN ('csv', 'sheets')),
    location   text NOT NULL,
    -- True when the source is complete: its rows that are missing from it are deleted.
    prune      boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, kind, location)
);

CREATE TABLE catalogue_items (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id      bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    -- The source that last supplied the row. Prune and forget work per source.
    source_ref     bigint NOT NULL REFERENCES catalogue_sources (id) ON DELETE CASCADE,
    source_id      text NOT NULL,
    title          text NOT NULL,
    kind           text NOT NULL CHECK (kind IN ('movie', 'series')),
    genres         text[] NOT NULL DEFAULT '{}',
    description    text NOT NULL,
    language       text,
    release_year   integer,
    runtime_min    integer,
    provider       text,
    package        text NOT NULL,
    available_from date NOT NULL,
    available_to   date,
    source_url     text NOT NULL,
    -- Hash of the scrubbed row. Equal hash means the row is skipped on reload.
    content_hash   text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    -- The idempotency key: one row per tenant and source row.
    UNIQUE (tenant_id, source_id)
);

CREATE INDEX catalogue_items_source_ref ON catalogue_items (source_ref);

CREATE TABLE ingest_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id    bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    kind         text NOT NULL,
    location     text NOT NULL,
    status       text NOT NULL CHECK (status IN ('loaded', 'rejected', 'failed', 'backfilled')),
    rows_total   integer NOT NULL DEFAULT 0,
    inserted     integer NOT NULL DEFAULT 0,
    updated      integer NOT NULL DEFAULT 0,
    unchanged    integer NOT NULL DEFAULT 0,
    deleted      integer NOT NULL DEFAULT 0,
    problems     integer NOT NULL DEFAULT 0,
    pii_scrubbed integer NOT NULL DEFAULT 0,
    detail       text,
    started_at   timestamptz NOT NULL,
    finished_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ingest_runs_tenant_started ON ingest_runs (tenant_id, started_at DESC);
