"""Read OneDragon application declarations without importing upstream code."""
import ast
from pathlib import Path
import re


def read_app_names(root):
    if not root or not Path(root).is_absolute():
        return {}
    root = Path(root)
    builtins = root / 'src/zzz_od/application'
    directories = {path.parent for path in builtins.rglob('*_factory.py')}
    directories.update(path.parent for path in (root / 'plugins').glob('*/*_factory.py'))
    names, duplicates = {}, set()
    for directory in directories:
        declarations = list(directory.glob('*_const.py'))
        if len(declarations) != 1 or len(list(directory.glob('*_factory.py'))) != 1:
            continue
        try:
            tree = ast.parse(declarations[0].read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, SyntaxError):
            continue
        fields = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id in ('APP_ID', 'APP_NAME'):
                    value = node.value
                    fields.setdefault(target.id, []).append(value.value if isinstance(value, ast.Constant) else None)
        ids, labels = fields.get('APP_ID', []), fields.get('APP_NAME', [])
        if len(ids) != 1 or not isinstance(ids[0], str) or not ids[0].strip():
            continue
        app_id = ids[0]
        if app_id in names:
            duplicates.add(app_id)
        label = labels[0] if len(labels) == 1 else None
        names[app_id] = label.strip() if isinstance(label, str) and re.search(r'[\u3400-\u9fff]', label) else ''
    return {app_id: name for app_id, name in names.items() if name and app_id not in duplicates}
