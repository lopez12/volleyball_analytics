"""Phase 1 per-rally pipeline: detections -> contacts.json -> review sheet.

For every rally of a sample (``sample-rallies``) this module

1. reads the set's manifest (video, calibration, sides, lineup) and the match log's rotation,
2. runs the contact model on the rally's ``run_window`` (cached as gzip JSON under
   ``work/<dataset>/<match>/detections/``; optional deps, see ``requirements-video.txt``),
   then reads own-team jersey numbers on the player boxes (``jersey.py``; cached beside the
   detections, skipped when the manifest has no ``own_team.number_color``),
3. corrects the calibration for camera drift at the rally (``camera.DriftTracker``) and stores
   the measurement beside the detections (``<sN-rM>.camera.json``) for later stages,
4. decodes contacts (``phase1.decode_rally``), validates them against the contract and writes
   ``work/<dataset>/<match>/rallies/<sN-rM>.contacts.json``,
5. renders a review sheet (one tile per contact) beside it.

The heavy modules are imported lazily so the stdlib parts of ``video_ai`` stay importable on
a machine without the video extras.
"""

import time
from pathlib import Path

from analytics import load_team_config, parse_log
from video_ai.common import (
    WORK_DIR,
    dataset_dir,
    format_issues,
    has_errors,
    match_log_path,
    normalize_name,
    read_json,
    write_json,
)
from video_ai.compare import rally_contacts_path
from video_ai.contacts import validate_contacts
from video_ai.manifest import (
    default_manifest_path,
    get_set,
    load_manifest,
    own_side_at,
    resolve_video,
)
from video_ai.phase1 import contacts_document, decode_rally, params_with
from video_ai.rotation import analyze_match


def detections_path(dataset, rally_id, work_dir=None):
    """Return the cached detections file for ``'<match>:<sN-rM>'``."""
    match_file, local_id = rally_id.split(':', 1)
    return Path(
        work_dir or WORK_DIR, *dataset.split('/'), match_file, 'detections', f'{local_id}.json.gz'
    )


def sheet_path(dataset, rally_id, work_dir=None):
    """Return the review sheet beside the rally's contacts file."""
    contacts = rally_contacts_path(dataset, rally_id, work_dir)
    return contacts.with_name(contacts.name.replace('.contacts.json', '.review.jpg'))


def assisted_priors(rows, number):
    """Serving team, server and court positions of rally ``number`` without its play tokens.

    Serving follows the scoreboard rule (the winner of the previous rally serves); only a
    set's first logged rally falls back to its first token, because nothing earlier says who
    served. The server is whoever stands in position 1 of the rotation.

    Args:
        rows (list[dict]): ``rotation.analyze_set(...)['rallies']``.
        number (int): 1-based rally number in the set.

    Returns:
        dict: ``{'serving', 'server', 'positions'}`` (values may be None).
    """
    row = rows[number - 1]
    previous = rows[number - 2] if number > 1 else None
    result = ((previous or {}).get('outcome') or {}).get('result')
    if result in ('won', 'lost'):
        serving = 'own' if result == 'won' else 'opponent'
    else:
        serving = row.get('serving')
    positions = row.get('positions') or {}
    server = positions.get('1') if serving == 'own' else None
    return {'serving': serving, 'server': server, 'positions': positions}


def set_roles(log_text):
    """Per-set ``@role:`` overrides of a match log: ``{set number: {jersey: role}}``."""
    return {
        replay_set['number']: dict(replay_set['source'].get('roles') or {})
        for replay_set in parse_log(log_text)['replay']['sets']
    }


