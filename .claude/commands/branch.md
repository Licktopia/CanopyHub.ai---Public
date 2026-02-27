Create a new git branch following the project's naming convention.

**Convention:** `type/short-description` (lowercase, hyphen-separated)

**Valid types:** feat, fix, refactor, test, chore, docs, perf

**User input examples:**
```
/branch                                      → auto-generate from git status / staged changes
/branch feat/prompt-caching-cost-control     → use exactly as given
/branch add cost tracking to query pipeline  → infer type and slugify into feat/add-cost-tracking-to-query-pipeline
/branch fix rate limit errors in ingestion   → infer type and slugify into fix/rate-limit-errors-in-ingestion
```

**Steps:**
1. If `$ARGUMENTS` is an already-formatted branch name (matches `type/description`), use it directly.
2. If `$ARGUMENTS` is a plain description, infer the type from the description and slugify it into `type/short-description`.
3. If no arguments are given, run `git status` and `git diff --stat` to understand what's currently changed, then auto-generate a branch name. Only ask the user if the changes are too ambiguous to name confidently.
4. Run: `git checkout -b <branch-name>`
5. Confirm success and display the active branch.

$ARGUMENTS
