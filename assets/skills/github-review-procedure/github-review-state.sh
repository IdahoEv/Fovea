#!/usr/bin/env bash
# github-review-state.sh [--pr N] [--local N[*]] [--bare] — print the review-rounds status line:
#   Code Review Rounds: 2 local*, 1 <Bot label>, 0 <Another label>
#
# Local rounds come from this workstream's `review.state` telemetry (source local): the
# highest round started, with a * while the latest local event is a round start (the
# cycle is still running). --local N[*] overrides it.
#
# Bot rounds and in-flight stars come from the enabled review-bot provider modules
# (`fovea review-bots`): each provider's author_pattern, unavailable_patterns and
# rounds.in_flight. Rounds = reviews the bot submitted on the PR, not counting its
# unavailable notices. A * follows a provider's label when a round is in flight:
# in_flight request, while its latest review request is newer than its latest review
# or notice (requests to bots are not in reviewRequests, only in the timeline);
# in_flight push, while the head commit is newer than its last review.
# A provider is omitted until it has a completed or running round (0 without a * is hidden).
# Exits 0 on success, 1 on a usage error, 5 on a setup error (missing jq or failing provider lookup).
set -euo pipefail

command -v jq >/dev/null 2>&1 || {
  echo "github-review-state: jq is required to read review-bot provider patterns" >&2
  exit 5
}

pr="" local_n="" bare=0
while [ $# -gt 0 ]; do
  case "$1" in
    --pr)    pr="${2:?--pr needs a value}"; shift 2 ;;
    --local) local_n="${2:?--local needs a value}"; shift 2 ;;
    --bare)  bare=1; shift ;;
    *) echo "usage: github-review-state.sh [--pr N] [--local N[*]] [--bare]" >&2; exit 1 ;;
  esac
done
# Highest local round started in this workstream's telemetry; trailing * while that round is open.
local_rounds_from_telemetry() {
  local root ws log
  root="$(git rev-parse --show-toplevel 2>/dev/null)" || return 0
  ws="$(jq -r '.id // empty' "$root/.workstream.json" 2>/dev/null || true)"
  log="${XDG_STATE_HOME:-$HOME/.local/state}/fovea/telemetry/log"
  [ -n "$ws" ] && compgen -G "$log/*.jsonl" >/dev/null || return 0
  cat "$log"/*.jsonl | { grep -F -- "$ws" || true; } | jq -rs --arg ws "$ws" '
    [.[] | select(.type == "review.state" and .workstream_id == $ws and .source == "local")]
    | sort_by([.time // "", .host_id // "", .seq // 0])
    | (map(select(.change == "round_started") | .round // 0) | max // 0) as $n
    | if $n == 0 then empty
      else "\($n)\(if (last | .change) == "round_started" then "*" else "" end)" end' 2>/dev/null || true
}
if [ -z "$local_n" ]; then
  local_n="$(local_rounds_from_telemetry)"
  : "${local_n:=0}"
fi
[ -n "$pr" ] || pr="$(gh pr view --json number --jq .number 2>/dev/null || true)"

if ! PROVIDERS_JSON=$(fovea review-bots); then
  echo "github-review-state: \`fovea review-bots\` failed; cannot read review-bot provider patterns" >&2
  exit 5
fi
printf '%s' "$PROVIDERS_JSON" | jq -e 'type == "array"' >/dev/null 2>&1 || {
  echo "github-review-state: \`fovea review-bots\` did not print a JSON array" >&2
  exit 5
}
bot_parts=""

if [ -n "$pr" ]; then
  owner="$(gh repo view --json owner --jq .owner.login)" || {
    echo "github-review-state: failed to read the repository owner from gh" >&2
    exit 5
  }
  repo="$(gh repo view --json name --jq .name)" || {
    echo "github-review-state: failed to read the repository name from gh" >&2
    exit 5
  }
  reviews_raw="$(gh api "repos/$owner/$repo/pulls/$pr/reviews" --paginate --slurp)" || {
    echo "github-review-state: failed to fetch PR reviews from gh" >&2
    exit 5
  }
  head_at="$(gh pr view "$pr" --json commits --jq '.commits[-1].committedDate')" || {
    echo "github-review-state: failed to read the PR head commit from gh" >&2
    exit 5
  }
  timeline_json="$(gh api graphql -f query='
    query($o: String!, $r: String!, $n: Int!) {
      repository(owner: $o, name: $r) { pullRequest(number: $n) {
        timelineItems(last: 30, itemTypes: [REVIEW_REQUESTED_EVENT, REVIEW_REQUEST_REMOVED_EVENT]) {
          nodes { __typename createdAt
            ... on ReviewRequestedEvent { requestedReviewer { ... on Bot { login } } }
            ... on ReviewRequestRemovedEvent { requestedReviewer { ... on Bot { login } } } } } } } }' \
    -f o="$owner" -f r="$repo" -F n="$pr" \
    --jq '.data.repository.pullRequest.timelineItems.nodes')" || {
    echo "github-review-state: failed to fetch the review-request timeline from gh" >&2
    exit 5
  }
  bot_parts="$(jq -nr --argjson providers "$PROVIDERS_JSON" --argjson reviews "$reviews_raw" \
    --argjson timeline "$timeline_json" --arg head "$head_at" '
    def list: if length > 0 and (.[0] | type) == "array" then add // [] else . end;
    def unavailable($p):
      ($p.unavailable_patterns // []) as $u
      | ($u | length) > 0 and ((.body // "") | test($u | join("|"); "i"));
    ($reviews | list) as $all
    | ($timeline // []) as $tl
    | [ $providers[] as $p
        | ($all | map(select((.user.login // "") | test($p.author_pattern)))) as $authored
        | ($authored | map(select(unavailable($p) | not))) as $real
        | ($authored | map(select(unavailable($p)))) as $notices
        | ($real | length) as $count
        | ($real | map(.submitted_at // "") | max // "") as $last
        | (($real + $notices) | map(.submitted_at // "") | max // "") as $answered
        | ([ $tl[] | select((.requestedReviewer.login // "") | test($p.author_pattern)) ] | last) as $event
        | (if $event != null and $event.__typename == "ReviewRequestedEvent" then ($event.createdAt // "") else "" end) as $requested
        | (if ($p.rounds.in_flight // "request") == "request"
             then (if $requested != "" and $requested > $answered then "*" else "" end)
           elif ($p.rounds.in_flight // "") == "push"
             then (if $count > 0 and $head > $last then "*" else "" end)
           else "" end) as $star
        | select($count > 0 or $star != "")
        | ", \($count) \($p.label)\($star)"
      ] | join("")
  ')" || {
    echo "github-review-state: failed to compute bot rounds from review-bot providers" >&2
    exit 5
  }
fi

star_l=""
case "$local_n" in *'*') star_l="*"; local_n="${local_n%'*'}" ;; esac

parts="$local_n local$star_l$bot_parts"
[ "$bare" = 1 ] && printf '%s\n' "$parts" || printf 'Code Review Rounds: %s\n' "$parts"
