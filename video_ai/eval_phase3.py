"""Phase 3 draft-log evaluation against canonical human match logs (#74 Part J).

Compares an exported Phase 3 draft (``<match>(.resolved).draft.txt``) and optional
``review.json`` against the canonical human log using ``analytics.parse_log``,
``calculate_rating``, ``calculate_efficiency`` and ``calculate_point_stats``. Reports
*agreement* (not "accuracy"), because human grades are judgment. Standard library only.
"""

import math
from pathlib import Path

from analytics import (
    ACTIONS,
    GRADES,
    calculate_efficiency,
    calculate_point_stats,
    calculate_rating,
    load_team_config,
    parse_log,
)
from video_ai.common import WORK_DIR, dataset_dir, match_log_path, read_json
from video_ai.phase3 import load_rules, rules_sha
from video_ai.rallies import load_split

DEFAULT_SPLIT_PATH = Path(__file__).resolve().with_name('split.json')
OUTCOME_CLASSES = ('@won', '@lost', '@won:re', '@won:se')
GRADE_INDEX = {g: i for i, g in enumerate(GRADES)}
IOU_THRESHOLD = 0.5
ZERO_DUR_TOL_S = 0.5


def _ratio(num, den):
    return round(num / den, 4) if den else None


def _f1(tp, n_pred, n_human):
    if not tp or not n_pred or not n_human:
        return 0.0 if (n_pred or n_human) else None
    p = tp / n_pred
    r = tp / n_human
    return round(2.0 * p * r / (p + r), 4)


def _outcome_label(outcome):
    if not isinstance(outcome, dict) or not outcome.get('result'):
        return None
    cause = outcome.get('cause')
    return f'@{outcome["result"]}:{cause}' if cause else f'@{outcome["result"]}'


def _parse_token(token):
    """Split a grammar token like ``'12A#'`` into ``(jersey_or_none, action, grade)``."""
    if not isinstance(token, str) or len(token) < 2:
        return None, None, None
    grade = token[-1]
    action = token[-2]
    jersey = token[:-2] or None
    if action not in ACTIONS or grade not in GRADES:
        return None, None, None
    return jersey, action, grade


def split_role(match_file, split=None):
    """Classify ``match_file`` using ``video_ai/split.json``."""
    if split is not None:
        doc = split
    else:
        doc = read_json(DEFAULT_SPLIT_PATH) if DEFAULT_SPLIT_PATH.is_file() else {}
        if not doc:
            loaded, _ = load_split(DEFAULT_SPLIT_PATH)
            doc = loaded or {}
    if match_file in (doc.get('development') or ()):
        return 'development'
    if match_file in (doc.get('held_out') or ()):
        return 'held_out'
    for entry in doc.get('excluded') or ():
        name = entry.get('match') if isinstance(entry, dict) else entry
        if name == match_file:
            return 'excluded'
    return 'unknown'


def window_iou(w1, w2):
    """Temporal IoU of two ``(start, end)`` windows; point windows match within 0.5 s."""
    s1, e1 = float(w1[0]), float(w1[1])
    s2, e2 = float(w2[0]), float(w2[1])
    d1 = max(0.0, e1 - s1)
    d2 = max(0.0, e2 - s2)
    if d1 == 0.0 and d2 == 0.0:
        return 1.0 if abs(s1 - s2) <= ZERO_DUR_TOL_S else 0.0
    inter = max(0.0, min(e1, e2) - max(s1, s2))
    union = max(e1, e2) - min(s1, s2)
    return (inter / union) if union > 0.0 else 0.0


