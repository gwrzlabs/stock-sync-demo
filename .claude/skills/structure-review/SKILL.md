---
name: structure-review
description: Review a finished change for structure before it lands, looking first for a reframing that deletes branches, flags or layers. Use before closing a part, before a commit that touches core/ or wb/, or when asked to review code quality. Structure only, not correctness.
---

# Structure review

Working code is not the bar. A change that works but leaves the code harder to read gets pushed to a cleaner shape before it lands.

## 1. Read the whole change

The diff, the full contents of every changed file, and the callers of anything that changed.

## 2. Look for the reframing first

- Could an existing module own this, so it becomes an extension instead of a new path beside it?
- Could the data model change so the conditionals vanish?
- Could a special case become the default flow?
- Does this delete complexity, or only move it?

If such a move exists, it is the first finding, with the shape it would take.

## 3. Then check

- **Tangled flow.** New `if`s, booleans or modes bolted onto a flow; edge cases in the middle of a busy function; repeated conditionals that point at a missing enum or lookup table.
- **Wrong layer.** I/O or clock in `core/rules/`; a rule decided in a route or template; raw API payloads or SQL rows leaking past their module.
- **Types that hide the rule.** `Any`, untyped dicts passed between modules, `Optional` fields that are always set, a silent fallback (`or 0`, `except: pass`) over an unclear rule.
- **Indirection.** Wrappers that forward calls; a new helper where one exists.
- **Half-applied state.** Related writes outside one transaction; a run that can stop with buckets that do not balance.
- **Size.** Files over 300 lines, part budgets in `docs/specs/README.md`. Propose the split instead of squeezing lines.

## 4. Report

Few, high-conviction findings, in this order: missed reframing, structural regressions, types and boundaries, size, legibility. Each names file and line, what is wrong, and the shape to move to. Fix the clear ones, rerun `pytest`, list the rest for the owner.
