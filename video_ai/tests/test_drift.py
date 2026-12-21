"""Camera drift correction (``camera.DriftTracker``) with the image work faked out."""

import pytest

from video_ai import camera

CALIBRATION = {
    't': 12.0,
    'image_size': [1280, 720],
    'points': [
        {'court': [0, 0], 'image': [300, 600]},
        {'court': [9, 0], 'image': [980, 600]},
        {'court': [9, 18], 'image': [800, 220]},
        {'court': [0, 18], 'image': [480, 220]},
    ],
}
SHIFT = [[1.0, 0.0, 20.0], [0.0, 1.0, 0.0]]


@pytest.fixture
def ecc(monkeypatch):
    """Fake the background frames and make ECC return a 20 px shift at ``ecc.correlation``."""
    calls = []
    monkeypatch.setattr(camera, 'background_frame', lambda *args: calls.append(args[1]) or 'bg')

    def estimate(reference, current, court=None):
        return SHIFT, ecc.correlation

    monkeypatch.setattr(camera, 'estimate_drift', estimate)
    ecc.correlation = 0.9
    ecc.calls = calls
    return ecc


def test_drift_tracker_needs_the_calibration_time():
    with pytest.raises(ValueError, match='"t"'):
        camera.DriftTracker('set1.mp4', {k: v for k, v in CALIBRATION.items() if k != 't'})


def test_court_at_and_the_stored_record_gate_on_the_same_rounded_correlation(ecc):
    # 0.44996 is stored as 0.45: trusted live and when the rally is rebuilt from its record.
    ecc.correlation = 0.44996
    tracker = camera.DriftTracker('set1.mp4', CALIBRATION, min_correlation=0.45)
    court, info = tracker.court_at(100.0)
    assert court.image_point(0, 0) == pytest.approx((320, 600))
    record = camera.drift_record('01_alpha:s1-r4', 100.0, CALIBRATION, info, None, 0.45, 'set1.mp4')
    rebuilt, _ = camera.court_from_record(CALIBRATION, record)
    assert rebuilt.image_point(0, 0) == pytest.approx(court.image_point(0, 0))


@pytest.mark.parametrize('t', [float('nan'), float('inf'), None, True, '100'])
def test_court_at_rejects_a_time_that_is_not_a_finite_number(ecc, t):
    tracker = camera.DriftTracker('set1.mp4', CALIBRATION)
    with pytest.raises(ValueError, match='finite number'):
        tracker.court_at(t)
    assert ecc.calls == []


def test_drift_tracker_moves_the_court_only_for_a_trusted_registration(ecc):
    tracker = camera.DriftTracker('set1.mp4', CALIBRATION, min_correlation=0.45)
    court, info = tracker.court_at(100.0)
    assert court.image_point(0, 0) == pytest.approx((320, 600))
    assert (info['shift_px'], info['correlation']) == (20.0, 0.9)

    ecc.correlation = 0.3
    court, info = tracker.court_at(200.0)
    assert court is tracker.court and info['correlation'] == 0.3
    assert ecc.calls.count(10.0) == 1  # the reference background is read once