def _extract_set_rallies(parsed):
    """Return ``{set_number: [rally_dict, ...]}`` from ``analytics.parse_log`` output.

    Reads ``source.rallies`` so partial-cache or non-reconciling drafts are still evaluated.
    """
    out = {}
    for s in (parsed.get('replay') or {}).get('sets') or []:
        s_num = s['number']
        src_rallies = (s.get('source') or {}).get('rallies') or []
        rallies = []
        for idx, r in enumerate(src_rallies, start=1):
            ts_list = r.get('timestamps') or []
            ts = next((t for t in ts_list if isinstance(t, dict)), None)
            if not ts or ts.get('start') is None or ts.get('end') is None:
                continue
            outcomes = r.get('outcomes') or []
            outcome = next((o for o in outcomes if isinstance(o, dict)), None)
            rallies.append(
                {
                    'set_index': s_num,
                    'rally_index': idx,
                    'tokens': list(r.get('tokens') or []),
                    'outcome': outcome,
                    'start': float(ts['start']),
                    'end': float(ts['end']),
                }
            )
        out[s_num] = rallies
    return out


def align_rallies_by_iou(human_rallies, draft_rallies, min_iou=IOU_THRESHOLD):
    """Optimal monotone 1:1 rally alignment maximizing ``(count, sum_iou)`` with ``iou >= min_iou``.

    Returns ``(pairs, unmatched_human_idx, unmatched_draft_idx)`` where each pair is
    ``(human_idx, draft_idx, iou)``.
    """
    nh, nd = len(human_rallies), len(draft_rallies)
    if not nh or not nd:
        return [], list(range(nh)), list(range(nd))
    dp = [[(0, 0.0)] * (nd + 1) for _ in range(nh + 1)]
    back = [[None] * (nd + 1) for _ in range(nh + 1)]
    for i in range(1, nh + 1):
        wh = (human_rallies[i - 1]['start'], human_rallies[i - 1]['end'])
        for j in range(1, nd + 1):
            wd = (draft_rallies[j - 1]['start'], draft_rallies[j - 1]['end'])
            best = dp[i - 1][j]
            choice = (i - 1, j, None)
            if dp[i][j - 1] > best:
                best = dp[i][j - 1]
                choice = (i, j - 1, None)
            iou = window_iou(wh, wd)
            if iou >= min_iou:
                prev_c, prev_s = dp[i - 1][j - 1]
                cand = (prev_c + 1, prev_s + iou)
                if cand > best:
                    best = cand
                    choice = (i - 1, j - 1, iou)
            dp[i][j] = best
            back[i][j] = choice
    pairs = []
    i, j = nh, nd
    while i > 0 and j > 0:
        pi, pj, iou = back[i][j]
        if iou is not None:
            pairs.append((pi, pj, round(iou, 4)))
        i, j = pi, pj
    pairs.reverse()
    mh = {p[0] for p in pairs}
    md = {p[1] for p in pairs}
    return (
        pairs,
        [idx for idx in range(nh) if idx not in mh],
        [idx for idx in range(nd) if idx not in md],
    )


def align_touch_tokens(human_tokens, draft_tokens):
    """Order-preserving DP pairing human and draft play tokens within one rally.

    Prefers matching action letters (and jerseys) so one missed/extra touch does not shift
    every remaining token in the rally. Returns ``(pairs, missed_human, extra_draft)``.
    """
    nh, nd = len(human_tokens), len(draft_tokens)
    if not nh or not nd:
        return [], list(range(nh)), list(range(nd))
    dp = [[0.0] * (nd + 1) for _ in range(nh + 1)]
    back = [[None] * (nd + 1) for _ in range(nh + 1)]
    for i in range(1, nh + 1):
        dp[i][0] = -1.0 * i
        back[i][0] = (i - 1, 0, False)
    for j in range(1, nd + 1):
        dp[0][j] = -1.0 * j
        back[0][j] = (0, j - 1, False)
    for i in range(1, nh + 1):
        hj, ha, _ = _parse_token(human_tokens[i - 1])
        for j in range(1, nd + 1):
            dj, da, _ = _parse_token(draft_tokens[j - 1])
            score = 0.0
            if ha is not None and ha == da:
                score += 2.0
            if hj is not None and hj == dj:
                score += 0.5
            elif dj is None:
                score += 0.1
            sub = dp[i - 1][j - 1] + score
            del_h = dp[i - 1][j] - 1.0
            ins_d = dp[i][j - 1] - 1.0
            if sub >= del_h and sub >= ins_d:
                dp[i][j] = sub
                back[i][j] = (i - 1, j - 1, True)
            elif del_h >= ins_d:
                dp[i][j] = del_h
                back[i][j] = (i - 1, j, False)
            else:
                dp[i][j] = ins_d
                back[i][j] = (i, j - 1, False)
    pairs = []
    i, j = nh, nd
    while i > 0 or j > 0:
        pi, pj, matched = back[i][j]
        if matched:
            pairs.append((pi, pj))
        i, j = pi, pj
    pairs.reverse()
    mh = {p[0] for p in pairs}
    md = {p[1] for p in pairs}
    return (
        pairs,
        [idx for idx in range(nh) if idx not in mh],
        [idx for idx in range(nd) if idx not in md],
    )


