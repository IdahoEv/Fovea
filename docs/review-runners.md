# Reviewer runners in local review

Settings for multi-model local review (ADR-0017).

```yaml
runners:
  deepseek:
    launcher: opencode   # claude | codex | opencode | agy
    model: opencode-go/deepseek-v4.1-flash
    family: deepseek     # optional; otherwise matched by runner or model-ID prefix
  glm:
    launcher: opencode
    model: opencode-go/glm-5
    family: zhipu

reviews:
  local:
    runners: [deepseek, glm]
    pick: 2              # number of runners to pick
    split: lens          # lens (default) | model
    require: [architecture]
```

| Setting | Layers | Behavior |
|---|---|---|
| `runners.<name>.{launcher,model,family}` | `U`, `P` | Defines a reviewer runner. Read-only controls are fixed by the launcher and cannot be overridden. |
| `reviews.<name>.runners` | `U`, `P` | Candidate runner names. Left out of base-branch copies of `required` reviews. |
| `reviews.<name>.pick` | `U`, `R`, `P`, `W` | Number of runners chosen per review (integer >= 1). |
| `reviews.<name>.split` | `U`, `R`, `P`, `W` | `lens` (default): one session per lens per runner. `model`: one session holding all lenses per runner. |
| `reviews.<name>.require` | `U`, `R`, `P`, `W` | Lenses combined across active layers (deduplicated, order preserved). |

Run a reviewer directly with `fovea run-reviewer`:

```sh
fovea run-reviewer --base origin/main --lenses architecture,correctness --session <id>
```

The command embeds the diff in the prompt, sets `cwd` and `PWD`, strips `ANTHROPIC_*`/`OPENAI_*`/`GEMINI_*`, sets `FOVEA_REVIEW_RUNNER=1` so Fovea's hooks skip it, checks `git status`/refs/`HEAD` before and after, and validates the reply against `assets/schemas/findings.schema.json`.
