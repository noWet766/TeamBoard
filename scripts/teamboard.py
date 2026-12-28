#!/usr/bin/env python3
"""TeamBoard: a file-backed coordination board for independent agents in one project.

Requires Python 3.8+ and only the standard library. No daemon or network access.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

BOARD_REL = ".teamboard/BOARD.md"
WORKING_STALE_SEC = 15 * 60
IDLE_STALE_SEC = 6 * 3600
MAX_MESSAGES = 30
MAX_HANDOFFS = 20
LIMITS = {"task": 120, "progress": 160, "handoff": 240, "summary": 240, "message": 300}
EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
HEADINGS = [
    "## Active sessions",
    "## Recently completed and handoffs",
    "## Messages",
    "## Possibly stale",
    "## Archive",
]
AGENT_RE = re.compile(
    r"<!-- AGENT:([A-Z]+[0-9]+) START -->\n(.*?)<!-- AGENT:\1 END -->", re.DOTALL
)


def to_posix(value: str) -> str:
    value = str(value or "").strip().replace("\\", "/")
    match = re.match(r"^/([a-zA-Z])(?:/|$)(.*)$", value)
    if match:
        value = f"{match.group(1).upper()}:/{match.group(2)}"
    return value


def canon(value: str) -> str:
    return os.path.realpath(to_posix(value)).replace("\\", "/")


def clean_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "", str(value or ""))[:96] or "anon"


def default_id() -> str:
    return clean_id(
        os.environ.get("TEAMBOARD_ID")
        or os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("CODEBUDDY_SESSION_ID")
        or f"pid{os.getppid()}"
    )


def find_root(start: str) -> str:
    path = Path(canon(start))
    for current in [path, *path.parents]:
        if (current / ".teamboard").is_dir() or (current / ".git").exists():
            return current.as_posix()
    return path.as_posix()


def fmt_time(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts or time.time()))


def age_text(ts: float | None) -> str:
    seconds = max(0, int(time.time() - float(ts or time.time())))
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


def one_line(value: str, field: str) -> str:
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    limit = LIMITS[field]
    if len(value) > limit:
        raise ValueError(f"{field} exceeds {limit} characters; shorten it at the source")
    return value


def match_claim(filepath: str, pattern: str, root: str) -> bool:
    fp = canon(filepath).lower()
    root_l = canon(root).lower()
    raw = to_posix(pattern)
    full = posixpath.normpath(raw if re.match(r"^(/|[A-Za-z]:/)", raw) else posixpath.join(root_l, raw)).lower()
    if "*" not in full and "?" not in full:
        return fp == full or fp.startswith(full.rstrip("/") + "/")
    regex = re.escape(full)
    regex = regex.replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*")
    regex = regex.replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
    return bool(re.fullmatch(regex, fp))


def absolute_pattern(pattern: str, root: str) -> str:
    raw = to_posix(pattern)
    return posixpath.normpath(raw if re.match(r"^(/|[A-Za-z]:/)", raw) else posixpath.join(canon(root), raw))


def static_prefix(pattern: str, root: str) -> str:
    full = absolute_pattern(pattern, root)
    cut = len(full)
    for char in ("*", "?"):
        if char in full:
            cut = min(cut, full.index(char))
    return full[:cut].rstrip("/").lower() or canon(root).lower()


def prefixes_overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


class ConflictError(Exception):
    pass


class FileLock:
    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+b")
        if os.name == "nt":
            import msvcrt

            self.handle.seek(0, os.SEEK_END)
            if self.handle.tell() == 0:
                self.handle.write(b"0")
                self.handle.flush()
            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()


def template() -> str:
    return """# TeamBoard

Shared coordination state for independently opened agents in this project.
Read this file directly for full detail. Use `scripts/teamboard.py` for writes.

## Active sessions

## Recently completed and handoffs

## Messages

## Possibly stale
Stale state is derived from heartbeat age. Claims remain until completion, close, or mediated takeover.