class MatchContext:
    """Per-match data shared by the rallies of a run (manifest, rotation, roster)."""

    def __init__(self, dataset, match_file, teams_dir=None):
        self.dataset = dataset
        self.match_file = match_file
        path = default_manifest_path(dataset, match_file)
        manifest, issues = load_manifest(path, check_video=False, teams_dir=teams_dir)
        if manifest is None or has_errors(issues):
            raise ValueError(format_issues(str(path), issues))
        self.manifest = manifest
        self.base_dir = path.parent
        log_text = match_log_path(dataset, match_file, teams_dir).read_text(encoding='utf-8')
        self.rotation = analyze_match(log_text, manifest)
        self.set_roles = set_roles(log_text)
        config = load_team_config(dataset_dir(dataset, teams_dir) / 'team.json')
        self.roster_positions = dict(config['positions'])

    def roles(self, set_index):
        """Jersey -> role for one set: roster positions with the set's ``@role:`` overrides."""
        return {**self.roster_positions, **self.set_roles.get(set_index, {})}

    def set_entry(self, set_index):
        entry = get_set(self.manifest, set_index)
        if entry is None:
            raise ValueError(f'{self.match_file}: no manifest entry for set {set_index}')
        return entry

    def video(self, set_index):
        path = resolve_video(self.base_dir, self.set_entry(set_index))
        if path is None or not Path(path).is_file():
            raise FileNotFoundError(f'{self.match_file} set {set_index}: video not found ({path})')
        return path

    def priors(self, set_index, rally_number):
        for result in self.rotation:
            if result['set'] == set_index:
                return assisted_priors(result['rallies'], rally_number)
        return {'serving': None, 'server': None, 'positions': {}}


def _model_loader(profile_name):
    """Lazily resolve the machine profile and load the contact model (and jersey reader) once.

    Returns:
        callable: ``load()`` -> state dict with ``name``, ``profile`` and ``model``;
            ``load.reader()`` -> a ``jersey.JerseyReader`` or None (reason in
            ``state['reader_off']``).
    """
    state = {}

    def resolve():
        if 'profile' not in state:
            from video_ai.runtime import resolve_profile

            name, profile, providers = resolve_profile(profile_name)
            state.update(name=name, profile=profile, providers=providers)
        return state

    def load():
        resolve()
        if 'model' not in state:
            from video_ai.detect import ContactModel

            profile = state['profile']
            state['model'] = ContactModel(
                profile['contact_model'], state['providers'], profile.get('threads', 0)
            )
        return state

    def reader():
        resolve()
        if 'reader' not in state:
            model_id = state['profile'].get('jersey_model')
            state['reader'] = None
            if not model_id:
                state['reader_off'] = f'profile {state["name"]} has no jersey_model'
            else:
                from video_ai.jersey import JerseyReader

                try:
                    state['reader'] = JerseyReader(
                        model_id, threads=state['profile'].get('threads', 0)
                    )
                except FileNotFoundError as exc:
                    state['reader_off'] = str(exc)
        return state['reader']

    load.reader = reader
    load.state = state
    return load


def ensure_detections(dataset, rally, video, loader, redetect=False, work_dir=None, log=print):
    """Return the rally's detections, running the model when the cache is missing or stale."""
    from video_ai.detect import detect_window, read_detections, write_detections

    path = detections_path(dataset, rally['rally_id'], work_dir)
    window = [round(float(v), 3) for v in rally['run_window']]
    if path.is_file() and not redetect:
        doc = read_detections(path)
        if doc.get('window') == window:
            return doc
        log(f'  cached detections cover {doc.get("window")}, not {window}; re-running')
    state = loader()
    log(f'  detecting {window[0]:.2f}-{window[1]:.2f}s ({state["name"]})')
    doc = detect_window(
        video, window[0], window[1], state['model'], state['profile']['frame_step'], log=log
    )
    write_detections(path, doc)
    return doc


def jersey_reads_path(dataset, rally_id, work_dir=None):
    """Return the cached jersey reads beside the rally's detections."""
    path = detections_path(dataset, rally_id, work_dir)
    return path.with_name(path.name.replace('.json.gz', '.jersey.json.gz'))


def camera_record_path(dataset, rally_id, work_dir=None):
    """Return the rally's camera-drift sidecar beside its detections."""
    path = detections_path(dataset, rally_id, work_dir)
    return path.with_name(path.name.replace('.json.gz', '.camera.json'))


