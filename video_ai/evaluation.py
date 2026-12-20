"""Phase 1 evaluation: gold-clip scoring and the weak-label comparison with human logs.

Gold clips (``gold/<clip>.csv``) are hand-annotated, frame-accurate contacts with the header
``set,t,team,jersey`` (``jersey`` empty for opponent contacts). Predicted contacts are matched to
gold contacts one-to-one, in time order, within a tolerance; the matching maximizes the number
of matches and then minimizes the total time error.

The weak-label check needs no gold clips: it compares predicted own-team contacts with the
tokens of each ``@t:``-stamped rally in the human log, and per-player touch totals per set.
"""

import csv
import statistics

from analytics import parse_log
from video_ai.common import (
    ERROR,
    load_roster,
    match_log_path,
    token_jersey,
)

GOLD_HEADER = ['set', 't', 'team', 'jersey']
TOLERANCES = (0.05, 0.15, 0.30)
PRIMARY_TOLERANCE = 0.15
WEAK_LABEL_MARGIN_S = 2.0
UNKNOWN_JERSEY = '?'


def load_gold(path, roster):
    """Read a gold CSV (UTF-8, with or without the BOM that Excel writes).

    Returns:
        tuple[list[dict], list]: Rows ``{line, set, t, team, jersey}`` and line-style issues.
    """
    rows, issues = [], []
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header != GOLD_HEADER:
            return [], [(ERROR, 1, f'header must be exactly {",".join(GOLD_HEADER)}')]
        for line, record in enumerate(reader, start=2):
            if not any(cell.strip() for cell in record):
                continue
            if len(record) != len(GOLD_HEADER):
                issues.append((ERROR, line, f'expected {len(GOLD_HEADER)} columns'))
                continue
            set_text, t_text, team, jersey = (cell.strip() for cell in record)
            try:
                set_index, t = int(set_text), float(t_text)
                if set_index < 1 or not 0 <= t < float('inf'):
                    raise ValueError
            except ValueError:
                issues.append((ERROR, line, f'bad set/t: {set_text!r}, {t_text!r}'))
                continue
            if team not in ('own', 'opponent'):
                issues.append((ERROR, line, f'team must be own or opponent, got {team!r}'))
                continue
            if team == 'own' and jersey not in roster:
                issues.append((ERROR, line, f'own contact needs a roster jersey, got {jersey!r}'))
                continue
            if team == 'opponent' and jersey:
                issues.append((ERROR, line, 'leave jersey empty for opponent contacts'))
                continue
            rows.append(
                {'line': line, 'set': set_index, 't': t, 'team': team, 'jersey': jersey or None}
            )
    previous = {}
    for row in rows:
        if row['t'] < previous.get(row['set'], row['t']):
            issues.append((ERROR, row['line'], 'rows of a set must be sorted by t'))
        previous[row['set']] = row['t']
    return rows, issues


def match_events(gold_times, pred_times, tolerance):
    """Optimal one-to-one, order-preserving matching of two sorted time lists.

    Maximizes the number of pairs with ``|gold - pred| <= tolerance``, then minimizes the
    summed absolute time error.

    Returns:
        list[tuple[int, int]]: Matched ``(gold_index, pred_index)`` pairs in order.
    """
    n, m = len(gold_times), len(pred_times)
    # best[i][j] = (matches, -total_error) for gold[:i] vs pred[:j]
    best = [[(0, 0.0)] * (m + 1) for _ in range(n + 1)]
    move = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        row, prev_row, g = best[i], best[i - 1], gold_times[i - 1]
        moves = move[i]
        for j in range(1, m + 1):
            choice, value = 1, prev_row[j]
            if row[j - 1] > value:
                choice, value = 2, row[j - 1]
            error = abs(g - pred_times[j - 1])
            if error <= tolerance + 1e-9:
                diag = prev_row[j - 1]
                candidate = (diag[0] + 1, diag[1] - error)
                if candidate > value:
                    choice, value = 3, candidate
            row[j] = value
            moves[j] = choice
    pairs, i, j = [], n, m
    while i > 0 and j > 0:
        choice = move[i][j]
        if choice == 3:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif choice == 2:
            j -= 1
        else:
            i -= 1
    pairs.reverse()
    return pairs


