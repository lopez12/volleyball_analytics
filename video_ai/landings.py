"""Read human landing labels and compare them with Phase 2 suggestions (stdlib only)."""

import copy
import math
from pathlib import Path
from statistics import median

from video_ai.common import ERROR, WARN, is_number, read_json
from video_ai.court import (
    CENTER_Y_M,
    COURT_WIDTH_M,
    apply,
    invert,
    is_homography,
    is_image_size,
    is_point2,
    pixel_in_image,
    project_visible,
)
from video_ai.suggestions import KIND as SUGGESTIONS_KIND
from video_ai.suggestions import SCHEMA_VERSION as SUGGESTIONS_VERSION
from video_ai.suggestions import is_sha256

KIND = 'va-landings'
SCHEMA_VERSION = 1
MAX_BYTES = 100 * 1024
LANDING_KINDS = ('floor', 'net', 'not_visible', 'none')
FORBIDDEN_KEYS = ('zone', 'in_out', 'grade', 'outcome')
DEFAULT_TOLERANCES_M = (0.5, 1.0)


def _project(matrix, point):
    reference = apply(invert(matrix), COURT_WIDTH_M / 2, CENTER_Y_M)
    if reference is None or not is_point2(point):
        return None
    return project_visible(matrix, point, reference)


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
            if isinstance(entry, dict)
            and type(entry.get('set_index')) is int
            and entry['set_index'] == set_index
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
            if isinstance(entry, dict)
            and type(entry.get('rally_index')) is int
            and entry['rally_index'] == rally_index
        ),
        None,
    )


def _matrix_for(set_entry, rally):
    if rally is not None and is_homography(rally.get('floor_homography')):
        return rally['floor_homography']
    if set_entry is not None and is_homography(set_entry.get('floor_homography')):
        return set_entry['floor_homography']
    return None


def _check_keys(value, path, issues):
    for key in getattr(value, 'duplicate_keys', ()):
        issues.append((ERROR, path, f'duplicate key "{key}"'))
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f'{path}.{key}'
            if key in FORBIDDEN_KEYS:
                issues.append(
                    (ERROR, child_path, 'grading and derived zone fields are not allowed')
                )
            _check_keys(child, child_path, issues)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _check_keys(child, f'{path}[{index}]', issues)


def _check_suggestion(suggestion, where, issues):
    if suggestion is None:
        return
    if not isinstance(suggestion, dict):
        issues.append((ERROR, where, 'expected an object or null'))
        return
    if not is_number(suggestion.get('t')) or suggestion['t'] < 0:
        issues.append((ERROR, f'{where}.t', 'expected a finite number >= 0'))
    if suggestion.get('image_px') is not None and not is_point2(suggestion['image_px']):
        issues.append((ERROR, f'{where}.image_px', 'expected finite [u, v] or null'))
    if suggestion.get('court_xy_m') is not None and not is_point2(suggestion['court_xy_m']):
        issues.append((ERROR, f'{where}.court_xy_m', 'expected finite [x, y] or null'))


def _same_match(landings, suggestions):
    return landings.get('match_file') == suggestions.get('match_file') and landings.get(
        'dataset'
    ) in (None, suggestions.get('dataset'))


def _resolution_changed(landing_set, suggestion_set):
    labelled_size = landing_set.get('image_size')
    current_size = (suggestion_set or {}).get('image_size')
    return (
        is_image_size(labelled_size)
        and is_image_size(current_size)
        and labelled_size != current_size
    )


def _floor_point(label, landing_set, suggestion_set, rally):
    if _resolution_changed(landing_set, suggestion_set):
        return None
    matrix = _matrix_for(suggestion_set, rally)
    if matrix is None:
        point = label.get('court_xy_m')
        return point if is_point2(point) else None
    point = _project(matrix, label.get('image_px'))
    return list(point) if point is not None else None


