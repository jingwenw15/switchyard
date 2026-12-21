"""Read local CLI session metadata. Never start a harness during discovery."""
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path

LABELS = {"opencode": "OpenCode", "claude": "Claude Code", "codex": "Codex CLI", "gemini": "Gemini CLI"}
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
OPEN_ID = re.compile(r"ses_[A-Za-z0-9_-]{1,160}")
HOME_VARS = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "gemini": "GEMINI_CLI_HOME"}
WINDOW = 64 * 1024


def default_roots():
    home = Path.home()
    return {
        "claude": Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser(),
        "codex": Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser(),
        "gemini": Path(os.environ.get("GEMINI_CLI_HOME") or home).expanduser() / ".gemini",
    }


def owner(key):
    if isinstance(key, str):
        if OPEN_ID.fullmatch(key):
            return "opencode"
        name, _, sid = key.partition(":")
        if name in READERS and UUID.fullmatch(sid) and sid == sid.lower():
            return name
    return None


def clean(value, limit):
    if isinstance(value, str):
        return "".join(c if c.isprintable() else " " for c in value[:limit]).strip()
    return ""


def directory(value):
    if isinstance(value, str) and len(value) <= 4096 and value.startswith("/") and all(c.isprintable() for c in value):
        return value
    return ""


def millis(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError, OSError):
            return 0
    if type(value) in (int, float) and 0 < value < 8640000000000000:
        return int(value * 1000 if value < 100000000000 else value)
    return 0


def record(harness, sid, title, path, updated, archived=False):
    if not isinstance(sid, str) or not UUID.fullmatch(sid):
        return None
    return {"id": harness + ":" + sid.lower(), "title": clean(title, 240) or f"{LABELS[harness]} session {sid[:8]}",
            "directory": directory(path), "updated": millis(updated), "archived": bool(archived)}


def json_object(raw):
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (ValueError, UnicodeError, RecursionError):
        return {}


def index_file(path):
    try:
        with path.open("rb") as f:
            return json_object(f.read(16 * 1024 * 1024 + 1))
    except FileNotFoundError:
        return {}


def codex_rollouts(root, rows):
    # Older Codex versions can have rollout files without a SQLite thread index.
    for folder in ("sessions", "archived_sessions"):
        for path in (root / folder).rglob("rollout-*.jsonl"):
            try:
                with path.open("rb") as f:
                    header = json_object(f.readline(WINDOW))
                mtime = path.stat().st_mtime
            except FileNotFoundError:
                continue
            meta = header.get("payload")
            if header.get("type") != "session_meta" or not isinstance(meta, dict):
                continue
            sid = meta.get("id")
            if not isinstance(sid, str) or not UUID.fullmatch(sid):
                continue
            key = "codex:" + sid.lower()
            source = meta.get("source")
            if source in ("exec", "subagent", "review") or (isinstance(source, dict) and "subagent" in source):
                rows.pop(key, None)
                continue
            indexed = rows.get(key, {})
            rows[key] = record("codex", sid, indexed.get("title"), meta.get("cwd"),
                               max(indexed.get("updated", 0), millis(mtime)), folder == "archived_sessions")


def codex(root):
    rows = {}
    index = root / "session_index.jsonl"
    if index.is_file():
        with index.open("rb") as f:
            for raw in f:
                item = json_object(raw)
                row = record("codex", item.get("id"), item.get("thread_name"), "", item.get("updated_at"))
                if row and clean(item.get("thread_name"), 240):
                    rows[row["id"]] = row
    dbroot = Path(os.environ.get("CODEX_SQLITE_HOME") or root).expanduser()
    databases = [(int(p.stem[6:]), p) for p in dbroot.glob("state_*.sqlite") if p.stem[6:].isdigit()]
    indexed_db = False
    if databases:
        path = max(databases)[1].absolute()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            if "id" in columns:
                indexed_db = True
                fields = ("id", "name", "title", "cwd", "updated_at_ms", "updated_at", "archived", "source")
                projection = ", ".join(k if k in columns else "NULL AS " + k for k in fields)
                for sid, name, title, cwd, ms, sec, archived, source in db.execute("SELECT " + projection + " FROM threads"):
                    if not isinstance(sid, str) or not UUID.fullmatch(sid):
                        continue
                    key = "codex:" + sid.lower()
                    if source in ("exec", "subagent", "review") or (isinstance(source, str) and '"subagent"' in source):
                        rows.pop(key, None)
                        continue
                    indexed = rows.get(key, {})
                    rows[key] = record("codex", sid, name or indexed.get("title") or title, cwd,
                                       ms or sec or indexed.get("updated"), archived)
    if not indexed_db:
        codex_rollouts(root, rows)
    return rows.values()


