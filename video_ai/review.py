"""Per-rally review sheets: one annotated frame per contact (optional deps: numpy, OpenCV).

A reviewer checks a rally by eye in seconds: each tile is the frame at a contact with the
chosen player's box (green = own team, red = opponent, grey = unknown), the detected ball
(magenta circle, when confident) and a caption with the time, team, jersey and confidences;
an unnamed own touch also lists its candidate jerseys. Flagged contacts get an orange
caption. ``draw_tile`` can draw extra thin boxes, but the pipeline passes only the chosen one.
"""

import math
from pathlib import Path

GREEN = (60, 200, 60)
RED = (60, 60, 230)
GREY = (170, 170, 170)
ORANGE = (0, 150, 255)
MAGENTA = (255, 0, 255)
WHITE = (255, 255, 255)
TEAM_COLORS = {'own': GREEN, 'opponent': RED, 'unknown': GREY}
TILE = (640, 360)
COLUMNS = 3


def _deps():
    import cv2
    import numpy as np

    return cv2, np


def read_frames(video_path, frames):
    """Return ``{frame index: BGR image}`` for the requested frame indices."""
    frames = list(frames)
    if not frames:
        return {}
    cv2, _ = _deps()
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f'cannot open {video_path}')
    images = {}
    try:
        for index in sorted(set(frames)):
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, image = cap.read()
            if ok:
                images[index] = image
    finally:
        cap.release()
    return images


def _caption(cv2, image, lines, color):
    # Sized for a full frame resized to TILE; a crop as wide as TILE gets proportionally
    # smaller text so it reads the same after the resize.
    scale = min(1.0, max(0.45, image.shape[1] / 1920))
    thick = max(1, round(2 * scale))
    step = max(16, round(36 * scale))
    y = max(18, round(34 * scale))
    for text in lines:
        cv2.putText(image, text, (14, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick * 3)
        cv2.putText(image, text, (14, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick)
        y += step


def _clip_segment(a, b, box):
    """Clip the segment ``a``-``b`` to ``box`` (Liang-Barsky); None when it is outside."""
    (x0, y0), (x1, y1) = a, b
    if not all(math.isfinite(c) for c in (x0, y0, x1, y1)):
        return None
    lo, hi = 0.0, 1.0
    dx, dy = x1 - x0, y1 - y0
    for p, q in ((-dx, x0 - box[0]), (dx, box[2] - x0), (-dy, y0 - box[1]), (dy, box[3] - y0)):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            lo = max(lo, r)
        else:
            hi = min(hi, r)
        if lo > hi:
            return None
    return (x0 + lo * dx, y0 + lo * dy), (x0 + hi * dx, y0 + hi * dy)


def _draw_overlay(cv2, image, overlay, pad=64):
    height, width = image.shape[:2]
    box = (-pad, -pad, width + pad, height + pad)
    for item in overlay:
        color = tuple(item.get('color', WHITE))
        line_width = item.get('width', 2)
        if 'polyline' in item:
            points = item['polyline']
            for a, b in zip(points, points[1:], strict=False):
                clipped = _clip_segment(a, b, box)
                if clipped is None:
                    continue
                (u0, v0), (u1, v1) = clipped
                start, end = (round(u0), round(v0)), (round(u1), round(v1))
                cv2.line(image, start, end, color, line_width, cv2.LINE_AA)
        elif 'point' in item:
            u, v = item['point']
            if not (math.isfinite(u) and math.isfinite(v)):
                continue
            if box[0] <= u <= box[2] and box[1] <= v <= box[3]:
                radius = item.get('radius', 8)
                cv2.circle(image, (round(u), round(v)), radius, color, line_width, cv2.LINE_AA)


def _crop(image, box):
    height, width = image.shape[:2]
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    x1, x2 = max(0, min(x1, width)), max(0, min(x2, width))
    y1, y2 = max(0, min(y1, height)), max(0, min(y2, height))
    return image[y1:y2, x1:x2] if x2 > x1 and y2 > y1 else image


def draw_tile(image, tile):
    """Annotate one frame (in place) and return it resized to ``TILE``.

    Args:
        image: BGR frame.
        tile (dict): ``lines`` (caption), ``flagged`` (bool), ``boxes``
            ``[{"box": [x1, y1, x2, y2], "team": ..., "label": str, "main": bool}]``,
            ``ball`` ``[x, y]`` or None, and optionally ``overlay`` (pixel
            ``{"polyline": [[u, v], ...]}`` / ``{"point": [u, v], "radius": int}`` items with
            ``color`` and ``width``) and ``crop`` ``[x1, y1, x2, y2]`` (applied after drawing).
    """
    cv2, _ = _deps()
    _draw_overlay(cv2, image, tile.get('overlay', []))
    for item in tile.get('boxes', []):
        x1, y1, x2, y2 = (int(round(v)) for v in item['box'])
        color = TEAM_COLORS.get(item.get('team'), GREY)
        cv2.rectangle(image, (x1, y1), (x2, y2), color, 4 if item.get('main') else 1)
        if item.get('label'):
            cv2.putText(
                image,
                item['label'],
                (x1, max(20, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                color,
                2,
            )
    ball = tile.get('ball')
    if ball:
        cv2.circle(image, (int(ball[0]), int(ball[1])), 16, MAGENTA, 3)
    if tile.get('crop'):
        image = _crop(image, tile['crop']).copy()
    _caption(cv2, image, tile.get('lines', []), ORANGE if tile.get('flagged') else WHITE)
    return cv2.resize(image, TILE, interpolation=cv2.INTER_AREA)


def render_sheet(video_path, tiles, out_path, title=None, columns=COLUMNS):
    """Write a JPEG grid of annotated frames.

    Args:
        video_path: The set video.
        tiles (list[dict]): ``draw_tile`` specs plus ``frame`` (frame index).
        out_path: Output ``.jpg``.
        title (str | None): A banner above the grid.

    Returns:
        int: Number of tiles drawn.
    """
    cv2, np = _deps()
    images = read_frames(video_path, [t['frame'] for t in tiles])
    drawn = []
    for tile in tiles:
        if tile['frame'] in images:
            drawn.append(draw_tile(images[tile['frame']].copy(), tile))
        else:
            # Keep the grid aligned (one row per target) when a frame cannot be read.
            blank = np.zeros((TILE[1], TILE[0], 3), dtype=np.uint8)
            lines = [*tile.get('lines', []), f'frame {tile["frame"]} unavailable']
            _caption(cv2, blank, lines, ORANGE)
            drawn.append(blank)
    if not drawn:
        drawn = [np.zeros((TILE[1], TILE[0], 3), dtype=np.uint8)]
    while len(drawn) % columns:
        drawn.append(np.zeros_like(drawn[0]))
    grid = np.vstack([np.hstack(drawn[i : i + columns]) for i in range(0, len(drawn), columns)])
    if title:
        banner = np.zeros((48, grid.shape[1], 3), dtype=np.uint8)
        cv2.putText(banner, title, (14, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, WHITE, 2)
        grid = np.vstack([banner, grid])
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(out_path), grid, [cv2.IMWRITE_JPEG_QUALITY, 82]):
        raise ValueError(f'could not write {out_path}')
    return len(tiles)
