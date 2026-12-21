"""Read human landing labels and compare them with Phase 2 suggestions (stdlib only)."""

import copy
import math
from pathlib import Path

from video_ai.common import ERROR, WARN, is_number, read_json
from video_ai.suggestions import is_sha256

KIND = 'va-landings'
SCHEMA_VERSION = 1
MAX_BYTES = 100 * 1024
LANDING_KINDS = ('floor', 'net', 'not_visible', 'none')
FORBIDDEN_KEYS = ('zone', 'in_out', 'grade', 'outcome')
DEFAULT_TOLERANCES_M = (0.5, 1.0)


def _point2(value):
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(is_number(coordinate) for coordinate in value)
    )


def _valid_homography(value):
    if not (
        isinstance(value, list)
        and len(value) == 3
        and all(
            isinstance(row, list) and len(row) == 3 and all(is_number(element) for element in row)
            for row in value
        )
    ):
        return False
    a, b, c = value
    determinant = (
        a[0] * (b[1] * c[2] - b[2] * c[1])
        - a[1] * (b[0] * c[2] - b[2] * c[0])
        + a[2] * (b[0] * c[1] - b[1] * c[0])
    )
    return abs(determinant) > 1e-15


def _project(matrix, point):
    if not _valid_homography(matrix) or not _point2(point):
        return None
    u, v = point
    x = matrix[0][0] * u + matrix[0][1] * v + matrix[0][2]
    y = matrix[1][0] * u + matrix[1][1] * v + matrix[1][2]
    w = matrix[2][0] * u + matrix[2][1] * v + matrix[2][2]
    if abs(w) < 1e-12:
        return None
    xy = [x / w, y / w]
    return xy if all(math.isfinite(value) for value in xy) else None


def _suggestion_set(suggestions, set_index):
    if not isinstance(suggestions, dict):
        return None
    sets = suggestions.get('sets')
    if not isinstance(sets, list):
        return None
    return next(
        (
            entry
            for entry in sets
            if isinstance(entry, dict) and entry.get('set_index') == set_index
        ),
        None,
    )


def _suggestion_rally(set_entry, rally_index):
    if not isinstance(set_entry, dict):
        return None
    rallies = set_entry.get('rallies')
    if not isinstance(rallies, list):
        return None
    return next(
        (
            entry
            for entry in rallies
            if isinstance(entry, dict) and entry.get('rally_index') == rally_index
        ),
        None,
    )


def _matrix_for(suggestions, set_index, rally_index):
    set_entry = _suggestion_set(suggestions, set_index)
    rally = _suggestion_rally(set_entry, rally_index)
    if isinstance(rally, dict) and _valid_homography(rally.get('floor_homography')):
        return rally['floor_homography']
    if isinstance(set_entry, dict) and _valid_homography(set_entry.get('floor_homography')):
        return set_entry['floor_homography']
    return None


