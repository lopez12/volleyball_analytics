"""Phase 1 decoder pieces on synthetic inputs: jersey evidence, identity, serve, grammar."""

import math

import pytest

from video_ai.phase1 import (
    base_likelihood,
    base_spots,
    commit_identity,
    decode_sequence,
    find_serve,
    identify,
    jersey_votes,
    params_with,
    pin_identities,
    track_reads,
)
from video_ai.pipeline import assisted_priors, set_roles

P = params_with()
ON_COURT = ['2', '5', '7', '11', '12', '13']


def _read(f, k, g, scores, other=None, ratio=0.2):
    return {'f': f, 'k': k, 'g': g, 'r': ratio, 's': scores, 'o': other}


def test_track_reads_keeps_digit_reads_and_spreads_mass_to_other_numbers():
    frames = [{'f': 30, 'tid': [4, 9]}, {'f': 33, 'tid': [4]}]
    reads = [
        _read(30, 0, '13', {'13': -0.1, '11': -3.0}),
        _read(30, 1, 'A', {'13': -0.1, '11': -3.0}),
        _read(33, 0, '4', {'13': -2.0, '11': -2.0}, other=-0.5),
        _read(33, 0, '1', {'13': -9.0, '11': -9.5}),
        _read(30, 5, '13', {'13': -0.1, '11': -3.0}),
    ]
    per_track = track_reads(frames, reads, 30.0, P)
    assert list(per_track) == [4]
    (t1, first, w1), (t2, second, w2) = per_track[4]
    assert (t1, t2, w1, w2) == pytest.approx((1.0, 1.1, 1.0, 1.0))
    assert first['13'] > 0.9
    norm = 2 * math.exp(-2.0) + math.exp(-0.5)
    assert second['13'] == pytest.approx(math.exp(-2.0) / norm)


def _name_read(letters, scores, empty, other):
    return {'f': 30, 'k': 0, 'ng': letters, 'n': scores, 'ne': empty, 'no': other}


def test_track_reads_weighs_name_reads_and_skips_blank_or_ambiguous_bands():
    frames = [{'f': 30, 'tid': [4]}]
    reads = [
        _name_read('AYU', {'13': [-6.0, -0.5, 0], '2': [-12.0, -9.0, 2]}, -16.0, -0.4),
        _name_read('AY', {'13': [-9.0, -9.0, 0], '2': [-9.5, -9.5, 1]}, -0.5, -3.0),
        _name_read('SA', {'13': [-1.0, -1.0, 0], '2': [-1.0, -1.0, 0]}, -20.0, -0.5),
        _name_read('GIO', {'13': [-9.0, -9.5, 2], '2': [-9.0, -9.0, 2]}, -15.0, -1.0),
    ]
    entries = track_reads(frames, reads, 30.0, params_with({'name_weight': 0.5}))[4]
    assert [w for _, _, w in entries] == [0.5, 0.5]
    (_, sayu, _), (_, other_text, _) = entries
    assert sayu['13'] > 0.99
    assert sum(other_text.values()) < 0.01
    assert track_reads(frames, reads, 30.0, params_with({'name_weight': 0.0})) == {}


def test_jersey_votes_pool_reads_near_the_touch_with_prior_pseudo_reads():
    entries = [(1.0, {'13': 0.9, '11': 0.1}), (1.2, {'13': 0.7}), (9.0, {'11': 1.0})]
    params = params_with({'ocr_min_reads': 2, 'ocr_prior_reads': 3, 'ocr_window_s': 1.0})
    votes = jersey_votes(entries, 1.1, params)
    assert votes == pytest.approx({'13': 1.6 / 5, '11': 0.1 / 5})
    assert jersey_votes(entries, 1.1, params_with({'ocr_min_reads': 3})) is None
    assert jersey_votes(None, 1.1, params) is None


def test_jersey_votes_count_reads_by_weight():
    entries = [(1.0, {'13': 1.0}, 1.0), (1.1, {'13': 0.8}, 0.5), (1.2, {'2': 1.0}, 0.5)]
    params = params_with({'ocr_min_reads': 2, 'ocr_prior_reads': 2, 'ocr_window_s': 1.0})
    assert jersey_votes(entries, 1.1, params) == pytest.approx({'13': 1.4 / 4, '2': 0.5 / 4})
    assert jersey_votes(entries[1:], 1.1, params) is None


def test_confident_read_pins_a_jersey_and_unseats_the_formation_guess():
    identity = {1: ('5', 0.7), 2: ('7', 0.6)}
    pinned = pin_identities(identity, {2: {'5': 0.8, '7': 0.1}}, {'5', '7'}, P)
    assert pinned == {2: ('5', 0.8)}
    assert pin_identities(identity, {2: {'5': 0.8}}, {'7'}, P) == identity
    assert pin_identities(identity, {2: {'5': 0.4}}, {'5', '7'}, P) == identity


