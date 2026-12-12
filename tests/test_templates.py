from __future__ import annotations

from pathlib import Path

import pytest

from fovea.settings.layers import SettingsContext, load_context, load_yaml_with_lines
from fovea.settings.resolve import resolve, validate_context
from fovea.ui.templates import TemplateSyntaxError, TemplateValue, render_line


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{cost}", "$4.10"),
        ("{cost.number}", "4.10"),
        ("{cost.number<?|unknown}", "4.10"),
        ("{ticket|none}", "none"),
        ("{ticket|}", "NA"),
        ("{ticket|none | pending (draft)}", "none | pending (draft)"),
        ("{ticket}", ""),
        ("{cost|ignored}", "$4.10"),
        ("{cost.unknown|custom}", "custom"),
        ("before( PR {ticket}) after", "before after"),
        ("before( Cost {cost}( / PR {ticket})) after", "before Cost $4.10 after"),
        ("before( optional (PR {ticket})) after", "before after"),
        ("(PR {ticket|none})", "PR none"),
        ("(static)", "static"),
        ("{count}", "0"),
    ],
)
def test_template_syntax(template: str, expected: str) -> None:
    values = {
        "cost": TemplateValue("$4.10"),
        "cost.number": TemplateValue("4.10"),
        "count": TemplateValue("0"),
    }
    assert render_line(template, values) == expected


def test_hidden_fields_preserve_visible_whitespace_values() -> None:
    values = {"indent": TemplateValue("  ")}
    assert render_line("{indent}{missing}goal", values) == "  goal"
    assert render_line("{missing}{item|  }", {}) == "  "


@pytest.mark.parametrize(
    ("value", "template", "expected"),
    [
        (TemplateValue("$4.10"), "{cost}", "$4.10"),
        (TemplateValue("$4.10", quality="estimated"), "{cost}", "~$4.10"),
        (TemplateValue("$4.10", quality="lower_bound"), "{cost}", "≥$4.10 (incomplete)"),
        (TemplateValue("$4.10", stale=True), "{cost|missing}", "$4.10 (stale)"),
        (TemplateValue("$4.10", quality="estimated", stale=True), "{cost}", "~$4.10 (stale)"),
        (TemplateValue(None, unavailable="$NA"), "{cost}", "$NA"),
        (TemplateValue(None, unavailable="$NA"), "{cost|}", "NA"),
        (TemplateValue(None, unavailable="$NA"), "{cost|missing}", "missing"),
        (TemplateValue(None), "(Cost {cost})", ""),
    ],
)
def test_uncertain_values(value: TemplateValue, template: str, expected: str) -> None:
    assert render_line(template, {"cost": value}) == expected


@pytest.mark.parametrize(
    ("value", "template", "width", "expected"),
    [
        (TemplateValue("$4.10", quality="estimated"), "{cost>}", 5, "~….10"),
        (TemplateValue("$4.10", stale=True), "{cost<}", 10, "$… (stale)"),
        (TemplateValue("$4.10", quality="lower_bound"), "{cost<}", 16, "≥$… (incomplete)"),
    ],
)
def test_fitting_keeps_uncertainty_markers(
    value: TemplateValue, template: str, width: int, expected: str
) -> None:
    assert render_line(template, {"cost": value}, width=width) == expected


@pytest.mark.parametrize(
    ("template", "width", "expected"),
    [
        ("{goal<}", None, "design workflow"),
        ("{goal<}", 7, "design…"),
        ("{goal>}", 9, "…workflow"),
        ("{goal<}{location>}", 19, "design workflow…123"),
        ("{goal<?}", 1, "…"),
        ("{goal<}", 0, ""),
        (["{goal<}", "{path?}"], 7, "… | 123"),
        (["{goal<}", "{path?}"], 6, "…"),
        (["x", "file {path?}", "{label?}"], 8, "x"),
        (["x", "file {path?}", "{label?}"], 12, "x | file 123"),
        ("{label}( / {path?})", 3, "ok"),
        ("{label}: {path}", 6, "ok: 12"),
        ("{label}( / ({path?}))", 3, "ok"),
        ("{label} {path?} rest", 7, "ok rest"),
        ("{ticket?} {location?} {label}", 2, "ok"),
        ("{ticket} {missing} {label}", None, "ok"),
        ("  {label}  {path}  ", None, "  ok  123  "),
        (["start", "PR {ticket}", "{label}"], None, "start | ok"),
        ([], 0, ""),
    ],
)
def test_fitting_and_separator_cleanup(
    template: str | list[str], width: int | None, expected: str
) -> None:
    values = {
        "goal": TemplateValue("design workflow"),
        "path": TemplateValue("123"),
        "location": TemplateValue("abcdef123"),
        "label": TemplateValue("ok"),
    }
    assert render_line(template, values, separator=" | ", width=width) == expected


