"""Tests for surface naming transforms and token expansions (ADR-0006, E6)."""

from __future__ import annotations

from pathlib import Path

from fovea.contracts import NamingContext, TicketFact
from fovea.settings.layers import load_context
from fovea.ui.names import derive_key, format_text, surface_name


def test_format_text_forms_and_ascii_separation() -> None:
    assert format_text("Bootstrap ADR & SQL layers!", "kebab") == "bootstrap-adr-sql-layers"
    assert format_text("Bootstrap ADR & SQL layers!", "snake") == "bootstrap_adr_sql_layers"
    assert format_text("Bootstrap ADR & SQL layers!", "Title") == "Bootstrap ADR SQL Layers"
    assert format_text("Bootstrap ADR & SQL layers!", "words") == "bootstrap ADR SQL layers"
    assert format_text("Café résumé", "kebab") == "caf-r-sum"


def test_surface_names_single_ticket_and_chain(tmp_path: Path) -> None:
    settings_ctx = load_context(worktree=tmp_path, xdg_config_home=tmp_path / "xdg")
    naming_ctx = NamingContext(
        tickets=(
            TicketFact(provider="github", id="274"),
            TicketFact(provider="github", id="275"),
        ),
        slug="session workstream record lifecycles",
        type="feature",
        tags="[WIP]",
    )

    assert derive_key(naming_ctx, settings_ctx) == "Is274+(1)"
    assert surface_name("branch", naming_ctx, settings_ctx) == (
        "Is274+275-session-workstream-record-lifecycles"
    )
    assert surface_name("worktree", naming_ctx, settings_ctx) == (
        "Is274+275-session-workstream-record-lifecycles"
    )
    assert surface_name("session", naming_ctx, settings_ctx) == (
        "[WIP] Is274+(1) session workstream record lifecycles"
    )
    assert surface_name("pr", naming_ctx, settings_ctx) == (
        "Is274+(1): session workstream record lifecycles"
    )
    assert surface_name("commit", naming_ctx, settings_ctx) == (
        "session workstream record lifecycles"
    )


def test_custom_surface_templates_and_provider_tokens(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(
        "naming:\n"
        "  chain:\n"
        "    mode: first\n"
        "  branch:\n"
        "    form: kebab\n"
        "    template: '{type}/{provider:full}-{chain}-{desc}'\n"
        "  commit:\n"
        "    form: Title\n"
        "    template: '{key}: {desc}'\n",
        encoding="utf-8",
    )

    settings_ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "xdg")
    naming_ctx = NamingContext(
        tickets=(
            TicketFact(provider="shortcut", id="101"),
            TicketFact(provider="shortcut", id="102"),
        ),
        slug="fix billing export",
        type="bug",
    )

    assert surface_name("branch", naming_ctx, settings_ctx) == "bug/shortcut-101-fix-billing-export"
    # Worktree inherits custom branch template and replaces '/' with '-'
    assert surface_name("worktree", naming_ctx, settings_ctx) == "bug-shortcut-101-fix-billing-export"
    assert surface_name("commit", naming_ctx, settings_ctx) == "sc101: Fix Billing Export"


def _ctx(tmp_path: Path, config: str = ""):
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(config, encoding="utf-8")
    return load_context(worktree=wt, xdg_config_home=tmp_path / "xdg")


def _tickets(provider: str, *ids: str) -> NamingContext:
    return NamingContext(
        tickets=tuple(TicketFact(provider=provider, id=i) for i in ids), slug="do thing"
    )


