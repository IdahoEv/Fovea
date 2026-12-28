"""Write the aggregate CSVs: counts and themes only, no finding text or paths."""

import argparse
import csv
import hashlib
import random
import sys
from collections import Counter
from pathlib import Path

from aggregate import coverage, precision, recall
from dataset import Dataset
from records import period, seen_bucket
from worklist import finding_id

THEMES = {
    "E": "error and failure paths", "I": "invocation and environment assumptions",
    "C": "incomplete propagation, no consumer", "M": "stale generated manifest",
    "D": "docs or command contract drift", "V": "doc claim not checked",
    "L": "logic on edge input", "S": "state, concurrency, lifecycle",
    "T": "test gaps", "P": "prompt defect", "X": "security", "O": "other",
}
WINDOW = ("2026-10-30", "2026-12-28")


def read_judgments(path):
    """{finding id: (theme, matched)} from lines of "<id> <theme> [m]"."""
    out = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        if parts:
            out[parts[0]] = (parts[1], parts[-1] == "m")
    return out


def judged_rows(found, judgments):
    rows = []
    for pr, when, finding in found:
        if finding["validity"] == "rejected":
            continue
        theme, matched = judgments[str(finding_id(pr, finding))]
        rows.append({"finding": finding, "repo": pr["repo"], "number": pr.get("number"), "period": when,
                     "theme": theme, "matched": matched, "basis": finding.get("basis")})
    return rows


def local_in_window(dataset):
    """Triaged local findings, dated by their branch's first review."""
    first = {key: period(dataset.review_date({"repo": key[0], "branch": key[1]}))
             for key in {(f["repo"], f["branch"]) for f in dataset.local}}
    return [{**f, "period": first[(f["repo"], f["branch"])]}
            for f in dataset.local if WINDOW[0] <= f["ts"] < WINDOW[1]]


def coverage_of_misses(data, reviewed, rows, repos_root):
    """Whether each missed finding was in code the last local round had seen."""
    import wf_review_gaps

    prs = {(pr["repo"], pr["number"]): pr for pr, _ in reviewed}
    out, by_period = Counter(), Counter()
    for row in rows:
        if row["matched"]:
            continue
        pr = prs[(row["repo"], row["number"])]
        shas = {int(e["round"]): e["sha"] for e in data.branch_events(pr)
                if e["event"] == "review.round" and e.get("state") == "start" and e.get("sha")}
        status, _ = wf_review_gaps.check_diff_coverage(
            row["finding"], {"round_shas": shas, "ran_reviewers": {"local"}},
            str(repos_root / pr["repo"].split("/")[1] / "main"))
        out[status] += 1
        by_period[(row["period"], seen_bucket(status))] += 1
    print("by period (period, seen)", sorted(by_period.items()))
    return out


def fully_texted(data, pr):
    return all(e.get("claim") for e in data.branch_events(pr) if e["event"] == "review.finding")


def claim_key(finding):
    text = "|".join(str(finding[k]) for k in ("repo", "branch", "ts", "path", "claim"))
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def themed_precision(local, codes):
    """Precision by theme over the findings coded in {claim key: theme code}."""
    by_key = {claim_key(f): f for f in local if f.get("claim")}
    stale = codes.keys() - by_key.keys()
    if stale:
        raise SystemExit(f"{len(stale)} theme codes match no local finding")
    return precision([{**by_key[k], "theme": THEMES[c]} for k, c in codes.items()],
                     lambda f: [f["theme"]])


def theme_sample(local, path, size=400):
    """A fixed random sample of local findings to classify by theme."""
    texted = [f for f in local if f.get("claim")]
    sample = random.Random(209).sample(texted, min(size, len(texted)))
    path.write_text("".join(
        f"{claim_key(f)} {(f.get('path') or '').split('/')[-1]} | "
        f"{f['claim'].split(': ', 1)[-1][:100]}\n"
        for f in sample))


def reviewer_group(lens):
    own = {"godot-ui", "rendering-performance", "simulation-performance"}
    return "repo-specific" if lens in own else lens


def write_csv(path, header, rows):
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--dotfiles-lib", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--repos", required=True, type=Path, help="directory of <repo>/main checkouts")
    args = ap.parse_args(argv)

    data = Dataset(args.data, args.dotfiles_lib)
    found = [(pr, when, f) for pr, when in data.both_sources() for f in data.bot_findings(pr)]
    rows = judged_rows(found, read_judgments(args.data / "judgments.txt"))

    out = []
    for dimension in ("period", "repo", "theme"):
        for group, (matched, valid) in sorted(recall(rows, dimension).items()):
            out.append((dimension, THEMES.get(group, group), matched, valid))
    out.append(("all", "all", sum(r["matched"] for r in rows), len(rows)))
    write_csv(args.out / "recall.csv", ("dimension", "group", "matched", "valid"), out)

    themes = Counter((r["period"], r["theme"]) for r in rows if not r["matched"])
    write_csv(args.out / "misses.csv", ("period", "theme", "missed"),
              sorted((p, THEMES[t], n) for (p, t), n in themes.items()))

    local = local_in_window(data)
    out = []
    for dimension, groups in (("lens", lambda f: sorted({reviewer_group(n) for n in f["lenses"]})),
                              ("period", lambda f: [f["period"]]),
                              ("all", lambda f: ["all"])):
        for group, (bad, total) in sorted(precision(local, groups).items()):
            out.append((dimension, group, bad, total))
    write_csv(args.out / "precision.csv", ("dimension", "group", "dismissed", "findings"), out)

    closed = [pr for pr in data.prs]
    write_csv(args.out / "coverage.csv",
              ("repo", "prs_with_findings", "prs_fully_logged", "findings", "logged"),
              [(repo, *row.values()) for repo, row in
               sorted(coverage(closed, set(data.logged_bot)).items())])

    reviewed = list(data.both_sources())
    print("prs", len(data.prs), "both", len(reviewed),
          Counter(w for _, w in reviewed),
          "untexted", sum(bool(data.review_date(p) and p["findings"] and data.untexted(p))
                          for p in data.prs),
          "no-local", sum(bool(p["findings"] and not data.review_date(p)) for p in data.prs))
    print("findings", len(found), "valid", len(rows), Counter(r["basis"] for r in rows))
    print("bad lines", data.bad_lines)
    text = Counter((period(e["ts"]), bool(e.get("claim"))) for e in data.events
                   if e["event"] == "review.finding" and e.get("source") != "bot"
                   and e["ts"] >= WINDOW[0])
    print("local claim text", sorted(text.items()))
    sys.path.insert(0, args.dotfiles_lib)
    print("miss diff coverage", coverage_of_misses(data, reviewed, rows, args.repos))
    complete = {(p["repo"], p["number"]) for p, _ in reviewed if fully_texted(data, p)}
    subset = [{**r, "all": "all"} for r in rows if (r["repo"], r["number"]) in complete]
    print("fully texted prs", len(complete), recall(subset, "all"), recall(subset, "period"))

    themed = args.data / "local_themes.txt"
    if not themed.exists():
        theme_sample(local, args.data / "local_sample.md")
    else:
        codes = dict(line.split() for line in themed.read_text().split("\n") if line.strip())
        by_theme = themed_precision(local, codes)
        write_csv(args.out / "precision_by_theme.csv", ("theme", "dismissed", "sampled"),
                  [(t, *v) for t, v in sorted(by_theme.items())])


if __name__ == "__main__":
    main()
