"""``eval-touch-review``: score Phase 1 contacts against human touch marks (#72, #77).

The Match Logger's touch-marking mode exports ``video/<match>.touch-review.json``
(``va-touch-review`` v1 or v2, validated by R15 in ``analytics.py``): for each reviewed rally,
the time of every logged own touch (positional, ``own[i]`` belongs to ``tokens[i]``), own
contacts with no token (``own_extra``) and rival contacts. This module compares those marks with
the per-rally detector output ``<work>/<dataset>/<match>/rallies/<sN-rM>.contacts.json``.

Independent detector P/R/F1 is reported **only** when the caller confirms the review session
was unassisted (``--review-mode unassisted``) and the sidecar carries no prefill evidence
(schema v1, no ``prefill``/``prefill_adjusted`` sources, no ``contact_id``). By default
(``auto``), schema v2 / prefill sidecars are classified as ``assisted`` and schema v1 sidecars
without explicit confirmation are classified as ``unverified`` (because the Logger emits v1 when
zero proposals are accepted). Both non-independent modes suppress P/R/F1 and emit a separate
diagnostic comparison broken down by mark source (``prefill``, ``prefill_adjusted``,
``manual``) without inferring rejected proposals.

Complete rallies are scored. A *clean* rally has no skipped own token; a *gap* rally skips
own tokens only as ``not_visible``: each skipped token's gap (between the neighbouring marked
own touches) is a "don't care" zone, where predictions the matcher leaves unpaired are
ignored rather than counted as false detections / unmatched predictions, and the skipped token
is not a miss. Rallies with a ``log_mismatch`` skip (or no marked own touch) are counted and
listed, and partial rallies are only listed, so missing marks never inflate false detections.
Results are reported for ``clean+gap`` (the headline) and for ``clean`` only.

Matching reuses ``evaluation.match_events`` (optimal, one-to-one, order-preserving by time,
team-agnostic), so independent numbers are comparable with the gold-CSV evaluation. Three
prediction sets are scored: ``all`` (every contact in the window), ``court`` (the contacts the
court view draws: ``source == "human"`` or ``contact_confidence >= review_threshold``) and
``aligned`` (``log_align``: the contacts fitted to the rally's logged tokens and outcome).
"""

import csv
import io
import math
import statistics
from pathlib import Path

from analytics import (
    load_touch_review_sidecar,
    parse_log,
    touch_review_sidecar_path,
    validate_touch_review_sidecar,
)
from video_ai.common import format_issues, has_errors, match_log_path, token_jersey
from video_ai.compare import rally_contacts_path
from video_ai.contacts import load_contacts
from video_ai.evaluation import (
    PRIMARY_TOLERANCE,
    TOLERANCES,
    _f1,
    _ratio,
    match_events,
    top1_jersey,
)
from video_ai.log_align import align_rally
from video_ai.manifest import default_manifest_path, get_set, load_manifest

WINDOW_MARGIN_S = 0.30
OFFSET_EPS_S = 1e-6
PREDICTION_SETS = ('all', 'court', 'aligned')
SCOPES = ('clean+gap', 'clean')
HUMAN_TEAMS = ('own', 'opponent')
CATEGORIES = ('correct', 'wrong_team', 'false_detection', 'missed')
REVIEW_MODES = ('auto', 'unassisted', 'assisted')
MARK_SOURCES = ('prefill', 'prefill_adjusted', 'manual')
RALLY_PROVENANCES = (
    'independent',
    'assisted_prefill_only',
    'assisted_mixed',
    'assisted_manual_only',
    'assisted_empty',
    'unverified',
)
CSV_COLUMNS = (
    'rally_id',
    'set',
    'rally',
    'event',
    'team_human',
    'team_pred',
    't_human',
    't_pred',
    'dt',
    'category',
    'token',
    'jersey_pred',
    'mark_source',
)


class TouchReviewError(Exception):
    """The inputs are unusable (missing or unreadable sidecar, bad manifest, nothing scored).

    ``report`` holds the partial report when one was built (no scorable rally).
    """

    def __init__(self, message, report=None):
        super().__init__(message)
        self.report = report


def _time(value, offset):
    """Convert a contacts.json video time to the log / ``@t:`` time base."""
    return round(value - offset, 3)


def _mark_source(mark):
    """Normalize a sidecar mark's provenance into ``prefill``, ``prefill_adjusted``, or
    ``manual``."""
    src = mark.get('source') if isinstance(mark, dict) else None
    if src in ('prefill', 'prefill_adjusted'):
        return src
    return 'manual'


def _has_human_corrections(contacts_doc):
    """True when a contacts document carries human corrections or added/edited contacts."""
    if contacts_doc.get('corrections_applied') or contacts_doc.get('deleted_contacts'):
        return True
    return any(
        isinstance(c, dict) and c.get('source') == 'human'
        for c in (contacts_doc.get('contacts') or ())
    )


def _scan_review_prefill_evidence(review_doc):
    """Inspect a review document for schema v2 / prefill metadata without mutating it."""
    raw_version = review_doc.get('schema_version')
    schema_version = raw_version if type(raw_version) is int else None
    has_prefill_marks = False
    has_contact_ids = False
    sets = review_doc.get('sets')
    if isinstance(sets, list):
        for set_entry in sets:
            if not isinstance(set_entry, dict):
                continue
            rallies = set_entry.get('rallies')
            if not isinstance(rallies, list):
                continue
            for rally in rallies:
                if not isinstance(rally, dict):
                    continue
                for field in ('own', 'own_extra', 'rival'):
                    marks = rally.get(field)
                    if not isinstance(marks, list):
                        continue
                    for mark in marks:
                        if not isinstance(mark, dict):
                            continue
                        if mark.get('source') in ('prefill', 'prefill_adjusted'):
                            has_prefill_marks = True
                        if mark.get('contact_id') is not None:
                            has_contact_ids = True
    prefill_evidence = (
        (schema_version is not None and schema_version >= 2) or has_prefill_marks or has_contact_ids
    )
    return {
        'schema_version': schema_version,
        'has_prefill_marks': has_prefill_marks,
        'has_contact_ids': has_contact_ids,
        'prefill_evidence': prefill_evidence,
    }


def _resolve_review_provenance(review_doc, review_mode):
    """Resolve effective session provenance (``unassisted``, ``assisted``, or ``unverified``).

    Raises:
        ValueError: ``review_mode`` is not one of ``REVIEW_MODES``.
        TouchReviewError: ``review_mode == 'unassisted'`` contradicts prefill evidence in the
            sidecar.
    """
    if review_mode not in REVIEW_MODES:
        raise ValueError(f'unknown review_mode {review_mode!r}; expected one of {REVIEW_MODES}')
    evidence = _scan_review_prefill_evidence(review_doc)
    if review_mode == 'unassisted' and evidence['prefill_evidence']:
        reasons = []
        if evidence['schema_version'] is not None and evidence['schema_version'] >= 2:
            reasons.append(f'schema_version={evidence["schema_version"]}')
        if evidence['has_prefill_marks']:
            reasons.append('prefill/prefill_adjusted marks')
        if evidence['has_contact_ids']:
            reasons.append('contact_id metadata')
        detail = ', '.join(reasons)
        raise TouchReviewError(
            f'cannot evaluate as unassisted: sidecar contains prefill evidence ({detail}). '
            'Use --review-mode auto or --review-mode assisted for diagnostic reporting.'
        )
    if review_mode == 'unassisted':
        return (
            'unassisted',
            evidence,
            'caller confirmed unassisted blind review (no prefill evidence in sidecar)',
        )
    if review_mode == 'assisted':
        note = (
            'caller marked review session as assisted'
            if not evidence['prefill_evidence']
            else 'assisted review session confirmed (prefill evidence present)'
        )
        return 'assisted', evidence, note
    if evidence['prefill_evidence']:
        return (
            'assisted',
            evidence,
            'schema v2 / prefill metadata detected; independent P/R/F1 withheld',
        )
    return (
        'unverified',
        evidence,
        'schema v1 without prefill marks does not prove a blind review (the Logger emits v1 '
        'when zero proposals are accepted); pass --review-mode unassisted only if confirmed '
        'blind, or --review-mode assisted if prefill was loaded',
    )


