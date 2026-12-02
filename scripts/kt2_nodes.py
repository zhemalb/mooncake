"""Local userver nodes and a paced HTTP link for the checkpoint experiment."""

import contextlib
import http.client
import http.server
import json
import pathlib
import socket
import subprocess
import sys
import threading
import time
import urllib.request


ROOT = pathlib.Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
CHUNK_BYTES = 16 * 1024
PEER_HEADER = "X-From-Peer"
CHECKSUM_HEADER = "X-Checksum-SHA256"
LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ERROR_EXIT_GRACE_SECONDS = 0.25


def request(base_url, path, *, method="GET", body=None, headers=None, status=200):
    req = urllib.request.Request(base_url + path, data=body, method=method, headers=headers or {})
    with LOCAL_HTTP.open(req, timeout=10) as response:
        if response.status != status:
            raise RuntimeError(f"{method} {base_url}{path}: expected HTTP {status}, got {response.status}")
        return response.read(), response.headers


@contextlib.contextmanager
def node(binary, folder, peers=(), *, logs_dir=None):
    folder.mkdir()
    with socket.socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    url = f"http://{HOST}:{port}"
    config = (ROOT / "configs/static_config.yaml").read_text(encoding="utf-8")
    config = config.replace("port: $server-port", f"port: $server-port\n                address: {HOST}", 1)
    config_path = folder / "config.yaml"
    config_path.write_text(config, encoding="utf-8")
    overrides = {
        "server-port": port,
        "data-dir": str(folder / "blocks"),
        "peers": list(peers),
    }
    original = (ROOT / "configs/config_vars.yaml").read_text(encoding="utf-8")
    vars_path = folder / "vars.yaml"
    vals = "\n".join(line for line in original.splitlines() if line.partition(":")[0] not in overrides)
    vals += "\n" + "\n".join(f"{key}: {json.dumps(value)}" for key, value in overrides.items()) + "\n"
    vars_path.write_text(vals, encoding="utf-8")
    diagnostics = logs_dir / folder.name if logs_dir is not None else None
    if diagnostics is not None:
        diagnostics.mkdir()
    log_path = (diagnostics if diagnostics is not None else folder) / "node.log"
    with log_path.open("wb") as log:
        process = None
        failure = None
        stage = "startup"
        try:
            process = subprocess.Popen(
                [binary, "--config", config_path, "--config_vars", vars_path],
                stdout=log, stderr=subprocess.STDOUT, cwd=ROOT,
            )
            deadline = time.monotonic() + 10
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    request(url, "/ping")
                except (OSError, http.client.HTTPException):
                    time.sleep(0.05)
                else:
                    break
            else:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                raise RuntimeError(f"Node at {url} failed to start:\n" + "\n".join(lines[-30:]))
            stage = "runtime"
            yield url
        except BaseException as error:
            failure = error
            raise
        finally:
            before_shutdown = None
            shutdown_action = "not-started"
            cleanup_error = None
            try:
                if process is not None:
                    before_shutdown = process.poll()
                    if before_shutdown is None and failure is not None and diagnostics is not None:
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            before_shutdown = process.wait(timeout=ERROR_EXIT_GRACE_SECONDS)
                    shutdown_action = "already-exited"
                    if before_shutdown is None:
                        shutdown_action = "terminate"
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            shutdown_action = "kill"
                            process.kill()
                            process.wait(timeout=5)
            except (OSError, subprocess.SubprocessError) as error:
                cleanup_error = error
                if failure is None:
                    raise
            finally:
                if diagnostics is not None:
                    try:
                        (diagnostics / "status.json").write_text(json.dumps({
                            "pid": process.pid if process is not None else None,
                            "url": url,
                            "stage": stage,
                            "returncode_before_shutdown": before_shutdown,
                            "returncode": process.returncode if process is not None else None,
                            "shutdown_action": shutdown_action,
                            "error": repr(failure) if failure is not None else None,
                            "cleanup_error": repr(cleanup_error) if cleanup_error is not None else None,
                        }, indent=2) + "\n", encoding="utf-8")
                    except OSError as error:
                        if failure is None and cleanup_error is None:
                            raise
                        with contextlib.suppress(OSError):
                            print(f"Cannot save node status in {diagnostics}: {error}", file=sys.stderr)


@contextlib.contextmanager
def paced_link(upstream, bytes_per_second):
    upstream_host, _, upstream_port = upstream.removeprefix("http://").partition(":")
    stats = {"requests": 0, "bytes": 0, "sources": {}, "payload_elapsed_ms": 0.0}
    lock = threading.Lock()

    class Link(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            if not self.path.startswith("/blocks/"):
                self.send_error(404)
                return
            peer = http.client.HTTPConnection(upstream_host, int(upstream_port), timeout=5)
            try:
                peer.request("GET", self.path, headers={PEER_HEADER: "1"})
                reply = peer.getresponse()
                self.send_response(reply.status)
                for header in ("Content-Type", "Content-Length", CHECKSUM_HEADER):
                    if (value := reply.getheader(header)) is not None:
                        self.send_header(header, value)
                size = int(reply.getheader("Content-Length", "0"))
                if reply.getheader("Content-Length") is None:
                    self.send_header("Content-Length", "0")
                self.end_headers()
                sent = 0
                started = time.monotonic()
                while sent < size:
                    chunk = reply.read(min(CHUNK_BYTES, size - sent))
                    if not chunk:
                        raise RuntimeError("Upstream closed the body before Content-Length")
                    sent += len(chunk)
                    if reply.status == 200:
                        remaining = started + sent / bytes_per_second - time.monotonic()
                        if remaining > 0:
                            time.sleep(remaining)
                        if sent == size:
                            with lock:
                                stats["requests"] += 1
                                stats["bytes"] += sent
                                stats["payload_elapsed_ms"] += (time.monotonic() - started) * 1000
                                source = reply.getheader("X-Block-Source", "unknown")
                                stats["sources"][source] = stats["sources"].get(source, 0) + 1
                    self.wfile.write(chunk)
            finally:
                peer.close()

    with http.server.ThreadingHTTPServer((HOST, 0), Link) as server:
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        serving.start()
        try:
            yield f"http://{HOST}:{server.server_port}", stats
        finally:
            server.shutdown()
            serving.join()
