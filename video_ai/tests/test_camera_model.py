import math

import pytest

from video_ai.camera_model import (
    Camera,
    camera_report,
    estimate_focal,
    homography_gap,
    resolve_focal,
)
from video_ai.court import LANDMARKS, Court

IMAGE_SIZE = (1280, 720)


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def synthetic_camera(center=(4.3, -4.7, 1.7), target=(4.8, 9.0, 0.4), roll_deg=1.5, f=1080.0):
    """A pinhole camera behind the near end line, looking at the court, slightly rolled."""
    forward = _unit(tuple(t - c for t, c in zip(target, center, strict=True)))
    right = _unit(_cross(forward, (0.0, 0.0, 1.0)))
    down = _cross(forward, right)
    roll = math.radians(roll_deg)
    right, down = (
        tuple(math.cos(roll) * r + math.sin(roll) * d for r, d in zip(right, down, strict=True)),
        tuple(-math.sin(roll) * r + math.cos(roll) * d for r, d in zip(right, down, strict=True)),
    )
    rows = (right, down, forward)
    r1 = tuple(row[0] for row in rows)
    r2 = tuple(row[1] for row in rows)
    t = tuple(-sum(row[k] * center[k] for k in range(3)) for row in rows)
    return Camera(IMAGE_SIZE, f, r1, r2, t)


def calibration_of(camera, names=None):
    """The exact floor calibration a person would click for this camera."""
    names = names or list(LANDMARKS)
    points = []
    for name in names:
        x, y = LANDMARKS[name]
        u, v = camera.project(x, y, 0.0)
        points.append({'court': [x, y], 'image': [u, v]})
    return {'image_size': list(IMAGE_SIZE), 't': 10.0, 'points': points}


def test_synthetic_camera_is_recovered_from_its_floor_calibration():
    truth = synthetic_camera()
    calibration = calibration_of(truth)
    court = Court(calibration)
    assert estimate_focal(court.to_image, court.image_size) == pytest.approx(1080.0, rel=1e-6)
    camera = Camera.from_calibration(calibration, 1080.0)
    for got, want in zip(camera.center, (4.3, -4.7, 1.7), strict=True):
        assert got == pytest.approx(want, abs=1e-6)
    for point in [(0.0, 0.0, 0.0), (4.5, 9.0, 2.24), (7.2, 13.5, 3.1), (1.0, 17.0, 0.11)]:
        assert math.dist(camera.project(*point), truth.project(*point)) < 1e-6
    assert max(camera.floor_residuals(court.points)) < 1e-6
    assert homography_gap(camera, court)['max_px'] < 1e-6


def test_four_points_and_the_closed_form_pose_also_recover_the_camera():
    truth = synthetic_camera(center=(4.6, -3.9, 1.6), roll_deg=-2.0, f=950.0)
    calibration = calibration_of(
        truth, ['near_left_corner', 'near_right_corner', 'near_attack_left', 'near_attack_right']
    )
    court = Court(calibration)
    focal = estimate_focal(court.to_image, court.image_size)
    assert focal == pytest.approx(950.0, rel=1e-6)
    camera = Camera.from_homography(court.to_image, court.image_size, focal)
    assert math.dist(camera.center, (4.6, -3.9, 1.6)) < 1e-6
    assert math.dist(camera.project(4.5, 9.0, 2.24), truth.project(4.5, 9.0, 2.24)) < 1e-6


def test_refinement_absorbs_a_wrong_focal_length_on_the_floor():
    truth = synthetic_camera()
    calibration = calibration_of(truth)
    court = Court(calibration)
    rough = Camera.from_calibration(calibration, 1120.0, refine=False)
    refined = Camera.from_calibration(calibration, 1120.0)
    assert max(refined.floor_residuals(court.points)) < max(rough.floor_residuals(court.points))
    # A 4 % focal error still puts the net tape within a few pixels.
    tape = (4.5, 9.0, 2.24)
    assert math.dist(refined.project(*tape), truth.project(*tape)) < 4.0


def test_rays_and_heights_invert_the_projection():
    camera = synthetic_camera()
    for x, y, z in [(2.0, 3.0, 0.0), (6.5, 11.0, 2.24), (4.5, 16.0, 0.8)]:
        u, v = camera.project(x, y, z)
        back = camera.point_at_height(u, v, z)
        assert math.dist(back, (x, y)) < 1e-9
        direction = camera.ray(u, v)
        to_point = _unit(tuple(p - c for p, c in zip((x, y, z), camera.center, strict=True)))
        assert math.dist(direction, to_point) < 1e-9
    # A ray above the horizon never comes down to the floor in front of the camera.
    assert camera.point_at_height(640.0, 0.0, 0.0) is None
    # Points behind the camera do not project.
    assert camera.project(4.3, -10.0, 1.0) is None


