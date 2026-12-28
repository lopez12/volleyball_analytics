"""Export an approximate court reconstruction from cached Phase 1/2 evidence (#78 M2)."""

import math
import zlib
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

from analytics import parse_log, touch_review_sidecar_path, youtube_video_id
from replay_court import COURT_HZ, COURT_MAX_PREROLL_S
from video_ai.ballistics import GRAVITY_MPS2
from video_ai.camera import drifted_calibration_from_record, record_matches
from video_ai.common import (
    WORK_DIR,
    format_issues,
    has_errors,
    is_confidence,
    is_number,
    match_log_path,
    read_json,
)
from video_ai.contacts import corrections_path, load_contacts
from video_ai.court import COURT_LENGTH_M, COURT_WIDTH_M, Court, side_of, team_frame
from video_ai.detect import read_detections
from video_ai.landings import landing_for_rally, read_landings, validate_landings
from video_ai.manifest import (
    deciding_set_switch,
    default_manifest_path,
    get_set,
    load_manifest,
    net_height,
    own_side_at,
)
from video_ai.phase1 import ground_all, in_play_area, params_with
from video_ai.tracking import MAX_GAP, track_players
from video_ai.trajectories import file_sha256, validate_trajectories

_UNUSABLE_FLIGHT_REASONS = frozenset(
    {'ball_lost', 'fit_failed', 'offscreen', 'calibration_uncertain'}
)


def _time(value, offset):
    return round(value - offset, 3)


def _xy(point, own_side):
    return [round(value, 2) for value in team_frame(*point, own_side)]


def _flight_fit(fit, own_side, offset):
    if fit is None:
        return None
    x, y, z = fit['p0_m']
    vx, vy, vz = fit['v0_mps']
    return {
        't0': _time(fit['t0'], offset),
        'p0_m': [*_xy((x, y), own_side), z],
        'v0_mps': [-vx, -vy, vz] if own_side == 'far' else [vx, vy, vz],
        'g_mps2': GRAVITY_MPS2,
    }


def _model_floor(segment):
    floor = segment.get('floor_contact')
    if (
        segment['destination']['kind'] == 'floor'
        and not segment['needs_review']
        and floor is not None
        and not floor['extrapolated']
        and segment['t_start'] <= floor['t'] <= segment['t_end']
    ):
        return floor
    return None


def _supported_end(segment, final, model_floor, offset):
    kind = segment['destination']['kind']
    last_t = segment['fit'].get('last_inlier_t')
    if kind == 'next_contact':
        t_end = segment['t_end']
        floor = segment.get('floor_contact')
        if floor is not None:
            if (
                not segment['needs_review']
                and not floor.get('extrapolated')
                and is_number(floor.get('t'))
                and segment['t_start'] <= floor['t'] <= t_end
            ):
                return _time(min(t_end, floor['t']), offset), 'floor'
            if is_number(last_t):
                return _time(min(t_end, last_t), offset), 'unknown'
            return None, 'unknown'
        return _time(t_end, offset), kind
    if kind == 'net' and segment.get('net_crossing') is not None:
        return _time(segment['net_crossing']['t'], offset), kind
    if final and model_floor is not None:
        return _time(model_floor['t'], offset), 'floor'
    # Older trajectory files do not record the last inlier. Do not extend these
    # unresolved flights into the post-rally window on the strength of the fit alone.
    if is_number(last_t):
        return _time(last_t, offset), 'unknown'
    return None, 'unknown'


