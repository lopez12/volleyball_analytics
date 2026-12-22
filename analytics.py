"""Volleyball Analytics - Parsing and calculation engine.

Contains all constants, data structures, parsing logic, and statistical
calculations. No knowledge of HTML or SQLite.
"""

import json
import math
import re
from datetime import date as _date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
# Legacy score_sum total only; not used by any rating.
WEIGHTS = {'#': 1.0, '+': 0.4, '!': -0.3, '-': -1.0}
FULL_NAMES = {
    'S': 'Saque',
    'R': 'Recepción de Saque',
    'E': 'Acomodo',
    'A': 'Ataque',
    'D': 'Defensa',
    'B': 'Bloqueo',
}
ACTIONS = list(FULL_NAMES.keys())
GRADES = ['#', '+', '!', '-']

TOUCH_REVEAL_DELAY_S = 1.0
TOUCH_FALLBACK_TAIL_S = 2.0
TOUCHES_SCHEMA_VERSION = 1
TOUCHES_KIND = 'va-touch-times'
TOUCHES_MAX_BYTES = 100 * 1024

LANDINGS_SCHEMA_VERSION = 1
LANDINGS_KIND = 'va-landings'
LANDINGS_MAX_BYTES = 100 * 1024
LANDING_KINDS = ('floor', 'net', 'not_visible', 'none')
LANDING_FORBIDDEN_KEYS = ('zone', 'in_out', 'grade', 'outcome')
LANDING_SET_TAIL_SLACK_S = 60.0
LANDING_RALLY_PRE_SLACK_S = 10.0
LANDING_RALLY_POST_SLACK_S = 15.0

TOUCH_REVIEW_KIND = 'va-touch-review'
TOUCH_REVIEW_SCHEMA_VERSION = 2
TOUCH_REVIEW_SUPPORTED_SCHEMA_VERSIONS = (1, 2)
TOUCH_REVIEW_SOURCES = ('human', 'prefill', 'prefill_adjusted')
TOUCH_REVIEW_MAX_BYTES = 200 * 1024
TOUCH_REVIEW_SKIPS = ('not_visible', 'log_mismatch')
TOUCH_REVIEW_STATUSES = ('complete', 'partial')
TOUCH_REVIEW_FORBIDDEN_KEYS = (
    'jersey',
    'team',
    'action',
    'grade',
    'outcome',
    'zone',
    'source',
    'contact_id',
)
TOUCH_REVIEW_SET_TAIL_SLACK_S = LANDING_SET_TAIL_SLACK_S
TOUCH_REVIEW_RALLY_PRE_SLACK_S = LANDING_RALLY_PRE_SLACK_S
TOUCH_REVIEW_RALLY_POST_SLACK_S = LANDING_RALLY_POST_SLACK_S

TOUCH_PREFILL_KIND = 'va-touch-prefill'
TOUCH_PREFILL_SCHEMA_VERSION = 1

# Shared grade values and player-rating constants. Derived from the
# 2026-11-11 analysis (#56) and frozen: never recomputed per dataset.
# Per-action value of each grade for team and player ratings.
PLAYER_GRADE_VALUES = {
    'S': {'#': 1.0, '+': 0.1, '!': -0.2, '-': -1.0},
    'R': {'#': 0.5, '+': 0.25, '!': -0.2, '-': -1.0},
    'E': {'#': 0.4, '+': 0.2, '!': -0.4, '-': -1.0},
    'A': {'#': 1.0, '+': 0.0, '!': -0.2, '-': -1.0},
    'D': {'#': 0.5, '+': 0.25, '!': 0.0, '-': -0.8},
    'B': {'#': 1.0, '+': 0.2, '!': -0.3, '-': -0.8},
}
# Per-role action mix; keys equal POSITION_LABELS keys.
ROLE_ACTION_WEIGHTS = {
    'S': {'E': 0.50, 'S': 0.15, 'D': 0.15, 'R': 0.10, 'A': 0.05, 'B': 0.05},
    'OH': {'A': 0.35, 'R': 0.25, 'S': 0.15, 'D': 0.15, 'B': 0.05, 'E': 0.05},
    'OPP': {'D': 0.30, 'A': 0.20, 'R': 0.15, 'S': 0.15, 'E': 0.15, 'B': 0.05},
    'MB': {'A': 0.35, 'B': 0.25, 'S': 0.15, 'D': 0.10, 'R': 0.10, 'E': 0.05},
    'L': {'R': 0.40, 'D': 0.35, 'E': 0.10, 'S': 0.05, 'A': 0.05, 'B': 0.05},
    'U': {a: 1 / 6 for a in ACTIONS},
}
SETTER_SHARE_LOW = 0.15  # E share at or below which no setter profile is applied
SETTER_SHARE_HIGH = 0.55  # E share at or above which the full setter profile is applied
ASSIST_WEIGHT = 0.30  # weight of the setter assist term, scaled by the setter factor
RATING_SHRINK = 3  # pseudo-touches at value 0 per action
RATING_CENTER = 7.0  # rating of an average raw score
RATING_RAW_MEAN = 0.066  # raw score mapped to RATING_CENTER
RATING_SCALE = 11.6  # rating points per unit of raw score

# Team scale fitted on 2026-11-11 data (#57) and frozen.
TEAM_RATING_RAW_MEAN = 0.114  # team raw score mapped to RATING_CENTER
TEAM_RATING_SCALE = 17.6  # team rating points per unit of raw score

# Per-action Nota: fixed grade anchors (the BRIEF-12 values), shared by all six
# actions and frozen. Deliberately a separate table from WEIGHTS and
# PLAYER_GRADE_VALUES so changing one never changes score_sum or any rating.
ACTION_NOTA_GRADE_VALUES = {'#': 1.0, '+': 0.4, '!': -0.3, '-': -1.0}
ACTION_NOTA_BASE = 6.0  # Nota of a neutral (value 0) average
ACTION_NOTA_SPAN = 4.0  # Nota points per unit of average grade value
ACTION_NOTA_SHRINK = 3  # neutral pseudo-attempts except blocks; independent of RATING_SHRINK

# ---------------------------------------------------------------------------
# Player position config
# ---------------------------------------------------------------------------
# Per-team rosters (player number -> position / name) are NOT defined here.
# They live in each dataset's team.json and are loaded via load_team_config().
# Only the universal position label map is global.

POSITION_LABELS = {
    'S': 'Acomodo',
    'OH': 'Esquina',
    'OPP': 'Opuesto',
    'MB': 'Centro',
    'L': 'Líbero',
    'U': 'Universal',
}

# Per-set role override: '@role: <num>=<POS>[, <num>=<POS> ...]'. Applies to the
# '---' block it appears in; POS must be a POSITION_LABELS key.
_RE_ROLE = re.compile(r'^@role:\s*(\d+=[A-Za-z]+(?:\s*,\s*\d+=[A-Za-z]+)*)\s*$', re.IGNORECASE)
_RE_ROLE_ENTRY = re.compile(r'(\d+)=([A-Za-z]+)')


def _parse_role_line(trimmed):
    """Parse a ``@role:`` line into ``(num, POS)`` entries, or return None.

    Args:
        trimmed (str): A stripped log line, e.g. '@role: 2=S, 25=MB'.

    Returns:
        list[tuple[str, str]] | None: Entries in line order with POS upper-cased;
            None when the syntax is wrong or any POS is not a POSITION_LABELS key.
    """
    m = _RE_ROLE.match(trimmed)
    if not m:
        return None
    entries = [(num, pos.upper()) for num, pos in _RE_ROLE_ENTRY.findall(m.group(1))]
    if any(pos not in POSITION_LABELS for _, pos in entries):
        return None
    return entries


def load_team_config(path):
    """Load a per-dataset team.json and return team/tournament metadata plus roster maps.

    The team.json schema is:
        {
            "team": "Vodkas",
            "tournament": "Atlas Chapalita Cup",
            "type": "tournament",            # "tournament" or "friendly"
            "active": True,                  # optional, default False
            "roster": {
                "7": { "name": "Gio", "position": "OH" },
                ...
            },
            "objectives": [                   # optional season goals (see renderer)
                { "label": "Saques ace", "current": 87, "target": 130 },
                ...
            ]
        }

    Args:
        path (str | Path): Path to a dataset's team.json file.

    Returns:
        dict with keys:
            'team' (str): Display team name.
            'tournament' (str): Display tournament/competition name.
            'type' (str): 'tournament' or 'friendly'.
            'active' (bool): Explicitly marked in-progress dataset; defaults to False.
            'positions' (dict): Maps player number string -> position code.
            'names' (dict): Maps player number string -> display name. Players
                without a name are omitted so callers can fall back to '#<num>'.
            'objectives' (list): Optional raw season-goal entries (empty when
                absent); normalized and rendered by render_team_season_page().
    """
    with open(path, encoding='utf-8') as f:
        cfg = json.load(f)
    roster = cfg.get('roster', {})
    positions = {num: info.get('position', 'U') for num, info in roster.items()}
    names = {num: info['name'] for num, info in roster.items() if info.get('name')}
    objectives = cfg.get('objectives', [])
    if not isinstance(objectives, list):
        objectives = []
    active = cfg.get('active', False)
    if not isinstance(active, bool):
        raise ValueError(f'{path}: "active" must be a boolean when supplied')
    return {
        'team': cfg.get('team', ''),
        'tournament': cfg.get('tournament', ''),
        'type': cfg.get('type', 'tournament'),
        'positions': positions,
        'names': names,
        'objectives': objectives,
        'active': active,
    }


_RE_PLAYER = re.compile(r'^(\d+)([SREADB])([#+!\-])$')
_RE_TEAM = re.compile(r'^([SREADB])([#+!\-])$')
_RE_ANY = re.compile(r'^(\d*)([SREADB])([#+!\-])$')
_RE_PHASE = re.compile(r'^(\d+)([SREADB])([#+!\-])$|^([SREADB])([#+!\-])$')
_RE_YT = re.compile(r'^https?://(www\.)?(youtube\.com|youtu\.be)/')
_RE_SET = re.compile(r'^@set:\s*(\d+)-(\d+)$', re.IGNORECASE)
_RE_START = re.compile(r'^@start:\s*(\d+)-(\d+)$', re.IGNORECASE)
# Optional, match-level play date. ISO 8601 only; validity is confirmed against
# the calendar in _parse_date_token (e.g. '2026-13-40' matches the shape but is
# rejected). Absence is never an error.
_RE_DATE = re.compile(r'^@date:\s*(\d{4})-(\d{2})-(\d{2})$', re.IGNORECASE)


def _parse_date_token(trimmed):
    """Return the ISO date string for a valid ``@date:`` line, else None.

    Args:
        trimmed (str): A stripped log line, e.g. '@date: 2026-05-17'.

    Returns:
        str | None: 'YYYY-MM-DD' when the line is a well-formed, real calendar
            date; None when the shape is wrong or the date is impossible.
    """
    m = _RE_DATE.match(trimmed)
    if not m:
        return None
    try:
        return _date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


# Inline trailing rally-outcome tokens (Phase 2 - grade integrity).
#   @won        -> we scored the rally by our own play (a kill).
#   @won:re     -> we scored, cause = rival error (gifted point).
#   @won:se     -> we scored because the opponent faulted their serve
#                  (a subset of :re; a "free" side-out won with zero touches).
#   @lost       -> the opponent scored the rally.
# Tokens are case-insensitive and consumed as the rally outcome (not stored as
# action tokens). See ARCHITECT-BRIEF-scoring-phase2.md.
_RE_OUTCOME = re.compile(r'^@(won|lost)(?::(re|se))?$', re.IGNORECASE)


def _parse_outcome_token(token):
    """Parse an inline rally-outcome token (Phase 2), or return None if not one.

    Recognises the ``@won`` / ``@lost`` grammar (optionally with a ``:re`` or
    ``:se`` cause suffix), case-insensitively. Cause suffixes only apply to
    ``@won``; any cause attached to ``@lost`` is ignored.

    Args:
        token (str): A single whitespace-delimited token from a rally line.

    Returns:
        dict | None: ``{'result': 'won'|'lost', 'cause': 're'|'se'|None}`` when
            the token is a valid outcome token, otherwise None. A ``'se'`` cause
            implies (and is a subset of) a ``'re'`` rival-error gift.
    """
    m = _RE_OUTCOME.match(token)
    if not m:
        return None
    result = m.group(1).lower()
    cause = m.group(2).lower() if m.group(2) else None
    if result == 'lost':
        cause = None
    return {'result': result, 'cause': cause}


