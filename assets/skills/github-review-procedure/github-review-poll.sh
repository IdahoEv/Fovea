#!/usr/bin/env bash
# Poll the current branch's PR for new review activity from anyone other than the
# PR author — a submitted review, an inline review comment, or an issue comment.
#
# The old version only watched for *unresolved inline review threads*, which
# silently missed:
#   - reviews whose findings live in the review body (provider modules:
#     "Findings outside inline threads")
#   - top-level summary-only reviews
#   - plain PR issue comments
# It now snapshots the latest non-author activity timestamp at startup and fires
# when anything newer appears (and still fires immediately on an unresolved thread).
#
# An unresolved thread whose last comment is the agent's own reply is waiting on
# someone else: threads with people are never resolved for them, and counting one
# would end every later wait before the new push is reviewed.
#
# It also detects AI-reviewer SIGN-OFF: the latest non-author activity is a review
# whose body carries a generic all-clear marker or a matching provider's
# `signoff_patterns` (`fovea review-bots`), or an APPROVED state from any
# reviewer, AND there are no unresolved threads. That exits 3 so the caller can
# announce "ready to merge" instead of treating every exit-0 event as complaints.
# Findings-in-body reviews don't match the markers, so they still exit 0.
#
# Sign-off markers can be extended per repo/session via POLL_SIGNOFF_PATTERNS
# (an extended-regex, alternation already included; it is ORed with the defaults),
# e.g. for a future reviewer:
#   POLL_SIGNOFF_PATTERNS='@claude.*approved' github-review-poll.sh
#
# A provider's "couldn't run" notice (`unavailable_patterns` from `fovea
# review-bots`) is not a review: it is excluded from the activity above and
# reported as exit 4. Provider patterns apply only to reviews by that provider.
#
# Usage: github-review-poll.sh [pr_number]
# Exits 0 when new activity (possible complaints) is found; 1 on timeout;
# 2 when no PR is found; 3 when AI reviewers have signed off (all-clear, no
# unresolved threads); 4 when a reviewer reported it could not run; 5 on a setup
# error (missing jq, failing provider lookup, a failed baseline snapshot, or three
# failed snapshots in a row). A single failed snapshot mid-wait is retried.

command -v jq >/dev/null 2>&1 || {
  echo "github-review-poll: jq is required to read review-bot provider patterns" >&2
  exit 5
}

INTERVAL=${POLL_INTERVAL:-45}
TIMEOUT=${POLL_TIMEOUT:-7200}  # 2 hours

PR_NUMBER=${1:-$(gh pr view --json number --jq '.number' 2>/dev/null)}
if [ -z "$PR_NUMBER" ]; then
  echo "No PR found for the current branch."
  exit 2
fi

OWNER=$(gh repo view --json owner --jq '.owner.login')
REPO=$(gh repo view --json name --jq '.name')

# Sign-off phrases and unavailable-notice patterns come from the enabled review-bot
# provider modules (`fovea review-bots`), each applied only to reviews whose author
# matches that provider's `author_pattern`. Bodies are matched case-blind. A phrase
# marker counts only as a whole line (headings, bullets, emphasis and emoji allowed);
# LGTM only alone on the first line. A negated, quoted, conditional ("… once CI
# passes") or questioning marker is no sign-off.
if ! PROVIDERS_JSON=$(fovea review-bots); then
  echo "github-review-poll: \`fovea review-bots\` failed; cannot read review-bot provider patterns" >&2
  exit 5
