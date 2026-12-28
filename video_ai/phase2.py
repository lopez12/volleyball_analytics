"""Phase 2 per-rally driver: contacts + cached detections -> trajectories.json (+ top-down SVG).

For every rally of a sample (``sample-rallies``) that Phase 1 already ran (``run-rallies``):

1. loads the rally's ``contacts.json`` (with ``*.corrections.json`` merged unless disabled)
   and the cached ball/player detections; Phase 2 never re-detects;
2. rebuilds the drift-corrected calibration from the rally's camera sidecar
   (``<sN-rM>.camera.json``, schema 3) and the match's pinhole camera (``camera_model``);
   a stale or missing sidecar is an error unless ``refresh_camera`` re-measures it, which
   needs the video and the OpenCV extras;
3. fits every contact's flight (``trajectories.build_trajectories``), validates the result
   and writes ``work/<dataset>/<match>/rallies/<sN-rM>.trajectories.json``;
4. optionally draws a top-down SVG of the rally beside it (``topdown.py``).

Everything except the camera refresh and the overlay strips (`strip`) is standard library
only.
"""

import math
import time
from pathlib import Path

from video_ai.ballistics import BALL_RADIUS_M, GRAVITY_MPS2
from video_ai.camera_model import Camera, resolve_focal
from video_ai.common import format_issues, has_errors, read_json, write_json, write_text
from video_ai.compare import rally_contacts_path, review_targets
from video_ai.contacts import corrections_path, load_contacts
from video_ai.court import (
    ANTENNA_HEIGHT_ABOVE_NET_M,
    CENTER_Y_M,
    COURT_LINES,
    COURT_WIDTH_M,
    Court,
)
from video_ai.detect import read_detections
from video_ai.manifest import net_height, own_side_at
from video_ai.phase1 import params_with
from video_ai.pipeline import MatchContext, camera_record_path, detections_path, ensure_drift
from video_ai.trajectories import (
    DEFAULT_PARAMS,
    build_trajectories,
    file_sha256,
    validate_trajectories,
)


class StaleCameraError(ValueError):
    """The rally's camera sidecar is missing or belongs to another start, video or calibration."""


def trajectories_path(dataset, rally_id, work_dir=None):
    """Return the trajectories file beside the rally's contacts file."""
    contacts = rally_contacts_path(dataset, rally_id, work_dir)
    return contacts.with_name(contacts.name.replace('.contacts.json', '.trajectories.json'))


def resolved_trajectories_path(dataset, rally_id, work_dir=None):
    """Return the resolved trajectories file beside ``sN-rM.resolved.json``."""
    contacts = rally_contacts_path(dataset, rally_id, work_dir)
    return contacts.with_name(
        contacts.name.replace('.contacts.json', '.resolved.trajectories.json')
    )


def topdown_path(dataset, rally_id, work_dir=None):
    """Return the top-down SVG beside the rally's trajectories file."""
    path = trajectories_path(dataset, rally_id, work_dir)
    return path.with_name(path.name.replace('.trajectories.json', '.topdown.svg'))


def _relative(path, base):
    try:
        return Path(path).relative_to(base).as_posix()
    except ValueError:
        return Path(path).name


def rally_drift(context, rally, calibration, min_correlation, refresh, work_dir, log):
    """Return the rally's drift record from its camera sidecar (re-measured on ``refresh``).

    Raises:
        StaleCameraError: The sidecar is missing, unreadable or stale and ``refresh`` is off.
    """
    from video_ai.camera import record_matches

    entry = context.set_entry(rally['set'])
    path = camera_record_path(context.dataset, rally['rally_id'], work_dir)
    record = None
    if path.is_file():
        try:
            record = read_json(path)
        except (OSError, ValueError):
            if not refresh:
                raise StaleCameraError(
                    f'{rally["rally_id"]}: camera sidecar {path.name} is unreadable; rerun with '
                    '--refresh-camera (needs the video and the video extras) or run-rallies'
                ) from None
    video_name = Path(entry.get('video_file') or '').name or None
    if record is None or not record_matches(record, rally['start'], calibration, video_name):
        if not refresh:
            state = 'missing' if record is None else 'stale'
            raise StaleCameraError(
                f'{rally["rally_id"]}: camera sidecar {path.name} is {state}; rerun with '
                '--refresh-camera (needs the video and the video extras) or run-rallies'
            )
        video = context.video(rally['set'])
        ensure_drift(
            context.dataset,
            rally,
            video,
            calibration,
            True,
            work_dir,
            log,
            min_correlation,
            lambda: context.drift_tracker(rally['set'], video, calibration, min_correlation),
        )
        record = read_json(path)
    return record


