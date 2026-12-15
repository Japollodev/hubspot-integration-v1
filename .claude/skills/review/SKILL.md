---
name: review
description: Read-only review of the current branch's changes against any build-plan step, sub-step or phase in build_plans/. Finds correctness bugs, edge cases and security vulnerabilities, scores and ranks them, and writes a <target>_review.md next to the plan. Changes nothing else.
argument-hint: <step | sub-step | phase, e.g. 6, 5c, "phase 2"> [extra focus]
disable-model-invocation: true
allowed-tools: Read, Grep, Glob, Write, Bash(git diff:*), Bash(git status:*), Bash(git log:*), Bash(git show:*), Bash(ls:*), Bash(cat:*), Bash(sed:*), Bash(grep:*)
---

# Build-step review

Review the changes on this branch, made by the user or another agent, against the build-plan **target `$ARGUMENTS`**. A target can be a whole step, a sub-step or a phase. Look for correctness bugs, edge cases and security vulnerabilities. Write the findings to one markdown file.

## Rules

- **Read-only.** Do not edit, create, format, stage or commit anything except the review file. Don't "fix while you're there". Suggestions go in the review.
- **No filler.** Report only real issues you can tie to a specific line and a concrete input or state that causes them. If nothing needs changing, say so plainly and keep the file short. Don't add speculative, stylistic or "nice to have" items to fill space.
- **Verify before reporting.** For each candidate finding, read the code it depends on: callers, the code it calls, schemas, tests. Drop it if something else already handles it. Say how you checked.

## 1. Locate the plan and the scope

1. **Parse the target** from `$ARGUMENTS`. Anything after the target is extra focus from the user.

   | Form | Example | Plan section to review |
   |---|---|---|
   | Whole step | `6`, `step 6` | the whole step plan |
   | Sub-step | `5c`, `5.2`, `6a` | that section only (e.g. `### 5c. …`) |
   | Phase or named part | `phase 2`, `"Part A"`, `B16` | the heading or item with that name |

   If no target is given, infer it: look at the current branch name (e.g. `joel-step-six-…`) and which plan sections the diff touches. State what you picked. If you still can't tell, ask.
2. **Find the plan.** Search in this order and use the first match:
   - `build_plans/step_<N>/`: the `.md` file there that isn't a `*_review.md`;
   - `build_plans/**/*.md`: a file whose name or top heading names the step or phase;
   - the top-level build plan (e.g. `*Build_Plan*.md` in the repo root), for the step's row or section.

   If you find more than one plan, or none, say which you used, or ask.
3. **Read the whole plan**, then focus on the target section and what it relies on: its tests, storage or migrations, "Out of scope" and any "**As built:**" notes. When reviewing a whole step, review every sub-step in it.
4. **The review file goes next to the plan.** Name it `<target>_review.md`, with the target made safe for a filename (e.g. `5c_review.md`, `step_6_review.md`, `phase_2_review.md`).
5. Read any earlier `*_review.md` files in the same folder. Use them to:
   - list findings that have since been **fixed** (give credit, briefly);
   - carry forward findings that are **still open**, marked "carried over", with the score adjusted if the risk changed;
   - avoid repeating findings that were resolved.
6. Gather the changes. Compare against `main` and include work that isn't committed:
   - `git log --oneline main..HEAD`
   - `git status --short`
   - `git diff main...HEAD`, `git diff --cached`, `git diff`
   - read untracked new files in full

   Note the date and branch: the other agent may still be working, so the review is a snapshot.

## 2. Check that the code matches the plan

For each rule in the target section, check whether the code does it, does it differently, or is missing it. Give a mismatch a finding only if it matters. Note intentional deviations the plan itself records (e.g. "**As built:** …").

## 3. Correctness pass (code-review style)

Look for bugs this change introduces or makes worse:

- **Logic and edge cases:** empty, None or whitespace values; boundary lengths; Unicode; duplicates; ordering; values that look the same after normalizing but aren't, and the reverse.
- **External calls:** timeouts, retries, 404/409/4xx/5xx handling, a 200 with an unexpected body, partial failure after a write has already happened.
- **Concurrency:** read-then-write races, two requests at once for the same record, being idempotent when the same input is sent twice.
- **State and storage:**
  - whether the database row is written before or after an external side effect that can't be undone;
  - whether a commit can fail after that write;
  - whether the migration matches the model (indexes, constraints, nullability, lengths).
