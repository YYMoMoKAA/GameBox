"""编辑盒子持有的位置。每次提交一个本地 JSON 文件，保留其中的其他字段。"""
import json
import subprocess
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLineEdit, QMessageBox, QVBoxLayout, QWidget

from config import DEFAULT_M9A, _write_settings
from games import launch_only, m9a, maaend, starrail, task_switches, upstream_gui, zzz_cli, zzz_support
from .widgets import button, label, scroll


FIELDS = (
    ('ark_game', '明日方舟', '游戏位置', 'launch_only.json', 'arknights', 'Arknights.exe'),
    ('arknights', '', '上游位置', 'launch_only_upstream.json', 'arknights', 'MAA.exe'),
    ('endfield', '明日方舟：终末地', '上游位置', 'launch_only_upstream.json', 'endfield', 'MaaEnd.exe'),
    ('starrail', '崩坏：星穹铁道', '上游位置', 'settings.json', 'cli', 'm7a.exe'),
    ('1999', '重返未来：1999', '上游位置', 'm9a_settings.json', 'executable', 'm9a.exe'),
    ('zzz', '绝区零', '上游位置', 'zzz_settings.json', 'root', ''),
)


class _SettingsPanel(QFrame):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 滚动区域按最小高度计算范围，须包含当前宽度下说明文字的全部行。
        self.setMinimumHeight(self.layout().totalHeightForWidth(self.width()))


class SettingsPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setObjectName('Library')
        self.setStyleSheet("""
            QWidget#Library {background:#111e2b;color:#f2f6fc}
            QLabel {color:#e6eff6}
            QFrame#Positions {background:#172634;border:1px solid #374859;border-radius:10px}
            QLineEdit {background:#101d28;color:#e0eaf1;border:1px solid #485e70;border-radius:5px;padding:5px}
            QPushButton {color:#69dfff;background:#213342;border:1px solid #476478;border-radius:5px;padding:5px 13px}
            QPushButton:disabled {color:#73838e;border-color:#344652}
            QScrollArea {border:0;background:transparent}
        """)
        layout = QVBoxLayout(self)
        title = label('设置')
        title.setStyleSheet('font-size:28px;font-weight:600')
        layout.addWidget(title)
        panel = _SettingsPanel()
        panel.setObjectName('Positions')
        rows = QVBoxLayout(panel)
        rows.setContentsMargins(18, 12, 18, 14)
        self.inputs, self.original, self.disk = {}, {}, {}
        for key, name, caption, filename, field, exe in FIELDS:
            path = self.path(filename)
            try:
                self.disk[path] = path.read_bytes() if path.exists() else None
            except OSError:
                self.disk[path] = False
            if name:
                heading = label(name)
                heading.setStyleSheet('font-weight:600;color:#b6ccdb;font-size:16px;padding-top:4px')
                rows.addWidget(heading)
            row = QHBoxLayout()
            row.addWidget(label(caption))
            value = window.launch_settings['arknights'] if key == 'ark_game' else window._upstream_path(key)
            self.original[key] = value
            edit = self.inputs[key] = QLineEdit(value)
            edit.setAccessibleName((name or '明日方舟') + caption)
            row.addWidget(edit, 1)
            row.addWidget(button('浏览…', lambda checked=False, e=edit: self.browse(e)))
            rows.addLayout(row)
            edit.textChanged.connect(self.changed)
        rows.addSpacing(8)
        section = label('顺序日常')
        section.setStyleSheet('border-top:1px solid #374859;padding-top:12px;'
                               'font-weight:600;color:#b6ccdb;font-size:16px')
        rows.addWidget(section)
        self.failure_choice = QCheckBox('任务失败后关闭当前游戏并继续队列')
        self.failure_choice.setChecked(window.sequence.continue_failed)
        self.failure_choice.setEnabled(not window.inspect)
        self.failure_choice.setToolTip('下次顺序日常生效。1999 或无法确认安全退出时仍暂停。')
        self.failure_choice.clicked.connect(self.save_failure_choice)
        rows.addWidget(self.failure_choice)
        hint = label('自动保存，下次顺序日常生效。仅在确认任务失败、游戏已退出且执行占用已释放后继续。'
                     '1999 失败或结果不明时仍暂停。', wrap=True)
        hint.setStyleSheet('color:#a5baca')
        explanation = QHBoxLayout()
        explanation.setContentsMargins(33, 0, 0, 0)
        explanation.addWidget(hint)
        rows.addLayout(explanation)
        layout.addWidget(scroll(panel), 1)
        self.status = label('', wrap=True)
        layout.addWidget(self.status)
        self.note = label('', wrap=True)
        layout.addWidget(self.note)
        self.actions = QHBoxLayout()
        layout.addLayout(self.actions)
        self.repair = button('打开盒子配置目录', lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(window.sequence.folder))))
        self.actions.addWidget(self.repair)
        self.actions.addStretch()
        self.undo = button('撤销修改', self.reset)
        self.save = button('保存设置', self.commit)
        self.actions.addWidget(self.undo)
        self.actions.addWidget(self.save)
        self.changed()

    def save_failure_choice(self, checked):
        queue = self.window.sequence
        try:
            _write_settings(queue.preference, {'continue_failed': checked})
        except OSError as exc:
            self.failure_choice.setChecked(queue.continue_failed)
            self.note.setText('队列设置保存失败：' + str(exc))
            return
        queue.continue_failed = checked

    def path(self, filename):
        if filename == 'settings.json' and self.window.settings_path:
            return Path(self.window.settings_path)
        return self.window.sequence.folder / filename

    def browse(self, edit):
        source = Path(edit.text())
        folder = QFileDialog.getExistingDirectory(self, '选择安装目录', str(source if source.is_dir() else source.parent))
        if folder:
            edit.setText(folder)

    def changed(self):
        self.repair.hide()
        dirty = any(e.text() != self.original[k] for k, e in self.inputs.items())
        self.undo.setEnabled(dirty)
        self.save.setEnabled(dirty and not self.window.inspect)
        self.note.setText('保存后关闭盒子，重新打开生效。' if dirty else '')

    def reset(self):
        for key, edit in self.inputs.items():
            edit.setText(self.original[key])
        self.changed()

    def verify_idle(self):
        w = self.window
        if (w.inspect or w.sequence.active or w.launch_intent or w.game_open_pending or w.upstream_pending
                or w.switch_pending or any(s.busy or s.pending for s in w.sequence.sessions.values())):
            raise ValueError('请等待任务、占用和后台操作结束后保存')
        z = w.zzz_session
        markers = [w.m9a_session.store / 'active.json', z.cli.lock, w.maaend_session.cli.lock,
                   *starrail.active_markers(Path(w.saved['starrail']['cli']).parent),
                   *(book.marker for book in w.switch_plans.values())]
        if (any(p.exists() for p in markers) or z.legacy_service_guard or z.legacy_request_guard
                or (w.session.status and w.session.remote_busy)):
            raise ValueError('仍有执行保护，请先核对历史与诊断')

    def commit(self):
        try:
            self.verify_idle()
            edits = [row for row in FIELDS if self.inputs[row[0]].text() != self.original[row[0]]]
            files = {self.path(row[3]) for row in edits}
            if len(files) != 1:
                raise ValueError('这些位置分属不同配置文件。请撤销后分次保存，以免只写入部分设置。')
            path = files.pop()
            if edits[0][3] in ('launch_only.json', 'launch_only_upstream.json'):
                launch_only.load(path)
            raw = self.disk[path]
            defaults = {'settings.json': {'task': 'routine'}, 'm9a_settings.json': dict(DEFAULT_M9A)}
            data = json.loads(raw) if raw is not None else defaults.get(edits[0][3], {}).copy()
            if not isinstance(data, dict):
                raise ValueError('原配置格式无效，请先修复原文件')
            for key, _, _, _, field, exe in edits:
                if key in self.window.settings_errors:
                    raise ValueError(self.window.settings_errors[key])
                source = Path(self.inputs[key].text().strip())
                if not source.is_absolute():
                    raise ValueError('请选择绝对路径')
                if exe and source.is_dir():
                    source = source / exe
                if key == 'ark_game':
                    source = launch_only.executable(str(source), 'arknights')
                else:
                    upstream_gui._executable(key, str(source))
                    if key == '1999':
                        instance = self.window.saved[key]['instance']
                        task_switches.first_m9a_instance(source, instance)
                        m9a._instance_config(source, instance)
                    elif key == 'starrail' and (not source.is_file() or any(p.exists() for p in starrail.active_markers(source.parent))):
                        raise ValueError('新位置缺少 m7a.exe 或存在活动记录')
                    elif key == 'endfield':
                        maaend.read_profile(str(source), self.window.launch_settings[key])
                    elif key == 'zzz':
                        if not (source / zzz_cli.EXE).is_file():
                            raise ValueError('缺少官方 RuntimeLauncher')
                        image = zzz_support.Installation(source, None).worker_image()
                        old = self.window.saved[key]['python']
                        if old and Path(old).resolve() != image:
                            raise ValueError('新安装与原专用执行器绑定不同，请先核对并修复外部解释器绑定')
                        zzz_support.read_profile(source)
                data[field] = str(source)
            if not self.window.detail_message(QMessageBox.Icon.Question, '保存位置设置',
                    '保存后将关闭游戏盒子。下次打开时使用新位置。', confirm=True, accept_text='保存并关闭'):
                return
            self.verify_idle()
            if (path.read_bytes() if path.exists() else None) != raw:
                raise ValueError('配置已在外部变化，请重新打开盒子后核对')
            _write_settings(path, data)
        except (OSError, ValueError, RuntimeError, TypeError, subprocess.SubprocessError) as exc:
            self.note.setText(str(exc))
            self.repair.setVisible(self.window.sequence.folder.is_dir())
            return
        self.window.close()
