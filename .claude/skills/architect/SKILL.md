---
name: architect
description: Design the data shape and module boundaries before writing code. Use before the SQLite schema, the run model, a new module under core/ or wb/, any change to a function another module calls, or when the code keeps fighting its shape.
---

# Architect

Shape first, code second. Agents copy the nearest pattern and take the shortest path that runs, so the shape has to be right before the first caller copies it.

## 1. Ground

- Read every module the change touches, end to end, and the part spec in `docs/specs/`. The spec's rules are constraints.
- List the constraints: the bucket balance (every input lands in exactly one bucket), the one writer of each stored value, existing callers, the line budgets in `docs/specs/README.md`.

## 2. Usage first

Write the caller's view before any type: two or three real call sites (a route in `apps/dashboard/`, the scheduler, a test, later the bot or an assistant tool). What they import, what they pass, what comes back. Types follow from this.

## 3. Two shapes

Sketch two structurally different shapes, not two flavours of one: types and signatures with `raise NotImplementedError` bodies, plus the SQL schema if a table changes. Typical splits: one table with a status column vs a table per outcome; one `run()` that returns a result vs a pipeline of steps; a state enum vs flags.

Build each shape from these:
- **Model the domain.** Enums, dataclasses and lookup tables over scattered `if`s. Make illegal states unrepresentable: a row has exactly one bucket, never several booleans.
- **Boundaries.** Parse external input once at the edge (file reader, `wb/` responses, Sheets) into typed records. `core/rules/` gets typed data, has no I/O, and makes the decisions.
- **One writer.** Each stored value (stock sent, run totals, catalog) has one function that writes it.
- **Migrate, then delete.** A new function that replaces an old one takes all its callers in the same change. No compatibility layer.

## 4. Screen

Reject a shape that shows any of these:
- **Shallow module.** A large interface over little logic; callers coordinate several calls for one operation.
- **Leaked decision.** The same wire format or rule in more than one module. Raw API payloads and SQL rows stay behind the module that owns them.
- **Split by execution order.** Separate load, validate, transform and save modules that each re-check the same rule. Group code by the knowledge it owns.
- **Pass-through.** A function that forwards its arguments and adds nothing.

Prefer the shape that hides more behind a smaller public surface.

## 5. Record

Name the pick and the rejected shape with one line on why it lost, in `docs/decisions.md`. A schema or run-model pick goes to the owner for an OK before code.

## 6. Build against the sketch

The sketch is the contract. A parameter or branch it did not anticipate means the sketch was wrong, a requirement was missed, or the code is overreaching. Say which in the commit.

## 7. Redesign

When the same workaround shows up in unrelated places, or special cases pile up: ask what you would build if the new requirement had been there from day one, design that, subtract dead paths first, and carry the change through types, schema, specs and docs.