def _empty_mark_counts():
    return {
        'total': dict.fromkeys(MARK_SOURCES, 0),
        'own': dict.fromkeys(MARK_SOURCES, 0),
        'own_extra': dict.fromkeys(MARK_SOURCES, 0),
        'rival': dict.fromkeys(MARK_SOURCES, 0),
        'skips': {'not_visible': 0, 'log_mismatch': 0},
    }


def _rally_mark_sources(entry):
    counts = dict.fromkeys(MARK_SOURCES, 0)
    for field in ('own', 'own_extra', 'rival'):
        for mark in entry[field]:
            if mark.get('t') is not None:
                counts[_mark_source(mark)] += 1
    return counts


def _accumulate_marks(target, entry):
    for field in ('own', 'own_extra', 'rival'):
        for mark in entry[field]:
            if mark.get('t') is not None:
                src = _mark_source(mark)
                target[field][src] += 1
                target['total'][src] += 1
            elif field == 'own' and mark.get('skip') in target['skips']:
                target['skips'][mark['skip']] += 1


def _rally_provenance(session_mode, mark_sources):
    if session_mode == 'unassisted':
        return 'independent'
    if session_mode == 'unverified':
        return 'unverified'
    prefill = mark_sources['prefill'] + mark_sources['prefill_adjusted']
    manual = mark_sources['manual']
    if prefill == 0 and manual == 0:
        return 'assisted_empty'
    if manual == 0:
        return 'assisted_prefill_only'
    if prefill == 0:
        return 'assisted_manual_only'
    return 'assisted_mixed'


def court_contact(contact, review_threshold):
    """True when the court view would draw this contact.

    Human-sourced contacts always; model contacts at or above the file's
    ``review_threshold`` (the filter the planned court-view export uses).
    """
    return contact['source'] == 'human' or contact['contact_confidence'] >= review_threshold


def rally_kind(entry):
    """``'partial'``, ``'clean'`` (no skip), ``'gap'`` (only ``not_visible`` skips and at
    least one marked own touch) or ``'skips'`` (a ``log_mismatch`` skip, or every own token
    skipped: its gap would be the whole rally) for a validated review rally."""
    if entry['status'] != 'complete':
        return 'partial'
    skips = [m.get('skip') for m in entry['own'] if m.get('skip') is not None]
    if not skips:
        return 'clean'
    if not all(s == 'not_visible' for s in skips):
        return 'skips'
    return 'gap' if any(m.get('t') is not None for m in entry['own']) else 'skips'


def gap_zones(entry):
    """Open ``(lo, hi)`` "don't care" intervals of the ``not_visible`` own tokens of a rally.

    A skipped token lies between the previous and the next marked own touch (by token
    order); without one of them the zone is open-ended (``-inf``/``inf``). Marks inside a zone
    are still scored; only the predictions the matcher leaves unpaired there are ignored.
    Consecutive skipped tokens give one zone. ``rally_kind`` keeps rallies without any marked
    own touch out of gap scoring, so a zone is never ``(-inf, inf)`` for a scored rally.
    """
    own = entry['own']
    zones = []
    for i, mark in enumerate(own):
        if mark.get('skip') != 'not_visible':
            continue
        before = [own[k]['t'] for k in range(i) if own[k].get('t') is not None]
        after = [own[k]['t'] for k in range(i + 1, len(own)) if own[k].get('t') is not None]
        lo = float(before[-1]) if before else -math.inf
        hi = float(after[0]) if after else math.inf
        if (lo, hi) not in zones:  # consecutive skips share one gap
            zones.append((lo, hi))
    return zones


def _in_zones(t, zones):
    return any(lo < t < hi for lo, hi in zones)


def human_events(entry):
    """Return the marked human contacts of a reviewed rally, sorted by time.

    Each event is ``{kind, t, team, token, jersey, index, mark_source}``: ``kind`` is ``own``,
    ``own_extra`` or ``rival``; own events carry their token, and the jersey from it (None for a
    team token); ``index`` is the position in its source list; ``mark_source`` is ``prefill``,
    ``prefill_adjusted`` or ``manual``.
    """
    events = []
    for i, mark in enumerate(entry['own']):
        if mark.get('t') is None:
            continue
        token = entry['tokens'][i]
        events.append(
            {
                'kind': 'own',
                't': float(mark['t']),
                'team': 'own',
                'token': token,
                'jersey': token_jersey(token) or None,
                'index': i,
                'mark_source': _mark_source(mark),
            }
        )
    for kind, field, team in (('own_extra', 'own_extra', 'own'), ('rival', 'rival', 'opponent')):
        for i, mark in enumerate(entry[field]):
            events.append(
                {
                    'kind': kind,
                    't': float(mark['t']),
                    'team': team,
                    'token': None,
                    'jersey': None,
                    'index': i,
                    'mark_source': _mark_source(mark),
                }
            )
    order = {'own': 0, 'own_extra': 1, 'rival': 2}
    events.sort(key=lambda e: (e['t'], order[e['kind']], e['index']))
    return events


def scoring_window(rally_source, events):
    """Return ``[lo, hi]``: the rally ``@t:`` window and the marks, padded by 0.30 s.

    Returns None when there is neither a timestamp nor a mark.
    """
    lo_vals, hi_vals = [], []
    for stamp in rally_source.get('timestamps') or []:
        if stamp.get('start') is not None:
            lo_vals.append(float(stamp['start']))
            hi_vals.append(float(stamp['start']))
        if stamp.get('end') is not None:
            hi_vals.append(float(stamp['end']))
    if events:
        lo_vals.append(events[0]['t'])
        hi_vals.append(events[-1]['t'])
    if not lo_vals or not hi_vals:
        return None
    return [round(min(lo_vals) - WINDOW_MARGIN_S, 3), round(max(hi_vals) + WINDOW_MARGIN_S, 3)]


def predictions(contacts_doc, offset, window, which='all'):
    """Contacts of one rally in the log time base, inside ``window``, sorted by time."""
    threshold = contacts_doc['review_threshold']
    preds = []
    for contact in contacts_doc['contacts']:
        t = _time(contact['t'], offset)
        if not window[0] <= t <= window[1]:
            continue
        if which == 'court' and not court_contact(contact, threshold):
            continue
        preds.append({**contact, 't': t})
    preds.sort(key=lambda c: c['t'])
    return preds


