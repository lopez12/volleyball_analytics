"""Phase 1 decoder pieces on synthetic inputs: jersey evidence, identity, serve, grammar."""

import math

import pytest

from video_ai.court import Court
from video_ai.phase1 import (
    base_likelihood,
    base_spots,
    build_candidates,
    commit_identity,
    decode_rally,
    decode_sequence,
    find_serve,
    formation_players,
    ground_all,
    identify,
    in_play_area,
    jersey_votes,
    params_with,
    pin_identities,
    track_reads,
)
from video_ai.pipeline import assisted_priors, set_roles
from video_ai.tracking import track_players

P = params_with()
ON_COURT = ['2', '5', '7', '11', '12', '13']
# Synthetic 1280x720 view from behind the near end line.
CALIBRATION = {
    'image_size': [1280, 720],
    'points': [
        {'court': [0, 0], 'image': [300, 600]},
        {'court': [9, 0], 'image': [980, 600]},
        {'court': [9, 18], 'image': [800, 220]},
        {'court': [0, 18], 'image': [480, 220]},
    ],
}
COURT = Court(CALIBRATION)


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
        _cand(4.5, 'far', score=0.65, tid=13),
        _cand(10.0, 'near', tid=2),
    ]
    path = decode_sequence(items, serve, P)
    assert [(c['t'], c['touch_index']) for c in path] == [(0.0, 1), (1.5, 1), (2.5, 2), (3.5, 3)]
    assert path[0]['is_serve'] and not any(c.get('is_serve') for c in path[1:])


def test_decode_sequence_allows_strong_fourth_touch_and_bridges_missed_rival():
    serve = _cand(0.0, 'near', serve_like=True, tid=1)
    items = [
        _cand(1.5, 'far', tid=10),
        _cand(2.5, 'far', tid=11),
        _cand(3.5, 'far', tid=12),
        _cand(4.5, 'far', score=0.9, tid=13),
        _cand(6.0, 'near', score=0.8, tid=2),
    ]
    path = decode_sequence(items, serve, P)
    assert [(c['t'], c['touch_index']) for c in path] == [
        (0.0, 1),
        (1.5, 1),
        (2.5, 2),
        (3.5, 3),
        (4.5, 4),
        (6.0, 1),
    ]


def test_decode_sequence_without_a_serve_keeps_no_weak_touches():
    weak = [_cand(1.0, 'near', score=0.3, tid=1), _cand(2.0, 'far', score=0.3, tid=2)]
    assert decode_sequence(weak, None, P) == []


def test_find_serve_judges_serve_like_touches_by_their_raw_touch_score():
    serve = dict(_cand(1.0, 'near', score=0.1, serve_like=True), touch=0.9)
    assert find_serve([serve], 'near', 1.2, P) is serve


def _box(x, y, height, touch=0.05):
    u, v = COURT.image_point(x, y)
    return [u - 0.2 * height, v - height, u + 0.2 * height, v, 0.9, touch]


def _scene(people, seconds=4.0, fps=30.0, step=3):
    """Detections for static people ``(x, y, height_px, touch_times)`` (touch 0.9 at ±0.1 s)."""
    frames = []
    for f in range(0, int(seconds * fps), step):
        t = f / fps
        boxes = []
        for x, y, height, touches in people:
            touch = 0.9 if any(abs(t - tt) <= 0.1 + 1e-9 for tt in touches) else 0.05
            boxes.append(_box(x, y, height, touch))
        frames.append({'f': f, 'p': boxes})
    return {'fps': fps, 'frame_step': step, 'image_size': [1280, 720], 'frames': frames}


