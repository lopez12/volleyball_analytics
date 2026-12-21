import copy
import json
import math
import random

import pytest

from video_ai.common import ERROR
from video_ai.court import Court
from video_ai.tests.test_ballistics import IMAGE_SIZE, _camera, _position
from video_ai.trajectories import (
    build_trajectories,
    floor_zone,
    params_with_overrides,
    validate_trajectories,
)

FPS = 30.0
PLAYER_HEIGHT_M = 1.8
PLAYER_WIDTH_M = 0.5
# (t, feet, ball p0, ball v0, team, track) of each touch; the last flight is a spike.
TOUCHES = [
    (1.0, (3.0, -1.0), (3.0, -1.0, 2.6), (1.5 / 1.3, 16.0 / 1.3, 5.146), 'own', 0),
    (2.3, (4.5, 15.0), (4.5, 15.0, 1.0), (1.0 / 1.2, -4.0 / 1.2, 7.136), 'opponent', 1),
    (3.5, (5.5, 11.0), (5.5, 11.0, 3.0), (-1.0, -8.0, -1.0), 'opponent', 2),
]


def _calibration(camera):
    points = []
    for x in (0.0, 4.5, 9.0):
        for y in (0.0, 6.0, 9.0, 12.0, 18.0):
            u, v = camera.project(x, y, 0.0)
            points.append({'court': [x, y], 'image': [u, v]})
    return {'image_size': list(IMAGE_SIZE), 'points': points}


def _box(camera, x, y):
    left = camera.project(x - PLAYER_WIDTH_M / 2, y, PLAYER_HEIGHT_M)
    right = camera.project(x + PLAYER_WIDTH_M / 2, y, 0.0)
    return [left[0], left[1], right[0], right[1], 0.9, 0.0]


def _ball_at(t, flights):
    for start, end, p0, v0 in flights:
        if start <= t < end:
            return _position(p0, v0, t - start)
    return None


def _rally(camera, *, drop=(), seed=3):
    rng = random.Random(seed)
    flights = []
    for i, (t, _, p0, v0, _, _) in enumerate(TOUCHES):
        end = TOUCHES[i + 1][0] if i + 1 < len(TOUCHES) else t + 0.66
        flights.append((t, end, p0, v0))
    boxes = [_box(camera, *feet) for _, feet, *_ in TOUCHES]
    frames = []
    for f in range(round(0.8 * FPS), round(4.4 * FPS)):
        t = f / FPS
        record = {'f': f, 'p': [list(box) for box in boxes], 'b': None}
        ball = _ball_at(t, flights)
        if ball is not None and not any(lo <= t < hi for lo, hi in drop):
            u, v = camera.project(*ball)
            width = camera.apparent_width(*ball, 0.21)
            record['b'] = [u + rng.gauss(0, 0.8), v + rng.gauss(0, 0.8), 0.8, width]
        frames.append(record)
    detections = {
        'fps': FPS,
        'image_size': list(IMAGE_SIZE),
        'frame_step': 1,
        'window': [0.8, 4.4],
        'frames': frames,
    }
    contacts = []
    for i, (t, _, _, _, team, track) in enumerate(TOUCHES, start=1):
        own = team == 'own'
        contacts.append(
            {
                'id': i,
                't': t,
                'frame': round(t * FPS),
                'team': team,
                'jersey': '12' if own else None,
                'confidence': 0.85 if own else 0.9,
                'contact_confidence': 0.9,
                'id_confidence': 0.85 if own else None,
                'track_id': track,
                'source': 'model',
                'needs_review': False,
                'review_reasons': [],
            }
        )
    contacts_doc = {
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': '01_alpha',
        'set_index': 1,
        'video': {'file': 'set1.mp4', 'fps': FPS, 'width': IMAGE_SIZE[0], 'height': IMAGE_SIZE[1]},
        'rally': {'rally_id': '01_alpha:s1-r1', 'run_window': [0.8, 4.4]},
        'generator': {'version': '0.1.0', 'params': {}},
        'review_threshold': 0.6,
        'contacts': contacts,
    }
    return detections, contacts_doc


INPUTS = {
    'contacts': 'rallies/s1-r1.contacts.json',
    'contacts_sha256': 'a' * 64,
    'corrections': None,
    'corrections_sha256': None,
    'detections': 'detections/s1-r1.json.gz',
    'detections_sha256': 'b' * 64,
}


