"""Camera drift between a set's calibration frame and a rally (optional deps: numpy, OpenCV).

A tripod still gets nudged during a set (up to ~40 px in our footage), so a calibration is only
exact near its ``t``. ``estimate_drift`` registers a short background median at the rally
against one at the calibration time with ECC (Euclidean: shift + small rotation), on
downscaled grey frames whose top part (crowd, walls) is down-weighted by a court mask.
``drifted_calibration`` moves the calibration's image points by that warp, so ``Court`` keeps
mapping image pixels to court meters for that rally.
"""

import hashlib
import json
import math

from video_ai.calibrate import background_frame
from video_ai.court import Court

SCALE = 0.5
ITERATIONS = 80
EPSILON = 1e-5
MOVED_PX = 6.0
DRIFT_SCHEMA_VERSION = 2
IDENTITY_WARP = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]


def _deps():
    import cv2
    import numpy as np

    return cv2, np


def _grey(image):
    cv2, np = _deps()
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(grey, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(small, (5, 5), 0).astype(np.float32)


def _court_mask(court, shape):
    """Mask of the floor area around the court (plus a margin), at the downscaled size."""
    cv2, np = _deps()
    corners = [(-3.0, -2.0), (12.0, -2.0), (12.0, 20.0), (-3.0, 20.0)]
    polygon = []
    for x, y in corners:
        point = court.image_point(x, y)
        if point is None:
            return None
        polygon.append([point[0] * SCALE, point[1] * SCALE])
    mask = np.zeros(shape, dtype=np.uint8)
    cv2.fillPoly(mask, [np.array(polygon, dtype=np.float32).round().astype(np.int32)], 255)
    return mask if mask.any() else None


def estimate_drift(reference, current, court=None):
    """Return the Euclidean warp mapping reference pixels to current pixels.

    Args:
        reference, current: BGR images (same size).
        court (Court | None): The reference calibration; restricts ECC to the floor.

    Returns:
        tuple[list[list[float]], float]: 2x3 warp in full-resolution pixels and the ECC
            correlation (1.0 = identical). The identity with correlation 0.0 when ECC fails.
    """
    cv2, np = _deps()
    ref, cur = _grey(reference), _grey(current)
    mask = _court_mask(court, ref.shape) if court else None
    warp = np.eye(2, 3, dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, ITERATIONS, EPSILON)
    try:
        correlation, warp = cv2.findTransformECC(
            ref, cur, warp, cv2.MOTION_EUCLIDEAN, criteria, mask, 5
        )
    except cv2.error:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], 0.0
    warp = warp.astype(float)
    warp[:, 2] /= SCALE
    return warp.tolist(), float(correlation)


def warp_point(warp, x, y):
    """Apply a 2x3 affine warp to a pixel."""
    return (
        warp[0][0] * x + warp[0][1] * y + warp[0][2],
        warp[1][0] * x + warp[1][1] * y + warp[1][2],
    )


def drift_px(warp, image_size):
    """Largest displacement of the image corners and center under ``warp``, in pixels."""
    w, h = image_size
    points = [(0, 0), (w, 0), (0, h), (w, h), (w / 2, h / 2)]
    return max(math.dist(p, warp_point(warp, *p)) for p in points)


def drifted_calibration(calibration, warp):
    """Return a copy of a ``court_calibration`` with its image points moved by ``warp``."""
    return {
        **calibration,
        'points': [
            {
                'court': list(point['court']),
                'image': [round(v, 1) for v in warp_point(warp, *point['image'])],
            }
            for point in calibration['points']
        ],
    }


