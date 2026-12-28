"""Count recall, precision and logging coverage."""


def recall(rows, key):
    """{group: (matched, valid)} over valid bot findings."""
    out = {}
    for row in rows:
        matched, total = out.get(row[key], (0, 0))
        out[row[key]] = (matched + row["matched"], total + 1)
    return out


def precision(findings, groups_of):
    """{group: (dismissed or rejected, total)} over local findings."""
    out = {}
    for finding in findings:
        bad = finding.get("verdict") == "dismissed" or finding.get("validity") == "rejected"
        for group in groups_of(finding):
            rejected, total = out.get(group, (0, 0))
            out[group] = (rejected + bad, total + 1)
    return out


def coverage(prs, logged_ids):
    """Per repo, over PRs with inline bot findings: how many reached the log."""
    out = {}
    for pr in prs:
        ids = [f["comment_id"] for f in pr["findings"] if f.get("comment_id") is not None]
        if not ids:
            continue
        row = out.setdefault(pr["repo"], {"prs": 0, "full": 0, "found": 0, "logged": 0})
        logged = sum(i in logged_ids for i in ids)
        row["prs"] += 1
        row["full"] += logged == len(ids)
        row["found"] += len(ids)
        row["logged"] += logged
    return out
