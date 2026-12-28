"""Replay the old and new architecture briefs on past PRs.

Raw output stays under --data; --out gets counts only. Finished runs are reused.
"""

import argparse
import csv
import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import replay_agents as agents
from classify import load_events
from replay_cases import checkout, select, ticket_number
from replay_score import arm_score, lost, shuffled

ROOT = Path(__file__).resolve().parents[3]
BRIEF = "agents/pr-lens-architecture.md"


class Budget:
    def __init__(self, cap):
        self.cap, self.spent, self.lock = cap, 0.0, threading.Lock()

    def add(self, cost):
        with self.lock:
            self.spent += cost


def cached(path, budget, make):
    if path.exists():
        saved = json.loads(path.read_text())
    else:
        if budget.spent >= budget.cap:
            raise RuntimeError(f"budget of ${budget.cap} spent")
        output, cost = make()
        saved = {"output": output, "cost": cost}
        path.write_text(json.dumps(saved))
    budget.add(saved["cost"])
    return saved["output"]


def ticket(case, data):
    number = ticket_number(case["branch"])
    if number is None:
        return "No ticket; review against project conventions."
    path = data / "arch_tickets" / f"{case['repo'].split('/')[1]}-{number}.json"
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        path.write_text(subprocess.run(
            ["gh", "issue", "view", str(number), "--repo", case["repo"], "--json", "title,body"],
            check=True, capture_output=True, text=True).stdout)
    found = json.loads(path.read_text())
    return f"{found['title']}\n\n{found['body']}"


def run_case(case, args, briefs, budget):
    tree, base = checkout(case, args.work)
    out = args.data / "arch_replay" / tree.name
    out.mkdir(parents=True, exist_ok=True)
    text = ticket(case, args.data)
    contract = agents.body((ROOT / "assets/skills/pr-lens-contract/SKILL.md").read_text())
    schema = json.loads((ROOT / "assets/schemas/findings.schema.json").read_text())
    arms = {}
    for arm, brief in briefs.items():
        arms[arm] = cached(out / f"{arm}.json", budget, lambda brief=brief: agents.run_claude(
            agents.lens_prompt(base, case["sha"], text), tree,
            f"{contract}\n\n{agents.body(brief)}", schema, args.model, 1.5))["findings"]
    findings, origin = shuffled(arms, seed=tree.name)
    rows = []
    if findings:
        rows = cached(out / f"judge-{args.tag}.json", budget, lambda: agents.run_claude(
            agents.judge_prompt(base, case["sha"], text, case["history"], findings), tree,
            "You judge code review findings. Do not edit anything.",
            agents.JUDGE_SCHEMA, args.model, 1.5))["rows"]
    verdicts = {r["id"]: r for r in rows}
    missing = [f["id"] for f in findings if f["id"] not in verdicts]
    if missing:
        raise RuntimeError(f"{tree.name}: judge skipped {missing}")
    history = {k: v["verdict"] for k, v in case["history"].items()}
    scores = {arm: arm_score([verdicts[i] for i, a in origin.items() if a == arm], history)
              for arm in briefs}
    return tree.name, scores


def totals(results, arm):
    scores = [s[arm] for _, s in results]
    out = {k: sum(s[k] for s in scores) for k in ("raised", "dismissed", "judge_dismissed")}
    out["fixed_found"] = sum(len(s["fixed_found"]) for s in scores)
    return out


def write_table(results, path):
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("brief", "prs", "raised", "dismissed", "dismissed_share",
                         "judge_dismissed", "fixed_found"))
        for arm in ("old", "new"):
            t = totals(results, arm)
            writer.writerow((arm, len(results), t["raised"], t["dismissed"],
                             f"{t['dismissed'] / max(t['raised'], 1):.0%}",
                             t["judge_dismissed"], t["fixed_found"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--repos", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--tag", default="v1", help="names the new brief's runs")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-cost", type=float, default=60.0)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    old = subprocess.run(["git", "-C", str(ROOT), "show", f"origin/main:{BRIEF}"],
                         check=True, capture_output=True, text=True).stdout
    briefs = {"old": old, "new": (ROOT / BRIEF).read_text()}
    budget = Budget(args.max_cost)
    cases = list(select(load_events(args.data), args.data, args.repos))[: args.limit]
    results, failed = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(run_case, c, args, briefs, budget): c for c in cases}
        for job, case in jobs.items():
            try:
                results.append(job.result())
            except Exception as error:
                failed.append(f"{case['repo']}#{case['number']}: {error}")
    write_table(results, args.out / "replay.csv")
    for name, scores in results:
        gone = lost(scores["old"]["fixed_found"], scores["new"]["fixed_found"])
        if gone:
            print("lost", name, sorted(gone))
    print(f"{len(results)} PRs, ${budget.spent:.2f}, {len(failed)} failed", *failed, sep="\n")


if __name__ == "__main__":
    main()
