import json
import sys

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


def test_vfr_note_describes_frame_over_fps_timing():
    summary = summarize_probe(FFPROBE_1080P60)
    summary['vfr'] = True
    [(severity, field, message)] = check_probe(summary)
    assert (severity, field) == (INFO, 'vfr')
    assert 'frame/fps' in message
    assert 'timestamps' not in message


def test_run_replaces_undecodable_output_bytes():
    # Not valid UTF-8 (e.g. a cp1252 file name in ffprobe's output) must not raise.
    script = 'import sys; sys.stdout.buffer.write(b"caf\\xe9 ok")'
    assert probe._run([sys.executable, '-c', script]) == 'caf\ufffd ok'
    with pytest.raises(ProbeError, match='boom'):
        probe._run([sys.executable, '-c', 'import sys; sys.exit("boom")'])


def test_probe_video_with_a_fake_ffprobe(monkeypatch):
    outputs = [json.dumps(FFPROBE_1080P60), '\n'.join(f'{i / 59.94:.6f},' for i in range(300))]
    calls = []

    def fake_run(args):
        calls.append(args)
        return outputs[len(calls) - 1]

    monkeypatch.setattr(probe, '_run', fake_run)
    summary = probe.probe_video('set1.mp4', ffprobe='ffprobe')
    assert (summary['fps'], summary['vfr'], summary['width']) == (59.94, False, 1920)
    assert [args[0] for args in calls] == ['ffprobe', 'ffprobe']


@pytest.mark.parametrize('output', ['', 'not json', '{"streams": [', '[1, 2]'])
def test_probe_video_reports_unreadable_ffprobe_json_as_probe_error(monkeypatch, output):
    monkeypatch.setattr(probe, '_run', lambda args: output)
    with pytest.raises(ProbeError, match='ffprobe printed'):
        probe.probe_video('set1.mp4', ffprobe='ffprobe')