def test_decode_rally_names_our_server_from_the_rotation_without_an_occlusion_flag():
    detections = _scene([(4.5, -0.5, 160, [1.0]), (4.5, 14.0, 70, [2.5])])
    rally = {'start': 1.2, 'end': 3.5, 'run_window': [0.0, 4.0]}
    positions = dict(zip('123456', ON_COURT[::-1], strict=True))
    row = {'serving': 'own', 'server': '13', 'positions': positions}
    contacts = decode_rally(detections, COURT, rally, row, 'near', {}, None, P)['contacts']
    serve = contacts[0]
    assert (serve['team'], serve['jersey']) == ('own', '13')
    assert serve['id_confidence'] == P['server_id_confidence']
    assert 'occluded_number' not in serve['review_reasons']
    assert contacts[1]['team'] == 'opponent'


def test_serve_like_touches_keep_the_ball_size_check_in_their_score():
    detections = _scene([(4.5, -0.5, 160, [1.0])])
    frames = detections['frames']
    for record in frames:  # a ball far too small for the server's distance
        record['b'] = [640, 300, 0.9, 2.0]
    scene = build_candidates(frames, 30.0, 3, COURT, 720, 'near', P)
    (cand,) = scene['candidates']
    assert cand['serve_like'] and cand['score'] < cand['touch'] * P['ball_unseen']


def test_ground_all_leaves_feet_above_the_horizon_without_a_court_position():
    horizon = COURT.horizon_y()
    frames = [{'f': 0, 'p': [[600, horizon - 90, 640, horizon - 10, 0.9, 0.1]]}]
    grounded = ground_all(track_players(frames), COURT, 720, 30.0, 1, P)
    assert grounded[(0, 0)] == (None, False)
    assert not in_play_area((4.5, P['min_y_m'] - 0.1), 'near', P)


def test_ground_all_checks_the_horizon_at_the_box_column():
    # The same view with the camera rolled 3 degrees: the horizon is lower on the right.
    roll = math.radians(3.0)
    points = []
    for point in CALIBRATION['points']:
        u, v = point['image'][0] - 640.0, point['image'][1] - 360.0
        image = [640.0 + u * math.cos(roll) - v * math.sin(roll)]
        image.append(360.0 + u * math.sin(roll) + v * math.cos(roll))
        points.append({'court': point['court'], 'image': image})
    rolled = Court({**CALIBRATION, 'points': points})
    assert rolled.horizon_y(1240.0) - rolled.horizon_y() > 20
    # Feet below the horizon at the image center but above it at their own column.
    bottom = (rolled.horizon_y() + rolled.horizon_y(1240.0)) / 2.0
    frames = [{'f': 0, 'p': [[1220, bottom - 80, 1260, bottom, 0.9, 0.1]]}]
    grounded = ground_all(track_players(frames), rolled, 720, 30.0, 1, P)
    assert grounded[(0, 0)] == (None, False)


def test_formation_players_never_count_a_clipped_near_box_for_the_far_team():
    clipped = [600, 560, 700, 720, 0.9, 0.1]
    frames = [{'f': 0, 'p': [_box(4.5, 14.0, 70), clipped]}]
    grounded = ground_all(track_players(frames), COURT, 720, 30.0, 1, P)
    assert [tid for tid, _ in formation_players(frames, 0, grounded, 'far', None, P)] == [0]
    assert [tid for tid, _ in formation_players(frames, 0, grounded, 'near', None, P)] == [1]


def test_identify_widens_to_bench_at_low_prior_and_handles_empty_lineup():
    bench = ['18', '22']
    # Without reads, bench jerseys never outrank on-court players.
    ranked = identify({'touch_index': 1}, None, ON_COURT, [], '12', P, bench=bench)
    assert ranked[0][0] in ON_COURT
    assert dict(ranked)['22'] < dict(ranked)['2']
    # With a clear OCR read, a bench jersey wins.
    ranked_read = identify(
        {'touch_index': 1}, None, ON_COURT, [], '12', P, reads={'22': 0.95}, bench=bench
    )
    assert ranked_read[0][0] == '22'
    # Empty on_court falls back to bench/full roster with uniform prior + reads.
    ranked_empty = identify(
        {'touch_index': 1}, None, [], [], '12', P, reads={'18': 0.9}, bench=bench
    )
    assert ranked_empty[0][0] == '18'


