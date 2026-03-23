# Logging & Monitoring Plan

## Overview

Two complementary systems:

1. **Automated Log Monitor** — GitHub Actions watches staging/prod CloudWatch logs every 15 min, detects errors, uses Claude Code to diagnose and open fix PRs, notifies Slack
2. **Interactive Log Viewer** — Claude Code slash commands for querying logs on-demand from the terminal

---

## Part 1: Automated Log Monitor (GitHub Actions)

### Architecture

```
CloudWatch Logs (staging/prod)
  → GitHub Actions (cron every 15 min)
    → Query for ERROR/CRITICAL entries
    → Dedup against known errors
    → New error? → Claude Code Action diagnoses
      → Opens PR with fix (if confident)
      → Posts to Slack (always)
    → No new errors? → Job exits quietly
```

### Billing

| Component | Billing | Estimated Cost |
|---|---|---|
| GitHub Actions | Free tier: 2,000 min/month. ~96 runs/day x ~30s = ~48 min/day. Well within free tier. | $0 |
| Claude API (GitHub Action) | **Separate `ANTHROPIC_API_KEY`** — pay-per-token API billing. NOT the Pro 5x subscription. | ~$0.05–0.30 per diagnosis |
| CloudWatch API | $0.01/GB scanned | Negligible for 15-min windows |
| Slack webhook | Free | $0 |

> **Important:** The Pro 5x plan covers interactive Claude Code in your terminal.
> The GitHub Actions workflow requires an Anthropic API key billed separately (pay-per-token).
> Interactive slash commands (Part 2) DO use your Pro 5x plan.

### GitHub Secrets Required

| Secret | Purpose |
|---|---|
| `AWS_ACCESS_KEY_ID` | IAM user with `logs:FilterLogEvents` + `logs:DescribeLogGroups` only |
| `AWS_SECRET_ACCESS_KEY` | Paired with above |
| `ANTHROPIC_API_KEY` | For Claude Code Action (API billing) |
| `SLACK_WEBHOOK_URL` | Incoming webhook for error notifications |

### IAM Policy (least privilege)

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "logs:FilterLogEvents",
        "logs:DescribeLogGroups",
        "logs:DescribeLogStreams"
      ],
      "Resource": [
        "arn:aws:logs:us-east-1:ACCOUNT_ID:log-group:/ecs/sip-staging:*",
        "arn:aws:logs:us-east-1:ACCOUNT_ID:log-group:/ecs/sip-prod:*"
      ]
    }
  ]
}
```

### Workflow File

**`.github/workflows/log-monitor.yml`**

```yaml
name: Log Monitor

on:
  schedule:
    - cron: '*/15 * * * *'
  workflow_dispatch:
    inputs:
      environment:
        description: 'Environment to check'
        required: false
        default: 'staging'
        type: choice
        options:
          - staging
          - prod
          - all
      lookback_minutes:
        description: 'How far back to look (minutes)'
        required: false
        default: '15'

