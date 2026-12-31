"""Headless, read-only Claude runs, and the lens and matcher prompts."""

import json
import subprocess

READ_ONLY = ("Read", "Glob", "Grep", "Bash(git diff:*)", "Bash(git log:*)",
             "Bash(git show:*)", "Bash(rg:*)", "Bash(grep:*)")

MATCH_SCHEMA = {
    "type": "object", "required": ["rows"], "additionalProperties": False,
    "properties": {"rows": {"type": "array", "items": {
        "type": "object", "required": ["id", "match"], "additionalProperties": False,
        "properties": {"id": {"type": "string"}, "match": {"type": ["string", "null"]}}}}},
}


def body(agent_file_text):
    """An agent or skill file without its frontmatter."""
    return agent_file_text.split("---", 2)[2].strip()


def lens_prompt(base, sha, ticket):
    return (f"Review the diff `git diff {base}...{sha}`. The checkout is at {sha}.\n\n"
            f"Ticket and acceptance criteria:\n{ticket}")


def match_prompt(targets, findings):
    logged = [{"id": k, **v} for k, v in targets.items()]
    return (
        "For every candidate return one row: `match` is the id of the logged finding that "
        "describes the same design defect in the same place (same file, about 15 lines), "
        "else null. Judge the defect, not the wording. Use no tools.\n\n"
        f"Logged findings:\n{json.dumps(logged)}\n\nCandidates:\n{json.dumps(findings)}"
    )


def run_claude(prompt, cwd, system, schema, model, budget):
    """(structured output, cost in dollars)."""
    done = subprocess.run(
        ["claude", "-p", "--model", model, "--output-format", "json",
         "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
         "--tools", "Read,Glob,Grep,Bash", "--allowedTools", *READ_ONLY,
         "--append-system-prompt", system, "--json-schema", json.dumps(schema),
         "--max-budget-usd", str(budget)],
        input=prompt, cwd=cwd, capture_output=True, text=True, timeout=900)
    reply = json.loads(done.stdout or "{}")
    if "structured_output" not in reply:
        raise RuntimeError(f"claude failed: {reply.get('subtype')} {done.stderr[-500:]}")
    return reply["structured_output"], reply.get("total_cost_usd", 0.0)
