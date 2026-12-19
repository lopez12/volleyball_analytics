"""Greedy multi-object tracking of player boxes across frames (standard library only).

Detections arrive per frame as ``[x1, y1, x2, y2, score, touch]``. Each frame, unmatched
active tracks and detections are paired greedily by a cost that mixes IoU and the distance
between box bottoms (feet) relative to box height; a track survives ``max_gap`` frames
without a match, which bridges short occlusions at the net.
"""

import math

MAX_GAP = 12
MIN_IOU = 0.2
MAX_FOOT_DIST = 0.6


def iou(a, b):
    """Intersection over union of two ``[x1, y1, x2, y2, ...]`` boxes."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def foot(box):
    """Bottom center of a box."""
    return ((box[0] + box[2]) / 2.0, box[3])


def _cost(track_box, box, gap):
    height = max(track_box[3] - track_box[1], box[3] - box[1], 1.0)
    distance = math.dist(foot(track_box), foot(box)) / height
    overlap = iou(track_box, box)
    if overlap < MIN_IOU and distance > MAX_FOOT_DIST * (1.0 + 0.15 * gap):
        return None
    return distance - overlap


def track_players(frames, max_gap=MAX_GAP):
    """Assign a track id to every player detection.

    Args:
        frames (list[dict]): Detection records in frame order, each with ``f`` (frame index)
            and ``p`` (player boxes).
        max_gap (int): Processed frames a track may go unmatched before it ends.

    Returns:
        list[dict]: Tracks ``{"id", "frames": [(record index, frame, box), ...]}`` in order of
            first appearance. Each record also gets ``"tid"``: track ids parallel to ``"p"``.
    """
    tracks, active = [], []
    for index, record in enumerate(frames):
        boxes = record['p']
        pairs = []
        for ti, track in enumerate(active):
            _, _, last_box = track['frames'][-1]
            gap = index - track['last_index'] - 1
            for bi, box in enumerate(boxes):
                cost = _cost(last_box, box, gap)
                if cost is not None:
                    pairs.append((cost, ti, bi))
        pairs.sort()
        used_tracks, assigned = set(), [None] * len(boxes)
        for _, ti, bi in pairs:
            if ti in used_tracks or assigned[bi] is not None:
                continue
            used_tracks.add(ti)
            assigned[bi] = active[ti]
        for bi, box in enumerate(boxes):
            if assigned[bi] is None:
                assigned[bi] = {'id': len(tracks), 'frames': [], 'last_index': index}
                tracks.append(assigned[bi])
                active.append(assigned[bi])
            assigned[bi]['frames'].append((index, record['f'], box))
            assigned[bi]['last_index'] = index
        record['tid'] = [track['id'] for track in assigned]
        active = [t for t in active if index - t['last_index'] <= max_gap]
    for track in tracks:
        del track['last_index']
    return tracks
