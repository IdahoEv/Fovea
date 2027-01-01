"""Review-bot provider modules: frontmatter contract, enabled selection, request dispatch, and scripts."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from fakes import install_fakes
from fovea import cli
from fovea.commands import prompt as prompt_cmd
from fovea.commands import review_bots
from fovea.contracts import AgentSessionFacts
from fovea.install import assets
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.settings.layers import load_context
from fovea.settings.resolve import resolve_all, validate_context

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS = ROOT / "assets" / "prompts" / "providers" / "bot"
ENV = LifecycleEnv()
PR = {"number": 7, "state": "OPEN", "url": "https://github.example/acme/widget/pull/7", "title": "t",
      "headRefOid": "", "mergedAt": None, "head": "Is7-add-widget", "base": "main", "body": "", "draft": False}

FIXTURE_BOT = """---
name: gemini
label: Gemini
authors:
  - gemini-code-assist[bot]
author_pattern: "^gemini-code-assist"
signoff_patterns:
  - "no issues found"
unavailable_patterns:
  - "quota exceeded"
request:
  method: pr_comment
  body: "@gemini review"
rounds:
  unit: review
  in_flight: push
---
# Review bot: Gemini Code Assist

## Request a review

Post `@gemini review` as a PR comment.

## Count rounds

One round per Gemini review.

## Signed off

No unresolved threads.

## Unavailable

Quota exhausted.

## Findings outside inline threads

None.

## Prompt tips

