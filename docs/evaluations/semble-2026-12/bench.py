#!/usr/bin/env python3
"""Run the semble-vs-grep agent code-search benchmark and aggregate results."""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SEMPLE_PIN = "semble[mcp]==0.9.2"
MODELS = {"claude": "claude-haiku-5-5", "opencode": "opencode-go/claude-haiku-5-5"}
MCP_SERVER = {"type": "stdio", "command": "uvx", "args": ["--from", SEMPLE_PIN, "semble"]}
OPENCODE_MCP = {"type": "local", "command": ["uvx", "--from", SEMPLE_PIN, "semble"], "enabled": True}

def run_agent(
    argv: list[str], cwd: str, env: dict[str, str] | None, timeout: int
) -> tuple[str, str, int, bool]:
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = proc.communicate()
    return stdout, stderr, 124 if timed_out else proc.returncode, timed_out


CSV_COLUMNS = [
    "repo",
    "query_id",
    "agent",
    "approach",
    "model",
    "order",
    "exit_code",
    "wall_s",
    "tokens_total",
    "tokens_input",
    "tokens_output",
    "tokens_reasoning",
    "tokens_cache_read",
    "tokens_cache_write",
    "turns",
    "tool_calls",
    "semble_calls",
    "path_match",
    "symbol_match",
    "answer_correct",
    "expected_path",
    "expected_symbol",
    "answer",
    "error",
]


@dataclass(frozen=True)
class Query:
    repo: str
    id: str
    query: str
    expected_path: str
    expected_symbol: str


def task_prompt(repo_path: str, question: str, instructions: str, semble: bool) -> str:
    prompt = (
        f"Do not modify any files. Answer this question about the repository at {repo_path}:\n"
        f"{question}\n"
        "Reply concisely and name the exact file path(s), line number(s), and "
        "function/class/symbol that implement the answer. Do not include extra explanation."
    )
    if semble:
        prompt += "\n\n" + instructions
    return prompt


def write_configs(bench_dir: Path) -> dict[str, Path]:
    configs = bench_dir / "configs"
    configs.mkdir(parents=True, exist_ok=True)
    opencode_home = configs / "opencode-home"
    opencode_home.mkdir(exist_ok=True)
    paths = {
        "claude_semble": configs / "claude-semble.json",
        "opencode_grep": configs / "opencode-grep.json",
        "opencode_semble": configs / "opencode-semble.json",
        "opencode_home": opencode_home,
    }
    paths["claude_semble"].write_text(
        json.dumps({"mcpServers": {"semble": MCP_SERVER}}, indent=2) + "\n", encoding="utf-8"
    )
    permission = {"edit": "deny", "write": "deny", "bash": "deny"}
    paths["opencode_grep"].write_text(
        json.dumps({"$schema": "https://opencode.ai/config.json", "permission": permission}, indent=2) + "\n",
        encoding="utf-8",
    )
    paths["opencode_semble"].write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "permission": permission,
                "mcp": {"semble": OPENCODE_MCP},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return paths


def run_claude(prompt: str, repo_path: str, semble: bool, configs: dict[str, Path], timeout: int) -> dict[str, Any]:
    tools = "Read,Grep,Glob"
    argv = [
        "claude",
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        MODELS["claude"],
        "--no-session-persistence",
        "--setting-sources",
        "project",
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        tools,
    ]
    if semble:
        tools += ",mcp__semble__search,mcp__semble__find_related"
        argv[argv.index("--allowedTools") + 1] = tools
        argv += ["--mcp-config", str(configs["claude_semble"])]
    started = time.monotonic()
    stdout, stderr, returncode, timed_out = run_agent(argv, repo_path, None, timeout)
    wall = time.monotonic() - started

    tool_calls: list[str] = []
    result: dict[str, Any] = {}
    served_model = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event.get("model"), str):
            served_model = event["model"]
        message = event.get("message")
        if isinstance(message, dict) and isinstance(message.get("model"), str):
            served_model = message["model"]
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    tool_calls.append(str(block.get("name", "")))
        elif event.get("type") == "result":
            result = event
    usage = result.get("usage") or {}
    tokens_in = int(usage.get("input_tokens", 0) or 0)
    tokens_out = int(usage.get("output_tokens", 0) or 0)
    cache_read = int(usage.get("cache_read_input_tokens", 0) or 0)
    cache_write = int(usage.get("cache_creation_input_tokens", 0) or 0)
    answer = result.get("result") if isinstance(result.get("result"), str) else ""
    error = ""
    if timed_out:
        error = "timeout"
    elif returncode != 0:
        error = f"exit {returncode}"
    elif result.get("is_error"):
        error = "result error"
    elif result.get("subtype") not in (None, "success"):
        error = f"result {result.get('subtype')}"
    elif not answer:
        error = "no answer"
    return {
        "raw_stdout": stdout,
        "raw_stderr": stderr,
        "exit_code": returncode,
        "wall_s": round(wall, 3),
        "tokens_total": tokens_in + tokens_out + cache_read + cache_write,
        "tokens_input": tokens_in,
        "tokens_output": tokens_out,
        "tokens_reasoning": int((usage.get("output_tokens_details") or {}).get("thinking_tokens", 0) or 0),
        "tokens_cache_read": cache_read,
        "tokens_cache_write": cache_write,
        "turns": int(result.get("num_turns", 0) or 0),
        "tool_calls": tool_calls,
        "semble_calls": sum(1 for name in tool_calls if "semble" in name),
        "answer": answer,
        "error": error,
        "model": served_model or MODELS["claude"],
    }


