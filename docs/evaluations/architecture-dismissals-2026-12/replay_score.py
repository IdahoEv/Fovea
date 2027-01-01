"""Score each brief's findings without telling the judges which brief raised them."""

import random


def shuffled(arms, seed):
    """One unlabeled list for the judge, and {id: arm} to split it again."""
    tagged = [(arm, finding) for arm, found in sorted(arms.items()) for finding in found]
    random.Random(seed).shuffle(tagged)
    findings = [{"id": f"f{i}", **finding} for i, (_, finding) in enumerate(tagged)]
    return findings, {f"f{i}": arm for i, (arm, _) in enumerate(tagged)}


def arm_score(arm, origin, verdicts):
    """(raised, dismissed) under the one triager that saw both arms."""
    mine = [i for i, a in origin.items() if a == arm]
    return len(mine), sum(verdicts[i] == "dismiss" for i in mine)


def found_targets(arm, origin, matches, targets):
    return {matches[i] for i, a in origin.items() if a == arm and matches.get(i) in targets}
