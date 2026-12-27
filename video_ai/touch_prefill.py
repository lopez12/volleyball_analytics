"""Export private, development-only touch proposals from per-rally alignment artifacts."""

import math
import os
import re
from itertools import pairwise
from pathlib import Path

from analytics import (
    TOUCH_PREFILL_KIND,
    TOUCH_PREFILL_SCHEMA_VERSION,
    parse_log,
    validate_touch_prefill_document,
)
from video_ai.align_contacts import ALIGNED_KIND, ALIGNED_SCHEMA_VERSION
from video_ai.common import (
    REPO_ROOT,
    SPLIT_PATH,
    TEAMS_DIR,
    WORK_DIR,
    format_issues,
    is_confidence,
    is_number,
    match_log_path,
    read_json,
    write_json,
)
from video_ai.manifest import default_manifest_path
from video_ai.rallies import development_matches, load_split
from video_ai.touch_review import TouchReviewError, manifest_offsets

_ALIGNED_FILE = re.compile(r's([1-9][0-9]*)-r([1-9][0-9]*)\.aligned\.json')
_SNAPSHOT_KEYS = ('tokens', 'outcomes', 'timestamps')


def _object(value, field):
    """Return a JSON object whose keys are unambiguous."""
    if not isinstance(value, dict) or getattr(value, 'duplicate_keys', ()):
        raise ValueError(f'{field} must be an object without duplicate keys')
    return value


def _development_split(path, teams_dir):
    """Load a usable development split using the shared split rules."""
    try:
        split, issues = load_split(path, teams_dir)
    except TypeError as exc:
        raise ValueError(f'{path}: invalid split') from exc
    if split is None:
        raise ValueError('\n'.join(format_issues(path, issues)))
    _object(split, 'split')
    for item in split['excluded']:
        _object(item, 'split exclusion')
    return split


def _require_development(dataset, match_file, split_path, teams_dir):
    """Refuse matches outside development before reading a log or alignment cache."""
    base = _development_split(SPLIT_PATH, TEAMS_DIR)
    # A custom split can further restrict the repo dataset, never unblind it.
    if dataset.casefold() == base['dataset'].casefold() and match_file not in development_matches(
        base
    ):
        raise ValueError(f'{dataset} {match_file} is not in the repository development split')
    split = _development_split(split_path, teams_dir) if split_path else base
    if split['dataset'] != dataset or match_file not in development_matches(split):
        raise ValueError(f'{dataset} {match_file} is not in the selected development split')


def _output_path(path, teams_dir):
    """Allow private destinations, not published output or any repository source path."""
    try:
        target = Path(path).resolve()
        teams_root = Path(teams_dir).resolve()
    except RuntimeError as exc:
        raise ValueError(f'cannot resolve output or teams path: {exc}') from exc
    checked = (Path(os.path.abspath(path)), target)
    for candidate in checked:
        if candidate.is_relative_to(REPO_ROOT) and not candidate.is_relative_to(WORK_DIR):
            raise ValueError('output inside the repository must be under video_ai/work')
        # Also protect an alternate teams tree outside the repository.
        if candidate.is_relative_to(teams_root):
            raise ValueError('output must not be under the teams directory')
    return target


def _read_alignment(path, identity):
    """Read an alignment and check the schema header and full rally identity."""
    doc = _object(read_json(path), 'alignment')
    if doc.get('kind') != ALIGNED_KIND or (
        type(doc.get('schema_version')) is not int
        or doc['schema_version'] != ALIGNED_SCHEMA_VERSION
    ):
        raise ValueError('unsupported aligned-contacts kind or schema_version')
    if any(
        doc.get(key) != value or type(doc[key]) is not type(value)
        for key, value in identity.items()
    ):
        raise ValueError(f'alignment identity does not match {identity["rally_id"]}')
    return doc


def _stale_fields(doc, source):
    """Return the snapshot fields that no longer match the aligner's current log inputs."""
    log = _object(doc.get('log'), 'log snapshot')
    if any(not isinstance(log.get(field), list) for field in _SNAPSHOT_KEYS):
        raise ValueError('log snapshot must contain tokens, outcomes and timestamps lists')
    return [field for field in _SNAPSHOT_KEYS if log[field] != (source.get(field) or [])]


