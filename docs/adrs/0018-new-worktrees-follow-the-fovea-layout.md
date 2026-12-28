# ADR-0018: New worktrees follow the Fovea layout

- **Status:** Accepted (2026-12-27)
- **Related:** [0015](0015-refuse-bare-repository-without-default-checkout.md), [0016](0016-layer-boundary-rules.md)

## Decision

In a repository Fovea uses, a new worktree goes beside the main checkout, on a new branch from `origin/<default>`, seeded from `worktree.sync` and then `.worktreeinclude`. Its directory is the branch name, or `naming.worktree.template`/`.form`, `naming.branch.template` or `naming.base` rendered with the branch name as `{desc}` when one is set. Literal text the branch already carries is not repeated, and a template that drops the name is ignored.

Fovea uses a repository when it has any of: a `.fovea/config.yaml` or personal project config, a custom naming setting above, an open workstream, or a `.workstream.json` in one of its worktrees.

Claude Code's `WorktreeCreate`/`WorktreeRemove` hooks apply this to its worktree tool, subagent isolation, `--worktree` and background sessions. A registered hook replaces Claude's git behaviour in every repository and cannot decline, so elsewhere the hook reproduces the default: `.claude/worktrees/<name>` on `worktree-<name>` from `origin/<default>` or else the current HEAD, with `.worktreeinclude` copied. Submodules get this default too.

| Agent | How the layout is applied |
|---|---|
| Claude Code | hooks; instruction for shell commands |
| OpenCode, Codex, agy | instruction only (`session-rules.md`): `fovea worktree add` |

`fovea-hook` passes both events to `fovea worktree hook`, because the hook layer may not import git code.

## Limits

- Claude keeps hook-created subagent worktrees; remove or prune the `agent-*` siblings.
- Claude's `worktree.baseRef: head` is ignored.
- A shell `git worktree add` is not intercepted.
- The instruction reaches only sessions that run `fovea prompt`, which covers every session Fovea launches or links.
- The hook fails when another checkout holds the branch; it reuses only the directory the layout would pick.
- Removal refuses dirty or Fovea-attached worktrees, ignoring the calling session's own unlinked record, and deletes only merged branches the hook created.
