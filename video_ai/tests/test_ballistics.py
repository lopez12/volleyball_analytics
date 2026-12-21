import math
import random

import pytest

from video_ai.ballistics import Anchor, Observation, fit_flight
from video_ai.camera_model import Camera

IMAGE_SIZE = (1280, 720)


def _unit(vector):
    length = math.sqrt(sum(value * value for value in vector))
    return tuple(value / length for value in vector)


def _camera(center=(4.5, -4.7, 1.7)):
    target = (4.5, 9.0, 0.4)
    forward = _unit(tuple(t - c for t, c in zip(target, center, strict=True)))
    right = _unit(
        (
            forward[1],
            -forward[0],
            0.0,
        )
    )
    down = (
        forward[1] * right[2] - forward[2] * right[1],
        forward[2] * right[0] - forward[0] * right[2],
        forward[0] * right[1] - forward[1] * right[0],
    )
    rows = (right, down, forward)
    r1 = tuple(row[0] for row in rows)
    r2 = tuple(row[1] for row in rows)
    translation = tuple(-sum(row[k] * center[k] for k in range(3)) for row in rows)
    return Camera(IMAGE_SIZE, 1080.0, r1, r2, translation)


def _position(p0, v0, dt):
    return (
        p0[0] + v0[0] * dt,
        p0[1] + v0[1] * dt,
        p0[2] + v0[2] * dt - 0.5 * 9.81 * dt * dt,
    )


def _landing_dt(p0, v0):
    return (v0[2] + math.sqrt(v0[2] ** 2 + 2 * 9.81 * (p0[2] - 0.105))) / 9.81


def _flight(camera, p0, v0, *, seed=44, outlier_fraction=0.2):
    rng = random.Random(seed)
    outlier_rng = random.Random(seed + 1)
    t0 = 5.0
    landing = _landing_dt(p0, v0)
    contact_dt = min(0.88 * landing, 1.0)
    count = 34
    valid_indices = [i for i in range(count) if i % 9 != 4]
    outlier_count = int(len(valid_indices) * outlier_fraction)
    outlier_indices = set(outlier_rng.sample(valid_indices, outlier_count))
    observations = []
    for i in range(count):
        dt = 0.05 + (contact_dt - 0.1) * i / (count - 1)
        if i % 9 == 4:
            continue
        point = camera.project(*_position(p0, v0, dt))
        assert point is not None
        noisy = (point[0] + rng.gauss(0, 1.2), point[1] + rng.gauss(0, 1.2))
        if i in outlier_indices:
            noisy = (rng.uniform(0, IMAGE_SIZE[0]), rng.uniform(0, IMAGE_SIZE[1]))
        observations.append(Observation(t0 + dt, *noisy, width_px=12.0))
    next_xy = _position(p0, v0, contact_dt)[:2]
    return (
        observations,
        Anchor(t0, p0[0], p0[1]),
        Anchor(t0 + contact_dt, *next_xy, sigma_x=0.35, sigma_y=0.6),
    )