# Optional, per-rally video timestamp (Phase 4). A trailing metadata token
# '@t:<start>[-<end>]' giving seconds (int or decimal) into that set's video,
# consumed as rally timing rather than a played token. Absence is never an
# error; a malformed token is ignored here (validate_logs.py WARNs on it).
_RE_TIMESTAMP = re.compile(r'^@t:(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?$', re.IGNORECASE)


def _parse_timestamp_token(token):
    """Parse a per-rally ``@t:<start>[-<end>]`` timestamp token, or return None.

    Args:
        token (str): A single whitespace-delimited token from a rally line.

    Returns:
        dict | None: ``{'start': float, 'end': float | None}`` in seconds when
            the token is well-formed, otherwise None. ``end`` is None when only
            a start time is given (e.g. ``@t:12``).
    """
    m = _RE_TIMESTAMP.match(token)
    if not m:
        return None
    end = float(m.group(2)) if m.group(2) is not None else None
    return {'start': float(m.group(1)), 'end': end}


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------


def _new_stats():
    """Create and return a fresh, zeroed-out statistics dictionary for a player or team.

    The returned dictionary has the following structure:
        - 'total' (int): Total number of recorded actions across all types and grades.
        - 'score_sum' (float): Legacy cumulative score. Each action contributes
          WEIGHTS[grade] to this sum; it is not used by any rating.
        - 'grades' (dict): Count of actions per grade symbol:
            '#' (Perfect), '+' (Positive), '!' (Regular), '-' (Error).
        - 'actions' (dict): Per-action-letter summary with two sub-keys:
            'tot' (int): Total number of times this action was recorded.
            'good' (int): Times this action received a '#' or '+' grade.
          Action letters: 'S' (Serve), 'R' (Reception), 'E' (Set),
          'A' (Attack), 'D' (Defense), 'B' (Block).
        - 'grade_count' (dict): Cross-tabulation of grade × action counts.
          Outer key is a grade symbol, inner key is an action letter.
          e.g. grade_count['#']['A'] gives the number of perfect attacks.
        - 'assists' (dict): Count per grade of the attack that immediately
          followed a player set on the same rally line (see _record_assists).
        - 'role_blocks' (list): Per '---' block in which a player touched the
          ball, {'touches', 'sets', 'role'}; always empty for team stats.

    Returns:
        dict: A zeroed statistics dictionary ready to accumulate recorded actions.
    """
    return {
        'total': 0,
        'score_sum': 0.0,
        'grades': {g: 0 for g in GRADES},
        'actions': {a: {'tot': 0, 'good': 0} for a in ACTIONS},
        'grade_count': {g: {a: 0 for a in ACTIONS} for g in GRADES},
        'assists': {g: 0 for g in GRADES},
        'role_blocks': [],
    }


def _record(stats, action, grade):
    """Record a single volleyball action into a statistics dictionary, updating all counters.

    Mutates the provided `stats` dictionary in place by:
        - Incrementing 'total' by 1.
        - Adding WEIGHTS[grade] to 'score_sum'.
        - Incrementing 'grades[grade]' by 1.
        - Incrementing 'actions[action]["tot"]' by 1.
        - Incrementing 'actions[action]["good"]' by 1 if the grade is '#' or '+'.
        - Incrementing 'grade_count[grade][action]' by 1.

    Args:
        stats (dict): A statistics dictionary created by _new_stats(), modified in place.
        action (str): Single-letter action code — one of 'S', 'R', 'E', 'A', 'D', 'B'.
        grade (str): Single-character quality grade — one of '#', '+', '!', '-'.

    Returns:
        None
    """
    stats['total'] += 1
    stats['grades'][grade] += 1
    stats['score_sum'] += WEIGHTS.get(grade, 0)
    stats['actions'][action]['tot'] += 1
    if grade in ('#', '+'):
        stats['actions'][action]['good'] += 1
    stats['grade_count'][grade][action] += 1


def _record_assists(tokens, players, team):
    """Credit setter assists for one rally line.

    A player set token (``<num>E<g>``) immediately followed by an attack token
    (player or team ``A<g>``) credits ``assists[<attack grade>]`` to both the
    setter and the team. Only adjacent tokens of the same line count.

    Args:
        tokens (list[str]): The rally's valid play tokens, in order.
        players (dict): Player number -> stats dict; must contain every setter.
        team (dict): Team stats dict.

    Returns:
        None
    """
    for token, following in zip(tokens, tokens[1:], strict=False):
        m_set = _RE_PLAYER.match(token)
        m_att = _RE_ANY.match(following)
        if m_set and m_set.group(2) == 'E' and m_att and m_att.group(2) == 'A':
            grade = m_att.group(3)
            players[m_set.group(1)]['assists'][grade] += 1
            team['assists'][grade] += 1


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_point2(value):
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(_is_finite_number(coord) for coord in value)
    )


def landings_sidecar_path(txt_path):
    """Return the optional ``video/<stem>.landings.json`` path for a match log."""
    path = Path(txt_path)
    return path.parent.parent / 'video' / f'{path.stem}.landings.json'


def load_landings_sidecar(path):
    """Load and minimally validate a ``.landings.json`` sidecar file.

    Returns:
        tuple[dict | None, list[str]]: ``(document, warnings)``. On failure,
            ``document`` is ``None`` and ``warnings`` explains why.
    """
    try:
        raw_bytes = Path(path).read_bytes()
        data = json.loads(raw_bytes.decode('utf-8'))
    except (OSError, ValueError) as exc:
        return None, [f'could not read landings sidecar: {exc}']
    if not isinstance(data, dict):
        return None, ['landings sidecar must be a JSON object']
    if type(data.get('schema_version')) is not int or data['schema_version'] != (
        LANDINGS_SCHEMA_VERSION
    ):
        return None, [
            f'unsupported landings sidecar schema_version {data.get("schema_version")!r} '
            f'(expected {LANDINGS_SCHEMA_VERSION})'
        ]
    if data.get('kind') != LANDINGS_KIND:
        return None, [
            f'unexpected landings sidecar kind {data.get("kind")!r} (expected {LANDINGS_KIND!r})'
        ]
    if not isinstance(data.get('sets'), list):
        return None, ['landings sidecar must contain a sets list']
    warnings = []
    if len(raw_bytes) > LANDINGS_MAX_BYTES:
        warnings.append(
            f'landings sidecar exceeds {LANDINGS_MAX_BYTES // 1024} KB size budget '
            f'({len(raw_bytes)} bytes)'
        )
    return data, warnings


def _find_landing_forbidden_keys(obj, path='$'):
    found = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            subpath = f'{path}.{key}'
            if key in LANDING_FORBIDDEN_KEYS:
                found.append(subpath)
            found.extend(_find_landing_forbidden_keys(value, subpath))
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            found.extend(_find_landing_forbidden_keys(value, f'{path}[{idx}]'))
    return found


def _check_landing_time(t_val, rally_source, max_ts, tag, warnings):
    if not _is_finite_number(t_val) or t_val < 0:
        warnings.append((f'rally {tag} landing time must be a finite number >= 0', tag))
        return False
    if max_ts is not None and t_val > max_ts + LANDING_SET_TAIL_SLACK_S:
        warnings.append(
            (f'rally {tag} landing time {t_val} exceeds set video range (max @t: {max_ts})', tag)
        )
        return False
    times = rally_source.get('timestamps') or []
    if (
        len(times) == 1
        and times[0].get('end') is not None
        and _is_finite_number(times[0].get('start'))
        and _is_finite_number(times[0].get('end'))
    ):
        start, end = float(times[0]['start']), float(times[0]['end'])
        if t_val < start - LANDING_RALLY_PRE_SLACK_S or t_val > end + LANDING_RALLY_POST_SLACK_S:
            warnings.append(
                (f'rally {tag} landing time {t_val} is outside rally @t:{start}-{end} window', tag)
            )
            return False
    return True


