"""Fake `gh`, `claude` and `opencode` executables for end-to-end tests of the real `fovea` CLI."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PY = sys.executable

GH = r'''#!{py}
import json, os, sys
state_path = os.environ["FAKE_GH_STATE"]
state = json.load(open(state_path)) if os.path.exists(state_path) else {"prs": [], "comments": [], "reviewers": {}}
args = sys.argv[1:]
def opt(name, default=""):
    return args[args.index(name) + 1] if name in args else default
def save():
    json.dump(state, open(state_path, "w"))
if args[:2] == ["issue", "view"]:
    n = args[2]
    print(json.dumps({"number": int(n), "title": f"F{n}: Build widget part {n}", "body": f"Acceptance for {n}.",
                      "state": "OPEN", "labels": [], "url": f"https://github.example/acme/widget/issues/{n}"}))
elif args[:2] == ["issue", "edit"]:
    sys.exit(1)
elif args[:2] == ["issue", "comment"]:
    state["comments"].append({"issue": args[2], "body": opt("--body")}); save()
elif args[:2] == ["pr", "list"]:
    head = opt("--head")
    print(json.dumps([p for p in state["prs"] if p["head"] == head]))
elif args[:2] == ["pr", "create"]:
    number = len(state["prs"]) + 1
    pr = {"number": number, "state": "OPEN", "url": f"https://github.example/acme/widget/pull/{number}",
          "title": opt("--title"), "headRefOid": "", "mergedAt": None, "head": opt("--head"),
          "base": opt("--base"), "body": open(opt("--body-file")).read(), "draft": "--draft" in args}
    state["prs"].append(pr); save(); print(pr["url"])
elif args[:2] == ["pr", "edit"]:
    number = args[2]
    if "--add-reviewer" in args:
        if os.environ.get("FAKE_GH_BLOCK_REVIEWER"):
            sys.exit("could not request review: Copilot is not enabled for this repository")
        state["reviewers"].setdefault(number, []).append(opt("--add-reviewer"))
    if "--body-file" in args:
        for p in state["prs"]:
            if str(p["number"]) == number:
                p["body"] = open(opt("--body-file")).read()
    save()
elif args[:2] == ["pr", "comment"]:
    state.setdefault("pr_comments", []).append({"pr": args[2], "body": opt("--body")})
    save()
elif args[:2] == ["workflow", "view"]:
    if os.environ.get("FAKE_GH_WORKFLOW_ERROR"):
        sys.exit("HTTP 401: Bad credentials")
    if args[2] not in os.environ.get("FAKE_GH_WORKFLOWS", "").split(","):
        sys.exit(f"could not find any workflows named {args[2]}")
elif args[:2] == ["workflow", "run"]:
    state.setdefault("dispatched", []).append(args[2:]); save()
else:
    sys.exit(f"fake gh: unsupported {args}")
'''

CLAUDE = r'''#!{py}
import json, os, subprocess, sys, uuid
state_path = os.environ["FAKE_CLAUDE_STATE"]
state = json.load(open(state_path)) if os.path.exists(state_path) else {"sessions": []}
args = sys.argv[1:]
if args[:2] == ["agents", "--json"]:
    print(json.dumps([{"sessionId": s, "pid": 1, "cwd": "", "kind": "bg", "startedAt": 0, "name": "", "status": "idle"}
                      for s in state["sessions"]]))
    sys.exit(0)
if "--bg" in args:
    assert "--session-id" not in args
    sid = str(uuid.uuid4())
    state["sessions"].append(sid); json.dump(state, open(state_path, "w"))
    payload = json.dumps({"session_id": sid, "cwd": os.getcwd(), "source": "startup",
                          "transcript_path": f"/transcripts/{sid}.jsonl"})
    subprocess.run([sys.executable, "-m", "fovea.hook", "SessionStart"], input=payload, text=True, check=True,
                   capture_output=True)
    subprocess.run([sys.executable, "-m", "fovea.cli", "prompt", "kickoff", "--session", f"claude-{sid}"],
                   check=True, capture_output=True)
    print(f"dispatched {sid}")
    sys.exit(0)
sys.exit(f"fake claude: unsupported {args}")
'''

OPENCODE = r'''#!{py}
import json, os, subprocess, sys, time, uuid
state_path = os.environ["FAKE_OC_STATE"]
def load():
    return json.load(open(state_path)) if os.path.exists(state_path) else {"sessions": []}
args = sys.argv[1:]
if args[:2] == ["session", "list"]:
    cwd = os.path.realpath(os.getcwd())
    print(json.dumps([s for s in load()["sessions"] if s["directory"] == cwd]))
    sys.exit(0)
if args[:1] == ["run"]:
    state = load()
    named = "--session" in args
    sid = args[args.index("--session") + 1] if named else "ses_" + uuid.uuid4().hex[:10]
    # Like OpenCode, take the session directory from PWD rather than the process cwd.
    directory = os.path.realpath(os.environ.get("PWD") or os.getcwd())
    now = int(time.time() * 1000)
    state["sessions"].append({"id": sid, "directory": directory, "created": now, "updated": now})
    json.dump(state, open(state_path, "w"))
    caller = ["--session", "opencode-" + sid] if named else ["--tool", "opencode"]
    res = subprocess.run([sys.executable, "-m", "fovea.cli", "prompt", "kickoff", *caller],
                         cwd=directory, capture_output=True, text=True)
    open(os.environ["FAKE_OC_LOG"], "a").write(res.stdout + res.stderr)
    sys.exit(res.returncode)
sys.exit(f"fake opencode: unsupported {args}")
'''


OSASCRIPT = r'''#!{py}
import json, os, re, sys, time
script = "\n".join(sys.argv[1:])
open(os.environ["FAKE_OSASCRIPT_LOG"], "a").write(script + "\n")
if os.environ.get("FAKE_OSASCRIPT_FAIL"):
    print("tab denied", file=sys.stderr)
    sys.exit(1)
# Stand in for the tab's shell starting the TUI: register the session the launch command names.
# The command rides in a script file now, so search the script text and any .sh file it execs.
# The do-script string is JSON-quoted; decode it first so paths with " or spaces extract whole.
candidates = [script]
decoded = script
found = re.search(r'do script ("(?:\\.|[^"\\])*")', script)
if found:
    try:
        decoded = json.loads(found.group(1))
        candidates.append(decoded)
    except ValueError:
        pass
quoted = re.search(r"'([^']*fovea-tab-[^']*\.sh)'", decoded)
tokens = [quoted.group(1)] if quoted else re.findall(r"(/[^\s\"']+\.sh)", decoded)
for token in tokens:
    try:
        candidates.append(open(token).read())
    except OSError:
        pass
match = next((m for text in candidates if (m := re.search(r"--session (\S+)", text))), None)
if match:
    state_path = os.environ["FAKE_OC_STATE"]
    state = json.load(open(state_path)) if os.path.exists(state_path) else {"sessions": []}
    now = int(time.time() * 1000)
    state["sessions"].append({"id": match.group(1), "directory": os.path.realpath(os.environ["PWD"]),
                              "created": now, "updated": now})
    json.dump(state, open(state_path, "w"))
'''


def tab_script_path(osascript_text: str) -> Path | None:
    """The launch script a Terminal AppleScript execs, decoded from its JSON-quoted do-script string."""
    match = re.search(r'do script ("(?:\\.|[^"\\])*")', osascript_text)
    decoded = osascript_text
    if match:
        try:
            decoded = json.loads(match.group(1))
        except ValueError:
            pass
    found = re.search(r"'([^']*fovea-tab-[^']*\.sh)'", decoded) or re.search(
        r"(/[^\s\"']*fovea-tab-[^\s\"']+\.sh)", decoded
    )
    return Path(found.group(1)) if found else None


def install_fakes(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, body in (("gh", GH), ("claude", CLAUDE), ("opencode", OPENCODE), ("osascript", OSASCRIPT)):
        path = bin_dir / name
        path.write_text(body.replace("{py}", PY), encoding="utf-8")
        path.chmod(0o755)
