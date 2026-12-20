"""Court calibration helpers (optional video dependencies: numpy + OpenCV).

``refine_calibration`` snaps a rough court calibration onto the white court lines of a frame:
it projects the volleyball lines (``court.COURT_LINES``) through the homography and moves the
image positions of four court points until the projected lines sit on bright, unsaturated
(white, not yellow) thin lines. It is a local search, so start from a guess within roughly
20-30 px (for example from ``python -m video_ai calib-frame``, which draws a pixel grid).
"""

import math

from video_ai.court import ANTENNA_HEIGHT_ABOVE_NET_M, COURT_LINES, Court, solve_homography

PARAM_POINTS = ((0.0, 0.0), (9.0, 0.0), (0.0, 18.0), (9.0, 18.0))
SAMPLE_STEP_M = 0.1
TRUNCATE_PX = 10.0
OFF_FRAME_PX = 6.0
STEPS_PX = (16.0, 8.0, 4.0, 2.0, 1.0, 0.5)


def _deps():
    import cv2
    import numpy as np

    return cv2, np


def read_frame(video_path, t):
    """Return the BGR frame at ``t`` seconds of a video.

    Raises:
        ValueError: The video cannot be opened or read at ``t``.
    """
    cv2, _ = _deps()
    cap = cv2.VideoCapture(str(video_path))
    try:
        if not cap.isOpened():
            raise ValueError(f'cannot open {video_path}')
        cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000.0)
        ok, frame = cap.read()
    finally:
        cap.release()
    if not ok:
        raise ValueError(f'cannot read {video_path} at {t:.2f}s')
    return frame


def background_frame(video_path, t, count=15, span=60.0):
    """Per-pixel median of ``count`` frames spread over ``span`` seconds starting at ``t``.

    Moving players and the ball vanish, leaving the court lines; ``count=1`` returns the raw
    frame at ``t``.
    """
    _, np = _deps()
    if count <= 1:
        return read_frame(video_path, t)
    frames = [read_frame(video_path, t + span * i / (count - 1)) for i in range(count)]
    return np.median(np.stack(frames), axis=0).astype(np.uint8)


def write_image(path, image):
    """Write an image with OpenCV (``.jpg``/``.png`` by extension).

    Raises:
        ValueError: OpenCV could not encode or write the file.
    """
    cv2, _ = _deps()
    if not cv2.imwrite(str(path), image):
        raise ValueError(f'could not write {path}')


def white_line_mask(frame, min_tophat=22, max_saturation=70):
    """Binary mask (uint8 0/255) of thin, bright, unsaturated lines: the white court paint."""
    cv2, np = _deps()
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
    return ((tophat > min_tophat) & (hsv[..., 1] < max_saturation)).astype(np.uint8) * 255


def _court_samples():
    samples = []
    for (x0, y0), (x1, y1) in COURT_LINES:
        n = max(2, int(math.hypot(x1 - x0, y1 - y0) / SAMPLE_STEP_M) + 1)
        samples.extend(
            (x0 + (x1 - x0) * i / (n - 1), y0 + (y1 - y0) * i / (n - 1)) for i in range(n)
        )
    return samples


def _homography(params):
    pairs = [(PARAM_POINTS[i], (params[2 * i], params[2 * i + 1])) for i in range(4)]
    return solve_homography(pairs)


def _cost(params, samples, dist):
    """Mean truncated distance (px) from the projected court lines to the nearest white pixel.

    Samples that fall outside the frame (the near corners usually do) count as
    ``OFF_FRAME_PX``, so lines are neither pulled into the frame onto nothing nor pushed out
    of it to dodge a bad fit.
    """
    _, np = _deps()
    try:
        h = np.array(_homography(params))
    except ValueError:
        return math.inf
    pts = np.c_[samples, np.ones(len(samples))] @ h.T
    w = pts[:, 2]
    if np.any(w <= 1e-9):
        return math.inf
    u, v = pts[:, 0] / w, pts[:, 1] / w
    height, width = dist.shape
    inside = (u >= 0) & (u < width - 1) & (v >= 0) & (v < height - 1)
    if inside.sum() < 0.25 * len(samples):
        return math.inf
    d = np.minimum(dist[v[inside].astype(int), u[inside].astype(int)], TRUNCATE_PX)
    return float((d.sum() + OFF_FRAME_PX * (~inside).sum()) / len(samples))


