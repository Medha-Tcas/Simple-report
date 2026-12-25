import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import log_agent
from collector import config, publish, tail
from collector.agent_client import AgentSource
from collector.engine import Engine
from collector.rules import RuleError, Rules
from collector.store import Store
from collector.web import make_server

EXAMPLE = json.loads((ROOT / "config.example.json").read_text())
KEY = "k" * 40


def serve(server, test):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_port


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class TailTest(TempCase):
    def setUp(self):
        super().setUp()
        self.logs = self.dir / "logs"
        self.logs.mkdir()
        self.log = self.logs / "app.log"
        self.store = Store(self.dir / "c.db")
        self.addCleanup(self.store.db.close)
        self.store.add_machine("PC1")
        self.got = []
        self.restart()

    def restart(self, start="beginning"):
        self.tailer = tail.Tailer(log_agent.FolderSource(self.logs, "*.log*"), self.store, "PC1", start)

    def write(self, text, path=None, mode="ab"):
        with open(path or self.log, mode) as f:
            f.write(text.encode())

    def poll(self):
        def take(name, modified, lines):
            self.got += [raw.decode().strip() for _, raw in lines if raw.strip()]
            return []
        self.got = []
        self.tailer.poll(take)
        return self.got

    def test_append_and_restart(self):
        self.write("a\nb\n")
        self.assertEqual(self.poll(), ["a", "b"])
        self.assertEqual(self.poll(), [])
        self.write("c\n")
        self.restart()
        self.assertEqual(self.poll(), ["c"])

    def test_half_written_line_waits(self):
        self.write("a\nhal")
        self.assertEqual(self.poll(), ["a"])
        self.write("f\r\n")
        self.assertEqual(self.poll(), ["half"])

    def test_last_line_without_break_is_taken_when_idle(self):
        self.write("a\nlast")
        self.poll()
        self.poll()
        with mock.patch.object(tail, "IDLE_SECONDS", 0):
            self.assertEqual(self.poll(), ["last"])
        self.write("\nnext\n")
        self.assertEqual(self.poll(), ["next"])

    def test_start_at_end_skips_old_lines_only(self):
        self.restart("end")
        self.write("old\nhal")
        self.assertEqual(self.poll(), [])
        self.write("f\n")
        self.write("other\n", self.logs / "new.log")
        self.assertCountEqual(self.poll(), ["half", "other"])

    def test_rename_chain(self):
        one, two = self.logs / "app.log.1", self.logs / "app.log.2"
        self.write("a1\na2\n")
        self.poll()
        self.write("a3\n")
        self.log.rename(one)
        self.write("b1\nb2 is longer than the old file was\n")
        self.assertCountEqual(self.poll(), ["a3", "b1", "b2 is longer than the old file was"])
        one.rename(two)
        self.log.rename(one)
        self.write("c1\n")
        self.assertEqual(self.poll(), ["c1"])

    def test_copy_then_truncate(self):
        self.write("a1\na2\n")
        self.poll()
        self.write("a1\na2\na3\n", self.logs / "app.log.1")
        self.write("b\n", mode="wb")
        self.assertCountEqual(self.poll(), ["a3", "b"])

    def test_large_file_and_overlong_line(self):
        with mock.patch.object(tail, "CHUNK", 100):
            lines = [f"line {i}" for i in range(500)]
            self.write("\n".join(lines) + "\n")
            self.assertEqual(self.poll(), lines)
            self.write("x" * 250 + "\nafter\n")
            self.assertEqual(self.poll()[-1], "after")

    def test_binary_and_unreadable_files_do_not_stop_others(self):
        (self.logs / "bad.log").write_bytes(b"\0\1\2")
        self.write("a\n")
        self.assertEqual(self.poll(), ["a"])
        self.assertIn("bad.log", self.tailer.problems)

    def test_unreachable_folder_keeps_place(self):
        self.write("a\n")
        self.poll()
        away = self.dir / "away"
        self.logs.rename(away)
        with self.assertRaises(OSError):
            self.poll()
        away.rename(self.logs)
        self.write("b\n")
        self.assertEqual(self.poll(), ["b"])


