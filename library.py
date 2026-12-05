"""Local harness metadata reader and Switchyard's private organizer database."""
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from harnesses import HOME_VARS, LABELS, OPEN_ID, READERS, UUID, owner

ROOT = Path(__file__).resolve().parent
STAGES = ("inbox", "working", "parked", "archive")
COLORS = ("teal", "blue", "amber", "berry", "violet", "moss")
SESSION_ID = OPEN_ID


class Invalid(ValueError):
    pass


def session_link(raw):
    url = string(raw, 4096, "session URL")
    # Match the entire authority and route. Only store the local session path.
    match = re.fullmatch(
        r"(https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?"
        r"/(?:server/)?[A-Za-z0-9_=-]+/session/(ses_[A-Za-z0-9_-]{1,160}))/?", url)
    if not match:
        raise Invalid("Paste a local OpenCode session URL ending in /session/ses_… without query parameters.")
    try:
        port = urlsplit(url).port
        if port == 0:
            raise ValueError
    except ValueError as exc:
        raise Invalid("Check the port in the session URL.") from exc
    return match.groups()


def string(value, limit, label, empty=False):
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise Invalid(f"Check the {label} (maximum {limit} characters).")
    value = value.strip()
    if not empty and not value:
        raise Invalid(f"Enter a {label}.")
    return value


def timestamp(value):
    if isinstance(value, (int, float)) and 0 < value < 8640000000000000:
        return int(value)
    return 0


def session_record(row, *, opencode_only=False):
    sid = row.get("id")
    harness = owner(sid)
    if not harness or (opencode_only and harness != "opencode"):
        raise Invalid("Invalid session ID for this harness.")
    directory = string(row.get("directory") or "", 4096, "directory", empty=True)
    if any(ord(char) < 32 for char in directory):
        raise Invalid("A project directory contains a control character.")
    busy, idle = timestamp(row.get("busy")), timestamp(row.get("idle"))
    activity = None
    if busy and busy > idle:
        activity = "running"
    elif idle:
        activity = row.get("outcome") if row.get("outcome") in ("succeeded", "failed", "interrupted") else "idle"
    files = row.get("files")
    return {
        "id": sid, "harness": harness, "title": string(row.get("title") or "Untitled session", 4096, "title"),
        "directory": directory, "updated": timestamp(row.get("updated")),
        "agent": string(row.get("agent") or "", 256, "agent", empty=True),
        "parent": row.get("parent") if isinstance(row.get("parent"), str) else "",
        "archived": bool(row.get("archived")),
        "activity": activity,
        "files": files if type(files) is int and files >= 0 else None,
        "lastActivity": max(busy, idle, timestamp(row.get("updated"))),
    }


def read_source(path):
    # mode=ro sees committed updates in the writer's WAL. immutable=1 would miss them.
    if not path.is_file():
        raise Invalid("Database not found. Check the file path on this machine.")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            table = next((t for t in ("session_v2", "session") if t in tables), None)
            if not table:
                raise Invalid("This database has no OpenCode session table.")
            columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            if not {"id", "title", "directory"}.issubset(columns):
                raise Invalid("The session table is missing its ID, title, or directory.")
            fields = {"id": "id", "title": "title", "directory": "directory", "updated": "time_updated",
                      "agent": "agent", "parent": "parent_id", "archived": "time_archived",
                      "busy": "time_busy", "idle": "time_idle", "outcome": "idle_outcome", "files": "summary_files"}
            projection = ", ".join(f'{column if column in columns else "NULL"} AS "{key}"'
                                   for key, column in fields.items())
            db.row_factory = sqlite3.Row
            return [session_record(dict(row), opencode_only=True) for row in db.execute(f"SELECT {projection} FROM {table}")]
    except sqlite3.Error as exc:
        raise Invalid("Could not read the OpenCode database. Check its path and permissions, then refresh.") from exc


def default_source():
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"
    return (data / os.environ.get("OPENCODE_DB", "opencode.db")).expanduser().absolute()


def find_cli(configured):
    if configured:
        path = Path(configured).expanduser().absolute()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise Invalid("--cli must point to an executable file.")
        return str(path)
    local = ROOT.parent / "opencode/opencode-dev"
    return shutil.which("opencode") or (str(local) if local.is_file() and os.access(local, os.X_OK) else None)


