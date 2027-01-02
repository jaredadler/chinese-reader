#!/usr/bin/env bash
# Shows what each feature's Gemini requests used, from the app's logs.
# Usage: ./gemini-usage.sh [days]    (Google keeps these logs for 30 days by default)
source "$(dirname "$0")/scripts/common.sh"

# US dollars per million tokens. These are for gemini-3.8-flash since January 1, 2027:
# https://cloud.google.com/model-garden/pricing
export INPUT_PRICE=${INPUT_PRICE:-1.50} OUTPUT_PRICE=${OUTPUT_PRICE:-7.50}

DAYS=${1:-30}
[[ "$DAYS" =~ ^[1-9][0-9]*$ ]] || fail "Give a number of days, such as 7"

# shellcheck disable=SC2016  # the $ signs below are Python, for dollars
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"$SERVICE\" AND jsonPayload.message=\"Gemini usage\"" \
  --freshness="${DAYS}d" --format=json | python3 -c '
import collections, json, os, sys

prices = float(os.environ["INPUT_PRICE"]), float(os.environ["OUTPUT_PRICE"])
rows = collections.defaultdict(lambda: [0, 0, 0])
for entry in json.load(sys.stdin):
    use = entry["jsonPayload"]
    for i, count in enumerate((1, use["input_tokens"], use["output_tokens"])):
        rows[use["feature"]][i] += int(count)
if not rows:
    sys.exit("No Gemini requests logged in this time.")
cost = {name: (row[1] * prices[0] + row[2] * prices[1]) / 1e6 for name, row in rows.items()}
total = sum(cost.values())
line = "{:<16} {:>8} {:>12} {:>13} {:>10} {:>6}".format
print(line("Feature", "Requests", "Input tokens", "Output tokens", "Est. cost", "Share"))
for name in sorted(rows, key=cost.get, reverse=True):
    calls, used, made = rows[name]
    print(line(name, calls, f"{used:,}", f"{made:,}", f"${cost[name]:.4f}", f"{cost[name] / (total or 1):.0%}"))
print(f"Estimated total: ${total:.4f}, at ${prices[0]:.2f} in and ${prices[1]:.2f} out per million tokens")
'