def test_identify_uses_role_priors_and_lets_consistent_reads_overrule_carried_identity():
    second_touch = {'touch_index': 2}
    ranked = identify(second_touch, None, ON_COURT, ['2', '13', '7'], '12', P)
    assert ranked[0][0] == '12'
    ranked = identify({'touch_index': 1}, ('12', 0.9), ON_COURT, [], '12', P, {'7': 0.8})
    assert ranked[0][0] == '7'


ROLES = {'2': 'OH', '5': 'OH', '7': 'OPP', '12': 'S', '13': 'MB', '22': 'MB'}
LINEUP = {'1': '13', '2': '2', '3': '7', '4': '22', '5': '5', '6': '12'}


@pytest.mark.parametrize(
    ('where', 'expected'),
    [((1.5, 7.0), '2'), ((1.5, 2.5), '5'), ((4.5, 7.5), '22'), ((7.5, 2.0), '12')],
)
def test_base_lanes_favour_the_player_whose_role_and_row_fit_the_touch(where, expected):
    on_court = sorted(LINEUP.values())
    base = base_likelihood(where, base_spots(LINEUP, ROLES), on_court, P)
    assert max(base, key=base.get) == expected
    assert min(base.values()) >= 1.0 - P['base_weight']
    ranked = identify({'touch_index': 1}, None, on_court, [], '12', P, None, base)
    assert ranked[0][0] == expected


def test_base_lanes_are_off_without_weight_position_or_roles():
    spots = base_spots(LINEUP, ROLES)
    on_court = sorted(LINEUP.values())
    assert base_likelihood((1.5, 7.0), spots, on_court, params_with({'base_weight': 0})) is None
    assert base_likelihood(None, spots, on_court, P) is None
    assert base_spots(LINEUP, {}) == {}


def test_set_roles_reads_role_overrides_per_set():
    log = '3S+ @won\n@set: 25-20\n---\n@role: 2=S, 12=MB\n3S- @lost\n@set: 20-25\n'
    assert set_roles(log) == {1: {}, 2: {'2': 'S', '12': 'MB'}}


@pytest.mark.parametrize(
    ('ranked', 'unread', 'expected'),
    [
        ([('7', 0.8)], False, ('7', 0.8, [])),
        ([('7', 0.8)], True, ('7', 0.55, ['occluded_number'])),
        ([('7', 0.4)], False, (None, None, ['low_id_confidence'])),
        ([], True, (None, None, ['occluded_number', 'low_id_confidence'])),
    ],
)
def test_commit_identity_caps_and_flags_touches_without_a_read(ranked, unread, expected):
    assert commit_identity(ranked, unread, P) == expected


def test_params_with_rejects_unknown_keys_and_keeps_tuples():
    with pytest.raises(ValueError, match='unknown decoder parameter'):
        params_with({'ocr_temperature': 0.3})
    assert params_with({'serve_reply_s': [0.5, 2.0]})['serve_reply_s'] == (0.5, 2.0)


def _cand(t, side, score=1.0, serve_like=False, tid=0, team=None):
    return {
        't': t,
        'side': side,
        'score': score,
        'serve_like': serve_like,
        'tid': tid,
        'team': team or ('own' if side == 'near' else 'opponent'),
    }


def test_find_serve_skips_pre_serve_bounces_and_takes_the_touch_that_gets_a_reply():
    bounces = [_cand(t, 'near', serve_like=True) for t in (1.0, 2.0, 4.0)]
    reply = _cand(5.5, 'far')
    assert find_serve([*bounces, reply], 'near', 5.0, P)['t'] == 4.0
    assert find_serve(bounces, 'near', 5.0, P)['t'] == 4.0
    assert find_serve(bounces, 'far', 5.0, P) is None


def test_decode_sequence_keeps_three_touches_per_side_and_ends_after_a_long_silence():
    serve = _cand(0.0, 'near', serve_like=True, tid=1)
    items = [
        _cand(1.5, 'far', tid=10),
        _cand(2.5, 'far', tid=11),
        _cand(3.5, 'far', tid=12),
        _cand(4.5, 'far', score=0.9, tid=13),
        _cand(10.0, 'near', tid=2),
    ]
    path = decode_sequence(items, serve, P)
    assert [(c['t'], c['touch_index']) for c in path] == [(0.0, 1), (1.5, 1), (2.5, 2), (3.5, 3)]


def test_assisted_priors_take_the_server_from_the_previous_outcome():
    positions = {'1': '13', '2': '2'}
    rows = [
        {'serving': 'opponent', 'positions': positions, 'outcome': {'result': 'won'}},
        {'serving': 'opponent', 'positions': positions, 'outcome': None},
    ]
    assert assisted_priors(rows, 2) == {'serving': 'own', 'server': '13', 'positions': positions}
    first = assisted_priors(rows, 1)
    assert first['serving'] == 'opponent' and first['server'] is None
