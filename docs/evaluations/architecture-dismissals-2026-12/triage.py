"""A read-only triager that falls back to another tool when one is unavailable."""

import json
import re
import subprocess
import tempfile
from pathlib import Path

import replay_agents as agents

DEFAULT_RUNNERS = ("claude:opus", "codex:gpt-6.2-sol")
SCHEMA = {
    "type": "object", "required": ["rows"], "additionalProperties": False,
    "properties": {"rows": {"type": "array", "items": {
        "type": "object", "required": ["id", "verdict", "reason"], "additionalProperties": False,
        "properties": {"id": {"type": "string"},
                       "verdict": {"type": "string", "enum": ["fix", "defer", "dismiss"]},
                       "reason": {"type": "string"}}}}},
}


class RunnerUnavailable(RuntimeError):
    pass


def parse_runner(spec):
    launcher, _, model = spec.partition(":")
    if launcher not in ("claude", "codex") or not model:
        raise ValueError(f"runner must be claude:<model> or codex:<model>, not {spec!r}")
    return launcher, model


def first_available(runners, call):
    """(runner name, result) from the first runner that answers."""
    errors = []
    for runner in runners:
        try:
            return ":".join(runner), call(runner)
        except RunnerUnavailable as error:
            errors.append(f"{':'.join(runner)}: {error}")
    raise RunnerUnavailable("; ".join(errors))


def triage_rules(skill_text):
    """The keep-or-discard and defer steps of the review section."""
    section = re.search(r"^## 3\. .*?(?=^## 4\. )", skill_text, re.M | re.S)[0]
    return "\n".join(re.findall(r"^[35]\. .+$", section, re.M))


def prompt(rules, base, sha, ticket, findings):
    return (
        f"Triage these review findings on `git diff {base}...{sha}`; the checkout is at {sha}. "
        "You are the author deciding before merge. Verify each in the code, then give one "
        "verdict and a one-line reason. Follow these rules from the review procedure; where "
        "they mention a ledger, commits or the user, only the verdict applies.\n\n"
        f"{rules}\n\nTicket:\n{ticket}\n\nFindings:\n{json.dumps(findings)}"
    )


def _codex(text, cwd, model, output_schema):
    with tempfile.TemporaryDirectory() as scratch:
        schema, reply = Path(scratch, "schema.json"), Path(scratch, "reply.json")
        schema.write_text(json.dumps(output_schema))
        done = subprocess.run(
            ["codex", "exec", "-m", model, "-c", "model_reasoning_effort=medium", "--ephemeral",
             "-s", "read-only", "--output-schema", str(schema), "-o", str(reply), "-"],
            input=text, cwd=cwd, capture_output=True, text=True, timeout=900)
        if done.returncode or not reply.exists():
            raise RunnerUnavailable(done.stderr[-300:])
        return json.loads(reply.read_text()), 0.0


def run(runner, text, cwd, schema=SCHEMA, budget=2.0):
    """(structured reply, dollars); Codex reports no dollar cost."""
    launcher, model = runner
    try:
        if launcher == "codex":
            return _codex(text, cwd, model, schema)
        return agents.run_claude(
            text, cwd, "You assess code review findings. Do not edit anything.",
            schema, model, budget)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        raise RunnerUnavailable(str(error)) from error