def landing_strip_path(dataset, rally_id, work_dir=None):
    """Return the landing/net overlay strip beside the rally's trajectories file."""
    path = trajectories_path(dataset, rally_id, work_dir)
    return path.with_name(path.name.replace('.trajectories.json', '.landing.jpg'))


YELLOW = (0, 230, 255)
CYAN = (255, 230, 0)
LINE_WHITE = (255, 255, 255)
ZONE_GREY = (150, 150, 150)
CROP = (640, 360)
LANDING_OFFSETS = (-6, 0, 6)
CROSSING_OFFSETS = (-3, 0, 3)
ZONE_LINES = (((3.0, 0.0), (3.0, 18.0)), ((6.0, 0.0), (6.0, 18.0)))


def _pixel_runs(camera, points):
    """Project 3D points; split into runs (>= 2 points) where a point is behind the camera."""
    runs, run = [], []
    for point in points:
        p = camera.project(*point)
        if p is None or not all(math.isfinite(c) for c in p):
            if len(run) >= 2:
                runs.append(run)
            run = []
        else:
            run.append([p[0], p[1]])
    if len(run) >= 2:
        runs.append(run)
    return runs


def _polyline(camera, points, steps=12):
    """Project a court-frame 3D polyline, densified so long lines stay straight in pixels.

    Returns:
        list[list[list[float]]]: Pixel runs; a run breaks where a point is behind the camera.
    """
    dense = [points[0]] if points else []
    for a, b in zip(points, points[1:], strict=False):
        for k in range(1, steps + 1):
            s = k / steps
            dense.append(tuple(a[i] + (b[i] - a[i]) * s for i in range(3)))
    return _pixel_runs(camera, dense)


def _grid_overlay(camera, net_height_m):
    items = []
    for lines, color, width in ((COURT_LINES, LINE_WHITE, 2), (ZONE_LINES, ZONE_GREY, 1)):
        for (x1, y1), (x2, y2) in lines:
            for run in _polyline(camera, [(x1, y1, 0.0), (x2, y2, 0.0)]):
                items.append({'polyline': run, 'color': color, 'width': width})
    top = net_height_m + ANTENNA_HEIGHT_ABOVE_NET_M
    for path in (
        [(0.0, CENTER_Y_M, net_height_m), (COURT_WIDTH_M, CENTER_Y_M, net_height_m)],
        [(0.0, CENTER_Y_M, net_height_m), (0.0, CENTER_Y_M, top)],
        [(COURT_WIDTH_M, CENTER_Y_M, net_height_m), (COURT_WIDTH_M, CENTER_Y_M, top)],
    ):
        for run in _polyline(camera, path):
            items.append({'polyline': run, 'color': CYAN, 'width': 2})
    return items


def _ellipse(camera, x, y, sigma_xy, k=2.0, steps=24):
    sx, sy = sigma_xy
    angles = [2 * math.pi * i / steps for i in range(steps + 1)]
    return _pixel_runs(
        camera, [(x + k * sx * math.cos(a), y + k * sy * math.sin(a), 0.0) for a in angles]
    )


def _flight(camera, segment, t_end, step_s=1 / 30):
    """Pixel runs of the segment's fitted flight from its contact to ``t_end``."""
    fit = segment.get('fit')
    if not fit or t_end is None or t_end <= segment['t_start']:
        return []
    (px, py, pz), (vx, vy, vz), t0 = fit['p0_m'], fit['v0_mps'], fit['t0']
    count = max(2, math.ceil((t_end - segment['t_start']) / step_s) + 1)
    points = []
    for i in range(count):
        dt = segment['t_start'] + (t_end - segment['t_start']) * i / (count - 1) - t0
        points.append((px + vx * dt, py + vy * dt, pz + vz * dt - 0.5 * GRAVITY_MPS2 * dt * dt))
    return _pixel_runs(camera, points)


def _crop_box(center, image_size, size=CROP):
    width, height = image_size
    w, h = min(size[0], width), min(size[1], height)
    x1 = min(max(center[0] - w / 2, 0), width - w)
    y1 = min(max(center[1] - h / 2, 0), height - h)
    return [round(x1), round(y1), round(x1 + w), round(y1 + h)]


