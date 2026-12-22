"""Log-guided contact alignment (#72): fit one rally's detector contacts to its logged tokens.

Phase 1 detects contacts without knowing the log. When the rally is already logged, the log
says how many own touches there were, in which order, and roughly how the ball changed sides:
a serve alone; then possessions that start at ``R``/``D``/``B`` and end when the ball goes
over (an ``A`` or a third touch); 1-3 rival touches between our possessions; and the
outcome at the end. This module aligns the time-ordered detections with that expected
sequence by dynamic programming. Every detection is matched to an own token, matched to a
rival slot, or dropped; an own token can stay unmatched (missed). Nothing is learned: the
costs below are a handful of explainable constants, set by hand on the development review
of 03 Arcano only (never on the held-out matches).

Standard library only; no video, no HTML. Times are on the log's ``@t:`` base (the caller
converts ``t_local - t_offset_s``).
"""

import math

from analytics import _RE_ANY

ALIGNER_NAME = 'log_align'
ALIGNER_VERSION = '0.1.0'

# Detections kept for the alignment: [@t start - PRE_ROLL_S, @t end + POST_S]. On the Arcano
# development review the first marked contact was up to 5.55 s before the @t: start (the
# timer started late), and the @t: end was always after the last contact.
PRE_ROLL_S = 6.0
POST_S = 0.3

# Expected structure.
OWN_MAX_TOUCHES = 3  # touches per possession, a block touch not counted
RIVAL_MAX_TOUCHES = 3  # rival touches between our possessions

# Costs (dimensionless). A detection costs DROP_BASE + contact_confidence to drop, so weak
# detections are cheap to drop; a missed own token costs MISS_OWN, a missed required rival
# touch MISS_RIVAL. Filling an optional rival slot costs RIVAL_OPTIONAL (end of rally:
# RIVAL_END_OPTIONAL), so dead-ball pickups are not absorbed for free.
DROP_BASE = 0.1
MISS_OWN = 1.0
MISS_RIVAL = 0.6
RIVAL_OPTIONAL = 0.25
RIVAL_END_OPTIONAL = 0.6
TEAM_COST = {
    ('own', 'own'): 0.0,
    ('unknown', 'own'): 0.4,
    ('opponent', 'own'): 1.0,
    # The detector often labels a rival touch near the net as own, so turning an own label
    # into a rival touch is cheaper than the reverse.
    ('own', 'opponent'): 0.6,
    ('unknown', 'opponent'): 0.4,
    ('opponent', 'opponent'): 0.0,
}
JERSEY_MATCH_BONUS = 0.3  # committed jersey equals the token's
JERSEY_CANDIDATE_BONUS = 0.15  # the token's jersey is among the candidates
JERSEY_CONFLICT_COST = 0.2  # another jersey committed, the token's not a candidate
# Two matched contacts closer than MIN_GAP_S are implausible (one touch detected twice):
# GAP_COST * (1 - gap / MIN_GAP_S).
MIN_GAP_S = 0.5
GAP_COST = 1.0
# Pace of consecutive contacts in the expected sequence (both matched, nothing skipped
# between): same team within [1.1, 2.3] s, a change of side within [0.6, 2.4] s; outside
# that, PACE_COST per second, at most PACE_CAP. On the Arcano review consecutive marked
# contacts were 0.70-3.15 s apart (median 1.53 s). PACE_COST and the own->opponent team cost
# were chosen from a small sensitivity check on that review (development data only).
PACE_SAME_S = (1.1, 2.3)
PACE_CROSS_S = (0.6, 2.4)
PACE_COST = 2.0
PACE_CAP = 1.0
FAR = -1  # state marker: the last match is beyond the pace horizon

PARAMS = {
    'pre_roll_s': PRE_ROLL_S,
    'post_s': POST_S,
    'own_max_touches': OWN_MAX_TOUCHES,
    'rival_max_touches': RIVAL_MAX_TOUCHES,
    'drop_base': DROP_BASE,
    'miss_own': MISS_OWN,
    'miss_rival': MISS_RIVAL,
    'rival_optional': RIVAL_OPTIONAL,
    'rival_end_optional': RIVAL_END_OPTIONAL,
    'jersey_match_bonus': JERSEY_MATCH_BONUS,
    'jersey_candidate_bonus': JERSEY_CANDIDATE_BONUS,
    'jersey_conflict_cost': JERSEY_CONFLICT_COST,
    'min_gap_s': MIN_GAP_S,
    'gap_cost': GAP_COST,
    'pace_same_s': list(PACE_SAME_S),
    'pace_cross_s': list(PACE_CROSS_S),
    'pace_cost': PACE_COST,
    'pace_cap': PACE_CAP,
}


