import json
import os
import shlex
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from library import Invalid, Library
from transfer import export_notes, import_notes

SID = "00000000-0000-4000-8000-00000000000a"
OTHER = "00000000-0000-4000-8000-00000000000b"
PRIVATE = "private message or tool output"


class HarnessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"CODEX_SQLITE_HOME": "", "CODEX_HOME": "", "GEMINI_CLI_HOME": "", "CLAUDE_CONFIG_DIR": ""})
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(tmp.name)
        self.project = str(self.root / "a project's code")
        Path(self.project).mkdir()
        self.roots = {k: self.root / k for k in ("claude", "codex", "gemini")}
        self.desk = Library(self.root / "desk", self.root / "opencode.db", harness_roots=self.roots)
        self.desk.executables = {}

    def write(self, path, data):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(data)

    def sessions(self):
        snap = self.desk.snapshot()
        self.assertNotIn(PRIVATE, repr(snap))
        self.assertFalse(snap["sourceIssues"])
        return {row["id"]: row for row in snap["sessions"]}

    def test_four_sources_same_uuid_and_portable_notes(self):
        folder = self.roots["claude"] / "projects" / "work"
        self.write(folder / (SID + ".jsonl"), '\n'.join(map(json.dumps, [
            {"type": "user", "cwd": self.project, "message": {"content": PRIVATE}},
            {"type": "custom-title", "customTitle": "Claude title"},
        ])))
        with closing(sqlite3.connect(self.desk.default)) as db:
            db.execute("CREATE TABLE session(id,title,directory)")
            db.execute("INSERT INTO session VALUES ('ses_test','OpenCode title','/work')")
            db.commit()
        codex = self.roots["codex"]
        self.write(codex / "session_index.jsonl", json.dumps({"id": SID, "thread_name": "Renamed thread"}))
        with closing(sqlite3.connect(codex / "state_5.sqlite")) as db:
            db.execute("CREATE TABLE threads(id,title,cwd,updated_at,archived,source,first_user_message)")
            db.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?)",
                           [(SID, "Initial title", self.project, 1700000000, 0, "cli", PRIVATE),
                            (OTHER, "Child", "/work", 1700000000, 0, '{"subagent":{}}', PRIVATE)])
            db.commit()
        project = self.roots["gemini"] / "tmp" / "work"
        self.write(project / ".project_root", self.project)
        self.write(project / "chats" / "session-example.jsonl", '\n'.join(map(json.dumps, [
            {"sessionId": SID, "startTime": "2025-01-01T10:00:00Z", "kind": "main"},
            {"type": "user", "content": PRIVATE},
            {"$set": {"summary": "Gemini title", "lastUpdated": "2025-01-01T10:00:01Z", "memoryScratchpad": PRIVATE}},
        ])))
        self.desk.import_rows([{"id": SID.upper(), "harness": "codex", "title": "Manual title"}])
        rows = self.sessions()
        self.assertEqual({r["harness"] for r in rows.values()}, {"opencode", "claude", "codex", "gemini"})
        self.assertEqual(len(rows), 4)
        for harness, title in (("claude", "Claude title"), ("codex", "Renamed thread"), ("gemini", "Gemini title")):
            key = harness + ":" + SID
            row = rows[key]
            self.assertEqual((row["directory"], row["title"], row["live"]), (self.project, title, True))
            self.assertEqual(shlex.split(self.desk.resume(key)), ["codex", "resume", "--cd", self.project, SID] if harness == "codex"
                             else ["cd", self.project, "&&", harness, "--resume", SID])
        self.desk.save_card("claude:" + SID, {"pinned": True, "stage": "archive", "note": "Follow up"})
        cid = self.desk.save_collection({"session": "claude:" + SID, "name": "Weekend", "color": "teal"})
        rows = self.sessions()
        self.assertEqual((rows["claude:" + SID]["stage"], rows["claude:" + SID]["collection"]), ("archive", cid))
        self.assertFalse(rows["codex:" + SID]["note"])
        backup = export_notes(self.desk)
        other = Library(self.root / "other", self.root / "none", harness_roots=self.roots)
        import_notes(other, backup)
        imported = {s["harness"]: s for s in other.snapshot()["sessions"]}
        self.assertEqual(imported["claude"]["note"], "Follow up")
        self.assertFalse(imported["gemini"]["note"])
        self.assertNotIn(self.project, repr(backup))

    def test_legacy_sources_and_unavailable_project(self):
        folder = self.roots["claude"] / "projects" / "work"
        self.write(folder / "sessions-index.json", json.dumps({"originalPath": self.project, "entries": [
            {"sessionId": SID, "summary": "Index title", "firstPrompt": PRIVATE},
            {"sessionId": OTHER, "isSidechain": True}]}))
        root = self.roots["gemini"]
        self.write(root / "projects.json", json.dumps({"projects": {self.project: "work"}}))
        self.write(root / "tmp/work/chats/session-legacy.json", json.dumps({"sessionId": SID,
                   "messages": [{"content": PRIVATE * 20000}], "summary": "Legacy"}))
        croot = self.roots["codex"]
        path = croot / "archived_sessions" / ("rollout-old-" + SID + ".jsonl")
        self.write(path, json.dumps({"type": "session_meta", "payload": {"id": SID, "cwd": self.project}}) + "\n" + PRIVATE)
        rows = self.sessions()
        self.assertEqual(rows["codex:" + SID]["stage"], "archive")
        self.assertEqual(rows["gemini:" + SID]["title"], "Legacy")
        self.assertEqual(rows["gemini:" + SID]["directory"], self.project)
        self.assertEqual(rows["claude:" + SID]["title"], "Index title")
        self.assertEqual(len(rows), 3)
        (root / "projects.json").unlink()
        with patch("library.sys.platform", "darwin"):
            self.desk.executables = {"gemini": "/usr/bin/true"}
            self.assertFalse(self.sessions()["gemini:" + SID]["canLaunch"])
            with self.assertRaises(Invalid):
                self.desk.resume("gemini:" + SID, launch=True)

    def test_launch_and_updated_journal(self):
        path = self.roots["claude"] / "projects/work" / (SID + ".jsonl")
        self.write(path, json.dumps({"type": "user", "cwd": self.project, "content": PRIVATE}) + "\n")
        key = "claude:" + SID
        self.assertIn(SID[:8], self.sessions()[key]["title"])
        with path.open("a") as f:
            f.write(json.dumps({"type": "ai-title", "aiTitle": "New title"}) + "\n")
        self.assertEqual(self.sessions()[key]["title"], "New title")
        self.desk.executables["claude"] = "/usr/bin/true"
        def inspect(argv, **kwargs):
            script = Path(argv[-1])
            self.addCleanup(script.unlink, missing_ok=True)
            lines = script.read_text().splitlines()
            self.assertEqual(shlex.split(lines[-2]), ["cd", self.project, "||", "exit", "1"])
            self.assertEqual(shlex.split(lines[-1]), ["exec", "/usr/bin/env", "CLAUDE_CONFIG_DIR=" + str(self.roots["claude"]),
                                                     "/usr/bin/true", "--resume", SID])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.roots["claude"])}), patch("library.sys.platform", "darwin"), patch("library.subprocess.run", side_effect=inspect) as run:
            self.desk.resume(key, launch=True)
            run.assert_called_once()

    def test_partial_store_failure_and_strict_ids(self):
        self.write(self.roots["codex"] / "state_5.sqlite", "invalid")
        self.desk.import_rows([{"harness": "claude", "id": SID, "title": "Imported"}])
        for row in ({"harness": "codex", "id": "claude:" + SID}, {"harness": [], "id": SID},
                    {"harness": "gemini", "id": "--help"}, {"harness": "opencode", "id": SID}):
            with self.assertRaises(Invalid):
                self.desk.import_rows([row])
        snap = self.desk.snapshot()
        self.assertEqual(len(snap["sourceIssues"]), 1)
        self.assertEqual(snap["sessions"][0]["harness"], "claude")
        self.assertFalse(snap["sessions"][0]["canLaunch"])
