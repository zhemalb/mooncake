#!/usr/bin/env python3
"""Transfer an actual MLX-LM prompt cache through two Mooncake nodes."""

import argparse
import hashlib
import json
import multiprocessing
import os
import platform
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from kt2_artifacts import source_revision
from kt2_nodes import CHECKSUM_HEADER, ROOT, request


DEFAULT_MODEL = "mlx-community/SmolLM-135M-Instruct-4bit"
DEFAULT_REVISION = "642e06afe3fab57fd6cc518637c471af0a569e1e"
BLOCK_SIZE = 256 * 1024
PROMPT = "Question: What is the capital of France?\nAnswer: The capital of France is"


@dataclass(frozen=True)
class Block:
    key: str
    size: int
    checksum: str


@dataclass(frozen=True)
class Prefix:
    producer_pid: int
    token_ids: list[int]
    metadata: dict[str, str]
    cache_checksum: str
    blocks: list[Block]
    allocated_bytes: int
    logical_bytes: int
    compacted_layers: int
    native_prefill_ms: float


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_model(model: str, revision: str | None, offline: bool) -> tuple[Path, str | None]:
    from huggingface_hub import snapshot_download

    local_path = Path(model).expanduser()
    if local_path.is_dir():
        return local_path.resolve(), None
    if model == DEFAULT_MODEL and revision is None:
        revision = DEFAULT_REVISION
    snapshot = snapshot_download(
        model,
        revision=revision,
        local_files_only=offline,
        allow_patterns=["*.json", "model*.safetensors", "tokenizer.model", "*.tiktoken", "*.txt", "*.jinja"],
    )
    model_path = Path(snapshot)
    return model_path, model_path.name


def check_offsets(cache: list, expected: int) -> list[int]:
    offsets = [int(layer.offset) for layer in cache if getattr(layer, "offset", None) is not None]
    if not offsets:
        raise RuntimeError("Cannot verify the prefix length: KV cache exposes no layer offsets")
    if any(offset != expected for offset in offsets):
        raise RuntimeError(f"KV cache offsets {offsets} do not match {expected} prefix tokens")
    return offsets


def compact_kv_layers(cache, kv_cache_type) -> int:
    compacted = 0
    for layer in cache:
        if type(layer) is not kv_cache_type:
            continue
        keys, _, offset = layer.state
        if offset < keys.shape[-2]:
            layer.state = (*layer.keys_and_values(), offset)
            compacted += 1
    return compacted


def cache_tensor_bytes(cache) -> int:
    import mlx.core as mx
    from mlx.utils import tree_flatten

    tensors = tree_flatten([layer.state for layer in cache])
    return sum(value.nbytes for _, value in tensors if isinstance(value, mx.array))


def host_metadata() -> dict:
    host = {"platform": platform.platform(), "architecture": platform.machine()}
    if platform.system() == "Darwin":
        try:
            output = subprocess.check_output(
                ["system_profiler", "SPHardwareDataType", "-json"], stderr=subprocess.DEVNULL, text=True, timeout=15,
            )
            hardware = json.loads(output)["SPHardwareDataType"][0]
            fields = ("machine_name", "chip_type", "physical_memory")
            host.update({key: hardware[key] for key in fields if key in hardware})
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
            pass
    return host