def _build(detections, contacts_doc, camera, **kwargs):
    court = Court(_calibration(camera))
    return build_trajectories(
        contacts_doc,
        detections,
        court,
        camera,
        lambda t: 'near',
        inputs=INPUTS,
        **kwargs,
    )


@pytest.fixture
def camera():
    return _camera()


@pytest.fixture
def doc(camera):
    detections, contacts_doc = _rally(camera)
    return _build(detections, contacts_doc, camera), contacts_doc


def test_synthetic_rally_maps_every_contact_to_its_destination(doc):
    data, contacts_doc = doc
    assert validate_trajectories(data, contacts_doc, INPUTS['contacts_sha256']) == []
    serve, reception, spike = data['segments']

    assert [s['contact_id'] for s in data['segments']] == [1, 2, 3]
    assert serve['origin']['source'] == 'toucher_feet'
    assert serve['origin']['zone']['region'] == 'out'
    assert serve['destination']['kind'] == 'next_contact'
    assert serve['destination']['contact_id'] == 2
    assert serve['destination']['zone']['side'] == 'far'
    assert serve['destination']['zone']['defending'] == 'opponent'
    assert serve['net_crossing']['between_antennae'] is True
    assert serve['net_crossing']['height_above_tape_m'] == pytest.approx(
        _position(TOUCHES[0][2], TOUCHES[0][3], 10.0 / TOUCHES[0][3][1])[2] - 0.105 - 2.24,
        abs=0.15,
    )
    assert reception['net_crossing'] is None
    assert reception['fit']['apex_height_m'] > 3.0

    assert spike['destination']['kind'] == 'floor'
    landing = spike['destination']['court_xy_m']
    p0, v0 = TOUCHES[2][2], TOUCHES[2][3]
    dt = (v0[2] + math.sqrt(v0[2] ** 2 + 2 * 9.81 * (p0[2] - 0.105))) / 9.81
    assert landing == pytest.approx([p0[0] + v0[0] * dt, p0[1] + v0[1] * dt], abs=0.3)
    assert spike['destination']['zone'] == {
        'region': 'court',
        'out_kind': None,
        'side': 'near',
        'defending': 'own',
        'number': 6,
    }
    assert spike['floor_contact']['extrapolated'] is False
    assert spike['t_start'] < spike['fit']['last_inlier_t'] <= spike['floor_contact']['t']
    for segment in data['segments']:
        assert segment['contact_check']['ball_to_toucher_m'] < 0.6
        assert segment['contact_check']['closer_track'] is None
        assert segment['fit']['rmse_px'] < 3.0
        assert segment['confidence'] > 0.6
        assert 'team_net_mismatch' not in segment['review_reasons']


def test_lost_ball_and_unknown_toucher_are_flagged(camera):
    detections, contacts_doc = _rally(camera, drop=[(2.3, 3.5)])
    contacts_doc['contacts'][1].update(track_id=None, team='unknown', source='human')
    data = _build(detections, contacts_doc, camera)
    assert validate_trajectories(data, contacts_doc) == []
    reception = data['segments'][1]
    assert reception['origin']['source'] == 'unknown'
    assert reception['origin']['court_xy_m'] is None
    assert reception['destination']['kind'] == 'next_contact'
    assert reception['fit'] is None
    assert reception['review_reasons'] == ['ball_lost', 'upstream_unidentified']
    assert reception['needs_review'] is True
    serve = data['segments'][0]
    assert serve['destination']['court_xy_m'] is None


def test_ball_beyond_reach_and_wrong_team_are_flagged(camera):
    detections, contacts_doc = _rally(camera)
    # Phase 1 credited the reception to the server (still on the serving team).
    contacts_doc['contacts'][1].update(track_id=0, team='own')
    data = _build(detections, contacts_doc, camera)
    reception = data['segments'][1]
    assert reception['contact_check']['ball_to_toucher_m'] > 1.2
    assert reception['contact_check']['closer_track']['track_id'] == 1
    assert reception['contact_check']['net_crossings_since_previous'] == 1
    assert {'ball_far_from_toucher', 'closer_player_exists', 'team_net_mismatch'} <= set(
        reception['review_reasons']
    )


