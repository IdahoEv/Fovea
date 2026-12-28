"""Score each brief's findings against what triage did at the time."""

import random


def shuffled(arms, seed):
    """One unlabeled list for the judge, and {id: arm} to split it again."""
    tagged = [(arm, finding) for arm, found in sorted(arms.items()) for finding in found]
    random.Random(seed).shuffle(tagged)
    findings = [{"id": f"f{i}", **finding} for i, (_, finding) in enumerate(tagged)]
    return findings, {f"f{i}": arm for i, (arm, _) in enumerate(tagged)}


def arm_score(judged, history):
    """A matched finding takes its logged verdict; a new one takes the judge's."""
    dismissed, found = 0, set()
    for row in judged:
        logged = history.get(row["match"])
        if logged is None:
            dismissed += row["verdict"] == "dismiss"
            continue
        dismissed += logged == "dismissed"
        if logged == "fixed":
            found.add(row["match"])
    return {"raised": len(judged), "dismissed": dismissed,
            "judge_dismissed": sum(r["verdict"] == "dismiss" for r in judged),
            "fixed_found": found}


def lost(old_found, new_found):
    return old_found - new_found
