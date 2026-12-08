#!/usr/bin/env python3
"""Compact local shared memory store (~/.local/state/dms-agent/MEMORY.md, 0600).

Injected into every provider's system prompt regardless of working directory so
providers isolated from global CLAUDE.md/AGENTS.md (e.g. agy, qoder, kimi, ollama)
still remember the user's key facts and paths.

CLI:
  memory_store.py read              print bounded prompt-ready text
  memory_store.py remember <text>   append a deduplicated bullet (returns JSON)
  memory_store.py forget <query>    remove bullets by substring or #index (returns JSON)
  memory_store.py status            print JSON metadata and bullet entries
  memory_store.py clear             clear all remembered bullets (returns JSON)
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import re
import sys
import tempfile
from typing import Any, Optional

MAX_LINES = 200
MAX_BYTES = 16384
DEFAULT_HEADER = "# Local Memory (shared across Jarvis providers)"
BULLET_RE = re.compile(r"^\s*-\s+(?:\[\d{4}-\d{2}-\d{2}\]\s+)?(.*)$")


def memory_path() -> str:
    override = os.environ.get("DMS_AGENT_MEMORY_PATH")
    if override:
        return os.path.expanduser(override)
    state_home = os.path.expanduser(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
    return os.path.join(state_home, "dms-agent", "MEMORY.md")


def _normalize_fact(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip())


def _canonical_key(text: str) -> str:
    return _normalize_fact(text).casefold()


def _extract_bullet_body(line: str) -> Optional[str]:
    m = BULLET_RE.match(line)
    if not m:
        return None
    return _normalize_fact(m.group(1))


def _read_lines(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except FileNotFoundError:
        return []


def _write_lines_atomic(path: str, lines: list[str]) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    lock_path = path + ".lock"
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(lock_fd, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".memory-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            content = "\n".join(lines).rstrip("\n") + ("\n" if lines else "")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def _trim_lines_preserving_header(lines: list[str], max_lines: int) -> list[str]:
    out = list(lines)
    while len(out) > max_lines:
        # Prefer dropping the oldest bullet line so headers and manual notes survive.
        dropped = False
        for idx, line in enumerate(out):
            if _extract_bullet_body(line) is not None:
                out.pop(idx)
                dropped = True
                break
        if not dropped:
            out.pop(0)
    return out


def load_for_prompt() -> str:
    """Return bounded MEMORY.md text ready for system-prompt injection."""
    lines = _read_lines(memory_path())
    if not lines:
        return ""
    capped_lines = lines[:MAX_LINES]
    kept: list[str] = []
    used_bytes = 0
    for line in capped_lines:
        raw = (line + "\n").encode("utf-8")
        if used_bytes + len(raw) > MAX_BYTES:
            if not kept:
                # Single huge line: hard-trim by bytes cleanly on UTF-8 boundary.
                raw_trim = line.encode("utf-8")[:MAX_BYTES].decode("utf-8", errors="ignore")
                if raw_trim:
                    kept.append(raw_trim)
            break
        kept.append(line)
        used_bytes += len(raw)
    return "\n".join(kept).strip()


def status() -> dict[str, Any]:
    path = memory_path()
    exists = os.path.isfile(path)
    lines = _read_lines(path) if exists else []
    entries = []
    for line in lines:
        body = _extract_bullet_body(line)
        if body is not None:
            entries.append({"line": line, "text": body})
    raw_bytes = os.path.getsize(path) if exists else 0
    return {
        "path": path,
        "exists": exists,
        "lines": len(lines),
        "max_lines": MAX_LINES,
        "bytes": raw_bytes,
        "entries": entries,
        "content": "\n".join(lines).strip(),
    }


def remember(text: str) -> dict[str, Any]:
    fact = _normalize_fact(text)
    if not fact:
        return {"added": False, "duplicate": False, "error": "empty fact", "path": memory_path()}

    path = memory_path()
    lines = _read_lines(path)
    if not lines:
        lines = [DEFAULT_HEADER, ""]

    key = _canonical_key(fact)
    for line in lines:
        body = _extract_bullet_body(line)
        if body is not None and _canonical_key(body) == key:
            return {"added": False, "duplicate": True, "fact": fact, "path": path}

    today = datetime.date.today().isoformat()
    bullet = f"- [{today}] {fact}"
    lines.append(bullet)
    lines = _trim_lines_preserving_header(lines, MAX_LINES)
    _write_lines_atomic(path, lines)
    return {"added": True, "duplicate": False, "fact": fact, "line": bullet, "lines": len(lines), "path": path}


def forget(query: str) -> dict[str, Any]:
    q = _normalize_fact(query)
    path = memory_path()
    if not q or not os.path.isfile(path):
        return {"removed": [], "remaining": len(_read_lines(path)), "path": path}

    lines = _read_lines(path)
    bullet_indices = [i for i, ln in enumerate(lines) if _extract_bullet_body(ln) is not None]
    to_drop: set[int] = set()

    idx_match = re.fullmatch(r"#?(\d+)", q)
    if idx_match:
        pos = int(idx_match.group(1))
        if 1 <= pos <= len(bullet_indices):
            to_drop.add(bullet_indices[pos - 1])
    else:
        q_low = q.casefold()
        for i in bullet_indices:
            if q_low in lines[i].casefold():
                to_drop.add(i)

    removed = [lines[i] for i in sorted(to_drop)]
    if removed:
        kept = [ln for i, ln in enumerate(lines) if i not in to_drop]
        _write_lines_atomic(path, kept)
        lines = kept

    return {"removed": removed, "remaining": len(lines), "path": path}


def clear_entries() -> dict[str, Any]:
    path = memory_path()
    if not os.path.isfile(path):
        return {"removed": 0, "path": path}
    lines = _read_lines(path)
    kept = [ln for ln in lines if _extract_bullet_body(ln) is None]
    removed = len(lines) - len(kept)
    _write_lines_atomic(path, kept)
    return {"removed": removed, "path": path}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="memory_store.py")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("read", help="Print prompt-ready MEMORY.md contents")
    sub.add_parser("status", help="Print JSON memory metadata and entries")
    sub.add_parser("clear", help="Remove all remembered bullets")

    p_rem = sub.add_parser("remember", help="Append a remembered fact")
    p_rem.add_argument("text", nargs="+")

    p_fgt = sub.add_parser("forget", help="Remove matching bullets by substring or #index")
    p_fgt.add_argument("query", nargs="+")

    args = parser.parse_args(argv)
    if args.cmd == "read":
        text = load_for_prompt()
        if text:
            sys.stdout.write(text + "\n")
        return 0
    if args.cmd == "status":
        print(json.dumps(status(), ensure_ascii=False))
        return 0
    if args.cmd == "remember":
        res = remember(" ".join(args.text))
        print(json.dumps(res, ensure_ascii=False))
        return 0 if not res.get("error") else 1
    if args.cmd == "forget":
        res = forget(" ".join(args.query))
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.cmd == "clear":
        print(json.dumps(clear_entries(), ensure_ascii=False))
        return 0

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
