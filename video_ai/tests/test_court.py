import pytest

from video_ai.court import (
    Court,
    between_antennae,
    boundary_margin,
    floor_region,
    out_kind,
    side_of,
    solve_homography,
    zone_margin,
    zone_of,
)

POINTS = [
    {'court': [0.0, 0.0], 'image': [-179.0, 593.0]},
    {'court': [9.0, 0.0], 'image': [1840.0, 737.0]},
    {'court': [0.0, 9.0], 'image': [411.0, 376.0]},
    {'court': [9.0, 9.0], 'image': [1092.0, 405.0]},
    {'court': [4.5, 6.0], 'image': [736.7, 428.8]},
]


def test_court_round_trip_and_horizon():
    court = Court({'image_size': [1280, 720], 'points': POINTS})
    assert max(court.reprojection_errors()) < 0.1
    u, v = court.image_point(3.0, 12.0)
    x, y = court.court_point(u, v)
    assert (round(x, 6), round(y, 6)) == (3.0, 12.0)
    # The far end line sits just below the horizon; the horizon is above every court point.
    assert court.horizon_y() < court.image_point(4.5, 18.0)[1]


def test_the_horizon_follows_a_rolled_camera():
    court = Court({'image_size': [1280, 720], 'points': POINTS})
    h = court.to_image
    for j in (0, 1):  # the vanishing points of the lines across and along the court
        u, v = h[0][j] / h[2][j], h[1][j] / h[2][j]
        assert court.horizon_y(u) == pytest.approx(v)
    assert court.horizon_y(0.0) < court.horizon_y() < court.horizon_y(1280.0)


def test_homography_needs_four_independent_points():
    with pytest.raises(ValueError, match='at least 4'):
        solve_homography([((0, 0), (0, 0))] * 3)
    with pytest.raises(ValueError, match='degenerate'):
        solve_homography([((x, 0.0), (10.0 * x, 5.0)) for x in range(4)])


@pytest.mark.parametrize(
    ('x', 'y', 'side', 'zone'),
    [
        (8.0, 1.0, 'near', 1),
        (8.0, 8.0, 'near', 2),
        (4.5, 7.0, 'near', 3),
        (1.0, 8.0, 'near', 4),
        (1.0, 1.0, 'near', 5),
        (4.5, 2.0, 'near', 6),
        # The far team faces the camera: its right is the camera's left.
        (1.0, 17.0, 'far', 1),
        (1.0, 10.0, 'far', 2),
        (8.0, 10.0, 'far', 4),
        (8.0, 17.0, 'far', 5),
        (4.5, 12.5, 'far', 6),
        (4.5, 12.5, 'near', None),
        (-0.5, 3.0, 'near', None),
    ],
)
def test_zones_follow_each_team_view(x, y, side, zone):
    assert zone_of(x, y, side) == zone


def test_side_of():
    assert [side_of(y) for y in (0.0, 8.9, 9.1, 18.0)] == ['near', 'near', 'far', 'far']


@pytest.mark.parametrize(
    ('x', 'y', 'margin', 'kind'),
    [
        (4.5, 9.0, 4.5, None),
        (1.0, 4.0, 1.0, None),
        # Lines are in: a point on any outer line has margin 0.
        (0.0, 5.0, 0.0, None),
        (9.0, 18.0, 0.0, None),
        (4.5, 0.0, 0.0, None),
        (4.5, -0.5, -0.5, 'long'),
        (4.5, 18.3, -0.3, 'long'),
        (-0.2, 12.0, -0.2, 'side'),
        (9.4, 3.0, -0.4, 'side'),
        (-0.3, -0.4, -0.5, 'long_side'),
    ],
)
def test_boundary_margin_and_out_kind(x, y, margin, kind):
    assert boundary_margin(x, y) == pytest.approx(margin)
    assert out_kind(x, y) == kind


@pytest.mark.parametrize(
    ('x', 'y', 'expected'),
    [
        (8.0, 1.0, ('court', None, 'near', 1)),
        (8.0, 17.0, ('court', None, 'far', 5)),
        (4.5, 9.0, ('court', None, 'near', 3)),
        (3.0, 6.0, ('court', None, 'near', 3)),
        (4.5, 18.5, ('out', 'long', 'far', None)),
        (-1.0, 2.0, ('out', 'side', 'near', None)),
    ],
)
def test_floor_region(x, y, expected):
    region = floor_region(x, y)
    assert (region['region'], region['out_kind'], region['side'], region['number']) == expected


def test_zone_margin_is_the_distance_to_the_nearest_zone_border():
    assert zone_margin(4.5, 4.5, 'near') == pytest.approx(1.5)
    assert zone_margin(2.8, 7.0, 'near') == pytest.approx(0.2)
    assert zone_margin(8.6, 17.0, 'far') == pytest.approx(0.4)
    assert zone_margin(4.5, 12.0, 'near') is None


def test_between_antennae():
    assert between_antennae(0.0) and between_antennae(9.0)
    assert not between_antennae(-0.01)
    assert not between_antennae(0.05, radius=0.105)
    assert between_antennae(4.5, radius=0.105)