def test_decode_rally_flags_lineup_unknown_when_positions_are_missing():
    detections = _scene([(4.5, 4.0, 140, [1.0])])
    rally = {'start': 0.5, 'end': 3.0, 'run_window': [0.0, 3.0]}
    priors = {'serving': 'own', 'server': None, 'positions': {}, 'lineup_unknown': True}
    decoded = decode_rally(
        detections, COURT, rally, priors, 'near', {'7': 'OH', '12': 'S'}, None, P, None
    )
    own = [c for c in decoded['contacts'] if c['team'] == 'own']
    assert own
    assert 'lineup_unknown' in own[0]['review_reasons']


def test_assisted_priors_take_the_server_from_the_previous_outcome():
    positions = {'1': '13', '2': '2'}
    rows = [
        {'serving': 'opponent', 'positions': positions, 'outcome': {'result': 'won'}},
        {'serving': 'opponent', 'positions': positions, 'outcome': None},
    ]
    assert assisted_priors(rows, 2) == {'serving': 'own', 'server': '13', 'positions': positions}
    first = assisted_priors(rows, 1)
    assert first['serving'] == 'opponent' and first['server'] is None


def test_ground_all_continuity_guard_blocks_track_swap_across_net():
    # Far-side player track suddenly swaps to a near-side box at frame 10 (large bottom jump).
    far_box = _box(4.5, 13.0, 75)
    near_box = _box(4.5, 4.0, 165)
    frames = [{'f': f, 'p': [far_box]} for f in range(5)] + [{'f': 5, 'p': [near_box]}]
    tracks = [{'id': 0, 'frames': [(i, i, rec['p'][0]) for i, rec in enumerate(frames)]}]
    grounded = ground_all(tracks, COURT, 720, 30.0, 1, P)
    pos, _ = grounded[(2, 0)]
    assert pos is not None and pos[1] > 9.0


def test_ground_all_quantile_rejects_single_frame_outlier_bottom():
    # Ten normal boxes plus one small outlier box (below continuity threshold) pulled lower.
    normal = _box(4.5, 10.5, 100)
    outlier = [normal[0], normal[1] + 12, normal[2], normal[3] + 12, 0.9, 0.05]
    frames = [{'f': f, 'p': [outlier if f == 5 else normal]} for f in range(11)]
    tracks = [{'id': 0, 'frames': [(i, i, rec['p'][0]) for i, rec in enumerate(frames)]}]
    grounded_q90 = ground_all(tracks, COURT, 720, 30.0, 1, P)
    grounded_max = ground_all(
        tracks, COURT, 720, 30.0, 1, {**P, 'ground_jump_ratio': 0.0, 'ground_quantile': 1.0}
    )
    assert grounded_q90[(5, 0)][0][1] > grounded_max[(5, 0)][0][1]


