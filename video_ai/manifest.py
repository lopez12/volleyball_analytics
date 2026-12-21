"""Match manifest: the human-authored inputs for one match (videos, sides, lineups, colors).

Manifests are committed under ``video_ai/manifests/<team>/<tournament>/<match>.json``
because they hold information only a person knows (lineups, sides, court calibration) and
must travel with the code to whichever machine runs the analysis. They are validated against
the dataset's team.json, which stays the roster authority.

Times are seconds in each set's video, the same base as the match log's ``@t:``.
``t_offset_s`` is reserved for a local file that differs from the one uploaded to YouTube (the
local time would be ``@t:`` + offset); only 0 is accepted until the pipeline applies it (#77).
``start_lineup`` is the official six at 0-0 (court
positions 1..6); ``video_ai.rotation`` derives the lineup of every rally from it and the log,
including sets whose recording starts mid-set. ``video_file`` may be null (no video for that
set yet); relative paths resolve against the manifest folder, then the local video folder.
"""

import datetime
import math
import re
from pathlib import Path

from analytics import parse_log, youtube_video_id
from video_ai.camera_model import MAX_FOCAL_PX, MIN_FOCAL_PX
from video_ai.common import (
    ERROR,
    MANIFESTS_DIR,
    WARN,
    is_number,
    load_roster,
    match_log_path,
    normalize_name,
    read_json,
    videos_dir,
)
from video_ai.court import MIN_POINTS, NET_HEIGHT_M, Court

SCHEMA_VERSION = 1
SIDES = ('near', 'far')
COURT_POSITIONS = ('1', '2', '3', '4', '5', '6')
DECIDING_SET_SWITCH = 8
CALIBRATION_WARN_PX = 8.0
CAMERA_KEYS = ('focal_px', 'description')
MIN_NAME_LETTERS = 2
_HEX_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')
_SCORE = re.compile(r'^\d+-\d+$')
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_MATCH_FILE = re.compile(r'^[A-Za-z0-9_-]+$')


def default_manifest_path(dataset, match_file, manifests_dir=None):
    """Return the committed manifest location of a match."""
    return Path(manifests_dir or MANIFESTS_DIR, *dataset.split('/'), f'{match_file}.json')


def _duplicate_keys(obj, where, issues, label='key'):
    for key in getattr(obj, 'duplicate_keys', ()):
        issues.append((ERROR, where, f'duplicate {label} "{key}"'))


def _check_color(obj, key, where, issues, required=True):
    value = obj.get(key)
    if value is None and not required:
        return
    if not isinstance(value, str) or not _HEX_COLOR.match(value):
        issues.append((ERROR, f'{where}.{key}', f'expected a "#rrggbb" color, got {value!r}'))


def _check_jersey(value, roster, where, issues):
    if value in ('', None):
        issues.append((ERROR, where, 'missing jersey number'))
    elif not isinstance(value, str):
        issues.append((ERROR, where, f'jersey must be a string such as "7", got {value!r}'))
    elif roster is not None and value not in roster:
        issues.append((ERROR, where, f'jersey "{value}" is not in the team.json roster'))


def _check_lineup(lineup, roster, where, issues):
    if not isinstance(lineup, dict):
        issues.append(
            (ERROR, where, 'expected an object mapping court positions "1"-"6" to jerseys')
        )
        return
    _duplicate_keys(lineup, where, issues, label='court position')
    for position in COURT_POSITIONS:
        if position not in lineup:
            issues.append((ERROR, where, f'missing court position "{position}"'))
    for position, jersey in lineup.items():
        if position not in COURT_POSITIONS:
            issues.append((ERROR, where, f'unknown court position "{position}" (expected 1-6)'))
            continue
        _check_jersey(jersey, roster, f'{where}.{position}', issues)
    jerseys = [j for j in lineup.values() if isinstance(j, str) and j]
    for jersey in sorted({j for j in jerseys if jerseys.count(j) > 1}):
        issues.append((ERROR, where, f'jersey "{jersey}" is in more than one court position'))


