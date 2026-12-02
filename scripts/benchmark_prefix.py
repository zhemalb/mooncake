#!/usr/bin/env python3
"""Reproduce the two-node prefix transfer experiment for checkpoint 2."""

import argparse
import collections
import contextlib
import hashlib
import json
import math
import pathlib
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

from kt2_artifacts import publish_outputs, source_revision
from kt2_nodes import CHECKSUM_HEADER, ROOT, node, paced_link, request


MIB = 1024 * 1024
BLOCK_BYTES = 256 * 1024
BLOCKS = 16
TOKENS_PER_BLOCK = 512
PREFETCH_BLOCKS = BLOCKS // 2
RECOMPUTE_SECONDS = 0.458
MODEL_LAYERS = 80
MODEL_WIDTH = 8192
MODEL_ATTENTION_FACTOR = 4
MODEL_LINEAR_FACTOR = 22
MODEL_FLOPS = 8 * 312 * 10**12
SCENARIOS = ("ram", "file", "prefetched")


@dataclass(frozen=True)
class PrefixBlock:
    key: str
    payload: bytes
    digest: str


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


def partial_recompute_seconds(block_count, prefetched_blocks, tokens_per_block):
    n = block_count * tokens_per_block
    p = prefetched_blocks * tokens_per_block
    attention = MODEL_ATTENTION_FACTOR * (n * n - p * p) * MODEL_WIDTH
    linear = MODEL_LINEAR_FACTOR * (n - p) * MODEL_WIDTH**2
    return MODEL_LAYERS * (attention + linear) / MODEL_FLOPS


def verify_recompute(blocks, offset, budget_seconds):
    deadline = time.perf_counter() + budget_seconds
    while (remaining := deadline - time.perf_counter()) > 0:
        time.sleep(remaining)
    for prepared in blocks[offset:]:
        if hashlib.sha256(prepared.payload).hexdigest() != prepared.digest:
            raise RuntimeError(f"{prepared.key}: modeled recomputation produced a different block")


def transfer_once(binary, folder, upstream, blocks, rate, scenario, mode="remote", *, logs_dir=None):
    prefetched = PREFETCH_BLOCKS if scenario == "prefetched" else 0
    recomputed = len(blocks) - prefetched if mode == "recompute" else 0
    with paced_link(upstream, rate * MIB) as (link, wire):
        with node(binary, folder, peers=(link,), logs_dir=logs_dir) as receiver:
            before_fetch = time.perf_counter()
            advance_bytes = sum(fetch(receiver, b.key, b.digest, "remote") for b in blocks[:prefetched])
            advance_ms = milliseconds(before_fetch) if prefetched else 0.0
            advance_proxy_ms = wire["payload_elapsed_ms"]
            start = time.perf_counter()
            for b in blocks[:prefetched]:
                fetch(receiver, b.key, b.digest, "ram")
            if mode == "remote":
                request_bytes = sum(fetch(receiver, b.key, b.digest, "remote") for b in blocks[prefetched:])
                predicted_ms = request_bytes / (rate * MIB) * 1000
            else:
                request_bytes = 0
                budget_seconds = partial_recompute_seconds(len(blocks), prefetched, TOKENS_PER_BLOCK)
                verify_recompute(blocks, prefetched, budget_seconds)
                predicted_ms = budget_seconds * 1000
            elapsed_ms = milliseconds(start)
            request_proxy_ms = wire["payload_elapsed_ms"] - advance_proxy_ms
            warm_bytes = None
            if mode == "remote":
                warm_bytes = sum(fetch(receiver, b.key, b.digest, "ram") for b in blocks)

    expected_tier = "ssd" if scenario == "file" else "ram"
    wire_blocks = len(blocks) - recomputed
    if (wire["requests"] != wire_blocks or wire["bytes"] != wire_blocks * BLOCK_BYTES
            or wire["sources"] != {expected_tier: wire_blocks}):
        raise RuntimeError(f"Unexpected peer HTTP trace for {scenario}: {wire}")
    if wire["bytes"] != request_bytes + advance_bytes or (mode == "remote" and warm_bytes != 0):
        raise RuntimeError("The proxy and X-Peer-Bytes disagree, or a warm read used the peer")
    if elapsed_ms + 1 < predicted_ms:
        raise RuntimeError("Observed elapsed time is below the modeled duration")
    return {
        "mode": mode, "scenario": scenario, "rate_mib_s": rate, "elapsed_ms": elapsed_ms,
        "ideal_ms": predicted_ms, "request_peer_bytes": request_bytes,
        "prefetch_peer_bytes": advance_bytes, "prefetch_ms": advance_ms,
        "total_peer_bytes": wire["bytes"], "warm_peer_bytes": warm_bytes,
        "peer_fetches": wire["requests"], "peer_sources": wire["sources"],
        "verified_blocks": len(blocks), "warm_verified_blocks": len(blocks) if mode == "remote" else None,
        "recomputed_blocks": recomputed, "proxy_request_body_ms": request_proxy_ms,
        "proxy_prefetch_body_ms": advance_proxy_ms,
    }