def validate_landings_sidecar(replay, landings_doc, expected_match_file=None):
    """Validate a ``.landings.json`` document against ``replay`` source sets (WARN only).

    Checks rally indices against ``replay_set['source']['rallies']`` so pass-1
    segmented logs whose sets are not yet replay-eligible still validate cleanly.

    Returns:
        tuple[dict[int, dict[int, dict]], list[tuple[str, str]]]:
            ``(valid_by_set_and_rally, warnings)`` where each warning is
            ``(message, token)``.
    """
    warnings = []
    valid = {}
    if not isinstance(landings_doc, dict):
        return valid, [('landings sidecar must be a JSON object', '')]
    if type(landings_doc.get('schema_version')) is not int or (
        landings_doc['schema_version'] != LANDINGS_SCHEMA_VERSION
    ):
        return valid, [
            (
                f'unsupported landings sidecar schema_version '
                f'{landings_doc.get("schema_version")!r} (expected {LANDINGS_SCHEMA_VERSION})',
                '',
            )
        ]
    if landings_doc.get('kind') != LANDINGS_KIND:
        return valid, [
            (
                f'unexpected landings sidecar kind {landings_doc.get("kind")!r} '
                f'(expected {LANDINGS_KIND!r})',
                '',
            )
        ]
    dataset = landings_doc.get('dataset')
    if dataset is not None and (not isinstance(dataset, str) or not dataset.strip()):
        warnings.append(('landings sidecar dataset must be a non-empty string', ''))
    match_file = landings_doc.get('match_file')
    if not isinstance(match_file, str) or not match_file.strip():
        warnings.append(('landings sidecar match_file must be a non-empty string', ''))
    elif expected_match_file is not None and match_file != expected_match_file:
        warnings.append(
            (
                f'landings sidecar match_file {match_file!r} does not match '
                f'log stem {expected_match_file!r}',
                match_file,
            )
        )
    sets = landings_doc.get('sets')
    if not isinstance(sets, list):
        return valid, warnings + [('landings sidecar must contain a sets list', '')]

    replay_by_num = {s['number']: s for s in replay.get('sets', ())}
    seen_sets = set()
    for set_entry in sets:
        if not isinstance(set_entry, dict):
            warnings.append(('landings set entry must be an object', ''))
            continue
        set_index = set_entry.get('set_index')
        if type(set_index) is not int or set_index < 1:
            warnings.append((f'invalid set_index {set_index!r} in landings sidecar', ''))
            continue
        if set_index in seen_sets:
            warnings.append(
                (f'duplicate set_index {set_index} in landings sidecar', f's{set_index}')
            )
            continue
        seen_sets.add(set_index)

        replay_set = replay_by_num.get(set_index)
        if replay_set is None:
            warnings.append((f'set {set_index} not found in match log', f's{set_index}'))
            continue

        image_size = set_entry.get('image_size')
        valid_image_size = None
        if image_size is not None:
            if _is_point2(image_size) and image_size[0] > 0 and image_size[1] > 0:
                valid_image_size = (float(image_size[0]), float(image_size[1]))
            else:
                warnings.append(
                    (f'set {set_index} has invalid image_size {image_size!r}', f's{set_index}')
                )

        cal_sha = set_entry.get('calibration_sha256')
        if cal_sha is not None and (not isinstance(cal_sha, str) or not cal_sha.strip()):
            warnings.append((f'set {set_index} has invalid calibration_sha256', f's{set_index}'))

        landings = set_entry.get('landings')
        if not isinstance(landings, list):
            warnings.append((f'set {set_index} landings must be a list', f's{set_index}'))
            continue

        source_rallies = (replay_set.get('source') or {}).get('rallies') or []
        ts_ends = []
        for sr in source_rallies:
            for ts in sr.get('timestamps') or []:
                end_v = ts.get('end') if ts.get('end') is not None else ts.get('start')
                if _is_finite_number(end_v) and end_v >= 0:
                    ts_ends.append(float(end_v))
        max_ts = max(ts_ends) if ts_ends else None

        seen_rallies = set()
        valid_set = {}
        for entry in landings:
            if not isinstance(entry, dict):
                warnings.append(('landings rally entry must be an object', f's{set_index}'))
                continue
            rally_index = entry.get('rally_index')
            if type(rally_index) is not int or rally_index < 1:
                warnings.append(
                    (
                        f'invalid rally_index {rally_index!r} in set {set_index}',
                        f's{set_index}',
                    )
                )
                continue
            tag = f's{set_index}-r{rally_index}'
            if rally_index in seen_rallies:
                warnings.append((f'duplicate rally_index {rally_index} in set {set_index}', tag))
                continue
            seen_rallies.add(rally_index)
            if rally_index > len(source_rallies):
                warnings.append((f'rally {tag} not found in match log', tag))
                continue
            rally_source = source_rallies[rally_index - 1]

            forbidden = _find_landing_forbidden_keys(entry, f'${tag}')
            if forbidden:
                warnings.append(
                    (f'rally {tag} contains forbidden field(s): {", ".join(forbidden)}', tag)
                )

            kind = entry.get('kind')
            if kind not in LANDING_KINDS:
                warnings.append((f'rally {tag} has invalid landing kind {kind!r}', tag))
                continue

            entry_ok = True
            t_val = entry.get('t')
            image_px = entry.get('image_px')
            court_xy = entry.get('court_xy_m')

            if kind == 'floor':
                if t_val is None:
                    warnings.append((f'rally {tag} floor landing requires t', tag))
                    entry_ok = False
                elif not _check_landing_time(t_val, rally_source, max_ts, tag, warnings):
                    entry_ok = False
                if not _is_point2(image_px):
                    warnings.append((f'rally {tag} floor landing requires image_px [u, v]', tag))
                    entry_ok = False
                else:
                    u, v = float(image_px[0]), float(image_px[1])
                    if valid_image_size is not None:
                        w, h = valid_image_size
                        if not (0.0 <= u <= w and 0.0 <= v <= h):
                            warnings.append(
                                (f'rally {tag} image_px {image_px!r} outside image_size', tag)
                            )
                            entry_ok = False
                    else:
                        if u < 0.0 or v < 0.0:
                            warnings.append(
                                (f'rally {tag} image_px {image_px!r} has negative coordinate', tag)
                            )
                            entry_ok = False
                        warnings.append((f'rally {tag} image_size missing for floor landing', tag))
                if court_xy is not None and not _is_point2(court_xy):
                    warnings.append((f'rally {tag} court_xy_m must be [x, y] or null', tag))
                    entry_ok = False
            else:
                if image_px is not None:
                    warnings.append((f'rally {tag} {kind!r} landing must have image_px: null', tag))
                    entry_ok = False
                if court_xy is not None:
                    warnings.append(
                        (f'rally {tag} {kind!r} landing must have court_xy_m: null', tag)
                    )
                    entry_ok = False
                if t_val is not None and not _check_landing_time(
                    t_val, rally_source, max_ts, tag, warnings
                ):
                    entry_ok = False

            suggestion = entry.get('suggestion')
            if suggestion is not None:
                if not isinstance(suggestion, dict):
                    warnings.append((f'rally {tag} suggestion must be an object or null', tag))
                else:
                    sug_t = suggestion.get('t')
                    if not _is_finite_number(sug_t) or sug_t < 0:
                        warnings.append(
                            (f'rally {tag} suggestion.t must be a finite number >= 0', tag)
                        )
                    sug_px = suggestion.get('image_px')
                    if sug_px is not None and not _is_point2(sug_px):
                        warnings.append(
                            (f'rally {tag} suggestion.image_px must be [u, v] or null', tag)
                        )
                    sug_xy = suggestion.get('court_xy_m')
                    if sug_xy is not None and not _is_point2(sug_xy):
                        warnings.append(
                            (f'rally {tag} suggestion.court_xy_m must be [x, y] or null', tag)
                        )

            accepted = entry.get('accepted', False)
            if not isinstance(accepted, bool):
                warnings.append((f'rally {tag} accepted must be a boolean', tag))
            elif accepted:
                if suggestion is None:
                    warnings.append((f'rally {tag} accepted is true without a suggestion', tag))
                if kind != 'floor':
                    warnings.append(
                        (f'rally {tag} accepted is true for non-floor kind {kind!r}', tag)
                    )
                elif isinstance(suggestion, dict):
                    sug_t = suggestion.get('t')
                    if (
                        _is_finite_number(t_val)
                        and _is_finite_number(sug_t)
                        and abs(float(t_val) - float(sug_t)) > 0.002
                    ):
                        warnings.append(
                            (f'rally {tag} accepted is true but t differs from suggestion', tag)
                        )
                    sug_px = suggestion.get('image_px')
                    if _is_point2(image_px) and _is_point2(sug_px):
                        if (
                            abs(float(image_px[0]) - float(sug_px[0])) > 0.2
                            or abs(float(image_px[1]) - float(sug_px[1])) > 0.2
                        ):
                            warnings.append(
                                (
                                    f'rally {tag} accepted is true but image_px differs '
                                    'from suggestion',
                                    tag,
                                )
                            )

            note = entry.get('note')
            if note is not None and not isinstance(note, str):
                warnings.append((f'rally {tag} note must be a string or null', tag))

            if entry_ok:
                valid_set[rally_index] = entry
        if valid_set:
            valid[set_index] = valid_set
    return valid, warnings


def touch_review_sidecar_path(txt_path):
    """Return the optional ``video/<stem>.touch-review.json`` path for a match log."""
    path = Path(txt_path)
    return path.parent.parent / 'video' / f'{path.stem}.touch-review.json'


def _check_prefill_keys(obj, expected, path, errors):
    """Append missing and unsupported object keys for a touch-prefill document."""
    for key in sorted(expected - obj.keys(), key=str):
        errors.append(f'{path} is missing required key {key!r}')
    for key in sorted(obj.keys() - expected, key=str):
        errors.append(f'{path} has unsupported key {key!r}')


def _check_prefill_time(value, path, errors):
    """Check a touch-prefill timestamp on the log's ``@t:`` time base."""
    if not _is_finite_number(value) or value < 0:
        errors.append(f'{path} must be a finite number >= 0')


def _check_prefill_contact_id(value, path, errors):
    """Check the integer identity of a contact in a touch-prefill document."""
    if type(value) is not int:
        errors.append(f'{path} must be an integer')


def _check_prefill_confidence(value, path, errors):
    """Check a model confidence in the inclusive range [0, 1]."""
    if not _is_finite_number(value) or not 0 <= value <= 1:
        errors.append(f'{path} must be a finite number in [0, 1]')


def validate_touch_prefill_document(doc):
    """Validate the shape of a private ``va-touch-prefill`` v1 document.

    The validator is independent of files, logs, and video, so producers can validate
    a document before writing it and consumers can validate parsed JSON before import.
    All ``t`` values are on the log's ``@t:`` / YouTube time base. ``t_offset_s`` is
    copied as metadata and may be negative; it maps log time to local video time.

    Args:
        doc (object): Parsed JSON value.

    Returns:
        list[str]: Validation errors; an empty list means the document is valid.
    """
    errors = []
    if not isinstance(doc, dict):
        return ['touch prefill must be a JSON object']

    document_keys = {'kind', 'schema_version', 'dataset', 'match_file', 'generator', 'sets'}
    _check_prefill_keys(doc, document_keys, '$', errors)
    if doc.get('kind') != TOUCH_PREFILL_KIND:
        errors.append(f'$.kind must be {TOUCH_PREFILL_KIND!r}')
    if type(doc.get('schema_version')) is not int or (
        doc['schema_version'] != TOUCH_PREFILL_SCHEMA_VERSION
    ):
        errors.append(f'$.schema_version must be {TOUCH_PREFILL_SCHEMA_VERSION}')
    for key in ('dataset', 'match_file'):
        value = doc.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f'$.{key} must be a non-empty string')

    generator = doc.get('generator')
    if not isinstance(generator, dict):
        errors.append('$.generator must be an object')
    else:
        generator_keys = {'aligner', 'aligner_version', 'config_sha'}
        _check_prefill_keys(generator, generator_keys, '$.generator', errors)
        for key in ('aligner', 'aligner_version'):
            value = generator.get(key)
            if not isinstance(value, str) or not value.strip():
                errors.append(f'$.generator.{key} must be a non-empty string')
        config_sha = generator.get('config_sha')
        if config_sha is not None and (not isinstance(config_sha, str) or not config_sha.strip()):
            errors.append('$.generator.config_sha must be a non-empty string or null')

    sets = doc.get('sets')
    if not isinstance(sets, list):
        errors.append('$.sets must be a list')
        return errors

    previous_set_index = 0
    for set_pos, set_entry in enumerate(sets):
        set_path = f'$.sets[{set_pos}]'
        if not isinstance(set_entry, dict):
            errors.append(f'{set_path} must be an object')
            continue
        _check_prefill_keys(set_entry, {'set_index', 't_offset_s', 'rallies'}, set_path, errors)
        set_index = set_entry.get('set_index')
        if type(set_index) is not int or set_index < 1:
            errors.append(f'{set_path}.set_index must be an integer >= 1')
        elif set_index <= previous_set_index:
            errors.append(f'{set_path}.set_index must be unique and in ascending order')
        else:
            previous_set_index = set_index

        if not _is_finite_number(set_entry.get('t_offset_s')):
            errors.append(f'{set_path}.t_offset_s must be a finite number')

        rallies = set_entry.get('rallies')
        if not isinstance(rallies, list):
            errors.append(f'{set_path}.rallies must be a list')
            continue
        previous_rally_index = 0
        for rally_pos, rally in enumerate(rallies):
            rally_path = f'{set_path}.rallies[{rally_pos}]'
            if not isinstance(rally, dict):
                errors.append(f'{rally_path} must be an object')
                continue
            _check_prefill_keys(
                rally, {'rally_index', 'tokens', 'own', 'rival', 'unassigned'}, rally_path, errors
            )
            rally_index = rally.get('rally_index')
            if type(rally_index) is not int or rally_index < 1:
                errors.append(f'{rally_path}.rally_index must be an integer >= 1')
            elif rally_index <= previous_rally_index:
                errors.append(f'{rally_path}.rally_index must be unique and in ascending order')
            else:
                previous_rally_index = rally_index

            tokens = rally.get('tokens')
            if not isinstance(tokens, list) or not all(isinstance(token, str) for token in tokens):
                errors.append(f'{rally_path}.tokens must be a list of strings')
                continue
            own = rally.get('own')
            if not isinstance(own, list):
                errors.append(f'{rally_path}.own must be a list')
            else:
                if len(own) != len(tokens):
                    errors.append(
                        f'{rally_path}.own length must equal tokens length '
                        f'({len(own)} != {len(tokens)})'
                    )
                for own_pos, mark in enumerate(own):
                    if mark is None:
                        continue
                    mark_path = f'{rally_path}.own[{own_pos}]'
                    if not isinstance(mark, dict):
                        errors.append(f'{mark_path} must be an object or null')
                        continue
                    _check_prefill_keys(mark, {'t', 'contact_id', 'confidence'}, mark_path, errors)
                    _check_prefill_time(mark.get('t'), f'{mark_path}.t', errors)
                    _check_prefill_contact_id(
                        mark.get('contact_id'), f'{mark_path}.contact_id', errors
                    )
                    _check_prefill_confidence(
                        mark.get('confidence'), f'{mark_path}.confidence', errors
                    )

            for field, expected_keys, has_confidence in (
                ('rival', {'t', 'contact_id', 'confidence'}, True),
                ('unassigned', {'t', 'contact_id'}, False),
            ):
                marks = rally.get(field)
                if not isinstance(marks, list):
                    errors.append(f'{rally_path}.{field} must be a list')
                    continue
                for mark_pos, mark in enumerate(marks):
                    mark_path = f'{rally_path}.{field}[{mark_pos}]'
                    if not isinstance(mark, dict):
                        errors.append(f'{mark_path} must be an object')
                        continue
                    _check_prefill_keys(mark, expected_keys, mark_path, errors)
                    _check_prefill_time(mark.get('t'), f'{mark_path}.t', errors)
                    _check_prefill_contact_id(
                        mark.get('contact_id'), f'{mark_path}.contact_id', errors
                    )
                    if has_confidence:
                        _check_prefill_confidence(
                            mark.get('confidence'), f'{mark_path}.confidence', errors
                        )
    return errors


