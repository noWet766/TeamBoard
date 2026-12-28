# AGENTS.md

Guidance for agents developing and maintaining the TeamBoard skill itself.

To use TeamBoard inside another project, read `SKILL.md`. This file governs work on the TeamBoard repository.

## Purpose

TeamBoard coordinates independently opened agent sessions in one project through `.teamboard/BOARD.md`. It is an on-demand alternative to creating a team, swarm, MCP server, database, or daemon.

## Repository map

- `SKILL.md`: runtime operating protocol loaded by participating agents.
- `scripts/teamboard.py`: complete CLI, board editor, lifecycle handler, hook entry point, and isolated self-test.
- `hooks/`: opt-in host configuration templates.
- `examples/BOARD.example.md`: realistic board structure.
- `AGENTS.md`: implementation contract, development rules, and release gates.
- `README.md`: installation and user-facing behavior.

## Development commands

Run from the repository root:

```bash
python scripts/teamboard.py selftest
python scripts/teamboard.py --help
```

Validate every edited hook snippet as JSON. Package from a clean `git archive HEAD` export, not directly from the repository root; generic packagers may otherwise recurse into `.git`. Use a compatible Agent Skill validator and inspect the archive for Git internals, generated caches, credentials, or temporary files.

The self-test uses temporary projects. It must not modify the current project's board or any host settings.

## Non-negotiable implementation rules

1. Support Python 3.8+ with the standard library only. Add no runtime dependency, daemon, or network requirement.
2. Treat `.teamboard/BOARD.md` as the source of truth. Never replace the whole board to perform a routine update.
3. For every mutation, acquire the OS-backed lock, reread the latest file, change only the caller's anchored section or the designated append-only sections, and atomically replace the file.
4. Preserve human content and malformed existing content. Repair structure without resetting the board.
5. Never use an LLM to summarize shared coordination state. Keep the context projection deterministic and lossless for tasks, claims, identifiers, states, and boundaries.
6. Enforce field limits at write time. Replace current progress instead of accumulating a diary. Move old entries to the archive verbatim.
7. Retain claims while a session is `idle` or `waiting`. Release them on explicit `done`, reliable close, or mediated stale takeover. Never silently erase a stale session.
8. Throttle heartbeat-only writes to once per 60 seconds. Write actual lifecycle transitions immediately.
9. Inject only changed projections during ordinary prompts. Force a full projection after compaction.
10. Keep hooks optional. Never modify a user's global settings without explicit approval. Automatic startup must be disabled by `TEAMBOARD_AUTO_START=0`.
11. Describe the editor-write guard as coordination, not a complete lock. Shell commands, formatters, and generators can bypass it.
12. Do not infer semantic task overlap with keyword scores. Present the original task and progress text for model judgment.

## Implemented architecture

### Runtime layout and identity

A participating project contains:

```text
<project>/
└── .teamboard/
    ├── BOARD.md           # Human-readable shared state and source of truth
    ├── .lock              # Short-lived OS-level write lock
    └── state/
        └── <session>.json # Private projection cursor; not shared board state
```

The board uses stable `<!-- AGENT:A1 START -->` and `<!-- AGENT:A1 END -->` anchors. Visible fields carry task, claims, progress, handoff notes, start time, idle time, and optional tags. A compact `DATA` comment carries the full session ID, lifecycle state, heartbeat, and read cursor. Unrecognized detail lines remain available for on-demand reads.

Each session has a full internal identifier and a lock-allocated short identifier such as `#A1`. Short identifiers are never reused during the board's life. The script, not the model, writes timestamps and computes relative ages for projections.

Runtime state belongs under `.teamboard/` and should be Git-ignored. Startup must not modify project source files or silently change ignore files.

### Lifecycle

| State | Entered by | Claims | Required behavior |
|---|---|---|---|
| `working` | Prompt, tool activity, or mutating CLI command | Retained | Refresh presence; heartbeat-only writes are throttled |
| `idle` | Response-end event | Retained | Record `idle_since`; a completed response is not a completed task |
| `waiting` | Permission or user-input wait | Retained | Use a long inactivity window; never infer death from file time |
| `done` | Explicit completion command and handoff | Released immediately | Move the result to recent handoffs |
| `stale` | Heartbeat exceeds the applicable threshold | Retained pending review | Show separately; partial edits may exist |
| `closed` | Reliable session-end event | Released | Leave a departure record in the archive |

