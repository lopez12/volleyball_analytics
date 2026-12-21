"""Pipeline cache checks and batch behaviour, with fake match contexts (no video, no model)."""

import pytest

from video_ai import pipeline
from video_ai.common import write_json
from video_ai.detect import SCHEMA_VERSION

PROFILE = {'contact_model': 'ravel-vb-013', 'frame_step': 1}
CALIBRATION = {
    't': 1.0,
    'image_size': [1280, 720],
    'points': [
        {'court': [0, 0], 'image': [300, 600]},
        {'court': [9, 0], 'image': [980, 600]},
        {'court': [9, 18], 'image': [800, 220]},
        {'court': [0, 18], 'image': [480, 220]},
    ],
}


def test_cached_detections_are_reused_only_for_the_same_video_window_model_and_step():
    doc = {
        'schema_version': SCHEMA_VERSION,
        'video': 'set1.mp4',
        'window': [10.0, 20.0],
        'model': 'ravel-vb-013',
        'frame_step': 1,
    }
    assert pipeline._stale_detections(doc, 'videos/set1.mp4', [10.0, 20.0], PROFILE) is None
    cpu_low = dict(PROFILE, frame_step=2)
    assert 'frame_step' in pipeline._stale_detections(doc, 'set1.mp4', [10.0, 20.0], cpu_low)
    assert 'video' in pipeline._stale_detections(doc, 'set2.mp4', [10.0, 20.0], PROFILE)


class FakeContext:
    """Set 1 is ready, set 2 has no calibration, set 3 has no video file."""

    def __init__(self, dataset, match_file, teams_dir=None):
        self.dataset = dataset
        self.match_file = match_file

    def set_entry(self, set_index):
        return {} if set_index == 2 else {'court_calibration': CALIBRATION}

    def video(self, set_index):
        if set_index == 3:
            raise FileNotFoundError(f'{self.match_file} set 3: video not found (None)')
        return 'set.mp4'


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, 'MatchContext', FakeContext)
    rallies = [
        {'rally_id': f'01_alpha:s{s}-r1', 'match_file': '01_alpha', 'set': s, 'rally': 1}
        for s in (1, 2, 3)
    ]
    path = tmp_path / 'sample.json'
    write_json(path, {'dataset': 'demo/cup', 'rallies': rallies})
    return path


def test_run_sample_skips_sets_without_video_or_calibration(sample, monkeypatch):
    ran, lines = [], []

    def fake_run_rally(context, rally, *args):
        ran.append(rally)
        return {'contacts': [], 'seconds': 0.0}

    monkeypatch.setattr(pipeline, 'run_rally', fake_run_rally)
    pipeline.run_sample(sample, log=lines.append, sheet=False)
    assert [r['set'] for r in ran] == [1]
    assert [line.split(':')[0] for line in lines if line.startswith('[SKIP]')] == [
        '[SKIP] 01_alpha',
        '[SKIP] 01_alpha',
    ]


def test_run_sample_rejects_an_unknown_rally_id(sample):
    with pytest.raises(ValueError, match='no rally 01_alpha:s9-r1'):
        pipeline.run_sample(sample, only={'01_alpha:s9-r1'})


def test_run_rally_rejects_detections_of_another_resolution(monkeypatch):
    monkeypatch.setattr(pipeline, 'ensure_detections', lambda *args: {'image_size': [1920, 1080]})
    rally = {'rally_id': '01_alpha:s1-r1', 'set': 1, 'start': 2.0}
    context = FakeContext('demo/cup', '01_alpha')
    with pytest.raises(ValueError, match=r'\[1920, 1080\] px but the court calibration'):
        pipeline.run_rally(context, rally, loader=None, params={}, log=lambda *_: None)


def test_the_shared_set_tracker_follows_the_latest_correlation_threshold():
    context = object.__new__(pipeline.MatchContext)  # no manifest or log needed
    context._trackers = {}
    first = context.drift_tracker(1, 'set1.mp4', CALIBRATION, 0.3)
    again = context.drift_tracker(1, 'set1.mp4', CALIBRATION, 0.5)
    assert again is first and again.min_correlation == 0.5
    assert context.drift_tracker(2, 'set2.mp4', CALIBRATION, 0.5) is not first