def score_rally(events, preds, zones=()):
    """Match one rally's human events and predictions at every tolerance.

    Args:
        events (list[dict]): The rally's human events (``human_events``).
        preds (list[dict]): Its predictions, time-sorted.
        zones (list[tuple]): "Don't care" intervals (``gap_zones``): a prediction inside one
            that is not paired with a human event is ignored, not a false detection.

    Returns:
        dict: ``pairs`` and ``ignored`` (prediction indices) per tolerance key (``'0.15'``)
            and, at the primary tolerance, the per-event ``rows`` (one per human event and
            per unmatched prediction), the category counts and the rally-level count/order
            checks.
    """
    human_t = [e['t'] for e in events]
    pred_t = [p['t'] for p in preds]
    pairs_by_tol = {f'{tol:.2f}': match_events(human_t, pred_t, tol) for tol in TOLERANCES}
    ignored_by_tol = {}
    for key, pairs in pairs_by_tol.items():
        paired = {j for _, j in pairs}
        ignored_by_tol[key] = {
            j for j, t in enumerate(pred_t) if j not in paired and _in_zones(t, zones)
        }
    primary_key = f'{PRIMARY_TOLERANCE:.2f}'
    primary = pairs_by_tol[primary_key]
    ignored = ignored_by_tol[primary_key]
    human_to_pred = dict(primary)
    matched_preds = {j for _, j in primary}

    rows = []
    counts = dict.fromkeys(CATEGORIES, 0)
    for i, event in enumerate(events):
        j = human_to_pred.get(i)
        pred = preds[j] if j is not None else None
        if pred is None:
            category = 'missed'
        elif pred['team'] == event['team']:
            category = 'correct'
        else:
            category = 'wrong_team'
        counts[category] += 1
        rows.append({'event': event, 'pred': pred, 'category': category})
    for j, pred in enumerate(preds):
        if j in ignored:
            rows.append({'event': None, 'pred': pred, 'category': 'ignored'})
        elif j not in matched_preds:
            counts['false_detection'] += 1
            rows.append({'event': None, 'pred': pred, 'category': 'false_detection'})
    rows.sort(key=lambda r: (r['event'] or r['pred'])['t'])

    human_own = [i for i, e in enumerate(events) if e['team'] == 'own']
    pred_own = [j for j, p in enumerate(preds) if p['team'] == 'own' and j not in ignored]
    count_equal = len(human_own) == len(pred_own)
    order_ok = count_equal and all(
        human_to_pred.get(i) == j for i, j in zip(human_own, pred_own, strict=True)
    )
    return {
        'pairs': pairs_by_tol,
        'ignored': ignored_by_tol,
        'rows': rows,
        'counts': counts,
        'human_own': len(human_own),
        'pred_own': len(pred_own),
        'own_count_equal': count_equal,
        'order_alignment_correct': order_ok,
    }


def _percentile(values, q):
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def _aggregate(scored):
    """Combine per-rally results (``(events, preds, result, fps)``) into the headline metrics."""
    detection = {}
    for tol in TOLERANCES:
        key = f'{tol:.2f}'
        tp = n_pred = n_human = 0
        errors = []
        for events, preds, result, _ in scored:
            pairs = result['pairs'][key]
            tp += len(pairs)
            n_pred += len(preds) - len(result['ignored'][key])
            n_human += len(events)
            errors += [abs(preds[j]['t'] - events[i]['t']) for i, j in pairs]
        detection[key] = {
            'tp': tp,
            'fp': n_pred - tp,
            'fn': n_human - tp,
            'precision': _ratio(tp, n_pred),
            'recall': _ratio(tp, n_human),
            'f1': _f1(tp, n_pred, n_human),
            'median_abs_dt': round(statistics.median(errors), 4) if errors else None,
        }

    primary = f'{PRIMARY_TOLERANCE:.2f}'
    human_team = dict.fromkeys(HUMAN_TEAMS, 0)
    human_team_matched = dict.fromkeys(HUMAN_TEAMS, 0)
    pred_team = {'own': 0, 'opponent': 0, 'unknown': 0}
    pred_team_ok = {'own': 0, 'opponent': 0, 'unknown': 0}
    categories = dict.fromkeys(CATEGORIES, 0)
    wrong_team_unknown = matched = team_ok = 0
    jersey_n = committed = committed_ok = top1_ok = abstained = 0
    jersey_mismatch = 0
    dts, abs_frames = [], []
    count_equal = order_ok = ignored = token_hit = token_marked = 0
    for events, preds, result, fps in scored:
        for key in CATEGORIES:
            categories[key] += result['counts'][key]
        for event in events:
            human_team[event['team']] += 1
        skip = result['ignored'][primary]
        ignored += len(skip)
        for j, pred in enumerate(preds):
            if j not in skip:
                pred_team[pred['team']] += 1
        hit, marked = result.get('tokens', (0, 0))
        token_hit += hit
        token_marked += marked
        for i, j in result['pairs'][primary]:
            event, pred = events[i], preds[j]
            matched += 1
            human_team_matched[event['team']] += 1
            dt = pred['t'] - event['t']
            dts.append(dt)
            if fps:
                abs_frames.append(abs(dt) * fps)
            if pred['team'] == event['team']:
                team_ok += 1
                pred_team_ok[pred['team']] += 1
            elif pred['team'] == 'unknown':
                wrong_team_unknown += 1
            if event['kind'] == 'own' and event['jersey'] and pred['team'] == 'own':
                jersey_n += 1
                top1_ok += top1_jersey(pred) == event['jersey']
                if pred.get('jersey') is None:
                    abstained += 1
                else:
                    committed += 1
                    if pred['jersey'] == event['jersey']:
                        committed_ok += 1
                    else:
                        jersey_mismatch += 1
        count_equal += result['own_count_equal']
        order_ok += result['order_alignment_correct']

    abs_dts = [abs(dt) for dt in dts]
    return {
        'rallies': len(scored),
        'human_events': sum(human_team.values()),
        'predictions': sum(pred_team.values()),
        'detection': detection,
        'categories': {**categories, 'wrong_team_unknown': wrong_team_unknown},
        'teams': {
            'human': human_team,
            'predicted': pred_team,
            # Team-correct recall: matched human contacts predicted with the same team.
            'recall': {t: _ratio(pred_team_ok[t], human_team[t]) for t in HUMAN_TEAMS},
            'precision': {t: _ratio(pred_team_ok[t], pred_team[t]) for t in HUMAN_TEAMS},
            # Team-agnostic: matched human contacts of the team, whatever team was predicted.
            'detection_recall': {
                t: _ratio(human_team_matched[t], human_team[t]) for t in HUMAN_TEAMS
            },
            'team_accuracy': _ratio(team_ok, matched),
        },
        'jersey': {
            'matched_own_numbered': jersey_n,
            'committed': committed,
            'committed_accuracy': _ratio(committed_ok, committed),
            'committed_wrong': jersey_mismatch,
            'top1_accuracy': _ratio(top1_ok, jersey_n),
            'abstain_rate': _ratio(abstained, jersey_n),
        },
        'timing': {
            'tolerance': PRIMARY_TOLERANCE,
            'pairs': len(dts),
            'median_abs_dt': round(statistics.median(abs_dts), 4) if abs_dts else None,
            'p90_abs_dt': round(_percentile(abs_dts, 0.9), 4) if abs_dts else None,
            'mean_dt': round(statistics.fmean(dts), 4) if dts else None,
            'median_abs_dt_frames': (
                round(statistics.median(abs_frames), 2) if abs_frames else None
            ),
        },
        'rally_level': {
            'own_count_equal_share': _ratio(count_equal, len(scored)),
            'order_alignment_correct_share': _ratio(order_ok, len(scored)),
        },
        'ignored_predictions': ignored,
        'tokens': {
            'marked': token_marked,
            'hit': token_hit,
            'accuracy': _ratio(token_hit, token_marked),
        },
    }