def run_opencode(
    prompt: str, repo_path: str, semble: bool, configs: dict[str, Path], timeout: int, run_key: str
) -> dict[str, Any]:
    env = os.environ.copy()
    env["OPENCODE_CONFIG"] = str(configs["opencode_semble" if semble else "opencode_grep"])
    env["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
    # OPENCODE_CONFIG merges with the host global config, so keep the config home empty.
    env["XDG_CONFIG_HOME"] = str(configs["opencode_home"])
    argv = [
        "opencode",
        "run",
        "--standalone",
        "--format",
        "json",
        "--model",
        MODELS["opencode"],
        "--title",
        f"semble-bench {run_key}",
        prompt,
    ]
    started = time.monotonic()
    stdout, stderr, returncode, timed_out = run_agent(argv, repo_path, env, timeout)
    wall = time.monotonic() - started

    tool_calls: list[str] = []
    semble_calls = 0
    text_parts: list[str] = []
    token_sums = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}
    steps = 0
    served_model = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        part = event.get("part") or {}
        for source in (event, part):
            if not isinstance(source, dict):
                continue
            model = source.get("model")
            if isinstance(model, str):
                served_model = model
            model_id = source.get("modelID")
            if isinstance(model_id, str):
                provider_id = source.get("providerID")
                served_model = f"{provider_id}/{model_id}" if isinstance(provider_id, str) and provider_id else model_id
        if event.get("type") == "tool_use":
            name = str(part.get("tool", ""))
            tool_calls.append(name)
            encoded = json.dumps(part.get("state", {}).get("input", {}))
            if "semble" in name or (name == "execute" and "tools.semble" in encoded):
                semble_calls += 1
        elif event.get("type") == "text" and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        elif event.get("type") == "step_finish":
            steps += 1
            tokens = part.get("tokens") or {}
            token_sums["input"] += int(tokens.get("input", 0) or 0)
            token_sums["output"] += int(tokens.get("output", 0) or 0)
            token_sums["reasoning"] += int(tokens.get("reasoning", 0) or 0)
            cache = tokens.get("cache") or {}
            token_sums["cache_read"] += int(cache.get("read", 0) or 0)
            token_sums["cache_write"] += int(cache.get("write", 0) or 0)
    total = sum(token_sums.values())
    error = ""
    if timed_out:
        error = "timeout"
    elif returncode != 0:
        error = f"exit {returncode}"
    elif not text_parts:
        error = "no text answer"
    return {
        "raw_stdout": stdout,
        "raw_stderr": stderr,
        "exit_code": returncode,
        "wall_s": round(wall, 3),
        "tokens_total": total,
        "tokens_input": token_sums["input"],
        "tokens_output": token_sums["output"],
        "tokens_reasoning": token_sums["reasoning"],
        "tokens_cache_read": token_sums["cache_read"],
        "tokens_cache_write": token_sums["cache_write"],
        "turns": steps,
        "tool_calls": tool_calls,
        "semble_calls": semble_calls,
        "answer": "\n".join(text_parts),
        "error": error,
        "model": served_model or MODELS["opencode"],
    }


def grade(answer: str, query: Query) -> tuple[bool, bool]:
    lowered = answer.casefold()
    path_ok = query.expected_path.casefold() in lowered or Path(query.expected_path).name.casefold() in lowered
    symbol_ok = query.expected_symbol.casefold() in lowered
    return path_ok, symbol_ok


def run_one(
    query: Query,
    repo_path: str,
    agent: str,
    approach: str,
    order: int,
    instructions: str,
    configs: dict[str, Path],
    bench_dir: Path,
    timeout: int,
    force: bool,
) -> dict[str, Any]:
    run_dir = bench_dir / "runs" / query.repo / query.id / agent / approach
    meta_path = run_dir / "meta.json"
    if meta_path.exists() and not force:
        record = json.loads(meta_path.read_text(encoding="utf-8"))
        if record.get("exit_code") == 0 and not record.get("error"):
            print(f"skip {query.repo} {query.id} {agent} {approach}", flush=True)
            return record
    run_dir.mkdir(parents=True, exist_ok=True)
    seems = approach == "semble"
    prompt = task_prompt(repo_path, query.query, instructions, seems)
    run_key = f"{query.repo}-{query.id}-{agent}-{approach}"
    print(f"run  {run_key} order={order}", flush=True)
    if agent == "claude":
        raw = run_claude(prompt, repo_path, seems, configs, timeout)
    else:
        raw = run_opencode(prompt, repo_path, seems, configs, timeout, run_key)
    (run_dir / "raw.out").write_text(raw.pop("raw_stdout"), encoding="utf-8")
    (run_dir / "raw.err").write_text(raw.pop("raw_stderr"), encoding="utf-8")
    path_ok, symbol_ok = grade(raw["answer"], query)
    record = {
        "repo": query.repo,
        "query_id": query.id,
        "query": query.query,
        "expected_path": query.expected_path,
        "expected_symbol": query.expected_symbol,
        "agent": agent,
        "approach": approach,
        "order": order,
        "path_match": path_ok,
        "symbol_match": symbol_ok,
        "answer_correct": path_ok and symbol_ok,
        **raw,
    }
    meta_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(
        f"done {run_key} wall={record['wall_s']}s tokens={record['tokens_total']} "
        f"correct={record['answer_correct']} error={record['error']}",
        flush=True,
    )
    return record


