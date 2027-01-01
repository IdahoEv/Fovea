"""Multi-model reviewer selection, launch command building, and finding validation (ADR-0017)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RUNNER_ENV_MARKER = "FOVEA_REVIEW_RUNNER"
STRIPPED_ENV_PREFIXES = ("ANTHROPIC_", "OPENAI_", "GEMINI_")
VALID_SEVERITIES = ("critical", "major", "minor")
_TOP_KEYS = frozenset({"design", "findings", "unverified"})
_DESIGN_KEYS = frozenset({"verdict", "reason", "alternative"})
_FINDING_KEYS = frozenset({"severity", "file", "line", "defect", "failure", "fix", "verification"})

_PREFIX_FAMILIES: tuple[tuple[str, str], ...] = (
    ("claude-", "anthropic"),
    ("gpt-", "openai"),
    ("gemini-", "gemini"),
    ("deepseek-", "deepseek"),
)
_UNKNOWN_MODEL_HOST_FAMILIES: dict[str, str] = {
    "claude": "anthropic",
    "codex": "openai",
}
_DENY_ALL_BUT_READING = [
    {"action": "*", "resource": "*", "effect": "deny"},
    {"action": "read", "resource": "*", "effect": "allow"},
    {"action": "glob", "resource": "*", "effect": "allow"},
    {"action": "grep", "resource": "*", "effect": "allow"},
]
_RUNNER_KEY_RE = re.compile(r"^runners\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)$")


class RunnerUnavailableError(ValueError):
    """Raised when an explicitly requested runner is not configured or incomplete."""


class FindingsValidationError(ValueError):
    """Raised when a reviewer reply does not satisfy the shared findings schema."""


@dataclass(frozen=True)
class RunnerSpec:
    name: str
    launcher: str
    model: str
    family: str = ""


@dataclass(frozen=True)
class PickResult:
    selected: tuple[RunnerSpec, ...]
    notes: tuple[str, ...]
    impl_family: str = ""


def findings_schema_path() -> Path:
    pkg_dir = Path(__file__).resolve().parent.parent
    bundled = pkg_dir / "_bundle" / "assets" / "schemas" / "findings.schema.json"
    if bundled.is_file():
        return bundled
    return pkg_dir.parent.parent / "assets" / "schemas" / "findings.schema.json"


def _strip_provider(model_id: str) -> str:
    return model_id.strip().rsplit("/", 1)[-1].lower()


def runners_from_settings(resolved: Mapping[str, Any]) -> dict[str, RunnerSpec]:
    grouped: dict[str, dict[str, str]] = {}
    for key, val in resolved.items():
        m = _RUNNER_KEY_RE.match(key)
        if m and isinstance(val, str):
            grouped.setdefault(m.group(1), {})[m.group(2)] = val
    out: dict[str, RunnerSpec] = {}
    for name, fields in sorted(grouped.items()):
        launcher = fields.get("launcher", "").strip()
        model = fields.get("model", "").strip()
        if launcher and model:
            out[name] = RunnerSpec(
                name=name,
                launcher=launcher,
                model=model,
                family=fields.get("family", "").strip().lower(),
            )
    return out


def family_for_model(model_id: str, runners: Mapping[str, RunnerSpec]) -> str:
    bare = _strip_provider(model_id)
    if not bare:
        return ""
    for runner in runners.values():
        if runner.family and _strip_provider(runner.model) == bare:
            return runner.family.lower()
    for prefix, family in _PREFIX_FAMILIES:
        if bare.startswith(prefix):
            return family
    return ""


def implementer_family(tool: str, model_id: str, runners: Mapping[str, RunnerSpec]) -> str:
    if model_id.strip():
        # A known model ID matching no runner or prefix stays unknown with no host default.
        return family_for_model(model_id, runners)
    return _UNKNOWN_MODEL_HOST_FAMILIES.get(tool.strip().lower(), "")


def _runner_family(runner: RunnerSpec, runners: Mapping[str, RunnerSpec]) -> str:
    return runner.family or family_for_model(runner.model, runners)


def _rank(
    runner: RunnerSpec,
    runners: Mapping[str, RunnerSpec],
    impl_model: str,
    impl_family: str,
) -> tuple[int, str]:
    r_family = _runner_family(runner, runners)
    impl_bare = _strip_provider(impl_model)
    r_bare = _strip_provider(runner.model)
    if impl_family and r_family and r_family != impl_family:
        return (0, r_family)
    if impl_bare and r_bare != impl_bare:
        return (1, r_family)
    if not impl_family and not impl_bare:
        return (0, r_family)
    return (2, r_family)


def pick_runners(
    pool_names: Sequence[str],
    runners: Mapping[str, RunnerSpec],
    count: int = 1,
    *,
    impl_model: str = "",
    impl_family: str = "",
    overrides: Sequence[str] | None = None,
) -> PickResult:
    notes: list[str] = []
    if not impl_family:
        notes.append("unknown implementer family; picked runners to differ from each other")

    selected: list[RunnerSpec] = []
    used_names: set[str] = set()
    used_families: set[str] = set()

    if overrides:
        for name in overrides:
            spec = runners.get(name)
            if spec is None:
                raise RunnerUnavailableError(f"requested runner {name!r} is not available")
            if name not in used_names:
                selected.append(spec)
                used_names.add(name)
                fam = _runner_family(spec, runners)
                if fam:
                    used_families.add(fam)

    available: list[RunnerSpec] = []
    for name in pool_names:
        spec = runners.get(name)
        if spec is None:
            notes.append(f"runner {name!r} unavailable; skipped")
            continue
        if name not in used_names:
            available.append(spec)

    if len(selected) < count and available:
        ranked = sorted(
            enumerate(available),
            key=lambda item: (_rank(item[1], runners, impl_model, impl_family)[0], item[0]),
        )
        # First pass: prefer distinct families.
        for _, spec in ranked:
            if len(selected) >= count:
                break
            fam = _runner_family(spec, runners)
            if fam and fam in used_families:
                continue
            selected.append(spec)
            used_names.add(spec.name)
            if fam:
                used_families.add(fam)
        # Second pass: fill remaining slots with best-ranked unused runners.
        for _, spec in ranked:
            if len(selected) >= count:
                break
            if spec.name in used_names:
                continue
            selected.append(spec)
            used_names.add(spec.name)
            notes.append(f"fallback: runner {spec.name!r} repeats a selected model family")

    for spec in selected:
        rank, fam = _rank(spec, runners, impl_model, impl_family)
        if rank == 1 and impl_family:
            notes.append(f"fallback: runner {spec.name!r} shares implementer family {impl_family!r}")
        elif rank == 2 and (impl_family or impl_model):
            notes.append(f"fallback: runner {spec.name!r} uses the same model as the implementer")

    if len(selected) < count and pool_names:
        notes.append(f"fallback: only {len(selected)} of {count} requested runner(s) available")

    return PickResult(selected=tuple(selected), notes=tuple(notes), impl_family=impl_family)


def runner_env(
    base_env: Mapping[str, str],
    cwd: Path,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    cleaned = {
        k: v
        for k, v in base_env.items()
        if not k.startswith(STRIPPED_ENV_PREFIXES)
    }
    cleaned["PWD"] = str(cwd)
    cleaned[RUNNER_ENV_MARKER] = "1"
    if extra_env:
        cleaned.update(extra_env)
    return cleaned


def build_launch(launcher: str, prompt: str, model: str, schema_path: Path | None = None) -> tuple[list[str], dict[str, str]]:
    """Build argv and extra env with mandatory read-only controls."""
    schema = schema_path or findings_schema_path()
    if launcher == "claude":
        argv = [
            "claude",
            "-p",
            prompt,
            "--model",
            model,
            "--no-session-persistence",
            "--output-format",
            "json",
            "--tools",
            "Read,Grep,Glob",
            "--strict-mcp-config",
            "--json-schema",
            schema.read_text(encoding="utf-8"),
        ]
        return argv, {}
    if launcher == "codex":
        argv = [
            "codex",
            "exec",
            "-m",
            model,
            "--effort",
            "low",
            "--ephemeral",
            "-s",
            "read-only",
            "--output-schema",
            str(schema),
            prompt,
        ]
        return argv, {}
    if launcher == "opencode":
        agent = {"mode": "primary", "permissions": _DENY_ALL_BUT_READING}
        argv = ["opencode", "run", "--standalone", "--archived", "-m", model, "--agent", "fovea-reviewer", prompt]
        return argv, {"OPENCODE_CONFIG_CONTENT": json.dumps({"agents": {"fovea-reviewer": agent}})}
    if launcher == "agy":
        deny = {"permissions": {"deny": ["write_file(*)", "command(*)"]}}
        argv = [
            "agy",
            "-p",
            prompt,
            "--model",
            model,
            "--no-server",
            "--mode",
            "plan",
            "--sandbox",
            "--settings",
            json.dumps(deny),
            "--output-format",
            "json",
            "--json-schema",
            str(schema),
        ]
        return argv, {}
    raise ValueError(f"unsupported runner launcher: {launcher!r}")


def build_prompt(
    *,
    diff: str,
    lenses_text: str,
    criteria: str = "",
    triaged: str = "",
    schema_text: str = "",
) -> str:
    schema = schema_text or findings_schema_path().read_text(encoding="utf-8")
    sections = [
        "Review the diff below. Do not modify files, commit, or push.",
        "Return only a JSON object matching this schema, with no surrounding prose:",
        schema.strip(),
        (
            "Design verdict rule: set design to {\"verdict\": \"unsound\", \"reason\": \"...\", "
            "\"alternative\": \"...\"} only when the architecture has a structural flaw with a "
            "materially better concrete alternative. Never mark a routine or one-line bug as unsound. "
            "If you do not hold the architecture lens, set design to null."
        ),
    ]
    if lenses_text.strip():
        sections.extend(["## Lenses", lenses_text.strip()])
    if criteria.strip():
        sections.extend(["## Acceptance criteria", criteria.strip()])
    if triaged.strip():
        sections.extend(["## Already triaged", triaged.strip()])
    sections.extend(["## Diff", diff])
    return "\n\n".join(sections)


def extract_reply(output: str) -> dict[str, Any] | None:
    """Return the last JSON object containing a `findings` list anywhere in output."""
    decoder, found = json.JSONDecoder(), None
    for at, char in enumerate(output):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(output, at)
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        for candidate in (value, value.get("structured_output"), value.get("result")):
            if isinstance(candidate, str):
                candidate = extract_reply(candidate)
            if isinstance(candidate, dict) and isinstance(candidate.get("findings"), list):
                found = candidate
    return found


def validate_findings(reply: Mapping[str, Any], *, has_architecture_lens: bool) -> dict[str, Any]:
    """Validate a parsed reply against the shared schema and semantic design rules."""
    if set(reply.keys()) != _TOP_KEYS:
        raise FindingsValidationError(f"reply keys must be {sorted(_TOP_KEYS)}, got {sorted(reply.keys())}")

    design = reply["design"]
    if design is None:
        if has_architecture_lens:
            raise FindingsValidationError("design cannot be null when holding the architecture lens")
    elif isinstance(design, Mapping):
        if set(design.keys()) != _DESIGN_KEYS:
            raise FindingsValidationError(f"design keys must be {sorted(_DESIGN_KEYS)}")
        verdict = design["verdict"]
        reason = design["reason"]
        alternative = design["alternative"]
        if verdict not in ("sound", "unsound"):
            raise FindingsValidationError(f"invalid design.verdict: {verdict!r}")
        if reason is not None and not isinstance(reason, str):
            raise FindingsValidationError("design.reason must be a string or null")
        if alternative is not None and not isinstance(alternative, str):
            raise FindingsValidationError("design.alternative must be a string or null")
        if verdict == "unsound":
            if not (isinstance(reason, str) and reason.strip()):
                raise FindingsValidationError("unsound design requires a non-empty reason")
            if not (isinstance(alternative, str) and alternative.strip()):
                raise FindingsValidationError("unsound design requires a non-empty alternative")
    else:
        raise FindingsValidationError("design must be an object or null")

    findings = reply["findings"]
    if not isinstance(findings, list):
        raise FindingsValidationError("findings must be a list")
    for idx, item in enumerate(findings):
        if not isinstance(item, Mapping):
            raise FindingsValidationError(f"findings[{idx}] must be an object")
        if set(item.keys()) != _FINDING_KEYS:
            raise FindingsValidationError(f"findings[{idx}] keys must be {sorted(_FINDING_KEYS)}")
        if item["severity"] not in VALID_SEVERITIES:
            raise FindingsValidationError(f"findings[{idx}].severity must be one of {VALID_SEVERITIES}")
        if isinstance(item["line"], bool) or not isinstance(item["line"], int):
            raise FindingsValidationError(f"findings[{idx}].line must be an integer")
        for field_name in ("file", "defect", "failure", "fix", "verification"):
            if not isinstance(item[field_name], str):
                raise FindingsValidationError(f"findings[{idx}].{field_name} must be a string")

    unverified = reply["unverified"]
    if not isinstance(unverified, list) or not all(isinstance(x, str) for x in unverified):
        raise FindingsValidationError("unverified must be a list of strings")

    return dict(reply)