def test_spike_into_the_tape_ends_at_the_net(camera):
    detections, contacts_doc = _rally(camera)
    t, feet, p0, v0, team, track = TOUCHES[2]
    low, vel = (p0[0], p0[1], 2.6), (-1.0, -3.0, 1.5)
    for record in detections['frames']:
        dt = record['f'] / FPS - t
        if 0 <= dt < 0.9:
            ball = _position(low, vel, dt)
            record['b'] = None
            if ball[1] < 9.15:
                # Stopped by the mesh and lost against it.
                continue
            u, v = camera.project(*ball)
            record['b'] = [u, v, 0.8, camera.apparent_width(*ball, 0.21)]
    data = _build(detections, contacts_doc, camera)
    spike = data['segments'][2]
    assert spike['net_crossing']['height_above_tape_m'] < 0
    assert spike['destination']['kind'] == 'net'
    assert spike['destination']['zone']['region'] == 'net'
    assert spike['destination']['zone']['side'] == 'far'
    # The ball stops at the net: no landing through it on the other half.
    assert spike['floor_contact'] is None
    assert validate_trajectories(data, contacts_doc) == []


def test_net_ball_must_be_tracked_up_to_the_net(camera):
    detections, contacts_doc = _rally(camera)
    t, feet, p0, v0, team, track = TOUCHES[2]
    # The same tape ball, lost 0.27 s before it reaches the net.
    _replace_flight(
        detections, camera, t, 4.4, (p0[0], p0[1], 2.6), (-1.0, -3.0, 1.5), lambda b: b[1] > 9.8
    )
    data = _build(detections, contacts_doc, camera)
    spike = data['segments'][2]
    assert spike['net_crossing']['height_above_tape_m'] < 0
    assert spike['destination']['kind'] != 'net'
    assert validate_trajectories(data, contacts_doc) == []


def test_implausibly_fast_fit_is_rejected(camera):
    detections, contacts_doc = _rally(camera)
    params = params_with_overrides({'max_horizontal_speed_mps': 5.0})
    spike = _build(detections, contacts_doc, camera, params=params)['segments'][2]
    assert spike['fit'] is None
    assert 'fit_failed' in spike['review_reasons']


def test_ball_seen_past_the_net_is_not_a_net_ball(camera):
    detections, contacts_doc = _rally(camera)
    t, feet, p0, v0, team, track = TOUCHES[2]
    # Fitted below the tape (e.g. a serve off the tape), but tracked well into the other half.
    _replace_flight(detections, camera, t, 4.4, (p0[0], p0[1], 2.3), (-1.0, -8.0, 0.5))
    data = _build(detections, contacts_doc, camera)
    spike = data['segments'][2]
    assert spike['net_crossing']['height_above_tape_m'] < 0
    assert spike['destination']['kind'] in ('floor', 'out_of_view')
    assert spike['floor_contact'] is not None
    assert spike['floor_contact']['court_xy_m'][1] < 9.0
    assert validate_trajectories(data, contacts_doc) == []


def test_crossing_far_below_the_tape_before_a_contact_is_dropped(camera):
    detections, contacts_doc = _rally(camera)
    # A low pass from the far court whose fit dips under the net before the next touch.
    _replace_flight(detections, camera, 2.3, 3.5, (4.5, 10.5, 1.0), (0.83, -2.5, 3.0))
    data = _build(detections, contacts_doc, camera)
    reception = data['segments'][1]
    assert reception['fit'] is not None
    assert reception['net_crossing'] is None
    assert validate_trajectories(data, contacts_doc) == []
    relaxed = params_with_overrides({'crossing_max_below_tape_m': 10.0})
    data = _build(detections, contacts_doc, camera, params=relaxed)
    assert data['segments'][1]['net_crossing']['height_above_tape_m'] < -0.6


def test_low_serve_seen_in_the_far_half_is_not_a_net_ball(camera):
    detections, contacts_doc = _rally(camera)
    # Only the serve: a near -> far serve fitted below the tape, tracked well into the far half.
    contacts_doc['contacts'] = contacts_doc['contacts'][:1]
    _replace_flight(detections, camera, 1.0, 4.4, (3.0, -1.0, 2.5), (0.5, 20.0, 0.5))
    serve = _build(detections, contacts_doc, camera)['segments'][0]
    assert serve['net_crossing']['height_above_tape_m'] < 0
    assert serve['destination']['kind'] != 'net'
    assert serve['floor_contact']['court_xy_m'][1] > 9.0
    stuck = params_with_overrides({'net_pass_margin_m': 100.0})
    serve = _build(detections, contacts_doc, camera, params=stuck)['segments'][0]
    assert serve['destination']['kind'] == 'net'


