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

from video_ai.common import ERROR, WORK_DIR, format_t, read_json, token_jersey
from video_ai.contacts import load_contacts
from video_ai.court import CENTER_Y_M, floor_region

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
# Phase 2 error categories (#73).
REVIEW_CATEGORIES_PHASE2 = (
    'calibration',
    'wrong_zone',
    'wrong_region',
    'missed_floor_contact',
    'missed_net_crossing',
    'fit_failed',
    'ball_lost',
    'upstream',
)
# Phase 3 error categories (#74).
REVIEW_CATEGORIES_PHASE3 = (
    'wrong_action',
    'wrong_grade',
    'threshold',
    'rule_gap',
    'wrong_outcome',
    'wrong_jersey_flagged',
    'wrong_jersey_unflagged',
    'upstream',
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
        f'run {lo:.1f}-{hi:.1f}   {sample["purpose"]}, seed {_seed_label(sample)}'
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


def _seed_label(sample):
    return sample['seed'] if sample.get('seed') is not None else 'reuse'


def _load_trajectories(path, expected, issues):
    """Read and check one rally's trajectories.json; None (with an ERROR) if unusable."""
    from video_ai.trajectories import validate_trajectories

    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        issues.append((ERROR, path.name, f'cannot be read: {exc}'))
        return None
    found_issues = validate_trajectories(data)
    issues += [(sev, f'{path.name}:{where}', msg) for sev, where, msg in found_issues]
    if any(sev == ERROR for sev, _, _ in found_issues):
        return None
    found = (data['match_file'], data['set_index'], (data.get('rally') or {}).get('rally_id'))
    if found != expected:
        issues.append((ERROR, path.name, f'is for {found}, expected {expected}'))
        return None
    return data


def compare_sample(sample, work_dir=None, teams_dir=None):
    """Compare every rally of a sample with its per-rally model output.

    Phase 1 samples use the contacts view; phase 2 samples the trajectories view
    (``compare_trajectories``).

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
        if sample['phase'] == 2:
            trajectories = None
            traj_path = rally_trajectories_path(dataset, rally['rally_id'], work_dir)
            if doc is not None and traj_path.is_file():
                trajectories = _load_trajectories(traj_path, expected, issues)
            result = compare_trajectories(rally, doc, trajectories, sample['purpose'])
            blocks.append(format_trajectory_block(rally, result, sample))
        elif sample['phase'] == 3:
            events_path = rally_events_path(dataset, rally['rally_id'], work_dir)
            expected = rally['rally_id'].split(':', 1)[0], rally['set'], rally['rally_id']
            events_doc = (
                _load_events(events_path, expected, issues) if events_path.is_file() else None
            )
            result = compare_events(rally, events_doc, sample['purpose'])
            blocks.append(format_events_block(rally, result, sample))
        else:
            result = compare_rally(rally, doc, sample['phase'], sample['purpose'])
            blocks.append(format_sheet_block(rally, result, sample))
        rows += result['rows']
    return '\n\n'.join(blocks) + '\n', rows, issues


# --- Phase 2 view ---------------------------------------------------------------------------

# Rally end states, from the first ball-floor contact (or net) of the rally, by the team
# defending the half it landed in.
END_STATES = ('floor_own', 'floor_opp', 'floor_unknown', 'out', 'net', 'none')
CLEAR_MARGIN_M = 0.30


def rally_trajectories_path(dataset, rally_id, work_dir=None):
    """Return the per-rally trajectories file for ``'<match>:<sN-rM>'``."""
    path = rally_contacts_path(dataset, rally_id, work_dir)
    return path.with_name(path.name.replace('.contacts.json', '.trajectories.json'))


def zone_code(zone):
    """Short zone label: ``n5`` / ``f6`` (half + zone), ``nout`` / ``fout``, ``net`` or ``?``."""
    region, side = zone.get('region'), zone.get('side')
    if region == 'court' and side:
        return f'{side[0]}{zone["number"]}'
    if region == 'out' and side:
        return f'{side[0]}out'
    if region == 'net':
        return 'net'
    return UNKNOWN


def _own_side(zone):
    """The own team's half implied by a zone's ``side`` and ``defending``, or None."""
    side, defending = (zone or {}).get('side'), (zone or {}).get('defending')
    if side not in ('near', 'far') or defending not in ('own', 'opponent'):
        return None
    return side if defending == 'own' else ('far' if side == 'near' else 'near')


def review_targets(doc):
    """The physical events a reviewer checks on the overlay strips, in time order.

    A ``landing`` is every first floor contact (the segment's ``floor_contact``, including a
    seen landing before the next contact, but not one only extrapolated before it) or a ball
    stopped by the net; a ``crossing`` is every net-plane crossing.

    Returns:
        list[dict]: ``kind``, ``contact_id``, ``t``, ``xyz`` (court meters), ``code``,
            ``margin`` (m, None for the net), ``defending`` (the team defending the half it
            landed in, None if unknown), ``sigma_xy``, ``extrapolated``, ``destination``
            (the segment's destination kind) and ``segment``.
    """
    targets = []
    for segment in doc['segments']:
        dest = segment['destination']
        cross = segment['net_crossing']
        if cross is not None and dest['kind'] != 'net':
            targets.append(
                {
                    'kind': 'crossing',
                    'contact_id': segment['contact_id'],
                    't': cross['t'],
                    'xyz': [cross['x_m'], CENTER_Y_M, None],
                    'code': f'x{cross["x_m"]:.1f}',
                    'margin': None,
                    'defending': None,
                    'sigma_xy': None,
                    'extrapolated': False,
                    'destination': dest['kind'],
                    'segment': segment,
                }
            )
        if dest['kind'] == 'net':
            targets.append(
                {
                    'kind': 'landing',
                    'contact_id': segment['contact_id'],
                    't': cross['t'] if cross else segment['t_end'],
                    'xyz': [dest['court_xy_m'][0], CENTER_Y_M, dest['ball_height_m']],
                    'code': 'net',
                    'margin': None,
                    'defending': dest['zone']['defending'],
                    'sigma_xy': None,
                    'extrapolated': False,
                    'destination': 'net',
                    'segment': segment,
                }
            )
            continue
        floor = segment['floor_contact']
        if floor is None:
            continue
        if dest['kind'] == 'next_contact' and floor['extrapolated']:
            # A landing predicted from a fit that ended before the next touch was not seen.
            continue
        x, y = floor['court_xy_m']
        if dest['kind'] in ('floor', 'out_of_view'):
            code, margin = zone_code(dest['zone']), dest['boundary_margin_m']
            defending = dest['zone']['defending']
        else:
            region = floor_region(x, y)
            code, margin = zone_code(region), region['boundary_margin_m']
            own_side = _own_side(dest.get('zone')) or _own_side(segment['origin'].get('zone'))
            defending = None
            if own_side is not None and region['side'] is not None:
                defending = 'own' if region['side'] == own_side else 'opponent'
        targets.append(
            {
                'kind': 'landing',
                'contact_id': segment['contact_id'],
                't': floor['t'],
                'xyz': [x, y, 0.0],
                'code': code,
                'margin': margin,
                'defending': defending,
                'sigma_xy': floor['sigma_xy_m'],
                'extrapolated': floor['extrapolated'],
                'destination': dest['kind'],
                'segment': segment,
            }
        )
    return sorted(targets, key=lambda t: t['t'])


def model_end(targets, contacts_doc):
    """The rally's end as the model sees it: its first landing (floor, out or net).

    An in-court landing is ``floor_own`` / ``floor_opp`` by the team defending that half
    (from trajectories.json), or ``floor_unknown`` when the team sides are unknown.

    Returns:
        dict: ``state`` (one of ``END_STATES``), ``code``, ``contact_id``, ``team`` (of the
            last toucher) and ``flagged``.
    """
    teams = {c['id']: c['team'] for c in (contacts_doc or {}).get('contacts', [])}
    for target in targets:
        if target['kind'] != 'landing':
            continue
        if target['destination'] == 'next_contact' and target['extrapolated']:
            # A fit that only predicts the floor before the next touch did not see it land.
            continue
        code = target['code']
        if code == 'net':
            state = 'net'
        elif code.endswith('out'):
            state = 'out'
        elif code == UNKNOWN:
            state = 'none'
        else:
            state = {'own': 'floor_own', 'opponent': 'floor_opp'}.get(
                target.get('defending'), 'floor_unknown'
            )
        return {
            'state': state,
            'code': code,
            'contact_id': target['contact_id'],
            'team': teams.get(target['contact_id']),
            'flagged': target['segment']['needs_review'],
        }
    return {'state': 'none', 'code': '-', 'contact_id': None, 'team': None, 'flagged': False}


def _split_token(token):
    return (token[-2], token[-1]) if len(token) >= 2 else (None, None)


def expected_end(rally):
    """End states consistent with the human log line (the #73 consistency reference).

    Returns:
        tuple[frozenset[str] | None, str]: Allowed ``END_STATES`` (None when the log cannot
            tell) and a short description.
    """
    outcome = rally.get('outcome') or {}
    result, cause = outcome.get('result'), outcome.get('cause')
    tokens = rally.get('human_tokens') or []
    action, grade = _split_token(tokens[-1]) if tokens else (None, None)
    if result == 'won' and cause == 'se':
        return frozenset({'net', 'out'}), 'opponent serve into the net or out'
    if result == 'won' and cause == 're':
        return frozenset({'out', 'net', 'floor_opp'}), 'opponent error: out, net or their floor'
    if result == 'won':
        if action in ('A', 'S', 'B') and grade == '#':
            return (
                frozenset({'floor_opp', 'out'}),
                f'{tokens[-1]} kill: their floor, or out off their touch',
            )
        return None, '@won without a kill or cause'
    if result == 'lost':
        if action in ('A', 'S') and grade == '-':
            return frozenset({'out', 'net', 'floor_own'}), f'{tokens[-1]}: out, net or blocked'
        if action == 'B':
            return (
                frozenset({'floor_own', 'out', 'net'}),
                f'{tokens[-1]}: our floor, off the block or into the net',
            )
        if action == 'E' and grade == '-':
            return frozenset({'floor_own', 'out', 'net'}), f'{tokens[-1]}: set error'
        if action in ('R', 'D') and grade == '-':
            return frozenset({'floor_own', 'out', 'net'}), f'{tokens[-1]}: our floor, out or net'
        return frozenset({'floor_own'}), 'opponent point: floor in our half'
    return None, 'no outcome in the log'


def _target_row_model(target):
    if target['kind'] == 'crossing':
        height = target['segment']['net_crossing']['height_above_tape_m']
        return f'{target["code"]} {height:+.2f}' if height is not None else target['code']
    if target['margin'] is None:
        return target['code']
    return f'{target["code"]} {target["margin"]:.2f}'


def _target_auto(target):
    reasons = target['segment']['review_reasons']
    if target['kind'] == 'landing' and 'near_line' in reasons:
        return 'near_line'
    if target['kind'] == 'landing' and target['margin'] is not None:
        clear = abs(target['margin']) > CLEAR_MARGIN_M
        base = 'clear' if clear else 'close'
    else:
        base = 'crossing' if target['kind'] == 'crossing' else 'net'
    return f'{base},flagged' if target['segment']['needs_review'] else base


def compare_trajectories(rally, contacts_doc, doc, purpose):
    """Review rows and the sheet summary of one rally's trajectories (Phase 2 view).

    Rows: ``end_state`` (the model's first landing vs the log's consistency reference) and one
    row per landing (``c<id>_landing``) and net crossing (``c<id>_crossing``). For a landing
    the reviewer writes ``ok`` or the zone code seen on the overlay strip (``n5``, ``fout``,
    ``net``, ``none`` for no landing, ``?`` when it cannot be seen); for a crossing ``ok`` or
    ``none``. ``error_category`` takes a Phase 2 category (``REVIEW_CATEGORIES_PHASE2``).

    Returns:
        dict: ``rows``, ``lines`` (sheet text) and ``end`` (model end, expected, auto).
    """

    def row(item, human_value, model_value, auto):
        return {
            'rally_id': rally['rally_id'],
            'phase': 2,
            'purpose': purpose,
            'item': item,
            'human': human_value,
            'model': model_value,
            'auto': auto,
            'verdict': '',
            'error_category': '',
            'note': '',
        }

    allowed, description = expected_end(rally)
    expected_text = '|'.join(sorted(allowed)) if allowed else 'unverifiable'
    if doc is None:
        return {
            'rows': [row('end_state', expected_text, '', 'no_output')],
            'lines': [f'expected end : {description}', 'model        : no trajectories'],
            'end': None,
        }
    targets = review_targets(doc)
    end = model_end(targets, contacts_doc)
    if allowed is None or end['state'] == 'floor_unknown':
        auto = 'unverifiable'
    elif end['state'] == 'none':
        auto = 'no_landing'
    elif end['state'] in allowed:
        auto = 'consistent'
    else:
        auto = 'inconsistent,flagged' if end['flagged'] else 'inconsistent'
    rows = [row('end_state', expected_text, f'{end["state"]} {end["code"]}', auto)]
    lines = [f'expected end : {description} ({expected_text})']
    for target in targets:
        model_value = _target_row_model(target)
        rows.append(
            row(f'c{target["contact_id"]}_{target["kind"]}', '', model_value, _target_auto(target))
        )
        segment = target['segment']
        reasons = ','.join(segment['review_reasons'])
        lines.append(
            f'c{target["contact_id"]:<3} {target["kind"]:<8} t {target["t"]:.2f}  '
            f'{model_value:<12} {target["destination"]:<12} conf {segment["confidence"]:.2f}'
            + (f'  [{reasons}]' if reasons else '')
        )
    who = f'c{end["contact_id"]} ({end["team"]})' if end['contact_id'] is not None else '-'
    lines.append(f'model end    : {end["state"]} {end["code"]} after {who} -> {auto}')
    return {'rows': rows, 'lines': lines, 'end': dict(end, expected=expected_text, auto=auto)}


def format_trajectory_block(rally, result, sample):
    """Render one rally of the Phase 2 sheet."""
    lo, hi = rally['run_window']
    tokens = ' '.join(rally['human_tokens']) or '(no own touches)'
    outcome = rally.get('outcome') or {}
    mark = outcome.get('result') or '?'
    if outcome.get('cause'):
        mark += f':{outcome["cause"]}'
    header = (
        f'{rally["rally_id"]}   @t:{format_t(rally["start"])}-{format_t(rally["end"])}   '
        f'run {lo:.1f}-{hi:.1f}   {sample["purpose"]}, seed {_seed_label(sample)}   '
        f'own side {rally.get("own_side") or "?"}'
    )
    return '\n'.join([header, f'human        : {tokens} @{mark}', *result['lines']])


def rally_events_path(dataset, rally_id, work_dir=None):
    """Return the per-rally Phase 3 events file for ``'<match>:<sN-rM>'``."""
    path = rally_contacts_path(dataset, rally_id, work_dir)
    return path.with_name(path.name.replace('.contacts.json', '.events.json'))


def _load_events(path, expected, issues):
    """Read and check one rally's events.json; None (with an ERROR) if unusable."""
    from video_ai.phase3 import validate_events

    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        issues.append((ERROR, path.name, f'cannot be read: {exc}'))
        return None
    found_issues = validate_events(data)
    issues += [(sev, f'{path.name}:{where}', msg) for sev, where, msg in found_issues]
    if any(sev == ERROR for sev, _, _ in found_issues):
        return None
    rallies = data.get('rallies') or []
    rid = rallies[0].get('rally_id') if len(rallies) == 1 else None
    found = (data.get('match_file'), data.get('set_index'), rid)
    if found != expected:
        issues.append((ERROR, path.name, f'is for {found}, expected {expected}'))
        return None
    return data


_GRADE_STEPS = {'#': 0, '+': 1, '!': 2, '-': 3}


def _parse_human_token(token):
    if not token or len(token) < 2:
        return None, None, None
    grade = token[-1]
    action = token[-2]
    jersey = token[:-2] or None
    return jersey, action, grade


def _format_outcome_str(outcome):
    if not outcome or not outcome.get('result'):
        return '?'
    cause = outcome.get('cause')
    return f'@{outcome["result"]}:{cause}' if cause else f'@{outcome["result"]}'


def compare_events(rally, events_doc, purpose):
    """Token-by-token Phase 3 comparison of a human rally line against ``events.json``."""

    def row(item, human_value, model_value, auto):
        return {
            'rally_id': rally['rally_id'],
            'phase': 3,
            'purpose': purpose,
            'item': item,
            'human': human_value,
            'model': model_value,
            'auto': auto,
            'verdict': '',
            'error_category': '',
            'note': '',
        }

    human_tokens = list(rally.get('human_tokens') or [])
    human_out = _format_outcome_str(rally.get('outcome'))
    if events_doc is None or not events_doc.get('rallies'):
        return {
            'rows': [row('outcome', human_out, '', 'no_output')],
            'lines': [
                f'human : {" ".join(human_tokens) or "(no own touches)"} {human_out}',
                'draft : no events output',
            ],
            'diffs': [],
        }

    ev = events_doc['rallies'][0]
    model_touches = list(ev.get('touches') or [])
    model_tokens = [
        f'{t["jersey"] or ""}{t["action"]}{t["grade"]}' for t in model_touches
    ]
    model_out = _format_outcome_str(ev.get('outcome'))
    flagged_rally = bool(ev.get('needs_review'))
    rows = []
    diffs = []

    shared = min(len(human_tokens), len(model_tokens))
    for i in range(shared):
        h_j, h_a, h_g = _parse_human_token(human_tokens[i])
        mt = model_touches[i]
        m_j = mt.get('jersey')
        m_a = mt.get('action')
        m_g = mt.get('grade')
        t_flags = set(mt.get('flags') or [])
        flagged = bool(t_flags)

        if h_a == m_a:
            a_auto = 'match'
            diffs.append(f'{m_a} =')
        else:
            a_auto = 'diff,flagged' if ('ambiguous_action' in t_flags or flagged) else 'diff'
            diffs.append(f'action {h_a} -> {m_a}' + (' (flagged)' if flagged else ''))
        rows.append(row(f'touch{i + 1}_action', h_a or '', m_a or '', a_auto))

        m_j_label = m_j if m_j is not None else 'team'
        if (h_j or 'team') == m_j_label:
            j_auto = 'match'
        elif m_j is None or 'low_id_confidence' in t_flags or flagged:
            j_auto = 'flagged'
            diffs.append(f'{m_a} jersey {h_j or "team"} -> {m_j_label} (flagged)')
        else:
            j_auto = 'diff'
            diffs.append(f'{m_a} jersey {h_j or "team"} -> {m_j_label}')
        rows.append(row(f'touch{i + 1}_jersey', h_j or '', m_j_label, j_auto))

        if h_g == m_g:
            g_auto = 'match'
        elif h_g in _GRADE_STEPS and m_g in _GRADE_STEPS:
            step = abs(_GRADE_STEPS[h_g] - _GRADE_STEPS[m_g])
            suffix = '_flagged' if flagged else ''
            g_auto = f'diff_{step}_step{suffix}'
            diffs.append(
                f'{m_a} grade {h_g} -> {m_g} ({step} step' + (', flagged' if flagged else '') + ')'
            )
        else:
            g_auto = 'diff,flagged' if flagged else 'diff'
            diffs.append(f'{m_a} grade {h_g} -> {m_g}')
        rows.append(row(f'touch{i + 1}_grade', h_g or '', m_g or '', g_auto))

    for i in range(shared, len(human_tokens)):
        rows.append(row(f'missing{i + 1}', human_tokens[i], '', 'missing'))
        diffs.append(f'missing {human_tokens[i]}')
    for i in range(shared, len(model_tokens)):
        mt = model_touches[i]
        m_auto = 'extra,flagged' if mt.get('flags') else 'extra'
        rows.append(row(f'extra{i + 1}', '', model_tokens[i], m_auto))
        diffs.append(f'extra {model_tokens[i]}')

    if human_out == model_out:
        o_auto = 'match'
        diffs.append('outcome =')
    else:
        o_auto = 'diff,flagged' if flagged_rally else 'diff'
        diffs.append(
            f'outcome {human_out} -> {model_out}' + (' (flagged)' if flagged_rally else '')
        )
    rows.append(row('outcome', human_out, model_out, o_auto))

    flag_parts = []
    for mt in model_touches:
        for reason in mt.get('flags') or []:
            flag_parts.append(f'{reason} ({mt["action"]})')
    for reason in ev.get('review_reasons') or []:
        entry = reason
        if not any(fp.startswith(f'{reason} (') for fp in flag_parts) and entry not in flag_parts:
            flag_parts.append(entry)

    draft_line = ' '.join([*model_tokens, model_out])
    if flag_parts:
        draft_line += f'   flags: {", ".join(flag_parts)}'
    lines = [
        f'human : {" ".join(human_tokens) or "(no own touches)"} {human_out}',
        f'draft : {draft_line}',
        f'diff  : {" · ".join(diffs)}',
    ]
    return {'rows': rows, 'lines': lines, 'diffs': diffs}


def format_events_block(rally, result, sample):
    """Render one rally of the Phase 3 comparison sheet."""
    header = (
        f'{rally["rally_id"]}   @t:{format_t(rally["start"])}-{format_t(rally["end"])}   '
        f'{sample["purpose"]}, seed {_seed_label(sample)}'
    )
    return '\n'.join([header, *result['lines']])


def review_csv(rows):
    """Render review rows as ``rally_review.csv`` text."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=REVIEW_COLUMNS, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()
