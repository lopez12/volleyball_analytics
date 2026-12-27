"""Tests for log-guided contact alignment (video_ai/log_align.py, #72). Synthetic data only."""

import pytest

from video_ai.log_align import (
    POST_S,
    PRE_ROLL_S,
    SERVE_PRE_ROLL_S,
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
    # A block is a possession of its own: the ball may go back to the rival before our dig.
    assert possessions(['22B-', '12D!', '2E+', '8A#']) == [[0], [1, 2, 3]]
    assert possessions(['22B-', '12R!']) == [[0], [1]]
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
    # A point stamp has no end: the window is open above, so later contacts are kept.
    assert rally_window([{'start': 120.0, 'end': None}]) == [120.0 - PRE_ROLL_S, None]
    # An inverted stamp never gives an empty window.
    lo, hi = rally_window([{'start': 20.0, 'end': 10.0}])
    assert lo < 20.0 < hi


def test_point_stamp_keeps_late_contacts():
    contacts = [_c(1, 120.5, 'own', jersey='2'), _c(2, 125.0, 'opponent')]
    out = align_rally(contacts, ['2S+'], _lost(), [{'start': 120.0, 'end': None}])
    assert out['window'] == [120.0 - SERVE_PRE_ROLL_S, None]
    assert all(d['reason'] != 'outside_window' for d in out['dropped'])


def test_late_serve_can_use_extended_window_without_shifting_later_slots():
    contacts = [
        _c(1, 3.733, 'own', jersey='12'),
        _c(2, 3.9, 'opponent'),
        _c(3, 4.2, 'opponent'),
        _c(4, 5.5, 'own', jersey='2'),
    ]
    out = align_rally(
        contacts,
        ['12S+', '2A#'],
        _won(),
        [{'start': 10.0, 'end': 15.0}],
    )
    by_id = {c['contact_id']: c for c in out['contacts']}
    assert out['window'] == [round(10.0 - SERVE_PRE_ROLL_S, 3), 15.0 + POST_S]
    assert by_id[1]['token_index'] == 0
    assert by_id[3]['token'] is None
    assert by_id[4]['token_index'] == 1
    assert {d['contact_id']: d['reason'] for d in out['dropped']}[2] == 'unaligned'


def test_non_serve_first_token_keeps_standard_pre_roll():
    contacts = [_c(1, 3.733, 'opponent'), _c(2, 4.2, 'own', jersey='22')]
    out = align_rally(
        contacts,
        ['22R!', '2E+'],
        _won(),
        [{'start': 10.0, 'end': 15.0}],
    )
    assert out['window'] == [10.0 - PRE_ROLL_S, 15.0 + POST_S]
    assert {d['contact_id']: d['reason'] for d in out['dropped']}[1] == 'outside_window'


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


def test_far_gap_with_skipped_slot_keeps_every_token():
    # Regression (review of #101): matches >= 2.9 s apart with a skipped rival slot between
    # them used to compare against the rally's last detection and dropped the serve.
    contacts = [_c('c1', 10.0, 'own', jersey='5'), _c('c2', 15.0, 'own', jersey='12')]
    contacts.append(_c('c3', 25.0, 'own', jersey='8'))
    out = align_rally(contacts, ['5S+', '12D#', '8A#'], _won(), [])
    assert [(t['token'], t['contact_id']) for t in out['tokens']] == [
        ('5S+', 'c1'),
        ('12D#', 'c2'),
        ('8A#', 'c3'),
    ]
    assert out['dropped'] == []
    assert all(c['cost_margin'] > 0 for c in out['contacts'])


def test_skipping_optional_rival_slot_does_not_dodge_pace():
    # After an ace, an out-of-pace rival detection 2.8 s later must not slide into the 2nd
    # optional slot for free: it is dropped.
    contacts = [_c(1, 10.0, 'own', jersey='2'), _c(2, 12.8, 'opponent')]
    out = align_rally(contacts, ['2S#'], _won(), [])
    assert [c['contact_id'] for c in out['contacts']] == [1]
    assert [(d['contact_id'], d['reason']) for d in out['dropped']] == [(2, 'unaligned')]


def test_rival_margin_is_not_zero_between_sibling_slots():
    contacts = [
        _c(1, 10.0, 'own', jersey='5'),
        _c(2, 11.2, 'opponent'),
        _c(3, 12.6, 'opponent'),
        _c(4, 14.0, 'own', jersey='12'),
        _c(5, 15.5, 'own', jersey='2'),
        _c(6, 17.0, 'own', jersey='8'),
    ]
    out = align_rally(contacts, ['5S+', '12D#', '2E#', '8A#'], _won(), [])
    rivals = [c for c in out['contacts'] if c['team'] == 'opponent']
    assert [c['contact_id'] for c in rivals] == [2, 3]
    assert all(c['cost_margin'] > 0 and c['alignment_confidence'] > 0 for c in rivals)


def test_block_then_dig_allows_rival_touch_and_fast_pace():
    # Rival attack -> our block 0.1 s later -> the ball goes back, rival touches it -> our dig.
    contacts = [
        _c(1, 20.0, 'opponent'),
        _c(2, 20.1, 'own', jersey='22'),
        _c(3, 21.0, 'opponent'),
        _c(4, 22.4, 'own', jersey='12'),
    ]
    out = align_rally(contacts, ['22B+', '12D+'], _lost(), [])
    assert [(t['token'], t['contact_id']) for t in out['tokens']] == [('22B+', 2), ('12D+', 4)]
    assert [(c['contact_id'], c['team']) for c in out['contacts']][:3] == [
        (1, 'opponent'),
        (2, 'own'),
        (3, 'opponent'),
    ]


def test_unlogged_rally_aligns_nothing():
    out = align_rally([_c(1, 5.0, 'own')], [], [], [{'start': 5.0, 'end': 9.0}])
    assert expected_slots([], []) == []
    assert out['contacts'] == [] and out['cost'] is None
    assert [d['reason'] for d in out['dropped']] == ['no_log']


def test_aligned_item_keeps_detector_source_and_copies_candidates():
    cand = [{'jersey': '2', 'score': 0.8}]
    contact = {**_c(1, 10.0, 'own', jersey='2'), 'candidates': cand}
    item = align_rally([contact], ['2S#'], _won(), [])['contacts'][0]
    assert item['detector_source'] == 'model' and item['source'] == 'log_align'
    assert item['candidates'] == cand and item['candidates'] is not cand
    item['candidates'][0]['score'] = 0.0
    assert cand[0]['score'] == 0.8
