# Design principles

How to make a design decision in the Radon terminal. This file holds judgment only.
Tokens, sizes and component rules stay with their owners:

| Need | Owner |
|---|---|
| Colors, type, spacing, panels, voice | [Brand identity](brand-identity.md) |
| Theme and component rules in the app | [web/CLAUDE.md](../web/CLAUDE.md) |
| Charts | [Chart system](chart-system.md) |
| Auditing a screen that looks generated | [no-slop-app skill](../.claude/skills/no-slop-app/SKILL.md) |
| Pages built outside this repo | [Public design.md](../web/public/design.md) |

## Principles

1. **Answer the trader's first question in the largest type.** Everything else on the
   screen supports that answer or leaves.
2. **Dense, not crowded.** This is an instrument, so do not add whitespace for its own
   sake. Remove repeated facts instead.
3. **Color carries meaning.** It shows signal clarity, direction or a fault. It never
   decorates.
4. **One owner per fact.** Show a status, source or timestamp once per panel.
5. **Show the age of data truthfully.** Derive freshness from the data or the
   schedule. Never present a stale reading as live.
6. **Design the bad states first.** Loading, empty, stale, market closed and failed
   states each say what is missing and what to do next.
7. **Risk is visible before the button is live.** Quantity, limit, maximum loss and
   coverage are readable at the point of action.
8. **Numbers line up.** Use monospaced figures, aligned decimals and trader notation.
9. **Calm under stress.** State the event and its source. No hype, no alarm that the
   data does not support.
10. **Both themes and the phone count.** Check dark, light and 393px before shipping.

## When principles conflict

Correct and readable beats dense. Dense beats decorative. An existing component beats
a new one.
