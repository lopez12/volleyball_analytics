"""Contact-model plumbing that needs no model, OpenCV or onnxruntime (fakes stand in)."""

import gzip
import hashlib
import json
from types import SimpleNamespace

import pytest

from video_ai import detect
from video_ai.detect import ContactModel, detect_window, read_detections, write_detections

ALL_OUTPUTS = [
    'logits',
    'boxes',
    'temporal_association',
    'query_vectors',
    'head_point_norm',
    'body_point_logits',
    'body_point_offset',
    'ball_grid',
    'ball_size',
    'action_logits',
    'action_actor_logits',
]


def _fake_release(tmp_path, output_names):
    """A registered model whose .onnx is a placeholder and whose sidecar is real JSON."""
    onnx = b'not a real model'
    sidecar = json.dumps(
        {
            'config': {
                'image_width': 640,
                'image_height': 360,
                'input_channels': 3,
                'clip_length': 9,
            },
            'input_name': 'frames',
            'output_names': output_names,
            'action_names': ['Touch', 'none'],
        }
    ).encode('utf-8')
    files = []
    for name, content in (('fake.onnx', onnx), ('fake.json', sidecar)):
        (tmp_path / name).write_bytes(content)
        files.append(
            {
                'name': name,
                'url': f'https://example.invalid/{name}',
                'size': len(content),
                'sha256': hashlib.sha256(content).hexdigest(),
            }
        )
    return {'fake': {'license': 'MIT', 'files': files}}


def test_contact_model_requests_only_the_decoded_outputs(tmp_path, monkeypatch):
    registry = _fake_release(tmp_path, ALL_OUTPUTS)
    sessions = []

    def fake_create_session(path, providers, threads=0):
        sessions.append((path.name, providers, threads))
        return SimpleNamespace(), ['CPUExecutionProvider']

    monkeypatch.setattr(detect, 'create_session', fake_create_session)
    model = ContactModel(
        'fake', ['CUDAExecutionProvider', 'CPUExecutionProvider'], 2, registry, tmp_path
    )
    assert model.output_names == ['logits', 'boxes', 'ball_grid', 'ball_size', 'action_logits']
    assert model.active_provider == 'CPUExecutionProvider'
    assert (model.clip_length, model.touch_channel) == (9, 0)
    assert sessions == [('fake.onnx', ['CUDAExecutionProvider', 'CPUExecutionProvider'], 2)]


def test_contact_model_rejects_a_release_without_boxes(tmp_path, monkeypatch):
    registry = _fake_release(tmp_path, ['logits', 'ball_grid'])
    monkeypatch.setattr(detect, 'create_session', lambda *a, **k: pytest.fail('no session'))
    with pytest.raises(ValueError, match='has no boxes output'):
        ContactModel('fake', ['CPUExecutionProvider'], registry=registry, directory=tmp_path)


class _FakeCapture:
    """cv2.VideoCapture over ``count`` blank 'frames' at 30 fps."""

    def __init__(self, count):
        self.count, self.position = count, 0

    def isOpened(self):
        return True

    def get(self, prop):
        return {'fps': 30.0, 'count': float(self.count)}[prop]

    def set(self, prop, value):
        self.position = int(value)

    def read(self):
        if self.position >= self.count:
            return False, None
        self.position += 1
        return True, SimpleNamespace(shape=(720, 1280, 3))

    def release(self):
        pass


def test_detect_window_logs_the_active_provider_and_survives_a_zero_elapsed_time(monkeypatch):
    fake_cv2 = SimpleNamespace(
        VideoCapture=lambda path: _FakeCapture(60),
        CAP_PROP_FPS='fps',
        CAP_PROP_FRAME_COUNT='count',
        CAP_PROP_POS_FRAMES='pos',
    )
    monkeypatch.setattr(detect, '_deps', lambda: (fake_cv2, None))
    monkeypatch.setattr(detect, 'time', SimpleNamespace(perf_counter=lambda: 12.5))
    model = SimpleNamespace(
        clip_length=4,
        model_id='fake',
        active_provider='CUDAExecutionProvider',
        infer=lambda frames: [{'p': [], 'b': None} for _ in frames],
    )
    logs = []
    doc = detect_window('set1.mp4', 1.0, 1.3, model, frame_step=1, log=logs.append)
    assert [record['f'] for record in doc['frames']] == list(range(30, 40))
    assert (doc['fps'], doc['image_size'], doc['window']) == (30.0, [1280, 720], [1.0, 1.3])
    assert logs == ['  detected 10 frames in 0.0s (fps n/a, provider CUDAExecutionProvider)']


def test_speed_line():
    model = SimpleNamespace(active_provider='DmlExecutionProvider')
    assert detect._speed_line(90, 3.0, model) == (
        '  detected 90 frames in 3.0s (30 fps, provider DmlExecutionProvider)'
    )
    assert detect._speed_line(5, -0.1, SimpleNamespace()).endswith('(fps n/a, provider unknown)')


def test_write_detections_is_atomic(tmp_path):
    path = tmp_path / 'rallies' / 's1-r5.json.gz'
    doc = {'schema_version': 1, 'frames': [{'f': 1, 'p': [], 'b': None}]}
    write_detections(path, doc)
    assert read_detections(path) == doc
    assert [p.name for p in path.parent.iterdir()] == ['s1-r5.json.gz']

    with pytest.raises(TypeError):
        write_detections(path, {'frames': [object()]})
    assert read_detections(path) == doc
    assert [p.name for p in path.parent.iterdir()] == ['s1-r5.json.gz']

    write_detections(path, {**doc, 'frames': []})
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        assert json.load(f) == {'schema_version': 1, 'frames': []}
    assert [p.name for p in path.parent.iterdir()] == ['s1-r5.json.gz']
