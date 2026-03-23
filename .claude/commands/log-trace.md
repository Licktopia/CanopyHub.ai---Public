# Log Trace

Trace a specific request, error, or identifier through the system.

## Arguments

The user provides one of:
- A **request ID** or **trace ID**
- An **error message** or exception type
- A **user ID** or **bundle ID**
- Any identifying string to search for

Optionally: time range (default: last 24h), environment (default: staging).

## Log Groups

| Service | Log Group |
|---|---|
| query | /ecs/sip-query |
| ingestion | /ecs/sip-ingestion |
| worker | /ecs/sip-worker |
| accounts | /ecs/sip-accounts |

## Instructions

1. Search ALL four log groups in parallel for the identifier. Use a broad time window (last 24h unless specified). **Always prefix aws commands with `MSYS_NO_PATHCONV=1`** to prevent Windows/MSYS path mangling.

   **CRITICAL: Never use `$()` command substitution — it triggers approval prompts. Always use a two-step approach:**
   - **Step 1:** Run a separate Bash call to compute the timestamp: `date -d '24 hours ago' +%s`
   - **Step 2:** Take the numeric output (e.g., `1774159200`), append `000` for milliseconds, and use the literal number in all aws commands:
   ```bash
   MSYS_NO_PATHCONV=1 aws logs filter-log-events --log-group-name '/ecs/sip-query' --start-time 1774159200000 --filter-pattern '"<identifier>"' --query 'events[].{timestamp:timestamp,message:message}' --output json
   ```
   **Never use `$()`, backticks, or variable expansion in the aws command.**

2. Collect results from all services and sort by timestamp.

3. Reconstruct the request flow as a timeline:
   ```
   10:00:01 [query]      POST /api/agent - request received
   10:00:01 [query]      Agent loop started, tier=focused
   10:00:02 [query]      Tool call: query_documents
   10:00:03 [query]      Retriever returned 15 chunks
   10:00:05 [query]      ERROR: KeyError 'bundle_id' in agent_service.py:142
   ```

4. If an error is found in the trace:
   - Show the full stack trace
   - Read the relevant source code file(s) at the line numbers mentioned
   - Explain what went wrong and why
   - Suggest a fix if the issue is clear

5. If the identifier appears across multiple services (e.g., ingestion → worker), show the cross-service flow.

6. If no results are found, suggest:
   - Broadening the time range
   - Checking if the identifier format is correct
   - Trying a partial match
