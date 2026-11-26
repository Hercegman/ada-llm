-- Phase 2: chunks with an embedding and a full-text vector.

CREATE TABLE catalogue_chunks (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id       bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    item_id         bigint NOT NULL REFERENCES catalogue_items (id) ON DELETE CASCADE,
    -- Several chunkings and models can live side by side, so they can be compared.
    strategy        text NOT NULL,
    embedding_model text NOT NULL,
    chunk_index     integer NOT NULL,
    -- content_hash of the item when the chunk was built. A mismatch means stale.
    item_hash       text NOT NULL,
    title           text NOT NULL,
    body            text NOT NULL,
    embedding       vector(384) NOT NULL,
    -- Postgres 18 makes generated columns VIRTUAL by default. An index needs STORED.
    tsv             tsvector GENERATED ALWAYS AS (
                        setweight(to_tsvector('english', title), 'A')
                        || setweight(to_tsvector('english', body), 'D')
                    ) STORED,
    UNIQUE (item_id, strategy, embedding_model, chunk_index)
);

-- Approximate nearest neighbour search by cosine distance.
CREATE INDEX catalogue_chunks_embedding ON catalogue_chunks
    USING hnsw (embedding vector_cosine_ops);
CREATE INDEX catalogue_chunks_tsv ON catalogue_chunks USING gin (tsv);
CREATE INDEX catalogue_chunks_scope ON catalogue_chunks (tenant_id, strategy, embedding_model);
