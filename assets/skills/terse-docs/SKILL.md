---
name: terse-docs
description: Write or cut documentation — RFCs/ADRs, design docs, READMEs, PRDs, planning docs, PR bodies, code comments, docstrings. Use when asked to write, draft, revise, shorten, or tighten a document, or when a doc has grown past the length a busy reader will finish. Enforces conclusion-first, high-density prose in a plain human voice, and deletes the show-your-work reflex.
user-invocable: false
---

# Terse Docs

A doc nobody finishes documents nothing. Optimize for **the reader who will
spend 90 seconds on this**, not for proof the author was thorough.

Applies to documents, code comments and docstrings. Not to CLAUDE.md or chat.

## The budget

State it before writing. Default ceilings:

| Doc | Ceiling | Must survive a |
| --- | --- | --- |
| ADR / decision | 500 words | 1-sentence summary |
| RFC / design | 1,500 words | 3-bullet summary |
| Reference / inventory | 500 prose words, tables unlimited | — |
| README | 1 screen to first command | — |
| PRD | 1,000 words | table of requirements |
| PR body | 300 words | title alone |

Over budget is a **rewrite signal, not a formatting problem**. Hitting 3× the
ceiling means the doc is carrying material that belongs in a linked appendix, a
ticket, or nowhere.

**Measure prose, not total.** A schema inventory is mostly tables and that is
correct — tables are the deliverable, and their length has a floor set by the
subject. Count the words *outside* tables and code blocks; that is the number
that predicts whether a reader finishes.

## Know which kind of doc this is

Two kinds, two failure modes. Diagnose before cutting.

**Decision doc** (ADR, RFC, proposal) — argues for a conclusion. Fails by
narrating options analysis as prose and re-stating the recommendation ten
headings in. Fix: tables for options, conclusion once.

**Reference doc** (inventory, schema map, API surface) — tells the reader the
shape of something. Fails by **justifying**: "why this matters," "why I included
this," "why this doc doesn't duplicate its sibling." Fix below.

A reference doc that argues is the most common bloat case, because each
justifying clause looks locally reasonable.

## Write like a person

Short is not enough; the prose must also read like a person wrote it.
This section is for prose documents; code comments follow their own
section below. Reasons that link one claim to another stay ("because,"
"so"); reasons that defend why the doc or field exists still go.

- **An author in the sentence.** Recommendations and uncertainty get a
  first-person owner: "I recommend weekly," "we rejected X as too
  complex." Passive voice and system-as-agent ("was considered and
  rejected," "the schema chooses") hide who decided, the reader's first
  question.
- **Plain words, said the way you'd say them aloud.** A noun phrase
  invented for this doc ("readiness doc," "expansion slot," "event
  identity") is a coinage: define it at first use or use the plain
  phrase. Standard names (`immutable`, `foreign key`, `idempotent`) stay,
  especially when shorter than the paraphrase. Compressions like
  "immutable by database trigger," "status-gated," or "no exception for
  unpublished records" are bureaucratic, not dense: say them the way a
  person would. A sentence carrying more than two terms the reader must
  translate fails, even for an expert.
- **Every sentence parses in one pass.** Real subject, real verb, no
  noun-stacks. Each item in a list gets a verb or becomes a table row.
  Vary sentence length: one complete thought in a longer sentence beats
  three clipped fragments.
- **Ground every abstraction** with a concrete example within a sentence
  or two: "how much a customer owes, $30/month minus $2 per late day,"
  not `price_amount (integer, minor units)`.
- **Ask the reader's question, then answer it** (optional in reference
  docs). "What is this account's balance right now? A filter and a sum
  across every entry type at once."
- **Uncertainty is a request, not a hedge.** "TBD, I want your feedback
  on the cadence," not "may potentially be revisited." A dash aside that
  restates the sentence's point is throat-clearing in casual dress.
- **Emphasis budget.** Bold the decision or the one thing that matters.
  Bold per fact is bold on nothing.
- **Identifiers starve prose.** A paragraph threading code identifiers
  through every sentence is unreadable even when each sentence parses.
  Move the identifiers to a list or table; let the prose carry the
  reasoning.
- **Titles and headings in plain words.** A reader who knows the domain
  must know what the doc is about from the title alone. Stacked noun
  modifiers ("Schema Changes That Break Consumers: Insert-and-Re-point")
  fail; "Changing `config.json` when old rows can't be edited" passes.
  Define any abbreviation at first use; a legend the reader must hold in
  memory across sections is a rewrite signal.

## Reference docs: state, don't justify

The reader wants the shape of the data. They did not ask why you chose to
document it.