def load_queries(path: Path, wanted_repos: list[str]) -> list[Query]:
    data = json.loads(path.read_text(encoding="utf-8"))
    queries: list[Query] = []
    for repo, items in data.items():
        if wanted_repos and repo not in wanted_repos:
            continue
        for item in items:
            queries.append(
                Query(
                    repo=repo,
                    id=item["id"],
                    query=item["query"],
                    expected_path=item["expected_path"],
                    expected_symbol=item["expected_symbol"],
                )
            )
    return queries


def warm_index(name: str, repo: str, term: str) -> bool:
    # One CLI search against the default cache builds the index the agent runs use;
    # probe.py warms only its own isolated cache, so it cannot do this.
    print(f"warm {name}", flush=True)
    try:
        proc = subprocess.run(
            ["semble", "search", term, repo, "--top-k", "1", "--format", "json"],
            capture_output=True,
            text=True,
            timeout=1800,
        )
    except subprocess.TimeoutExpired:
        print(f"warning: warm search timed out for {name}; agent runs may hit the run timeout", file=sys.stderr)
        return False
    if proc.returncode != 0:
        print(f"warning: warm search failed for {name} (exit {proc.returncode})", file=sys.stderr)
        return False
    return True


def write_aggregates(bench_dir: Path) -> None:
    records = []
    for meta_path in sorted((bench_dir / "runs").glob("*/*/*/*/meta.json")):
        records.append(json.loads(meta_path.read_text(encoding="utf-8")))
    records.sort(key=lambda r: (r["repo"], r["query_id"], r["agent"], r["approach"]))
    out_json = bench_dir / "results.json"
    out_json.write_text(json.dumps(records, indent=2), encoding="utf-8")
    out_csv = bench_dir / "results.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for record in records:
            row = dict(record)
            row["tool_calls"] = ",".join(record.get("tool_calls", []))
            row["answer"] = str(record.get("answer", "")).replace("\n", " ")
            writer.writerow(row)
    print(f"wrote {out_csv} ({len(records)} runs)", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bench-dir", required=True, type=Path)
    parser.add_argument("--queries", default=HERE / "queries.json", type=Path)
    parser.add_argument("--instructions", default=HERE / "semble_instructions.md", type=Path)
    parser.add_argument("--repo", action="append", default=[], help="name=/absolute/path")
    parser.add_argument("--agents", default="claude,opencode")
    parser.add_argument("--approaches", default="grep,semble")
    parser.add_argument("--only-repo", action="append", default=[])
    parser.add_argument("--only-query", action="append", default=[])
    parser.add_argument("--timeout", default=240, type=int)
    parser.add_argument("--warm-indexes", action="store_true", help="warm each repo's default semble cache with one CLI search before the matrix")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--aggregate-only", action="store_true")
    args = parser.parse_args()

    bench_dir: Path = args.bench_dir.resolve()
    bench_dir.mkdir(parents=True, exist_ok=True)
    repos: dict[str, str] = {}
    for spec in args.repo:
        name, _, path = spec.partition("=")
        repos[name] = str(Path(path).expanduser().resolve())
    if args.aggregate_only:
        write_aggregates(bench_dir)
        return 0
    if not repos:
        parser.error("--repo is required unless --aggregate-only is used")
    missing = [name for name in repos if not Path(repos[name]).is_dir()]
    if missing:
        print(f"missing repo paths: {missing}", file=sys.stderr)
        return 2
    configs = write_configs(bench_dir)
    instructions = args.instructions.read_text(encoding="utf-8").strip()
    agents = [a for a in args.agents.split(",") if a]
    approaches = [a for a in args.approaches.split(",") if a]
    queries = load_queries(args.queries, list(repos))
    if args.only_repo:
        queries = [q for q in queries if q.repo in args.only_repo]
    if args.only_query:
        queries = [q for q in queries if q.id in args.only_query]
    if args.warm_indexes and "semble" in approaches:
        for name in repos:
            term = next((q.query for q in queries if q.repo == name), "readme")
            warm_index(name, repos[name], term)
    for query in queries:
        arms = [(agent, approach) for agent in agents for approach in approaches]
        random.Random(f"{query.repo}:{query.id}").shuffle(arms)
        for order, (agent, approach) in enumerate(arms, start=1):
            run_one(
                query,
                repos[query.repo],
                agent,
                approach,
                order,
                instructions,
                configs,
                bench_dir,
                args.timeout,
                args.force,
            )
        write_aggregates(bench_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
