"""Model registry, machine profiles and verified downloads (no onnxruntime needed)."""

import hashlib
import io

import pytest

from video_ai.runtime import (
    PROFILE_ENV,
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
