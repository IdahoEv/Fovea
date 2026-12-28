"""Write the sheet of bot findings and local candidates to be judged by hand."""

import argparse
from pathlib import Path

from dataset import Dataset


def finding_id(pr, finding):
    """Review-body findings have no comment id."""
    return finding["comment_id"] or f"{pr['repo']}#{pr['number']}:{finding['path']}:{finding['line']}"


def same_file(candidate, finding):
    path = (candidate.get("path") or "").removeprefix("./")
    text = candidate.get("claim") or ""
    return path == finding["path"] or (not path and Path(finding["path"]).name in text)


def sheet(dataset):
    for pr, when in dataset.both_sources():
        local = dataset.candidates(pr)
        for finding in dataset.bot_findings(pr):
            near = [c for c in local if same_file(c, finding)]
            yield pr, when, finding, near, len(local)


def short(finding, width):
    return finding["claim"].removeprefix(f"{finding.get('path')}: ")[:width]


def render(dataset):
    """Each PR's local claims appear once, under the files its bot findings touch."""
    by_pr = {}
    for pr, when, finding, near, total in sheet(dataset):
        by_pr.setdefault((pr["repo"], pr["number"], when, total), []).append((finding, near))
    lines = []
    for (repo, number, when, total), rows in by_pr.items():
        lines.append(f"## {repo}#{number} {when} local={total}")
        shown = set()
        for path in dict.fromkeys(f["path"] for f, _ in rows):
            here = [(f, n) for f, n in rows if f["path"] == path]
            lines.append(f"# {path}")
            for candidate in here[0][1]:
                text = short(candidate, 120)
                if text[:60] not in shown:
                    shown.add(text[:60])
                    lines.append(f"  - {text}")
            for f, _ in here:
                if f["validity"] != "rejected":
                    lines.append(f"F {finding_id({'repo': repo, 'number': number}, f)} "
                                 f"[{f['basis']}] {short(f, 200)}")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--dotfiles-lib", required=True)
    args = ap.parse_args(argv)

    lines = render(Dataset(args.data, args.dotfiles_lib))
    out = args.data / "worklist.md"
    out.write_text("\n".join(lines) + "\n")
    print(out, len(lines))


if __name__ == "__main__":
    main()
