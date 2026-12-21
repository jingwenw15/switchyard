"""Native conversation adapters. Input is sent only when the user submits it."""
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from attention import MissingRoute, Service, Unavailable, registered_services, list_requests
from harnesses import LABELS, owner
from history import bounded, history_path, log_history, opencode_history, opencode_message
from library import Invalid, string

REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")


def scoped(service, session):
    sid = session["id"]
    try:
        details = service.get("/api/session/" + sid)
        if isinstance(details, dict) and isinstance(details.get("data"), dict) and details["data"].get("id") == sid:
            return NativeOpenCode(service, session, modern=True)
    except MissingRoute:
        pass
    cwd = session["directory"]
    query = "?" + urlencode({"directory": cwd}) if cwd else ""
    details = service.get("/session/" + sid + query)
    if isinstance(details, dict) and details.get("id") == sid:
        return NativeOpenCode(service, session, modern=False)
    raise Unavailable


class NativeOpenCode:
    def __init__(self, service, session, modern):
        self.service = service
        self.sid = session["id"]
        self.modern = modern
        self.base = ("/api" if modern else "") + "/session/" + self.sid
        cwd = session["directory"]
        self.query = "?" + urlencode({"directory": cwd}) if cwd and not modern else ""

    def get(self, path, query=None):
        extra = self.query
        if query:
            extra += ("&" if extra else "?") + query
        result = self.service.get(path + extra)
        return result.get("data") if self.modern and isinstance(result, dict) else result

    def messages(self):
        result = self.get(self.base + "/message", "limit=150&order=desc" if self.modern else "limit=150")
        rows = []
        if not isinstance(result, list):
            raise Unavailable
        for message in reversed(result) if self.modern else result:
            opencode_message(message, rows)
        return rows

    def status(self):
        if self.modern:
            item = self.get(self.base)
            return bool(isinstance(item, dict) and (item.get("busy") is True or
                        (item.get("time", {}).get("busy") or 0) > (item.get("time", {}).get("idle") or 0)))
        try:
            states = self.get("/session/status")
            return isinstance(states, dict) and states.get(self.sid, {}).get("type") in ("busy", "retry")
        except Unavailable:
            return False

    def pending(self):
        routes = [(self.base + "/permission", "permission"), (self.base + "/form", "form")] if self.modern else [
            ("/permission", "permission"), ("/question", "question")]
        result = []
        for route, kind in routes:
            try:
                rows = self.get(route)
            except Unavailable:
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict) and row.get("sessionID") == self.sid and isinstance(row.get("id"), str):
                    if kind == "permission":
                        resources = row.get("resources") or row.get("patterns") or []
                        resources = list(resources) if isinstance(resources, list) else []
                        if isinstance(row.get("message"), str):
                            resources.append(row["message"])
                        result.append({"id": row["id"], "kind": kind, "title": row.get("action") or row.get("permission"),
                                       "resources": resources})
                    elif kind == "form":
                        fields = [field for field in row.get("fields", []) if isinstance(field, dict) and not field.get("hidden")]
                        result.append({"id": row["id"], "kind": kind, "title": row.get("title"), "fields": fields})
                    else:
                        result.append({"id": row["id"], "kind": kind, "title": "Question", "questions": row.get("questions") or []})
        return result

    def send(self, text):
        if self.modern:
            self.service.request("POST", self.base + "/prompt", {"text": text}, timeout=12)
        else:
            self.service.request("POST", self.base + "/prompt_async" + self.query,
                                 {"parts": [{"type": "text", "text": text}]}, timeout=12)

    def respond(self, data):
        rid = data.get("request")
        if not isinstance(rid, str) or not REQUEST_ID.fullmatch(rid):
            raise Invalid("Invalid request ID.")
        request = next((r for r in self.pending() if r["id"] == rid), None)
        if not request:
            raise Invalid("This request is no longer pending.")
        if request["kind"] == "permission":
            decision = data.get("decision")
            if decision not in ("once", "reject"):
                raise Invalid("Choose Allow once or Reject.")
            route = self.base + "/permission/" + rid if self.modern else "/permission/" + rid
            payload = {"decision" if self.modern else "reply": decision}
        elif request["kind"] == "form":
            route = self.base + "/form/" + rid
            payload = {"answer": data.get("answer")}
        else:
            route = "/question/" + rid
            payload = {"answers": data.get("answers")}
        self.service.request("POST", route + "/reply" + self.query, payload, timeout=12)


