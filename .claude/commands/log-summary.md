# Log Summary

Provide a high-level summary of recent log activity across all SIP services.

## Arguments

The user's message after `/log-summary` can specify:
- **Environment**: staging or prod (default: staging)
- **Time range**: e.g., "last 1h", "last 4h", "today" (default: last 1h)

## Log Groups

| Service | Log Group |
|---|---|
| query | /ecs/sip-query |
| ingestion | /ecs/sip-ingestion |
| worker | /ecs/sip-worker |
| accounts | /ecs/sip-accounts |

## Instructions

1. Query ALL four log groups in parallel for ERROR, CRITICAL, and WARNING entries in the specified time range. **Always prefix aws commands with `MSYS_NO_PATHCONV=1`** to prevent Windows/MSYS path mangling.

   **CRITICAL: Never use `$()` command substitution — it triggers approval prompts. Always use a two-step approach:**
   - **Step 1:** Run a separate Bash call to compute the timestamp: `date -d '1 hour ago' +%s`
   - **Step 2:** Take the numeric output (e.g., `1774242000`), append `000` for milliseconds, and use the literal number in all aws commands:
   ```bash
   MSYS_NO_PATHCONV=1 aws logs filter-log-events --log-group-name '/ecs/sip-query' --start-time 1774242000000 --filter-pattern "?ERROR ?CRITICAL ?WARNING" --query 'events[].message' --output json
   ```
   **Never use `$()`, backticks, or variable expansion in the aws command.**

2. Produce a summary table:

   ```
   Service      | Errors | Warnings | Critical | Status
   -------------|--------|----------|----------|-------
   query        |   2    |    5     |    0     | ⚠️
   ingestion    |   0    |    1     |    0     | ✅
   worker       |   0    |    0     |    0     | ✅
   accounts     |   0    |    0     |    0     | ✅
   ```

3. Below the table, group errors by type:
   - e.g., "2x KeyError in agent_service.py", "1x TimeoutError in retriever.py"
   - Flag recurring errors (same error appearing multiple times)

4. Note any services with zero activity (could indicate the service is down — check if there are ANY logs, not just errors).

5. If actionable errors exist, suggest using `/logs <service> errors` to investigate further.
