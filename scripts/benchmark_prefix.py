#!/usr/bin/env python3
"""Reproduce the two-node prefix transfer experiment for checkpoint 2."""

import argparse
import collections
import hashlib
import json
import pathlib
import platform
import statistics
import subprocess
import tempfile
import time

from kt2_nodes import CHECKSUM_HEADER, ROOT, node, paced_link, request


MIB = 1024 * 1024
BLOCK_BYTES = 256 * 1024
BLOCKS = 16
PREFETCH_BLOCKS = BLOCKS // 2
RECOMPUTE_SECONDS = 0.458
SCENARIOS = ("ram", "file", "prefetched")


def block(index):
    return hashlib.shake_256(f"checkpoint-2-prefix-{index}".encode()).digest(BLOCK_BYTES)


def fetch(url, key, digest, expected_source):
    body, headers = request(url, f"/blocks/{key}")
    peer_bytes = int(headers["X-Peer-Bytes"])
    expected_bytes = BLOCK_BYTES if expected_source == "remote" else 0
    observed = (len(body), headers["X-Block-Source"], peer_bytes)
    if observed != (BLOCK_BYTES, expected_source, expected_bytes):
        raise RuntimeError(f"{key}: wrong length, source or peer bytes: {observed}")
    if headers[CHECKSUM_HEADER] != digest or hashlib.sha256(body).hexdigest() != digest:
        raise RuntimeError(f"{key}: SHA-256 mismatch")
    return peer_bytes


def milliseconds(started):
    return (time.perf_counter() - started) * 1000


def transfer_once(binary, folder, upstream, blocks, rate, scenario):
    prefetched = PREFETCH_BLOCKS if scenario == "prefetched" else 0
    with paced_link(upstream, rate * MIB) as (link, wire):
        with node(binary, folder, peers=(link,)) as receiver:
            before_fetch = time.perf_counter()
            advance_bytes = sum(fetch(receiver, key, digest, "remote") for key, digest in blocks[:prefetched])
            advance_ms = milliseconds(before_fetch) if prefetched else 0.0
            start = time.perf_counter()
            request_bytes = sum(
                fetch(receiver, key, digest, "ram" if index < prefetched else "remote")
                for index, (key, digest) in enumerate(blocks)
            )
            elapsed_ms = milliseconds(start)
            warm_bytes = sum(fetch(receiver, key, digest, "ram") for key, digest in blocks)

    expected_tier = "ssd" if scenario == "file" else "ram"
    if wire != {"requests": BLOCKS, "bytes": BLOCKS * BLOCK_BYTES, "sources": {expected_tier: BLOCKS}}:
        raise RuntimeError(f"Unexpected peer HTTP trace for {scenario}: {wire}")
    if wire["bytes"] != request_bytes + advance_bytes or warm_bytes != 0:
        raise RuntimeError("The proxy and X-Peer-Bytes disagree, or a warm read used the peer")
    predicted_ms = request_bytes / (rate * MIB) * 1000
    if elapsed_ms + 1 < predicted_ms:
        raise RuntimeError("Observed elapsed time is below the payload time at the configured cap")
    return {
        "mode": "remote", "scenario": scenario, "rate_mib_s": rate, "elapsed_ms": elapsed_ms,
        "ideal_ms": predicted_ms, "request_peer_bytes": request_bytes,
        "prefetch_peer_bytes": advance_bytes, "prefetch_ms": advance_ms,
        "total_peer_bytes": wire["bytes"], "warm_peer_bytes": warm_bytes,
        "peer_fetches": wire["requests"], "peer_sources": wire["sources"],
        "verified_blocks": len(blocks), "warm_verified_blocks": len(blocks),
    }