fi
printf '%s' "$PROVIDERS_JSON" | jq -e 'type == "array"' >/dev/null 2>&1 || {
  echo "github-review-poll: \`fovea review-bots\` did not print a JSON array" >&2
  exit 5
}
SIGNOFF_PHRASES='ready to merge'
DEFAULT_SIGNOFF='(\A|\n)[ \t#*_+\p{So}\p{M}-]*('"$SIGNOFF_PHRASES"')[ \t\r*_.!\p{So}\p{M}]*(\n|\z)|\A[ \t]*(#+[ \t]*)?[*_]*lgtm[ \t\r*_.!]*(\n|\z)'
if [ -n "${POLL_SIGNOFF_PATTERNS:-}" ]; then
  SIGNOFF_RE="${DEFAULT_SIGNOFF}|${POLL_SIGNOFF_PATTERNS}"
else
  SIGNOFF_RE="${DEFAULT_SIGNOFF}"
fi
SIGNOFF_RE_JSON=$(jq -Rn --arg v "$SIGNOFF_RE" '$v')
PROVIDERS_JSON_LITERAL=$(jq -Rn --arg v "$PROVIDERS_JSON" '$v') || {
  echo "github-review-poll: invalid review-bot provider output" >&2
  exit 5
}

# One query for everything we care about.
read -r -d '' QUERY <<'GQL'
query($owner: String!, $repo: String!, $pr: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      author { login }
      reviews(last: 40) { nodes { author { login } submittedAt state body } }
      comments(last: 40) { nodes { author { login } createdAt } }
      reviewThreads(first: 100) {
        nodes {
          isResolved
          comments(first: 1) { nodes { author { login } createdAt } }
          latest: comments(last: 1) { nodes { body } }
        }
      }
    }
  }
}
GQL

