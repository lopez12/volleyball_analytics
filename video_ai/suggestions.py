"""Export and validate Phase 1 logger suggestion files (#77 v1, standard library only).

Reads per-rally ``contacts.json`` files (merging sibling ``*.corrections.json``), records the
SHA-256 of each raw ``contacts.json`` *before* corrections so feedback stays bound to the exact
run, converts local video times to the YouTube / ``@t:`` time base via ``t_offset_s``, splits
``opponent`` contacts into context-only ``opponent_contacts``, and validates the output against
the Phase 1 contract (reusing ``contacts.forbidden_keys``).
"""

import hashlib
import json
from pathlib import Path

from analytics import parse_log, youtube_video_id
from video_ai.camera import drifted_calibration_from_record, record_matches
from video_ai.common import (
    ERROR,
    WARN,
    WORK_DIR,
    format_issues,
    has_errors,
    is_confidence,
    is_number,
    load_roster,
    match_log_path,
    read_json,
)
from video_ai.contacts import (
    REVIEW_REASONS,
    corrections_path,
    forbidden_keys,
    load_contacts,
)
from video_ai.court import (
    CENTER_Y_M,
    COURT_WIDTH_M,
    Court,
    is_homography,
    is_image_size,
    is_point2,
    pixel_in_image,
    project_visible,
)
from video_ai.manifest import (
    default_manifest_path,
    get_set,
    load_manifest,
    own_side_at,
)
from video_ai.rotation import analyze_match
from video_ai.trajectories import validate_trajectories

SCHEMA_VERSION = 1
KIND = 'va-suggestions'
_HEX64 = set('0123456789abcdef')
_CONTACT_COPY_KEYS = (
    'id',
    't',
    'team',
    'jersey',
    'confidence',
    'contact_confidence',
    'id_confidence',
    'candidates',
    'source',
    'needs_review',
    'review_reasons',
)