jobs:
  check-logs:
    runs-on: ubuntu-latest
    permissions:
      contents: write
      pull-requests: write
    strategy:
      matrix:
        include:
          - env: staging
            log_group: /ecs/sip-staging
    # When prod exists, add:
    #     - env: prod
    #       log_group: /ecs/sip-prod
    steps:
      - uses: actions/checkout@v4

      # ── 1. Query CloudWatch ──
      - name: Query CloudWatch for recent errors
        id: logs
        env:
          AWS_ACCESS_KEY_ID: ${{ secrets.AWS_ACCESS_KEY_ID }}
          AWS_SECRET_ACCESS_KEY: ${{ secrets.AWS_SECRET_ACCESS_KEY }}
          AWS_REGION: us-east-1
        run: |
          LOOKBACK=${{ inputs.lookback_minutes || '15' }}
          START_TIME=$(date -d "${LOOKBACK} minutes ago" +%s000)

          ERRORS=$(aws logs filter-log-events \
            --log-group-name "${{ matrix.log_group }}" \
            --start-time "$START_TIME" \
            --filter-pattern "?ERROR ?CRITICAL ?\"Traceback\"" \
            --max-items 20 \
            --query 'events[].message' \
            --output text 2>/dev/null || echo "")

          if [ -z "$ERRORS" ]; then
            echo "has_errors=false" >> "$GITHUB_OUTPUT"
            echo "No errors found in ${{ matrix.env }}"
          else
            echo "$ERRORS" > /tmp/errors.txt
            echo "has_errors=true" >> "$GITHUB_OUTPUT"
            echo "::warning::Errors found in ${{ matrix.env }}"
          fi

      # ── 2. Dedup against known errors ──
      - name: Dedup errors
        if: steps.logs.outputs.has_errors == 'true'
        id: dedup
        run: |
          # Generate a signature for each error (first line of traceback + error type)
          # Compare against .github/known-errors.json
          KNOWN_FILE=".github/known-errors.json"
          if [ ! -f "$KNOWN_FILE" ]; then
            echo '{}' > "$KNOWN_FILE"
          fi

          python3 << 'PYEOF'
          import hashlib, json, sys
          from datetime import datetime, timezone

          known_file = ".github/known-errors.json"
          with open(known_file) as f:
              known = json.load(f)

          with open("/tmp/errors.txt") as f:
              raw_errors = f.read()

          # Split on common log boundaries and generate signatures
          errors = raw_errors.strip().split("\n")
          new_errors = []
          seen_sigs = set()

          for error in errors:
              if not error.strip():
                  continue
              # Signature = hash of error type + key message (strip timestamps/IDs)
              # Remove UUIDs, timestamps, and request IDs for stable signatures
              import re
              cleaned = re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '<UUID>', error)
              cleaned = re.sub(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}', '<TS>', cleaned)
              cleaned = re.sub(r'request_id=\S+', 'request_id=<ID>', cleaned)
              sig = hashlib.sha256(cleaned.encode()).hexdigest()[:16]

              if sig in known and sig not in seen_sigs:
                  # Already seen — skip unless it's been >24h (might be a regression)
                  last_seen = known[sig].get("last_seen", "")
                  if last_seen:
                      last_dt = datetime.fromisoformat(last_seen)
                      hours_ago = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600
                      if hours_ago < 24:
                          seen_sigs.add(sig)
                          continue
                  # Regression — re-report
                  known[sig]["regression_count"] = known[sig].get("regression_count", 0) + 1

              new_errors.append(error)
              seen_sigs.add(sig)
              known[sig] = {
                  "first_seen": known.get(sig, {}).get("first_seen", datetime.now(timezone.utc).isoformat()),
                  "last_seen": datetime.now(timezone.utc).isoformat(),
                  "snippet": error[:200],
                  "pr_opened": known.get(sig, {}).get("pr_opened", False),
                  "regression_count": known.get(sig, {}).get("regression_count", 0)
              }

          with open(known_file, "w") as f:
              json.dump(known, f, indent=2)

          if new_errors:
              with open("/tmp/new_errors.txt", "w") as f:
                  f.write("\n".join(new_errors))
              print(f"Found {len(new_errors)} new error(s)")
          else:
              print("All errors already known — skipping")

          with open(sys.environ["GITHUB_OUTPUT"], "a") as f:
              f.write(f"has_new_errors={'true' if new_errors else 'false'}\n")
              f.write(f"new_error_count={len(new_errors)}\n")
          PYEOF

      # ── 3. Commit updated known-errors.json ──
      - name: Update known errors cache
        if: steps.logs.outputs.has_errors == 'true'
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add .github/known-errors.json
          git diff --staged --quiet || git commit -m "chore: update known-errors cache" && git push

      # ── 4. Claude Code diagnoses and fixes ──
      - name: Claude Code diagnose and fix
        if: steps.dedup.outputs.has_new_errors == 'true'
        uses: anthropics/claude-code-action@v1
        with:
          anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
          prompt: |
            These NEW errors appeared in ${{ matrix.env }} in the last 15 minutes:

            $(cat /tmp/new_errors.txt)

            Instructions:
            1. Read the relevant source files to diagnose the root cause
            2. If you can identify a clear, confident fix:
               - Create a branch named fix/auto-<short-description>
               - Commit the fix
               - Open a PR with diagnosis in the description
            3. If the error is transient/external (network timeout, rate limit,
               upstream outage) or you are not confident in a fix:
               - Do NOT open a PR
               - Just output your diagnosis
            4. Do not fix things you are not confident about
            5. Do not make unrelated changes

      # ── 5. Slack notification ──
      - name: Notify Slack
        if: steps.dedup.outputs.has_new_errors == 'true'
        env:
          SLACK_WEBHOOK_URL: ${{ secrets.SLACK_WEBHOOK_URL }}
        run: |
          ERROR_COUNT=${{ steps.dedup.outputs.new_error_count }}
          ERRORS=$(head -c 2000 /tmp/new_errors.txt)

          curl -s -X POST "$SLACK_WEBHOOK_URL" \
            -H 'Content-type: application/json' \
            -d "$(jq -n \
              --arg env "${{ matrix.env }}" \
              --arg count "$ERROR_COUNT" \
              --arg errors "$ERRORS" \
              --arg run_url "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}" \
              '{
                blocks: [
                  {
                    type: "header",
                    text: { type: "plain_text", text: ("🚨 " + $count + " new error(s) in " + $env) }
                  },
                  {
                    type: "section",
                    text: { type: "mrkdwn", text: ("```" + $errors + "```") }
                  },
                  {
                    type: "actions",
                    elements: [
                      {
                        type: "button",
                        text: { type: "plain_text", text: "View Run" },
                        url: $run_url
                      }
                    ]
                  }
                ]
              }')"
