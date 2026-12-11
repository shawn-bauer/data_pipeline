"""The startup check on the application's Postgres connection (WU6, AC-1.6.2)."""

from __future__ import annotations

from dataclasses import replace

from kras.startup.checks import PostgresRoleFacts, check_postgres_app_connection

GOOD = PostgresRoleFacts(
    role="kras_app",
    superuser=False,
    bypass_rls=False,
    owned_objects=(),
    ssl_in_use=True,
    rls_gaps=(),
    privileged_memberships=(),
)


# traces: AC-1.6.2
def test_a_non_owner_non_superuser_role_over_tls_passes() -> None:
    result = check_postgres_app_connection(GOOD)
    assert result.ok and result.problems == ()
    assert result.check == "postgres-app-role"


# traces: AC-1.6.2
def test_a_superuser_connection_is_refused() -> None:
    result = check_postgres_app_connection(replace(GOOD, role="kras", superuser=True))
    assert not result.ok
    assert result.problems == ("connected as superuser 'kras'",)


# traces: AC-1.6.2
def test_a_role_with_bypassrls_is_refused() -> None:
    result = check_postgres_app_connection(replace(GOOD, bypass_rls=True))
    assert result.problems == ("role 'kras_app' has BYPASSRLS",)


# traces: AC-1.6.2
def test_an_owner_is_refused_and_the_objects_are_named() -> None:
    result = check_postgres_app_connection(
        replace(GOOD, owned_objects=("table public.concept", "database kras"))
    )
    assert not result.ok
    assert result.problems == (
        "role 'kras_app' owns or can become the owner of: table public.concept, database kras",
    )


# traces: AC-1.6.2
def test_a_long_owner_list_is_cut_short() -> None:
    owned = tuple(f"table public.t{i}" for i in range(12))
    (problem,) = check_postgres_app_connection(
        replace(GOOD, owned_objects=owned)
    ).problems
    assert "table public.t0" in problem and "and 7 more" in problem
    assert "table public.t11" not in problem


# traces: AC-1.6.2
def test_exactly_five_owned_objects_are_all_shown_with_no_remainder() -> None:
    owned = tuple(f"table public.t{i}" for i in range(5))
    (problem,) = check_postgres_app_connection(
        replace(GOOD, owned_objects=owned)
    ).problems
    assert problem.endswith("table public.t3, table public.t4")
    assert "more" not in problem


# traces: AC-1.6.2
def test_six_owned_objects_show_the_first_five_and_one_more() -> None:
    owned = tuple(f"table public.t{i}" for i in range(6))
    (problem,) = check_postgres_app_connection(
        replace(GOOD, owned_objects=owned)
    ).problems
    assert problem.endswith("table public.t3, table public.t4 and 1 more")
    assert "table public.t5" not in problem


# traces: AC-1.6.2
def test_a_table_without_forced_row_level_security_is_refused() -> None:
    result = check_postgres_app_connection(
        replace(GOOD, rls_gaps=("public.restricted_item",))
    )
    assert result.problems == (
        "row-level security is not enabled and forced, with the kras_read policy, on: "
        "public.restricted_item",
    )


# traces: AC-1.6.2
def test_a_role_that_can_become_a_bypassrls_or_superuser_role_is_refused() -> None:
    result = check_postgres_app_connection(
        replace(GOOD, privileged_memberships=("kras_it_bypass", "postgres"))
    )
    assert not result.ok
    assert result.problems == (
        "role 'kras_app' can switch to a superuser or BYPASSRLS role "
        "(SET ROLE): kras_it_bypass, postgres",
    )


# traces: AC-1.6.2
def test_a_connection_without_tls_is_refused() -> None:
    result = check_postgres_app_connection(replace(GOOD, ssl_in_use=False))
    assert result.problems == ("the Postgres connection does not use TLS",)


# traces: AC-1.6.2
def test_every_problem_is_reported_at_once() -> None:
    result = check_postgres_app_connection(
        PostgresRoleFacts(
            role="kras",
            superuser=True,
            bypass_rls=True,
            owned_objects=("database kras",),
            ssl_in_use=False,
            rls_gaps=("public.x",),
            privileged_memberships=("postgres",),
        )
    )
    assert len(result.problems) == 6