def strip_tiles(doc, detections, camera, net_height_m):
    """Overlay-strip tiles for every review target (``compare.review_targets``) of a rally.

    Each target gets a few frames around its time, cropped around the predicted point, with
    the court lines (white), zone borders (grey), net tape and antennae (cyan), the fitted
    flight up to the target (thin yellow), the predicted landing or crossing (yellow; a landing
    also gets its 2 sigma ellipse) and the detected ball (magenta). Frames before the video
    start are clamped to frame 0. Standard library only; ``review.render_sheet`` draws them.

    Returns:
        list[dict]: ``review.draw_tile`` specs with ``frame``.
    """
    fps = float(detections['fps'])
    image_size = detections['image_size']
    by_frame = {record['f']: record for record in detections['frames']}
    grid = _grid_overlay(camera, net_height_m)
    params = (doc.get('generator') or {}).get('params') or {}
    ball_min_score = params.get('ball_min_score', DEFAULT_PARAMS['ball_min_score'])
    tiles = []
    for target in review_targets(doc):
        segment = target['segment']
        x, y, z = target['xyz']
        if target['kind'] == 'crossing':
            height = segment['net_crossing']['height_above_tape_m']
            z = net_height_m + BALL_RADIUS_M + (height if height is not None else 0.0)
        elif z is None:
            z = net_height_m
        center = camera.project(x, y, z)
        if center is None or not all(math.isfinite(c) for c in center):
            continue
        overlay = list(grid)
        flight_end = segment['t_end']
        if target['kind'] == 'landing':
            flight_end = target['t']
        elif segment['floor_contact'] is not None:
            flight_end = min(flight_end, segment['floor_contact']['t'])
        if target['kind'] == 'crossing':
            flight_end = max(flight_end, target['t'])
        for run in _flight(camera, segment, flight_end):
            overlay.append({'polyline': run, 'color': YELLOW, 'width': 1})
        if target['kind'] == 'landing' and target['sigma_xy']:
            for run in _ellipse(camera, x, y, target['sigma_xy']):
                overlay.append({'polyline': run, 'color': YELLOW})
        overlay.append({'point': list(center), 'radius': 10, 'color': YELLOW, 'width': 3})
        base = round(target['t'] * fps)
        offsets = CROSSING_OFFSETS if target['kind'] == 'crossing' else LANDING_OFFSETS
        margin = '' if target['margin'] is None else f' m{target["margin"]:.2f}'
        reasons = ','.join(segment['review_reasons'])
        for offset in offsets:
            frame = max(0, base + offset)
            ball = (by_frame.get(frame) or {}).get('b')
            lines = [
                f'c{target["contact_id"]} {target["kind"]} {target["code"]}{margin} {offset:+d}f',
                f't {target["t"]:.2f} -> {target["destination"]}'
                + (' extrap' if target['extrapolated'] else ''),
            ]
            if reasons:
                lines.append(reasons[:44])
            tiles.append(
                {
                    'frame': frame,
                    'lines': lines,
                    'flagged': segment['needs_review'],
                    'overlay': overlay,
                    'ball': ball[:2] if ball and ball[2] >= ball_min_score else None,
                    'crop': _crop_box(center, image_size),
                }
            )
    return tiles


