"""``align-contacts``: write log-aligned contacts beside each rally's ``contacts.json`` (#72).

For every ``<work>/<dataset>/<match>/rallies/<sN-rM>.contacts.json`` (sibling
``*.corrections.json`` merged unless ``use_corrections`` is False), runs ``log_align`` against
the rally's logged tokens, outcome and ``@t:`` window and writes ``<sN-rM>.aligned.json``
(``kind: "va-aligned-contacts"``) next to it, for the court view and the logger pre-fill.
Standard library only.
"""

import re
from pathlib import Path

from analytics import parse_log
from video_ai.common import WORK_DIR, match_log_path, write_json
from video_ai.contacts import corrections_path
from video_ai.log_align import ALIGNER_NAME, ALIGNER_VERSION, PARAMS, align_rally
from video_ai.suggestions import raw_file_sha256
from video_ai.touch_review import TouchReviewError, load_rally_contacts, manifest_offsets

ALIGNED_KIND = 'va-aligned-contacts'
ALIGNED_SCHEMA_VERSION = 1
_LOCAL_ID = re.compile(r'^s(\d+)-r(\d+)$')


class AlignError(Exception):
    """The match log or manifest is unusable, or a requested rally does not exist."""


def aligned_path(contacts_path):
    """``.../sN-rM.contacts.json`` -> ``.../sN-rM.aligned.json``."""
    path = Path(contacts_path)
    suffix = '.contacts.json'
    if not path.name.endswith(suffix):
        raise ValueError(f'not a contacts file name: {path.name}')
    return path.with_name(path.name[: -len(suffix)] + '.aligned.json')


def _local(t, offset):
    return None if t is None else round(t + offset, 3)


def aligned_document(contacts_doc, rally_source, offset, inputs):
    """Build the ``va-aligned-contacts`` document of one rally.

    ``t`` values are on the contacts file's (local video) time base, like the sibling
    ``contacts.json``; ``t_log`` = ``t - t_offset_s`` is the ``@t:`` base.
    """
    contacts = [{**c, 't': round(c['t'] - offset, 3)} for c in contacts_doc['contacts']]
    tokens = rally_source.get('tokens') or []
    outcomes = rally_source.get('outcomes') or []
    timestamps = rally_source.get('timestamps') or []
    result = align_rally(contacts, tokens, outcomes, timestamps)
    rally_id = contacts_doc['rally']['rally_id']
    window = result['window']
    return {
        'kind': ALIGNED_KIND,
        'schema_version': ALIGNED_SCHEMA_VERSION,
        'dataset': contacts_doc['dataset'],
        'match_file': contacts_doc['match_file'],
        'set_index': contacts_doc['set_index'],
        'rally_id': rally_id,
        'rally_index': int(_LOCAL_ID.match(rally_id.rsplit(':', 1)[-1]).group(2)),
        'aligner': {'name': ALIGNER_NAME, 'version': ALIGNER_VERSION, 'params': PARAMS},
        'inputs': inputs,
        't_offset_s': offset,
        'log': {
            'tokens': list(tokens),
            'outcomes': [dict(o) for o in outcomes],
            'timestamps': [dict(s) for s in timestamps],
        },
        'window_log': window,
        'cost': result['cost'],
        'contacts': [
            {**c, 't': _local(c['t'], offset), 't_log': c['t']} for c in result['contacts']
        ],
        'tokens': [
            {**row, 't': _local(row['t'], offset), 't_log': row['t']} for row in result['tokens']
        ],
        'dropped': [
            {**row, 't': _local(row['t'], offset), 't_log': row['t']} for row in result['dropped']
        ],
    }


def align_match(
    dataset,
    match_file,
    work_dir=None,
    manifests_dir=None,
    teams_dir=None,
    use_corrections=True,
    rallies=None,
    force=False,
):
    """Align every rally of a match that has a ``contacts.json`` and write ``*.aligned.json``.

    Args:
        rallies (list[str] | None): Only these local rally ids (``'s1-r5'``).
        force (bool): Overwrite existing ``*.aligned.json`` files.

    Returns:
        list[dict]: One row per rally: ``rally_id``, ``status`` (``written``, ``exists`` or
            ``error``), ``path``, ``message`` and, when written, ``matched_tokens``,
            ``tokens``, ``contacts`` and ``dropped``.

    Raises:
        AlignError: The log cannot be read, the manifest is invalid, or a requested rally
            has no contacts file.
    """
    log_path = match_log_path(dataset, match_file, teams_dir)
    try:
        log_text = log_path.read_text(encoding='utf-8')
    except OSError as exc:
        raise AlignError(f'cannot read match log {log_path}: {exc}') from exc
    replay = parse_log(log_text)['replay']
    sets = {s['number']: s for s in replay.get('sets', ())}
    try:
        offsets = manifest_offsets(dataset, match_file, manifests_dir, teams_dir)
    except TouchReviewError as exc:
        raise AlignError(str(exc)) from exc
    folder = Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    found = {}
    for path in folder.glob('s*-r*.contacts.json') if folder.is_dir() else ():
        local = path.name[: -len('.contacts.json')]
        m = _LOCAL_ID.match(local)
        if m:
            found[(int(m.group(1)), int(m.group(2)))] = local
    if rallies:
        wanted = set(rallies)
        missing = sorted(wanted - set(found.values()))
        if missing:
            raise AlignError(f'no contacts file for {", ".join(missing)} in {folder}')
        found = {k: v for k, v in found.items() if v in wanted}
    rows = []
    for (set_index, rally_index), local in sorted(found.items()):
        rally_id = f'{match_file}:{local}'
        row = {'rally_id': rally_id, 'status': 'error', 'path': None, 'message': None}
        rows.append(row)
        doc, error = load_rally_contacts(
            dataset, match_file, set_index, rally_index, work_dir, use_corrections, teams_dir
        )
        if doc is None:
            row['message'] = error or 'no contacts file'
            continue
        source = (sets.get(set_index) or {}).get('source', {}).get('rallies') or []
        if not 1 <= rally_index <= len(source):
            row['message'] = f'the log has no rally {local}'
            continue
        contacts_file = folder / f'{local}.contacts.json'
        out = aligned_path(contacts_file)
        row['path'] = str(out)
        if out.exists() and not force:
            row['status'] = 'exists'
            row['message'] = f'{out.name} already exists; pass --force to overwrite it'
            continue
        corr = corrections_path(contacts_file)
        use_corr = use_corrections and corr.is_file()
        inputs = {
            'contacts': contacts_file.name,
            'contacts_sha256': raw_file_sha256(contacts_file),
            'corrections': corr.name if use_corr else None,
            'corrections_sha256': raw_file_sha256(corr) if use_corr else None,
        }
        inputs['config_sha'] = (doc.get('generator') or {}).get('config_sha')
        offset = float(offsets.get(set_index, 0.0))
        aligned = aligned_document(doc, source[rally_index - 1], offset, inputs)
        write_json(out, aligned)
        row['status'] = 'written'
        row['tokens'] = len(aligned['tokens'])
        row['matched_tokens'] = sum(t['t'] is not None for t in aligned['tokens'])
        row['contacts'] = len(aligned['contacts'])
        row['dropped'] = len(aligned['dropped'])
    return rows