def refine_calibration(frame, calibration, steps=STEPS_PX, mask=None):
    """Refine a court calibration on one frame.

    Args:
        frame: BGR image (numpy array).
        calibration (dict): Manifest ``court_calibration`` used as the starting guess.
        steps (tuple[float, ...]): Coordinate-descent step sizes in pixels, coarse to fine.
        mask: Optional precomputed ``white_line_mask``.

    Returns:
        tuple[dict, float, float]: The refined calibration (the input's other keys, such as
        the image size and the time ``t``, unchanged; points at the four court corners), and
        the line-fit cost before and after (mean px, lower is better, capped at
        ``TRUNCATE_PX``).
    """
    cv2, np = _deps()
    mask = white_line_mask(frame) if mask is None else mask
    dist = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 3)
    samples = np.array(_court_samples())
    court = Court(calibration)
    params = []
    for x, y in PARAM_POINTS:
        params.extend(court.image_point(x, y))
    before = best = _cost(params, samples, dist)
    for step in steps:
        improved = True
        while improved:
            improved = False
            for i in range(8):
                for delta in (step, -step):
                    trial = list(params)
                    trial[i] += delta
                    cost = _cost(trial, samples, dist)
                    if cost < best - 1e-4:
                        params, best, improved = trial, cost, True
                        break
    points = [
        {
            'court': list(PARAM_POINTS[i]),
            'image': [round(params[2 * i], 1), round(params[2 * i + 1], 1)],
        }
        for i in range(4)
    ]
    refined = {**calibration, 'image_size': list(calibration['image_size']), 'points': points}
    return refined, before, best


def draw_court(frame, calibration, color=(0, 0, 255), thickness=2):
    """Return a copy of ``frame`` with the calibrated court lines and zones drawn on it."""
    cv2, np = _deps()
    out = frame.copy()
    court = Court(calibration)
    for (x0, y0), (x1, y1) in COURT_LINES:
        pts = []
        n = 60
        for i in range(n + 1):
            p = court.image_point(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n)
            if p is not None:
                pts.append((int(round(p[0])), int(round(p[1]))))
        if len(pts) > 1:
            cv2.polylines(out, [np.array(pts, dtype=np.int32)], False, color, thickness)
    for point in calibration['points']:
        u, v = point['image']
        cv2.circle(out, (int(round(u)), int(round(v))), 5, (0, 255, 255), -1)
    return out


def draw_camera(frame, camera, net_height_m, color=(0, 220, 0), thickness=1):
    """Return a copy of ``frame`` with the 3D camera's court, net and antennae drawn on it.

    The court lines come from the camera (not the homography), so drawing both shows where
    they disagree; the net tape (cyan), the bottom of the 1 m net and the antennae (magenta,
    0.8 m above the tape) check the camera's heights against the video.
    """
    cv2, np = _deps()
    out = frame.copy()

    def polyline(points3d, line_color, width):
        pts = []
        for x, y, z in points3d:
            p = camera.project(x, y, z)
            if p is not None:
                pts.append((int(round(p[0])), int(round(p[1]))))
        if len(pts) > 1:
            cv2.polylines(out, [np.array(pts, dtype=np.int32)], False, line_color, width)

    n = 60
    for (x0, y0), (x1, y1) in COURT_LINES:
        polyline(
            [(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n, 0.0) for i in range(n + 1)],
            color,
            thickness,
        )
    polyline([(-0.5, 9.0, net_height_m), (9.5, 9.0, net_height_m)], (255, 255, 0), 2)
    polyline([(-0.5, 9.0, net_height_m - 1.0), (9.5, 9.0, net_height_m - 1.0)], (255, 255, 0), 1)
    for x in (0.0, 9.0):
        polyline(
            [(x, 9.0, net_height_m - 1.0), (x, 9.0, net_height_m + ANTENNA_HEIGHT_ABOVE_NET_M)],
            (255, 0, 255),
            2,
        )
    return out


def draw_grid(frame, step=50):
    """Return a copy of ``frame`` with a labeled pixel grid (to read calibration points)."""
    cv2, _ = _deps()
    out = frame.copy()
    height, width = out.shape[:2]
    for x in range(0, width, step):
        major = x % (step * 2) == 0
        cv2.line(out, (x, 0), (x, height), (0, 200, 200) if major else (0, 90, 90), 1)
        if major:
            cv2.putText(out, str(x), (x + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    for y in range(0, height, step):
        major = y % (step * 2) == 0
        cv2.line(out, (0, y), (width, y), (200, 0, 200) if major else (90, 0, 90), 1)
        if major:
            cv2.putText(out, str(y), (2, y - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 255), 1)
    return out
