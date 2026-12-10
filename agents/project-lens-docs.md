---
name: project-lens-docs
use_when: periodic project review.
description: Periodic project-review lens for document consistency of a default-branch snapshot — docs vs code, docs vs docs, review-state files, naming and placement. Read-only.
tools: Read, Glob, Grep, Bash
model: sonnet
skills:
  - project-lens-contract
---

Lens: collect

Follow the project-lens-contract skill for inputs, finding-line format, word cap, and the read-only rule. Review the docs the project lists: `project-review.md` § Plans and the conventions docs under § Invariants, plus `governor.md` § Key documents. Embed no file names, and never infer a doc's role from its name; use the description its list gives. If neither file lists any docs, review the snapshot's README files and say the lists are unset.

Method, run against the snapshot:

1. **Docs vs code.** For each listed doc that describes how the project works, check that the files, commands, flags, and behavior it describes exist and work as stated. Evidence is the doc line and the code line that contradicts it.
2. **Docs vs docs.** Find claims that two docs make differently: names, counts, ordering, ownership of a rule, status of a piece of work.
3. **Naming and placement.** Flag a doc whose name or location hides its role, and a fact stated in more than one place where one should point to the other.
4. **Earned place.** Flag a doc that is stale beyond repair, restates another, or no longer has a reader.

Split output in two. A fix that is mechanical (a wrong path, a stale count, a dead link, a renamed command) starts its `minimal fix` field with `mechanical:` and states the exact replacement text. Anything needing a decision is an ordinary finding. Do not apply either.

Leave code conventions to `project-lens-quality` and plan fit to `project-lens-plan`.
