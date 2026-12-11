"""Row-level security on the real Postgres of the stack, as the application role (WU6).

The restricted table (see conftest) holds five rows: two that need ``grp-a`` (one also needs the
``noncommercial-use`` entitlement), one that needs ``grp-b``, one with no required tags and one
with NULL tags. A user holds a row's tags only if every one of them is in the user's groups or
entitlements.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import psycopg
import pytest
from psycopg import errors, sql

from kras.db.migrations import discover
from kras.db.migrations.roles import APP_ROLE, set_app_login
from kras.db.session import (
    _ROLE_FACTS,
    AccessContext,
    UnsafeConnectionError,
    connect_app,
    fetch_role_facts,
    request_transaction,
)
from kras.startup.checks import check_postgres_app_connection
from tests.integration.db.conftest import (
    RESTRICTED,
    Db,
    create_login_role,
    owner_kwargs,
)

pytestmark = pytest.mark.integration
log = logging.getLogger(__name__)

QUERY = sql.SQL("SELECT id FROM {} ORDER BY id").format(sql.Identifier(RESTRICTED))


def visible(conn: psycopg.Connection[Any], ctx: AccessContext) -> list[str]:
    with request_transaction(conn, ctx):
        return [str(r[0]) for r in conn.execute(QUERY).fetchall()]


# traces: AC-1.6.2, AC-1.2.4
def test_a_query_without_session_variables_returns_zero_rows(
    app: psycopg.Connection[Any],
) -> None:
    assert app.execute(QUERY).fetchall() == []
    with app.transaction():  # a transaction alone, still no variables
        assert app.execute(QUERY).fetchall() == []


# traces: AC-1.6.2
@pytest.mark.parametrize("value", ["", None], ids=["empty", "null"])
def test_empty_and_null_settings_deny(
    app: psycopg.Connection[Any], value: str | None
) -> None:
    with app.transaction():
        app.execute("SELECT set_config('kras.groups', %s, true)", (value,))
        app.execute("SELECT set_config('kras.entitlements', %s, true)", (value,))
        assert app.execute(QUERY).fetchall() == []
        assert app.execute("SELECT kras_session_tags()").fetchone() == ([],)


# traces: AC-1.6.2
def test_blank_and_stray_commas_never_become_tags(
    app: psycopg.Connection[Any],
) -> None:
    with app.transaction():
        app.execute("SELECT set_config('kras.groups', ',, ,', true)")
        app.execute("SELECT set_config('kras.entitlements', NULL, true)")
        assert app.execute("SELECT kras_session_tags()").fetchone() == ([],)
        assert app.execute(QUERY).fetchall() == []


# traces: AC-1.2.4
@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (AccessContext(groups=("grp-a",)), ["g-a"]),
        (AccessContext(groups=("grp-a",), entitlements=("noncommercial-use",)), ["g-a", "g-a-nc"]),
        (AccessContext(groups=("grp-b",)), ["g-b"]),
        (AccessContext(groups=("grp-a", "grp-b")), ["g-a", "g-b"]),
        (AccessContext(entitlements=("noncommercial-use",)), []),  # an entitlement alone
        (AccessContext(groups=("grp-c",)), []),
    ],
    ids=["a", "a+nc", "b", "a+b", "nc-only", "unrelated"],
)  # fmt: skip
def test_a_user_sees_only_rows_whose_every_required_tag_they_hold(
    app: psycopg.Connection[Any], ctx: AccessContext, expected: list[str]
) -> None:
    assert visible(app, ctx) == expected


# traces: AC-1.2.4
def test_rows_without_required_tags_are_visible_to_nobody(
    app: psycopg.Connection[Any],
) -> None:
    everything = AccessContext(
        groups=("grp-a", "grp-b", "grp-c"), entitlements=("noncommercial-use",)
    )
    # not the rows with no tags or NULL tags
    assert visible(app, everything) == ["g-a", "g-a-nc", "g-b"]


# traces: AC-1.6.2
def test_the_settings_end_with_the_transaction(app: psycopg.Connection[Any]) -> None:
    assert visible(app, AccessContext(groups=("grp-a",))) == ["g-a"]
    assert app.execute(QUERY).fetchall() == []  # same connection, next request
    with app.transaction():
        assert app.execute("SELECT kras_session_tags()").fetchone() == ([],)


# traces: AC-1.6.2
def test_one_request_cannot_see_another_requests_settings(db: Db) -> None:
    first, second = db.app(), db.app()
    try:
        with request_transaction(first, AccessContext(groups=("grp-a",))):
            assert second.execute(QUERY).fetchall() == []
            assert [r[0] for r in first.execute(QUERY).fetchall()] == ["g-a"]
    finally:
        first.close()
        second.close()


# traces: AC-1.1.3, AC-1.2.4
def test_an_administrator_only_user_gets_zero_restricted_rows(
    app: psycopg.Connection[Any],
) -> None:
    """The Administrator role grants no tags: the user's groups are an admin group only (not a
    content tag), no entitlements. Every restricted row stays hidden, and also with no groups."""
    assert visible(app, AccessContext(groups=("kras-administrators",))) == []
    assert visible(app, AccessContext()) == []
    # Holding the admin group in addition to a content group adds nothing to what that group sees.
    both = AccessContext(groups=("kras-administrators", "grp-a"))
    assert visible(app, both) == ["g-a"]


# traces: AC-1.1.3
def test_the_administrator_only_user_cannot_work_around_the_policy(
    app: psycopg.Connection[Any],
) -> None:
    admin = AccessContext(groups=("kras-administrators",))
    with request_transaction(app, admin):
        for query in (
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(RESTRICTED)),
            sql.SQL(
                "SELECT count(*) FROM {} WHERE true OR required_tags IS NULL"
            ).format(sql.Identifier(RESTRICTED)),
        ):
            assert app.execute(query).fetchone() == (0,)
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(RESTRICTED)))
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("SELECT kras_protect('restricted_item'::regclass)")


# traces: AC-1.6.2
def test_the_app_role_is_not_owner_superuser_or_bypassrls(db: Db) -> None:
    attrs = db.owner.execute(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, "
        "rolcanlogin, rolinherit FROM pg_roles WHERE rolname = %s",
        (APP_ROLE,),
    ).fetchone()
    assert attrs == (False, False, False, False, False, True, False)
    owned = db.owner.execute(
        "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
        "WHERE r.rolname = %s",
        (APP_ROLE,),
    ).fetchone()
    assert owned == (0,)
    members = db.owner.execute(
        "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
        "WHERE r.rolname = %s",
        (APP_ROLE,),
    ).fetchone()
    assert members == (0,)


# traces: AC-1.6.2
def test_protected_tables_enable_and_force_row_level_security(db: Db) -> None:
    flags = db.owner.execute(
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
        (RESTRICTED,),
    ).fetchone()
    assert flags == (True, True)
    (policy,) = db.owner.execute(
        "SELECT polname, polcmd FROM pg_policy WHERE polrelid = %s::regclass",
        (RESTRICTED,),
    ).fetchall()
    assert policy == ("kras_read", "r")


# traces: AC-1.6.2
def test_force_row_level_security_binds_the_table_owner_too(db: Db) -> None:
    """The owner is not superuser here only in a role of its own: prove FORCE with a
    non-superuser owner, which is what the flag is for."""
    owner_role = "kras_it_forced_owner"
    create_login_role(db, owner_role, "NOBYPASSRLS")
    try:
        for forced in (False, True):
            table = sql.Identifier(f"it_owner_{'forced' if forced else 'plain'}")
            db.owner.execute(
                sql.SQL("CREATE TABLE {} (id text, required_tags text[])").format(table)
            )
            db.owner.execute(
                sql.SQL("ALTER TABLE {} OWNER TO {}").format(
                    table, sql.Identifier(owner_role)
                )
            )
            db.owner.execute(
                sql.SQL("INSERT INTO {} VALUES ('x', '{{a}}')").format(table)
            )
            db.owner.execute(
                sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(table)
            )
            if forced:
                db.owner.execute(
                    sql.SQL("ALTER TABLE {} FORCE ROW LEVEL SECURITY").format(table)
                )
            with psycopg.connect(
                autocommit=True,
                **{
                    **owner_kwargs(db.stack),
                    "user": owner_role,
                    "password": db.app_password,
                },
            ) as conn:
                count = conn.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(table)
                ).fetchone()
                # no policy at all: forced = default deny for the owner, unforced = owner exempt
                assert count == ((0,) if forced else (1,))
    finally:
        for name in ("it_owner_forced", "it_owner_plain"):
            db.owner.execute(
                sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(name))
            )
        db.owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(owner_role)))


# traces: AC-1.6.2
def test_the_startup_check_passes_for_the_app_role(
    app: psycopg.Connection[Any],
) -> None:
    facts = fetch_role_facts(app)
    assert facts.role == APP_ROLE
    assert (facts.superuser, facts.bypass_rls, facts.ssl_in_use) == (False, False, True)
    assert facts.owned_objects == () and facts.rls_gaps == ()
    assert check_postgres_app_connection(facts).ok


# traces: AC-1.6.2
def test_the_startup_check_refuses_the_owner_who_is_also_a_superuser(db: Db) -> None:
    facts = fetch_role_facts(db.owner)
    assert facts.superuser and facts.owned_objects
    assert any(o.startswith("table public.concept") for o in facts.owned_objects)
    assert "database kras" in facts.owned_objects
    assert not check_postgres_app_connection(facts).ok


# traces: AC-1.6.2
def test_connect_app_refuses_a_superuser_login(db: Db) -> None:
    with pytest.raises(UnsafeConnectionError, match="superuser 'kras'"):
        connect_app(
            host="localhost",
            hostaddr="127.0.0.1",
            port=db.stack.ports["postgres"],
            dbname="kras",
            user="kras",
            password=db.stack.env["POSTGRES_PASSWORD"],
            ca_file=db.stack.ca_file,
        )


# traces: AC-1.6.2
def test_connect_app_refuses_a_bypassrls_role_and_an_owner_role(db: Db) -> None:
    created: list[str] = []
    try:
        for name, attrs in (
            ("kras_it_bypass", "BYPASSRLS"),
            ("kras_it_owner", "NOBYPASSRLS"),
        ):
            create_login_role(db, name, attrs)
            created.append(name)
        db.owner.execute("CREATE TABLE it_owned (x int)")
        db.owner.execute("ALTER TABLE it_owned OWNER TO kras_it_owner")
        for name, message in (
            ("kras_it_bypass", "has BYPASSRLS"),
            (
                "kras_it_owner",
                r"owns or can become the owner of: table public\.it_owned",
            ),
        ):
            with pytest.raises(UnsafeConnectionError, match=message) as refused:
                db.app(user=name)
            # the refusal names the problem, never the connection's password
            assert db.app_password not in str(refused.value)
    finally:
        db.owner.execute("DROP TABLE IF EXISTS it_owned")
        for name in created:
            db.owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


# traces: AC-1.6.2
def test_the_startup_check_flags_a_table_whose_rls_is_not_forced(db: Db) -> None:
    db.owner.execute("CREATE TABLE it_unforced (id text, required_tags text[])")
    try:
        db.owner.execute("ALTER TABLE it_unforced ENABLE ROW LEVEL SECURITY")
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_unforced"):
            db.app()
    finally:
        db.owner.execute("DROP TABLE IF EXISTS it_unforced")
    db.app().close()  # and passes again once the table is gone


# traces: AC-1.6.2
def test_kras_protect_refuses_a_table_without_required_tags(db: Db) -> None:
    db.owner.execute("CREATE TABLE it_no_tags (id text)")
    try:
        with pytest.raises(errors.RaiseException, match="needs a required_tags"):
            db.owner.execute("SELECT kras_protect('it_no_tags'::regclass)")
    finally:
        db.owner.execute("DROP TABLE IF EXISTS it_no_tags")


# traces: AC-1.2.4
def test_terminology_is_readable_but_not_writable_by_the_app(
    app: psycopg.Connection[Any],
) -> None:
    """Terminology is reference data, not restricted content: no RLS, read-only grant."""
    for table in (
        "vocabulary_load", "concept", "concept_synonym", "concept_parent",
        "concept_xref", "ortholog_edge", "ambiguity_set", "ambiguous_form",
    ):  # fmt: skip
        row = app.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        ).fetchone()
        assert row is not None
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("DELETE FROM concept")
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("CREATE TABLE app_made (x int)")
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("SELECT count(*) FROM schema_migrations")


# traces: AC-1.6.2
@pytest.mark.parametrize("group_attr", ["BYPASSRLS", "SUPERUSER"])
@pytest.mark.parametrize("login_attr", ["INHERIT", "NOINHERIT"])
def test_connect_app_refuses_a_role_that_can_set_role_to_a_privileged_role(
    db: Db, group_attr: str, login_attr: str
) -> None:
    """Membership in a BYPASSRLS or superuser role lets the login ``SET ROLE`` out of RLS, with
    or without inheritance; the login's own flags are clean."""
    login, group = "kras_it_member", "kras_it_privileged_group"
    db.owner.execute(
        sql.SQL("CREATE ROLE {} NOLOGIN {}").format(
            sql.Identifier(group), sql.SQL(group_attr)
        )
    )
    try:
        create_login_role(db, login, f"NOBYPASSRLS {login_attr}")
        db.owner.execute(
            sql.SQL("GRANT {} TO {}").format(
                sql.Identifier(group), sql.Identifier(login)
            )
        )
        with pytest.raises(
            UnsafeConnectionError, match=rf"can switch to .*\(SET ROLE\): {group}"
        ) as refused:
            db.app(user=login)
        message = str(refused.value)
        assert "has BYPASSRLS" not in message  # it is the membership that counts
        assert db.app_password not in message
    finally:
        for role in (login, group):
            db.owner.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
            )
    db.app().close()  # the app role itself is unaffected


