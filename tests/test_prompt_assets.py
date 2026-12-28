"""Static checks over the plugin layout and prompt assets (ADR-0007, ADR-0008, ADR-0009)."""

from __future__ import annotations

import re
import shutil
import subprocess
import warnings
from pathlib import Path
from typing import Any

import pytest
import yaml

from fovea.install.assets import M1A_OPENCODE_COMMANDS

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
PROC_SKILLS = ROOT / "assets" / "skills"
AGENTS = ROOT / "agents"
PROMPTS = ROOT / "assets" / "prompts"
REGISTRY: dict[str, dict[str, Any]] = yaml.safe_load((ROOT / "assets" / "data" / "commands.yaml").read_text())
FEATURES: dict[str, dict[str, Any]] = yaml.safe_load((ROOT / "assets" / "data" / "features.yaml").read_text())

M1A_BASIC = {
    "governor", "pick", "groom", "start", "implement", "discuss", "talk", "local-review-cycle", "open-pr",
    "github-review-comments", "sync", "merge", "finalize", "land", "remind",
    "walkthrough",
}
CLAUDE_ONLY = {"project-review", "project-review-apply", "prompt-audit"}
PROCEDURE = {
    "github-review-procedure", "local-review-cycle-procedure", "project-review-procedure",
    "project-review-apply-procedure", "pr-reviewer-contract", "project-lens-contract", "security-review-rubric",
    "prompt-review", "terse-docs",
}
# Claude-only constructs a shared prompt may use; every backend adapter needs a row for each one used.
CLAUDE_CONSTRUCTS = (
    "fovea prompt <command>", "fovea phase", "fovea:<agent>", "${CLAUDE_PLUGIN_ROOT}", "AskUserQuestion",
    "ListAgents", "ExitWorktree", "/add-dir", "claude agents", "claude rm",
    "github-review-poll.sh", "Co-Authored-By", "mcp__shortcut__",
)
ALWAYS_PRESENT = {"fovea prompt <command>", "fovea phase", "fovea:<agent>", "${CLAUDE_PLUGIN_ROOT}"}
PERSONAL = re.compile(r"\bEvan\b|chezmoi|Notion|local-review-only|~/\.claude/|~/\.agents|/Users/")
# Docs the project or the host supplies, so they are not Fovea assets and cannot be path-checked here.
PROJECT_DOCS = frozenset({
    "CLAUDE.md", "AGENTS.md", "governor.md", "project-review.md", "workflow/adapters/claude-cloud.md",
})
PROJECT_DOC_PREFIXES = (".claude/",)
FOLLOW_VERB = re.compile(r"(?i)\bfollow\w*")
MD_DOC_REF = re.compile(r"`([^`\n]+\.md)`")
LINE_LIMITS = {"command": 150, "skill": 200, "agent": 40, "session-rules": 100, "default": 40, "provider": 80}
SCRIPT_SUFFIXES = (".sh", ".bash", ".zsh", ".py")
SCRIPT_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_${}<>./~-])"
    r"("
    r"(?:\$\{[A-Za-z0-9_]+\}/|\$[A-Za-z0-9_]+/|<[A-Za-z0-9_-]+>/|~/|\.\.?/|/)?"
    r"(?:[A-Za-z0-9_.-]+/)*"
    r"[A-Za-z0-9_.-]+\.(?:sh|bash|zsh|py)"
    r")"
    r"(?!(?:\.[A-Za-z0-9_-]|[A-Za-z0-9_-]))"
)
# Transitional outside dotfiles helpers (ADR-0011). Shrinks to empty across #81 and N1-N8.
EXTERNAL_HELPER_ALLOWLIST = frozenset[str]()
# Generic documentation placeholders in lint-command examples; never real scripts, so checked by exact token.
GENERIC_PLACEHOLDER_REFS = frozenset({"path/to/file.py", "path/to/file.ts", "path/to/other.ts"})


def frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, f"{path} has no YAML frontmatter"
    data = yaml.safe_load(m.group(1))
    assert isinstance(data, dict)
    return data


def command_skills() -> set[str]:
    return {p.name for p in SKILLS.iterdir() if p.is_dir() and not p.is_symlink()}


def shipped_prompt_files() -> list[Path]:
    files = [p / "SKILL.md" for p in SKILLS.iterdir() if p.is_dir() and not p.is_symlink()]
    files += sorted(PROC_SKILLS.glob("*/SKILL.md"))
    files += sorted(AGENTS.glob("*.md"))
    files += sorted(PROMPTS.rglob("*.md"))
    return files


def test_registry_matches_command_skills_and_matrix() -> None:
    commands = set(REGISTRY) - {"kickoff"}
    assert commands == command_skills()
    assert commands == M1A_BASIC | CLAUDE_ONLY
    for name, spec in REGISTRY.items():
        assert (ROOT / spec["source"]).is_file(), f"{name}: missing source {spec['source']}"
        expected_agents = ["claude"] if name in CLAUDE_ONLY else ["claude", "opencode"]
        assert spec["agents"] == expected_agents, name
        for feature in [*spec["required"], *spec["optional"]]:
            assert feature in FEATURES, f"{name}: unknown feature {feature}"
        for fragment in spec["defaults"]:
            assert (PROMPTS / "defaults" / f"{fragment}.md").is_file(), f"{name}: missing default {fragment}"
    assert REGISTRY["local-review-cycle"]["required"] == ["subagent", "nested-subagent"]
    assert REGISTRY["github-review-comments"]["required"] == ["subagent"]


