-- Phase 8: catalogues uploaded through the API are stored as objects and
-- registered as a source of kind 'upload', so `sync` can reload them.

ALTER TABLE catalogue_sources DROP CONSTRAINT catalogue_sources_kind_check;
ALTER TABLE catalogue_sources
    ADD CONSTRAINT catalogue_sources_kind_check CHECK (kind IN ('csv', 'sheets', 'upload'));
