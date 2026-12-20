import pytest

from video_ai import pipeline
from video_ai.camera import drift_record, drifted_calibration, record_matches
from video_ai.common import read_json, write_json

CALIBRATION = {
    'image_size': [1280, 720],
    't': 12.0,
    'points': [
        {'court': [0.0, 0.0], 'image': [-179.0, 593.0]},
        {'court': [9.0, 0.0], 'image': [1840.0, 737.0]},
        {'court': [0.0, 9.0], 'image': [411.0, 376.0]},
        {'court': [9.0, 9.0], 'image': [1092.0, 405.0]},
    ],
}
WARP = [[1.0, 0.0, 6.0], [0.0, 1.0, -3.0]]
RALLY = {'rally_id': '01_alpha:s1-r4', 'start': 95.25}


def test_stored_drift_is_reused_without_the_video(tmp_path):
    info = {'warp': WARP, 'correlation': 0.91, 'shift_px': 6.7}
    path = pipeline.camera_record_path('nova/cup', RALLY['rally_id'], tmp_path)
    write_json(path, drift_record(RALLY['rally_id'], RALLY['start'], CALIBRATION, info))
    assert path.name == 's1-r4.camera.json'
    court, drift = pipeline.ensure_drift(
        'nova/cup', RALLY, None, CALIBRATION, work_dir=tmp_path, log=None
    )
    assert drift == info
    expected = drifted_calibration(CALIBRATION, WARP)['points'][2]['image']
    assert court.image_point(0.0, 9.0) == pytest.approx(expected, abs=1e-6)


def test_a_failed_estimate_keeps_the_set_calibration(tmp_path):
    record = drift_record(
        RALLY['rally_id'], RALLY['start'], CALIBRATION, {'correlation': 0.0}, 'no frames'
    )
    assert record['warp'] == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    write_json(pipeline.camera_record_path('nova/cup', RALLY['rally_id'], tmp_path), record)
    court, drift = pipeline.ensure_drift(
        'nova/cup', RALLY, None, CALIBRATION, work_dir=tmp_path, log=None
    )
    assert drift['correlation'] == 0.0
    assert court.image_point(0.0, 9.0) == pytest.approx((411.0, 376.0), abs=1e-6)


def test_an_untrusted_record_keeps_the_set_calibration_and_follows_the_threshold(tmp_path):
    info = {'warp': WARP, 'correlation': 0.4, 'shift_px': 6.7}
    path = pipeline.camera_record_path('nova/cup', RALLY['rally_id'], tmp_path)
    write_json(path, drift_record(RALLY['rally_id'], RALLY['start'], CALIBRATION, info, None, 0.45))
    court, drift = pipeline.ensure_drift(
        'nova/cup', RALLY, None, CALIBRATION, work_dir=tmp_path, log=None, min_correlation=0.45
    )
    assert drift['correlation'] == 0.4
    assert court.image_point(0.0, 9.0) == pytest.approx((411.0, 376.0), abs=1e-6)

    # A lower threshold is written into the record without the video, and the warp applies.
    court, _ = pipeline.ensure_drift(
        'nova/cup', RALLY, None, CALIBRATION, work_dir=tmp_path, log=None, min_correlation=0.3
    )
    assert read_json(path)['min_correlation'] == 0.3
    expected = drifted_calibration(CALIBRATION, WARP)['points'][2]['image']
    assert court.image_point(0.0, 9.0) == pytest.approx(expected, abs=1e-6)


def test_records_belong_to_one_rally_start_and_calibration():
    record = drift_record(RALLY['rally_id'], RALLY['start'], CALIBRATION, {'correlation': 0.8})
    assert record_matches(record, 95.25, CALIBRATION)
    assert not record_matches(record, 96.0, CALIBRATION)
    moved = {**CALIBRATION, 'points': [*CALIBRATION['points'][:3], CALIBRATION['points'][0]]}
    assert not record_matches(record, 95.25, moved)
    assert not record_matches(record, 95.25, {**CALIBRATION, 't': 30.0})
    assert not record_matches({**record, 'schema_version': 99}, 95.25, CALIBRATION)