def _generator(doc):
    """Read recorded provenance, keeping parameters for comparison across rallies."""
    aligner = _object(doc.get('aligner'), 'aligner')
    inputs = _object(doc.get('inputs'), 'inputs')
    params = _object(aligner.get('params'), 'aligner.params')
    if 'config_sha' not in inputs:
        raise ValueError('inputs.config_sha is missing')
    return {
        'aligner': aligner.get('name'),
        'aligner_version': aligner.get('version'),
        'config_sha': inputs['config_sha'],
    }, params


def _rows(doc, field):
    """Yield the alignment's rows with a diagnostic for malformed input."""
    rows = doc.get(field)
    if not isinstance(rows, list):
        raise ValueError(f'{field} must be a list')
    for i, row in enumerate(rows):
        yield _object(row, f'{field}[{i}]')


def _mark(row, offset, seen, proposal):
    """Validate a contact identity and its clock mapping; copy t_log verbatim."""
    contact_id = row.get('contact_id')
    if type(contact_id) is not int or contact_id in seen:
        raise ValueError('contact_id must be an integer unique among kept and dropped contacts')
    seen.add(contact_id)
    t, t_log = row.get('t'), row.get('t_log')
    # align-contacts rounds the reconstructed local time to milliseconds.
    if not (is_number(t) and is_number(t_log)) or not math.isclose(
        t, t_log + offset, rel_tol=0, abs_tol=0.000501
    ):
        raise ValueError(f'contact {contact_id}: t and t_log disagree with t_offset_s')
    mark = {'t': t_log, 'contact_id': contact_id}
    if proposal:
        confidence = row.get('alignment_confidence')
        if not is_confidence(confidence):
            raise ValueError(f'contact {contact_id}: invalid alignment_confidence')
        mark['confidence'] = confidence
    return mark


def _token_index(row, tokens):
    """Return a zero-based token index that agrees with the current token snapshot."""
    index = row.get('token_index')
    if type(index) is not int or not 0 <= index < len(tokens) or row.get('token') != tokens[index]:
        raise ValueError('invalid token_index or token in alignment')
    return index


def _rally_prefill(doc, tokens, offset):
    """Project an alignment onto the v1 own/rival/neutral lists."""
    own, rival, unassigned = [None] * len(tokens), [], []
    seen, matched = set(), {}
    for row in _rows(doc, 'contacts'):
        mark = _mark(row, offset, seen, proposal=True)
        if row.get('team') == 'own':
            index = _token_index(row, tokens)
            if index in matched:
                raise ValueError(f'multiple own contacts for token_index {index}')
            matched[index] = row
            own[index] = mark
        elif row.get('team') == 'opponent':
            if row.get('token_index') is not None or row.get('token') is not None:
                raise ValueError('opponent contact must not reference an own token')
            rival.append(mark)
        else:
            raise ValueError('aligned contact team must be own or opponent')

    # The producer stores a second view of the own mapping. Reject contradictory identities,
    # rather than exporting a prediction from whichever list happens to be read first.
    keys = ('contact_id', 't', 't_log', 'alignment_confidence')
    indexes = set()
    for row in _rows(doc, 'tokens'):
        index = _token_index(row, tokens)
        contact = matched.get(index, {})
        if index in indexes or any(
            key not in row
            or type(row[key]) is not type(contact.get(key))
            or row[key] != contact.get(key)
            for key in keys
        ):
            raise ValueError(f'token row {index} disagrees with aligned contacts')
        indexes.add(index)
    if len(indexes) != len(tokens):
        raise ValueError('missing token rows in alignment')
    if any(first > second for first, second in pairwise(mark['t'] for mark in own if mark)):
        raise ValueError('own proposals are not in chronological token order')

    for row in _rows(doc, 'dropped'):
        mark = _mark(row, offset, seen, proposal=False)
        reason = row.get('reason')
        if reason == 'unaligned':
            unassigned.append(mark)
        elif reason not in ('outside_window', 'no_log'):
            raise ValueError(f'unknown dropped contact reason: {reason!r}')
    return {
        'rally_index': doc['rally_index'],
        'tokens': tokens,
        'own': own,
        'rival': sorted(rival, key=lambda mark: mark['t']),
        'unassigned': sorted(unassigned, key=lambda mark: mark['t']),
    }


