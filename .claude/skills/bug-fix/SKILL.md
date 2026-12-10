---
name: bug-fix
description: Reproduce, root-cause and fix a defect with runtime evidence, with a failing test before the fix. Use for any reported or found bug (wrong numbers, a bucket mismatch, an unexpected API status, a broken screen) and when a second fix for the same problem has failed.
---

# Bug fix

Every line that ships traces to evidence. A change that "might help" is a guess and does not ship.

## 1. Reproduce

Make it happen yourself where it was seen: a run against the mock (fix the seed, switch failures on or off), the dashboard in a browser, or a unit test that calls the function the way its caller does. If it does not reproduce, tighten the conditions (a specific seed, a 429 at a given request, a stale catalog) or add logging until it does.

## 2. Find the cause

- List candidate causes and rule them out with runtime evidence: `api_log`, the `rows` table, actual values. Do not reason about what the code probably does.
- Ask why until the answer is a cause, not a symptom. A `None` check that stops a crash is a symptom fix unless the `None` is legitimate.
- Search for the same pattern elsewhere and fix every instance in the same change.

## 3. Failing test first

Add a test that fails for the bug, in the layer that owns the behaviour (`dev/tests/test_core.py` for rules, `dev/tests/test_run.py` for a run). Assert a literal expected value or an observable effect, never only that something was called.

## 4. Fix

The smallest change the evidence justifies. If it crosses a module boundary, use the `architect` skill first.

## 5. Verify

The step 1 repro now passes, on the same surface. Paste the failing output, then the passing output, in the reply.

## 6. When fixes keep failing

Two failed fixes for one problem share an assumption. Write it down in one sentence, check it with a script you can rerun, and if it is part of the design, hand it to `architect` step 7.
