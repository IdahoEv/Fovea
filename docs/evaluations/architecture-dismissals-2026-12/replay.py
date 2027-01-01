"""Run the new architecture brief on past PRs and triage it beside the old findings.

The old arm is each PR's saved first-round lens report, so only the new brief is
run. Raw output stays under --data; --out gets counts only. Finished runs are reused.
"""

import argparse
import csv
import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import replay_agents as agents
import triage
from classify import load_events
from replay_cases import checkout, first_report, select, ticket_number
from replay_score import arm_score, found_targets, shuffled

ROOT = Path(__file__).resolve().parents[3]
BRIEF = "agents/pr-lens-architecture.md"
ARMS = ("old", "new")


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


def saved_reports(data, dotfiles_lib):
    from calibrate import raised_text

    out = {}
    for key, rows in raised_text(data, dotfiles_lib).items():
        runs = {}
        for row in rows:
            runs.setdefault(row["ts"], []).append(row["text"])
        out[key] = [{"ts": ts, "findings": found} for ts, found in runs.items()]
    return out


def as_line(finding):
    return (f"{finding['severity']} | {finding['file']}:{finding['line']} | {finding['defect']} | "
            f"{finding['failure']} | {finding['fix']}")


def run_new(case, tree, base, args, budget, out):
    contract = agents.body((ROOT / "assets/skills/pr-lens-contract/SKILL.md").read_text())
    schema = json.loads((ROOT / "assets/schemas/findings.schema.json").read_text())
    system = f"{contract}\n\n{agents.body(args.brief.read_text())}"
    reply = cached(out / f"{args.tag}.json", budget, lambda: agents.run_claude(
        agents.lens_prompt(base, case["sha"], ticket(case, args.data)), tree,
        system, schema, args.model, 1.5))
    return [as_line(f) for f in reply["findings"]]


def ask(path, budget, runners, text, tree, schema):
    """One judgement from the first available runner, as {id: row}."""
    def make():
        name, (reply, cost) = triage.first_available(
            runners, lambda runner: triage.run(runner, text, tree, schema))
        return {"runner": name, **reply}, cost

    return {r["id"]: r for r in cached(path, budget, make)["rows"]}


def run_case(case, args, runners, rules, budget):
    tree, base = checkout(case, args.work)
    out = args.data / "arch_replay" / tree.name
    out.mkdir(parents=True, exist_ok=True)
    arms = {"old": case["old"], "new": run_new(case, tree, base, args, budget, out)}
    findings, origin = shuffled(
        {a: [{"finding": line} for line in found] for a, found in arms.items()}, seed=tree.name)
    verdicts, matches = {}, {}
    if findings:
        text = triage.prompt(rules, base, case["sha"], ticket(case, args.data), findings)
        verdicts = {i: r["verdict"] for i, r in ask(
            out / f"triage-{args.tag}.json", budget, runners, text, tree, triage.SCHEMA).items()}
    if findings and case["targets"]:
        text = agents.match_prompt(case["targets"], findings)
        matches = {i: r["match"] for i, r in ask(
            out / f"match-{args.tag}.json", budget, runners, text, tree,
            agents.MATCH_SCHEMA).items()}
    missing = sorted(set(origin) - set(verdicts))
    if missing:
        raise RuntimeError(f"{tree.name}: triager skipped {missing}")
    return tree.name, {a: {"score": arm_score(a, origin, verdicts),
                           "found": found_targets(a, origin, matches, case["targets"])}
                       for a in ARMS}


def write_table(results, path):
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("brief", "prs", "raised", "dismissed", "dismissed_share", "fixed_found"))
        for arm in ARMS:
            raised = sum(r[arm]["score"][0] for _, r in results)
            dismissed = sum(r[arm]["score"][1] for _, r in results)
            found = sum(len(r[arm]["found"]) for _, r in results)
            writer.writerow((arm, len(results), raised, dismissed,
                             f"{dismissed / max(raised, 1):.0%}", found))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--repos", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dotfiles-lib", required=True)
    parser.add_argument("--model", default="sonnet", help="model for the lens")
    parser.add_argument("--runner", action="append", help="triager launcher:model, in order")
    parser.add_argument("--tag", default="new", help="names one revision of the new brief")
    parser.add_argument("--brief", type=Path, default=ROOT / BRIEF)
    parser.add_argument("--max-cost", type=float, default=20.0)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    runners = [triage.parse_runner(r)
               for r in args.runner or ("claude:sonnet", "codex:gpt-6.2-sol")]
    rules = triage.triage_rules(
        (ROOT / "assets/skills/local-review-cycle-procedure/SKILL.md").read_text())
    reports = saved_reports(args.data, args.dotfiles_lib)
    cases = []
    for case in select(load_events(args.data), args.data, args.repos):
        old = first_report(reports.get((case["repo"], case["branch"]), []), case["rounds"])
        if old is not None:
            cases.append({**case, "old": old})
    budget = Budget(args.max_cost)
    results, failed = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [(c, pool.submit(run_case, c, args, runners, rules, budget)) for c in cases]
        for case, job in jobs:
            try:
                results.append(job.result())
            except Exception as error:
                failed.append(f"{case['repo']}#{case['number']}: {error}")
    write_table(results, args.out / "replay.csv")
    for name, result in results:
        gone = result["old"]["found"] - result["new"]["found"]
        if gone:
            print("lost", name, sorted(gone))
    print(f"{len(results)} PRs, ${budget.spent:.2f}, {len(failed)} failed", *failed, sep="\n")


if __name__ == "__main__":
    main()