def publish_cache(node_a: str, model_path: Path, model: str, revision: str | None) -> Prefix:
    import mlx.core as mx
    from mlx_lm import load
    from mlx_lm.models.cache import KVCache, make_prompt_cache, save_prompt_cache

    with redirect_stdout(sys.stderr), tempfile.TemporaryDirectory(prefix="kt2-mlx-a-") as directory:
        network_key = f"kt2-mlx-{uuid.uuid4().hex}"
        engine, tokenizer = load(str(model_path))
        token_ids = tokenizer.encode(PROMPT, add_special_tokens=False)
        if len(token_ids) < 2:
            raise RuntimeError("The prompt must contain both a prefix and a suffix")
        prefix_ids = token_ids[:-1]
        prefix_tokens = mx.array(prefix_ids)[None]

        warmup = make_prompt_cache(engine)
        engine(prefix_tokens, cache=warmup)
        mx.eval([layer.state for layer in warmup])
        del warmup

        cache = make_prompt_cache(engine)
        started = time.perf_counter_ns()
        engine(prefix_tokens, cache=cache)
        mx.eval([layer.state for layer in cache])
        native_prefill_ms = (time.perf_counter_ns() - started) / 1e6
        check_offsets(cache, len(prefix_ids))
        allocated_bytes = cache_tensor_bytes(cache)
        compacted_layers = compact_kv_layers(cache, KVCache)
        logical_bytes = cache_tensor_bytes(cache)

        metadata = {"model": model, "prefix_tokens_sha256": sha256(json.dumps(prefix_ids).encode())}
        if revision is not None:
            metadata["revision"] = revision
        cache_file = Path(directory) / "prefix.safetensors"
        save_prompt_cache(str(cache_file), cache, metadata=metadata)
        blob = cache_file.read_bytes()

        blocks = []
        for index, start in enumerate(range(0, len(blob), BLOCK_SIZE)):
            payload = blob[start : start + BLOCK_SIZE]
            block = Block(f"{network_key}-{index:04d}", len(payload), sha256(payload))
            request(
                node_a,
                f"/blocks/{block.key}",
                method="PUT",
                body=payload,
                headers={CHECKSUM_HEADER: block.checksum, "Content-Type": "application/octet-stream"},
                status=201,
            )
            blocks.append(block)
        if not blocks:
            raise RuntimeError("Serialized prompt cache is empty")
        return Prefix(
            producer_pid=os.getpid(),
            token_ids=token_ids,
            metadata=metadata,
            cache_checksum=sha256(blob),
            blocks=blocks,
            allocated_bytes=allocated_bytes,
            logical_bytes=logical_bytes,
            compacted_layers=compacted_layers,
            native_prefill_ms=native_prefill_ms,
        )


def receive_cache(node_b: str, manifest: Prefix, expected_source: str) -> tuple[bytes, int]:
    chunks = []
    peer_bytes_total = 0
    for block in manifest.blocks:
        payload, headers = request(node_b, f"/blocks/{block.key}")
        source = headers.get("X-Block-Source")
        peer_bytes = int(headers.get("X-Peer-Bytes", -1))
        expected_peer_bytes = block.size if expected_source == "remote" else 0
        if source != expected_source or peer_bytes != expected_peer_bytes:
            raise RuntimeError(f"Unexpected source or peer bytes for {block.key}: {source}, {peer_bytes}")
        if len(payload) != block.size or sha256(payload) != block.checksum or headers.get(CHECKSUM_HEADER) != block.checksum:
            raise RuntimeError(f"Block verification failed for {block.key}")
        chunks.append(payload)
        peer_bytes_total += peer_bytes
    blob = b"".join(chunks)
    if sha256(blob) != manifest.cache_checksum:
        raise RuntimeError("Reassembled prompt cache SHA-256 does not match")
    return blob, peer_bytes_total


def next_token_id(engine, token_ids: list[int], cache=None) -> int:
    import mlx.core as mx
    from mlx_lm.generate import generate_step

    steps = generate_step(mx.array(token_ids), engine, max_tokens=1, prompt_cache=cache)
    try:
        token, _ = next(steps)
        return int(token)
    finally:
        steps.close()