def build_ball_timeline(
    segments,
    window,
    own_side,
    *,
    offset_s=0.0,
    human_landing=None,
    min_confidence=0.0,
    reject_reasons=_UNUSABLE_FLIGHT_REASONS,
):
    """Return ball pieces, net crossings and the optional floor marker for a checked rally.

    Phase 2 segment times use the local video clock; window bounds and a human mark already
    use the replay clock. A human mark, including an explicit non-floor label, suppresses the
    model floor marker. A manual time can shorten a flight but cannot extend a fit past its
    validated range. ``segments`` and ``human_landing`` must already be validated.
    """
    start, end = window
    usable = [
        _flight_fit(segment.get('fit'), own_side, offset_s)
        if segment['confidence'] >= min_confidence
        and not reject_reasons.intersection(segment['review_reasons'])
        else None
        for segment in segments
    ]
    model_floor = (
        _model_floor(segments[-1]) if usable and usable[-1] and human_landing is None else None
    )
    terminal_t = (
        human_landing.get('t')
        if human_landing is not None and human_landing['kind'] in ('floor', 'net')
        else None
    )
    if terminal_t is not None and not start <= terminal_t <= end:
        terminal_t = None

    ball, crossings = [], []
    for index, (segment, fit) in enumerate(zip(segments, usable, strict=True)):
        if fit is None:
            continue
        final = index == len(segments) - 1
        to_t, kind = _supported_end(segment, final, model_floor, offset_s)
        if to_t is None:
            continue
        from_t = max(start, _time(segment['t_start'], offset_s))
        segment_end = min(end, _time(segment['t_end'], offset_s), to_t)
        if terminal_t is not None:
            segment_end = min(segment_end, terminal_t)
        if segment_end <= from_t:
            continue
        ball.append(
            {
                'segment_contact_id': segment['contact_id'],
                'from_t': from_t,
                'to_t': segment_end,
                'kind': kind if to_t == segment_end else 'unknown',
                'needs_review': segment['needs_review'],
                'fit': fit,
            }
        )
        crossing = segment.get('net_crossing')
        if crossing is not None:
            t = _time(crossing['t'], offset_s)
            if from_t <= t <= segment_end:
                x = crossing['x_m']
                crossings.append(
                    {
                        't': t,
                        'x_m': round(COURT_WIDTH_M - x, 2) if own_side == 'far' else x,
                        'height_above_tape_m': crossing['height_above_tape_m'],
                        'between_antennae': crossing['between_antennae'],
                        'segment_contact_id': segment['contact_id'],
                    }
                )

    landing = None
    if human_landing is not None and human_landing['kind'] == 'floor':
        point = human_landing.get('court_xy_m')
        if terminal_t is not None and point is not None:
            landing = {'t': terminal_t, 'court_xy_m': _xy(point, own_side), 'source': 'human'}
    elif model_floor is not None:
        t = _time(model_floor['t'], offset_s)
        if start <= t <= end:
            landing = {
                't': t,
                'court_xy_m': _xy(model_floor['court_xy_m'], own_side),
                'source': 'model',
            }
    return {'ball': ball, 'net_crossings': crossings, 'landing': landing}


def _sample_records(frames, window, fps, step, offset):
    """Nearest actual record per grid time, without filling a dropped detection frame."""
    frame_numbers = [record['f'] for record in frames]
    start, end = window
    indices = []
    for n in range(math.floor((end - start) * COURT_HZ + 1e-8) + 1):
        frame = (start + n / COURT_HZ + offset) * fps
        i = bisect_left(frame_numbers, frame)
        options = [
            j
            for j in (i - 1, i)
            if 0 <= j < len(frames) and start <= _time(frame_numbers[j] / fps, offset) <= end
        ]
        best = min(options, key=lambda j: abs(frame_numbers[j] - frame), default=None)
        if best is not None and abs(frame_numbers[best] - frame) > step / 2 + fps * 0.001:
            best = None
        indices.append(best)
    return indices


def _track_points(track, grounded, step, params):
    """Use a stable half and split tracks when the cached frames jump over an occlusion."""
    tid = track['id']
    points, last_frame = {}, None
    for index, frame, _ in track['frames']:
        if last_frame is not None and frame - last_frame > (MAX_GAP + 1) * step:
            if points:
                yield points
            points = {}
        last_frame = frame
        point, clipped = grounded[index, tid]
        if point is None or clipped or not all(map(is_number, point)):
            continue
        side = side_of(point[1])
        if in_play_area(point, side, params) and point[1] <= COURT_LENGTH_M - params['min_y_m']:
            points[index] = (point, side)
    if points:
        yield points


