import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from ui.sequence import PARTICIPANTS, participation_day, read_participation, write
from ui.window import MainWindow


APP = QApplication.instance() or QApplication([])


class ParticipationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / 'sequence_participation.json'
        self.clock = patch('ui.window.participation_day', return_value='2026-12-02').start()
        self.addCleanup(patch.stopall)
        patch('subprocess.Popen', side_effect=AssertionError('禁止真实进程')).start()

    def window(self):
        window = MainWindow(settings_path=self.root / 'settings.json')
        self.addCleanup(window.close)
        return window

    def test_boundary_migration_and_restart(self):
        self.assertEqual(participation_day(datetime(2026, 12, 2, 20, 59, tzinfo=timezone.utc)), '2026-12-02')
        self.assertEqual(participation_day(datetime(2026, 12, 2, 21, tzinfo=timezone.utc)), '2026-12-03')
        write(self.path, {'1999': False})
        w = self.window()
        self.assertFalse(w.overview_checks['1999'].isChecked())
        self.assertFalse(w.overview_checks['endfield'].isChecked())
        self.assertEqual(read_participation(self.path)[1], '2026-12-02')
        w.close()
        self.assertFalse(self.window().overview_checks['1999'].isChecked())
        self.clock.return_value = '2026-12-03'
        self.assertTrue(all(self.window().overview_checks[game].isChecked() for game in PARTICIPANTS))

    def test_daily_reset_waits_for_queue_and_independent_run(self):
        w = self.window()
        w.overview_checks['1999'].click()
        q = w.sequence
        q.active = True
        self.clock.return_value = '2026-12-03'
        w.participation_timer.timeout.emit()
        self.assertFalse(w.overview_checks['1999'].isChecked())
        q.finish('结束')
        self.assertTrue(w.overview_checks['1999'].isChecked())
        w.overview_checks['1999'].click()
        w.single_active = '1999'
        w.single_participation = ('1999', None)
        w.m9a_session.busy = True
        self.clock.return_value = '2026-12-04'
        w.participation_timer.timeout.emit()
        self.assertFalse(w.overview_checks['1999'].isChecked())
        w.m9a_session.busy = False
        w.update_controls()
        self.assertTrue(all(read_participation(self.path)[0].values()))

    def test_independent_success_once_for_owned_run(self):
        w = self.window()
        session = w.m9a_session
        check = w.overview_checks['1999']
        for state in ('failed', 'unknown', 'stopped', 'succeeded'):
            w.single_participation = ('1999', 'old')
            session.record = dict(request_id='old' if state == 'succeeded' else 'new', upstream_outcome=state)
            w.update_controls()
            self.assertTrue(check.isChecked())
        w.single_participation = ('1999', 'old')
        session.record = dict(request_id='new', upstream_outcome='succeeded')
        w.update_controls()
        self.assertFalse(check.isChecked())
        self.assertFalse(read_participation(self.path)[0]['1999'])
        check.click()
        w.update_controls()
        self.assertTrue(read_participation(self.path)[0]['1999'])

    def test_only_current_queue_step_is_unchecked(self):
        w = self.window()
        q = w.sequence
        q.current = 'zzz'
        for stage, stopping, unchecked in (('prepare', True, False), ('next', True, False),
                                             ('prepare', False, True), ('running', False, True),
                                             ('submitted', True, True)):
            with self.subTest(stage=stage, stopping=stopping):
                w.overview_checks['zzz'].setChecked(True)
                q.active, q.stage, q.stopping = True, stage, stopping
                q.finish('结束')
                self.assertEqual(w.overview_checks['zzz'].isChecked(), not unchecked)
                self.assertTrue(w.overview_checks['endfield'].isChecked())