## Archive
Old entries are moved here without summarization.
"""


class BoardEditor:
    def __init__(self, text: str):
        self.text = text
        self.ensure_structure()

    def ensure_structure(self):
        for heading in HEADINGS:
            if not re.search(r"^" + re.escape(heading) + r"\s*$", self.text, re.MULTILINE):
                self.text = self.text.rstrip() + "\n\n" + heading + "\n"

    def agents(self) -> list[dict]:
        result = []
        for match in AGENT_RE.finditer(self.text):
            body = match.group(2)
            data = {}
            data_match = re.search(r"<!-- DATA (\{.*?\}) -->", body)
            if data_match:
                try:
                    data = json.loads(data_match.group(1))
                except ValueError:
                    data = {}
            def field(name: str) -> str:
                found = re.search(r"^- " + re.escape(name) + r":[ \t]*(.*)$", body, re.MULTILINE)
                return found.group(1).strip() if found else ""
            claims_text = field("Claims")
            claims = [] if claims_text.lower() in ("", "none") else re.findall(r"`([^`]+)`", claims_text)
            known = re.compile(
                r"^(?:### |<!-- DATA |<!-- AGENT:|- (?:Task|Claims|Progress|Handoff note|Started|Idle since|Tag):)"
            )
            details = [line for line in body.splitlines() if line.strip() and not known.match(line)]
            result.append({
                "short": match.group(1),
                "session": data.get("session", ""),
                "status": data.get("status", "working"),
                "hb": float(data.get("hb") or 0),
                "started": float(data.get("started") or 0),
                "idle_since": data.get("idle_since"),
                "read_at": float(data.get("read_at") or 0),
                "prev_status": data.get("prev_status", ""),
                "tag": field("Tag") or data.get("tag", ""),
                "task": field("Task"),
                "claims": claims,
                "progress": field("Progress"),
                "handoff": field("Handoff note"),
                "details": details,
            })
        return result

    def by_session(self, session: str) -> dict | None:
        return next((a for a in self.agents() if a["session"] == session), None)

    def by_short(self, short: str) -> dict | None:
        short = short.lstrip("#").upper()
        return next((a for a in self.agents() if a["short"] == short), None)

    def render_agent(self, agent: dict) -> str:
        data = {key: agent.get(key) for key in (
            "session", "status", "hb", "started", "idle_since", "read_at", "prev_status"
        ) if agent.get(key) not in (None, "")}
        claims = ", ".join(f"`{c}`" for c in agent.get("claims", [])) or "None"
        lines = [
            f"<!-- AGENT:{agent['short']} START -->",
            f"### #{agent['short']} · {agent['status']} · last heartbeat {fmt_time(agent['hb'])}",
            "<!-- DATA " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + " -->",
            f"- Task: {agent.get('task', '')}",
            f"- Claims: {claims}",
            f"- Progress: {agent.get('progress', '')}",
            f"- Handoff note: {agent.get('handoff', '')}",
            f"- Started: {fmt_time(agent.get('started'))}",
        ]
        if agent.get("idle_since"):
            lines.append(f"- Idle since: {fmt_time(agent['idle_since'])}")
        if agent.get("tag"):
            lines.append(f"- Tag: {agent['tag']}")
        lines.extend(agent.get("details", []))
        lines.append(f"<!-- AGENT:{agent['short']} END -->")
        return "\n".join(lines) + "\n"

    def upsert(self, agent: dict):
        rendered = self.render_agent(agent)
        pattern = re.compile(
            r"<!-- AGENT:" + re.escape(agent["short"]) + r" START -->\n.*?<!-- AGENT:"
            + re.escape(agent["short"]) + r" END -->", re.DOTALL
        )
        if pattern.search(self.text):
            self.text = pattern.sub(lambda _: rendered.rstrip("\n"), self.text, count=1)
        else:
            self.append_to_section("## Active sessions", rendered.rstrip("\n"))

    def remove(self, short: str):
        short = short.lstrip("#").upper()
        pattern = re.compile(
            r"\n?<!-- AGENT:" + re.escape(short) + r" START -->\n.*?<!-- AGENT:"
            + re.escape(short) + r" END -->\n?", re.DOTALL
        )
        self.text = pattern.sub("\n", self.text, count=1)

    def section_span(self, heading: str) -> tuple[int, int]:
        match = re.search(r"^" + re.escape(heading) + r"\s*$", self.text, re.MULTILINE)
        if not match:
            self.ensure_structure()
            match = re.search(r"^" + re.escape(heading) + r"\s*$", self.text, re.MULTILINE)
        next_heading = re.search(r"^## ", self.text[match.end():], re.MULTILINE)
        end = match.end() + next_heading.start() if next_heading else len(self.text)
        return match.end(), end

    def append_to_section(self, heading: str, content: str):
        start, end = self.section_span(heading)
        before = self.text[:end].rstrip()
        after = self.text[end:]
        self.text = before + "\n" + content.rstrip() + "\n\n" + after.lstrip("\n")

    def section_entries(self, heading: str) -> list[str]:
        start, end = self.section_span(heading)
        return [line for line in self.text[start:end].splitlines() if line.startswith("- [")]

    def enforce_caps(self):
        for heading, cap in (("## Messages", MAX_MESSAGES), ("## Recently completed and handoffs", MAX_HANDOFFS)):
            entries = self.section_entries(heading)
            if len(entries) <= cap:
                continue
            for line in entries[:len(entries) - cap]:
                start, end = self.section_span(heading)
                section = self.text[start:end]
                pos = section.find(line)
                if pos < 0:
                    continue
                line_end = pos + len(line)
                if section[line_end:line_end + 1] == "\n":
                    line_end += 1
                self.text = self.text[:start] + section[:pos] + section[line_end:] + self.text[end:]
                self.append_to_section("## Archive", line)


class TeamBoard:
    def __init__(self, root: str, session: str | None = None):
        self.root = find_root(root)
        self.session = clean_id(session or default_id())
        self.base = Path(self.root) / ".teamboard"
        self.board = self.base / "BOARD.md"
        self.lock = self.base / ".lock"
        self.state_dir = self.base / "state"

    def exists(self) -> bool:
        return self.board.is_file()

    def is_registered(self) -> bool:
        if not self.exists():
            return False
        try:
            return BoardEditor(self.board.read_text(encoding="utf-8")).by_session(self.session) is not None
        except OSError:
            return False

    def _read_unlocked(self, create: bool = False) -> str:
        if self.board.is_file():
            return self.board.read_text(encoding="utf-8")
        if create:
            return template()
        raise FileNotFoundError(str(self.board))

    def _write_unlocked(self, text: str):
        self.base.mkdir(parents=True, exist_ok=True)
        tmp = self.board.with_name(f"BOARD.md.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.board)

    def mutate(self, fn, create: bool = True):
        self.base.mkdir(parents=True, exist_ok=True)
        with FileLock(self.lock):
            original = self._read_unlocked(create=create)
            editor = BoardEditor(original)
            result = fn(editor)
            self.maintenance(editor)
            editor.enforce_caps()
            if editor.text != original:
                self._write_unlocked(editor.text)
            return result

    def maintenance(self, editor: BoardEditor):
        now = time.time()
        for agent in editor.agents():
            if agent["status"] not in ("working", "idle", "waiting"):
                continue
            threshold = WORKING_STALE_SEC if agent["status"] == "working" else IDLE_STALE_SEC
            if now - agent["hb"] > threshold:
                agent["prev_status"] = agent["status"]
                agent["status"] = "stale"
                editor.upsert(agent)

    def allocate_short(self, editor: BoardEditor) -> str:
        used = set(re.findall(r"#([A-Z]+[0-9]+)\b", editor.text))
        used.update(a["short"] for a in editor.agents())
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            for number in range(1, 1000):
                candidate = f"{letter}{number}"
                if candidate not in used:
                    return candidate
        raise RuntimeError("No short agent IDs available")

    def _conflicts(self, editor: BoardEditor, claims: list[str], exclude_session: str) -> list[str]:
        errors = []
        others = [a for a in editor.agents() if a["session"] != exclude_session]
        for claim in claims:
            prefix = static_prefix(claim, self.root)
            for other in others:
                for existing in other.get("claims", []):
                    if prefixes_overlap(prefix, static_prefix(existing, self.root)):
                        errors.append(
                            f"{claim} overlaps {existing} claimed by #{other['short']} "
                            f"({other.get('task') or 'task not declared'}, {other['status']})"
                        )
        return sorted(set(errors))

    def startup(self, task: str = "", claims: list[str] | None = None, tag: str = "") -> str:
        task = one_line(task, "task") if task else ""
        tag = re.sub(r"\s+", " ", tag).strip()[:60]
        claims = [to_posix(c) for c in (claims or [])]

        def work(editor: BoardEditor):
            agent = editor.by_session(self.session)
            now = time.time()
            if agent is None:
                agent = {
                    "short": self.allocate_short(editor), "session": self.session,
                    "status": "working", "hb": now, "started": now,
                    "read_at": 0.0, "task": "", "claims": [], "progress": "", "handoff": "",
                    "details": [], "tag": "",
                }
            merged = list(dict.fromkeys(agent.get("claims", []) + claims))
            conflicts = self._conflicts(editor, claims, self.session)
            if conflicts:
                raise ConflictError("Claim conflicts:\n" + "\n".join(conflicts))
            if task:
                agent["task"] = task
            if tag:
                agent["tag"] = tag
            agent.update(status="working", hb=now, idle_since=None, claims=merged, prev_status="")
            editor.upsert(agent)
            return agent

        self.mutate(work)
        text, key = self.projection()
        self.save_projection_key(key)
        return text

    def _require_self(self, editor: BoardEditor) -> dict:
        agent = editor.by_session(self.session)
        if not agent:
            raise ValueError("Current session is not registered; run join first")
        return agent

    def update_task(self, task: str):
        task = one_line(task, "task")
        def work(editor):
            agent = self._require_self(editor)
            agent.update(task=task, status="working", hb=time.time(), idle_since=None, prev_status="")
            editor.upsert(agent)
        self.mutate(work)

    def update_progress(self, progress: str):
        progress = one_line(progress, "progress")
        def work(editor):
            agent = self._require_self(editor)
            agent.update(progress=progress, status="working", hb=time.time(), idle_since=None, prev_status="")
            editor.upsert(agent)
        self.mutate(work)

    def claim(self, claims: list[str]):
        claims = [to_posix(c) for c in claims]
        def work(editor):
            agent = self._require_self(editor)
            conflicts = self._conflicts(editor, claims, self.session)
            if conflicts:
                raise ConflictError("Claim conflicts:\n" + "\n".join(conflicts))
            agent["claims"] = list(dict.fromkeys(agent.get("claims", []) + claims))
            agent.update(status="working", hb=time.time(), idle_since=None, prev_status="")
            editor.upsert(agent)
        self.mutate(work)

    def release(self, patterns: list[str]):
        def work(editor):
            agent = self._require_self(editor)
            if patterns:
                remove = {to_posix(p) for p in patterns}
                agent["claims"] = [c for c in agent.get("claims", []) if c not in remove]
            else:
                agent["claims"] = []
            agent["hb"] = time.time()
            editor.upsert(agent)
        self.mutate(work)

    def blockers_for(self, filepath: str) -> list[dict]:
        result = []
        def work(editor):
            for agent in editor.agents():
                if agent["session"] == self.session:
                    continue
                for pattern in agent.get("claims", []):
                    if match_claim(filepath, pattern, self.root):
                        result.append({"agent": agent, "pattern": pattern})
                        break
        if self.exists():
            self.mutate(work, create=False)
        return result

    def note(self, text: str, to: str = "all"):
        text = one_line(text, "message")
        to = to.lstrip("#") if to != "all" else "all"
        def work(editor):
            agent = self._require_self(editor)
            agent.update(status="working", hb=time.time(), idle_since=None, prev_status="")
            editor.upsert(agent)
            ts = time.time()
            line = f"- [{fmt_time(ts)}] #{agent['short']} → {to}: {text} <!-- MSG:{ts:.6f} -->"
            editor.append_to_section("## Messages", line)
        self.mutate(work)

    def _message_records(self, editor: BoardEditor) -> list[dict]:
        records = []
        for line in editor.section_entries("## Messages"):
            match = re.search(r"<!-- MSG:([0-9.]+) -->", line)
            ts = float(match.group(1)) if match else 0.0
            sender = re.search(r"\] #([A-Z]+[0-9]+) → ([^:]+):", line)
            records.append({
                "ts": ts, "line": line,
                "from": sender.group(1) if sender else "",
                "to": sender.group(2).strip() if sender else "all",
            })
        return records

    def read_messages(self) -> str:
        def work(editor):
            agent = self._require_self(editor)
            unread = [m for m in self._message_records(editor)
                      if m["ts"] > agent.get("read_at", 0)
                      and m["from"] != agent["short"]
                      and m["to"] in ("all", agent["short"])]
            if unread:
                agent["read_at"] = max(m["ts"] for m in unread)
            else:
                agent["read_at"] = time.time()
            agent["hb"] = time.time()
            editor.upsert(agent)
            return unread
        unread = self.mutate(work)
        return "\n".join(m["line"].split(" <!-- MSG:")[0] for m in unread) if unread else "No unread messages."

    def done(self, summary: str, files: str = "", verify: str = ""):
        summary = one_line(summary, "summary")
        files = one_line(files, "summary") if files else ""
        verify = one_line(verify, "summary") if verify else ""
        def work(editor):
            agent = self._require_self(editor)
            parts = [f"#{agent['short']} · {summary}"]
            if files:
                parts.append(f"Files: {files}")
            if verify:
                parts.append(f"Verification: {verify}")
            line = f"- [{fmt_time()}] " + " · ".join(parts)
            editor.remove(agent["short"])
            editor.append_to_section("## Recently completed and handoffs", line)
        self.mutate(work)

    def takeover(self, target: str):
        def work(editor):
            agent = editor.by_short(target)
            if not agent:
                raise ValueError(f"Agent {target} is not on the active board")
            if agent["status"] != "stale":
                raise ValueError(f"#{agent['short']} is {agent['status']}, not stale; refusing takeover")
            me = editor.by_session(self.session)
            actor = "#" + me["short"] if me else self.session
            claims = ", ".join(agent.get("claims", [])) or "none"
            editor.remove(agent["short"])
            editor.append_to_section(
                "## Archive",
                f"- [{fmt_time()}] #{agent['short']} stale claims released by {actor}; released: {claims}",
            )
        self.mutate(work)

    def heartbeat(self, status: str | None = None, min_interval: float = 60.0):
        if not self.exists():
            return
        try:
            current = BoardEditor(self.board.read_text(encoding="utf-8")).by_session(self.session)
            if current:
                fresh = time.time() - current["hb"] < min_interval
                if fresh and (status is None or current["status"] == status):
                    return
        except OSError:
            pass

        def work(editor):
            agent = editor.by_session(self.session)
            if not agent:
                return
            agent["hb"] = time.time()
            if status:
                agent["prev_status"] = "" if status == "working" else agent.get("prev_status", "")
                agent["status"] = status
                agent["idle_since"] = time.time() if status == "idle" else None
            editor.upsert(agent)
        self.mutate(work, create=False)

    def close(self):
        def work(editor):
            agent = editor.by_session(self.session)
            if not agent:
                return
            editor.remove(agent["short"])
            editor.append_to_section(
                "## Archive", f"- [{fmt_time()}] #{agent['short']} closed; claims released"
            )
        if self.exists():
            self.mutate(work, create=False)

    def _projection_data(self, editor: BoardEditor) -> dict:
        me = editor.by_session(self.session)
        agents = editor.agents()
        others = [a for a in agents if a["session"] != self.session]
        active = [a for a in others if a["status"] in ("working", "idle", "waiting")]
        stale = [a for a in others if a["status"] == "stale"]
        handoffs = editor.section_entries("## Recently completed and handoffs")[-5:]
        messages = [m for m in self._message_records(editor)
                    if not me or m["from"] != me["short"]][-5:]
        return {"me": me, "active": active, "stale": stale, "handoffs": handoffs, "messages": messages}

    def _projection_key(self, data: dict) -> str:
        def agent_key(a):
            return [a["short"], a["status"], a.get("task", ""), a.get("claims", []),
                    a.get("progress", ""), a.get("handoff", ""), a.get("tag", "")]
        return json.dumps({
            "me": data["me"]["short"] if data["me"] else None,
            "active": [agent_key(a) for a in data["active"]],
            "stale": [agent_key(a) for a in data["stale"]],
            "handoffs": data["handoffs"], "messages": [m["line"] for m in data["messages"]],
        }, ensure_ascii=False, sort_keys=True)

    def _render_projection(self, data: dict) -> str:
        me = data["me"]
        lines = [
            f"[TeamBoard | {self.root} | me: #{me['short'] if me else 'unregistered'} | full board: {BOARD_REL}]"
        ]
        if not data["active"]:
            lines.append("No other active sessions.")
        else:
            lines.append("Other active sessions:")
            for a in data["active"]:
                claims = ", ".join(a.get("claims", [])) or "none"
                lines.append(
                    f"- #{a['short']} [{a['status']}; heartbeat {fmt_time(a['hb'])} ({age_text(a['hb'])})] "
                    f"Task: {a.get('task') or '(undeclared)'} | Claims: {claims}"
                )
                lines.append(
                    f"  Progress: {a.get('progress') or '(none)'} | Detail: read {BOARD_REL}, section AGENT:{a['short']}"
                )
        if data["stale"]:
            lines.append("Possibly stale sessions; claims retained pending review:")
            for a in data["stale"]:
                lines.append(
                    f"- #{a['short']} [stale; {age_text(a['hb'])}] Task: {a.get('task') or '(undeclared)'} "
                    f"| Claims: {', '.join(a.get('claims', [])) or 'none'} | Review with: takeover {a['short']}"
                )
        if data["handoffs"]:
            lines.append("Recent handoffs (avoid repeating completed work):")
            lines.extend("  " + h.split(" <!-- MSG:")[0] for h in data["handoffs"])
        if data["messages"]:
            lines.append("Recent messages:")
            lines.extend("  " + m["line"].split(" <!-- MSG:")[0] for m in data["messages"])
        return "\n".join(lines)

    def projection(self) -> tuple[str, str]:
        def work(editor):
            return self._projection_data(editor)
        data = self.mutate(work)
        return self._render_projection(data), self._projection_key(data)

    def state_file(self) -> Path:
        return self.state_dir / f"{self.session}.json"

    def save_projection_key(self, key: str):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        target = self.state_file()
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"projection_key": key}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)

    def previous_projection_key(self) -> str:
        try:
            return json.loads(self.state_file().read_text(encoding="utf-8")).get("projection_key", "")
        except Exception:
            return ""

    def prompt_snapshot(self) -> str:
        self.heartbeat(status="working")
        if not self.exists():
            return ""
        text, key = self.projection()
        if key == self.previous_projection_key():
            return ""
        self.save_projection_key(key)
        return text

    def detail(self, short: str) -> str:
        result = []
        def work(editor):
            agent = editor.by_short(short)
            if not agent:
                raise ValueError(f"Agent {short} not found")
            result.append(editor.render_agent(agent))
        self.mutate(work, create=False)
        return result[0]


def write_env_identity(session: str):
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if not env_file:
        return
    try:
        path = Path(env_file)
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        lines = [line for line in existing.splitlines() if not line.startswith("export TEAMBOARD_ID=")]
        lines.append(f"export TEAMBOARD_ID={clean_id(session)}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def run_hook(gt: TeamBoard, payload: dict, stdout=None, stderr=None) -> int:
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    event = payload.get("hook_event_name") or payload.get("hookEventName") or ""
    auto_off = os.environ.get("TEAMBOARD_AUTO_START", "1") == "0"
    try:
        if event == "SessionStart":
            if auto_off:
                return 0
            write_env_identity(gt.session)
            text = gt.startup()
            stdout.write(text + "\n")
            return 0
        if event in ("PostCompact",):
            if auto_off:
                return 0
            text, key = gt.projection()
            gt.save_projection_key(key)
            stdout.write(text + "\n")
            return 0
        if event == "UserPromptSubmit":
            if auto_off:
                return 0
            text = gt.startup() if not gt.exists() or not gt.is_registered() else gt.prompt_snapshot()
            if text:
                stdout.write(text + "\n")
            return 0
        if event == "PreToolUse":
            tool = payload.get("tool_name") or ""
            gt.heartbeat(status="waiting" if tool == "AskUserQuestion" else "working")
            if tool in EDIT_TOOLS and gt.exists():
                tool_input = payload.get("tool_input") or {}
                filepath = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path") or ""
                if filepath:
                    blockers = gt.blockers_for(filepath)
                    if blockers:
                        hit = blockers[0]
                        agent = hit["agent"]
                        stderr.write(
                            f"TeamBoard blocked this edit: {filepath} matches {hit['pattern']} claimed by "
                            f"#{agent['short']} ({agent.get('task') or 'task not declared'}; {agent['status']}). "
                            f"Coordinate through a note, narrow the edit, or arrange release/takeover first. "
                            f"Do not bypass the claim with a shell write.\n"
                        )
                        return 2
            return 0
        if event in ("PermissionRequest", "Notification"):
            if event == "PermissionRequest" or payload.get("notification_type") == "permission_prompt":
                gt.heartbeat(status="waiting")
            return 0
        if event in ("Stop", "SubagentStop"):
            gt.heartbeat(status="idle")
            return 0
        if event == "SessionEnd":
            gt.close()
            return 0
        if event == "PreCompact":
            if gt.exists():
                stdout.write(
                    f"TeamBoard: preserve your agent ID, task, claims, and current progress. "
                    f"The full live board is {BOARD_REL}; a fresh projection is injected after compaction.\n"
                )
            return 0
        return 0
    except ConflictError as exc:
        stderr.write(str(exc) + "\n")
        return 2 if event == "PreToolUse" else 0
    except Exception as exc:
        # Hooks must fail open: coordination must never break the host session.
        try:
            stderr.write(f"TeamBoard hook warning: {exc}\n")
        except Exception:
            pass
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", help="Project root; defaults to harness project directory or Git root")
    parser.add_argument("--id", dest="session", help="Stable session ID; normally auto-detected")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Resume an existing board or create one")
    join = sub.add_parser("join", help="Register and show active peers")
    join.add_argument("--task", default="")
    join.add_argument("--claim", action="append", default=[])
    join.add_argument("--tag", default="")
    sub.add_parser("status")
    task = sub.add_parser("task")
    task.add_argument("text")
    progress = sub.add_parser("progress")
    progress.add_argument("text")
    claim = sub.add_parser("claim")
    claim.add_argument("patterns", nargs="+")
    release = sub.add_parser("release")
    release.add_argument("patterns", nargs="*")
    check = sub.add_parser("check")
    check.add_argument("path")
    note = sub.add_parser("note")
    note.add_argument("text")
    note.add_argument("--to", default="all")
    sub.add_parser("read")
    detail = sub.add_parser("detail")
    detail.add_argument("target")
    done = sub.add_parser("done")
    done.add_argument("--summary", required=True)
    done.add_argument("--files", default="")
    done.add_argument("--verify", default="")
    takeover = sub.add_parser("takeover")
    takeover.add_argument("target")
    sub.add_parser("heartbeat")
    sub.add_parser("archive")
    sub.add_parser("hook")
    sub.add_parser("selftest")
    return parser


def resolve_root(args) -> str:
    return args.root or os.environ.get("TEAMBOARD_ROOT") or os.environ.get("CODEBUDDY_PROJECT_DIR") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def selftest() -> int:
    checks = []
    def check(name, condition):
        if not condition:
            raise AssertionError(name)
        checks.append(name)

    check("MSYS path conversion", to_posix("/c/Users/Test") == "C:/Users/Test")
    root = canon("C:/Demo")
    check("recursive glob at root", match_claim(root + "/foo.py", "**/*.py", root))
    check("recursive glob nested", match_claim(root + "/a/b/foo.py", "**/*.py", root))
    check("directory glob", match_claim(root + "/src/a/b.py", "src/**", root))
    check("plain directory claim", match_claim(root + "/src/a/b.py", "src", root))
    check("sibling directory not matched", not match_claim(root + "/src2/a.py", "src/**", root))

    with tempfile.TemporaryDirectory(prefix="teamboard-test-") as tmp:
        cli = Path(__file__).resolve()
        def call(root_arg, session, *argv):
            return subprocess.run(
                [sys.executable, str(cli), "--root", root_arg, "--id", session, *argv],
                capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
        results = []
        threads = [
            threading.Thread(target=lambda s=s: results.append(call(tmp, s, "join", "--task", f"task {s}")))
            for s in ("session-A", "session-B")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        check("concurrent startup exit codes", all(r.returncode == 0 for r in results))
        board_text = (Path(tmp) / BOARD_REL).read_text(encoding="utf-8")
        check("one board with two sessions", board_text.count("<!-- DATA ") == 2 and board_text.count("# TeamBoard") == 1)
        check("empty fields do not consume the following line", all(a["progress"] == "" for a in BoardEditor(board_text).agents()))
        throttled_a = TeamBoard(tmp, "session-A")
        throttled_a.heartbeat()
        check("fresh heartbeat avoids a disk rewrite", (Path(tmp) / BOARD_REL).read_text(encoding="utf-8") == board_text)

        a = TeamBoard(tmp, "session-A")
        b = TeamBoard(tmp, "session-B")
        note_results = []
        note_threads = [
            threading.Thread(target=lambda s=s: note_results.append(call(tmp, s, "note", f"hello from {s}")))
            for s in ("session-A", "session-B")
        ]
        for thread in note_threads:
            thread.start()
        for thread in note_threads:
            thread.join()
        concurrent_notes = (Path(tmp) / BOARD_REL).read_text(encoding="utf-8")
        check("concurrent message appends survive", "hello from session-A" in concurrent_notes and "hello from session-B" in concurrent_notes)

        a.update_task("Refactor order settlement")
        a.claim(["src/order/**"])
        a.update_progress("price complete")
        b.update_task("Write documentation")
        b.update_progress("reading API")
        text = b.board.read_text(encoding="utf-8")
        check("independent section updates survive", "Refactor order settlement" in text and "Write documentation" in text)
        try:
            b.claim(["src/order/coupon.py"])
            check("overlapping claim rejected", False)
        except ConflictError:
            check("overlapping claim rejected", True)
        check("concrete file blocker", bool(b.blockers_for(str(Path(tmp) / "src/order/coupon.py"))))
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": str(Path(tmp) / "src/order/coupon.py")}}
        check("editor guard blocks claimed file", run_hook(b, payload, io.StringIO(), io.StringIO()) == 2)
        payload["tool_input"]["file_path"] = str(Path(tmp) / "docs/readme.md")
        check("editor guard allows free file", run_hook(b, payload, io.StringIO(), io.StringIO()) == 0)

        a.note("Order.calc signature unchanged")
        b.note("Documentation started")
        readback = b.read_messages()
        check("message exchange", "Order.calc signature unchanged" in readback)
        b.read_messages()
        check("read cursor advances", "No unread messages" in b.read_messages())

        a.heartbeat(status="idle")
        check("idle retains claims", bool(b.blockers_for(str(Path(tmp) / "src/order/price.py"))))
        a.done(summary="Settlement refactor complete", files="src/order/price.py", verify="order tests passed")
        check("done releases claims", not b.blockers_for(str(Path(tmp) / "src/order/price.py")))
        check("handoff recorded", "Settlement refactor complete" in b.board.read_text(encoding="utf-8"))

        # Changed-only injection and full post-compaction refresh.
        c = TeamBoard(tmp, "session-C")
        c.startup(task="Review tests")
        b.update_progress("documentation outline complete")
        out = io.StringIO()
        run_hook(c, {"hook_event_name": "UserPromptSubmit"}, out, io.StringIO())
        first = out.getvalue()
        out = io.StringIO()
        run_hook(c, {"hook_event_name": "UserPromptSubmit"}, out, io.StringIO())
        check("unchanged projection is silent", bool(first) and out.getvalue() == "")
        out = io.StringIO()
        run_hook(c, {"hook_event_name": "SessionStart", "source": "compact"}, out, io.StringIO())
        check("compact forces full projection", "Recent handoffs" in out.getvalue())

        # Human content outside anchors and damaged content are preserved.
        original = c.board.read_text(encoding="utf-8")
        c.board.write_text(original.replace("## Messages", "Human reviewer note: keep API stable\n\n## Messages") + "\n<!-- AGENT:Z99 START -->\nbroken\n", encoding="utf-8")
        d = TeamBoard(tmp, "session-D")
        d.startup(task="Inspect repository")
        repaired = d.board.read_text(encoding="utf-8")
        check("human edit preserved", "Human reviewer note: keep API stable" in repaired)
        check("damaged anchor preserved", "<!-- AGENT:Z99 START -->" in repaired)
        check("valid registration added beside damaged anchor", BoardEditor(repaired).by_session("session-D") is not None)

        # Force a stale working session without waiting.
        def make_stale(editor):
            agent = editor.by_session("session-B")
            agent["hb"] = time.time() - WORKING_STALE_SEC - 10
            agent["status"] = "working"
            editor.upsert(agent)
        b.mutate(make_stale)
        projection, _ = c.projection()
        check("stale heartbeat detected", "Possibly stale sessions" in projection and "claims retained" in projection)
        stale_id = BoardEditor(c.board.read_text(encoding="utf-8")).by_session("session-B")["short"]
        c.takeover(stale_id)
        check("stale claims released by takeover", "stale claims released" in c.board.read_text(encoding="utf-8"))

        # Mechanical message archiving, never summarization.
        for index in range(MAX_MESSAGES + 5):
            c.note(f"message-{index}")
        archived = c.board.read_text(encoding="utf-8")
        check("active messages capped", len(BoardEditor(archived).section_entries("## Messages")) <= MAX_MESSAGES)
        check("old messages archived verbatim", "message-0" in BoardEditor(archived).section_entries("## Archive")[0] or "message-0" in archived.split("## Archive", 1)[1])

        try:
            c.update_task("x" * (LIMITS["task"] + 1))
            check("field limit enforced", False)
        except ValueError:
            check("field limit enforced", True)

        with tempfile.TemporaryDirectory(prefix="teamboard-auto-off-") as other:
            disabled = TeamBoard(other, "disabled")
            old = os.environ.get("TEAMBOARD_AUTO_START")
            os.environ["TEAMBOARD_AUTO_START"] = "0"
            try:
                run_hook(disabled, {"hook_event_name": "SessionStart"}, io.StringIO(), io.StringIO())
            finally:
                if old is None:
                    os.environ.pop("TEAMBOARD_AUTO_START", None)
                else:
                    os.environ["TEAMBOARD_AUTO_START"] = old
            check("automatic startup can be disabled", not disabled.exists())
            enabled = TeamBoard(other, "enabled")
            enabled_out = io.StringIO()
            run_hook(enabled, {"hook_event_name": "SessionStart"}, enabled_out, io.StringIO())
            check("automatic startup creates or resumes board by default", enabled.exists() and "TeamBoard" in enabled_out.getvalue())
            stdin_payload = json.dumps({"session_id": "stdin-hook", "cwd": other, "hook_event_name": "UserPromptSubmit"})
            stdin_result = subprocess.run(
                [sys.executable, str(cli), "hook"], input=stdin_payload,
                capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            check("hook CLI reads stdin JSON", stdin_result.returncode == 0 and "stdin-hook" in (Path(other) / BOARD_REL).read_text(encoding="utf-8"))

        c.close()
        check("session close releases registration", c.board.is_file() and "session-C" not in c.board.read_text(encoding="utf-8"))

    print(f"TEAMBOARD SELFTEST: {len(checks)} checks passed")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    gt = TeamBoard(find_root(resolve_root(args)), args.session)
    try:
        if args.command == "hook":
            raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
            payload = json.loads(raw or "{}")
            hook_gt = TeamBoard(find_root(payload.get("cwd") or resolve_root(args)), payload.get("session_id") or gt.session)
            return run_hook(hook_gt, payload)
        if args.command == "selftest":
            return selftest()
        if args.command in ("init", "join"):
            print(gt.startup(getattr(args, "task", ""), getattr(args, "claim", []), getattr(args, "tag", "")))
        elif args.command == "status":
            print(gt.projection()[0])
        elif args.command == "task":
            gt.update_task(args.text)
            print("Task updated.")
        elif args.command == "progress":
            gt.update_progress(args.text)
            print("Progress updated.")
        elif args.command == "claim":
            gt.claim(args.patterns)
            print("Claims registered.")
        elif args.command == "release":
            gt.release(args.patterns)
            print("Claims released.")
        elif args.command == "check":
            blockers = gt.blockers_for(args.path)
            if blockers:
                for hit in blockers:
                    print(f"CLAIMED: {args.path} matches {hit['pattern']} by #{hit['agent']['short']} ({hit['agent'].get('task')})")
                return 1
            print(f"FREE: {args.path}")
        elif args.command == "note":
            gt.note(args.text, args.to)
            print("Message posted.")
        elif args.command == "read":
            print(gt.read_messages())
        elif args.command == "detail":
            print(gt.detail(args.target))
        elif args.command == "done":
            gt.done(args.summary, args.files, args.verify)
            print("Done; claims released and handoff posted.")
        elif args.command == "takeover":
            gt.takeover(args.target)
            print("Stale claims released.")
        elif args.command == "heartbeat":
            gt.heartbeat()
        elif args.command == "archive":
            gt.mutate(lambda editor: None, create=False)
            print("Archive maintenance complete.")
        return 0
    except (ConflictError, ValueError, FileNotFoundError) as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
