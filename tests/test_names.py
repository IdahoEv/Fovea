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

    assert derive_key(naming_ctx, settings_ctx) == "Is274+275"
    assert surface_name("branch", naming_ctx, settings_ctx) == (
        "Is274+275-session-workstream-record-lifecycles"
    )
    assert surface_name("worktree", naming_ctx, settings_ctx) == (
        "Is274+275-session-workstream-record-lifecycles"
    )
    assert surface_name("session", naming_ctx, settings_ctx) == (
        "[WIP] Is274+275 session workstream record lifecycles"
    )
    assert surface_name("pr", naming_ctx, settings_ctx) == (
        "Is274+275: session workstream record lifecycles"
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
    assert surface_name("commit", naming_ctx, settings_ctx) == "sc-101: Fix Billing Export"
