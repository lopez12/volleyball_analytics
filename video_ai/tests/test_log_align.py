"""Tests for log-guided contact alignment (video_ai/log_align.py, #72). Synthetic data only."""

import pytest

from video_ai.log_align import (
    POST_S,
    PRE_ROLL_S,
    align_rally,
    expected_slots,
    possessions,
    rally_window,
)


def _c(cid, t, team, conf=0.9, jersey=None, source='model'):
    return {
        'id': cid,
        't': t,
        'team': team,
        'jersey': jersey,
        'contact_confidence': conf,
        'source': source,
    }


def _won(cause=None):
    return [{'result': 'won', 'cause': cause}]


def _lost():
    return [{'result': 'lost', 'cause': None}]


def _shape(slots):
    """Compact slot string: own tokens by action letter, ``R`` required / ``r`` optional rival."""
    out = []
    for s in slots:
        if s['kind'] == 'own':
            out.append(s['action'])
        else:
            out.append('R' if s['required'] else 'r')
    return ''.join(out)


def test_possessions_split_on_attack_third_touch_and_block():
    assert possessions(['5S+', '12D#', '2E#', '8A+', '12D#', '2E+', '8A+']) == [
        [0],
        [1, 2, 3],
        [4, 5, 6],
    ]
    assert possessions(['13R+', '12E#', '7A!']) == [[0, 1, 2]]
    # A block does not count as a touch: up to three more in the same possession.
    assert possessions(['22B-', '12D!', '2E+', '8A#']) == [[0, 1, 2, 3]]
    # A third touch closes the possession even without an attack.
    assert possessions(['2R!', '12E!', '8E!', '5D+']) == [[0, 1, 2], [3]]
    assert possessions([]) == []


@pytest.mark.parametrize(
    'tokens, outcomes, shape',
    [
        # We serve and win with an ace: nothing required from the rival afterwards.
        (['2S#'], _won(), 'Srr'),
        # Rival serve first; we lose on our own error: at most one more rival touch.
        (['22R!', '2E+', '8A-'], _lost(), 'RREAr'),
        # Won on a rival error: the rival still played the ball (1 required + 2 optional).
        (['13R+', '12E#', '7A!'], _won('re'), 'RREARrr'),
        # Our serve, then one rally exchange (1 required + 2 optional rival touches).
        (['5S+', '12D#', '2E#', '8A#'], _won(), 'SRrrDEArr'),
        # Rival serve fault: exactly one rival contact, no own touch.
        ([], _won('se'), 'R'),
    ],
)
def test_expected_slots_shapes(tokens, outcomes, shape):
    assert _shape(expected_slots(tokens, outcomes)) == shape


def test_rally_window_uses_pre_roll_and_post():
    assert rally_window([{'start': 10.0, 'end': 20.0}]) == [10.0 - PRE_ROLL_S, 20.0 + POST_S]
    assert rally_window([]) is None


def test_align_relabels_teams_and_drops_out_of_window():
    # 22R! 2E+ 8A- @lost @t:30-34: rival serve, our three touches, nothing after.
    contacts = [
        _c(1, 20.0, 'own'),  # before the window (30 - 6)
        _c(2, 29.0, 'unknown'),  # the rival serve
        _c(3, 30.5, 'own', jersey='22'),
        _c(4, 31.7, 'opponent'),  # labelled rival, but it is our set
        _c(5, 33.0, 'own', jersey='8'),
        _c(6, 40.0, 'opponent'),  # after the window
    ]
    out = align_rally(contacts, ['22R!', '2E+', '8A-'], _lost(), [{'start': 30.0, 'end': 34.0}])
    by_id = {c['contact_id']: c for c in out['contacts']}
    assert by_id[2]['team'] == 'opponent'
    assert by_id[4]['team'] == 'own' and by_id[4]['token'] == '2E+'
    assert by_id[4]['detector_team'] == 'opponent'
    assert [(t['token'], t['contact_id']) for t in out['tokens']] == [
        ('22R!', 3),
        ('2E+', 4),
        ('8A-', 5),
    ]
    dropped = {d['contact_id']: d['reason'] for d in out['dropped']}
    assert dropped == {1: 'outside_window', 6: 'outside_window'}
    assert all(c['source'] == 'log_align' for c in out['contacts'])
    assert all(0.0 <= c['alignment_confidence'] <= 1.0 for c in out['contacts'])
    assert out['window'] == [24.0, 34.3]


def test_missed_token_is_listed_without_time():
    # Only the attack is detected; reception and set are listed with no time.
    contacts = [_c(1, 28.5, 'opponent'), _c(2, 33.0, 'own', jersey='8')]
    out = align_rally(contacts, ['22R!', '2E+', '8A-'], _lost(), [{'start': 30.0, 'end': 34.0}])
    tokens = {t['token']: t for t in out['tokens']}
    assert tokens['8A-']['contact_id'] == 2
    assert tokens['22R!']['t'] is None and tokens['22R!']['contact_id'] is None
    assert tokens['2E+']['t'] is None
    assert len(out['tokens']) == 3


def test_near_duplicate_is_dropped_not_matched():
    # Two detections 0.1 s apart for the same serve: one token, the other is dropped.
    contacts = [_c(1, 10.0, 'own', conf=0.9), _c(2, 10.1, 'own', conf=0.3)]
    out = align_rally(contacts, ['2S#'], _won(), [{'start': 10.0, 'end': 12.0}])
    assert [(t['token'], t['contact_id']) for t in out['tokens']] == [('2S#', 1)]
    assert [d['contact_id'] for d in out['dropped']] == [2]
    assert out['dropped'][0]['reason'] == 'unaligned'


def test_human_contacts_keep_their_team():
    # A human-corrected rival contact is never relabelled as one of our tokens.
    contacts = [_c(1, 10.0, 'opponent', source='human')]
    out = align_rally(contacts, ['2S#'], _won(), [{'start': 10.0, 'end': 12.0}])
    assert out['tokens'][0]['contact_id'] is None
    assert [(c['contact_id'], c['team']) for c in out['contacts']] == [(1, 'opponent')]


def test_serve_fault_rally_keeps_one_rival_contact():
    contacts = [_c(1, 5.2, 'opponent'), _c(2, 5.8, 'own', conf=0.2)]
    out = align_rally(contacts, [], _won('se'), [{'start': 5.0, 'end': 6.0}])
    assert out['tokens'] == []
    assert [(c['contact_id'], c['team']) for c in out['contacts']] == [(1, 'opponent')]
    assert [d['contact_id'] for d in out['dropped']] == [2]


def test_no_window_keeps_every_contact_in_play():
    contacts = [_c(1, 100.0, 'own', jersey='2')]
    out = align_rally(contacts, ['2S#'], _won(), [])
    assert out['window'] is None
    assert out['tokens'][0]['contact_id'] == 1


def test_confident_alignment_has_higher_margin_than_ambiguous():
    clear = align_rally([_c(1, 10.0, 'own')], ['2S#'], _won(), [{'start': 10.0, 'end': 12.0}])
    # Two equally plausible serve candidates: the margin between them is small.
    ambiguous = align_rally(
        [_c(1, 10.0, 'own'), _c(2, 10.6, 'own')], ['2S#'], _won(), [{'start': 10.0, 'end': 12.0}]
    )
    best = lambda out: max(c['cost_margin'] for c in out['contacts'] if c['team'] == 'own')  # noqa: E731
    assert best(clear) > best(ambiguous)
