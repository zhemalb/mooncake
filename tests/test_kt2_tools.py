import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from benchmark_prefix import PrefixBlock, partial_recompute_seconds, summarize, verify_recompute
from kt2_artifacts import publish_outputs, source_revision


class SummaryTest(unittest.TestCase):
    def test_submitted_series_reproduces_its_summary(self):
        for series in (".", "review-run", "review-run/demo-run"):
            with self.subTest(series=series):
                data = ROOT / "artifacts/checkpoints/02" / series
                self.assertEqual(
                    summarize(data / "measurements.jsonl", data / "config.json"),
                    (data / "summary.md").read_text(encoding="utf-8"),
                )

    def test_recompute_verifies_prepared_payload_without_generation(self):
        digest = hashlib.sha256(b"prepared").hexdigest()
        with mock.patch("benchmark_prefix.block", side_effect=AssertionError("unexpected payload generation")):
            verify_recompute([PrefixBlock("prepared", b"prepared", digest)], offset=0, budget_seconds=0)
            with self.assertRaisesRegex(RuntimeError, "modeled recomputation produced a different block"):
                verify_recompute([PrefixBlock("corrupt", b"wrong", digest)], offset=0, budget_seconds=0)

    def test_incomplete_or_duplicate_series_fails(self):
        data = ROOT / "artifacts/checkpoints/02"
        rows = (data / "measurements.jsonl").read_text(encoding="utf-8").splitlines()
        with tempfile.TemporaryDirectory() as directory:
            samples = pathlib.Path(directory) / "samples.jsonl"
            for candidate, pattern in [
                (rows[:-1], "incomplete series"),
                (rows[1:] + rows[:1] * 2, "duplicate measurement"),
            ]:
                with self.subTest(pattern=pattern):
                    samples.write_text("\n".join(candidate) + "\n", encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, pattern):
                        summarize(samples, data / "config.json")

    def test_file_only_and_non_finite_samples(self):
        data = ROOT / "artifacts/checkpoints/02"
        rows = [json.loads(line) for line in (data / "measurements.jsonl").read_text().splitlines()]
        row = next(row for row in rows if row["scenario"] == "file")
        config_data = json.loads((data / "config.json").read_text())
        config_data.update(repeats=1, rates_mib_s=[5], scenarios=["file"])
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            samples = folder / "samples.jsonl"
            config = folder / "config.json"
            config.write_text(json.dumps(config_data))
            samples.write_text(json.dumps(row) + "\n")
            self.assertIn("| file | 5 |", summarize(samples, config))
            samples.write_text(json.dumps(dict(row, elapsed_ms=float("nan"))) + "\n")
            with self.assertRaisesRegex(ValueError, "invalid elapsed_ms"):
                summarize(samples, config)

    def test_metrics_must_match_config(self):
        data = ROOT / "artifacts/checkpoints/02"
        config_data = json.loads((data / "config.json").read_text())
        with tempfile.TemporaryDirectory() as directory:
            config = pathlib.Path(directory) / "config.json"
            for overrides, field in [({"block_bytes": 1}, "request_peer_bytes"), ({"model_recompute_ms": 10}, "ideal_ms")]:
                with self.subTest(field=field):
                    config.write_text(json.dumps(dict(config_data, **overrides)))
                    with self.assertRaisesRegex(ValueError, field + " disagrees with"):
                        summarize(data / "measurements.jsonl", config)

    def test_prefetched_summary_uses_matched_control_and_paired_total(self):
        data = ROOT / "artifacts/checkpoints/02"
        config_data = json.loads((data / "config.json").read_text())
        residual_ms = partial_recompute_seconds(16, 8, 512) * 1000
        self.assertAlmostEqual(residual_ms, 246.685, places=3)
        config_data.update(
            schema_version=2, rates_mib_s=[10], scenarios=["prefetched"], model_recompute_prefetched_ms=residual_ms,
        )
        rows = [json.loads(line) for line in (data / "measurements.jsonl").read_text().splitlines()]
        remote = [row for row in rows if row["scenario"] == "prefetched" and row["rate_mib_s"] == 10]
        for row in remote:
            row.update(recomputed_blocks=0, proxy_request_body_ms=201.0, proxy_prefetch_body_ms=201.0)
        recompute = [
            dict(row, mode="recompute", elapsed_ms=250.0 + index, request_peer_bytes=0,
                 ideal_ms=residual_ms, total_peer_bytes=row["prefetch_peer_bytes"],
                 recomputed_blocks=8, proxy_request_body_ms=0.0)
            for index, row in enumerate(remote)
        ]
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            config = folder / "config.json"
            samples = folder / "samples.jsonl"
            config.write_text(json.dumps(config_data))
            samples.write_text("".join(json.dumps(row) + "\n" for row in remote))
            with self.assertRaisesRegex(ValueError, "incomplete series"):
                summarize(samples, config)
            samples.write_text("".join(json.dumps(row) + "\n" for row in remote + recompute))
            table = summarize(samples, config)
            self.assertIn("| 251.0 [250.0, 252.0] | пересчёт |", table)
            self.assertIn("| 246.7 | 498.3 [490.8, 503.1] |", table)
            config_data["schema_version"] = 3
            config.write_text(json.dumps(config_data))
            table = summarize(samples, config)
            line = next(line for line in table.splitlines() if line.startswith("| prefetched"))
            self.assertIn("| 251.0 [250.0, 252.0] | пересчёт |", line)
            self.assertTrue(line.endswith("| пересчёт (диапазоны перекрываются) |"))