def load_touch_review_sidecar(path):
    """Load and minimally validate a ``.touch-review.json`` sidecar file.

    Args:
        path (str | Path): Sidecar file path.

    Returns:
        tuple[dict | None, list[str]]: ``(document, warnings)``. On failure,
            ``document`` is ``None`` and ``warnings`` explains why. A file over
            the size budget is still returned, with a warning.
    """
    try:
        raw_bytes = Path(path).read_bytes()
        data = json.loads(raw_bytes.decode('utf-8'))
    except (OSError, ValueError) as exc:
        return None, [f'could not read touch review sidecar: {exc}']
    if not isinstance(data, dict):
        return None, ['touch review sidecar must be a JSON object']
    if type(data.get('schema_version')) is not int or data['schema_version'] not in (
        TOUCH_REVIEW_SUPPORTED_SCHEMA_VERSIONS
    ):
        return None, [
            f'unsupported touch review sidecar schema_version {data.get("schema_version")!r} '
            f'(expected one of {TOUCH_REVIEW_SUPPORTED_SCHEMA_VERSIONS})'
        ]
    if data.get('kind') != TOUCH_REVIEW_KIND:
        return None, [
            f'unexpected touch review sidecar kind {data.get("kind")!r} '
            f'(expected {TOUCH_REVIEW_KIND!r})'
        ]
    if not isinstance(data.get('sets'), list):
        return None, ['touch review sidecar must contain a sets list']
    warnings = []
    if len(raw_bytes) > TOUCH_REVIEW_MAX_BYTES:
        warnings.append(
            f'touch review sidecar exceeds {TOUCH_REVIEW_MAX_BYTES // 1024} KB size budget '
            f'({len(raw_bytes)} bytes)'
        )
    return data, warnings


def _find_touch_review_forbidden_keys(obj, path='$', skip=(), allow_keys=()):
    """Return JSON paths of ``TOUCH_REVIEW_FORBIDDEN_KEYS`` found in ``obj``.

    Keys listed in ``skip`` are not descended into. ``allow_keys`` suppresses a key
    only at this level while still scanning its value for forbidden nested fields.
    """
    found = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in skip:
                continue
            subpath = f'{path}.{key}'
            if key in TOUCH_REVIEW_FORBIDDEN_KEYS and key not in allow_keys:
                found.append(subpath)
            found.extend(_find_touch_review_forbidden_keys(value, subpath))
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            found.extend(_find_touch_review_forbidden_keys(value, f'{path}[{idx}]'))
    return found


def _check_touch_review_mark_metadata(mark, field, idx, tag, warnings):
    """Warn on unsupported v2 source metadata without affecting mark validity."""
    label = f'{field}[{idx}]'
    source = mark.get('source', 'human')
    if source not in TOUCH_REVIEW_SOURCES:
        warnings.append((f'rally {tag} {label} has unknown source {source!r}', tag))
    if source == 'human':
        if 'contact_id' in mark:
            warnings.append((f'rally {tag} {label} human mark cannot have contact_id', tag))
        return
    if 'contact_id' not in mark:
        if source in ('prefill', 'prefill_adjusted'):
            warnings.append((f'rally {tag} {label} source {source!r} requires contact_id', tag))
    elif type(mark['contact_id']) is not int:
        warnings.append((f'rally {tag} {label} contact_id must be an integer', tag))


def _check_touch_review_time(t_val, rally_source, max_ts, tag, label, warnings):
    """Check one touch-review time against the set range and the rally ``@t:`` window.

    Every ``t`` in a touch-review sidecar is on the log's ``@t:`` / YouTube time
    base, so it is compared directly with ``@t:start-end``. The set's
    ``t_offset_s`` only maps those times onto a local video file
    (``t_local = t_youtube + t_offset_s``); it is never applied here.
    """
    if not _is_finite_number(t_val) or t_val < 0:
        warnings.append((f'rally {tag} {label} time must be a finite number >= 0', tag))
        return False
    times = rally_source.get('timestamps') or []
    if (
        len(times) == 1
        and times[0].get('end') is not None
        and _is_finite_number(times[0].get('start'))
        and _is_finite_number(times[0].get('end'))
    ):
        start, end = float(times[0]['start']), float(times[0]['end'])
        if (
            t_val < start - TOUCH_REVIEW_RALLY_PRE_SLACK_S
            or t_val > end + TOUCH_REVIEW_RALLY_POST_SLACK_S
        ):
            warnings.append(
                (
                    f'rally {tag} {label} time {t_val} is outside rally @t:{start}-{end} window',
                    tag,
                )
            )
            return False
    elif max_ts is not None and t_val > max_ts + TOUCH_REVIEW_SET_TAIL_SLACK_S:
        warnings.append(
            (f'rally {tag} {label} time {t_val} exceeds set video range (max @t: {max_ts})', tag)
        )
        return False
    return True


def _check_touch_review_marks(marks, field, rally_source, max_ts, tag, warnings, schema_version):
    """Validate an ``own_extra`` / ``rival`` list of ``{"t": <num>}`` marks (sorted).

    A ``skip`` key is meaningless on these marks: it only warns (the rally is kept
    when its time is valid).
    """
    if not isinstance(marks, list):
        warnings.append((f'rally {tag} {field} must be a list', tag))
        return False
    ok = True
    previous = None
    for idx, mark in enumerate(marks):
        label = f'{field}[{idx}]'
        if not isinstance(mark, dict):
            warnings.append((f'rally {tag} {label} must be an object', tag))
            ok = False
            continue
        if schema_version == 2:
            _check_touch_review_mark_metadata(mark, field, idx, tag, warnings)
        if 'skip' in mark:
            warnings.append(
                (f'rally {tag} {label} has unexpected skip (only own marks can skip)', tag)
            )
        t_val = mark.get('t')
        if not _check_touch_review_time(t_val, rally_source, max_ts, tag, label, warnings):
            ok = False
            continue
        if previous is not None and t_val < previous[1]:
            warnings.append(
                (
                    f'rally {tag} {field} times must be sorted non-decreasing '
                    f'({label}={t_val} < {field}[{previous[0]}]={previous[1]})',
                    tag,
                )
            )
            ok = False
        previous = (idx, t_val)
    return ok


def _check_touch_review_own(
    entry, tokens, status, rally_source, max_ts, tag, warnings, schema_version
):
    """Validate the positional ``own`` list against the rally's token snapshot."""
    own = entry.get('own')
    if not isinstance(own, list):
        warnings.append((f'rally {tag} own must be a list', tag))
        return False
    if len(own) != len(tokens):
        warnings.append(
            (
                f'rally {tag} own has {len(own)} entries but the rally has {len(tokens)} token(s)',
                tag,
            )
        )
        return False
    ok = True
    previous = None
    for idx, mark in enumerate(own):
        label = f'own[{idx}]'
        if not isinstance(mark, dict):
            warnings.append((f'rally {tag} {label} must be an object', tag))
            ok = False
            continue
        if schema_version == 2:
            _check_touch_review_mark_metadata(mark, 'own', idx, tag, warnings)
        if 't' not in mark:
            # Pending and skip marks must still carry an explicit "t": null.
            warnings.append((f'rally {tag} {label} is missing the t key', tag))
            ok = False
            continue
        t_val = mark['t']
        skip = mark.get('skip')
        if t_val is None:
            if skip is None:
                if status != 'partial':
                    warnings.append(
                        (f'rally {tag} {label} is pending but status is {status!r}', tag)
                    )
                    ok = False
            elif skip not in TOUCH_REVIEW_SKIPS:
                warnings.append((f'rally {tag} {label} has invalid skip {skip!r}', tag))
                ok = False
            continue
        if skip is not None:
            warnings.append((f'rally {tag} {label} cannot have both t and skip', tag))
            ok = False
        if not _check_touch_review_time(t_val, rally_source, max_ts, tag, label, warnings):
            ok = False
            continue
        if previous is not None and t_val < previous[1]:
            warnings.append(
                (
                    f'rally {tag} own times must be non-decreasing in token order '
                    f'({label}={t_val} < own[{previous[0]}]={previous[1]})',
                    tag,
                )
            )
            ok = False
        previous = (idx, t_val)
    return ok


def validate_touch_review_sidecar(replay, doc, expected_match_file=None):
    """Validate a ``.touch-review.json`` document against ``replay`` source sets (WARN only).

    Rally indices are checked against ``replay_set['source']['rallies']``, so pass-1
    and replay-ineligible sets validate too. A rally with a time, own-length,
    ordering, stale-token or status/pending problem is excluded from ``valid``; a
    forbidden key or a bad ``note`` only warns. Structurally valid ``partial``
    rallies stay in ``valid`` so a review can be resumed; scorers such as
    ``eval-touch-review`` use only ``complete`` rallies.

    Time base: every ``t`` (``own``, ``own_extra``, ``rival``) is on the log's
    ``@t:`` / YouTube time base. A set's ``t_offset_s`` maps it onto a local
    video file as ``t_local = t_youtube + t_offset_s`` (negative offsets allowed).

    Forbidden-field paths use ``$`` for the document, ``$.sN`` for a set and
    ``$.sN.rM`` for a rally.

    Args:
        replay (dict): ``parse_log(text)['replay']``.
        doc (dict): Parsed ``va-touch-review`` document.
        expected_match_file (str | None): Log stem the sidecar must name.

    Returns:
        tuple[dict[int, dict[int, dict]], list[tuple[str, str]]]:
            ``(valid_by_set_and_rally, warnings)`` where each warning is
            ``(message, token)`` with token ``''``, ``sN`` or ``sN-rM``.
    """
    warnings = []
    valid = {}
    if not isinstance(doc, dict):
        return valid, [('touch review sidecar must be a JSON object', '')]
    schema_version = doc.get('schema_version')
    if type(schema_version) is not int or (
        schema_version not in TOUCH_REVIEW_SUPPORTED_SCHEMA_VERSIONS
    ):
        return valid, [
            (
                f'unsupported touch review sidecar schema_version '
                f'{schema_version!r} (expected one of '
                f'{TOUCH_REVIEW_SUPPORTED_SCHEMA_VERSIONS})',
                '',
            )
        ]
    if doc.get('kind') != TOUCH_REVIEW_KIND:
        return valid, [
            (
                f'unexpected touch review sidecar kind {doc.get("kind")!r} '
                f'(expected {TOUCH_REVIEW_KIND!r})',
                '',
            )
        ]
    dataset = doc.get('dataset')
    if dataset is not None and (not isinstance(dataset, str) or not dataset.strip()):
        warnings.append(('touch review sidecar dataset must be a non-empty string', ''))
    match_file = doc.get('match_file')
    if not isinstance(match_file, str) or not match_file.strip():
        warnings.append(('touch review sidecar match_file must be a non-empty string', ''))
    elif expected_match_file is not None and match_file != expected_match_file:
        warnings.append(
            (
                f'touch review sidecar match_file {match_file!r} does not match '
                f'log stem {expected_match_file!r}',
                match_file,
            )
        )
    forbidden = _find_touch_review_forbidden_keys(doc, '$', skip=('sets',))
    if forbidden:
        warnings.append(
            (f'touch review sidecar contains forbidden field(s): {", ".join(forbidden)}', '')
        )
    sets = doc.get('sets')
    if not isinstance(sets, list):
        return valid, warnings + [('touch review sidecar must contain a sets list', '')]

    replay_by_num = {s['number']: s for s in replay.get('sets', ())}
    seen_sets = set()
    for set_entry in sets:
        if not isinstance(set_entry, dict):
            warnings.append(('touch review set entry must be an object', ''))
            continue
        set_index = set_entry.get('set_index')
        if type(set_index) is not int or set_index < 1:
            warnings.append((f'invalid set_index {set_index!r} in touch review sidecar', ''))
            continue
        set_tag = f's{set_index}'
        if set_index in seen_sets:
            warnings.append((f'duplicate set_index {set_index} in touch review sidecar', set_tag))
            continue
        seen_sets.add(set_index)

        replay_set = replay_by_num.get(set_index)
        if replay_set is None:
            warnings.append((f'set {set_index} not found in match log', set_tag))
            continue

        forbidden = _find_touch_review_forbidden_keys(set_entry, f'$.s{set_index}', ('rallies',))
        if forbidden:
            warnings.append(
                (f'set {set_index} contains forbidden field(s): {", ".join(forbidden)}', set_tag)
            )

        fps = set_entry.get('fps')
        if fps is not None and (not _is_finite_number(fps) or fps <= 0):
            warnings.append((f'set {set_index} fps must be a number > 0 or null', set_tag))

        if not _is_finite_number(set_entry.get('t_offset_s')):
            warnings.append((f'set {set_index} t_offset_s must be a finite number', set_tag))
            continue

        rallies = set_entry.get('rallies')
        if not isinstance(rallies, list):
            warnings.append((f'set {set_index} rallies must be a list', set_tag))
            continue

        source_rallies = (replay_set.get('source') or {}).get('rallies') or []
        ts_ends = []
        for sr in source_rallies:
            for ts in sr.get('timestamps') or []:
                end_v = ts.get('end') if ts.get('end') is not None else ts.get('start')
                if _is_finite_number(end_v) and end_v >= 0:
                    ts_ends.append(float(end_v))
        max_ts = max(ts_ends) if ts_ends else None

        seen_rallies = set()
        valid_set = {}
        for entry in rallies:
            if not isinstance(entry, dict):
                warnings.append(('touch review rally entry must be an object', set_tag))
                continue
            rally_index = entry.get('rally_index')
            if type(rally_index) is not int or rally_index < 1:
                warnings.append(
                    (f'invalid rally_index {rally_index!r} in set {set_index}', set_tag)
                )
                continue
            tag = f's{set_index}-r{rally_index}'
            if rally_index in seen_rallies:
                warnings.append((f'duplicate rally_index {rally_index} in set {set_index}', tag))
                continue
            seen_rallies.add(rally_index)
            if rally_index > len(source_rallies):
                warnings.append((f'rally {tag} not found in match log', tag))
                continue
            rally_source = source_rallies[rally_index - 1]

            rally_skip = ('own', 'own_extra', 'rival') if schema_version == 2 else ()
            forbidden = _find_touch_review_forbidden_keys(
                entry, f'$.s{set_index}.r{rally_index}', skip=rally_skip
            )
            if schema_version == 2:
                for field in ('own', 'own_extra', 'rival'):
                    marks = entry.get(field)
                    field_path = f'$.s{set_index}.r{rally_index}.{field}'
                    if isinstance(marks, list):
                        for idx, mark in enumerate(marks):
                            forbidden.extend(
                                _find_touch_review_forbidden_keys(
                                    mark,
                                    f'{field_path}[{idx}]',
                                    allow_keys=('source', 'contact_id'),
                                )
                            )
                    else:
                        forbidden.extend(_find_touch_review_forbidden_keys(marks, field_path))
            if forbidden:
                warnings.append(
                    (f'rally {tag} contains forbidden field(s): {", ".join(forbidden)}', tag)
                )

            note = entry.get('note')
            if note is not None and not isinstance(note, str):
                warnings.append((f'rally {tag} note must be a string or null', tag))

            tokens = entry.get('tokens')
            if not isinstance(tokens, list) or not all(isinstance(t, str) for t in tokens):
                warnings.append((f'rally {tag} tokens must be a list of strings', tag))
                continue
            if tokens != list(rally_source.get('tokens') or []):
                warnings.append((f'rally {tag} is stale: tokens differ from the match log', tag))
                continue

            status = entry.get('status')
            if status not in TOUCH_REVIEW_STATUSES:
                warnings.append((f'rally {tag} has invalid status {status!r}', tag))
                continue

            entry_ok = _check_touch_review_own(
                entry, tokens, status, rally_source, max_ts, tag, warnings, schema_version
            )
            for field in ('own_extra', 'rival'):
                if not _check_touch_review_marks(
                    entry.get(field),
                    field,
                    rally_source,
                    max_ts,
                    tag,
                    warnings,
                    schema_version,
                ):
                    entry_ok = False

            if entry_ok:
                valid_set[rally_index] = entry
        if valid_set:
            valid[set_index] = valid_set
    return valid, warnings