def _assigned_token_preds(preds, method):
    if method == 'log_align':
        return {p['token_index']: p['t'] for p in preds if p.get('token_index') is not None}
    own = [p['t'] for p in preds if p['team'] == 'own']
    return dict(enumerate(own))


def token_hits(entry, preds, method):
    """Own tokens whose assigned prediction is within the primary tolerance of their mark.

    ``method`` ``'log_align'`` reads each prediction's ``token_index``; ``'count_order'`` is
    the naive baseline that gives the i-th own prediction to the i-th logged token (purely
    positional: gap-zone predictions are not removed, since the detector may have found the
    touch the reviewer could not see). Skipped tokens are not counted.

    Returns:
        tuple[int, int]: ``(hit, marked)``.
    """
    assigned = _assigned_token_preds(preds, method)
    hit = marked = 0
    for i, mark in enumerate(entry['own']):
        if mark.get('t') is None:
            continue
        marked += 1
        t = assigned.get(i)
        hit += t is not None and abs(t - float(mark['t'])) <= PRIMARY_TOLERANCE + 1e-9
    return hit, marked


def _token_hits_by_source(entry, preds, method):
    assigned = _assigned_token_preds(preds, method)
    counts = {src: {'marked': 0, 'hit': 0} for src in MARK_SOURCES}
    for i, mark in enumerate(entry['own']):
        if mark.get('t') is None:
            continue
        src = _mark_source(mark)
        counts[src]['marked'] += 1
        t = assigned.get(i)
        if t is not None and abs(t - float(mark['t'])) <= PRIMARY_TOLERANCE + 1e-9:
            counts[src]['hit'] += 1
    return counts


def _aggregate_diagnostic(scored):
    """Aggregate non-independent diagnostic counts at ``PRIMARY_TOLERANCE`` (no P/R/F1)."""
    primary = f'{PRIMARY_TOLERANCE:.2f}'
    by_source = {
        src: {'marks': 0, 'matched': 0, 'correct': 0, 'wrong_team': 0, 'missed': 0}
        for src in MARK_SOURCES
    }
    dts_by_source = {src: [] for src in MARK_SOURCES}
    tokens_by_source = {src: {'marked': 0, 'hit': 0} for src in MARK_SOURCES}
    predictions_total = matched_total = unmatched_total = ignored_total = 0
    correct_total = wrong_team_total = wrong_team_unknown = missed_total = 0
    token_hit = token_marked = 0
    for events, preds, result, _ in scored:
        skip = result['ignored'][primary]
        pairs = result['pairs'][primary]
        human_to_pred = dict(pairs)
        n_pred = len(preds) - len(skip)
        predictions_total += n_pred
        matched_total += len(pairs)
        unmatched_total += n_pred - len(pairs)
        ignored_total += len(skip)
        hit, marked = result.get('tokens', (0, 0))
        token_hit += hit
        token_marked += marked
        for src, counts in (result.get('tokens_by_source') or {}).items():
            tokens_by_source[src]['marked'] += counts['marked']
            tokens_by_source[src]['hit'] += counts['hit']
        for i, event in enumerate(events):
            src = event['mark_source']
            by_source[src]['marks'] += 1
            j = human_to_pred.get(i)
            if j is None:
                by_source[src]['missed'] += 1
                missed_total += 1
                continue
            pred = preds[j]
            by_source[src]['matched'] += 1
            dts_by_source[src].append(abs(pred['t'] - event['t']))
            if pred['team'] == event['team']:
                by_source[src]['correct'] += 1
                correct_total += 1
            else:
                by_source[src]['wrong_team'] += 1
                wrong_team_total += 1
                if pred['team'] == 'unknown':
                    wrong_team_unknown += 1
    by_source_out = {}
    for src in MARK_SOURCES:
        errs = dts_by_source[src]
        by_source_out[src] = {
            **by_source[src],
            'median_abs_dt': round(statistics.median(errs), 4) if errs else None,
        }
    return {
        'rallies': len(scored),
        'human_events': sum(by_source[src]['marks'] for src in MARK_SOURCES),
        'predictions': predictions_total,
        'matched_predictions': matched_total,
        'unmatched_predictions': unmatched_total,
        'ignored_predictions': ignored_total,
        'by_source': by_source_out,
        'categories': {
            'correct': correct_total,
            'wrong_team': wrong_team_total,
            'wrong_team_unknown': wrong_team_unknown,
            'unmatched_predictions': unmatched_total,
            'missed': missed_total,
        },
        'tokens': {
            'marked': token_marked,
            'hit': token_hit,
            'accuracy': _ratio(token_hit, token_marked),
            'by_source': {
                src: {
                    **tokens_by_source[src],
                    'accuracy': _ratio(
                        tokens_by_source[src]['hit'], tokens_by_source[src]['marked']
                    ),
                }
                for src in MARK_SOURCES
            },
        },
        'rejections_recorded': False,
    }


def _rally_by_source(result):
    out = {src: {'marks': 0, 'correct': 0, 'wrong_team': 0, 'missed': 0} for src in MARK_SOURCES}
    for row in result['rows']:
        event = row['event']
        if event is None:
            continue
        src = event['mark_source']
        out[src]['marks'] += 1
        cat = row['category']
        if cat in ('correct', 'wrong_team', 'missed'):
            out[src][cat] += 1
    return out


def aligned_predictions(contacts_doc, offset, rally_source):
    """Run ``log_align`` on a rally's contacts; return its contacts as predictions.

    Each prediction keeps the detector's ``jersey`` and ``candidates`` (so jersey metrics stay
    the detector's), the aligned ``team`` and the ``token_index``.
    """
    contacts = [{**c, 't': _time(c['t'], offset)} for c in contacts_doc['contacts']]
    result = align_rally(
        contacts,
        rally_source.get('tokens') or [],
        rally_source.get('outcomes') or [],
        rally_source.get('timestamps') or [],
    )
    preds = [
        {
            't': c['t'],
            'team': c['team'],
            'jersey': c['detector_jersey'],
            'candidates': c['candidates'],
            'token_index': c['token_index'],
            'contact_confidence': c['contact_confidence'],
            'source': c['source'],
        }
        for c in result['contacts']
    ]
    return preds