def test_landing_just_before_the_next_contact_is_a_dig(camera):
    detections, contacts_doc = _rally(camera)
    # The reception drops to ball height 0.05 s before the next touch: played off the floor.
    _replace_flight(detections, camera, 2.3, 3.5, (4.5, 15.0, 1.0), (0.83, -3.33, 4.86))
    data = _build(detections, contacts_doc, camera)
    reception, spike = data['segments'][1:]
    assert reception['fit'] is not None
    assert reception['floor_contact'] is None
    assert spike['contact_check']['after_floor_contact'] is False
    relaxed = params_with_overrides({'floor_before_contact_s': 0.0})
    reception = _build(detections, contacts_doc, camera, params=relaxed)['segments'][1]
    assert reception['floor_contact'] is not None


def _replace_flight(detections, camera, t_lo, t_hi, p0, v0, visible=None):
    """Redraw the ball over [t_lo, t_hi) as the flight (p0, v0) starting at t_lo."""
    for record in detections['frames']:
        t = record['f'] / FPS
        if t_lo <= t < t_hi:
            ball = _position(p0, v0, t - t_lo)
            record['b'] = None
            if ball[2] < 0.105 or (visible is not None and not visible(ball)):
                continue
            u, v = camera.project(*ball)
            if 0 <= u <= IMAGE_SIZE[0] and 0 <= v <= IMAGE_SIZE[1]:
                record['b'] = [u, v, 0.8, camera.apparent_width(*ball, 0.21)]


def test_wide_ball_below_the_tape_is_not_a_net_ball(camera):
    detections, contacts_doc = _rally(camera)
    # A shank from 1.5 m crosses y = 9 at x = -1 m, below tape height but outside the net.
    _replace_flight(detections, camera, 3.5, 4.4, (1.5, 11.0, 2.3), (-10.0, -8.0, -1.5))
    contacts_doc['contacts'][2]['track_id'] = None
    data = _build(detections, contacts_doc, camera)
    spike = data['segments'][2]
    assert spike['net_crossing']['height_above_tape_m'] < 0
    assert spike['net_crossing']['x_m'] == pytest.approx(-1.0, abs=0.2)
    assert spike['net_crossing']['between_antennae'] is False
    assert spike['destination']['kind'] in ('floor', 'out_of_view')
    assert spike['destination']['zone']['region'] == 'out'
    assert spike['floor_contact'] is not None
    assert validate_trajectories(data, contacts_doc) == []


def test_landing_far_outside_the_court_is_implausible(camera):
    detections, contacts_doc = _rally(camera)
    # The fit carries the last ball 5.7 m beyond the sideline: farther than any out ball lands.
    _replace_flight(detections, camera, 3.5, 4.4, (1.5, 11.0, 2.3), (-10.0, -8.0, 0.5))
    contacts_doc['contacts'][2]['track_id'] = None
    data = _build(detections, contacts_doc, camera)
    spike = data['segments'][2]
    assert spike['fit'] is not None
    assert spike['floor_contact'] is None
    assert spike['destination']['kind'] == 'unknown'
    assert 'implausible_landing' in spike['review_reasons']
    assert validate_trajectories(data, contacts_doc) == []
    relaxed = params_with_overrides({'landing_max_out_m': 10.0})
    spike = _build(detections, contacts_doc, camera, params=relaxed)['segments'][2]
    assert spike['floor_contact']['court_xy_m'][0] < -5.0
    assert 'implausible_landing' not in spike['review_reasons']


def test_mid_rally_landing_before_play_crosses_the_net_is_dropped(camera):
    detections, contacts_doc = _rally(camera)
    # The reception "lands" at 3.3 s, but the spike after it goes over the tape.
    _replace_flight(detections, camera, 2.3, 3.5, (4.5, 15.0, 1.0), (0.83, -3.33, 4.0))
    params = params_with_overrides({'landing_rejected_after_crossings': 1})
    data = _build(detections, contacts_doc, camera, params=params)
    reception, spike = data['segments'][1:]
    assert spike['net_crossing']['height_above_tape_m'] >= 0
    assert reception['floor_contact'] is None
    assert 'implausible_landing' in reception['review_reasons']
    assert spike['contact_check']['after_floor_contact'] is False
    assert validate_trajectories(data, contacts_doc) == []
    # One crossing can be a post-rally toss back over the net: by default the landing stays.
    reception = _build(detections, contacts_doc, camera)['segments'][1]
    assert reception['floor_contact'] is not None


