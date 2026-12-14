import json
import pathlib
import signal
import subprocess
import sys
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from kt2_nodes import node, request


SERVER = """#!/usr/bin/env python3
import http.server
import pathlib
import sys

values = pathlib.Path(sys.argv[sys.argv.index("--config_vars") + 1]).read_text().splitlines()
port = int(next(line.split(":")[1] for line in values if line.startswith("server-port:")))

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_PUT(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        print("fixture exiting during PUT", file=sys.stderr, flush=True)
        raise SystemExit(23)

with http.server.HTTPServer(("127.0.0.1", port), Handler) as server:
    server.serve_forever()
"""


def create_server(folder):
    binary = folder / "test-node"
    binary.write_text(SERVER, encoding="utf-8")
    binary.chmod(0o700)
    return binary


class NodeLogsTest(unittest.TestCase):
    def test_benchmark_keeps_logs_and_original_error_on_node_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            binary = create_server(folder)
            logs = folder / "logs"
            out = folder / "results"
            for _ in range(2):
                result = subprocess.run(
                    [sys.executable, "-B", SCRIPTS / "benchmark_prefix.py", "--binary", binary,
                     "--out", out, "--node-logs", logs],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("http.client.RemoteDisconnected", result.stderr)

            runs = sorted(logs.iterdir())
            self.assertEqual(len(runs), 2)
            for run in runs:
                status = json.loads((run / "a/status.json").read_text(encoding="utf-8"))
                self.assertEqual(status["stage"], "runtime")
                self.assertEqual(status["returncode_before_shutdown"], 23)
                self.assertEqual(status["returncode"], 23)
                self.assertEqual(status["shutdown_action"], "already-exited")
                self.assertIn("RemoteDisconnected", status["error"])
                self.assertIn("fixture exiting during PUT", (run / "a/node.log").read_text(encoding="utf-8"))
            self.assertFalse((out / "measurements.jsonl").exists())

    def test_stand_shutdown_is_distinct_from_unexpected_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            binary = create_server(folder)
            logs = folder / "logs"
            logs.mkdir()
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                with node(binary, pathlib.Path(temp) / "a", logs_dir=logs) as url:
                    request(url, "/ping")
            status = json.loads((logs / "a/status.json").read_text(encoding="utf-8"))
            self.assertIsNone(status["returncode_before_shutdown"])
            self.assertEqual(status["returncode"], -signal.SIGTERM)
            self.assertEqual(status["shutdown_action"], "terminate")
            self.assertIsNone(status["error"])
            self.assertTrue((logs / "a/node.log").is_file())


if __name__ == "__main__":
    unittest.main()