Reply once.
"""


@pytest.fixture
def gh(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "fake-bin"
    install_fakes(bin_dir)
    system = [p for p in ("/usr/bin", "/bin") if Path(p).is_dir()]
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), *system]))
    state = tmp_path / "gh-state.json"
    state.write_text(json.dumps({"prs": [PR], "comments": [], "reviewers": {}}), encoding="utf-8")
    monkeypatch.setenv("FAKE_GH_STATE", str(state))
    return state


def user_config(tmp_path: Path, text: str) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text, encoding="utf-8")


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def providers_payload(*names: str) -> str:
    payloads = [
        review_bots.parse_provider(name, (PROVIDERS / f"{name}.md").read_text(encoding="utf-8")).payload("request")
        for name in names
    ]
    return json.dumps(payloads)


def test_shipped_providers_declare_the_contract_fields() -> None:
    names = {path.stem for path in PROVIDERS.glob("*.md")}
    assert names == {"copilot", "coderabbit"}
    for name in sorted(names):
        provider = review_bots.parse_provider(name, (PROVIDERS / f"{name}.md").read_text(encoding="utf-8"))
        assert provider.name == name and provider.authors and provider.author_pattern
        assert provider.signoff_patterns and provider.unavailable_patterns
        assert provider.request_method in review_bots._REQUEST_METHODS
        assert provider.in_flight in review_bots._IN_FLIGHT_MODES
        assert "## Findings outside inline threads" in provider.text
        assert "## Prompt tips" in provider.text


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_shipped_provider_patterns_compile_in_jq() -> None:
    for path in sorted(PROVIDERS.glob("*.md")):
        provider = review_bots.parse_provider(path.stem, path.read_text(encoding="utf-8"))
        patterns = [provider.author_pattern, *provider.signoff_patterns, *provider.unavailable_patterns]
        for pattern in patterns:
            res = subprocess.run(
                ["jq", "-n", "--arg", "p", pattern, '"x" | test($p; "i")'],
                capture_output=True, text=True,
            )
            assert res.returncode == 0, (path.name, pattern, res.stderr)


def test_coderabbit_outside_diff_parsing_skips_resolved_blocks() -> None:
    text = (PROVIDERS / "coderabbit.md").read_text(encoding="utf-8")
    assert "Skip any inner block whose `<summary>` already starts with `[RESOLVED]`" in text
    assert "safe_path=$(printf '%s' \"{file_path}\" | sed 's/[\\/&]/\\\\&/g')" in text
    assert "<summary>[RESOLVED] ${safe_path} ({comment_num})<\\/summary>" in text


def test_no_bot_name_or_login_is_hardcoded_outside_providers() -> None:
    files = [
        ROOT / "assets" / "skills" / "github-review-procedure" / "github-review-poll.sh",
        ROOT / "assets" / "skills" / "github-review-procedure" / "SKILL.md",
        ROOT / "skills" / "github-review-comments" / "SKILL.md",
        ROOT / "skills" / "open-pr" / "SKILL.md",
        ROOT / "src" / "fovea" / "adapters" / "forge" / "github.py",
        ROOT / "src" / "fovea" / "commands" / "open_pr.py",
        ROOT / "src" / "fovea" / "commands" / "prompt.py",
        ROOT / "src" / "fovea" / "commands" / "request_review.py",
        ROOT / "src" / "fovea" / "commands" / "review_state.py",
        ROOT / "src" / "fovea" / "ui" / "review_rounds.py",
        ROOT / "src" / "fovea" / "adapters" / "forge" / "github_pr.py",
        ROOT / "assets" / "prompts" / "steps" / "review-github.md",
        ROOT / "assets" / "prompts" / "steps" / "repair-github.md",
    ]
    offenders = [
        str(path.relative_to(ROOT))
        for path in files
        if re.search(r"copilot|coderabbit", path.read_text(encoding="utf-8"), re.IGNORECASE)
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            'signoff_patterns:\n  - "approval recommended"\n  - "merge recommended"\n  - "no issues found"\n',
            "",
            "missing ['signoff_patterns']",
        ),
        ('author_pattern: "^[Cc]opilot"', 'author_pattern: "["', "invalid author_pattern"),
        ('  - "merge recommended"\n', '  - "["\n', "invalid signoff_patterns"),
        ('  - "no issues found"\n', '  - ""\n', "signoff_patterns must not contain empty strings"),
        ('unavailable_patterns:\n  - "job was not started because"\n',
         'unavailable_patterns:\n  - "("\n', "invalid unavailable_patterns"),
        ("rounds:\n", "trigger: request\nrounds:\n", "unknown ['trigger']"),
        ("method: reviewer", "method: pigeon", "request.method must be one of"),
    ],
)
def test_provider_frontmatter_is_validated(old: str, new: str, message: str) -> None:
    text = (PROVIDERS / "copilot.md").read_text(encoding="utf-8")
    assert old in text
    with pytest.raises(review_bots.ProviderError, match=re.escape(message)):
        review_bots.parse_provider("copilot", text.replace(old, new, 1))


def test_malformed_provider_module_fails_commands(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_root = assets.clone_root()
    root = tmp_path / "assets-root"
    shutil.copytree(real_root / "assets", root / "assets")
    broken = FIXTURE_BOT.replace('unavailable_patterns:\n  - "quota exceeded"\n', "")
    (root / "assets" / "prompts" / "providers" / "bot" / "gemini.md").write_text(broken, encoding="utf-8")
    monkeypatch.setattr(assets, "clone_root", lambda: root)
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: gemini\n")

    code, out, err = run(capsys, "review-bots", "--dir", str(worktree))
    assert code == 1 and "missing ['unavailable_patterns']" in err

    trigger_world(worktree)
    gh.write_text(json.dumps({"prs": [], "comments": [], "reviewers": {}}), encoding="utf-8")
    code, out, err = run(capsys, "open-pr", "--no-push", "--dir", str(worktree))
    assert code == 1 and "missing ['unavailable_patterns']" in err
    assert json.loads(gh.read_text())["prs"] == []

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))
    assert code == 1 and "missing ['unavailable_patterns']" in err


def test_unknown_configured_provider_fails_loudly(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: ghost\n")

    code, out, err = run(capsys, "review-bots", "--dir", str(worktree))

    assert code == 1 and "unknown review-bot provider 'ghost'" in err


def test_review_bots_outside_a_worktree_fails_cleanly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "review-bots", "--dir", str(tmp_path))

    assert code == 1 and "not inside a git worktree" in err


def test_request_review_uses_each_enabled_review_entry(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    enabled: false\n  rabbit:\n    source: github\n    reviewer: coderabbit\n")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 0, err
    assert "review_requested=coderabbit" in out
    assert json.loads(gh.read_text())["pr_comments"] == [{"pr": "7", "body": "@coderabbitai review"}]


def test_prompt_prints_settings_for_custom_github_review_entries(
    worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  rabbit:\n    source: github\n    reviewer: coderabbit\n    trigger: push\n    confirm_commits: false\n")
    ws = workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}],
        branch="Is7-add-widget", origin="ticket", env=ENV,
    )
    sid = str(
        session_lc.start(
            AgentSessionFacts(tool="claude", native_id="c-settings", cwd=str(worktree)),
            env=ENV,
            declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
        ).record["id"]
    )

    code, out, err = run(capsys, "prompt", "github-review-comments", "--session", sid, "--dir", str(worktree))

    assert code == 0, err
    assert "- `reviews.rabbit.reviewer`: coderabbit" in out
    assert "- `reviews.rabbit.trigger`: push" in out
    assert "- `reviews.rabbit.confirm_commits`: false" in out
    assert "- `reviews.local.max_rounds`" not in out
    assert "# Review bot: CodeRabbit" in out and "# Review bot: GitHub Copilot" in out


def test_open_pr_rejects_an_unconfigured_provider(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: coderabbit\n")
    gh.write_text(json.dumps({"prs": [], "comments": [], "reviewers": {}}), encoding="utf-8")
    trigger_world(worktree)

    code, out, err = run(capsys, "open-pr", "--no-push", "--review", "copilot", "--dir", str(worktree))

    assert code == 1 and "not enabled in reviews settings" in err
    assert json.loads(gh.read_text())["prs"] == []


def test_review_bots_command_lists_enabled_providers(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "review-bots", "--dir", str(worktree))
    assert code == 0, err
    assert json.loads(out) == [{
        "name": "copilot",
        "label": "Copilot",
        "authors": ["copilot", "Copilot", "copilot-pull-request-reviewer[bot]"],
        "author_pattern": "^[Cc]opilot",
        "signoff_patterns": ["approval recommended", "merge recommended", "no issues found"],
        "unavailable_patterns": ["job was not started because", "spending limit needs to be increased"],
        "request": {"method": "reviewer", "handle": "@copilot"},
        "rounds": {"unit": "review", "in_flight": "request"},
        "trigger": "request",
    }]

    user_config(tmp_path, "reviews:\n  github:\n    reviewer: coderabbit\n")
    code, out, err = run(capsys, "review-bots", "--dir", str(worktree))
    assert code == 0, err
    assert [p["name"] for p in json.loads(out)] == ["coderabbit"]
    assert json.loads(out)[0]["request"] == {"method": "pr_comment", "body": "@coderabbitai review"}

    user_config(tmp_path, "reviews:\n  github:\n    enabled: false\n")
    code, out, err = run(capsys, "review-bots", "--dir", str(worktree))
    assert code == 0 and json.loads(out) == []


def test_request_review_dispatches_each_providers_request_method(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: coderabbit\n")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 0, err
    assert "review_requested=coderabbit" in out
    state = json.loads(gh.read_text())
    assert state["reviewers"] == {}
    assert state["pr_comments"] == [{"pr": "7", "body": "@coderabbitai review"}]


def test_request_review_blocks_a_push_triggered_provider(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    trigger: push\n")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 1 and "reviews.github.trigger is push" in err
    assert json.loads(gh.read_text())["reviewers"] == {}


def test_request_review_blocks_an_open_triggered_provider(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    trigger: open\n")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 1 and "reviews.github.trigger is open" in err
    assert json.loads(gh.read_text())["reviewers"] == {}


def test_request_review_and_open_pr_block_a_provider_with_no_request_action(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_root = assets.clone_root()
    root = tmp_path / "assets-root"
    shutil.copytree(real_root / "assets", root / "assets")
    none_bot = FIXTURE_BOT.replace(
        "request:\n  method: pr_comment\n  body: \"@gemini review\"",
        "request:\n  method: none",
    )
    (root / "assets" / "prompts" / "providers" / "bot" / "gemini.md").write_text(none_bot, encoding="utf-8")
    monkeypatch.setattr(assets, "clone_root", lambda: root)
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: gemini\n")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 1 and "no enabled review provider has a request action" in err
    assert json.loads(gh.read_text())["reviewers"] == {}

    trigger_world(worktree)
    gh.write_text(json.dumps({"prs": [], "comments": [], "reviewers": {}}), encoding="utf-8")
    code, out, err = run(capsys, "open-pr", "--no-push", "--review", "gemini", "--dir", str(worktree))

    assert code == 1 and "has no request action" in err
    assert json.loads(gh.read_text())["prs"] == []

    user_config(tmp_path, "reviews:\n  audit:\n    source: github\n    reviewer: copilot\n    request: false\n"
                         "  github:\n    reviewer: gemini\n    trigger: open\n")
    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 1
    assert "reviews.audit.request is false" in err and "reviews.github.trigger is open" in err
    assert "blocked:  is" not in err


def test_request_review_prefers_a_request_eligible_duplicate_provider_entry(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(
        tmp_path,
        "reviews:\n  alpha:\n    source: github\n    reviewer: copilot\n    trigger: push\n"
        "  github:\n    trigger: request\n",
    )

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 0, err
    assert "review_requested=copilot" in out
    assert json.loads(gh.read_text())["reviewers"] == {"7": ["@copilot"]}


def test_third_bot_needs_only_a_provider_module_and_config(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_root = assets.clone_root()
    root = tmp_path / "assets-root"
    shutil.copytree(real_root / "assets", root / "assets")
    (root / "assets" / "prompts" / "providers" / "bot" / "gemini.md").write_text(FIXTURE_BOT, encoding="utf-8")
    monkeypatch.setattr(assets, "clone_root", lambda: root)
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: gemini\n")

    code, out, err = run(capsys, "review-bots", "--dir", str(worktree))
    assert code == 0, err
    assert [p["name"] for p in json.loads(out)] == ["gemini"]

    ws = workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}],
        branch="Is7-add-widget", origin="ticket", env=ENV,
    )
    sid = str(
        session_lc.start(
            AgentSessionFacts(tool="claude", native_id="c-gemini", cwd=str(worktree)),
            env=ENV,
            declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
        ).record["id"]
    )
    code, out, err = run(capsys, "prompt", "open-pr", "--session", sid, "--dir", str(worktree))
    assert code == 0, err
    assert "# Review bot: Gemini Code Assist" in out
    assert "# Review bot: GitHub Copilot" not in out and "# Review bot: CodeRabbit" not in out

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))
    assert code == 0, err
    assert "review_requested=gemini" in out
    assert json.loads(gh.read_text())["pr_comments"] == [{"pr": "7", "body": "@gemini review"}]


def test_request_provider_with_none_method_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    text = FIXTURE_BOT.replace("method: pr_comment\n  body: \"@gemini review\"", "method: none")
    text = text.replace("in_flight: push", "in_flight: none")
    provider = review_bots.parse_provider("gemini", text)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no forge call expected")

    monkeypatch.setattr(review_bots.forge, "request_reviewer", boom)
    monkeypatch.setattr(review_bots.forge, "post_pr_comment", boom)
    assert review_bots.request_provider("acme/widget", 7, provider) is False


def test_prompt_sections_print_only_enabled_bots(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    user_config(tmp_path, "reviews:\n  github:\n    reviewer: coderabbit\n")
    values = resolve_all(load_context(worktree=wt, xdg_config_home=tmp_path / "xdg-config"))
    sections = prompt_cmd.provider_sections({"providers": ["bot"]}, values)
    assert len(sections) == 1 and sections[0].startswith("# Review bot: CodeRabbit")
    assert "name: coderabbit" not in sections[0]

    user_config(tmp_path, "reviews:\n  github:\n    enabled: false\n")
    values = resolve_all(load_context(worktree=wt, xdg_config_home=tmp_path / "xdg-config"))
    assert prompt_cmd.provider_sections({"providers": ["bot"]}, values) == []


def trigger_world(worktree: Path) -> None:
    workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}],
        branch="Is7-add-widget", origin="ticket", env=ENV,
    )


@pytest.mark.parametrize(
    ("config", "extra", "expect_request"),
    [
        ("", [], True),
        ("reviews:\n  github:\n    trigger: push\n", [], False),
        ("reviews:\n  github:\n    trigger: open\n", [], False),
        ("", ["--review", "none"], False),
        ("reviews:\n  github:\n    trigger: push\n", ["--review", "copilot"], True),
    ],
)
def test_open_pr_reads_the_trigger_setting_for_the_first_request(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    config: str, extra: list[str], expect_request: bool,
) -> None:
    if config:
        user_config(tmp_path, config)
    gh.write_text(json.dumps({"prs": [], "comments": [], "reviewers": {}}), encoding="utf-8")
    trigger_world(worktree)

    code, out, err = run(capsys, "open-pr", "--no-push", "--dir", str(worktree), *extra)

    assert code == 0, err
    state = json.loads(gh.read_text())
    if expect_request:
        assert "review_requested=copilot" in out
        assert state["reviewers"] == {"1": ["@copilot"]}
    else:
        assert "review_requested" not in out
        assert state["reviewers"] == {}


def test_open_pr_rejects_an_unknown_provider(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trigger_world(worktree)

    code, out, err = run(capsys, "open-pr", "--no-push", "--review", "bogus", "--dir", str(worktree))

    assert code == 1 and "unknown review-bot provider 'bogus'" in err
    assert json.loads(gh.read_text())["prs"] == [PR]


def test_trigger_setting_defaults_and_validation(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    xdg = tmp_path / "xdg-config"
    ctx = load_context(worktree=wt, xdg_config_home=xdg)
    assert resolve_all(ctx)["reviews.github.trigger"] == "request"
    assert resolve_all(ctx)["reviews.github.reviewer"] == "copilot"

    user_config(tmp_path, "reviews:\n  github:\n    trigger: push\n")
    assert resolve_all(load_context(worktree=wt, xdg_config_home=xdg))["reviews.github.trigger"] == "push"

    user_config(tmp_path, "reviews:\n  github:\n    trigger: sometimes\n")
    issues = [i for i in validate_context(load_context(worktree=wt, xdg_config_home=xdg))
              if i.key == "reviews.github.trigger"]
    assert issues and issues[0].severity == "error"