class RulesTest(unittest.TestCase):
    written = datetime(2026, 12, 25, 0, 2).timestamp()

    def parse(self, line, rules=None, file="app.log"):
        return Rules(rules or EXAMPLE["rules"]["default"]).parse(line.encode(), "PC1", file, 0, self.written)

    def test_default_rules(self):
        r = self.parse("2026-12-25 09:15:02,123 [FAULT] F-204: Link lost, RSSI=-91.5\r")
        self.assertEqual([r[k] for k in ("time", "code", "event", "signal", "value", "state")],
                         ["2026-12-25 09:15:02.123000", "F-204", "Link lost", "RSSI", -91.5, "FAULT"])
        self.assertEqual(self.parse("05/12/2026 09:15:02 ERROR Disk full")["time"], "2026-12-05 09:15:02")
        self.assertEqual(self.parse("2026-12-25 09:15:02 INFO Heartbeat"), "filtered")
        self.assertIsNone(self.parse("Traceback:"))

    def test_columns_and_filters(self):
        rules = {"formats": [{"columns": ["time", "", "code", "event"], "delimiter": "|"}], "time_formats": ["%H:%M:%S"],
                 "drop": [{"code": "E1.*"}]}
        self.assertEqual(self.parse("00:01:00|x|E200|Door", rules)["time"], "2026-12-25 00:01:00")
        self.assertEqual(self.parse("23:59:00|x|E200|Door", rules)["time"], "2026-12-24 23:59:00")
        self.assertEqual(self.parse("10:00:00|x|E200|Door", rules, "20261120.log")["time"], "2026-11-20 10:00:00")
        self.assertEqual(self.parse("00:01:00|x|E100|Door", rules), "filtered")

    def test_time_without_year(self):
        rules = {"formats": [{"pattern": r"^(?P<time>\w+ \d+ [\d:]+) (?P<event>.*)"}], "time_formats": ["%b %d %H:%M:%S"]}
        self.assertEqual(self.parse("Dec 24 10:00:00 x", rules)["time"], "2026-12-24 10:00:00")
        self.assertEqual(self.parse("Dec 31 10:00:00 x", rules)["time"], "2025-12-31 10:00:00")

    def test_mistakes_are_explained(self):
        for bad in ({}, {"formats": [{"pattern": "("}]}, {"formats": [{"pattern": "(?P<event>x)"}]},
                    {"formats": [{"columns": ["time", "speed"]}]}):
            with self.assertRaises(RuleError):
                Rules(bad)


class AgentTest(TempCase):
    def test_agent(self):
        (self.dir / "logs").mkdir()
        (self.dir / "secret.log").write_text("no")
        (self.dir / "logs" / "a b.log").write_text("hello")
        port = serve(log_agent.make_server(log_agent.FolderSource(self.dir / "logs", "*.log"), KEY, "127.0.0.1", 0), self)
        agent = AgentSource(f"http://127.0.0.1:{port}", KEY)
        self.assertEqual([f[:2] for f in agent.list()], [("a b.log", 5)])
        self.assertEqual(agent.read("a b.log", 1, 3), b"ell")
        with self.assertRaises(OSError):
            agent.read("../secret.log", 0, 10)
        with self.assertRaises(OSError):
            AgentSource(f"http://127.0.0.1:{port}", "wrong").list()


class FakeGoogle:
    """Answers like Apps Script: a redirect to the page that holds the reply."""

    def __init__(self, test):
        self.requests, self.answer, self.lose_reply = [], b'{"ok": true}', False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                fake.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if fake.lose_reply:
                    return self.connection.close()
                self.send_response(302)
                self.send_header("Location", "/reply")
                self.end_headers()

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(fake.answer)

            def log_message(self, *args):
                pass

        self.url = f"http://127.0.0.1:{serve(HTTPServer(('127.0.0.1', 0), Handler), test)}/exec"

    def rows(self):
        return [row for r in self.requests for row in r["rows"]]