def _event_row(rally_id, set_index, rally_index, row, independent=True):
    event, pred = row['event'], row['pred']
    dt = round(pred['t'] - event['t'], 3) if event and pred else None
    category = row['category']
    if not independent and category == 'false_detection':
        category = 'unmatched_prediction'
    return {
        'rally_id': rally_id,
        'set': set_index,
        'rally': rally_index,
        'event': event['kind'] if event else 'prediction',
        'team_human': event['team'] if event else None,
        'team_pred': pred['team'] if pred else None,
        't_human': event['t'] if event else None,
        't_pred': pred['t'] if pred else None,
        'dt': dt,
        'category': category,
        'token': event['token'] if event else None,
        'jersey_pred': pred.get('jersey') if pred else None,
        'mark_source': event['mark_source'] if event else '',
    }


def evaluate_touch_review(
    review_doc,
    replay,
    load_rally,
    offsets,
    match_file=None,
    dataset=None,
    review_mode='auto',
    with_corrections=False,
):
    """Score detector contacts against a validated touch review.

    All review ``t`` values are on the log's ``@t:`` / YouTube time base; detector times are
    local video times and are mapped back as ``t_youtube = t_local - t_offset_s``.

    Args:
        review_doc (dict): A loaded ``va-touch-review`` document.
        replay (dict): ``parse_log(text)['replay']`` of the match log.
        load_rally (callable): ``(set_index, rally_index) -> (contacts_doc | None, error)``;
            ``(None, None)`` means there is no detector output for the rally.
        offsets (dict[int, float]): The manifest ``t_offset_s`` per set (missing sets: 0).
        match_file (str | None): Log stem the sidecar must name.
        dataset (str | None): Dataset the sidecar must name when its ``dataset`` is not null.
        review_mode (str): ``'auto'`` (default), ``'unassisted'`` (caller confirms blind
            review), or ``'assisted'`` (caller confirms prefill session).
        with_corrections (bool): True when ``*.corrections.json`` were merged into the
            predictions (withholds independent raw-detector P/R/F1).

    Returns:
        dict: The report (see ``video_ai/README.md``).

    Raises:
        ValueError: ``review_mode`` is unknown.
        TouchReviewError: The sidecar names another match or dataset, or ``review_mode`` is
            ``'unassisted'`` on a sidecar with prefill evidence.
    """
    review_match = review_doc.get('match_file')
    if match_file is not None and review_match != match_file:
        raise TouchReviewError(
            f'touch review sidecar is for match_file {review_match!r}, not {match_file!r}'
        )
    review_dataset = review_doc.get('dataset')
    if dataset is not None and review_dataset is not None and review_dataset != dataset:
        raise TouchReviewError(
            f'touch review sidecar is for dataset {review_dataset!r}, not {dataset!r}'
        )
    session_mode, evidence, evidence_note = _resolve_review_provenance(review_doc, review_mode)
    valid, warnings = validate_touch_review_sidecar(
        replay, review_doc, expected_match_file=match_file
    )
    match = match_file or review_doc.get('match_file')
    replay_sets = {s['number']: s for s in replay.get('sets', ())}
    # First entry per set_index wins, as in analytics.validate_touch_review_sidecar.
    set_meta = {}
    sets_raw = review_doc.get('sets')
    if isinstance(sets_raw, list):
        for s in sets_raw:
            if isinstance(s, dict) and type(s.get('set_index')) is int:
                set_meta.setdefault(s['set_index'], s)
    rally_prov_all = dict.fromkeys(RALLY_PROVENANCES, 0)
    rally_prov_scored = dict.fromkeys(RALLY_PROVENANCES, 0)
    marks_all = _empty_mark_counts()
    marks_scored = _empty_mark_counts()
    report = {
        'match_file': match,
        'dataset': review_doc.get('dataset'),
        'tolerances': list(TOLERANCES),
        'primary_tolerance': PRIMARY_TOLERANCE,
        'warnings': [[msg, token] for msg, token in warnings],
        'buckets': {
            'valid': 0,
            'clean': 0,
            'gap': 0,
            'scored': 0,
            'complete_with_skips': 0,
            'partial': 0,
            'no_detector_output': 0,
            'contacts_error': 0,
            'no_window': 0,
        },
        'skipped_sets': [],
        'rallies': [],
        'lists': {
            'complete_with_skips': [],
            'partial': [],
            'no_detector_output': [],
            'contacts_error': [],
            'no_window': [],
        },
    }
    scored = {scope: {which: [] for which in PREDICTION_SETS} for scope in SCOPES}
    events_out = {which: [] for which in PREDICTION_SETS}
    scored_items = []
    buckets, lists = report['buckets'], report['lists']
    for set_index in sorted(valid):
        meta = set_meta[set_index]
        review_offset = float(meta['t_offset_s'])
        manifest_offset = float(offsets.get(set_index, 0.0))
        if abs(review_offset - manifest_offset) > OFFSET_EPS_S:
            origin = (
                'the manifest t_offset_s'
                if set_index in offsets
                else 'the default t_offset_s (no manifest set)'
            )
            report['skipped_sets'].append(
                {
                    'set': set_index,
                    'reason': (
                        f'set {set_index}: review t_offset_s {review_offset} differs from '
                        f'{origin} {manifest_offset}; set skipped'
                    ),
                    'rallies': len(valid[set_index]),
                }
            )
            continue
        fps = meta.get('fps')
        fps = float(fps) if isinstance(fps, (int, float)) and not isinstance(fps, bool) else None
        fps = fps if fps is not None and math.isfinite(fps) and fps > 0 else None
        source_rallies = replay_sets[set_index]['source']['rallies']
        for rally_index in sorted(valid[set_index]):
            entry = valid[set_index][rally_index]
            buckets['valid'] += 1
            rally_id = f'{match}:s{set_index}-r{rally_index}'
            skips = sum(m.get('skip') is not None for m in entry['own'])
            mark_sources = _rally_mark_sources(entry)
            provenance = _rally_provenance(session_mode, mark_sources)
            rally_prov_all[provenance] += 1
            _accumulate_marks(marks_all, entry)
            row = {
                'rally_id': rally_id,
                'set': set_index,
                'rally': rally_index,
                'status': entry['status'],
                'tokens': len(entry['tokens']),
                'own_marked': sum(m.get('t') is not None for m in entry['own']),
                'own_skipped': skips,
                'own_extra': len(entry['own_extra']),
                'rival': len(entry['rival']),
                'provenance': provenance,
                'mark_sources': mark_sources,
                'bucket': None,
                'scope': None,
            }
            report['rallies'].append(row)
            if entry['status'] == 'partial':
                row['bucket'] = 'partial'
                buckets['partial'] += 1
                lists['partial'].append(rally_id)
                continue
            kind = rally_kind(entry)
            if kind == 'skips':
                row['bucket'] = 'complete_with_skips'
                buckets['complete_with_skips'] += 1
                lists['complete_with_skips'].append(rally_id)
                continue
            row['bucket'] = kind
            row['scope'] = kind
            buckets[kind] += 1
            contacts_doc, error = load_rally(set_index, rally_index)
            if contacts_doc is None:
                key = 'contacts_error' if error else 'no_detector_output'
                row['bucket'] = key
                buckets[key] += 1
                lists[key].append(f'{rally_id}: {error}' if error else rally_id)
                continue
            events = human_events(entry)
            window = scoring_window(source_rallies[rally_index - 1], events)
            if window is None:
                row['bucket'] = 'no_window'
                buckets['no_window'] += 1
                lists['no_window'].append(rally_id)
                continue
            buckets['scored'] += 1
            rally_prov_scored[provenance] += 1
            _accumulate_marks(marks_scored, entry)
            row['bucket'] = 'scored'
            row['window'] = window
            zones = gap_zones(entry)
            if zones:
                # JSON has no infinity: an open end is null.
                row['gap_zones'] = [
                    [lo if math.isfinite(lo) else None, hi if math.isfinite(hi) else None]
                    for lo, hi in zones
                ]
            scored_items.append(
                {
                    'row': row,
                    'entry': entry,
                    'rally_source': source_rallies[rally_index - 1],
                    'events': events,
                    'window': window,
                    'zones': zones,
                    'contacts_doc': contacts_doc,
                    'manifest_offset': manifest_offset,
                    'fps': fps,
                    'kind': kind,
                    'rally_id': rally_id,
                    'set_index': set_index,
                    'rally_index': rally_index,
                }
            )
    corrections_merged = bool(with_corrections) or any(
        _has_human_corrections(item['contacts_doc']) for item in scored_items
    )
    prediction_source = 'corrections_merged' if corrections_merged else 'raw_model'
    independent_eligible = (session_mode == 'unassisted') and not corrections_merged
    for item in scored_items:
        row = item['row']
        entry = item['entry']
        events = item['events']
        zones = item['zones']
        for which in PREDICTION_SETS:
            if which == 'aligned':
                preds = aligned_predictions(
                    item['contacts_doc'], item['manifest_offset'], item['rally_source']
                )
            else:
                preds = predictions(
                    item['contacts_doc'], item['manifest_offset'], item['window'], which
                )
            result = score_rally(events, preds, zones)
            ignored = result['ignored'][f'{PRIMARY_TOLERANCE:.2f}']
            method = 'log_align' if which == 'aligned' else 'count_order'
            result['tokens'] = token_hits(entry, preds, method)
            result['tokens_by_source'] = _token_hits_by_source(entry, preds, method)
            scored['clean+gap'][which].append((events, preds, result, item['fps']))
            if item['kind'] == 'clean':
                scored['clean'][which].append((events, preds, result, item['fps']))
            if independent_eligible:
                counts_out = dict(result['counts'])
            else:
                counts_out = {
                    'correct': result['counts']['correct'],
                    'wrong_team': result['counts']['wrong_team'],
                    'unmatched_predictions': result['counts']['false_detection'],
                    'missed': result['counts']['missed'],
                    'by_source': _rally_by_source(result),
                }
            row[which] = {
                'predictions': len(preds) - len(ignored),
                'pred_own': result['pred_own'],
                'human_own': result['human_own'],
                **counts_out,
                'own_count_equal': result['own_count_equal'],
                'order_alignment_correct': result['order_alignment_correct'],
                'ignored': len(ignored),
                'token_hit': result['tokens'][0],
                'token_marked': result['tokens'][1],
            }
            events_out[which] += [
                _event_row(
                    item['rally_id'],
                    item['set_index'],
                    item['rally_index'],
                    r,
                    independent=independent_eligible,
                )
                for r in result['rows']
            ]
    clean_scored = len(scored['clean']['all'])
    report['with_corrections'] = corrections_merged
    report['provenance'] = {
        'requested_mode': review_mode,
        'mode': session_mode,
        'prediction_source': prediction_source,
        'schema_version': evidence['schema_version'],
        'independent_eligible': independent_eligible,
        'rejections_recorded': False,
        'evidence_note': evidence_note,
        'rallies': {
            'all_valid': rally_prov_all,
            'scored': rally_prov_scored,
        },
        'marks': {
            'all_valid': marks_all,
            'scored': marks_scored,
        },
    }
    if independent_eligible and buckets['scored'] > 0:
        report['independent'] = {
            'available': True,
            'rallies': buckets['scored'],
            'rallies_clean': clean_scored,
            'reason': None,
        }
        report['metrics'] = {
            which: _aggregate(scored['clean+gap'][which]) for which in PREDICTION_SETS
        }
        report['metrics_clean'] = {
            which: _aggregate(scored['clean'][which]) for which in PREDICTION_SETS
        }
        report['diagnostic'] = None
        report['diagnostic_clean'] = None
    else:
        if corrections_merged:
            reason = (
                'corrections merged (--with-corrections / human-sourced contacts); '
                'independent raw-detector P/R/F1 withheld'
            )
        elif session_mode == 'assisted':
            reason = 'assisted review session; independent P/R/F1 withheld'
        elif session_mode == 'unverified':
            reason = (
                'unverified review provenance; pass --review-mode unassisted only if '
                'confirmed marked without prefill'
            )
        else:
            reason = '0 independent scorable rallies matched detector output'
        report['independent'] = {
            'available': False,
            'rallies': 0,
            'rallies_clean': 0,
            'reason': reason,
        }
        report['metrics'] = None
        report['metrics_clean'] = None
        if not independent_eligible and buckets['scored'] > 0:
            report['diagnostic'] = {
                which: _aggregate_diagnostic(scored['clean+gap'][which])
                for which in PREDICTION_SETS
            }
            report['diagnostic_clean'] = {
                which: _aggregate_diagnostic(scored['clean'][which]) for which in PREDICTION_SETS
            }
        else:
            report['diagnostic'] = None
            report['diagnostic_clean'] = None
    report['events'] = events_out
    return report


