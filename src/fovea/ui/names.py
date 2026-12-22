"""Surface naming transforms and token expansion ({base}, {key}, {desc}, {type}, {provider}, {chain})."""

from __future__ import annotations

import re

from fovea.contracts import NamingContext
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import explain_key, resolve
from fovea.settings.schema import VALID_CHAIN_MODES as CHAIN_MODES

VALID_FORMS = ("kebab", "words", "Title", "snake")
SURFACES = ("key", "base", "branch", "worktree", "session", "pr", "commit")

DEFAULT_SURFACE_FORMS: dict[str, str] = {
    "branch": "kebab",
    "worktree": "kebab",
    "session": "words",
    "pr": "words",
    "commit": "words",
}

DEFAULT_PROVIDER_TOKENS: dict[str, dict[str, str]] = {
    "github": {"brief": "Is", "full": "Issue"},
    "shortcut": {"brief": "sc", "full": "shortcut"},
}


def ascii_separate(text: str) -> str:
    """Replace any non-ASCII-alphanumeric byte with an ASCII space."""
    raw = text.encode("utf-8", "surrogateescape")
    return re.sub(rb"[^A-Za-z0-9]", b" ", raw).decode("ascii")


def title_words(words: list[str]) -> str:
    out: list[str] = []
    for w in words:
        out.append(w if re.fullmatch(r"[A-Z0-9]{2,}", w) else w[:1].upper() + w[1:])
    return " ".join(out)


def format_text(text: str, form: str) -> str:
    """Render a phrase in kebab, words, Title, or snake form."""
    words = ascii_separate(text).split()
    if not words:
        return ""
    if form == "kebab":
        return "-".join(w.lower() for w in words)
    if form == "snake":
        return "_".join(w.lower() for w in words)
    if form == "Title":
        return title_words(
            [w.upper() if re.fullmatch(r"[A-Z0-9]{2,}", w) else w.lower() for w in words]
        )
    return " ".join(w if re.fullmatch(r"[A-Z0-9]{2,}", w) else w.lower() for w in words)


def _clean_rendered(text: str, form: str) -> str:
    s = text.strip()
    s = re.sub(r"^[/:\-_]+\s*", "", s)
    s = re.sub(r"[\s:\-_]+$", "", s)
    if form == "kebab":
        s = re.sub(r"\s+", "-", s)
        s = re.sub(r"-{2,}", "-", s)
    elif form == "snake":
        s = re.sub(r"\s+", "_", s)
        s = re.sub(r"_{2,}", "_", s)
    else:
        s = re.sub(r" {2,}", " ", s)
    return s.strip()


def _provider_for_context(naming_ctx: NamingContext) -> str:
    if naming_ctx.provider:
        return naming_ctx.provider
    for t in naming_ctx.tickets:
        if t.provider:
            return t.provider
    return ""


def _provider_token(naming_ctx: NamingContext, style: str, settings_ctx: SettingsContext) -> str:
    provider = _provider_for_context(naming_ctx)
    if not provider:
        return ""
    mode = style if style in ("brief", "full") else "brief"
    defaults = DEFAULT_PROVIDER_TOKENS.get(provider, {"brief": f"{provider}-", "full": provider})
    custom = resolve(f"naming.provider.{provider}.{mode}", settings_ctx, default="")
    return str(custom) if custom else defaults[mode]


def _user_mode(key: str, settings_ctx: SettingsContext) -> str:
    winner, _ = explain_key(key, settings_ctx)
    if winner is None or winner.layer == "D":
        return ""
    return str(winner.value or "")


def _surface_mode(surface: str, settings_ctx: SettingsContext) -> str:
    own = _user_mode(f"naming.{surface}.chain.mode", settings_ctx) if surface else ""
    if not own and surface == "worktree":
        own = _user_mode("naming.branch.chain.mode", settings_ctx)
    if own:
        return own
    if surface in ("branch", "worktree"):
        # `count` adds parentheses that need shell quoting; only an explicit user mode overrides `all`.
        return _user_mode("naming.chain.mode", settings_ctx) or "all"
    return str(resolve("naming.chain.mode", settings_ctx, default="count") or "count")


def _chain_token(
    naming_ctx: NamingContext,
    option: str,
    settings_ctx: SettingsContext,
    surface: str = "",
) -> str:
    ids = [t.id for t in naming_ctx.tickets if t.id]
    if not ids:
        return ""
    sep = ""
    if surface in ("branch", "worktree", "session", "pr", "commit"):
        sep = str(resolve(f"naming.{surface}.key.ticket_separator", settings_ctx, default="") or "")
    if not sep:
        sep = str(resolve("naming.key.ticket_separator", settings_ctx, default="+") or "+")
    mode = option if option in CHAIN_MODES else _surface_mode(surface, settings_ctx)
    if mode == "first":
        return ids[0]
    if mode == "last":
        return ids[-1]
    if mode == "count":
        return ids[0] if len(ids) == 1 else f"{ids[0]}{sep}({len(ids) - 1})"
    return sep.join(ids)


