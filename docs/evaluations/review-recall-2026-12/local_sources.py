"""Local reviewer findings, from the telemetry log and surviving lens transcripts."""

import json
import re
from pathlib import Path

from records import lens_name

_REVIEW_AGENT = re.compile(r"(pr-(reviewer|lens)-|-reviewer$)")


_WORKTREE = re.compile(r"/Development/([^/\s`'\"]+)/([^/\s`'\"]+)/")


def repo_of(cwd):
    match = re.search(r"/Development/([^/]+)", cwd or "")
    return f"IdahoEv/{match.group(1)}" if match else None


def worktree_of(text, cwd, branch):
    """A lens launched from the main checkout names its real worktree only in its paths."""
    if branch and branch not in ("main", "HEAD"):
        return repo_of(cwd), branch
    for repo, directory in _WORKTREE.findall(f"{cwd}/ {text}"):
        if directory != "main":
            return f"IdahoEv/{repo}", directory
    return repo_of(cwd), branch


def relative(path):
    if not path.startswith("/"):
        return path.removeprefix("./")
    return re.sub(rf"^.*?{_WORKTREE.pattern}", "", path)


def _finding(found, repo, branch, ts, lens):
    path = relative(found["path"])
    claim = found["claim"].removeprefix(f"{found['path']}: ")
    return {"repo": repo, "branch": branch, "ts": ts, "lenses": [lens],
            "path": path, "line": found["line"], "claim": claim}


def codex_findings(directory, parse_report):
    """Finding lines in any assistant message of a Codex session."""
    out = []
    for path in Path(directory).glob("*.jsonl"):
        with open(path, errors="replace") as handle:
            entries = [json.loads(line) for line in handle]
        meta = entries[0].get("payload") or {}
        cwd = meta.get("cwd", "")
        for entry in entries:
            payload = entry.get("payload") or {}
            if payload.get("role") != "assistant":
                continue
            text = "\n".join(c.get("text", "") for c in payload.get("content") or [])
            repo, branch = worktree_of(text, cwd, (meta.get("git") or {}).get("branch"))
            out += [_finding(f, repo, branch, entry.get("timestamp", ""), "codex")
                    for f in parse_report(text)]
    return out


def transcript_findings(directory, read_transcript, parse_report):
    """Findings as the lenses raised them, before triage."""
    out = []
    for meta in Path(directory).glob("*.meta.json"):
        agent = json.loads(meta.read_text()).get("agentType", "")
        path = meta.with_name(meta.name.replace(".meta.json", ".jsonl"))
        if not _REVIEW_AGENT.search(agent) or not path.exists():
            continue
        with open(path, errors="replace") as handle:
            head = json.loads(handle.readline())
        report = read_transcript(str(path))["report"] or ""
        repo, branch = worktree_of(report, head.get("cwd", ""), head.get("gitBranch"))
        out += [_finding(f, repo, branch, head.get("timestamp", ""), lens_name(agent))
                for f in parse_report(report)]
    return out