def manifest_offsets(dataset, match_file, manifests_dir=None, teams_dir=None):
    """Return ``{set_index: t_offset_s}`` from the match manifest ({} when there is none).

    Raises:
        TouchReviewError: The manifest exists but is unreadable or invalid.
    """
    path = default_manifest_path(dataset, match_file, manifests_dir)
    if not path.is_file():
        return {}
    manifest, issues = load_manifest(path, check_video=False, teams_dir=teams_dir)
    if manifest is None or has_errors(issues):
        raise TouchReviewError('\n'.join(format_issues(str(path), issues)))
    offsets = {}
    for entry in manifest.get('sets', []):
        index = entry.get('index') if isinstance(entry, dict) else None
        if type(index) is int:
            offsets[index] = float((get_set(manifest, index) or {}).get('t_offset_s') or 0.0)
    return offsets


def load_rally_contacts(
    dataset,
    match_file,
    set_index,
    rally_index,
    work_dir=None,
    use_corrections=False,
    teams_dir=None,
):
    """Load and check one rally's ``contacts.json``.

    Returns:
        tuple[dict | None, str | None]: ``(doc, None)``; ``(None, None)`` when there is no
            file; ``(None, error)`` when it is unusable or names another dataset, match, set
            or rally.
    """
    rally_id = f'{match_file}:s{set_index}-r{rally_index}'
    path = rally_contacts_path(dataset, rally_id, work_dir)
    if not path.is_file():
        return None, None
    doc, issues = load_contacts(path, use_corrections=use_corrections, teams_dir=teams_dir)
    if doc is None or has_errors(issues):
        errors = [msg for sev, _, msg in issues if sev == 'ERROR']
        return None, f'unusable contacts {path.name}: {"; ".join(errors[:3])}'
    if doc.get('dataset') != dataset:
        return None, f'{path.name} is for dataset {doc.get("dataset")!r}, not {dataset!r}'
    if doc.get('match_file') != match_file:
        return None, f'{path.name} is for match_file {doc.get("match_file")!r}, not {match_file!r}'
    if doc.get('set_index') != set_index:
        return None, f'{path.name} is for set {doc.get("set_index")}, not set {set_index}'
    doc_rally_id = (doc.get('rally') or {}).get('rally_id')
    if doc_rally_id != rally_id:
        return None, f'{path.name} is for rally {doc_rally_id!r}, not {rally_id!r}'
    return doc, None