def run_rally(
    context,
    rally,
    params=None,
    use_corrections=True,
    refresh_camera=False,
    svg=True,
    work_dir=None,
    log=print,
    teams_dir=None,
    focal=None,
    strip=False,
    resolved=False,
):
    """Fit, validate and write one rally's trajectories.

    Args:
        focal (dict | None): ``camera_model.resolve_focal`` of the match; resolved (and its
            warning logged) here when not given.
        strip (bool): Also draw the landing/net overlay strip (``<sN-rM>.landing.jpg``); needs
            the video and the OpenCV extras.
        resolved (bool): Read ``<sN-rM>.resolved.json`` (without corrections) and write
            ``<sN-rM>.resolved.trajectories.json`` so raw Phase 2 caches stay untouched.

    Returns:
        dict: ``{'rally_id', 'doc', 'path', 'seconds'}``.
    """
    from video_ai.camera import drifted_calibration_from_record

    started = time.perf_counter()
    dataset = context.dataset
    rally_id = rally['rally_id']
    raw_contacts_file = rally_contacts_path(dataset, rally_id, work_dir)
    if resolved:
        contacts_file = raw_contacts_file.with_name(
            raw_contacts_file.name.replace('.contacts.json', '.resolved.json')
        )
        effective_corrections = False
    else:
        contacts_file = raw_contacts_file
        effective_corrections = use_corrections
    if not contacts_file.is_file():
        hint = 'resolve-touches' if resolved else 'run-rallies'
        raise FileNotFoundError(f'{rally_id}: no {contacts_file.name}; run {hint} first')
    contacts_doc, issues = load_contacts(contacts_file, effective_corrections, teams_dir)
    if contacts_doc is None or has_errors(issues):
        raise ValueError('\n'.join(format_issues(str(contacts_file), issues)))
    detections_file = detections_path(dataset, rally_id, work_dir)
    if not detections_file.is_file():
        raise FileNotFoundError(f'{rally_id}: no cached detections {detections_file.name}')
    detections = read_detections(detections_file)

    entry = context.set_entry(rally['set'])
    calibration = entry.get('court_calibration')
    if not calibration:
        raise ValueError(f'{rally_id}: the set has no court_calibration')
    if list(detections.get('image_size') or []) != list(calibration['image_size']):
        raise ValueError(
            f'{rally_id}: detections are {detections.get("image_size")} px but the court '
            f'calibration is {calibration["image_size"]} px'
        )
    if focal is None:
        focal = resolve_focal(context.manifest)
        if focal['warning']:
            log(f'[WARN] {context.match_file}: {focal["warning"]}')
    if focal['focal_px'] is None:
        raise ValueError(f'{rally_id}: no focal length (set camera.focal_px)')
    phase1_params = params_with((contacts_doc.get('generator') or {}).get('params'))
    min_correlation = phase1_params['camera_min_correlation']
    record = rally_drift(
        context, rally, calibration, min_correlation, refresh_camera, work_dir, log
    )
    drifted = drifted_calibration_from_record(calibration, record)
    court = Court(drifted)
    camera = Camera.from_calibration(drifted, focal['focal_px'])

    base = contacts_file.parent.parent
    corrections = corrections_path(contacts_file)
    use_file = effective_corrections and corrections.is_file()
    inputs = {
        'contacts': _relative(contacts_file, base),
        'contacts_sha256': file_sha256(contacts_file),
        'corrections': _relative(corrections, base) if use_file else None,
        'corrections_sha256': file_sha256(corrections) if use_file else None,
        'detections': _relative(detections_file, base),
        'detections_sha256': file_sha256(detections_file),
        'camera_sha256': file_sha256(camera_record_path(dataset, rally_id, work_dir)),
    }
    drift = {
        'shift_px': record.get('shift_px'),
        'correlation': record.get('correlation'),
        'min_correlation': record.get('min_correlation', min_correlation),
        'error': record.get('error'),
    }
    doc = build_trajectories(
        contacts_doc,
        detections,
        court,
        camera,
        lambda t: own_side_at(entry, t),
        inputs=inputs,
        drift=drift,
        params=params,
        net_height_m=net_height(context.manifest),
    )
    issues = validate_trajectories(
        doc, contacts_doc, inputs['contacts_sha256'], inputs['corrections_sha256']
    )
    if has_errors(issues):
        raise ValueError('\n'.join(format_issues(rally_id, issues)))
    path = (
        resolved_trajectories_path(dataset, rally_id, work_dir)
        if resolved
        else trajectories_path(dataset, rally_id, work_dir)
    )
    write_json(path, doc)
    if svg:
        from video_ai.topdown import render_rally

        svg_path = (
            path.with_name(path.name.replace('.trajectories.json', '.topdown.svg'))
            if resolved
            else topdown_path(dataset, rally_id, work_dir)
        )
        write_text(svg_path, render_rally(doc, contacts_doc))
    if strip:
        from video_ai.review import render_sheet

        tokens = ' '.join(rally.get('human_tokens') or []) or '-'
        render_sheet(
            context.video(rally['set']),
            strip_tiles(doc, detections, camera, net_height(context.manifest)),
            landing_strip_path(dataset, rally_id, work_dir),
            title=f'{rally_id}  log: {tokens}',
        )
    return {
        'rally_id': rally_id,
        'doc': doc,
        'path': path,
        'seconds': time.perf_counter() - started,
    }


