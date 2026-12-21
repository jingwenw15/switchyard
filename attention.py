"""Read pending requests from a running loopback OpenCode service."""
import base64
import http.client
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from library import Invalid, SESSION_ID


def endpoint(url):
    if not isinstance(url, str):
        raise Invalid("Enter a local OpenCode server URL.")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise Invalid("Invalid OpenCode server URL.") from exc
    if (parts.scheme not in ("http", "https") or parts.hostname not in ("127.0.0.1", "localhost", "::1")
            or parts.username is not None or parts.password is not None or parts.path not in ("", "/")
            or parts.query or parts.fragment or port == 0):
        raise Invalid("Use the base URL of an OpenCode server on localhost.")
    return parts


class Unavailable(Exception):
    pass


class MissingRoute(Unavailable):
    pass


class Service:
    def __init__(self, url, password=None, username="opencode"):
        self.address = endpoint(url)
        self.headers = {"Accept": "application/json"}
        if password:
            token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
            self.headers["Authorization"] = "Basic " + token

    def get(self, path):
        return self.request("GET", path)

    def request(self, method, path, data=None, *, timeout=1.5):
        # A direct connection has no proxy or redirect handling. Auth stays on this endpoint.
        connection = http.client.HTTPSConnection if self.address.scheme == "https" else http.client.HTTPConnection
        conn = connection(self.address.hostname, self.address.port, timeout=timeout)
        try:
            headers = dict(self.headers)
            headers["X-OpenCode-Capabilities"] = "experimental-media-uri"
            body = None
            if data is not None:
                headers["Content-Type"] = "application/json"
                body = json.dumps(data).encode()
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            if response.status == 404 or (response.status == 200 and "text/html" in response.getheader("Content-Type", "")):
                raise MissingRoute
            if response.status == 204:
                return {}
            if not 200 <= response.status < 300:
                raise Unavailable
            payload = response.read(4 * 1024 * 1024 + 1)
            if len(payload) > 4 * 1024 * 1024:
                raise Unavailable
            return json.loads(payload)
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise Unavailable from exc
        finally:
            conn.close()


def registered_services():
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "opencode"
    seen = set()
    for file in (root / "service.json", root / "service-local.json"):
        try:
            with file.open("rb") as handle:
                entry = json.loads(handle.read(65537))
            if not isinstance(entry, dict) or type(entry.get("pid")) is not int or entry["pid"] <= 0:
                continue
            os.kill(entry["pid"], 0)
            service = Service(entry.get("url"), entry.get("password"))
            if service.address not in seen:
                seen.add(service.address)
                yield service
        except (OSError, ValueError, OverflowError, RecursionError):
            continue


def list_requests(service):
    """Return session IDs only. OpenCode scopes requests to the project's location."""
    try:
        locations = service.get("/api/debug/location")
    except MissingRoute:
        # Earlier standalone servers expose raw lists in their default project.
        routes = [("/permission", False), ("/question", False)]
    else:
        if not isinstance(locations, list):
            raise Unavailable
        routes = []
        for location in locations:
            if not isinstance(location, dict) or not isinstance(location.get("directory"), str):
                raise Unavailable
            query = "?" + urlencode({"location[directory]": location["directory"]})
            routes.extend((path + query, True) for path in ("/api/permission/request", "/api/form"))
    pending = set()
    complete = True
    for path, wrapped in routes:
        try:
            result = service.get(path)
            rows = result.get("data") if wrapped and isinstance(result, dict) else result
            if not isinstance(rows, list):
                raise Unavailable
            for row in rows:
                sid = row.get("sessionID") if isinstance(row, dict) else None
                if isinstance(sid, str) and SESSION_ID.fullmatch(sid):
                    pending.add(sid)
        except Unavailable:
            complete = False
    return pending, complete


class Attention:
    def __init__(self, url=None):
        self.service = Service(url, os.environ.get("OPENCODE_PASSWORD") or os.environ.get("OPENCODE_SERVER_PASSWORD"),
                               os.environ.get("OPENCODE_SERVER_USERNAME") or "opencode") if url else None
        self.lock = threading.Lock()
        self.checked = float("-inf")
        self.result = {}

    def terminal_args(self, cli, sid, cwd):
        """Attach to the configured service if it owns the selected conversation."""
        if not self.service:
            return None
        url = self.service.address.geturl()
        directory = [("directory", cwd)] if cwd else []
        try:
            self.service.get("/api/info")
        except MissingRoute:
            payload = self.service.get("/session/" + sid + ("?" + urlencode(directory) if directory else ""))
            if isinstance(payload, dict) and payload.get("id") == sid:
                return [cli, "attach", url, "--session", sid, *(["--dir", cwd] if cwd else [])]
        else:
            query = "?" + urlencode({"location[directory]": cwd}) if cwd else ""
            payload = self.service.get("/api/session/" + sid + query)
            session = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(session, dict) and session.get("id") == sid:
                return [cli, *([cwd] if cwd else []), "--session", sid, "--server", url]
        raise Unavailable

    def snapshot(self):
        with self.lock:
            if time.monotonic() - self.checked < 3:
                return self.result
            services = [self.service] if self.service else list(registered_services())
            pending = set()
            complete = bool(services)
            for service in services:
                try:
                    found, ok = list_requests(service)
                    pending.update(found)
                    complete = complete and ok
                except Unavailable:
                    complete = False
            self.result = {"pending": sorted(pending),
                           "status": "connected" if complete else ("unavailable" if services else "offline")}
            self.checked = time.monotonic()
            return self.result