def verify_on_b(node_b: str, model_path: Path, manifest: Prefix) -> dict:
    import mlx.core as mx
    from mlx_lm import load
    from mlx_lm.models.cache import load_prompt_cache

    engine, tokenizer = load(str(model_path))
    prefix_size = len(manifest.token_ids) - 1
    suffix_ids = manifest.token_ids[prefix_size:]
    baseline = next_token_id(engine, manifest.token_ids)

    with tempfile.TemporaryDirectory(prefix="kt2-mlx-b-") as directory:
        cache_file = Path(directory) / "recovered.safetensors"
        start = time.perf_counter_ns()
        blob, cold_peer_bytes = receive_cache(node_b, manifest, "remote")
        received = time.perf_counter_ns()
        cache_file.write_bytes(blob)
        cache, metadata = load_prompt_cache(str(cache_file), return_metadata=True)
        if metadata != manifest.metadata:
            raise RuntimeError("Restored model or prefix metadata do not match")
        offsets = check_offsets(cache, prefix_size)
        mx.eval([layer.state for layer in cache])
        ready = time.perf_counter_ns()
        if cache_tensor_bytes(cache) != manifest.logical_bytes:
            raise RuntimeError("Restored cache tensor size does not match the serialized prefix state")
        restored = next_token_id(engine, suffix_ids, cache)

    if restored != baseline:
        raise RuntimeError(f"Next token differs: full prompt={baseline}, restored cache={restored}")

    _, warm_peer_bytes = receive_cache(node_b, manifest, "ram")
    suffix_without_cache = next_token_id(engine, suffix_ids)
    if suffix_without_cache == baseline:
        raise RuntimeError(f"Negative control predicted the same next token {baseline} without the prefix cache")
    return {
        "prompt": PROMPT,
        "producer_pid": manifest.producer_pid,
        "consumer_pid": os.getpid(),
        "prefix_tokens": prefix_size,
        "suffix_token_ids": suffix_ids,
        "cache_layers": len(cache),
        "restored_layer_offsets": sorted(set(offsets)),
        "cache_blocks": len(manifest.blocks),
        "cache_bytes": len(blob),
        "cache_serialized_bytes": len(blob),
        "cache_allocated_bytes": manifest.allocated_bytes,
        "cache_logical_bytes": manifest.logical_bytes,
        "compacted_layers": manifest.compacted_layers,
        "cache_sha256": manifest.cache_checksum,
        "cold_peer_bytes": cold_peer_bytes,
        "warm_peer_bytes": warm_peer_bytes,
        "native_prefill_ms": round(manifest.native_prefill_ms, 3),
        "receive_and_verify_ms": round((received - start) / 1e6, 3),
        "restore_ms": round((ready - received) / 1e6, 3),
        "prefix_ready_ms": round((ready - start) / 1e6, 3),
        "full_prompt_next_token_id": baseline,
        "restored_cache_next_token_id": restored,
        "suffix_without_cache_next_token_id": suffix_without_cache,
        "next_token_text": tokenizer.decode([restored]),
        "ok": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node-a", required=True, help="HTTP endpoint that stores the prefix")
    parser.add_argument("--node-b", required=True, help="HTTP endpoint whose upstream peer is A")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="A Hugging Face model ID or local model directory")
    parser.add_argument("--revision", help="Hugging Face model revision")
    parser.add_argument("--offline", action="store_true", help="Use the cached model without querying Hugging Face")
    parser.add_argument("--rate-mib-s", type=float, help="A-to-B bandwidth cap configured by the launcher")
    args = parser.parse_args()
    node_a, node_b = args.node_a.rstrip("/"), args.node_b.rstrip("/")
    if node_a == node_b:
        parser.error("--node-a and --node-b must identify separate nodes")
    if args.rate_mib_s is not None and not 1 <= args.rate_mib_s <= 1000:
        parser.error("--rate-mib-s must be between 1 and 1000")

    with redirect_stdout(sys.stderr):
        model_path, revision = resolve_model(args.model, args.revision, args.offline)
        with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as executor:
            manifest = executor.submit(publish_cache, node_a, model_path, args.model, revision).result()
        result = verify_on_b(node_b, model_path, manifest)
    commit, revision_source = source_revision(ROOT)
    result.update(
        model=args.model,
        model_revision=revision,
        mlx_lm=version("mlx-lm"),
        mlx=version("mlx"),
        rate_mib_s=args.rate_mib_s,
        git_head_at_run=commit,
        revision_source=revision_source,
        host=host_metadata(),
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
