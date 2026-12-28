---
name: teamboard
description: Coordinate independent agent sessions working in the same project through one shared Markdown board. This skill should be used when a user opens agents on demand in the same repository, asks agents to discover each other's current work, avoid duplicate tasks, claim file boundaries, exchange findings, hand off completed work, or resolve cross-session edit conflicts. Supports manual `/teamboard` startup and optional automatic lifecycle hooks.
agent_created: true
---

# TeamBoard

Coordinate independently opened agent sessions through `.teamboard/BOARD.md`. Keep the board as the source of truth; use the bundled script for every write.

## Start or resume

Resolve `<skill-dir>` as the directory containing this `SKILL.md`.

When `/teamboard` is available, invoke it. Otherwise run:

```bash
python "<skill-dir>/scripts/teamboard.py" join --task "<one bounded task sentence>"
```

Resume an existing board or create it if missing. Add initial boundaries when known:

```bash
python "<skill-dir>/scripts/teamboard.py" join --task "Refactor order settlement" --claim "src/order/**" --claim "tests/test_order.py"
```

Read the returned projection before planning work. Treat it as the current registry of other active sessions, exact file claims, stale sessions, handoffs, and recent messages.

When automatic hooks are installed, session creation performs this startup by default. Still declare or refine the task as soon as it is known:

```bash
python "<skill-dir>/scripts/teamboard.py" task "<current task>"
```

## Coordinate during work

One logical board update requires one script invocation; lock, reread, merge, and atomic replacement happen inside that invocation. Do not run `check` for every file under a claim already accepted for the current session.

1. Inspect other sessions' original task and progress text. If the work appears semantically overlapping, pause the overlapping portion, inform the user, and coordinate through a note. Do not rely on keyword scores.
2. Before editing a concrete file that may belong to another workstream, run:

   ```bash
   python "<skill-dir>/scripts/teamboard.py" check "src/order/coupon.py"
   ```

   A zero exit means no other active claim covers it. A nonzero exit identifies the owner.
3. Claim files, directories, or globs before starting a nontrivial write scope:

   ```bash
   python "<skill-dir>/scripts/teamboard.py" claim "src/order/**" "tests/test_order.py"
   ```

   Narrow the scope or coordinate when the command rejects an overlap.
4. Replace the current-progress line after meaningful milestones; do not append a work diary:

   ```bash
   python "<skill-dir>/scripts/teamboard.py" progress "price.py complete; coupon.py partially edited; tests pending"
   ```

5. Publish interface changes, reusable findings, blockers, and coordination requests:

   ```bash
   python "<skill-dir>/scripts/teamboard.py" note "Order.calc signature remains unchanged"
   python "<skill-dir>/scripts/teamboard.py" note "Please release src/shared/** before 15:00" --to A2
   python "<skill-dir>/scripts/teamboard.py" read
   ```

6. Read a peer's full anchored section only when its work intersects the current task:

   ```bash
   python "<skill-dir>/scripts/teamboard.py" detail A1
   ```

7. Refresh the projection when starting a new phase, after a long independent investigation, or when coordination state may have changed:

   ```bash
   python "<skill-dir>/scripts/teamboard.py" status
   ```

## Handle states and conflicts

- `working`: actively executing; claims are occupied.
- `idle`: a response ended; claims remain occupied because work may be partial.
- `waiting`: waiting for permission or user input; do not infer death from inactivity.
- `stale`: heartbeat expired; claims remain pending review and files may be partial.
- `done`: task completed; claims released and a handoff published.
- `closed`: session ended; claims released and a departure record archived.

Do not edit another active session's claimed files after a failed `check` or a hook denial. Narrow the edit, coordinate with the owner, or ask the user to mediate. Never bypass a claim with a shell write.

For a genuinely stale session, inspect its last task and files first. After user mediation, release its claims with:

```bash
python "<skill-dir>/scripts/teamboard.py" takeover A2
```

Claim the required paths separately after takeover.

## Finish and hand off

At actual task completion, not merely at the end of a response, run:

```bash
python "<skill-dir>/scripts/teamboard.py" done \
  --summary "Fixed duplicate payment callback" \
  --files "src/pay/callback.py" \
  --verify "Payment tests passed"
```

Release selected claims early when scope changes:

```bash
python "<skill-dir>/scripts/teamboard.py" release "src/order/old/**"
```

Use `release` without patterns to release all current claims while keeping the session registered.

## Board rules

- Read `.teamboard/BOARD.md` directly whenever full detail is needed.
- Never overwrite the whole board or replace another agent's section. The script locks the file, rereads it, updates only the caller's anchored section or appends messages, and atomically replaces it.
- Keep task, progress, handoff, and message fields within the script's limits. Shorten them at the source; do not summarize another agent's claims.
- Preserve human comments and existing content. The script repairs missing structure without resetting the board.
- Treat the optional editor-write hook as a coordination guard, not a complete lock. Shell commands, formatters, and code generators can bypass editor-tool hooks. Use worktrees or branches when strict code isolation is required.

## Optional automatic hooks

Install the appropriate snippet from `hooks/` only with the user's approval. Replace the placeholder command with the absolute path to `scripts/teamboard.py`. Do not silently modify global settings.

Automatic startup is enabled after hook installation. Set `TEAMBOARD_AUTO_START=0` in the hook environment to disable automatic startup while retaining manual `/teamboard` or CLI operation.

## Verify an installation

```bash
python "<skill-dir>/scripts/teamboard.py" selftest
```

The self-test uses temporary projects and does not modify host settings or the current project's board.
