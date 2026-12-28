"""contacts.json: Phase 1's contact timeline, plus human corrections and CSV export.

Phase 1 records only *when* a ball contact happened and *who* made it. Grades, action letters,
outcomes, zones and court coordinates are forbidden here (they belong to Phases 2-3), so the
validator rejects those field names anywhere in the document.

A reviewer fixes model mistakes in a sibling ``*.corrections.json`` file instead of editing the
model output. ``load_contacts`` merges it with ``source: "human"`` provenance and validates the
result again, so later phases are not fed known errors.
"""

import csv
import io
from pathlib import Path

from video_ai.common import (
    ERROR,
    WARN,
    is_confidence,
    is_number,
    load_roster,
    read_json,
)

SCHEMA_VERSION = 1
TEAMS = ('own', 'opponent', 'unknown')
SOURCES = ('model', 'human')
REVIEW_REASONS = (
    'low_contact_confidence',
    'low_id_confidence',
    'occluded_number',
    'simultaneous_contact',
    'near_miss',
    'ball_lost',
    'unknown_team',
    'camera_moved',
    'inferred_contact',
    'lineup_unknown',
)
FORBIDDEN_FIELDS = ('grade', 'action', 'outcome', 'zone', 'coordinates', 'quality')
CONTACT_FIELDS = (
    'id',
    't',
    'frame',
    'team',
    'jersey',
    'confidence',
    'contact_confidence',
    'id_confidence',
    'candidates',
    'track_id',
    'source',
    'needs_review',
    'review_reasons',
    'original',
)
TOP_LEVEL_FIELDS = (
    'schema_version',
    'dataset',
    'match_file',
    'set_index',
    'video',
    'generator',
    'review_threshold',
    'rally',
    'contacts',
    'deleted_contacts',
    'corrections_applied',
    'resolution',
)
CSV_COLUMNS = (
    'id',
    't',
    'frame',
    'team',
    'jersey',
    'confidence',
    'contact_confidence',
    'id_confidence',
    'candidates',
    'track_id',
    'source',
    'needs_review',
    'review_reasons',
)
_CONFIDENCE_EPS = 1e-6


def corrections_path(contacts_path):
    """Return the corrections file beside a contacts file (``x.json`` -> ``x.corrections.json``)."""
    path = Path(contacts_path)
    stem = path.name[: -len('.json')] if path.name.endswith('.json') else path.name
    return path.with_name(f'{stem}.corrections.json')


def forbidden_keys(value, where='$', fields=FORBIDDEN_FIELDS, label='Phase 1 contacts'):
    """Find forbidden field names (by default ``FORBIDDEN_FIELDS``) anywhere in a JSON value.

    Shared with other Phase 1 sidecars (e.g. the assisted logger's feedback file, #77) and,
    with its own ``fields``, Phase 2's trajectories, so the "no grades, actions or outcomes"
    rule has one implementation.

    Args:
        fields (tuple[str, ...]): The field names to reject.
        label (str): The document kind named in the messages.

    Returns:
        list[tuple[str, str, str]]: One ``(ERROR, JSON path, message)`` per forbidden key.
    """
    issues = []
    _forbidden_keys(value, where, issues, fields, label)
    return issues


def _forbidden_keys(value, where, issues, fields=FORBIDDEN_FIELDS, label='Phase 1 contacts'):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in fields:
                issues.append((ERROR, f'{where}.{key}', f'"{key}" is not allowed in {label}'))
            _forbidden_keys(child, f'{where}.{key}', issues, fields, label)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            _forbidden_keys(child, f'{where}[{i}]', issues, fields, label)


def _check_candidates(candidates, roster, where, issues):
    if not isinstance(candidates, list):
        issues.append((ERROR, where, 'expected a list of {jersey, score}'))
        return
    previous, seen = None, set()
    for i, cand in enumerate(candidates):
        here = f'{where}[{i}]'
        if not isinstance(cand, dict):
            issues.append((ERROR, here, 'expected {"jersey": ..., "score": ...}'))
            continue
        jersey, score = cand.get('jersey'), cand.get('score')
        if not isinstance(jersey, str) or (roster is not None and jersey not in roster):
            issues.append((ERROR, f'{here}.jersey', f'jersey {jersey!r} is not in the roster'))
        elif jersey in seen:
            issues.append((ERROR, f'{here}.jersey', f'jersey "{jersey}" is listed twice'))
        else:
            seen.add(jersey)
        if not is_confidence(score):
            issues.append((ERROR, f'{here}.score', f'expected a score in [0, 1], got {score!r}'))
        elif previous is not None and score > previous:
            issues.append(
                (ERROR, f'{here}.score', 'candidates must be sorted by score, highest first')
            )
        else:
            previous = score