def weighted_cohen_kappa(pairs):
    """Linearly weighted Cohen's kappa over ``(human_grade, draft_grade)`` pairs.

    Uses ``w_ij = |i - j| / (k - 1)`` over ``GRADES = ('#', '+', '!', '-')``. Returns ``None``
    when empty or when expected disagreement is zero (single-category degenerate case).
    """
    n = len(pairs)
    if not n:
        return None
    k = len(GRADES)
    mat = [[0] * k for _ in range(k)]
    row_sum = [0] * k
    col_sum = [0] * k
    for hg, dg in pairs:
        if hg not in GRADE_INDEX or dg not in GRADE_INDEX:
            continue
        i, j = GRADE_INDEX[hg], GRADE_INDEX[dg]
        mat[i][j] += 1
        row_sum[i] += 1
        col_sum[j] += 1
    total = sum(row_sum)
    if not total:
        return None
    obs = 0.0
    exp = 0.0
    for i in range(k):
        for j in range(k):
            w = abs(i - j) / (k - 1)
            obs += w * (mat[i][j] / total)
            exp += w * (row_sum[i] / total) * (col_sum[j] / total)
    if math.isclose(exp, 0.0, abs_tol=1e-12):
        return None
    return round(1.0 - obs / exp, 4)


def _engine_summary(rallies, positions):
    """Run ``analytics.py`` engine helpers over a list of rally dicts (no re-implementation)."""
    lines = []
    for r in rallies:
        out = _outcome_label(r['outcome'])
        parts = list(r['tokens'])
        if out:
            parts.append(out)
        lines.append(' '.join(parts))
    parsed = parse_log('\n'.join(lines), positions=positions)
    team = parsed['team']
    rating = calculate_rating(team) if team['total'] else None
    eff = calculate_efficiency(team) if team['total'] else None
    pts = calculate_point_stats(parsed['rallies'], parsed['rally_outcomes'])
    won = sum(1 for o in parsed['rally_outcomes'] if isinstance(o, dict) and o['result'] == 'won')
    lost = sum(1 for o in parsed['rally_outcomes'] if isinstance(o, dict) and o['result'] == 'lost')
    return {
        'rallies': len(parsed['rallies']),
        'total_touches': team['total'],
        'team_rating': rating,
        'attack_efficiency': round(eff['attack_eff'], 4)
        if eff and eff['attack_eff'] is not None
        else None,
        'points_won': won,
        'points_lost': lost,
        'break_point_pct': round(pts['bp_pct'], 4) if pts.get('bp_pct') is not None else None,
        'side_out_pct': round(pts['so_pct'], 4) if pts.get('so_pct') is not None else None,
    }


def _delta(a, b):
    if a is None or b is None:
        return None
    return round(b - a, 4)