def test_count_mode_is_default(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert derive_key(_tickets("github", "234"), ctx) == "Is234"
    assert derive_key(_tickets("github", "234", "235"), ctx) == "Is234+(1)"
    assert derive_key(_tickets("github", "234", "235", "255"), ctx) == "Is234+(2)"
    assert derive_key(_tickets("github", "1", "2", "3", "4", "5", "6"), ctx) == "Is1+(5)"


def test_each_chain_mode_via_setting(tmp_path: Path) -> None:
    naming_ctx = _tickets("github", "234", "235", "255")
    expected = {"count": "Is234+(2)", "all": "Is234+235+255", "first": "Is234", "last": "Is255"}
    for mode, key in expected.items():
        ctx = _ctx(tmp_path / mode, f"naming:\n  chain:\n    mode: {mode}\n")
        assert derive_key(naming_ctx, ctx) == key


def test_chain_token_option_overrides_mode(tmp_path: Path) -> None:
    naming_ctx = _tickets("github", "234", "235", "255")
    for opt, key in {"count": "Is234+(2)", "all": "Is234+235+255", "first": "Is234", "last": "Is255"}.items():
        ctx = _ctx(tmp_path / opt, f"naming:\n  key:\n    template: '{{provider}}{{chain:{opt}}}'\n  chain:\n    mode: last\n")
        assert derive_key(naming_ctx, ctx) == key


def test_branch_and_worktree_keep_full_chain_other_surfaces_count(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    naming_ctx = _tickets("github", "234", "235", "255")
    assert surface_name("branch", naming_ctx, ctx) == "Is234+235+255-do-thing"
    assert surface_name("worktree", naming_ctx, ctx) == "Is234+235+255-do-thing"
    assert surface_name("pr", naming_ctx, ctx) == "Is234+(2): do thing"
    assert surface_name("session", naming_ctx, ctx).startswith("Is234+(2) ")


def test_user_global_chain_mode_reaches_branch_and_surface_mode_overrides(tmp_path: Path) -> None:
    naming_ctx = _tickets("github", "234", "235", "255")
    first = _ctx(tmp_path / "a", "naming:\n  chain:\n    mode: first\n")
    assert surface_name("branch", naming_ctx, first) == "Is234-do-thing"
    assert surface_name("pr", naming_ctx, first) == "Is234: do thing"
    mixed = _ctx(tmp_path / "c", "naming:\n  chain:\n    mode: first\n  branch:\n    chain:\n      mode: last\n")
    assert surface_name("branch", naming_ctx, mixed) == "Is255-do-thing"
    assert surface_name("worktree", naming_ctx, mixed) == "Is255-do-thing"
    own = _ctx(tmp_path / "b", "naming:\n  worktree:\n    chain:\n      mode: first\n")
    assert surface_name("worktree", naming_ctx, own) == "Is234-do-thing"
    assert surface_name("branch", naming_ctx, own) == "Is234+235+255-do-thing"


def test_user_global_key_template_reaches_branch(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, "naming:\n  key:\n    template: '{provider}-{chain}'\n")
    naming_ctx = _tickets("github", "234", "235", "255")
    assert derive_key(naming_ctx, ctx, surface="branch") == "Is-234+235+255"
    assert derive_key(naming_ctx, ctx, surface="pr") == "Is-234+(2)"


def test_chain_count_option_in_surface_template_and_custom_separator(tmp_path: Path) -> None:
    config = (
        "naming:\n  key:\n    ticket_separator: '-'\n"
        "  branch:\n    key:\n      template: '{provider}{chain:count}'\n"
    )
    ctx = _ctx(tmp_path, config)
    naming_ctx = _tickets("github", "234", "235", "255")
    assert derive_key(naming_ctx, ctx, surface="branch") == "Is234-(2)"
    assert derive_key(naming_ctx, ctx, surface="pr") == "Is234-(2)"


def test_shortcut_prefix_default_and_override(tmp_path: Path) -> None:
    assert derive_key(_tickets("shortcut", "74618"), _ctx(tmp_path / "a")) == "sc74618"
    ctx = _ctx(tmp_path / "b", "naming:\n  provider:\n    shortcut:\n      brief: 'sc-'\n")
    assert derive_key(_tickets("shortcut", "74618"), ctx) == "sc-74618"


def test_surface_chain_mode_override_on_pr_leaves_session_count(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, "naming:\n  pr:\n    chain:\n      mode: first\n")
    naming_ctx = _tickets("github", "234", "235", "255")
    assert surface_name("pr", naming_ctx, ctx) == "Is234: do thing"
    assert surface_name("session", naming_ctx, ctx).startswith("Is234+(2) ")


def test_user_count_mode_reaches_branch_and_worktree(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, "naming:\n  chain:\n    mode: count\n")
    naming_ctx = _tickets("github", "234", "235", "255")
    assert surface_name("branch", naming_ctx, ctx) == "Is234+(2)-do-thing"
    assert surface_name("worktree", naming_ctx, ctx) == "Is234+(2)-do-thing"


def test_worktree_follows_branch_chain_mode(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, "naming:\n  branch:\n    chain:\n      mode: last\n")
    naming_ctx = _tickets("github", "234", "235", "255")
    assert surface_name("branch", naming_ctx, ctx) == "Is255-do-thing"
    assert surface_name("worktree", naming_ctx, ctx) == "Is255-do-thing"


def test_session_and_commit_chain_mode_overrides(tmp_path: Path) -> None:
    ctx = _ctx(
        tmp_path,
        "naming:\n  session:\n    chain:\n      mode: first\n  commit:\n    chain:\n      mode: all\n"
        "    template: '{key}: {desc}'\n",
    )
    naming_ctx = NamingContext(
        tickets=_tickets("github", "234", "235", "255").tickets, slug="do thing", tags="[WIP]"
    )
    assert surface_name("session", naming_ctx, ctx).startswith("[WIP] Is234 ")
    assert surface_name("commit", naming_ctx, ctx) == "Is234+235+255: do thing"