def recompute_once(blocks, rate):
    started = time.perf_counter()
    time.sleep(RECOMPUTE_SECONDS)
    for index, (key, digest) in enumerate(blocks):
        if hashlib.sha256(block(index)).hexdigest() != digest:
            raise RuntimeError(f"{key}: modeled recomputation produced a different block")
    return {
        "mode": "recompute", "scenario": "ram", "rate_mib_s": rate,
        "elapsed_ms": milliseconds(started), "ideal_ms": RECOMPUTE_SECONDS * 1000,
        "request_peer_bytes": 0, "prefetch_peer_bytes": 0, "prefetch_ms": 0.0,
        "total_peer_bytes": 0, "warm_peer_bytes": None, "peer_fetches": 0, "peer_sources": {},
        "verified_blocks": len(blocks), "warm_verified_blocks": None,
    }


def run_series(binary, args, folder, sink):
    payloads = [(f"prefix-{index:02}", block(index)) for index in range(BLOCKS)]
    blocks = [(key, hashlib.sha256(payload).hexdigest()) for key, payload in payloads]
    with node(binary, folder / "a") as source:
        for scenario in args.scenarios:
            for (key, payload), (_, digest) in zip(payloads, blocks):
                request(source, f"/blocks/{key}", method="PUT", status=201, body=payload,
                        headers={CHECKSUM_HEADER: digest, "Content-Type": "application/octet-stream"})
            if scenario == "file":
                for key, _ in blocks:
                    request(source, f"/blocks/{key}", method="DELETE", status=204)
            for rate in args.rates:
                for repeat in range(1, args.repeats + 1):
                    rows = [transfer_once(binary, folder / f"b-{scenario}-{rate}-{repeat}",
                                          source, blocks, rate, scenario)]
                    if scenario == "ram":
                        rows.append(recompute_once(blocks, rate))
                    for row in rows:
                        row["repeat"] = repeat
                        print(json.dumps(row, sort_keys=True), file=sink, flush=True)
                        print(
                            f"{scenario:10} {rate:>3g} MiB/s #{repeat}: "
                            f"{row['mode']:9} {row['elapsed_ms']:7.1f} ms, "
                            f"peer bytes {row['request_peer_bytes']:,}, "
                            f"SHA-256 {row['verified_blocks']}/{BLOCKS}",
                            flush=True,
                        )


def format_ms(values):
    return f"{statistics.median(values):.1f} [{min(values):.1f}, {max(values):.1f}]"


