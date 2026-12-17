"""今日结果、启动保护及历史归档的离线样本。"""
import json
import os
from datetime import datetime
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from config import save_settings
from games.starrail import CommandResult
from ui.data import has_active_worker, read_history, read_snapshot, archive_dir, save_game_close
from ui.window import MainWindow

APP = QApplication.instance() or QApplication([])


class TodayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli = self.root/'m7a.exe'
        for name in ['m7a.exe','config.yaml','assets/config/version.txt']:
            p=self.root/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text('fixture')
        (self.root/'config.yaml').write_text('refresh_hour: 4', encoding='utf-8')
        self.runs=self.root/'logs/runs'
        self.runs.mkdir(parents=True)
        for name,value in [('ui.data.ARCHIVE_ROOT',self.root/'archive'),
                           ('ui.data.worker_state',Mock(return_value='exited')),
                           ('ui.session.Session.history',Mock(return_value=False)),
                           ('games.starrail.subprocess.run',Mock(side_effect=AssertionError('禁止真实 CLI')))]:
            p=patch(name,value)
            p.start()
            self.addCleanup(p.stop)

    def record(self, suffix='aaaa', status='success', started='2026-11-06T09:00:00+08:00', **changes):
        run_id='20261106-090000-'+suffix
        data=dict(schema=1,run_id=run_id,task='routine',version='v2026.11.20',status=status,
                  started_at=started,ended_at=started if status!='running' else None,
                  exit_code=0 if status=='success' else (6 if status=='stopped' else 1),
                  pid=123,pid_create_time=1.0,lock='acquired')
        data.update(changes)
        p=self.runs/(run_id+'.json')
        p.write_text(json.dumps(data),encoding='utf-8')
        return p,data

    def window(self):
        settings = self.root/'settings.json'
        save_settings(self.cli, path=settings)
        window=MainWindow(settings_path=settings)
        window.session.remote_busy=False
        def cleanup():
            window.session.pool.shutdown(wait=True)
            APP.processEvents()
            window.session.shutdown()
            window.m9a_session.shutdown()
            window.deleteLater()
        self.addCleanup(cleanup)
        return window

    def wait(self, window):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            APP.processEvents()
            if not window.session.pending:
                APP.processEvents()
                return
            time.sleep(.005)
        self.fail('后台未返回')

    def test_not_started_requests_are_not_worker_occupancy(self):
        self.record(status='not_started',lock=None,pid=None)
        self.record('bbbb',status='blocked',lock='blocked')
        with patch('ui.data.worker_state') as worker:
            self.assertFalse(has_active_worker(self.cli))
            worker.assert_not_called()

    def test_latest_today_result_uses_current_scope_and_preserves_history(self):
        original, first = self.record(started='2026-11-06T03:20:00+08:00')
        initial = original.read_bytes()
        log = self.runs/(first['run_id']+'.log')
        log.write_text('| 开始领取奖励 |\n2026-11-20 18:05:40,421 | INFO | 每日实训活跃度 500/500\n2026-11-20 18:05:43,005 | INFO | 已领取实训档位奖励\n', encoding='utf-8')
        _, stopped = self.record('bbbb', 'stopped', started='2026-11-06T03:45:00+08:00')
        _, foreign = self.record('cccc', started='2026-11-06T03:50:00+08:00')
        _, other_task = self.record('dddd', task='daily', started='2026-11-06T03:55:00+08:00')
        (self.runs/(other_task['run_id']+'.log')).write_text('| 开始领取奖励 |\n2026-11-20 18:05:40,421 | INFO | 每日实训活跃度 500/500\n2026-11-20 18:05:43,005 | INFO | 已领取实训档位奖励\n', encoding='utf-8')
        scope = dict(day='2026-11-05', refresh_hour=4, utc_offset='+0800')
        for run, account in ((first, 'a'), (stopped, 'a'), (foreign, 'b'), (other_task, 'b')):
            save_game_close(self.cli, run['run_id'], dict(reason='样本', summary_scope=dict(scope, account=account)))
        records = read_history(self.cli)
        with patch('ui.window.datetime', wraps=datetime) as clock, patch('ui.data.local_game_account', return_value='a') as account:
            clock.now.return_value = datetime.fromisoformat('2026-11-06T03:59:00+08:00')
            window = self.window()
            today = window.today_results['starrail'][0]
            self.assertEqual(today.text(), '未执行')
            window.receive_history(records)
            self.assertEqual(today.text(), '已停止')
            self.assertEqual(window.viewing['run_id'], other_task['run_id'])
            account.return_value = 'b'
            window.show_detail('starrail')
            self.assertEqual(today.text(), '待复核')  # 外部记录未留下完整的本次日志。
            account.return_value = 'a'
            window.show_detail('starrail')
            self.assertEqual(today.text(), '已停止')
            clock.now.return_value = datetime.fromisoformat('2026-11-06T04:00:00+08:00')
            window.game_day_timer.timeout.emit()
            self.assertEqual(today.text(), '未执行')
            self.assertEqual(window.overview_results['starrail'][1].text(), '未执行')
            restarted = self.window()
            restarted.receive_history(records)
            self.assertEqual(restarted.today_results['starrail'][0].text(), '未执行')
            window.show_history()
            self.addCleanup(window.history_dialog.close)
            window.history_picker.setCurrentIndex(next(i for i in range(window.history_picker.count())
                if window.history_picker.itemData(i)['run_id'] == first['run_id']))
            self.assertIn('500/500', window.history_text.toPlainText())
        self.assertEqual(original.read_bytes(), initial)

    def test_independent_results_restart_and_upstream_cleanup(self):
        p,first=self.record()
        (self.runs/(first['run_id']+'.log')).write_text('| 开始领取奖励 |\n2026-11-20 18:05:43,005 | INFO | 已领取实训档位奖励\n',encoding='utf-8')
        q,second=self.record('bbbb','stopped')
        original=p.read_bytes()
        before=read_history(self.cli)
        self.assertEqual(len(before),2)
        self.assertEqual(p.read_bytes(),original)
        p.unlink()  # 模拟上游100次清理：仅临时样本。
        after=read_history(self.cli)
        self.assertEqual(len(after),2)
        old=next(r for r in after if r['run_id']==first['run_id'])
        self.assertEqual(old['state'],'upstream_success')
        self.assertIn('已领取实训档位奖励',old['log'])
        self.assertEqual(next(r for r in after if r['run_id']==second['run_id'])['daily_state'], 'stopped')
        second.update(status='failed',exit_code=1)
        q.write_text(json.dumps(second),encoding='utf-8')
        self.assertEqual(len(read_history(self.cli)),2)
        self.assertEqual(len(list(archive_dir(self.root).glob('*.json'))),2)

    def test_more_than_fifty_and_corrupt_records(self):
        for i in range(52):
            self.record(f'{i:04x}')
        self.assertEqual(len(read_history(self.cli)),52)
        (self.runs/'20261106-000000-eeee.json').write_text('{broken')
        self.assertEqual(len(read_history(self.cli)),53)
        self.assertFalse(has_active_worker(self.cli))
        self.assertEqual(read_snapshot(self.cli,'20261106-000000-eeee')['state'],'unknown')

    @patch('ui.data.local_game_account', return_value='fixture')
    def test_repeat_reads_only_routine_with_lock_without_archiving(self, account):
        from ui.repeat import previous

        now = datetime.fromisoformat('2026-11-06T12:00:00+08:00')

        def latest():
            return previous('starrail', None, dict(cli=self.cli), now=now)

        self.assertFalse(latest().risk)
        path, _ = self.record()
        path.with_suffix('.log').write_text('complete\n')
        self.assertTrue(latest().risk)  # 上游成功，但缺少本账号的归属证据
        scope = dict(account='fixture', day='2026-11-06', refresh_hour=4, utc_offset='+0800')
        with patch('ui.data.read_game_close', return_value=dict(summary_scope=scope)):
            self.assertFalse(latest().risk)
        self.record('cccc', 'blocked', lock='rejected')
        self.record('dddd', 'failed', task='other')
        for status in ('interrupted', 'aborted', 'failed', 'stopped'):
            self.record('bbbb', status)
            self.assertEqual(latest().state, status)
            self.assertTrue(latest().risk)
        with patch('ui.data.worker_state', return_value='unknown'):
            with self.assertRaisesRegex(ValueError, 'worker'):
                latest()
        self.assertFalse(archive_dir(self.root).exists())

    def test_repeat_uses_original_game_days_and_ignores_unlaunched_attempts(self):
        from types import SimpleNamespace
        from games import maaend
        from ui.repeat import previous

        daily = maaend.Daily(self.root)
        session = SimpleNamespace(cli=daily)
        config = dict(executable='MaaEnd.exe')
        for index, pid in enumerate((123, None)):
            key = str(index) * 32
            (self.root / (key + '.json')).write_text(json.dumps(dict(
                request_id=key, requested_at=f'2026-11-06T03:0{index}:00+08:00',
                state='stopped', pid=pid, session_ended=True)))
        before = datetime.fromisoformat('2026-11-06T03:59:59+08:00')
        run = previous('endfield', session, config, now=before)
        self.assertEqual(run.key, '0' * 32)
        self.assertTrue(run.risk)
        after = datetime.fromisoformat('2026-11-06T04:00:00+08:00')
        self.assertFalse(previous('endfield', session, config, now=after).risk)

    def test_repeat_queue_dialog_uses_only_selected_and_preserves_checks(self):
        from ui.repeat import Previous
        window = self.window()
        for game, check in window.overview_checks.items():
            check.setChecked(game in ('1999', 'zzz'))
        selected = window.selected_sequence_order()
        runs = {'1999': Previous(('today',), 'one', 'unknown', '领取奖励失败，最终状态待复核'),
                'zzz': Previous(('today',), 'two', 'failed', '丽都城募失败')}
        with patch('ui.repeat.previous', side_effect=lambda game, *_: runs[game]), patch.object(
                window, 'detail_message', return_value=False) as dialog:
            window.start_sequence()
            dialog.assert_called_once()
            text = dialog.call_args.args[2]
            for word in ('1999', '绝区零', '领取奖励失败', '丽都城募失败'):
                self.assertIn(word, text)
            self.assertEqual(window.selected_sequence_order(), selected)
            self.assertFalse(window.sequence.active)
            self.assertFalse(window.sequence.path.exists())

    def test_repeat_starts_without_dialog(self):
        window=self.window()
        self.record()
        status = CommandResult((), 0, data=dict(active_run=None, is_admin=False, first_run_completed=True, game_path_exists=True))
        result = CommandResult((), 5, data=dict(run_id='20261106-090000-bbbb', status='not_started'))
        with patch('ui.window.QMessageBox') as dialog, patch('ui.session.sr.query_status', return_value=status), patch(
                'ui.session.sr.start_task', return_value=result) as start:
            window.start_task()
            self.wait(window)
        dialog.assert_not_called()
        start.assert_called_once_with(str(self.cli), 'routine', already_admin=False)

    def test_running_worker_or_local_busy_cannot_bypass(self):
        self.record(status='running', started='2026-11-05T03:20:00+08:00', task='main')
        window=self.window()
        idle = CommandResult((), 0, data=dict(active_run=None, is_admin=False))
        with patch('ui.data.worker_state',return_value='alive'), patch('ui.session.sr.query_status', return_value=idle), patch(
                'ui.session.sr.start_task') as start:
            window.start_task()
            self.wait(window)
            start.assert_not_called()
            self.assertIn('尚在运行', window.session.message)
        window.session.remote_busy=False
        window.session.busy=True
        with patch.object(window.session,'start') as start:
            window.start_task()
            start.assert_not_called()