def touches_sidecar_path(txt_path):
    """Return the optional ``video/<stem>.touches.json`` path for a match log."""
    path = Path(txt_path)
    return path.parent.parent / 'video' / f'{path.stem}.touches.json'


def load_touches_sidecar(path):
    """Load and minimally validate a ``.touches.json`` sidecar file.

    Returns:
        tuple[dict | None, list[str]]: ``(document, warnings)``. On failure,
            ``document`` is ``None`` and ``warnings`` explains why.
    """
    try:
        raw_bytes = Path(path).read_bytes()
        data = json.loads(raw_bytes.decode('utf-8'))
    except (OSError, ValueError) as exc:
        return None, [f'could not read touches sidecar: {exc}']
    if not isinstance(data, dict):
        return None, ['touches sidecar must be a JSON object']
    if type(data.get('schema_version')) is not int or data['schema_version'] != (
        TOUCHES_SCHEMA_VERSION
    ):
        return None, [
            f'unsupported touches sidecar schema_version {data.get("schema_version")!r} '
            f'(expected {TOUCHES_SCHEMA_VERSION})'
        ]
    if data.get('kind') != TOUCHES_KIND:
        return None, [
            f'unexpected touches sidecar kind {data.get("kind")!r} (expected {TOUCHES_KIND!r})'
        ]
    if not isinstance(data.get('sets'), list):
        return None, ['touches sidecar must contain a sets list']
    warnings = []
    if len(raw_bytes) > TOUCHES_MAX_BYTES:
        warnings.append(
            f'touches sidecar exceeds {TOUCHES_MAX_BYTES // 1024} KB size budget '
            f'({len(raw_bytes)} bytes)'
        )
    return data, warnings


def validate_and_align_touches(replay, touches_doc):
    """Validate a ``.touches.json`` document against ``replay`` and align valid rallies.

    Overlap touches (``t < prev_rally.end`` or ``t > rally.end``) inside the
    sidecar's ``run_window`` are kept with a warning and clamped at reveal time.
    Invalid or token-mismatched rallies emit a warning and fall back to rally end.

    Returns:
        tuple[dict[int, dict[int, list[float]]], list[tuple[str, str]]]:
            ``(aligned_by_set_and_rally, warnings)`` where each warning is
            ``(message, token)``.
    """
    warnings = []
    aligned = {}
    if not isinstance(touches_doc, dict):
        return aligned, [('touches sidecar must be a JSON object', '')]
    if type(touches_doc.get('schema_version')) is not int or (
        touches_doc['schema_version'] != TOUCHES_SCHEMA_VERSION
    ):
        return aligned, [
            (
                f'unsupported touches sidecar schema_version {touches_doc.get("schema_version")!r} '
                f'(expected {TOUCHES_SCHEMA_VERSION})',
                '',
            )
        ]
    if touches_doc.get('kind') != TOUCHES_KIND:
        return aligned, [
            (
                f'unexpected touches sidecar kind {touches_doc.get("kind")!r} '
                f'(expected {TOUCHES_KIND!r})',
                '',
            )
        ]
    sets = touches_doc.get('sets')
    if not isinstance(sets, list):
        return aligned, [('touches sidecar must contain a sets list', '')]

    replay_by_num = {s['number']: s for s in replay.get('sets', ())}
    seen_sets = set()
    for set_entry in sets:
        if not isinstance(set_entry, dict):
            warnings.append(('touches set entry must be an object', ''))
            continue
        set_index = set_entry.get('set_index')
        if type(set_index) is not int or set_index < 1:
            warnings.append((f'invalid set_index {set_index!r} in touches sidecar', ''))
            continue
        if set_index in seen_sets:
            warnings.append(
                (f'duplicate set_index {set_index} in touches sidecar', f's{set_index}')
            )
            continue
        seen_sets.add(set_index)
        rallies = set_entry.get('rallies')
        if not isinstance(rallies, list):
            warnings.append((f'set {set_index} rallies must be a list', f's{set_index}'))
            continue
        replay_set = replay_by_num.get(set_index)
        if replay_set is None:
            warnings.append((f'set {set_index} not found in match log', f's{set_index}'))
            continue
        if not replay_set['eligible']:
            if rallies:
                warnings.append(
                    (f'set {set_index} is not replay-eligible; touches ignored', f's{set_index}')
                )
            continue

        set_rallies = replay_set['rallies']
        rally_map = {r['number']: (i, r) for i, r in enumerate(set_rallies)}
        seen_rallies = set()
        aligned_set = {}
        for entry in rallies:
            if not isinstance(entry, dict):
                warnings.append(('touches rally entry must be an object', f's{set_index}'))
                continue
            rally_index = entry.get('rally_index')
            if type(rally_index) is not int or rally_index < 1:
                warnings.append(
                    (f'invalid rally_index {rally_index!r} in set {set_index}', f's{set_index}')
                )
                continue
            tag = f's{set_index}-r{rally_index}'
            if rally_index in seen_rallies:
                warnings.append((f'duplicate rally_index {rally_index} in set {set_index}', tag))
                continue
            seen_rallies.add(rally_index)
            match = rally_map.get(rally_index)
            if match is None:
                warnings.append((f'rally {tag} not found in match log', tag))
                continue
            idx, rally = match
            tokens = entry.get('tokens')
            if not isinstance(tokens, list) or not all(isinstance(tok, str) for tok in tokens):
                warnings.append((f'rally {tag} tokens must be a list of strings', tag))
                continue
            if not tokens:
                warnings.append(
                    (f'rally {tag} has empty tokens list; falling back to rally end', tag)
                )
                continue
            if tokens != rally['tokens']:
                warnings.append(
                    (f'rally {tag} tokens do not match log; falling back to rally end', tag)
                )
                continue
            raw_times = entry.get('t')
            if not isinstance(raw_times, list) or len(raw_times) != len(tokens):
                warnings.append((f'rally {tag} times must match tokens length', tag))
                continue
            if not all(_is_finite_number(tv) and tv >= 0 for tv in raw_times):
                warnings.append((f'rally {tag} contains invalid or negative touch times', tag))
                continue
            times = [float(tv) for tv in raw_times]
            if any(times[k] < times[k - 1] for k in range(1, len(times))):
                warnings.append((f'rally {tag} touch times are not non-decreasing', tag))
                continue

            prev_end = set_rallies[idx - 1]['end'] if idx > 0 else 0.0
            run_window = entry.get('run_window')
            if run_window is not None:
                if (
                    not isinstance(run_window, list)
                    or len(run_window) != 2
                    or not all(_is_finite_number(v) for v in run_window)
                    or run_window[0] > run_window[1]
                ):
                    warnings.append((f'rally {tag} has malformed run_window', tag))
                    continue
                lo, hi = float(run_window[0]), float(run_window[1])
                if any(tv < lo - 1e-6 or tv > hi + 1e-6 for tv in times):
                    warnings.append(
                        (
                            f'rally {tag} touch time outside run_window [{lo}, {hi}]; '
                            'falling back to rally end',
                            tag,
                        )
                    )
                    continue
            else:
                lo, hi = prev_end, rally['end'] + TOUCH_FALLBACK_TAIL_S
                if any(tv < lo - 1e-6 or tv > hi + 1e-6 for tv in times):
                    warnings.append(
                        (
                            f'rally {tag} touch time outside fallback window [{lo}, {hi}]; '
                            'falling back to rally end',
                            tag,
                        )
                    )
                    continue

            if any(tv < prev_end - 1e-6 or tv > rally['end'] + 1e-6 for tv in times):
                warnings.append(
                    (
                        f'rally {tag} touch time overlaps adjacent rally window; '
                        'clamped at display time',
                        tag,
                    )
                )
            aligned_set[rally_index] = times
        if aligned_set:
            aligned[set_index] = aligned_set
    return aligned, warnings