class EndToEndTest(TempCase):
    def setUp(self):
        super().setUp()
        for n in (1, 2, 3):
            (self.dir / f"PC{n}").mkdir()
        port = serve(log_agent.make_server(log_agent.FolderSource(self.dir / "PC3", "*.log"), KEY, "127.0.0.1", 0), self)
        data = json.loads(json.dumps(EXAMPLE))
        data["sheet"]["key"] = KEY
        data["machines"] = [{"name": "PC1", "folder": str(self.dir / "PC1")}, {"name": "PC2", "folder": str(self.dir / "PC2")},
                            {"name": "PC3", "agent": f"http://127.0.0.1:{port}", "agent_key": KEY}]
        self.google = FakeGoogle(self)
        settings = config.Config(data)
        settings.sheet_url = self.google.url
        settings.poll_seconds = 0.05
        settings.publish_seconds = 0.1
        self.engine = Engine(settings, Store(self.dir / "c.db"))
        self.engine.start()
        self.addCleanup(self.stop)
        self.web = serve(make_server(self.engine, 0), self)
        self.until(lambda: all(w.checked for w in self.engine.workers))

    def stop(self):
        self.engine.stop()
        for t in [*self.engine.workers, self.engine.publisher]:
            t.join(5)
        self.engine.store.db.close()

    def until(self, condition):
        end = time.time() + 10
        while not condition():
            self.assertLess(time.time(), end, "timed out")
            time.sleep(0.02)

    def log(self, n, text):
        with open(self.dir / f"PC{n}" / "a.log", "a") as f:
            f.write(text)

    def web_call(self, path, body=None, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{self.web}{path}", body and json.dumps(body).encode(), headers)
        with urllib.request.urlopen(request) as reply:
            return reply.read()

    def test_three_pcs_reach_the_sheet_once(self):
        for n in (1, 2, 3):
            self.log(n, f"2026-12-25 09:00:0{n} FAULT F10{n} Stop\n2026-12-25 09:00:09 INFO private detail\n")
        self.until(lambda: len(self.google.rows()) == 3 and not self.engine.store.count_waiting())
        self.assertEqual({r[1]: r[2] for r in self.google.rows()}, {"PC1": "F101", "PC2": "F102", "PC3": "F103"})
        self.assertNotIn("private", json.dumps(self.google.requests))
        self.assertAlmostEqual(min(r[0] for r in self.google.rows()), publish.serial("2026-12-25 09:00:01"))

    def test_lost_reply_is_sent_again_with_the_same_id(self):
        self.google.lose_reply = True
        self.log(1, "2026-12-25 09:00:01 FAULT F101 Stop\n")
        self.until(lambda: self.google.rows() and self.engine.publisher.error)
        self.assertEqual(self.engine.store.count_waiting(), 1)
        self.google.lose_reply = False
        self.until(lambda: not self.engine.store.count_waiting())
        self.assertEqual(len({r[7] for r in self.google.rows()}), 1)

    def test_script_error_is_shown(self):
        self.google.answer = b'{"ok": false, "error": "Wrong key."}'
        self.log(1, "2026-12-25 09:00:01 FAULT F101 Stop\n")
        self.until(lambda: "Wrong key" in self.engine.publisher.error)
        self.google.answer = b"<html>Sign in</html>"
        self.until(lambda: "Anyone" in self.engine.publisher.error)

    def test_pause_resume(self):
        ok = {"X-Collector": "1"}
        self.web_call("/api/pause", {"machine": "PC1", "paused": True}, **ok)
        time.sleep(0.2)
        self.log(1, "2026-12-25 09:00:01 FAULT F101 Stop\n")
        time.sleep(0.3)
        self.assertEqual(json.loads(self.web_call("/api/state", **ok))["records"], [])
        self.assertTrue(self.engine.store.paused("PC1"))
        self.web_call("/api/pause", {"machine": None, "paused": False}, **ok)
        self.until(lambda: len(self.google.rows()) == 1)

    def test_one_pc_off_does_not_stop_the_others(self):
        (self.dir / "PC1").rename(self.dir / "off")
        self.log(2, "2026-12-25 09:00:01 FAULT F102 Stop\n")
        self.until(lambda: self.google.rows() and self.engine.workers[0].state() == "Not reachable")

    def test_dashboard_refuses_other_sites(self):
        self.assertIn(b"Log collector", self.web_call("/"))
        self.assertIn(KEY.encode(), self.web_call("/api/script", **{"X-Collector": "1"}))
        for path, headers in (("/api/script", {}), ("/", {"Host": "evil.example"}),
                              ("/api/state", {"X-Collector": "1", "Host": "evil.example"})):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.web_call(path, **headers)
            self.assertEqual(e.exception.code, 403)
            e.exception.close()


class ConfigTest(TempCase):
    def test_created_config_loads(self):
        config.create(self.dir / "config.json", ROOT / "config.example.json")
        self.assertEqual([m.name for m in config.load(self.dir / "config.json").machines], ["PC1", "PC2", "PC3"])

    def test_backslash_hint(self):
        (self.dir / "config.json").write_text('{"machines": [{"folder": "C:\\Logs"}]}')
        with self.assertRaisesRegex(config.ConfigError, "write /"):
            config.load(self.dir / "config.json")


if __name__ == "__main__":
    unittest.main()