def test_last_flight_landing_after_the_segment_cap_keeps_its_landing(camera):
    detections, contacts_doc = _rally(camera)
    # The spike lands 0.67 s after the touch, past a 0.5 s cap on the last segment.
    params = params_with_overrides({'last_segment_max_s': 0.5})
    data = _build(detections, contacts_doc, camera, params=params)
    spike = data['segments'][2]
    assert spike['t_end'] == pytest.approx(4.0)
    assert spike['floor_contact']['t'] > spike['t_end']
    assert spike['destination']['kind'] == 'floor'
    assert spike['destination']['court_xy_m'] == spike['floor_contact']['court_xy_m']
    assert validate_trajectories(data, contacts_doc) == []


def test_net_crossing_is_bounded_by_the_segment(camera):
    detections, contacts_doc = _rally(camera)
    # A set that would cross the net 0.05 s after the (human-added, untracked) next touch.
    _replace_flight(detections, camera, 2.3, 3.5, (4.5, 15.0, 1.0), (0.83, -4.8, 7.136))
    contacts_doc['contacts'][2].update(track_id=None, source='human')
    data = _build(detections, contacts_doc, camera)
    reception, spike = data['segments'][1:]
    assert reception['fit'] is not None
    assert reception['net_crossing'] is None
    assert spike['contact_check']['net_crossings_since_previous'] == 0
    assert 'team_net_mismatch' not in spike['review_reasons']


def test_contact_after_the_previous_landing_is_flagged(camera):
    detections, contacts_doc = _rally(camera)
    # A low reception that lands at t = 3.3 s, before the touch credited at 3.5 s.
    _replace_flight(detections, camera, 2.3, 3.5, (4.5, 15.0, 1.0), (0.83, -3.33, 4.0))
    data = _build(detections, contacts_doc, camera)
    reception, spike = data['segments'][1:]
    assert reception['floor_contact']['t'] == pytest.approx(3.3, abs=0.05)
    assert spike['contact_check']['after_floor_contact'] is True
    assert 'after_floor_contact' in spike['review_reasons']


def test_ball_leaving_the_frame_is_out_of_view(camera):
    detections, contacts_doc = _rally(camera)
    # A fast cross-court ball exits the right image edge long before it lands.
    _replace_flight(
        detections,
        camera,
        3.5,
        4.4,
        (5.5, 11.0, 3.0),
        (12.0, -2.0, 2.0),
        visible=lambda ball: camera.project(*ball)[0] < IMAGE_SIZE[0] - 20,
    )
    params = params_with_overrides({'edge_margin_px': 80.0})
    data = _build(detections, contacts_doc, camera, params=params)
    spike = data['segments'][2]
    assert spike['destination']['kind'] == 'out_of_view'
    assert {'offscreen', 'extrapolated_landing'} <= set(spike['review_reasons'])
    assert spike['floor_contact']['extrapolated'] is True


def test_uncertain_drift_flags_every_segment(camera):
    detections, contacts_doc = _rally(camera)
    data = _build(
        detections,
        contacts_doc,
        camera,
        drift={'shift_px': 3.2, 'correlation': 0.3, 'min_correlation': 0.45},
    )
    assert data['camera']['calibration_trusted'] is False
    assert all('calibration_uncertain' in s['review_reasons'] for s in data['segments'])


@pytest.mark.parametrize('correlation', [0.0, None])
def test_failed_registration_is_untrusted_even_without_a_minimum(camera, correlation):
    detections, contacts_doc = _rally(camera)
    drift = {'shift_px': 0.0, 'correlation': correlation, 'min_correlation': 0.0}
    data = _build(detections, contacts_doc, camera, drift=drift)
    assert data['camera']['calibration_trusted'] is False