def _ratio(num, den):
    return round(num / den, 4) if den else None


def _f1(tp, n_pred, n_gold):
    """F1 from raw counts, ``2 tp / (pred + gold)``; None (undefined) when both are empty."""
    total = n_pred + n_gold
    return round(2 * tp / total, 4) if total else None


def top1_jersey(contact):
    """Return the committed jersey, else the best candidate's jersey, else None."""
    if contact.get('jersey') is not None:
        return contact['jersey']
    candidates = contact.get('candidates') or []
    return candidates[0]['jersey'] if candidates else None


def evaluate_contacts(gold_rows, contacts_doc, window=None):
    """Score predicted contacts of one set against gold contacts.

    Detection: per tolerance, matched pairs (tp), precision ``tp / pred``, recall
    ``tp / gold`` and F1 ``2 tp / (pred + gold)`` from the raw counts (None when both are empty,
    like precision and recall).

    Identity (at ``PRIMARY_TOLERANCE``, over matched pairs): every matched own gold contact is
    exactly one of *committed* (predicted own with a jersey), *abstained* (predicted own without
    a jersey) or *wrong team* (predicted ``opponent`` or ``unknown``), so
    ``matched_own = committed + abstained + own_wrong_team``; ``abstain_rate`` is
    ``abstained / matched_own`` and ``own_wrong_team`` is the count. A wrong team, a wrong or
    missing jersey on an own contact, and an own prediction for an opponent contact all count as
    ``wrong_identities``; ``review_coverage`` is the share of those flagged ``needs_review``.

    Args:
        gold_rows (list[dict]): From ``load_gold``; only rows of the document's set are used.
        contacts_doc (dict): A validated contacts document.
        window (tuple[float, float] | None): Time range to score; defaults to the gold range
            +/- 1 s so model contacts outside an annotated clip are not counted as false.

    Returns:
        dict: Per-tolerance P/R/F1 and identity metrics at the primary tolerance.

    Raises:
        ValueError: The gold file has no contacts for the set, or ``window`` ends before it
            starts.
    """
    set_index = contacts_doc['set_index']
    if window is not None:
        lo, hi = window
        if not lo <= hi:
            raise ValueError(f'window start {lo} is after its end {hi}')
    gold = [row for row in gold_rows if row['set'] == set_index]
    if not gold:
        raise ValueError(f'the gold file has no contacts for set {set_index}')
    if window is None:
        window = (gold[0]['t'] - 1.0, gold[-1]['t'] + 1.0)
        window_note = 'gold range +/- 1 s'
    else:
        window_note = 'given'
    lo, hi = window
    gold = [row for row in gold if lo <= row['t'] <= hi]
    pred = [c for c in contacts_doc['contacts'] if lo <= c['t'] <= hi]
    gold_t, pred_t = [r['t'] for r in gold], [c['t'] for c in pred]

    report = {
        'set': set_index,
        'window': [lo, hi],
        'window_note': window_note,
        'gold_contacts': len(gold),
        'gold_own_contacts': sum(r['team'] == 'own' for r in gold),
        'pred_contacts': len(pred),
        'detection': {},
    }
    primary_pairs = None
    for tol in TOLERANCES:
        pairs = match_events(gold_t, pred_t, tol)
        tp = len(pairs)
        errors = [abs(gold_t[i] - pred_t[j]) for i, j in pairs]
        report['detection'][f'{tol:.2f}'] = {
            'tp': tp,
            'fp': len(pred) - tp,
            'fn': len(gold) - tp,
            'precision': _ratio(tp, len(pred)),
            'recall': _ratio(tp, len(gold)),
            'f1': _f1(tp, len(pred), len(gold)),
            'median_abs_dt': round(statistics.median(errors), 4) if errors else None,
        }
        if tol == PRIMARY_TOLERANCE:
            primary_pairs = pairs

    team_ok = own = top1_ok = committed = committed_ok = abstained = own_wrong_team = 0
    wrong = flagged_wrong = 0
    unflagged_wrong = []
    for i, j in primary_pairs:
        g, p = gold[i], pred[j]
        team_ok += p['team'] == g['team']
        identity_ok = p['team'] == g['team']
        if g['team'] == 'own':
            own += 1
            top1_ok += p['team'] == 'own' and top1_jersey(p) == g['jersey']
            if p['team'] != 'own':
                own_wrong_team += 1
            elif p.get('jersey') is None:
                abstained += 1
            else:
                committed += 1
                committed_ok += p['jersey'] == g['jersey']
            identity_ok = identity_ok and p.get('jersey') == g['jersey']
        if not identity_ok:
            wrong += 1
            if p['needs_review']:
                flagged_wrong += 1
            else:
                unflagged_wrong.append({'t': p['t'], 'gold_line': g['line'], 'id': p['id']})
    report['identity'] = {
        'tolerance': PRIMARY_TOLERANCE,
        'matched': len(primary_pairs),
        'team_accuracy': _ratio(team_ok, len(primary_pairs)),
        'matched_own': own,
        'top1_jersey_accuracy': _ratio(top1_ok, own),
        'committed_jersey_accuracy': _ratio(committed_ok, committed),
        'abstain_rate': _ratio(abstained, own),
        'own_wrong_team': own_wrong_team,
        'wrong_identities': wrong,
        'review_coverage': _ratio(flagged_wrong, wrong),
        'unflagged_wrong': unflagged_wrong,
    }
    return report