class Library:
    def __init__(self, state, source=None, cli=None, *, harness_roots=None):
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = state / "desk.sqlite"
        self.default = Path(source).expanduser().absolute() if source else default_source()
        self.cli = find_cli(cli)
        self.roots = dict(harness_roots or {})
        self.executables = {name: shutil.which(name) for name in self.roots}
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS collection (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, color TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS card (
                    id TEXT PRIMARY KEY, stage TEXT, collection TEXT REFERENCES collection(id) ON DELETE SET NULL,
                    pinned INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS imported (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, directory TEXT NOT NULL, updated INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS linked (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL);
            """)
            if not db.execute("SELECT 1 FROM setting WHERE key='initialized'").fetchone():
                db.executemany("INSERT OR IGNORE INTO collection VALUES (?,?,?)",
                               [("development", "Development", "teal"), ("research", "Research", "violet"),
                                ("review", "Review", "amber")])
                db.execute("INSERT OR IGNORE INTO setting VALUES ('initialized','1')")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.file, timeout=5)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def snapshot(self):
        with self.connection() as db:
            saved = db.execute("SELECT value FROM setting WHERE key='source'").fetchone()
            path = Path(saved[0]) if saved else self.default
            links = {r["id"]: dict(r) for r in db.execute("SELECT * FROM linked")}
            sessions = {sid: {**session_record(r), "live": False} for sid, r in links.items()}
            sessions.update({r["id"]: {**session_record(dict(r)), "live": False}
                             for r in db.execute("SELECT * FROM imported")})
            metadata = {r["id"]: dict(r) for r in db.execute("SELECT * FROM card")}
            collections = [dict(r) for r in db.execute("SELECT * FROM collection ORDER BY name COLLATE NOCASE")]
        status, problem = "connected", ""
        try:
            sessions.update({s["id"]: {**s, "live": True} for s in read_source(path)})
        except (OSError, Invalid) as exc:
            status = "missing" if not path.exists() else "error"
            problem = str(exc)
        source_issues = []
        for harness, root in self.roots.items():
            try:
                for native in READERS[harness](root):
                    row = session_record(native)
                    previous = sessions.get(row["id"], {})
                    row["directory"] = row["directory"] or previous.get("directory", "")
                    sessions[row["id"]] = {**row, "live": True}
            except (OSError, sqlite3.Error, Invalid):
                source_issues.append(f"Could not read the local {LABELS[harness]} session store.")
        for s in sessions.values():
            harness = s["harness"]
            executable = self.cli if harness == "opencode" else self.executables.get(harness)
            has_project = bool(s["directory"]) or harness in ("opencode", "codex")
            s["canChat"] = bool(s["live"] and executable and has_project)
            s["canLaunch"] = sys.platform == "darwin" and s["canChat"]
            card = metadata.get(s["id"], {})
            s.update(url=links.get(s["id"], {}).get("url"), stage=card.get("stage") or ("archive" if s["archived"] else "inbox"),
                     collection=card.get("collection"), pinned=bool(card.get("pinned")), note=card.get("note", ""))
        return {"sessions": list(sessions.values()), "collections": collections,
                "sourceIssues": source_issues,
                "source": {"path": str(path), "status": status, "problem": problem},
                "terminal": sys.platform == "darwin" and bool(self.cli)}

    def link(self, raw, title):
        url, sid = session_link(raw)
        name = string(title, 4096, "session title")
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO linked VALUES (?,?,?)", (sid, name, url))

    def connect(self, raw):
        value = string(raw, 4096, "database path", empty=True)
        if value:
            path = Path(value).expanduser()
            if not path.is_absolute():
                raise Invalid("Enter an absolute path or one beginning with ~/.")
            read_source(path)
        with self.connection() as db:
            if value:
                db.execute("INSERT OR REPLACE INTO setting VALUES ('source',?)", (str(path),))
            else:
                db.execute("DELETE FROM setting WHERE key='source'")

    def import_rows(self, rows):
        if not isinstance(rows, list) or not rows or len(rows) > 20000:
            raise Invalid("Choose a nonempty JSON session list with at most 20,000 rows.")
        records = []
        for row in rows:
            if not isinstance(row, dict):
                raise Invalid("The file must contain a list of session records.")
            harness, raw_id = row.get("harness"), row.get("id")
            if harness is not None:
                if not isinstance(harness, str) or harness not in LABELS or not isinstance(raw_id, str):
                    raise Invalid("Choose a supported harness and enter its session ID.")
                if harness != "opencode" and UUID.fullmatch(raw_id):
                    row = {**row, "id": harness + ":" + raw_id.lower()}
                if owner(row["id"]) != harness:
                    raise Invalid("The session ID does not match the selected harness.")
            s = session_record(row)
            records.append((s["id"], s["title"], s["directory"], s["updated"]))
        with self.connection() as db:
            db.executemany("""INSERT INTO imported VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                title=excluded.title, directory=excluded.directory, updated=excluded.updated
                WHERE excluded.updated >= imported.updated""", records)
        return len({r[0] for r in records})

    def save_card(self, sid, changes):
        if not owner(sid):
            raise Invalid("Invalid session ID.")
        if not isinstance(changes, dict) or not changes or changes.keys() - {"stage", "collection", "pinned", "note"}:
            raise Invalid("Unknown card field.")
        if "stage" in changes and changes["stage"] not in STAGES:
            raise Invalid("Choose an existing lane.")
        if "pinned" in changes and not isinstance(changes["pinned"], bool):
            raise Invalid("Invalid pin value.")
        if "note" in changes:
            changes["note"] = string(changes["note"], 4000, "next step", empty=True)
        with self.connection() as db:
            if "collection" in changes and changes["collection"] is not None:
                if not isinstance(changes["collection"], str) or not db.execute(
                    "SELECT 1 FROM collection WHERE id=?", (changes["collection"],)
                ).fetchone():
                    raise Invalid("Choose an existing collection.")
            db.execute("INSERT OR IGNORE INTO card(id) VALUES (?)", (sid,))
            fields = ", ".join(f"{key}=?" for key in changes)
            db.execute(f"UPDATE card SET {fields} WHERE id=?", (*changes.values(), sid))

    def save_collection(self, data):
        name = string(data.get("name"), 48, "collection name")
        color = data.get("color")
        if color not in COLORS:
            raise Invalid("Choose a collection color.")
        cid = data.get("id")
        sid = data.get("session")
        if sid is not None and not owner(sid):
            raise Invalid("Invalid session ID.")
        with self.connection() as db:
            try:
                if cid is None:
                    cid = uuid.uuid4().hex
                    db.execute("INSERT INTO collection VALUES (?,?,?)", (cid, name, color))
                elif not isinstance(cid, str) or not db.execute(
                    "UPDATE collection SET name=?,color=? WHERE id=?", (name, color, cid)
                ).rowcount:
                    raise Invalid("Collection no longer exists.")
            except sqlite3.IntegrityError as exc:
                raise Invalid("A category already has that name.") from exc
            if sid is not None:
                db.execute("""INSERT INTO card(id, collection) VALUES (?, ?)
                    ON CONFLICT(id) DO UPDATE SET collection=excluded.collection""", (sid, cid))
        return cid

    def resume_target(self, sid):
        if not owner(sid):
            raise Invalid("Invalid session ID.")
        data = self.snapshot()
        s = next((s for s in data["sessions"] if s["id"] == sid), None)
        if not s:
            raise Invalid("This session is no longer listed. Refresh the desk.")
        cwd = s["directory"]
        if cwd and not os.path.isabs(cwd):
            raise Invalid("Resuming here requires an absolute project directory.")
        harness = s["harness"]
        change_dir = ""
        if harness == "opencode":
            args = [self.cli or "opencode"] if s["live"] else ["opencode"]
            if cwd:
                args.append(cwd)
            args += ["--session", sid]
            if s["live"]:
                args = ["/usr/bin/env", "OPENCODE_DB=" + data["source"]["path"], *args]
        else:
            executable = (self.executables.get(harness) if s["live"] else None) or harness
            raw_id = sid.split(":", 1)[1]
            if harness == "codex":
                args = [executable, "resume", *(["--cd", cwd] if cwd else []), raw_id]
            else:
                args = [executable, "--resume", raw_id]
                change_dir = cwd
            if s["live"]:
                # macOS Terminal starts a separate shell. Carry store overrides across.
                keys = [HOME_VARS[harness]]
                if harness == "codex":
                    keys.append("CODEX_SQLITE_HOME")
                env = [key + "=" + os.environ[key] for key in keys if os.environ.get(key)]
                if env:
                    args = ["/usr/bin/env", *env, *args]
        return s, args, change_dir

    def chat_target(self, sid):
        session, args, _ = self.resume_target(sid)
        if not session["canChat"]:
            raise Invalid("This conversation needs its local harness and session files.")
        cwd = session["directory"] or None
        if cwd and not Path(cwd).is_dir():
            raise Invalid("The original project directory is unavailable on this machine.")
        return args, cwd

    def resume(self, sid, launch=False):
        s, args, change_dir = self.resume_target(sid)
        invocation = shlex.join(args)
        command = ("cd " + shlex.quote(change_dir) + " && " if change_dir else "") + invocation
        if launch:
            if not s["canLaunch"]:
                raise Invalid("Copy the command and run it in the terminal that owns this session.")
            if s["directory"] and not Path(s["directory"]).is_dir():
                raise Invalid("The original project directory is unavailable on this machine.")
            # Launch a private file as an argument. Never type session data into an interactive terminal.
            with tempfile.NamedTemporaryFile(mode="w", prefix="switchyard-", suffix=".command", delete=False) as f:
                f.write('#!/bin/sh\n/bin/rm -f "$0"\n')
                if change_dir:
                    f.write("cd " + shlex.quote(change_dir) + " || exit 1\n")
                f.write("exec " + invocation + "\n")
            script = Path(f.name)
            try:
                script.chmod(0o700)
                subprocess.run(["/usr/bin/open", "-a", "Terminal", str(script)], check=True,
                               timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as exc:
                script.unlink(missing_ok=True)
                raise Invalid("Terminal could not open. Use Copy resume command instead.") from exc
        return command
