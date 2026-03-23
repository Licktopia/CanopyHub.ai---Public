# Log Viewer

Query CloudWatch logs for the SIP Document Analyzer ECS services.

## Arguments

The user's message after `/logs` contains their query in natural language. Parse it for:

- **Environment**: "staging" or "prod" (default: staging). Currently only staging exists.
- **Time range**: "last 30m", "last 2h", "today", "since 9am" (default: last 15m)
- **Severity filter**: "errors", "warnings", "critical", "all" (default: ERROR + CRITICAL)
- **Text filter**: any quoted string or keyword to search for (e.g., "bundle_id", "timeout", "KeyError")
- **Service filter**: "query", "ingestion", "worker", "accounts" (default: all services)
- **Limit**: number of results (default: 25)

## Log Groups

| Service | Log Group |
|---|---|
| query | /ecs/sip-query |
| ingestion | /ecs/sip-ingestion |
| worker | /ecs/sip-worker |
| accounts | /ecs/sip-accounts |

## Instructions

1. Parse the user's natural language query into CloudWatch filter parameters.

2. Build and run `aws logs filter-log-events` commands. **Important Windows/MSYS note:** Always prefix commands with `MSYS_NO_PATHCONV=1` to prevent path mangling of log group names.

3. Calculate `--start-time` as a Unix epoch in milliseconds. **CRITICAL: Never use `$()` command substitution in any Bash call — it triggers approval prompts. Always use a two-step approach:**
   - **Step 1:** Run a separate Bash call to compute the timestamp: `date -d '15 minutes ago' +%s`
   - **Step 2:** Take the numeric output (e.g., `1774245000`), append `000` for milliseconds, and use the literal number in the aws commands:
   ```bash
   MSYS_NO_PATHCONV=1 aws logs filter-log-events --log-group-name '/ecs/sip-query' --start-time 1774245000000 --filter-pattern "ERROR" --max-items 25 --query 'events[].message' --output json
   ```
   **Never use `$()`, backticks, or variable expansion in the aws command.**

4. If no service is specified, query all four log groups. You can run them in parallel.

5. If the user specifies a text filter, combine it with severity:
   - Errors containing "timeout": `--filter-pattern "{ $.level = \"ERROR\" && $.message = \"*timeout*\" }"` or simpler: `"?ERROR ?timeout"`
   - For CloudWatch filter pattern syntax, `?term` means OR, and space-separated terms mean AND when inside `{ }`.
   - For simple cases, just use: `--filter-pattern "ERROR"` or `--filter-pattern "timeout"`

6. Display results in a readable format:
   - Group by service if querying multiple services
   - Show timestamps converted to local time
   - Highlight the key error message / stack trace
   - If results are JSON (structured logging), parse and format them nicely

7. After showing results, offer to:
   - **Diagnose**: Read the relevant source files to explain the root cause
   - **Show context**: Get surrounding logs for a specific error
   - **Trace**: Follow a request ID across services
   - **Fix**: If the error has a clear code fix, offer to implement it

## Example queries

- `/logs` → last 15 min errors from all staging services
- `/logs errors last 2h` → errors from the last 2 hours
- `/logs "bundle_id" last 1h` → any log mentioning bundle_id
- `/logs worker critical today` → critical errors from the worker
- `/logs ingestion "TimeoutError" last 30m` → timeout errors in ingestion
- `/logs query all last 1h` → all log levels from query service
- `/logs errors last 2h limit 50` → more results
