"""Validate and import Match Logger feedback into Phase 1 corrections and labels (#77 v1).

Standard-library only. Validates ``va-feedback``, ``va-touch-labels`` and ``va-touch-times``
documents, verifies each reviewed rally's raw ``contacts_sha256`` against the local
``contacts.json`` before merging corrections, emits valid sibling ``*.corrections.json`` files
(validated via ``contacts.apply_corrections``), writes text-only labels to ``video_ai/labels/``
(no footage, crops or player names), and reports acceptance and error-rate metrics.
"""

import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from video_ai.common import (
    ERROR,
    REPO_ROOT,
    WORK_DIR,
    format_issues,
    has_errors,
    is_number,
    load_roster,
    read_json,
)
from video_ai.contacts import (
    SCHEMA_VERSION as CONTACTS_SCHEMA_VERSION,
)
from video_ai.contacts import (
    TEAMS,
    apply_corrections,
    corrections_path,
    forbidden_keys,
    load_contacts,
)
from video_ai.manifest import default_manifest_path, get_set, load_manifest
from video_ai.suggestions import is_sha256, raw_file_sha256

SCHEMA_VERSION = 1
FEEDBACK_KIND = 'va-feedback'
LABELS_KIND = 'va-touch-labels'
TOUCHES_KIND = 'va-touch-times'
RALLY_STATUSES = ('reviewed', 'ignored')
DECISION_OPS = ('confirm', 'edit', 'delete', 'add')
DELETE_REASONS = ('pickup', 'opponent', 'duplicate', 'other')
DEFAULT_LABELS_DIR = REPO_ROOT / 'video_ai' / 'labels'
TIMING_TOLERANCE_S = 0.15


def default_labels_path(dataset, match_file, labels_dir=None):
    """Return ``<labels_dir>/<dataset>/<match_file>.labels.json``."""
    base = Path(labels_dir) if labels_dir else DEFAULT_LABELS_DIR
    return base.joinpath(*dataset.split('/'), f'{match_file}.labels.json')


def _write_json_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix='.part')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write('\n')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _check_window(window, where, issues, required=True):
    if window is None:
        if required:
            issues.append((ERROR, where, 'expected [start, end]'))
        return None
    if (
        not isinstance(window, list)
        or len(window) != 2
        or not all(is_number(v) for v in window)
        or window[0] > window[1]
    ):
        issues.append((ERROR, where, f'expected [start, end] with start <= end, got {window!r}'))
        return None
    return (float(window[0]), float(window[1]))


def _check_final(final, roster, run_window, where, issues):
    if not isinstance(final, dict):
        issues.append((ERROR, where, 'expected an object with t, team, jersey'))
        return False
    ok = True
    t = final.get('t')
    if not is_number(t) or t < 0:
        issues.append((ERROR, f'{where}.t', f'expected seconds >= 0, got {t!r}'))
        ok = False
    elif run_window and not run_window[0] <= t <= run_window[1]:
        issues.append((ERROR, f'{where}.t', f'{t} is outside run_window {list(run_window)}'))
        ok = False
    team = final.get('team')
    jersey = final.get('jersey')
    if team not in TEAMS:
        issues.append((ERROR, f'{where}.team', f'expected one of {", ".join(TEAMS)}, got {team!r}'))
        ok = False
    elif team == 'own' and (
        not isinstance(jersey, str) or (roster is not None and jersey not in roster)
    ):
        issues.append(
            (ERROR, f'{where}.jersey', f'own-team contact needs a roster jersey, got {jersey!r}')
        )
        ok = False
    elif team != 'own' and jersey is not None:
        issues.append((ERROR, f'{where}.jersey', f'{team} contacts cannot have a jersey'))
        ok = False
    return ok


def _check_original(original, where, issues):
    if not isinstance(original, dict):
        issues.append((ERROR, where, 'expected an object'))
        return False
    ok = True
    if not is_number(original.get('t')) or original['t'] < 0:
        issues.append((ERROR, f'{where}.t', 'expected seconds >= 0'))
        ok = False
    if original.get('team') not in TEAMS:
        issues.append((ERROR, f'{where}.team', f'expected one of {", ".join(TEAMS)}'))
        ok = False
    if not isinstance(original.get('needs_review'), bool):
        issues.append((ERROR, f'{where}.needs_review', 'expected true or false'))
        ok = False
    jersey = original.get('jersey')
    if jersey is not None and not isinstance(jersey, str):
        issues.append((ERROR, f'{where}.jersey', 'expected a string or null'))
        ok = False
    return ok