def _check_contact(contact, roster, threshold, where, issues):
    if not isinstance(contact, dict):
        issues.append((ERROR, where, 'expected an object'))
        return
    for key in getattr(contact, 'duplicate_keys', ()):
        issues.append((ERROR, where, f'duplicate key "{key}"'))
    for key in contact:
        if key not in CONTACT_FIELDS and key not in FORBIDDEN_FIELDS:
            issues.append((WARN, f'{where}.{key}', f'unknown field "{key}"'))
    t, frame = contact.get('t'), contact.get('frame')
    if not is_number(t) or t < 0:
        issues.append((ERROR, f'{where}.t', f'expected seconds >= 0, got {t!r}'))
    if type(frame) is not int or frame < 0:
        issues.append((ERROR, f'{where}.frame', f'expected a frame index >= 0, got {frame!r}'))
    team, jersey = contact.get('team'), contact.get('jersey')
    if team not in TEAMS:
        issues.append((ERROR, f'{where}.team', f'expected one of {", ".join(TEAMS)}, got {team!r}'))
    if jersey is not None:
        if team != 'own':
            issues.append((ERROR, f'{where}.jersey', 'only own-team contacts can have a jersey'))
        elif not isinstance(jersey, str) or (roster is not None and jersey not in roster):
            issues.append(
                (ERROR, f'{where}.jersey', f'jersey {jersey!r} is not in the team.json roster')
            )
    if contact.get('source') not in SOURCES:
        issues.append(
            (
                ERROR,
                f'{where}.source',
                f'expected "model" or "human", got {contact.get("source")!r}',
            )
        )
    track = contact.get('track_id')
    if track is not None and (type(track) is not int or track < 0):
        issues.append((ERROR, f'{where}.track_id', f'expected an int >= 0 or null, got {track!r}'))

    confidence = contact.get('confidence')
    contact_conf = contact.get('contact_confidence')
    id_conf = contact.get('id_confidence')
    valid = True
    for key, value in (('confidence', confidence), ('contact_confidence', contact_conf)):
        if not is_confidence(value):
            issues.append((ERROR, f'{where}.{key}', f'expected a number in [0, 1], got {value!r}'))
            valid = False
    if id_conf is not None and not is_confidence(id_conf):
        issues.append(
            (
                ERROR,
                f'{where}.id_confidence',
                f'expected a number in [0, 1] or null, got {id_conf!r}',
            )
        )
        valid = False
    if team in ('opponent', 'unknown') and id_conf is not None:
        issues.append(
            (ERROR, f'{where}.id_confidence', f'must be null for a contact of team {team}')
        )
        valid = False
    if team == 'own' and jersey is not None and id_conf is None:
        issues.append(
            (ERROR, f'{where}.id_confidence', 'a committed jersey needs an id_confidence')
        )
        valid = False
    if valid:
        expected = contact_conf if id_conf is None else min(contact_conf, id_conf)
        if abs(confidence - expected) > _CONFIDENCE_EPS:
            issues.append(
                (
                    ERROR,
                    f'{where}.confidence',
                    f'must equal min(contact_confidence, id_confidence) = {expected}',
                )
            )

    if 'candidates' in contact:
        _check_candidates(contact['candidates'], roster, f'{where}.candidates', issues)
        if team != 'own' and contact['candidates']:
            issues.append((ERROR, f'{where}.candidates', 'only own-team contacts have candidates'))

    reasons = contact.get('review_reasons')
    needs_review = contact.get('needs_review')
    if not isinstance(reasons, list):
        issues.append((ERROR, f'{where}.review_reasons', 'expected a list (possibly empty)'))
        reasons = []
    for reason in reasons:
        if reason not in REVIEW_REASONS:
            issues.append((ERROR, f'{where}.review_reasons', f'unknown review reason {reason!r}'))
    if not isinstance(needs_review, bool):
        issues.append((ERROR, f'{where}.needs_review', 'expected true or false'))
        return
    low = is_confidence(confidence) and threshold is not None and confidence < threshold
    if needs_review != (low or bool(reasons)):
        issues.append(
            (
                ERROR,
                f'{where}.needs_review',
                'must be true exactly when confidence < review_threshold or a reason is given',
            )
        )
    if needs_review and not reasons:
        issues.append(
            (ERROR, f'{where}.review_reasons', 'a flagged contact needs at least one reason')
        )
    if team == 'own' and jersey is None and not needs_review:
        issues.append(
            (ERROR, f'{where}.needs_review', 'an own-team contact without a jersey needs review')
        )