def _confirmed_jersey(contact, threshold):
    confidence = contact.get('id_confidence')
    if contact['team'] == 'own' and (
        contact['source'] == 'human'
        or (not contact['needs_review'] and confidence is not None and confidence >= threshold)
    ):
        return contact['jersey']
    return None


def build_players(
    detections,
    court,
    contacts_doc,
    segments,
    window,
    own_side,
    offset_s=0.0,
    resolution_source='model',
):
    """Ground and sample checked tracks; label only corroborated, consistent own identities."""
    frames = [dict(record) for record in detections['frames']]
    fps, step = detections['fps'], detections['frame_step']
    params = params_with((contacts_doc.get('generator') or {}).get('params'))
    tracks = track_players(frames)
    grounded = ground_all(tracks, court, court.image_size[1], fps, step, params)
    sample = _sample_records(frames, window, fps, step, offset_s)
    frame_numbers = [record['f'] for record in frames]
    by_track = defaultdict(list)
    segments_by_id = {s['contact_id']: s for s in segments}
    for contact in contacts_doc['contacts']:
        if contact['track_id'] is not None and _time(contact['t'], offset_s) <= window[1]:
            by_track[contact['track_id']].append(contact)

    resolved_labels = resolution_source in ('review', 'log_aligned')
    players = []
    marker_points = {}
    for track in tracks:
        for points in _track_points(track, grounded, step, params):
            sides = {side for _, side in points.values()}
            if len(sides) != 1:
                continue
            team = 'own' if own_side in sides else 'opponent'
            from_i, to_i = min(points), max(points)
            claims, matches = set(), []
            for c in by_track[track['id']]:
                pos = bisect_left(frame_numbers, c['frame'])
                candidates = [
                    i
                    for i in (pos - 1, pos)
                    if 0 <= i < len(frame_numbers) and abs(frame_numbers[i] - c['frame']) <= step
                ]
                index = (
                    min(candidates, key=lambda i: abs(frame_numbers[i] - c['frame']))
                    if candidates
                    else None
                )
                if index is None or not from_i <= index <= to_i:
                    continue
                jersey = (
                    c.get('jersey')
                    if (resolved_labels and c['team'] == 'own')
                    else _confirmed_jersey(c, contacts_doc['review_threshold'])
                )
                if jersey is not None:
                    claims.add(jersey)
                segment = segments_by_id.get(c['id'])
                if index not in points or c['team'] != team:
                    continue
                point = points[index][0]
                if segment is not None:
                    reference = segment['origin'].get('court_xy_m')
                    if reference is not None and math.dist(point, reference) <= 0.02:
                        matches.append((c['id'], jersey, _xy(point, own_side)))
                elif resolved_labels:
                    matches.append((c['id'], jersey, _xy(point, own_side)))

            jersey = None
            if team == 'own' and len(claims) == 1 and any(j for _, j, _ in matches):
                (jersey,) = claims
            for cid, confirmed, point in matches:
                marker_points[cid] = (point, jersey if confirmed == jersey else None)
            xy_dm = [
                [round(v * 10) for v in _xy(points[i][0], own_side)] if i in points else None
                for i in sample
            ]
            while xy_dm and xy_dm[-1] is None:
                xy_dm.pop()
            if xy_dm:
                players.append({'team': team, 'jersey': jersey, 'xy_dm': xy_dm})
    return players, marker_points


def _cached_court(path, rally_id, video_name, calibration, start):
    record = read_json(path)
    if (
        not record_matches(record, start, calibration, video_name)
        or record.get('rally_id') != rally_id
    ):
        raise ValueError(
            f'{path.name}: camera record does not match the rally, calibration and video'
        )
    corr = record.get('correlation')
    if (
        record.get('error')
        or not is_confidence(corr)
        or not is_confidence(record.get('min_correlation'))
        or corr == 0
        or corr < record['min_correlation']
        or not is_number(record.get('shift_px'))
    ):
        raise ValueError(f'{path.name}: camera registration is untrusted')
    try:
        court = Court(drifted_calibration_from_record(calibration, record))
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise ValueError(f'{path.name}: malformed camera warp ({exc})') from exc
    return court, record