def _find_forbidden(value, path='$'):
    found = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f'{path}.{key}'
            if key in FORBIDDEN_KEYS:
                found.append(child_path)
            found.extend(_find_forbidden(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_find_forbidden(child, f'{path}[{index}]'))
    return found


def _check_suggestion(suggestion, where, issues):
    if suggestion is None:
        return
    if not isinstance(suggestion, dict):
        issues.append((ERROR, where, 'expected an object or null'))
        return
    if not is_number(suggestion.get('t')) or suggestion['t'] < 0:
        issues.append((ERROR, f'{where}.t', 'expected a finite number >= 0'))
    if suggestion.get('image_px') is not None and not _point2(suggestion['image_px']):
        issues.append((ERROR, f'{where}.image_px', 'expected finite [u, v] or null'))
    if not _point2(suggestion.get('court_xy_m')):
        issues.append((ERROR, f'{where}.court_xy_m', 'expected finite [x, y]'))


def validate_landings(data, suggestions=None):
    """Validate a ``va-landings`` sidecar, optionally against its suggestions export.

    Returns ``(severity, path, message)`` issues. Missing ``court_xy_m`` is valid when a
    homography is available from the suggestions file; raw clicks remain the source of truth.
    """
    if not isinstance(data, dict):
        return [(ERROR, '$', 'landings.json must be a JSON object')]
    issues = []
    for key in getattr(data, 'duplicate_keys', ()):
        issues.append((ERROR, '$', f'duplicate key "{key}"'))
    if data.get('kind') != KIND:
        issues.append((ERROR, 'kind', f'expected "{KIND}"'))
    if type(data.get('schema_version')) is not int or data['schema_version'] != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}'))
    if not isinstance(data.get('match_file'), str) or not data['match_file']:
        issues.append((ERROR, 'match_file', 'expected a non-empty match file stem'))
    dataset = data.get('dataset')
    if dataset is not None and (not isinstance(dataset, str) or not dataset):
        issues.append((ERROR, 'dataset', 'expected a non-empty dataset key or omission'))
    if suggestions is not None and not isinstance(suggestions, dict):
        issues.append((ERROR, '$suggestions', 'suggestions file must be a JSON object'))
        suggestions = None
    elif suggestions is not None and not isinstance(suggestions.get('sets'), list):
        issues.append((ERROR, '$suggestions.sets', 'suggestions file must contain a sets list'))
        suggestions = None
    if suggestions is not None and (
        suggestions.get('match_file') != data.get('match_file')
        or (dataset and suggestions.get('dataset') != dataset)
    ):
        issues.append((WARN, '$', 'suggestions dataset or match_file does not match'))
    for location in _find_forbidden(data):
        issues.append((ERROR, location, 'grading and derived zone fields are not allowed'))

    sets = data.get('sets')
    if not isinstance(sets, list):
        issues.append((ERROR, 'sets', 'expected a list'))
        return issues
    seen_sets = set()
    for set_pos, set_entry in enumerate(sets):
        where = f'sets[{set_pos}]'
        if not isinstance(set_entry, dict):
            issues.append((ERROR, where, 'expected an object'))
            continue
        set_index = set_entry.get('set_index')
        if type(set_index) is not int or set_index < 1:
            issues.append((ERROR, f'{where}.set_index', 'expected an integer >= 1'))
            continue
        if set_index in seen_sets:
            issues.append((ERROR, f'{where}.set_index', f'duplicate set_index {set_index}'))
        seen_sets.add(set_index)

        image_size = set_entry.get('image_size')
        if image_size is not None and not (
            isinstance(image_size, list)
            and len(image_size) == 2
            and all(type(value) is int and value > 0 for value in image_size)
        ):
            issues.append(
                (ERROR, f'{where}.image_size', 'expected positive integer [width, height]')
            )
            image_size = None
        fps = set_entry.get('fps')
        if fps is not None and (not is_number(fps) or fps <= 0):
            issues.append((ERROR, f'{where}.fps', 'expected a finite number > 0'))
        calibration_sha = set_entry.get('calibration_sha256')
        if calibration_sha is not None and not is_sha256(calibration_sha):
            issues.append((ERROR, f'{where}.calibration_sha256', 'expected a 64-hex SHA-256'))
        suggestion_set = _suggestion_set(suggestions, set_index)
        if suggestions is not None and suggestion_set is None:
            issues.append((WARN, where, 'set is absent from suggestions file'))
        if (
            calibration_sha
            and isinstance(suggestion_set, dict)
            and suggestion_set.get('calibration_sha256') != calibration_sha
        ):
            issues.append(
                (WARN, f'{where}.calibration_sha256', 'differs from the suggestions calibration')
            )

        landings = set_entry.get('landings')
        if not isinstance(landings, list):
            issues.append((ERROR, f'{where}.landings', 'expected a list'))
            continue
        seen_rallies = set()
        for landing_pos, landing in enumerate(landings):
            item_where = f'{where}.landings[{landing_pos}]'
            if not isinstance(landing, dict):
                issues.append((ERROR, item_where, 'expected an object'))
                continue
            rally_index = landing.get('rally_index')
            if type(rally_index) is not int or rally_index < 1:
                issues.append((ERROR, f'{item_where}.rally_index', 'expected an integer >= 1'))
                continue
            tag = f's{set_index}-r{rally_index}'
            if suggestions is not None and _suggestion_rally(suggestion_set, rally_index) is None:
                issues.append((WARN, item_where, f'{tag} is absent from suggestions file'))
            if rally_index in seen_rallies:
                issues.append((ERROR, f'{item_where}.rally_index', f'duplicate rally {tag}'))
            seen_rallies.add(rally_index)
            kind = landing.get('kind')
            if kind not in LANDING_KINDS:
                issues.append((ERROR, f'{item_where}.kind', f'expected one of {LANDING_KINDS}'))
                continue
            t = landing.get('t')
            image_px = landing.get('image_px')
            court_xy = landing.get('court_xy_m')
            if kind == 'floor':
                if 't' not in landing:
                    issues.append((ERROR, f'{item_where}.t', 'floor landing requires t'))
                if not is_number(t) or t < 0:
                    issues.append((ERROR, f'{item_where}.t', 'floor landing requires t >= 0'))
                if 'image_px' not in landing:
                    issues.append(
                        (ERROR, f'{item_where}.image_px', 'floor landing requires image_px')
                    )
                if not _point2(image_px):
                    issues.append(
                        (ERROR, f'{item_where}.image_px', 'floor landing requires [u, v]')
                    )
                elif image_size is not None and not (
                    0 <= image_px[0] <= image_size[0] and 0 <= image_px[1] <= image_size[1]
                ):
                    issues.append((ERROR, f'{item_where}.image_px', 'point is outside image_size'))
                if 'court_xy_m' not in landing:
                    issues.append(
                        (ERROR, f'{item_where}.court_xy_m', 'field is required (nullable)')
                    )
                elif court_xy is not None and not _point2(court_xy):
                    issues.append(
                        (ERROR, f'{item_where}.court_xy_m', 'expected finite [x, y] or null')
                    )
                if court_xy is None and _point2(image_px):
                    matrix = _matrix_for(suggestions, set_index, rally_index)
                    if matrix is None:
                        issues.append(
                            (WARN, f'{item_where}.court_xy_m', 'no homography to project image_px')
                        )
                elif _point2(court_xy) and _point2(image_px):
                    matrix = _matrix_for(suggestions, set_index, rally_index)
                    projected = _project(matrix, image_px) if matrix is not None else None
                    if projected is not None and math.dist(projected, court_xy) > 0.1:
                        issues.append(
                            (
                                WARN,
                                f'{item_where}.court_xy_m',
                                'stored court point differs from homography reprojection by >0.1 m',
                            )
                        )
            else:
                for key in ('image_px', 'court_xy_m'):
                    if key not in landing or landing[key] is not None:
                        issues.append(
                            (ERROR, f'{item_where}.{key}', f'{kind} landing requires {key}: null')
                        )
            if t is not None and (not is_number(t) or t < 0):
                issues.append((ERROR, f'{item_where}.t', 'expected finite seconds >= 0 or null'))
            _check_suggestion(landing.get('suggestion'), f'{item_where}.suggestion', issues)
            accepted = landing.get('accepted', False)
            if not isinstance(accepted, bool):
                issues.append((ERROR, f'{item_where}.accepted', 'expected true or false'))
            elif accepted and (kind != 'floor' or landing.get('suggestion') is None):
                issues.append(
                    (ERROR, f'{item_where}.accepted', 'accepted requires a floor suggestion')
                )
            if landing.get('note') is not None and not isinstance(landing['note'], str):
                issues.append((ERROR, f'{item_where}.note', 'expected text or null'))
            for location in _find_forbidden(landing, f'${tag}'):
                issues.append((ERROR, location, 'grading and derived zone fields are not allowed'))
    return issues


