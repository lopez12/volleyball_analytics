"""Resolve per-rally contacts from best available source (#78 M2 rework).

Priority per rally (whole-rally replacement — never mix sources inside one rally):
1. ``review``: complete rally in ``teams/<dataset>/video/<match>.touch-review.json``
   (jerseys from log tokens; ``not_visible`` / ``log_mismatch`` skips omitted).
2. ``log_aligned``: ``log_align.align_rally`` matched contacts (unassigned extras dropped;
   jerseys from assigned log tokens).
3. ``model``: raw Phase 1 contacts (fallback when neither review nor log exists).

Writes sibling ``sN-rM.resolved.json`` files using the ``contacts.json`` v1 schema plus a
top-level ``resolution`` block, leaving raw ``sN-rM.contacts.json``, ``*.corrections.json``
and ``eval-touch-review`` independent scoring completely untouched. Standard library only.
"""

import copy
from pathlib import Path

from analytics import (
    load_touch_review_sidecar,
    parse_log,
    touch_review_sidecar_path,
    validate_touch_review_sidecar,
)
from video_ai.common import (
    WORK_DIR,
    format_issues,
    has_errors,
    match_log_path,
    token_jersey,
    write_json,
)
from video_ai.contacts import load_contacts, validate_contacts
from video_ai.log_align import ALIGNER_VERSION, align_rally
from video_ai.touch_review import OFFSET_EPS_S, human_events, manifest_offsets
from video_ai.trajectories import file_sha256

LINK_WINDOW_S = 0.30
RESOLUTION_SOURCES = ('review', 'log_aligned', 'model')


def resolved_contacts_path(contacts_path):
    """Return sibling ``sN-rM.resolved.json`` beside ``sN-rM.contacts.json``."""
    path = Path(contacts_path)
    if path.name.endswith('.contacts.json'):
        return path.with_name(path.name.replace('.contacts.json', '.resolved.json'))
    return path.with_name(f'{path.stem}.resolved.json')


def _link_track_id(mark_t_local, team, raw_contacts, preferred_id=None, window_s=LINK_WINDOW_S):
    """Return the nearest same-team raw contact's ``track_id`` within ``window_s``, else None."""
    if preferred_id is not None:
        for raw in raw_contacts:
            if (
                raw.get('id') == preferred_id
                and raw.get('team') == team
                and raw.get('track_id') is not None
                and abs(float(raw['t']) - mark_t_local) <= window_s + 1e-9
            ):
                return raw['track_id']
    best = None
    for raw in raw_contacts:
        if raw.get('team') != team or raw.get('track_id') is None:
            continue
        dt = abs(float(raw['t']) - mark_t_local)
        if dt <= window_s + 1e-9 and (best is None or dt < best[0]):
            best = (dt, raw['track_id'])
    return best[1] if best is not None else None


def _review_contacts(review_entry, raw_contacts, fps, offset_s, review_threshold):
    """Build valid ``contacts.json`` entries from a complete human touch-review rally."""
    # Map mark (t_local, team) to v2 contact_id when present on prefill/prefill_adjusted marks.
    preferred_ids = {}
    for idx, tok_mark in enumerate(review_entry.get('own') or []):
        if isinstance(tok_mark, dict) and tok_mark.get('t') is not None:
            cid = tok_mark.get('contact_id')
            if type(cid) is int:
                preferred_ids[('own', round(float(tok_mark['t']) + offset_s, 3), idx)] = cid
    for idx, extra_mark in enumerate(review_entry.get('own_extra') or []):
        if isinstance(extra_mark, dict) and extra_mark.get('t') is not None:
            cid = extra_mark.get('contact_id')
            if type(cid) is int:
                preferred_ids[('own_extra', round(float(extra_mark['t']) + offset_s, 3), idx)] = cid
    for idx, rival_mark in enumerate(review_entry.get('rival') or []):
        if isinstance(rival_mark, dict) and rival_mark.get('t') is not None:
            cid = rival_mark.get('contact_id')
            if type(cid) is int:
                preferred_ids[('rival', round(float(rival_mark['t']) + offset_s, 3), idx)] = cid

    events = human_events(review_entry)
    built = []
    for pos, ev in enumerate(events, start=1):
        t_local = round(float(ev['t']) + offset_s, 3)
        frame = max(0, int(round(t_local * fps)))
        team = ev['team']
        jersey = (
            (token_jersey(ev['token']) or None)
            if (team == 'own' and ev.get('token'))
            else None
        )
        pref_cid = preferred_ids.get((ev['kind'], t_local, ev.get('index')))
        track_id = _link_track_id(t_local, team, raw_contacts, preferred_id=pref_cid)

        if team == 'own' and jersey is not None:
            id_conf = 1.0
            conf = 1.0
            candidates = [{'jersey': jersey, 'score': 1.0}]
            needs_review = False
            reasons = []
        elif team == 'own':
            id_conf = None
            conf = 1.0
            candidates = []
            needs_review = True
            reasons = ['occluded_number']
        else:
            id_conf = None
            conf = 1.0
            candidates = []
            needs_review = False
            reasons = []

        built.append(
            {
                'id': pos,
                't': t_local,
                'frame': frame,
                'team': team,
                'jersey': jersey,
                'confidence': conf,
                'contact_confidence': 1.0,
                'id_confidence': id_conf,
                'candidates': candidates,
                'track_id': track_id,
                'source': 'human',
                'needs_review': needs_review,
                'review_reasons': reasons,
            }
        )
    return built