def test_procedure_skills_are_hidden_and_symlinked_for_claude() -> None:
    assert {p.name for p in PROC_SKILLS.iterdir() if p.is_dir()} == PROCEDURE
    for name in PROCEDURE:
        meta = frontmatter(PROC_SKILLS / name / "SKILL.md")
        assert meta.get("user-invocable") is False, name
        link = SKILLS / name
        assert link.is_symlink() and Path(link.readlink()) == Path("../assets/skills") / name


def test_frontmatter_schema() -> None:
    for name in command_skills():
        meta = frontmatter(SKILLS / name / "SKILL.md")
        assert meta.get("name") == name and meta.get("description"), name
        assert set(meta) <= {"name", "description", "argument-hint"}, f"{name}: unknown keys {set(meta)}"
    for name in PROCEDURE:
        meta = frontmatter(PROC_SKILLS / name / "SKILL.md")
        assert meta.get("name") == name and meta.get("description"), name
        assert set(meta) <= {"name", "description", "user-invocable"}, f"{name}: unknown keys {set(meta)}"
    agent_names = {p.stem for p in AGENTS.glob("*.md")}
    assert len(agent_names) == 14
    for path in AGENTS.glob("*.md"):
        meta = frontmatter(path)
        assert meta.get("name") == path.stem, path
        for key in ("description", "tools", "model"):
            assert meta.get(key), f"{path.stem}: missing {key}"
        assert set(meta) <= {"name", "description", "tools", "model", "skills", "use_when", "color"}, path.stem
        if path.stem.startswith(("pr-reviewer-", "project-lens-")):
            assert meta.get("use_when"), f"{path.stem}: reviewers and lenses need use_when"


def test_every_referenced_agent_skill_and_plugin_path_exists() -> None:
    agent_names = {p.stem for p in AGENTS.glob("*.md")}
    skill_names = {p.name for p in SKILLS.iterdir() if p.is_dir()}
    for path in shipped_prompt_files():
        text = path.read_text(encoding="utf-8")
        for ref in re.findall(r"`fovea:([a-z][a-z0-9-]+)`", text):
            assert ref in agent_names | skill_names, f"{path}: fovea:{ref} does not exist"
        for rel in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([A-Za-z0-9_./-]+)", text):
            rel = rel.rstrip(".")
            assert (ROOT / rel).exists(), f"{path}: ${{CLAUDE_PLUGIN_ROOT}}/{rel} does not exist"
    for path in AGENTS.glob("*.md"):
        for skill in frontmatter(path).get("skills", []) or []:
            assert (PROC_SKILLS / skill / "SKILL.md").is_file(), f"{path.stem}: skill {skill} missing"


def followed_docs(text: str) -> list[str]:
    return [
        ref
        for line in text.splitlines()
        if (verb := FOLLOW_VERB.search(line))
        for ref in MD_DOC_REF.findall(line[verb.end():])
    ]


def is_known_doc(ref: str) -> bool:
    target = re.sub(r"^(?:\$\{CLAUDE_PLUGIN_ROOT\}/|\./)+", "", ref)
    return target in PROJECT_DOCS or target.startswith(PROJECT_DOC_PREFIXES) or (ROOT / target).is_file()


def test_start_never_creates_a_missing_in_progress_label() -> None:
    tracker = (PROMPTS / "providers" / "tracker" / "github.md").read_text(encoding="utf-8")
    section = tracker.split("## Mark in progress", 1)[1].split("\n## ", 1)[0]
    assert "start comment is enough" in section
    assert "never create the label" in section and "`gh label create`" in section
    skill = (SKILLS / "start" / "SKILL.md").read_text(encoding="utf-8")
    step = next(line for line in skill.splitlines() if "Mark in progress" in line and "Fetch a ticket" in line)
    assert "tracker module's \"Mark in progress\" action" in step
    assert "start comment is enough" not in skill and "never create the label" not in skill
    for path in shipped_prompt_files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "label create" in line:
                assert "never" in line.lower(), f"{path.relative_to(ROOT)}: tells the agent to create a label"


def test_unattended_stop_accepts_only_sign_off_and_no_valid_fixes() -> None:
    text = (SKILLS / "github-review-comments" / "SKILL.md").read_text(encoding="utf-8")
    stop = next(line for line in text.splitlines() if line.startswith("**Stop procedure"))
    accept_clause = stop.split("Only acceptance stops")[1].split("Any other stop")[0]
    assert "`fovea phase --review G ok --session <id>`" in accept_clause
    assert "`fovea phase --review G next --session <id>`" in accept_clause
    assert '"reviewer sign-off"' in accept_clause and '"no valid fixes"' in accept_clause
    assert "if a GitHub round is running" in accept_clause and "if none is running" in accept_clause
    assert "unless" not in accept_clause and "already accepted" not in accept_clause
    reject_clause = stop.split("Any other stop")[1].split("Then run")[0]
    for reason in ("round cap", "failed commit or push", "no PR", "poll timeout", "reviewer unavailable"):
        assert reason in reject_clause, reason
    assert "never run `--review G ok`" in reject_clause
    exits = [line for line in text.splitlines() if "stop procedure" in line and "no valid fixes" in line]
    assert len(exits) == 2, exits
    for line in exits:
        assert "records the round accepted" in line
        assert "instead" in line
    round_cap = next(line for line in text.splitlines() if "last=1" in line and "once the actions are posted" in line)
    assert "files were pushed" in round_cap, round_cap