def _check_calibration(calibration, where, issues):
    if calibration is None:
        return
    if not isinstance(calibration, dict):
        issues.append((ERROR, where, 'expected {"image_size": [w, h], "points": [...]}'))
        return
    size = calibration.get('image_size')
    if not (
        isinstance(size, list) and len(size) == 2 and all(type(v) is int and v > 0 for v in size)
    ):
        issues.append((ERROR, f'{where}.image_size', f'expected [width, height], got {size!r}'))
        return
    points = calibration.get('points')
    if not isinstance(points, list) or len(points) < MIN_POINTS:
        issues.append(
            (ERROR, f'{where}.points', f'expected at least {MIN_POINTS} court/image point pairs')
        )
        return
    for i, point in enumerate(points):
        ok = isinstance(point, dict) and all(
            isinstance(point.get(key), list)
            and len(point[key]) == 2
            and all(is_number(v) for v in point[key])
            for key in ('court', 'image')
        )
        if not ok:
            issues.append(
                (ERROR, f'{where}.points[{i}]', 'expected {"court": [x_m, y_m], "image": [u, v]}')
            )
            return
    t = calibration.get('t', 0.0)
    if not is_number(t) or t < 0:
        issues.append((ERROR, f'{where}.t', f'expected seconds >= 0 (reference frame), got {t!r}'))
    try:
        errors = Court(calibration).reprojection_errors()
    except ValueError as exc:
        issues.append((ERROR, f'{where}.points', str(exc)))
        return
    worst = max(errors)
    if not math.isfinite(worst) or worst > CALIBRATION_WARN_PX:
        issues.append(
            (
                WARN,
                f'{where}.points',
                f'points disagree with one plane by up to {worst:.1f} px; recheck them',
            )
        )


def _check_camera(camera, issues):
    """Optional ``camera`` object: ``focal_px`` (one value for the match) and a description."""
    if camera is None:
        return
    if not isinstance(camera, dict):
        issues.append((ERROR, 'camera', 'expected an object such as {"focal_px": 1080}'))
        return
    _duplicate_keys(camera, 'camera', issues)
    for key in camera:
        if key not in CAMERA_KEYS:
            issues.append((ERROR, f'camera.{key}', f'unknown key (expected {CAMERA_KEYS})'))
    focal = camera.get('focal_px')
    if focal is not None and not (is_number(focal) and MIN_FOCAL_PX <= focal <= MAX_FOCAL_PX):
        issues.append(
            (
                ERROR,
                'camera.focal_px',
                f'expected a focal length in pixels between {MIN_FOCAL_PX:g} and '
                f'{MAX_FOCAL_PX:g} such as 1080, got {focal!r}',
            )
        )
    description = camera.get('description')
    if description is not None and not isinstance(description, str):
        issues.append((ERROR, 'camera.description', 'expected text'))


