# Review guide

What matters when reviewing a Radon change. Context: [threat model](docs/SECURITY.md),
[product](docs/PRODUCT.md) and [design](docs/DESIGN.md) principles.

## Report these first

1. **Orders.** A path that skips the size, notional, loss, rate or halt checks. A
   retry after an unknown outcome. A wrong sign on a combo price. An id that could
   name a different order.
2. **Risk and P&L math.** Wrong sign, multiplier, per-share or per-contract basis, or
   coverage. An order surface that does not render `<OrderRiskGate>`.
3. **Guarded actions.** A callback that reads a guard missing from its dependency
   array. A test that stops at the button and never asserts the request's full URL,
   method and body, and that nothing is sent while the guard is closed.
4. **Authentication.** A new exempt route, a wider trusted peer, or a demo principal
   reaching operator data, IB or a metered client.
5. **Data truth.** State written to host disk instead of Turso. Stale or fallback data
   shown as live. Yahoo placed ahead of IB, Robinhood or UW.
6. **Hangs and floods.** An IB await with no timeout, an unbounded Turso read or
   write, blocking work on the FastAPI event loop.
7. **Deployment.** Root reading from the app-writable checkout, a second Gateway
   restart owner, a migration the running release cannot tolerate.
8. **Leaks.** Secrets, account figures or personal data in code, logs, fixtures or copy.

## Each finding needs

The file and line, the input or state that triggers it, and the wrong result. Check
the code path before reporting. If you could not confirm it, say so.

## Do not report

- Style that lint or an existing contract test already covers.
- Refactors, abstractions or error handling for cases that cannot happen.
- Undefined-risk trades being allowed. Gate 4 is disabled on purpose.
- Problems the change did not cause, unless they can move money or leak credentials.

## Approval

Changes to orders, authentication or deployment need the operator's approval, except
nightly security and reliability repairs ([policy](docs/SECURITY.md#approval-policy)).
Say so at the top of the review. An agent's approval never counts as a person's.
