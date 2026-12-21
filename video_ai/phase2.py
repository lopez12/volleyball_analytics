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

Everything except the camera refresh is standard library only.
"""

import time
from pathlib import Path

from video_ai.camera_model import Camera, resolve_focal
from video_ai.common import format_issues, has_errors, read_json, write_json
from video_ai.compare import rally_contacts_path
from video_ai.contacts import corrections_path, load_contacts
from video_ai.court import Court
from video_ai.detect import read_detections
from video_ai.manifest import net_height, own_side_at
from video_ai.pipeline import MatchContext, camera_record_path, detections_path, ensure_drift
from video_ai.trajectories import build_trajectories, file_sha256, validate_trajectories


class StaleCameraError(ValueError):
    """The rally's camera sidecar is missing or belongs to another start, video or calibration."""


def trajectories_path(dataset, rally_id, work_dir=None):
    """Return the trajectories file beside the rally's contacts file."""
    contacts = rally_contacts_path(dataset, rally_id, work_dir)
    return contacts.with_name(contacts.name.replace('.contacts.json', '.trajectories.json'))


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
    """Return ``(drift record, video name)`` for a rally from its sidecar.

    Raises:
        StaleCameraError: The sidecar is missing or stale and ``refresh`` is off.
    """
    from video_ai.camera import record_matches

    entry = context.set_entry(rally['set'])
    path = camera_record_path(context.dataset, rally['rally_id'], work_dir)
    record = read_json(path) if path.is_file() else None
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
):
    """Fit, validate and write one rally's trajectories.

    Returns:
        dict: ``{'rally_id', 'doc', 'path', 'seconds'}``.
    """
    from video_ai.camera import drifted_calibration_from_record

    started = time.perf_counter()
    dataset = context.dataset
    rally_id = rally['rally_id']
    contacts_file = rally_contacts_path(dataset, rally_id, work_dir)
    if not contacts_file.is_file():
        raise FileNotFoundError(f'{rally_id}: no {contacts_file.name}; run run-rallies first')
    contacts_doc, issues = load_contacts(contacts_file, use_corrections, teams_dir)
    if contacts_doc is None or has_errors(issues):
        raise ValueError(format_issues(str(contacts_file), issues))
    detections_file = detections_path(dataset, rally_id, work_dir)
    if not detections_file.is_file():
        raise FileNotFoundError(f'{rally_id}: no cached detections {detections_file.name}')
    detections = read_detections(detections_file)

    entry = context.set_entry(rally['set'])
    calibration = entry.get('court_calibration')
    if not calibration:
        raise ValueError(f'{rally_id}: the set has no court_calibration')
    focal = resolve_focal(context.manifest)['focal_px']
    if focal is None:
        raise ValueError(f'{rally_id}: no focal length (set camera.focal_px)')
    phase1_params = (contacts_doc.get('generator') or {}).get('params') or {}
    min_correlation = phase1_params.get('camera_min_correlation', 0.0)
    record = rally_drift(
        context, rally, calibration, min_correlation, refresh_camera, work_dir, log
    )
    drifted = drifted_calibration_from_record(calibration, record)
    court = Court(drifted)
    camera = Camera.from_calibration(drifted, focal)

    base = contacts_file.parent.parent
    corrections = corrections_path(contacts_file)
    use_file = use_corrections and corrections.is_file()
    inputs = {
        'contacts': _relative(contacts_file, base),
        'contacts_sha256': file_sha256(contacts_file),
        'corrections': _relative(corrections, base) if use_file else None,
        'corrections_sha256': file_sha256(corrections) if use_file else None,
        'detections': _relative(detections_file, base),
        'detections_sha256': file_sha256(detections_file),
    }
    drift = {
        'shift_px': record.get('shift_px'),
        'correlation': record.get('correlation'),
        'min_correlation': record.get('min_correlation', 0.0),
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
    issues = validate_trajectories(doc, contacts_doc, inputs['contacts_sha256'])
    if has_errors(issues):
        raise ValueError(format_issues(rally_id, issues))
    path = trajectories_path(dataset, rally_id, work_dir)
    write_json(path, doc)
    if svg:
        from video_ai.topdown import render_rally

        out = topdown_path(dataset, rally_id, work_dir)
        out.write_text(render_rally(doc, contacts_doc), encoding='utf-8', newline='\n')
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
    contexts, results = {}, []
    for rally in sample['rallies']:
        if only and rally['rally_id'] not in only:
            continue
        if not only and not rally_contacts_path(dataset, rally['rally_id'], work_dir).is_file():
            log(f'[SKIP] {rally["rally_id"]}: no contacts (run run-rallies first)')
            continue
        match_file = rally['match_file']
        if match_file not in contexts:
            contexts[match_file] = MatchContext(dataset, match_file, teams_dir)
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
        )
        segments = result['doc']['segments']
        summary = ' '.join(_short(s) for s in segments)
        flagged = sum(s['needs_review'] for s in segments)
        log(f'{rally["rally_id"]}: {summary or "(none)"}  [{flagged} flagged]')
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