def validate_feedback(data, teams_dir=None):
    """Validate a ``va-feedback`` document exported by the Match Logger."""
    if not isinstance(data, dict):
        return [(ERROR, '$', 'feedback.json must be a JSON object')]
    issues = []
    for key in getattr(data, 'duplicate_keys', ()):
        issues.append((ERROR, '$', f'duplicate key "{key}"'))
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}, got {version!r}'))
    if data.get('kind') != FEEDBACK_KIND:
        issues.append((ERROR, 'kind', f'expected "{FEEDBACK_KIND}", got {data.get("kind")!r}'))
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
    sets = data.get('sets')
    if not isinstance(sets, list):
        issues.append((ERROR, 'sets', 'expected a list of sets'))
        return issues

    seen_rallies = set()
    for si, s_entry in enumerate(sets):
        s_where = f'sets[{si}]'
        if not isinstance(s_entry, dict):
            issues.append((ERROR, s_where, 'expected an object'))
            continue
        if type(s_entry.get('set_index')) is not int or s_entry['set_index'] < 1:
            issues.append((ERROR, f'{s_where}.set_index', 'expected an integer >= 1'))
        rallies = s_entry.get('rallies')
        if not isinstance(rallies, list):
            issues.append((ERROR, f'{s_where}.rallies', 'expected a list of rallies'))
            continue
        for ri, rally in enumerate(rallies):
            r_where = f'{s_where}.rallies[{ri}]'
            if not isinstance(rally, dict):
                issues.append((ERROR, r_where, 'expected an object'))
                continue
            rid = rally.get('rally_id')
            if not isinstance(rid, str) or not rid:
                issues.append((ERROR, f'{r_where}.rally_id', 'expected a non-empty string'))
            elif rid in seen_rallies:
                issues.append((ERROR, f'{r_where}.rally_id', f'duplicate rally_id {rid!r}'))
            else:
                seen_rallies.add(rid)
            if type(rally.get('rally_index')) is not int or rally['rally_index'] < 1:
                issues.append((ERROR, f'{r_where}.rally_index', 'expected an integer >= 1'))
            if not is_sha256(rally.get('contacts_sha256')):
                issues.append(
                    (ERROR, f'{r_where}.contacts_sha256', 'expected a 64-hex SHA-256 string')
                )
            run_window = _check_window(rally.get('run_window'), f'{r_where}.run_window', issues)
            status = rally.get('status')
            if status not in RALLY_STATUSES:
                issues.append(
                    (
                        ERROR,
                        f'{r_where}.status',
                        f'expected one of {", ".join(RALLY_STATUSES)}, got {status!r}',
                    )
                )
            decisions = rally.get('decisions')
            if not isinstance(decisions, list):
                issues.append((ERROR, f'{r_where}.decisions', 'expected a list of decisions'))
                continue
            seen_cids = set()
            for di, dec in enumerate(decisions):
                d_where = f'{r_where}.decisions[{di}]'
                if not isinstance(dec, dict):
                    issues.append((ERROR, d_where, 'expected an object'))
                    continue
                op = dec.get('op')
                if op not in DECISION_OPS:
                    issues.append(
                        (
                            ERROR,
                            f'{d_where}.op',
                            f'expected one of {", ".join(DECISION_OPS)}, got {op!r}',
                        )
                    )
                    continue
                cid = dec.get('contact_id')
                if op == 'add':
                    if cid is not None:
                        issues.append((ERROR, f'{d_where}.contact_id', 'must be null for add'))
                    _check_final(dec.get('final'), roster, run_window, f'{d_where}.final', issues)
                else:
                    if type(cid) is not int or cid < 1:
                        issues.append((ERROR, f'{d_where}.contact_id', 'expected an id >= 1'))
                    elif cid in seen_cids:
                        issues.append(
                            (ERROR, f'{d_where}.contact_id', f'duplicate decision for id {cid}')
                        )
                    else:
                        seen_cids.add(cid)
                    orig_ok = _check_original(dec.get('original'), f'{d_where}.original', issues)
                    if op == 'delete':
                        reason = dec.get('delete_reason')
                        if reason not in DELETE_REASONS:
                            issues.append(
                                (
                                    ERROR,
                                    f'{d_where}.delete_reason',
                                    f'expected one of {", ".join(DELETE_REASONS)}, got {reason!r}',
                                )
                            )
                    else:
                        final = dec.get('final')
                        if op == 'edit' and orig_ok and dec['original']['needs_review']:
                            if (
                                isinstance(final, dict)
                                and final.get('team') == 'own'
                                and final.get('jersey') is None
                            ):
                                issues.append(
                                    (
                                        ERROR,
                                        f'{d_where}.final.jersey',
                                        'cannot resolve a flagged own contact without a jersey '
                                        '(time-only nudge does not confirm identity)',
                                    )
                                )
                                continue
                        _check_final(final, roster, run_window, f'{d_where}.final', issues)
                note = dec.get('note')
                if note is not None and not isinstance(note, str):
                    issues.append((ERROR, f'{d_where}.note', 'expected a string'))
    return issues


