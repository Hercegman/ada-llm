-- Phase 7: API keys, audit log and row-level security (RLS).
--
-- RLS makes Postgres itself filter rows by tenant. Even a query that forgets its
-- WHERE tenant_id clause cannot return another tenant's rows, because the request
-- path connects as the restricted role ada_app and every table has a policy.
-- Admin jobs (migrate, ingest, index) connect as the owner, which RLS does not limit.

CREATE TABLE api_keys (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id    bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    name         text NOT NULL,
    -- First characters of the key, to recognise it in listings. Not a secret.
    prefix       text NOT NULL,
    -- SHA-256 of the key. The key itself is shown once and never stored.
    key_hash     text NOT NULL UNIQUE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);

CREATE TABLE audit_log (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id     bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    at            timestamptz NOT NULL DEFAULT now(),
    key_id        bigint,
    action        text NOT NULL,   -- chat, search, mcp:<tool>
    detail        text NOT NULL,   -- the question or query, PII scrubbed
    outcome       text NOT NULL DEFAULT 'started',
    model         text,
    input_tokens  integer NOT NULL DEFAULT 0,
    output_tokens integer NOT NULL DEFAULT 0,
    request_id    text,
    trace_id      text
);

CREATE INDEX audit_log_tenant_at ON audit_log (tenant_id, at DESC);

-- Roles are shared by every database in the cluster, so this may already exist.
DO $$
BEGIN
    CREATE ROLE ada_app NOLOGIN;
EXCEPTION WHEN duplicate_object THEN
    NULL;
END
$$;

GRANT USAGE ON SCHEMA public TO ada_app;
GRANT SELECT ON tenants, catalogue_items, catalogue_chunks TO ada_app;
GRANT SELECT, INSERT, UPDATE ON token_usage TO ada_app;
GRANT SELECT, INSERT ON audit_log TO ada_app;
GRANT UPDATE (outcome, model, input_tokens, output_tokens, trace_id) ON audit_log TO ada_app;
-- api_keys is deliberately not granted. Keys are checked through ada_resolve_key only.

-- The tenant of the current connection, set by the application after authentication.
CREATE FUNCTION ada_current_tenant() RETURNS bigint
LANGUAGE sql STABLE
AS $$ SELECT nullif(current_setting('app.tenant_id', true), '')::bigint $$;

-- Look up a key by its hash without giving the request role access to the table.
-- SECURITY DEFINER runs the function with the privileges of its owner.
CREATE FUNCTION ada_resolve_key(hash text)
RETURNS TABLE (key_id bigint, tenant_id bigint, slug text)
LANGUAGE sql SECURITY DEFINER SET search_path = public
AS $$
    WITH found AS (
        SELECT k.id, k.tenant_id, t.slug
        FROM api_keys k JOIN tenants t ON t.id = k.tenant_id
        WHERE k.key_hash = hash AND k.revoked_at IS NULL
    ), touched AS (
        UPDATE api_keys SET last_used_at = now()
        WHERE id IN (SELECT id FROM found)
          AND (last_used_at IS NULL OR last_used_at < now() - interval '1 minute')
    )
    SELECT id, tenant_id, slug FROM found
$$;

REVOKE ALL ON FUNCTION ada_resolve_key(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ada_resolve_key(text) TO ada_app;

ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE catalogue_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE catalogue_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE token_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON tenants TO ada_app
    USING (id = ada_current_tenant());
CREATE POLICY tenant_isolation ON catalogue_items TO ada_app
    USING (tenant_id = ada_current_tenant());
CREATE POLICY tenant_isolation ON catalogue_chunks TO ada_app
    USING (tenant_id = ada_current_tenant());
CREATE POLICY tenant_isolation ON token_usage TO ada_app
    USING (tenant_id = ada_current_tenant()) WITH CHECK (tenant_id = ada_current_tenant());
CREATE POLICY tenant_isolation ON audit_log TO ada_app
    USING (tenant_id = ada_current_tenant()) WITH CHECK (tenant_id = ada_current_tenant());