def export_touch_prefill(
    dataset,
    match_file,
    *,
    out=None,
    work_dir=None,
    teams_dir=None,
    split_path=None,
    manifests_dir=None,
    warn=print,
):
    """Validate a match's alignments and atomically write its private touch-prefill document.

    Returns:
        tuple[Path, int]: Output path and count of exported rallies.

    Raises:
        ValueError: The split, inputs, provenance or output destination is unusable.
        OSError: An input cannot be read or the output cannot be written.
    """
    parts = dataset.split('/')
    if len(parts) != 2 or any(
        not p or p.endswith(('.', ' ')) or any(c in p for c in '\\/:') for p in (*parts, match_file)
    ):
        raise ValueError('expected a team/tournament dataset and a plain match log stem')
    teams_dir = teams_dir or TEAMS_DIR
    _require_development(dataset, match_file, split_path, teams_dir)
    folder = Path(work_dir or WORK_DIR, *parts, match_file)
    target = _output_path(out or folder / f'{match_file}.touch-prefill.json', teams_dir)
    log_path = match_log_path(dataset, match_file, teams_dir)
    sources = {
        (entry['number'], i): source
        for entry in parse_log(log_path.read_text(encoding='utf-8'))['replay']['sets']
        for i, source in enumerate(entry['source']['rallies'], 1)
    }
    offsets = None
    if default_manifest_path(dataset, match_file, manifests_dir).is_file():
        try:
            offsets = manifest_offsets(dataset, match_file, manifests_dir, teams_dir)
        except TouchReviewError as exc:
            raise ValueError(str(exc)) from exc

    found = {}
    for path in (folder / 'rallies').glob('*.aligned.json'):
        filename = _ALIGNED_FILE.fullmatch(path.name)
        if filename is None:
            raise ValueError(f'unexpected alignment filename: {path.name}')
        found[tuple(map(int, filename.groups()))] = path

    sets, provenance = {}, None
    count, usable = 0, False
    for key in sorted(sources.keys() | found.keys()):
        set_index, rally_index = key
        local_id = f's{set_index}-r{rally_index}'
        if key not in found:
            warn(f'{local_id}: missing aligned.json')
            continue
        if key not in sources:
            warn(f'{local_id}: stale alignment (rally no longer in log); skipped')
            continue
        path, source = found[key], sources[key]
        try:
            doc = _read_alignment(
                path,
                {
                    'dataset': dataset,
                    'match_file': match_file,
                    'set_index': set_index,
                    'rally_index': rally_index,
                    'rally_id': f'{match_file}:{local_id}',
                },
            )
            stale = _stale_fields(doc, source)
            if stale:
                warn(f'{local_id}: stale alignment (changed log {", ".join(stale)}); skipped')
                continue
            current = _generator(doc)
            if provenance is not None and current != provenance:
                raise ValueError('incompatible aligner or detector config_sha across rallies')
            provenance = current
            offset = doc.get('t_offset_s')
            if not is_number(offset):
                raise ValueError('t_offset_s must be finite')
            entry = sets.setdefault(
                set_index, {'set_index': set_index, 't_offset_s': offset, 'rallies': []}
            )
            if offset != entry['t_offset_s']:
                raise ValueError('inconsistent t_offset_s within the set')
            if offsets is not None and offset != offsets.get(set_index, 0.0):
                raise ValueError('t_offset_s does not match the current manifest')
            rally = _rally_prefill(doc, source['tokens'], offset)
            entry['rallies'].append(rally)
            count += 1
            usable = usable or bool(any(rally['own']) or rally['rival'] or rally['unassigned'])
        except (ValueError, OSError, OverflowError) as exc:
            raise ValueError(f'{path.name}: {exc}') from exc

    if not usable:
        raise ValueError('no usable aligned proposals or hints; no prefill written')
    result = {
        'kind': TOUCH_PREFILL_KIND,
        'schema_version': TOUCH_PREFILL_SCHEMA_VERSION,
        'dataset': dataset,
        'match_file': match_file,
        'generator': provenance[0],
        'sets': list(sets.values()),
    }
    errors = validate_touch_prefill_document(result)
    if errors:
        raise ValueError('invalid touch-prefill: ' + '; '.join(errors))
    if target.exists():
        previous = _object(read_json(target), 'existing output')
        if any(previous.get(k) != result[k] for k in ('kind', 'dataset', 'match_file')):
            raise ValueError(f'refusing to overwrite an unrelated file: {target}')
    write_json(target, result)
    return target, count