def recompute_once(blocks, rate):
    started = time.perf_counter()
    verify_recompute(blocks, 0, RECOMPUTE_SECONDS)
    return {
        "mode": "recompute", "scenario": "ram", "rate_mib_s": rate,
        "elapsed_ms": milliseconds(started), "ideal_ms": RECOMPUTE_SECONDS * 1000,
        "request_peer_bytes": 0, "prefetch_peer_bytes": 0, "prefetch_ms": 0.0,
        "total_peer_bytes": 0, "warm_peer_bytes": None, "peer_fetches": 0, "peer_sources": {},
        "verified_blocks": len(blocks), "warm_verified_blocks": None,
        "recomputed_blocks": len(blocks), "proxy_request_body_ms": 0.0, "proxy_prefetch_body_ms": 0.0,
    }


def run_series(binary, args, folder, sink, *, logs_dir=None):
    blocks = []
    for index in range(BLOCKS):
        payload = block(index)
        blocks.append(PrefixBlock(f"prefix-{index:02}", payload, hashlib.sha256(payload).hexdigest()))
    with node(binary, folder / "a", logs_dir=logs_dir) as source:
        for scenario in args.scenarios:
            for b in blocks:
                request(source, f"/blocks/{b.key}", method="PUT", status=201, body=b.payload,
                        headers={CHECKSUM_HEADER: b.digest, "Content-Type": "application/octet-stream"})
            if scenario == "file":
                for b in blocks:
                    request(source, f"/blocks/{b.key}", method="DELETE", status=204)
            for rate in args.rates:
                for repeat in range(1, args.repeats + 1):
                    rows = [transfer_once(binary, folder / f"b-{scenario}-{rate}-{repeat}",
                                          source, blocks, rate, scenario, logs_dir=logs_dir)]
                    if scenario == "ram":
                        rows.append(recompute_once(blocks, rate))
                    if scenario == "prefetched":
                        rows.append(transfer_once(binary, folder / f"b-recompute-{rate}-{repeat}",
                                                  source, blocks, rate, scenario, mode="recompute", logs_dir=logs_dir))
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