class Conversations:
    def __init__(self, library, attention):
        self.library = library
        self.attention = attention
        self.lock = threading.RLock()
        self.local = {}
        self.clients = {}
        self.jobs = {}

    def session(self, sid):
        if not owner(sid):
            raise Invalid("Invalid session ID.")
        data = self.library.snapshot()
        session = next((s for s in data["sessions"] if s["id"] == sid), None)
        if not session:
            raise Invalid("This session is no longer listed.")
        return session, Path(data["source"]["path"])

    def native(self, session, db, start=False):
        with self.lock:
            services = [self.attention.service] if self.attention.service else list(registered_services())
            url = session.get("url")
            if url and not self.attention.service:
                parsed = urlsplit(url)
                base = parsed.scheme + "://" + parsed.netloc
                # Reuse registration for authenticated local links. A manual link has no stored password.
                if not any(s.address.geturl().rstrip("/") == base for s in services):
                    services.append(Service(base))
            if db in self.local and self.local[db][1].poll() is None:
                services.append(self.local[db][0])
            for service in services:
                try:
                    return scoped(service, session)
                except Unavailable:
                    continue
            if not start or self.attention.service or not session["canChat"] or not db.is_file():
                return None
            if db not in self.local or self.local[db][1].poll() is not None:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                password = secrets.token_urlsafe(32)
                env = {**os.environ, "OPENCODE_DB": str(db), "OPENCODE_PASSWORD": password, "OPENCODE_SERVER_PASSWORD": password}
                proc = subprocess.Popen([self.library.cli, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                                        cwd=session["directory"] or None, env=env,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                service = Service("http://127.0.0.1:" + str(port), password)
                self.local[db] = (service, proc)
            else:
                service, proc = self.local[db]
            for _ in range(40):
                if proc.poll() is not None:
                    break
                try:
                    return scoped(service, session)
                except Unavailable:
                    time.sleep(0.2)
            return None

    def read(self, sid):
        session, db = self.session(sid)
        harness = session["harness"]
        pending, running, error = [], False, ""
        native = None
        if harness == "opencode":
            native = self.native(session, db)
            try:
                rows = native.messages() if native else None
            except Unavailable:
                rows = None
            if rows is None:
                rows = opencode_history(db, sid) if session["live"] else None
            if native:
                try:
                    pending = native.pending()
                    running = native.status()
                except (Unavailable, TypeError):
                    pass
            running = running or session.get("activity") == "running"
        else:
            path = history_path(harness, self.library.roots.get(harness), sid.split(":", 1)[1]) if session["live"] else None
            rows = log_history(harness, path) if path else None
        with self.lock:
            job = self.jobs.get(sid)
            if job:
                running |= job["running"]
                error = job.get("error", "")
            client = self.clients.get(sid)
        if client:
            state = client.snapshot()
            pending.extend(state["pending"])
            running |= state["running"]
            error = state["error"] or error
            # The native rollout may lag the streamed final assistant response.
            if state["draft"] and (not rows or rows[-1]["role"] != "assistant" or rows[-1]["text"] != state["draft"]):
                if running and (not rows or rows[-1]["role"] != "assistant"):
                    rows = (rows or []) + [{"id": "live", "role": "assistant", "text": state["draft"]}]
        can_send = bool(native or (session["canChat"] and rows is not None))
        return {"messages": bounded(rows or []), "available": rows is not None, "canSend": can_send,
                "pending": pending, "running": running, "error": error}

    def submit(self, sid, raw):
        prompt = string(raw, 100_000, "message")
        session, db = self.session(sid)
        harness = session["harness"]
        if harness == "opencode":
            native = self.native(session, db, start=True)
            if not native:
                raise Invalid("Connect the original OpenCode server or select its local database to reply.")
            try:
                native.send(prompt)
            except Unavailable as exc:
                raise Invalid("OpenCode did not confirm the message. Refresh the conversation before trying again.") from exc
            return
        if not session["canChat"]:
            raise Invalid("This conversation needs its original local harness.")
        path = history_path(harness, self.library.roots.get(harness), sid.split(":", 1)[1])
        if not path:
            raise Invalid("The original session history could not be found.")
        cwd = session["directory"] or None
        if cwd and not Path(cwd).is_dir():
            raise Invalid("The original project directory is unavailable.")
        cli = self.library.executables[harness]
        with self.lock:
            if self.jobs.get(sid, {}).get("running"):
                raise Invalid("The harness is still responding.")
            if harness == "codex":
                from codex_client import CodexClient
                client = self.clients.get(sid)
                if not client or client.closed:
                    client = CodexClient(cli, sid.split(":", 1)[1], cwd)
                    self.clients[sid] = client
                client.send(prompt)
            else:
                self.jobs[sid] = {"running": True}
                threading.Thread(target=self.headless, args=(sid, harness, cli, cwd, prompt), daemon=True).start()

    def headless(self, sid, harness, cli, cwd, prompt):
        native = sid.split(":", 1)[1]
        if harness == "claude":
            args = [cli, "--resume", native, "--print", "--output-format", "json", "--permission-mode", "default"]
        else:
            args = [cli, "--resume", native, "--prompt", "", "--output-format", "json", "--approval-mode", "default"]
        try:
            with subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, text=True) as proc:
                proc.communicate(prompt)
                code = proc.returncode
            error = "" if code == 0 else f"{LABELS[harness]} stopped before completing the reply. Open the original tool to check its status."
        except OSError:
            error = f"Could not start {LABELS[harness]}."
        with self.lock:
            self.jobs[sid] = {"running": False, "error": error}

    def respond(self, sid, data):
        session, db = self.session(sid)
        if session["harness"] == "opencode":
            native = self.native(session, db)
            if native:
                try:
                    return native.respond(data)
                except Unavailable as exc:
                    raise Invalid("The original harness could not confirm this answer.") from exc
        with self.lock:
            client = self.clients.get(sid)
        if client:
            return client.respond(data)
        raise Invalid("This request is no longer available.")

    def pending_ids(self):
        with self.lock:
            pending = {sid for sid, client in self.clients.items() if client.snapshot()["pending"]}
            services = [svc for svc, proc in self.local.values() if proc.poll() is None]
        for service in services:
            try:
                found, _ = list_requests(service)
                pending.update(found)
            except Unavailable:
                pass
        return pending

    def shutdown(self):
        for _, proc in self.local.values():
            if proc.poll() is None:
                proc.terminate()
        for client in self.clients.values():
            client.close()