def run_touch_review(
    dataset,
    match_file,
    review_path=None,
    work_dir=None,
    use_corrections=False,
    teams_dir=None,
    manifests_dir=None,
    review_mode='auto',
):
    """Load the log, sidecar, manifest offsets and per-rally contacts, then score them.

    Returns:
        dict: The report from ``evaluate_touch_review`` plus ``review`` and
            ``with_corrections``.

    Raises:
        ValueError: ``review_mode`` is unknown.
        TouchReviewError: The sidecar is missing or unusable, the manifest is invalid,
            ``review_mode='unassisted'`` contradicts prefill evidence, or no rally could be
            scored.
    """
    log_path = match_log_path(dataset, match_file, teams_dir)
    try:
        log_text = log_path.read_text(encoding='utf-8')
    except OSError as exc:
        raise TouchReviewError(f'cannot read match log {log_path}: {exc}') from exc
    review_path = Path(review_path) if review_path else touch_review_sidecar_path(log_path)
    if not review_path.is_file():
        raise TouchReviewError(f'touch review sidecar not found: {review_path}')
    review_doc, load_warnings = load_touch_review_sidecar(review_path)
    if review_doc is None:
        raise TouchReviewError(f'{review_path}: {"; ".join(load_warnings)}')
    offsets = manifest_offsets(dataset, match_file, manifests_dir, teams_dir)

    def load_rally(set_index, rally_index):
        return load_rally_contacts(
            dataset, match_file, set_index, rally_index, work_dir, use_corrections, teams_dir
        )

    report = evaluate_touch_review(
        review_doc,
        parse_log(log_text)['replay'],
        load_rally,
        offsets,
        match_file,
        dataset,
        review_mode=review_mode,
        with_corrections=use_corrections,
    )
    report['dataset'] = dataset
    report['review'] = str(review_path)
    report['with_corrections'] = bool(use_corrections or report.get('with_corrections'))
    report['warnings'] = [[msg, ''] for msg in load_warnings] + report['warnings']
    if not report['buckets']['scored']:
        raise TouchReviewError(
            'no scorable rally: need a valid, complete review rally (no unscorable skip) '
            'that has detector output',
            report,
        )
    return report


def _fmt(value, digits=3):
    if value is None:
        return '-'
    if isinstance(value, float):
        return f'{value:.{digits}f}'
    return str(value)


def _format_metrics(name, m):
    ignored = f' ({m["ignored_predictions"]} in gaps ignored)' if m['ignored_predictions'] else ''
    lines = [
        f'[{name}] {m["rallies"]} rallies, {m["human_events"]} human contacts, '
        f'{m["predictions"]} predictions{ignored}'
    ]
    for key, d in m['detection'].items():
        lines.append(
            f'  tol {key}s: P {_fmt(d["precision"])}  R {_fmt(d["recall"])}  '
            f'F1 {_fmt(d["f1"])}  (tp {d["tp"]}, fp {d["fp"]}, fn {d["fn"]})'
        )
    c, t, j, tm, r = m['categories'], m['teams'], m['jersey'], m['timing'], m['rally_level']
    lines.append(
        f'  categories @{_fmt(PRIMARY_TOLERANCE, 2)}s: correct {c["correct"]}, wrong team '
        f'{c["wrong_team"]} (unknown {c["wrong_team_unknown"]}), false detection '
        f'{c["false_detection"]}, missed {c["missed"]}'
    )
    lines.append(
        f'  teams: own recall {_fmt(t["recall"]["own"])} (detected '
        f'{_fmt(t["detection_recall"]["own"])}) precision {_fmt(t["precision"]["own"])}; '
        f'opponent recall {_fmt(t["recall"]["opponent"])} (detected '
        f'{_fmt(t["detection_recall"]["opponent"])}) precision '
        f'{_fmt(t["precision"]["opponent"])}; team accuracy '
        f'{_fmt(t["team_accuracy"])}; unknown predictions {t["predicted"]["unknown"]}'
    )
    lines.append(
        f'  own jersey (n={j["matched_own_numbered"]}): committed {_fmt(j["committed_accuracy"])} '
        f'top-1 {_fmt(j["top1_accuracy"])} abstain {_fmt(j["abstain_rate"])}'
    )
    lines.append(
        f'  timing: median |dt| {_fmt(tm["median_abs_dt"])}s '
        f'({_fmt(tm["median_abs_dt_frames"], 1)} frames), p90 {_fmt(tm["p90_abs_dt"])}s, '
        f'bias {_fmt(tm["mean_dt"])}s'
    )
    lines.append(
        f'  rallies: own count equal {_fmt(r["own_count_equal_share"])}, '
        f'order alignment correct {_fmt(r["order_alignment_correct_share"])}'
    )
    tk = m['tokens']
    method = 'log alignment' if name == 'aligned' else 'count order'
    lines.append(
        f'  own tokens ({method}): {tk["hit"]}/{tk["marked"]} within '
        f'{_fmt(PRIMARY_TOLERANCE, 2)}s = {_fmt(tk["accuracy"])}'
    )
    return lines


def _format_summary(name, m):
    d = m['detection'][f'{PRIMARY_TOLERANCE:.2f}']
    tk = m['tokens']
    return (
        f'  [{name}] {m["rallies"]} rallies, {m["human_events"]} human, '
        f'{m["predictions"]} pred: P {_fmt(d["precision"])} R {_fmt(d["recall"])} '
        f'F1 {_fmt(d["f1"])}; team accuracy {_fmt(m["teams"]["team_accuracy"])}; '
        f'own tokens {tk["hit"]}/{tk["marked"]}'
    )


def _format_diagnostic(name, d):
    ignored = f' ({d["ignored_predictions"]} in gaps ignored)' if d['ignored_predictions'] else ''
    lines = [
        f'[{name}] {d["rallies"]} rallies, {d["human_events"]} reviewed marks, '
        f'{d["predictions"]} predictions{ignored} '
        f'(matched {d["matched_predictions"]}, unmatched {d["unmatched_predictions"]})'
    ]
    c = d['categories']
    lines.append(
        f'  categories @{_fmt(PRIMARY_TOLERANCE, 2)}s: correct {c["correct"]}, wrong team '
        f'{c["wrong_team"]} (unknown {c["wrong_team_unknown"]}), unmatched predictions '
        f'{c["unmatched_predictions"]}, missed {c["missed"]}'
    )
    for src in MARK_SOURCES:
        s = d['by_source'][src]
        dt_part = f', median |dt| {_fmt(s["median_abs_dt"])}s' if s['matched'] else ''
        lines.append(
            f'  source {src:<16}: {s["marks"]} marks (correct {s["correct"]}, '
            f'wrong team {s["wrong_team"]}, missed {s["missed"]}{dt_part})'
        )
    tk = d['tokens']
    method = 'log alignment' if name == 'aligned' else 'count order'
    by_src = ', '.join(
        f'{src} {tk["by_source"][src]["hit"]}/{tk["by_source"][src]["marked"]}'
        for src in MARK_SOURCES
    )
    lines.append(
        f'  own tokens ({method}): {tk["hit"]}/{tk["marked"]} within '
        f'{_fmt(PRIMARY_TOLERANCE, 2)}s = {_fmt(tk["accuracy"])} ({by_src})'
    )
    return lines