class ArchiveRevisionTest(unittest.TestCase):
    def test_archive_ignores_enclosing_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = pathlib.Path(directory)
            subprocess.run(["git", "init", "-q", parent], check=True)
            subprocess.run(
                ["git", "-C", parent, "-c", "user.name=KT2 Test", "-c", "user.email=kt2@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "Unrelated revision"],
                check=True,
            )
            unpacked = parent / "unpacked"
            unpacked.mkdir()
            self.assertEqual(source_revision(unpacked), (None, "unknown"))
            marker = unpacked / ".archive-revision"
            marker.write_text("a" * 40 + "\n", encoding="ascii")
            self.assertEqual(source_revision(unpacked), ("a" * 40, "archive"))
            self.assertEqual(source_revision(parent)[1], "checkout")


class OutputTest(unittest.TestCase):
    def test_competing_process_cannot_publish_into_same_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            with publish_outputs(folder, ("measurements.jsonl",)) as staging:
                (staging / "measurements.jsonl").write_text("first\n")
                competitor = subprocess.run(
                    [sys.executable, "-B", "-c",
                     "from pathlib import Path; from kt2_artifacts import publish_outputs\n"
                     f"with publish_outputs(Path({str(folder)!r}), ('measurements.jsonl',)) as temp:\n"
                     "    (temp / 'measurements.jsonl').write_text('second')\n"],
                    cwd=SCRIPTS, capture_output=True, text=True, timeout=5,
                )
                self.assertNotEqual(competitor.returncode, 0)
                self.assertIn("another run is writing", competitor.stderr)
            self.assertEqual((folder / "measurements.jsonl").read_text(), "first\n")
            with self.assertRaisesRegex(FileExistsError, "output already exists"):
                with publish_outputs(folder, ("measurements.jsonl",)):
                    self.fail("overwrote a finished run")

    def test_publish_rolls_back_after_collision(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            with self.assertRaises(FileExistsError):
                with publish_outputs(folder, ("first", "second")) as staging:
                    (staging / "first").write_text("first")
                    (staging / "second").write_text("replacement")
                    (folder / "second").write_text("existing")
            self.assertFalse((folder / "first").exists())
            self.assertEqual((folder / "second").read_text(), "existing")


if __name__ == "__main__":
    unittest.main()
