#!/usr/bin/env python3
"""Serve the personal session desk exclusively on IPv4 loopback."""
import argparse
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from attention import Attention, Unavailable
from harnesses import default_roots, owner
from library import Invalid, Library, ROOT
from terminal import TerminalError, Terminals, size
from transfer import export_notes, import_notes

ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/desk.js": ("desk.js", "text/javascript"), "/mark.svg": ("mark.svg", "image/svg+xml")}
ASSETS.update({
    "/vendor/xterm.js": ("vendor/xterm.js", "text/javascript"),
    "/vendor/addon-fit.js": ("vendor/addon-fit.js", "text/javascript"),
    "/vendor/xterm.css": ("vendor/xterm.css", "text/css"),
})
LIMIT = 10 * 1024 * 1024
NOTES_LIMIT = 64 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # Session identifiers, paths, and titles stay out of access logs.

    def reply(self, status, body, content_type="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self' 'unsafe-inline'; "
                         "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def allowed(self, api=False, write=False):
        port = self.server.server_port
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        if api and self.headers.get("X-Switchyard") != "desk":
            return False
        return not write or self.headers.get("Origin") == "http://" + host

    def do_GET(self):
        if not self.allowed(api=self.path.startswith("/api/")):
            return self.reply(403, {"error": "Local desk requests only."})
        if self.path == "/api/desk":
            return self.dispatch(lambda: self.server.library.snapshot())
        if self.path == "/api/attention":
            return self.dispatch(self.server.attention.snapshot)
        if self.path == "/api/notes":
            return self.dispatch(lambda: export_notes(self.server.library))
        if self.path in ASSETS:
            filename, mime = ASSETS[self.path]
            return self.reply(200, (ROOT / "ui" / filename).read_bytes(), mime)
        self.reply(404, {"error": "Page not found."})

    def do_POST(self):
        if not self.allowed(api=True, write=True):
            return self.reply(403, {"error": "Local desk requests only."})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "Send JSON."})
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            limit = NOTES_LIMIT if self.path in ("/api/notes/merge", "/api/notes/replace") else LIMIT
            if not 0 < length <= limit:
                return self.reply(413, {"error": f"Choose a file smaller than {limit // (1024 * 1024)} MB."})
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise Invalid("Expected a JSON object.")
        except (ValueError, UnicodeError, RecursionError):
            return self.reply(400, {"error": "Invalid JSON object."})
        lib = self.server.library
        actions = {
            "/api/notes/merge": lambda: import_notes(lib, data),
            "/api/notes/replace": lambda: import_notes(lib, data, replace=True),
            "/api/source": lambda: lib.connect(data.get("path")),
            "/api/link": lambda: lib.link(data.get("url"), data.get("title")),
            "/api/import": lambda: {"count": lib.import_rows(data.get("sessions"))},
            "/api/card": lambda: lib.save_card(data.get("id"), data.get("changes")),
            "/api/collection": lambda: {"id": lib.save_collection(data)},
            "/api/command": lambda: {"command": lib.resume(data.get("id"))},
            "/api/terminal": lambda: {"command": lib.resume(data.get("id"), launch=True)},
        }
        if self.path.startswith("/api/chat/"):
            return self.dispatch(lambda: self.chat(lib, data))
        if self.path not in actions:
            return self.reply(404, {"error": "Unknown action."})
        self.dispatch(actions[self.path])

    def chat(self, lib, data):
        terminals = self.server.terminals
        action = self.path.removeprefix("/api/chat/")
        if action == "start":
            def target(sid):
                args, cwd = lib.chat_target(sid)
                if owner(sid) == "opencode":
                    try:
                        args = self.server.attention.terminal_args(lib.cli, sid, cwd) or args
                    except Unavailable as exc:
                        raise Invalid("The configured OpenCode server could not open this conversation.") from exc
                return args, cwd
            return terminals.start(data.get("id"), data.get("rows"), data.get("cols"), target)
        term = terminals.find(data.get("key"))
        if action == "read":
            return term.read(data.get("offset"))
        if action == "input":
            term.write(data.get("text"))
        elif action == "resize":
            term.resize(size(data.get("rows"), data.get("cols")))
        elif action == "stop":
            term.stop()
        else:
            raise TerminalError("Unknown terminal action.")

    def dispatch(self, action):
        try:
            self.reply(200, action() or {"ok": True})
        except (Invalid, TerminalError) as exc:
            self.reply(400, {"error": str(exc)})
        except UnicodeError:
            self.reply(400, {"error": "The file contains invalid Unicode text."})
        except (OSError, sqlite3.Error):
            self.reply(503, {"error": "Local storage is unavailable. Check file permissions and try again."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4317)
    parser.add_argument("--db", help="Default OpenCode SQLite database path")
    parser.add_argument("--cli", help="Path to the OpenCode executable for local resume")
    parser.add_argument("--opencode-url", help="Loopback OpenCode server for pending questions and approvals")
    parser.add_argument("--state-dir", type=Path, default=ROOT / ".switchyard")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        attention = Attention(args.opencode_url)
        library = Library(args.state_dir, args.db, args.cli, harness_roots=default_roots())
        with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
            server.library = library
            server.attention = attention
            print(f"Switchyard is ready at http://127.0.0.1:{server.server_port}", flush=True)
            server.terminals = Terminals()
            try:
                server.serve_forever()
            finally:
                server.terminals.shutdown()
    except (Invalid, OSError) as exc:
        parser.exit(1, f"Switchyard: {exc}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
