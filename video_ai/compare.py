"""``compare-rallies`` (Phase 1 view): human jersey order vs detected contacts, per sampled rally.

For each rally in a sample, the human log's own-team touches are aligned with the model's
own-team contacts from ``<work>/<dataset>/<match>/rallies/<sN-rM>.contacts.json`` (with any
reviewer corrections merged). The tool prints a side-by-side sheet and pre-fills
``rally_review.csv``; the reviewer then watches the clip and fills in ``verdict``,
``error_category`` and ``note``.
"""

import csv
import io
from pathlib import Path

from video_ai.common import ERROR, WORK_DIR, format_t, token_jersey
from video_ai.contacts import load_contacts

REVIEW_COLUMNS = (
    'rally_id',
    'phase',
    'purpose',
    'item',
    'human',
    'model',
    'auto',
    'verdict',
    'error_category',
    'note',
)
ERROR_CATEGORIES = (
    'missed_contact',
    'false_contact',
    'timing',
    'wrong_team',
    'wrong_jersey_unflagged',
    'wrong_jersey_flagged',
    'ball_lost',
)
UNKNOWN = '?'


def rally_contacts_path(dataset, rally_id, work_dir=None):
    """Return the per-rally contacts file for ``'<match>:<sN-rM>'``."""
    match_file, local_id = rally_id.split(':', 1)
    return Path(
        work_dir or WORK_DIR,
        *dataset.split('/'),
        match_file,
        'rallies',
        f'{local_id}.contacts.json',
    )


def _conf(value):
    text = f'{value:.2f}'
    return text[1:] if text.startswith('0.') else text


def model_label(contact):
    """Short display of a model contact, e.g. ``22 (.91)`` or ``? (2 .44 | 12 .38)``."""
    if contact.get('jersey') is not None:
        return f'{contact["jersey"]} ({_conf(contact["confidence"])})'
    candidates = (contact.get('candidates') or [])[:2]
    if not candidates:
        return UNKNOWN
    inner = ' | '.join(f'{c["jersey"]} {_conf(c["score"])}' for c in candidates)
    return f'{UNKNOWN} ({inner})'


def model_cell(contact):
    """CSV display of a model contact's jersey, e.g. ``22`` or ``?(2|12)``."""
    if contact.get('jersey') is not None:
        return contact['jersey']
    candidates = (contact.get('candidates') or [])[:2]
    if not candidates:
        return UNKNOWN
    return f'{UNKNOWN}({"|".join(c["jersey"] for c in candidates)})'


def _sub_cost(human, contact):
    if contact.get('jersey') is None:
        candidates = [c['jersey'] for c in contact.get('candidates') or []]
        return 0.25 if human in candidates else 0.75
    return 0.0 if contact['jersey'] == human else 1.0


def align(human, model):
    """Levenshtein-align human jerseys with model contacts.

    Returns:
        list[tuple[int | None, int | None]]: ``(human_index, model_index)`` columns; None marks a
            gap (a missed or an extra contact).
    """
    n, m = len(human), len(model)
    cost = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        cost[i][0] = float(i)
    for j in range(1, m + 1):
        cost[0][j] = float(j)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost[i][j] = min(
                cost[i - 1][j - 1] + _sub_cost(human[i - 1], model[j - 1]),
                cost[i - 1][j] + 1.0,
                cost[i][j - 1] + 1.0,
            )
    columns, i, j = [], n, m
    while i > 0 or j > 0:
        if (
            i > 0
            and j > 0
            and cost[i][j] == cost[i - 1][j - 1] + _sub_cost(human[i - 1], model[j - 1])
        ):
            columns.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i > 0 and cost[i][j] == cost[i - 1][j] + 1.0:
            columns.append((i - 1, None))
            i -= 1
        else:
            columns.append((None, j - 1))
            j -= 1
    columns.reverse()
    return columns