- **Status honesty:** whether the stored status and response describe what actually happened.
- **Tests:** which rules the plan's test list requires that have no test; tests that assert the wrong thing.

Run the unit tests that cover the changed modules if they don't need external services (e.g. `pytest -q -p no:cacheprovider tests/test_<module>.py`). Report the pass or fail count, and say what you didn't run. If running tests needs approval, say so and continue without them.

## 4. Security pass (security-review style)

Focus on vulnerabilities an attacker could actually exploit through this change. Only report findings you're confident in.

- **Authentication and authorization:**
  - Can an unauthenticated or wrong caller reach the new write or read paths?
  - Is there IDOR on IDs?
  - Is the write gate (e.g. the verified-account check) applied on every write path?
- **Data exposure:** responses, logs or error messages that reveal another record's personal data, secrets, tokens or raw upstream error bodies; personal data copied into new storage.
- **Injection:** untrusted input (model output and uploaded content count) reaching:
  - HTML or rich text (XSS; check whether the frontend escapes it);
  - URLs or `href` (`javascript:`);
  - SQL;
  - shell;
  - spreadsheet or CSV export;
  - LLM prompts (prompt injection that leads to an automatic write).
- **Input validation:** length caps that match the DB columns, character sets, format checks before external writes. Untrusted data should be rejected or sent to review, not quietly "fixed".
- **SSRF, path traversal, unsafe deserialization:** only where the change touches URLs, file paths or parsing.
- **Secrets:** none hard-coded, none logged, none returned.

Skip generic advice with no concrete path in this code: DoS or rate-limit wishes, "add more logging", outdated-dependency boilerplate. Mention them only if the change makes them materially worse.

## 5. Score and rank

Score each finding **1–10 for need × impact**:

| Score | Meaning |
|---|---|
| 9–10 | Fix before merging: exploitable vulnerability, data loss or exposure, or wrong writes to an external system |
| 6–8 | Should fix in this step: a real bug users will hit, or a gap in the plan's safety rules |
| 3–5 | Real but rare or limited; fix soon or document |
| 1–2 | Minor; optional |

Rank from highest to lowest score. Tag each finding: `security`, `correctness`, `edge case`, `plan gap`, `test gap`, or `carried over`.

## 6. Write the review file

Write the review file chosen in step 1 (next to the plan, named `<target>_review.md`). If it already exists, overwrite it: this run's review replaces the last one. Use this structure:

```markdown
# <Target> Review: <section title from the plan>

**Branch:** `<branch>`
**Checked against:** <target> of [<plan file>](<plan file>)
**Date:** <YYYY-MM-DD>

## Scope
Files reviewed (committed, staged, unstaged, untracked). Tests run and their result; tests not run.

## Verdict
2–4 sentences: does it meet the plan? How many findings need action before merging?
**Fixed since the last review:** short list (omit if no earlier review).

## Findings, ranked
### #1: <one-line claim> (score X/10, <tag>)
**Where:** file and function or line.
**Why it's a problem:** the mechanism, plus a concrete input or state that triggers it and what goes wrong.
**Why change it:** why this is worth doing, and its impact if left alone.
**Fix:** the recommended change (and an interim option if the full fix belongs to a later step).
**Convention:** the general rule this teaches (include when useful).

(repeat for each finding)

## Considered and not flagged
One line each: things that looked risky but are handled, and why.

## Verification for whoever fixes these
A test or check per finding, then `make check`.

## Inventory: what <target> adds
New files, new functions and classes, new variables and constants.
```

Write for the user: explain *why* each issue exists and the convention behind the fix, in plain language. Keep it scannable.

## 7. Reply

After writing the file, reply briefly:
- the file path, as a link;
- the verdict in one or two sentences;
- a compact table of findings (#, score, one-line issue);
- what you did not run or check.

End with the inventory: new files, new functions and new variables. This review usually adds only the review file.