def validate_landings(data, suggestions=None):
    """Validate a ``va-landings`` sidecar, optionally against its suggestions export.

    Returns ``(severity, path, message)`` issues. Missing ``court_xy_m`` is valid when a
    homography is available from the suggestions file; raw clicks remain the source of truth.
    """
    if not isinstance(data, dict):
        return [(ERROR, '$', 'landings.json must be a JSON object')]
    issues = []
    _check_keys(data, '$', issues)
    if data.get('kind') != KIND:
        issues.append((ERROR, 'kind', f'expected "{KIND}"'))
    if type(data.get('schema_version')) is not int or data['schema_version'] != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}'))
    if not isinstance(data.get('match_file'), str) or not data['match_file'].strip():
        issues.append((ERROR, 'match_file', 'expected a non-empty match file stem'))
    dataset = data.get('dataset')
    if dataset is not None and (not isinstance(dataset, str) or not dataset.strip()):
        issues.append((ERROR, 'dataset', 'expected a non-empty dataset key or omission'))
    if suggestions is not None and not isinstance(suggestions, dict):
        issues.append((ERROR, '$suggestions', 'suggestions file must be a JSON object'))
        suggestions = None
    elif suggestions is not None and (
        suggestions.get('kind') != SUGGESTIONS_KIND
        or type(suggestions.get('schema_version')) is not int
        or suggestions['schema_version'] != SUGGESTIONS_VERSION
    ):
        issues.append((ERROR, '$suggestions', 'expected a va-suggestions v1 document'))
        suggestions = None
    elif suggestions is not None and not isinstance(suggestions.get('sets'), list):
        issues.append((ERROR, '$suggestions.sets', 'suggestions file must contain a sets list'))
        suggestions = None
    if suggestions is not None and not _same_match(data, suggestions):
        issues.append((ERROR, '$suggestions', 'suggestions dataset or match_file does not match'))
        suggestions = None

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
        if image_size is not None and not is_image_size(image_size):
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
        size_mismatch = _resolution_changed(set_entry, suggestion_set)
        if size_mismatch:
            issues.append(
                (WARN, f'{where}.image_size', 'differs from suggestions; skipping reprojection')
            )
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
            rally = _suggestion_rally(suggestion_set, rally_index)
            if suggestions is not None and rally is None:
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
            if (kind == 'floor' or t is not None) and (not is_number(t) or t < 0):
                issues.append((ERROR, f'{item_where}.t', 'expected finite seconds >= 0'))
            run_window = (rally or {}).get('run_window')
            if is_number(t) and is_point2(run_window) and not run_window[0] <= t <= run_window[1]:
                issues.append(
                    (WARN, f'{item_where}.t', 'time is outside the suggestions run_window')
                )
            if kind == 'floor':
                if not is_point2(image_px):
                    issues.append(
                        (ERROR, f'{item_where}.image_px', 'floor landing requires [u, v]')
                    )
                elif not pixel_in_image(image_px, image_size):
                    issues.append((ERROR, f'{item_where}.image_px', 'point is outside image_size'))
                if 'court_xy_m' not in landing:
                    issues.append(
                        (ERROR, f'{item_where}.court_xy_m', 'field is required (nullable)')
                    )
                elif court_xy is not None and not is_point2(court_xy):
                    issues.append(
                        (ERROR, f'{item_where}.court_xy_m', 'expected finite [x, y] or null')
                    )
                if not size_mismatch and pixel_in_image(image_px, image_size):
                    matrix = _matrix_for(suggestion_set, rally)
                    projected = _project(matrix, image_px) if matrix is not None else None
                    if projected is None and (matrix is not None or court_xy is None):
                        message = (
                            'image_px cannot be projected onto the visible floor'
                            if matrix is not None
                            else 'no homography to project image_px'
                        )
                        issues.append((WARN, f'{item_where}.court_xy_m', message))
                    elif (
                        projected is not None
                        and is_point2(court_xy)
                        and math.dist(projected, court_xy) > 0.1
                    ):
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
            suggestion = landing.get('suggestion')
            _check_suggestion(suggestion, f'{item_where}.suggestion', issues)
            accepted = landing.get('accepted', False)
            if not isinstance(accepted, bool):
                issues.append((ERROR, f'{item_where}.accepted', 'expected true or false'))
            elif accepted and (
                kind != 'floor'
                or not isinstance(suggestion, dict)
                or not is_point2(suggestion.get('image_px'))
                or suggestion['image_px'] != image_px
                or suggestion.get('t') != t
            ):
                issues.append(
                    (
                        ERROR,
                        f'{item_where}.accepted',
                        'accepted requires an unchanged floor suggestion',
                    )
                )
            if landing.get('note') is not None and not isinstance(landing['note'], str):
                issues.append((ERROR, f'{item_where}.note', 'expected text or null'))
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
    if (
        isinstance(landings, dict)
        and isinstance(suggestions, dict)
        and not _same_match(landings, suggestions)
    ):
        raise ValueError('suggestions dataset or match_file does not match')
    set_entry = _suggestion_set(suggestions, set_index)
    rally_suggestion = _suggestion_rally(set_entry, rally_index)
    landing_set = _suggestion_set(landings, set_index)
    label = None
    if isinstance(landing_set, dict):
        label = next(
            (
                entry
                for entry in landing_set['landings']
                if isinstance(entry, dict)
                and type(entry.get('rally_index')) is int
                and entry['rally_index'] == rally_index
            ),
            None,
        )
    if label is not None:
        result = copy.deepcopy(label)
        result['source'] = 'human'
        if result.get('kind') == 'floor':
            point = _floor_point(label, landing_set, set_entry, rally_suggestion)
            result['court_xy_m'] = (
                [round(value, 2) for value in point] if point is not None else None
            )
        return result
    if isinstance(rally_suggestion, dict):
        suggestion = rally_suggestion.get('landing_suggestion')
        if isinstance(suggestion, dict):
            result = copy.deepcopy(suggestion)
            result.update({'kind': 'floor', 'source': 'model', 'accepted': False})
            return result
    return None