def read_landings(path):
    """Read a landings sidecar while preserving duplicate-key information."""
    return read_json(path)


def landing_for_rally(landings, suggestions, set_index, rally_index):
    """Return a human label first, else the unflagged model suggestion, for one rally.

    A human ``net``/``not_visible``/``none`` entry is authoritative and never falls back to a
    model floor point. For human floor labels, ``image_px`` is reprojected through the latest
    available rally homography so calibration changes do not stale the raw click.
    """
    set_entry = _suggestion_set(suggestions, set_index)
    rally_suggestion = _suggestion_rally(set_entry, rally_index)
    landing_set = _suggestion_set(landings, set_index)
    label = None
    if isinstance(landing_set, dict):
        label = next(
            (
                entry
                for entry in landing_set.get('landings', [])
                if isinstance(entry, dict) and entry.get('rally_index') == rally_index
            ),
            None,
        )
    matrix = _matrix_for(suggestions, set_index, rally_index)
    if label is not None:
        result = copy.deepcopy(label)
        result['source'] = 'human'
        if result.get('kind') == 'floor':
            projected = _project(matrix, result.get('image_px'))
            if projected is not None:
                result['court_xy_m'] = [round(value, 2) for value in projected]
        return result
    if isinstance(rally_suggestion, dict):
        suggestion = rally_suggestion.get('landing_suggestion')
        if isinstance(suggestion, dict):
            result = copy.deepcopy(suggestion)
            result.update({'kind': 'floor', 'source': 'model', 'accepted': False})
            return result
    return None


