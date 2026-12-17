"""合成日志节录及模拟边界；禁止执行上游。"""
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from temp_cleanup import FixtureDirectory
import unittest
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from games.starrail_summary import routine_result, dungeons_from_log
from ui.data import read_snapshot, archive_dir, read_summary_scope, confirm_summary_scope
from ui.window import MainWindow

APP = QApplication.instance() or QApplication([])
SAMPLES = json.loads((Path(__file__).parent/'fixtures/starrail_runs.json').read_text(encoding='utf-8'))['records']


class SummaryTests(unittest.TestCase):
    def test_success_does_not_use_log_levels_as_termination(self):
        def line(level, message):
            return f'2026-11-23 12:58:12,585 | {level} | {message}'
        retry = line('ERROR', '当前界面：未知')
        no_mail = line('INFO', '已确认邮件图标无红点')
        normal_end = '| 停止运行 |'
        log = '\n'.join((retry, no_mail, normal_end))
        self.assertEqual(routine_result(log, 'upstream_success', '', complete=True), ('upstream_success', ''))
        failure = line('ERROR', '每日实训未完成')
        self.assertEqual(routine_result(log + '\n' + failure, 'upstream_success', '', complete=True),
                         ('failed', '每日实训：每日实训未完成'))
        self.assertEqual(routine_result(failure, 'failed', '新任务的上游原因', complete=True),
                         ('failed', '新任务的上游原因'))
        self.assertEqual(routine_result(failure + '\n' + line('INFO', '每日实训已完成'),
                                        'upstream_success', '', complete=True), ('upstream_success', ''))
        stop = line('WARNING', '收到停止指令：任务将在下一步操作前结束')
        self.assertEqual(routine_result(stop, 'upstream_success', '', complete=True)[0], 'unknown')
        self.assertEqual(routine_result(stop, 'running', '', complete=True)[0], 'running')
        self.assertEqual(routine_result(stop, 'stopped', '', complete=True)[0], 'stopped')
        self.assertEqual(routine_result(log, 'upstream_success', '', complete=False)[0], 'unknown')

    def test_summary_scope_requires_stable_account_and_single_game_day(self):
        with tempfile.TemporaryDirectory() as folder:
            cli = Path(folder)/'m7a.exe'
            (cli.parent/'config.yaml').write_text('refresh_hour: 4 # daily reset', encoding='utf-8')
            now = datetime(2026, 11, 11, 12).astimezone()
            with patch('ui.data.sr.validate_cli', return_value=cli), patch('ui.data.local_game_account', return_value='account-a'):
                scope = read_summary_scope(cli, now=now)
            self.assertEqual(scope, dict(account='account-a', day='2026-11-11', refresh_hour=4, utc_offset=now.strftime('%z')))
            snapshot = dict(task='routine', worker='exited', terminal=True, lock_acquired=True,
                            started_at=now.isoformat(), ended_at=(now+timedelta(minutes=10)).isoformat())
            with patch('ui.data.read_summary_scope', return_value=scope):
                self.assertEqual(confirm_summary_scope(cli, snapshot, scope), scope)
                self.assertIsNone(confirm_summary_scope(cli, dict(snapshot, ended_at=(now+timedelta(days=1)).isoformat()), scope))
                self.assertIsNone(confirm_summary_scope(cli, dict(snapshot, worker='alive'), scope))
            with patch('ui.data.read_summary_scope', return_value=dict(scope, account='account-b')):
                self.assertIsNone(confirm_summary_scope(cli, snapshot, scope))

    def test_dungeon_actual_name_and_source_without_counts(self):
        def read(log, **kwargs):
            return dungeons_from_log(log, task='routine', **kwargs)
        banner = '----- 开始刷侵蚀隧洞 - 密伶之径，总计1轮，每轮包含6次 -----\n进入战斗'
        log = '培养目标仅识别到侵蚀隧洞/饰品提取，按配置回退至自定义副本\n' + banner
        custom = read(log + '\n' + banner)
        self.assertEqual(custom, [dict(name='侵蚀隧洞 - 密伶之径', source='自定义')])
        training = read('使用培养目标副本: 侵蚀隧洞 - 密伶之径\n' + banner)
        self.assertEqual(training[0]['source'], '培养目标')
        self.assertIsNone(read(banner)[0]['source'])
        self.assertEqual(read(banner, trusted=False), [])
        self.assertEqual(read(banner.split('\n')[0]), [])
    def test_dungeon_selection_does_not_imply_source_or_actual_run(self):
        banner = '开始刷侵蚀隧洞 - 密伶之径，总计1轮，每轮包含6次\n进入战斗'
        read = lambda log: dungeons_from_log(log, task='routine')
        self.assertEqual(read("识别到副本: ('侵蚀隧洞', '密伶之径')"), [])
        self.assertIsNone(read('使用培养目标副本: 其他副本\n'+banner)[0]['source'])
        self.assertIsNone(read('使用培养目标副本: 侵蚀隧洞 - 密伶之径\n完成\n'+banner)[0]['source'])
        self.assertIsNone(read('双倍活动已开启\n'+banner)[0]['source'])
    def test_snapshot_exact_id_missing_record_log_and_gui_history(self):
        with FixtureDirectory() as folder, patch('ui.data.ARCHIVE_ROOT', Path(folder)/'archive'), patch('games.starrail.subprocess.run', side_effect=AssertionError('禁止真实调用')), patch('ui.session.Session.history', return_value=False):
            root = Path(folder)
            cli = root/'m7a.exe'
            cli.write_text('fixture')
            (root/'config.yaml').write_text('fixture')
            (root/'assets/config').mkdir(parents=True)
            (root/'assets/config/version.txt').write_text('v2026.11.20')
            runs=root/'logs/runs'
            runs.mkdir(parents=True)
            sample=dict(SAMPLES[0])
            log=sample.pop('log_excerpt')
            log += '\n培养目标仅识别到侵蚀隧洞/饰品提取，按配置回退至自定义副本\n开始刷侵蚀隧洞 - 密伶之径，总计1轮，每轮包含6次\n进入战斗'
            run_id=sample['run_id']
            (runs/(run_id+'.json')).write_text(json.dumps(sample),encoding='utf-8')
            (runs/(run_id+'.log')).write_text(log + '\n',encoding='utf-8')
            with patch('ui.data.worker_state',return_value='exited'):
                data=read_snapshot(cli,run_id)
            self.assertIn('本次刷本：侵蚀隧洞 - 密伶之径', data['summary_text'])
            self.assertIn('500/500', data['log'])
            window=MainWindow(settings_path=root/'settings.json')
            try:
                window.show_detail('starrail')
                window.show_snapshot(data)
                window.records = [data]
                window.show_history('starrail')
                self.assertIn(run_id, window.history_text.toPlainText())
                self.assertIn('500/500', window.history_text.toPlainText())
                self.assertIn(str(runs/(run_id+'.log')), window.log.toPlainText())
                (runs/(run_id+'.json')).unlink()
                self.assertEqual(read_snapshot(cli, run_id)['state'], 'upstream_success')
                (runs/(run_id+'.json')).write_text(json.dumps(dict(sample, run_id='20300101-120000-ffff')), encoding='utf-8')
                self.assertEqual(read_snapshot(cli, run_id)['daily_state'], 'unknown')
                self.assertEqual(read_snapshot(cli, run_id)['dungeons'], [])
                (runs/(run_id+'.log')).unlink()
                (runs/(run_id+'.json')).write_text(json.dumps(sample), encoding='utf-8')
                archived_only = read_snapshot(cli, run_id, archive=False)
                self.assertIn('500/500', archived_only['log'])
                self.assertIn('日志缺失', archived_only['close_safety'])
                (archive_dir(root)/(run_id+'.log')).unlink()
                self.assertEqual(read_snapshot(cli, run_id)['daily_state'], 'unknown')
            finally:
                if hasattr(window, 'history_dialog'):
                    window.history_dialog.close()
                window.session.pool.shutdown(wait=True)
                APP.processEvents()
                window.session.shutdown()
                window.m9a_session.shutdown()
                window.zzz_session.shutdown()
                window.upstream_pool.shutdown()
