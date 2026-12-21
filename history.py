"""Read original conversation text on demand, without copying it into the organizer."""
import os
import sqlite3
from collections import deque
from contextlib import closing
from pathlib import Path

from harnesses import json_object, journal, short_lines

MESSAGE_LIMIT = 150
TEXT_LIMIT = 100_000
TOTAL_LIMIT = 1_000_000


def text_content(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""
    return "\n".join(part if isinstance(part, str) else part["text"]
                     for part in value
                     if isinstance(part, str) or (isinstance(part, dict)
                        and part.get("type", "text") in ("text", "input_text", "output_text")
                        and isinstance(part.get("text"), str)))


def append(messages, role, text, key=None):
    if role in ("user", "assistant") and isinstance(text, str) and text.strip():
        messages.append({"role": role, "text": text[:TEXT_LIMIT], "id": str(key or len(messages))})


def opencode_message(message, messages):
    if not isinstance(message, dict):
        return
    info = message.get("info")
    if isinstance(info, dict):
        append(messages, info.get("role"), text_content(message.get("parts")), info.get("id"))
    else:
        role = message.get("type")
        content = message.get("text") if role == "user" else text_content(message.get("content"))
        append(messages, role, content, message.get("id"))


def opencode_history(path, sid):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        messages = deque(maxlen=MESSAGE_LIMIT)
        if "session_message" in tables:
            fields = {r[1] for r in db.execute("PRAGMA table_info(session_message)")}
            order = "seq" if "seq" in fields else "time_created"
            rows = db.execute(f"SELECT id,type,data FROM session_message WHERE session_id=? AND type IN ('user','assistant') ORDER BY {order} DESC,id DESC LIMIT ?", (sid, MESSAGE_LIMIT)).fetchall()
            for mid, role, raw in reversed(rows):
                item = json_object(raw)
                if role == "assistant" and "session_part" in tables and not item.get("content"):
                    item["content"] = [json_object(raw) for (raw,) in db.execute(
                        "SELECT data FROM session_part WHERE session_id=? AND message_id=? AND type='text' ORDER BY ordinal", (sid, mid))]
                opencode_message({**item, "id": mid, "type": role}, messages)
        elif {"message", "part"}.issubset(tables):
            rows = db.execute("SELECT id,data FROM message WHERE session_id=? ORDER BY time_created DESC,id DESC LIMIT ?", (sid, MESSAGE_LIMIT)).fetchall()
            for mid, raw in reversed(rows):
                item = json_object(raw)
                parts = [json_object(raw) for (raw,) in db.execute(
                    "SELECT data FROM part WHERE session_id=? AND message_id=? ORDER BY time_created,id", (sid, mid))]
                opencode_message({"info": {**item, "id": mid}, "parts": parts}, messages)
        else:
            return None
        return list(messages)


def history_path(harness, root, sid):
    if root is None:
        return None
    if harness == "codex":
        dbroot = Path(os.environ.get("CODEX_SQLITE_HOME") or root).expanduser()
        databases = [(int(p.stem[6:]), p) for p in dbroot.glob("state_*.sqlite") if p.stem[6:].isdigit()]
        if databases:
            path = max(databases)[1].absolute()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
                if {"id", "rollout_path"}.issubset(columns):
                    row = db.execute("SELECT rollout_path FROM threads WHERE id=?", (sid,)).fetchone()
                    if row and isinstance(row[0], str):
                        candidate = Path(row[0])
                        if candidate.is_file() and candidate.name.startswith("rollout-") and candidate.name.endswith("-" + sid + ".jsonl"):
                            return candidate
        for folder in ("sessions", "archived_sessions"):
            match = next((root / folder).rglob("rollout-*-" + sid + ".jsonl"), None)
            if match:
                return match
    elif harness == "claude":
        return next((root / "projects").glob("*/" + sid + ".jsonl"), None)
    elif harness == "gemini":
        for candidate in (root / "tmp").glob("*/chats/session-*"):
            if candidate.suffix in (".json", ".jsonl") and journal(candidate, harness)[0].get("sessionId") == sid:
                return candidate
    return None


def gemini_messages(path):
    rows = {}
    with path.open("rb") as f:
        if path.suffix == ".json":
            raw = f.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                return []
            messages = json_object(raw).get("messages", [])
            return messages if isinstance(messages, list) else []
        for line in short_lines(f, limit=1024 * 1024):
            item = json_object(line)
            update = item.get("$set")
            if isinstance(update, dict) and isinstance(update.get("messages"), list):
                rows = {m["id"]: m for m in update["messages"] if isinstance(m, dict) and isinstance(m.get("id"), str)}
            if isinstance(item.get("id"), str) and item.get("type") in ("user", "gemini"):
                rows[item["id"]] = item
            # Keep the most recent records even for long conversations.
            if len(rows) > MESSAGE_LIMIT * 2:
                rows.pop(next(iter(rows)))
    return list(rows.values())


def log_history(harness, path):
    messages = deque(maxlen=MESSAGE_LIMIT)
    if harness == "gemini":
        for item in gemini_messages(path):
            if isinstance(item, dict):
                role = "assistant" if item.get("type") == "gemini" else item.get("type")
                append(messages, role, text_content(item.get("content")), item.get("id"))
    else:
        with path.open("rb") as f:
            for line in short_lines(f, limit=1024 * 1024):
                item = json_object(line)
                if harness == "claude" and item.get("type") in ("user", "assistant") and not item.get("isSidechain"):
                    message = item.get("message")
                    if isinstance(message, dict):
                        append(messages, item["type"], text_content(message.get("content")), item.get("uuid"))
                elif harness == "codex" and item.get("type") == "response_item":
                    message = item.get("payload")
                    if isinstance(message, dict) and message.get("type") == "message":
                        value = text_content(message.get("content"))
                        # Codex stores project instructions as synthetic user messages.
                        if value.startswith(("<environment_context>", "# AGENTS.md instructions", "<user_instructions>")):
                            continue
                        append(messages, message.get("role"), value, message.get("id"))
    return list(messages)


def bounded(messages):
    result = []
    count = 0
    for message in reversed(messages[-MESSAGE_LIMIT:]):
        count += len(message["text"])
        if count > TOTAL_LIMIT:
            break
        result.append(message)
    return result[::-1]
