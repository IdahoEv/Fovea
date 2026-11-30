# Fovea

## Apply Your Attention Efficiently

Fovea is an an agentic software development workflow for optimizing the efficient use of human attention. In two years of daily work with coding agents like Claude Code, OpenCode, and Antigravity, I have found that human attention -- my attention -- is the bottleneck to efficient and effective agentic software development.

I can squeeze out the most productivity when my tools help me apply my attention when it is needed, where it is needed. I hate repetitive, boring, or time-consuming work: that's the computer's job. Fovea is designed to help offload every ounce of boring work into automation, allow you - the developer - to apply creativity and judgment with absolute efficiency.

## Design Principles

- Maximize efficient use of - the developer's time - above all other considerations. Enable me to apply attention when and where it will be the most impactful
- Secondarily, optimize efficient consumption of token budget and agent response time
- Maintain high-quality, test-backed code
- Maintain agent toolset neutrality - the tools should work equally well in OpenCode, Claude Code, Codex, and Antigravity, and facilitate switching between them
- Smooth out toolset differences, allowing the developer to use multiple tools in parallel and switch between them smoothly
- Where possible, maintain neutrality with other tools, allowing the developer to pick between front-end, back-end, and plug-in tools as they choose

## Glossary

- **Workstream**: a unit of work, usually backed by one or more tickets, intended to result in changes to code, being developed primarily by an AI agent.
- **Session**: an agent session with a context window, for example in Claude Code or OpenCode
- **Worktree**: A Git worktree (branch with a matching local directory). Fovea performs nearly all work in Git worktrees, and every workstream has one

## Session Types

Fovea defines several types of interactive and non-interactive agent sessions, with prompts and commands for working with them.

### Interactive Session Types

- **Governor** (command /governor): For writing and selecting tickets and launching other workflows.
- **Implement** (command /implement or /start): For implementing one or more tickets, from plan to PR.
- **Iterate** (command /iterate, post-M1): For interactive changes to code not backed by a previous ticket. Useful when the developer wants to see changes live and make decisions resulting from those changes, as when refining a front-end UI.
- **Talk** (command /discuss or /talk): For discussion and research

### Non-interactive Session Types

- Review manager (command /local-review-cycle): a headless session automated code review cycles of a PR, using a farm of sub-agents.
- Project review (command /project-review): a usually-headless session designed to provide overall review of a project, looking at high-level architecture, documentation, and ticket grooming. This tool watches for architectural problems, accumulation of technical debt, documentation drift, and other issues usually missed by the "tunnel vision" of PR-focused reviewers.

### Available Commands

- /pick
- /groom
- /start <ticket list>
- /open-pr
- /finalize
- /land
- /iterate (post-M1)
- /start, /implement
- /discuss, /talk