def compare_landings(landings, suggestions, tolerances_m=DEFAULT_TOLERANCES_M):
    """Compare model points with human floor labels; return counts and metric errors."""
    errors = []
    missing = 0
    for set_entry in landings.get('sets', []):
        if not isinstance(set_entry, dict):
            continue
        set_index = set_entry.get('set_index')
        suggestion_set = _suggestion_set(suggestions, set_index)
        for label in set_entry.get('landings', []):
            if not isinstance(label, dict) or label.get('kind') != 'floor':
                continue
            model = _suggestion_rally(suggestion_set, label.get('rally_index'))
            model_point = model.get('landing_suggestion') if isinstance(model, dict) else None
            human_point = label.get('court_xy_m')
            if not _point2(human_point):
                human_point = _project(
                    _matrix_for(suggestions, set_index, label.get('rally_index')),
                    label.get('image_px'),
                )
            if (
                not isinstance(model_point, dict)
                or not _point2(model_point.get('court_xy_m'))
                or not _point2(human_point)
            ):
                missing += 1
                continue
            errors.append(math.dist(human_point, model_point['court_xy_m']))
    sorted_errors = sorted(errors)
    median = None
    if sorted_errors:
        middle = len(sorted_errors) // 2
        median = (
            sorted_errors[middle]
            if len(sorted_errors) % 2
            else (sorted_errors[middle - 1] + sorted_errors[middle]) / 2
        )
    return {
        'human_floor_labels': sum(
            1
            for set_entry in landings.get('sets', [])
            if isinstance(set_entry, dict)
            for label in set_entry.get('landings', [])
            if isinstance(label, dict) and label.get('kind') == 'floor'
        ),
        'compared': len(errors),
        'missing_suggestion_or_geometry': missing,
        'mean_error_m': sum(errors) / len(errors) if errors else None,
        'median_error_m': median,
        'within_tolerance': {
            str(tolerance): sum(error <= tolerance + 1e-9 for error in errors)
            for tolerance in tolerances_m
        },
        'errors_m': errors,
    }


def validate_landings_file(path, suggestions=None):
    """Load and validate a sidecar, adding a warning when it exceeds the committed size budget."""
    data = read_landings(path)
    issues = validate_landings(data, suggestions)
    try:
        size = Path(path).stat().st_size
    except OSError as exc:
        issues.append((ERROR, str(path), f'cannot stat landings file: {exc}'))
    else:
        if size > MAX_BYTES:
            issues.append((WARN, '$', f'file exceeds {MAX_BYTES // 1024} KB budget ({size} bytes)'))
    return data, issues