def derive_key(
    naming_ctx: NamingContext,
    settings_ctx: SettingsContext,
    surface: str = "",
) -> str:
    """Compute key from tickets using naming.[<surface>.]key.template, or return empty string when no tickets."""
    if not naming_ctx.tickets:
        return ""
    tmpl = ""
    if surface in ("branch", "worktree", "session", "pr", "commit"):
        tmpl = str(resolve(f"naming.{surface}.key.template", settings_ctx, default="") or "")
    if not tmpl:
        tmpl = str(resolve("naming.key.template", settings_ctx, default="{provider}{chain}") or "{provider}{chain}")

    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        opt = match.group(2) or ""
        if name == "provider":
            return _provider_token(naming_ctx, opt, settings_ctx)
        if name == "chain":
            return _chain_token(naming_ctx, opt, settings_ctx, surface=surface)
        return match.group(0)

    return re.sub(r"\{([a-z]+)(?::([A-Za-z0-9_+-]+))?\}", repl, tmpl).strip()


def _render_base(
    naming_ctx: NamingContext,
    settings_ctx: SettingsContext,
    form: str,
    surface: str = "",
) -> str:
    base_tmpl = str(resolve("naming.base", settings_ctx, default="{key} {desc}") or "{key} {desc}")
    return _render_template(
        base_tmpl,
        naming_ctx,
        settings_ctx,
        form=form,
        surface=surface,
        in_base=True,
    )


def _render_template(
    template: str,
    naming_ctx: NamingContext,
    settings_ctx: SettingsContext,
    *,
    form: str = "words",
    surface: str = "",
    in_base: bool = False,
) -> str:
    key_val = derive_key(naming_ctx, settings_ctx, surface=surface)

    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        opt = match.group(2) or ""
        if name == "key":
            return key_val
        if name == "provider":
            return _provider_token(naming_ctx, opt, settings_ctx)
        if name == "chain":
            return _chain_token(naming_ctx, opt, settings_ctx, surface=surface)
        if name == "desc":
            target_form = opt if opt in VALID_FORMS else form
            return format_text(naming_ctx.slug, target_form)
        if name == "type":
            if not naming_ctx.type:
                return ""
            target_form = opt if opt in VALID_FORMS else form
            return format_text(naming_ctx.type, target_form)
        if name in ("phase", "tags"):
            return naming_ctx.tags
        if name == "base":
            if in_base:
                return f"{key_val} {format_text(naming_ctx.slug, form)}".strip()
            return _render_base(naming_ctx, settings_ctx, form=form, surface=surface)
        return match.group(0)

    rendered = re.sub(r"\{([a-z]+)(?::([A-Za-z0-9_+-]+))?\}", repl, template)
    return _clean_rendered(rendered, form)


def surface_name(
    surface: str,
    naming_ctx: NamingContext,
    settings_ctx: SettingsContext,
) -> str:
    """Render a surface ('key' | 'base' | 'branch' | 'worktree' | 'session' | 'pr' | 'commit')."""
    norm_surface = "session" if surface == "row" else surface
    if norm_surface == "key":
        return derive_key(naming_ctx, settings_ctx)

    default_form = DEFAULT_SURFACE_FORMS.get(norm_surface, "words")
    form = str(resolve(f"naming.{norm_surface}.form", settings_ctx, default=default_form) or default_form)
    if form not in VALID_FORMS:
        form = default_form

    if norm_surface == "base":
        return _render_base(naming_ctx, settings_ctx, form=form)

    tmpl_prov, _ = explain_key(f"naming.{norm_surface}.template", settings_ctx)
    tmpl = str(tmpl_prov.value) if tmpl_prov is not None else ""
    if norm_surface == "worktree" and (tmpl_prov is None or tmpl_prov.layer == "D"):
        branch_prov, _ = explain_key("naming.branch.template", settings_ctx)
        if branch_prov is not None and branch_prov.layer != "D":
            tmpl = str(branch_prov.value)
    elif norm_surface == "pr" and (tmpl_prov is None or tmpl_prov.layer == "D"):
        base_prov, _ = explain_key("naming.base", settings_ctx)
        if base_prov is not None and base_prov.layer != "D":
            tmpl = "{base}"

    if not tmpl:
        if norm_surface == "session":
            tmpl = "{phase} {base}"
        elif norm_surface == "pr":
            tmpl = "{key}: {desc}"
        elif norm_surface == "commit":
            tmpl = "{desc}"
        else:
            tmpl = "{base}"

    out = _render_template(
        tmpl,
        naming_ctx,
        settings_ctx,
        form=form,
        surface=norm_surface,
    )
    if norm_surface == "worktree":
        out = out.replace("/", "-")
    return out