def _check_set(entry, where, roster, base_dir, check_video, issues):
    if not isinstance(entry, dict):
        issues.append((ERROR, where, 'expected an object'))
        return
    _duplicate_keys(entry, where, issues)
    video = entry.get('video_file')
    if video is None:
        issues.append((WARN, f'{where}.video_file', 'no video for this set; it is skipped'))
    elif not isinstance(video, str) or not video:
        issues.append((ERROR, f'{where}.video_file', 'expected a file name or null'))
    elif check_video and not resolve_video(base_dir, entry).is_file():
        issues.append((ERROR, f'{where}.video_file', f'video file not found: {video}'))
    url = entry.get('youtube_url')
    if url is not None and not (isinstance(url, str) and youtube_video_id(url)):
        issues.append((ERROR, f'{where}.youtube_url', f'invalid YouTube URL {url!r}'))
    offset = entry.get('t_offset_s', 0.0)
    if not is_number(offset):
        issues.append((ERROR, f'{where}.t_offset_s', f'expected a number, got {offset!r}'))
    elif offset != 0:
        # Reserved: the pipeline reads the local file on the @t: time base, so a non-zero
        # offset would silently misalign every frame until it is wired through (#77).
        issues.append(
            (ERROR, f'{where}.t_offset_s', f'non-zero offsets are not supported yet, got {offset}')
        )
    side = entry.get('own_side_at_start')
    if side not in SIDES:
        issues.append(
            (ERROR, f'{where}.own_side_at_start', f'expected "near" or "far", got {side!r}')
        )
    changes = entry.get('side_changes', [])
    if not isinstance(changes, list) or not all(is_number(t) and t >= 0 for t in changes):
        issues.append((ERROR, f'{where}.side_changes', 'expected a list of video times in seconds'))
    elif any(b <= a for a, b in zip(changes, changes[1:], strict=False)):
        issues.append((ERROR, f'{where}.side_changes', 'times must be strictly increasing'))
    lineup = entry.get('start_lineup')
    if lineup is None:
        issues.append(
            (
                WARN,
                f'{where}.start_lineup',
                'no starting lineup; the rotation is inferred from the serve order in the log',
            )
        )
    else:
        _check_lineup(lineup, roster, f'{where}.start_lineup', issues)
    liberos = entry.get('liberos', [])
    if not isinstance(liberos, list):
        issues.append((ERROR, f'{where}.liberos', 'expected a list of jerseys'))
    else:
        on_court = set(lineup.values()) if isinstance(lineup, dict) else set()
        for i, jersey in enumerate(liberos):
            _check_jersey(jersey, roster, f'{where}.liberos[{i}]', issues)
            if jersey in on_court:
                issues.append(
                    (ERROR, f'{where}.liberos[{i}]', f'libero "{jersey}" is also in the lineup')
                )
        if len(set(map(str, liberos))) != len(liberos):
            issues.append((ERROR, f'{where}.liberos', 'duplicate libero jersey'))
    for key in ('final_score', 'start_score'):
        value = entry.get(key)
        if value is not None and not (isinstance(value, str) and _SCORE.match(value)):
            issues.append(
                (ERROR, f'{where}.{key}', f'expected "V-R" such as "25-18", got {value!r}')
            )
    first_serving = entry.get('first_serving')
    if first_serving is not None and first_serving not in ('own', 'opponent'):
        issues.append(
            (
                ERROR,
                f'{where}.first_serving',
                f'expected "own", "opponent" or null, got {first_serving!r}',
            )
        )
    # Optional r0 override for segmentation-only pass-1 logs: rotations (side-outs since
    # start_lineup) already played at the first recorded rally (0 = order at recording start).
    start_rotation = entry.get('start_rotation')
    if start_rotation is not None and (
        type(start_rotation) is not int or not 0 <= start_rotation < len(COURT_POSITIONS)
    ):
        issues.append(
            (
                ERROR,
                f'{where}.start_rotation',
                f'expected an integer 0-{len(COURT_POSITIONS) - 1} or null, got {start_rotation!r}',
            )
        )
    _check_calibration(entry.get('court_calibration'), f'{where}.court_calibration', issues)


def _check_team(data, key, issues):
    team = data.get(key)
    if not isinstance(team, dict):
        issues.append((ERROR, key, 'expected an object with jersey_color'))
        return None
    _check_color(team, 'jersey_color', key, issues)
    _check_color(team, 'secondary_color', key, issues, required=False)
    if key == 'own_team':
        _check_color(team, 'libero_color', key, issues, required=False)
        _check_color(team, 'number_color', key, issues, required=False)
    description = team.get('description')
    if description is not None and not isinstance(description, str):
        issues.append((ERROR, f'{key}.description', 'expected text'))
    return team


def _check_shirt_names(team, roster, issues):
    names = team.get('shirt_names')
    where = 'own_team.shirt_names'
    if names is None:
        return
    if not isinstance(names, dict):
        issues.append((ERROR, where, 'expected an object mapping jerseys to printed names'))
        return
    _duplicate_keys(names, where, issues, 'jersey')
    for jersey, name in names.items():
        _check_jersey(jersey, roster, f'{where}.{jersey}', issues)
        if not isinstance(name, str) or len(normalize_name(name)) < MIN_NAME_LETTERS:
            issues.append(
                (
                    ERROR,
                    f'{where}.{jersey}',
                    f'expected the name printed on the shirt (at least {MIN_NAME_LETTERS} '
                    f'letters A-Z), got {name!r}',
                )
            )


