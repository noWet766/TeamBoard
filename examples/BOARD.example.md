# TeamBoard

Shared coordination state for independently opened agents in this project.
Read this file directly for full detail. Use `scripts/teamboard.py` for writes.

## Active sessions

<!-- AGENT:A1 START -->
### #A1 · idle · last heartbeat 2026-12-28 12:04:50
<!-- DATA {"session":"19123f15-example-a","status":"idle","hb":1798495490.0,"started":1798494000.0,"idle_since":1798495490.0,"read_at":1798495400.0} -->
- Task: Refactor order settlement
- Claims: `src/order/**`, `tests/test_order.py`
- Progress: price.py complete; coupon.py partially edited; tests pending
- Handoff note: Order.calc signature remains unchanged
- Started: 2026-12-28 11:40:00
- Idle since: 2026-12-28 12:04:50
Additional design notes can remain here for on-demand detail reads.
<!-- AGENT:A1 END -->

<!-- AGENT:A2 START -->
### #A2 · working · last heartbeat 2026-12-28 12:05:03
<!-- DATA {"session":"19123f15-example-b","status":"working","hb":1798495503.0,"started":1798495100.0,"read_at":1798495450.0} -->
- Task: Fix duplicate payment callback
- Claims: `src/pay/callback.py`
- Progress: Identified a missing idempotency key in retry handling
- Handoff note: Coupon settlement also calls this callback
- Started: 2026-12-28 11:58:20
- Tag: payments
<!-- AGENT:A2 END -->

<!-- AGENT:B1 START -->
### #B1 · stale · last heartbeat 2026-12-28 11:36:10
<!-- DATA {"session":"19123f15-example-stale","status":"stale","hb":1798493770.0,"started":1798493000.0,"prev_status":"working","read_at":1798493700.0} -->
- Task: Migrate API request models
- Claims: `src/api/**`
- Progress: Request schema converted; response schema not started
- Handoff note: Partial edits may remain; inspect before takeover
- Started: 2026-12-28 11:23:20
<!-- AGENT:B1 END -->

## Recently completed and handoffs
- [2026-12-28 12:01:00] #A0 · Fixed login token expiry · Files: src/auth/token.py · Verification: Authentication tests passed

## Messages
- [2026-12-28 12:03:00] #A1 → all: Settlement and payment callback share coupon logic; coordinate before editing either side. <!-- MSG:1798495380.000000 -->
- [2026-12-28 12:04:00] #A2 → A1: I will keep changes inside callback.py and leave coupon.py untouched. <!-- MSG:1798495440.000000 -->

## Possibly stale
Stale state is derived from heartbeat age. Claims remain until completion, close, or mediated takeover.

## Archive
Old entries are moved here without summarization.
- [2026-12-28 10:40:00] #A9 closed; claims released