```

### Dedup Strategy

Errors are deduplicated via `.github/known-errors.json` (committed to the repo):

```json
{
  "a1b2c3d4e5f6g7h8": {
    "first_seen": "2026-03-22T10:00:00+00:00",
    "last_seen": "2026-03-22T10:15:00+00:00",
    "snippet": "KeyError: 'bundle_id' in agent_service.py line 142...",
    "pr_opened": true,
    "regression_count": 0
  }
}
```

**Rules:**
- Error signatures are hashed after stripping timestamps, UUIDs, and request IDs (stable across occurrences)
- If an error was seen <24h ago → skip (already reported)
- If an error reappears after >24h → re-report as regression
- `known-errors.json` is auto-committed by the workflow to persist state across runs
- Stale entries can be manually pruned periodically

### Adding Prod (when ready)

Uncomment the prod entry in the matrix:

```yaml
strategy:
  matrix:
    include:
      - env: staging
        log_group: /ecs/sip-staging
      - env: prod
        log_group: /ecs/sip-prod
```

GitHub Actions runs them in parallel.

---

## Part 2: Interactive Log Viewer (Claude Code Slash Commands)

Slash commands that query CloudWatch from your terminal. These use your **Pro 5x plan** (no API key cost).

### Prerequisites

- AWS CLI configured locally (`aws configure` or SSO)
- Log group names set in `.claude/settings.json` env vars

### Env Vars (`.claude/settings.json`)

```json
{
  "env": {
    "SIP_LOG_GROUP_STAGING": "/ecs/sip-staging",
    "SIP_LOG_GROUP_PROD": "/ecs/sip-prod",
    "AWS_REGION": "us-east-1"
  }
}
```

### Slash Command: `/logs`

**File: `.claude/commands/logs.md`**

```markdown
# Log Viewer

Query CloudWatch logs for the SIP Document Analyzer.

## Arguments

The user's message after `/logs` contains their query. Parse it for:

- **Environment**: "staging" or "prod" (default: staging)
- **Time range**: "last 30m", "last 2h", "today", "since 9am" (default: last 15m)
- **Severity filter**: "errors", "warnings", "critical" (default: all ERROR + CRITICAL)
- **Text filter**: any quoted string or keyword to search for (e.g., "bundle_id", "timeout")
- **Service filter**: "query", "ingestion", "worker", "accounts" (default: all)
- **Limit**: number of results (default: 25)

