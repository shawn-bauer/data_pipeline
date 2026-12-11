"""Application role, grants and the row-level-security helpers (WU6; AC-1.2.4, AC-1.6.2).

Runs as the owner role. The app role is created ``NOLOGIN`` with no privileges; its password is
set out of band (``kras.db.migrations.roles.set_app_login``), so no secret is in this file.

Grants: ``kras_app`` may read the terminology tables (public reference data, not restricted
content; the loaders run as the owner) and nothing else. Later migrations grant what their own
tables need, one table at a time; there are no default privileges.

Restricted tables carry ``required_tags text[]`` and are switched on with ``kras_protect``,
which enables *and forces* row-level security and installs the one read policy. A row is
visible only when it requires at least one tag and the request holds every tag it requires. The
policy reads the request's tags through ``(SELECT public.kras_session_tags())`` so Postgres
computes them once per query, not once per row.
A partitioned table needs ``kras_protect`` on the table and on every partition. The startup
check also refuses a table with any policy besides ``kras_read``, and a view over a protected
table unless it is a ``security_invoker`` view.
The request's tags come from the transaction-local settings ``kras.groups`` and
``kras.entitlements`` (comma-separated); unset, NULL or empty settings give no tags, so no rows.
"""

SQL = r"""
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'kras_app') THEN
        CREATE ROLE kras_app NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE
            NOREPLICATION NOINHERIT;
    ELSE
        ALTER ROLE kras_app NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION
            NOINHERIT;
    END IF;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO kras_app;

GRANT SELECT ON
    vocabulary_load, concept, concept_synonym, concept_parent, concept_xref,
    ortholog_edge, ambiguity_set, ambiguous_form
TO kras_app;

-- The request's tags: the union of both settings, without blanks. NULL and '' give '{}'.
CREATE FUNCTION public.kras_session_tags() RETURNS text[]
    LANGUAGE sql STABLE
    SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(array_agg(DISTINCT t ORDER BY t), '{}'::text[])
    FROM unnest(
        string_to_array(coalesce(current_setting('kras.groups', true), ''), ',')
        || string_to_array(coalesce(current_setting('kras.entitlements', true), ''), ',')
    ) AS t
    WHERE btrim(t) <> ''
$$;

-- Switch a table with a required_tags text[] column to forced row-level security. A table that
-- already carries a policy other than kras_read is refused: policies of the same command are
-- OR-ed, so a stray one could open the table. Default deny: no required tags (NULL or empty) or
-- no request tags means not readable.
-- Every partition must be passed to kras_protect as well as the partitioned table itself: a
-- policy on the parent does not cover a query that names a partition, and the startup check
-- flags a partition that was left out.
CREATE FUNCTION public.kras_protect(tbl regclass) RETURNS void
    LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = tbl AND attname = 'required_tags'
          AND atttypid = 'text[]'::regtype AND NOT attisdropped
    ) THEN
        RAISE EXCEPTION 'table % needs a required_tags text[] column', tbl;
    END IF;
    IF EXISTS (SELECT FROM pg_policy WHERE polrelid = tbl AND polname <> 'kras_read') THEN
        RAISE EXCEPTION 'table % has policies other than kras_read', tbl;
    END IF;
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format('DROP POLICY IF EXISTS kras_read ON %s', tbl);
    EXECUTE format(
        'CREATE POLICY kras_read ON %s FOR SELECT TO kras_app '
        'USING (cardinality(required_tags) > 0 '
        'AND required_tags <@ (SELECT public.kras_session_tags()))', tbl);
END
$$;

REVOKE ALL ON FUNCTION public.kras_protect(regclass) FROM PUBLIC;
"""
