"""tak_rns.build_mesh: the passphrase -> Mesh with the epoch persisted.

The RnsTransport needs the Reticulum package (device-only), so it is not
tested here; build_mesh is pure and is."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mesh
import tak_rns


class BuildMeshTest(unittest.TestCase):
    def test_builds_a_mesh_that_round_trips(self):
        m = tak_rns.build_mesh("test-passphrase", "a1b2c3")
        peer = mesh.Mesh("d4e5f6", mesh.derive_key("test-passphrase"))
        frame = b"\x00\x01\x02"     # the mesh envelope does not parse the inner frame
        self.assertEqual(peer.unwrap(m.wrap(frame)).frame, frame)

    def test_epoch_path_persists_across_builds(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "epoch")
            first = tak_rns.build_mesh("pass", "a1b2c3", epoch_path=path)
            second = tak_rns.build_mesh("pass", "a1b2c3", epoch_path=path)
            # A restart must not reuse the previous start's counter.
            self.assertNotEqual(first._counter, second._counter)
            self.assertTrue(os.path.exists(path))

    def test_epoch_is_keyed_on_the_passphrase(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "epoch")
            a1 = tak_rns.build_mesh("passphrase-a", "a1b2c3", epoch_path=path)
            b = tak_rns.build_mesh("passphrase-b", "a1b2c3", epoch_path=path)
            a2 = tak_rns.build_mesh("passphrase-a", "a1b2c3", epoch_path=path)
            # A -> B starts B fresh; B -> A continues A's own count.
            self.assertEqual(b._counter, 0)
            self.assertEqual(a2._counter, a1._counter + 1)

    def test_no_epoch_path_starts_fresh(self):
        m = tak_rns.build_mesh("pass", "a1b2c3")
        self.assertEqual(m._counter, 0)


if __name__ == "__main__":
    unittest.main()
