"""`fovea tracker` and `fovea repo-facts` (ADR-0011)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from conftest import git, make_repo
from fovea import cli

FAKE_GH = r'''#!{py}
import json, os, sys
args = sys.argv[1:]
data = json.load(open(os.environ["FAKE_GH_DATA"]))
def opt(name):
    return args[args.index(name) + 1]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
if args[:2] == ["issue", "list"]:
    if data.get("fail_list"):
        sys.exit("boom")
    state = opt("--state")
    rows = [i for i in data["issues"] if state == "all" or i["state"].lower() == state]
    print(json.dumps(rows[: int(opt("--limit"))]))
elif args[:2] == ["issue", "create"]:
    labels = [args[n + 1] for n, a in enumerate(args) if a == "--label"]
    if any(label in data.get("missing_labels", []) for label in labels):
        sys.exit("could not add label")
    if data.get("fail_create"):
        sys.exit("boom")
    number = 100 + len(data["issues"])
    data["issues"].append({{"number": number, "title": opt("--title"), "state": "OPEN", "body": sys.stdin.read(),
                            "labels": [{{"name": l}} for l in labels], "url": f"https://gh.example/i/{{number}}",
                            "updatedAt": "2026-01-01T00:00:00Z"}})
    json.dump(data, open(os.environ["FAKE_GH_DATA"], "w"))
    print(f"https://gh.example/acme/widget/issues/{{number}}")
else:
    sys.exit(f"fake gh: unsupported {{args}}")
'''


class FakeGh:
    def __init__(self, root: Path) -> None:
        self.data_path = root / "gh-data.json"
        self.log_path = root / "gh-log.jsonl"
        self.set()

    def set(self, issues: list[dict[str, object]] | None = None, **flags: object) -> None:
        self.data_path.write_text(json.dumps({"issues": issues or [], **flags}), encoding="utf-8")

    def issues(self) -> list[dict[str, object]]:
        issues: list[dict[str, object]] = json.loads(self.data_path.read_text())["issues"]
        return issues


def issue(number: int, state: str = "OPEN", body: str = "") -> dict[str, object]:
    return {"number": number, "title": f"Issue {number}", "state": state, "body": body,
            "labels": [{"name": "bug"}], "url": f"https://gh.example/i/{number}",
            "updatedAt": "2026-01-01T00:00:00Z"}


@pytest.fixture
def gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "gh"
    exe.write_text(FAKE_GH.format(py=sys.executable), encoding="utf-8")
    exe.chmod(0o755)
    fake = FakeGh(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH_DATA", str(fake.data_path))
    monkeypatch.setenv("FAKE_GH_LOG", str(fake.log_path))
    return fake


@pytest.fixture
def repo(tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = make_repo(tmp_path / "widget")
    monkeypatch.chdir(path)
    return path


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_list_prints_open_issues_in_the_neutral_shape(
    repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    gh.set([issue(1), issue(2, "CLOSED")])
    rc, out, _ = run(capsys, "tracker", "list")
    assert rc == 0
    assert json.loads(out) == {
        "truncated": False,
        "issues": [{"id": 1, "title": "Issue 1", "state": "OPEN", "labels": ["bug"],
                    "url": "https://gh.example/i/1", "updated": "2026-01-01T00:00:00Z", "body": ""}],
    }


def test_list_reports_truncation(repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str]) -> None:
    gh.set([issue(1), issue(2), issue(3)])
    rc, out, _ = run(capsys, "tracker", "list", "--limit", "2")
    page = json.loads(out)
    assert rc == 0
    assert page["truncated"] is True
    assert [i["id"] for i in page["issues"]] == [1, 2]


def test_list_failure_exits_one(repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str]) -> None:
    gh.set(fail_list=True)
    rc, out, err = run(capsys, "tracker", "list")
    assert (rc, out) == (1, "")
    assert "boom" in err


@pytest.mark.parametrize("provider", ["shortcut", "github-mcp"])
def test_provider_without_listing_or_creation_exits_two(
    repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str], tmp_path: Path, provider: str
) -> None:
    body = tmp_path / "body.md"
    body.write_text("b", encoding="utf-8")
    assert run(capsys, "tracker", "list", "--provider", provider)[0] == 2
    assert run(capsys, "tracker", "create", "--title", "T", "--body-file", str(body), "--provider", provider)[0] == 2
    assert gh.issues() == []


def test_provider_comes_from_settings(repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str]) -> None:
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("tracker:\n  provider: shortcut\n", encoding="utf-8")
    assert run(capsys, "tracker", "list")[0] == 2


def test_create_prints_id_and_url(
    repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    body = tmp_path / "body.md"
    body.write_text("The body\n", encoding="utf-8")
    rc, out, _ = run(capsys, "tracker", "create", "--title", "New", "--body-file", str(body), "--label", "debt")
    assert rc == 0
    assert json.loads(out) == {"id": 100, "url": "https://gh.example/acme/widget/issues/100"}
    assert gh.issues()[0]["body"] == "The body\n"
    assert gh.issues()[0]["labels"] == [{"name": "debt"}]


def test_create_with_unreadable_body_file_exits_one(
    repo: Path, gh: FakeGh, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rc, _, err = run(capsys, "tracker", "create", "--title", "T", "--body-file", str(tmp_path / "missing"))
    assert rc == 1
    assert "missing" in err


def test_repo_facts_reports_default_branch_and_metadata(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    git(repo, "checkout", "-q", "-b", "feature")
    rc, out, _ = run(capsys, "repo-facts")
    facts = json.loads(out)
    assert rc == 0
    assert facts["repo"] == "acme/widget"
    assert facts["default_branch"] == "main"
    assert facts["branch"] == "feature"
    assert facts["root"] == str(repo.resolve())
    assert facts["dirty"] is False


def test_repo_facts_default_branch_prefers_origin_head(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    git(repo, "update-ref", "refs/remotes/origin/development", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/development")
    assert run(capsys, "repo-facts", "default-branch")[:2] == (0, "development\n")


def test_repo_facts_fails_when_no_default_branch_resolves(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    git(repo, "branch", "-m", "develop")
    rc, out, err = run(capsys, "repo-facts")
    assert (rc, out) == (1, "")
    assert "default branch" in err


def test_repo_facts_outside_a_repo_exits_one(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "repo-facts", "--dir", str(tmp_path))[0] == 1