def _token_parts(token):
    match = _RE_ANY.match(token)
    if not match:
        raise ValueError(f'not a play token: {token!r}')
    return match.groups()  # (jersey or '', action, grade)


def possessions(tokens):
    """Split our tokens into possessions (lists of token indices), conservatively.

    A serve is alone. A block starts a possession and does not count as a touch; ``R``/``D``
    start a possession unless they follow our own block in the same one. A possession closes
    after an attack or its third touch; any later token starts a new one.
    """
    groups, current, touches, closed = [], None, 0, True
    for i, token in enumerate(tokens):
        _, action, _ = _token_parts(token)
        if action == 'S':
            groups.append([i])
            current, closed = None, True
            continue
        if current is None or closed or action == 'B':
            new = True
        elif action in 'RD':
            new = not all(_token_parts(tokens[k])[1] == 'B' for k in current)
        else:
            new = False
        if new:
            current, touches = [i], 0
            groups.append(current)
        else:
            current.append(i)
        if action != 'B':
            touches += 1
        closed = action == 'A' or touches >= OWN_MAX_TOUCHES
    return groups


def _outcome(outcomes):
    """``(result, cause)`` of the rally's (first) outcome token, ``(None, None)`` when absent."""
    for item in outcomes or ():
        if isinstance(item, dict):
            return item.get('result'), item.get('cause')
    return None, None


def _rival(required, optional, group, end=False):
    slots = [{'kind': 'rival', 'group': group, 'required': True} for _ in range(required)]
    slots += [
        {'kind': 'rival', 'group': group, 'required': False, 'end': end} for _ in range(optional)
    ]
    return slots


def expected_slots(tokens, outcomes):
    """Return the expected contact sequence of a rally as a list of slots.

    Own slots are ``{'kind': 'own', 'token_index', 'token', 'jersey', 'action', 'group'}``;
    rival slots are ``{'kind': 'rival', 'group', 'required'}`` (a required rival slot left
    unmatched costs ``MISS_RIVAL``, an optional one costs to fill instead). ``group`` numbers
    the possessions in order, ours and theirs.
    """
    result, cause = _outcome(outcomes)
    groups = possessions(tokens)
    slots = []
    group_no = 0
    if not groups:
        if cause == 'se':
            return _rival(1, 0, 0)
        return _rival(1, 0 if result == 'lost' else 2, 0, end=True)
    first_action = _token_parts(tokens[groups[0][0]])[1]
    if first_action != 'S':
        slots += _rival(1, 0 if first_action == 'R' else RIVAL_MAX_TOUCHES - 1, group_no)
        group_no += 1
    for g, group in enumerate(groups):
        if g:
            prev_last = _token_parts(tokens[groups[g - 1][-1]])[1]
            required = 0 if prev_last == 'B' else 1
            slots += _rival(required, RIVAL_MAX_TOUCHES - required, group_no)
            group_no += 1
        for i in group:
            jersey, action, _ = _token_parts(tokens[i])
            slots.append(
                {
                    'kind': 'own',
                    'token_index': i,
                    'token': tokens[i],
                    'jersey': jersey or None,
                    'action': action,
                    'group': group_no,
                }
            )
        group_no += 1
    last_grade = _token_parts(tokens[-1])[2]
    if result == 'lost':
        required, optional = (0, 1) if last_grade == '-' else (1, RIVAL_MAX_TOUCHES - 1)
    elif result == 'won' and cause == 're':
        required, optional = 1, RIVAL_MAX_TOUCHES - 1
    elif result == 'won' and last_grade == '#':
        required, optional = 0, 2
    else:
        required, optional = 0, RIVAL_MAX_TOUCHES
    slots += _rival(required, optional, group_no, end=True)
    return slots


def rally_window(timestamps):
    """``[@t start - PRE_ROLL_S, @t end + POST_S]`` of a rally, or None without a start."""
    starts = [float(s['start']) for s in timestamps or () if s.get('start') is not None]
    if not starts:
        return None
    ends = [float(s['end']) for s in timestamps if s.get('end') is not None]
    hi = max(ends) if ends else max(starts)
    return [round(min(starts) - PRE_ROLL_S, 3), round(hi + POST_S, 3)]