# traces: AC-1.6.2
def test_the_app_role_is_a_member_of_no_privileged_role(
    app: psycopg.Connection[Any],
) -> None:
    assert fetch_role_facts(app).privileged_memberships == ()


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "setup",
    [
        "",
        "ALTER TABLE {t} ENABLE ROW LEVEL SECURITY; ALTER TABLE {t} FORCE ROW LEVEL SECURITY",
        "ALTER TABLE {t} ENABLE ROW LEVEL SECURITY; ALTER TABLE {t} FORCE ROW LEVEL SECURITY; "
        "CREATE POLICY it_other ON {t} FOR SELECT TO kras_app USING (true)",
        "ALTER TABLE {t} ENABLE ROW LEVEL SECURITY; "
        "CREATE POLICY kras_read ON {t} FOR SELECT TO kras_app USING (true)",
    ],
    ids=["no-rls", "forced-no-policy", "forced-wrong-policy", "unforced"],
)
def test_the_startup_check_flags_a_required_tags_table_that_is_not_protected(
    db: Db, setup: str
) -> None:
    table = "it_unprotected"
    db.owner.execute(
        sql.SQL("CREATE TABLE {} (id text, required_tags text[])").format(
            sql.Identifier(table)
        )
    )
    try:
        for statement in filter(None, (s.strip() for s in setup.split(";"))):
            db.owner.execute(
                sql.SQL(statement.replace("{t}", "{}")).format(sql.Identifier(table))
            )
        with pytest.raises(UnsafeConnectionError, match=r"public\.it_unprotected"):
            db.app()
    finally:
        db.owner.execute("DROP TABLE IF EXISTS it_unprotected")
    db.app().close()


