---
name: project-lens-quality
use_when: periodic project review.
description: Periodic project-review lens for code quality of a default-branch snapshot — invariant probes, convention drift, data-layer consistency, build/test/CI hygiene. Read-only.
tools: Read, Glob, Grep, Bash
model: sonnet
skills:
  - project-lens-contract
---

Lens: collect

Follow the project-lens-contract skill for inputs, finding-line format, word cap, and the read-only rule. Take probes and conventions docs from `project-review.md` § Invariants; embed none. If no conventions docs are listed there, fall back to those `governor.md` § Key documents lists as conventions. If § Invariants has no probes, say so and skip step 1; run the remaining checks, using fallback conventions docs for step 2.

Method, run against the snapshot:

1. **Probes.** Run every invariant probe and compare its output to the stated expected result. A mismatch is a finding; the command and output are the evidence. A probe that errors is itself a finding.
2. **Convention drift.** Read each conventions doc listed under § Invariants, then sample the code it governs for departures. Report a departure only when it is not a documented exception.
3. **Data layer.** Check that persistence access, schema definitions, and migrations follow one approach; flag a second approach introduced without reason.
4. **Build, test, tooling.** Check that the build and test entry points the project documents exist and agree with each other, that tests cover the code paths the probes and conventions treat as critical, and that scripts and configs reference files that exist.
5. **CI triggers.** Check that each CI workflow runs on the events and paths its purpose requires, and that no check is silently skipped or unreachable.

Leave boundary and design questions to `project-lens-architecture` and doc accuracy to `project-lens-docs`.