def measurement_groups(raw, config_path):
    config = json.loads(config_path.read_text(encoding="utf-8"))
    version = config.get("schema_version", 1)
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError(f"{config_path}: unknown measurement schema version")
    repeats = config["repeats"]
    rates = config["rates_mib_s"]
    scenarios = config["scenarios"]
    if type(repeats) is not int or repeats < 1:
        raise ValueError(f"{config_path}: repeats must be a positive integer")
    if not rates or any(type(rate) not in (int, float) or not 1 <= rate <= 1000 for rate in rates):
        raise ValueError(f"{config_path}: rates must be between 1 and 1000 MiB/s")
    if not scenarios or any(scenario not in SCENARIOS for scenario in scenarios):
        raise ValueError(f"{config_path}: unknown or missing scenarios")
    if len(set(rates)) != len(rates) or len(set(scenarios)) != len(scenarios):
        raise ValueError(f"{config_path}: duplicate rates or scenarios")
    block_count = config["blocks"]
    block_bytes = config["block_bytes"]
    prefetch_count = config["prefetch_blocks"]
    recompute_ms = config["model_recompute_ms"]
    if (type(block_count) is not int or block_count < 1 or type(block_bytes) is not int or block_bytes < 1
            or type(prefetch_count) is not int or not 0 <= prefetch_count <= block_count):
        raise ValueError(f"{config_path}: invalid block or prefetch size")
    if type(recompute_ms) not in (int, float) or not math.isfinite(recompute_ms) or recompute_ms <= 0:
        raise ValueError(f"{config_path}: invalid modeled recompute time")
    if version >= 2:
        tokens_per_block = config["tokens_per_block"]
        if type(tokens_per_block) is not int or tokens_per_block < 1:
            raise ValueError(f"{config_path}: invalid block token count")
        residual_ms = partial_recompute_seconds(block_count, prefetch_count, tokens_per_block) * 1000
        configured_residual = config["model_recompute_prefetched_ms"]
        if type(configured_residual) not in (int, float) or not math.isclose(
            configured_residual, residual_ms, rel_tol=1e-9
        ):
            raise ValueError(f"{config_path}: modeled residual time disagrees with block counts")
    prefix_bytes = block_count * block_bytes

    pending = {
        (scenario, rate, mode, repeat)
        for scenario in scenarios
        for rate in rates
        for mode in (("remote", "recompute") if scenario == "ram" or (version >= 2 and scenario == "prefetched")
                     else ("remote",))
        for repeat in range(1, repeats + 1)
    }
    grouped = collections.defaultdict(list)
    for line_no, line in enumerate(raw.read_text(encoding="utf-8").splitlines(), 1):
        row = json.loads(line)
        scenario, rate, mode = group = row["scenario"], row["rate_mib_s"], row["mode"]
        repeat = row["repeat"]
        identity = (*group, repeat)
        if type(row["rate_mib_s"]) not in (int, float) or type(repeat) is not int or identity not in pending:
            raise ValueError(f"{raw}:{line_no}: unexpected or duplicate measurement {identity}")
        pending.remove(identity)
        for field in ("elapsed_ms", "ideal_ms", "prefetch_ms"):
            value = row[field]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{raw}:{line_no}: invalid {field}")
        advance_bytes = prefetch_count * block_bytes if scenario == "prefetched" else 0
        request_bytes = prefix_bytes - advance_bytes if mode == "remote" else 0
        total_bytes = advance_bytes + request_bytes
        if mode == "remote":
            ideal_ms = request_bytes / (rate * MIB) * 1000
        else:
            ideal_ms = residual_ms if scenario == "prefetched" else recompute_ms
        for field, expected_bytes in {
            "request_peer_bytes": request_bytes,
            "prefetch_peer_bytes": advance_bytes,
            "total_peer_bytes": total_bytes,
        }.items():
            if type(row[field]) is not int or row[field] != expected_bytes:
                raise ValueError(f"{raw}:{line_no}: {field} disagrees with the configuration")
        if not math.isclose(row["ideal_ms"], ideal_ms, rel_tol=1e-9):
            raise ValueError(f"{raw}:{line_no}: ideal_ms disagrees with the configuration")
        if version >= 2:
            expected_blocks = 0 if mode == "remote" else block_count - advance_bytes // block_bytes
            recomputed_blocks = row["recomputed_blocks"]
            if type(recomputed_blocks) is not int or recomputed_blocks != expected_blocks:
                raise ValueError(f"{raw}:{line_no}: recomputed_blocks disagrees with the configuration")
            for field, measured, phase_bytes in (
                ("proxy_request_body_ms", row["elapsed_ms"], request_bytes),
                ("proxy_prefetch_body_ms", row["prefetch_ms"], advance_bytes),
            ):
                value = row[field]
                if (type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= measured + 1
                        or (value == 0) != (phase_bytes == 0)):
                    raise ValueError(f"{raw}:{line_no}: invalid {field}")
        grouped[group].append(row)
    if pending:
        example = min(pending)
        raise ValueError(f"{raw}: incomplete series, missing {len(pending)} measurement(s), including {example}")
    return grouped, config, version


def comparison(receive, recompute, *, mark_overlap):
    if not recompute:
        return "—"
    delta_ms = statistics.median(receive) - statistics.median(recompute)
    winner = "получение" if delta_ms < 0 else "пересчёт" if delta_ms > 0 else "одинаково"
    if (mark_overlap and len(receive) > 1 and len(recompute) > 1
            and max(min(receive), min(recompute)) <= min(max(receive), max(recompute))):
        winner += " (диапазоны перекрываются)"
    return winner


