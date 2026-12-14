#!/usr/bin/env python3
"""Calibrate the A-to-B HTTP limiter against an in-memory loopback server."""

import argparse
import contextlib
import hashlib
import http.server
import json
import threading
import time

from benchmark_prefix import BLOCKS, BLOCK_BYTES, MIB
from kt2_artifacts import source_revision
from kt2_nodes import CHECKSUM_HEADER, HOST, ROOT, paced_link, request


@contextlib.contextmanager
def fixture():
    payload = hashlib.shake_256(b"pacer-calibration").digest(BLOCK_BYTES)
    digest = hashlib.sha256(payload).hexdigest()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path != "/blocks/calibration":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header(CHECKSUM_HEADER, digest)
            self.send_header("X-Block-Source", "ram")
            self.end_headers()
            self.wfile.write(payload)

    with http.server.ThreadingHTTPServer((HOST, 0), Handler) as server:
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        serving.start()
        try:
            yield f"http://{HOST}:{server.server_port}", payload, digest
        finally:
            server.shutdown()
            serving.join()


def fetch_prefix(url, payload, digest):
    start = time.perf_counter()
    for _ in range(BLOCKS):
        result, headers = request(url, "/blocks/calibration")
        if result != payload or headers[CHECKSUM_HEADER] != digest:
            raise RuntimeError("The HTTP fixture returned different data")
    return (time.perf_counter() - start) * 1000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")

    rows = []
    with fixture() as (upstream, payload, digest):
        for rate in (5, 10, 20):
            for repeat in range(1, args.repeats + 1):
                direct_ms = fetch_prefix(upstream, payload, digest)
                with paced_link(upstream, rate * MIB) as (link, wire):
                    elapsed_ms = fetch_prefix(link, payload, digest)
                if wire["requests"] != BLOCKS or wire["bytes"] != BLOCKS * BLOCK_BYTES:
                    raise RuntimeError(f"Incorrect proxy accounting: {wire}")
                rows.append({
                    "rate_mib_s": rate,
                    "repeat": repeat,
                    "ideal_ms": wire["bytes"] / (rate * MIB) * 1000,
                    "direct_ms": direct_ms,
                    "elapsed_ms": elapsed_ms,
                    "proxy_body_ms": wire["payload_elapsed_ms"],
                })
    revision, source = source_revision(ROOT)
    print(json.dumps({
        "git_head_at_run": revision, "revision_source": source,
        "blocks": BLOCKS, "block_bytes": BLOCK_BYTES,
        "rows": rows,
    }, indent=2))


if __name__ == "__main__":
    main()
