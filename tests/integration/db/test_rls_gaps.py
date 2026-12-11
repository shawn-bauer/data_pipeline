"""What the startup check treats as a gap in row-level security, on the real Postgres (WU6).

A table with ``required_tags`` is safe only with forced RLS and exactly the one policy that
``kras_protect`` installs. A view is a way around RLS unless it runs with the caller's rights
(``security_invoker``). Each test builds its objects as the owner and drops them again.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest

from kras.db.migrations.roles import APP_ROLE, RoleError, set_app_login
from kras.db.session import (
    AccessContext,
    UnsafeConnectionError,
    fetch_role_facts,
    request_transaction,
)
from tests.integration.db.conftest import RESTRICTED, Db, owner_kwargs

pytestmark = pytest.mark.integration

COLUMNS = "(id text, required_tags text[])"


def gaps(db: Db) -> tuple[str, ...]:
    """The gaps the startup check sees (the query does not depend on who asks)."""
    return fetch_role_facts(db.owner).rls_gaps


@contextmanager
def objects(db: Db, create: list[str], drop: list[str]) -> Iterator[None]:
    """Run ``create`` as the owner; always run ``drop`` afterwards."""
    try:
        for statement in create:
            db.owner.execute(statement)
        yield
    finally:
        for statement in drop:
            db.owner.execute(statement)


def table_with_protect(name: str) -> list[str]:
    return [
        f"CREATE TABLE {name} {COLUMNS}",
        f"SELECT kras_protect('{name}'::regclass)",
    ]


# ---- M1: policies on a required_tags table ------------------------------------------------------


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "extra",
    [
        "CREATE POLICY it_wide ON it_extra FOR SELECT TO kras_app USING (true)",
        "CREATE POLICY it_wide ON it_extra USING (true)",
        "CREATE POLICY it_wide ON it_extra FOR SELECT TO PUBLIC USING (true)",
        "CREATE POLICY it_wide ON it_extra AS RESTRICTIVE FOR SELECT USING (true)",
        "CREATE POLICY it_ins ON it_extra FOR INSERT TO kras_app WITH CHECK (true)",
    ],
    ids=["select", "all", "public", "restrictive", "insert"],
)
def test_a_second_policy_on_a_protected_table_is_a_gap(db: Db, extra: str) -> None:
    with objects(db, table_with_protect("it_extra"), ["DROP TABLE IF EXISTS it_extra"]):
        assert gaps(db) == ()
        db.owner.execute(extra)
        assert gaps(db) == ("public.it_extra",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_extra"):
            db.app()
    assert gaps(db) == ()


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "policy",
    [
        "FOR SELECT TO kras_app USING (true)",
        "FOR ALL TO kras_app USING (true)",
        "AS RESTRICTIVE FOR SELECT TO kras_app USING (true)",
        "FOR SELECT TO PUBLIC USING (cardinality(required_tags) > 0 "
        "AND required_tags <@ (SELECT public.kras_session_tags()))",
        "FOR SELECT TO kras_app USING (required_tags <@ (SELECT public.kras_session_tags()))",
        "FOR SELECT TO kras_app USING (cardinality(required_tags) > 0 "
        "AND required_tags && (SELECT public.kras_session_tags()))",
    ],
    ids=["true", "all", "restrictive", "public-role", "no-cardinality", "overlap"],
)
def test_a_hand_written_kras_read_that_is_not_the_installed_one_is_a_gap(
    db: Db, policy: str
) -> None:
    create = [
        f"CREATE TABLE it_hand {COLUMNS}",
        "ALTER TABLE it_hand ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE it_hand FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY kras_read ON it_hand {policy}",
    ]
    with objects(db, create, ["DROP TABLE IF EXISTS it_hand"]):
        assert gaps(db) == ("public.it_hand",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_hand"):
            db.app()
    assert gaps(db) == ()


INSTALLED_USING = (
    "USING (cardinality(required_tags) > 0 "
    "AND required_tags <@ (SELECT public.kras_session_tags()))"
)


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "policy",
    [
        f"kras_read FOR ALL TO kras_app {INSTALLED_USING}",
        f"kras_read AS RESTRICTIVE FOR SELECT TO kras_app {INSTALLED_USING}",
        f"kras_other FOR SELECT TO kras_app {INSTALLED_USING}",
    ],
    ids=["all-commands", "restrictive", "other-name"],
)
def test_the_installed_expression_in_another_policy_shape_is_a_gap(
    db: Db, policy: str
) -> None:
    """Each variant differs from what kras_protect installs in exactly one respect."""
    create = [
        f"CREATE TABLE it_shape {COLUMNS}",
        "ALTER TABLE it_shape ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE it_shape FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY {policy.split(' ', 1)[0]} ON it_shape {policy.split(' ', 1)[1]}",
    ]
    with objects(db, create, ["DROP TABLE IF EXISTS it_shape"]):
        assert gaps(db) == ("public.it_shape",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_shape"):
            db.app()
    assert gaps(db) == ()


# traces: AC-1.6.2
def test_the_exact_installed_policy_written_by_hand_is_not_a_gap(db: Db) -> None:
    """The control for the test above: the same text with the installed shape is clean."""
    create = [
        f"CREATE TABLE it_shape_ok {COLUMNS}",
        "ALTER TABLE it_shape_ok ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE it_shape_ok FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY kras_read ON it_shape_ok FOR SELECT TO kras_app {INSTALLED_USING}",
    ]
    with objects(db, create, ["DROP TABLE IF EXISTS it_shape_ok"]):
        assert gaps(db) == ()


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "setup",
    [
        ["CREATE POLICY it_p ON it_nt FOR SELECT TO kras_app USING (true)"],
        [
            "ALTER TABLE it_nt ENABLE ROW LEVEL SECURITY",
            "CREATE POLICY it_p ON it_nt FOR SELECT TO kras_app USING (true)",
        ],
        ["ALTER TABLE it_nt ENABLE ROW LEVEL SECURITY"],
    ],
    ids=["policy-rls-off", "policy-enabled-not-forced", "enabled-not-forced-no-policy"],
)
def test_a_table_without_required_tags_with_rls_or_policies_not_enabled_and_forced_is_a_gap(
    db: Db, setup: list[str]
) -> None:
    create = ["CREATE TABLE it_nt (id text)", *setup]
    with objects(db, create, ["DROP TABLE IF EXISTS it_nt"]):
        assert gaps(db) == ("public.it_nt",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_nt"):
            db.app()
    assert gaps(db) == ()


# traces: AC-1.6.2
def test_a_table_without_required_tags_and_without_rls_is_not_a_gap(db: Db) -> None:
    with objects(db, ["CREATE TABLE it_plain (id text)"], ["DROP TABLE it_plain"]):
        assert gaps(db) == ()


# traces: AC-1.6.2
def test_the_policy_that_kras_protect_installs_is_the_expected_one(db: Db) -> None:
    """Protect twice (the second call replaces the policy) and the table stays clean."""
    with objects(db, table_with_protect("it_clean"), ["DROP TABLE IF EXISTS it_clean"]):
        db.owner.execute("SELECT kras_protect('it_clean'::regclass)")
        assert gaps(db) == ()
        db.app().close()


# ---- M2: views ----------------------------------------------------------------------------------


def view_over_restricted(name: str, options: str = "") -> list[str]:
    return [
        f"CREATE VIEW {name} {options} AS SELECT id, required_tags FROM {RESTRICTED}",
        f"GRANT SELECT ON {name} TO {APP_ROLE}",
    ]


# traces: AC-1.6.2
def test_a_definer_view_over_a_protected_table_is_a_gap_and_it_leaks(db: Db) -> None:
    app = db.app()  # opened first: the startup check is what the view must trip
    try:
        with objects(
            db, view_over_restricted("it_v_def"), ["DROP VIEW IF EXISTS it_v_def"]
        ):
            # the hazard: the view runs as its owner, a superuser, and hands out every row
            leaked = app.execute("SELECT count(*) FROM it_v_def").fetchone()
            assert leaked == (5,)
            assert gaps(db) == ("public.it_v_def",)
            with pytest.raises(UnsafeConnectionError, match=r"public\.it_v_def\b"):
                db.app()
    finally:
        app.close()
    assert gaps(db) == ()


# traces: AC-1.6.2
@pytest.mark.parametrize("flag", ["true", "on"])
def test_a_security_invoker_view_is_not_a_gap_and_rls_still_applies(
    db: Db, flag: str
) -> None:
    create = view_over_restricted("it_v_inv", f"WITH (security_invoker={flag})")
    with objects(db, create, ["DROP VIEW IF EXISTS it_v_inv"]):
        assert gaps(db) == ()
        app = db.app()
        try:
            query = "SELECT id FROM it_v_inv ORDER BY id"
            with request_transaction(app, AccessContext(groups=("grp-a",))):
                assert [r[0] for r in app.execute(query).fetchall()] == ["g-a"]
            assert app.execute(query).fetchall() == []  # no settings, no rows
        finally:
            app.close()


# traces: AC-1.6.2
@pytest.mark.parametrize("flag", ["false", "off", "0"])
def test_a_view_with_security_invoker_switched_off_is_a_gap(db: Db, flag: str) -> None:
    create = view_over_restricted("it_v_off", f"WITH (security_invoker={flag})")
    with objects(db, create, ["DROP VIEW IF EXISTS it_v_off"]):
        assert gaps(db) == ("public.it_v_off",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_v_off\b"):
            db.app()
    assert gaps(db) == ()


# traces: AC-1.6.2
@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (
            [
                "ALTER TABLE it_v_src2 ENABLE ROW LEVEL SECURITY",
                "ALTER TABLE it_v_src2 FORCE ROW LEVEL SECURITY",
                "CREATE POLICY it_p ON it_v_src2 FOR SELECT TO kras_app USING (true)",
            ],
            ("public.it_v_def2",),
        ),
        (
            [
                "ALTER TABLE it_v_src2 ENABLE ROW LEVEL SECURITY",
                "ALTER TABLE it_v_src2 FORCE ROW LEVEL SECURITY",
            ],
            ("public.it_v_def2",),
        ),
        (
            ["CREATE POLICY it_p ON it_v_src2 FOR SELECT TO kras_app USING (true)"],
            ("public.it_v_def2", "public.it_v_src2"),
        ),
    ],
    ids=["forced-with-policy", "forced-no-policy", "policy-without-rls"],
)
def test_a_definer_view_over_a_table_with_rls_but_no_required_tags_is_a_gap(
    db: Db, setup: list[str], expected: tuple[str, ...]
) -> None:
    """RLS is what the view bypasses, whether or not the table carries required_tags."""
    create = [
        "CREATE TABLE it_v_src2 (id text)",
        *setup,
        "CREATE VIEW it_v_def2 AS SELECT id FROM it_v_src2",
    ]
    drop = ["DROP VIEW IF EXISTS it_v_def2", "DROP TABLE IF EXISTS it_v_src2"]
    with objects(db, create, drop):
        assert gaps(db) == expected
    assert gaps(db) == ()


# traces: AC-1.6.2
def test_a_definer_view_over_an_invoker_view_is_a_gap(db: Db) -> None:
    create = [
        *view_over_restricted("it_v_inner", "WITH (security_invoker=true)"),
        "CREATE VIEW it_v_outer AS SELECT id FROM it_v_inner",
    ]
    drop = ["DROP VIEW IF EXISTS it_v_outer", "DROP VIEW IF EXISTS it_v_inner"]
    with objects(db, create, drop):
        assert gaps(db) == ("public.it_v_outer",)


# traces: AC-1.6.2
def test_a_view_with_a_required_tags_column_is_a_gap_unless_it_is_an_invoker_view(
    db: Db,
) -> None:
    create = [
        "CREATE TABLE it_v_src (id text, tags text[])",
        "CREATE VIEW it_v_cols AS SELECT id, tags AS required_tags FROM it_v_src",
    ]
    drop = ["DROP VIEW IF EXISTS it_v_cols", "DROP TABLE IF EXISTS it_v_src"]
    with objects(db, create, drop):
        assert gaps(db) == ("public.it_v_cols",)
        db.owner.execute("ALTER VIEW it_v_cols SET (security_invoker = true)")
        assert gaps(db) == ()


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "columns", ["id, required_tags", "id"], ids=["tags", "no-tags"]
)
def test_a_materialized_view_over_a_protected_table_is_always_a_gap(
    db: Db, columns: str
) -> None:
    create = [f"CREATE MATERIALIZED VIEW it_mv AS SELECT {columns} FROM {RESTRICTED}"]
    with objects(db, create, ["DROP MATERIALIZED VIEW IF EXISTS it_mv"]):
        assert gaps(db) == ("public.it_mv",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_mv\b"):
            db.app()
    assert gaps(db) == ()


# traces: AC-1.2.4
def test_a_view_over_the_terminology_tables_is_not_a_gap(db: Db) -> None:
    create = [
        "CREATE VIEW it_v_terms AS SELECT count(*) AS n FROM concept",
        f"GRANT SELECT ON it_v_terms TO {APP_ROLE}",
    ]
    with objects(db, create, ["DROP VIEW IF EXISTS it_v_terms"]):
        assert gaps(db) == ()
        app = db.app()
        try:
            assert app.execute("SELECT n FROM it_v_terms").fetchone() is not None
        finally:
            app.close()


# ---- L2: partitions -----------------------------------------------------------------------------


# traces: AC-1.6.2
def test_a_partition_that_was_not_passed_to_kras_protect_is_a_gap(db: Db) -> None:
    create = [
        f"CREATE TABLE it_part {COLUMNS} PARTITION BY LIST (id)",
        "CREATE TABLE it_part_a PARTITION OF it_part FOR VALUES IN ('a')",
        "SELECT kras_protect('it_part'::regclass)",
    ]
    drop = ["DROP TABLE IF EXISTS it_part"]  # drops the partition with it
    with objects(db, create, drop):
        assert gaps(db) == ("public.it_part_a",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_part_a"):
            db.app()
        db.owner.execute("SELECT kras_protect('it_part_a'::regclass)")
        assert gaps(db) == ()
        db.app().close()


# traces: AC-1.6.2
def test_an_unprotected_partitioned_parent_is_a_gap_even_when_its_partition_is_protected(
    db: Db,
) -> None:
    create = [
        f"CREATE TABLE it_pp {COLUMNS} PARTITION BY LIST (id)",
        "CREATE TABLE it_pp_a PARTITION OF it_pp FOR VALUES IN ('a')",
        "SELECT kras_protect('it_pp_a'::regclass)",
    ]
    with objects(db, create, ["DROP TABLE IF EXISTS it_pp"]):
        assert gaps(db) == ("public.it_pp",)
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_pp\b"):
            db.app()
        db.owner.execute("SELECT kras_protect('it_pp'::regclass)")
        assert gaps(db) == ()
    assert gaps(db) == ()


# ---- L3: schema qualification -------------------------------------------------------------------

TRAP_ROWS = "INSERT INTO {t} VALUES ('g-a', '{{grp-a}}'), ('g-b', '{{grp-b}}')"


# traces: AC-1.6.2
def test_the_functions_ignore_a_look_alike_in_a_schema_named_after_the_owner(
    db: Db,
) -> None:
    """The owner's default search_path is ``"$user", public``, so a schema named ``kras`` comes
    first. It holds a ``kras_session_tags`` that returns every tag. A policy written without
    schema qualification binds to it (the control table); the one ``kras_protect`` installs does
    not (the protected table)."""
    # opened before the trap exists: the startup check is not what is tested
    app = db.app()
    create = [
        "CREATE SCHEMA kras",
        "CREATE FUNCTION kras.kras_session_tags() RETURNS text[] LANGUAGE sql STABLE "
        "AS $$ SELECT ARRAY['grp-a', 'grp-b', 'grp-c'] $$",
        f"GRANT USAGE ON SCHEMA kras TO {APP_ROLE}",
        f"CREATE TABLE public.it_trap_control {COLUMNS}",
        f"CREATE TABLE public.it_trap_protected {COLUMNS}",
        TRAP_ROWS.format(t="public.it_trap_control"),
        TRAP_ROWS.format(t="public.it_trap_protected"),
        f"GRANT SELECT ON public.it_trap_control, public.it_trap_protected TO {APP_ROLE}",
        "ALTER TABLE public.it_trap_control ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.it_trap_control FORCE ROW LEVEL SECURITY",
        # unqualified on purpose: resolved through the owner's search_path when it is created
        f"CREATE POLICY kras_read ON public.it_trap_control FOR SELECT TO {APP_ROLE} "
        "USING (cardinality(required_tags) > 0 AND required_tags <@ (SELECT kras_session_tags()))",
        "SELECT kras_protect('public.it_trap_protected'::regclass)",
    ]
    drop = [
        "DROP TABLE IF EXISTS public.it_trap_control, public.it_trap_protected",
        "DROP SCHEMA IF EXISTS kras CASCADE",
    ]
    try:
        with objects(db, create, drop):
            ctx = AccessContext(groups=("grp-a",))
            with request_transaction(app, ctx):
                control = app.execute(
                    "SELECT id FROM public.it_trap_control ORDER BY id"
                ).fetchall()
                protected = app.execute(
                    "SELECT id FROM public.it_trap_protected ORDER BY id"
                ).fetchall()
            # the trap works when unqualified, and does not touch kras_protect
            assert [r[0] for r in control] == ["g-a", "g-b"]
            assert [r[0] for r in protected] == ["g-a"]
    finally:
        app.close()


# ---- L4: set_app_login needs autocommit ---------------------------------------------------------


# traces: AC-1.6.2
def test_set_app_login_refuses_a_connection_that_is_not_in_autocommit_mode(
    db: Db,
) -> None:
    with psycopg.connect(autocommit=False, **owner_kwargs(db.stack)) as conn:
        with pytest.raises(RoleError, match="autocommit"):
            # the same password, so a missed refusal changes nothing
            set_app_login(conn, db.app_password)
        conn.rollback()
    db.app().close()
