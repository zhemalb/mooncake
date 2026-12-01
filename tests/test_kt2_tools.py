import json
import pathlib
import subprocess
import sys
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from benchmark_prefix import summarize
from kt2_artifacts import publish_outputs, source_revision


class SummaryTest(unittest.TestCase):
    def test_submitted_series_reproduces_its_summary(self):
        data = ROOT / "artifacts/checkpoints/02"
        self.assertEqual(
            summarize(data / "measurements.jsonl", data / "config.json"),
            (data / "summary.md").read_text(encoding="utf-8"),
        )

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


class ArchiveRevisionTest(unittest.TestCase):
    def test_archive_ignores_enclosing_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = pathlib.Path(directory)
            subprocess.run(["git", "init", "-q", parent], check=True)
            subprocess.run(
                ["git", "-C", parent, "-c", "user.name=KT2 Test", "-c", "user.email=kt2@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "Unrelated revision"],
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