def validate_contacts(data, teams_dir=None):
    """Validate a parsed contacts document.

    Args:
        data: Parsed contacts.json (from ``common.read_json``).
        teams_dir (str | Path | None): Override of the ``teams/`` root (tests).

    Returns:
        list[tuple[str, str, str]]: ``(severity, JSON path, message)`` issues.
    """
    if not isinstance(data, dict):
        return [(ERROR, '$', 'contacts.json must be a JSON object')]
    issues = []
    for key in getattr(data, 'duplicate_keys', ()):
        issues.append((ERROR, '$', f'duplicate key "{key}"'))
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        return [
            (
                ERROR,
                'schema_version',
                f'unsupported schema_version {version!r} (expected {SCHEMA_VERSION})',
            )
        ]
    _forbidden_keys(data, '$', issues)
    for key in data:
        if key not in TOP_LEVEL_FIELDS and key not in FORBIDDEN_FIELDS:
            issues.append((WARN, key, f'unknown field "{key}"'))

    roster = None
    try:
        roster = load_roster(data.get('dataset'), teams_dir)
    except (OSError, ValueError) as exc:
        issues.append((ERROR, 'dataset', f'cannot load team.json: {exc}'))
    if not isinstance(data.get('match_file'), str) or not data.get('match_file'):
        issues.append((ERROR, 'match_file', 'match_file is required'))
    set_index = data.get('set_index')
    if type(set_index) is not int or set_index < 1:
        issues.append((ERROR, 'set_index', f'expected a set number >= 1, got {set_index!r}'))
    video = data.get('video')
    if not isinstance(video, dict):
        issues.append((ERROR, 'video', 'expected an object with at least file and fps'))
    else:
        if not isinstance(video.get('file'), str) or not video.get('file'):
            issues.append((ERROR, 'video.file', 'video.file is required'))
        if not is_number(video.get('fps')) or video.get('fps') <= 0:
            issues.append((ERROR, 'video.fps', f'expected fps > 0, got {video.get("fps")!r}'))
    threshold = data.get('review_threshold')
    if not is_confidence(threshold):
        issues.append(
            (ERROR, 'review_threshold', f'expected a number in [0, 1], got {threshold!r}')
        )
        threshold = None

    window = None
    rally = data.get('rally')
    if rally is not None:
        run_window = rally.get('run_window') if isinstance(rally, dict) else None
        if not isinstance(rally, dict) or not isinstance(rally.get('rally_id'), str):
            issues.append(
                (ERROR, 'rally', 'expected {"rally_id": ..., "run_window": [start, end]}')
            )
        if (
            isinstance(run_window, list)
            and len(run_window) == 2
            and all(is_number(v) for v in run_window)
            and 0 <= run_window[0] <= run_window[1]
        ):
            window = run_window
        else:
            issues.append(
                (ERROR, 'rally.run_window', f'expected [start, end] seconds, got {run_window!r}')
            )

    contacts = data.get('contacts')
    if not isinstance(contacts, list):
        issues.append((ERROR, 'contacts', 'expected a list'))
        return issues
    ids, previous_t = set(), None
    for i, contact in enumerate(contacts):
        where = f'contacts[{i}]'
        _check_contact(contact, roster, threshold, where, issues)
        if not isinstance(contact, dict):
            continue
        cid, t = contact.get('id'), contact.get('t')
        if type(cid) is not int or cid < 1:
            issues.append((ERROR, f'{where}.id', f'expected an id >= 1, got {cid!r}'))
        elif cid in ids:
            issues.append((ERROR, f'{where}.id', f'duplicate contact id {cid}'))
        else:
            ids.add(cid)
        if is_number(t):
            if previous_t is not None and t < previous_t:
                issues.append((ERROR, f'{where}.t', 'contacts must be sorted by t'))
            previous_t = t
            if window and not window[0] <= t <= window[1]:
                issues.append((ERROR, f'{where}.t', f'{t} is outside rally.run_window {window}'))
    return issues


