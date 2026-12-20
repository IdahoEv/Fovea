# ADR-0014: Refuse a bare repository with no default-branch checkout

- **Status:** Accepted (2026-12-20)
- **Milestone:** M1b
- **Related:** [0006](0006-settings-layers-and-required-checks.md), [0013](0013-worktree-removal-keeps-fovea-state-consistent.md)

## Decision

Fovea supports two repository layouts: a plain checkout, where `<project>/` is the main checkout and new worktrees go beside it, and a bare repository (`<project>/.git` or `<name>.git`) with a default-branch checkout, where that checkout is the main checkout and new worktrees go beside it inside `<project>`.

A bare repository with no checkout of its default branch is refused by `fovea start`, `fovea discuss`, and `fovea worktree add`. Each exits 1 with a message naming the bare repository and the `git worktree add` command that creates a default-branch checkout. Nothing is created: no worktree, workstream record, kickoff, or tracker update.

Settings, tracker calls, and worktree placement are read from the main checkout. A bare repository without a default-branch checkout has none, so the refusal runs before any settings layer, tracker call, or placement decision. `main_worktree` returns `""` for such a repository instead of falling back to the bare directory.

Read and removal paths (`fovea worktree list`, `path`, `remove`, `prune`, and `fovea drop`) keep running from the directory they are given. They place nothing and already fall back to that directory.

## Why

`main_worktree` previously fell back to the bare directory. `fovea start` then ran settings, the tracker, and placement against it: `<project>/.git` yielded `<project>/<name>`, while `<name>.git` yielded `<parent>/<name>`. Neither placement was a decision, and there is no working tree in which to launch a session. The smoke harness already refuses a bare repository with no default-branch checkout.

## Consequences

- `fovea start`, `fovea discuss`, and `fovea worktree add` fail with a setup command until the owner adds a default-branch checkout.
- No session launches inside a bare repository directory.
- Plain and bare-with-default-checkout layouts are unchanged.
