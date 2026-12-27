"""GitOps inputs must not be inferred from legacy dev file presence."""
import sys
from pathlib import Path
import unittest
import tempfile

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


class PinnedInputs(unittest.TestCase):
    def test_template_rejects_other_source(self):
        import pinned_inputs
        with self.assertRaises(ValueError):
            pinned_inputs.daily('kind: Pod')

    def test_artifacts_bound_to_plan(self):
        import pinned_inputs
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frozen = pinned_inputs.freeze(root, {'default.conf': b'first'}, 'a'*40)
            self.assertEqual(pinned_inputs.read(root, frozen, 'default.conf', 'a'*40), b'first')
            with self.assertRaises(ValueError):
                pinned_inputs.read(root, frozen, 'default.conf', 'b'*40)
            (root/'default.conf').write_bytes(b'second')
            with self.assertRaises(ValueError):
                pinned_inputs.read(root, frozen, 'default.conf', 'a'*40)
