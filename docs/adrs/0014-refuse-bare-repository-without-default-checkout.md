# ADR-0014: Refuse a bare repository with no default-branch checkout

- **Status:** Accepted (2026-12-20)
- **Milestone:** M1b
- **Related:** [0006](0006-settings-layers-and-required-checks.md), [0013](0013-worktree-removal-keeps-fovea-state-consistent.md)

## Decision

Fovea supports two repository layouts: a plain checkout, where `<project>/` is the main checkout and new worktrees go beside it, and a bare repository (`<project>/.git`, `<project>/.bare`, or `<name>.git`) with a default-branch checkout, where that checkout is the main checkout and new worktrees go beside it inside `<project>`.

A bare repository with no checkout of its default branch is refused, and a bare repository under any other directory name is refused without a suggested command, by `fovea start`, `fovea discuss`, `fovea worktree add`, `remove` and `prune`, and `fovea drop` of a worktree target. `main_worktree` raises `NoMainCheckoutError` when there is no default-branch checkout to anchor the work; command entry points catch it (`cli.main` for `start` and `discuss`, and the `worktree`, `drop` and `prune` handlers via `GitError`) and exit 1 with a message naming the bare repository, the missing default-branch checkout, and the `git -C <bare> worktree add <target> <branch>` command that creates one. Nothing is created: no worktree, workstream record, kickoff, or tracker update.

Settings, tracker calls, and worktree placement are read from the main checkout. A bare repository without a default-branch checkout has none, so the refusal runs before any settings layer, tracker call, or placement decision. `default_branch` reads a bare repository's `HEAD` when that branch resolves, so a non-`main` default branch (such as `trunk`) is recognized.

Read-only `fovea worktree list` and `path` keep running from the directory they are given.

## Why

`main_worktree` previously fell back to the bare directory. `fovea start` then ran settings, the tracker, and placement against it: `<project>/.git` yielded `<project>/<name>`, while `<name>.git` yielded `<parent>/<name>`. Neither placement was a decision, and there is no working tree in which to launch a session. Returning `""` instead made removal callers pass an empty git `cwd`; raising an error makes the missing checkout explicit to every caller. The smoke harness already refuses a bare repository with no default-branch checkout.

## Consequences

- `fovea start`, `fovea discuss`, and worktree operating commands fail with setup instructions until the owner adds a default-branch checkout.
- No session launches inside a bare repository directory.
- Plain and bare-with-default-checkout layouts are unchanged.
