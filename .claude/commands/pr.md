Push the current branch to origin and open a pull request.

**User input examples:**
```
/pr                                       → auto-generate title and body from branch name and commits
/pr add note about caching tradeoffs      → use as a hint when drafting the PR body
```

**PR title format:** `type(scope): imperative description` (inferred from branch name and commits)

**PR body template (markdown — rendered by GitHub):**
```markdown
## Summary
- What changed and why (1-3 bullets)

## Changes
- Key files/modules modified (use `inline code` for file paths and symbols)

## Testing
- How the change was verified (commands run, tests passing, manual checks)

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

**Markdown rules for PR bodies:**
- Use `##` headers for each section (renders as H2 on GitHub)
- Use `-` bullet lists; nest with two spaces for sub-bullets
- Use backticks for file names, function names, env vars, and commands
- Use `**bold**` to highlight important caveats or breaking changes
- Never use plain paragraph prose — always use bullet points for scannability

**Steps:**
1. Run `git status` — if there are uncommitted changes, print a warning but continue.
2. Determine the current branch name.
3. Push the branch: `git push -u origin <branch-name>`
4. Look at all commits since the branch diverged from main (`git log main..HEAD`) to understand the full scope of changes.
5. Infer the PR title from the branch name and commits using Conventional Commits format.
6. Draft the PR body in markdown using the template above — summarize all changes, not just the last commit.
7. Run `gh pr create --title "..." --body "..."` using a HEREDOC for the body. Do not ask for confirmation.
8. Return the PR URL.

$ARGUMENTS