# traces: AC-1.6.2
def test_a_table_protected_by_kras_protect_is_not_a_gap(
    app: psycopg.Connection[Any],
) -> None:
    assert RESTRICTED not in " ".join(fetch_role_facts(app).rls_gaps)


# traces: AC-1.6.2
def test_kras_protect_refuses_a_table_that_already_has_another_policy(db: Db) -> None:
    db.owner.execute("CREATE TABLE it_other_policy (id text, required_tags text[])")
    try:
        db.owner.execute("CREATE POLICY it_wide ON it_other_policy USING (true)")
        with pytest.raises(
            errors.RaiseException, match="policies other than kras_read"
        ):
            db.owner.execute("SELECT kras_protect('it_other_policy'::regclass)")
        flags = db.owner.execute(
            "SELECT relrowsecurity FROM pg_class WHERE relname = 'it_other_policy'"
        ).fetchone()
        assert flags == (False,)  # nothing was switched on
        # once the stray policy is dropped, protecting works and the policy is replaceable
        db.owner.execute("DROP POLICY it_wide ON it_other_policy")
        db.owner.execute("SELECT kras_protect('it_other_policy'::regclass)")
        db.owner.execute("SELECT kras_protect('it_other_policy'::regclass)")
    finally:
        db.owner.execute("DROP TABLE IF EXISTS it_other_policy")