def test_fitting_uses_supplied_measurement() -> None:
    def measure(text: str) -> int:
        return sum(2 if char == "界" else 1 for char in text)

    values = {"goal": TemplateValue("界界界"), "label": TemplateValue("界")}
    assert render_line("{goal<}", values, width=3, measure=measure) == "界…"
    assert render_line("{goal}", values, width=3, measure=measure) == "界"
    assert render_line("{label<}", values, width=1, measure=measure) == "…"


@pytest.mark.parametrize(("template", "expected"), [("{word}", "لا"), ("{word<}", "لا…")])
def test_fitting_supports_nonmonotonic_measurements(template: str, expected: str) -> None:
    widths = {"": 0, "ل": 3, "لا": 2, "لاx": 4, "…": 1, "ل…": 3, "لا…": 2}
    assert render_line(template, {"word": TemplateValue("لاx")}, width=2, measure=widths.__getitem__) == expected


@pytest.mark.parametrize(("template", "expected"), [("{goal<}", "界" * 39 + "…"), ("{goal}", "界" * 40)])
def test_fitting_measures_long_values_with_a_bounded_search(template: str, expected: str) -> None:
    calls = 0

    def measure(text: str) -> int:
        nonlocal calls
        calls += 1
        return sum(2 if char == "界" else 1 for char in text)

    assert render_line(
        template, {"goal": TemplateValue("界" * 8000)}, width=80, measure=measure, measure_is_monotonic=True
    ) == expected
    assert calls <= 20


@pytest.mark.parametrize(
    ("template", "position"),
    [("x{goal?<}", 2), ("{goal<>}", 1), ("{goal", 1), ("x (group", 3), ("x)", 2), ("x}", 2)],
)
def test_malformed_templates_report_position(template: str, position: int) -> None:
    with pytest.raises(TemplateSyntaxError, match=rf"position {position}\b"):
        render_line(template, {})


def test_render_line_from_resolved_settings(tmp_path: Path) -> None:
    config = tmp_path / "fovea" / "config.yaml"
    config.parent.mkdir()
    config.write_text(
        'ui:\n  templates:\n    list: ["{ticket?}", "{goal<}"]\n  width:\n    list: 5\n',
        encoding="utf-8",
    )
    context = load_context(worktree=tmp_path, xdg_config_home=tmp_path)

    assert validate_context(context) == ()
    assert render_line(
        resolve("ui.templates.list", context),
        {"goal": TemplateValue("browse issues")},
        width=resolve("ui.width.list", context),
    ) == "brow…"


def test_render_line_rejects_resolved_screen_mapping() -> None:
    layer = load_yaml_with_lines(
        'ui:\n  templates:\n    statusline: {separator: " | ", lines: [["{goal}"]]}\n',
        "config.yaml",
        "U",
    )
    context = SettingsContext((layer,))

    assert validate_context(context) == ()
    template = resolve("ui.templates.statusline", context)
    assert isinstance(template, dict)
    with pytest.raises(TypeError, match="template must be a string or a sequence of strings"):
        render_line(template, {})


@pytest.mark.parametrize("entries", ["123", '"{unclosed", 123'])
def test_render_line_rejects_non_string_entries_from_resolved_settings(entries: str) -> None:
    layer = load_yaml_with_lines(f"ui:\n  templates:\n    list: [{entries}]\n", "config.yaml", "U")
    context = SettingsContext((layer,))

    assert validate_context(context) == ()
    with pytest.raises(TypeError, match="template must be a string or a sequence of strings"):
        render_line(resolve("ui.templates.list", context), {})
