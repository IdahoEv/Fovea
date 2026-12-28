"""Tests for declarative cycle schema, precedence, and validation (ADR-0017)."""

from __future__ import annotations

import pytest

from fovea.settings import explain_key, load_yaml_with_lines, resolve, validate_context
from fovea.settings.cycles import (
    MAX_CYCLE_DEPTH,
    extract_review_names,
    is_cycle_key,
    validate_cycle,
)
from fovea.settings.layers import LayerData, SettingsContext, default_config_path


def _ctx(*layers: LayerData, base_repo_yaml: str | None = None) -> SettingsContext:
    default_layer = load_yaml_with_lines(
        default_config_path().read_text(encoding="utf-8"),
        str(default_config_path()),
        "D",
    )
    base_layer = (
        load_yaml_with_lines(base_repo_yaml, ".fovea/config.yaml (base branch)", "R_base")
        if base_repo_yaml is not None
        else None
    )
    return SettingsContext(layers=(default_layer, *layers), base_repo_layer=base_layer)


def _errors(ctx: SettingsContext) -> list[str]:
    return [i.message for i in validate_context(ctx) if i.severity == "error"]


def test_shipped_default_cycle_validates() -> None:
    ctx = _ctx()
    assert _errors(ctx) == []
    cycle = resolve("cycles.default", ctx)
    assert isinstance(cycle, list)
    assert cycle[0] == "plan"
    assert cycle[-1] == "stop"
    assert extract_review_names(cycle) == {"local", "github"}


def test_valid_elements_and_nested_blocks() -> None:
    yaml_text = """
cycles:
  default:
    - plan
    - stop
    - build
    - prompt: "Check design aesthetics"
    - run: "pytest -q"
    - open-pr
    - parallel:
        - review: local
        - review: github
    - triage
    - repair: {auto: major, else: defer}
  chain:
    - plan
    - stop
    - per_ticket:
        - build
        - loop:
            max_rounds: 1
            steps:
              - review: local
              - triage
              - repair: {auto: critical, else: ask}
    - open-pr
    - stop
  unattended:
    - plan
    - build
    - loop:
        max_rounds: 2
        steps:
          - review: local
          - triage
          - repair: {auto: all, else: ask}
    - open-pr
    - loop:
        max_rounds: 2
        steps:
          - review: github
          - triage
          - repair: {auto: none, else: defer}
"""
    u_layer = load_yaml_with_lines(yaml_text, "user.yaml", "U")
    assert _errors(_ctx(u_layer)) == []


def test_layer_precedence_u_and_p_beat_r() -> None:
    u_layer = load_yaml_with_lines(
        """
cycles:
  default:
    - plan
    - build
    - review: local
    - review: github
    - open-pr
""",
        "user.yaml",
        "U",
    )
    r_layer = load_yaml_with_lines(
        """
cycles:
  default:
    - build
  chain:
    - plan
    - per_ticket:
        - build
    - open-pr
""",
        "repo.yaml",
        "R",
    )
    p_layer = load_yaml_with_lines(
        """
cycles:
  default:
    - plan
    - stop
    - build
    - review: local
    - review: github
    - open-pr
""",
        "project.yaml",
        "P",
    )

    # U beats R for cycles.default; R applies to cycles.chain where neither U nor P sets it.
    ctx_ur = _ctx(u_layer, r_layer)
    assert _errors(ctx_ur) == []
    winner, overridden = explain_key("cycles.default", ctx_ur)
    assert winner is not None and winner.layer == "U"
    assert [p.layer for p in overridden] == ["R", "D"]
    chain_winner, _ = explain_key("cycles.chain", ctx_ur)
    assert chain_winner is not None and chain_winner.layer == "R"

    # P beats both U and R.
    ctx_urp = _ctx(u_layer, r_layer, p_layer)
    assert _errors(ctx_urp) == []
    winner_p, overridden_p = explain_key("cycles.default", ctx_urp)
    assert winner_p is not None and winner_p.layer == "P"
    assert [p.layer for p in overridden_p] == ["U", "R", "D"]

    # R beats D when neither U nor P sets cycles.default.
    ctx_r = _ctx(r_layer)
    winner_r, overridden_r = explain_key("cycles.default", ctx_r)
    assert winner_r is not None and winner_r.layer == "R"
    assert [p.layer for p in overridden_r] == ["D"]


def test_custom_steps_allowed_in_u_and_p_only() -> None:
    for step in ("run: echo hi", 'prompt: "hello"'):
        text = f"cycles:\n  default:\n    - plan\n    - {step}\n"
        assert _errors(_ctx(load_yaml_with_lines(text, "user.yaml", "U"))) == []
        assert _errors(_ctx(load_yaml_with_lines(text, "project.yaml", "P"))) == []
        r_errs = _errors(_ctx(load_yaml_with_lines(text, "repo.yaml", "R")))
        assert any("only allowed in layers U and P" in e for e in r_errs)


def test_cycles_rejected_in_layer_w() -> None:
    w_layer = load_yaml_with_lines("cycles:\n  default:\n    - plan\n", ".workstream.json", "W")
    errs = _errors(_ctx(w_layer))
    assert any("not allowed in layer W" in e for e in errs)


