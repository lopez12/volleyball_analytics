"""Model registry, machine profiles and verified downloads (no onnxruntime needed)."""

import hashlib
import io
import json
from types import SimpleNamespace

import pytest

from video_ai import runtime
from video_ai.runtime import (
    PROFILE_ENV,
    create_session,
    fetch_models,
    load_profiles,
    load_registry,
    select_profile,
    verify_model,
)

PROFILES = {
    'default': 'auto',
    'auto': [['CUDAExecutionProvider', 'gpu'], ['CPUExecutionProvider', 'cpu']],
    'profiles': {
        'cpu': {'providers': ['CPUExecutionProvider'], 'frame_step': 1},
        'gpu': {'providers': ['CUDAExecutionProvider', 'CPUExecutionProvider'], 'frame_step': 1},
    },
}
CONTENT = b'weights'
REGISTRY = {
    'demo': {
        'license': 'MIT',
        'files': [
            {
                'name': 'demo.onnx',
                'url': 'https://example.invalid/demo.onnx',
                'size': len(CONTENT),
                'sha256': hashlib.sha256(CONTENT).hexdigest(),
            }
        ],
    }
}


def test_shipped_profiles_name_registered_models():
    registry = load_registry()
    for name, profile in load_profiles()['profiles'].items():
        assert profile['contact_model'] in registry, name
        assert profile['jersey_model'] in registry, name


def test_auto_picks_the_first_available_provider(monkeypatch):
    monkeypatch.delenv(PROFILE_ENV, raising=False)
    name, _, providers = select_profile(PROFILES, None, ['CPUExecutionProvider'])
    assert (name, providers) == ('cpu', ['CPUExecutionProvider'])
    name, _, providers = select_profile(
        PROFILES, 'auto', ['CUDAExecutionProvider', 'CPUExecutionProvider']
    )
    assert (name, providers) == ('gpu', ['CUDAExecutionProvider', 'CPUExecutionProvider'])
    monkeypatch.setenv(PROFILE_ENV, 'cpu')
    name, _, _ = select_profile(PROFILES, None, ['CUDAExecutionProvider', 'CPUExecutionProvider'])
    assert name == 'cpu'


@pytest.mark.parametrize(
    ('name', 'available', 'text'),
    [
        ('huge', ['CPUExecutionProvider'], 'unknown profile'),
        ('gpu', ['DmlExecutionProvider'], 'needs one of'),
    ],
)
def test_select_profile_errors(name, available, text):
    with pytest.raises(ValueError, match=text):
        select_profile(PROFILES, name, available)


def test_fetch_models_keeps_only_verified_files(tmp_path):
    logs = []
    fetch_models(
        registry=REGISTRY,
        directory=tmp_path,
        opener=lambda url: io.BytesIO(CONTENT),
        log=logs.append,
    )
    assert verify_model('demo', REGISTRY, tmp_path) == []
    fetch_models(registry=REGISTRY, directory=tmp_path, opener=None, log=logs.append)
    assert logs[-1] == 'ok      demo.onnx'

    other = tmp_path / 'other'
    with pytest.raises(ValueError, match='expected 7 bytes'):
        fetch_models(
            registry=REGISTRY,
            directory=other,
            opener=lambda url: io.BytesIO(b'evil'),
            log=logs.append,
        )
    assert list(other.iterdir()) == []
    assert 'is missing' in verify_model('demo', REGISTRY, other)[0]


def test_fetch_models_returns_the_verified_files(tmp_path):
    paths = fetch_models(
        registry=REGISTRY, directory=tmp_path, opener=lambda url: io.BytesIO(CONTENT), log=print
    )
    assert paths == [tmp_path / 'demo.onnx']
    assert fetch_models(['demo'], registry=REGISTRY, directory=tmp_path, log=print) == paths


def test_fetch_models_with_an_empty_list_fetches_nothing(tmp_path):
    def opener(url):
        raise AssertionError(f'unexpected download of {url}')

    target = tmp_path / 'models'
    logs = []
    assert (
        fetch_models([], registry=REGISTRY, directory=target, opener=opener, log=logs.append) == []
    )
    assert logs == []
    assert not target.exists()
    with pytest.raises(ValueError, match="unknown model 'nope'"):
        fetch_models(['nope'], registry=REGISTRY, directory=target, opener=opener)
    assert not target.exists()


def _registry_file(tmp_path, **changes):
    item = {**REGISTRY['demo']['files'][0], **changes}
    path = tmp_path / 'models.json'
    path.write_text(
        json.dumps({'models': {'demo': {'license': 'MIT', 'files': [item]}}}), encoding='utf-8'
    )
    return path