def _aligned_contacts(raw_contacts, rally_source, offset_s, review_threshold):
    """Run ``log_align.align_rally`` and map kept contacts back to valid contacts schema.

    Returns ``(contacts_list, cost)``; ``cost is None`` means the rally has no log evidence.
    """
    tokens = list(rally_source.get('tokens') or [])
    outcomes = [rally_source['outcome']] if rally_source.get('outcome') else []
    timestamps = (
        [{'start': rally_source['start'], 'end': rally_source['end']}]
        if rally_source.get('start') is not None
        else []
    )
    shifted = [dict(c, t=float(c['t']) - offset_s) for c in raw_contacts]
    aligned = align_rally(shifted, tokens, outcomes, timestamps)
    if aligned['cost'] is None:
        return None, None

    raw_by_id = {c['id']: c for c in raw_contacts}
    built = []
    for item in aligned['contacts']:
        raw = raw_by_id[item['contact_id']]
        team = item['team']
        jersey = item['jersey'] if team == 'own' else None
        contact_conf = float(raw['contact_confidence'])
        align_conf = max(0.0, min(1.0, float(item['alignment_confidence'])))
        # Keep detector track_id only when the aligned team matches the detector team;
        # flipped parallax touches must not be pinned onto the wrong player's feet.
        track_id = raw.get('track_id') if raw.get('team') == team else None

        reasons = []
        if team == 'own' and jersey is not None:
            id_conf = round(align_conf, 3)
            conf = round(min(contact_conf, id_conf), 3)
            candidates = [{'jersey': jersey, 'score': id_conf}]
            if contact_conf < review_threshold:
                reasons.append('low_contact_confidence')
            if id_conf < review_threshold:
                reasons.append('low_id_confidence')
            needs_review = conf < review_threshold or bool(reasons)
        elif team == 'own':
            id_conf = None
            conf = round(contact_conf, 3)
            candidates = []
            reasons.append('occluded_number')
            if contact_conf < review_threshold:
                reasons.append('low_contact_confidence')
            needs_review = True
        else:
            id_conf = None
            conf = round(contact_conf, 3)
            candidates = []
            if contact_conf < review_threshold:
                reasons.append('low_contact_confidence')
            needs_review = conf < review_threshold or bool(reasons)

        built.append(
            {
                'id': raw['id'],
                't': raw['t'],
                'frame': raw['frame'],
                'team': team,
                'jersey': jersey,
                'confidence': conf,
                'contact_confidence': round(contact_conf, 3),
                'id_confidence': id_conf,
                'candidates': candidates,
                'track_id': track_id,
                'source': raw['source'],
                'needs_review': needs_review,
                'review_reasons': reasons,
            }
        )
    return built, aligned['cost']


def resolve_rally_touches(
    contacts_doc,
    rally_source=None,
    review_entry=None,
    *,
    offset_s=0.0,
    contacts_sha256=None,
    review_meta=None,
    use_review=True,
):
    """Build a resolved ``contacts.json`` document for one rally (best source first)."""
    raw_contacts = list(contacts_doc.get('contacts') or [])
    fps = float((contacts_doc.get('video') or {}).get('fps') or 30.0)
    review_threshold = float(contacts_doc.get('review_threshold', 0.6))
    run_window = (contacts_doc.get('rally') or {}).get('run_window')

    resolution = {
        'source': 'model',
        'contacts_sha256': contacts_sha256,
        't_offset_s': float(offset_s),
    }

    if (
        use_review
        and isinstance(review_entry, dict)
        and review_entry.get('status') == 'complete'
    ):
        resolved = _review_contacts(review_entry, raw_contacts, fps, offset_s, review_threshold)
        if run_window and len(run_window) == 2:
            lo, hi = float(run_window[0]), float(run_window[1])
            outside = [c['t'] for c in resolved if not (lo <= c['t'] <= hi)]
            if outside:
                raise ValueError(
                    f'review mark(s) outside run_window {run_window}: {outside}'
                )
        resolution['source'] = 'review'
        if review_meta:
            resolution.update(review_meta)
    elif rally_source is not None:
        aligned, cost = _aligned_contacts(raw_contacts, rally_source, offset_s, review_threshold)
        if cost is not None:
            resolved = aligned
            resolution['source'] = 'log_aligned'
            resolution['aligner_version'] = ALIGNER_VERSION
            resolution['alignment_cost'] = cost
        else:
            resolved = copy.deepcopy(raw_contacts)
    else:
        resolved = copy.deepcopy(raw_contacts)

    doc = {
        'schema_version': contacts_doc['schema_version'],
        'dataset': contacts_doc['dataset'],
        'match_file': contacts_doc['match_file'],
        'set_index': contacts_doc['set_index'],
        'video': copy.deepcopy(contacts_doc['video']),
        'generator': copy.deepcopy(contacts_doc['generator']),
        'review_threshold': contacts_doc['review_threshold'],
        'rally': copy.deepcopy(contacts_doc['rally']),
        'contacts': resolved,
        'resolution': resolution,
    }
    return doc