def validate_labels(data, teams_dir=None):
    """Validate a committed ``va-touch-labels`` document (text-only, no player names)."""
    if not isinstance(data, dict):
        return [(ERROR, '$', 'labels.json must be a JSON object')]
    issues = []
    for key in getattr(data, 'duplicate_keys', ()):
        issues.append((ERROR, '$', f'duplicate key "{key}"'))
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}, got {version!r}'))
    if data.get('kind') != LABELS_KIND:
        issues.append((ERROR, 'kind', f'expected "{LABELS_KIND}", got {data.get("kind")!r}'))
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
    contacts = data.get('contacts')
    if not isinstance(contacts, list):
        issues.append((ERROR, 'contacts', 'expected a list'))
        return issues
    for i, item in enumerate(contacts):
        where = f'contacts[{i}]'
        if not isinstance(item, dict):
            issues.append((ERROR, where, 'expected an object'))
            continue
        if 'name' in item or 'player_name' in item:
            issues.append((ERROR, where, 'labels must not contain player names'))
        if not is_sha256(item.get('contacts_sha256')):
            issues.append((ERROR, f'{where}.contacts_sha256', 'expected a 64-hex SHA-256 string'))
        if type(item.get('set_index')) is not int or item['set_index'] < 1:
            issues.append((ERROR, f'{where}.set_index', 'expected an integer >= 1'))
        if type(item.get('rally_index')) is not int or item['rally_index'] < 1:
            issues.append((ERROR, f'{where}.rally_index', 'expected an integer >= 1'))
        op = item.get('op')
        if op not in DECISION_OPS:
            issues.append((ERROR, f'{where}.op', f'unknown op {op!r}'))
            continue
        if op == 'delete' and item.get('delete_reason') not in DELETE_REASONS:
            issues.append((ERROR, f'{where}.delete_reason', 'invalid delete_reason'))
        if op != 'delete':
            final_team = item.get('final_team')
            final_jersey = item.get('final_jersey')
            if final_team not in TEAMS:
                issues.append((ERROR, f'{where}.final_team', f'bad team {final_team!r}'))
            elif final_team == 'own' and (
                not isinstance(final_jersey, str)
                or (roster is not None and final_jersey not in roster)
            ):
                issues.append((ERROR, f'{where}.final_jersey', f'bad jersey {final_jersey!r}'))
            if not is_number(item.get('final_t')) or item['final_t'] < 0:
                issues.append((ERROR, f'{where}.final_t', 'expected seconds >= 0'))
        if not isinstance(item.get('was_flagged'), bool):
            issues.append((ERROR, f'{where}.was_flagged', 'expected true or false'))
    return issues