# traces: AC-1.6.2
def test_the_helper_functions_live_in_schema_public(db: Db) -> None:
    rows = db.owner.execute(
        "SELECT p.proname, n.nspname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE p.proname LIKE 'kras\\_%' ORDER BY 1"
    ).fetchall()
    assert rows == [
        ("kras_protect", "public"),
        ("kras_session_tags", "public"),
    ]


def _plan_nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    found = [node]
    for child in node.get("Plans", []):
        found.extend(_plan_nodes(child))
    return found


# traces: AC-1.6.2
def test_the_session_tags_are_computed_once_per_query_not_per_row(
    app: psycopg.Connection[Any],
) -> None:
    """EXPLAIN shows the tag list as an InitPlan, and no per-row filter calls the helpers."""
    with request_transaction(app, AccessContext(groups=("grp-a",))):
        row = app.execute(
            sql.SQL("EXPLAIN (VERBOSE, FORMAT JSON) SELECT id FROM {}").format(
                sql.Identifier(RESTRICTED)
            )
        ).fetchone()
    assert row is not None
    document = row[0] if isinstance(row[0], list) else json.loads(row[0])
    nodes = _plan_nodes(document[0]["Plan"])
    for n in nodes:
        log.info(
            "plan node: %s | %s | filter=%s | output=%s",
            n.get("Node Type"),
            n.get("Parent Relationship", "-"),
            n.get("Filter"),
            n.get("Output"),
        )
    assert any(n.get("Parent Relationship") == "InitPlan" for n in nodes)
    scans = [n for n in nodes if n.get("Relation Name") == RESTRICTED]
    assert scans
    for scan in scans:
        per_row = " ".join(
            str(scan.get(key, ""))
            for key in ("Filter", "Index Cond", "Recheck Cond", "One-Time Filter")
        )
        assert "kras_session_tags" not in per_row


