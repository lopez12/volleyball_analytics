"""Serving team, rotation and on-court players per rally, derived from a human match log.

The match log only records our own touches, but that is enough to recover the rotation:
our first touch tells who served (``nS`` = we served with ``n``, ``R`` = they served, a
touchless ``@won:se`` = they served and faulted), the serve always goes to the previous
rally's winner, and we rotate once on every side-out (a rally they served and we won).
When the previous rally cannot tell (e.g. a set's first rally), any first touch other than
a serve also means they served.

With the set's starting lineup ``L`` (court positions 1..6 at 0-0, from the manifest), after
``r`` rotations court position ``p`` holds ``L[(p - 1 + r) % 6]`` and ``L[r % 6]`` serves.
When the recording starts mid-set (``@start:``) the rotations already played are unknown,
so the offset ``r0`` is voted from the servers we see. Without a lineup, the serve order
itself gives the relative order (``inferred`` lineup, rotation 0 = the recording start).
"""

from collections import Counter

from analytics import _RE_ANY, parse_log
from video_ai.common import WARN
from video_ai.manifest import COURT_POSITIONS, get_set

SLOTS = len(COURT_POSITIONS)


def _first_touch(tokens):
    m = _RE_ANY.match(tokens[0]) if tokens else None
    return (m.group(1) or None, m.group(2)) if m else (None, None)


def serving_from_tokens(tokens, outcome):
    """Return ``(serving, server)`` read from a rally's own touches.

    ``serving`` is 'own', 'opponent' or None (cannot tell); ``server`` is our server's
    jersey when we served with a numbered token.
    """
    if not tokens:
        if outcome == {'result': 'won', 'cause': 'se'}:
            return 'opponent', None
        return None, None
    jersey, action = _first_touch(tokens)
    if action == 'S':
        return 'own', jersey
    if action == 'R':
        return 'opponent', None
    return None, None


def _lineup_list(start_lineup):
    if not isinstance(start_lineup, dict):
        return None
    return [start_lineup.get(p) for p in COURT_POSITIONS]


