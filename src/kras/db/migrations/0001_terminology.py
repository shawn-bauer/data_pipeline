"""Terminology service tables (WU17, design Track B: "Postgres tables in the pilot").

One row set per (vocabulary, version): a load is never updated in place, a new release is a new
version, so a pinned version always returns what it returned before (AC-11.5.1).
"""

SQL = """
CREATE TABLE vocabulary_load (
    vocab text NOT NULL,
    version text NOT NULL,
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    bronze_key text,
    concept_count integer NOT NULL CHECK (concept_count >= 0),
    PRIMARY KEY (vocab, version)
);

CREATE TABLE concept (
    vocab text NOT NULL,
    version text NOT NULL,
    concept_id text NOT NULL,
    entity_type text NOT NULL,
    preferred_name text NOT NULL,
    species_taxid integer,
    obsolete boolean NOT NULL DEFAULT false,
    replaced_by text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (vocab, version, concept_id),
    FOREIGN KEY (vocab, version) REFERENCES vocabulary_load (vocab, version)
);
CREATE INDEX concept_by_id ON concept (concept_id);

CREATE TABLE concept_synonym (
    vocab text NOT NULL,
    version text NOT NULL,
    concept_id text NOT NULL,
    synonym text NOT NULL,
    scope text NOT NULL CHECK (scope IN ('exact', 'related', 'broad', 'narrow')),
    PRIMARY KEY (vocab, version, concept_id, synonym),
    FOREIGN KEY (vocab, version, concept_id) REFERENCES concept (vocab, version, concept_id)
);
CREATE INDEX concept_synonym_by_text ON concept_synonym (lower(synonym));

CREATE TABLE concept_parent (
    vocab text NOT NULL,
    version text NOT NULL,
    concept_id text NOT NULL,
    parent_id text NOT NULL,
    PRIMARY KEY (vocab, version, concept_id, parent_id),
    FOREIGN KEY (vocab, version, concept_id) REFERENCES concept (vocab, version, concept_id),
    FOREIGN KEY (vocab, version, parent_id) REFERENCES concept (vocab, version, concept_id)
);
CREATE INDEX concept_parent_by_parent ON concept_parent (parent_id);

CREATE TABLE concept_xref (
    vocab text NOT NULL,
    version text NOT NULL,
    concept_id text NOT NULL,
    xref_db text NOT NULL,
    xref_id text NOT NULL,
    xref_qualifier text NOT NULL DEFAULT '',
    PRIMARY KEY (vocab, version, concept_id, xref_db, xref_id, xref_qualifier),
    FOREIGN KEY (vocab, version, concept_id) REFERENCES concept (vocab, version, concept_id)
);
CREATE INDEX concept_xref_by_ref ON concept_xref (xref_db, xref_id);

CREATE TABLE ortholog_edge (
    vocab text NOT NULL,
    version text NOT NULL,
    concept_id text NOT NULL,
    human_gene_id text NOT NULL,
    PRIMARY KEY (vocab, version, concept_id, human_gene_id),
    FOREIGN KEY (vocab, version, concept_id) REFERENCES concept (vocab, version, concept_id)
);
CREATE INDEX ortholog_edge_by_human ON ortholog_edge (human_gene_id);

-- Surface forms that name two or more distinct primary IDs. They stay out of the context-free
-- synonym file; entity linking reads them to choose by context. Derived data: one set per
-- combination of pinned vocabulary versions and synonym overrides (set_id).
CREATE TABLE ambiguity_set (
    set_id text PRIMARY KEY CHECK (set_id ~ '^[0-9a-f]{16}$')
);

CREATE TABLE ambiguous_form (
    set_id text NOT NULL REFERENCES ambiguity_set (set_id),
    form text NOT NULL,
    candidate_id text NOT NULL,
    source_id text NOT NULL,
    vocab text NOT NULL,
    vocab_version text NOT NULL,
    species_taxid integer,
    PRIMARY KEY (set_id, form, candidate_id, source_id)
);
"""
