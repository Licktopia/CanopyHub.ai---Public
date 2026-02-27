Stage and commit changes using the project's Conventional Commits format.

**Format:** `type(scope): imperative description`

**Valid types:** feat, fix, refactor, test, chore, docs, perf

**Valid scopes for this project:** ingestion, query, api, mcp, config, db, eval, cost, frontend, tests

**User input examples:**
```
/commit                                             → auto-generate from staged/unstaged changes
/commit add cost tracking                           → use as a hint for the message
/commit feat(cost): track token usage per request   → use exactly as given
```

**Generated commit message examples:**
```
feat(query): add prompt caching with TTL-based cost control
feat(ingestion): extract figures from PDFs using vision API
feat(cost): track token usage and estimated spend per request
fix(ingestion): reduce vision API rate limit errors during figure extraction
fix(query): prevent duplicate chunks appearing in retrieval results
refactor(db): simplify BM25 hybrid rank fusion logic
refactor(query): extract agent tool definitions into separate module
test(query): add token usage assertions to LLM service tests
test(ingestion): add figure extractor coverage for bar charts
chore(config): add CACHE_TTL and COST_LOG_PATH env vars
perf(ingestion): batch figure extraction requests to stay under rate limit
docs(api): document query endpoint request and response schema
```

**Rules:**
- Description is lowercase, imperative mood ("add" not "adds" or "added")
- No period at the end
- 72 character max on the subject line
- Subject line is plain text (Conventional Commits format)
- Body is optional — include when the "why" is not obvious from the subject
- **Body must use markdown formatting** (bullet lists, inline code, bold) when included

**Body format (when needed):**
```
feat(query): add prompt caching with TTL-based cost control

## Why
- Repeated queries on the same document were re-sending the full system
  prompt on every request, inflating token costs
- Caching eliminates ~80% of input tokens on cache hits

## Notes
- Cache TTL controlled by `CACHE_TTL` env var (default 5 min)
- Falls back to uncached if the provider doesn't support caching

Co-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>
```

**Steps:**
1. Run `git status` and `git diff` to understand what changed.
2. If `$ARGUMENTS` is provided, use it as a hint for the commit message.
3. Stage relevant files — prefer specific file names over `git add -A` to avoid accidentally including secrets or unrelated changes.
4. Draft a commit message in the format above, inferring type and scope from the actual changes.
5. Include a markdown body only when the change is non-obvious or spans multiple concerns.
6. Create the commit without asking for confirmation. Always append this trailer on a new line:
   `Co-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>`

$ARGUMENTS