def short_lines(f, limit=WINDOW):
    # Bound allocation even for a multi-megabyte tool result on one line.
    while True:
        line = f.readline(limit)
        if not line:
            break
        if len(line) < limit or line.endswith(b"\n"):
            yield line
        else:
            while line and not line.endswith(b"\n"):
                line = f.readline(limit)


def gemini_fields(item):
    return {k: clean(item[k], 240) for k in ("sessionId", "summary", "lastUpdated", "kind")
            if isinstance(item.get(k), str)}


def legacy_gemini(f, size):
    raw = f.read(2 * WINDOW)
    if size <= len(raw):
        return gemini_fields(json_object(raw))
    # Older versions put 'messages' between the header and an optional summary.
    head = re.split(rb',\s*"messages"\s*:\s*\[', raw, maxsplit=1)[0]
    meta = gemini_fields(json_object(head + b"}"))
    f.seek(-WINDOW, os.SEEK_END)
    tail = f.read(WINDOW)
    for match in re.finditer(rb'\]\s*,\s*(?=")', tail):
        rest = json_object(b"{" + tail[match.end():])
        if rest:
            meta.update(gemini_fields(rest))
            break
    return meta


@lru_cache(maxsize=2048)
def log_metadata(path, harness, size, modified_ns):
    # Cache only metadata; an updated journal gets a fresh pass.
    meta = {}
    with path.open("rb") as f:
        if path.suffix == ".json":
            return legacy_gemini(f, size)
        for line in short_lines(f):
            if harness == "claude":
                if not (b'"customTitle"' in line or b'"aiTitle"' in line or b'"summary"' in line
                        or ("cwd" not in meta and b'"cwd"' in line) or re.search(rb'"isSidechain"\s*:\s*true', line)):
                    continue
                item = json_object(line)
                if "cwd" not in meta and directory(item.get("cwd")):
                    meta["cwd"] = item["cwd"]
                if item.get("isSidechain") is True:
                    meta["sidechain"] = True
                for kind, field in (("custom-title", "customTitle"), ("ai-title", "aiTitle"), ("summary", "summary")):
                    if item.get("type") == kind and isinstance(item.get(field), str):
                        meta[field] = clean(item[field], 240)
            elif b'"$set"' in line or b'"sessionId"' in line:
                item = json_object(line)
                update = item.get("$set", item)
                if isinstance(update, dict):
                    meta.update(gemini_fields(update))
    return meta


def journal(path, harness):
    try:
        stat = path.stat()
        return log_metadata(path, harness, stat.st_size, stat.st_mtime_ns), stat.st_mtime
    except FileNotFoundError:
        return {}, 0


def claude(root):
    rows = {}
    for project in (root / "projects").glob("*"):
        if not project.is_dir():
            continue
        index = index_file(project / "sessions-index.json")
        entries = index.get("entries")
        for item in entries if isinstance(entries, list) else []:
            if not isinstance(item, dict) or item.get("isSidechain"):
                continue
            row = record("claude", item.get("sessionId"), item.get("customTitle") or item.get("summary"),
                         item.get("projectPath") or index.get("originalPath"), item.get("modified") or item.get("created"))
            if row:
                rows[row["id"]] = row
        for path in project.glob("*.jsonl"):
            if not UUID.fullmatch(path.stem):
                continue
            meta, mtime = journal(path, "claude")
            key = "claude:" + path.stem.lower()
            if meta.get("sidechain"):
                rows.pop(key, None)
                continue
            indexed = rows.get(key, {})
            title = meta.get("customTitle") or meta.get("aiTitle") or meta.get("summary") or indexed.get("title")
            cwd = meta.get("cwd") or indexed.get("directory") or index.get("originalPath")
            rows[key] = record("claude", path.stem, title, cwd, max(millis(mtime), indexed.get("updated", 0)))
    return rows.values()


def gemini(root):
    registry = index_file(root / "projects.json").get("projects")
    paths = {}
    if isinstance(registry, dict):
        paths = {slug: name for name, slug in registry.items() if isinstance(slug, str) and directory(name)}
    rows = {}
    for chats in (root / "tmp").glob("*/chats"):
        cwd = paths.get(chats.parent.name, "")
        marker = chats.parent / ".project_root"
        if marker.is_file():
            with marker.open("rb") as f:
                cwd = directory(f.read(4097).decode(errors="replace").strip()) or cwd
        for path in chats.glob("session-*"):
            if path.suffix not in (".jsonl", ".json") or not path.is_file():
                continue
            meta, mtime = journal(path, "gemini")
            if meta.get("kind") == "subagent":
                continue
            row = record("gemini", meta.get("sessionId"), meta.get("summary"), cwd, meta.get("lastUpdated") or mtime)
            if row and (row["id"] not in rows or rows[row["id"]]["updated"] <= row["updated"]):
                rows[row["id"]] = row
    return rows.values()


READERS = {"claude": claude, "codex": codex, "gemini": gemini}
