import pytest

from video_ai import probe
from video_ai.common import WARN
from video_ai.probe import INFO, ProbeError, check_probe, packet_vfr, summarize_probe

FFPROBE_1080P60 = {
    'streams': [
        {
            'codec_type': 'video',
            'codec_name': 'h264',
            'width': 1920,
            'height': 1080,
            'r_frame_rate': '60000/1001',
            'avg_frame_rate': '60000/1001',
            'duration': '1262.395000',
        },
        {'codec_type': 'audio', 'codec_name': 'aac'},
    ],
    'format': {'duration': '1262.400000'},
}


def test_summary_of_a_good_recording_passes():
    summary = summarize_probe(FFPROBE_1080P60, [i / 59.94 for i in range(300)])
    assert summary == {
        'width': 1920,
        'height': 1080,
        'fps': 59.94,
        'avg_fps': 59.94,
        'r_fps': 59.94,
        'vfr': False,
        'duration_s': 1262.395,
        'video_codec': 'h264',
        'has_audio': True,
        'audio_codec': 'aac',
    }
    assert check_probe(summary) == []


def test_low_resolution_low_fps_phone_recording_warns():
    info = {
        'streams': [
            {
                'codec_type': 'video',
                'codec_name': 'hevc',
                'width': 720,
                'height': 1280,
                'r_frame_rate': '30/1',
                'avg_frame_rate': '25/1',
            }
        ],
        'format': {'duration': '600.0'},
    }
    summary = summarize_probe(info)
    assert (summary['fps'], summary['vfr'], summary['has_audio'], summary['duration_s']) == (
        25.0,
        True,
        False,
        600.0,
    )
    findings = [(severity, field) for severity, field, _ in check_probe(summary)]
    assert findings == [(WARN, 'resolution'), (WARN, 'fps'), (INFO, 'vfr'), (INFO, 'audio')]


def test_30_fps_is_accepted_with_a_hint():
    summary = summarize_probe(FFPROBE_1080P60)
    summary['fps'] = 29.97
    assert [(s, f) for s, f, _ in check_probe(summary)] == [(INFO, 'fps')]


def test_packet_vfr_detection():
    assert packet_vfr([i / 30 for i in range(5)]) is None
    assert packet_vfr([i / 30 for i in range(100)]) is False
    irregular = [0.0]
    for i in range(99):
        irregular.append(irregular[-1] + (1 / 30 if i % 5 else 1 / 12))
    assert packet_vfr(irregular) is True


def test_missing_video_stream_and_missing_ffprobe(monkeypatch):
    with pytest.raises(ProbeError, match='no video stream'):
        summarize_probe({'streams': [{'codec_type': 'audio'}]})
    monkeypatch.setattr(probe.shutil, 'which', lambda name: None)
    with pytest.raises(ProbeError, match='winget install Gyan.FFmpeg'):
        probe.probe_video('set1.mp4')
