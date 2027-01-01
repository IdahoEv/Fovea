"""Tests for `fovea merge`: sync gate, required checks, merge method, and post-merge steps."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import SYSTEM_PATH, git, make_repo, run_cli
from fovea.commands import merge as merge_cmd
from fovea.lifecycle import merge as merge_lc
from fovea.lifecycle import sync_gate as sg
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.settings.layers import load_context
from fovea.settings.resolve import explain_checks

SRC = Path(__file__).resolve().parents[1] / "src"
ENV = LifecycleEnv()

GH_STUB = '''#!{py}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as fh:
    fh.write(" ".join(args) + "\\n")
pr_dir = os.environ["GH_PR_DIR"]

def read_text(name, default=""):
    path = os.path.join(pr_dir, name)
    if not os.path.exists(path):
        return default
    return open(path).read()

def read_json(name, default=None):
    text = read_text(name, "")
    return json.loads(text) if text else default

if args[:2] == ["pr", "view"]:
    target = args[2]
    fields = args[args.index("--json") + 1] if "--json" in args else ""
    if fields == "state":
        err = read_text("state.err")
        if err:
            print(err, file=sys.stderr)
            sys.exit(1)
        state = "MERGED" if os.path.exists(os.path.join(pr_dir, "merged")) else "OPEN"
        print(json.dumps({"state": state}))
        sys.exit(0)
    err = read_text("view-" + target.replace("/", "_") + ".err")
    if err:
        print(err, file=sys.stderr)
        sys.exit(1)
    data = read_json("view-" + target.replace("/", "_") + ".json")
    if data is None:
        print(f'no pull requests found for branch "{target}"', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(data))
    sys.exit(0)
if args[:2] == ["pr", "merge"]:
    if os.path.exists(os.path.join(pr_dir, "merge-fail")):
        print("merge blocked", file=sys.stderr)
        sys.exit(1)
    if not os.path.exists(os.path.join(pr_dir, "queue")):
        open(os.path.join(pr_dir, "merged"), "w").close()
    sys.exit(0)
if args[:2] == ["repo", "view"]:
    data = read_json("repo.json")
    if data is None:
        print("repo view failed", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(data))
    sys.exit(0)
if args[:2] == ["api", "-X"]:
    err = read_text("api.err")
    if err:
        print(err, file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
if len(args) > 1 and args[0] == "api" and args[1].startswith("repos/"):
    err = read_text("ref.err")
    if err:
        print(err, file=sys.stderr)
        sys.exit(1)
    print(open(os.path.join(pr_dir, "ref-sha")).read().strip())
    sys.exit(0)
sys.exit(1)
'''

ALLOWED = dict(mergeCommitAllowed=True, squashMergeAllowed=True, rebaseMergeAllowed=True)


def allowed(**kw: bool) -> dict[str, bool]:
    base = dict(mergeCommitAllowed=False, squashMergeAllowed=False, rebaseMergeAllowed=False)
    base.update(kw)
    return base


def check_run(status: str = "COMPLETED", conclusion: str = "SUCCESS") -> dict[str, str]:
    return {"__typename": "CheckRun", "status": status, "conclusion": conclusion}


@pytest.fixture
def merge_world(
    state_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> SimpleNamespace:
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(GH_STUB.replace("{py}", sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    pr_dir = tmp_path / "gh-state"
    pr_dir.mkdir()
    (pr_dir / "repo.json").write_text(json.dumps(ALLOWED), encoding="utf-8")
    gh_log = tmp_path / "gh.log"
    repo = make_repo(tmp_path / "repo")
    wt = tmp_path / "7-feature"
    git(repo, "worktree", "add", "-q", "-b", "7-feature", str(wt))
    (wt / "feature.txt").write_text("feature\n", encoding="utf-8")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "feature work")
    return SimpleNamespace(
        repo=repo,
        wt=wt,
        tmp=tmp_path,
        bin=bin_dir,
        pr_dir=pr_dir,
        gh_log=gh_log,
    )


def env_for(world: SimpleNamespace) -> dict[str, str]:
    return {
        **os.environ,
        "PATH": os.pathsep.join([str(world.bin), SYSTEM_PATH]),
        "PYTHONPATH": str(SRC) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "GH_LOG": str(world.gh_log),
        "GH_PR_DIR": str(world.pr_dir),
        "FOVEA_MERGE_RETRY_DELAY": "0",
        "SYNC_GATE_RETRY_DELAY": "0",
    }


def env_overrides(world: SimpleNamespace) -> dict[str, str]:
    return {
        "PATH": os.pathsep.join([str(world.bin), SYSTEM_PATH]),
        "GH_LOG": str(world.gh_log),
        "GH_PR_DIR": str(world.pr_dir),
        "FOVEA_MERGE_RETRY_DELAY": "0",
        "SYNC_GATE_RETRY_DELAY": "0",
    }


def run_merge(world: SimpleNamespace, *args: str) -> subprocess.CompletedProcess[str]:
    return run_cli(["merge", "--dir", str(world.wt), *args], cwd=world.wt, env=env_overrides(world))


def run_merge_spawned(world: SimpleNamespace, *args: str) -> subprocess.CompletedProcess[str]:
    """The real `python -m fovea.cli` spawn, kept for a couple of tests so the child wiring stays covered."""
    return subprocess.run(
        [sys.executable, "-m", "fovea.cli", "merge", "--dir", str(world.wt), *args],
        cwd=world.wt,
        env=env_for(world),
        capture_output=True,
        text=True,
        timeout=120,
    )


def gh_calls(world: SimpleNamespace) -> str:
    return world.gh_log.read_text(encoding="utf-8") if world.gh_log.exists() else ""


def view(
    world: SimpleNamespace,
    branch: str = "7-feature",
    *,
    number: int = 5,
    state: str = "OPEN",
    draft: bool = False,
    mergeable: str = "MERGEABLE",
    checks: str = "passing",
    approval: str = "approved",
    head: str | None = None,
    base: str = "main",
) -> str:
    resolved_head = head or git(world.wt, "rev-parse", f"refs/heads/{branch}")
    (world.pr_dir / "ref-sha").write_text(resolved_head, encoding="utf-8")
    rollup: list[dict[str, str]]
    if checks == "passing":
        rollup = [check_run()]
    elif checks == "failing":
        rollup = [check_run(conclusion="FAILURE")]
    elif checks == "pending":
        rollup = [check_run(status="IN_PROGRESS", conclusion="")]
    elif checks == "none":
        rollup = []
    else:
        rollup = [check_run(conclusion="NEW_THING")]
    reviews = [{"state": "APPROVED"}] if approval == "approved" else []
    decision = {"approved": "APPROVED", "changes_requested": "CHANGES_REQUESTED",
                "review_required": "REVIEW_REQUIRED", "none": ""}.get(approval, "")
    data = {
        "number": number,
        "state": state,
        "isDraft": draft,
        "mergeable": mergeable,
        "headRefOid": resolved_head,
        "baseRefName": base,
        "url": f"https://github.example/acme/widget/pull/{number}",
        "title": "PR title",
        "mergedAt": "",
        "reviewDecision": decision,
        "latestReviews": reviews,
        "statusCheckRollup": rollup,
    }
    (world.pr_dir / f"view-{branch.replace('/', '_')}.json").write_text(json.dumps(data), encoding="utf-8")
    return resolved_head


def commit_config(world: SimpleNamespace, text: str, path: str = ".fovea/config.yaml") -> None:
    target = world.wt / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(world.wt, "add", "-A")
    git(world.wt, "commit", "-qm", "config")


def write_user_config(env: dict[str, str], text: str) -> None:
    config = Path(env["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text, encoding="utf-8")


def record_with_reviews(world: SimpleNamespace, reviews: list[dict[str, Any]], settings: dict[str, Any] | None = None) -> None:
    stamped = [{"updated_at": "2026-01-01T00:00:00Z", **review} for review in reviews]
    workstream_lc.create(
        world.wt,
        slug="feature",
        tickets=[],
        branch="7-feature",
        origin="ticket",
        env=ENV,
        reviews=stamped,
        settings=settings,
    )


def test_resolve_method() -> None:
    assert merge_lc.resolve_method("squash", ALLOWED) == ("squash", "")
    assert merge_lc.resolve_method("squash", allowed(mergeCommitAllowed=True)) == ("", "merge-method-not-allowed")
    assert merge_lc.resolve_method(None, ALLOWED) == ("merge", "")
    assert merge_lc.resolve_method(None, allowed(rebaseMergeAllowed=True)) == ("rebase", "")
    assert merge_lc.resolve_method(None, allowed(squashMergeAllowed=True, rebaseMergeAllowed=True)) == (
        "",
        "merge-method-ambiguous",
    )
    assert merge_lc.resolve_method("squash", None) == ("squash", "")
    assert merge_lc.resolve_method(None, None) == ("", "merge-method-unknown")
    assert merge_lc.resolve_method("banana", ALLOWED) == ("", "merge-method-not-allowed")


def test_sync_gate_each_refusal_has_its_own_verdict() -> None:
    def facts(**kw: Any) -> sg.Facts:
        base: dict[str, Any] = dict(
            dirty=[], head="aaa", pr_found=True, gh_ok=True, pr_number="5",
            pr_state="OPEN", is_draft=False, mergeable="MERGEABLE",
            pr_head="aaa", head_vs_pr="equal", base="main",
        )
        base.update(kw)
        return sg.Facts(**base)

    cases = {
        "ready": dict(),
        "dirty": dict(dirty=[" M a.txt"]),
        "status-unknown": dict(status_ok=False),
        "in-progress": dict(operation="merge"),
        "unknown": dict(gh_ok=False),
        "no-pr": dict(pr_found=False),
        "already-merged": dict(pr_state="MERGED"),
        "closed": dict(pr_state="CLOSED"),
        "draft": dict(is_draft=True),
        "unpushed": dict(head_vs_pr="ahead", pr_head="bbb"),
        "behind-pr": dict(head_vs_pr="behind", pr_head="bbb"),
        "diverged": dict(head_vs_pr="diverged", pr_head="bbb"),
        "conflict": dict(mergeable="CONFLICTING"),
        "mergeable-unknown": dict(mergeable="UNKNOWN"),
    }
    for want, kw in cases.items():
        assert sg.choose_verdict(facts(**kw))[0] == want
    assert sg.choose_verdict(facts(dirty=["?? x"], pr_state="MERGED"))[0] == "dirty"
    assert "/sync" in sg.choose_verdict(facts(mergeable="CONFLICTING"))[1]


def test_sync_gate_indicator_states_match_verdicts() -> None:
    cases = {
        "clean": (dict(head_vs_pr="equal"), "ready"),
        "dirty": (dict(dirty=[" M a.txt"]), "dirty"),
        "ahead": (dict(head_vs_pr="ahead", pr_head="bbb"), "unpushed"),
        "behind": (dict(head_vs_pr="behind", pr_head="bbb"), "behind-pr"),
        "diverged": (dict(head_vs_pr="diverged", pr_head="bbb"), "diverged"),
    }
    for state, (kw, verdict) in cases.items():
        facts = sg.Facts(head="aaa", pr_found=True, pr_state="OPEN", mergeable="MERGEABLE", **kw)
        assert sg.indicator_state(facts) == state
        assert sg.choose_verdict(facts)[0] == verdict
    assert set(sg.LOCAL_VERDICTS) == set(sg.INDICATOR_STATES)


def _required_context(tmp_path: Path, *, base: bool = False, settings: dict[str, Any] | None = None):
    wt = tmp_path / "wt"
    cfg = wt / ".fovea" / "config.yaml"
    cfg.parent.mkdir(parents=True)
    text = (
        "reviews:\n"
        "  audit:\n"
        "    source: local\n"
        "    reviewer: security-audit\n"
        "    required: true\n"
        "merge:\n"
        "  conditions:\n"
        "    checks:\n"
        "      required: true\n"
    )
    if base:
        cfg.write_text("{}\n", encoding="utf-8")
        ctx = load_context(
            worktree=wt,
            base_repo_yaml=text,
            base_repo_file=f"{wt}/.fovea/config.yaml (base branch)",
            xdg_config_home=tmp_path / "xdg",
        )
    else:
        cfg.write_text(text, encoding="utf-8")
        ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "xdg", workstream_settings=settings)
    return ctx, cfg


def test_required_review_accepted_passes_and_planned_fails(tmp_path: Path) -> None:
    ctx, cfg = _required_context(tmp_path)
    accepted = {"reviews": [{"source": "local", "reviewer": "security-audit", "status": "accepted", "round": 1}]}
    failures = merge_lc.evaluate_required_checks(ctx, accepted, conditions={"checks": "passing"})
    assert failures == ()

    planned = {"reviews": [{"source": "local", "reviewer": "security-audit", "status": "planned", "round": 0}]}
    failures = merge_lc.evaluate_required_checks(ctx, planned, conditions={"checks": "passing"})
    assert [f.key for f in failures] == ["reviews.audit.required"]
    failure = failures[0]
    assert (failure.status, failure.state) == ("unmet", "planned, round 0")
    assert failure.file.startswith(str(cfg))
    assert failure.line == 5
    assert failure.location == f"{cfg}:5"


def test_unnamed_review_entry_does_not_satisfy_named_required_review(tmp_path: Path) -> None:
    ctx, _ = _required_context(tmp_path)
    unnamed = {"reviews": [{"source": "local", "status": "accepted", "round": 1}]}
    failures = merge_lc.evaluate_required_checks(ctx, unnamed, conditions={"checks": "passing"})
    assert [f.key for f in failures] == ["reviews.audit.required"]
    assert failures[0].state == "no local/security-audit review recorded"


def test_required_review_unknown_when_record_or_condition_state_missing(tmp_path: Path) -> None:
    ctx, _ = _required_context(tmp_path)
    failures = merge_lc.evaluate_required_checks(ctx, None, conditions={"checks": "passing"})
    by_key = {f.key: f for f in failures}
    assert by_key["reviews.audit.required"].status == "unknown"
    assert by_key["reviews.audit.required"].unknown is True

    failures = merge_lc.evaluate_required_checks(
        ctx, {"reviews": []}, record_error="bad json", conditions=None
    )
    assert {f.status for f in failures} == {"unknown"}
    assert {f.key for f in failures} == {"reviews.audit.required", "merge.conditions.checks.required"}


def test_required_condition_failing_and_unknown(tmp_path: Path) -> None:
    ctx, cfg = _required_context(tmp_path)
    record = {"reviews": [{"source": "local", "reviewer": "security-audit", "status": "accepted", "round": 1}]}
    failing = merge_lc.evaluate_required_checks(ctx, record, conditions={"checks": "failing"})
    assert [(f.key, f.status, f.state, f.line) for f in failing] == [
        ("merge.conditions.checks.required", "unmet", "failing", 9)
    ]
    unknown = merge_lc.evaluate_required_checks(ctx, record, conditions={"checks": "unknown"})
    assert [(f.key, f.status) for f in unknown] == [("merge.conditions.checks.required", "unknown")]
    assert unknown[0].file.startswith(str(cfg))


def test_waived_required_checks_do_not_block(tmp_path: Path) -> None:
    ctx, _ = _required_context(
        tmp_path,
        settings={
            "reviews": {"audit": {"required": False}},
            "merge": {"conditions": {"checks": {"required": False}}},
        },
    )
    assert explain_checks(ctx)
    failures = merge_lc.evaluate_required_checks(
        ctx, {"reviews": []}, conditions={"checks": "failing", "approval": "none", "clean": "conflicting"}
    )
    assert failures == ()


def test_base_branch_required_check_keeps_base_location(tmp_path: Path) -> None:
    ctx, cfg = _required_context(tmp_path, base=True)
    failures = merge_lc.evaluate_required_checks(
        ctx, {"reviews": []}, conditions={"checks": "passing"}
    )
    failure = next(f for f in failures if f.key == "reviews.audit.required")
    assert failure.location == f"{cfg}:5 (base branch)"
    assert "base branch" in failure.location


def test_success_merges_verifies_and_deletes_remote_branch(merge_world: SimpleNamespace) -> None:
    head = view(merge_world)
    result = run_merge_spawned(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = gh_calls(merge_world)
    assert f"pr merge 5 --merge --match-head-commit {head}" in calls
    assert "api -X DELETE" in calls
    assert "refs/heads/7-feature" in calls
    assert "--delete-branch" not in calls
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 1
    assert lines[0] == "Merged #5 (merge) into main; remote branch deleted"
    assert merge_world.wt.exists()


def test_merging_updates_the_workstream_pr_record(merge_world: SimpleNamespace) -> None:
    record_with_reviews(
        merge_world,
        [],
    )
    data = json.loads((merge_world.wt / ".workstream.json").read_text(encoding="utf-8"))
    data["prs"] = [{"number": 5, "state": "open"}]
    (merge_world.wt / ".workstream.json").write_text(json.dumps(data), encoding="utf-8")
    view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    after = json.loads((merge_world.wt / ".workstream.json").read_text(encoding="utf-8"))
    assert after["prs"][-1]["state"] == "merged"
    assert after["prs"][-1]["merged_at"]


def test_record_merged_ignores_unreadable_workstream(tmp_path: Path) -> None:
    (tmp_path / ".workstream.json").write_text("{bad", encoding="utf-8")
    merge_cmd._record_merged(tmp_path, None)


def test_detached_head_is_usage_error_even_with_branch_flag(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    git(merge_world.wt, "checkout", "-q", "--detach")
    result = run_merge(merge_world, "--branch", "7-feature")
    assert result.returncode == 1
    assert "detached HEAD" in result.stderr
    assert "pr merge" not in gh_calls(merge_world)


def test_branch_flag_must_match_checked_out_branch(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    git(merge_world.wt, "checkout", "-q", "-b", "other")
    result = run_merge(merge_world, "--branch", "7-feature")
    assert result.returncode == 1
    assert "--branch 7-feature differs" in result.stderr
    assert "pr view" not in gh_calls(merge_world)
    assert "pr merge" not in gh_calls(merge_world)


def test_branch_flag_naming_checked_out_branch_is_accepted(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    result = run_merge(merge_world, "--branch", "7-feature")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Merged #5" in result.stdout


def test_configured_squash_method_is_used(merge_world: SimpleNamespace) -> None:
    write_user_config(env_for(merge_world), "git:\n  merge_method: squash\n")
    head = view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"pr merge 5 --squash --match-head-commit {head}" in gh_calls(merge_world)


def test_invalid_configured_method_is_usage_error(merge_world: SimpleNamespace) -> None:
    write_user_config(env_for(merge_world), "git:\n  merge_method: yolo\n")
    view(merge_world)
    result = run_merge_spawned(merge_world)
    assert result.returncode == 1
    assert "git.merge_method" in result.stderr
    assert "pr merge" not in gh_calls(merge_world)
    assert "api -X" not in gh_calls(merge_world)


def test_every_sync_gate_refusal_stops_without_merging(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.wt / "scratch.txt").write_text("x", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=dirty" in result.stdout
    assert "reason=" in result.stdout
    assert "dirty=scratch.txt" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)
    assert "api -X" not in gh_calls(merge_world)
    assert (merge_world.wt / "scratch.txt").exists()


def test_sync_gate_detects_unpushed_and_diverged_commits(merge_world: SimpleNamespace) -> None:
    old_head = view(merge_world)
    (merge_world.wt / "more.txt").write_text("more\n", encoding="utf-8")
    git(merge_world.wt, "add", ".")
    git(merge_world.wt, "commit", "-qm", "more")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=unpushed" in result.stdout
    assert f"pr_head={old_head}" in result.stdout
    assert f"head={git(merge_world.wt, 'rev-parse', 'HEAD')}" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)

    new_head = git(merge_world.wt, "rev-parse", "HEAD")
    git(merge_world.wt, "reset", "-q", "--hard", "HEAD~1")
    view(merge_world, head=new_head)
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=behind-pr" in result.stdout
    assert f"pr_head={new_head}" in result.stdout
    assert f"head={old_head}" in result.stdout
    assert old_head != new_head


def test_unreadable_git_status_stops_before_github(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    real_git = shutil.which("git")
    assert real_git
    stub = merge_world.bin / "git"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "if sys.argv[1:3] == ['status', '--porcelain']:\n"
        "    print('fatal: Unable to create index.lock', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=status-unknown" in result.stdout
    assert "pr view" not in gh_calls(merge_world)
    assert "pr merge" not in gh_calls(merge_world)


def test_paused_merge_with_clean_status_stops_before_github(merge_world: SimpleNamespace) -> None:
    (merge_world.repo / "feature.txt").write_text("main side\n", encoding="utf-8")
    git(merge_world.repo, "add", "feature.txt")
    git(merge_world.repo, "commit", "-qm", "main side")
    (merge_world.wt / "feature.txt").write_text("feature side\n", encoding="utf-8")
    git(merge_world.wt, "add", "feature.txt")
    git(merge_world.wt, "commit", "-qm", "feature side")
    view(merge_world)
    conflict = subprocess.run(
        ["git", "merge", "main"], cwd=merge_world.wt, capture_output=True, text=True, check=False
    )
    assert conflict.returncode != 0
    git(merge_world.wt, "checkout", "--ours", "feature.txt")
    git(merge_world.wt, "add", "feature.txt")
    assert git(merge_world.wt, "status", "--porcelain") == ""
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=in-progress" in result.stdout
    assert "pr view" not in gh_calls(merge_world)
    assert "pr merge" not in gh_calls(merge_world)


def test_sync_gate_unknown_pr_lookup_stops(merge_world: SimpleNamespace) -> None:
    (merge_world.pr_dir / "view-7-feature.err").write_text("HTTP 502", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=unknown" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)


def test_conflict_points_at_sync(merge_world: SimpleNamespace) -> None:
    view(merge_world, mergeable="CONFLICTING")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=conflict" in result.stdout
    assert "/sync" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)


def test_ambiguous_method_stops_before_merging(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "repo.json").write_text(
        json.dumps(allowed(squashMergeAllowed=True, rebaseMergeAllowed=True)), encoding="utf-8"
    )
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=merge-method-ambiguous" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)


def test_merge_failure_stops_and_keeps_branch(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "merge-fail").write_text("", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=merge-failed" in result.stdout
    assert "api -X" not in gh_calls(merge_world)


def test_queued_merge_is_not_merged_and_keeps_branch(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "queue").write_text("", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=not-merged" in result.stdout
    assert "api -X" not in gh_calls(merge_world)


def test_unreadable_post_merge_state_is_unknown_and_keeps_branch(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "state.err").write_text("HTTP 502", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "stopped=merge-state-unknown" in result.stdout
    assert "not-merged" not in result.stdout
    assert "api -X" not in gh_calls(merge_world)


def test_remote_branch_already_deleted_by_provider_is_fine(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "api.err").write_text("HTTP 422: Reference does not exist", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr


def test_moved_remote_branch_is_not_deleted(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "ref-sha").write_text("0" * 40, encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "api -X" not in gh_calls(merge_world)
    assert "warning=remote-branch-not-deleted" in result.stdout


def test_remote_branch_already_gone_skips_delete(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "ref.err").write_text("gh: Not Found (HTTP 404)", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "api -X" not in gh_calls(merge_world)
    assert "warning=" not in result.stdout


def test_branch_delete_failure_warns_but_reports_merged(merge_world: SimpleNamespace) -> None:
    view(merge_world)
    (merge_world.pr_dir / "api.err").write_text("HTTP 403: forbidden", encoding="utf-8")
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Merged #5" in result.stdout
    assert "warning=remote-branch-not-deleted: HTTP 403: forbidden" in result.stdout


REQUIRED_CONFIG = (
    "reviews:\n"
    "  audit:\n"
    "    source: local\n"
    "    reviewer: security-audit\n"
    "    required: true\n"
    "merge:\n"
    "  conditions:\n"
    "    checks:\n"
    "      required: true\n"
)


def test_merge_refuses_unmet_required_review_and_names_setting_and_location(
    merge_world: SimpleNamespace,
) -> None:
    commit_config(merge_world, REQUIRED_CONFIG)
    record_with_reviews(
        merge_world,
        [{"source": "local", "reviewer": "security-audit", "status": "planned", "round": 0}],
    )
    view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 2
    cfg = merge_world.wt / ".fovea/config.yaml"
    assert "fovea merge: blocked by reviews.audit.required" in result.stdout
    assert f"{cfg}:5" in result.stdout
    assert "planned, round 0" in result.stdout
    assert "stopped=required-checks" in result.stdout
    assert "reviews.audit.required unmet" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)
    assert "api -X" not in gh_calls(merge_world)


def test_unparsable_config_blocks_merge(merge_world: SimpleNamespace) -> None:
    commit_config(merge_world, "reviews:\n  audit:\n    source: local\n    required: true\n  bad: [\n")
    view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 1
    cfg = merge_world.wt / ".fovea/config.yaml"
    assert f"{cfg}:" in result.stderr
    assert "YAML parse error" in result.stderr
    assert "pr merge" not in gh_calls(merge_world)
    assert "api -X" not in gh_calls(merge_world)


def test_invalid_required_value_blocks_merge_naming_setting_and_location(
    merge_world: SimpleNamespace,
) -> None:
    commit_config(
        merge_world,
        "reviews:\n  audit:\n    source: local\n    reviewer: security-audit\n    required: \"true\"\n",
    )
    view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 1
    cfg = merge_world.wt / ".fovea/config.yaml"
    assert "reviews.audit.required" in result.stderr
    assert f"{cfg}:5" in result.stderr
    assert "pr merge" not in gh_calls(merge_world)
    assert "api -X" not in gh_calls(merge_world)


def test_merge_refuses_unknown_required_condition(merge_world: SimpleNamespace) -> None:
    commit_config(merge_world, REQUIRED_CONFIG)
    record_with_reviews(
        merge_world,
        [{"source": "local", "reviewer": "security-audit", "status": "accepted", "round": 1}],
    )
    view(merge_world, checks="unknown")
    result = run_merge(merge_world)
    assert result.returncode == 2
    cfg = merge_world.wt / ".fovea/config.yaml"
    assert "fovea merge: blocked by merge.conditions.checks.required" in result.stdout
    assert f"{cfg}:9" in result.stdout
    assert "merge.conditions.checks.required unknown" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)


def test_merge_refuses_unmet_clean_condition_naming_setting(merge_world: SimpleNamespace) -> None:
    commit_config(
        merge_world,
        "merge:\n  conditions:\n    clean:\n      required: true\n",
    )
    view(merge_world, mergeable="CONFLICTING")
    result = run_merge(merge_world)
    assert result.returncode == 2
    cfg = merge_world.wt / ".fovea/config.yaml"
    assert "blocked by merge.conditions.clean.required" in result.stdout
    assert f"{cfg}:4" in result.stdout
    assert "merge.conditions.clean.required unmet" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)


def test_waived_required_checks_allow_merge(merge_world: SimpleNamespace) -> None:
    commit_config(merge_world, REQUIRED_CONFIG)
    record_with_reviews(
        merge_world,
        [{"source": "local", "reviewer": "security-audit", "status": "planned", "round": 0}],
        settings={
            "reviews": {"audit": {"required": False}},
            "merge": {"conditions": {"checks": {"required": False}}},
        },
    )
    view(merge_world, checks="failing")
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Merged #5" in result.stdout
    assert "pr merge" in gh_calls(merge_world)


def test_required_review_acceptance_allows_merge(merge_world: SimpleNamespace) -> None:
    commit_config(merge_world, REQUIRED_CONFIG)
    record_with_reviews(
        merge_world,
        [{"source": "local", "reviewer": "security-audit", "status": "accepted", "round": 1}],
    )
    view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr


def test_base_branch_required_check_blocks_even_when_worktree_removes_it(
    merge_world: SimpleNamespace,
) -> None:
    cfg_main = merge_world.repo / ".fovea" / "config.yaml"
    cfg_main.parent.mkdir(parents=True)
    cfg_main.write_text(REQUIRED_CONFIG, encoding="utf-8")
    git(merge_world.repo, "add", ".")
    git(merge_world.repo, "commit", "-qm", "require audit on main")
    (merge_world.wt / ".fovea").mkdir(parents=True)
    (merge_world.wt / ".fovea" / "config.yaml").write_text("{}\n", encoding="utf-8")
    git(merge_world.wt, "add", ".")
    git(merge_world.wt, "commit", "-qm", "remove config on feature")
    record_with_reviews(merge_world, [])
    view(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "blocked by reviews.audit.required" in result.stdout
    assert "base branch" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)


def _install_fetch_stub(world: SimpleNamespace, *, fail: bool = False) -> Path:
    real_git = shutil.which("git")
    assert real_git
    fetch_log = world.pr_dir / "fetch.log"
    body = (
        "#!/bin/sh\n"
        'if [ "$1" = "fetch" ]; then\n'
        f'  echo "$*" >> "{fetch_log}"\n'
        f"  exit {1 if fail else 0}\n"
        "fi\n"
        f'exec "{real_git}" "$@"\n'
    )
    stub = world.bin / "git"
    stub.write_text(body, encoding="utf-8")
    stub.chmod(0o755)
    return fetch_log


def test_pr_base_is_fetched_when_a_tracking_ref_exists(merge_world: SimpleNamespace) -> None:
    head = view(merge_world)
    git(merge_world.wt, "update-ref", "refs/remotes/origin/main", head)
    fetch_log = _install_fetch_stub(merge_world)
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fetch -q origin +refs/heads/main:refs/remotes/origin/main" in fetch_log.read_text(
        encoding="utf-8"
    )


def test_pr_base_fetch_failure_stops_before_merging(merge_world: SimpleNamespace) -> None:
    head = view(merge_world)
    git(merge_world.wt, "update-ref", "refs/remotes/origin/main", head)
    fetch_log = _install_fetch_stub(merge_world, fail=True)
    result = run_merge(merge_world)
    assert result.returncode == 1
    assert "git fetch origin main failed" in result.stderr
    assert fetch_log.exists()
    assert "pr merge" not in gh_calls(merge_world)


def test_invalid_default_branch_config_does_not_block_merge_targeting_other_base(
    merge_world: SimpleNamespace,
) -> None:
    cfg_main = merge_world.repo / ".fovea" / "config.yaml"
    cfg_main.parent.mkdir(parents=True)
    cfg_main.write_text("reviews:\n  bad: [\n", encoding="utf-8")
    git(merge_world.repo, "add", ".")
    git(merge_world.repo, "commit", "-qm", "broken default config")
    git(merge_world.repo, "checkout", "-q", "-b", "release")
    cfg_main.write_text("{}\n", encoding="utf-8")
    git(merge_world.repo, "add", ".")
    git(merge_world.repo, "commit", "-qm", "clean release config")
    git(merge_world.repo, "checkout", "-q", "main")
    view(merge_world, base="release")
    result = run_merge(merge_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Merged #5" in result.stdout


def test_pr_base_branch_required_check_is_loaded_instead_of_default_branch(
    merge_world: SimpleNamespace,
) -> None:
    git(merge_world.repo, "checkout", "-q", "-b", "release")
    cfg_release = merge_world.repo / ".fovea" / "config.yaml"
    cfg_release.parent.mkdir(parents=True)
    cfg_release.write_text(REQUIRED_CONFIG, encoding="utf-8")
    git(merge_world.repo, "add", ".")
    git(merge_world.repo, "commit", "-qm", "require audit on release")
    git(merge_world.repo, "checkout", "-q", "main")
    record_with_reviews(merge_world, [])
    view(merge_world, base="release")
    result = run_merge(merge_world)
    assert result.returncode == 2
    assert "blocked by reviews.audit.required" in result.stdout
    assert "base branch" in result.stdout
    assert "pr merge" not in gh_calls(merge_world)
