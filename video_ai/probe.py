"""``probe``: check that a set video is good enough for contact detection (needs ffprobe).

Reports resolution, frame rate, variable-frame-rate (VFR) suspicion, duration, codecs and audio,
and warns below the configured minimums. ffprobe is part of FFmpeg and is only needed for this
command; everything else in video_ai's standard-library part runs without it.
"""

import json
import shutil
import statistics
import subprocess
from fractions import Fraction

from video_ai.common import WARN

INFO = 'INFO'
MIN_SHORT_SIDE = 1080
MIN_FPS = 30.0
PREFERRED_FPS = 60.0
VFR_SAMPLE_S = 30
INSTALL_HINT = (
    'ffprobe (part of FFmpeg) was not found on PATH. Install FFmpeg, e.g. '
    '"winget install Gyan.FFmpeg" on Windows or "pacman -S mingw-w64-ucrt-x86_64-ffmpeg" in '
    'MSYS2 UCRT64, then open a new terminal.'
)


class ProbeError(RuntimeError):
    """ffprobe is missing or could not read the file."""


def parse_rate(text):
    """Parse an ffprobe rate such as ``'30000/1001'``; returns None for missing/zero rates."""
    try:
        rate = Fraction(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return float(rate) if rate > 0 else None


def packet_vfr(times, tolerance=0.2, max_share=0.02):
    """Return True when frame intervals vary more than encoder jitter explains.

    Args:
        times (list[float]): Video packet presentation times (any order).
        tolerance (float): Relative deviation from the median interval counted as irregular.
        max_share (float): Share of irregular intervals above which the video counts as VFR.

    Returns:
        bool | None: None when there are too few packets to decide.
    """
    ordered = sorted(times)
    deltas = [b - a for a, b in zip(ordered, ordered[1:], strict=False) if b > a]
    if len(deltas) < 10:
        return None
    median = statistics.median(deltas)
    irregular = sum(abs(d - median) > tolerance * median for d in deltas)
    return irregular / len(deltas) > max_share


def summarize_probe(info, packet_times=None):
    """Summarize ``ffprobe -show_streams -show_format`` JSON (plus optional packet times).

    Returns:
        dict: width, height, fps, avg_fps, r_fps, vfr, duration_s, video_codec, has_audio,
            audio_codec.

    Raises:
        ProbeError: The file has no video stream.
    """
    streams = info.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'), None)
    if video is None:
        raise ProbeError('no video stream found')
    audio = next((s for s in streams if s.get('codec_type') == 'audio'), None)
    r_fps = parse_rate(video.get('r_frame_rate'))
    avg_fps = parse_rate(video.get('avg_frame_rate'))
    vfr = packet_vfr(packet_times) if packet_times else None
    if r_fps and avg_fps and abs(r_fps - avg_fps) / r_fps > 0.01:
        vfr = True
    duration = video.get('duration') or info.get('format', {}).get('duration')
    try:
        duration = round(float(duration), 3)
    except (TypeError, ValueError):
        duration = None
    return {
        'width': video.get('width'),
        'height': video.get('height'),
        'fps': round(avg_fps or r_fps, 3) if (avg_fps or r_fps) else None,
        'avg_fps': round(avg_fps, 3) if avg_fps else None,
        'r_fps': round(r_fps, 3) if r_fps else None,
        'vfr': vfr,
        'duration_s': duration,
        'video_codec': video.get('codec_name'),
        'has_audio': audio is not None,
        'audio_codec': audio.get('codec_name') if audio else None,
    }


def check_probe(
    summary, min_short_side=MIN_SHORT_SIDE, min_fps=MIN_FPS, preferred_fps=PREFERRED_FPS
):
    """Return ``(severity, field, message)`` findings for a probe summary."""
    issues = []
    width, height, fps = summary['width'], summary['height'], summary['fps']
    if width and height and min(width, height) < min_short_side:
        issues.append(
            (
                WARN,
                'resolution',
                f'{width}x{height} is below {min_short_side}p; jersey numbers may be unreadable',
            )
        )
    if fps is None:
        issues.append((WARN, 'fps', 'frame rate unknown'))
    elif fps < min_fps * 0.99:
        issues.append(
            (WARN, 'fps', f'{fps:g} fps is below {min_fps:g}; fast contacts will be missed')
        )
    elif fps < preferred_fps * 0.99:
        issues.append(
            (INFO, 'fps', f'{fps:g} fps works; {preferred_fps:g} fps tracks the ball better')
        )
    if summary['vfr']:
        issues.append(
            (
                INFO,
                'vfr',
                'variable frame rate: times are computed as frame/fps and may drift slightly; '
                're-encode at a constant frame rate for exact timing',
            )
        )
    if not summary['has_audio']:
        issues.append(
            (INFO, 'audio', 'no audio track; contact detection will not use audio onsets')
        )
    return issues


def _run(args):
    """Run a command and return its stdout as text (undecodable bytes are replaced).

    Raises:
        ProbeError: The command cannot start or exits with a non-zero status.
    """
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, check=False, encoding='utf-8', errors='replace'
        )
    except OSError as exc:
        raise ProbeError(f'cannot run ffprobe: {exc}') from exc
    if result.returncode != 0:
        raise ProbeError(result.stderr.strip() or f'ffprobe exited with {result.returncode}')
    return result.stdout


def probe_video(path, ffprobe=None):
    """Run ffprobe on a video and return its summary (see ``summarize_probe``).

    Raises:
        ProbeError: ffprobe is missing, the file cannot be read or ffprobe's output is not
            valid JSON.
    """
    ffprobe = ffprobe or shutil.which('ffprobe')
    if not ffprobe:
        raise ProbeError(INSTALL_HINT)
    path = str(path)
    output = _run(
        [ffprobe, '-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', path]
    )
    try:
        info = json.loads(output)
    except json.JSONDecodeError as exc:
        raise ProbeError(f'ffprobe printed invalid JSON for {path}: {exc}') from exc
    if not isinstance(info, dict):
        raise ProbeError(f'ffprobe printed unexpected JSON for {path}')
    packets = _run(
        [
            ffprobe,
            '-v',
            'error',
            '-select_streams',
            'v:0',
            '-read_intervals',
            f'%+{VFR_SAMPLE_S}',
            '-show_entries',
            'packet=pts_time',
            '-of',
            'csv=p=0',
            path,
        ]
    )
    times = []
    for line in packets.splitlines():
        try:
            times.append(float(line.strip().strip(',')))
        except ValueError:
            continue
    return summarize_probe(info, times)


def format_probe(summary, issues):
    """Render a probe summary and its findings as plain text."""
    vfr = {True: 'yes', False: 'no', None: 'unknown'}[summary['vfr']]
    lines = [
        f'resolution {summary["width"]}x{summary["height"]}',
        f'fps        {summary["fps"]} (avg {summary["avg_fps"]}, r {summary["r_fps"]}), VFR {vfr}',
        f'duration   {summary["duration_s"]} s',
        f'video      {summary["video_codec"]}',
        f'audio      {summary["audio_codec"] if summary["has_audio"] else "none"}',
    ]
    lines += [f'[{severity}] {field}: {message}' for severity, field, message in issues]
    if not any(severity == WARN for severity, _, _ in issues):
        lines.append('[PASS] meets the minimums')
    return '\n'.join(lines)