- **No "why this document exists" section.** One line of provenance (repo,
  branch, commit, date) earns its place; the rest is a link to the ticket.
- **No defending scope.** "This deliberately does not repeat X" → link X.
- **Facts carry themselves.** `retry_backoff_seconds` — "seconds before the
  first retry; doubles per attempt" is the fact. "A queue-only field with no
  dashboard analogue" is an argument for a different doc.
- **Analysis is a different document.** "Which fields are useful for ML,"
  "questions for product," "recommended exclusions" are design input for the
  downstream decision. Put them in that doc or the ticket and link.
- **No completeness theater** — "checked explicitly," "every claim traced."
  State findings; the provenance line already covers method.

Confirmed *absences* are facts and stay — "no points system, no wallet, no
redemption catalog" stops the next reader re-investigating.

## Structure

1. **Decision/answer first**, in ≤3 sentences, before any context. A reader who stops here must still have the answer.
2. **Why, compressed** — the 2–3 load-bearing reasons. Not every reason.
3. **Consequences** — what changes, who is affected, what breaks.
4. **Everything else**, if it earns its place.

Never make the reader reach heading 10 for the recommendation. If the
conclusion appears twice, cut the second one.

### The opening block is the deliverable

Write it **last**, from the finished doc, and make it the densest thing on the
page. It carries the decision or headline finding plus the load-bearing numbers
— counts, amounts, "N of M exist, 2 are used." A reader who stops here is the
majority case; they must leave with the answer, not a description of the
territory.

Specifically not: a statement of what the document covers, who asked for it, or
how it was produced. "This document inventories X" tells the reader nothing they
didn't get from the title.

Then delete the section that used to serve this purpose. An opening block plus a
surviving "Why this document exists" / "Overview" / "Background" is the same
content twice.

## The ladder

Before adding a section, stop at the first rung that works:

1. **Link it** — the fact lives somewhere already (ticket, schema, code, prior ADR).
2. **Table it** — options, trade-offs, requirements, and comparisons are tables.
   Prose comparing three options is the single biggest source of bloat. One
   clause per cell; a cell that needs three clauses is prose or a nested list
   under the table.
3. **One sentence** — most "sections" are a sentence.
4. **Write the section** — only when a reader genuinely needs the walkthrough.

## Cut on sight

- **Options analysis as narrative.** Rejected options get one table row each:
  option | why not. Not a subsection apiece.
- **Restating the title**, the ticket, or the previous paragraph.
- **Transitional throat-clearing** — "It's worth noting," "As discussed above,"
  "In order to," "It is important to understand that." Cut these; **keep the
  connectives that carry logic** — *because, so, but, which means* — one per
  logical link. A reader who must infer why fact B follows fact A is paying
  your debt.
- **Background the audience has.** Teammates don't need the project explained.
- **Hedge stacks** — "may potentially," "could possibly." Say it or cut it.
- **Summaries of a doc under 1,000 words.** The doc is the summary.
- **Process narration** — how the analysis was conducted. Nobody is grading it.
- **Deferred/future-work sections** that are really a ticket. File the ticket, link it.
- **Trailing justification clauses.** A fact followed by a comma and a reason the
  fact deserves to be there. Keep the fact, cut the clause.

## Keep, always

Terseness is about volume, never about completeness. Never cut:

- the decision and its real cost
- a constraint that would change a reader's action
- a known failure mode or a rejected option someone will re-propose
- numbers, dates, identifiers, exact names
- the thing that was actually asked for

**Compress by deleting words, not facts.** A doc that is short because it
dropped a constraint is worse than a long one.

## Revising an existing doc

1. Report prose words (excluding tables and code), total words, heading count.
2. Name the top 3 bloat sources with word counts.
3. Propose the cut *before* making it — the author may know why a section
   exists. Approval, then edit.

Never silently delete a section someone wrote.

Start with the opening block and the first two sections. That is where the
repair almost always is: a weak opener plus a meta section, several hundred
words, no facts lost in removing them.

## Code comments and docstrings

No word budget; the line target below governs. Default is no comment.

- **Write one only for what the code can't show:** a why, constraint, trap, unit,
  or exact external name.
- **Don't restate the code** or what a good name already says.
- **No narration** of steps, no section banners.
- **No justification clauses** — "this is important because…". Keep the fact.
- **No history, dates, or ticket/PR refs.**
- **Aim for 1–3 lines.** Longer usually means refactor, or the content belongs in a doc.
- **Docstrings:** one-line summary. Params and returns only where names and types
  leave ambiguity. Examples only when usage is non-obvious.

Never cut a constraint or known failure mode, even past 3 lines.

## Report

Documents only: word count against budget, and what you cut. One line.