class DriftTracker:
    """Per-set drift correction with a cached reference background.

    Args:
        video_path: The set's video.
        calibration (dict): ``court_calibration`` with the time ``t`` its points were taken at.
        reference_frames (int): Frames in each background median.
        span_s (float): Seconds each background median covers.
        min_correlation (float): ECC correlations below this are not trusted: ``court_at``
            keeps the set calibration (the caller still sees the low correlation).

    Raises:
        ValueError: The calibration has no numeric ``t``.
    """

    def __init__(
        self, video_path, calibration, reference_frames=5, span_s=4.0, min_correlation=0.0
    ):
        t = calibration.get('t')
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            raise ValueError('court_calibration has no time "t"; re-run calibrate')
        self.video_path = video_path
        self.calibration = calibration
        self.court = Court(calibration)
        self.count = reference_frames
        self.span = span_s
        self.min_correlation = min_correlation
        self._reference = None

    def reference(self):
        if self._reference is None:
            t = max(0.0, float(self.calibration['t']) - self.span / 2)
            self._reference = background_frame(self.video_path, t, self.count, self.span)
        return self._reference

    def court_at(self, t):
        """Return ``(court, info)`` for time ``t``; info has ``shift_px`` and ``correlation``."""
        start = max(0.0, float(t) - self.span / 2)
        current = background_frame(self.video_path, start, self.count, self.span)
        warp, correlation = estimate_drift(self.reference(), current, self.court)
        shift = drift_px(warp, self.calibration['image_size'])
        info = {
            'shift_px': round(shift, 1),
            'correlation': round(correlation, 3),
            'warp': [[round(v, 5) for v in row] for row in warp],
        }
        if correlation <= 0.0 or correlation < self.min_correlation:
            return self.court, info
        return Court(drifted_calibration(self.calibration, warp)), info


def calibration_digest(calibration):
    """Short digest of what a drift estimate depends on: the calibration frame and points."""
    payload = json.dumps(
        {
            'image_size': list(calibration['image_size']),
            't': float(calibration.get('t', 0.0)),
            'points': [[list(p['court']), list(p['image'])] for p in calibration['points']],
        },
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]


def drift_record(rally_id, t, calibration, info, error=None, min_correlation=0.0):
    """The per-rally drift sidecar (``detections/<sN-rM>.camera.json``).

    It lets later, stdlib-only stages (Phase 2) rebuild the rally's drift-corrected
    calibration without the video or OpenCV.

    Args:
        rally_id (str): ``'<match>:<sN-rM>'``.
        t (float): Rally start (s) the drift was measured at.
        calibration (dict): The set's ``court_calibration`` (before drift).
        info (dict): ``DriftTracker.court_at`` info (``warp``, ``correlation``, ``shift_px``).
        error (str | None): Why the estimate failed, if it did (identity warp, correlation 0).
        min_correlation (float): The trust threshold the decoder used
            (``camera_min_correlation``); below it the warp is kept but not applied.
    """
    return {
        'schema_version': DRIFT_SCHEMA_VERSION,
        'rally_id': rally_id,
        't': round(float(t), 3),
        'calibration_t': float(calibration.get('t', 0.0)),
        'calibration': calibration_digest(calibration),
        'warp': info.get('warp') or IDENTITY_WARP,
        'correlation': float(info.get('correlation', 0.0)),
        'shift_px': float(info.get('shift_px') or 0.0),
        'min_correlation': float(min_correlation),
        'error': error,
    }


def record_matches(record, t, calibration):
    """Whether a stored drift record belongs to this rally start and set calibration."""
    return (
        isinstance(record, dict)
        and record.get('schema_version') == DRIFT_SCHEMA_VERSION
        and record.get('t') == round(float(t), 3)
        and record.get('calibration') == calibration_digest(calibration)
    )


def court_from_record(calibration, record):
    """Rebuild ``(Court, info)`` as ``DriftTracker.court_at`` returned it, from a record."""
    info = {
        'shift_px': record['shift_px'],
        'correlation': record['correlation'],
        'warp': record['warp'],
    }
    return Court(drifted_calibration_from_record(calibration, record)), info


def drifted_calibration_from_record(calibration, record):
    """The rally's calibration: drift applied only when the estimate succeeded and was trusted.

    Mirrors ``DriftTracker.court_at``: a correlation of 0 (failed) or below the record's
    ``min_correlation`` keeps the set calibration.
    """
    if record is None or record['correlation'] <= 0.0:
        return calibration
    if record['correlation'] < record.get('min_correlation', 0.0):
        return calibration
    return drifted_calibration(calibration, record['warp'])