def _check_detections(detections, contacts_doc, video_name, size):
    if not isinstance(detections, dict):
        raise ValueError('detections must be an object')
    gen = contacts_doc.get('generator') or {}
    if (
        detections.get('video') != video_name
        or Path(contacts_doc['video']['file']).name != video_name
        or detections.get('image_size') != list(size)
        or detections.get('window') != contacts_doc['rally']['run_window']
        or detections.get('model') != (gen.get('models') or {}).get('players_ball_touch')
        or not is_number(detections.get('fps'))
        or abs(detections['fps'] - contacts_doc['video']['fps']) > 0.01
    ):
        raise ValueError('detections do not match the Phase 1 window, model, video or calibration')
    step = detections.get('frame_step')
    frames = detections.get('frames')
    if type(step) is not int or step < 1 or not isinstance(frames, list) or not frames:
        raise ValueError('detections require a positive frame_step and nonempty frames')
    previous = -1
    for frame in frames:
        index = frame.get('f') if isinstance(frame, dict) else None
        if type(index) is not int or index <= previous or not isinstance(frame.get('p'), list):
            raise ValueError('detection frames must have increasing frame ids and player boxes')
        for box in frame['p']:
            if not (isinstance(box, list) and len(box) == 6 and all(map(is_number, box))):
                raise ValueError(f'invalid player box at frame {index}')
        previous = index


def _read_segments(path, contacts_path, contacts_doc, detections_path, camera_path, record, log):
    if not path.is_file():
        log(f'[WARN] {path.name}: no Phase 2 fit cache; exporting players and touches only')
        return []
    doc = read_json(path)
    correction = corrections_path(contacts_path)
    corr_sha = file_sha256(correction) if correction.is_file() else None
    issues = validate_trajectories(doc, contacts_doc, file_sha256(contacts_path), corr_sha)
    if has_errors(issues):
        raise ValueError('\n'.join(format_issues(path.name, issues)))
    camera = doc.get('camera')
    camera_sha = doc['inputs'].get('camera_sha256')
    if (
        any(
            doc.get(key) != contacts_doc.get(key)
            for key in ('dataset', 'match_file', 'set_index', 'rally')
        )
        or doc['inputs'].get('detections_sha256') != file_sha256(detections_path)
        or (camera_sha is not None and camera_sha != file_sha256(camera_path))
        or not isinstance(camera, dict)
        or camera.get('calibration_trusted') is not True
        or camera.get('drift_shift_px') != round(record['shift_px'], 1)
        or camera.get('drift_correlation') != round(record['correlation'], 3)
    ):
        raise ValueError(f'{path.name}: Phase 2 inputs, calibration or camera record are stale')
    for segment, contact in zip(doc['segments'], contacts_doc['contacts'], strict=True):
        if segment['contact_id'] != contact['id'] or abs(segment['t_start'] - contact['t']) > 0.001:
            raise ValueError(f'{path.name}: fit start does not match contact {contact["id"]}')
    return doc['segments']


def _ball_xy_at(contact_id, t_replay, segments, own_side, offset, min_flight_confidence):
    """Estimate ball ``[x, y]`` (team frame) at ``t_replay`` from usable adjacent flights."""

    def _eval(seg):
        if seg is None or seg.get('fit') is None:
            return None
        if seg['confidence'] < min_flight_confidence:
            return None
        if _UNUSABLE_FLIGHT_REASONS.intersection(seg.get('review_reasons') or ()):
            return None
        fit = _flight_fit(seg['fit'], own_side, offset)
        dt = float(t_replay) - float(fit['t0'])
        x = fit['p0_m'][0] + fit['v0_mps'][0] * dt
        y = fit['p0_m'][1] + fit['v0_mps'][1] * dt
        if math.isfinite(x) and math.isfinite(y) and -5.0 <= x <= 14.0 and -5.0 <= y <= 23.0:
            return [round(x, 2), round(y, 2)]
        return None

    outgoing = next((s for s in segments if s['contact_id'] == contact_id), None)
    point = _eval(outgoing)
    if point is not None:
        return point
    incoming = next(
        (
            s
            for s in segments
            if (s.get('destination') or {}).get('kind') == 'next_contact'
            and (s.get('destination') or {}).get('contact_id') == contact_id
        ),
        None,
    )
    return _eval(incoming)


