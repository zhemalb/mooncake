import pathlib
import subprocess
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_mlx_prefix import compact_kv_layers


class Tensor:
    def __init__(self, tokens):
        self.shape = (1, 3, tokens, 64)


class StandardCache:
    def __init__(self, capacity, offset):
        self.state = (Tensor(capacity), Tensor(capacity), offset)

    def keys_and_values(self):
        _, _, offset = self.state
        return Tensor(offset), Tensor(offset)


class OtherCacheLayout(StandardCache):
    def keys_and_values(self):
        raise AssertionError("A different cache layout must stay untouched")


class CompactCacheTest(unittest.TestCase):
    def test_slices_padding_and_preserves_layer_positions(self):
        padded = StandardCache(256, 16)
        compact = StandardCache(16, 16)
        other = OtherCacheLayout(256, 16)
        unchanged_state = compact.state
        other_layout = other.state

        self.assertEqual(compact_kv_layers([padded, compact, other], StandardCache), 1)

        keys, values, offset = padded.state
        self.assertEqual((keys.shape[-2], values.shape[-2], offset), (16, 16, 16))
        self.assertIs(compact.state, unchanged_state)
        self.assertIs(other.state, other_layout)


class DirectMlxCliTest(unittest.TestCase):
    def test_direct_command_rejects_unverified_bandwidth(self):
        endpoint = "http://127.0.0.1:18080"
        result = subprocess.run(
            [
                sys.executable, "-B", ROOT / "scripts/check_mlx_prefix.py",
                "--node-a", endpoint, "--node-b", endpoint, "--rate-mib-s", "10",
            ],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("unrecognized arguments: --rate-mib-s 10", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