def _flagged_draft_keys(review_doc):
    keys = set()
    if not isinstance(review_doc, dict):
        return keys
    for item in review_doc.get('items') or []:
        if not isinstance(item, dict):
            continue
        si = item.get('set_index')
        ri = item.get('rally_index')
        ts = item.get('t_start')
        te = item.get('t_end')
        if type(si) is int and type(ri) is int:
            keys.add(('sr', si, ri))
        if ts is not None and te is not None:
            keys.add(('win', si, round(float(ts), 1), round(float(te), 1)))
    return keys


def evaluate_phase3_log(
    human_text,
    draft_text,
    positions,
    *,
    dataset=None,
    match_file=None,
    review_doc=None,
    rules=None,
    allow_held_out=False,
    split=None,
    min_iou=IOU_THRESHOLD,
):
    """Compare a Phase 3 draft log against a canonical human log (#74 Part J)."""
    role = split_role(match_file, split=split) if match_file else 'unknown'
    if role == 'held_out' and not allow_held_out:
        raise ValueError(
            f'{match_file}: held-out match; pass --allow-held-out only for frozen evaluation'
        )
    human_sets = _extract_set_rallies(parse_log(human_text, positions=positions))
    draft_sets = _extract_set_rallies(parse_log(draft_text, positions=positions))

    flagged_keys = _flagged_draft_keys(review_doc)
    has_review = review_doc is not None

    confusion = {hc: dict.fromkeys(OUTCOME_CLASSES, 0) for hc in OUTCOME_CLASSES}
    tp = fp = fn = 0
    outcome_ok = outcome_tot = 0
    action_ok = action_tot = 0
    per_action_agree = {a: {'ok': 0, 'total': 0} for a in ACTIONS}
    jersey_tot = jersey_committed = jersey_ok = jersey_abstained = 0
    grade_pairs = []
    grade_pairs_by_action = {a: [] for a in ACTIONS}
    grade_exact = grade_within1 = 0
    disagree_rallies = disagree_flagged = 0
    aligned_human = []
    aligned_draft = []

    all_sets = sorted(set(human_sets) | set(draft_sets))
    for s_num in all_sets:
        hr = human_sets.get(s_num, [])
        dr = draft_sets.get(s_num, [])
        pairs, un_h, un_d = align_rallies_by_iou(hr, dr, min_iou=min_iou)
        tp += len(pairs)
        fn += len(un_h)
        fp += len(un_d)

        for hi, di, _iou in pairs:
            h_ral, d_ral = hr[hi], dr[di]
            aligned_human.append(h_ral)
            aligned_draft.append(d_ral)
            h_out = _outcome_label(h_ral['outcome'])
            d_out = _outcome_label(d_ral['outcome'])
            outcome_disagree = False
            if h_out in OUTCOME_CLASSES and d_out in OUTCOME_CLASSES:
                confusion[h_out][d_out] += 1
                outcome_tot += 1
                if h_out == d_out:
                    outcome_ok += 1
                else:
                    outcome_disagree = True

            t_pairs, _, _ = align_touch_tokens(h_ral['tokens'], d_ral['tokens'])
            action_disagree = len(t_pairs) != max(len(h_ral['tokens']), len(d_ral['tokens']))
            for th, td in t_pairs:
                hj, ha, hg = _parse_token(h_ral['tokens'][th])
                dj, da, dg = _parse_token(d_ral['tokens'][td])
                if ha is not None:
                    action_tot += 1
                    per_action_agree[ha]['total'] += 1
                    if ha == da:
                        action_ok += 1
                        per_action_agree[ha]['ok'] += 1
                        if hg is not None and dg is not None:
                            grade_pairs.append((hg, dg))
                            grade_pairs_by_action[ha].append((hg, dg))
                            dist = abs(GRADE_INDEX[hg] - GRADE_INDEX[dg])
                            if dist == 0:
                                grade_exact += 1
                            if dist <= 1:
                                grade_within1 += 1
                    else:
                        action_disagree = True
                if hj is not None:
                    jersey_tot += 1
                    if dj is None:
                        jersey_abstained += 1
                    else:
                        jersey_committed += 1
                        if dj == hj:
                            jersey_ok += 1

            if outcome_disagree or action_disagree:
                disagree_rallies += 1
                is_flagged = ('sr', s_num, d_ral['rally_index']) in flagged_keys or (
                    'win',
                    s_num,
                    round(d_ral['start'], 1),
                    round(d_ral['end'], 1),
                ) in flagged_keys
                if is_flagged:
                    disagree_flagged += 1

    grade_tot = len(grade_pairs)
    kappa_per_action = {a: weighted_cohen_kappa(grade_pairs_by_action[a]) for a in ACTIONS}
    action_rates = {
        a: _ratio(v['ok'], v['total']) for a, v in per_action_agree.items() if v['total']
    }

    human_eng = _engine_summary(aligned_human, positions)
    draft_eng = _engine_summary(aligned_draft, positions)
    full_human_rallies = [r for s in all_sets for r in human_sets.get(s, [])]
    full_human_eng = _engine_summary(full_human_rallies, positions)

    rules_version = rules['rules_version'] if rules else (review_doc or {}).get('rules_version')
    r_sha = rules_sha(rules) if rules else (review_doc or {}).get('rules_sha')

    return {
        'dataset': dataset,
        'match_file': match_file,
        'split_role': role,
        'rules_version': rules_version,
        'rules_sha': r_sha,
        'iou_threshold': min_iou,
        'rallies': {
            'human_total': sum(len(v) for v in human_sets.values()),
            'draft_total': sum(len(v) for v in draft_sets.values()),
            'aligned': tp,
            'unmatched_human': fn,
            'unmatched_draft': fp,
            'precision': _ratio(tp, tp + fp),
            'recall': _ratio(tp, tp + fn),
            'f1': _f1(tp, tp + fp, tp + fn),
            'partial_cache': tp + fp < sum(len(v) for v in human_sets.values()),
        },
        'agreement': {
            'outcome': {
                'exact': _ratio(outcome_ok, outcome_tot),
                'hits': outcome_ok,
                'total': outcome_tot,
                'confusion': confusion,
            },
            'action': {
                'exact': _ratio(action_ok, action_tot),
                'hits': action_ok,
                'total': action_tot,
                'per_action': action_rates,
            },
            'jersey': {
                'exact': _ratio(jersey_ok, jersey_tot),
                'committed_accuracy': _ratio(jersey_ok, jersey_committed),
                'hits': jersey_ok,
                'committed': jersey_committed,
                'abstained': jersey_abstained,
                'total': jersey_tot,
            },
            'grade': {
                'exact': _ratio(grade_exact, grade_tot),
                'within_one': _ratio(grade_within1, grade_tot),
                'exact_hits': grade_exact,
                'within_one_hits': grade_within1,
                'total': grade_tot,
                'weighted_kappa': weighted_cohen_kappa(grade_pairs),
                'weighted_kappa_per_action': kappa_per_action,
            },
            'flagging': {
                'available': has_review,
                'disagreements': disagree_rallies,
                'flagged': disagree_flagged,
                'recall': _ratio(disagree_flagged, disagree_rallies) if has_review else None,
            },
        },
        'engine_deltas': {
            'aligned_human': human_eng,
            'aligned_draft': draft_eng,
            'full_human': full_human_eng,
            'delta_aligned': {
                'team_rating': _delta(human_eng['team_rating'], draft_eng['team_rating']),
                'attack_efficiency': _delta(
                    human_eng['attack_efficiency'], draft_eng['attack_efficiency']
                ),
                'points_won': draft_eng['points_won'] - human_eng['points_won'],
                'points_lost': draft_eng['points_lost'] - human_eng['points_lost'],
            },
            'reconciliation': (review_doc or {}).get('reconciliation') or [],
        },
    }


