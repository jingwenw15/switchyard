import base64
import sys
import unittest

from terminal import TerminalError, Terminals, size


class TerminalTest(unittest.TestCase):
    def test_real_terminal_round_trip_and_reconnect(self):
        terminals = Terminals()
        self.addCleanup(terminals.shutdown)
        script = """
import os, sys
assert os.isatty(0)
with open('/dev/tty') as tty:
    print(f"session {sys.argv[1]} ready", flush=True)
    for line in tty:
        if line.strip() == "quit":
            break
        print("native reply: " + line.strip(), flush=True)
"""
        launches = []
        def target(sid):
            launches.append(sid)
            return [sys.executable, "-u", "-c", script, sid], None

        session = "ses_test"
        first = terminals.start(session, 24, 80, target)
        term = terminals.find(first["key"])
        offset, output = 0, b""

        def read_until(value):
            nonlocal offset, output
            for _ in range(3):
                if value in output:
                    return
                chunk = term.read(offset)
                offset = chunk["offset"]
                output += base64.b64decode(chunk["data"])
            self.assertIn(value, output)

        read_until(b"session ses_test ready")
        term.write("typed from Switchyard\r")
        read_until(b"native reply: typed from Switchyard")
        reopened = terminals.start(session, 35, 100, target)
        self.assertEqual(reopened["key"], first["key"])
        self.assertGreater(reopened["replayUntil"], 0)
        self.assertEqual(launches, [session])
        with self.assertRaises(TerminalError):
            terminals.find("x" * 32)
        term.write("quit\r")
        for _ in range(3):
            chunk = term.read(offset)
            offset = chunk["offset"]
            if chunk["exit"] is not None:
                self.assertEqual(chunk["exit"], 0)
                break
        else:
            self.fail("Harness did not exit after quitting.")

    def test_size_and_session_validation(self):
        for invalid in (None, True, 0, 501):
            with self.assertRaises(TerminalError):
                size(invalid, 80)
        with self.assertRaises(TerminalError):
            Terminals().start([], 24, 80, self.fail)