def test_expected_ball_net_px_and_ball_side_override():
    from video_ai.phase1 import ball_side_at, expected_ball_net_px

    exp_net = expected_ball_net_px(COURT)
    assert exp_net is not None and exp_net > 0

    # Small ball (< ball_net_far_ratio * exp_net) overrides a near-grounded parallax contact.
    small_w = exp_net * 0.90
    frames_small = [
        {'f': f, 'p': [_box(4.5, 4.0, 150, 0.9)], 'b': [640, 300, 0.9, small_w]}
        for f in range(0, 12, 3)
    ]
    assert ball_side_at(frames_small, 2, COURT, 30.0, 3, P, exp_net=exp_net)[0] == 'far'
    scene_small = build_candidates(frames_small, 30.0, 3, COURT, 720, 'near', P)
    assert scene_small['candidates'][0]['side'] == 'far'
    assert scene_small['candidates'][0]['team'] == 'opponent'

    # Large ball (> ball_net_near_ratio * exp_net) overrides a far-grounded net contact to 'near'.
    big_w = exp_net * 1.35
    frames_big = [
        {'f': f, 'p': [_box(4.5, 9.8, 95, 0.9)], 'b': [640, 300, 0.9, big_w]}
        for f in range(0, 12, 3)
    ]
    scene_big = build_candidates(frames_big, 30.0, 3, COURT, 720, 'near', P)
    assert scene_big['candidates'][0]['side'] == 'near'
    assert scene_big['candidates'][0]['team'] == 'own'

    # Dead-zone width leaves grounded side untouched.
    mid_w = exp_net * 1.10
    frames_mid = [
        {'f': f, 'p': [_box(4.5, 4.0, 150, 0.9)], 'b': [640, 300, 0.9, mid_w]}
        for f in range(0, 12, 3)
    ]
    assert ball_side_at(frames_mid, 2, COURT, 30.0, 3, P, exp_net=exp_net)[0] is None

    # Fewer than ball_side_min_obs observations leaves grounded side untouched.
    frames_few = [
        {'f': 0, 'p': [_box(4.5, 4.0, 150, 0.9)]},
        {'f': 3, 'p': [_box(4.5, 4.0, 150, 0.9)], 'b': [640, 300, 0.9, small_w]},
        {'f': 6, 'p': [_box(4.5, 4.0, 150, 0.9)]},
    ]
    assert ball_side_at(frames_few, 1, COURT, 30.0, 3, P, exp_net=exp_net)[0] is None

    # Serve-like candidates are never overridden by the net-plane ball-width check.
    frames_serve = [
        {'f': f, 'p': [_box(4.5, -0.5, 160, 0.9)], 'b': [640, 300, 0.9, small_w]}
        for f in range(0, 12, 3)
    ]
    scene_serve = build_candidates(frames_serve, 30.0, 3, COURT, 720, 'near', P)
    assert scene_serve['candidates'][0]['serve_like'] is True
    assert scene_serve['candidates'][0]['side'] == 'near'


def test_ball_side_override_rebinds_track_and_clears_when_none_in_reach():
    from video_ai.phase1 import expected_ball_net_px

    exp_net = expected_ball_net_px(COURT)
    small_w = exp_net * 0.90
    far_box = _box(4.5, 11.5, 90, 0.2)
    near_box = _box(4.5, 4.0, 150, 0.9)
    ball_u, ball_v = COURT.image_point(4.5, 11.5)
    frames_with_far = [
        {'f': f, 'p': [near_box, far_box], 'b': [ball_u, ball_v - 40, 0.9, small_w]}
        for f in range(0, 12, 3)
    ]
    scene = build_candidates(frames_with_far, 30.0, 3, COURT, 720, 'near', P)
    (cand,) = scene['candidates']
    assert (cand['side'], cand['team']) == ('far', 'opponent')
    assert cand['tid'] == 1
    assert cand['pos'] is not None and cand['pos'][1] > 9.0

    # No far-side track within reach -> track_id and pos are cleared, never left on near track.
    frames_no_far = [
        {'f': f, 'p': [near_box], 'b': [ball_u, ball_v - 40, 0.9, small_w]} for f in range(0, 12, 3)
    ]
    scene_none = build_candidates(frames_no_far, 30.0, 3, COURT, 720, 'near', P)
    (cand_none,) = scene_none['candidates']
    assert (cand_none['side'], cand_none['team']) == ('far', 'opponent')
    assert cand_none['tid'] is None and cand_none['pos'] is None


def test_decode_sequence_does_not_penalize_two_null_tid_contacts():
    params = {**P, 'keep_bias': 0.5, 'same_player_penalty': 5.0, 'over_three_penalty': 0.0}
    c1 = {'t': 1.0, 'tid': None, 'team': 'opponent', 'score': 0.8}
    c2 = {'t': 1.6, 'tid': None, 'team': 'opponent', 'score': 0.8}
    path = decode_sequence([c1, c2], None, params)
    assert len(path) == 2

    # Same non-null tid still triggers same_player_penalty and drops the weaker repeat.
    t1 = {**c1, 'tid': 3}
    t2 = {**c2, 'tid': 3}
    assert len(decode_sequence([t1, t2], None, params)) == 1