@pytest.mark.parametrize(
    ('name', 'p0', 'v0'),
    [
        ('serve', (3.2, 1.0, 2.1), (1.0, 10.0, 5.5)),
        ('pass', (5.5, 14.0, 2.2), (-1.3, -4.0, 4.0)),
        ('set', (4.5, 7.0, 2.5), (0.0, 1.8, 5.0)),
        ('spike', (2.5, 7.2, 2.8), (5.0, -3.0, 1.5)),
        ('far half', (5.8, 14.5, 2.5), (-0.5, -1.0, 4.0)),
    ],
)
def test_fit_recovers_synthetic_flights_with_noise_outliers_and_gaps(name, p0, v0):
    camera = _camera()
    observations, start, end = _flight(camera, p0, v0)
    fit = fit_flight(camera, observations, start_anchor=start, end_anchor=end, seed=10)

    assert fit is not None, name
    assert len(fit.inliers) >= 0.75 * len(observations), name
    assert fit.rmse_px < 4.0
    assert fit.landing_xyz is not None
    expected_landing = _position(p0, v0, _landing_dt(p0, v0))
    assert fit.landing_xyz[0] == pytest.approx(expected_landing[0], abs=0.45), name
    assert fit.landing_xyz[1] == pytest.approx(expected_landing[1], abs=0.8), name
    expected_apex = p0[2] + max(v0[2], 0.0) ** 2 / (2 * 9.81)
    assert fit.apex_height == pytest.approx(expected_apex, abs=0.2), name
    expected_crossing_dt = (9.0 - p0[1]) / v0[1] if v0[1] else None
    if expected_crossing_dt is not None and 0 <= expected_crossing_dt <= end.t - start.t:
        assert fit.net_crossing_t == pytest.approx(start.t + expected_crossing_dt, abs=0.04), name
        expected_height = _position(p0, v0, expected_crossing_dt)[2]
        assert fit.net_crossing_height == pytest.approx(expected_height, abs=0.2), name
    else:
        assert fit.net_crossing_t is None, name
    assert fit.covariance is not None and len(fit.covariance) == 6
    assert fit.landing_sigma_xy is not None
    assert all(value >= 0 for value in fit.landing_sigma_xy)


def test_ransac_handles_forty_five_percent_random_ball_jumps_deterministically():
    camera = _camera()
    p0, v0 = (3.2, 1.0, 2.1), (1.0, 10.0, 5.5)
    observations, start, end = _flight(camera, p0, v0, seed=103, outlier_fraction=0.45)

    first = fit_flight(camera, observations, start_anchor=start, end_anchor=end, seed=7)
    second = fit_flight(camera, observations, start_anchor=start, end_anchor=end, seed=7)

    assert first is not None and second is not None
    assert first.p0 == second.p0
    assert first.v0 == second.v0
    assert first.inliers == second.inliers
    expected_landing = _position(p0, v0, _landing_dt(p0, v0))
    assert first.landing_xyz[0] == pytest.approx(expected_landing[0], abs=0.6)
    assert first.landing_xyz[1] == pytest.approx(expected_landing[1], abs=1.0)


def test_far_landing_has_larger_depth_uncertainty_than_near_landing():
    camera = _camera()
    near_obs, near_start, near_end = _flight(
        camera, (2.5, 7.2, 2.8), (5.0, -3.0, 1.5), outlier_fraction=0.0
    )
    far_obs, far_start, far_end = _flight(
        camera, (5.8, 14.5, 2.5), (-0.5, -1.0, 4.0), outlier_fraction=0.0
    )

    near = fit_flight(camera, near_obs, start_anchor=near_start, end_anchor=near_end)
    far = fit_flight(camera, far_obs, start_anchor=far_start, end_anchor=far_end)

    assert near is not None and far is not None
    assert near.landing_xyz[1] < 9.0 < far.landing_xyz[1]
    assert near.landing_sigma_xy[1] is not None
    assert far.landing_sigma_xy[1] > 2.0 * near.landing_sigma_xy[1]


def test_exact_projection_keeps_nonzero_uncertainty_from_pixel_sigma():
    camera = _camera()
    p0, v0 = (3.2, 1.0, 2.1), (1.0, 10.0, 5.5)
    t0, contact_dt = 5.0, 0.9
    observations = []
    for i in range(20):
        dt = 0.05 + 0.8 * i / 19
        u, v = camera.project(*_position(p0, v0, dt))
        observations.append(Observation(t0 + dt, u, v))
    end_xy = _position(p0, v0, contact_dt)[:2]

    fit = fit_flight(
        camera,
        observations,
        start_anchor=Anchor(t0, p0[0], p0[1]),
        end_anchor=Anchor(t0 + contact_dt, *end_xy),
    )

    assert fit is not None
    assert fit.landing_sigma_xy is not None
    assert fit.landing_sigma_xy[0] > 0
    assert fit.landing_sigma_xy[1] > 0


def test_fit_returns_none_when_fewer_than_six_observations_are_available():
    camera = _camera()
    observations = [Observation(float(i + 1), 640.0 + i, 300.0, 10.0) for i in range(5)]
    assert fit_flight(camera, observations) is None


