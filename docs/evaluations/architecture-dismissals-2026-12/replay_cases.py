"""Choose past PRs to replay and check each out as its first review saw it."""

import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path

from classify import architecture, is_dismissed


def first_round_sha(events):
    starts = [e for e in events
              if e["event"] == "review.round" and e.get("state") == "start" and e.get("sha")]
    return min(starts, key=lambda e: e["ts"])["sha"] if starts else None


def first_report(reports, events):
    """Findings of the lens run made during the first round, on unfixed code."""
    starts = sorted(e["ts"] for e in events
                    if e["event"] == "review.round" and e.get("state") == "start")
    if not starts:
        return None
    end = starts[1] if len(starts) > 1 else "9999"
    during = [r for r in reports if starts[0] <= r["ts"] < end]
    return min(during, key=lambda r: r["ts"])["findings"] if during else None


def ticket_number(branch):
    found = re.match(r"Is(\d+)", branch)
    return int(found[1]) if found else None


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def has_commit(repo, sha):
    done = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
                          capture_output=True)
    return done.returncode == 0


def targets(findings):
    """First-round fixed findings with enough text to be matched against."""
    return {
        f"h{i}": {"path": f["path"], "line": f["line"], "claim": f["claim"]}
        for i, f in enumerate(findings)
        if f["claim"] and f["verdict"] == "fixed" and not is_dismissed(f)
        and str(f["round"]) == "1"
    }


def _pull_requests(data):
    out = {}
    for path in sorted(Path(data, "github").glob("*.json")):
        pr = json.loads(path.read_text())
        out.setdefault((pr["repo"], pr["branch"]), pr)
    return out


def select(events, data, repos_root):
    """PRs with a dismissed architecture finding whose first-round code survives."""
    findings, rounds = defaultdict(list), defaultdict(list)
    for finding in architecture(events):
        findings[(finding["repo"], finding["branch"])].append(finding)
    for event in events:
        rounds[(event.get("repo"), event.get("branch"))].append(event)
    prs = _pull_requests(data)
    for key, found in sorted(findings.items()):
        sha = first_round_sha(rounds[key])
        if key not in prs or sha is None or not any(map(is_dismissed, found)):
            continue
        source = Path(repos_root) / key[0].split("/")[1] / "main"
        if has_commit(source, sha):
            yield {"repo": key[0], "branch": key[1], "sha": sha, "source": source,
                   "number": prs[key]["number"], "created": prs[key]["meta"]["createdAt"],
                   "targets": targets(found), "rounds": rounds[key]}


def checkout(case, work):
    """A detached copy of the source repo at the reviewed commit; returns (path, base)."""
    target = Path(work) / f"{case['repo'].split('/')[1]}-{case['number']}"
    if not target.exists():
        subprocess.run(["git", "clone", "--quiet", "--shared", "--no-checkout",
                        str(case["source"]), str(target)], check=True, capture_output=True)
        git(target, "checkout", "--quiet", "--detach", case["sha"])
    main = git(case["source"], "rev-list", "-1", "--first-parent",
               f"--before={case['created']}", "origin/main")
    return target, git(target, "merge-base", case["sha"], main)
