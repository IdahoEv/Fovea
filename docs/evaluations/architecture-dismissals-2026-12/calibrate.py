"""Compare a triager's verdicts with logged ones on findings the study already holds.

No review is rerun: full finding text comes from the saved lens transcripts.
"""

import argparse
import json
import random
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import triage
from classify import architecture, is_dismissed, load_events
from replay import ROOT, ticket
from replay_cases import checkout, has_commit, ticket_number

PROCEDURE = "assets/skills/local-review-cycle-procedure/SKILL.md"


def match_raw(logged, raw):
    """The full text of the nearest raised finding in the same file, within 15 lines."""
    if not logged["path"] or logged["line"] is None:
        return None
    near = [(abs(r["line"] - int(logged["line"])), r["text"]) for r in raw
            if r["path"] == logged["path"] and r["line"] is not None]
    near = [pair for pair in near if pair[0] <= 15]
    return min(near)[1] if near else None


def round_sha(events, finding):
    starts = [e for e in events
              if e["event"] == "review.round" and e.get("state") == "start" and e.get("sha")
              and str(e.get("round")) == str(finding["round"]) and e["ts"] <= finding["ts"]]
    return max(starts, key=lambda e: e["ts"])["sha"] if starts else None


def agreement(pairs):
    """(agreeing, total) for each logged class, and how often the triager dismisses."""
    fixed = [v for logged, v in pairs if logged == "fixed"]
    dismissed = [v for logged, v in pairs if logged == "dismissed"]
    return {"fixed_kept": (sum(v != "dismiss" for v in fixed), len(fixed)),
            "dismissed_dropped": (sum(v == "dismiss" for v in dismissed), len(dismissed)),
            "dismiss_rate": (sum(v == "dismiss" for _, v in pairs), len(pairs))}


def raised_text(data, dotfiles_lib):
    """{(repo, branch): [{path, line, text}]} from architecture lens transcripts."""
    sys.path.insert(0, dotfiles_lib)
    import wf_backfill
    from local_sources import relative, worktree_of

    out = defaultdict(list)
    for meta in sorted(Path(data, "transcripts").glob("*.meta.json")):
        path = meta.with_name(meta.name.replace(".meta.json", ".jsonl"))
        if "architecture" not in json.loads(meta.read_text()).get("agentType", ""):
            continue
        if not path.exists():
            continue
        with open(path, errors="replace") as handle:
            head = json.loads(handle.readline())
        report = wf_backfill.read_transcript(str(path))["report"] or ""
        key = worktree_of(report, head.get("cwd", ""), head.get("gitBranch"))
        for line in report.splitlines():
            out[key] += [{"path": relative(f["path"]), "line": f["line"], "text": line,
                      "ts": head.get("timestamp", "")}
                         for f in wf_backfill.parse_report(line)]
    return out


def sample(args, events):
    """Equal numbers of logged fixed and dismissed findings, grouped by reviewed commit."""
    raised = raised_text(args.data, args.dotfiles_lib)
    numbers = {(p["repo"], p["branch"]): p for p in
               (json.loads(f.read_text()) for f in (args.data / "github").glob("*.json"))}
    by_class = defaultdict(list)
    for finding in architecture(events):
        key = (finding["repo"], finding["branch"])
        verdict = "dismissed" if is_dismissed(finding) else finding["verdict"]
        text = match_raw(finding, raised.get(key, []))
        sha = round_sha([e for e in events if (e.get("repo"), e.get("branch")) == key], finding)
        source = args.repos / key[0].split("/")[1] / "main"
        if verdict not in ("fixed", "dismissed") or not (text and sha and key in numbers):
            continue
        if has_commit(source, sha):
            by_class[verdict].append((key, sha, verdict, text))
    size = min(args.per_class, *(len(v) for v in by_class.values()))
    cases = defaultdict(list)
    for verdict in ("fixed", "dismissed"):
        for key, sha, logged, text in random.Random(1).sample(by_class[verdict], size):
            cases[(key, sha)].append((logged, text))
    return [{"repo": key[0], "branch": key[1], "sha": sha, "number": numbers[key]["number"],
             "created": numbers[key]["meta"]["createdAt"], "found": found,
             "source": args.repos / key[0].split("/")[1] / "main", "ticket": ticket_number(key[1])}
            for (key, sha), found in sorted(cases.items())]


def judge(case, args, rules, runner):
    """[(logged, verdict)] and dollars for one commit; finished runs are reused."""
    name = f"{case['repo'].split('/')[1]}-{case['number']}-{case['sha'][:8]}"
    saved = args.data / "arch_calibration" / f"{name}-{runner[0]}-{runner[1]}.json"
    if not saved.exists():
        tree, base = checkout(case, args.work / case["sha"][:8])
        found = [{"id": f"f{i}", "finding": text} for i, (_, text) in enumerate(case["found"])]
        random.Random(name).shuffle(found)
        reply, cost = triage.run(runner, triage.prompt(
            rules, base, case["sha"], ticket(case, args.data), found), tree)
        saved.parent.mkdir(exist_ok=True)
        saved.write_text(json.dumps({"rows": reply["rows"], "cost": cost}))
    result = json.loads(saved.read_text())
    verdicts = {r["id"]: r["verdict"] for r in result["rows"]}
    pairs = [(logged, verdicts[f"f{i}"]) for i, (logged, _) in enumerate(case["found"])
             if f"f{i}" in verdicts]
    return pairs, result["cost"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--repos", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--dotfiles-lib", required=True)
    parser.add_argument("--runner", action="append", required=True, help="launcher:model")
    parser.add_argument("--per-class", type=int, default=25)
    args = parser.parse_args()
    rules = triage.triage_rules((ROOT / PROCEDURE).read_text())
    cases = sample(args, load_events(args.data))
    print(f"{sum(len(c['found']) for c in cases)} findings at {len(cases)} commits")
    for runner in map(triage.parse_runner, args.runner):
        pairs, spent = [], 0.0
        with ThreadPoolExecutor(4) as pool:
            for got, cost in pool.map(lambda c, r=runner: judge(c, args, rules, r), cases):
                pairs += got
                spent += cost
        print(":".join(runner), agreement(pairs), f"${spent:.2f}")


if __name__ == "__main__":
    main()
