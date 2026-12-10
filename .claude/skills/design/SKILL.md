---
name: design
description: Design and check the dashboard UI. Stages for a new screen system (brief, tokens, grey wireframes, two directions for the owner to pick), then screenshot checks of every state. Use before building any dashboard screen, for any layout or flow call, and after any UI change.
---

# Design

Structure before decoration, in the order a professional designer works. Every UI claim is checked on a rendered screenshot, not read from the code.

## 1. Stages (once, for the dashboard's system)

Each stage answers one question. Its output is cheap to change, so taste decisions happen while they cost minutes.

| # | Stage | Question |
|---|---|---|
| 0 | Brief | Who uses this screen (a seller's operator, a visitor opening the public demo), how often, what must it make easy? |
| 1 | Pillars and references | Three words that rule out options. Structure from shipped admin and ops tools, never their art or branding |
| 2 | Foundations | Grid, spacing scale, type roles, colour roles (including status colours for ok, warning, error), as CSS tokens in one file |
| 3 | Grey wireframes | Does the hierarchy read with no colour: run summary, bucket balance, API statuses, tables? |
| 4 | Directions | Two distinct styles on the same wireframes, as a style tile and the main screen each. **The owner picks.** |
| 5 | Mockups of every state | In the picked direction, following the tokens |
| 6 | Build | Jinja templates against the mockups; a side-by-side fidelity check |

The owner's picks (stage 4, and any two-variant call from section 3) go on an HTML round page with pick buttons and the answer pen, never as links in chat: write a body on the `dz-` classes, build it with `node dev/tools/round-page/design.mts <body.html> <out-dir>`, keep it under `dev/design/rounds/round-<n>/`, and open `preview.html` at desktop width before handing it over.

When the owner says a screen feels poor, or a new screen has no layout yet, run the `layout-explore` skill instead of stages 3 and 4: six layouts, then the pick comes back here at stage 5.

After the system is set, a new screen starts at stage 5. A need the system cannot express changes the tokens for every screen, never a one-off style.

At each gate, a fresh subagent that did not build the stage judges it and returns failure cases and a verdict (accept, revise, back to an earlier stage), never a score: is only this stage's question answered, would a senior product designer accept it, does every element follow the tokens, do focal point and reading order work, is the next step the natural one.

## 2. Check every change

- Screenshot with `dev/tools/shots.py` (Playwright, headless) at 1440×900, light and dark, in every state the change touches: empty (no run yet), run in progress, API error, red balance, 1,500 rows.
- On each shot: nothing covered by sticky bars, no horizontal overflow, no layout shift between states, the same action lands the same way every time.
- Keep before and after shots of every fix for the reply.

## 3. What is the agent's call, what is the owner's

Spacing, alignment, which of two plain labels reads better: decide, apply, list in the reply with before and after. A call where two reasonable people could pick differently and the screen's purpose changes (layout, a flow's order, what a screen shows): show two labelled variants with a one-line trade-off and a recommended pick.

## 4. Copy

UI text is Russian, plain sentence case, says what a button does ("Один проход: сразу отправляет остатки"). Apply the `unslop` skill and the plain-language voice from the `voices` skill, to the dashboard text and to the round page.