def _apply_identity(contact, team, jersey):
    contact['team'] = team
    contact['jersey'] = jersey if team == 'own' else None
    contact['contact_confidence'] = 1.0
    contact['id_confidence'] = 1.0 if team == 'own' and jersey is not None else None
    contact['confidence'] = 1.0
    contact['source'] = 'human'
    contact['needs_review'] = False
    contact['review_reasons'] = []
    contact.pop('candidates', None)


def _check_identity(team, jersey, roster, where, issues):
    if team not in TEAMS:
        issues.append((ERROR, f'{where}.team', f'expected one of {", ".join(TEAMS)}, got {team!r}'))
        return False
    if team == 'own' and (
        not isinstance(jersey, str) or (roster is not None and jersey not in roster)
    ):
        issues.append(
            (ERROR, f'{where}.jersey', f'own-team contact needs a roster jersey, got {jersey!r}')
        )
        return False
    if team != 'own' and jersey is not None:
        issues.append((ERROR, f'{where}.jersey', f'{team} contacts cannot have a jersey'))
        return False
    return True


def apply_corrections(data, corrections, source_name='corrections', teams_dir=None):
    """Merge a reviewer's corrections into a contacts document.

    Corrections file::

        {"schema_version": 1, "corrections": [
            {"id": 5, "jersey": "5"},                       # fix the jersey (team unchanged)
            {"id": 2, "team": "own", "jersey": "8"},         # fix the team and jersey
            {"id": 3, "t": 14.1},                           # fix the timing
            {"id": 7, "delete": true},                      # false contact
            {"add": {"t": 21.4, "team": "own", "jersey": "12"}}  # missed contact
        ]}

    Overridden and added contacts become ``source: "human"`` with confidence 1.0 and no review
    flag; overridden ones keep the model's values under ``original``. This is intentional: a
    reviewer's decision is final for later phases, and ``original`` keeps the model's guess
    so the pair can be used as feedback for tuning. Deleted contacts move to
    ``deleted_contacts``. Each entry may carry a free-text ``note``.

    Args:
        data (dict): A valid contacts document (not modified).
        corrections (dict): Parsed corrections file.
        source_name (str): File name recorded in ``corrections_applied``.
        teams_dir (str | Path | None): Override of the ``teams/`` root (tests).

    Returns:
        tuple[dict | None, list]: The merged document (None on correction errors) and issues.
    """
    issues = []
    version = corrections.get('schema_version') if isinstance(corrections, dict) else None
    if type(version) is not int or version != SCHEMA_VERSION:
        return None, [
            (ERROR, 'schema_version', f'corrections need schema_version {SCHEMA_VERSION}')
        ]
    entries = corrections.get('corrections')
    if not isinstance(entries, list):
        return None, [(ERROR, 'corrections', 'expected a list of corrections')]
    try:
        roster = load_roster(data.get('dataset'), teams_dir)
    except (OSError, ValueError) as exc:
        return None, [(ERROR, 'dataset', f'cannot load team.json: {exc}')]

    merged = dict(data)
    contacts = [dict(c) for c in data.get('contacts', [])]
    by_id = {c.get('id'): c for c in contacts}
    deleted = [dict(c) for c in data.get('deleted_contacts', [])]
    fps = data['video']['fps']
    next_id = max([c.get('id', 0) for c in contacts + deleted] + [0]) + 1
    touched = set()

    for i, entry in enumerate(entries):
        where = f'corrections[{i}]'
        if not isinstance(entry, dict):
            issues.append((ERROR, where, 'expected an object'))
            continue
        extra = set(entry) - {'id', 'team', 'jersey', 't', 'delete', 'add', 'note'}
        if extra:
            issues.append((ERROR, where, f'unknown field(s): {", ".join(sorted(extra))}'))
            continue
        if 'add' in entry:
            new = entry['add']
            if len(entry) != 1 + ('note' in entry) or not isinstance(new, dict):
                issues.append((ERROR, where, '"add" must be the only action of its entry'))
                continue
            unknown = set(new) - {'t', 'team', 'jersey'}
            if unknown:
                issues.append(
                    (ERROR, f'{where}.add', f'unknown field(s): {", ".join(sorted(unknown))}')
                )
                continue
            t = new.get('t')
            if not is_number(t) or t < 0:
                issues.append((ERROR, f'{where}.add.t', f'expected seconds >= 0, got {t!r}'))
                continue
            team, jersey = new.get('team'), new.get('jersey')
            if not _check_identity(team, jersey, roster, f'{where}.add', issues):
                continue
            contact = {'id': next_id, 't': t, 'frame': round(t * fps), 'track_id': None}
            next_id += 1
            _apply_identity(contact, team, jersey)
            contacts.append(contact)
            continue

        cid = entry.get('id')
        if type(cid) is not int or cid not in by_id:
            issues.append((ERROR, f'{where}.id', f'no contact with id {cid!r}'))
            continue
        if cid in touched:
            issues.append((ERROR, f'{where}.id', f'contact {cid} is corrected more than once'))
            continue
        touched.add(cid)
        contact = by_id[cid]
        if entry.get('delete') is True:
            if set(entry) - {'id', 'delete', 'note'}:
                issues.append((ERROR, where, 'a delete cannot also change fields'))
                continue
            contacts.remove(contact)
            deleted.append(contact)
            continue
        if 'delete' in entry:
            issues.append((ERROR, f'{where}.delete', 'delete must be true when present'))
            continue
        if not {'team', 'jersey', 't'} & set(entry):
            issues.append((ERROR, where, 'nothing to correct (give team, jersey, t or delete)'))
            continue
        team = entry.get('team', contact.get('team'))
        jersey = entry.get('jersey', contact.get('jersey') if team == contact.get('team') else None)
        if not _check_identity(team, jersey, roster, where, issues):
            continue
        if 't' in entry:
            t = entry['t']
            if not is_number(t) or t < 0:
                issues.append((ERROR, f'{where}.t', f'expected seconds >= 0, got {t!r}'))
                continue
        contact['original'] = {
            key: contact[key]
            for key in CONTACT_FIELDS
            if key in contact and key not in ('id', 'original')
        }
        if 't' in entry:
            contact['t'] = entry['t']
            contact['frame'] = round(entry['t'] * fps)
        _apply_identity(contact, team, jersey)

    if issues:
        return None, issues
    contacts.sort(key=lambda c: c['t'])
    merged['contacts'] = contacts
    if deleted:
        merged['deleted_contacts'] = deleted
    merged['corrections_applied'] = {'file': source_name, 'count': len(entries)}
    return merged, validate_contacts(merged, teams_dir)