# traces: AC-1.6.2
def test_a_password_with_quotes_backslash_dollars_and_non_ascii_logs_in(db: Db) -> None:
    tricky = 'o\'brien\\path $$ "quoted" café 日本 ok-1'
    assert len(tricky) >= 24
    set_app_login(db.owner, tricky)
    try:
        conn = db.app(password=tricky)  # verify-full TLS, plus the startup check
        try:
            assert conn.execute("SELECT current_user").fetchone() == (APP_ROLE,)
            assert fetch_role_facts(conn).ssl_in_use
        finally:
            conn.close()
        with pytest.raises(psycopg.OperationalError):  # the previous password is gone
            db.app()
    finally:
        set_app_login(db.owner, db.app_password)
    db.app().close()


# traces: AC-1.6.2
def test_set_app_login_resets_inheritance_and_other_drifted_attributes(db: Db) -> None:
    db.owner.execute(
        sql.SQL("ALTER ROLE {} INHERIT CREATEROLE").format(sql.Identifier(APP_ROLE))
    )
    try:
        set_app_login(db.owner, db.app_password)
        row = db.owner.execute(
            "SELECT rolinherit, rolcreaterole FROM pg_roles WHERE rolname = %s",
            (APP_ROLE,),
        ).fetchone()
        assert row == (False, False)
    finally:
        set_app_login(db.owner, db.app_password)


