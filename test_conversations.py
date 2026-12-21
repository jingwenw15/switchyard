import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from attention import Attention
from conversations import Conversations, NativeOpenCode
from history import log_history, opencode_history
from library import Library, Invalid

SID = "ses_sample"
UUID = "00000000-0000-4000-8000-00000000000a"


class ApiFixture:
    def __init__(self):
        self.posts = []
        self.base = "/api/session/" + SID

    def get(self, route):
        if route == self.base:
            return {"data": {"id": SID, "time": {"busy": 5, "idle": 7}}}
        if route.startswith(self.base + "/message"):
            return {"data": [{"id": "msg_b", "type": "assistant", "content": [{"type": "text", "text": "Answer"}]},
                             {"id": "msg_a", "type": "user", "text": "Question"}]}
        if route == self.base + "/permission":
            return {"data": [{"id": "per_test", "action": "bash", "resources": ["echo test"], "sessionID": SID},
                             {"id": "per_other", "sessionID": "ses_other"}]}
        if route == self.base + "/form":
            return {"data": [{"id": "frm_test", "title": "Question", "sessionID": SID, "fields": [{"type": "string", "key": "name"}]}]}
        raise AssertionError(route)

    def request(self, method, route, body, **kwargs):
        self.posts.append((method, route, body))
        return {}


class ConversationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_native_send_and_scoped_answers(self):
        api = ApiFixture()
        native = NativeOpenCode(api, {"id": SID, "directory": str(self.root)}, modern=True)
        self.assertEqual([item["text"] for item in native.messages()], ["Question", "Answer"])
        self.assertEqual([item["id"] for item in native.pending()], ["per_test", "frm_test"])
        self.assertFalse(native.status())
        with self.assertRaises(Invalid):
            native.respond({"request": "per_other", "decision": "once"})
        with self.assertRaises(Invalid):
            native.respond({"request": "per_test", "decision": "always"})
        native.send("Revised question")
        native.respond({"request": "per_test", "decision": "once"})
        native.respond({"request": "frm_test", "answer": {"name": "Sample"}})
        self.assertEqual(api.posts, [
            ("POST", api.base + "/prompt", {"text": "Revised question"}),
            ("POST", api.base + "/permission/per_test/reply", {"decision": "once"}),
            ("POST", api.base + "/form/frm_test/reply", {"answer": {"name": "Sample"}}),
        ])

    def test_open_code_metadata_and_transcript_stay_separate(self):
        path = self.root / "native.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE session_v2(id,title,directory)")
            db.executemany("INSERT INTO session_v2 VALUES(?,?,?)", [(SID, "Test title", str(self.root)), ("ses_other", "Other", str(self.root))])
            db.execute("CREATE TABLE session_message(id,session_id,type,seq,data)")
            db.execute("CREATE TABLE session_part(session_id,message_id,ordinal,type,data)")
            db.executemany("INSERT INTO session_message VALUES(?,?,?,?,?)",
                           [("msg_a", SID, "user", 1, '{"text":"Private prompt"}'),
                            ("msg_b", SID, "assistant", 2, '{"content":[]}'),
                            ("msg_c", "ses_other", "user", 3, '{"text":"Other session private"}')])
            db.executemany("INSERT INTO session_part VALUES(?,?,?,?,?)", [
                (SID, "msg_b", 0, "text", '{"type":"text","text":"Response"}'),
                (SID, "msg_b", 1, "tool", '{"type":"tool","text":"Tool private"}')])
        lib = Library(self.root / "desk", path)
        manager = Conversations(lib, Attention())
        with patch("conversations.registered_services", return_value=[]):
            data = manager.read(SID)
        self.assertEqual([item["text"] for item in data["messages"]], ["Private prompt", "Response"])
        self.assertNotIn("Private prompt", str(lib.snapshot()))
        self.assertNotIn("Other session private", str(data))
        self.assertNotIn("Tool private", str(data))

    def test_read_native_logs(self):
        fixtures = {
            "codex": [{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"Prompt"}]}},
                      {"type":"response_item","payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Reply"}]}}],
            "claude": [{"type":"user","message":{"content":"Prompt"}},
                       {"type":"assistant","message":{"content":[{"type":"thinking","thinking":"private"},{"type":"text","text":"Reply"}]}}],
            "gemini": [{"sessionId":UUID}, {"id":"a","type":"user","content":[{"text":"Prompt"}]},
                       {"id":"b","type":"gemini","content":"Reply"}],
        }
        for harness, rows in fixtures.items():
            path = self.root / (harness + ".jsonl")
            path.write_text("\n".join(map(json.dumps, rows)))
            self.assertEqual([item["text"] for item in log_history(harness,path)], ["Prompt", "Reply"])

    def test_codex_native_rpc_replies_to_selected_thread(self):
        import sys
        import time
        from codex_client import CodexClient
        executable = self.root / "codex"
        script = """
import json, sys
sid = "00000000-0000-4000-8000-00000000000a"
def emit(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    method = req.get("method")
    if method == "initialize":
        emit({"id": req["id"], "result": {}})
    elif method == "thread/resume":
        assert req["params"]["threadId"] == sid
        emit({"id": req["id"], "result": {"thread": {"id": sid}}})
    elif method == "turn/start":
        assert req["params"]["threadId"] == sid
        assert req["params"]["input"][0]["text"] == "Reply from the UI"
        emit({"id": req["id"], "result": {"turn": {"id": "t"}}})
        emit({"id": "approval", "method": "item/commandExecution/requestApproval",
              "params": {"threadId": sid, "command": "echo fixture", "reason": "Run fixture"}})
    elif req.get("id") == "approval":
        assert req["result"]["decision"] == "accept"
        emit({"method": "turn/completed", "params": {"threadId": sid, "turn": {"status": "completed"}}})
        break
"""
        executable.write_text("#!" + sys.executable + "\n" + script)
        executable.chmod(0o700)
        client = CodexClient(str(executable), UUID, str(self.root))
        self.addCleanup(client.close)
        client.send("Reply from the UI")
        for _ in range(100):
            if client.snapshot()["pending"]:
                break
            time.sleep(0.02)
        self.assertEqual(client.snapshot()["pending"][0]["resources"], ["echo fixture"])
        client.respond({"request": "approval", "decision": "once"})
        for _ in range(100):
            if not client.snapshot()["running"]:
                break
            time.sleep(0.02)
        self.assertFalse(client.snapshot()["running"])
        self.assertEqual(client.snapshot()["error"], "")
        self.assertEqual(client.proc.wait(timeout=2), 0)
        client.proc.stdin.close()
        client.proc.stdout.close()
