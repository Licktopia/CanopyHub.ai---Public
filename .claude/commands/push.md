Push the current branch to origin without opening a pull request.

**User input examples:**
```
/push          → push the current branch to origin
```

**Steps:**
1. Run `git status` — if there are uncommitted changes, print a warning and stop. Do not push a dirty working tree.
2. Determine the current branch name.
3. Run `git push -u origin <branch-name>`.
4. Report the branch name and how many commits were pushed (from `git log origin/<branch-name>..HEAD` before pushing, or the push output).

$ARGUMENTS