def ensure_drift(dataset, rally, video, calibration, recompute=False, work_dir=None, log=print):
    """Return ``(court, drift info)`` for a rally, from its sidecar or by measuring drift.

    The measurement (``camera.DriftTracker``) is stored in ``<sN-rM>.camera.json`` so later
    stages can rebuild the drift-corrected calibration without the video. A stored record is
    reused while it belongs to the same rally start and set calibration.
    """
    from video_ai.camera import (
        IDENTITY_WARP,
        DriftTracker,
        court_from_record,
        drift_record,
        record_matches,
    )
    from video_ai.court import Court

    path = camera_record_path(dataset, rally['rally_id'], work_dir)
    if path.is_file() and not recompute:
        record = read_json(path)
        if record_matches(record, rally['start'], calibration):
            return court_from_record(calibration, record)
    error = None
    try:
        court, drift = DriftTracker(video, calibration).court_at(rally['start'])
    except ValueError as exc:
        log(f'  drift correction failed ({exc}); using the set calibration')
        error = str(exc)
        court = Court(calibration)
        drift = {'shift_px': 0.0, 'correlation': 0.0, 'warp': IDENTITY_WARP}
    write_json(path, drift_record(rally['rally_id'], rally['start'], calibration, drift, error))
    return court, drift


def ensure_jersey_reads(
    context, rally, video, detections, loader, reread=False, work_dir=None, log=print
):
    """Return the rally's jersey reads (``jersey.read_rally``), or None when reading is off.

    Reading is off when the manifest has no ``own_team.number_color``, the profile names no
    ``jersey_model`` or its weights are missing (``fetch-models``). Names are read too when
    the manifest lists ``own_team.shirt_names``. The cache is reused while it belongs to the
    same detections, number color, roster and names.
    """
    from video_ai.jersey import (
        SCHEMA_VERSION,
        detections_digest,
        read_rally,
        read_reads,
        write_reads,
    )

    own_team = context.manifest.get('own_team') or {}
    color = own_team.get('number_color')
    if not color:
        return None
    roster = sorted(context.roster_positions, key=lambda j: (len(j), j))
    names = {
        jersey: normalize_name(name)
        for jersey, name in (own_team.get('shirt_names') or {}).items()
        if jersey in context.roster_positions
    }
    path = jersey_reads_path(context.dataset, rally['rally_id'], work_dir)
    digest = detections_digest(detections)
    if path.is_file() and not reread:
        doc = read_reads(path)
        cached = (
            doc.get('schema_version'),
            doc.get('detections'),
            doc.get('color'),
            doc.get('roster'),
            doc.get('names'),
        )
        if cached == (SCHEMA_VERSION, digest, color, roster, names):
            return doc
    get_reader = getattr(loader, 'reader', None)
    reader = get_reader() if get_reader else None
    if reader is None:
        reason = getattr(loader, 'state', {}).get('reader_off', 'no reader')
        log(f'  jersey reader off: {reason}')
        return None
    doc = read_rally(video, detections, reader, roster, color, log, names)
    write_reads(path, doc)
    return doc


def review_tiles(contacts, detections):
    """Review-sheet tiles: the frame of each contact with its player box and the ball."""
    by_frame = {record['f']: record for record in detections['frames']}
    tiles = []
    for contact in contacts:
        record = by_frame.get(contact['frame'], {})
        boxes = []
        tids = record.get('tid') or []
        for box, tid in zip(record.get('p', []), tids, strict=False):
            if tid == contact['track_id']:
                boxes.append({'box': box[:4], 'team': contact['team'], 'label': '', 'main': True})
        ball = record.get('b')
        who = contact['jersey'] or ('?' if contact['team'] == 'own' else contact['team'][:3])
        lines = [
            f'#{contact["id"]} {contact["t"]:.2f}s {contact["team"]} {who}',
            f'c {contact["contact_confidence"]:.2f} id '
            + ('-' if contact['id_confidence'] is None else f'{contact["id_confidence"]:.2f}'),
        ]
        if contact['candidates'] and contact['jersey'] is None:
            lines.append(' '.join(f'{c["jersey"]}:{c["score"]:.2f}' for c in contact['candidates']))
        if contact['review_reasons']:
            lines.append(','.join(contact['review_reasons'])[:48])
        tiles.append(
            {
                'frame': contact['frame'],
                'lines': lines,
                'flagged': contact['needs_review'],
                'boxes': boxes,
                'ball': ball[:2] if ball and ball[2] >= 0.4 else None,
            }
        )
    return tiles