def _candidate_jerseys(contact):
    return [c.get('jersey') for c in contact.get('candidates') or ()]


def _match_cost(det, slot):
    team = det.get('team') if det.get('team') in ('own', 'opponent') else 'unknown'
    if det.get('source') == 'human' and team != 'unknown' and team != _slot_team(slot):
        return math.inf  # a reviewer's team is not overruled
    cost = TEAM_COST[(team, _slot_team(slot))]
    if slot['kind'] == 'own':
        jersey = slot['jersey']
        if jersey and team == 'own':
            if det.get('jersey') == jersey:
                cost -= JERSEY_MATCH_BONUS
            elif jersey in _candidate_jerseys(det):
                cost -= JERSEY_CANDIDATE_BONUS
            elif det.get('jersey') is not None:
                cost += JERSEY_CONFLICT_COST
    elif not slot['required']:
        cost += RIVAL_END_OPTIONAL if slot.get('end') else RIVAL_OPTIONAL
    return cost


def _slot_team(slot):
    return 'own' if slot['kind'] == 'own' else 'opponent'


def _drop_cost(det):
    if det.get('source') == 'human':
        return DROP_BASE + 2 * MISS_OWN  # keep reviewer contacts unless impossible
    conf = det.get('contact_confidence')
    conf = float(conf) if isinstance(conf, (int, float)) else 0.5
    return DROP_BASE + conf


def _skip_cost(slot):
    if slot['kind'] == 'own':
        return MISS_OWN
    return MISS_RIVAL if slot['required'] else 0.0


def _gap_cost(t_prev, t):
    gap = t - t_prev
    return GAP_COST * (1.0 - gap / MIN_GAP_S) if gap < MIN_GAP_S else 0.0


def _pace_cost(gap, same_team):
    lo, hi = PACE_SAME_S if same_team else PACE_CROSS_S
    outside = lo - gap if gap < lo else gap - hi if gap > hi else 0.0
    return min(PACE_CAP, PACE_COST * outside)


def _solve(dets, slots, forbid=None):
    """Minimum-cost monotone alignment; returns ``(cost, pairs)`` with ``pairs[i] = j|None``.

    A state ``(i, j, key)`` has consumed ``i`` detections and ``j`` slots. ``key`` is
    ``(last, team, adjacent)``: ``adjacent`` is True when slot ``j - 1`` was just matched
    (then ``team`` is its team and the next match pays the pace cost), and ``last`` is the
    index of the last matched detection while it still matters for the next detection (the
    pace horizon when adjacent, else ``MIN_GAP_S``), ``FAR`` past the pace horizon, or None.
    ``forbid`` excludes one ``(detection, slot)`` pair (used for the confidence margin).
    """
    n, m = len(dets), len(slots)
    times = [d['t'] for d in dets]
    skip = [_skip_cost(s) for s in slots]
    teams = [_slot_team(s) for s in slots]
    match = [[_match_cost(d, s) for s in slots] for d in dets]
    drop = [_drop_cost(d) for d in dets]
    horizon = max(PACE_SAME_S[1], PACE_CROSS_S[1]) + PACE_CAP / PACE_COST

    def carry(key, i):
        # Forget what no longer matters for detection ``i`` (the next to place).
        last, team, adjacent = key
        if last is None or last == FAR or i >= n:
            return (None if i >= n else last, team, adjacent)
        gap = times[i] - times[last]
        if adjacent:
            return (last if gap < horizon else FAR, team, True)
        return (last if gap < MIN_GAP_S else None, None, False)

    states = [[{} for _ in range(m + 1)] for _ in range(n + 1)]
    states[0][0][(None, None, False)] = (0.0, None)

    def relax(i, j, key, cost, back):
        best = states[i][j].get(key)
        if best is None or cost < best[0] - 1e-12:
            states[i][j][key] = (cost, back)

    for i in range(n + 1):
        for j in range(m + 1):
            for key, (cost, _) in list(states[i][j].items()):
                last, team, adjacent = key
                if j < m:
                    relax(i, j + 1, carry((last, None, False), i), cost + skip[j], (i, j, key))
                if i < n:
                    relax(i + 1, j, carry(key, i + 1), cost + drop[i], (i, j, key))
                if i < n and j < m and forbid != (i, j) and match[i][j] < math.inf:
                    step = match[i][j]
                    if adjacent:
                        if last == FAR:
                            step += PACE_CAP
                        elif last is not None:
                            gap = times[i] - times[last]
                            step += _pace_cost(gap, team == teams[j])
                    elif last is not None:
                        step += _gap_cost(times[last], times[i])
                    nxt = carry((i, teams[j], True), i + 1)
                    relax(i + 1, j + 1, nxt, cost + step, (i, j, key))
    final = states[n][m]
    if not final:
        return math.inf, [None] * n
    key = min(final, key=lambda k: final[k][0])
    cost = final[key][0]
    pairs = [None] * n
    i, j = n, m
    back = final[key][1]
    while back is not None:
        pi, pj, pkey = back
        if pi + 1 == i and pj + 1 == j:
            pairs[pi] = pj
        i, j, key = pi, pj, pkey
        back = states[i][j][key][1]
    return cost, pairs