def test_fit_rejects_non_chronological_or_invalid_observations():
    camera = _camera()
    with pytest.raises(ValueError, match='strictly increasing'):
        fit_flight(
            camera,
            [Observation(2, 640, 300), Observation(1, 641, 301)],
        )
    with pytest.raises(ValueError, match='finite'):
        fit_flight(camera, [Observation(float('nan'), 640, 300)])


def test_contact_anchors_must_bound_the_observation_times():
    camera = _camera()
    observations = [Observation(float(i), 640.0, 300.0) for i in range(1, 7)]
    with pytest.raises(ValueError, match='precede start_anchor'):
        fit_flight(camera, observations, start_anchor=Anchor(2.0, 4.5, 2.0))
    with pytest.raises(ValueError, match='follow end_anchor'):
        fit_flight(camera, observations, end_anchor=Anchor(5.0, 4.5, 8.0))


@pytest.mark.parametrize(
    ('p0', 'v0', 'data_seed', 'anchored', 'landing_tolerance'),
    [
        ((4.0, 3.0, 0.7), (0.5, 2.0, 6.5), 14, True, 0.8),
        ((3.2, 1.0, 2.1), (1.0, 10.0, 5.5), 156, True, 0.8),
        ((3.2, 1.0, 2.1), (1.0, 10.0, 5.5), 156, False, 1.5),
    ],
)
def test_floor_bound_flights_with_outliers_and_no_end_anchor(
    p0, v0, data_seed, anchored, landing_tolerance
):
    camera = _camera()
    observations, start, _ = _flight(camera, p0, v0, seed=data_seed)
    fit = fit_flight(
        camera, observations, start_anchor=start if anchored else None, ransac_trials=40
    )

    assert fit is not None
    assert len(fit.inliers) >= 0.75 * len(observations)
    assert fit.landing_xyz is not None
    assert fit.landing_xyz[:2] == pytest.approx(
        _position(p0, v0, _landing_dt(p0, v0))[:2], abs=landing_tolerance
    )


def _exact_flight(camera, p0, v0, last_dt, *, gravity=9.81):
    observations = []
    for i in range(20):
        dt = last_dt * i / 19
        x, y, z = _position(p0, v0, dt)
        pixel = camera.project(x, y, z - 0.5 * (gravity - 9.81) * dt**2)
        assert pixel is not None
        observations.append(Observation(5.0 + dt, *pixel))
    return observations


@pytest.mark.parametrize(
    ('camera_height', 'p0', 'v0'),
    [
        (1.7, (4.0, 15.0, 0.7), (0.5, -2.0, 2.0)),
        (3.2, (4.0, 15.0, 3.5), (0.5, -2.0, 4.8)),
    ],
)
def test_unanchored_flights_facing_negative_y(camera_height, p0, v0):
    camera = _camera((4.5, 22.7, camera_height))
    observations = _exact_flight(camera, p0, v0, 0.38)
    fit = fit_flight(camera, observations)
    assert fit is not None
    assert fit.inliers == tuple(range(len(observations)))
    assert fit.p0 == pytest.approx(p0, abs=1e-6)
    assert fit.v0 == pytest.approx(v0, abs=1e-6)


MIDDLE_FLIGHTS = [
    ((4.5, 7.0, 2.5), (0.0, 1.8, 5.0)),
    ((4.5, 1.0, 2.1), (0.0, 10.0, 5.5)),
    ((4.5, 14.0, 2.2), (0.0, -4.0, 4.0)),
]


@pytest.mark.parametrize(('p0', 'v0'), MIDDLE_FLIGHTS)
@pytest.mark.parametrize('quantized', [False, True])
def test_unanchored_flight_in_camera_vertical_plane(p0, v0, quantized):
    camera = _camera()
    observations = _exact_flight(camera, p0, v0, 0.5)
    if quantized:
        observations = [Observation(o.t, round(o.u), round(o.v)) for o in observations]
    fit = fit_flight(camera, observations)

    assert fit is not None
    if quantized:
        # Unanchored depth is weakly observed; errors must stay inside the reported 3-sigma.
        errors = [a - b for a, b in zip(fit.p0 + fit.v0, p0 + v0, strict=True)]
        for i, error in enumerate(errors):
            assert abs(error) <= 3 * math.sqrt(fit.covariance[i][i]), i
    else:
        assert fit.p0 == pytest.approx(p0, abs=1e-6)
        assert fit.v0 == pytest.approx(v0, abs=1e-6)