def compare_rally(rally, contacts_doc, phase, purpose):
    """Build the review rows and sheet columns for one sampled rally.

    Args:
        rally (dict): One entry of a rally sample.
        contacts_doc (dict | None): Its per-rally contacts (None when there is no output yet).
        phase (int): Video AI phase recorded in the rows.
        purpose (str): 'tune' or 'check'.

    Returns:
        dict: ``rows`` (review CSV rows), ``columns`` (human/model cells) and a ``summary``.
    """
    human = [token_jersey(tok) or UNKNOWN for tok in rally['human_tokens']]

    def row(item, human_value, model_value, auto):
        return {
            'rally_id': rally['rally_id'],
            'phase': phase,
            'purpose': purpose,
            'item': item,
            'human': human_value,
            'model': model_value,
            'auto': auto,
            'verdict': '',
            'error_category': '',
            'note': '',
        }

    if contacts_doc is None:
        return {
            'rows': [row('own_count', len(human), '', 'no_output')],
            'columns': [(h, '') for h in human],
            'summary': 'no model output for this rally',
            'opponent': None,
        }

    contacts = contacts_doc['contacts']
    own = [c for c in contacts if c['team'] == 'own']
    opponent = sum(c['team'] == 'opponent' for c in contacts)
    unknown = sum(c['team'] == 'unknown' for c in contacts)
    rows = [
        row('own_count', len(human), len(own), 'match' if len(human) == len(own) else 'mismatch')
    ]
    columns, matched, flagged, reasons, missing, extra = [], 0, 0, [], 0, 0
    for hi, mi in align(human, own):
        contact = own[mi] if mi is not None else None
        if hi is None:
            extra += 1
            rows.append(row(f'extra{extra}_jersey', '', model_cell(contact), 'extra'))
            columns.append(('', model_label(contact)))
            continue
        item = f'touch{hi + 1}_jersey'
        if contact is None:
            missing += 1
            rows.append(row(item, human[hi], '', 'missing'))
            columns.append((human[hi], ''))
            continue
        if human[hi] == UNKNOWN:
            auto = 'unverifiable'
        elif contact.get('jersey') == human[hi]:
            auto = 'match'
            matched += 1
        elif contact['needs_review']:
            auto = 'flagged'
        else:
            auto = 'mismatch'
        if contact['needs_review']:
            flagged += 1
            reasons += [r for r in contact['review_reasons'] if r not in reasons]
        rows.append(row(item, human[hi], model_cell(contact), auto))
        columns.append((human[hi], model_label(contact)))
    rows.append(row('opponent_count', '', opponent, 'video_only'))
    rows.append(row('unknown_team_count', '', unknown, 'video_only'))

    parts = [f'own count {len(own)}/{len(human)}', f'jersey {matched}/{len(human)}']
    if flagged:
        parts.append(f'{flagged} flagged ({", ".join(reasons)})')
    if missing:
        parts.append(f'{missing} missing')
    if extra:
        parts.append(f'{extra} extra')
    if unknown:
        parts.append(f'{unknown} unknown team')
    return {'rows': rows, 'columns': columns, 'summary': ' · '.join(parts), 'opponent': opponent}


def format_sheet_block(rally, result, sample):
    """Render one rally of the side-by-side sheet."""
    lo, hi = rally['run_window']
    header = (
        f'{rally["rally_id"]}   @t:{format_t(rally["start"])}-{format_t(rally["end"])}   '
        f'run {lo:.1f}-{hi:.1f}   {sample["purpose"]}, seed {sample["seed"]}'
    )
    widths = [max(len(str(h)), len(str(m))) + 3 for h, m in result['columns']]
    human_line = ''.join(
        str(h).ljust(w) for (h, _), w in zip(result['columns'], widths, strict=True)
    )
    model_line = ''.join(
        str(m).ljust(w) for (_, m), w in zip(result['columns'], widths, strict=True)
    )
    if result['opponent'] is not None:
        model_line += f'  opponent contacts: {result["opponent"]}'
    return '\n'.join(
        [
            header,
            f'human own touches : {human_line.rstrip() or "-"}',
            f'model own touches : {model_line.rstrip() or "-"}',
            f'auto              : {result["summary"]}',
        ]
    )


def compare_sample(sample, work_dir=None, teams_dir=None):
    """Compare every rally of a sample with its per-rally contacts.

    Returns:
        tuple[str, list[dict], list]: The sheet text, review rows and issues found while loading.
    """
    dataset = sample['dataset']
    blocks, rows, issues = [], [], []
    for rally in sample['rallies']:
        path = rally_contacts_path(dataset, rally['rally_id'], work_dir)
        doc = None
        if path.is_file():
            doc, doc_issues = load_contacts(path, teams_dir=teams_dir)
            issues += [(sev, f'{path.name}:{where}', msg) for sev, where, msg in doc_issues]
            expected = rally['rally_id'].split(':', 1)[0], rally['set'], rally['rally_id']
            if doc is not None:
                found = (
                    doc['match_file'],
                    doc['set_index'],
                    (doc.get('rally') or {}).get('rally_id'),
                )
                if found != expected:
                    issues.append((ERROR, path.name, f'is for {found}, expected {expected}'))
                    doc = None
        result = compare_rally(rally, doc, sample['phase'], sample['purpose'])
        blocks.append(format_sheet_block(rally, result, sample))
        rows += result['rows']
    return '\n\n'.join(blocks) + '\n', rows, issues


def review_csv(rows):
    """Render review rows as ``rally_review.csv`` text."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=REVIEW_COLUMNS, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()