def validate_touches(data):
    """Validate a ``va-touch-times`` sidecar document (consumer: #78 M1)."""
    if not isinstance(data, dict):
        return [(ERROR, '$', 'touches.json must be a JSON object')]
    issues = []
    for key in getattr(data, 'duplicate_keys', ()):
        issues.append((ERROR, '$', f'duplicate key "{key}"'))
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}, got {version!r}'))
    if data.get('kind') != TOUCHES_KIND:
        issues.append((ERROR, 'kind', f'expected "{TOUCHES_KIND}", got {data.get("kind")!r}'))
    sets = data.get('sets')
    if not isinstance(sets, list):
        issues.append((ERROR, 'sets', 'expected a list of sets'))
        return issues
    for si, s_entry in enumerate(sets):
        s_where = f'sets[{si}]'
        if not isinstance(s_entry, dict):
            issues.append((ERROR, s_where, 'expected an object'))
            continue
        if type(s_entry.get('set_index')) is not int or s_entry['set_index'] < 1:
            issues.append((ERROR, f'{s_where}.set_index', 'expected an integer >= 1'))
        rallies = s_entry.get('rallies')
        if not isinstance(rallies, list):
            issues.append((ERROR, f'{s_where}.rallies', 'expected a list of rallies'))
            continue
        for ri, rally in enumerate(rallies):
            r_where = f'{s_where}.rallies[{ri}]'
            if not isinstance(rally, dict):
                issues.append((ERROR, r_where, 'expected an object'))
                continue
            if type(rally.get('rally_index')) is not int or rally['rally_index'] < 1:
                issues.append((ERROR, f'{r_where}.rally_index', 'expected an integer >= 1'))
            tokens = rally.get('tokens')
            times = rally.get('t')
            if not isinstance(tokens, list) or not isinstance(times, list):
                issues.append((ERROR, r_where, 'tokens and t must be lists'))
                continue
            if len(tokens) != len(times):
                issues.append((ERROR, f'{r_where}.t', 'must have the same length as tokens'))
                continue
            run_window = _check_window(
                rally.get('run_window'), f'{r_where}.run_window', issues, required=False
            )
            prev = None
            for ti, val in enumerate(times):
                if not is_number(val) or val < 0:
                    issues.append(
                        (ERROR, f'{r_where}.t[{ti}]', f'expected seconds >= 0, got {val!r}')
                    )
                    continue
                if prev is not None and val < prev:
                    issues.append((ERROR, f'{r_where}.t[{ti}]', 'times must be non-decreasing'))
                if run_window and not run_window[0] <= val <= run_window[1]:
                    issues.append(
                        (
                            ERROR,
                            f'{r_where}.t[{ti}]',
                            f'{val} is outside run_window {list(run_window)}',
                        )
                    )
                prev = val
    return issues


def _rate(num, den):
    return round(num / den, 4) if den else None


def _build_corrections_for_rally(decisions, offset_s):
    corrections = []
    for dec in decisions:
        op = dec['op']
        note = dec.get('note')
        if op == 'confirm':
            if not dec['original']['needs_review']:
                continue
            final = dec['final']
            entry = {'id': dec['contact_id'], 'team': final['team'], 'jersey': final['jersey']}
            if abs(final['t'] - dec['original']['t']) > 1e-6:
                entry['t'] = round(final['t'] + offset_s, 3)
            if note:
                entry['note'] = note
            corrections.append(entry)
        elif op == 'edit':
            final = dec['final']
            entry = {
                'id': dec['contact_id'],
                'team': final['team'],
                'jersey': final['jersey'],
                't': round(final['t'] + offset_s, 3),
            }
            if note:
                entry['note'] = note
            corrections.append(entry)
        elif op == 'delete':
            entry = {'id': dec['contact_id'], 'delete': True}
            entry['note'] = f'{dec["delete_reason"]}: {note}' if note else dec['delete_reason']
            corrections.append(entry)
        elif op == 'add':
            final = dec['final']
            entry = {
                'add': {
                    't': round(final['t'] + offset_s, 3),
                    'team': final['team'],
                    'jersey': final['jersey'],
                }
            }
            if note:
                entry['note'] = note
            corrections.append(entry)
    return corrections


