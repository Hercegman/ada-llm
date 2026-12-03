-- Phase 9: enriched media. Stage artifacts live on disk (see docs/MEDIA.md);
-- these tables hold what the request path reads: titles, chapters, transcript
-- and scene documents for search.

CREATE TABLE media_assets (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id   bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    source_id   text NOT NULL,
    title       text NOT NULL,
    language    text NOT NULL,
    duration_s  double precision NOT NULL,
    summary     text NOT NULL DEFAULT '',
    keywords    text[] NOT NULL DEFAULT '{}',
    page_url    text NOT NULL,
    license     text NOT NULL,
    attribution text NOT NULL,
    sha256      text NOT NULL,
    -- Cache keys of the stages the rows were built from, for traceability.
    stage_keys  jsonb NOT NULL DEFAULT '{}',
    indexed_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, source_id)
);

CREATE TABLE media_chapters (
    asset_id  bigint NOT NULL REFERENCES media_assets (id) ON DELETE CASCADE,
    tenant_id bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    idx       integer NOT NULL,
    start_s   double precision NOT NULL,
    end_s     double precision NOT NULL,
    title     text NOT NULL,
    summary   text NOT NULL,
    PRIMARY KEY (asset_id, idx)
);

CREATE TABLE media_segments (
    asset_id  bigint NOT NULL REFERENCES media_assets (id) ON DELETE CASCADE,
    tenant_id bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    idx       integer NOT NULL,
    start_s   double precision NOT NULL,
    end_s     double precision NOT NULL,
    text      text NOT NULL,
    PRIMARY KEY (asset_id, idx)
);

CREATE TABLE media_scenes (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    asset_id        bigint NOT NULL REFERENCES media_assets (id) ON DELETE CASCADE,
    tenant_id       bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    idx             integer NOT NULL,
    start_s         double precision NOT NULL,
    end_s           double precision NOT NULL,
    chapter         text NOT NULL DEFAULT '',
    body            text NOT NULL,
    embedding_model text NOT NULL,
    embedding       vector(384) NOT NULL,
    -- 'simple' does no stemming, so it works for any language. Croatian has no
    -- built-in Postgres stemmer; the multilingual embedding carries the meaning.
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED,
    UNIQUE (asset_id, embedding_model, idx)
);

CREATE INDEX media_scenes_embedding ON media_scenes USING hnsw (embedding vector_cosine_ops);
CREATE INDEX media_scenes_tsv ON media_scenes USING gin (tsv);
CREATE INDEX media_scenes_scope ON media_scenes (tenant_id, embedding_model);

GRANT SELECT ON media_assets, media_chapters, media_segments, media_scenes TO ada_app;

ALTER TABLE media_assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE media_chapters ENABLE ROW LEVEL SECURITY;
ALTER TABLE media_segments ENABLE ROW LEVEL SECURITY;
ALTER TABLE media_scenes ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON media_assets TO ada_app
    USING (tenant_id = ada_current_tenant());
CREATE POLICY tenant_isolation ON media_chapters TO ada_app
    USING (tenant_id = ada_current_tenant());
CREATE POLICY tenant_isolation ON media_segments TO ada_app
    USING (tenant_id = ada_current_tenant());
CREATE POLICY tenant_isolation ON media_scenes TO ada_app
    USING (tenant_id = ada_current_tenant());
