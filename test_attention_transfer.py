import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from attention import Attention, MissingRoute, Service, Unavailable, endpoint, list_requests, registered_services
from library import Invalid, Library
from transfer import export_notes, import_notes


class AttentionTest(unittest.TestCase):
    def test_all_loaded_projects_and_outstanding_requests(self):
        service = Mock()
        paths = ["/test/a & b", "/test/other"]
        routes = {"/api/debug/location": [{"directory": p} for p in paths]}
        for path in paths:
            q = "?" + urlencode({"location[directory]": path})
            routes["/api/permission/request" + q] = {"data": []}
            routes["/api/form" + q] = {"data": []}
        form = routes["/api/form?" + urlencode({"location[directory]": paths[0]})]["data"]
        perms = routes["/api/permission/request?" + urlencode({"location[directory]": paths[1]})]["data"]
        form.extend([{"sessionID":"ses_a","title":"Private question"}, {"sessionID":"global"}])
        perms.extend([{"sessionID":"ses_b","metadata":"Private details"}, {"sessionID":"ses_a"}])
        service.get.side_effect = routes.__getitem__
        self.assertEqual(list_requests(service), ({"ses_a", "ses_b"}, True))
        form.clear()
        self.assertEqual(list_requests(service), ({"ses_a", "ses_b"}, True))
        perms.clear()
        self.assertEqual(list_requests(service), (set(), True))

    def test_offline_clears_and_polling_recovers(self):
        service = Mock()
        # Legacy session IDs are read from the server's two default-project lists.
        service.get.side_effect = [MissingRoute(), [{"sessionID": "ses_a"}], [],
                                   Unavailable(), [],]
        live = Attention()
        with patch("attention.registered_services", return_value=[service]), patch("attention.time.monotonic") as clock:
            clock.return_value = 1
            self.assertEqual(live.snapshot(), {"status":"connected","pending":["ses_a"]})
            self.assertEqual(live.snapshot()["pending"], ["ses_a"])
            clock.return_value = 6
            self.assertEqual(live.snapshot(), {"status":"unavailable","pending":[]})
            clock.return_value = 11
            self.assertEqual(live.snapshot(), {"status":"connected","pending":[]})

    def test_boundaries_and_discovery(self):
        for url in ["https://example.org", "http://localhost@example.org:4096", "http://localhost:4096/a",
                    "http://127.0.0.1:4096/?token=x", "ftp://localhost", "http://localhost:70000"]:
            with self.subTest(url=url), self.assertRaises(Invalid):
                endpoint(url)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME":tmp}):
            self.assertEqual(Attention().snapshot(), {"status":"offline","pending":[]})
            root = Path(tmp) / "opencode"; root.mkdir()
            info = {"pid":os.getpid(), "password":"test-only", "url":"http://127.0.0.1:4096"}
            (root / "service-local.json").write_text(json.dumps(info))
            (root / "service.json").write_text(json.dumps({**info,"url":"http://example.org"}))
            [service] = list(registered_services())
            self.assertEqual(service.address.port,4096)
            self.assertIn("Authorization",service.headers)
        with patch("attention.http.client.HTTPConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaises(Unavailable):
                Service("http://localhost:4096", "test-only").get("/api/debug/location")
            self.assertEqual(connect.call_count, 1)


class NotesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.first = Library(self.root / "first", self.root / "local.db")
        self.second = Library(self.root / "second", self.root / "other.db")
        self.row = {"id":"ses_first","directory":"/private/project","title":"Private title","updated":200}

    def test_private_round_trip_before_session_arrives(self):
        self.first.import_rows([self.row])
        self.first.link("http://localhost:4096/server/abc/session/ses_first", "Private link")
        self.first.save_collection({"name":"Release", "color":"teal", "session":"ses_first"})
        self.first.save_card("ses_first", {"note":"Next step", "stage":"archive", "pinned":True})
        backup = json.loads(json.dumps(export_notes(self.first)))
        self.assertEqual(set(backup), {"format","version","categories","sessions"})
        self.assertEqual(backup["sessions"], [{"id":"ses_first","note":"Next step","category":"Release"}])
        self.assertTrue(all(set(c) == {"name","color"} for c in backup["categories"]))
        import_notes(self.second, backup)
        import_notes(self.second, backup)
        self.assertEqual(self.second.snapshot()["sessions"], [])
        self.second.import_rows([self.row])
        desk = self.second.snapshot()
        [s] = desk["sessions"]
        cid = next(c["id"] for c in desk["collections"] if c["name"]=="Release")
        self.assertEqual((s["note"],s["collection"],s["stage"],s["pinned"],s["url"]),
                         ("Next step",cid,"inbox",False,None))
        self.assertEqual(backup, export_notes(self.second))

    def test_merge_conflicts_and_selective_replacement(self):
        self.first.save_card("ses_first", {"note":"Incoming","collection":"development"})
        self.second.import_rows([self.row])
        self.second.save_card("ses_first", {"note":"Local","collection":"research","pinned":True})
        backup = export_notes(self.first)
        import_notes(self.second, backup)
        row = self.second.snapshot()["sessions"][0]
        self.assertEqual((row["note"],row["collection"]), ("Local","research"))
        import_notes(self.second, backup, replace=True)
        row = self.second.snapshot()["sessions"][0]
        self.assertEqual((row["note"],row["collection"],row["pinned"]), ("Incoming","development",True))
        backup["sessions"][0]["note"] = ""
        import_notes(self.second, backup, replace=True)
        self.assertEqual(self.second.snapshot()["sessions"][0]["note"],"Incoming")

    def test_invalid_last_entry_rolls_back_everything(self):
        self.first.save_collection({"name":"Uncommitted","color":"blue","session":"ses_first"})
        backup = export_notes(self.first)
        before = export_notes(self.second)
        for bad in [[{"id":"ses_bad","note":"x","category":[] }], [backup["sessions"][0]], [None]]:
            with self.assertRaises(Invalid):
                import_notes(self.second, {**backup,"sessions":backup["sessions"]+bad})
            self.assertEqual(before,export_notes(self.second))
        with self.assertRaises(Invalid):
            import_notes(self.second, {**backup,"version":True})