# Prints ("-" stands for an empty timestamp so awk fields stay aligned):
# "<latest-non-author-ISO-timestamp-or-empty> <unresolved-thread-count> <signoff-flag> <latest-unavailable-ts-or-empty>"
# signoff-flag is 1 only when the single latest non-author item is a review that
# is APPROVED-state or whose body matches a sign-off marker.
snapshot() {
  gh api graphql -f query="$QUERY" -f owner="$OWNER" -f repo="$REPO" -F pr="$PR_NUMBER" --jq '
    def author_matches($p; $login):
      (($login // "") | test(($p.author_pattern // "a^"); "i"));
    def provider_signoff($providers; $login; $body):
      (($login // "") as $l
       | ($body // "") as $b
       | any($providers[];
           . as $p
           | author_matches($p; $l)
             and (($p.signoff_patterns // []) as $patterns
                  | (($patterns | length) > 0)
                    and ($b | test(("(\\A|\\n)[ \\t#*_+\\p{So}\\p{M}-]*(" + ($patterns | join("|")) + ")[ \\t\\r*_.!\\p{So}\\p{M}]*(\\n|\\z)"); "i")))));
    def provider_unavailable($providers; $login; $body):
      (($login // "") as $l
       | ($body // "") as $b
       | any($providers[];
           . as $p
           | author_matches($p; $l)
             and (($p.unavailable_patterns // []) as $patterns
                  | (($patterns | length) > 0)
                    and ($b | test(($patterns | join("|")); "i")))));
    ('"$PROVIDERS_JSON_LITERAL"' | fromjson) as $providers
    | .data.repository.pullRequest as $pr
    | ($pr.author.login) as $me
    | [
        ($pr.reviews.nodes[]
         | select(.author.login != $me
             and (provider_unavailable($providers; .author.login; .body) | not))
         | {ts: .submittedAt, kind: "review", state: .state, body: (.body // ""), login: (.author.login // "")}),
        ($pr.comments.nodes[]
         | select(.author.login != $me)
         | {ts: .createdAt, kind: "comment", login: (.author.login // "")}),
        ($pr.reviewThreads.nodes[].comments.nodes[]
         | select(.author.login != $me)
         | {ts: .createdAt, kind: "thread", login: (.author.login // "")})
      ]
    | map(select(.ts != null))
    | (sort_by(.ts) | last // {ts: "", kind: "none", login: "", body: ""}) as $latest
    | ([$pr.reviewThreads.nodes[]
        | select(.isResolved == false
            and ((.latest.nodes[0].body // "")
                 | test("(\\A|\\n)_🤖 Claude-generated comment_\\s*\\z") | not))]
       | length) as $unresolved
    | (if $latest.kind == "review" and ($latest.state == "APPROVED") then 1
       elif $latest.kind == "review"
         and (($latest.body | test('"$SIGNOFF_RE_JSON"'; "i"))
              or provider_signoff($providers; $latest.login; $latest.body))
       then 1 else 0 end) as $signoff
    | ([$pr.reviews.nodes[]
        | select(.author.login != $me
            and provider_unavailable($providers; .author.login; .body))
        | .submittedAt] | max // "") as $unavail
    | "\(if $latest.ts == "" then "-" else $latest.ts end) \($unresolved) \($signoff) \(if $unavail == "" then "-" else $unavail end)"
  '
}

baseline=$(snapshot) || {
  echo "github-review-poll: snapshot query failed" >&2
  exit 5
}
[ -n "$baseline" ] || {
  echo "github-review-poll: snapshot query returned no data" >&2
  exit 5
}
base_ts=$(echo "$baseline" | awk '{print $1}')
base_unavail=$(echo "$baseline" | awk '{print $4}')
[ "$base_ts" = "-" ] && base_ts=""
[ "$base_unavail" = "-" ] && base_unavail=""
echo "Polling PR #$PR_NUMBER ($OWNER/$REPO) every ${INTERVAL}s for up to $((TIMEOUT / 60)) min."
echo "Baseline latest non-author activity: ${base_ts:-<none>}"

newer_than_baseline() {
  # $1 = candidate timestamp
  [ -n "$1" ] && [ "$1" != "$base_ts" ] && { [ -z "$base_ts" ] || [[ "$1" > "$base_ts" ]]; }
}

end=$((SECONDS + TIMEOUT))
failures=0
while [ $SECONDS -lt $end ]; do
  sleep $INTERVAL
  if ! cur=$(snapshot); then
    failures=$((failures + 1))
    echo "github-review-poll: snapshot query failed ($failures in a row)" >&2
    [ $failures -ge 3 ] && exit 5
    continue
  fi
  failures=0
  cur_ts=$(echo "$cur" | awk '{print $1}')
  unresolved=$(echo "$cur" | awk '{print $2}')
  signoff=$(echo "$cur" | awk '{print $3}')
  cur_unavail=$(echo "$cur" | awk '{print $4}')
  [ "$cur_ts" = "-" ] && cur_ts=""
  [ "$cur_unavail" = "-" ] && cur_unavail=""

  echo "$(date '+%H:%M:%S') — latest: ${cur_ts:-<none>}  unresolved threads: ${unresolved:-error}  signoff: ${signoff:-?}"

  # Sign-off: fresh all-clear review and nothing left unresolved.
  if [ "$signoff" = "1" ] && newer_than_baseline "$cur_ts" \
     && [ -n "$unresolved" ] && [ "$unresolved" -eq 0 ] 2>/dev/null; then
    echo "AI reviewers signed off ($cur_ts), no unresolved threads — ready to merge."
    exit 3
  fi

  if newer_than_baseline "$cur_ts"; then
    echo "New review activity detected: $cur_ts"
    exit 0
  fi

  if [ -n "$unresolved" ] && [ "$unresolved" -gt 0 ] 2>/dev/null; then
    echo "Unresolved review threads present ($unresolved)."
    exit 0
  fi

  if [ -n "$cur_unavail" ] && [ "$cur_unavail" != "$base_unavail" ] \
     && { [ -z "$base_unavail" ] || [[ "$cur_unavail" > "$base_unavail" ]]; }; then
    echo "A reviewer reported it could not run ($cur_unavail) — no review will arrive."
    exit 4
  fi
done

echo "No new review activity after $((TIMEOUT / 60)) minutes. Polling stopped."
exit 1