def summarize(raw, config_path):
    grouped, config, version = measurement_groups(raw, config_path)
    lines = [
        "| Сценарий | МиБ/с | Расчёт, мс | Получение, мс | Сверх расчёта, мс | Пересчёт, мс | Быстрее в запросе | A → B, байт | До запроса, байт | До запроса, мс |",
        "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ]
    if version >= 2:
        lines[0] += (
            " Модель пересчёта, мс | Прогрев + получение, мс | Прогрев + пересчёт, мс | "
            "Участок тела прокси в запросе, мс |"
        )
        lines[1] += "---:|---:|---:|---:|"
    if version >= 3:
        lines[0] += " Быстрее с учётом прогрева |"
        lines[1] += "---|"
    for scenario in SCENARIOS:
        rates = sorted(rate for tier, rate, mode in grouped if tier == scenario and mode == "remote")
        for rate in rates:
            remote = grouped[scenario, rate, "remote"]
            baseline_scenario = "prefetched" if version >= 2 and scenario == "prefetched" else "ram"
            baseline = grouped.get((baseline_scenario, rate, "recompute"), [])
            times = [r["elapsed_ms"] for r in remote]
            recalc = [r["elapsed_ms"] for r in baseline]
            prefetch = [r["prefetch_ms"] for r in remote]
            expected = remote[0]["ideal_ms"]
            median_remote = statistics.median(times)
            winner = comparison(times, recalc, mark_overlap=version >= 2)
            line = (
                f"| {scenario} | {rate:g} | {expected:.1f} | {format_ms(times)} | {median_remote - expected:+.1f} | "
                f"{format_ms(recalc) if recalc else '—'} | {winner} | "
                f"{remote[0]['request_peer_bytes']} | {remote[0]['prefetch_peer_bytes']} | "
                f"{format_ms(prefetch) if any(prefetch) else '—'} |"
            )
            if version >= 2:
                model_ms = (config["model_recompute_prefetched_ms"] if scenario == "prefetched"
                            else config["model_recompute_ms"])
                receive_total = [r["prefetch_ms"] + r["elapsed_ms"] for r in remote]
                recompute_total = [r["prefetch_ms"] + r["elapsed_ms"] for r in baseline]
                proxy = [r["proxy_request_body_ms"] for r in remote]
                line += (
                    f" {model_ms:.1f} | {format_ms(receive_total)} | "
                    f"{format_ms(recompute_total) if recompute_total else '—'} | {format_ms(proxy)} |"
                )
                if version >= 3:
                    line += f" {comparison(receive_total, recompute_total, mark_overlap=True)} |"
            lines.append(line)
    return "\n".join(lines) + "\n"


def metadata(args, binary):
    hw = {}
    if platform.system() == "Darwin":
        output = subprocess.check_output(["system_profiler", "SPHardwareDataType", "-json"], text=True, timeout=15)
        hardware = json.loads(output)["SPHardwareDataType"][0]
        hw = {key: hardware[key] for key in ("machine_name", "chip_type", "physical_memory", "number_processors")
              if key in hardware}
    revision, revision_source = source_revision(ROOT)
    return {
        "schema_version": 3,
        "host": hw, "platform": platform.platform(), "python": platform.python_version(),
        "git_head_at_run": revision, "revision_source": revision_source,
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "userver": "v3.2", "blocks": BLOCKS, "tokens_per_block": TOKENS_PER_BLOCK, "block_bytes": BLOCK_BYTES,
        "prefetch_blocks": PREFETCH_BLOCKS, "rates_mib_s": args.rates, "repeats": args.repeats,
        "scenarios": args.scenarios, "model_recompute_ms": RECOMPUTE_SECONDS * 1000,
        "model_recompute_prefetched_ms": partial_recompute_seconds(BLOCKS, PREFETCH_BLOCKS, TOKENS_PER_BLOCK) * 1000,
        "link": "HTTP proxy paces response payload in 16 KiB chunks; 1 sequential reader",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=pathlib.Path, default=ROOT / "build/cache_node")
    parser.add_argument("--out", type=pathlib.Path, default=ROOT / "artifacts/checkpoints/02")
    parser.add_argument("--node-logs", type=pathlib.Path, metavar="DIR",
                        help="keep node output and exit status under a unique run directory inside DIR")
    parser.add_argument("--rates", nargs="+", type=float, default=[5, 10, 20], metavar="MIB_S")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument("--summarize", type=pathlib.Path, metavar="JSONL")
    parser.add_argument("--summary-config", type=pathlib.Path, metavar="CONFIG",
                        help="configuration for --summarize (defaults to config.json beside the JSONL)")
    parser.add_argument("--mlx-python", type=pathlib.Path, metavar="PYTHON")
    parser.add_argument("--mlx-model")
    parser.add_argument("--mlx-rate", type=float, metavar="MIB_S")
    args = parser.parse_args()
    if args.summarize:
        if args.node_logs is not None:
            parser.error("--node-logs requires a benchmark run")
        config_path = args.summary_config or args.summarize.with_name("config.json")
        try:
            print(summarize(args.summarize, config_path), end="")
        except (OSError, ValueError, TypeError, KeyError) as error:
            parser.error(str(error))
        return
    if args.summary_config:
        parser.error("--summary-config requires --summarize")
    binary = args.binary.resolve(strict=True)
    if bool(args.mlx_python) != bool(args.mlx_model):
        parser.error("--mlx-python and --mlx-model must be specified together")
    if args.mlx_rate is not None and (not args.mlx_python or not 1 <= args.mlx_rate <= 1000):
        parser.error("--mlx-rate requires MLX options and a value between 1 and 1000 MiB/s")
    if args.repeats < 1 or any(not 1 <= rate <= 1000 for rate in args.rates):
        parser.error("--repeats must be positive and --rates must be between 1 and 1000 MiB/s")
    if len(set(args.rates)) != len(args.rates) or len(set(args.scenarios)) != len(args.scenarios):
        parser.error("rates and scenarios must be distinct")
    names = ("mlx.json",) if args.mlx_python else ("config.json", "measurements.jsonl", "summary.md")
    try:
        with publish_outputs(args.out, names) as staging, tempfile.TemporaryDirectory(prefix="mooncake-kt2-") as directory:
            logs_dir = None
            if args.node_logs is not None:
                logs_root = args.node_logs.resolve()
                logs_root.mkdir(parents=True, exist_ok=True)
                logs_dir = pathlib.Path(tempfile.mkdtemp(prefix="run-", dir=logs_root))
                print(f"Node logs: {logs_dir}", file=sys.stderr)
            report = run(args, binary, staging, pathlib.Path(directory), logs_dir=logs_dir)
    except FileExistsError as error:
        parser.error(str(error))
    print(report, end="")


def run(args, binary, staging, folder, *, logs_dir=None):
    if args.mlx_python:
        with node(binary, folder / "mlx-a", logs_dir=logs_dir) as a:
            link = (paced_link(a, args.mlx_rate * MIB) if args.mlx_rate is not None
                    else contextlib.nullcontext((a, None)))
            with link as (peer, wire), node(binary, folder / "mlx-b", peers=(peer,), logs_dir=logs_dir) as b:
                outcome = subprocess.run(
                    [args.mlx_python.absolute(), ROOT / "scripts/check_mlx_prefix.py",
                     "--node-a", a, "--node-b", b, "--model", args.mlx_model],
                    check=True, stdout=subprocess.PIPE, text=True,
                )
                result = json.loads(outcome.stdout)
                result.update(rate_mib_s=None, proxy_peer_bytes=None, proxy_peer_requests=None,
                              proxy_body_ms=None, proxy_ideal_body_ms=None)
                if wire is not None:
                    if (not wire["bytes"] == result["cache_serialized_bytes"] == result["cold_peer_bytes"] > 0
                            or wire["requests"] != result["cache_blocks"] or result["warm_peer_bytes"] != 0):
                        raise RuntimeError("The MLX cache transfer and the proxy counters disagree")
                    ideal_ms = wire["bytes"] / (args.mlx_rate * MIB) * 1000
                    if wire["payload_elapsed_ms"] + 1 < ideal_ms:
                        raise RuntimeError("The MLX proxy body time is below the configured cap")
                    result.update(rate_mib_s=args.mlx_rate, proxy_peer_bytes=wire["bytes"],
                                  proxy_peer_requests=wire["requests"], proxy_body_ms=wire["payload_elapsed_ms"],
                                  proxy_ideal_body_ms=ideal_ms)
        formatted = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        (staging / "mlx.json").write_text(formatted, encoding="utf-8")
        return formatted

    config_path = staging / "config.json"
    config_path.write_text(json.dumps(metadata(args, binary), indent=2) + "\n", encoding="utf-8")
    raw = staging / "measurements.jsonl"
    with raw.open("w", encoding="utf-8") as sink:
        run_series(binary, args, folder, sink, logs_dir=logs_dir)
    report = summarize(raw, config_path)
    (staging / "summary.md").write_text(report, encoding="utf-8")
    return "\n" + report


if __name__ == "__main__":
    main()
