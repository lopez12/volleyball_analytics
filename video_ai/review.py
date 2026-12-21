"""Per-rally review sheets: one annotated frame per contact (optional deps: numpy, OpenCV).

A reviewer checks a rally by eye in seconds: each tile is the frame at a contact with the
chosen player's box (green = own team, red = opponent, grey = unknown), the detected ball
(magenta circle, when confident) and a caption with the time, team, jersey and confidences;
an unnamed own touch also lists its candidate jerseys. Flagged contacts get an orange
caption. ``draw_tile`` can draw extra thin boxes, but the pipeline passes only the chosen one.
"""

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
    y = 34
    for text in lines:
        cv2.putText(image, text, (14, y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 6)
        cv2.putText(image, text, (14, y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, color, 2)
        y += 36


def _draw_overlay(cv2, image, overlay):
    for item in overlay:
        color = tuple(item.get('color', WHITE))
        width = item.get('width', 2)
        if 'polyline' in item:
            points = [(int(round(u)), int(round(v))) for u, v in item['polyline']]
            for a, b in zip(points, points[1:], strict=False):
                cv2.line(image, a, b, color, width, cv2.LINE_AA)
        elif 'point' in item:
            u, v = (int(round(c)) for c in item['point'])
            cv2.circle(image, (u, v), item.get('radius', 8), color, width, cv2.LINE_AA)


def _crop(image, box):
    height, width = image.shape[:2]
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    x1, x2 = max(0, min(x1, width - 1)), max(1, min(x2, width))
    y1, y2 = max(0, min(y1, height - 1)), max(1, min(y2, height))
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
    drawn = [draw_tile(images[t['frame']].copy(), t) for t in tiles if t['frame'] in images]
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
