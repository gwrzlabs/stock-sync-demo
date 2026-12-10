---
name: layout-explore
description: Show the owner six different layouts for a screen as working HTML mocks on real data, narrow them to a few prototypes, then hand the pick to the design skill. Use when the owner says a screen feels poor or weak, asks for options or a redesign, or a new screen (orders, supplies, the bot's web pages) has no layout yet. Not for spacing, colors or copy on a settled layout.
---

# Layout explore

A screen that "feels poor" usually has the wrong structure, not the wrong colors. So change the layout first and show the owner real alternatives, built and clickable, on the data the screen will really hold.

## 1. Real data first

- Export one real run as `window.DATA` (`dev/design/rounds/round-5/export.py` is the pattern). Pick a run that has every kind of problem in it: mismatches, unsent rows, retries, a closed warehouse, part 2's orders when the screen shows them.
- Write down what the screen must make easy, in two or three lines: who opens it, how often, what they look for first. Every layout is judged against this.

## 2. Six layouts, six structures

Each mock is built on a different pattern from shipped admin and monitoring tools. Borrow the structure, never another product's look or branding. The six that worked:

| # | Pattern | What it is good at | Its honest cost |
|---|---|---|---|
| 1 | Sidebar | Familiar, grows with new sections | The least distinctive |
| 2 | Run report | Explains a run to a first-time reader | Slow for daily work |
| 3 | Cards and flow | Shows the balance at a glance | Most code, cramped tables |
| 4 | Triage inbox | Fastest way through problems | Looks empty when all is well |
| 5 | One table with saved views | Dense, closest to the file | No summary area |
| 6 | Status board | Reads from across the room | Can't look up a row |

Swap a pattern when the screen calls for another (a calendar for supplies, a kanban for orders). The rule is six different answers to "what fills the main area?". If two mocks give the same answer, replace one.

- Each mock is one self-contained HTML file in `dev/design/rounds/round-<n>/media/mocks/`, reading the same `data.js`. Make it clickable where the pattern depends on clicking. Give each its own quiet palette so the owner can tell them apart, but don't let a palette carry the idea.
- Russian copy follows the project's rules: correct agreement (`core/rules/words.plural`), plain wording, the same names the app uses.
- Shoot them: `.venv/bin/python dev/tools/shoot_mocks.py dev/design/rounds/round-<n>/media/mocks`. It must print no errors and no overflow.

## 3. Round page

Build it with `dev/tools/round-page/` (see the `design` skill). It has:
- the current screen, for comparison
- one tile per layout: screenshot, name, a link to open the mock, and one paragraph covering what it shows, who it suits, and its honest cost
- my pick, with the reason
- a multi-select question, "Which layouts to develop", with a notes field

Before handing it over, a fresh subagent that did not build the mocks checks it. Are the six structurally different? Does each show every problem in the data? Is any claim on the page false about its mock? It returns failure cases and a verdict, never a score.

## 4. Narrow, then pick

- Write down what the owner said about each layout. Those words name the qualities to keep in the next round.
- Turn the two or three picked layouts into working prototypes that share `common.js` and `common.css`, on the same data, shown as live iframes with a full-screen mode. Fold in the owner's feedback round by round, and drop the layouts they drop.
- When one layout is picked, hand it to the `design` skill from stage 5: the design system page, every state, the reviewer gate, and a round page of the real app.

## 5. Keep it honest

- A mock shows only what the service can really know. A row is green only when the API confirmed it.
- Planned features in a mock (part 2 orders, Честный знак) carry made-up data from `data.js`, and the round page says so.