def load_contacts(path, use_corrections=True, teams_dir=None):
    """Read and validate a contacts file, merging its sibling corrections file if present.

    Returns:
        tuple[dict | None, list]: The (merged) document, None if unusable, and its issues.
    """
    path = Path(path)
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        return None, [(ERROR, '$', f'cannot read contacts: {exc}')]
    issues = validate_contacts(data, teams_dir)
    if any(severity == ERROR for severity, _, _ in issues):
        return None, issues
    fix_path = corrections_path(path)
    if not use_corrections or not fix_path.is_file():
        return data, issues
    try:
        corrections = read_json(fix_path)
    except (OSError, ValueError) as exc:
        return None, [(ERROR, fix_path.name, f'cannot read corrections: {exc}')]
    merged, merge_issues = apply_corrections(data, corrections, fix_path.name, teams_dir)
    issues += [(sev, f'{fix_path.name}:{where}', msg) for sev, where, msg in merge_issues]
    if any(severity == ERROR for severity, _, _ in merge_issues):
        return None, issues
    return merged, issues


def _cell(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


def contacts_to_csv(data):
    """Render a contacts document as CSV text for spreadsheet review."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(CSV_COLUMNS)
    for contact in data['contacts']:
        row = []
        for column in CSV_COLUMNS:
            value = contact.get(column)
            if column == 'candidates':
                value = '|'.join(f'{c["jersey"]}:{c["score"]}' for c in value or [])
            elif column == 'review_reasons':
                value = '|'.join(value or [])
            row.append(_cell(value))
        writer.writerow(row)
    return out.getvalue()