def _edit_distance(a, b):
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def weak_label_report(contacts_doc, teams_dir=None, margin_s=WEAK_LABEL_MARGIN_S):
    """Compare a whole-set contacts run with the human log of that set.

    Per ``@t:`` rally (certified sets only): own-contact count and jersey-sequence edit distance
    inside the rally window +/- ``margin_s``. Per set: own touches per jersey, which needs no
    ``@t:`` and so also works for uncertified sets.

    Returns:
        dict: The per-rally rows, summary shares and per-player totals.
    """
    dataset, match_file = contacts_doc['dataset'], contacts_doc['match_file']
    set_index = contacts_doc['set_index']
    text = match_log_path(dataset, match_file, teams_dir).read_text(encoding='utf-8')
    sets = parse_log(text, None)['replay']['sets']
    if not 1 <= set_index <= len(sets):
        raise ValueError(f'{match_file} has no set {set_index}')
    replay_set = sets[set_index - 1]
    own = [c for c in contacts_doc['contacts'] if c['team'] == 'own']

    rallies = []
    for rally in replay_set['rallies']:
        lo, hi = rally['start'] - margin_s, rally['end'] + margin_s
        human = [token_jersey(tok) or UNKNOWN_JERSEY for tok in rally['tokens']]
        model = [c['jersey'] or UNKNOWN_JERSEY for c in own if lo <= c['t'] <= hi]
        rallies.append(
            {
                'rally_id': f'{match_file}:{rally["id"]}',
                'human': human,
                'model': model,
                'count_equal': len(human) == len(model),
                'edit_distance': _edit_distance(human, model),
            }
        )

    roster = load_roster(dataset, teams_dir)
    human_totals, model_totals = {}, {}
    for rally in replay_set['source']['rallies']:
        for tok in rally['tokens']:
            jersey = token_jersey(tok) or UNKNOWN_JERSEY
            human_totals[jersey] = human_totals.get(jersey, 0) + 1
    for contact in own:
        jersey = contact['jersey'] or UNKNOWN_JERSEY
        model_totals[jersey] = model_totals.get(jersey, 0) + 1
    keys = sorted(
        set(human_totals) | set(model_totals),
        key=lambda k: (k == UNKNOWN_JERSEY, int(k) if k.isdigit() else 0),
    )
    players = [
        {
            'jersey': k,
            'in_roster': k in roster,
            'human': human_totals.get(k, 0),
            'model': model_totals.get(k, 0),
        }
        for k in keys
    ]
    return {
        'match_file': match_file,
        'set': set_index,
        'certified': replay_set['eligible'],
        'diagnostics': replay_set['diagnostics'],
        'margin_s': margin_s,
        'rallies': rallies,
        'rallies_compared': len(rallies),
        'count_equal_share': _ratio(sum(r['count_equal'] for r in rallies), len(rallies)),
        'mean_edit_distance': (
            round(statistics.mean(r['edit_distance'] for r in rallies), 3) if rallies else None
        ),
        'players': players,
    }