def _touch_markers(
    doc,
    marker_points,
    window,
    offset,
    *,
    touch_source='model',
    segments=(),
    own_side='near',
    min_flight_confidence=0.0,
):
    markers = []
    for contact in doc['contacts']:
        t = _time(contact['t'], offset)
        if not window[0] <= t <= window[1]:
            continue
        if (
            touch_source == 'model'
            and contact['source'] != 'human'
            and contact['contact_confidence'] < doc['review_threshold']
        ):
            continue
        point, jersey = marker_points.get(contact['id'], (None, None))
        if touch_source in ('review', 'log_aligned'):
            jersey = contact['jersey'] if contact['team'] == 'own' else None
        elif contact['source'] == 'human':
            jersey = _confirmed_jersey(contact, doc['review_threshold'])
        if point is None:
            point = _ball_xy_at(contact['id'], t, segments, own_side, offset, min_flight_confidence)
        markers.append(
            {
                't': t,
                'team': contact['team'],
                'jersey': jersey,
                'court_xy_m': point,
                'segment_contact_id': contact['id'],
                'source': touch_source,
            }
        )
    return markers


def _export_rally(
    rally,
    contacts_path,
    entry,
    identity,
    landings,
    teams_dir,
    min_flight_confidence,
    log,
    *,
    prev_end=0.0,
    is_resolved=False,
):
    dataset, match, set_index = identity
    local_id = rally['id']
    rally_id = f'{match}:{local_id}'
    contacts_doc, issues = load_contacts(
        contacts_path, use_corrections=not is_resolved, teams_dir=teams_dir
    )
    if contacts_doc is None or has_errors(issues):
        raise ValueError('\n'.join(format_issues(contacts_path.name, issues)))
    if (
        contacts_doc['dataset'],
        contacts_doc['match_file'],
        contacts_doc['set_index'],
    ) != identity or (contacts_doc.get('rally') or {}).get('rally_id') != rally_id:
        raise ValueError(f'{contacts_path.name}: contacts belong to a different match or rally')

    resolution = contacts_doc.get('resolution') if is_resolved else None
    touch_source = (
        resolution.get('source', 'model')
        if isinstance(resolution, dict)
        and resolution.get('source') in ('review', 'log_aligned', 'model')
        else 'model'
    )

    calibration = entry['court_calibration']
    video_name = Path(entry['video_file']).name
    offset = entry.get('t_offset_s', 0.0)
    window = (rally['start'], rally['end'])
    own_side = own_side_at(entry, window[0])
    cache = contacts_path.parent.parent / 'detections'
    camera_path = cache / f'{local_id}.camera.json'
    court, record = _cached_court(
        camera_path, rally_id, video_name, calibration, window[0] + offset
    )
    detections_path = cache / f'{local_id}.json.gz'
    detections = read_detections(detections_path)
    _check_detections(detections, contacts_doc, video_name, court.image_size)
    traj_name = (
        f'{local_id}.resolved.trajectories.json' if is_resolved else f'{local_id}.trajectories.json'
    )
    try:
        segments = _read_segments(
            contacts_path.with_name(traj_name),
            contacts_path,
            contacts_doc,
            detections_path,
            camera_path,
            record,
            log,
        )
    except (OSError, ValueError) as exc:
        log(f'[WARN] {rally_id}: omitting stale or invalid trajectory evidence: {exc}')
        segments = []

    human = None
    if landings is not None:
        # Feed the landing reader the current calibration, not the cached coordinates in the label.
        geometry = {
            'dataset': dataset,
            'match_file': match,
            'sets': [
                {
                    'set_index': set_index,
                    'image_size': list(court.image_size),
                    'floor_homography': court.to_court,
                }
            ],
        }
        human = landing_for_rally(landings, geometry, set_index, rally['number'])
        if human is not None and human['kind'] == 'floor' and human['court_xy_m'] is None:
            log(f'[WARN] {rally_id}: cannot reproject human floor click; model landing suppressed')

    human_t = (human or {}).get('t')
    window_end = window[1]
    if human is not None and human_t is not None:
        if not window[0] <= human_t <= window_end:
            log(f'[WARN] {rally_id}: human mark outside @t: window; model landing suppressed')
        elif human['kind'] in ('floor', 'net'):
            window_end = human_t

    rw = (contacts_doc.get('rally') or {}).get('run_window') or [window[0], window[1]]
    min_t0 = max(
        0.0, float(prev_end), float(window[0]) - COURT_MAX_PREROLL_S, float(rw[0]) - offset
    )
    kept_times = []
    for c in contacts_doc['contacts']:
        ct = _time(c['t'], offset)
        if not min_t0 <= ct <= window_end:
            continue
        if (
            touch_source == 'model'
            and c['source'] != 'human'
            and c['contact_confidence'] < contacts_doc['review_threshold']
        ):
            continue
        kept_times.append(ct)
    rally_t0 = round(min(float(window[0]), min(kept_times)), 3) if kept_times else float(window[0])
    display_window = (rally_t0, window_end)

    players, marker_points = build_players(
        detections,
        court,
        contacts_doc,
        segments,
        display_window,
        own_side,
        offset,
        resolution_source=touch_source,
    )
    return {
        'rally_id': local_id,
        't0': rally_t0,
        'players': players,
        'touches': _touch_markers(
            contacts_doc,
            marker_points,
            display_window,
            offset,
            touch_source=touch_source,
            segments=segments,
            own_side=own_side,
            min_flight_confidence=min_flight_confidence,
        ),
        **build_ball_timeline(
            segments,
            display_window,
            own_side,
            offset_s=offset,
            human_landing=human,
            min_confidence=min_flight_confidence,
        ),
    }