def analyze_set(
    source_rallies,
    start_score=(0, 0),
    start_lineup=None,
    set_number=1,
    first_serving=None,
    start_rotation=None,
):
    """Resolve serving team, server, rotation and on-court players for every rally of a set.

    Works on full logs and on segmentation-only pass-1 logs (``@t:`` + outcomes, no play
    tokens). On pass-1 logs, rally 1 uses ``@won:se`` or optional ``first_serving``, and a
    late start uses optional ``start_rotation`` (an ``r0`` override: side-outs since
    ``start_lineup`` at the first recorded rally). Token votes still win when serves exist.

    Args:
        source_rallies (list[dict]): ``replay_set['source']['rallies']`` from ``parse_log``
            (``tokens``, ``outcomes``, ``timestamps``).
        start_score (tuple[int, int]): Score when the recording starts (``@start:``).
        start_lineup (dict | None): Court position ('1'..'6') -> jersey at 0-0 (or at
            recording start when ``start_rotation`` is 0).
        set_number (int): For messages only.
        first_serving (str | None): Optional ``'own'`` or ``'opponent'`` for rally 1 when
            tokens do not identify the first server.
        start_rotation (int | None): Optional ``r0`` override (0..5) when no serve tokens
            are available to vote for the starting rotation.

    Returns:
        dict: ``{'set', 'lineup', 'lineup_source', 'r0', 'votes', 'substitutions',
            'segmentation_only', 'rotation_status', 'rallies', 'issues'}``.
    """
    issues = []
    where = f'set {set_number}'
    segmentation_only = bool(source_rallies) and all(not r['tokens'] for r in source_rallies)
    rows = []
    previous = None
    side_outs = 0
    for number, rally in enumerate(source_rallies, 1):
        outcomes = rally.get('outcomes') or []
        outcome = outcomes[0] if len(outcomes) == 1 else None
        times = rally.get('timestamps') or []
        tok_serving, server = serving_from_tokens(rally['tokens'], outcome)
        rule_serving = None
        if previous is not None:
            rule_serving = 'own' if previous == 'won' else 'opponent'
        elif first_serving in ('own', 'opponent'):
            rule_serving = first_serving
        serving = tok_serving or rule_serving
        if serving is None and rally['tokens']:
            # Our serve is always logged as our first touch, so a rally that opens with any
            # other action (e.g. a set's first rally starting with a dig) was their serve.
            serving = 'opponent'
        if tok_serving and rule_serving and tok_serving != rule_serving:
            if previous is not None:
                issues.append(
                    (
                        WARN,
                        f'{where} rally {number}',
                        f'first touch says {tok_serving} served, but the previous rally was '
                        f'{previous}; check the outcome or the first token',
                    )
                )
            else:
                issues.append(
                    (
                        WARN,
                        f'{where} rally {number}',
                        f'first touch says {tok_serving} served, but manifest first_serving is '
                        f'{first_serving}',
                    )
                )
        rows.append(
            {
                'number': number,
                'start': times[0]['start'] if times else None,
                'end': times[0]['end'] if times else None,
                'tokens': list(rally['tokens']),
                'outcome': outcome,
                'serving': serving,
                'server': server,
                'side_outs': side_outs,
            }
        )
        result = outcome['result'] if outcome else None
        if serving == 'opponent' and result == 'won':
            side_outs += 1
        elif serving is None and result == 'won':
            issues.append(
                (
                    WARN,
                    f'{where} rally {number}',
                    'cannot tell who served; later rotations may be off by one',
                )
            )
        previous = result

    lineup = _lineup_list(start_lineup)
    lineup_source = 'manifest' if lineup else 'inferred'
    votes = Counter()
    if lineup:
        for row in rows:
            if row['serving'] == 'own' and row['server'] in lineup:
                votes[(lineup.index(row['server']) - row['side_outs']) % SLOTS] += 1
        r0 = votes.most_common(1)[0][0] if votes else None
        if r0 is None:
            if start_rotation is not None:
                r0 = start_rotation
            elif tuple(start_score) == (0, 0):
                r0 = 0
        elif start_rotation is not None and r0 != start_rotation:
            issues.append(
                (
                    WARN,
                    where,
                    f'serve votes give rotation r0={r0}, overriding manifest '
                    f'start_rotation={start_rotation}',
                )
            )
        if tuple(start_score) == (0, 0) and r0 not in (0, None):
            issues.append(
                (
                    WARN,
                    where,
                    f'the serve order matches the lineup rotated {r0} time(s) from 0-0; '
                    'check start_lineup',
                )
            )
    else:
        r0 = 0
        lineup = [None] * SLOTS
        for row in rows:
            if row['serving'] == 'own' and row['server']:
                slot = row['side_outs'] % SLOTS
                if lineup[slot] is None:
                    lineup[slot] = row['server']
                elif lineup[slot] != row['server']:
                    votes[slot] += 1
        if any(lineup.count(j) > 1 for j in lineup if j):
            issues.append((WARN, where, f'inferred serve order repeats a jersey: {lineup}'))

    for row in rows:
        row['rotation'] = None if r0 is None else (r0 + row['side_outs']) % SLOTS
        row['touched'] = _touched(row)
    substitutions = []
    if r0 is not None and None not in lineup:
        substitutions = _track_substitutions(rows, lineup, where, issues)
    else:
        for row in rows:
            rotation = row['rotation']
            row['positions'] = (
                None
                if rotation is None
                else {p: lineup[(int(p) - 1 + rotation) % SLOTS] for p in COURT_POSITIONS}
            )
        if r0 is None:
            issues.append((WARN, where, 'no own serve matches the lineup; rotation unknown'))
        else:
            issues.append((WARN, where, f'lineup only partly known: {lineup}'))
    if None in lineup:
        rotation_status = 'lineup_unknown'
    elif r0 is None:
        rotation_status = 'unknown_start_rotation'
    elif rows and rows[0]['serving'] is None:
        rotation_status = 'unknown_first_server'
    else:
        rotation_status = 'known'
    return {
        'set': set_number,
        'lineup': lineup,
        'lineup_source': lineup_source,
        'r0': r0,
        'votes': dict(sorted(votes.items())),
        'substitutions': substitutions,
        'segmentation_only': segmentation_only,
        'rotation_status': rotation_status,
        'rallies': rows,
        'issues': issues,
    }