def _calibration_sha256(calibration):
    """Hash the stable source fields that define a set's floor calibration."""
    payload = {
        'image_size': list(calibration['image_size']),
        't': float(calibration['t']) if 't' in calibration else None,
        'points': [
            {key: list(map(float, point[key])) for key in ('court', 'image')}
            for point in calibration['points']
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _check_geometry(s_entry, s_where, issues):
    """Validate optional floor mapping metadata added for the landing marker."""
    image_size = s_entry.get('image_size')
    if image_size is not None and not is_image_size(image_size):
        issues.append((ERROR, f'{s_where}.image_size', 'expected positive integer [width, height]'))
        image_size = None
    fps = s_entry.get('fps')
    if fps is not None and (not is_number(fps) or fps <= 0):
        issues.append((ERROR, f'{s_where}.fps', 'expected a finite number > 0'))
    own_side = s_entry.get('own_side')
    if own_side is not None and own_side not in ('near', 'far'):
        issues.append((ERROR, f'{s_where}.own_side', 'expected "near", "far" or null'))
    calibration_sha = s_entry.get('calibration_sha256')
    if calibration_sha is not None and not is_sha256(calibration_sha):
        issues.append((ERROR, f'{s_where}.calibration_sha256', 'expected a 64-hex SHA-256 string'))
    floor_homography = s_entry.get('floor_homography')
    if floor_homography is not None and not is_homography(floor_homography):
        issues.append(
            (ERROR, f'{s_where}.floor_homography', 'expected a nonsingular finite 3x3 matrix')
        )

    rallies = s_entry.get('rallies')
    if not isinstance(rallies, list):
        return
    for ri, rally in enumerate(rallies):
        if not isinstance(rally, dict):
            continue
        r_where = f'{s_where}.rallies[{ri}]'
        matrix = rally.get('floor_homography')
        if matrix is not None and not is_homography(matrix):
            issues.append(
                (ERROR, f'{r_where}.floor_homography', 'expected a nonsingular finite 3x3 matrix')
            )
        landing = rally.get('landing_suggestion')
        if landing is None:
            continue
        if not isinstance(landing, dict):
            issues.append((ERROR, f'{r_where}.landing_suggestion', 'expected an object or null'))
            continue
        if not is_number(landing.get('t')) or landing['t'] < 0:
            issues.append(
                (ERROR, f'{r_where}.landing_suggestion.t', 'expected a finite number >= 0')
            )
        if landing.get('image_px') is not None and not pixel_in_image(
            landing['image_px'], image_size
        ):
            issues.append(
                (
                    ERROR,
                    f'{r_where}.landing_suggestion.image_px',
                    'expected an in-frame [u, v] or null',
                )
            )
        if not is_point2(landing.get('court_xy_m')):
            issues.append(
                (ERROR, f'{r_where}.landing_suggestion.court_xy_m', 'expected finite [x, y]')
            )


def raw_file_sha256(path):
    """Return the lowercase hex SHA-256 digest of a file's raw bytes."""
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def is_sha256(value):
    """True for a 64-character lowercase hex SHA-256 string."""
    return isinstance(value, str) and len(value) == 64 and all(c in _HEX64 for c in value)


def _shift_time(value, offset_s):
    return round(float(value) - offset_s, 3)


def _own_suggestion(contact, offset_s):
    item = {}
    for key in _CONTACT_COPY_KEYS:
        if key in contact:
            item[key] = contact[key]
    item['t'] = _shift_time(contact['t'], offset_s)
    if 'candidates' in item:
        item['candidates'] = [dict(c) for c in item['candidates']]
    item['review_reasons'] = list(item.get('review_reasons') or [])
    return item


def _opponent_context(contact, offset_s):
    return {
        'id': contact['id'],
        't': _shift_time(contact['t'], offset_s),
        'contact_confidence': contact['contact_confidence'],
        'needs_review': bool(contact['needs_review']),
        'review_reasons': list(contact.get('review_reasons') or []),
    }


def _check_contact_item(item, roster, where, issues):
    if not isinstance(item, dict):
        issues.append((ERROR, where, 'expected an object'))
        return
    cid = item.get('id')
    if type(cid) is not int or cid < 1:
        issues.append((ERROR, f'{where}.id', f'expected an id >= 1, got {cid!r}'))
    if not is_number(item.get('t')) or item['t'] < 0:
        issues.append((ERROR, f'{where}.t', f'expected seconds >= 0, got {item.get("t")!r}'))
    team = item.get('team')
    if team not in ('own', 'unknown'):
        issues.append((ERROR, f'{where}.team', f'expected "own" or "unknown", got {team!r}'))
    jersey = item.get('jersey')
    if jersey is not None and (
        not isinstance(jersey, str) or (roster is not None and jersey not in roster)
    ):
        issues.append((ERROR, f'{where}.jersey', f'unknown roster jersey {jersey!r}'))
    if team == 'unknown' and jersey is not None:
        issues.append((ERROR, f'{where}.jersey', 'unknown-team contacts cannot have a jersey'))
    for key in ('confidence', 'contact_confidence'):
        if not is_confidence(item.get(key)):
            issues.append((ERROR, f'{where}.{key}', f'expected [0, 1], got {item.get(key)!r}'))
    id_conf = item.get('id_confidence')
    if id_conf is not None and not is_confidence(id_conf):
        issues.append(
            (ERROR, f'{where}.id_confidence', f'expected [0, 1] or null, got {id_conf!r}')
        )
    if not isinstance(item.get('needs_review'), bool):
        issues.append((ERROR, f'{where}.needs_review', 'expected true or false'))
    reasons = item.get('review_reasons')
    if not isinstance(reasons, list):
        issues.append((ERROR, f'{where}.review_reasons', 'expected a list'))
    else:
        for reason in reasons:
            if reason not in REVIEW_REASONS:
                issues.append((ERROR, f'{where}.review_reasons', f'unknown reason {reason!r}'))


def validate_suggestions(data, teams_dir=None):
    """Validate a ``va-suggestions`` document (stdlib only)."""
    if not isinstance(data, dict):
        return [(ERROR, '$', 'suggestions.json must be a JSON object')]
    issues = []
    for key in getattr(data, 'duplicate_keys', ()):
        issues.append((ERROR, '$', f'duplicate key "{key}"'))
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}, got {version!r}'))
    if data.get('kind') != KIND:
        issues.append((ERROR, 'kind', f'expected "{KIND}", got {data.get("kind")!r}'))
    phase = data.get('phase')
    if type(phase) is not int or phase != 1:
        issues.append((ERROR, 'phase', f'expected 1 for v1 suggestions, got {phase!r}'))
    issues.extend(forbidden_keys(data))
    roster = None
    dataset = data.get('dataset')
    if not isinstance(dataset, str) or not dataset:
        issues.append((ERROR, 'dataset', 'expected a dataset key'))
    else:
        try:
            roster = load_roster(dataset, teams_dir)
        except (OSError, ValueError) as exc:
            issues.append((ERROR, 'dataset', f'cannot load team.json: {exc}'))
    if not isinstance(data.get('match_file'), str) or not data['match_file']:
        issues.append((ERROR, 'match_file', 'expected a match file stem'))
    if not is_sha256(data.get('source_log_sha256')):
        issues.append((ERROR, 'source_log_sha256', 'expected a 64-hex SHA-256 string'))
    if not is_confidence(data.get('review_threshold')):
        issues.append((ERROR, 'review_threshold', 'expected a number in [0, 1]'))
    sets = data.get('sets')
    if not isinstance(sets, list):
        issues.append((ERROR, 'sets', 'expected a list of sets'))
        return issues
    seen_config_shas = set()
    for si, s_entry in enumerate(sets):
        s_where = f'sets[{si}]'
        if not isinstance(s_entry, dict):
            issues.append((ERROR, s_where, 'expected an object'))
            continue
        if type(s_entry.get('set_index')) is not int or s_entry['set_index'] < 1:
            issues.append((ERROR, f'{s_where}.set_index', 'expected an integer >= 1'))
        if not is_number(s_entry.get('t_offset_s', 0.0)):
            issues.append((ERROR, f'{s_where}.t_offset_s', 'expected a number'))
        _check_geometry(s_entry, s_where, issues)
        rallies = s_entry.get('rallies')
        if not isinstance(rallies, list):
            issues.append((ERROR, f'{s_where}.rallies', 'expected a list of rallies'))
            continue
        for ri, rally in enumerate(rallies):
            r_where = f'{s_where}.rallies[{ri}]'
            if not isinstance(rally, dict):
                issues.append((ERROR, r_where, 'expected an object'))
                continue
            if not isinstance(rally.get('rally_id'), str) or not rally['rally_id']:
                issues.append((ERROR, f'{r_where}.rally_id', 'expected a non-empty string'))
            if type(rally.get('rally_index')) is not int or rally['rally_index'] < 1:
                issues.append((ERROR, f'{r_where}.rally_index', 'expected an integer >= 1'))
            if not is_sha256(rally.get('contacts_sha256')):
                issues.append(
                    (ERROR, f'{r_where}.contacts_sha256', 'expected a 64-hex SHA-256 string')
                )
            corr_sha = rally.get('corrections_sha256')
            if corr_sha is not None and not is_sha256(corr_sha):
                issues.append(
                    (
                        ERROR,
                        f'{r_where}.corrections_sha256',
                        'expected a 64-hex SHA-256 string or null',
                    )
                )
            if isinstance(rally.get('config_sha'), str) and rally['config_sha']:
                seen_config_shas.add(rally['config_sha'])
            run_window = rally.get('run_window')
            if (
                not isinstance(run_window, list)
                or len(run_window) != 2
                or not all(is_number(v) for v in run_window)
                or run_window[0] > run_window[1]
            ):
                issues.append((ERROR, f'{r_where}.run_window', 'expected [start, end]'))
            contacts = rally.get('contacts')
            if not isinstance(contacts, list):
                issues.append((ERROR, f'{r_where}.contacts', 'expected a list'))
            else:
                for ci, item in enumerate(contacts):
                    _check_contact_item(item, roster, f'{r_where}.contacts[{ci}]', issues)
            opp = rally.get('opponent_contacts')
            if not isinstance(opp, list):
                issues.append((ERROR, f'{r_where}.opponent_contacts', 'expected a list'))
            else:
                for oi, item in enumerate(opp):
                    if not isinstance(item, dict) or not is_number(item.get('t')):
                        issues.append((ERROR, f'{r_where}.opponent_contacts[{oi}]', 'bad item'))
    if len(seen_config_shas) > 1:
        issues.append(
            (
                WARN,
                'sets',
                f'rallies come from multiple config_sha values: {sorted(seen_config_shas)}',
            )
        )
    return issues


def _rally_court(camera_file, rally_id, start_t, entry, log):
    if not camera_file.is_file():
        return None
    calibration = entry['court_calibration']
    if start_t is not None:
        try:
            record = read_json(camera_file)
            video_name = Path(entry.get('video_file') or '').name or None
            if record_matches(record, start_t, calibration, video_name) and (
                record.get('rally_id') == rally_id
            ):
                return Court(drifted_calibration_from_record(calibration, record))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            log(f'[WARN] {camera_file}: cannot use camera record ({exc}); using set calibration')
            return None
    log(f'[WARN] {camera_file}: cannot verify camera record for {rally_id}; using set calibration')
    return None


def _landing_suggestion(trajectory_file, doc, contacts_sha, corrections_sha, court, offset, log):
    if not trajectory_file.is_file():
        return None
    if court is None:
        log(
            f'[WARN] {trajectory_file}: no current rally camera record; omitting landing suggestion'
        )
        return None
    try:
        trajectories = read_json(trajectory_file)
    except (OSError, ValueError) as exc:
        log(f'[WARN] {trajectory_file}: {exc}; omitting landing suggestion')
        return None
    issues = validate_trajectories(trajectories, doc, contacts_sha, corrections_sha)
    if has_errors(issues):
        log(f'[WARN] {trajectory_file}: omitting landing suggestion from invalid trajectories')
        for line in format_issues(trajectory_file, issues):
            log(line)
        return None
    segments = trajectories['segments']
    if not segments:
        return None
    last = segments[-1]
    floor = last.get('floor_contact')
    if last['needs_review'] or last['destination']['kind'] != 'floor' or floor is None:
        return None
    t = _shift_time(floor['t'], offset)
    if t < 0:
        log(f'[WARN] {trajectory_file}: landing precedes the set video; omitting suggestion')
        return None
    point = floor['court_xy_m']
    pixel = project_visible(court.to_image, point, (COURT_WIDTH_M / 2, CENTER_Y_M))
    rounded = [round(v, 1) for v in pixel] if pixel is not None else None
    return {
        't': t,
        'image_px': rounded if pixel_in_image(rounded, court.image_size) else None,
        'court_xy_m': point,
    }


def export_suggestions(
    dataset,
    match_file,
    log_path=None,
    rallies_dir=None,
    work_dir=None,
    teams_dir=None,
    manifests_dir=None,
    log=print,
):
    """Build a validated ``va-suggestions`` document for a match from its Phase 1 outputs.

    Args:
        dataset (str): Dataset key such as ``'nova/atlas-chapalita-cup-2026'``.
        match_file (str): Match file stem such as ``'03_arcano'``.
        log_path (str | Path | None): Match log override (defaults to ``teams/``).
        rallies_dir (str | Path | None): Folder of ``sN-rM.contacts.json`` files.
        work_dir (str | Path | None): Override of ``video_ai/work``.
        teams_dir (str | Path | None): Override of ``teams/`` (tests).
        manifests_dir (str | Path | None): Override of ``video_ai/manifests`` (tests).
        log (callable): Receives diagnostics for unusable optional rally artifacts.

    Returns:
        dict: Validated ``va-suggestions`` document.

    Raises:
        FileNotFoundError: No ``*.contacts.json`` files found for this match.
        ValueError: Manifest, contacts or suggestions validation failed.
    """
    log_file = Path(log_path) if log_path else match_log_path(dataset, match_file, teams_dir)
    log_text = log_file.read_text(encoding='utf-8')
    source_log_sha256 = raw_file_sha256(log_file)
    manifest_path = default_manifest_path(dataset, match_file, manifests_dir)
    manifest = None
    if manifest_path.is_file():
        manifest, m_issues = load_manifest(manifest_path, check_video=False, teams_dir=teams_dir)
        if manifest is None or has_errors(m_issues):
            raise ValueError('\n'.join(format_issues(str(manifest_path), m_issues)))
    roster = sorted(load_roster(dataset, teams_dir), key=lambda j: (len(j), j))
    replay_sets = parse_log(log_text)['replay']['sets']
    rotations = {r['set']: r for r in analyze_match(log_text, manifest)}
    rallies_root = (
        Path(rallies_dir)
        if rallies_dir
        else Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    )
    camera_root = (
        Path(work_dir, *dataset.split('/'), match_file, 'detections')
        if work_dir is not None
        else rallies_root.parent / 'detections'
    )

    out_sets = []
    generator = None
    review_threshold = 0.6
    for replay_set in replay_sets:
        set_index = replay_set['number']
        entry = get_set(manifest, set_index) if manifest else None
        calibration = (entry or {}).get('court_calibration')
        set_court = Court(calibration) if calibration else None
        set_fps = None
        offset_s = float((entry or {}).get('t_offset_s') or 0.0)
        yt_url = replay_set['source'].get('youtube_url') or (entry or {}).get('youtube_url')
        video_id = youtube_video_id(yt_url) if yt_url else None
        rotation_info = rotations.get(set_index) or {}
        rotation_rows = rotation_info.get('rallies') or []

        out_rallies = []
        for idx, rally in enumerate(replay_set['source']['rallies'], 1):
            contacts_file = rallies_root / f's{set_index}-r{idx}.contacts.json'
            if not contacts_file.is_file():
                continue
            contacts_sha256 = raw_file_sha256(contacts_file)
            corr_file = corrections_path(contacts_file)
            corrections_sha256 = raw_file_sha256(corr_file) if corr_file.is_file() else None
            doc, c_issues = load_contacts(contacts_file, use_corrections=True, teams_dir=teams_dir)
            if doc is None or has_errors(c_issues):
                raise ValueError('\n'.join(format_issues(str(contacts_file), c_issues)))
            video = doc.get('video') or {}
            rally_fps = video.get('fps')
            if set_court is not None:
                if set_fps is None:
                    set_fps = float(rally_fps)
                elif abs(set_fps - rally_fps) > 0.01:
                    raise ValueError(
                        f'{contacts_file}: inconsistent fps in set {set_index}: '
                        f'{set_fps} vs {rally_fps}'
                    )
            if calibration and video.get('width') and video.get('height'):
                actual_size = [video['width'], video['height']]
                if actual_size != calibration['image_size']:
                    raise ValueError(
                        f'{contacts_file}: video image_size {actual_size} does not match '
                        f'set {set_index} court_calibration {calibration["image_size"]}'
                    )
            if generator is None:
                gen = doc.get('generator') or {}
                generator = {
                    'contacts_schema_version': doc['schema_version'],
                    'decoder_version': gen.get('version'),
                    'config_sha': gen.get('config_sha'),
                    'models': dict(gen.get('models') or {}),
                }
                review_threshold = doc['review_threshold']
            stamps = rally.get('timestamps') or []
            window = (
                [stamps[0]['start'], stamps[0]['end']]
                if stamps and stamps[0].get('end') is not None
                else None
            )
            raw_rw = (doc.get('rally') or {}).get('run_window')
            if raw_rw:
                run_window = [_shift_time(raw_rw[0], offset_s), _shift_time(raw_rw[1], offset_s)]
            elif window:
                run_window = list(window)
            else:
                run_window = [0.0, 0.0]
            rot_row = rotation_rows[idx - 1] if idx - 1 < len(rotation_rows) else {}
            start_t = stamps[0]['start'] if stamps else run_window[0]
            own_side = own_side_at(entry, start_t + offset_s) if entry else None
            own_items = [
                _own_suggestion(c, offset_s)
                for c in doc['contacts']
                if c['team'] in ('own', 'unknown')
            ]
            opp_items = [
                _opponent_context(c, offset_s) for c in doc['contacts'] if c['team'] == 'opponent'
            ]
            rally_id = (doc.get('rally') or {}).get(
                'rally_id'
            ) or f'{match_file}:s{set_index}-r{idx}'
            rally_item = {
                'rally_id': rally_id,
                'rally_index': idx,
                'window': window,
                'run_window': run_window,
                'own_side': own_side,
                'serving': rot_row.get('serving'),
                'rotation_status': rotation_info.get('rotation_status', 'unknown'),
                'config_sha': (doc.get('generator') or {}).get('config_sha'),
                'contacts_sha256': contacts_sha256,
                'corrections_sha256': corrections_sha256,
                'contacts_file': contacts_file.name,
                'contacts': own_items,
                'opponent_contacts': opp_items,
            }
            if set_court is not None:
                local_id = f's{set_index}-r{idx}'
                rally_court = _rally_court(
                    camera_root / f'{local_id}.camera.json',
                    f'{match_file}:{local_id}',
                    start_t + offset_s if stamps else None,
                    entry,
                    log,
                )
                if rally_court is not None and rally_court.to_court != set_court.to_court:
                    rally_item['floor_homography'] = rally_court.to_court
                rally_item['landing_suggestion'] = _landing_suggestion(
                    rallies_root / f'{local_id}.trajectories.json',
                    doc,
                    contacts_sha256,
                    corrections_sha256,
                    rally_court,
                    offset_s,
                    log,
                )
            out_rallies.append(rally_item)
        if out_rallies:
            set_item = {
                'set_index': set_index,
                'video_id': video_id,
                'video_file': (entry or {}).get('video_file'),
                't_offset_s': offset_s,
                'rallies': out_rallies,
            }
            if set_court is not None:
                set_item.update(
                    {
                        'image_size': list(calibration['image_size']),
                        'calibration_sha256': _calibration_sha256(calibration),
                        'floor_homography': set_court.to_court,
                        'own_side': entry['own_side_at_start'],
                    }
                )
                if set_fps is not None:
                    set_item['fps'] = set_fps
            out_sets.append(set_item)

    if not out_sets:
        raise FileNotFoundError(f'no contacts.json files found in {rallies_root}')

    result = {
        'schema_version': SCHEMA_VERSION,
        'kind': KIND,
        'phase': 1,
        'dataset': dataset,
        'match_file': match_file,
        'source_log_sha256': source_log_sha256,
        'roster': roster,
        'generator': generator,
        'review_threshold': review_threshold,
        'sets': out_sets,
    }
    issues = validate_suggestions(result, teams_dir=teams_dir)
    if has_errors(issues):
        raise ValueError('\n'.join(format_issues('suggestions.json', issues)))
    return result


def read_suggestions(path):
    """Read a JSON suggestions file."""
    return read_json(path)
