"""本地命名快照及两个上游的任务开关读写。"""
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
import base64
import json
import os
import re
import uuid

from . import m9a, zzz_support as zzz


LIMIT = 3


def _encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def _replace(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with temporary.open('wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('JSON 存在重复字段')
    return data


def _switch_map(data):
    return (isinstance(data, dict) and bool(data) and
            all(isinstance(k, str) and k and type(v) is bool for k, v in data.items()))


class Plans:
    def __init__(self, path):
        self.path = Path(path)
        self.marker = self.path.with_suffix('.applying')

    def read(self):
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {'selected': None, 'plans': {}}
        data = json.loads(raw, object_pairs_hook=_object)
        plans = data.get('plans') if isinstance(data, dict) else None
        if (not isinstance(plans, dict) or 'selected' not in data
                or (data['selected'] is not None and (not isinstance(data['selected'], str)
                                                     or data['selected'] not in plans))
                or any(not isinstance(p, dict) or not isinstance(p.get('name'), str)
                       or not p['name'].strip() or not _switch_map(p.get('switches')) for p in plans.values())):
            raise ValueError('本地任务开关方案无效')
        return data

    def _check_marker(self):
        if self.marker.exists():
            raise RuntimeError(f'任务开关应用未确认，禁止日常启动。请人工核对上游及恢复标记：{self.marker}')

    def selected(self):
        self._check_marker()
        data = self.read()
        return data['plans'].get(data['selected'])

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _replace(self.path, _encode(data))

    def edit(self, action, key=None, *, name='', source=None):
        self._check_marker()
        data = self.read()
        plans = data['plans']
        if action == 'new':
            if len(plans) >= LIMIT:
                raise ValueError(f'每款游戏最多新增至 {LIMIT} 套方案，请先删除已有方案')
            name = name.strip()
            if not name or any(p['name'] == name for p in plans.values()):
                raise ValueError('请使用非空且不同的方案名称')
            plans[uuid.uuid4().hex] = {'name': name, 'switches': source().switches}
        elif action == 'overwrite':
            plans[key]['switches'] = source().switches
        elif action == 'rename':
            name = name.strip()
            if not name or any(p['name'] == name for k, p in plans.items() if k != key):
                raise ValueError('请使用非空且不同的方案名称')
            plans[key]['name'] = name
        elif action == 'use_upstream':
            data['selected'] = None
        elif action == 'delete':
            del plans[key]
            if data['selected'] == key:
                data['selected'] = None
        else:
            raise ValueError('未知方案操作')
        self._save(data)

    def apply(self, target, guard, *, key=None, validate=None):
        """key 仅用于主动选择。日常重用已保存的选择。"""
        self._check_marker()
        data = self.read()
        plan = data['plans'][key] if key is not None else data['plans'].get(data['selected'])
        if plan is None:
            return None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 进程中断时保留标记，防止重启后执行未经核实的配置。
        with self.marker.open('x', encoding='utf-8') as stream:
            stream.write('任务开关应用进行中或恢复待确认\n')
        verified = True
        try:
            guard()
            change = target(plan['switches'])
            guard()
            if change.path.read_bytes() != change.original:
                raise RuntimeError('上游配置在应用前已变化，请重新操作')
            if change.updated != change.original:
                verified = False
            try:
                if not verified:
                    _replace(self.marker, _encode({'target': str(change.path),
                                                   'original_switches': change.switches}))
                    _replace(change.path, change.updated)
                if change.path.read_bytes() != change.updated:
                    raise RuntimeError('应用后读回校验失败')
                result = validate() if validate else None
                if key is not None:
                    self._save({**data, 'selected': key})
            except Exception as exc:
                if not verified:
                    try:
                        current = change.path.read_bytes()
                        if current == change.updated:
                            guard()
                            if change.path.read_bytes() != change.updated:
                                raise RuntimeError('回滚前上游配置已变化')
                            _replace(change.path, change.original)
                        if change.path.read_bytes() != change.original:
                            raise RuntimeError('无法确认原始开关已恢复')
                        verified = True
                    except Exception as recovery:
                        raise RuntimeError(f'方案应用失败（{exc}），恢复未确认（{recovery}）。'
                                           f'禁止日常启动，请核对 {change.path}；恢复标记：{self.marker}') from exc
                raise
            verified = True
            return result
        finally:
            if verified:
                self.marker.unlink()


@dataclass
class Change:
    path: Path
    original: bytes
    updated: bytes
    switches: dict


def _path(root, relative):
    path = root / relative
    if path.resolve() != path:
        raise ValueError('上游配置不是预期的安装目录内文件')
    return path


def first_m9a_instance(executable, instance):
    root = Path(executable).resolve().parent
    settings = json.loads(_path(root, 'appsettings.json').read_bytes(), object_pairs_hook=_object)
    if not isinstance(settings, dict):
        raise ValueError('M9A 实例清单格式无效')
    order, ids = (settings.get(key) for key in ('Instances.Order', 'Instances.List'))
    if not isinstance(order, str) or not isinstance(ids, str):
        raise ValueError('M9A 首个标签的保存顺序不可核实')
    ordered, registered = order.split(','), ids.split(',')
    if (not all(m9a.INSTANCE_ID.fullmatch(k) for k in ordered)
            or len(ordered) != len(set(ordered)) or len(registered) != len(ordered)
            or set(registered) != set(ordered)):
        raise ValueError('M9A 标签顺序与实例清单不一致')
    if ordered[0] != instance:
        raise ValueError(f'M9A 首个标签为 {ordered[0]}，与 CLI 实例 {instance} 不一致，请核对实例 ID')
    return root


def _json_values(source, start):
    """枚举已验证 JSON 容器的直接子项及其值的位置。"""
    decode = json.JSONDecoder().raw_decode
    space = re.compile(r'[ \t\r\n]*').match
    mapping = source[start] == '{'
    pos = space(source, start + 1).end()
    while source[pos] not in ']}':
        key = None
        if mapping:
            key, end = decode(source, pos)
            pos = space(source, space(source, end).end() + 1).end()
        _, end = decode(source, pos)
        yield key, pos, end
        pos = space(source, end).end()
        if source[pos] == ',':
            pos = space(source, pos + 1).end()


def m9a_change(executable, instance, switches=None):
    root = first_m9a_instance(executable, instance)
    path = _path(root, f'config/instances/{instance}.json')
    _, _, raw, _, _ = m9a._instance_config(executable, instance)
    data = json.loads(raw, object_pairs_hook=_object)
    actual = {k: row['default_check'] for k, row in m9a.task_switch_rows(data).items()}
    updated = raw
    if switches is not None:
        m9a.set_task_switches(data, switches)
        if switches != actual:
            source = raw.decode('utf-8-sig')
            items = next(start for key, start, _ in _json_values(source, len(source) - len(source.lstrip()))
                         if key == 'TaskItems')
            edits = []
            for key, (_, start, _) in zip(actual, _json_values(source, items), strict=True):
                if switches[key] != actual[key]:
                    left, right = next((a, b) for field, a, b in _json_values(source, start)
                                       if field == 'default_check')
                    edits.append((left, right, json.dumps(switches[key])))
            for left, right, value in reversed(edits):
                source = source[:left] + value + source[right:]
            if json.loads(source, object_pairs_hook=_object) != data:
                raise ValueError('M9A 开关修改会影响其他字段')
            updated = source.encode('utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8')
    return Change(path, raw, updated, actual)


# 仅替换已验证的布尔标量，保留 YAML 其余字节。
ZZZ_SWITCHES = r'''
import base64, copy, json, pathlib, sys, yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
def field(node, key):
    if not isinstance(node, MappingNode):
        raise ValueError(key)
    matches = [value for name, value in node.value if isinstance(name, ScalarNode) and name.value == key]
    if len(matches) != 1:
        raise ValueError(key)
    return matches[0]
try:
    path = pathlib.Path(sys.argv[1]) / 'config/01/one_dragon/_group.yml'
    if path.resolve() != path:
        raise ValueError('默认组路径不匹配')
    raw = path.read_bytes()
    content = raw.decode('utf-8')
    desired = json.loads(sys.argv[2])
    nodes = field(yaml.compose(content, Loader=yaml.SafeLoader), 'app_list')
    if not isinstance(nodes, SequenceNode) or not nodes.value:
        raise ValueError('应用列表无效')
    original = yaml.safe_load(content)
    expected = copy.deepcopy(original)
    actual, edits = {}, []
    for row, entry in zip(nodes.value, expected['app_list'], strict=True):
        app = field(row, 'app_id')
        flag = field(row, 'enabled')
        key = entry['app_id']
        if (not isinstance(key, str) or not key or key in actual or not isinstance(app, ScalarNode)
                or not isinstance(flag, ScalarNode) or type(entry['enabled']) is not bool
                or content[flag.start_mark.index:flag.end_mark.index].lower() not in ('true', 'false')):
            raise ValueError('应用 ID 重复或开关格式无效')
        actual[key] = entry['enabled']
        if desired is not None and key in desired and desired[key] != entry['enabled']:
            if not row.start_mark.index <= flag.start_mark.index < row.end_mark.index:
                raise ValueError('不支持别名开关')
            edits.append((flag.start_mark.index, flag.end_mark.index, str(desired[key]).lower()))
            entry['enabled'] = desired[key]
    if desired is not None and desired.keys() != actual.keys():
        raise ValueError('任务列表与方案不同，请在上游检查后重新保存方案')
    for start, end, value in sorted(edits, reverse=True):
        content = content[:start] + value + content[end:]
    if yaml.safe_load(content) != expected:
        raise ValueError('开关修改会影响其他 YAML 字段')
    def encode(data):
        return base64.b64encode(data).decode('ascii')
    print(json.dumps(dict(original=encode(raw), updated=encode(content.encode('utf-8')), switches=actual)))
except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
    print(json.dumps(dict(error=str(exc))))
'''


def zzz_change(root, _legacy_python, switches=None):
    # 方案操作入口共用位置参数；身份线索仅由外层 switch_guard 使用。
    root = Path(root).resolve()
    path = _path(root, 'config/01/one_dragon/_group.yml')
    result = zzz._inspect_yaml(root, ZZZ_SWITCHES,
                              '无法读取一条龙实例 1 默认组，请检查配置', json.dumps(switches))
    if 'error' in result:
        raise ValueError('一条龙默认组：' + result['error'])
    return Change(path, base64.b64decode(result['original']), base64.b64decode(result['updated']), result['switches'])