def align_rally(contacts, tokens, outcomes, timestamps, window=None):
    """Align one rally's detector contacts with its logged tokens and outcome.

    Args:
        contacts (list[dict]): Detector contacts with ``t`` on the log time base, ``team``,
            ``contact_confidence``, ``jersey``, ``candidates``, ``id`` and ``source``.
        tokens (list[str]): The rally's play tokens (``replay`` ``source.rallies[i].tokens``).
        outcomes (list[dict]): Its outcome tokens (``{'result', 'cause'}``).
        timestamps (list[dict]): Its ``@t:`` stamps (``{'start', 'end'}``).
        window (list[float] | None): Override the ``[lo, hi]`` window (default: from the
            ``@t:`` stamps; every contact when there is no stamp).

    Returns:
        dict: ``window``; ``contacts`` (the matched detections, time-sorted, each with
            ``t``, ``contact_id``, ``team`` from the alignment, ``token_index``/``token``/
            ``jersey`` for own contacts, ``detector_team``, ``detector_jersey``,
            ``contact_confidence``, ``cost_margin``, ``alignment_confidence``, ``possession``
            and ``source: "log_align"``); ``tokens`` (one entry per own token, ``t`` None when
            unmatched); ``dropped`` (contact ids and reasons); and the total ``cost``.
    """
    if window is None:
        window = rally_window(timestamps)
    ordered = sorted(contacts, key=lambda c: (c['t'], c.get('id') or 0))
    inside, dropped = [], []
    for c in ordered:
        if window is not None and not window[0] <= c['t'] <= window[1]:
            dropped.append({'contact_id': c.get('id'), 't': c['t'], 'reason': 'outside_window'})
        else:
            inside.append(c)
    slots = expected_slots(tokens, outcomes)
    cost, pairs = _solve(inside, slots)
    aligned = []
    by_token = {}
    for i, j in enumerate(pairs):
        det = inside[i]
        if j is None:
            dropped.append({'contact_id': det.get('id'), 't': det['t'], 'reason': 'unaligned'})
            continue
        alt_cost, _ = _solve(inside, slots, forbid=(i, j))
        margin = None if math.isinf(alt_cost) else round(max(0.0, alt_cost - cost), 3)
        slot = slots[j]
        own = slot['kind'] == 'own'
        item = {
            't': det['t'],
            'contact_id': det.get('id'),
            'team': _slot_team(slot),
            'token_index': slot['token_index'] if own else None,
            'token': slot['token'] if own else None,
            'jersey': slot['jersey'] if own else None,
            'detector_team': det.get('team'),
            'detector_jersey': det.get('jersey'),
            'candidates': det.get('candidates') or [],
            'contact_confidence': det.get('contact_confidence'),
            'cost_margin': margin,
            'alignment_confidence': 1.0 if margin is None else round(1.0 - math.exp(-margin), 3),
            'possession': slot['group'],
            'source': ALIGNER_NAME,
        }
        aligned.append(item)
        if own:
            by_token[slot['token_index']] = item
    token_rows = []
    for index, token in enumerate(tokens):
        item = by_token.get(index)
        token_rows.append(
            {
                'token_index': index,
                'token': token,
                't': item['t'] if item else None,
                'contact_id': item['contact_id'] if item else None,
                'alignment_confidence': item['alignment_confidence'] if item else None,
            }
        )
    dropped.sort(key=lambda d: d['t'])
    return {
        'window': window,
        'contacts': aligned,
        'tokens': token_rows,
        'dropped': dropped,
        'cost': round(cost, 3) if math.isfinite(cost) else None,
    }
