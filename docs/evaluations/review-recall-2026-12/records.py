"""Normalize telemetry and GitHub records before counting."""

import json
import re
from collections import Counter

# First local review date decides which prompt changes a PR was reviewed under.
_PERIODS = (("2026-11-18T04:36", "P0"), ("2026-11-23T07:30", "P1"), ("2026-12-10", "P2"))


def read_jsonl(path):
    events, bad = [], 0
    with open(path, errors="replace") as handle:
        for line in handle:
            try:
                events.append(json.loads(line))
            except ValueError:
                bad += 1
    return events, bad


def lens_name(reviewer):
    name = (reviewer or "unknown").split()[0].split(":")[-1]
    return re.sub(r"^pr-(reviewer|lens)-|-reviewer$", "", name)


def period(ts):
    return next((name for end, name in _PERIODS if ts < end), "P3")


def _ends_numbering(event):
    """Finding ids restart with each review cycle, and `run_id` does not change."""
    return event.get("event") == "review.result" or (
        event.get("event") == "review.round" and str(event.get("round")) == "1"
        and event.get("state") == "start")


def dedupe_local(events):
    """One record per triaged finding, keeping every lens that raised it."""
    groups, cycles = {}, Counter()
    for index, event in enumerate(events):
        if event.get("source") == "bot":
            continue
        branch = (event.get("repo"), event.get("branch"))
        cycles[branch] += _ends_numbering(event)
        if event.get("event") != "review.finding":
            continue
        key = (*branch, cycles[branch], event.get("finding_id") or index)
        finding = groups.setdefault(key, {
            **{k: event.get(k) for k in ("repo", "branch", "ts", "path", "line", "claim",
                                         "reason", "verdict", "validity", "severity", "round")},
            "lenses": [],
        })
        for name in (event.get("reviewer") or "unknown").split(","):
            if lens_name(name) not in finding["lenses"]:
                finding["lenses"].append(lens_name(name))
    return list(groups.values())


def last_round_sha(events):
    """{round: sha} for the newest round started; round numbers restart each cycle."""
    starts = [e for e in events
              if e["event"] == "review.round" and e.get("state") == "start" and e.get("sha")]
    if not starts:
        return {}
    last = max(starts, key=lambda e: e["ts"])
    return {int(last["round"]): last["sha"]}


def seen_bucket(status):
    """Sort a diff-coverage status; an unchecked SHA says nothing either way."""
    if status.endswith("(SHA unverified)"):
        return "unverified"
    return "seen" if status.startswith("in ") else "unseen"


def valid_bot(fetched, logged, judged):
    """Attach the best available validity to each fetched finding, and say its basis."""
    out = []
    for finding in fetched:
        cid = finding.get("comment_id")
        if logged.get(cid, {}).get("validity"):
            validity, basis = logged[cid]["validity"], "logged"
        elif cid in judged:
            validity, basis = judged[cid], "judged"
        else:
            validity, basis = finding["validity"], finding["reason"]
        out.append({**finding, "validity": validity, "basis": basis})
    return out


def reported(events):
    """Whether these local review events say that something was found."""
    return any(
        e["event"] == "review.finding"
        or (e["event"] == "review.result"
            and any(e.get(k) for k in ("fixed", "dismissed", "deferred")))
        for e in events)
