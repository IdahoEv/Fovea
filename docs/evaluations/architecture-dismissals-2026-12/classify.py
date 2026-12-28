"""Count why triage dismissed architecture findings.

With no labels file, writes a worklist to label as "<key> <class>".
"""

import argparse
import csv
import hashlib
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "review-recall-2026-12"))

from records import dedupe_local, read_jsonl  # noqa: E402

WINDOW = ("2026-10-30", "2026-12-28")
CLASSES = {
    "no-present-failure": "speculative, hypothetical or future-only",
    "deliberate": "chosen by ticket, plan, ADR or convention",
    "out-of-scope": "deferred, outside the ticket or pre-existing",
    "duplication": "small duplication with little drift risk",
    "style": "style, naming or placement preference",
    "cost": "cost of the change exceeds its impact",
    "guarded": "already handled, tested or factually wrong",
    "other": "none of the above, or no usable reason",
}


def architecture(events):
    return [f for f in dedupe_local(events)
            if "architecture" in f["lenses"] and WINDOW[0] <= f["ts"] < WINDOW[1]]


def is_dismissed(finding):
    return finding["verdict"] == "dismissed" or finding["validity"] == "rejected"


def dismissed(events):
    return [f for f in architecture(events) if is_dismissed(f)]


def finding_key(finding):
    parts = ("repo", "branch", "ts", "round", "path", "line", "claim", "reason")
    text = "|".join(str(finding[k]) for k in parts)
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def read_labels(path):
    labels = dict(line.split()[:2] for line in Path(path).read_text().splitlines() if line.strip())
    unknown = sorted(set(labels.values()) - set(CLASSES))
    if unknown:
        raise ValueError(f"unknown classes: {', '.join(unknown)}")
    return labels


def class_rows(findings, labels):
    counts = Counter(labels[finding_key(f)] for f in findings)
    return counts.most_common()


def load_events(data):
    events, _ = read_jsonl(Path(data) / "legacy.jsonl")
    return [e for e in events if e.get("event", "").startswith("review.")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    findings = dismissed(load_events(args.data))
    labels_path = args.data / "arch_classes.txt"
    if not labels_path.exists():
        lines = [f"{finding_key(f)} {f['reason']} || {f['claim'] or ''}" for f in findings]
        (args.data / "arch_worklist.txt").write_text("\n".join(lines) + "\n")
        return
    rows = class_rows(findings, read_labels(labels_path))
    with open(args.out / "classes.csv", "w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("class", "meaning", "dismissed", "share"))
        for name, count in rows:
            writer.writerow((name, CLASSES[name], count, f"{count / len(findings):.0%}"))


if __name__ == "__main__":
    main()