def test_opencode_adapter_resolves_slash_commands_to_skill_files() -> None:
    text = (PROMPTS / "backends" / "opencode.md").read_text(encoding="utf-8")
    assert re.search(r"`<fovea_root>/skills/<name>/SKILL\.md` and follow it", text)
    assert re.search(r"Never substitute a same-named command, skill, or script from another source", text)
    assert "skills directory already links each shipped skill" in text
    assert "`skills` config already points" not in text


def test_every_command_a_kickoff_names_is_a_shipped_command() -> None:
    named = {
        span.strip("/").split()[0]
        for path in PROMPTS.joinpath("kickoff").glob("*.md")
        for span in re.findall(r"`(/[^`\n]*)`", path.read_text(encoding="utf-8"))
    }
    assert {"local-review-cycle", "open-pr", "github-review-comments", "land", "start"} <= named
    for name in sorted(named):
        assert name in REGISTRY, f"kickoff names /{name}, which is not a registered command"
        assert "opencode" in REGISTRY[name]["agents"], f"kickoff names /{name}, which OpenCode cannot run"
        assert name in M1A_OPENCODE_COMMANDS, f"kickoff names /{name}, which fovea install does not ship to OpenCode"
        assert (SKILLS / name / "SKILL.md").is_file(), f"kickoff names /{name}, which has no SKILL.md"


def test_followed_markdown_docs_are_shipped_or_project_owned() -> None:
    problems = [
        f"{path.relative_to(ROOT)}: follows {ref}"
        for path in shipped_prompt_files()
        for ref in followed_docs(path.read_text(encoding="utf-8"))
        if not is_known_doc(ref)
    ]
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize(("text", "expected"), [
    ("Follow `merge.md` in full.", ["merge.md"]),
    ("follow `merge-run.sh`, then `docs/local/notes.md`.", ["docs/local/notes.md"]),
    ("Write the catalog to `<repo>/.scratch/audit.md`, following the convention.", []),
    ("Read `.claude/governor.md` for the tracker.", []),
])
def test_followed_docs_names_every_doc_a_follow_line_points_at(text: str, expected: list[str]) -> None:
    assert followed_docs(text) == expected


def test_known_docs_cover_project_owned_paths_and_plugin_assets() -> None:
    assert is_known_doc(".claude/finalize-notes.md")
    assert is_known_doc("${CLAUDE_PLUGIN_ROOT}/skills/merge/SKILL.md")
    assert not is_known_doc("merge.md")


