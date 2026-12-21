"""Shared paths, JSON helpers and line-style issue reporting (standard library only)."""

import json
import math
import os
import tempfile
import unicodedata
from pathlib import Path

from analytics import _RE_ANY, load_team_config

REPO_ROOT = Path(__file__).resolve().parent.parent
TEAMS_DIR = REPO_ROOT / 'teams'
WORK_DIR = REPO_ROOT / 'video_ai' / 'work'
MANIFESTS_DIR = REPO_ROOT / 'video_ai' / 'manifests'
DEFAULT_VIDEOS_DIR = REPO_ROOT / 'video_ai' / 'videos'
VIDEOS_DIR_ENV = 'VIDEO_AI_VIDEOS_DIR'
SPLIT_PATH = REPO_ROOT / 'video_ai' / 'split.json'

ERROR = 'ERROR'
WARN = 'WARN'
LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'


def videos_dir():
    """Return the local video folder: ``$VIDEO_AI_VIDEOS_DIR`` or ``video_ai/videos``."""
    override = os.environ.get(VIDEOS_DIR_ENV)
    return Path(override) if override else DEFAULT_VIDEOS_DIR


class DuplicateKeyDict(dict):
    """A JSON object that remembers keys that appeared more than once."""

    duplicate_keys = ()


def _object_pairs(pairs):
    obj = DuplicateKeyDict()
    duplicates = []
    for key, value in pairs:
        if key in obj:
            duplicates.append(key)
        obj[key] = value
    if duplicates:
        obj.duplicate_keys = tuple(duplicates)
    return obj


def read_json(path):
    """Read a UTF-8 JSON file; objects remember duplicate keys (see DuplicateKeyDict)."""
    with open(path, encoding='utf-8') as f:
        return json.load(f, object_pairs_hook=_object_pairs)


def write_json(path, data):
    """Write deterministic, human-readable JSON (UTF-8, LF, trailing newline), atomically.

    The text goes to a temporary file in the target folder first and replaces ``path`` only
    when complete, so an interrupted run never leaves a truncated file behind.
    """
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + '\n')


def write_text(path, text):
    """Write UTF-8 text with LF line endings atomically (see ``write_json``)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def is_number(value):
    """Return True for a finite int/float that is not a bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_confidence(value):
    """Return True for a number in [0, 1]."""
    return is_number(value) and 0.0 <= value <= 1.0


def dataset_dir(dataset, teams_dir=None):
    """Return ``teams/<team>/<tournament>`` for a ``'<team>/<tournament>'`` dataset id.

    Raises:
        ValueError: The id is not exactly two plain path segments.
    """
    parts = dataset.split('/') if isinstance(dataset, str) else []
    if len(parts) != 2 or any(not p or p in ('.', '..') or '\\' in p for p in parts):
        raise ValueError(f'dataset must look like "<team>/<tournament>", got {dataset!r}')
    return Path(teams_dir or TEAMS_DIR, *parts)


def load_roster(dataset, teams_dir=None):
    """Return the set of jersey-number strings in a dataset's team.json."""
    path = dataset_dir(dataset, teams_dir) / 'team.json'
    return set(load_team_config(path)['positions'])


def match_log_path(dataset, match_file, teams_dir=None):
    """Return the path of a match log, e.g. ``.../matches/07_omega.txt``."""
    return dataset_dir(dataset, teams_dir) / 'matches' / f'{match_file}.txt'


def token_jersey(token):
    """Return the jersey number of a play token, or '' for a team token (``'22R!'`` -> ``'22'``).

    Uses the engine's play-token pattern so the grammar stays single-source.
    """
    match = _RE_ANY.match(token)
    if not match:
        raise ValueError(f'not a play token: {token!r}')
    return match.group(1)


def normalize_name(text):
    """Printed shirt text as the reader compares it: A-Z only (``'Chacón'`` -> ``'CHACON'``)."""
    decomposed = unicodedata.normalize('NFKD', str(text)).upper()
    return ''.join(c for c in decomposed if c in LETTERS)


def format_t(seconds):
    """Format seconds like the Match Logger's ``@t:`` (one decimal, ``.0`` dropped)."""
    text = f'{seconds:.1f}'
    return text[:-2] if text.endswith('.0') else text


def format_issues(source, issues):
    """Format ``(severity, where, message)`` issues in validate_logs.py's line style."""
    return [f'  {source}:{where}: [{severity}] {message}' for severity, where, message in issues]


def has_errors(issues):
    """Return True when any issue is an ERROR."""
    return any(severity == ERROR for severity, _, _ in issues)