def compare_landings(landings, suggestions, tolerances_m=DEFAULT_TOLERANCES_M):
    """Score independently marked floor points, reporting accepted suggestions separately."""
    if not _same_match(landings, suggestions):
        raise ValueError('suggestions dataset or match_file does not match')
    errors = []
    missing = floor_labels = accepted = reviewed_suggestions = false_positives = 0
    for set_entry in landings['sets']:
        suggestion_set = _suggestion_set(suggestions, set_entry['set_index'])
        for label in set_entry['landings']:
            model = _suggestion_rally(suggestion_set, label['rally_index'])
            model_point = (model or {}).get('landing_suggestion')
            kind = label['kind']
            if kind in ('none', 'net') and isinstance(model_point, dict):
                false_positives += 1
            if isinstance(label.get('suggestion'), dict):
                reviewed_suggestions += 1
            if kind != 'floor':
                continue
            floor_labels += 1
            if label.get('accepted') is True:
                accepted += 1
                continue
            human_point = _floor_point(label, set_entry, suggestion_set, model)
            if (
                not isinstance(model_point, dict)
                or not is_point2(model_point.get('court_xy_m'))
                or human_point is None
            ):
                missing += 1
                continue
            errors.append(math.dist(human_point, model_point['court_xy_m']))
    within_tolerance = {
        str(tolerance): sum(error <= tolerance + 1e-9 for error in errors)
        for tolerance in tolerances_m
    }
    return {
        'human_floor_labels': floor_labels,
        'reviewed_suggestions': reviewed_suggestions,
        'accepted': accepted,
        'accepted_rate': accepted / reviewed_suggestions if reviewed_suggestions else None,
        'false_positive_non_floor': false_positives,
        'compared': len(errors),
        'missing_suggestion_or_geometry': missing,
        'mean_error_m': sum(errors) / len(errors) if errors else None,
        'median_error_m': median(errors) if errors else None,
        'within_tolerance': within_tolerance,
        'within_tolerance_rate': {
            key: count / len(errors) if errors else None for key, count in within_tolerance.items()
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