@pytest.mark.parametrize(
    ('x', 'y', 'sigma', 'region', 'out_kind', 'near'),
    [
        (4.5, 3.0, (0.1, 0.1), 'court', None, False),
        (4.5, 17.97, (0.1, 0.1), 'court', None, True),
        (4.5, 18.4, (0.1, 0.1), 'out', 'long', False),
        (4.5, 18.4, (0.1, 0.3), 'out', 'long', True),
        (9.3, 12.0, (0.1, 0.3), 'out', 'side', False),
        (9.03, 12.0, (0.01, 0.01), 'out', 'side', True),
        # Far corner: 3 sigma from the sideline but well within 2 sigma of the endline.
        (0.3, 17.5, (0.1, 0.8), 'court', None, True),
        (-0.1, 18.1, (0.1, 0.1), 'out', 'long_side', True),
        (-0.5, 18.1, (0.1, 0.1), 'out', 'long_side', False),
    ],
)
def test_line_calls_use_sigma_along_the_boundary_normal(x, y, sigma, region, out_kind, near):
    zone, margin, is_near = floor_zone(x, y, sigma, 'near', params_with_overrides())
    assert zone['region'] == region
    assert zone['out_kind'] == out_kind
    assert is_near is near
    assert (margin >= 0) == (region == 'court')


def _mutated(doc, change):
    data, contacts_doc = doc
    data = copy.deepcopy(data)
    change(data)
    return [(w, m) for s, w, m in validate_trajectories(data, contacts_doc) if s == ERROR]


@pytest.mark.parametrize(
    ('change', 'where'),
    [
        (lambda d: d['segments'][0].update(grade='#'), 'segments[0].grade'),
        (lambda d: d['segments'][2]['destination'].update(outcome='won'), 'outcome'),
        (lambda d: d['segments'][0]['destination'].update(contact_id=9), 'contact_id'),
        (lambda d: d['segments'][2]['destination'].update(kind='bounce'), 'kind'),
        (lambda d: d['segments'][2]['destination']['zone'].update(number=7), 'number'),
        (lambda d: d['segments'][2]['destination']['zone'].update(out_kind='long'), 'out_kind'),
        (lambda d: d['segments'][0].update(review_reasons=['looks_bad']), 'review_reasons'),
        (
            lambda d: d['segments'][0].update(review_reasons=['near_line'], needs_review=False),
            'needs_review',
        ),
        (lambda d: d['segments'].pop(1), 'segments'),
        (lambda d: d['segments'].reverse(), 't_start'),
        (lambda d: d['segments'][1].update(confidence=1.5), 'confidence'),
        (lambda d: d['segments'][0]['destination'].update(contact_id=1), 'next segment'),
        (lambda d: d['segments'][0]['destination'].update(contact_id=3), 'next segment'),
        (lambda d: d['segments'][0].update(contact_id=[1]), 'contact_id'),
        (
            lambda d: d['segments'][2].update(
                confidence=0.1, review_reasons=[], needs_review=False
            ),
            'review_threshold',
        ),
    ],
)
def test_validator_rejects_grades_bad_references_and_enums(doc, change, where):
    errors = _mutated(doc, change)
    assert any(where in w or where in m for w, m in errors), errors


def test_validator_reports_nested_duplicate_keys(doc, tmp_path):
    from video_ai.common import read_json

    data, contacts_doc = doc
    path = tmp_path / 't.json'
    text = json.dumps(data).replace('"kind": "floor"', '"kind": "floor", "kind": "floor"')
    path.write_text(text, encoding='utf-8')
    errors = [
        (w, m) for s, w, m in validate_trajectories(read_json(path), contacts_doc) if s == ERROR
    ]
    assert errors == [('$.segments[2].destination', 'duplicate key "kind"')]


def test_validator_detects_changed_contacts(doc):
    data, contacts_doc = doc
    issues = validate_trajectories(data, contacts_doc, contacts_sha256='c' * 64)
    assert [(s, w) for s, w, _ in issues] == [(ERROR, 'inputs.contacts_sha256')]
    issues = validate_trajectories(data, contacts_doc, corrections_sha256='d' * 64)
    assert [(s, w) for s, w, _ in issues] == [(ERROR, 'inputs.corrections_sha256')]
    assert validate_trajectories(data, contacts_doc, corrections_sha256=None) == []


