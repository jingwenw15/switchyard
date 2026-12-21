"""A small stdio client for Codex App Server, scoped to one existing thread."""
import json
import subprocess
import threading

from library import Invalid

APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval",
             "item/permissions/requestApproval"}
QUESTION = "item/tool/requestUserInput"


class CodexClient:
    def __init__(self, executable, thread_id, cwd):
        self.thread_id = thread_id
        self.cwd = cwd
        self.proc = subprocess.Popen([executable, "app-server"], cwd=cwd,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, encoding="utf-8", errors="replace", bufsize=1)
        self.lock = threading.Condition()
        self.write_lock = threading.Lock()
        self.seq = 0
        self.results = {}
        self.requests = {}
        self.items = {}
        self.running = False
        self.error = ""
        self.draft = ""
        self.resumed = False
        self.closed = False
        threading.Thread(target=self.receive, daemon=True).start()

    def write(self, message):
        with self.write_lock:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()

    def call(self, method, params):
        with self.lock:
            self.seq += 1
            key = self.seq
        self.write({"id": key, "method": method, "params": params})
        with self.lock:
            if not self.lock.wait_for(lambda: key in self.results or self.closed, timeout=40):
                raise Invalid("The Codex client did not respond.")
            response = self.results.pop(key, {})
        if "result" not in response:
            message = response.get("error", {}).get("message")
            raise Invalid(str(message or "Codex could not open the conversation.")[:500])
        return response["result"]

    def send(self, text):
        with self.lock:
            if self.running:
                raise Invalid("Codex is still responding.")
            self.running = True
            self.error = ""
            self.draft = ""
        threading.Thread(target=self.turn, args=(text,), daemon=True).start()

    def turn(self, text):
        try:
            if not self.resumed:
                self.call("initialize", {"clientInfo": {"name": "switchyard", "version": "1.0.0"}})
                self.write({"method": "initialized"})
                result = self.call("thread/resume", {"threadId": self.thread_id, "excludeTurns": True})
                if result.get("thread", {}).get("id") != self.thread_id:
                    raise Invalid("Codex did not resume the selected session.")
                self.resumed = True
            self.call("turn/start", {"threadId": self.thread_id, "input": [{"type": "text", "text": text, "text_elements": []}]})
        except (Invalid, OSError, ValueError) as exc:
            with self.lock:
                self.error = str(exc)[:500] if isinstance(exc, Invalid) else "Codex could not start the turn."
                self.running = False

    def receive(self):
        try:
            for line in self.proc.stdout:
                try:
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        continue
                    if "method" not in item:
                        with self.lock:
                            self.results[item.get("id")] = item
                            self.lock.notify_all()
                        continue
                    method, params = item["method"], item.get("params") or {}
                    if "id" in item:
                        self.handle_request(item["id"], method, params)
                        continue
                    if params.get("threadId") != self.thread_id:
                        continue
                    with self.lock:
                        if method == "turn/started":
                            self.running = True
                        elif method == "item/agentMessage/delta":
                            self.draft = (self.draft + params.get("delta", ""))[:100000]
                        elif method == "item/started":
                            entry = params.get("item", {})
                            if entry.get("type") == "fileChange" and isinstance(entry.get("id"), str):
                                self.items[entry["id"]] = entry.get("changes", [])
                        elif method == "turn/completed":
                            self.running = False
                            self.draft = ""
                            self.requests.clear()
                            self.items.clear()
                            turn = params.get("turn", {})
                            if turn.get("status") == "failed":
                                self.error = str((turn.get("error") or {}).get("message") or "Codex could not finish the turn.")[:500]
                        elif method == "serverRequest/resolved":
                            self.requests.pop(str(params.get("requestId")), None)
                except (ValueError, TypeError, AttributeError):
                    continue
        finally:
            with self.lock:
                self.closed = True
                if self.running:
                    self.error = "The Codex client closed. Check the original session before retrying."
                self.running = False
                self.requests.clear()
                self.lock.notify_all()

    def handle_request(self, rid, method, params):
        if params.get("threadId") != self.thread_id or method not in APPROVALS | {QUESTION}:
            self.write({"id": rid, "error": {"code": -32601, "message": "Use the original Codex client for this request."}})
            return
        request = {"id": str(rid), "kind": "permission", "title": params.get("reason") or "Codex needs approval",
                   "resources": []}
        if method == QUESTION:
            request.update(kind="question", title="Codex asks", questions=[
                {"key": q["id"], "header": q.get("header"), "question": q.get("question"),
                 "options": q.get("options") or [], "custom": q.get("isOther")}
                for q in params.get("questions", []) if isinstance(q, dict) and "id" in q])
        elif method == "item/commandExecution/requestApproval":
            command = params.get("command")
            request["resources"] = [command] if isinstance(command, str) else []
            if params.get("cwd"):
                request["resources"].append("Directory: " + params["cwd"])
            if params.get("networkApprovalContext"):
                request["resources"].append(json.dumps(params["networkApprovalContext"]))
        elif method == "item/fileChange/requestApproval":
            with self.lock:
                changes = self.items.get(params.get("itemId"), [])
            request["resources"] = [str(change.get("path", "")) + "\n" + str(change.get("diff", ""))[:50000]
                                    for change in changes if isinstance(change, dict)]
            if params.get("grantRoot"):
                request["resources"].append("Requested directory: " + params["grantRoot"])
            if not request["resources"]:
                request["resources"] = ["Proposed file changes. Review the original harness for details."]
        else:
            request["resources"] = [json.dumps(params.get("permissions") or {}, ensure_ascii=False)]
        with self.lock:
            self.requests[str(rid)] = (rid, method, params, request)

    def snapshot(self):
        with self.lock:
            return {"pending": [v[3] for v in self.requests.values()], "running": self.running,
                    "error": self.error, "draft": self.draft}

    def respond(self, data):
        with self.lock:
            key = data.get("request")
            found = self.requests.get(key) if isinstance(key, str) else None
            if not found:
                raise Invalid("This request is no longer pending.")
            rid, method, params, _ = found
            if method == QUESTION:
                answers = data.get("answers")
                if not isinstance(answers, list) or len(answers) != len(params.get("questions", [])):
                    raise Invalid("Answer the questions before submitting.")
                result = {"answers": {q["id"]: {"answers": values} for q, values in zip(params["questions"], answers)}}
            else:
                decision = data.get("decision")
                if decision not in ("once", "reject"):
                    raise Invalid("Choose Allow once or Reject.")
                if method == "item/permissions/requestApproval":
                    result = {"permissions": params["permissions"] if decision == "once" else {}, "scope": "turn"}
                else:
                    result = {"decision": "accept" if decision == "once" else "decline"}
            self.write({"id": rid, "result": result})
            self.requests.pop(key, None)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
