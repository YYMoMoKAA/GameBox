"""任务开关的离线验证，只使用临时配置与模拟日常入口。"""
import json
from pathlib import Path
from temp_cleanup import FixtureDirectory
import unittest
from unittest.mock import Mock, patch

from games import task_switches as switches
from ui.m9a_session import M9ASession
from ui.zzz_session import ZZZSession


class TaskSwitchTests(unittest.TestCase):
    def setUp(self):
        folder = FixtureDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.book = switches.Plans(self.root / '1999_task_switches.json')
        self.exe = self.root / 'm9a.exe'
        self.exe.touch()
        (self.root / 'appsettings.json').write_text(
            '{"Instances.Order":"default,other","Instances.List":"other,default"}', encoding='utf-8')
        (self.root / 'interface.json').write_text(
            '{"name":"m9a","interface_version":2,"controller":[]}', encoding='utf-8')
        self.config = self.root / 'config/instances/default.json'
        self.config.parent.mkdir(parents=True)
        self.other = self.config.with_name('other.json')
        self.other.write_bytes(b'other tab')
        self.original = (b'\xef\xbb\xbf{\r\n "TaskItems": ['
                         b'{"name":"Combat","entry":"Combat","default_check":true,'
                         b'"option":[{"default_check":true,"count":8}]},'
                         b'{"name":"Activity","entry":"Activity","default_check":false}],\r\n'
                         b' "CurrentTasks":["Combat<|||>Combat","Activity<|||>Activity"],'
                         b' "device":{"default_check":true}}\r\n')
        self.config.write_bytes(self.original)
        self.reversed = self.original.replace(b'"default_check":true,"option"', b'"default_check":false,"option"'
                                             ).replace(b'"entry":"Activity","default_check":false',
                                                       b'"entry":"Activity","default_check":true')

    def change(self, view=None):
        return switches.m9a_change(self.exe, 'default', view)

    def save(self, name='材料'):
        self.book.edit('new', name=name, source=self.change)
        return next(reversed(self.book.read()['plans']))

    def test_crud_limit_independent_capture_and_only_first_tab_switches(self):
        first = self.save()
        self.config.write_bytes(self.reversed)
        second = self.save('活动')
        self.assertTrue(self.book.read()['plans'][first]['switches']['Combat<|||>Combat'])
        third = self.save('周常')
        with self.assertRaisesRegex(ValueError, '3 套'):
            self.save('第四套')
        legacy = self.book.read()
        for key in ('old-4', 'old-5'):
            legacy['plans'][key] = {**legacy['plans'][third], 'name': key}
        self.book.path.write_text(json.dumps(legacy), encoding='utf-8')
        self.assertEqual(len(self.book.read()['plans']), 5)
        self.book.apply(self.change, Mock(), key='old-5')
        self.book.edit('delete', 'old-5')
        self.assertIsNone(self.book.selected())
        with self.assertRaisesRegex(ValueError, '3 套'):
            self.save('仍超限')
        self.book.edit('delete', 'old-4')
        other_book = switches.Plans(self.root / 'zzz_task_switches.json')
        other_book.edit('new', name='材料', source=self.change)
        self.book.apply(self.change, Mock(), key=first)
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertEqual(self.other.read_bytes(), b'other tab')
        self.book.edit('overwrite', second, source=self.change)
        self.assertEqual(self.book.read()['plans'][first]['switches'], self.book.read()['plans'][second]['switches'])
        self.book.edit('delete', first)
        self.assertIsNone(self.book.selected())
        self.save('新的第 3 套')
        self.assertEqual(len(other_book.read()['plans']), 1)
        with self.assertRaisesRegex(ValueError, '首个标签'):
            switches.m9a_change(self.exe, 'other')

    def test_verification_failure_restores_and_unknown_recovery_blocks(self):
        key = self.save()
        self.config.write_bytes(self.reversed)
        with self.assertRaisesRegex(RuntimeError, '检查失败'):
            self.book.apply(self.change, Mock(), key=key, validate=Mock(side_effect=RuntimeError('检查失败')))
        self.assertEqual(self.config.read_bytes(), self.reversed)
        self.assertIsNone(self.book.selected())
        self.assertFalse(self.book.marker.exists())

        def external_edit():
            self.config.write_bytes(b'external')
            raise RuntimeError('检查失败')

        with self.assertRaisesRegex(RuntimeError, '恢复未确认'):
            self.book.apply(self.change, Mock(), key=key, validate=external_edit)
        self.assertEqual(self.config.read_bytes(), b'external')
        with self.assertRaisesRegex(RuntimeError, '禁止日常'):
            self.book.apply(self.change, Mock())

    def test_reorder_matches_ids_but_added_task_requires_explicit_overwrite(self):
        key = self.save()
        changed = json.loads(self.reversed)
        changed['TaskItems'].reverse()
        changed['CurrentTasks'].reverse()
        self.config.write_text(json.dumps(changed), encoding='utf-8')
        self.book.apply(self.change, Mock(), key=key)
        reordered = json.loads(self.config.read_bytes())
        self.assertEqual(reordered['CurrentTasks'], changed['CurrentTasks'])
        self.assertFalse(reordered['TaskItems'][0]['default_check'])
        self.assertTrue(reordered['TaskItems'][1]['default_check'])
        self.assertEqual(reordered['TaskItems'][1]['option'], changed['TaskItems'][1]['option'])

        reordered['TaskItems'].append(dict(name='魔精诈唬牌', entry='CritterBluff', default_check=False))
        reordered['CurrentTasks'].append('魔精诈唬牌<|||>CritterBluff')
        self.config.write_text(json.dumps(reordered), encoding='utf-8')
        before = self.book.path.read_bytes(), self.config.read_bytes()
        with self.assertRaisesRegex(ValueError, '当前列表新增：魔精诈唬牌 / CritterBluff'):
            self.book.apply(self.change, Mock(), key=key)
        self.assertEqual((self.book.path.read_bytes(), self.config.read_bytes()), before)
        self.book.edit('overwrite', key, source=self.change)
        self.book.apply(self.change, Mock(), key=key)
        self.assertFalse(self.book.selected()['switches']['魔精诈唬牌<|||>CritterBluff'])
        self.assertEqual(self.config.read_bytes(), before[1])

    def test_m9a_start_reapplies_snapshot_after_temporary_upstream_edit(self):
        key = self.save()
        self.book.apply(self.change, Mock(), key=key)
        session = M9ASession(store=self.root / 'm9a', plans=self.book)
        self.addCleanup(session.shutdown)
        with patch.object(session, 'switch_guard'), patch('ui.m9a_session.m9a.start') as start, \
                patch('games.m9a._connection_preflight', return_value=('', None)):
            profile = session._profile(self.exe, 'default')
            self.assertEqual(profile.tasks, ('Combat',))
            start.side_effect = lambda *args, **kwargs: self.config.read_bytes()
            self.config.write_bytes(self.reversed)
            self.assertEqual(session._start(profile, True, True), self.original)
            self.assertEqual(start.call_args.args[0].tasks, ('Combat',))
            self.book.edit('delete', key)
            self.config.write_bytes(self.reversed)
            profile = session._profile(self.exe, 'default')
            self.assertEqual(session._start(profile, True, True), self.reversed)
            self.assertEqual(start.call_args.args[0].tasks, ('Activity',))

    def test_zzz_start_uses_selection_or_leaves_upstream_and_blocks_on_failure(self):
        group = self.root / 'config/01/one_dragon/_group.yml'
        group.parent.mkdir(parents=True)
        original = ('# 保留原注释\r\napp_list:\r\n- app_id: email\r\n  enabled: true # 每日\r\n'
                    'other: {enabled: true}\r\n').encode('utf-8-sig')
        changed = original.replace(b'true #', b'false #')
        group.write_bytes(original)
        def capture():
            return switches.zzz_change(self.root, None)

        book = switches.Plans(self.root / 'zzz_task_switches.json')
        session = ZZZSession(store=self.root / 'zzz_http', plans=book)
        self.addCleanup(session.shutdown)
        with patch.object(session.cli, 'start', side_effect=lambda *a, **kw: group.read_bytes()) as start, \
                patch.object(session, 'switch_guard') as guard:
            with patch.object(switches, 'zzz_change', side_effect=AssertionError('未选择方案时不解析默认组')):
                self.assertEqual(session._start(self.root, None, True), original)
            book.edit('new', name='每日', source=capture)
            key = next(iter(book.read()['plans']))
            target = lambda view: switches.zzz_change(self.root, None, view)
            book.apply(target, guard, key=key)
            group.write_bytes(changed)
            with self.assertRaisesRegex(RuntimeError, '校验失败'):
                book.apply(target, guard, validate=Mock(side_effect=RuntimeError('校验失败')))
            self.assertEqual(group.read_bytes(), changed)
            self.assertFalse(book.marker.exists())
            self.assertEqual(session._start(self.root, None, True), original)
            guard.side_effect = RuntimeError('GUI 仍在运行')
            group.write_bytes(changed)
            with self.assertRaisesRegex(RuntimeError, 'GUI'):
                session._start(self.root, None, True)
            self.assertEqual(group.read_bytes(), changed)
            self.assertEqual(start.call_count, 2)