def test_validate_trajectories_cli_checks_contacts_and_corrections(doc, tmp_path, capsys):
    from video_ai.cli import main
    from video_ai.common import write_json
    from video_ai.contacts import corrections_path
    from video_ai.trajectories import file_sha256

    data, contacts_doc = doc
    contacts_doc = copy.deepcopy(contacts_doc)
    # A real dataset, so the CLI's default roster check knows the jersey.
    contacts_doc.update(dataset='nova/atlas-chapalita-cup-2026', match_file='07_omega')
    contacts_doc['contacts'][0]['jersey'] = '13'
    contacts = tmp_path / 's1-r1.contacts.json'
    write_json(contacts, contacts_doc)
    data = copy.deepcopy(data)
    data['inputs'] = dict(INPUTS, contacts_sha256=file_sha256(contacts))
    path = tmp_path / 's1-r1.trajectories.json'
    write_json(path, data)
    assert main(['validate-trajectories', str(path), '--contacts', str(contacts)]) == 0
    assert 'trajectories OK: 3 segments' in capsys.readouterr().out

    # Corrections added after the run change the merged contacts.
    write_json(corrections_path(contacts), {'schema_version': 1, 'corrections': []})
    assert main(['validate-trajectories', str(path), '--contacts', str(contacts)]) == 1
    assert 'inputs.corrections_sha256' in capsys.readouterr().out


def test_topdown_svg_is_well_formed_escaped_and_clamped(doc):
    from xml.etree import ElementTree

    from video_ai.topdown import render_rally

    data, contacts_doc = doc
    data = copy.deepcopy(data)
    contacts_doc = copy.deepcopy(contacts_doc)
    contacts_doc['contacts'][0]['jersey'] = '<12&>'
    data['segments'][2]['destination']['court_xy_m'] = [4.0, 40.0]
    data['segments'][1]['origin']['court_xy_m'] = [float('nan'), 2.0]
    data['segments'][1]['fit'] = None
    svg = render_rally(data, contacts_doc)
    root = ElementTree.fromstring(svg)
    assert '1:&lt;12&amp;&gt;' in svg
    width, height = float(root.get('width')), float(root.get('height'))
    for element in root.iter():
        for key in ('x', 'y', 'cx', 'cy', 'x1', 'y1', 'x2', 'y2'):
            if element.get(key) is not None:
                value = float(element.get(key))
                assert 0 <= value <= max(width, height), (element.tag, key, value)


class _Context:
    def __init__(self, calibration):
        self.dataset = 'demo/cup'
        self.match_file = '01_alpha'
        self.manifest = {'camera': {'focal_px': 1080.0}}
        self.entry = {
            'court_calibration': calibration,
            'own_side_at_start': 'near',
            'video_file': 'set1.mp4',
        }

    def set_entry(self, set_index):
        return self.entry

    def video(self, set_index):
        raise FileNotFoundError('no video in tests')


def test_driver_refuses_a_stale_camera_sidecar_and_writes_valid_outputs(
    camera, tmp_path, teams_dir
):
    from video_ai import phase2
    from video_ai.camera import drift_record, identity_warp
    from video_ai.common import read_json, write_json
    from video_ai.compare import rally_contacts_path
    from video_ai.detect import write_detections
    from video_ai.pipeline import camera_record_path, detections_path

    detections, contacts_doc = _rally(camera)
    calibration = dict(_calibration(camera), t=0.5)
    rally = {'rally_id': '01_alpha:s1-r1', 'set': 1, 'start': 1.0, 'match_file': '01_alpha'}
    contacts_file = rally_contacts_path('demo/cup', rally['rally_id'], tmp_path)
    write_json(contacts_file, contacts_doc)
    write_detections(detections_path('demo/cup', rally['rally_id'], tmp_path), detections)
    context = _Context(calibration)
    sidecar = camera_record_path('demo/cup', rally['rally_id'], tmp_path)
    info = {'warp': identity_warp(), 'correlation': 0.9, 'shift_px': 0.0}
    # A record measured at another rally start belongs to an older run.
    write_json(sidecar, drift_record(rally['rally_id'], 7.0, calibration, info, video='set1.mp4'))
    with pytest.raises(phase2.StaleCameraError, match='--refresh-camera'):
        phase2.run_rally(context, rally, work_dir=tmp_path, teams_dir=teams_dir)

    write_json(sidecar, drift_record(rally['rally_id'], 1.0, calibration, info, video='set1.mp4'))
    result = phase2.run_rally(context, rally, work_dir=tmp_path, teams_dir=teams_dir)
    written = read_json(result['path'])
    assert written['inputs']['contacts_sha256'] == phase2.file_sha256(contacts_file)
    assert written['inputs']['contacts'] == 'rallies/s1-r1.contacts.json'
    assert [s['destination']['kind'] for s in written['segments']] == [
        'next_contact',
        'next_contact',
        'floor',
    ]
    assert validate_trajectories(written, contacts_doc, phase2.file_sha256(contacts_file)) == []
    svg = phase2.topdown_path('demo/cup', rally['rally_id'], tmp_path).read_text(encoding='utf-8')
    assert svg.startswith('<svg') and '01_alpha set 1 s1-r1' in svg