def test_command_skills_start_with_fovea_prompt() -> None:
    for name in command_skills() - {"implement", "talk"}:
        assert f"`fovea prompt {name}`" in (SKILLS / name / "SKILL.md").read_text(encoding="utf-8"), name
    for name, target in (("implement", "fovea:start"), ("talk", "fovea:discuss")):
        assert f"`{target}`" in (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


def test_walkthrough_names_every_control_and_leaves_github_reads_to_fovea() -> None:
    text = (SKILLS / "walkthrough" / "SKILL.md").read_text(encoding="utf-8")
    for word in ("next", "skip", "back", "summary", "stop"):
        assert re.search(rf"^\| `{word}` \|", text, re.M), word
    for needle in ("--audience", "--from", "--local", "fovea walkthrough plan", "fovea walkthrough nav"):
        assert needle in text, needle
    assert not re.search(r"`gh |^gh ", text, re.M)


def _headings(path: Path) -> list[str]:
    return re.findall(r"^## (.+)$", path.read_text(encoding="utf-8"), re.M)


@pytest.mark.parametrize("kind", ["tracker", "bot"])
def test_provider_modules_share_headings(kind: str) -> None:
    modules = sorted((PROMPTS / "providers" / kind).glob("*.md"))
    expected = {"tracker": {"github", "shortcut", "github-mcp"}, "bot": {"copilot", "coderabbit"}}[kind]
    assert {m.stem for m in modules} == expected
    first = _headings(modules[0])
    assert first
    for module in modules[1:]:
        assert _headings(module) == first, f"{module.name} headings differ from {modules[0].name}"


def _backend_rows(name: str) -> set[str]:
    text = (PROMPTS / "backends" / f"{name}.md").read_text(encoding="utf-8")
    return set(re.findall(r"^\| `([^`]+)` \|", text, re.M))


@pytest.mark.parametrize("backend", ["opencode", "codex", "agy"])
def test_construct_map_is_bidirectional(backend: str) -> None:
    rows = _backend_rows(backend)
    sources = "\n".join(p.read_text(encoding="utf-8") for p in shipped_prompt_files() if "backends" not in p.parts)
    used = {c for c in CLAUDE_CONSTRUCTS if c in sources} | ALWAYS_PRESENT
    if backend == "opencode":
        missing = used - rows
        assert not missing, f"opencode adapter lacks rows for {sorted(missing)}"
    else:
        assert ALWAYS_PRESENT <= rows, f"{backend} adapter lacks {sorted(ALWAYS_PRESENT - rows)}"
    unknown = rows - set(CLAUDE_CONSTRUCTS)
    assert not unknown, f"{backend} rows not in the construct list: {sorted(unknown)}"
    unused = rows - used
    assert not unused, f"{backend} rows for constructs no prompt uses: {sorted(unused)}"


def test_agy_adapter_does_not_hardcode_the_default_wrapper_dir() -> None:
    text = (PROMPTS / "backends" / "agy.md").read_text(encoding="utf-8")
    assert "~/.gemini/config" not in text


@pytest.mark.parametrize("backend", ["codex", "agy"])
def test_sandboxed_backends_retry_on_eperm(backend: str) -> None:
    text = (PROMPTS / "backends" / f"{backend}.md").read_text(encoding="utf-8")
    assert "EPERM" in text and "EROFS" in text
    if backend == "agy":
        assert "ENOENT" in text and "FileNotFoundError" in text
        assert ".bare" in text


def test_skills_print_state_dir_with_fovea_command() -> None:
    for path in (
        PROC_SKILLS / "local-review-cycle-procedure" / "SKILL.md",
        SKILLS / "open-pr" / "SKILL.md",
    ):
        text = path.read_text(encoding="utf-8")
        assert "fovea state-dir" in text
        assert "python3 -I -c" not in text
        assert "XDG_STATE_HOME" not in text


def test_compatibility_policy_does_not_claim_fovea_has_no_version() -> None:
    for path in (ROOT / "AGENTS.md", ROOT / "CONTRIBUTING.md"):
        text = path.read_text(encoding="utf-8")
        assert "has no version number yet" not in text
        assert "unreleased (before 1.0.0)" in text


def test_architecture_reviewer_keeps_generic_compatibility_check() -> None:
    text = (AGENTS / "pr-reviewer-architecture.md").read_text(encoding="utf-8")
    assert "compatibility and migration costs" in text
    assert "In Fovea before 1.0.0" in text


def test_shared_prompts_hold_no_personal_or_legacy_references() -> None:
    offenders = [
        f"{p.relative_to(ROOT)}:{n}: {line.strip()[:80]}"
        for p in shipped_prompt_files()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if PERSONAL.search(line)
    ]
    assert not offenders, "\n".join(offenders)


def test_line_limits_warn_only() -> None:
    def limit_for(path: Path) -> int:
        if path.parent.parent == SKILLS and not path.parent.is_symlink():
            return LINE_LIMITS["command"]
        if PROC_SKILLS in path.parents:
            return LINE_LIMITS["skill"]
        if path.parent == AGENTS:
            return LINE_LIMITS["agent"]
        if path.name == "session-rules.md":
            return LINE_LIMITS["session-rules"]
        if "defaults" in path.parts:
            return LINE_LIMITS["default"]
        if "providers" in path.parts:
            return LINE_LIMITS["provider"]
        return 10_000

    for path in shipped_prompt_files():
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > limit_for(path):
            warnings.warn(f"{path.relative_to(ROOT)}: {lines} lines (limit {limit_for(path)})", stacklevel=1)


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_claude_plugin_validate() -> None:
    res = subprocess.run(["claude", "plugin", "validate", str(ROOT)], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr


def _state_script_rounds(tmp_path: Path, events: list[dict[str, Any]], *extra: str) -> str:
    import json

    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".workstream.json").write_text(json.dumps({"id": "ws-1"}), encoding="utf-8")
    log = tmp_path / "state" / "fovea" / "telemetry" / "log"
    log.mkdir(parents=True)
    rows = [{"type": "review.state", "workstream_id": "ws-1", "host_id": "h", **e} for e in events]
    (log / "2026-12.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(parents=True)
    gh.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    gh.chmod(0o755)
    fovea = tmp_path / "bin" / "fovea"
    fovea.write_text("#!/bin/sh\necho '[]'\n", encoding="utf-8")
    fovea.chmod(0o755)
    script = PROC_SKILLS / "github-review-procedure" / "github-review-state.sh"
    env = {"PATH": f"{gh.parent}:{Path(shutil.which('jq') or '').parent}:/usr/bin:/bin", "HOME": str(tmp_path),
           "XDG_STATE_HOME": str(tmp_path / "state")}
    res = subprocess.run([str(script), "--bare", *extra], cwd=repo, env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_state_script_takes_local_rounds_from_telemetry(tmp_path: Path) -> None:
    events = [
        {"seq": 1, "source": "local", "change": "round_started", "round": 1},
        {"seq": 2, "source": "local", "change": "round_started", "round": 2},
        {"seq": 3, "source": "github", "change": "round_started", "round": 9},
        {"seq": 4, "source": "local", "change": "summary", "fixed": 1},
    ]
    assert _state_script_rounds(tmp_path / "running", events[:2]) == "2 local*"
    assert _state_script_rounds(tmp_path / "ended", [*events, {"seq": 5, "source": "local", "change": "accepted"}]) == "2 local"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_state_script_orders_events_by_time_across_hosts(tmp_path: Path) -> None:
    events = [
        {"host_id": "b", "seq": 1, "time": "2026-12-01T00:00:02Z", "source": "local", "change": "round_started", "round": 1},
        {"host_id": "a", "seq": 9, "time": "2026-12-01T00:00:03Z", "source": "local", "change": "accepted"},
    ]
    assert _state_script_rounds(tmp_path, events) == "1 local"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_state_script_ignores_other_workstreams(tmp_path: Path) -> None:
    events = [{"workstream_id": "ws-10", "seq": 1, "source": "local", "change": "round_started", "round": 3}]
    assert _state_script_rounds(tmp_path, events) == "0 local"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_state_script_without_telemetry_reports_zero_local_rounds(tmp_path: Path) -> None:
    assert _state_script_rounds(tmp_path, []) == "0 local"


FAKE_GH = r"""#!/bin/bash
case "$1 $2" in
  "repo view") [[ "$*" == *owner* ]] && echo o || echo r; exit 0 ;;
esac
while [ $# -gt 0 ]; do [ "$1" = --jq ] && filter=$2; shift; done
n=$(cat "$STATE/count" 2>/dev/null || echo 0); echo $((n + 1)) > "$STATE/count"
[ "$n" -eq 0 ] && fixture=baseline.json || fixture=review.json
jq -r "$filter" "$STATE/$fixture"
"""


def _pr(reviews: list[dict[str, Any]]) -> str:
    import json

    pr = {"author": {"login": "me"}, "reviews": {"nodes": reviews}, "comments": {"nodes": []},
          "reviewThreads": {"nodes": []}}
    return json.dumps({"data": {"repository": {"pullRequest": pr}}})


def _providers_json(*names: str) -> str:
    import json

    from fovea.commands.review_bots import parse_provider

    payloads = []
    for name in names:
        text = (PROMPTS / "providers" / "bot" / f"{name}.md").read_text(encoding="utf-8")
        payloads.append(parse_provider(name, text).payload("request"))
    return json.dumps(payloads)


def _fake_fovea(tmp_path: Path, providers: str, path: Path | None = None) -> Path:
    fovea = path or tmp_path / "fovea"
    fovea.write_text(f'#!/bin/sh\ncat "{tmp_path / "providers.json"}"\n', encoding="utf-8")
    fovea.chmod(0o755)
    (tmp_path / "providers.json").write_text(providers, encoding="utf-8")
    return fovea


def _poll_with_review(
    tmp_path: Path, body: str, providers: str | None = None, author: str = "bot", gh_script: str = FAKE_GH,
) -> subprocess.CompletedProcess[str]:
    gh = tmp_path / "gh"
    gh.write_text(gh_script, encoding="utf-8")
    gh.chmod(0o755)
    _fake_fovea(tmp_path, providers if providers is not None else _providers_json("copilot", "coderabbit"))
    (tmp_path / "baseline.json").write_text(_pr([]), encoding="utf-8")
    review = {"author": {"login": author}, "submittedAt": "2026-01-01T00:00:00Z", "state": "COMMENTED", "body": body}
    (tmp_path / "review.json").write_text(_pr([review]), encoding="utf-8")
    script = PROC_SKILLS / "github-review-procedure" / "github-review-poll.sh"
    env = {"PATH": f"{tmp_path}:{Path(shutil.which('jq') or '').parent}:/usr/bin:/bin", "HOME": str(tmp_path),
           "STATE": str(tmp_path), "POLL_INTERVAL": "0", "POLL_TIMEOUT": "5"}

    return subprocess.run([str(script), "1"], env=env, capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
@pytest.mark.parametrize(("body", "exit_code"), [
    ("LGTM", 3),
    ("LGTM!\n\nNo findings.", 3),
    ("LGTM\r\nNo findings.", 3),
    ("**LGTM**", 3),
    ("## LGTM\nNo findings.", 3),
    ("lgtm, nice work", 0),
    ("LGTM once the null check is fixed.", 0),
    ("LGTM?", 0),
    ("This is not LGTM yet: the loop never exits.", 0),
    ("> lgtm\n\nQuoting the earlier note; the new commit still breaks the parser.", 0),
    ('You wrote "lgtm" but the tests fail.', 0),
    ("\nLGTM", 0),
    ("#\nLGTM", 0),
])
def test_review_poll_counts_only_an_explicit_lgtm_as_sign_off(tmp_path: Path, body: str, exit_code: int) -> None:
    res = _poll_with_review(tmp_path, body)

    assert res.returncode == exit_code, res.stdout + res.stderr


COPILOT_ALL_CLEAR = (
    "<!-- ccr-overview-v2 -->\n\n### 🟢 Approval recommended\n\nNo active review issues remain.\n\n"
    "**No open issues** 🎉\n"
)
COPILOT_CLOSER_LOOK = (
    "<!-- ccr-overview-v2 -->\n\n### 🔵 Needs a closer look\n\nHuman assessment is needed.\n\n"
    "**No open issues** 🎉\n"
)


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
@pytest.mark.parametrize(("author", "body", "exit_code"), [
    ("copilot-pull-request-reviewer[bot]", COPILOT_ALL_CLEAR, 3),
    ("Copilot", "### 🟢 Merge recommended\n\nNothing to flag.", 3),
    ("copilot-pull-request-reviewer[bot]", "**No issues found** 🎉", 3),
    ("coderabbitai[bot]", "Summary of the diff.\n\n- ✅️ Verified successful.\n", 3),
    ("coderabbitai[bot]", "Merge approved", 3),
    ("human-reviewer", "Ready to merge.\r\nThanks!", 3),
    ("human-reviewer", "Summary of the diff.\n\n+ Ready to merge\n", 3),
    ("copilot-pull-request-reviewer[bot]", COPILOT_CLOSER_LOOK, 0),
    ("human-reviewer", "This is not ready to merge: the parser still drops input.", 0),
    ("human-reviewer", "Not ready to merge", 0),
    ("human-reviewer", "> Ready to merge\n\nQuoting the earlier note; the new commit breaks it.", 0),
    ("human-reviewer", '"Ready to merge"', 0),
    ("copilot-pull-request-reviewer[bot]", 'You said "no issues found" but the tests fail.', 0),
    ("human-reviewer", "Ready to merge once CI passes.", 0),
    ("human-reviewer", "Ready to merge?", 0),
    ("copilot-pull-request-reviewer[bot]", "Approval recommended only after the null check is fixed.", 0),
    ("copilot-pull-request-reviewer[bot]", "I would not call this merge recommended.", 0),
])
def test_review_poll_counts_only_a_standalone_marker_line_as_sign_off(
        tmp_path: Path, author: str, body: str, exit_code: int) -> None:
    res = _poll_with_review(tmp_path, body, author=author)

    assert res.returncode == exit_code, res.stdout + res.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_poll_matches_provider_patterns_only_for_reviews_that_provider_authored(tmp_path: Path) -> None:
    cases = [
        ("human-signoff", "human-reviewer", "Merge approved", 0),
        ("copilot-signoff", "Copilot", "Merge recommended", 3),
        ("coderabbit-copilot-marker", "coderabbitai[bot]", "Approval recommended", 0),
        ("human-unavailable", "human-reviewer", "job was not started because Actions is disabled", 0),
        ("copilot-unavailable", "copilot-pull-request-reviewer[bot]", "job was not started because Actions is disabled", 4),
        ("coderabbit-copilot-unavailable", "coderabbitai[bot]", "job was not started because Actions is disabled", 0),
        ("coderabbit-unavailable", "coderabbitai[bot]", "Review paused while rate-limited", 4),
    ]
    for name, author, body, exit_code in cases:
        case = tmp_path / name
        case.mkdir()
        res = _poll_with_review(case, body, author=author)
        assert res.returncode == exit_code, (name, res.stdout + res.stderr)


def test_review_poll_reads_signoff_and_unavailable_patterns_from_providers(tmp_path: Path) -> None:
    import json

    custom = json.dumps([{
        "author_pattern": "^bot$",
        "signoff_patterns": ["ship it"],
        "unavailable_patterns": ["quota exceeded"],
    }])
    first = tmp_path / "signoff"
    first.mkdir()
    assert _poll_with_review(first, "Ship it", providers=custom).returncode == 3
    second = tmp_path / "not-a-marker"
    second.mkdir()
    assert _poll_with_review(second, "Approval recommended", providers=custom).returncode == 0
    third = tmp_path / "unavailable"
    third.mkdir()
    assert _poll_with_review(third, "Quota exceeded", providers=custom).returncode == 4


def test_review_poll_escapes_provider_patterns_before_inserting_them_in_jq(tmp_path: Path) -> None:
    import json

    custom = json.dumps([{
        "author_pattern": "^bot$",
        "signoff_patterns": ["\\d+ issues"],
        "unavailable_patterns": ["quota \"exceeded\""],
    }])
    signoff = tmp_path / "signoff"
    signoff.mkdir()
    assert _poll_with_review(signoff, "12 issues", providers=custom).returncode == 3
    unavailable = tmp_path / "unavailable"
    unavailable.mkdir()
    assert _poll_with_review(unavailable, 'quota "exceeded"', providers=custom).returncode == 4


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_poll_survives_a_transient_snapshot_failure(tmp_path: Path) -> None:
    flaky = FAKE_GH.replace('jq -r "$filter"', 'if [ "$n" -eq 1 ]; then exit 1; fi\njq -r "$filter"')
    res = _poll_with_review(tmp_path, "LGTM", gh_script=flaky)

    assert res.returncode == 3, res.stdout + res.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_poll_gives_up_after_three_failed_snapshots_in_a_row(tmp_path: Path) -> None:
    broken = FAKE_GH.replace('jq -r "$filter"', 'if [ "$n" -ge 1 ]; then exit 1; fi\njq -r "$filter"')
    res = _poll_with_review(tmp_path, "LGTM", gh_script=broken)

    assert res.returncode == 5 and "snapshot query failed" in res.stderr


def test_review_poll_requires_jq(tmp_path: Path) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not installed")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "bash").symlink_to(bash)
    script = PROC_SKILLS / "github-review-procedure" / "github-review-poll.sh"

    res = subprocess.run([str(script), "1"], env={"PATH": str(bin_dir)}, capture_output=True, text=True, timeout=30)

    assert res.returncode == 5 and "jq is required" in res.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_poll_fails_on_provider_lookup_error(tmp_path: Path) -> None:
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\ncase \"$1 $2\" in\n"
        "  'repo view') [[ \"$*\" == *owner* ]] && echo o || echo r ;;\n"
        "  *) echo 1 ;;\nesac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    fovea = tmp_path / "fovea"
    fovea.write_text("#!/bin/sh\necho 'bad provider' >&2\nexit 1\n", encoding="utf-8")
    fovea.chmod(0o755)
    script = PROC_SKILLS / "github-review-procedure" / "github-review-poll.sh"
    env = {"PATH": f"{tmp_path}:{Path(shutil.which('jq') or '').parent}:/usr/bin:/bin", "HOME": str(tmp_path)}

    res = subprocess.run([str(script), "7"], env=env, capture_output=True, text=True, timeout=30)

    assert res.returncode == 5
    assert "bad provider" in res.stderr and "review-bots" in res.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_review_poll_does_not_treat_ordinary_paused_prose_as_unavailable(tmp_path: Path) -> None:
    res = _poll_with_review(
        tmp_path, "The parser flag is never paused while the loop runs.", author="coderabbitai[bot]",
    )

    assert res.returncode == 0, res.stdout + res.stderr


def test_local_review_phase_stamps_are_unconditional_and_carry_the_session() -> None:
    procedure = (PROC_SKILLS / "local-review-cycle-procedure" / "SKILL.md").read_text(encoding="utf-8")
    calls = re.findall(r"`(fovea phase [^`]*)`", procedure)
    for stamp in ("--plan-reviews", "--review L 1", "--review L <k>", "--review L ok"):
        assert any(stamp in call for call in calls), stamp
    assert all("--session <id>" in call for call in calls), calls
    assert "when available" not in procedure
    assert "No reviewer matched" in procedure

    launcher = (SKILLS / "local-review-cycle" / "SKILL.md").read_text(encoding="utf-8")
    assert "\nSession: <session_id" in launcher


@pytest.mark.parametrize(
    "path",
    [
        SKILLS / "github-review-comments" / "SKILL.md",
        PROC_SKILLS / "github-review-procedure" / "SKILL.md",
    ],
)
def test_github_rounds_start_with_next_before_any_accept(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    start = text.find("`fovea phase --review G next --session <id>`")
    accept = text.find("`fovea phase --review G ok")
    assert start != -1 and accept != -1 and start < accept
    assert not re.search(r"--review G <n>", text)


def test_ticket_drafting_prompts_include_the_workstream_slug_line() -> None:
    drafting = [
        SKILLS / "governor" / "SKILL.md",
        SKILLS / "groom" / "SKILL.md",
        SKILLS / "project-review-apply" / "SKILL.md",
        PROC_SKILLS / "project-review-apply-procedure" / "SKILL.md",
    ]
    for path in drafting:
        assert "Fovea Workstream Slug: <slug>" in path.read_text(encoding="utf-8"), path
    for name in ("governor", "groom", "project-review-apply"):
        assert "naming" in REGISTRY[name]["defaults"], name

    naming = (PROMPTS / "defaults" / "naming.md").read_text(encoding="utf-8")
    assert "Fovea Workstream Slug: <slug>" in naming
    assert "--slug" in naming and "head ticket" in naming
    assert "later tickets" in naming and "falls back" in naming
    assert "at most 30 characters" in naming


def test_every_attn_call_names_its_cause_and_request() -> None:
    calls = [
        (path, call)
        for path in shipped_prompt_files()
        for call in re.findall(r"`(fovea phase [^`]*--attn[^`]*)`", path.read_text(encoding="utf-8"))
    ]
    assert calls
    bare = [(str(path.relative_to(ROOT)), call) for path, call in calls if "--cause" not in call or "--request" not in call]
    assert bare == []


def test_github_procedure_closes_the_round_when_no_comments_remain() -> None:
    text = (PROC_SKILLS / "github-review-procedure" / "SKILL.md").read_text(encoding="utf-8")
    exit_line = next(line for line in text.splitlines() if line.startswith("- **No unresolved comments**"))
    assert "`fovea phase --review G ok --session <id>`" in exit_line


def _shipped_scripts(root: Path) -> tuple[set[str], set[str]]:
    files: list[Path] = []
    for folder in (root / "assets", root / "hooks"):
        if folder.is_dir():
            files += [p for p in folder.rglob("*") if p.is_file() and p.suffix in SCRIPT_SUFFIXES]
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for entry in skills_dir.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                files += [p for p in entry.rglob("*") if p.is_file() and p.suffix in SCRIPT_SUFFIXES]
    rel_paths = {p.relative_to(root).as_posix() for p in files}
    basenames = {p.name for p in files}
    return rel_paths, basenames


def _shipped_text_files(root: Path) -> list[Path]:
    files: list[Path] = []
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for entry in sorted(skills_dir.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                files += sorted(p for p in entry.rglob("*") if p.is_file())
    for folder in (root / "assets", root / "agents", root / "hooks"):
        if folder.is_dir():
            files += sorted(p for p in folder.rglob("*") if p.is_file())
    return files


def audit_shipped_script_references(
    root: Path = ROOT,
    allowlist: frozenset[str] = EXTERNAL_HELPER_ALLOWLIST,
) -> tuple[list[str], set[str]]:
    """Return (unshipped_offenders, stale_allowlist_entries) across all shipped prompts, skills, and scripts."""
    shipped_rel_paths, shipped_basenames = _shipped_scripts(root)
    offenders: list[str] = []
    used_allowlist: set[str] = set()

    for path in _shipped_text_files(root):
        rel_file = path.relative_to(root).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in SCRIPT_REF_RE.finditer(line):
                token = match.group(1)
                if token in GENERIC_PLACEHOLDER_REFS:
                    continue
                if "/" in token:
                    normalized = token
                    for prefix in ("${CLAUDE_PLUGIN_ROOT}/", "<fovea_root>/"):
                        if normalized.startswith(prefix):
                            normalized = normalized.removeprefix(prefix)
                            break
                    if normalized in shipped_rel_paths:
                        continue
                    offenders.append(f"{rel_file}:{lineno}: {token}")
                elif token in shipped_basenames:
                    continue
                elif token in allowlist:
                    used_allowlist.add(token)
                else:
                    offenders.append(f"{rel_file}:{lineno}: {token}")

    stale = set(allowlist) - used_allowlist
    return offenders, stale


def test_shipped_files_do_not_name_retired_project_config_script() -> None:
    named = [
        f"{path.relative_to(ROOT)}:{lineno}"
        for path in _shipped_text_files(ROOT)
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "project-config.sh" in line
    ]
    assert named == []


def test_shipped_prompts_and_skills_name_only_shipped_or_allowlisted_scripts() -> None:
    _, shipped_basenames = _shipped_scripts(ROOT)
    overlap = set(EXTERNAL_HELPER_ALLOWLIST) & shipped_basenames
    assert not overlap, f"shipped scripts must leave EXTERNAL_HELPER_ALLOWLIST: {sorted(overlap)}"
    offenders, stale = audit_shipped_script_references(ROOT, EXTERNAL_HELPER_ALLOWLIST)
    assert not offenders, "Unshipped scripts outside EXTERNAL_HELPER_ALLOWLIST:\n" + "\n".join(offenders)
    assert not stale, f"Unused EXTERNAL_HELPER_ALLOWLIST entries (shrink the allowlist): {sorted(stale)}"


def test_helper_allowlist_entries_have_dispositions_in_adr_0011() -> None:
    adr = (ROOT / "docs" / "adrs" / "0011-dotfiles-helper-script-dispositions.md").read_text(encoding="utf-8")
    section = adr.split("## Helper dispositions", 1)[1].split("### Already-shipped scripts", 1)[0]
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in section.splitlines()
        if line.startswith("| `")
    ]
    valid_dispositions = {"`fovea` subcommand", "`assets/` script", "Dropped"}
    adr_helpers: set[str] = set()
    for row in rows:
        assert len(row) == 5, row
        helper, _callers, disposition, _replacement, ticket = row
        name = helper.strip("`")
        assert disposition in valid_dispositions, f"{name}: invalid disposition {disposition!r}"
        assert ticket, f"{name}: missing M1b ticket"
        adr_helpers.add(name)
    assert len(adr_helpers) == 19
    undocumented = set(EXTERNAL_HELPER_ALLOWLIST) - adr_helpers
    assert not undocumented, f"Allowlisted helpers missing from ADR-0011: {sorted(undocumented)}"


def test_script_audit_catches_unshipped_scripts_and_stale_allowlist(tmp_path: Path) -> None:
    shipped = tmp_path / "assets" / "skills" / "demo" / "shipped-helper.sh"
    shipped.parent.mkdir(parents=True)
    shipped.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

    cmd = tmp_path / "skills" / "demo" / "SKILL.md"
    cmd.parent.mkdir(parents=True)
    cmd.write_text(
        "Run `shipped-helper.sh`, `${CLAUDE_PLUGIN_ROOT}/assets/skills/demo/shipped-helper.sh`, "
        "`<fovea_root>/assets/skills/demo/shipped-helper.sh`, and `legacy-ok.sh`.\n"
        "Example lint: `ruff check path/to/file.py`.\n",
        encoding="utf-8",
    )

    offenders, stale = audit_shipped_script_references(tmp_path, frozenset({"legacy-ok.sh"}))
    assert offenders == []
    assert stale == set()

    # Stale allowlist entries fail so follow-up tickets shrink the allowlist.
    offenders, stale = audit_shipped_script_references(tmp_path, frozenset({"legacy-ok.sh", "retired.sh"}))
    assert offenders == []
    assert stale == {"retired.sh"}

    # Unshipped bare names (including sentence-end punctuation), broken plugin paths, and outside paths fail.
    cmd.write_text(
        "Do not call unshipped-tool.sh.\n"
        "Also avoid `extra-script.py`, `path/to/legacy-helper.sh`, "
        "`${CLAUDE_PLUGIN_ROOT}/assets/skills/demo/missing.sh`, and `~/.local/bin/legacy-ok.sh`.\n",
        encoding="utf-8",
    )
    offenders, _ = audit_shipped_script_references(tmp_path, frozenset({"legacy-ok.sh"}))
    assert offenders == [
        "skills/demo/SKILL.md:1: unshipped-tool.sh",
        "skills/demo/SKILL.md:2: extra-script.py",
        "skills/demo/SKILL.md:2: path/to/legacy-helper.sh",
        "skills/demo/SKILL.md:2: ${CLAUDE_PLUGIN_ROOT}/assets/skills/demo/missing.sh",
        "skills/demo/SKILL.md:2: ~/.local/bin/legacy-ok.sh",
    ]


def test_script_audit_scans_every_shipped_asset_folder(tmp_path: Path) -> None:
    registry = tmp_path / "assets" / "data" / "commands.yaml"
    registry.parent.mkdir(parents=True)
    registry.write_text("demo:\n  source: assets/prompts/demo.md\n  runs: data-helper.sh\n", encoding="utf-8")

    offenders, _ = audit_shipped_script_references(tmp_path, frozenset())
    assert offenders == ["assets/data/commands.yaml:3: data-helper.sh"]


def test_unattended_kickoff_handles_first_review_poll_exits() -> None:
    text = (PROMPTS / "kickoff" / "unattended.md").read_text(encoding="utf-8")
    assert "${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/github-review-poll.sh" in text
    assert "unattended stop procedure" in text
    exits = {line.strip().split("**")[1]: line for line in text.splitlines() if line.strip().startswith("- **")}
    assert "run `/github-review-comments automatically`" in exits["0"]
    assert "`fovea phase --review G" not in text
    assert "stop" in exits["3"].lower()
    assert '"reviewer sign-off"' in exits["3"]
    assert "unattended stop procedure records the round accepted" in exits["3"]
    assert "stop and report" in exits["any other exit"].lower()
    assert "Then print" not in text and "Do not merge" not in text
    assert "github-review-repair-agent" not in text