def validate_manifest(data, base_dir, check_video=True, teams_dir=None):
    """Validate a parsed manifest against its dataset's team.json.

    Args:
        data: Parsed manifest (from ``common.read_json``, which records duplicate keys).
        base_dir (str | Path): Directory that relative video paths are resolved against.
        check_video (bool): Also require every set's video file to exist.
        teams_dir (str | Path | None): Override of the ``teams/`` root (tests).

    Returns:
        list[tuple[str, str, str]]: ``(severity, JSON path, message)`` issues.
    """
    if not isinstance(data, dict):
        return [(ERROR, '$', 'the manifest must be a JSON object')]
    issues = []
    _duplicate_keys(data, '$', issues)
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        issues.append(
            (
                ERROR,
                'schema_version',
                f'unsupported schema_version {version!r} (expected {SCHEMA_VERSION})',
            )
        )
        return issues

    roster = None
    try:
        roster = load_roster(data.get('dataset'), teams_dir)
    except (OSError, ValueError) as exc:
        issues.append((ERROR, 'dataset', f'cannot load team.json: {exc}'))
    match_file = data.get('match_file')
    if not isinstance(match_file, str) or not _MATCH_FILE.match(match_file):
        issues.append(
            (ERROR, 'match_file', f'expected a log name such as "07_omega", got {match_file!r}')
        )
    date = data.get('date')
    if date is not None:
        try:
            if not isinstance(date, str) or not _DATE.match(date):
                raise ValueError
            datetime.date.fromisoformat(date)
        except ValueError:
            issues.append((ERROR, 'date', f'expected YYYY-MM-DD, got {date!r}'))

    own = _check_team(data, 'own_team', issues)
    if own is not None:
        _check_shirt_names(own, roster, issues)
    opponent = _check_team(data, 'opponent', issues)
    if (
        own is not None
        and opponent is not None
        and isinstance(own.get('jersey_color'), str)
        and str(own['jersey_color']).lower() == str(opponent.get('jersey_color')).lower()
    ):
        issues.append(
            (
                WARN,
                'opponent.jersey_color',
                'same jersey color as own_team; teams are told apart by court side',
            )
        )

    height = data.get('net_height_m')
    if height is not None and not (is_number(height) and 1.0 < height < 3.0):
        issues.append((ERROR, 'net_height_m', f'expected meters such as 2.24, got {height!r}'))
    _check_camera(data.get('camera'), issues)

    sets = data.get('sets')
    if not isinstance(sets, list) or not sets:
        issues.append((ERROR, 'sets', 'expected a non-empty list of sets'))
        return issues
    seen = set()
    for i, entry in enumerate(sets):
        where = f'sets[{i}]'
        index = entry.get('index') if isinstance(entry, dict) else None
        if type(index) is not int or index < 1:
            issues.append((ERROR, f'{where}.index', f'expected a set number >= 1, got {index!r}'))
        elif index in seen:
            issues.append((ERROR, f'{where}.index', f'duplicate set index {index}'))
        seen.add(index)
        _check_set(entry, where, roster, base_dir, check_video, issues)
    return issues


def load_manifest(path, check_video=True, teams_dir=None):
    """Read and validate a manifest file.

    Returns:
        tuple[dict | None, list]: The parsed manifest (None if unreadable) and its issues.
    """
    path = Path(path)
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        return None, [(ERROR, '$', f'cannot read manifest: {exc}')]
    return data, validate_manifest(data, path.parent, check_video, teams_dir)


