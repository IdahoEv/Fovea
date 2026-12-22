#!/usr/bin/env python3
"""Measure semble indexing, latency, cache, and staleness behaviour at CLI level."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

RSS_RE = re.compile(r"(\d+)\s+maximum resident set size")
REAL_RE = re.compile(r"^\s*([0-9.]+)\s+real\b")


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def run(argv: list[str], env: dict[str, str], cwd: str | None = None, timeout: int = 900) -> dict[str, Any]:
    started = time.monotonic()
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
    wall = time.monotonic() - started
    return {
        "wall_s": round(wall, 4),
        "exit_code": 124 if timed_out else proc.returncode,
        "stdout": _text(stdout),
        "stderr": _text(stderr),
        "timed_out": timed_out,
    }


def run_timed_rss(argv: list[str], env: dict[str, str], timeout: int = 900) -> dict[str, Any]:
    proc = run(["/usr/bin/time", "-l", *argv], env, timeout=timeout)
    stderr = proc.pop("stderr")
    rss_match = RSS_RE.search(stderr)
    real_match = REAL_RE.search(stderr)
    warnings = [
        line
        for line in stderr.splitlines()
        if line.strip()
        and not RSS_RE.search(line)
        and not line.startswith("        ")
        and not line.startswith("    ")
    ]
    proc["max_rss_mb"] = round(int(rss_match.group(1)) / (1024 * 1024), 1) if rss_match else None
    proc["time_real_s"] = float(real_match.group(1)) if real_match else None
    proc["warnings"] = warnings
    return proc


def cache_stats(cache_dir: Path) -> dict[str, Any]:
    if not cache_dir.exists():
        return {"exists": False}
    total = sum(p.stat().st_size for p in cache_dir.rglob("*") if p.is_file())
    entries = {}
    for child in sorted(cache_dir.iterdir()):
        if not child.is_dir():
            continue
        info: dict[str, Any] = {"bytes": sum(p.stat().st_size for p in child.rglob("*") if p.is_file())}
        metadata_file = child / "index" / "metadata.json"
        if metadata_file.exists():
            meta = json.loads(metadata_file.read_text(encoding="utf-8"))
            info.update(
                {
                    "root_path": meta.get("root_path"),
                    "files": len(meta.get("files", {})),
                    "content_type": meta.get("content_type"),
                    "time": meta.get("time"),
                    "index_bytes": info["bytes"],
                    "index_children": {
                        p.name: sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                        if p.is_dir()
                        else p.stat().st_size
                        for p in (child / "index").iterdir()
                    },
                }
            )
        entries[child.name] = info
    return {"exists": True, "bytes": total, "entries": entries}


def _run_error(res: dict[str, Any]) -> str:
    if res.get("timed_out"):
        return "timeout"
    if res["exit_code"] != 0:
        return f"exit {res['exit_code']}"
    return str(res.get("parse_error", ""))


def _search_meta(res: dict[str, Any]) -> dict[str, Any]:
    return {
        "exit_code": res["exit_code"],
        "timed_out": res.get("timed_out", False),
        "error": _run_error(res),
    }


def search_json(query: str, repo: str, env: dict[str, str], top_k: int = 5) -> dict[str, Any]:
    proc = run(
        ["semble", "search", query, repo, "--top-k", str(top_k), "--format", "json"],
        env,
    )
    parsed: dict[str, Any] = {}
    parse_error = ""
    try:
        parsed = json.loads(proc["stdout"])
    except ValueError:
        parse_error = "invalid json"
    return {**proc, "parsed": parsed, "parse_error": parse_error}


def probe_repo(name: str, repo: str, queries: list[dict[str, Any]], cache_root: Path) -> dict[str, Any]:
    cache_dir = cache_root / name
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    env = os.environ.copy()
    env["SEMBLE_CACHE_LOCATION"] = str(cache_dir)
    first = queries[0]["query"]
    cold = run_timed_rss(
        ["semble", "search", first, repo, "--top-k", "3", "--format", "json"],
        env,
    )
    cold_stdout_ok = cold["exit_code"] == 0 and bool(cold.pop("stdout"))
    cold_stats = cache_stats(cache_dir)
    warning_lines = cold.pop("warnings")
    warning_summary = {
        "count": len(warning_lines),
        "sample": warning_lines[:10],
    }
    if cold.get("timed_out") or cold["exit_code"] != 0:
        return {
            "repo": name,
            "path": repo,
            "cold": {
                "wall_s": cold["wall_s"],
                "time_real_s": cold["time_real_s"],
                "max_rss_mb": cold["max_rss_mb"],
                "exit_code": cold["exit_code"],
                "timed_out": cold.get("timed_out", False),
                "stdout_nonempty": cold_stdout_ok,
                "warnings": warning_summary,
                "cache": cold_stats,
            },
            "warm": None,
            "aborted": "cold search failed or timed out; warm queries skipped",
        }

    warm_runs = []
    for item in queries:
        res = search_json(item["query"], repo, env)
        results = res["parsed"].get("results", []) if isinstance(res["parsed"], dict) else []
        paths = [r.get("file_path", "") for r in results]
        expected = item["expected_path"]
        rank = next((i + 1 for i, path in enumerate(paths) if path == expected), None)
        symbol_rank = next(
            (
                i + 1
                for i, r in enumerate(results)
                if item["expected_symbol"].casefold() in str(r.get("content", "")).casefold()
            ),
            None,
        )
        error = _run_error(res)
        record = {
            "id": item["id"],
            "query": item["query"],
            "wall_ms": round(res["wall_s"] * 1000, 1),
            "exit_code": res["exit_code"],
            "error": error,
            "stdout_chars": len(res["stdout"]),
            "approx_tokens": round(len(res["stdout"]) / 4),
            "result_count": len(results),
            "top_paths": paths,
            "expected_path": expected,
            "expected_symbol": item["expected_symbol"],
            "rank": rank,
            "hit@1": rank == 1,
            "hit@5": rank is not None and rank <= 5,
            "symbol_rank": symbol_rank,
        }
        terms = item.get("grep_terms") or []
        if terms:
            rg_argv = ["rg", "-l", "-i", "--color", "never"]
            for term in terms:
                rg_argv += ["-e", term]
            rg_argv.append(repo)
            rg = run(rg_argv, env, timeout=300)
            files = [line.replace(repo.rstrip("/") + "/", "") for line in rg["stdout"].splitlines() if line]
            record["grep"] = {
                "wall_ms": round(rg["wall_s"] * 1000, 1),
                "exit_code": rg["exit_code"],
                "file_count": len(files),
                "stdout_chars": len(rg["stdout"]),
                "files": files[:20] if len(files) <= 20 else files[:20] + [f"... ({len(files)} total)"],
                "expected_in_files": expected in files,
            }
        warm_runs.append(record)
    ok_runs = [r for r in warm_runs if not r["error"]]
    wall_ms = sorted(r["wall_ms"] for r in ok_runs)
    median = round(statistics.median(wall_ms), 1) if wall_ms else None
    hits1 = sum(1 for r in warm_runs if r["hit@1"])
    hits5 = sum(1 for r in warm_runs if r["hit@5"])
    failed_queries = [r["id"] for r in warm_runs if r["error"]]
    return {
        "repo": name,
        "path": repo,
        "cold": {
            "wall_s": cold["wall_s"],
            "time_real_s": cold["time_real_s"],
            "max_rss_mb": cold["max_rss_mb"],
            "exit_code": cold["exit_code"],
            "stdout_nonempty": cold_stdout_ok,
            "warnings": warning_summary,
            "cache": cold_stats,
        },
        "warm": {
            "runs": warm_runs,
            "median_wall_ms": median,
            "mean_wall_ms": round(sum(wall_ms) / len(wall_ms), 1) if wall_ms else None,
            "max_wall_ms": max(wall_ms) if wall_ms else None,
            "hit@1": f"{hits1}/{len(warm_runs)}",
            "hit@5": f"{hits5}/{len(warm_runs)}",
            "failed_queries": failed_queries,
            "total_approx_tokens": sum(r["approx_tokens"] for r in ok_runs),
        },
    }


def probe_worktrees(cache_root: Path) -> dict[str, Any]:
    root = Path(tempfile.mkdtemp(prefix="semble-wt-probe-"))
    try:
        return _probe_worktrees(root, cache_root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _probe_worktrees(root: Path, cache_root: Path) -> dict[str, Any]:
    cache_dir = cache_root / "worktree-probe"
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    env = os.environ.copy()
    env["SEMBLE_CACHE_LOCATION"] = str(cache_dir)
    main = root / "main"
    main.mkdir()
    (main / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (main / "b.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
    (main / "readme.md").write_text("# readme\n", encoding="utf-8")
    (main / "ignored").mkdir()
    (main / "ignored" / "x.py").write_text("def ignored_symbol():\n    return 0\n", encoding="utf-8")
    (main / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    git = [
        "git",
        "-c",
        "user.name=Probe",
        "-c",
        "user.email=probe@example.invalid",
        "-c",
        "commit.gpgsign=false",
    ]
    subprocess.run([*git, "init", "-q", str(main)], check=True)
    subprocess.run([*git, "-C", str(main), "add", "."], check=True)
    subprocess.run([*git, "-C", str(main), "commit", "-qm", "init"], check=True)
    wt = root / "wt"
    subprocess.run([*git, "-C", str(main), "worktree", "add", "-q", "-b", "probe", str(wt)], check=True)

    def key_for(path: Path) -> str:
        return hashlib.sha256(str(path.resolve()).encode()).hexdigest()

    steps: dict[str, Any] = {"root": str(root), "main_key": key_for(main), "wt_key": key_for(wt)}
    first = search_json("alpha function", str(main), env)
    if _run_error(first):
        steps["main_initial"] = {
            "wall_ms": round(first["wall_s"] * 1000, 1),
            **_search_meta(first),
        }
        steps["aborted"] = "main_initial search failed"
        return steps
    steps["main_initial"] = {
        "wall_ms": round(first["wall_s"] * 1000, 1),
        "paths": [r.get("file_path") for r in first["parsed"].get("results", [])],
        "cache_dirs": sorted(cache_stats(cache_dir)["entries"].keys()),
        **_search_meta(first),
    }
    wt_first = search_json("alpha function", str(wt), env)
    if _run_error(wt_first):
        steps["wt_initial"] = {
            "wall_ms": round(wt_first["wall_s"] * 1000, 1),
            **_search_meta(wt_first),
        }
        steps["aborted"] = "wt_initial search failed"
        return steps
    steps["wt_initial"] = {
        "wall_ms": round(wt_first["wall_s"] * 1000, 1),
        "cache_dirs": sorted(cache_stats(cache_dir)["entries"].keys()),
        **_search_meta(wt_first),
    }

    (main / "a.py").write_text(
        "def alpha():\n    return 1\n\n\ndef brand_new_symbol():\n    return 42\n", encoding="utf-8"
    )
    edited = search_json("brand_new_symbol", str(main), env)
    if _run_error(edited):
        steps["edit_main"] = {
            "wall_ms": round(edited["wall_s"] * 1000, 1),
            **_search_meta(edited),
        }
        steps["aborted"] = "edit_main search failed"
        return steps
    meta = json.loads((cache_dir / key_for(main) / "index" / "metadata.json").read_text(encoding="utf-8"))
    steps["edit_main"] = {
        "wall_ms": round(edited["wall_s"] * 1000, 1),
        "result_paths": [r.get("file_path") for r in edited["parsed"].get("results", [])],
        "contains_new_symbol": "brand_new_symbol"
        in json.dumps(edited["parsed"].get("results", [])),
        "stored_mtime_matches": meta["files"]["a.py"]["mtime_ns"]
        == (main / "a.py").stat().st_mtime_ns,
        **_search_meta(edited),
    }

    build_index = run(
        ["semble", "search", "ignored_symbol", str(main), "--format", "json"],
        env,
    )
    if _run_error(build_index):
        steps["gitignore"] = _search_meta(build_index)
        steps["aborted"] = "gitignore search failed"
        return steps
    meta = json.loads((cache_dir / key_for(main) / "index" / "metadata.json").read_text(encoding="utf-8"))
    steps["gitignore"] = {
        "indexed_files": sorted(meta["files"].keys()),
        "ignored_present": "ignored/x.py" in meta["files"],
        "readme_in_code_index": "readme.md" in meta["files"],
        **_search_meta(build_index),
    }

    (main / "b.py").unlink()
    deleted = search_json("beta function", str(main), env)
    if _run_error(deleted):
        steps["delete_file"] = {
            "wall_ms": round(deleted["wall_s"] * 1000, 1),
            **_search_meta(deleted),
        }
        steps["aborted"] = "delete_file search failed"
        return steps
    meta = json.loads((cache_dir / key_for(main) / "index" / "metadata.json").read_text(encoding="utf-8"))
    steps["delete_file"] = {
        "wall_ms": round(deleted["wall_s"] * 1000, 1),
        "files_after": sorted(meta["files"].keys()),
        "b_removed": "b.py" not in meta["files"],
        **_search_meta(deleted),
    }

    old_mtime = meta["files"]["a.py"]["mtime_ns"]
    os.utime(main / "a.py", ns=(old_mtime + 1_000_000_000, old_mtime + 1_000_000_000))
    touched = search_json("brand_new_symbol", str(main), env)
    if _run_error(touched):
        steps["touch_file"] = {
            "wall_ms": round(touched["wall_s"] * 1000, 1),
            **_search_meta(touched),
        }
        steps["aborted"] = "touch_file search failed"
        return steps
    meta = json.loads((cache_dir / key_for(main) / "index" / "metadata.json").read_text(encoding="utf-8"))
    steps["touch_file"] = {
        "wall_ms": round(touched["wall_s"] * 1000, 1),
        "mtime_changed": meta["files"]["a.py"]["mtime_ns"] != old_mtime,
        "new_mtime_matches": meta["files"]["a.py"]["mtime_ns"]
        == (main / "a.py").stat().st_mtime_ns,
        **_search_meta(touched),
    }

    docs_initial = cache_stats(cache_dir)["entries"][key_for(main)].get("content_type")
    docs = run(
        ["semble", "search", "readme", str(main), "--content", "docs", "--format", "json"],
        env,
    )
    if _run_error(docs):
        steps["content_docs"] = _search_meta(docs)
        steps["aborted"] = "content_docs search failed"
        return steps
    docs_entry = cache_stats(cache_dir)["entries"].get(key_for(main), {})
    steps["content_docs"] = {
        "initial_content_type": docs_initial,
        "main_key_index_children": docs_entry.get("index_children"),
        "main_key_bytes": docs_entry.get("bytes"),
        **_search_meta(docs),
    }

    moved = root / "wt-renamed"
    shutil.move(str(wt), str(moved))
    moved_first = search_json("alpha function", str(moved), env)
    if _run_error(moved_first):
        steps["rename_worktree"] = {
            "wall_ms": round(moved_first["wall_s"] * 1000, 1),
            "renamed_key": key_for(moved),
            **_search_meta(moved_first),
        }
        steps["aborted"] = "rename_worktree search failed"
        return steps
    steps["rename_worktree"] = {
        "wall_ms": round(moved_first["wall_s"] * 1000, 1),
        "renamed_key": key_for(moved),
        "cache_dirs": sorted(cache_stats(cache_dir)["entries"].keys()),
        "old_wt_key_still_cached": key_for(wt) in cache_stats(cache_dir)["entries"],
        **_search_meta(moved_first),
    }
    steps["cache_total_bytes"] = cache_stats(cache_dir)["bytes"]
    return steps


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", action="append", default=[], help="name=/absolute/path")
    parser.add_argument("--queries", default=None, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cache-root", required=True, type=Path)
    parser.add_argument("--worktree-probe", action="store_true")
    parser.add_argument("--skip-repos", action="store_true")
    args = parser.parse_args()
    repos = {}
    for spec in args.repo:
        name, _, path = spec.partition("=")
        repos[name] = str(Path(path).expanduser().resolve())
    output: dict[str, Any] = {"repos": {}}
    if not args.skip_repos:
        if not repos:
            parser.error("--repo is required unless --skip-repos is used")
        if args.queries is None:
            parser.error("--queries is required unless --skip-repos is used")
        queries_data = json.loads(args.queries.read_text(encoding="utf-8"))
        for name, repo in repos.items():
            print(f"probe {name}", flush=True)
            output["repos"][name] = probe_repo(name, repo, queries_data[name], args.cache_root / "repos")
    if args.worktree_probe:
        print("probe worktrees", flush=True)
        output["worktrees"] = probe_worktrees(args.cache_root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(f"wrote {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
