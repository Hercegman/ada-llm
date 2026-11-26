-- Phase 3: tokens spent per tenant, day and model. Feeds the daily tenant budget.

CREATE TABLE token_usage (
    tenant_id     bigint NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    day           date NOT NULL,
    model         text NOT NULL,
    requests      integer NOT NULL DEFAULT 0,
    input_tokens  bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, day, model)
);