## Instructions

1. Parse the user's natural language query into CloudWatch filter parameters
2. Build and run the `aws logs filter-log-events` command with:
   - `--log-group-name` from the environment
   - `--start-time` calculated from the time range
   - `--filter-pattern` combining severity + text filters
   - `--max-items` from the limit
   - If a service is specified, use `--log-stream-name-prefix` to filter
3. Display the results in a readable format:
   - Group by service/container if mixed
   - Highlight ERROR/CRITICAL lines
   - Show timestamps in local time
4. If errors are found, offer to:
   - Diagnose the root cause (read relevant source files)
   - Show surrounding log context
   - Search for related errors in the same time window

## Example queries

- `/logs` → last 15 min errors from staging
- `/logs errors last 2h` → errors from the last 2 hours
- `/logs staging "bundle_id" last 1h` → any log mentioning bundle_id
- `/logs prod warnings since 9am` → warnings in prod since 9am
- `/logs worker critical today` → critical errors from the worker service today
- `/logs ingestion "TimeoutError" last 30m` → timeout errors in ingestion
```

### Slash Command: `/log-summary`

**File: `.claude/commands/log-summary.md`**

```markdown
# Log Summary

Provide a high-level summary of recent log activity.

## Arguments

The user's message after `/log-summary` can specify:
- **Environment**: staging or prod (default: staging)
- **Time range**: (default: last 1h)

## Instructions

1. Run `aws logs filter-log-events` with filter pattern `?ERROR ?CRITICAL ?WARNING`
   for the specified time range
2. Summarize:
   - Total error/warning/critical counts
   - Group errors by type (e.g., KeyError, TimeoutError, HTTPException)
   - Identify if any error is recurring (same error multiple times)
   - Note any services with zero errors (healthy)
3. If there are actionable errors, offer to investigate further with `/logs`
```

### Slash Command: `/log-trace`

**File: `.claude/commands/log-trace.md`**

```markdown
# Log Trace

Trace a specific request or error through the system.

## Arguments

The user provides a request ID, trace ID, error message, or user ID.

## Instructions

1. Search CloudWatch logs across ALL log streams for the identifier
2. Use a broad time window (last 24h) unless specified
3. Reconstruct the request flow:
   - Show the timeline of events for that request
   - Identify where the error occurred in the chain
   - Show the full stack trace if available
4. Read the relevant source code to explain what happened
5. Suggest a fix if the issue is clear
```

---

## Setup Checklist

### Phase 1: Interactive Log Viewer (do first — immediate value)
- [ ] Verify AWS CLI is configured and can query CloudWatch logs
- [ ] Create `.claude/commands/logs.md`
- [ ] Create `.claude/commands/log-summary.md`
- [ ] Create `.claude/commands/log-trace.md`
- [ ] Add env vars to `.claude/settings.json`
- [ ] Test with `/logs` command

### Phase 2: Automated Monitor (after staging is deployed)
- [ ] Create IAM user with least-privilege CloudWatch read policy
- [ ] Add `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` to GitHub Secrets
- [ ] Add `ANTHROPIC_API_KEY` to GitHub Secrets (API billing, separate from Pro)
- [ ] Create Slack incoming webhook and add `SLACK_WEBHOOK_URL` to GitHub Secrets
- [ ] Create `.github/known-errors.json` (empty `{}`)
- [ ] Create `.github/workflows/log-monitor.yml`
- [ ] Test with `workflow_dispatch` (manual trigger)
- [ ] Verify Slack notifications arrive
- [ ] Verify dedup works (trigger same error twice, second should be skipped)
- [ ] Enable cron schedule

### Phase 3: Production (when prod environment exists)
- [ ] Add prod log group to IAM policy
- [ ] Uncomment prod matrix entry in workflow
- [ ] Consider separate Slack channels for staging vs prod
- [ ] Consider tighter cron for prod (every 5 min)