def apply_touches_to_replay(replay, touches_doc, positions=None, delay_s=TOUCH_REVEAL_DELAY_S):
    """Attach optional per-rally ``touch_events`` to eligible sets in ``replay``.

    Keeps rally-end ``snapshots`` untouched (score, outcome chips and longest
    rally remain rally-end only). Sets with no matched touch events are left
    without a ``touch_events`` key so no-sidecar payloads stay unchanged.

    Returns:
        list[tuple[str, str]]: Alignment warnings ``(message, token)``.
    """
    positions = positions or {}
    aligned, warnings = validate_and_align_touches(replay, touches_doc)
    for replay_set in replay.get('sets', ()):
        if not replay_set['eligible']:
            continue
        aligned_set = aligned.get(replay_set['number'])
        if not aligned_set:
            continue
        rallies = replay_set['rallies']
        roles = (replay_set.get('source') or {}).get('roles') or {}
        team = _new_stats()
        players = {
            _RE_ANY.match(token).group(1): _new_stats()
            for rally in rallies
            for token in rally['tokens']
            if _RE_ANY.match(token).group(1)
        }

        def player_rating(num, stats, roles=roles):
            block = {
                'touches': stats['total'],
                'sets': stats['actions']['E']['tot'],
                'role': roles.get(num),
            }
            return calculate_player_rating(
                {**stats, 'role_blocks': [block]}, positions.get(num, 'U')
            )

        per_rally_events = []
        has_any_event = False
        for idx, rally in enumerate(rallies):
            prev_end = rallies[idx - 1]['end'] if idx > 0 else 0.0
            base_players = {row['number']: row for row in replay_set['snapshots'][idx]['players']}
            times = aligned_set.get(rally['number'])
            if times is None:
                for token in rally['tokens']:
                    num, action, grade = _RE_ANY.match(token).groups()
                    _record(team, action, grade)
                    if num:
                        _record(players[num], action, grade)
                _record_assists(rally['tokens'], players, team)
                per_rally_events.append([])
                continue

            events = []
            for k, (token, touch_t) in enumerate(zip(rally['tokens'], times, strict=True)):
                num, action, grade = _RE_ANY.match(token).groups()
                _record(team, action, grade)
                if num:
                    _record(players[num], action, grade)
                if k > 0:
                    _record_assists([rally['tokens'][k - 1], token], players, team)
                reveal_t = min(max(round(touch_t + delay_s, 3), prev_end), rally['end'])
                if reveal_t >= rally['end']:
                    continue
                team_counts = _replay_counts(team, calculate_rating(team))
                changed_players = []
                for pnum, stats in sorted(players.items(), key=lambda item: int(item[0])):
                    row = {'number': pnum, **_replay_counts(stats, player_rating(pnum, stats))}
                    if row != base_players[pnum]:
                        changed_players.append(row)
                event = {'t': reveal_t, 'team': team_counts, 'players': changed_players}
                if events and events[-1]['t'] == reveal_t:
                    events[-1] = event
                else:
                    events.append(event)
            if events:
                has_any_event = True
            per_rally_events.append(events)
        if has_any_event:
            replay_set['touch_events'] = per_rally_events
    return warnings


def parse_log(log_string, positions=None):
    """Parse a raw match log string and return structured statistics for all players and the team.

    Each non-empty line in the log represents one rally. Tokens within a line are
    space-separated and follow one of these formats:
        - Player token:  '<number><action><grade>'  e.g. '7S#', '10A+'.
        - Team token:    '<action><grade>'           e.g. 'S#', 'R-' (no player number).
        - Set separator: '---'                       skipped silently.
        - YouTube link:  '@youtube: <url>'           URL stored if it is a valid
                                                     youtube.com or youtu.be address.
        - Set score:     '@set: V-R'                 e.g. '@set: 25-18'. Team score
                                                     first, rival score second.
        - Match date:    '@date: YYYY-MM-DD'         Optional, match-level. The
                                                     first valid ISO date wins;
                                                     malformed dates are dropped.
        - Set role:      '@role: <num>=<POS>[, ...]' Optional role override for
                                                     its '---' block only; the
                                                     first valid entry per player
                                                     wins; malformed lines are
                                                     dropped. Never a rally.
        - Rally outcome: '@won' / '@lost' / '@won:re' / '@won:se'  (inline,
                                                     trailing, case-insensitive).
                                                     Consumed as the rally's
                                                     outcome, not a played token.
                                                     A line consisting solely of
                                                     an outcome token is a valid
                                                     "touchless" rally.
        - Rally timestamp: '@t:<start>[-<end>]'      Optional, per-rally video
                                                     time in seconds (int or
                                                     decimal) into that set's
                                                     video, e.g. '@t:3-9' or
                                                     '@t:12'. Consumed as rally
                                                     timing, not a played token;
                                                     absence is never an error.
    Tokens that match neither the player nor team pattern are silently ignored.
    Player tokens are recorded in both the individual player's stats and the team stats.
    Team-only tokens are recorded only in team stats.

    Args:
        log_string (str): Full text content of a .txt match log file.
        positions (dict | None): Roster player number -> position code, used
            only for replay snapshot player ratings.

    Returns:
        dict with the following keys:
            'players' (dict): Maps player number strings (e.g. '7') to their
                individual statistics dictionaries (see _new_stats()), including
                per-block 'role_blocks' and setter 'assists'.
            'team' (dict): Aggregated statistics dictionary for the whole team,
                including both player-tagged tokens and bare team tokens.
            'rallies' (list[list[str]]): Ordered list of rallies; each rally is
                a list of valid token strings in the order they appeared on that line.
                Rallies with no valid tokens are omitted, unless the line carried
                an outcome token (a "touchless" rally, e.g. a standalone '@won:se'),
                in which case an empty token list is kept so its outcome is aligned.
            'rally_outcomes' (list[dict]): One entry per rally in 'rallies' (same
                order/length), each {'result': 'won'|'lost'|None, 'cause':
                're'|'se'|None}. 'result' is None when the rally carried no
                explicit outcome token (heuristic-fallback marker). 'se' implies
                a gifted serve-error point and is a subset of 're'.
            'rally_timestamps' (list): One entry per rally in 'rallies' (same
                order/length): {'start': float, 'end': float|None} in seconds
                when the rally carried an '@t:' token, else None. A rally that
                carried only a timestamp (no plays or outcome) is retained so
                its timing stays aligned (a pre-analysis segment).
            'points' (dict): Team-level earned/gifted point summary derived from
                the explicit outcomes: 'won', 'won_kill', 'won_rival_error',
                'won_serve_error', 'lost'.
            'youtube_urls' (list[str]): Validated YouTube URLs found in
                '@youtube:' lines, in the order they appear in the file.
            'set_scores' (list[tuple[int, int]]): List of (team, rival) score
                tuples, one per '@set:' line, in file order. Empty list if none.
            'match_date' (str | None): The match play date as an ISO
                'YYYY-MM-DD' string from the first valid '@date:' line, or None
                when absent or malformed. Distinct from the report build date.
            'replay' (dict): Additive ordered source-set model, exclusion
                diagnostics, certified timelines and completed-prefix snapshots.
                Stricter replay eligibility does not change legacy outputs.
    """
    lines = log_string.strip().splitlines()
    rallies = []
    rally_outcomes = []
    rally_timestamps = []
    players = {}
    youtube_urls = []
    set_scores = []
    match_date = None
    team = _new_stats()
    replay_sets = []
    replay_set = _new_replay_set()
    block_counts = {}  # player -> [touches, sets] in the current block

    def close_block():
        for num, (touches, sets) in block_counts.items():
            players[num]['role_blocks'].append(
                {'touches': touches, 'sets': sets, 'role': replay_set['roles'].get(num)}
            )
        block_counts.clear()
        if _replay_set_has_content(replay_set):
            replay_sets.append(replay_set)

    for line in lines:
        trimmed = line.strip()
        if trimmed == '---':
            close_block()
            replay_set = _new_replay_set()
            continue
        if not trimmed:
            continue
        if trimmed.lower().startswith('@role:'):
            for num, pos in _parse_role_line(trimmed) or []:
                replay_set['roles'].setdefault(num, pos)
            continue
        if trimmed.lower().startswith('@youtube:'):
            url = trimmed[9:].strip()
            replay_set['videos'].append(url)
            if _RE_YT.match(url):
                youtube_urls.append(url)
            continue
        if trimmed.lower().startswith('@date:'):
            # First valid date wins; malformed dates are dropped, not rallies.
            if match_date is None:
                iso = _parse_date_token(trimmed)
                if iso is not None:
                    match_date = iso
            continue
        if trimmed.lower().startswith('@start:'):
            m_start = _RE_START.match(trimmed)
            if m_start:
                replay_set['starts'].append([int(m_start[1]), int(m_start[2])])
                if replay_set['rallies']:
                    replay_set['diagnostics'].append(
                        'El marcador inicial debe aparecer antes de la primera jugada.'
                    )
            else:
                replay_set['diagnostics'].append('Formato de @start: no válido; usa @start: V-R.')
            continue
        m_set = _RE_SET.match(trimmed)
        if m_set:
            set_scores.append((int(m_set.group(1)), int(m_set.group(2))))
            replay_set['scores'].append([int(m_set.group(1)), int(m_set.group(2))])
            continue

        tokens = trimmed.split()
        rally_tokens = []
        outcome = {'result': None, 'cause': None}
        outcome_seen = False
        timestamp = None
        ts_seen = False
        replay_tokens = []
        replay_outcomes = []
        replay_times = []
        replay_comment = False

        for token in tokens:
            if token.startswith('#'):
                replay_comment = True
            replay_content = not replay_comment
            parsed_ts = _parse_timestamp_token(token)
            if parsed_ts is not None:
                if replay_content:
                    replay_times.append(parsed_ts)
                # First timestamp token wins; duplicates on the line are ignored.
                if not ts_seen:
                    timestamp = parsed_ts
                    ts_seen = True
                continue
            parsed_outcome = _parse_outcome_token(token)
            if parsed_outcome is not None:
                if replay_content:
                    replay_outcomes.append(parsed_outcome)
                # First outcome token wins; duplicates on the same line are ignored.
                if not outcome_seen:
                    outcome = parsed_outcome
                    outcome_seen = True
                continue
            m = _RE_PLAYER.match(token)
            if m:
                num, action, grade = m.group(1), m.group(2), m.group(3)
                if num not in players:
                    players[num] = _new_stats()
                _record(players[num], action, grade)
                _record(team, action, grade)
                counts = block_counts.setdefault(num, [0, 0])
                counts[0] += 1
                counts[1] += action == 'E'
                rally_tokens.append(token)
                if replay_content:
                    replay_tokens.append(token)
            else:
                m = _RE_TEAM.match(token)
                if m:
                    action, grade = m.group(1), m.group(2)
                    _record(team, action, grade)
                    rally_tokens.append(token)
                    if replay_content:
                        replay_tokens.append(token)
                elif replay_content:
                    replay_set['diagnostics'].append(
                        f'Contenido no reconocido: {token}. No se puede confirmar el registro completo.'
                    )

        _record_assists(rally_tokens, players, team)

        if replay_tokens or replay_outcomes or replay_times:
            replay_set['rallies'].append(
                {
                    'tokens': replay_tokens,
                    'outcomes': replay_outcomes,
                    'timestamps': replay_times,
                }
            )

        # Keep the rally when it has playable tokens OR carried an explicit
        # outcome (a touchless rally, e.g. an opponent serve fault '@won:se') OR
        # only a timestamp (a pre-analysis segment to be tagged later, Phase 4).
        if rally_tokens or outcome_seen or ts_seen:
            rallies.append(rally_tokens)
            rally_outcomes.append(outcome)
            rally_timestamps.append(timestamp)

    close_block()
    points = calculate_earned_points(rally_outcomes)
    return {
        'players': players,
        'team': team,
        'rallies': rallies,
        'rally_outcomes': rally_outcomes,
        'rally_timestamps': rally_timestamps,
        'points': points,
        'youtube_urls': youtube_urls,
        'set_scores': set_scores,
        'match_date': match_date,
        'replay': build_replay(replay_sets, positions or {}),
    }


def _new_replay_set():
    """Return an empty source block; exact separators alone delimit blocks."""
    return {
        'rallies': [],
        'videos': [],
        'scores': [],
        'starts': [],
        'diagnostics': [],
        'roles': {},
    }


def _replay_set_has_content(replay_set):
    """Return True when a block holds anything but '@role:' overrides."""
    return any(value for key, value in replay_set.items() if key != 'roles')