def format_contacts_report(report):
    """Render ``evaluate_contacts`` output as plain text."""
    lines = [
        f'set {report["set"]}  window {report["window"][0]:.2f}-{report["window"][1]:.2f} s '
        f'({report["window_note"]})',
        f'gold contacts {report["gold_contacts"]} (own {report["gold_own_contacts"]}), '
        f'predicted {report["pred_contacts"]}',
        '',
        'tolerance  tp   fp   fn   precision  recall  f1     median|dt|',
    ]
    for tol, d in report['detection'].items():
        lines.append(
            f'+/-{tol}s  {d["tp"]:<4} {d["fp"]:<4} {d["fn"]:<4} {_fmt(d["precision"]):<10} '
            f'{_fmt(d["recall"]):<7} {_fmt(d["f1"]):<6} {_fmt(d["median_abs_dt"])}'
        )
    ident = report['identity']
    lines += [
        '',
        f'identity at +/-{ident["tolerance"]}s ({ident["matched"]} matched, '
        f'{ident["matched_own"]} own):',
        f'  team accuracy             {_fmt(ident["team_accuracy"])}',
        f'  top-1 jersey accuracy     {_fmt(ident["top1_jersey_accuracy"])}',
        f'  committed jersey accuracy {_fmt(ident["committed_jersey_accuracy"])}',
        f'  abstain rate              {_fmt(ident["abstain_rate"])}',
        f'  own on another team       {ident["own_wrong_team"]}',
        f'  review coverage           {_fmt(ident["review_coverage"])} '
        f'({ident["wrong_identities"]} wrong identities, '
        f'{len(ident["unflagged_wrong"])} unflagged)',
    ]
    for item in ident['unflagged_wrong']:
        lines.append(
            f'    unflagged: contact {item["id"]} at {item["t"]} s (gold line {item["gold_line"]})'
        )
    return '\n'.join(lines)


def format_weak_label_report(report):
    """Render ``weak_label_report`` output as plain text."""
    lines = [f'{report["match_file"]} set {report["set"]}']
    if report['certified']:
        lines.append(
            f'rallies compared {report["rallies_compared"]} (+/-{report["margin_s"]} s): '
            f'equal own-contact count {_fmt(report["count_equal_share"])}, '
            f'mean jersey edit distance {_fmt(report["mean_edit_distance"])}'
        )
        for r in report['rallies']:
            if not r['count_equal'] or r['edit_distance']:
                lines.append(
                    f'  {r["rally_id"]:<22} human {" ".join(r["human"]) or "-":<24} '
                    f'model {" ".join(r["model"]) or "-"}'
                )
    else:
        lines.append('set not certified, per-rally comparison skipped:')
        lines += [f'  - {d}' for d in report['diagnostics']]
    lines.append('own touches per jersey (human log vs model):')
    for p in report['players']:
        note = '' if p['in_roster'] or p['jersey'] == UNKNOWN_JERSEY else '  (not in roster)'
        lines.append(f'  {p["jersey"]:>3}  {p["human"]:>4}  {p["model"]:>4}{note}')
    return '\n'.join(lines)


def _fmt(value):
    return '-' if value is None else f'{value:.3f}' if isinstance(value, float) else str(value)