def run_sample(
    sample_path,
    params=None,
    only=None,
    use_corrections=True,
    refresh_camera=False,
    svg=True,
    work_dir=None,
    teams_dir=None,
    log=print,
    strip=False,
    resolved=False,
):
    """Run Phase 2 on every rally of a sample that has Phase 1 contacts (or only ``only``).

    In a full run, rallies without a contacts file are skipped with a ``[SKIP]`` line.

    Raises:
        ValueError: An id in ``only`` is not in the sample.

    Returns:
        list[dict]: ``run_rally`` results, in sample order.
    """
    sample = read_json(sample_path)
    dataset = sample['dataset']
    if only:
        missing = sorted(set(only) - {rally['rally_id'] for rally in sample['rallies']})
        if missing:
            raise ValueError(f'{sample_path}: no rally {", ".join(missing)} in the sample')
    contexts, focals, results = {}, {}, []
    for rally in sample['rallies']:
        if only and rally['rally_id'] not in only:
            continue
        raw_path = rally_contacts_path(dataset, rally['rally_id'], work_dir)
        check_path = (
            raw_path.with_name(raw_path.name.replace('.contacts.json', '.resolved.json'))
            if resolved
            else raw_path
        )
        if not only and not check_path.is_file():
            hint = 'resolve-touches' if resolved else 'run-rallies'
            log(f'[SKIP] {rally["rally_id"]}: no {check_path.name} (run {hint} first)')
            continue
        match_file = rally['match_file']
        if match_file not in contexts:
            contexts[match_file] = MatchContext(dataset, match_file, teams_dir)
            focals[match_file] = resolve_focal(contexts[match_file].manifest)
            if focals[match_file]['warning']:
                log(f'[WARN] {match_file}: {focals[match_file]["warning"]}')
        result = run_rally(
            contexts[match_file],
            rally,
            params,
            use_corrections,
            refresh_camera,
            svg,
            work_dir,
            log,
            teams_dir,
            focals[match_file],
            strip,
            resolved=resolved,
        )
        segments = result['doc']['segments']
        summary = ' '.join(_short(s) for s in segments)
        flagged = sum(s['needs_review'] for s in segments)
        log(f'{rally["rally_id"]}: {summary or "(none)"}  [{flagged} flagged]')
        results.append(result)
    return results


def run_match(
    dataset,
    match_file,
    *,
    resolved=False,
    only=None,
    params=None,
    use_corrections=True,
    refresh_camera=False,
    svg=False,
    work_dir=None,
    teams_dir=None,
    log=print,
):
    """Run Phase 2 across all cached rallies of ``dataset`` / ``match_file``."""
    from analytics import parse_log
    from video_ai.common import WORK_DIR, match_log_path

    rallies_dir = Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    suffix = '.resolved.json' if resolved else '.contacts.json'
    files = sorted(rallies_dir.glob(f's*-r*{suffix}'))
    if not files:
        hint = 'resolve-touches' if resolved else 'run-rallies'
        raise FileNotFoundError(f'no *{suffix} in {rallies_dir}; run {hint} first')

    log_path = match_log_path(dataset, match_file, teams_dir)
    replay_sets = parse_log(log_path.read_text(encoding='utf-8'))['replay']['sets']
    by_local = {r['id']: (s['number'], r) for s in replay_sets for r in s['rallies']}
    context = MatchContext(dataset, match_file, teams_dir)
    focal = resolve_focal(context.manifest)
    if focal['warning']:
        log(f'[WARN] {match_file}: {focal["warning"]}')

    results = []
    for path in files:
        local_id = path.name[: -len(suffix)]
        rid = f'{match_file}:{local_id}'
        if only and rid not in only and local_id not in only:
            continue
        if local_id not in by_local:
            log(f'[SKIP] {rid}: not found in match log')
            continue
        if not only:
            if not detections_path(dataset, rid, work_dir).is_file():
                log(f'[SKIP] {rid}: no cached detections')
                continue
            if not refresh_camera and not camera_record_path(dataset, rid, work_dir).is_file():
                log(f'[SKIP] {rid}: no cached camera sidecar (rerun with --refresh-camera)')
                continue
        s_num, r_obj = by_local[local_id]
        rally = {
            'rally_id': rid,
            'match_file': match_file,
            'set': s_num,
            'rally': r_obj['number'],
            'start': r_obj['start'],
            'end': r_obj['end'],
            'human_tokens': list(r_obj.get('tokens') or []),
        }
        result = run_rally(
            context,
            rally,
            params,
            use_corrections,
            refresh_camera,
            svg,
            work_dir,
            log,
            teams_dir,
            focal,
            False,
            resolved=resolved,
        )
        segments = result['doc']['segments']
        summary = ' '.join(_short(s) for s in segments)
        flagged = sum(s['needs_review'] for s in segments)
        log(f'{rid}: {summary or "(none)"}  [{flagged} flagged]')
        results.append(result)
    return results


def _short(segment):
    dest = segment['destination']
    zone = dest['zone']
    if dest['kind'] == 'next_contact':
        return f'>{dest["contact_id"]}'
    if dest['kind'] in ('floor', 'out_of_view') and zone['region'] == 'court':
        return f'{zone["side"][0]}{zone["number"]}'
    if dest['kind'] in ('floor', 'out_of_view') and zone['region'] == 'out':
        return f'{zone["side"][0]}out'
    return dest['kind']