@pytest.mark.parametrize(
    ("bad_cycle", "fragment"),
    [
        ([], "non-empty list"),
        ("plan", "non-empty list"),
        (["bogus"], "unknown step"),
        ([{"review": "local", "triage": True}], "single-key mapping"),
        ([{"unknown": "x"}], "unknown step mapping"),
        ([{"review": ""}], "review name"),
        ([{"review": "bad name!"}], "review name"),
        ([{"review": "local\n"}], "review name"),
        ([{"repair": {"auto": "all"}}], "exactly keys auto and else"),
        ([{"repair": {"auto": "invalid", "else": "ask"}}], "auto must be one of"),
        ([{"repair": {"auto": "all", "else": "skip"}}], "else must be one of"),
        ([{"repair": {"auto": "all", "else": "ask", "extra": 1}}], "exactly keys auto and else"),
        ([{"run": "   "}], "non-empty string"),
        ([{"prompt": ""}], "non-empty string"),
        ([{"parallel": []}], "non-empty list"),
        ([{"parallel": ["build"]}], "not allowed inside parallel"),
        ([{"parallel": ["open-pr"]}], "not allowed inside parallel"),
        ([{"parallel": [{"repair": {"auto": "all", "else": "ask"}}]}], "not allowed inside parallel"),
        ([{"parallel": [{"loop": {"max_rounds": 1, "steps": ["build"]}}]}], "not allowed inside parallel"),
        ([{"parallel": [{"per_ticket": ["build"]}]}], "not allowed inside parallel"),
        ([{"loop": {"max_rounds": 0, "steps": ["triage"]}}], "integer >= 1"),
        ([{"loop": {"max_rounds": True, "steps": ["triage"]}}], "integer >= 1"),
        ([{"loop": {"max_rounds": 2, "steps": []}}], "non-empty list"),
        ([{"loop": {"max_rounds": 2}}], "exactly keys max_rounds and steps"),
        ([{"per_ticket": []}], "non-empty list"),
    ],
)
def test_invalid_cycles_rejected(bad_cycle: object, fragment: str) -> None:
    err = validate_cycle(bad_cycle, allow_custom=True)
    assert err is not None
    assert fragment in err


def test_required_review_omitted_from_cycle_rejected() -> None:
    r_layer = load_yaml_with_lines(
        """
reviews:
  local:
    required: true
cycles:
  default:
    - plan
    - build
    - open-pr
""",
        "repo.yaml",
        "R",
    )
    errs = _errors(_ctx(r_layer))
    assert any("cycles.default omits required review 'local'" in e for e in errs)


def test_base_branch_required_review_omitted_from_user_cycle_rejected() -> None:
    u_layer = load_yaml_with_lines(
        """
cycles:
  default:
    - plan
    - build
    - review: local
    - open-pr
""",
        "user.yaml",
        "U",
    )
    base_yaml = """
reviews:
  github:
    required: true
"""
    errs = _errors(_ctx(u_layer, base_repo_yaml=base_yaml))
    assert any("cycles.default omits required review 'github'" in e for e in errs)


def test_disabled_or_non_required_review_may_be_omitted() -> None:
    r_layer = load_yaml_with_lines(
        """
reviews:
  local:
    required: false
  github:
    required: false
  security:
    source: local
    reviewer: security
    enabled: false
cycles:
  default:
    - plan
    - build
    - open-pr
""",
        "repo.yaml",
        "R",
    )
    assert _errors(_ctx(r_layer)) == []


def test_default_rejects_custom_steps_without_opt_in() -> None:
    err = validate_cycle([{"run": "echo hi"}])
    assert err is not None
    assert "only allowed in layers U and P" in err
    assert validate_cycle([{"run": "echo hi"}], allow_custom=True) is None


def test_trailing_newline_rejected_in_cycle_key_and_review_name() -> None:
    assert is_cycle_key("cycles.default") is True
    assert is_cycle_key("cycles.default\n") is False
    assert is_cycle_key("cycles.chain\n") is False
    assert is_cycle_key("cycles.unattended\n") is False


def test_deeply_nested_cycle_rejected_without_recursion_error() -> None:
    nested: object = ["triage"]
    for _ in range(MAX_CYCLE_DEPTH + 5):
        nested = [{"loop": {"max_rounds": 1, "steps": nested}}]
    err = validate_cycle(nested)
    assert err is not None
    assert "maximum nesting depth" in err
    assert extract_review_names(nested) == set()


def test_mapping_valued_cycle_reports_cycle_error_not_unknown_keys() -> None:
    layer = load_yaml_with_lines("cycles:\n  default:\n    plan: true\n", "user.yaml", "U")
    errs = _errors(_ctx(layer))
    assert any("cycles.default" in e and "non-empty list" in e for e in errs)
    assert not any("unknown setting key" in e for e in errs)


def test_default_cycle_does_not_fail_for_custom_required_review() -> None:
    r_layer = load_yaml_with_lines(
        """
reviews:
  audit:
    source: local
    reviewer: security-audit
    required: true
""",
        "repo.yaml",
        "R",
    )
    assert _errors(_ctx(r_layer)) == []