Current thresholds are 15 minutes for `working` and 6 hours for `idle`/`waiting`. Stale sessions are never silently erased. Another session may inspect the work and use `takeover` only after user mediation.

Session-end cleanup must remain fast and local: no network, Git, or model calls. A killed terminal may skip the event, so heartbeat-based stale detection remains mandatory.

### Dynamic context and injection

Keep the full board on disk and inject a deterministic projection, never an LLM summary. The projection contains exact task text and claims, bounded progress, state, absolute and relative activity time, recent handoffs, recent messages, and pointers to full peer sections.

- Register and provide a full projection on session start.
- Mark the session working on a new prompt and inject only when the semantic projection changed.
- Emit nothing when nothing relevant changed.
- Force one full projection after compaction.
- Store the per-session projection key under `.teamboard/state/`, outside the shared board.
- Enforce field limits at write time; the writer shortens its own content.
- Replace current progress instead of accumulating a diary.
- Cap active messages and handoffs, then move older entries verbatim into the archive.

### Safe concurrent writes

Every mutation follows this sequence:

1. Resolve the project root and board path.
2. Acquire the OS lock through `fcntl` on POSIX or `msvcrt` on Windows.
3. Reread the latest board while holding the lock.
4. Validate or create the caller's anchored section.
5. Replace only that section or append to a designated section.
6. Write a same-directory temporary file and atomically replace the board with `os.replace`.
7. Release the lock.

Initialization uses the same lock and checks for an existing board after acquiring it. Concurrent first starts must create one board while preserving both registrations.

If anchors are missing or the file is damaged, preserve the existing content and append valid structure. Never reset the file. Human content outside managed regions must survive updates.

One logical update is one CLI invocation. Locking, rereading, merging, and replacement happen inside that invocation. Hook executions are host-side rather than additional model tool calls.

### Startup and host events

Manual `/teamboard` and automatic session startup use the same idempotent routine: resolve the root, resume an existing board or create a missing one, register or refresh the caller, reuse or allocate its short ID, and return the projection.

Automatic mode starts only after the user deliberately installs a hook snippet. `TEAMBOARD_AUTO_START=0` disables it without disabling manual startup. Subagent registration requires a suitable host event and is not assumed.

| Host event | Action |
|---|---|
| Session start, including supported post-compaction start | Register/refresh and provide a full projection |
| User prompt | Mark working, refresh presence, inject changed-only projection |
| Pre-tool use | Refresh presence and optionally guard editor writes |
| Permission or user-input wait | Mark waiting |
| Response stop | Mark idle |
| Pre-compact | Preserve coordination guidance; a fresh projection follows compaction |
| Session end | Close quickly and release claims |

### Boundary and conflict protocol

Reject a claim that overlaps another active or stale session's claim, and identify the owner, task, and conflicting pattern. Use exact path/glob matching for concrete `check <path>` calls. Do not turn semantic task similarity into a keyword score.

An enabled `PreToolUse` hook may deny editor-style writes to another session's claimed path and provide coordination instructions. Shell writes, formatters, generators, and other tools can bypass it. The guard is coordination assistance, not a concurrency proof; strict code isolation still requires worktrees or branches.

### Portability

The base tier requires only `SKILL.md`, file reads, and Python. It remains usable without hooks.

Enhanced hosts may add lifecycle events, automatic startup, post-compaction refresh, and editor guards. Record actual host/version test results separately; a valid JSON snippet or structural similarity is not evidence of live compatibility.

The scope is one visible filesystem root. Separate worktrees, containers, and machines do not automatically share a board. `--root` supports deliberate sharing only when all participants can see the path.

## Change protocol

For behavior changes:

1. Update the relevant contract in `AGENTS.md` and the operating instructions in `SKILL.md`.
2. Add an isolated self-test that fails without the change and passes with it.
3. Run the full self-test.
4. Update `README.md` when installation, commands, host behavior, or limitations change.
5. Repackage and inspect the archive contents.

Keep runtime prompts concise. Put detailed rationale in `AGENTS.md` rather than expanding `SKILL.md` with design history.

## Release gates

Do not label a host's automatic hook mode as fully supported based only on a valid JSON snippet. Test the actual host and version, including:

- New-session startup with and without an existing board.
- Two independent sessions discovering each other.
- Changed-only prompt injection and post-compaction refresh.
- Claimed-file editor denial and an allowed unclaimed edit.
- Response-end idle state, completion handoff, session close, and stale recovery.

Record tested and untested hosts separately. Keep the base no-hook workflow available on every host that can read the skill and run Python.
