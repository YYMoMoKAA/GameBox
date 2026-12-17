import logging
import unittest
from pathlib import Path
from unittest.mock import patch

import temp_cleanup as helper


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.folder = helper.FixtureDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.entry = self.root / 'sample.JSON.tmp'
        self.entry.touch()
        self.error = OSError(41, 'not empty', str(self.root))
        self.error.winerror = 145
        self.enterContext(patch.object(helper, 'platform', 'nt'))
        self.wait = self.enterContext(patch.object(helper, 'sleep'))
        self.enterContext(patch.object(helper, 'monotonic', return_value=0))
        self.log = self.enterContext(patch.object(helper, 'log', spec=logging.Logger))

    def simulate(self, error):
        # Exercise the real cleanup() finalizer path, replacing only this fixture's deletion.
        return self.enterContext(patch.object(self.folder, '_rmtree', side_effect=error))

    def test_normal(self):
        self.folder.cleanup()
        self.assertFalse(self.root.exists())
        self.wait.assert_not_called()

    def test_transient(self):
        remove = self.folder._rmtree
        self.wait.side_effect = lambda delay: self.entry.unlink()
        def delete(name, **kwargs):
            if self.entry.exists():
                raise self.error
            remove(name, **kwargs)
        calls = self.simulate(delete)
        self.folder.cleanup()
        self.assertEqual(calls.call_count, 2)
        self.assertFalse(self.root.exists())
        self.assertNotIn(str(self.root), self.error.__notes__[0])

    def test_persistent(self):
        calls = self.simulate(self.error)
        with self.assertRaises(OSError) as caught:
            self.folder.cleanup()
        self.assertIs(caught.exception, self.error)
        self.assertIn(self.entry.name, self.error.__notes__[-1])
        self.assertTrue(self.entry.exists())
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(self.wait.call_count, 4)
        self.assertLessEqual(sum(c.args[0] for c in self.wait.call_args_list), 0.015)

    def test_deadline(self):
        self.simulate(self.error)
        with patch.object(helper, 'monotonic', side_effect=[0, 0.020]):
            with self.assertRaises(OSError):
                self.folder.cleanup()
        self.wait.assert_not_called()

    def test_other_error(self):
        self.error.winerror = 5
        self.simulate(self.error)
        with self.assertRaises(OSError) as caught:
            self.folder.cleanup()
        self.assertIs(caught.exception, self.error)
        self.wait.assert_not_called()

    def test_outside(self):
        with helper.TemporaryDirectory() as other:
            marker = Path(other) / 'keep'
            marker.touch()
            self.error.filename = other
            calls = self.simulate(self.error)
            with self.assertRaises(OSError):
                self.folder.cleanup()
            self.assertTrue(marker.exists())
            self.assertEqual(calls.call_count, 1)
            self.wait.assert_not_called()

    def test_retry_failure_propagates(self):
        self.entry.unlink()
        calls = self.simulate(self.error)
        with self.assertRaises(OSError):
            self.folder.cleanup()
        self.assertEqual(calls.call_count, 2)