def summarize(raw):
    grouped = collections.defaultdict(list)
    for line in raw.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        grouped[row["scenario"], row["rate_mib_s"], row["mode"]].append(row)
    if not grouped:
        raise ValueError(f"No measurements in {raw}")
    lines = [
        "| Сценарий | МиБ/с | Расчёт, мс | Получение, мс | Сверх расчёта, мс | Пересчёт, мс | Быстрее в запросе | A → B, байт | До запроса, байт | До запроса, мс |",
        "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ]
    for scenario in SCENARIOS:
        rates = sorted(rate for tier, rate, mode in grouped if tier == scenario and mode == "remote")
        for rate in rates:
            remote = grouped[scenario, rate, "remote"]
            baseline = grouped.get(("ram", rate, "recompute"), [])
            times = [r["elapsed_ms"] for r in remote]
            recalc = [r["elapsed_ms"] for r in baseline]
            prefetch = [r["prefetch_ms"] for r in remote]
            expected = remote[0]["ideal_ms"]
            median_remote = statistics.median(times)
            winner = "—"
            if recalc:
                delta_ms = median_remote - statistics.median(recalc)
                winner = "получение" if delta_ms < 0 else "пересчёт" if delta_ms > 0 else "одинаково"
            lines.append(
                f"| {scenario} | {rate:g} | {expected:.1f} | {format_ms(times)} | {median_remote - expected:+.1f} | "
                f"{format_ms(recalc) if recalc else '—'} | {winner} | "
                f"{remote[0]['request_peer_bytes']} | {remote[0]['prefetch_peer_bytes']} | "
                f"{format_ms(prefetch) if any(prefetch) else '—'} |"
            )
    return "\n".join(lines) + "\n"


def metadata(args, binary):
    hw = {}
    if platform.system() == "Darwin":
        output = subprocess.check_output(["system_profiler", "SPHardwareDataType", "-json"], text=True, timeout=15)
        hardware = json.loads(output)["SPHardwareDataType"][0]
        hw = {key: hardware[key] for key in ("machine_name", "chip_type", "physical_memory", "number_processors")
              if key in hardware}
    build = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    return {
        "host": hw, "platform": platform.platform(), "python": platform.python_version(),
        "git_head_at_run": build, "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "userver": "v3.2", "blocks": BLOCKS, "tokens_per_block": 512, "block_bytes": BLOCK_BYTES,
        "prefetch_blocks": PREFETCH_BLOCKS, "rates_mib_s": args.rates, "repeats": args.repeats,
        "scenarios": args.scenarios, "model_recompute_ms": RECOMPUTE_SECONDS * 1000,
        "link": "HTTP proxy paces response payload in 16 KiB chunks; 1 sequential reader",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=pathlib.Path, default=ROOT / "build/cache_node")
    parser.add_argument("--out", type=pathlib.Path, default=ROOT / "artifacts/checkpoints/02")
    parser.add_argument("--rates", nargs="+", type=float, default=[5, 10, 20], metavar="MIB_S")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument("--summarize", type=pathlib.Path, metavar="JSONL")
    parser.add_argument("--mlx-python", type=pathlib.Path, metavar="PYTHON")
    parser.add_argument("--mlx-model")
    args = parser.parse_args()
    if args.summarize:
        print(summarize(args.summarize), end="")
        return
    binary = args.binary.resolve(strict=True)
    if bool(args.mlx_python) != bool(args.mlx_model):
        parser.error("--mlx-python and --mlx-model must be specified together")
    if args.repeats < 1 or any(not 1 <= rate <= 1000 for rate in args.rates):
        parser.error("--repeats must be positive and --rates must be between 1 and 1000 MiB/s")
    if len(set(args.rates)) != len(args.rates) or len(set(args.scenarios)) != len(args.scenarios):
        parser.error("rates and scenarios must be distinct")
    args.out.mkdir(parents=True, exist_ok=True)
    names = ("mlx.json",) if args.mlx_python else ("config.json", "measurements.jsonl", "summary.md")
    if any((args.out / name).exists() for name in names):
        parser.error("output already exists, choose another --out directory")
    with tempfile.TemporaryDirectory(prefix="mooncake-kt2-") as directory:
        folder = pathlib.Path(directory)
        if args.mlx_python:
            with node(binary, folder / "mlx-a") as a, node(binary, folder / "mlx-b", peers=(a,)) as b:
                result = subprocess.run(
                    [args.mlx_python.absolute(), ROOT / "scripts/check_mlx_prefix.py",
                     "--node-a", a, "--node-b", b, "--model", args.mlx_model],
                    check=True, stdout=subprocess.PIPE, text=True,
                )
                formatted = json.dumps(json.loads(result.stdout), ensure_ascii=False, indent=2) + "\n"
                (args.out / "mlx.json").write_text(formatted, encoding="utf-8")
                print(formatted, end="")
        else:
            with tempfile.TemporaryDirectory(prefix=".staging-", dir=args.out) as staging_dir:
                staging = pathlib.Path(staging_dir)
                config = json.dumps(metadata(args, binary), indent=2) + "\n"
                (staging / "config.json").write_text(config, encoding="utf-8")
                raw = staging / "measurements.jsonl"
                with raw.open("w", encoding="utf-8") as sink:
                    run_series(binary, args, folder, sink)
                report = summarize(raw)
                (staging / "summary.md").write_text(report, encoding="utf-8")
                for name in names:
                    (staging / name).replace(args.out / name)
            print("\n" + report)


if __name__ == "__main__":
    main()
