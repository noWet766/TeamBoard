# TeamBoard

TeamBoard is a portable Agent Skill for coordinating independent agent sessions opened on demand in the same project.

No team chat, swarm, MCP server, database, daemon, or network service is required. Agents share one human-readable Markdown file: `.teamboard/BOARD.md`.

## Why

A user may start one agent to refactor a module, then open another unrelated session in the same project later. The sessions do not naturally know each other's tasks, progress, completed work, or file boundaries.

TeamBoard gives each session:

- Immediate awareness of other active sessions when it starts.
- A stable agent number, explicit lifecycle state, and script-maintained timestamps.
- Exact file/directory/glob claims and concrete path checks.
- Messages, progress updates, completion handoffs, and stale-session review.
- A small deterministic context projection instead of an LLM-generated summary.
- Optional host hooks for automatic startup, lifecycle updates, post-compaction refresh, and editor-write coordination.

## Requirements

Python 3.8 or later. Only the Python standard library is used.

The base workflow needs only `SKILL.md` and `scripts/teamboard.py`. Hooks are optional.

## Install

Copy this directory into a skill location supported by the host, for example:

```text
~/.claude/skills/teamboard/
~/.workbuddy/skills/teamboard/
<project>/.agents/skills/teamboard/
```

Or install the repository with a compatible Agent Skill installer.

The skill does not modify global settings during installation.

## Start manually

In a host that exposes the skill as a slash command:

```text
/teamboard
```

Or ask the agent to run the equivalent startup command:

```bash
python "<skill-dir>/scripts/teamboard.py" join --task "Describe this session's task"
```

Startup is idempotent:

- If `.teamboard/BOARD.md` exists, TeamBoard resumes it and registers the current session.
- If it is missing, TeamBoard creates it under a lock and registers the first session.
- Two concurrent first starts create one board without losing either registration.

Then follow the returned projection and the protocol in `SKILL.md`.

A logical board update is one CLI invocation, not a sequence of model-driven file edits. The script performs lock, reread, section merge, and atomic replacement internally. Once a claim is accepted, do not run `check` separately for every file inside that claim.

With hooks installed, startup, heartbeats, lifecycle changes, and editor guards are host-side executions rather than additional model tool calls. Heartbeat-only disk writes are throttled to once per 60 seconds; actual state transitions are written immediately. A typical manual session needs one `join`, optional milestone `progress`/`note` calls, and one final `done`.

## Two-session example

Session A:

```bash
python scripts/teamboard.py join --task "Refactor order settlement" --claim "src/order/**"
python scripts/teamboard.py progress "price.py complete; coupon.py in progress"
python scripts/teamboard.py note "Order.calc signature remains unchanged"
```

Session B, started later:

```bash
python scripts/teamboard.py join --task "Write settlement documentation"
python scripts/teamboard.py check "src/order/coupon.py"
```

The check exits nonzero and identifies A's claim. B can choose another scope or coordinate:

```bash
python scripts/teamboard.py note "I need coupon.py for a documentation example; may I read it without editing?" --to A1
```

When A completes:

```bash
python scripts/teamboard.py done \
  --summary "Settlement refactor complete" \
  --files "src/order/price.py src/order/coupon.py" \
  --verify "Order tests passed"
```

A's claims are released and later sessions receive the handoff.

## Commands

| Command | Purpose |
|---|---|
| `init`, `join` | Resume or create the board and register the session |
| `status` | Show the current coordination projection |
| `task`, `progress` | Update the current task or bounded progress line |
| `claim`, `release` | Manage file boundaries |
| `check <path>` | Exit nonzero when another active session claims the path |
| `note`, `read` | Exchange coordination messages |
| `detail <id>` | Read one peer's full section |
| `done` | Release claims and publish a completion handoff |
| `takeover <id>` | Release a stale session's claims after user mediation |
| `heartbeat` | Refresh presence without changing task state |
| `archive` | Mechanically move old entries to the archive |
| `hook` | Handle a host hook JSON payload from stdin |
| `selftest` | Run isolated tests in temporary projects |

Use `--root <path>` to override project-root discovery and `--id <stable-id>` when the host does not provide a stable session identifier.

## Optional automatic mode

The `hooks/` directory contains configuration snippets for Claude Code, WorkBuddy, and Codex-style hook systems.

1. Review the appropriate snippet and the host's current hook documentation.
2. Replace `<ABSOLUTE_PATH_TO_TEAMBOARD_PY>` with the absolute path to `scripts/teamboard.py`.
3. Merge the snippet deliberately; do not overwrite existing hooks.
4. Start a new session.

After hook installation, every new independent session runs the same resume-or-create startup routine by default. Supported events also maintain `working`, `idle`, `waiting`, and `closed` states, refresh the projection after compaction, and guard editor writes to claimed files.

Set `TEAMBOARD_AUTO_START=0` in the hook environment to disable automatic startup without uninstalling the skill. Manual startup remains available.

Subagent registration depends on the host exposing an appropriate event and is not assumed.

## Context strategy

TeamBoard does not summarize the shared board with an LLM.

- The full board remains readable on disk.
- Injected context contains exact task text, exact claims, bounded progress, state, timestamps, recent handoffs, and recent messages.
- Field limits are enforced at write time.
- Unchanged projections are not repeatedly injected.
- Compaction triggers a full fresh projection.
- Long detail is retrieved through a section pointer only when relevant.
- Old messages and handoffs are moved verbatim to the archive.

## Limitations

- Coordination is scoped to one visible project filesystem root. Separate worktrees, containers, and machines do not automatically share state.
- The optional editor-write guard does not cover shell writes, formatters, code generators, or every possible tool. It is a coordination aid, not a strict lock. Use worktrees or branches for strict code isolation.
- A stale session may have left partial edits. Claims are retained until completion, reliable close, or mediated takeover.
- Session-end hooks may not run after a hard kill. Heartbeat-based stale handling is therefore required.
- File conflicts are detected structurally. Semantic task overlap is left to the model using the displayed task and progress text.
- Host hook support varies by version. Validate a snippet on the target host before treating automatic mode as supported.

## Verify

```bash
python scripts/teamboard.py selftest
```

The self-test covers concurrent first startup, concurrent messages, independent section updates, claim conflicts, editor guards, lifecycle transitions, stale takeover, changed-only injection, post-compaction refresh, field limits, path normalization, recursive globs, human-edit preservation, anchor repair, and automatic-startup controls.

See `AGENTS.md` for the implementation contract, development rules, and release gates.

## License

MIT
