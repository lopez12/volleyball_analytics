"""Layering guard for the optional Video AI package (epic #71).

The static-site build stays standard-library only, so no module outside video_ai/ may import
video_ai. The package's own tests live in video_ai/tests/.
"""

import ast
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {'.git', 'docs', 'data', 'node_modules', '__pycache__', 'video_ai', 'venv'}


def _python_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith('.venv')]
        for name in filenames:
            if name.endswith('.py'):
                yield Path(dirpath, name)


def _is_dynamic_import(node):
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', None)
    return (
        name in ('import_module', '__import__')
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    )


def _imports_video_ai(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        elif isinstance(node, ast.Call) and _is_dynamic_import(node):
            names = [node.args[0].value]
        else:
            continue
        if any(name == 'video_ai' or name.startswith('video_ai.') for name in names):
            return True
    return False


def test_no_module_outside_video_ai_imports_it():
    files = list(_python_files())
    assert ROOT / 'generate.py' in files
    offenders = [
        str(path.relative_to(ROOT))
        for path in files
        if _imports_video_ai(ast.parse(path.read_text(encoding='utf-8'), filename=str(path)))
    ]
    assert offenders == []


def test_guard_catches_static_and_dynamic_imports():
    assert _imports_video_ai(ast.parse('from video_ai.manifest import load_manifest'))
    assert _imports_video_ai(ast.parse('import video_ai.cli as cli'))
    assert _imports_video_ai(ast.parse("importlib.import_module('video_ai.probe')"))
    assert _imports_video_ai(ast.parse("__import__('video_ai')"))
    assert not _imports_video_ai(ast.parse('import video_aid\nfrom analytics import parse_log'))
    assert not _imports_video_ai(ast.parse("name.startswith('video_ai.')"))
