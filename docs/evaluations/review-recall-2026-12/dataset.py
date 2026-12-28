"""Join each PR's Copilot findings to the local review of its branch."""

import json
import sys
from pathlib import Path

from local_sources import codex_findings, transcript_findings
from records import dedupe_local, period, read_jsonl, reported, valid_bot


class Dataset:
    def __init__(self, data_dir, dotfiles_lib):
        sys.path.insert(0, dotfiles_lib)
        import wf_backfill

        data = Path(data_dir)
        events, self.bad_lines = read_jsonl(data / "legacy.jsonl")
        self.events = [e for e in events if e.get("event", "").startswith("review.")]
        self.fovea, _ = read_jsonl(data / "fovea.jsonl")
        self.prs = [json.loads(p.read_text()) for p in sorted((data / "github").glob("*.json"))]
        self.logged_bot = {e["comment_id"]: e for e in self.events
                           if e.get("source") == "bot" and e.get("comment_id")}
        judged = data / "validity.json"
        self.judged = ({int(k): v for k, v in json.loads(judged.read_text()).items()}
                       if judged.exists() else {})
        self.local = dedupe_local(self.events)
        self.raised = transcript_findings(
            data / "transcripts", wf_backfill.read_transcript, wf_backfill.parse_report)
        self.raised += codex_findings(data / "codex", wf_backfill.parse_report)

    def branch_events(self, pr):
        key = (pr["repo"], pr["branch"])
        return [e for e in self.events
                if (e.get("repo"), e.get("branch")) == key and e.get("source") != "bot"]

    def review_date(self, pr):
        key = (pr["repo"], pr["branch"])
        stamps = [e["ts"] for e in self.branch_events(pr)]
        stamps += [f["ts"] for f in self.raised if (f["repo"], f["branch"]) == key]
        return min(stamps, default=None)

    def untexted(self, pr):
        """Local review reported findings here, but no source holds their text."""
        return reported(self.branch_events(pr)) and not self.candidates(pr)

    def candidates(self, pr):
        """Every local claim on the branch, triaged first, then raw lens output."""
        key = (pr["repo"], pr["branch"])
        return [f for f in [*self.local, *self.raised]
                if (f["repo"], f["branch"]) == key and f.get("claim")]

    def bot_findings(self, pr):
        return valid_bot(pr["findings"], self.logged_bot, self.judged)

    def both_sources(self):
        """(pr, period) for PRs Copilot reviewed and a local review ran on."""
        for pr in self.prs:
            date = self.review_date(pr)
            if date and pr["findings"] and not self.untexted(pr):
                yield pr, period(date)