def test_load_registry_accepts_a_complete_entry(tmp_path):
    assert list(load_registry(_registry_file(tmp_path))) == ['demo']


@pytest.mark.parametrize(
    'changes',
    [
        {'name': '../demo.onnx'},
        {'name': 'sub/demo.onnx'},
        {'name': 'sub\\demo.onnx'},
        {'name': 'C:demo.onnx'},
        {'name': '..'},
        {'name': ''},
        {'name': 7},
        {'url': 'http://example.invalid/demo.onnx'},
        {'url': None},
        {'size': 0},
        {'size': -7},
        {'size': True},
        {'size': '7'},
        {'size': 7.0},
        {'sha256': list(hashlib.sha256(CONTENT).hexdigest())},
        {'sha256': hashlib.sha256(CONTENT).hexdigest().upper()},
        {'sha256': None},
    ],
)
def test_load_registry_rejects_unsafe_or_incomplete_file_entries(tmp_path, changes):
    with pytest.raises(ValueError, match='invalid file entry'):
        load_registry(_registry_file(tmp_path, **changes))


def test_load_registry_rejects_a_non_object_file_entry(tmp_path):
    path = tmp_path / 'models.json'
    path.write_text(
        json.dumps({'models': {'demo': {'license': 'MIT', 'files': ['demo.onnx']}}}),
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='invalid file entry'):
        load_registry(path)


class _FakeSession:
    def __init__(self, path, sess_options, providers, active):
        self.path, self.options, self.requested = path, sess_options, providers
        self._active = active

    def get_providers(self):
        return list(self._active)


def _fake_ort(active, preload=None):
    """A stand-in for the onnxruntime module: records sessions and preload_dlls calls."""
    calls = []

    def inference_session(path, sess_options, providers):
        session = _FakeSession(path, sess_options, providers, active)
        calls.append(('session', session))
        return session

    ort = SimpleNamespace(
        SessionOptions=SimpleNamespace,
        GraphOptimizationLevel=SimpleNamespace(ORT_ENABLE_ALL='all'),
        ExecutionMode=SimpleNamespace(ORT_SEQUENTIAL='sequential'),
        InferenceSession=inference_session,
        calls=calls,
    )
    if preload is not None:

        def preload_dlls():
            calls.append(('preload', None))
            preload()

        ort.preload_dlls = preload_dlls
    return ort


CUDA = ['CUDAExecutionProvider', 'CPUExecutionProvider']


def test_create_session_preloads_cuda_dlls_and_quiets_onnxruntime(monkeypatch):
    ort = _fake_ort(CUDA, preload=lambda: None)
    monkeypatch.setattr(runtime, 'import_onnxruntime', lambda: ort)
    logs = []
    session, active = create_session('m.onnx', CUDA, threads=4, log=logs.append)
    assert [name for name, _ in ort.calls] == ['preload', 'session']
    assert active == CUDA
    assert session.options.log_severity_level == 3
    assert session.options.intra_op_num_threads == 4
    assert logs == []


def test_create_session_logs_a_failed_preload_and_the_cpu_fallback(monkeypatch):
    def broken():
        raise OSError('cudnn64_9.dll not found')

    ort = _fake_ort(['CPUExecutionProvider'], preload=broken)
    monkeypatch.setattr(runtime, 'import_onnxruntime', lambda: ort)
    logs = []
    _, active = create_session('m.onnx', CUDA, log=logs.append)
    assert active == ['CPUExecutionProvider']
    assert len(logs) == 2
    assert 'preload_dlls() failed (cudnn64_9.dll not found)' in logs[0]
    assert logs[1] == (
        'warning: m.onnx requested CUDAExecutionProvider but runs on CPUExecutionProvider'
    )


def test_create_session_skips_preload_without_cuda_or_without_support(monkeypatch):
    ort = _fake_ort(['CPUExecutionProvider'], preload=lambda: None)
    monkeypatch.setattr(runtime, 'import_onnxruntime', lambda: ort)
    logs = []
    create_session('m.onnx', ['CPUExecutionProvider'], log=logs.append)
    assert [name for name, _ in ort.calls] == ['session']

    old = _fake_ort(CUDA)  # onnxruntime < 1.21 has no preload_dlls
    monkeypatch.setattr(runtime, 'import_onnxruntime', lambda: old)
    _, active = create_session('m.onnx', CUDA, log=logs.append)
    assert active == CUDA
    assert logs == []