def run_rally(
    context,
    rally,
    loader,
    params,
    redetect=False,
    sheet=True,
    work_dir=None,
    log=print,
    jersey=True,
):
    """Detect, read numbers, decode, validate and write one rally.

    Returns:
        dict: ``{'rally_id', 'contacts', 'path', 'debug', 'seconds'}``.
    """
    started = time.perf_counter()
    dataset = context.dataset
    entry = context.set_entry(rally['set'])
    video = context.video(rally['set'])
    detections = ensure_detections(dataset, rally, video, loader, redetect, work_dir, log)
    calibration = entry.get('court_calibration')
    if not calibration:
        raise ValueError(f'{rally["rally_id"]}: the set has no court_calibration')
    court, drift = ensure_drift(dataset, rally, video, calibration, redetect, work_dir, log)
    priors = context.priors(rally['set'], rally['rally'])
    own_side = own_side_at(entry, rally['start'])
    reads = None
    if jersey:
        reads = ensure_jersey_reads(
            context, rally, video, detections, loader, redetect, work_dir, log
        )
    decoded = decode_rally(
        detections,
        court,
        rally,
        priors,
        own_side,
        context.roles(rally['set']),
        drift,
        params,
        reads,
    )
    doc = contacts_document(
        dataset,
        context.match_file,
        rally['set'],
        Path(video).name,
        detections['fps'],
        rally,
        decoded['contacts'],
        detections['model'],
        params,
        reads['model'] if reads else None,
    )
    issues = validate_contacts(doc)
    if has_errors(issues):
        raise ValueError(format_issues(rally['rally_id'], issues))
    path = rally_contacts_path(dataset, rally['rally_id'], work_dir)
    write_json(path, doc)
    if sheet:
        from video_ai.review import render_sheet

        render_sheet(
            video,
            review_tiles(doc['contacts'], detections),
            sheet_path(dataset, rally['rally_id'], work_dir),
            title=f'{rally["rally_id"]}  log: {" ".join(rally.get("human_tokens") or []) or "-"}',
        )
    debug = dict(decoded['debug'], drift_px=drift.get('shift_px'), own_side=own_side)
    return {
        'rally_id': rally['rally_id'],
        'contacts': doc['contacts'],
        'path': path,
        'debug': debug,
        'seconds': time.perf_counter() - started,
    }


def run_sample(
    sample_path,
    profile=None,
    params=None,
    redetect=False,
    sheet=True,
    only=None,
    work_dir=None,
    teams_dir=None,
    log=print,
    jersey=True,
):
    """Run every rally of a sample file (or only the rally ids in ``only``).

    Returns:
        list[dict]: ``run_rally`` results, in sample order.
    """
    sample = read_json(sample_path)
    dataset = sample['dataset']
    params = params_with(params)
    loader = _model_loader(profile)
    contexts, results = {}, []
    for rally in sample['rallies']:
        if only and rally['rally_id'] not in only:
            continue
        match_file = rally['match_file']
        if match_file not in contexts:
            contexts[match_file] = MatchContext(dataset, match_file, teams_dir)
        log(f'{rally["rally_id"]}: {" ".join(rally.get("human_tokens") or []) or "-"}')
        result = run_rally(
            contexts[match_file], rally, loader, params, redetect, sheet, work_dir, log, jersey
        )
        summary = ' '.join(
            (c['jersey'] or '?') if c['team'] == 'own' else c['team'][0].upper()
            for c in result['contacts']
        )
        flagged = sum(c['needs_review'] for c in result['contacts'])
        log(f'  -> {summary or "(none)"}  [{flagged} flagged, {result["seconds"]:.1f}s]')
        results.append(result)
    return results