@pytest.mark.parametrize(('p0', 'v0'), MIDDLE_FLIGHTS[:2])
def test_unanchored_middle_flight_with_noise_and_outliers(p0, v0):
    camera = _camera()
    expected = _position(p0, v0, _landing_dt(p0, v0))[:2]
    for data_seed in range(20):
        observations, _, _ = _flight(camera, p0, v0, seed=data_seed, outlier_fraction=0.43)
        fit = fit_flight(camera, observations, seed=data_seed)

        assert fit is not None, data_seed
        assert fit.landing_xyz[:2] == pytest.approx(expected, abs=2.0), data_seed


def test_floor_bound_flight_can_cross_beyond_last_observation():
    camera = _camera()
    p0, v0 = (4.5, 4.0, 2.2), (0.0, 8.0, 4.0)
    observations = _exact_flight(camera, p0, v0, 0.5)
    fit = fit_flight(camera, observations, start_anchor=Anchor(5.0, *p0[:2]))

    assert fit is not None
    assert fit.net_crossing_t == pytest.approx(5.625)
    assert fit.net_crossing_height == pytest.approx(_position(p0, v0, 0.625)[2])
    assert observations[-1].t < fit.net_crossing_t < fit.landing_t


def test_net_crossing_at_segment_boundary_retains_depth_uncertainty():
    camera = _camera()
    net_dt = 0.799999
    p0, v0 = (4.5, 9.0 - 4.0 * net_dt, 2.8), (0.0, 4.0, 1.0)
    observations = _exact_flight(camera, p0, v0, 0.72)
    fit = fit_flight(camera, observations, end_anchor=Anchor(5.8, *_position(p0, v0, 0.8)[:2]))
    assert fit is not None and fit.covariance is not None
    assert fit.net_crossing_t == pytest.approx(5.0 + net_dt, abs=1e-8)
    # Compare against perturbations of the unbounded crossing, including depth terms.
    params = fit.p0 + fit.v0

    def crossing_height(p):
        return _position(p[:3], p[3:], (9.0 - p[1]) / p[4])[2]

    gradient = []
    for i in range(6):
        plus, minus = list(params), list(params)
        plus[i] += 1e-4
        minus[i] -= 1e-4
        gradient.append((crossing_height(plus) - crossing_height(minus)) / 2e-4)
    variance = sum(
        gradient[i] * fit.covariance[i][j] * gradient[j] for i in range(6) for j in range(6)
    )
    assert fit.net_crossing_sigma == pytest.approx(math.sqrt(variance), rel=1e-5)


def test_rising_flight_apex_stops_at_next_contact():
    camera = _camera()
    p0, v0 = (4.5, 6.5, 2.0), (0.0, 4.0, 6.0)
    observations = _exact_flight(camera, p0, v0, 0.27)
    fit = fit_flight(camera, observations, end_anchor=Anchor(5.3, *_position(p0, v0, 0.3)[:2]))
    assert fit is not None
    assert fit.apex_t == pytest.approx(5.3)
    assert fit.apex_height == pytest.approx(_position(p0, v0, 0.3)[2])


def test_invalid_options_raise_even_with_insufficient_observations():
    camera = _camera()
    observations = [Observation(5.0, 640.0, 300.0)]
    with pytest.raises(ValueError, match='seed must be an integer'):
        fit_flight(camera, observations, seed=True)
    with pytest.raises(ValueError, match='end_anchor time must be after start_anchor'):
        fit_flight(camera, observations, start_anchor=Anchor(6, 4, 2), end_anchor=Anchor(5, 4, 3))
    with pytest.raises(ValueError, match='width_px'):
        fit_flight(camera, [{'t': 5, 'u': 640, 'v': 300, 'width_px': None}])
