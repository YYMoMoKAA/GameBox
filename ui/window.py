"""沿用旧 window.py 的总览、详情导航、双栏和公共日志布局；业务绑定重新编写。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from time import monotonic
from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QIcon
from pathlib import Path
import json
from html import escape
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QFrame, QStackedWidget,
    QListWidget, QListWidgetItem, QAbstractItemView, QPlainTextEdit, QMessageBox, QDialog, QDialogButtonBox,
    QCheckBox, QInputDialog, QStyle, QTabWidget, QTextEdit)
from config import (load_settings, DEFAULT_CLI, load_m9a_settings,
                    DEFAULT_M9A, load_zzz_settings, DEFAULT_ZZZ)
from .navigation import Navigation
from .settings_page import SettingsPage
from .widgets import label, button, scroll
from . import repeat, history_review as review
from .library import STYLE as LIBRARY_STYLE, ROW_HEIGHT, GameList, StatusLine, columns
from games import launch_only, open_timing, zzz_app_names
from .sequence import (QueueCheckError, Sequence, NAMES, load_order, read_participation, participation_day,
                       current_run_id, run_record, run_id, daily_succeeded, write as write_sequence)
from config import SETTINGS
from .session import Session
from .detail_page import (STYLE as DETAIL_STYLE, HISTORY_STYLE, PlanButton, PlanPicker,
                          apply_dialog_theme, apply_message_theme, history_picker)
from .m9a_session import M9ASession
from .maaend_session import MaaEndSession
from .zzz_session import ZZZSession
from .data import LABELS, read_summary_scope, safe_text
from .theme import tooltip_text
from games import m9a, m9a_game, m9a_result, maaend, starrail, starrail_game, task_switches, upstream_gui, zzz_support as zzz, zzz_cli, zzz_game, zzz_log
from games.starrail_summary import game_day

AUTOMATED = {'1999': '重返未来：1999', 'starrail': '崩坏：星穹铁道', 'zzz': '绝区零',
             'endfield': launch_only.GAMES['endfield']}
GAMES = {**AUTOMATED, **launch_only.GAMES}
UPSTREAM_NAMES = {'1999': 'M9A', 'starrail': '三月七助手', 'zzz': 'OneDragon',
                  'arknights': 'MAA', 'endfield': 'MaaEnd'}
TODAY_LABELS = {'record_unreadable': '运行记录不可读', 'starting': '等待日常开始', 'updating': 'M9A 正在更新', 'not_resumed': '更新后日常未启动', 'running': '执行中', 'upstream_success': '已完成', 'success': '已完成',
                'failed': '执行失败', 'stopped': '已停止', 'unknown': '待复核', 'idle': '未执行'}


def m9a_failure(record):
    trace = record.get('session_evidence') or {}
    names = trace.get('failed_tasks')
    if record.get('upstream_outcome') == 'unknown' and names:
        return '、'.join(names) + '失败'
    return ''


def m9a_display(record):
    failure = m9a_failure(record)
    return failure + ' · 整体终态未确认' if failure else m9a.outcome_label(record)


def m9a_start_status(record):
    trace = record.get('session_evidence') or {}
    if record.get('entry_verified') is False or trace.get('start_conflict'):
        return 'unknown'
    if trace.get('update_handoff'):
        if trace.get('started') is False:
            return 'not_resumed'
        return 'updating' if record.get('exit_code') is None else 'unknown'
    if trace.get('started') is True:
        return 'running'
    return 'updating' if trace.get('updating') else 'starting'


class MainWindow(QMainWindow):
    upstream_checked = Signal(str, str, object, object)
    game_open_progress = Signal(str, str)
    game_open_finished = Signal(str, object, object)
    review_changed = Signal()
    switches_finished = Signal(str, str, object)

    def __init__(self, *, inspect=False, session=None, settings_path=None, m9a_session=None, zzz_session=None):
        super().__init__()
        self.inspect = inspect
        self.session = session or Session(self, allow_execution=not inspect)
        self.settings_path = settings_path
        folder = Path(settings_path or SETTINGS).parent
        self.open_timing_path = folder / 'open_timing.jsonl'
        self.open_timing = None
        self.launch_settings_path = folder / 'launch_only.json'
        self.launch_settings = {}
        self.launch_upstreams = {}
        for game in launch_only.GAMES:
            for target, path in ((self.launch_settings, self.launch_settings_path),
                                 (self.launch_upstreams, folder / 'launch_only_upstream.json')):
                try:
                    target[game] = launch_only.load(path, game)[game]
                except (OSError, ValueError):
                    target[game] = None if target is self.launch_settings and game == 'endfield' else ''
        self.library_open_buttons = {}
        self.library_open_message = ""
        self.library_open_detail = ""
        self.switch_plans = {game: task_switches.Plans(folder / f'{game}_task_switches.json')
                             for game in ('1999', 'zzz')}
        self.switch_widgets = {}
        self.switch_pending = False
        self.switches_finished.connect(self.finish_switch_action, Qt.ConnectionType.QueuedConnection)
        self.m9a_settings_path = Path(settings_path).with_name('m9a_settings.json') if settings_path else None
        m9a_options = {'store': Path(settings_path).parent / 'm9a_requests'} if settings_path else {}
        self.m9a_session = m9a_session or M9ASession(self, allow_execution=not inspect,
                                                  plans=self.switch_plans['1999'], **m9a_options)
        self.zzz_settings_path = Path(settings_path).with_name('zzz_settings.json') if settings_path else None
        zzz_options = {'store': Path(settings_path).parent / 'zzz_http'} if settings_path else {}
        self.zzz_session = zzz_session or ZZZSession(self, allow_execution=not inspect,
                                                  plans=self.switch_plans['zzz'], **zzz_options)
        self.maaend_session = MaaEndSession(folder / 'maaend_runs', self, allow_execution=not inspect)
        self.sequence = Sequence({'1999': self.m9a_session, 'starrail': self.session, 'zzz': self.zzz_session,
                                  'endfield': self.maaend_session}, folder, self, confirm_repeat=self.confirm_repeat)
        self.upstream_buttons = {}
        self.detail_upstream_buttons = {}
        self.upstream_pending = False
        self.upstream_launch_times = {}
        self.upstream_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='upstream-gui')
        self.upstream_checked.connect(self.finish_open_upstream, Qt.ConnectionType.QueuedConnection)
        self.game_open_pending = False
        self.game_open_buttons = {}
        self.game_open_messages = {}
        self.game_open_details = {}
        self.game_open_progress.connect(self.show_open_game_status, Qt.ConnectionType.QueuedConnection)
        self.game_open_finished.connect(self.finish_open_game, Qt.ConnectionType.QueuedConnection)
        self.current_game = None  # 浏览对象；总览不隐式指向某款游戏
        self.single_active = None
        self.single_participation = None
        self.queue_was_active = False
        self.launch_intent = None
        self.stop_intent = False
        self.stop_sent = False
        self.saved = {}
        self.settings_errors = {}
        self.detail_status = {}
        self.today_results = {}
        self.review_notes = {}
        self.recovery_pending = set()
        self.checked_records = {}
        self.today_review_records = {}
        self.today_review_refresh = {}
        self.review_pending = None
        self.review_links = {}
        self.diagnostics = {}
        self.page_states = {}
        self.page_outcomes = {}
        self.page_closings = {}
        self.records = []
        self.viewing = None
        self.setWindowTitle('个人游戏盒子' + (' · 只读检查' if inspect else ''))
        self.setMinimumSize(980, 600)
        self.resize(self.minimumSize())
        root = QWidget()
        root.setObjectName('Root')
        root.setStyleSheet('QWidget#Root {background: #111e2b;}')
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 15, 24, 18)
        outer.setSpacing(12)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.build_overview())
        self.pages = {}
        for game in AUTOMATED:
            page = self.build_detail(game)
            self.pages[game] = page
            self.stack.addWidget(page)
        outer.addWidget(self.stack, 1)
        self.state_label = label('待命')
        self.state_label.setParent(self)
        self.state_label.hide()
        self.stop_button = button('停止', self.stop_task, 'LibraryStop')
        self.stop_button.setParent(self)
        # Recent diagnostics are displayed in the history dialog.
        self.log = QPlainTextEdit(self)
        self.log.hide()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.session.changed.connect(self.update_controls)
        self.session.changed.connect(self.refresh_today)
        self.session.logged.connect(lambda text: self.write_log(text) if self.current_game == 'starrail' else None)
        self.session.snapshot_ready.connect(self.show_snapshot)
        self.session.history_ready.connect(self.receive_history)
        self.m9a_session.changed.connect(self.update_controls)
        self.m9a_session.result_ready.connect(self.show_m9a_record)
        self.m9a_session.today_ready.connect(self.show_m9a_today)
        self.zzz_session.changed.connect(self.update_controls)
        self.zzz_session.changed.connect(self.show_zzz)
        self.zzz_session.recovery_ready.connect(self.confirm_zzz_recovery)
        self.maaend_session.changed.connect(self.update_controls)
        self.maaend_session.changed.connect(self.show_maaend)
        try:
            zzz_settings = load_zzz_settings(**({'path': self.zzz_settings_path} if self.zzz_settings_path else {}))
        except (OSError, ValueError) as exc:
            zzz_settings = DEFAULT_ZZZ
            self.settings_errors['zzz'] = str(exc)
            self.write_log(str(exc))
        self.zzz_session.installation = zzz.Installation(zzz_settings['root'], zzz_settings['python'], self.zzz_session.store)
        try:
            settings = load_settings(**({'path': settings_path} if settings_path else {}))
        except (OSError, ValueError) as exc:
            settings = {'cli': DEFAULT_CLI, 'task': 'routine', 'close_game': True}
            self.settings_errors['starrail'] = str(exc)
            self.write_log(str(exc))
        try:
            m9a_settings = load_m9a_settings(**({'path': self.m9a_settings_path} if self.m9a_settings_path else {}))
        except (OSError, ValueError) as exc:
            m9a_settings = dict(DEFAULT_M9A, close_mumu=True, quit_m9a=True)
            self.settings_errors['1999'] = str(exc)
            self.write_log(str(exc))
        self.saved = {'starrail': dict(settings), '1999': dict(m9a_settings), 'zzz': dict(zzz_settings),
                      'endfield': dict(executable=self.launch_upstreams['endfield'],
                                       launcher=self.launch_settings['endfield'])}
        self.settings_page = SettingsPage(self)
        self.stack.addWidget(self.settings_page)
        self.navigation = Navigation(root, AUTOMATED, self.navigate, lambda:
            'settings' if self.stack.currentWidget() is self.settings_page else self.current_game)
        self.session.completed.connect(lambda *args: self.preflight_done('starrail', *args), Qt.ConnectionType.QueuedConnection)
        self.m9a_session.completed.connect(lambda *args: self.preflight_done('1999', *args), Qt.ConnectionType.QueuedConnection)
        self.write_log('界面已就绪；历史和状态读取不会启动游戏。')
        self.update_sequence()
        self.game_day_timer = QTimer(self)
        self.game_day_timer.setSingleShot(True)
        self.game_day_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.game_day_timer.timeout.connect(self.refresh_today)
        self.zzz_game_day_timer = QTimer(self)
        self.zzz_game_day_timer.setSingleShot(True)
        self.zzz_game_day_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.zzz_game_day_timer.timeout.connect(self.show_zzz)
        self.zzz_game_day_timer.timeout.connect(self.show_maaend)
        self.m9a_day_timer = QTimer(self)
        self.m9a_day_timer.setSingleShot(True)
        self.m9a_day_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.m9a_day_timer.timeout.connect(self.refresh_m9a_today)
        self.m9a_today_request = 0
        self.m9a_today_day = None
        self.refresh_today()
        # 启动仅异步读取本安装目录历史，不自动运行任务或请求 UAC。
        QTimer.singleShot(0, lambda: self.session.history(self.saved['starrail']['cli']))
        QTimer.singleShot(0, self.refresh_m9a_today)
        self.show_zzz()
        self.show_maaend()
        self.show_overview()

    def build_overview(self):
        page = QWidget()
        page.setObjectName('Library')
        page.setStyleSheet(LIBRARY_STYLE)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 6, 2, 6)
        layout.setSpacing(16)
        heading = QHBoxLayout()
        accent = label('', 'Accent')
        accent.setFixedSize(12, 42)
        heading.addWidget(accent)
        heading.addSpacing(8)
        heading.addWidget(label('游戏盒子', 'LibraryTitle'))
        heading.addStretch()
        self.library_state = label('待命', 'LibraryStatus')
        heading.addWidget(self.library_state)
        heading.setContentsMargins(4, 8, 8, 8)
        layout.addLayout(heading)
        table = QFrame()
        table.setObjectName('LibraryTable')
        body = QVBoxLayout(table)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        header = QWidget()
        header.setObjectName('LibraryHeader')
        header.setFixedHeight(44)
        header.setLayout(columns([label(t) for t in ('', '', '游戏', '今日结果', '打开上游', '打开游戏')]))
        body.addWidget(header)
        self.order_path = self.sequence.folder / 'sequence_order.json'
        self.participation_path = self.sequence.folder / 'sequence_participation.json'
        self.sequence_save_errors = {}
        participation, self.participation_reset_day = read_participation(self.participation_path)
        self.participation_dirty = False
        self.participation_timer = QTimer(self)
        self.participation_timer.setInterval(1000)
        self.participation_timer.timeout.connect(self.update_sequence)
        self.participation_timer.start()
        self.overview_list = GameList()
        self.overview_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.overview_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.overview_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.overview_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.overview_checks, self.overview_results = {}, {}
        # Preserve the existing user's order. A fresh overview follows the reference.
        order = (load_order(self.order_path, launch_only.GAMES) if self.order_path.exists()
                 else ['starrail', '1999', 'zzz', *launch_only.GAMES])
        for key in order:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            self.overview_list.addItem(item)
            row = self.library_row(key, participation.get(key))
            self.overview_list.setItemWidget(item, row)
            size = row.sizeHint()
            size.setHeight(ROW_HEIGHT)
            size.setWidth(0)
            item.setSizeHint(size)
        self.overview_list.setFixedHeight(self.overview_list.count() * ROW_HEIGHT)
        self.overview_list.model().rowsMoved.connect(self.save_sequence_order)
        body.addWidget(self.overview_list)
        footer = QWidget()
        footer.setFixedHeight(68)
        self.library_actions = QHBoxLayout(footer)
        self.library_actions.setContentsMargins(32, 0, 32, 0)
        self.library_actions.setSpacing(11)
        status = QVBoxLayout()
        status.setSpacing(2)
        status.addStretch()
        status.addWidget(label('顺序日常', 'LibrarySequenceTitle'))
        self.library_message = StatusLine()
        status.addWidget(self.library_message)
        status.addStretch()
        self.library_actions.addLayout(status, 1)
        self.sequence_start = button('开始顺序日常', self.start_sequence, 'SequenceStart')
        self.library_actions.addWidget(self.sequence_start)
        body.addWidget(footer)
        layout.addWidget(table)
        self.sequence_label = label(self.sequence.message)
        self.sequence_label.hide()  # Full state retained for diagnostics and tooltip.
        self.sequence.changed.connect(self.update_sequence)
        self.sequence.step_finished.connect(self.uncheck_participant)
        layout.addStretch(1)
        self.library_page = page
        return page

    def library_row(self, game, participating):
        row = QWidget()
        row.setObjectName('LibraryRow')
        grip = label('⠿', 'Grip')
        grip.setToolTip('拖动调整顺序')
        grip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        check = QCheckBox()
        check.setAccessibleName(f'{GAMES[game]}参与顺序日常')
        check.setChecked(bool(participating))
        check.setEnabled(participating is not None)
        if participating is not None:
            self.overview_checks[game] = check
            check.toggled.connect(self.save_sequence_participation)
        goal = label('待复核' if participating is not None else '—')
        goal.setObjectName('DailyResult')
        goal.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        if participating is not None:
            state = label('暂无记录')
            state.setParent(row)
            state.hide()
            self.overview_results[game] = (state, goal)
        upstream = button('打开上游', lambda: self.open_upstream(game), 'OpenLibraryUpstream')
        self.upstream_buttons[game] = upstream
        opening = button('打开游戏', lambda: self.open_game(game), 'OpenLibraryGame')
        self.library_open_buttons[game] = opening
        if game in AUTOMATED:
            title = button(GAMES[game], lambda: self.show_detail(game), 'GameName')
            title.setToolTip('打开游戏详情')
            result = QWidget()
            box = QVBoxLayout(result)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(0)
            box.addWidget(goal, alignment=Qt.AlignmentFlag.AlignCenter)
            box.addWidget(self.review_link(game))
        else:
            title = label(GAMES[game], 'LaunchOnlyName')
            title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            result = goal
        row.setLayout(columns((grip, check, title, result, upstream, opening)))
        return row

    def review_link(self, game):
        def review():
            self.show_diagnostics(game)
        link = button('查看诊断', review, 'ReviewLink')
        link.setStyleSheet('QPushButton {background:transparent;border:0;color:#64dcff;font-size:13px}')
        link.hide()
        self.review_links.setdefault(game, []).append(link)
        return link

    def navigate(self, game):
        if game == 'settings':
            self.current_game = None
            self.stack.setCurrentWidget(self.settings_page)
            self.sync_library()
        elif game:
            self.show_detail(game)
        else:
            self.show_overview()

    def sync_library(self):
        mode = self.current_game
        if hasattr(self, 'settings_page') and self.stack.currentWidget() is self.settings_page:
            mode = 'settings'
        if getattr(self, '_library_mode', False) != mode:
            self._library_mode = mode
            actions = (self.settings_page.actions if mode == 'settings' else
                       self.library_actions if mode is None else self.detail_status[mode][0])
            actions.addWidget(self.stop_button)
            self.stop_button.style().unpolish(self.stop_button)
            self.stop_button.style().polish(self.stop_button)
        self.refresh_library_status()
        if mode == 'settings':
            self.settings_page.status.setText(self.library_message.text() if self.active_game() or self.sequence.active else '')
        elif mode is not None:
            self.refresh_detail_status(mode)
        for game, (dialog, _) in self.diagnostics.items():
            if dialog.isVisible():
                self.refresh_diagnostics(game)

    def refresh_detail_status(self, game):
        _, status, global_status = self.detail_status[game]
        global_status.setText(self.library_state.text())
        session = self.sequence.sessions[game]
        feedback, origin = self.game_open_messages.get(game, ('', None))
        details = session.message
        if game in self.settings_errors:
            details = self.settings_errors[game]
            message = self.short_reason(details, '设置读取失败')
        elif (game in self.sequence.failed and not session.busy
              and current_run_id(game, session) == self.sequence.failure_runs.get(game)):
            details = self.sequence.failed[game]
            message = details
        elif self.active_game() is not None or self.sequence.active:
            details = self.sequence.message if self.sequence.active else self.state_label.text()
            message = self.queue_caption() if self.sequence.active else NAMES[self.active_game()] + ' · ' + self.daily_caption(self.active_game(), active=True)
        elif game == 'endfield' and session.cli.protected:
            message = self.daily_caption(game)
        elif game == 'zzz' and session.cli.protected:
            message = '等待人工复核'
        elif session.busy or session.operation_pending:
            message = self.daily_caption(game, active=True)
        elif game == 'starrail' and (session.status or {}).get('active_run'):
            message = '上游有活动任务'
        elif feedback and (self.game_open_pending or self.upstream_pending or session.message == origin):
            message = feedback
        else:
            message = self.daily_caption(game)
        status.set_message(self.public_reason(message, '请查看诊断'))
        _, reason, closing = self.observed_daily(game)
        details = (details, reason, closing.get('reason'), self.game_open_details.get(game, feedback))
        status.setToolTip(tooltip_text('\n\n'.join(dict.fromkeys(filter(None, map(safe_text, details))))))

    @staticmethod
    def public_reason(reason, fallback=''):
        first = safe_text(reason or '').partition('\n')[0].partition('；')[0].strip()
        lowered = first.casefold()
        if any(token in lowered for token in ('[errno', '[winerror', 'traceback', 'filenotfounderror', ':\\', ':/')):
            if '记录不可读' in first:
                return '运行记录不可读'
            if '不存在' in first or '找不到' in first or 'no such file' in lowered:
                return '所需文件缺失'
            return fallback
        return first if len(first) <= 46 else fallback

    @staticmethod
    def short_reason(reason, title):
        first = MainWindow.public_reason(reason)
        return f'{title}：{first}' if first else title

    def observed_daily(self, game):
        session = self.sequence.sessions[game]
        if game == 'starrail':
            record = session.last_result or {}
            return (record.get('daily_state', record.get('state')), record.get('daily_reason') or record.get('error'),
                    record.get('game_close') or {})
        if game == '1999':
            record = session.record or {}
            return (record.get('upstream_outcome'), (record.get('session_evidence') or {}).get('reason') or record.get('error'),
                    record.get('emulator_shutdown') or {})
        record = session.cli.record or {}
        return record.get('state'), record.get('error'), record.get('game_close') or {}

    def manual_stop_hint(self, game):
        session = self.sequence.sessions[game]
        if game == '1999' and session.launch and (session.record or {}).get('exit_code') is None:
            return '请在 M9A 中停止'
        if game in ('zzz', 'endfield') and session.cli.process and (session.cli.record or {}).get('exit_code') is None:
            return '请按 F10 停止' if game == 'zzz' else session.stop_note
        return ''

    def daily_caption(self, game, *, active=False):
        session = self.sequence.sessions[game]
        if active and self.stop_intent and self.active_game() == game:
            return self.manual_stop_hint(game) or '正在核实停止及执行器释放'
        if ((active and self.launch_intent and self.launch_intent[0] == game)
                or session.pending_kind in ('start', 'cli_start')):
            return '正在准备日常'
        outcome, reason, closing = self.observed_daily(game)
        if game == 'starrail' and active and session.phase == 'unknown':
            if (session.last_result or {}).get('record_unreadable'):
                return '运行记录不可读'
            return '等待人工复核'
        if game == '1999' and (session.record or {}).get('session_evidence', {}).get('update_handoff'):
            return TODAY_LABELS[m9a_start_status(session.record)]
        if game == 'endfield':
            if (session.cli.record or {}).get('release_wait'):
                return '等待 MaaEnd 执行器释放'
            record = session.cli.record or {}
            if session.cli.protected and session.cli.process is None and outcome == 'unknown':
                if record.get('session_ended') and record.get('exit_code') is not None:
                    return 'MaaEnd 已退出 · ' + self.public_reason(reason, '结果待复核')
                return 'MaaEnd 占用待复核'
            if session.start_error:
                return self.short_reason(session.start_error, '未能启动')
            if active and outcome == 'starting':
                return '等待 MaaEnd 运行记录'
        if closing.get('status') == 'closing' or (active and '正在核对并关闭 MuMu' in session.message):
            return '正在关闭模拟器' if game == '1999' else '正在关闭游戏'
        if outcome in ('failed', 'interrupted'):
            return self.short_reason(reason, '执行失败')
        if outcome == 'stopped':
            return self.short_reason(reason, '已停止') if game == 'endfield' else '已停止'
        if active and session.busy:
            if game != '1999' and outcome == 'unknown':
                return self.short_reason(reason, '等待人工复核')
            if game == 'starrail' and session.phase in ('starting', 'stopping', 'running'):
                if session.phase == 'running':
                    if (session.last_result or {}).get('terminal'):
                        return '等待执行器退出'
                    return '正在执行日常' if outcome == 'running' else '等待日常开始'
                return '正在停止日常' if session.phase == 'stopping' else '等待日常开始'
            if game == '1999' and (session.record or {}).get('session_status') == 'waiting_agents':
                return '等待执行器退出'
            if game == '1999' and session.launch and (session.record or {}).get('session_status') == 'entry_running':
                state = m9a_start_status(session.record)
                return '正在执行日常' if state == 'running' else TODAY_LABELS[state]
            if game == '1999' and session.launch and (session.record or {}).get('exit_code') is None:
                return TODAY_LABELS[m9a_start_status(session.record or {})]
            if game == 'zzz' and outcome == 'starting':
                return '等待日常开始'
            if game in ('zzz', 'endfield') and outcome == 'running' and session.cli.process is not None:
                return '正在执行日常'
            return '等待人工复核'
        if outcome in ('success', 'succeeded', 'upstream_success'):
            if closing.get('status') in ('failed', 'blocked', 'unknown'):
                if game == 'endfield':
                    return '日常已完成，未确认游戏退出'
                return self.short_reason(closing.get('reason'), '日常已完成，未确认关窗')
            return '日常已完成'
        if outcome in ('update_handoff', 'unknown', 'aborted'):
            return self.short_reason(reason, '等待人工复核')
        for prefix in ('本次未启动：', '未启动：', 'M9A：'):
            if session.message.startswith(prefix):
                return self.short_reason(session.message.removeprefix(prefix), '未能启动')
        if game == 'zzz' and session.start_error:
            return self.short_reason(session.start_error, '未能启动')
        return '等待执行'

    def queue_caption(self):
        q = self.sequence
        game = q.current
        prefix = NAMES[game] + ' · ' if game else ''
        if not q.active and q.block_reason:
            return ('上次：' if q.message.startswith('等待执行（上次：') else '') + q.block_reason
        if q.message.startswith('无法开始队列'):
            return '队列启动受阻'
        if q.active and q.stage == 'failure_close':
            return q.message
        if q.active and q.stopping:
            if q.message.startswith('停止后续执行') and game in ('1999', 'zzz', 'endfield'):
                return prefix + (self.manual_stop_hint(game) or '等待执行器释放')
            return prefix + '正在停止'
        if q.active and q.stage == 'verify_skip':
            return q.message
        if q.active and q.stage == 'next' and q.skipped:
            last = next(reversed(q.skipped))
            return NAMES[last] + ' · ' + q.skipped[last]
        if q.active and q.stage == 'next':
            return '正在检查执行占用'
        if q.active and q.stage in ('prepare', 'submitted'):
            return prefix + '正在准备日常'
        outcome = None
        if game and q.key:
            session = q.sessions[game]
            if game == 'starrail':
                record = session.last_result or {}
                if record.get('run_id') == q.key:
                    outcome = record.get('daily_state', record.get('state'))
            else:
                record = (session.record if game == '1999' else session.cli.record) or {}
                if record.get('request_id') == q.key:
                    outcome = record.get('upstream_outcome' if game == '1999' else 'state')
        if q.active:
            if game == 'endfield' and (q.sessions[game].cli.record or {}).get('release_wait'):
                return prefix + '等待执行器释放'
            if outcome in ('failed', 'stopped', 'success', 'succeeded', 'upstream_success'):
                return prefix + ('等待执行器释放' if q.sessions[game].busy else '正在核对执行结果')
            if outcome == 'unknown' or (game == 'starrail' and self.session.phase == 'unknown'):
                return prefix + self.daily_caption(game, active=True)
            if q.message.endswith('等待本次运行记录'):
                return prefix + '等待运行记录'
            if not game or not q.key or record.get('run_id' if game == 'starrail' else 'request_id') != q.key:
                return prefix + '等待日常开始'
            return prefix + self.daily_caption(game, active=True)
        if q.stage == 'ended' or q.message.startswith('队列中断'):
            if q.message.startswith('全部完成'):
                return '顺序日常已完成'
            if q.message.startswith('队列已停止'):
                return '队列已停止'
            if q.message.startswith(('启动被阻止', '本次启动未确认')):
                return prefix + self.short_reason(q.message.partition('：')[2], '启动受阻')
            if outcome == 'failed':
                return prefix + self.short_reason(self.observed_daily(game)[1], '执行失败')
            if game == '1999' and outcome == 'update_handoff':
                return prefix + self.daily_caption(game)
            if game == 'endfield' and outcome in ('success', 'unknown', 'stopped'):
                return prefix + self.daily_caption(game)
            if outcome == 'stopped':
                return prefix + '已停止'
            return prefix + '队列中断，需核对'
        if q.message.startswith('旧队列'):
            return '旧队列需复核'
        return '等待执行'

    def refresh_library_status(self):
        q = self.sequence
        game = self.active_game()
        busy = q.active or game is not None
        protected = [(key, session) for key, session in q.sessions.items() if session.busy] if not busy else []
        review_game = NAMES.get(protected[0][0]) if len(protected) == 1 else None
        if busy:
            stopping = q.stopping if q.active else self.stop_intent
            status = '停止中' if stopping else '运行中'
            if not stopping and (self.launch_intent or (q.active and q.stage in ('next', 'prepare', 'submitted'))):
                status = '准备中'
            if game and status == '运行中':
                caption = self.queue_caption().removeprefix(NAMES[game] + ' · ') if q.active else self.daily_caption(game, active=True)
                if caption in ('运行记录不可读', '等待人工复核'):
                    status = '待复核'
                elif caption in ('等待日常开始', '正在准备日常', '等待上游运行记录', '等待 MaaEnd 运行记录',
                               'M9A 正在更新', '更新后日常未启动', '等待人工复核', '待复核', '等待执行器退出', '等待执行器释放'):
                    status = caption
            if game:
                status = NAMES[game] + ' · ' + status
        elif self.sequence_save_errors:
            status = '排序设置未保存'
        elif protected:
            status = f'{review_game} · 待复核' if review_game else '待复核'
        elif q.stage == 'ended':
            status = '队列已结束'
        else:
            status = '待命'
        self.library_state.setText(status)
        summary = self.sequence_label.text()
        details = self.state_label.text()
        opening = self.library_open_message
        if q.active:
            message = self.queue_caption()
        elif self.sequence_save_errors:
            message = '顺序设置未保存'
        elif self.session.observed_execution and not busy:
            message = '崩铁 · 上游执行占用未确认释放'
        elif q.block_reason and not busy and not opening:
            message = self.queue_caption()
        elif (len(protected) == 1 and protected[0][0] == '1999'
              and ((protected[0][1].record or {}).get('session_evidence') or {}).get('update_handoff')):
            message = '1999 · ' + self.daily_caption('1999')
        elif len(protected) == 1 and protected[0][0] == 'endfield':
            message = '终末地 · ' + self.daily_caption('endfield')
        elif protected:
            message = f'{review_game} · 等待人工复核' if review_game else '待复核'
        elif busy:
            message = NAMES[game] + ' · ' + self.daily_caption(game, active=True)
        elif opening:
            message = opening
        elif not self.selected_sequence_order():
            message = '请勾选参与日常的游戏'
        else:
            message = self.queue_caption()
        self.library_message.set_message(self.public_reason(message, '队列状态需核对'))
        review_details = [f'{NAMES.get(key, key)} · {session.message}'
                          for key, session in protected if session.message]
        if game == 'starrail' and self.session.phase == 'unknown':
            review_details.extend(filter(None, (self.session.message, (self.session.last_result or {}).get('error'))))
        lines = []
        for text in (summary, q.message, details if not q.active else '', *review_details, self.library_open_detail):
            for line in safe_text(text or '').splitlines():
                if line and not any(existing == line or existing.endswith(' · ' + line) for existing in lines):
                    lines.append(line)
        self.library_message.setToolTip(tooltip_text('\n'.join(lines)))

    def overview_order(self):
        return [self.overview_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.overview_list.count())]

    def selected_sequence_order(self):
        return [game for game in self.overview_order()
                if game in self.overview_checks and self.overview_checks[game].isChecked()]

    def save_sequence_order(self, *args):
        self.save_sequence_preference(self.order_path, self.overview_order(), '排序')

    def save_sequence_participation(self):
        sender = self.sender()
        if sender is not None:
            selected = sender.isChecked()
            self.refresh_participation()
            game = next(game for game, check in self.overview_checks.items() if check is sender)
            self.set_participant(game, selected)
        self.participation_dirty = True
        self.update_sequence()

    def flush_participation(self):
        if self.inspect or not self.participation_dirty:
            return
        value = {game: check.isChecked() for game, check in self.overview_checks.items()}
        value['reset_day'] = self.participation_reset_day
        try:
            write_sequence(self.participation_path, value)
        except OSError as exc:
            self.sequence_save_errors[self.participation_path] = f'参与设置保存失败：{exc}'
        else:
            self.sequence_save_errors.pop(self.participation_path, None)
            self.participation_dirty = False

    def set_participant(self, game, checked):
        check = self.overview_checks[game]
        if check.isChecked() != checked:
            blocked = check.blockSignals(True)
            check.setChecked(checked)
            check.blockSignals(blocked)
            self.participation_dirty = True

    def uncheck_participant(self, game):
        if not self.inspect:
            self.set_participant(game, False)
            self.flush_participation()

    @staticmethod
    def participation_run_ended(game, session):
        record = run_record(game, session)
        return (not session.busy or record.get('session_status') == 'ended'
                or record.get('session_ended') is True)

    def refresh_participation(self):
        if self.inspect:
            return
        if self.single_participation and not self.sequence.active:
            game, previous = self.single_participation
            session = self.sequence.sessions[game]
            if not session.pending and not self.launch_intent:
                record = run_record(game, session)
                key = run_id(game, record)
                if self.participation_run_ended(game, session):
                    self.single_participation = None
                    if (key and key != previous and key == current_run_id(game, session)
                            and not self.stop_intent and daily_succeeded(game, session, record)):
                        self.uncheck_participant(game)
        day = participation_day()
        occupied = any(session.operation_pending or not self.participation_run_ended(game, session)
                       for game, session in self.sequence.sessions.items())
        if not (self.sequence.active or self.launch_intent or self.single_participation or occupied):
            if not self.participation_reset_day or day > self.participation_reset_day:
                # Legacy choices are adopted for this cycle. Later cycles start fully checked.
                if self.participation_reset_day:
                    for game in self.overview_checks:
                        self.set_participant(game, True)
                self.participation_reset_day = day
                self.participation_dirty = True
        self.flush_participation()

    def save_sequence_preference(self, path, value, name):
        if self.sequence.active:
            return
        try:
            write_sequence(path, value)
            self.sequence_save_errors.pop(path, None)
        except OSError as exc:
            self.sequence_save_errors[path] = f'{name}保存失败：{exc}'
        self.update_sequence()

    def confirm_repeat(self, risks, *, single=False):
        labels = {'failed': '上次执行失败', 'stopped': '上次已停止', 'interrupted': '上次被中断',
                  'aborted': '上次异常退出'}
        lines = []
        for game, run in risks.items():
            state = labels.get(run.state, '上次结果未确认')
            reason = self.public_reason(run.reason)
            lines.append(f'{NAMES[game]} · {state}' + (f'（{reason}）' if reason else ''))
        text = '\n'.join(lines) + '\n\n上次可能已完成部分任务，重新执行可能导致重复操作。'
        return self.detail_message(QMessageBox.Icon.Warning, '确认重复执行日常', text, confirm=True,
                                   accept_text='确认重新执行' if single else '确认开始')

    def start_sequence(self):
        self.refresh_participation()
        if (self.inspect or self.sequence.active or self.sequence_save_errors
                or self.upstream_pending or self.game_open_pending or self.switch_pending or self.launch_intent):
            return
        try:
            self.library_open_message = ''
            self.library_open_detail = ''
            self.sequence.block_reason = ''
            started = self.sequence.start(self.selected_sequence_order())
            if started is None:
                return
            if not started:
                blocked = [NAMES[k] for k, s in self.sequence.sessions.items() if s.busy or s.pending]
                self.sequence.block_reason = ('、'.join(blocked) + ' · 会话占用或核验中' if blocked else '队列核验尚未结束')
                self.sequence.message = '无法开始队列：' + self.sequence.block_reason
        except (OSError, ValueError, QueueCheckError) as exc:
            if isinstance(exc, QueueCheckError):
                self.sequence.block_reason = exc.caption
            self.sequence.active = False
            self.sequence.timer.stop()
            self.sequence.message = '无法开始队列：' + str(exc)
        self.update_sequence()

    def update_sequence(self, *, sync_controls=True):
        q = self.sequence
        if self.queue_was_active and not q.active and q.current and q.sessions[q.current].busy:
            # A dispatch error must not orphan the still-active step's stop route.
            self.single_active = q.current
            self.stop_intent, self.stop_sent = q.stopping, q.stop_sent
        self.queue_was_active = q.active
        self.refresh_participation()
        locked = q.active or bool(self.active_game())
        self.overview_list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if locked
                                           else QAbstractItemView.DragDropMode.InternalMove)
        for check in self.overview_checks.values():
            check.setEnabled(not locked)
        selected = self.selected_sequence_order()
        self.sequence_start.setEnabled(not q.active and not self.inspect and not self.switch_pending
                                       and not self.launch_intent and bool(selected) and not self.sequence_save_errors)
        done = '、'.join(NAMES[g] for g in q.done) or '无'
        order = selected if q.stage == 'idle' else q.order
        remaining = '、'.join(NAMES[g] for g in order if g not in q.done and g not in q.skipped and g not in q.failed and g != q.current) or '无'
        message = q.message
        if self.sequence_save_errors:
            message = '\n'.join(self.sequence_save_errors.values())
        elif not q.active and not selected:
            message = '请至少勾选一款游戏参与顺序日常'
        self.sequence_label.setText(message + '\n已完成：' + done + '；尚未执行：' + remaining)
        if sync_controls:
            self.update_controls()

    def show_detail(self, game):
        if game not in self.pages:
            return
        self.current_game = game
        self.log.clear()
        self.stack.setCurrentWidget(self.pages[game])
        self.sync_library()
        if game == '1999':
            self.log.clear()
            m = self.m9a_session
            if not self.launch_intent and not self.sequence.active and not m.busy and not m.pending:
                m.query(self.saved['1999']['executable'], self.saved['1999']['instance'])
            if self.m9a_session.record:
                self.show_m9a_record(self.m9a_session.record)
            self.refresh_m9a_today()
        elif game == 'starrail':
            if self.viewing:
                self.show_snapshot(self.viewing)
            else:
                self.refresh_today()
        elif game == 'zzz':
            self.show_zzz()
        elif game == 'endfield':
            self.show_maaend()
        self.update_controls()

    def show_overview(self):
        self.current_game = None
        self.stack.setCurrentIndex(0)
        self.sync_library()
        self.log.clear()
        self.update_controls()

    def build_detail(self, game):
        page = QWidget()
        page.setObjectName('Library')
        assets = Path(__file__).parent / 'assets'
        page.setStyleSheet(LIBRARY_STYLE
                           + DETAIL_STYLE.replace('__CHEVRON__', (assets / 'chevron-down.svg').as_posix()))
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 6, 2, 6)
        layout.setSpacing(14)
        heading = QHBoxLayout()
        accent = label('', 'Accent')
        accent.setFixedSize(12, 42)
        heading.addWidget(accent)
        heading.addSpacing(8)
        heading.addWidget(label('游戏盒子', 'LibraryTitle'))
        heading.addStretch()
        global_status = label('待命', 'LibraryStatus')
        heading.addWidget(global_status)
        heading.setContentsMargins(4, 8, 8, 8)
        layout.addLayout(heading)

        nav = QHBoxLayout()
        nav.addWidget(label(GAMES[game], 'M9ATitle'))
        nav.addStretch()
        self.game_open_buttons[game] = button('打开游戏', lambda: self.open_game(game), 'OpenLibraryGame')
        nav.addWidget(self.game_open_buttons[game])
        self.detail_upstream_buttons[game] = button('打开上游', lambda: self.open_upstream(game), 'OpenLibraryUpstream')
        nav.addWidget(self.detail_upstream_buttons[game])
        layout.addLayout(nav)

        table = QFrame()
        table.setObjectName('LibraryTable')
        body = QVBoxLayout(table)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        def section(layout_type, *, last=False):
            row = QFrame()
            if last:
                row.setObjectName('M9AFooter')
            inner = layout_type(row)
            inner.setContentsMargins(22, 13, 22, 13)
            inner.setSpacing(9)
            body.addWidget(row)
            if not last:
                divider = QFrame()
                divider.setObjectName('M9ADivider')
                divider.setFixedHeight(1)
                body.addWidget(divider)
            return inner

        if game in self.switch_plans:
            self.build_switch_panel(game, section(QVBoxLayout))

        results = section(QVBoxLayout)
        header = QHBoxLayout()
        header.addWidget(label('今日结果', 'M9AHeading'))
        header.addStretch()
        state = label('待复核', 'M9AMuted')
        header.addWidget(state)
        results.addLayout(header)
        reason = StatusLine()
        reason.hide()
        results.addWidget(reason)
        self.today_results[game] = state, reason
        if game in ('1999', 'zzz', 'starrail'):
            self.add_record_review(results, None, game, lambda: self.today_review_records.get(game), header=header)
        if game == 'starrail':
            self.starrail_review = button('复核本次记录', self.review_starrail, 'DetailReview')
            self.starrail_review_note = label('', 'M9AMuted', True)
            header.addWidget(self.starrail_review)
            results.addWidget(self.starrail_review_note)
        if game == 'endfield':
            results.addWidget(label('历史结果无法重新计算。检查占用并解除保护不会确认任务成功。', 'M9AMuted', True))

        diagnostic = section(QHBoxLayout)
        diagnostic.addWidget(label('历史与诊断', 'M9AHeading'))
        diagnostic.addStretch()
        diagnostic.addWidget(button('查看记录 ›', lambda: self.show_diagnostics(game), 'M9AHistory'))

        actions = section(QHBoxLayout, last=True)
        actions.setSpacing(11)
        action_text = QVBoxLayout()
        action_text.setSpacing(2)
        action_text.addWidget(label('单游戏日常', 'M9AHeading'))
        status = StatusLine()
        action_text.addWidget(status)
        actions.addLayout(action_text, 1)
        self.detail_status[game] = actions, status, global_status
        start = button('启动日常', lambda: self.begin_single(game), 'SequenceStart')
        actions.addWidget(start)
        if game == '1999':
            self.m9a_start, self.m9a_status = start, status
        else:
            # Retain the formatted diagnostics for the history dialog without reserving page space.
            def diagnostic_text():
                item = label('暂无记录')
                item.setParent(page)
                item.hide()
                return item
            self.page_states[game] = diagnostic_text()
            self.page_outcomes[game] = diagnostic_text()
            self.page_closings[game] = diagnostic_text()
            if game == 'starrail':
                self.start_button = start
                self.result_labels = {key: diagnostic_text() for key in ('source', 'worker')}
                self.result_labels['upstream'] = self.page_outcomes[game]
                self.status_note = diagnostic_text()
            elif game == 'zzz':
                self.zzz_start = start
                self.zzz_result = self.page_closings[game]
            else:
                self.endfield_start = start
        self.build_diagnostics(game)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addWidget(table)
        content_layout.addStretch()
        layout.addWidget(scroll(content), 1)
        return page

    def _upstream_path(self, game):
        if game in self.launch_upstreams:
            return self.launch_upstreams[game]
        key = {'1999': 'executable', 'starrail': 'cli', 'zzz': 'root'}[game]
        return self.saved[game][key]

    def open_upstream(self, game):
        if (self.inspect or self.upstream_pending or self.game_open_pending or self.switch_pending or self.launch_intent
                or (game == '1999' and self.m9a_session.pending_kind == 'start')
                or (game == 'zzz' and self.zzz_session.pending_kind == 'cli_start')
                or (game == 'endfield' and self.maaend_session.operation_pending)):
            return
        timing = self.open_timing = open_timing.OpenTiming(self.open_timing_path, game, 'upstream')
        path = self._upstream_path(game)
        self.upstream_pending = True
        self.show_open_game_status(game, f'正在打开 {UPSTREAM_NAMES[game]}…')
        self.update_controls()
        future = self.upstream_pool.submit(timing.run, upstream_gui.inspect, game, path)

        def done(future):
            try:
                result, error = future.result(), None
            except Exception as exc:
                result, error = None, exc
            self.upstream_checked.emit(game, path, result, error)

        future.add_done_callback(done)

    def open_game(self, game):
        if (game not in self.library_open_buttons or self.inspect or self.game_open_pending
                or self.upstream_pending or self.switch_pending or self.launch_intent):
            return
        timing = self.open_timing = open_timing.OpenTiming(self.open_timing_path, game, 'game')
        m, s, z = self.m9a_session, self.session, self.zzz_session
        occupied = (self.sequence.active or m.busy or m.operation_pending or s.busy or s.operation_pending
                    or bool((s.status or {}).get('active_run')) or z.busy or z.operation_pending
                    or self.maaend_session.busy or self.maaend_session.operation_pending)
        http_store = z.store
        markers = (m.store / 'active.json', *starrail.active_markers(Path(self.saved['starrail']['cli']).parent),
                   z.cli.lock, z.store / 'active.json', z.store / 'service.lock', self.maaend_session.cli.lock)

        def protected():
            if occupied:
                return True
            for marker in markers:
                try:
                    marker.stat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise RuntimeError(f'无法核对会话保护 {marker.name}') from exc
                return True
            return game == 'zzz' and any(record.get('protected') is not False for record in zzz.history(http_store))

        self.game_open_pending = True
        if game == '1999':
            prepare, args = m9a_game.prepare, (self.saved['1999']['executable'], self.saved['1999']['instance'])
        elif game == 'starrail':
            prepare, args = starrail_game.prepare, (self.saved['starrail']['cli'],)
        elif game in launch_only.GAMES:
            prepare, args = launch_only.prepare, (self.launch_settings[game], game)
            if game == 'endfield':
                args += (self.launch_upstreams[game],)
        else:
            prepare, args = zzz_game.prepare, (self.saved['zzz']['root'], self.saved['zzz']['python'])
        self.show_open_game_status(game, '正在打开游戏…')
        self.update_controls()
        options = {'protected_window': self.maaend_session.cli.protected_window} if game == 'endfield' else {}
        future = self.upstream_pool.submit(timing.run, prepare, *args, protected=protected, **options,
                                           progress=lambda message: self.game_open_progress.emit(game, message))

        def done(future):
            try:
                result, error = future.result(), None
            except Exception as exc:
                result, error = None, str(exc)
            self.game_open_finished.emit(game, result, error)

        future.add_done_callback(done)

    @Slot(str, str)
    def show_open_game_status(self, game, message, detail=None):
        message = safe_text(message)
        detail = safe_text(detail) if detail else message
        if game in AUTOMATED:
            self.game_open_messages[game] = message, self.sequence.sessions[game].message
            self.game_open_details[game] = detail
        self.library_open_message = NAMES.get(game, GAMES[game]) + ' · ' + message
        self.library_open_detail = NAMES.get(game, GAMES[game]) + ' · ' + detail
        if self.current_game is None:
            self.refresh_library_status()
        elif self.current_game == game:
            self.refresh_detail_status(game)

    def _save_open_timing(self, outcome, error=None):
        timing, self.open_timing = self.open_timing, None
        if timing is not None:
            timing.save(outcome, error)

    @Slot(str, object, object)
    def finish_open_game(self, game, result, error):
        outcome = 'failed'
        try:
            if error is not None:
                self.show_open_game_status(game, self.short_reason(error, '打开游戏失败'), error)
            else:
                window, message = result
                if window is None:
                    outcome = 'window_unobserved'
                    self.show_open_game_status(game, message)
                    return
                try:
                    if self.open_timing:
                        self.open_timing.mark('foreground_started')
                    upstream_gui.activate(window, restore_hidden=game == '1999')
                except (OSError, RuntimeError, ValueError) as exc:
                    error = exc
                    outcome = 'foreground_failed'
                    if self.open_timing:
                        self.open_timing.mark('foreground_finished')
                    context = '游戏已在 Android 前台，MuMu' if game == '1999' else f'{GAMES[game]}已运行，'
                    self.show_open_game_status(game, f'{context}窗口切换失败：{exc}')
                else:
                    if self.open_timing:
                        self.open_timing.mark('foreground_finished')
                    outcome = 'foreground_succeeded'
                    self.show_open_game_status(game, message)
        finally:
            self._save_open_timing(outcome, error)
            self.game_open_pending = False
            self.update_controls()

    def _upstream_protected(self, game, executable):
        if self.sequence.active:
            return True
        if game in launch_only.GAMES:
            return any(session.busy or session.operation_pending for session in self.sequence.sessions.values())
        if game == '1999':
            session = self.m9a_session
            return session.busy or session.operation_pending or (session.store / 'active.json').exists()
        if game == 'zzz':
            session = self.zzz_session
            return (session.busy or session.operation_pending or session.legacy_service_guard
                    or session.legacy_request_guard
                    or any(record.get('protected') is not False for record in zzz.history(session.store)))
        session = self.session
        return (session.busy or session.operation_pending or bool((session.status or {}).get('active_run'))
                or any(p.exists() for p in starrail.active_markers(executable.parent)))

    @Slot(str, str, object, object)
    def finish_open_upstream(self, game, path, result, error):
        timing = self.open_timing
        outcome = 'failed'
        try:
            tool = UPSTREAM_NAMES[game]
            if path != self._upstream_path(game):
                raise RuntimeError('上游路径已变化，请重新点击打开')
            if isinstance(error, (upstream_gui.InvalidUpstreamPath, upstream_gui.MissingUpstreamExecutable)):
                message = '尚未配置上游位置' if not path.strip() else '当前上游位置不可用'
                detail = f'{GAMES[game]} · {message}'
                if path.strip():
                    detail += f'\n当前配置　{path}\n{error}'
                self._save_open_timing(outcome, error)
                self.show_open_game_status(game, message + '，请前往设置', detail)
                if self.detail_message(QMessageBox.Icon.Warning, '无法打开上游', detail + '\n请在设置中选择上游位置。',
                                       confirm=True, accept_text='前往设置'):
                    self.navigate('settings')
                return
            if error is not None:
                raise RuntimeError(str(error))
            if result.pid:
                if timing:
                    timing.mark('foreground_started')
                try:
                    upstream_gui.activate(result)
                except (OSError, RuntimeError, ValueError):
                    outcome = 'foreground_failed'
                    raise
                finally:
                    if timing:
                        timing.mark('foreground_finished')
                outcome = 'foreground_succeeded'
                self.show_open_game_status(game, f'已切换到 {tool} 窗口')
                self.write_log(f'{GAMES[game]} · 已切换到上游窗口')
            elif result.reason:
                raise RuntimeError(result.reason)
            elif self._upstream_protected(game, result.executable):
                raise RuntimeError('仍有执行或会话保护，只有已核实的上游窗口可以切换')
            elif monotonic() - self.upstream_launch_times.get(game, float('-inf')) < 15:
                outcome = 'duplicate_suppressed'
                self._save_open_timing(outcome)
                note = '已提交打开请求，正在等待上游窗口或进程交接，请稍后查看'
                self.show_open_game_status(game, f'已提交打开 {tool} 请求', note)
                self.detail_message(QMessageBox.Icon.Warning, '无法打开上游', note)
            else:
                if timing:
                    timing.mark('preflight_completed')
                    timing.mark('launch_requested')
                upstream_gui.launch(game, result.executable)
                if timing:
                    timing.mark('launch_returned')
                outcome = 'submitted'
                self.upstream_launch_times[game] = monotonic()
                self.show_open_game_status(game, f'已提交打开 {tool} 请求')
                self.write_log(f'{GAMES[game]} · 已提交打开上游窗口请求')
        except (RuntimeError, OSError, ValueError) as exc:
            self._save_open_timing(outcome, error or exc)
            self.show_open_game_status(game, self.short_reason(str(exc), '打开上游失败'), str(exc))
            self.detail_message(QMessageBox.Icon.Warning, '无法打开上游', str(exc))
        finally:
            self._save_open_timing(outcome)
            self.upstream_pending = False
            self.update_controls()

    def start_task(self):
        self.begin_single('starrail')

    def start_m9a(self):
        self.begin_single('1999')

    def start_zzz(self):
        self.begin_single('zzz')

    def single_blocked(self, game):
        return (self.inspect or self.sequence.active or self.launch_intent or self.switch_pending
                or self.upstream_pending or self.game_open_pending
                or self.sequence.sessions[game].pending
                or (game == 'zzz' and not self.zzz_session.can_start)
                or (game != 'starrail' and self.session.observed_execution)
                or any(x.busy or x.operation_pending for x in self.sequence.sessions.values()))

    def check_single_repeat(self, game, value, previous=None):
        try:
            current = repeat.previous(game, self.sequence.sessions[game], value)
            if previous is None and current.risk:
                if not self.confirm_repeat({game: current}, single=True) or self.single_blocked(game):
                    return None
                previous = current
                current = repeat.previous(game, self.sequence.sessions[game], value)
            if previous is not None and current != previous:
                raise ValueError('上次记录或游戏日已变化，请重新检查并启动')
            return current
        except (OSError, ValueError, RuntimeError) as exc:
            self.detail_message(QMessageBox.Icon.Warning, NAMES[game] + ' · 暂不能启动',
                                self.public_reason(str(exc), '上次日常记录或执行占用无法核实'))
            return None

    def begin_single(self, game):
        if self.single_blocked(game):
            return
        if game in self.settings_errors:
            self.sync_library()
            return
        self.refresh_participation()
        value = dict(self.saved[game])
        previous = self.check_single_repeat(game, value)
        if previous is None:
            return
        self.single_participation = (game, current_run_id(game, self.sequence.sessions[game]))
        self.library_open_message = self.library_open_detail = ''
        self.game_open_messages.pop(game, None)
        self.game_open_details.pop(game, None)
        self.single_active = game
        self.stop_intent = self.stop_sent = False
        if game == 'zzz':
            if not self.zzz_session.start(value['root'], value['python'], close_game=value['close_game']):
                self.single_active = None
        elif game == 'endfield':
            if not self.maaend_session.start(value['executable'], value['launcher']):
                self.single_active = None
        else:
            session = self.sequence.sessions[game]
            # Reserve UI ownership before async query; a stop during preflight cancels launch.
            self.launch_intent = (game, value, session.revision, previous)
            accepted = (session.query(value['cli']) if game == 'starrail' else
                        session.query(value['executable'], value['instance']))
            if not accepted:
                self.launch_intent = None
                self.single_active = None
        if self.single_active is None:
            self.single_participation = None
        self.update_controls()

    def preflight_done(self, game, token, revision, kind, value, error):
        intent = self.launch_intent
        session = self.sequence.sessions[game]
        if (not intent or intent[0] != game or kind != 'query' or
                token != session._job_id or revision != intent[2]):
            return
        # The session's queued receiver must finish validating the response first.
        self.finish_preflight(intent, token, error)

    def finish_preflight(self, intent, token, error):
        if self.launch_intent is not intent:
            return
        game, value, revision, previous = intent
        session = self.sequence.sessions[game]
        self.launch_intent = None
        accepted = False
        if (not error and not self.stop_intent and session.revision == revision and token == session._job_id
                and not self.sequence.active and not self.switch_pending and not self.upstream_pending
                and not self.game_open_pending and not session.pending
                and (game == 'starrail' or not self.session.observed_execution)
                and not any(x.busy or x.operation_pending for x in self.sequence.sessions.values())
                and self.check_single_repeat(game, value, previous) is not None):
            if game == 'starrail':
                accepted = session.start(value['cli'], 'routine', close_game=value['close_game'])
                if accepted:
                    self.viewing = None
                    self.result_labels['upstream'].setText('等待本次结果')
            else:
                accepted = session.start(close_mumu=value['close_mumu'], quit_m9a=value['quit_m9a'])
        if not accepted:
            self.single_participation = self.single_active = None
        self.update_controls()

    def query_starrail(self):
        if self.launch_intent:
            return
        self.refresh_today()
        if not self.session.busy and not self.sequence.active:
            self.session.query(self.saved['starrail']['cli'])

    def starrail_review_block(self):
        s = self.session
        if self.review_pending:
            return '正在读取其他记录，请稍后复核'
        if self.sequence.active:
            return '顺序日常仍在处理，请等队列结束后复核'
        if self.launch_intent or self.stop_intent or s.operation_pending:
            return '会话正在处理启动或停止，请稍后复核'
        if any(item.busy or item.operation_pending for item in self.sequence.sessions.values() if item is not s):
            return '其他游戏会话仍在处理，请稍后复核'
        if s.pending:
            return '正在读取上游记录，请等本次读取结束'
        return ''

    def review_starrail(self):
        s = self.session
        if self.starrail_review_block():
            return
        if s.busy and s.phase == 'unknown' and s.run_id:
            s.poll(review=True)

    def update_starrail_review(self):
        s = self.session
        key = s.run_id
        waiting = bool(key) and s.busy and s.phase == 'unknown'
        reviewing = s.pending_kind == 'review'
        blocked = self.starrail_review_block() if waiting and not reviewing else ''
        self.starrail_review.setVisible(waiting or reviewing)
        self.starrail_review.setToolTip(f'只读核对当前运行编号 {key}，后台观察仍独立进行。')
        self.starrail_review.setEnabled(waiting and not reviewing and not blocked)
        self.starrail_review.setText('正在读取…' if reviewing else '复核本次记录')
        target = (s.cli if s.busy else self.saved['starrail']['cli'], key)
        outcome, detail = (s.review_feedback if s.review_target == target else None) or ('', '')
        if reviewing:
            text, detail = '正在读取…', ''
        else:
            reason = self.public_reason(detail, '详细原因见诊断')
            text = ' · '.join(filter(None, (outcome, reason, blocked)))
        self.starrail_review_note.setText(f'{key} · {text}' if key and text else text)
        self.starrail_review_note.setToolTip(tooltip_text(detail))
        self.starrail_review_note.setVisible(bool(text) and s.busy)

    def active_game(self):
        if self.sequence.active:
            return self.sequence.current
        if self.single_active:
            session = self.sequence.sessions[self.single_active]
            if self.single_active == 'endfield' and not session.pending and session.cli.process is None:
                return None
            if self.launch_intent or session.busy or session.pending:
                return self.single_active
        return None

    def stop_task(self):
        if self.inspect:
            return
        if self.sequence.active:
            if self.sequence.current == 'starrail' and self.session.busy:
                self.session.stop_requested = True
            self.sequence.stop()
            return
        game = self.active_game()
        if game is None:
            return
        self.single_active = game
        self.stop_intent = True
        if game == 'starrail':
            self.session.stop_requested = True  # Pending start must also veto automatic closing.
        elif game == 'endfield':
            self.maaend_session.stop()
        if self.launch_intent:
            self.launch_intent = None  # Query is read-only; its later callback may not launch.
        self.deliver_stop()
        self.update_controls()

    def deliver_stop(self):
        if (not self.sequence.active and self.stop_intent and not self.stop_sent
                and self.single_active == 'starrail' and self.session.can_stop):
            self.stop_sent = True  # Set before changed signals; send only to this owned session.
            if not self.session.stop():
                self.stop_sent = False

    def update_controls(self):
        self.update_sequence(sync_controls=False)
        s = self.session
        m = self.m9a_session
        z = self.zzz_session
        e = self.maaend_session
        for item in (*self.upstream_buttons.values(), *self.detail_upstream_buttons.values()):
            item.setEnabled(not self.inspect and not self.upstream_pending and not self.game_open_pending
                            and not self.switch_pending)
        for item in (*self.game_open_buttons.values(), *self.library_open_buttons.values()):
            item.setEnabled(not self.inspect and not self.upstream_pending and not self.game_open_pending
                            and not self.switch_pending)
        game = self.active_game()
        if game is None and not self.launch_intent:
            self.single_active = None
        if self.sequence.active:
            self.state_label.setText('顺序日常 · ' + self.sequence.message)
        elif game:
            session = self.sequence.sessions[game]
            message = session.message
            if self.stop_intent:
                hint = self.manual_stop_hint(game) or '等待停止及执行器释放'
                message = '\n'.join(dict.fromkeys((hint, session.message)))
            self.state_label.setText(GAMES[game] + ' · ' + message)
        else:
            protected = [GAMES[k] for k, item in self.sequence.sessions.items() if item.busy]
            self.state_label.setText('保护待复核 · ' + '、'.join(protected) if protected else '无活动任务')
        for key, session in self.sequence.sessions.items():
            message = session.message
            if key == 'zzz' and session.cli.protected:
                message = '执行保护中 · ' + message
            if key != '1999':
                self.page_states[key].setText(message)
        if self.stop_intent and game == 'starrail' and not self.stop_sent:
            QTimer.singleShot(0, self.deliver_stop)
        # 实际任务占用/控制操作互斥；后台只读观察不锁其他页面。
        unlocked = (not self.launch_intent and not self.sequence.active and not self.game_open_pending and not self.switch_pending
                    and not any(item.busy or item.operation_pending for item in self.sequence.sessions.values()))
        for switch_game in self.switch_widgets:
            self.update_switch_controls(switch_game)
        self.start_button.setEnabled(unlocked and not s.pending and not self.inspect)
        self.query_button.setEnabled(not self.sequence.active and not s.pending and not s.busy)
        self.update_starrail_review()
        for refresh in self.today_review_refresh.values():
            refresh()
        self.stop_button.setEnabled(not self.inspect and (self.sequence.active or game is not None))
        self.zzz_start.setEnabled(unlocked and not s.observed_execution and z.can_start and not self.inspect)
        self.zzz_start.setToolTip('旧服务保护、执行占用或身份未确认时不可启动' if not z.can_start else '通过官方 CLI 执行实例 1 的默认日常组')
        blocked = self.review_block(z)
        self.zzz_query.setEnabled(not blocked)
        self.zzz_recover.setVisible(z.cli.protected and z.cli.process is None)
        self.zzz_recover.setEnabled(not self.inspect and not blocked and z.can_recover)
        if z.pending_kind in ('cli_review', 'cli_recover'):
            self.set_review_note('zzz', '正在核对原会话…')
        elif z.manual_feedback:
            self.set_review_note('zzz', *z.manual_feedback, blocked=blocked)
        else:
            self.set_review_note('zzz', (blocked or ('原请求身份尚未核实' if not z.can_recover else ''))
                                 if not self.zzz_recover.isHidden() else '')
        self.endfield_start.setEnabled(unlocked and not s.observed_execution and not e.pending and not self.inspect)
        self.endfield_recover.setVisible(e.cli.protected and e.cli.process is None)
        self.endfield_recover.setEnabled(not self.inspect and not self.review_block(e, recovery=True))
        self.update_recovery_note('endfield', e, 'recover', e.cli.protected, self.endfield_recover)
        m9a_recovery = (not self.inspect and not any(item.busy or item.operation_pending
                        for item in (s, z, e)))
        self.m9a_query.setVisible(m.can_release or m.pending_kind == 'release')
        self.m9a_query.setEnabled(m9a_recovery and m.can_release and not self.review_block(m, recovery=True))
        self.update_recovery_note('1999', m, 'release', m.busy, self.m9a_query)
        self.m9a_manual_close.setVisible(m.can_close_mumu)
        self.m9a_manual_close.setEnabled(m9a_recovery and not self.launch_intent and not self.game_open_pending and not s.pending and m.can_close_mumu)
        reviewable = {'1999': m.can_release or m.can_close_mumu, 'zzz': not self.zzz_recover.isHidden(),
                      'endfield': not self.endfield_recover.isHidden(),
                      'starrail': (s.busy and s.phase == 'unknown') or (bool(s.status) and s.remote_busy and not s.status.get('active_run'))}
        for key, links in self.review_links.items():
            for link in links:
                link.setVisible(bool(reviewable[key]))
                if key == 'zzz':
                    link.setEnabled(self.zzz_recover.isEnabled())
                elif key == 'endfield':
                    link.setEnabled(self.endfield_recover.isEnabled())
        self.m9a_start.setEnabled(unlocked and not s.observed_execution and not m.pending and not self.inspect)
        if s.pending_kind == 'finish_query':
            self.status_note.setText('本次已结束，正在复核上游占用')
        elif s.status:
            note = ('需重新查询后才能启动' if s.remote_busy and s.status.get('active_run') is None
                    else '有活动任务' if s.status.get('active_run') is not None else '上游空闲')
            self.status_note.setText(f'版本 {s.status.get("version", "未知")}；{note}。查询仅表示当时状态。')
        else:
            self.status_note.setText('状态未确认；请检查路径并查询上游状态')

        self.sync_library()

    def write_log(self, text):
        from .data import safe_text
        self.log.appendPlainText(safe_text(text))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and hasattr(self, 'game_day_timer'):
            self.refresh_today()
            self.refresh_m9a_today()
            if self.current_game == 'zzz':
                self.show_zzz()

    def set_today_result(self, game, status, reason='', *, title='', record=None):
        if game in self.today_review_refresh:
            self.today_review_records[game] = record
            self.today_review_refresh[game]()
        text = title or TODAY_LABELS.get(status, '待复核')
        reason = safe_text(reason)
        overview = self.overview_results[game][1]
        overview.setText(text)
        overview.setToolTip(tooltip_text(reason))
        state, detail = self.today_results[game]
        state.setText(text)
        brief = self.public_reason(reason, '详细原因见诊断')
        detail.set_message(brief)
        detail.setToolTip(tooltip_text(reason))
        detail.setVisible(bool(brief and brief != text))
        if self.diagnostics[game][0].isVisible():
            self.refresh_diagnostics(game)

    def refresh_today(self):
        if not hasattr(self, 'game_day_timer'):
            return
        now = datetime.now().astimezone()
        scope = read_summary_scope(self.saved['starrail']['cli'], now=now)
        checked = None
        associated = False
        original = None
        status, reason = 'unknown', '账号或游戏日未核实'
        if scope is not None:
            boundary = now.replace(hour=scope['refresh_hour'], minute=0, second=0, microsecond=0)
            if boundary <= now:
                boundary += timedelta(days=1)
            self.game_day_timer.start(int((boundary - now).total_seconds() * 1000) + 1)
            status, reason = 'idle', ''
            records = {r['run_id']: r for r in self.records}
            if self.viewing:
                records[self.viewing['run_id']] = self.viewing
            today = []
            for record in records.values():
                if record.get('task') != 'routine' or not record.get('lock_acquired'):
                    continue
                saved_scope = record.get('summary_scope')
                if saved_scope and saved_scope.get('account') != scope['account']:
                    continue
                try:
                    started = datetime.fromisoformat(record['started_at'])
                    if started.tzinfo is None or started > now:
                        continue
                except (KeyError, TypeError, ValueError):
                    continue
                if game_day(started.astimezone(now.tzinfo), scope['refresh_hour']) == scope['day']:
                    today.append((started, record['run_id'], record))
            if today:
                _, _, latest = max(today)
                if latest.get('summary_scope') == scope:
                    associated = True
                    original = latest
                    checked = self.checked_record('starrail', latest) if review.eligible('starrail', latest) else None
                    if checked and checked[2]:
                        latest = checked[2]
                    status = latest.get('daily_state', latest['state'])
                    reason = latest.get('daily_reason') or latest.get('error') or ''
                else:
                    status, reason = 'unknown', '本次运行账号或游戏日归属未核实'
        else:
            self.game_day_timer.stop()
        if self.session.busy:
            current = self.session.last_result or {}
            observed = current.get('daily_state', current.get('state'))
            if self.session.phase == 'unknown' or observed == 'unknown':
                status = 'record_unreadable' if current.get('record_unreadable') else 'unknown'
                reason = current.get('daily_reason') or self.session.message
            elif not current:
                status, reason = 'starting', ''
            elif observed == 'running':
                status, reason = 'running', ''
        title = ''
        if status == 'unknown' and not self.session.busy:
            if checked:
                title = review.CHECKED
            elif not associated:
                title = '结果未知'
        self.set_today_result('starrail', status, reason, title=title,
                              record=None if self.session.busy else original)
        self.update_starrail_review()
        candidates = list(self.records) + ([self.viewing] if self.viewing else [])
        latest = max(candidates, key=lambda r: (r.get('started_at') or '', r['run_id'])) if candidates else None
        if latest and not self.session.busy and review.eligible('starrail', latest):
            saved = self.checked_record('starrail', latest)
            if saved and saved[2]:
                latest = saved[2]
        self.overview_results['starrail'][0].setText(
            LABELS.get(latest.get('daily_state', latest['state']), '未知') if latest else '暂无记录')

    def show_snapshot(self, data):
        self.viewing = data
        self.result_labels['source'].setText(data['run_id'])
        self.result_labels['upstream'].setText(LABELS[data.get('daily_state', data['state'])])
        self.page_closings['starrail'].setText((data.get('game_close') or {}).get('reason', '暂无收尾记录'))
        self.refresh_today()
        self.result_labels['worker'].setText({'alive': '运行中', 'exited': '原 worker 已退出', 'unknown': '未确认'}.get(data['worker'], '未确认'))
        if reason := data.get('daily_reason') or data['error']:
            self.result_labels['upstream'].setText(self.short_reason(reason, LABELS[data.get('daily_state', data['state'])]))
        text = f'运行编号：{data["run_id"]}\n日志文件：{data.get("log_path", "未提供")}\n' + data['log']
        if data.get('archive_warning'):
            text = data['archive_warning'] + '\n' + text
        if data.get('game_close'):
            text = '游戏关闭：' + data['game_close']['reason'] + '\n' + text
        if self.current_game == 'starrail' and self.log.toPlainText() != text:
            self.log.setPlainText(text)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def receive_history(self, records):
        self.records = list({r['run_id']: r for r in records}.values())
        records = self.records
        self.refresh_today()
        if records and not self.session.busy and self.viewing is None:
            latest = max(records, key=lambda r: (r.get('started_at') or '', r['run_id']))
            self.show_snapshot(latest)
        if getattr(self, 'history_dialog', None):
            self.history_picker.clear()
            for record in records:
                self.history_picker.addItem(f'{record.get("started_at") or record["run_id"]} · {record.get("task") or "未知任务"} · {LABELS[record.get("daily_state", record["state"])]} · {record["run_id"]}', record)
            if not records:
                self.history_text.setPlainText('当前安装目录没有运行记录。')

    def history_dialog_shell(self, title, size, *, parent=None):
        dialog = QDialog(parent or self)
        dialog.setObjectName('GameHistory')
        dialog.setWindowTitle(title)
        chevron = (Path(__file__).parent / 'assets/chevron-down.svg').as_posix()
        apply_dialog_theme(dialog, HISTORY_STYLE.replace('__CHEVRON__', chevron))
        dialog.resize(*size)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        return dialog, layout

    def build_diagnostics(self, game):
        dialog, layout = self.history_dialog_shell('历史与诊断 · ' + GAMES[game], (490, 300))
        dialog.setObjectName('GameDiagnostics')
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        layout.addWidget(label('历史与诊断', 'M9ATitle'))
        layout.addWidget(label('最近一次执行', 'M9AHeading'))
        summary = QFrame()
        summary.setObjectName('DiagnosticSummary')
        rows = QGridLayout(summary)
        rows.setContentsMargins(14, 12, 14, 12)
        rows.setHorizontalSpacing(16)
        rows.setVerticalSpacing(9)
        fields = {}
        for index, title in enumerate(('执行结果', '今日结果', '游戏收尾', '刷取关卡')):
            heading = label(title, 'M9AMuted')
            value = label('', wrap=True)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            rows.addWidget(heading, index, 0)
            rows.addWidget(value, index, 1)
            fields[title] = heading, value
        rows.setColumnStretch(1, 1)
        layout.addWidget(summary)
        history_title = '查看历史记录  ›' if game == 'endfield' else '查看历史记录与复核  ›'
        layout.addWidget(button(history_title, lambda: self.show_history(game, parent=dialog), 'HistoryLink'))
        note = label('', 'M9AMuted', True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        actions.addStretch()
        if game != 'starrail':
            attr, title, callback = {
                '1999': ('m9a_query', '解除本地保护', self.query_m9a),
                'zzz': ('zzz_recover', '检查占用并结束会话', self.recover_zzz),
                'endfield': ('endfield_recover', '检查占用并解除保护', self.recover_maaend),
            }[game]
            control = button(title, callback)
            setattr(self, attr, control)
            actions.addWidget(control)
            self.review_notes[game] = label('', 'M9AMuted', True)
            layout.addWidget(self.review_notes[game])
        if game == '1999':
            self.m9a_manual_close = button('复核并关闭 MuMu', self.confirm_close_mumu)
            actions.addWidget(self.m9a_manual_close)
        elif game == 'starrail':
            self.query_button = button('查询上游占用', self.query_starrail)
            actions.addWidget(self.query_button)
        elif game == 'zzz':
            self.zzz_query = button('检查执行占用', self.refresh_zzz)
            actions.addWidget(self.zzz_query)
        actions.addWidget(button('关闭', dialog.close))
        layout.addLayout(actions)
        self.diagnostics[game] = dialog, (fields, note)

    def refresh_diagnostics(self, game):
        _, (fields, note) = self.diagnostics[game]
        session = self.sequence.sessions[game]
        stages = ()
        closing = ''
        result, today = (item.text() for item in self.overview_results[game])
        if game == 'starrail':
            status = '\n'.join(dict.fromkeys(filter(None, (self.status_note.text(), session.message,
                (session.last_result or {}).get('error')))))
        elif game == '1999':
            status = self.manual_stop_hint(game) or session.message
        elif game == 'endfield':
            record = session.cli.record or {}
            if hint := self.manual_stop_hint(game):
                status = hint
            else:
                parts = [record.get('error') or session.message]
                if record.get('exit_code') is not None:
                    parts.append('MaaEnd 已退出')
                if session.cli.protected and session.cli.process is None:
                    parts.append('核实后可点击「检查占用并解除保护」。')
                status = '\n'.join(dict.fromkeys(filter(None, parts)))
            closing = self.page_closings[game].text()
        else:
            record = session.cli.record or {}
            if record.get('session_ended') and record.get('state') != 'unknown':
                stages = record.get('daily_stages') or ()
            if record.get('game_close'):
                closing = self.zzz_result.text()
            parts = []
            if session.pending_kind == 'manual_occupancy':
                parts.append('正在检查执行占用…')
            elif session.occupancy_feedback:
                parts.extend(session.occupancy_feedback)
            if blocked := self.review_block(session):
                if session.pending_kind != 'manual_occupancy':
                    parts.append(blocked)
            if hint := self.manual_stop_hint(game):
                parts.append(hint)
            if not session.can_start and session.message != '待执行':
                parts.append(session.message)
            status = '\n'.join(dict.fromkeys(filter(None, parts)))
        for title, text in (('执行结果', result), ('今日结果', today),
                            ('游戏收尾', closing), ('刷取关卡', '、'.join(stages))):
            heading, value = fields[title]
            heading.setVisible(bool(text))
            value.setVisible(bool(text))
            value.setText(safe_text(text))
        if game in self.review_notes and self.review_notes[game].property('diagnosticDetail'):
            status += '\n' + self.review_notes[game].property('diagnosticDetail')
        note.setText(safe_text(status))

    def show_diagnostics(self, game):
        self.refresh_diagnostics(game)
        dialog = self.diagnostics[game][0]
        dialog.show()
        dialog.raise_()

    def show_history(self, game=None, *, parent=None):
        game = game if isinstance(game, str) else self.current_game
        if game is None:
            return
        if game == 'zzz':
            self.show_zzz_history(parent=parent)
            return
        if game == '1999':
            self.show_m9a_history(parent=parent)
            return
        if game == 'endfield':
            self.show_maaend_history(parent=parent)
            return
        if getattr(self, 'history_dialog', None):
            self.history_dialog.raise_()
            return
        dialog, layout = self.history_dialog_shell('三月七真实运行记录', (780, 560), parent=parent)
        layout.addWidget(label('只读当前三月七安装目录的记录，历史选择不会接管任务或改变停止目标。', 'Hint', True))
        self.history_picker = history_picker(dialog)
        self.history_text = QPlainTextEdit()
        self.history_text.setReadOnly(True)
        def selected(index):
            data = self.history_picker.itemData(index)
            if data:
                daily = LABELS[data.get('daily_state', data['state'])]
                self.history_text.setPlainText(f'历史快照 · 运行编号：{data["run_id"]}\n上游：{LABELS[data["state"]]}\n日常结果：{daily}\n'
                    + data.get('summary_text', '') + ('\n游戏关闭：' + data['game_close']['reason'] if data.get('game_close') else '') + f'\n\n日志文件：{data.get("log_path", "未提供")}\n' + data['log'])
        self.history_picker.currentIndexChanged.connect(selected)
        records = QWidget()
        record_layout = QVBoxLayout(records)
        record_layout.addWidget(self.history_picker)
        record_layout.addWidget(self.history_text, 1)
        self.add_record_review(record_layout, self.history_picker, 'starrail', self.history_picker.currentData)
        layout.addWidget(self.history_tabs(records), 1)
        self.add_history_close(dialog, layout)
        self.history_dialog = dialog
        dialog.finished.connect(lambda: self.clear_starrail_history(dialog))
        self.receive_history(self.records)
        self.session.history(self.saved['starrail']['cli'], archive=False)
        dialog.show()

    def clear_starrail_history(self, dialog):
        if self.history_dialog is dialog:
            self.history_dialog = None
        dialog.deleteLater()

    def history_tabs(self, records):
        tabs = QTabWidget()
        tabs.addTab(records, '历史记录')
        live = QPlainTextEdit()
        live.setReadOnly(True)
        live.setPlainText(self.log.toPlainText() or '暂无本次诊断。')
        tabs.addTab(live, '当前诊断')
        return tabs

    @staticmethod
    def add_history_close(dialog, layout):
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText('关闭')
        close.rejected.connect(dialog.close)
        layout.addWidget(close)

    def closeEvent(self, event):
        if (self.review_pending or self.launch_intent or self.upstream_pending or self.game_open_pending
                or self.switch_pending or self.session.pending
                or self.m9a_session.pending or self.zzz_session.operation_pending or self.maaend_session.operation_pending):
            self.detail_message(QMessageBox.Icon.Information, '后台调用尚未返回',
                                '请等待本次调用返回；关闭窗口不会停止管理员任务。')
            event.ignore()
            return
        if any(item.busy for item in self.sequence.sessions.values()) and not self.detail_message(
                QMessageBox.Icon.Question, '关闭观察窗口？', '任务可能仍在运行。关闭窗口不会发送停止指令。',
                confirm=True, accept_text='仅关闭窗口'):
            event.ignore()
            return
        self.participation_timer.stop()
        self.game_day_timer.stop()
        self.m9a_day_timer.stop()
        self.zzz_game_day_timer.stop()
        self.sequence.shutdown()
        for item in self.sequence.sessions.values():
            item.shutdown()
        self.upstream_pool.shutdown(wait=False)
        event.accept()

    def build_switch_panel(self, game, plans):
        plans.addWidget(label('执行方案', 'M9AHeading'))
        plan_row = QHBoxLayout()
        picker = PlanPicker()
        picker.setObjectName('M9APlan')
        picker.setAccessibleName('执行方案')
        plan_row.addWidget(picker, 1)
        plan_status = label('', 'M9AMuted', True)
        actions = {}
        for key, symbol, tip in (
                ('view', '', '查看方案'),
                ('new', '+', '添加方案'),
                ('rename', '✎', '重命名'),
                ('overwrite', QStyle.StandardPixmap.SP_DialogSaveButton, '覆盖当前'),
                ('delete', QStyle.StandardPixmap.SP_TrashIcon, '删除')):
            icon = PlanButton(symbol if isinstance(symbol, str) else '')
            icon.setObjectName('M9ATool')
            icon.clicked.connect(lambda checked=False, action=key: self.switch_action(game, action))
            if key == 'view':
                icon.setIcon(QIcon(str(Path(__file__).parent / 'assets/eye.svg')))
            elif not isinstance(symbol, str):
                icon.setIcon(icon.style().standardIcon(symbol))
            icon.setToolTip(tip)
            icon.setAccessibleName(tip)
            actions[key] = icon
            plan_row.addWidget(icon)
        plans.addLayout(plan_row)
        plans.addWidget(plan_status)
        self.switch_widgets[game] = picker, plan_status, actions
        self.reload_switch_panel(game)
        picker.activated.connect(lambda: self.switch_action(game, 'apply' if picker.currentData() else 'use_upstream'))

    def reload_switch_panel(self, game, *, review=None):
        picker, status, _ = self.switch_widgets[game]
        previous = picker.blockSignals(True)
        picker.clear()
        picker.addItem('沿用上游开关', None)
        try:
            book = self.switch_plans[game]
            data = book.read()
            for key, plan in data['plans'].items():
                picker.addItem(plan['name'], key)
            selected = data['selected']
            reviewing = review in data['plans']
            picker.setCurrentIndex(max(0, picker.findData(review if reviewing else selected)))
            message = f'启动日常时应用：{data["plans"][selected]["name"]}' if selected else '日常沿用上游开关'
            if reviewing:
                message = f'本次未应用「{data["plans"][review]["name"]}」。{message}。'
            marked = book.marker.exists()
            if marked:
                message = f'方案恢复未确认，日常已锁定。请核对恢复标记：{book.marker}'
            status.setText(message)
            status.setVisible(marked or reviewing)
            picker.setToolTip('')
        except (OSError, ValueError) as exc:
            status.setText(f'方案读取失败：{exc}')
            status.show()
            picker.setToolTip('方案读取失败')
        finally:
            picker.blockSignals(previous)

    def switch_controls_allowed(self):
        return (not self.inspect and not self.switch_pending and not self.sequence.active
                and not self.launch_intent and not self.upstream_pending and not self.game_open_pending
                and not any(s.busy or s.operation_pending for s in self.sequence.sessions.values()))

    def update_switch_controls(self, game):
        picker, _, actions = self.switch_widgets[game]
        enabled = self.switch_controls_allowed() and not picker.toolTip()
        picker.setEnabled(enabled)
        for action, item in actions.items():
            if action == 'view':
                item.setEnabled(picker.count() > 1)
            else:
                item.setEnabled(enabled and (action == 'new' or picker.currentData() is not None))

    def show_plan_view(self, game):
        try:
            saved = self.switch_plans[game].read()['plans']
        except (OSError, ValueError) as exc:
            self.detail_message(QMessageBox.Icon.Warning, '无法查看方案', str(exc))
            return
        if not saved:
            return
        dialog, layout = self.history_dialog_shell('查看方案 · ' + GAMES[game], (520, 430))
        dialog.setObjectName('PlanView')
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        layout.addWidget(label('任务开关快照', 'M9AHeading'))
        layout.addWidget(label('仅保存任务的启用与禁用状态。关卡、次数及倍率由上游配置。', 'M9AMuted', True))
        picker = history_picker(dialog)
        picker.setAccessibleName('选择要查看的已保存方案')
        for key, plan in saved.items():
            picker.addItem(plan['name'], key)
        picker.setCurrentIndex(max(0, picker.findData(self.switch_widgets[game][0].currentData())))
        layout.addWidget(picker)
        rows = QTextEdit(dialog)
        rows.setReadOnly(True)
        rows.document().setDocumentMargin(12)
        layout.addWidget(rows, 1)
        current, note = None, ''
        names = zzz_app_names.read_app_names(self.saved['zzz']['root']) if game == 'zzz' else {}
        if game == '1999':
            try:
                settings = self.saved[game]
                current = task_switches.m9a_change(settings['executable'], settings['instance']).switches
            except (OSError, ValueError) as exc:
                note = f'当前 M9A 清单不可核对：{exc}'

        def display():
            switches = saved[picker.currentData()]['switches']
            difference = m9a.task_switch_difference(current, switches) if current is not None else note
            groups = {True: [], False: []}
            unresolved = []
            for key, enabled in switches.items():
                name = key.partition('<|||>')[0] if game == '1999' else names.get(key)
                if not name:
                    unresolved.append(key)
                    name = f'任务名称待确认（{len(unresolved)}）'
                groups[enabled].append(name)
            sections = [f'<p>{escape(difference)}</p>'] if difference else []
            for enabled, heading in ((True, '已开启任务'), (False, '已关闭任务')):
                sections.append(f'<p style="color:#7ddcff; font-weight:600">{heading}</p>')
                sections.extend(f'<p style="margin:2px 0">{escape(name)}</p>'
                                for name in groups[enabled] or ['无'])
            rows.setHtml(''.join(sections))
            rows.verticalScrollBar().setValue(0)
            rows.setToolTip(tooltip_text('任务名称诊断\n' + '\n'.join(
                f'{index}. {key}' for index, key in enumerate(unresolved, 1))) if unresolved else '')

        picker.currentIndexChanged.connect(display)
        display()
        self.add_history_close(dialog, layout)
        dialog.show()

    def plan_name(self, title, current=''):
        dialog = QInputDialog(self)
        dialog.setWindowTitle(title)
        dialog.setLabelText('方案名称')
        dialog.setTextValue(current)
        dialog.setOkButtonText('确定')
        dialog.setCancelButtonText('取消')
        box = dialog.findChild(QDialogButtonBox)
        box.button(QDialogButtonBox.StandardButton.Ok).setProperty('dialogPrimary', True)
        apply_dialog_theme(dialog)
        return dialog.textValue() if dialog.exec() == QDialog.DialogCode.Accepted else None

    def detail_message(self, icon, title, text, *, confirm=False, parent=None, accept_text='确认'):
        buttons = (QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                   if confirm else QMessageBox.StandardButton.Ok)
        dialog = QMessageBox(icon, title, text, buttons, parent or self)
        dialog.setOption(QMessageBox.Option.DontUseNativeDialog)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        if confirm:
            accept = dialog.button(QMessageBox.StandardButton.Yes)
            accept.setText(accept_text)
            cancel = dialog.button(QMessageBox.StandardButton.No)
            cancel.setText('取消')
            dialog.setDefaultButton(cancel)
            dialog.setEscapeButton(cancel)
            cancel.setProperty('dialogPrimary', True)
        else:
            ok = dialog.button(QMessageBox.StandardButton.Ok)
            ok.setText('确定')
            dialog.setDefaultButton(ok)
            dialog.setEscapeButton(ok)
            ok.setProperty('dialogPrimary', True)
        apply_message_theme(dialog)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def switch_action(self, game, action):
        if action == 'view':
            self.show_plan_view(game)
            return
        if not self.switch_controls_allowed():
            return
        picker = self.switch_widgets[game][0]
        key = picker.currentData()
        book = self.switch_plans[game]
        if action == 'new':
            if picker.count() - 1 >= task_switches.LIMIT:
                self.detail_message(QMessageBox.Icon.Information, '方案已满',
                                  f'每款游戏最多新增至 {task_switches.LIMIT} 套，请先删除已有方案。')
                return
            name = self.plan_name('保存为新配置')
            if name is None:
                return
        elif action != 'use_upstream':
            if key is None:
                return
            name = picker.currentText()
            if action == 'rename':
                name = self.plan_name('重命名方案', name)
                if name is None:
                    return
            if action in ('overwrite', 'delete'):
                title = '覆盖已有配置' if action == 'overwrite' else '删除配置'
                if not self.detail_message(QMessageBox.Icon.Question, title, f'{title}「{name}」？',
                        confirm=True, accept_text='覆盖' if action == 'overwrite' else '删除'):
                    return
        if not self.switch_controls_allowed():
            return
        if game == '1999':
            args = (self.saved['1999']['executable'], self.saved['1999']['instance'])
            change, check = task_switches.m9a_change, self.m9a_session.switch_guard
        else:
            args = (self.saved['zzz']['root'], self.saved['zzz']['python'])
            change, check = task_switches.zzz_change, self.zzz_session.switch_guard

        def operate():
            if action == 'apply':
                book.apply(lambda switches: change(*args, switches), lambda: check(*args), key=key)
            elif action == 'use_upstream':
                book.edit(action)
            else:
                def source():
                    check(*args)
                    return change(*args)
                book.edit(action, key, name=name, source=source)

        self.switch_pending = True
        self.update_controls()
        self.update_sequence()

        def done(future):
            error = future.exception()
            self.switches_finished.emit(game, action, str(error) if error else None)

        self.upstream_pool.submit(operate).add_done_callback(done)

    @Slot(str, str, object)
    def finish_switch_action(self, game, action, error):
        self.switch_pending = False
        review = self.switch_widgets[game][0].currentData() if error and action == 'apply' else None
        self.reload_switch_panel(game, review=review)
        if game == '1999' and (not error or self.switch_plans[game].marker.exists()):
            self.m9a_session.revision += 1
            self.m9a_session.profile = None
        self.update_controls()
        self.update_sequence()
        if error:
            self.detail_message(QMessageBox.Icon.Warning, '任务开关方案操作失败', error)

    def query_m9a(self):
        if self.switch_pending or self.launch_intent:
            return
        m = self.m9a_session
        if m.busy:
            if (self.inspect or not m.can_release or self.session.busy or self.session.operation_pending
                    or self.zzz_session.busy or self.zzz_session.operation_pending):
                return
            request_id = m.record['request_id']
            if self.detail_message(QMessageBox.Icon.Question, '仅解除本地重复启动保护',
                    '请先在 M9A 中人工确认任务已结束，并关闭其 GUI。\n这不会停止任务，也不会将未知结果改成成功。确认已结束？',
                    confirm=True):
                if (self.review_block(m, recovery=True) or not m.can_release
                        or m.record['request_id'] != request_id or not m.release()):
                    self.set_review_note('1999', '会话状态已变化，保护仍保留')
            else:
                self.set_review_note('1999', '已取消，保留原会话保护')
        else:
            m.query(self.saved['1999']['executable'], self.saved['1999']['instance'])

    def confirm_close_mumu(self):
        m = self.m9a_session
        if (self.inspect or self.launch_intent or self.game_open_pending or not m.can_close_mumu or self.session.busy or self.session.pending
                or self.zzz_session.busy or self.zzz_session.operation_pending):
            return
        target = m.record['mumu_target']
        text = (f'请求：{m.record["request_id"]}\nMuMu 实例：{target["index"]} · {target["serial"]}'
                '\n请确认本次上游执行已结束。此操作不会停止任务，也不表示日常成功。'
                '\n后台会重新核对目标及 M9A/Agent 占用；仍在执行或无法核实时拒绝关闭。'
                '\n是否确认结束并关闭该实例？')
        if (self.detail_message(QMessageBox.Icon.Question, '确认结束并关闭指定 MuMu', text, confirm=True)
                and not self.game_open_pending):
            m.close_mumu()

    def refresh_m9a_today(self):
        now = datetime.now(m9a_result.CHINA)
        day = m9a_result.day_start(now)
        if self.m9a_today_day != day:
            self.m9a_today_day = day
            self.set_today_result('1999', 'unknown')
        self.m9a_day_timer.start(int((day + timedelta(days=1) - now).total_seconds() * 1000) + 1)
        self.m9a_today_request += 1
        self.m9a_session.read_today(self.saved['1999']['executable'], self.saved['1999']['instance'], self.m9a_today_request)

    def show_m9a_today(self, request, result, error=None):
        if request != self.m9a_today_request or self.m9a_session.closed:
            return
        day = m9a_result.day_start(datetime.now(m9a_result.CHINA))
        if result and result['day'] != day:
            self.refresh_m9a_today()
            return
        session = self.m9a_session
        if session.launch is not None and session.busy and (session.record or {}).get('exit_code') is None:
            self.set_today_result('1999', m9a_start_status(session.record or {}))
        elif result is None:
            self.set_today_result('1999', 'unknown', '无法读取 M9A 本地请求')
        elif not result['today']:
            self.set_today_result('1999', 'idle')
        else:
            record = result['today']
            status = {'succeeded': 'success', 'failed': 'failed', 'stopped': 'stopped',
                      'rejected': 'idle'}.get(record.get('upstream_outcome'), 'unknown')
            trace = record.get('session_evidence') or {}
            if trace.get('update_handoff'):
                status = m9a_start_status(record)
            if trace.get('outcome') == 'interrupted':
                status = 'failed'
            reason = trace.get('reason') or record.get('error') or ''
            failure = m9a_failure(record)
            if failure:
                reason = '整体终态未确认'
                if (record.get('execution_end') or {}).get('target_released') is True:
                    reason += ' · 原执行占用已释放'
                if record.get('manually_released') or record.get('protection_released'):
                    reason += ' · 本地保护已解除'
                elif session.busy and (session.record or {}).get('request_id') == record['request_id']:
                    reason += ' · 本地保护仍在'
                self.overview_results['1999'][0].setText(m9a_display(record))
            checked = self.checked_record('1999', record)
            if status == 'unknown' and checked and checked[0] == 'unknown':
                reason = review.CHECKED + ' · ' + (reason or checked[1])
                failure = failure or review.CHECKED
            self.set_today_result('1999', status, reason if status != 'success' else '', title=failure,
                                  record=record if status == 'unknown' or checked else None)
        latest = result['latest'] if result else None
        current = session.record
        if latest and (not current or current['instance'] != self.saved['1999']['instance']
                or Path(current['executable']).resolve() != Path(self.saved['1999']['executable']).resolve()):
            self.show_m9a_record(latest, refresh_result=False)

    def show_m9a_record(self, record, *, refresh_result=True):
        from .data import safe_text
        outcome = m9a_display(record)
        text = ('启动器请求编号：' + record['request_id'] + '\n实例：' + record['instance'] +
                '\n上游结果：' + outcome + '\n入口进程：' + record['process'] +
                f'\n入口退出码：{record["exit_code"]}（不是任务结果）')
        session_state = {'entry_running': '入口进程运行中，任务进度见日志',
                         'waiting_agents': '入口已退出，仍有执行占用',
                         'ended': '执行会话已结束'}.get(record.get('session_status'), '会话结束情况未知')
        text += '\n会话：' + session_state
        preparation = record.get('emulator_start')
        if preparation:
            text += '\n模拟器准备：' + {'ready': 'Android/ADB 已就绪（非 M9A 连接证明）',
                'waiting': '等待检查', 'failed': '失败，未提交 M9A'}.get(
                    preparation['status'], preparation['status'])
            if preparation.get('reason'):
                text += ' · ' + preparation['reason']
        shutdown = record.get('emulator_shutdown')
        if shutdown:
            status = {'waiting': '等待会话结束与核实', 'disabled': '未启用', 'blocked': '未关闭',
                      'closing': '核对关闭中', 'stopped': '已关闭', 'already_stopped': '已停止，无需关闭',
                      'failed': '关闭失败', 'unknown': '关闭结果未知'}.get(
                shutdown['status'], shutdown['status'])
            text += '\n模拟器关闭：' + status + ' · ' + shutdown['reason']
        self.overview_results['1999'][0].setText(outcome)
        if refresh_result:
            if record.get('session_status') == 'entry_running':
                self.set_today_result('1999', m9a_start_status(record))
            elif record.get('exit_code') is not None and record.get('session_status') != 'waiting_agents':
                self.refresh_m9a_today()
        if self.current_game == '1999':
            self.log.setPlainText(safe_text(text + '\n共享上游日志目录：' + str(Path(record['executable']).parent / 'logs') +
                '\n共享日志不能可靠归属本次请求，请在上游核对结果。' +
                '\n本次入口捕获的 M9A 日志（仅执行线索）：\n' + record.get('entry_output', '') +
                ('\n' + record['error'] if record.get('error') else '')))

    def recover_zzz(self):
        z = self.zzz_session
        if self.inspect or not z.can_recover or self.review_block(z):
            return
        if not z.review_recovery(z.cli.record['request_id']):
            self.set_review_note('zzz', '当前无法提交会话复核')

    def confirm_zzz_recovery(self, review):
        source = review['source']
        evidence = (('无法追溯原 CLI 身份或退出证据。' if source == 'manual_occupancy_check'
                     else zzz_cli.RECOVERY_REASONS[source] + '。')
                    + '\n本次复核未发现已知一条龙执行占用。')
        if self.detail_message(QMessageBox.Icon.Question, '复核并结束绝区零会话',
                evidence + '\n是否结束这次本地会话？确认后会再次复核，并保留游戏和原始记录。',
                confirm=True):
            if self.review_block(self.zzz_session, recovery=True) or not self.zzz_session.recover(review):
                self.set_review_note('zzz', '会话状态已变化，请重新复核')
        else:
            self.zzz_session.manual_feedback = ('已取消，保留原会话保护', '')
            self.update_controls()

    def review_block(self, session, *, recovery=False):
        if self.sequence.active or self.launch_intent or (self.stop_intent and not recovery):
            return '队列或会话正在处理，请稍后操作'
        if recovery and session is self.m9a_session and (self.session.observed_execution or any(
                other.busy or other.operation_pending for other in self.sequence.sessions.values() if other is not session)):
            return '其他会话仍有执行占用或控制操作'
        if session.pending or session.closed:
            return '后台读取或会话操作尚未就绪'
        return ''

    def set_review_note(self, game, text, detail='', *, blocked=''):
        note = self.review_notes[game]
        detail = safe_text(detail)
        brief = self.public_reason(detail, '详细原因见诊断')
        note.setText(' · '.join(filter(None, (text, brief, blocked))))
        note.setProperty('reviewBlocked', bool(blocked))
        note.setProperty('diagnosticDetail', detail)
        note.setToolTip(tooltip_text(detail))
        note.setVisible(bool(note.text()))

    def update_recovery_note(self, game, session, kind, protected, button):
        if session.pending_kind == kind:
            self.recovery_pending.add(game)
            self.set_review_note(game, '正在核对并解除保护…')
        elif game in self.recovery_pending:
            self.recovery_pending.remove(game)
            self.set_review_note(game, '保护仍保留' if protected else '本地保护已解除', session.message)
        elif not button.isHidden():
            blocked = self.review_block(session)
            if not blocked and not button.isHidden() and not button.isEnabled():
                blocked = '其他会话仍在处理，或当前仅可查看'
            if blocked or self.review_notes[game].property('reviewBlocked'):
                self.set_review_note(game, '', blocked=blocked)

    def refresh_zzz(self):
        session = self.zzz_session
        if self.review_block(session) or not session.check_occupancy():
            session.occupancy_feedback = ('当前无法提交占用检查', '')
        self.refresh_diagnostics('zzz')

    def show_zzz(self):
        from .data import safe_text
        z = self.zzz_session
        now = datetime.now(m9a_result.CHINA)
        boundary = now.replace(hour=4, minute=0, second=0, microsecond=0)
        next_boundary = boundary + timedelta(days=1) if boundary <= now else boundary
        if hasattr(self, 'zzz_game_day_timer'):
            self.zzz_game_day_timer.start(int((next_boundary - now).total_seconds() * 1000) + 1)
        record = z.cli.record or {}
        state, reason = z.cli.result_for_display(self.saved['zzz']['root'], record,
                                                 next_boundary - timedelta(days=1), now)
        if z.pending_kind == 'cli_start' or (z.cli.process is not None and record.get('state') in ('starting', 'running')):
            state, reason = ('starting' if z.pending_kind == 'cli_start' else record['state']), ''
        elif z.cli.protected and z.cli.process is None:
            state, reason = 'unknown', record.get('session_wait') or z.message
        candidate = None
        if (state == 'unknown' and not z.cli.protected and z.cli.process is None
                and review.eligible('zzz', record)
                and not z.cli.display_scope_limit(self.saved['zzz']['root'], record, next_boundary - timedelta(days=1), now)):
            candidate = record
        checked = self.checked_record('zzz', candidate) if candidate else None
        title = '结果未知' if state == 'unknown' and not candidate else ''
        if checked:
            state, reason, _ = checked
            if state == 'unknown':
                title = '无法重新判定' if z.cli.archive_review_limit(record) else review.CHECKED
        if checked and state == 'unknown' and record.get('error') and record['error'] != reason:
            reason = record['error'] + ' · ' + reason
        self.set_today_result('zzz', state, reason, title=title, record=candidate)
        if not checked and state not in ('failed', 'stopped'):
            state = record.get('state', 'unknown' if z.cli.protected else 'idle')
        closing = record.get('game_close')
        self.zzz_result.setText(safe_text(self.zzz_close_result(closing, brief=True)
                                         if closing else '暂无收尾记录'))
        self.page_outcomes['zzz'].setText(title or zzz_cli.LABELS.get(state, '未知'))
        self.overview_results['zzz'][0].setText(title or zzz_cli.LABELS.get(state, '未知'))
        if self.current_game == 'zzz':
            self.log.setPlainText('运行详情见历史记录。' if record else '')

    def show_maaend(self):
        session = self.maaend_session
        record = session.cli.record or {}
        state = record.get('state', 'idle')
        error = record.get('error', '')
        self.overview_results['endfield'][0].setText(TODAY_LABELS.get(state, '暂无记录') if record else '暂无记录')
        close = record.get('game_close') or {}
        self.page_closings['endfield'].setText(safe_text(close.get('reason', '')))
        if session.pending_kind == 'start' or (session.cli.process and state in ('starting', 'running')):
            state, error = ('starting' if session.pending_kind == 'start' else state), ''
        elif session.cli.protected and session.cli.process is None:
            state, error = 'unknown', error or session.message
        elif record:
            try:
                if maaend.game_day(datetime.fromisoformat(record['requested_at'])) != maaend.game_day(datetime.now(maaend.CHINA)):
                    state, error = 'idle', ''
            except (KeyError, ValueError, TypeError):
                state, error = 'unknown', '运行时间无法核实'
        self.set_today_result('endfield', state,
                              self.short_reason(error, '执行失败' if state == 'failed' else TODAY_LABELS.get(state, '待复核')) if error else '',
                              title='结果未知' if state == 'unknown' else '')

    def recover_maaend(self):
        session = self.maaend_session
        if (self.inspect or self.review_block(session, recovery=True) or session.cli.process is not None
                or not session.cli.protected):
            return
        request_id = (session.cli.record or {}).get('request_id')
        if self.detail_message(QMessageBox.Icon.Question, '复核终末地会话',
                               '请确认 MaaEnd 已结束任务并退出。检查占用通过后将解除本地保护，不会重新判定任务或确认成功。',
                               confirm=True, accept_text='检查占用并解除保护'):
            if (self.review_block(session, recovery=True) or (session.cli.record or {}).get('request_id') != request_id
                    or not session.recover(self.saved['endfield']['executable'])):
                self.set_review_note('endfield', '会话状态已变化，保护仍保留')
        else:
            self.set_review_note('endfield', '已取消，保留原会话保护')

    def show_maaend_history(self, *, parent=None):
        daily = self.maaend_session.cli
        try:
            records = daily.history()
        except (OSError, ValueError) as exc:
            self.detail_message(QMessageBox.Icon.Warning, '终末地历史读取失败', str(exc), parent=parent)
            return
        dialog, layout = self.history_dialog_shell('终末地日常记录', (780, 560), parent=parent)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        picker = history_picker(dialog)
        layout.addWidget(picker)
        body = QPlainTextEdit()
        body.setReadOnly(True)
        layout.addWidget(body, 1)

        def display():
            record = picker.currentData()
            if not record:
                body.setPlainText('暂无日常记录')
                return
            key = record['request_id']
            excerpt = self.zzz_log_preview(daily.store / f'{key}.log')
            closing = record.get('game_close') or {}
            body.setPlainText(safe_text('\n'.join((
                f'运行编号：{key}', f'执行实例：{record.get("instance", "")}',
                f'执行结果：{TODAY_LABELS.get(record.get("state"), "待复核")}', record.get('error', ''),
                'MaaEnd 已退出' if record.get('exit_code') is not None else 'MaaEnd 退出未确认',
                f'游戏收尾：{closing.get("reason", "暂无可信记录")}',
                f'上游原始日志：{Path(record.get("executable", "")).parent / "debug"}', '', excerpt,
            ))))

        for record in records:
            picker.addItem(safe_text(f'{record.get("requested_at", "")}  {record.get("instance", "")}'), record)
        picker.currentIndexChanged.connect(display)
        display()
        self.add_history_close(dialog, layout)
        dialog.show()

    def show_zzz_history(self, *, parent=None):
        from games.zzz_support import history
        from .data import safe_text
        daily = self.zzz_session.cli
        try:
            cli = list(zzz_cli.history(daily.store))
            http = history(self.zzz_session.store)
        except (OSError, ValueError, RuntimeError) as exc:
            self.detail_message(QMessageBox.Icon.Warning, '绝区零历史读取失败', str(exc), parent=parent)
            return
        legacy_service, service_error = None, ''
        try:
            service_path = Path(self.zzz_session.store) / 'service.json'
            if service_path.exists():
                legacy_service = zzz._read(service_path)
        except (OSError, ValueError, RuntimeError) as exc:
            service_error = '旧服务诊断记录无法读取：' + str(exc)
        dialog, layout = self.history_dialog_shell('绝区零请求记录（本项目编号，非上游run ID）', (780, 560), parent=parent)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        picker = history_picker(dialog)
        layout.addWidget(picker)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        layout.addWidget(text)
        open_log = button('打开原始日志', lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(picker.currentData()[1]))))
        layout.addWidget(open_log)

        def display():
            record, path = picker.currentData() or ('暂无请求。', None)
            text.setPlainText(safe_text(record + '\n' + self.zzz_log_preview(path)))
            open_log.setEnabled(path is not None and path.is_file())

        current = daily.record
        for record in cli:
            protected = daily.protected and current and current['request_id'] == record['request_id']
            if protected:
                record = current
            replayed = daily.replay_for_display(record)
            title = zzz_cli.LABELS.get((replayed or record).get('state'), '未知')
            if replayed and replayed['state'] == 'success':
                title = '上游执行结束，历史范围待复核'
            path = zzz_cli.log_path(daily.store, record)
            summary = self.zzz_cli_result(record, title, protected, replayed=replayed)
            if review.eligible('zzz', record):
                summary = '历史详情（原记录与日志，复核结论另列）\n' + summary
            if replayed and (path is None or not path.is_file()):
                summary += '\n\n上游日志摘录\n' + replayed['log_tail']
            picker.addItem(f'CLI · {record.get("requested_at", "")} · {title} · {record["request_id"][:8]}',
                           (summary, path))
            if replayed and replayed['state'] == 'success':
                picker.setItemData(picker.count() - 1, '上游执行结束', Qt.ItemDataRole.UserRole + 2)
        for record in http:
            picker.addItem(f'HTTP · {record.get("requested_at", "")} · {record["request_id"]}',
                           (json.dumps(record, ensure_ascii=False, indent=2), None))
        if legacy_service:
            saved_path = legacy_service.get('log_path')
            log_path = Path(saved_path) if isinstance(saved_path, str) else Path()
            if log_path.resolve().parent != Path(self.zzz_session.store).resolve():
                log_path = None
            picker.addItem('旧 HTTP 服务诊断（原始记录，非当前状态）',
                           (json.dumps(legacy_service, ensure_ascii=False, indent=2), log_path))
        elif service_error:
            picker.addItem('旧 HTTP 服务诊断读取失败', (service_error, None))
        picker.currentIndexChanged.connect(display)
        display()
        self.add_record_review(layout, picker, 'zzz', lambda: cli[picker.currentIndex()]
                               if 0 <= picker.currentIndex() < len(cli) else None)
        self.add_history_close(dialog, layout)
        dialog.show()

    @staticmethod
    def zzz_close_result(closing, *, replayed=False, brief=False):
        status = {'disabled': '未启用', 'waiting': '等待日常结果', 'closing': '关窗中',
                  'blocked': '保留游戏', 'closed': '已关闭', 'absent': '游戏已退出',
                  'failed': '关闭失败', 'unknown': '退出未确认'}.get(closing.get('status'), '未知')
        reason = closing.get('reason') or ''
        if brief:
            if reason.startswith('仍有执行占用或进程身份未核验：'):
                reason = '执行占用或进程身份未核验'
            return status + (' · ' + reason.split('\n', 1)[0][:100] if reason else '')
        heading = '当时的游戏关闭' if replayed else '游戏收尾'
        return heading + ' · ' + status + (' · ' + reason if reason else '')

    @staticmethod
    def zzz_cli_result(record, title, protected, *, replayed=None):
        lines = [f'日常 · {title}']
        if record.get('upstream_state') == 'success' and record.get('state') != 'success':
            lines.append('上游 · 报告整体流程结束')
        if replayed:
            lines.append('上游任务结果 · 事后从原始日志恢复')
        if record.get('session_ended'):
            lines.append('一条龙会话已结束')
            if record.get('session_end_reason'):
                lines.append(record['session_end_reason'])
        elif record.get('session_wait'):
            lines.append(record['session_wait'])
        for key, name in (('request_id', '请求编号'), ('started_at', '开始'), ('ended_at', '结束'),
                          ('pid', '一条龙 PID'), ('exit_code', '退出码'), ('upstream_commit_after', '上游版本')):
            if record.get(key) is not None:
                lines.append(f'{name} · {record[key]}')
        if command := record.get('command'):
            lines.append('命令 · ' + ' '.join(command))
        if tasks := (replayed or record).get('tasks'):
            lines.append(zzz_log.format_tasks(tasks))
        if completion := record.get('task_completion'):
            for app, request_id in completion.get('prior', {}).items():
                lines.append(f'{zzz_log.TASKS.get(app, app)} · 已有可信完成证据（此前请求 {request_id}）')
            lines.append('关窗任务核对 · ' + (completion.get('reason') or '通过'))
        if scope := record.get('daily_scope'):
            lines.append('启动时未启用 · ' + ('、'.join(zzz_log.TASKS.get(app, app)
                                                       for app in scope['disabled']) or '无'))
        if closing := record.get('game_close'):
            lines.append(MainWindow.zzz_close_result(closing, replayed=bool(replayed)))
            if target := closing.get('target'):
                lines.append('游戏进程 · ' + json.dumps(target, ensure_ascii=False))
        occupancy_prefix = '仍有执行占用或进程身份未核验：'
        if warning := record.get('occupancy_warning'):
            lines.append('运行期间发现执行占用或未核验进程 · ' + warning.removeprefix(occupancy_prefix))
        if observation := record.get('occupancy_observation'):
            lines.append('首次占用快照 · ' + json.dumps(observation, ensure_ascii=False))
        if error := ((replayed or {}).get('error') or record.get('error')):
            if record.get('session_ended') and error.startswith(occupancy_prefix):
                error = '运行期间发现执行占用或未核验进程 · ' + error.removeprefix(occupancy_prefix)
            lines.append(error)
        if protected:
            lines.append('重复启动保护仍在')
        return '\n'.join(lines)

    @staticmethod
    def zzz_log_preview(path):
        if path is None or not path.is_file():
            return ''
        try:
            with path.open('rb') as stream:
                stream.seek(max(0, path.stat().st_size - 65_536))
                return f'原始日志 · {path}\n' + stream.read().decode('utf-8', errors='replace')
        except OSError as exc:
            return f'归档日志暂不可读 · {exc}'

    def show_m9a_history(self, *, parent=None):
        from .data import safe_text
        try:
            records = m9a.read_history(self.m9a_session.store)
        except (OSError, ValueError) as exc:
            records = []
            history_error = f'M9A 请求记录不可读：{exc}'
        else:
            history_error = ''
        dialog, layout = self.history_dialog_shell('M9A 启动请求与上游结果', (780, 560), parent=parent)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        page = QWidget()
        rows = QVBoxLayout(page)
        picker = history_picker(dialog)
        rows.addWidget(picker)
        rows.addWidget(text, 1)
        for record in records:
            picker.addItem(f"{record.get('created_at', '')} · {m9a_display(record)} · {record['request_id'][:8]}")
        def selected():
            return records[picker.currentIndex()] if picker.currentIndex() >= 0 else None
        def display():
            r = selected()
            if not r:
                text.setPlainText(history_error or '暂无启动请求。')
                return
            text.setPlainText(safe_text('打开历史时的上游结果：' + m9a_display(r) + '\n' +
                '\n'.join(f'{item["name"]}：{item["detail"]}' for item in r.get('task_summary', [])) + '\n' +
                json.dumps({k:v for k,v in r.items() if k != 'task_summary'}, ensure_ascii=False, indent=2)))
        picker.currentIndexChanged.connect(display)
        display()
        self.add_record_review(rows, picker, '1999', selected)
        layout.addWidget(self.history_tabs(page))
        self.add_history_close(dialog, layout)
        dialog.show()

    def review_source(self, game):
        if game == 'zzz':
            return self.zzz_session.cli
        if game == '1999':
            return self.m9a_session.store
        return self.saved['starrail']['cli']

    def checked_record(self, game, record):
        token = review.identity(game, record)
        if game == 'zzz' and review.eligible(game, record):
            # 旧版完整归档例外也由适配器判定，不能直接按 startup_scope 缺失拦截。
            limit = self.zzz_session.cli.archive_review_limit(record)
            if limit:
                return 'unknown', limit + '，无法重新判定', None
        saved = self.checked_records.get(token)
        if saved and saved[0] != review.stamp(game, self.review_source(game), token[1]):
            del self.checked_records[token]
            return None
        return saved and saved[1]

    def add_record_review(self, layout, picker, game, selected, *, header=None):
        note = label('', 'M9AMuted', True)
        action = button('复核本次记录', lambda: start())
        layout.addWidget(note)
        if header is None:
            layout.addWidget(action)
        else:
            action.setObjectName('DetailReview')
            header.addWidget(action)
        session = self.sequence.sessions[game]

        def refresh():
            record = selected()
            if header is not None and game == 'starrail' and session.busy:
                record = None
            saved = self.checked_record(game, record) if record else None
            key = review.identity(game, record)[1] if record else None
            available = bool(review.eligible(game, record) and not saved)
            missing = ''
            if available and header is not None:
                missing = review.missing_evidence(game, self.review_source(game), key)
                available = not missing
            action.setVisible(available)
            message = ''
            if saved:
                state, reason, fresh = saved
                limited = game == 'zzz' and session.cli.archive_review_limit(record)
                if state == 'unknown':
                    heading = '无法重新判定' if limited else review.CHECKED
                elif game == '1999':
                    heading = m9a_display(fresh)
                else:
                    heading = (LABELS if game == 'starrail' else zzz_cli.LABELS).get(state, '结果未知')
                short = key if game == 'starrail' else key[:8] + '…'
                if limited:
                    message = f'{short} {reason}。不能使用当前配置替代历史证据。'
                else:
                    evidence = {'1999': '原请求及独立日志', 'zzz': '原请求及执行归档', 'starrail': '原运行记录'}
                    message = f'已重新读取 {short} {evidence[game]}。'
                    if state == 'unknown':
                        if game == 'zzz':
                            message = f'已核对 {short} 原请求，无法重新判定。'
                        message += (reason or '缺少可信终态') + '。整体结果仍未知。'
                    elif game == 'zzz' and state == 'success':
                        message += '归档中的应用范围与执行终态核验通过。'
                    else:
                        message += heading + (' · ' + reason if reason and reason != heading else '')
            elif missing:
                message = f'{key[:8]}… {missing}，无法重新判定。'
            elif available:
                message = self.review_block(session)
                if game == 'starrail':
                    message = self.starrail_review_block() or ('当前会话请在今日结果核对' if session.busy else '')
                if game == 'zzz' and (session.cli.protected or session.cli.process is not None):
                    message = '须先确认原会话已结束'
                if self.review_pending:
                    message = ('正在读取原请求及日志…' if self.review_pending == (game, key)
                               else '正在读取其他记录，请稍后复核')
            action.setEnabled(available and not message)
            if record and picker is not None:
                i = picker.currentIndex()
                role = Qt.ItemDataRole.UserRole + 1
                original = picker.itemData(i, role)
                if original is None:
                    original = picker.itemText(i)
                    picker.setItemData(i, original, role)
                title = original
                if saved:
                    key = review.identity(game, record)[1]
                    failure = m9a_failure(fresh or record) if game == '1999' and state == 'unknown' else ''
                    # 上游组结束只能作补充说明，不能替代历史执行范围。
                    upstream = picker.itemData(i, Qt.ItemDataRole.UserRole + 2) if state == 'unknown' else ''
                    title = ' · '.join(filter(None, (key[:8] if game != 'starrail' else key, failure, upstream, heading)))
                if title != picker.itemText(i):
                    picker.setItemText(i, title)
            note.setText(safe_text(message))
            note.setVisible(bool(message))

        def start():
            refresh()
            if action.isHidden() or not action.isEnabled():
                return
            record = selected()
            source = self.review_source(game)
            token = review.identity(game, record)
            before = review.stamp(game, source, token[1])
            try:
                future = self.upstream_pool.submit(review.read, game, source, record)
            except RuntimeError as exc:
                note.setText('读取请求未提交：' + str(exc))
                note.show()
                return
            self.review_pending = token
            self.review_changed.emit()

            def finish():
                self.review_pending = None
                error = ''
                try:
                    result = future.result()
                    if source != self.review_source(game) or before != review.stamp(game, source, token[1]):
                        raise ValueError('来源或记录已变化，请重新核对')
                    self.checked_records[token] = before, result
                    if game == '1999':
                        self.refresh_m9a_today()
                    elif game == 'zzz':
                        self.show_zzz()
                    else:
                        self.refresh_today()
                except Exception as exc:
                    error = str(exc) or '读取失败'
                self.review_changed.emit()
                if alive and error and selected() and review.identity(game, selected()) == token:
                    note.setText('无法读取记录：' + safe_text(error))
                    note.show()
            future.add_done_callback(lambda _: QTimer.singleShot(0, self, finish))

        alive = True

        def update():
            if alive:
                if picker is not None:
                    picker.setEnabled(not self.review_pending)
                refresh()

        self.review_changed.connect(update)
        if header is not None:
            self.today_review_refresh[game] = refresh
            refresh()
            return
        picker.currentIndexChanged.connect(refresh)
        session.changed.connect(update)

        def disconnect():
            nonlocal alive
            alive = False
            self.review_changed.disconnect(update)
            session.changed.disconnect(update)
        picker.destroyed.connect(disconnect)
        refresh()