def run_eval_log(
    dataset,
    match_file,
    *,
    resolved=False,
    draft_path=None,
    review_path=None,
    rules_path=None,
    work_dir=None,
    teams_dir=None,
    allow_held_out=False,
):
    """Load canonical log, exported draft and optional ``review.json``, and score agreement."""
    log_path = match_log_path(dataset, match_file, teams_dir)
    team_cfg = load_team_config(dataset_dir(dataset, teams_dir) / 'team.json')
    positions = dict(team_cfg['positions'])
    base = Path(work_dir or WORK_DIR, *dataset.split('/'), match_file)
    d_path = (
        Path(draft_path)
        if draft_path
        else base / (f'{match_file}.resolved.draft.txt' if resolved else f'{match_file}.draft.txt')
    )
    if not d_path.is_file():
        raise FileNotFoundError(f'draft log not found at {d_path}; run export-log first')
    r_path = (
        Path(review_path)
        if review_path
        else base / (f'{match_file}.resolved.review.json' if resolved else 'review.json')
    )
    review_doc = read_json(r_path) if r_path.is_file() else None
    rules = load_rules(rules_path) if rules_path else None
    return evaluate_phase3_log(
        log_path.read_text(encoding='utf-8'),
        d_path.read_text(encoding='utf-8'),
        positions,
        dataset=dataset,
        match_file=match_file,
        review_doc=review_doc,
        rules=rules,
        allow_held_out=allow_held_out,
    )