def _load_valid_reviews(log_path, replay, match_file, review_path=None):
    path = Path(review_path) if review_path else touch_review_sidecar_path(log_path)
    if not path.is_file():
        return {}, None, None, []
    doc, load_warnings = load_touch_review_sidecar(path)
    if doc is None:
        return {}, None, None, load_warnings
    if doc.get('match_file') != match_file:
        return {}, None, None, [f'{path.name}: match_file mismatch ({doc.get("match_file")!r})']
    valid, val_warnings = validate_touch_review_sidecar(
        replay, doc, expected_match_file=match_file
    )
    set_offsets = {}
    for entry in doc.get('sets') or []:
        if isinstance(entry, dict) and type(entry.get('set_index')) is int:
            if entry['set_index'] not in set_offsets:
                set_offsets[entry['set_index']] = entry.get('t_offset_s')
    meta = {'review_file': path.name, 'review_sha256': file_sha256(path)}
    warnings = list(load_warnings) + [
        f'{msg} ({tok})' if tok else msg for msg, tok in val_warnings
    ]
    return valid, set_offsets, meta, warnings


def resolve_match(
    dataset,
    match_file,
    *,
    review_path=None,
    work_dir=None,
    manifests_dir=None,
    teams_dir=None,
    rallies=None,
    use_review=True,
    force=False,
    log=print,
):
    """Resolve all cached rallies for ``dataset`` / ``match_file`` to ``*.resolved.json``."""
    rallies_dir = Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    files = sorted(rallies_dir.glob('s*-r*.contacts.json'))
    if not files:
        return []

    log_path = match_log_path(dataset, match_file, teams_dir)
    replay = parse_log(log_path.read_text(encoding='utf-8'))['replay']
    sources = {
        (s['number'], r['number']): r for s in replay['sets'] for r in s['rallies']
    }
    offsets = manifest_offsets(
        dataset, match_file, manifests_dir=manifests_dir, teams_dir=teams_dir
    )

    valid_reviews, review_offsets, review_meta = {}, {}, None
    if use_review:
        valid_reviews, review_offsets, review_meta, r_warnings = _load_valid_reviews(
            log_path, replay, match_file, review_path=review_path
        )
        for msg in r_warnings:
            log(f'[WARN] touch-review: {msg}')

    wanted = set(rallies) if rallies else None
    results = []
    for path in files:
        local_id = path.name[: -len('.contacts.json')]
        if (
            wanted is not None
            and local_id not in wanted
            and f'{match_file}:{local_id}' not in wanted
        ):
            continue
        out_path = resolved_contacts_path(path)
        if out_path.exists() and not force:
            raise FileExistsError(f'{out_path} already exists; pass --force to overwrite')

        contacts_doc, issues = load_contacts(path, use_corrections=False, teams_dir=teams_dir)
        if contacts_doc is None or has_errors(issues):
            raise ValueError('\n'.join(format_issues(path.name, issues)))
        s_idx = contacts_doc['set_index']
        r_idx = int(local_id.split('-r', 1)[1])
        offset_s = float(offsets.get(s_idx, 0.0))

        review_entry = None
        if use_review and s_idx in valid_reviews and r_idx in valid_reviews[s_idx]:
            rev_off = (review_offsets or {}).get(s_idx)
            if rev_off is None or abs(float(rev_off) - offset_s) > OFFSET_EPS_S:
                log(
                    f'[WARN] {local_id}: touch-review t_offset_s ({rev_off}) differs from '
                    f'manifest ({offset_s}); skipping review for this set'
                )
            else:
                review_entry = valid_reviews[s_idx][r_idx]

        doc = resolve_rally_touches(
            contacts_doc,
            rally_source=sources.get((s_idx, r_idx)),
            review_entry=review_entry,
            offset_s=offset_s,
            contacts_sha256=file_sha256(path),
            review_meta=review_meta if review_entry is not None else None,
            use_review=use_review,
        )
        val_issues = validate_contacts(doc, teams_dir=teams_dir)
        if has_errors(val_issues):
            raise ValueError('\n'.join(format_issues(out_path.name, val_issues)))
        write_json(out_path, doc)
        results.append(
            {
                'rally_id': f'{match_file}:{local_id}',
                'local_id': local_id,
                'source': doc['resolution']['source'],
                'contacts': len(doc['contacts']),
                'path': out_path,
                'doc': doc,
            }
        )
    return results