def resolve_video(base_dir, set_entry):
    """Return a set's video path, or None when the set has no video.

    Absolute paths are used as-is; a relative path is looked up next to the manifest first,
    then in the local video folder (``$VIDEO_AI_VIDEOS_DIR`` or ``video_ai/videos``).
    """
    name = set_entry.get('video_file')
    if not isinstance(name, str) or not name:
        return None
    path = Path(name)
    if path.is_absolute():
        return path
    beside = Path(base_dir) / path
    return beside if beside.is_file() else videos_dir() / path


def get_set(manifest, index):
    """Return the manifest entry for set ``index`` (1-based), or None."""
    for entry in manifest.get('sets', []):
        if isinstance(entry, dict) and entry.get('index') == index:
            return entry
    return None


def net_height(manifest):
    """The match's net height (m): the manifest's ``net_height_m`` or the women's 2.24."""
    height = manifest.get('net_height_m')
    return float(height) if height else NET_HEIGHT_M


def own_side_at(set_entry, t):
    """Return our side ('near' or 'far') at ``@t:`` time ``t`` of a set."""
    side = set_entry['own_side_at_start']
    for change in set_entry.get('side_changes', []):
        if change <= t:
            side = 'far' if side == 'near' else 'near'
    return side


def deciding_set_switch(replay_set, switch_at=DECIDING_SET_SWITCH):
    """Return the video time of the side switch of a short deciding set, else None.

    A set whose final score stays under 25 is a deciding set; teams switch sides when the
    first team reaches ``switch_at`` points. The time returned falls between the end of that
    rally and the start of the next one (both from ``@t:``), or None when the log cannot
    place it (no final score, missing times or outcomes, or switch before the recording).
    """
    final = replay_set['final_score']
    if not final or max(final) >= 25:
        return None
    score = list(replay_set['start_score'])
    if max(score) >= switch_at:
        return None
    rallies = replay_set['source']['rallies']
    for index, rally in enumerate(rallies):
        outcomes = rally['outcomes']
        if len(outcomes) != 1:
            return None
        score[0 if outcomes[0]['result'] == 'won' else 1] += 1
        if max(score) == switch_at:
            if index + 1 >= len(rallies):
                return None
            end = rally['timestamps'][0]['end'] if rally['timestamps'] else None
            nxt = rallies[index + 1]['timestamps']
            if end is None or not nxt:
                return None
            return round((end + nxt[0]['start']) / 2.0, 1)
    return None


def init_manifest(dataset, match_file, teams_dir=None):
    """Scaffold a manifest from a match's human log.

    Fills in what the log already knows (date, one entry per set with its YouTube URL,
    scores and, for a short deciding set, the side-switch time); colors and sides are left
    blank for a person to fill in, so the scaffold fails validation until then. Video files
    and starting lineups start as null (optional, with a warning).
    """
    text = match_log_path(dataset, match_file, teams_dir).read_text(encoding='utf-8')
    parsed = parse_log(text)
    opponent = re.sub(r'^\d+_', '', match_file).replace('_', ' ').title()
    sets = []
    for replay_set in parsed['replay']['sets']:
        final = replay_set['final_score']
        video_id = replay_set['video_id']
        switch = deciding_set_switch(replay_set)
        sets.append(
            {
                'index': replay_set['number'],
                'video_file': None,
                'youtube_url': f'https://youtu.be/{video_id}' if video_id else None,
                't_offset_s': 0.0,
                'own_side_at_start': None,
                'side_changes': [] if switch is None else [switch],
                'start_lineup': None,
                'liberos': [],
                'final_score': f'{final[0]}-{final[1]}' if final else None,
                'start_score': '{}-{}'.format(*replay_set['start_score']),
            }
        )
    return {
        'schema_version': SCHEMA_VERSION,
        'dataset': dataset,
        'match_file': match_file,
        'date': parsed['match_date'],
        'own_team': {
            'jersey_color': None,
            'secondary_color': None,
            'libero_color': None,
            'number_color': None,
            'shirt_names': {},
        },
        'opponent': {'name': opponent, 'jersey_color': None, 'secondary_color': None},
        'net_height_m': None,
        'sets': sets,
    }