def test_review_rows_end_state_and_overlay_strip(doc, camera):
    from video_ai.compare import compare_trajectories
    from video_ai.phase2 import strip_tiles

    data, contacts_doc = doc
    rally = {
        'rally_id': '01_alpha:s1-r1',
        'human_tokens': ['3R-'],
        'outcome': {'result': 'lost', 'cause': None},
        'own_side': 'near',
    }
    result = compare_trajectories(rally, contacts_doc, data, 'tune')
    rows = [(r['item'], r['auto']) for r in result['rows']]
    assert rows == [
        ('end_state', 'consistent'),
        ('c1_crossing', 'crossing'),
        ('c3_crossing', 'crossing'),
        ('c3_landing', 'clear'),
    ]
    models = [r['model'] for r in result['rows']]
    assert models[0] == 'floor_own n6'
    assert all(m.startswith('x') and ' +' in m for m in models[1:3])
    assert models[3].startswith('n6 ')
    kill = dict(rally, human_tokens=['3A#'], outcome={'result': 'won', 'cause': None})
    assert compare_trajectories(kill, contacts_doc, data, 'tune')['rows'][0]['auto'] == (
        'inconsistent'
    )

    detections, _ = _rally(camera)
    tiles = strip_tiles(data, detections, camera, 2.24)
    assert len(tiles) == 9
    landing = data['segments'][2]['floor_contact']
    u, v = camera.project(*landing['court_xy_m'], 0.0)
    middle = tiles[7]
    assert middle['frame'] == round(landing['t'] * FPS)
    assert middle['lines'][0].startswith('c3 landing n6 m')
    assert middle['overlay'][-1]['point'] == pytest.approx([u, v])
    x1, y1, x2, y2 = middle['crop']
    assert 0 <= x1 <= u <= x2 <= IMAGE_SIZE[0] and 0 <= y1 <= v <= y2 <= IMAGE_SIZE[1]
    assert (x2 - x1, y2 - y1) == (640, 360)


class _HalfCamera:
    """Projects (x, y, z) to (100 x, 100 y); points with y < 0 are behind the camera."""

    def project(self, x, y, z):
        return None if y < 0 else (100.0 * x, 100.0 * y)


def test_overlay_lines_break_behind_the_camera():
    from video_ai.phase2 import _ellipse, _polyline

    runs = _polyline(_HalfCamera(), [(0.0, 1.0, 0.0), (0.0, -1.0, 0.0), (0.0, 1.0, 0.0)], 4)
    assert len(runs) == 2 and all(len(run) >= 2 for run in runs)
    assert all(v >= 0 for run in runs for _, v in run)
    assert len(_ellipse(_HalfCamera(), 0.0, 0.0, (1.0, 1.0))) == 1


def test_overlay_segments_are_clipped_to_the_frame():
    from video_ai.review import _clip_segment

    box = (0, 0, 100, 50)
    assert _clip_segment((-1e12, 25.0), (1e12, 25.0), box) == ((0.0, 25.0), (100.0, 25.0))
    assert _clip_segment((10.0, 60.0), (90.0, 80.0), box) is None
    assert _clip_segment((10.0, 10.0), (float('inf'), 10.0), box) is None


def test_missing_frames_keep_the_strip_grid_aligned(tmp_path, monkeypatch):
    pytest.importorskip('cv2')
    np = pytest.importorskip('numpy')
    from video_ai import review

    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    monkeypatch.setattr(review, 'read_frames', lambda path, frames: {5: image})
    tiles = [{'frame': f, 'lines': [f'f{f}'], 'crop': [-50, -50, 20000, 20000]} for f in (0, 5, 9)]
    out = tmp_path / 'strip.jpg'
    assert review.render_sheet('unused.mp4', tiles, out) == 3
    import cv2

    assert cv2.imread(str(out)).shape[:2] == (review.TILE[1], 3 * review.TILE[0])
