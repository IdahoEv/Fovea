"""Snapshot Copilot review data for every PR closed in the window.

Raw output holds private review text: keep --out outside the repository.
"""

import argparse
import json
import sys
from pathlib import Path


def closed_in_window(prs, since, until):
    return sorted(
        p["number"] for p in prs if since <= (p.get("closedAt") or "")[:10] <= until
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", action="append", required=True)
    ap.add_argument("--since", required=True)
    ap.add_argument("--until", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--dotfiles-lib", required=True, help="directory holding wf_backfill.py")
    args = ap.parse_args(argv)

    sys.path.insert(0, args.dotfiles_lib)
    import wf_backfill

    for repo in args.repo:
        listed = wf_backfill._gh_json(
            ["pr", "list", "--repo", repo, "--state", "closed", "--limit", "1000",
             "--json", "number,closedAt,createdAt,mergedAt,headRefName"])
        meta = {p["number"]: p for p in listed}
        for number in closed_in_window(listed, args.since, args.until):
            target = args.out / f"{repo.split('/')[1]}-{number}.json"
            if target.exists():
                continue
            data = wf_backfill.fetch_pr_bot_data(number, repo)
            data["commit_files"] = [(ts, sorted(files)) for ts, files in data["commit_files"]]
            data.update(repo=repo, meta=meta[number],
                        findings=wf_backfill.extract_bot_findings(data))
            args.out.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(data))
            print(repo, number, len(data["findings"]), flush=True)


if __name__ == "__main__":
    main()