def _fmt(val, digits=3):
    return '-' if val is None else f'{val:.{digits}f}'


def format_phase3_eval(report):
    """Human-readable summary of ``evaluate_phase3_log`` output."""
    rl = report['rallies']
    ag = report['agreement']
    ed = report['engine_deltas']
    lines = [
        f'{report["dataset"]}/{report["match_file"]} ({report["split_role"]}) '
        f'rules={report["rules_version"] or "-"} ({report["rules_sha"] or "-"})',
        f'  rallies (@IoU>={report["iou_threshold"]}): '
        f'aligned {rl["aligned"]}/{rl["human_total"]} human '
        f'({rl["draft_total"]} draft; P={_fmt(rl["precision"])} '
        f'R={_fmt(rl["recall"])} F1={_fmt(rl["f1"])})',
        '  agreement (not accuracy):',
        f'    outcome : {_fmt(ag["outcome"]["exact"])} '
        f'({ag["outcome"]["hits"]}/{ag["outcome"]["total"]})',
        f'    action  : {_fmt(ag["action"]["exact"])} '
        f'({ag["action"]["hits"]}/{ag["action"]["total"]})',
        f'    jersey  : {_fmt(ag["jersey"]["exact"])} '
        f'({ag["jersey"]["hits"]}/{ag["jersey"]["total"]}; '
        f'committed {_fmt(ag["jersey"]["committed_accuracy"])}, '
        f'abstained {ag["jersey"]["abstained"]})',
        f'    grade   : exact {_fmt(ag["grade"]["exact"])}, '
        f'+/-1 {_fmt(ag["grade"]["within_one"])}, '
        f'kappa {_fmt(ag["grade"]["weighted_kappa"])} '
        f'(n={ag["grade"]["total"]})',
    ]
    if ag['flagging']['available']:
        lines.append(
            f'    flagged : {_fmt(ag["flagging"]["recall"])} '
            f'({ag["flagging"]["flagged"]}/{ag["flagging"]["disagreements"]} disagreements)'
        )
    da = ed['delta_aligned']
    ah, ad = ed['aligned_human'], ed['aligned_draft']
    lines.append(
        f'  engine deltas (aligned): '
        f'rating {_fmt(ah["team_rating"], 1)}->{_fmt(ad["team_rating"], 1)} '
        f'({da["team_rating"]}), '
        f'atk_eff {_fmt(ah["attack_efficiency"])}->{_fmt(ad["attack_efficiency"])} '
        f'({da["attack_efficiency"]}), '
        f'pts +{ah["points_won"]}/-{ah["points_lost"]} -> +{ad["points_won"]}/-{ad["points_lost"]}'
    )
    return '\n'.join(lines)