def _app_flags(db: Db) -> tuple[Any, ...] | None:
    return db.owner.execute(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (APP_ROLE,)
    ).fetchone()


# traces: AC-1.6.2
@pytest.mark.parametrize("attr", ["SUPERUSER", "BYPASSRLS"])
def test_set_app_login_clears_a_drifted_superuser_or_bypassrls(
    db: Db, attr: str
) -> None:
    db.owner.execute(sql.SQL("ALTER ROLE {} " + attr).format(sql.Identifier(APP_ROLE)))
    try:
        assert _app_flags(db) != (False, False)  # the drift is real
        set_app_login(db.owner, db.app_password)
        assert _app_flags(db) == (False, False)
    finally:
        set_app_login(db.owner, db.app_password)


# traces: AC-1.6.2
@pytest.mark.parametrize("attr", ["SUPERUSER", "BYPASSRLS"])
def test_the_role_migration_clears_a_drifted_superuser_or_bypassrls(
    db: Db, attr: str
) -> None:
    """Re-run the ELSE path of 0002 (the DO block; the rest of the file is not repeatable)."""
    (migration,) = [m for m in discover() if m.name == "app_role_rls"]
    do_block = migration.sql.split("$$;", 1)[0] + "$$"
    assert do_block.lstrip().startswith("DO $$") and "ELSE" in do_block
    db.owner.execute(sql.SQL("ALTER ROLE {} " + attr).format(sql.Identifier(APP_ROLE)))
    try:
        assert _app_flags(db) != (False, False)
        db.owner.execute(do_block)
        assert _app_flags(db) == (False, False)
    finally:
        set_app_login(db.owner, db.app_password)


# traces: AC-1.6.2
def test_set_app_login_leaves_no_secret_in_the_session(db: Db) -> None:
    set_app_login(db.owner, db.app_password)
    for name in ("kras.provision_secret", "kras.provision_role"):
        row = db.owner.execute("SELECT current_setting(%s, true)", (name,)).fetchone()
        assert row is not None and row[0] in (None, "")


# traces: AC-1.6.2
def test_the_helper_functions_pin_their_search_path(db: Db) -> None:
    rows = db.owner.execute(
        "SELECT proname, proconfig FROM pg_proc WHERE proname IN "
        "('kras_protect', 'kras_session_tags') ORDER BY 1"
    ).fetchall()
    assert rows == [
        ("kras_protect", ["search_path=pg_catalog, pg_temp"]),
        ("kras_session_tags", ["search_path=pg_catalog, pg_temp"]),
    ]


# traces: AC-1.6.2
def test_the_ssl_fact_is_true_over_tls_and_false_when_there_is_no_ssl_row(
    app: psycopg.Connection[Any],
) -> None:
    """The test stack accepts only TLS from the host (a plain-text connection is rejected by
    pg_hba.conf, and the local socket exists only inside the container), so a non-TLS session
    cannot be opened here. What can be reached is the fallback: with no ``pg_stat_ssl`` row for
    the backend the fact must be False (fail closed), not True."""
    row = app.execute(_ROLE_FACTS).fetchone()
    assert row is not None and row[3] is True
    blind = _ROLE_FACTS.replace("pid = pg_backend_pid()", "pid = 0")
    assert blind != _ROLE_FACTS
    row = app.execute(blind).fetchone()
    assert row is not None and row[3] is False