def test_apparent_width_shrinks_with_depth():
    camera = synthetic_camera()
    near = camera.apparent_width(4.5, 3.0, 1.0, 0.21)
    far = camera.apparent_width(4.5, 15.0, 1.0, 0.21)
    assert near == pytest.approx(1080.0 * 0.21 / camera.depth(4.5, 3.0, 1.0))
    assert near > 2.5 * far


def test_focal_is_undetermined_for_a_camera_looking_straight_down():
    points = [
        {'court': [x, y], 'image': [100.0 + 50.0 * x, 50.0 + 30.0 * y]}
        for x, y in [(0, 0), (9, 0), (0, 18), (9, 18)]
    ]
    court = Court({'image_size': [1280, 720], 'points': points})
    assert estimate_focal(court.to_image, court.image_size) is None


def test_resolve_focal_prefers_the_manifest_and_warns_on_spread():
    first = calibration_of(synthetic_camera(f=1080.0))
    second = calibration_of(synthetic_camera(center=(4.5, -5.0, 1.8), f=1250.0))
    manifest = {
        'sets': [
            {'index': 1, 'court_calibration': first},
            {'index': 2, 'court_calibration': second},
            {'index': 3, 'court_calibration': None},
        ]
    }
    resolved = resolve_focal(manifest)
    assert resolved['source'] == 'estimate'
    assert resolved['focal_px'] == pytest.approx((1080.0 + 1250.0) / 2.0, rel=1e-6)
    assert set(resolved['estimates']) == {1, 2}
    assert 'differ by' in resolved['warning']
    manifest['camera'] = {'focal_px': 1100}
    resolved = resolve_focal(manifest)
    assert (resolved['focal_px'], resolved['source']) == (1100.0, 'manifest')
    assert resolve_focal({'sets': []})['warning'].startswith('no focal length')


def test_camera_report_locates_the_net_tape():
    truth = synthetic_camera()
    report = camera_report(calibration_of(truth), 1080.0, 2.24)
    assert report['center_m'] == [4.3, -4.7, 1.7]
    assert report['residual_max_px'] == 0.0
    assert report['tilt_deg'] > 0
    u, v = truth.project(4.5, 9.0, 2.24)
    assert report['net_tape_px'][1] == [round(u), round(v)]


def test_an_off_axis_camera_with_the_near_corner_behind_it_is_recovered():
    # Beside the court, looking across it: the near-left corner is behind the image plane, so
    # its depth cannot choose the homography's sign.
    truth = synthetic_camera(center=(-1.0, 2.0, 2.0), target=(4.5, 11.0, 0.0), roll_deg=0.0)
    assert truth.depth(0.0, 0.0, 0.0) < 0
    visible = []
    for name, (x, y) in LANDMARKS.items():
        p = truth.project(x, y, 0.0)
        if p is not None and 0 <= p[0] <= IMAGE_SIZE[0] and 0 <= p[1] <= IMAGE_SIZE[1]:
            visible.append(name)
    assert len(visible) >= 4
    camera = Camera.from_calibration(calibration_of(truth, visible), 1080.0)
    assert math.dist(camera.center, (-1.0, 2.0, 2.0)) < 1e-6
    # The pose is a proper rotation: orthonormal axes with a right-handed (det +1) frame.
    axes = (camera.r1, camera.r2, camera.r3)
    for i, a in enumerate(axes):
        for j, b in enumerate(axes):
            assert sum(p * q for p, q in zip(a, b, strict=True)) == pytest.approx(
                1.0 if i == j else 0.0, abs=1e-9
            )
    det = sum(p * q for p, q in zip(camera.r1, _cross(camera.r2, camera.r3), strict=True))
    assert det == pytest.approx(1.0, abs=1e-9)


def test_a_mirrored_calibration_is_rejected():
    calibration = calibration_of(synthetic_camera())
    for point in calibration['points']:
        point['court'][0] = 9.0 - point['court'][0]  # left and right swapped
    with pytest.raises(ValueError, match='mirrored'):
        Camera.from_calibration(calibration, 1080.0)


def test_a_degenerate_homography_is_rejected():
    for value in (0.0, float('nan')):
        homography = [[value] * 3 for _ in range(3)]
        with pytest.raises(ValueError, match='degenerate'):
            Camera.from_homography(homography, IMAGE_SIZE, 1080.0)


@pytest.mark.parametrize('focal', [0, -1080.0, float('nan'), float('inf'), True, '1080', None])
def test_a_focal_length_must_be_a_positive_finite_number(focal):
    court = Court(calibration_of(synthetic_camera()))
    with pytest.raises(ValueError, match='focal length'):
        Camera.from_homography(court.to_image, court.image_size, focal)
    with pytest.raises(ValueError, match='focal length'):
        Camera(IMAGE_SIZE, focal, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 5.0))