def _stale_resolved_reason(resolved_path, raw_path, review_sha, offset_s):
    """Return a short staleness reason when ``resolved_path`` no longer matches its inputs."""
    try:
        doc = read_json(resolved_path)
    except (OSError, ValueError):
        return 'unreadable resolved file'
    resolution = doc.get('resolution') if isinstance(doc, dict) else None
    if not isinstance(resolution, dict):
        return 'missing resolution metadata'
    if not raw_path.is_file():
        return f'missing {raw_path.name}'
    if resolution.get('contacts_sha256') != file_sha256(raw_path):
        return 'contacts.json changed'
    if resolution.get('source') == 'review' or 'review_sha256' in resolution:
        if review_sha is None or resolution.get('review_sha256') != review_sha:
            return 'touch-review.json changed'
    res_offset = resolution.get('t_offset_s')
    if not is_number(res_offset) or abs(float(res_offset) - float(offset_s)) > 1e-6:
        return 'set t_offset_s changed'
    return None


def export_court(
    dataset,
    match_file,
    *,
    work_dir=None,
    teams_dir=None,
    manifests_dir=None,
    min_flight_confidence=0.0,
    use_resolved=True,
    log=print,
):
    """Build a win/outcome-free court sidecar; skip unusable caches with a diagnostic.

    Prefers sibling ``sN-rM.resolved.json`` (and paired ``.resolved.trajectories.json``) when
    ``use_resolved`` is true; falls back to raw ``sN-rM.contacts.json``. Only watch-eligible
    sets with checked data are exported. No cache or video is written.
    """
    if not is_confidence(min_flight_confidence):
        raise ValueError('min_flight_confidence must be between 0 and 1')
    log_path = match_log_path(dataset, match_file, teams_dir)
    replay_sets = parse_log(log_path.read_text(encoding='utf-8'))['replay']['sets']
    manifest_path = default_manifest_path(dataset, match_file, manifests_dir)
    manifest, issues = load_manifest(manifest_path, check_video=False, teams_dir=teams_dir)
    if manifest is None or has_errors(issues):
        raise ValueError('\n'.join(format_issues(manifest_path, issues)))
    if (manifest['dataset'], manifest['match_file']) != (dataset, match_file):
        raise ValueError(f'{manifest_path.name}: manifest does not match the requested match')
    landings_path = log_path.parent.parent / 'video' / f'{match_file}.landings.json'
    landings = None
    if landings_path.is_file():
        landings = read_landings(landings_path)
        issues = validate_landings(landings)
        if has_errors(issues):
            raise ValueError('\n'.join(format_issues(landings_path, issues)))
        if landings['match_file'] != match_file or landings.get('dataset') not in (None, dataset):
            raise ValueError(f'{landings_path.name}: labels belong to a different match or dataset')

    review_path = touch_review_sidecar_path(log_path)
    review_sha = file_sha256(review_path) if review_path.is_file() else None
    cache = Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    out_sets = []
    for replay_set in replay_sets:
        number = replay_set['number']
        if not replay_set['eligible']:
            log(f'[WARN] set {number}: the match log is not eligible for watch playback')
            continue
        prev_end = 0.0
        cached_rallies = []
        for rally in replay_set['rallies']:
            resolved_path = cache / f'{rally["id"]}.resolved.json'
            raw_path = cache / f'{rally["id"]}.contacts.json'
            if use_resolved and resolved_path.is_file():
                cached_rallies.append((rally, resolved_path, prev_end, True))
            elif raw_path.is_file():
                cached_rallies.append((rally, raw_path, prev_end, False))
            prev_end = rally['end']
        if not cached_rallies:
            continue
        entry = get_set(manifest, number)
        if not entry or not entry.get('court_calibration') or not entry.get('video_file'):
            log(f'[WARN] set {number}: no calibrated set video in the manifest')
            continue
        if (
            entry.get('youtube_url')
            and youtube_video_id(entry['youtube_url']) != replay_set['video_id']
        ):
            log(f'[WARN] set {number}: manifest and log refer to different YouTube videos')
            continue
        if not entry.get('side_changes'):
            switch = deciding_set_switch(replay_set)
            if switch is not None:
                entry = {**entry, 'side_changes': [switch]}
        rallies = []
        for rally, path, p_end, is_resolved in cached_rallies:
            if is_resolved:
                raw_path = cache / f'{rally["id"]}.contacts.json'
                stale = _stale_resolved_reason(
                    path, raw_path, review_sha, entry.get('t_offset_s', 0.0)
                )
                if stale is not None:
                    if raw_path.is_file():
                        log(
                            f'[WARN] {rally["id"]}: resolved touches are stale '
                            f'({stale}; re-run resolve-touches); falling back to raw contacts'
                        )
                        path = raw_path
                        is_resolved = False
                    else:
                        log(
                            f'[WARN] {rally["id"]}: resolved touches are stale '
                            f'({stale}; re-run resolve-touches); skipping rally'
                        )
                        continue
            try:
                item = _export_rally(
                    rally,
                    path,
                    entry,
                    (dataset, match_file, number),
                    landings,
                    teams_dir,
                    min_flight_confidence,
                    log,
                    prev_end=p_end,
                    is_resolved=is_resolved,
                )
            except (OSError, EOFError, ValueError, zlib.error) as exc:
                log(f'[WARN] {rally["id"]}: skipping unusable rally evidence: {exc}')
                continue
            if any(item[key] for key in ('players', 'touches', 'ball', 'landing')):
                rallies.append(item)
            else:
                log(f'[WARN] {rally["id"]}: no usable evidence inside the rally window')
        if rallies:
            out_sets.append(
                {
                    'set': number,
                    'video_id': replay_set['video_id'],
                    'hz': COURT_HZ,
                    'rallies': rallies,
                }
            )
    if not out_sets:
        raise ValueError(f'no usable court evidence in {cache}')
    return {
        'schema_version': 1,
        'kind': 'va-court',
        'match': match_file,
        'court': {
            'length_m': COURT_LENGTH_M,
            'width_m': COURT_WIDTH_M,
            'own_half': 'bottom',
            'net_height_m': net_height(manifest),
        },
        'sets': out_sets,
    }