def _touched(row):
    """Jerseys with a numbered token in a rally, server first, in order of first touch."""
    touched = []
    for token in row['tokens']:
        m = _RE_ANY.match(token)
        if m and m.group(1) and m.group(1) not in touched:
            touched.append(m.group(1))
    return touched


def _outgoing(rows, index, incoming, slots, partner=None):
    """Pick who ``incoming`` replaced at ``rows[index]``.

    Serve evidence wins: the first later rally that ``incoming`` serves fixes the slot (the
    slot in position 1 then). Next comes the substitution rule: a player returning to court
    replaces the one who replaced them (``partner``). Otherwise it is the on-court player
    whose next touch is the latest (or who never touches again) - the one who left.

    Returns:
        tuple[int, str]: Slot index and the evidence ('serve', 'return' or 'touches').
    """
    for k in range(index, len(rows)):
        row = rows[k]
        if row['serving'] == 'own' and row['server'] == incoming and row['rotation'] is not None:
            slot = row['rotation']
            if not any(slots[slot] in rows[m]['touched'] for m in range(index, k + 1)):
                return slot, 'serve'
            break
        if any(j not in slots and j != incoming for j in row['touched']):
            break
    others = set(rows[index]['touched'])
    replacement = (partner or {}).get(incoming)
    if replacement in slots and replacement not in others:
        return slots.index(replacement), 'return'
    best, best_next = None, -1
    for slot, jersey in enumerate(slots):
        if jersey in others:
            continue
        next_touch = next(
            (k for k in range(index + 1, len(rows)) if jersey in rows[k]['touched']),
            len(rows),
        )
        if next_touch > best_next:
            best, best_next = slot, next_touch
    return best, 'touches'


def _track_substitutions(rows, lineup, where, issues):
    """Walk the set, swapping players in and out of lineup slots as the log demands.

    A jersey touching the ball while off court must have come in for someone; see
    ``_outgoing``. Sets ``row['positions']`` on every row and returns the substitutions.
    """
    slots = list(lineup)
    substitutions = []
    partner = {}
    for index, row in enumerate(rows):
        for jersey in row['touched']:
            if jersey in slots:
                continue
            slot, evidence = _outgoing(rows, index, jersey, slots, partner)
            if slot is None:
                issues.append(
                    (WARN, f'{where} rally {row["number"]}', f'cannot place #{jersey} on court')
                )
                continue
            substitutions.append(
                {
                    'rally': row['number'],
                    'in': jersey,
                    'out': slots[slot],
                    'evidence': evidence,
                }
            )
            if slots[slot] is not None:
                partner[slots[slot]] = jersey
                partner[jersey] = slots[slot]
            slots[slot] = jersey
        rotation = row['rotation']
        row['positions'] = {p: slots[(int(p) - 1 + rotation) % SLOTS] for p in COURT_POSITIONS}
        if row['serving'] == 'own' and row['server'] and row['positions']['1'] != row['server']:
            issues.append(
                (
                    WARN,
                    f'{where} rally {row["number"]}',
                    f'#{row["server"]} served but rotation {rotation} puts '
                    f'#{row["positions"]["1"]} in position 1 (missed side-out or log error?)',
                )
            )
    return substitutions


def analyze_match(log_text, manifest=None):
    """Run ``analyze_set`` on every set of a match log (lineups from the manifest, if any)."""
    sets = []
    for replay_set in parse_log(log_text)['replay']['sets']:
        number = replay_set['number']
        entry = get_set(manifest, number) if manifest else None
        sets.append(
            analyze_set(
                replay_set['source']['rallies'],
                replay_set['start_score'],
                entry.get('start_lineup') if entry else None,
                number,
                first_serving=entry.get('first_serving') if entry else None,
                start_rotation=entry.get('start_rotation') if entry else None,
            )
        )
    return sets
