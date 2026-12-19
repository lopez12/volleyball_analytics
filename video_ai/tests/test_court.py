import pytest

from video_ai.court import Court, side_of, solve_homography, zone_of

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
