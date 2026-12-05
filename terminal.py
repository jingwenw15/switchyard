"""Local PTY transport for interactive harness clients."""
import base64
import errno
import fcntl
import os
import secrets
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
from pathlib import Path

BACKLOG = 512 * 1024
CHUNK = 64 * 1024
MAX_SESSIONS = 12


class TerminalError(ValueError):
    pass


def size(rows, cols):
    if type(rows) is not int or type(cols) is not int or not 2 <= rows <= 500 or not 2 <= cols <= 500:
        raise TerminalError("Invalid terminal size.")
    return struct.pack("HHHH", rows, cols, 0, 0)


class Terminal:
    def __init__(self, args, cwd, geometry):
        self.key = secrets.token_urlsafe(24)
        self.changed = threading.Condition()
        self.buffer = bytearray()
        self.end = 0
        self.exit_code = None
        self.master, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, geometry)
            os.set_blocking(self.master, False)
            env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
            self.process = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).resolve()), *args], cwd=cwd, env=env,
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            )
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        threading.Thread(target=self.collect, daemon=True, name="harness-output").start()

    def collect(self):
        try:
            while True:
                readable, _, _ = select.select([self.master], [], [], 0.5)
                if not readable and self.process.poll() is not None:
                    break
                if not readable:
                    continue
                try:
                    data = os.read(self.master, CHUNK)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    # A closed slave returns EIO on Linux and EOF on macOS.
                    if exc.errno != errno.EIO:
                        raise
                    break
                if not data:
                    break
                with self.changed:
                    self.end += len(data)
                    self.buffer.extend(data)
                    del self.buffer[:max(0, len(self.buffer) - BACKLOG)]
                    self.changed.notify_all()
        finally:
            with self.changed:
                os.close(self.master)
                self.master = None
                self.changed.notify_all()
            code = self.process.wait()
            with self.changed:
                self.exit_code = code
                self.changed.notify_all()

    def read(self, offset):
        with self.changed:
            if type(offset) is not int or offset < 0 or offset > self.end:
                raise TerminalError("Invalid terminal position.")
            self.changed.wait_for(lambda: offset < self.end or self.exit_code is not None, timeout=8)
            base = self.end - len(self.buffer)
            start = max(offset, base)
            stop = min(start + CHUNK, self.end)
            data = self.buffer[start - base:stop - base]
            return {"offset": stop, "data": base64.b64encode(data).decode("ascii"), "gap": offset < base,
                    "exit": self.exit_code if stop == self.end else None}

    def write(self, value):
        if not isinstance(value, str) or not value or len(value) > CHUNK:
            raise TerminalError("Invalid terminal input.")
        pending = memoryview(value.encode("utf-8"))
        with self.changed:
            if self.master is None:
                raise TerminalError("The harness session has ended.")
            while pending:
                if not select.select([], [self.master], [], 0.25)[1]:
                    raise TerminalError("The harness is busy. Try typing again.")
                pending = pending[os.write(self.master, pending):]

    def resize(self, geometry):
        with self.changed:
            if self.master is not None:
                fcntl.ioctl(self.master, termios.TIOCSWINSZ, geometry)

    def stop(self):
        if self.process.poll() is None:
            for sig in (signal.SIGHUP, signal.SIGKILL):
                try:
                    os.killpg(self.process.pid, sig)
                    self.process.wait(timeout=0.5)
                    break
                except ProcessLookupError:
                    break
                except subprocess.TimeoutExpired:
                    pass


class Terminals:
    def __init__(self):
        self.active = {}
        self.lock = threading.Lock()

    def start(self, sid, rows, cols, target):
        geometry = size(rows, cols)
        if not isinstance(sid, str):
            raise TerminalError("Invalid session ID.")
        with self.lock:
            current = self.active.get(sid)
            if current and current.exit_code is None:
                current.resize(geometry)
                return {"key": current.key, "replayUntil": current.end}
            for session, term in list(self.active.items()):
                if term.exit_code is not None:
                    del self.active[session]
            if len(self.active) >= MAX_SESSIONS:
                raise TerminalError("Close a running harness terminal before opening another.")
            args, cwd = target(sid)
            term = self.active[sid] = Terminal(args, cwd, geometry)
            return {"key": term.key, "replayUntil": 0}

    def find(self, key):
        if isinstance(key, str) and len(key) == 32 and key.isascii():
            with self.lock:
                for term in self.active.values():
                    if secrets.compare_digest(term.key, key):
                        return term
        raise TerminalError("This terminal is no longer open. Reopen the session from the list.")

    def shutdown(self):
        with self.lock:
            for term in self.active.values():
                term.stop()
            self.active.clear()


if __name__ == "__main__":
    # The subprocess is already a session leader. Claim its controlling terminal,
    # then replace this process with the harness without interpreting any arguments.
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    os.execvp(sys.argv[1], sys.argv[1:])