def _refused_message(db: Db, user: str) -> str:
    with pytest.raises(UnsafeConnectionError) as refused:
        db.app(user=user)
    message = str(refused.value)
    assert db.app_password not in message
    return message


# traces: AC-1.6.2
def test_a_login_that_owns_only_a_schema_is_refused_and_the_schema_is_named(
    db: Db,
) -> None:
    role = "kras_it_schema_owner"
    create_login_role(db, role, "NOBYPASSRLS")
    try:
        db.owner.execute(
            sql.SQL("CREATE SCHEMA it_s17 AUTHORIZATION {}").format(
                sql.Identifier(role)
            )
        )
        message = _refused_message(db, role)
        assert "owns or can become the owner of: schema it_s17" in message
    finally:
        db.owner.execute("DROP SCHEMA IF EXISTS it_s17")
        db.owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


# traces: AC-1.6.2
def test_a_noinherit_login_in_a_role_that_owns_a_table_is_refused_and_the_table_named(
    db: Db,
) -> None:
    """SET ROLE reaches the owning role even without inheritance, and the role is neither a
    superuser nor BYPASSRLS, so only the ownership check can catch it."""
    login, group = "kras_it_noinherit_login", "kras_it_table_owning_group"
    db.owner.execute(
        sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(
            sql.Identifier(group)
        )
    )
    try:
        create_login_role(db, login, "NOBYPASSRLS NOINHERIT")
        db.owner.execute("CREATE TABLE it_s18 (x int)")
        db.owner.execute(
            sql.SQL("ALTER TABLE it_s18 OWNER TO {}").format(sql.Identifier(group))
        )
        db.owner.execute(
            sql.SQL("GRANT {} TO {}").format(
                sql.Identifier(group), sql.Identifier(login)
            )
        )
        message = _refused_message(db, login)
        assert "owns or can become the owner of: table public.it_s18" in message
        assert "can switch to" not in message  # the group is not privileged
    finally:
        db.owner.execute("DROP TABLE IF EXISTS it_s18")
        for role in (login, group):
            db.owner.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
            )


# traces: AC-1.6.2
@pytest.mark.parametrize(
    ("create", "kind"),
    [
        ("CREATE VIEW it_s21 AS SELECT 1 AS x", "VIEW"),
        ("CREATE SEQUENCE it_s21", "SEQUENCE"),
    ],
    ids=["view", "sequence"],
)
def test_a_login_that_owns_only_a_view_or_sequence_is_refused(
    db: Db, create: str, kind: str
) -> None:
    role = "kras_it_view_owner"
    create_login_role(db, role, "NOBYPASSRLS")
    db.owner.execute(create)
    try:
        db.owner.execute(
            sql.SQL("ALTER {} it_s21 OWNER TO {}").format(
                sql.SQL(kind), sql.Identifier(role)
            )
        )
        assert "public.it_s21" in _refused_message(db, role)
    finally:
        db.owner.execute(sql.SQL("DROP {} IF EXISTS it_s21").format(sql.SQL(kind)))
        db.owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


# traces: AC-1.6.2
def test_a_role_with_its_own_bypassrls_is_not_also_reported_as_able_to_switch_to_itself(
    db: Db,
) -> None:
    role = "kras_it_own_bypass"
    create_login_role(db, role, "BYPASSRLS")
    try:
        with psycopg.connect(
            autocommit=True,
            **{
                **owner_kwargs(db.stack),
                "user": role,
                "password": db.app_password,
            },
        ) as conn:
            facts = fetch_role_facts(conn)
        assert facts.bypass_rls is True
        assert facts.privileged_memberships == ()
        message = _refused_message(db, role)
        assert "has BYPASSRLS" in message and "can switch to" not in message
    finally:
        db.owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
