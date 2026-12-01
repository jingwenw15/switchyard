import shlex
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from library import Invalid, Library, session_link


class DeskTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source.db"
        self.desk = Library(self.root / "desk", self.source)
        self.row = {"id": "ses_first", "title": "First", "directory": str(self.root), "updated": 11}

    def test_import_is_atomic_and_idempotent(self):
        with self.assertRaises(Invalid):
            self.desk.import_rows([self.row, {"id": "wrong"}])
        self.assertFalse(self.desk.snapshot()["sessions"])
        self.desk.import_rows([self.row])
        cid = self.desk.save_collection({"name": "Next release", "color": "teal"})
        self.desk.save_card("ses_first", {"stage": "parked", "collection": cid, "pinned": True, "note": "Next step"})
        self.desk.import_rows([{**self.row, "title": "Edited", "updated": 12}])
        self.desk.import_rows([self.row])
        desk = Library(self.root / "desk", self.source)
        [card] = desk.snapshot()["sessions"]
        self.assertEqual((card["title"], card["stage"], card["collection"], card["pinned"], card["note"]),
                         ("Edited", "parked", cid, True, "Next step"))
        with self.assertRaises(Invalid):
            desk.save_card("ses_first", {"collection": "missing"})
        self.assertEqual(desk.snapshot()["sessions"][0]["collection"], cid)

    def test_live_source_precedence_wal_and_metadata_only(self):
        self.desk.import_rows([self.row])
        self.desk.save_card("ses_first", {"note": "Pick up here"})
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE session(id, title, directory, time_updated)")
            db.execute("INSERT INTO session VALUES ('ses_first','Older schema','/old',100)")
            db.commit()
            self.assertEqual(self.desk.snapshot()["sessions"][0]["title"], "Older schema")
            db.execute("CREATE TABLE session_v2(id, title, directory, time_updated, time_archived, agent, parent_id)")
            db.execute("INSERT INTO session_v2 VALUES ('ses_first','New schema','/code',200,100,'plan','ses_parent')")
            db.execute("CREATE TABLE session_message(data)")
            db.execute("INSERT INTO session_message VALUES ('Private transcript sentinel')")
            db.commit()
            before = list(db.iterdump())
            snap = self.desk.snapshot()
            [card] = snap["sessions"]
            self.assertTrue(card["live"])
            self.assertEqual((card["title"], card["stage"], card["note"], card["agent"]),
                             ("New schema", "archive", "Pick up here", "plan"))
            self.assertNotIn("Private transcript sentinel", repr(snap))
            self.desk.save_card("ses_first", {"stage": "inbox"})
            self.assertEqual(before, list(db.iterdump()))

    def test_bad_source_does_not_replace_saved_path(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("CREATE TABLE session(id, title, directory)")
        desk = Library(self.root / "desk", self.root / "missing.db")
        desk.connect(str(self.source))
        with self.assertRaises(Invalid):
            desk.connect(str(self.root / "another.db"))
        self.assertEqual(desk.snapshot()["source"]["path"], str(self.source))
        self.assertFalse((self.root / "another.db").exists())

    def test_overview_reflects_the_most_recent_run(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("""CREATE TABLE session_v2(id, title, directory, time_updated, time_busy,
                          time_idle, idle_outcome, summary_files)""")
            db.execute("INSERT INTO session_v2 VALUES ('ses_a','Fix search','/code',90,200,100,'failed',3)")
            db.execute("INSERT INTO session_v2 VALUES ('ses_b','New session','/code',80,NULL,NULL,NULL,NULL)")
            db.commit()
            rows = {s["id"]: s for s in self.desk.snapshot()["sessions"]}
            self.assertEqual((rows["ses_a"]["activity"], rows["ses_a"]["lastActivity"], rows["ses_a"]["files"]),
                             ("running", 200, 3))
            self.assertIsNone(rows["ses_b"]["activity"])
            self.assertIsNone(rows["ses_b"]["files"])
            db.execute("UPDATE session_v2 SET time_idle=250, idle_outcome='succeeded' WHERE id='ses_a'")
            db.commit()
            row = next(s for s in self.desk.snapshot()["sessions"] if s["id"] == "ses_a")
            self.assertEqual((row["activity"], row["lastActivity"]), ("succeeded", 250))

    def test_create_and_assign_category_preserves_existing_note_and_pin(self):
        self.desk.import_rows([self.row])
        self.desk.save_card("ses_first", {"note": "Keep this", "pinned": True, "stage": "parked"})
        cid = self.desk.save_collection({"name": "Triage", "color": "blue", "session": "ses_first"})
        with self.assertRaises(Invalid):
            self.desk.save_collection({"name": "triage", "color": "teal", "session": "ses_first"})
        [row] = self.desk.snapshot()["sessions"]
        self.assertEqual((row["collection"], row["note"], row["pinned"], row["stage"]),
                         (cid, "Keep this", True, "parked"))

    def test_web_link_standalone_and_attached(self):
        url = "http://127.0.0.1:4096/server/abc/session/ses_first"
        self.desk.link(url, "Linked session")
        [linked] = self.desk.snapshot()["sessions"]
        self.assertEqual((linked["title"], linked["url"]), ("Linked session", url))
        self.desk.import_rows([self.row])
        [merged] = self.desk.snapshot()["sessions"]
        self.assertEqual((merged["title"], merged["url"]), ("First", url))
        for invalid in [url + "?token=x", url.replace("127.0.0.1", "example.org"),
                        url.replace("4096", "66000"), url.replace("127.0.0.1", "localhost@example.org")]:
            with self.subTest(invalid=invalid), self.assertRaises(Invalid):
                session_link(invalid)

    def test_resume_arguments_and_terminal_dispatch(self):
        folder = self.root / "a project's folder"
        folder.mkdir()
        self.desk.import_rows([{**self.row, "directory": str(folder)}])
        self.assertEqual(shlex.split(self.desk.resume("ses_first")),
                         ["opencode", str(folder), "--session", "ses_first"])
        with self.assertRaises(Invalid):
            self.desk.resume("ses_first", launch=True)
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("CREATE TABLE session(id, title, directory)")
            db.execute("INSERT INTO session VALUES ('ses_first','Local',?)", (str(folder),))
            db.commit()
        cli = "/usr/bin/true"
        self.desk.cli = cli
        def check_launch(argv, **kwargs):
            self.assertEqual(argv[:3], ["/usr/bin/open", "-a", "Terminal"])
            script = Path(argv[3])
            self.addCleanup(script.unlink, missing_ok=True)
            self.assertEqual(script.stat().st_mode & 0o777, 0o700)
            expected = ["/usr/bin/env", "OPENCODE_DB=" + str(self.source), cli, str(folder), "--session", "ses_first"]
            self.assertEqual(shlex.split(script.read_text().splitlines()[-1]), ["exec", *expected])
        with patch("library.sys.platform", "darwin"), patch("library.subprocess.run", side_effect=check_launch) as launch:
            self.desk.resume("ses_first", launch=True)
            launch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