def import_feedback(
    feedback_data,
    rallies_dir=None,
    work_dir=None,
    labels_path=None,
    teams_dir=None,
    manifests_dir=None,
    dry_run=False,
    force=False,
):
    """Validate feedback, check ``contacts_sha256``, write ``*.corrections.json`` and labels.

    All rallies are validated in memory before any file is written. Existing output files are
    never overwritten unless ``force=True``.

    Returns:
        dict: Summary counts, acceptance rates, unflagged vs flagged error rates, and paths.

    Raises:
        ValueError: Invalid feedback, missing/corrupt contacts file, ``contacts_sha256``
            mismatch, or invalid generated corrections/labels.
        FileExistsError: Target output exists and ``force=False``.
    """
    issues = validate_feedback(feedback_data, teams_dir=teams_dir)
    if has_errors(issues):
        raise ValueError('\n'.join(format_issues('feedback.json', issues)))

    dataset = feedback_data['dataset']
    match_file = feedback_data['match_file']
    rallies_root = (
        Path(rallies_dir)
        if rallies_dir
        else Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    )
    out_labels_path = (
        Path(labels_path) if labels_path else default_labels_path(dataset, match_file)
    )
    manifest_path = default_manifest_path(dataset, match_file, manifests_dir)
    manifest = None
    if manifest_path.is_file():
        manifest, _ = load_manifest(manifest_path, check_video=False, teams_dir=teams_dir)

    pending_writes = []
    label_rows = []
    reviewed = ignored = confirmed = edited = added = 0
    deleted_reasons = Counter()
    team_ok = jersey_ok = time_ok = non_add_non_del = 0
    unflagged_total = unflagged_errors = flagged_total = flagged_errors = 0

    for s_entry in feedback_data['sets']:
        set_index = s_entry['set_index']
        m_set = get_set(manifest, set_index) if manifest else None
        offset_s = float((m_set or {}).get('t_offset_s') or 0.0)
        for rally in s_entry['rallies']:
            if rally['status'] == 'ignored':
                ignored += 1
                continue
            reviewed += 1
            ridx = rally['rally_index']
            c_path = rallies_root / f's{set_index}-r{ridx}.contacts.json'
            if not c_path.is_file():
                raise ValueError(f'{rally["rally_id"]}: contacts file not found: {c_path}')
            actual_sha = raw_file_sha256(c_path)
            if actual_sha != rally['contacts_sha256']:
                raise ValueError(
                    f'{rally["rally_id"]}: contacts_sha256 mismatch '
                    f'(feedback {rally["contacts_sha256"][:12]}, local {actual_sha[:12]}); '
                    'contacts.json was regenerated since suggestions were exported'
                )
            raw_doc, c_issues = load_contacts(c_path, use_corrections=False, teams_dir=teams_dir)
            if raw_doc is None or has_errors(c_issues):
                raise ValueError('\n'.join(format_issues(str(c_path), c_issues)))

            decisions = rally['decisions']
            corr_list = _build_corrections_for_rally(decisions, offset_s)
            if corr_list:
                corr_doc = {'schema_version': CONTACTS_SCHEMA_VERSION, 'corrections': corr_list}
                target = corrections_path(c_path)
                merged, m_issues = apply_corrections(
                    raw_doc, corr_doc, target.name, teams_dir=teams_dir
                )
                if merged is None or has_errors(m_issues):
                    raise ValueError('\n'.join(format_issues(str(target), m_issues)))
                pending_writes.append((target, corr_doc))

            for dec in decisions:
                op = dec['op']
                orig = dec.get('original')
                final = dec.get('final')
                was_flagged = bool(orig['needs_review']) if orig else False
                if op == 'confirm':
                    confirmed += 1
                    is_error = False
                elif op == 'edit':
                    edited += 1
                    is_error = (
                        final['team'] != orig['team']
                        or final['jersey'] != orig.get('jersey')
                        or abs(final['t'] - orig['t']) > TIMING_TOLERANCE_S
                    )
                elif op == 'delete':
                    deleted_reasons[dec['delete_reason']] += 1
                    is_error = True
                else:
                    added += 1
                    is_error = False

                if op != 'add':
                    if was_flagged:
                        flagged_total += 1
                        flagged_errors += int(is_error)
                    else:
                        unflagged_total += 1
                        unflagged_errors += int(is_error)
                if op in ('confirm', 'edit'):
                    non_add_non_del += 1
                    team_ok += int(final['team'] == orig['team'])
                    jersey_ok += int(final['jersey'] == orig.get('jersey'))
                    time_ok += int(abs(final['t'] - orig['t']) <= TIMING_TOLERANCE_S)

                label_rows.append(
                    {
                        'rally_id': rally['rally_id'],
                        'set_index': set_index,
                        'rally_index': ridx,
                        'contacts_sha256': rally['contacts_sha256'],
                        'contact_id': dec.get('contact_id'),
                        'op': op,
                        'delete_reason': dec.get('delete_reason'),
                        'original_team': orig['team'] if orig else None,
                        'original_jersey': orig.get('jersey') if orig else None,
                        'original_t': orig['t'] if orig else None,
                        'was_flagged': was_flagged,
                        'final_team': final['team'] if final else None,
                        'final_jersey': final['jersey'] if final else None,
                        'final_t': final['t'] if final else None,
                        'note': dec.get('note') or '',
                    }
                )

    labels_doc = {
        'schema_version': SCHEMA_VERSION,
        'kind': LABELS_KIND,
        'dataset': dataset,
        'match_file': match_file,
        'config_sha': (feedback_data.get('suggestions_ref') or {}).get('config_sha'),
        'contacts': label_rows,
    }
    l_issues = validate_labels(labels_doc, teams_dir=teams_dir)
    if has_errors(l_issues):
        raise ValueError('\n'.join(format_issues('labels.json', l_issues)))

    all_writes = [*pending_writes, (out_labels_path, labels_doc)]
    if not dry_run:
        if not force:
            for target, _ in all_writes:
                if target.exists():
                    raise FileExistsError(f'{target} already exists; pass --force to overwrite it')
        for target, payload in all_writes:
            _write_json_atomic(target, payload)

    deleted_total = sum(deleted_reasons.values())
    return {
        'rallies_reviewed': reviewed,
        'rallies_ignored': ignored,
        'confirmed': confirmed,
        'edited': edited,
        'deleted': deleted_total,
        'deleted_by_reason': dict(sorted(deleted_reasons.items())),
        'added': added,
        'acceptance': {
            'team': _rate(team_ok, non_add_non_del),
            'jersey': _rate(jersey_ok, non_add_non_del),
            't': _rate(time_ok, non_add_non_del),
        },
        'unflagged_total': unflagged_total,
        'unflagged_errors': unflagged_errors,
        'unflagged_error_rate': _rate(unflagged_errors, unflagged_total),
        'flagged_total': flagged_total,
        'flagged_errors': flagged_errors,
        'flagged_error_rate': _rate(flagged_errors, flagged_total),
        'written_corrections': [] if dry_run else [str(p) for p, _ in pending_writes],
        'labels_path': None if dry_run else str(out_labels_path),
    }