def youtube_video_id(url):
    """Return a supported YouTube URL's strict video ID, or None.

    Args:
        url (str): A source video URL.

    Returns:
        str | None: An eleven-character ID, never an arbitrary URL.
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('https', 'http') or parsed.username or parsed.password:
            return None
        if parsed.netloc.lower() in ('youtu.be', 'www.youtu.be'):
            video_id = parsed.path.removeprefix('/')
        elif parsed.netloc.lower() in ('youtube.com', 'www.youtube.com'):
            if parsed.path == '/watch':
                values = parse_qs(parsed.query).get('v', [])
                video_id = values[0] if len(values) == 1 else ''
            elif parsed.path.startswith(('/embed/', '/shorts/')):
                video_id = parsed.path.split('/')[-1]
            else:
                return None
        else:
            return None
        return video_id if re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id) else None
    except ValueError:
        return None


def _replay_counts(stats, rating):
    """Return detached JSON-compatible counts using the existing formulas."""
    return {
        'touches': stats['total'],
        'aces': stats['grade_count']['#']['S'],
        'kills': stats['grade_count']['#']['A'],
        'blocks': stats['grade_count']['#']['B'],
        'points': sum(stats['grade_count']['#'][action] for action in ('S', 'A', 'B')),
        'errors': stats['grades']['-'],
        'attack_efficiency': calculate_efficiency(stats)['attack_eff'],
        'rating': rating if stats['total'] else None,
    }


def _replay_snapshots(rallies, start_score, roles=None, positions=None):
    """Build zero and completed-prefix snapshots without mutating shared stats.

    Player rows use calculate_player_rating() over a single block carrying the
    set's '@role:' override; the team row keeps calculate_rating().
    """
    roles = roles or {}
    positions = positions or {}
    team = _new_stats()
    players = {
        _RE_ANY.match(token).group(1): _new_stats()
        for rally in rallies
        for token in rally['tokens']
        if _RE_ANY.match(token).group(1)
    }
    score = list(start_score)
    longest = None

    def player_rating(num, stats):
        block = {
            'touches': stats['total'],
            'sets': stats['actions']['E']['tot'],
            'role': roles.get(num),
        }
        return calculate_player_rating({**stats, 'role_blocks': [block]}, positions.get(num, 'U'))

    def snapshot():
        return {
            'score': list(score),
            'team': _replay_counts(team, calculate_rating(team)),
            'players': [
                {'number': num, **_replay_counts(stats, player_rating(num, stats))}
                for num, stats in sorted(players.items(), key=lambda item: int(item[0]))
            ],
            'longest': dict(longest) if longest is not None else None,
        }

    snapshots = [snapshot()]
    for rally in rallies:
        for token in rally['tokens']:
            num, action, grade = _RE_ANY.match(token).groups()
            _record(team, action, grade)
            if num:
                _record(players[num], action, grade)
        _record_assists(rally['tokens'], players, team)
        score[0 if rally['outcome']['result'] == 'won' else 1] += 1
        duration = rally['end'] - rally['start']
        if longest is None or duration > longest['duration']:
            longest = {'id': rally['id'], 'start': rally['start'], 'duration': duration}
        snapshots.append(snapshot())
    return snapshots


def build_replay(source_sets, positions=None):
    """Certify source blocks and produce per-set replay payloads and diagnostics.

    Args:
        source_sets (list[dict]): Ordered blocks retained by the normal parser.
        positions (dict | None): Roster player number -> position code for
            snapshot player ratings.

    Returns:
        dict: All source sets (including exclusions), with eligible timelines
            and deterministic snapshots. No outcome or timing is inferred.
    """
    sets = []
    for number, source in enumerate(source_sets, 1):
        reasons = list(source['diagnostics'])
        videos = source['videos']
        video_id = youtube_video_id(videos[0]) if len(videos) == 1 else None
        if not video_id:
            reasons.append('Se requiere una única URL de YouTube válida con ID de 11 caracteres.')
        scores = source['scores']
        starts = source['starts']
        start_score = starts[0] if starts else [0, 0]
        if len(starts) > 1:
            reasons.append('Hay más de un marcador inicial en el set.')
        if scores and any(
            start > final for start, final in zip(start_score, scores[0], strict=True)
        ):
            reasons.append('El marcador inicial supera el marcador final del set.')
        if scores and any(score != scores[0] for score in scores):
            reasons.append('Hay marcadores finales contradictorios en el set.')
        if not source['rallies']:
            reasons.append('El set no contiene jugadas registradas.')
        rallies = []
        previous_end = None
        for index, rally in enumerate(source['rallies'], 1):
            prefix = f'Jugada {index}: '
            outcomes = rally['outcomes']
            times = rally['timestamps']
            if len(outcomes) != 1:
                reasons.append(prefix + 'se requiere exactamente un resultado explícito.')
            if not rally['tokens'] and outcomes != [{'result': 'won', 'cause': 'se'}]:
                reasons.append(prefix + 'faltan toques calificados; podría ser solo segmentación.')
            valid_time = (
                len(times) == 1
                and times[0]['end'] is not None
                and math.isfinite(times[0]['start'])
                and math.isfinite(times[0]['end'])
                and 0 <= times[0]['start'] <= times[0]['end']
            )
            if not valid_time:
                reasons.append(
                    prefix + 'se requiere un intervalo finito completo con 0 ≤ inicio ≤ fin.'
                )
            else:
                start, end = times[0]['start'], times[0]['end']
                if previous_end is not None and previous_end > start:
                    reasons.append(prefix + 'el intervalo se superpone o retrocede en el video.')
                previous_end = end
                if len(outcomes) == 1:
                    rallies.append(
                        {
                            'id': f's{number}-r{index}',
                            'number': index,
                            'start': start,
                            'end': end,
                            'tokens': rally['tokens'],
                            'outcome': outcomes[0],
                        }
                    )
        if scores and all(len(r['outcomes']) == 1 for r in source['rallies']):
            actual = [
                sum(r['outcomes'][0]['result'] == result for r in source['rallies'])
                for result in ('won', 'lost')
            ]
            recorded = actual
            actual = [start + count for start, count in zip(start_score, recorded, strict=True)]
            if actual != scores[0]:
                reasons.append('Los resultados de las jugadas no coinciden con el marcador final.')
                missing = [final - count for final, count in zip(scores[0], recorded, strict=True)]
                if all(count >= 0 for count in missing):
                    won, lost = missing
                    reasons.append(
                        f'Faltan {won} ganados y {lost} perdidos; si la grabación empezó tarde, '
                        f'agrega `@start: {won}-{lost}`.'
                    )
        eligible = not reasons
        sets.append(
            {
                'id': f's{number}',
                'number': number,
                'video_id': video_id,
                'final_score': scores[0] if scores else None,
                'start_score': list(start_score),
                'reconciled': bool(scores) and eligible,
                'diagnostics': list(dict.fromkeys(reasons)),
                'eligible': eligible,
                'rallies': rallies if eligible else [],
                'snapshots': (
                    _replay_snapshots(rallies, start_score, source.get('roles'), positions)
                    if eligible
                    else []
                ),
                'source': source,
            }
        )
    return {'sets': sets}


# ---------------------------------------------------------------------------
# Calculations
# ---------------------------------------------------------------------------


def calculate_rating(data):
    """Compute the team rating from its plain touch average on a fixed 1–10 scale.

    Every touch uses PLAYER_GRADE_VALUES, without role weights or shrinkage:

        raw = Σ_action Σ_grade (grade_count[grade][action]
                                * PLAYER_GRADE_VALUES[action][grade]) / total
        rating = round(clamp(RATING_CENTER + (raw - TEAM_RATING_RAW_MEAN)
                             * TEAM_RATING_SCALE, 1.0, 10.0), 1)

    The frozen team scale maps its average raw score to RATING_CENTER (7.0).

    Args:
        data (dict): A statistics dictionary with at minimum:
            'total' (int): Total number of recorded actions.
            'grade_count' (dict): Cross-tab of grade -> action -> count, as
                produced by _new_stats()/_record() or _row_to_stats().
            Not mutated.

    Returns:
        float: Rounded performance rating in the inclusive range [1.0, 10.0].
            Returns 0.0 if 'total' is 0 (no recorded actions).
    """
    total = data['total']
    if total == 0:
        return 0.0
    grade_count = data['grade_count']
    raw = (
        sum(
            grade_count[grade][action] * PLAYER_GRADE_VALUES[action][grade]
            for action in ACTIONS
            for grade in GRADES
        )
        / total
    )
    return round(
        _clamp(RATING_CENTER + (raw - TEAM_RATING_RAW_MEAN) * TEAM_RATING_SCALE, 1.0, 10.0), 1
    )


def _clamp(value, low, high):
    """Return ``value`` limited to the inclusive range [low, high]."""
    return max(low, min(high, value))


def calculate_player_rating(data, position='U'):
    """Compute a player's role-weighted 1-10 match rating.

    Each '---' block in which the player touched the ball resolves a setter
    factor alpha and a base role: an explicit '@role:' override wins ('S' means
    alpha = 1, any other code alpha = 0 with that base); otherwise alpha is
    inferred from the block's set share between SETTER_SHARE_LOW and
    SETTER_SHARE_HIGH, with the roster ``position`` as base ('S' -> 'U').
    Blocks are touch-weighted into one action mix. Per-action scores use the
    match totals with PLAYER_GRADE_VALUES and RATING_SHRINK pseudo-touches; a
    setter assist term (ASSIST_WEIGHT x alpha) values the attacks after her
    sets. The raw score maps linearly onto a fixed scale centered at
    RATING_CENTER. The team rating stays calculate_rating().

    Args:
        data (dict): A player stats dict with 'total', 'actions' and
            'grade_count'; optional 'assists' (missing = zeros) and
            'role_blocks' (missing or empty = one inferred block). Not mutated.
        position (str): Roster position code; unknown codes act as 'U'.

    Returns:
        float: Rating in [1.0, 10.0] rounded to one decimal, or 0.0 when the
            player has no touches.
    """
    total = data['total']
    if total == 0:
        return 0.0
    grade_count = data['grade_count']
    blocks = [b for b in data.get('role_blocks') or [] if b['touches'] > 0] or [
        {'touches': total, 'sets': data['actions']['E']['tot'], 'role': None}
    ]
    span = SETTER_SHARE_HIGH - SETTER_SHARE_LOW
    block_touches = sum(b['touches'] for b in blocks)
    alpha = 0.0
    weights = dict.fromkeys(ACTIONS, 0.0)
    for block in blocks:
        role = block['role']
        if role:
            block_alpha = 1.0 if role == 'S' else 0.0
            base = role if role in ROLE_ACTION_WEIGHTS and role != 'S' else 'U'
        else:
            share = block['sets'] / block['touches']
            block_alpha = _clamp((share - SETTER_SHARE_LOW) / span, 0.0, 1.0)
            base = position if position in ROLE_ACTION_WEIGHTS and position != 'S' else 'U'
        fraction = block['touches'] / block_touches
        alpha += fraction * block_alpha
        for action in ACTIONS:
            weights[action] += fraction * (
                block_alpha * ROLE_ACTION_WEIGHTS['S'][action]
                + (1 - block_alpha) * ROLE_ACTION_WEIGHTS[base][action]
            )

    tots = {a: data['actions'][a]['tot'] for a in ACTIONS}
    if not any(tots[a] > 0 and weights[a] > 0 for a in ACTIONS):
        weights = ROLE_ACTION_WEIGHTS['U']

    num = den = 0.0
    for action in ACTIONS:
        n = tots[action]
        if n == 0 or weights[action] <= 0:
            continue
        value = sum(grade_count[g][action] * PLAYER_GRADE_VALUES[action][g] for g in GRADES)
        num += weights[action] * value / (n + RATING_SHRINK)
        den += weights[action]

    assists = data.get('assists') or dict.fromkeys(GRADES, 0)
    n_ast = sum(assists.values())
    if alpha > 0 and n_ast > 0:
        value = sum(assists[g] * PLAYER_GRADE_VALUES['A'][g] for g in GRADES)
        num += alpha * ASSIST_WEIGHT * value / (n_ast + RATING_SHRINK)
        den += alpha * ASSIST_WEIGHT

    raw = num / den
    return round(_clamp(RATING_CENTER + (raw - RATING_RAW_MEAN) * RATING_SCALE, 1.0, 10.0), 1)


def calculate_action_stats(data):
    """Compute the positive percentage and 1-10 grade ("Nota") for every action.

    Every action uses the same fixed grade anchors, shrunk toward the neutral
    midpoint by ACTION_NOTA_SHRINK pseudo-attempts valued 0, except blocking
    (B), whose infrequent touches use their plain average (shrink = 0):

        avg = Σ_grade grade_count[grade][action]
                      * ACTION_NOTA_GRADE_VALUES[grade] / (tot + shrink)
        rating = round(clamp(ACTION_NOTA_BASE + ACTION_NOTA_SPAN * avg, 1.0, 10.0), 1)

    The Nota measures quality per touch: a single touch scores # 7.0, + 6.4,
    ! 5.7, - 5.0, and repeating one grade approaches its limit (10.0 / 7.6 /
    4.8 / 2.0) without exceeding it. Blocks reach those anchors immediately.
    Position plays no part, and 'good' and 'pos_pct' stay unshrunk.

    Args:
        data (dict): A stats dict with 'actions' and 'grade_count' keys (from
            parse_log, _row_to_stats, or a season aggregate).

    Returns:
        dict: Keyed by action letter in ACTIONS order, each value being {
            'tot'     (int): Attempts of the action.
            'good'    (int): Attempts graded '#' or '+'.
            'pos_pct' (float|None): good / tot in [0, 1]; None if tot == 0.
            'rating'  (float|None): 1-10 grade; None if tot == 0.
        }
    """
    actions = data['actions']
    gc = data['grade_count']
    result = {}
    for action in ACTIONS:
        tot = actions[action]['tot']
        good = actions[action]['good']
        if tot:
            value = sum(gc[grade][action] * ACTION_NOTA_GRADE_VALUES[grade] for grade in GRADES)
            shrink = 0 if action == 'B' else ACTION_NOTA_SHRINK
            avg = value / (tot + shrink)
            pos_pct = good / tot
            rating = round(_clamp(ACTION_NOTA_BASE + ACTION_NOTA_SPAN * avg, 1.0, 10.0), 1)
        else:
            pos_pct = None
            rating = None
        result[action] = {'tot': tot, 'good': good, 'pos_pct': pos_pct, 'rating': rating}
    return result


def calculate_efficiency(data):
    """Compute standard per-skill efficiency metrics from a stats dictionary.

    Uses only counts already present in a stats dict (from parse_log,
    _row_to_stats, or a season aggregate). Each ratio metric is None when its
    action has zero attempts, so callers can render an em dash.

    Note: 'attack_eff' uses the current kill definition (an A# attack). Until
    Phase 2 (grade integrity) separates execution from outcome, A# can include
    points won on rival errors, so attack efficiency is slightly optimistic.

    Args:
        data (dict): A stats dict with 'actions' and 'grade_count' keys.

    Returns:
        dict: {
            'attack_eff'    (float|None): (A# - A-) / A_tot, range [-1, 1].
            'reception_pos' (float|None): (R# + R+) / R_tot, range [0, 1].
            'serve_ace_pct' (float|None): S# / S_tot.
            'serve_err_pct' (float|None): S- / S_tot.
            'set_pos'       (float|None): (E# + E+) / E_tot.
            'block_kills'   (int): count of B# (stuff blocks).
        }
    """
    actions = data['actions']
    gc = data['grade_count']
    a_tot = actions['A']['tot']
    r_tot = actions['R']['tot']
    s_tot = actions['S']['tot']
    e_tot = actions['E']['tot']
    return {
        'attack_eff': ((gc['#']['A'] - gc['-']['A']) / a_tot) if a_tot else None,
        'reception_pos': (actions['R']['good'] / r_tot) if r_tot else None,
        'serve_ace_pct': (gc['#']['S'] / s_tot) if s_tot else None,
        'serve_err_pct': (gc['-']['S'] / s_tot) if s_tot else None,
        'set_pos': (actions['E']['good'] / e_tot) if e_tot else None,
        'block_kills': gc['#']['B'],
    }


def calculate_phase_stats(rallies, rally_outcomes=None):
    """Compute kill-percentage statistics broken down by the three main game phases.

    Iterates through every rally token-by-token, tracking state to identify
    complete attack sequences. A phase is entered when its trigger action occurs
    and ends (with or without a kill) when an Attack token is seen:
        - 'so_good': Triggered by a good Reception (R# or R+). Represents
          Side-Out play after a quality pass.
        - 'so_bad': Triggered by a poor Reception (R!). Represents Side-Out
          play after a below-average pass.
        - 'trans': Triggered by any Defense (D). Represents Transition play
          (counter-attack) after digging an opponent's attack.

    A kill is counted when the sequence trigger → Set (E) → Attack-perfect (A#)
    is completed without interruption. Any action other than E or A after the
    trigger resets the phase state without counting a kill.

    When explicit rally outcomes are supplied (Phase 2), a terminal A# in a
    rally that was explicitly lost (@lost) is NOT counted as a kill. Rallies
    with no explicit outcome (heuristic fallback) behave exactly as before, so
    token-less logs are unaffected.

    Args:
        rallies (list[list[str]]): Output of parse_log()['rallies']. Each
            element is a list of token strings representing one rally.
        rally_outcomes (list[dict] | None): Optional per-rally explicit outcomes
            from parse_log()['rally_outcomes'], aligned to `rallies`. When None,
            the legacy behaviour (count every completed A#) is used.

    Returns:
        dict: Three keys ('so_good', 'so_bad', 'trans'), each mapping to:
            'attempts' (int): Number of times this phase was entered.
            'kills'    (int): Number of A# attacks that completed the sequence.
    """
    stats = {
        'so_good': {'attempts': 0, 'kills': 0},
        'so_bad': {'attempts': 0, 'kills': 0},
        'trans': {'attempts': 0, 'kills': 0},
    }
    for i, rally in enumerate(rallies):
        outcome = rally_outcomes[i] if rally_outcomes and i < len(rally_outcomes) else None
        rally_lost = bool(outcome and outcome.get('result') == 'lost')
        current_phase = None
        saw_set = False
        for token in rally:
            m = _RE_PHASE.match(token)
            if not m:
                continue
            if m.group(1) is not None:
                action, grade = m.group(2), m.group(3)
            else:
                action, grade = m.group(4), m.group(5)

            if action == 'R':
                if grade in ('#', '+'):
                    current_phase = 'so_good'
                    stats['so_good']['attempts'] += 1
                elif grade == '!':
                    current_phase = 'so_bad'
                    stats['so_bad']['attempts'] += 1
                else:
                    current_phase = None
                saw_set = False
            elif action == 'D':
                current_phase = 'trans'
                stats['trans']['attempts'] += 1
                saw_set = False
            elif action == 'E':
                if current_phase:
                    saw_set = True
                else:
                    current_phase = None
                    saw_set = False
            elif action == 'A':
                if current_phase and saw_set and grade == '#' and not rally_lost:
                    stats[current_phase]['kills'] += 1
                current_phase = None
                saw_set = False
            else:
                current_phase = None
                saw_set = False
    return stats


def calculate_point_stats(rallies, rally_outcomes=None):
    """Compute Break Point % and Side-Out % from explicit outcomes or heuristics.

    Rally type is determined by the first recognised action token:
        - First action is 'S' (Serve)  → Break Point rally (team is serving).
        - First action is 'R' (Receive) → Side-Out rally (team is receiving).
    Rallies where neither S nor R appears first are skipped, except touchless
    serve-error gifts (a standalone '@won:se' line), which are counted as a
    Side-Out won with zero touches (we were receiving; C8).

    Win/loss uses _determine_win(), which returns the explicit outcome when one
    is present for the rally and otherwise falls back to the legacy heuristic:
        - Non-final rallies: won if the next rally also starts with 'S'
          (team retained or gained the serve).
        - Final rally: won if its last token has grade '#' (terminal kill).

    Args:
        rallies (list[list[str]]): Output of parse_log()['rallies'].
        rally_outcomes (list[dict] | None): Optional per-rally explicit outcomes
            from parse_log()['rally_outcomes'], aligned to `rallies`.

    Returns:
        dict with two keys:
            'bp' (dict): Break Point stats with 'total' (int) and 'won' (int).
            'so' (dict): Side-Out stats with 'total' (int) and 'won' (int).
    """
    bp = {'total': 0, 'won': 0}
    so = {'total': 0, 'won': 0}

    for r, rally in enumerate(rallies):
        outcome = rally_outcomes[r] if rally_outcomes and r < len(rally_outcomes) else None

        if not rally:
            # Touchless rally: only the opponent serve-error gift is classifiable
            # (we were receiving), counting as a Side-Out won with zero touches.
            if outcome and outcome.get('cause') == 'se':
                so['total'] += 1
                so['won'] += 1
            continue

        rally_type = None
        for token in rally:
            m = _RE_ANY.match(token)
            if not m:
                continue
            action = m.group(2)
            if action == 'S':
                rally_type = 'serve'
            elif action == 'R':
                rally_type = 'receive'
            break

        if not rally_type:
            continue

        won = _determine_win(r, rallies, rally_outcomes)
        if rally_type == 'serve':
            bp['total'] += 1
            if won:
                bp['won'] += 1
        else:
            so['total'] += 1
            if won:
                so['won'] += 1

    return {'bp': bp, 'so': so}


def calculate_earned_points(rally_outcomes):
    """Summarise earned vs. gifted points from a list of explicit rally outcomes.

    Separates points we earned by our own play (a terminal kill) from points the
    opponent handed us (rival errors), and isolates the "free" serve-error gifts
    where the opponent faulted their own serve. Rallies without an explicit
    outcome (heuristic fallback) contribute nothing to any counter.

    Subset relationship: won_serve_error ⊆ won_rival_error ⊆ won. A '@won'
    without a cause is treated as an earned kill; '@won:re' as a rival-error
    gift; '@won:se' as both a rival-error gift and a serve-error gift.

    Args:
        rally_outcomes (list[dict]): Per-rally outcomes from parse_log(), each
            {'result': 'won'|'lost'|None, 'cause': 're'|'se'|None}.

    Returns:
        dict: {'won', 'won_kill', 'won_rival_error', 'won_serve_error', 'lost'},
            all non-negative ints.
    """
    points = {
        'won': 0,
        'won_kill': 0,
        'won_rival_error': 0,
        'won_serve_error': 0,
        'lost': 0,
    }
    for outcome in rally_outcomes:
        if not outcome:
            continue
        result = outcome.get('result')
        cause = outcome.get('cause')
        if result == 'won':
            points['won'] += 1
            if cause == 'se':
                points['won_rival_error'] += 1
                points['won_serve_error'] += 1
            elif cause == 're':
                points['won_rival_error'] += 1
            else:
                points['won_kill'] += 1
        elif result == 'lost':
            points['lost'] += 1
    return points


def _determine_win(r, rallies, rally_outcomes=None):
    """Determine whether the team won the rally at index `r`.

    When an explicit outcome exists for rally `r` (Phase 2 '@won'/'@lost'
    tokens), it is authoritative. Otherwise the legacy context heuristic runs:
        1. If a subsequent rally exists (index r+1), inspect its first valid token.
           A Serve ('S') as the opening action means the team kept or gained the
           serve, so the current rally is treated as a win.
        2. If rally `r` is the last rally in the list, inspect its last token.
           A '#' grade on the final action is treated as a winning kill.
        3. All other cases are treated as a loss (return False).

    Args:
        r (int): Zero-based index of the rally to evaluate.
        rallies (list[list[str]]): Full ordered list of rally token lists,
            as returned by parse_log().
        rally_outcomes (list[dict] | None): Optional per-rally explicit outcomes
            aligned to `rallies`. When the entry for `r` has a non-None 'result',
            it overrides the heuristic.

    Returns:
        bool: True if the team is inferred to have won rally `r`, False otherwise.
    """
    if rally_outcomes is not None and r < len(rally_outcomes):
        entry = rally_outcomes[r]
        result = entry.get('result') if entry else None
        if result is not None:
            return result == 'won'
    if r + 1 < len(rallies):
        for token in rallies[r + 1]:
            m = _RE_ANY.match(token)
            if not m:
                continue
            return m.group(2) == 'S'
        return False
    # Last rally: check if last token is a terminal kill
    if rallies[r]:
        m = _RE_ANY.match(rallies[r][-1])
        return bool(m and m.group(3) == '#')
    return False