def _format_diagnostic_summary(name, d):
    if not d['rallies']:
        return f'  [{name}] 0 rallies'
    tk = d['tokens']
    return (
        f'  [{name}] {d["rallies"]} rallies, {d["human_events"]} marks, '
        f'{d["predictions"]} pred (matched {d["matched_predictions"]}, '
        f'unmatched {d["unmatched_predictions"]}); own tokens {tk["hit"]}/{tk["marked"]}'
    )


def format_touch_review_report(report):
    """Plain-text report: provenance, independent/diagnostic sections, per-rally and lists."""
    b = report['buckets']
    prov = report['provenance']
    indep = report['independent']
    independent_eval = prov['independent_eligible']
    source = 'corrections merged' if report.get('with_corrections') else 'raw model'
    schema_label = f'v{prov["schema_version"]}' if prov['schema_version'] is not None else 'v?'
    ma = prov['marks']['all_valid']
    mt, sk = ma['total'], ma['skips']
    lines = [
        f'eval-touch-review {report.get("dataset") or ""} {report["match_file"]} ({source})',
        f'review: {report.get("review", "-")}',
        f'rallies: {b["valid"]} valid; clean {b["clean"]} + not_visible gaps {b["gap"]} '
        f'(scored {b["scored"]}, no detector output {b["no_detector_output"]}, contacts errors '
        f'{b["contacts_error"]}, no window {b["no_window"]}), complete with unscorable '
        f'skips {b["complete_with_skips"]}, partial {b["partial"]}',
        f'provenance: {prov["mode"]} (requested {prov["requested_mode"]}, '
        f'predictions {prov["prediction_source"]}, schema {schema_label}); '
        f'{prov["evidence_note"]}',
        f'marks (all valid): prefill {mt["prefill"]}, prefill_adjusted {mt["prefill_adjusted"]}, '
        f'manual {mt["manual"]}; skips not_visible {sk["not_visible"]}, '
        f'log_mismatch {sk["log_mismatch"]} (rejected proposals not recorded in sidecar)',
    ]
    if b['scored']:
        ms = prov['marks']['scored']['total']
        rp = prov['rallies']['scored']
        rp_text = ', '.join(f'{k} {rp[k]}' for k in RALLY_PROVENANCES if rp[k])
        lines.append(
            f'marks (scored): prefill {ms["prefill"]}, prefill_adjusted {ms["prefill_adjusted"]}, '
            f'manual {ms["manual"]}'
        )
        lines.append(f'scored rallies by provenance: {rp_text}')
    if report['warnings']:
        lines.append(f'R15 warnings: {len(report["warnings"])} (see above)')
    if indep['available']:
        lines.append('independent evaluation (explicitly unassisted rallies):')
        lines.append('scope clean+gap (gap rallies scored with "don\'t care" zones):')
        for which in PREDICTION_SETS:
            lines += _format_metrics(which, report['metrics'][which])
        lines.append(f'scope clean only (rallies without skips, @{PRIMARY_TOLERANCE:.2f}s):')
        for which in PREDICTION_SETS:
            lines.append(_format_summary(which, report['metrics_clean'][which]))
    else:
        lines.append(f'independent evaluation: not available ({indep["reason"]})')
    if report.get('diagnostic') is not None:
        if prov['mode'] == 'unassisted' and prov['prediction_source'] == 'corrections_merged':
            heading = (
                'corrections-merged diagnostic comparison '
                '(NOT independent detector P/R/F1; rejections not recorded):'
            )
        elif prov['prediction_source'] == 'corrections_merged':
            heading = (
                f'{prov["mode"]} (corrections-merged) diagnostic comparison '
                '(NOT independent detector P/R/F1; rejections not recorded):'
            )
        else:
            heading = (
                f'{prov["mode"]} diagnostic comparison '
                '(NOT independent detector P/R/F1; rejections not recorded):'
            )
        lines.append(heading)
        lines.append('scope clean+gap (gap rallies scored with "don\'t care" zones):')
        for which in PREDICTION_SETS:
            lines += _format_diagnostic(which, report['diagnostic'][which])
        lines.append(f'scope clean only (rallies without skips, @{PRIMARY_TOLERANCE:.2f}s):')
        for which in PREDICTION_SETS:
            lines.append(_format_diagnostic_summary(which, report['diagnostic_clean'][which]))
    lines.append(
        f'per rally (@{_fmt(PRIMARY_TOLERANCE, 2)}s; {" | ".join(PREDICTION_SETS)}; '
        'tok = own tokens hit/marked):'
    )
    for row in report['rallies']:
        head = (
            f'  {row["rally_id"]:<22} {row["status"]:<8} own {row["own_marked"]}/'
            f'{row["tokens"]} skip {row["own_skipped"]} extra {row["own_extra"]} '
            f'rival {row["rival"]}'
        )
        if not independent_eval:
            ms = row['mark_sources']
            head += (
                f' [{row["provenance"]} {ms["prefill"]}p/{ms["prefill_adjusted"]}a/{ms["manual"]}m]'
            )
        if row['bucket'] != 'scored':
            lines.append(f'{head} | {row["bucket"]}')
            continue
        parts = []
        for which in PREDICTION_SETS:
            s = row[which]
            ignored = f' ign {s["ignored"]}' if s['ignored'] else ''
            if independent_eval:
                unmatched = f'fd {s["false_detection"]}'
            else:
                unmatched = f'unm {s["unmatched_predictions"]}'
            parts.append(
                f'pred {s["predictions"]} (own {s["pred_own"]}) ok {s["correct"]} '
                f'team {s["wrong_team"]} {unmatched}{ignored} miss {s["missed"]} '
                f'count {"=" if s["own_count_equal"] else "!="} '
                f'order {"ok" if s["order_alignment_correct"] else "no"} '
                f'tok {s["token_hit"]}/{s["token_marked"]}'
            )
        lines.append(f'{head} | {" | ".join(parts)}')
    for skipped in report['skipped_sets']:
        lines.append(f'skipped {skipped["reason"]}')
    for key, label in (
        ('complete_with_skips', 'complete with unscorable skips (not scored)'),
        ('partial', 'partial (not scored)'),
        ('no_detector_output', 'no detector output'),
        ('contacts_error', 'contacts errors'),
        ('no_window', 'no @t: window and no marks'),
    ):
        items = report['lists'][key]
        if items:
            lines.append(f'{label}: {len(items)}')
            lines += [f'  {item}' for item in items]
    return '\n'.join(lines) + '\n'


def touch_review_csv(report, which='all'):
    """One CSV row per human event and per unmatched prediction (``CSV_COLUMNS``)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator='\n')
    writer.writerow(CSV_COLUMNS)
    for row in report['events'][which]:
        writer.writerow(['' if row[col] is None else row[col] for col in CSV_COLUMNS])
    return buffer.getvalue()