def _pct(value):
    return '-' if value is None else f'{value * 100:.1f}%'


def format_feedback_summary(summary):
    """Format the ``import_feedback`` summary metrics as plain text."""
    reasons = ', '.join(f'{k}={v}' for k, v in summary['deleted_by_reason'].items()) or '-'
    acc = summary['acceptance']
    lines = [
        f'rallies    : {summary["rallies_reviewed"]} reviewed, '
        f'{summary["rallies_ignored"]} ignored',
        f'decisions  : {summary["confirmed"]} confirmed, {summary["edited"]} edited, '
        f'{summary["deleted"]} deleted ({reasons}), {summary["added"]} added',
        f'acceptance : team {_pct(acc["team"])} · jersey {_pct(acc["jersey"])} · '
        f't(±{TIMING_TOLERANCE_S:.2f}s) {_pct(acc["t"])}',
        f'errors     : unflagged {summary["unflagged_errors"]}/{summary["unflagged_total"]} '
        f'({_pct(summary["unflagged_error_rate"])}) · flagged '
        f'{summary["flagged_errors"]}/{summary["flagged_total"]} '
        f'({_pct(summary["flagged_error_rate"])})',
    ]
    if summary['labels_path']:
        lines.append(
            f'wrote      : {len(summary["written_corrections"])} corrections file(s), '
            f'labels -> {summary["labels_path"]}'
        )
    else:
        lines.append('dry run    : no files written')
    return '\n'.join(lines)


def read_feedback(path):
    """Read a JSON feedback file."""
    return read_json(path)
