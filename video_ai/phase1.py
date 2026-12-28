"""Phase 1 decoder: one rally's contacts.json from cached detections (standard library only).

**Assisted mode.** Besides the video, the decoder uses priors from the match log that say
nothing about who touched the ball: the rally's ``@t:`` window (as a search range), which
team served, and the on-court rotation (``rotation.py``: server and court positions). It
never reads the rally's play tokens; those are only used afterwards by ``compare-rallies``.

Steps:

1. Track player boxes and find the peaks of each track's touch score (``touch_peaks``).
2. Ground each peak on the court (the track's feet around the peak), drop people outside the
   playing area (referee stand, benches), and scale the score by how well the apparent ball
   size fits a ball at that player's distance (``ball_fit``). The touch head also fires when
   the ball merely flies past a player in the image, e.g. a serve over a near player's head.
3. Find the serve (``find_serve``): the last pre-serve touch by the serving team's player at
   or behind its end line before the first reply on the other side (far side: the deepest
   players, because the far-half calibration is extrapolated and its depths unreliable).
4. Keep the best grammar-consistent sequence after the serve (``decode_sequence``): the
   receiving team touches first, possessions alternate, at most three touches each, nobody
   touches twice in a row, and a long silence ends the rally.
5. Name own-team touches (``identify``): the server from the rotation; for the others a
   formation fit of the own players to the rotation at the serve (``formation_identity``),
   overruled by confident jersey-number reads (``pin_identities``; optional, ``jersey.py``),
   carried through the rally by an identity tracker (``follow_identities``) and combined
   with role priors (setter for second touches, front row for third touches) and the reads
   of the touching player's track around the touch (``track_reads``, ``jersey_votes``):
   back numbers and, when the manifest lists them, the names printed above them.
   A non-serve touch without readable number or name reads near it is flagged
   ``occluded_number`` and its identity confidence is capped at ``unread_id_cap``: on the
   tune rallies the formation and carried identity alone were right only about a quarter of
   the time.

Every number the decoder uses is in ``DEFAULT_PARAMS`` and is recorded in the output's
``generator.params``, so a run can be reproduced exactly.
"""

import hashlib
import itertools
import json
import math

from video_ai.court import CENTER_Y_M, COURT_LENGTH_M, COURT_WIDTH_M, side_of
from video_ai.tracking import track_players

DECODER_VERSION = '0.4.3'
DEFAULT_PARAMS = {
    # touch peaks
    'smooth_s': 0.17,
    'peak_min': 0.3,
    'peak_gap_s': 0.27,
    'dup_s': 0.4,
    'min_dt_s': 0.2,
    # grounding and playing area
    'ground_s': 0.5,
    'ground_jump_ratio': 0.25,
    'ground_quantile': 0.90,
    'max_off_x_m': 1.5,
    'far_max_off_x_m': 2.5,
    # No far-side ceiling: near the horizon one pixel of foot error moves a far server by
    # meters (a real serve in 04_cuervas s2-r8 grounds at y = 29-56 m).
    'min_y_m': -6.0,
    'post_zone_x_m': 0.3,
    'post_zone_y_m': 1.5,
    # ball fit: observed width / expected width of a 0.21 m ball at a 1.75 m player's scale
    'ball_min_score': 0.4,
    'ball_ratio_low': 0.55,
    'ball_ratio_ok': 0.9,
    'ball_ratio_high': 2.2,
    'ball_ratio_max': 3.5,
    'ball_floor': 0.15,
    'ball_unseen': 0.8,
    # ball-width vs calibrated net-plane side check (fixes near-net parallax & track swaps)
    'ball_side_window_s': 0.15,
    'ball_side_min_obs': 2,
    'ball_net_far_ratio': 1.05,
    'ball_net_near_ratio': 1.18,
    # serve
    'serve_near_max_y': 0.5,
    'serve_far_min_y': 10.5,
    'serve_far_max_rank': 1,
    'serve_max_off_x_m': 1.0,
    'serve_reply_s': (0.7, 2.6),
    'serve_reply_min': 0.5,
    'serve_min_score': 0.4,
    'serve_start_slack_s': 0.5,
    'inferred_serve_lead_s': 1.2,
    'inferred_confidence': 0.3,
    # grammar decoding
    'candidate_floor': 0.2,
    'keep_bias': 0.45,
    'max_gap_s': 2.6,
    'end_slack_s': 0.5,
    # Soft penalty on a 4th+ same-team touch: with keep_bias = 0.45, 0.6 > 1 - 0.45 was an
    # uncrossable wall that dropped real contacts (and aborted rallies via max_gap_s) after a
    # block+3 sequence or a missed/mis-sided rival touch. 0.25 still suppresses touches <= 0.70
    # while letting high-confidence contacts continue the rally (Arcano 24-rally dev check).
    'over_three_penalty': 0.25,
    'same_player_penalty': 0.6,
    'serve_follow_penalty': 2.0,
    # identity
    'id_commit': 0.5,
    'server_id_confidence': 0.9,
    'id_max_speed': 7.0,
    'id_gate_m': 1.0,
    'id_far_gate_factor': 2.0,
    'id_handoff_decay': 0.9,
    'id_ambiguous_decay': 0.7,
    'id_cross_m': 0.8,
    'id_cross_decay': 0.85,
    'setter_prior': 0.65,
    'front_row_prior': 0.75,
    # base lanes after the serve (``BASE_LANES``); 0 turns the prior off
    'base_weight': 0.9,
    'base_lane_sigma_m': 1.0,
    'base_row_sigma_m': 2.5,
    'bench_prior': 0.1,
    'max_candidates': 3,
    # jersey reads (optional, ``jersey.py``)
    'ocr_min_logp': -6.0,
    'ocr_min_ratio': 0.0,
    'ocr_window_s': 1.5,
    'ocr_min_reads': 3,
    'ocr_prior_reads': 3,
    'ocr_floor': 0.05,
    'ocr_power': 2.0,
    'ocr_pin': 0.6,
    'unread_id_cap': 0.55,
    # printed-name reads (optional, ``own_team.shirt_names``)
    'name_weight': 1.0,
    'name_partial_penalty': 1.5,
    'name_max_empty': 0.5,
    'name_fit_edits': 1,
    # flags
    'review_threshold': 0.6,
    'simultaneous_ratio': 0.8,
    'camera_min_correlation': 0.45,
}

BALL_DIAMETER_M = 0.21
PLAYER_HEIGHT_M = 1.75
# Nominal (across, depth) of each court position in the team's own frame (meters).
POSITION_CENTERS = {
    '1': (7.5, 2.5),
    '2': (7.5, 7.0),
    '3': (4.5, 7.0),
    '4': (1.5, 7.0),
    '5': (1.5, 2.5),
    '6': (4.5, 2.5),
}
FRONT_BACK_PAIRS = (('4', '5'), ('3', '6'), ('2', '1'))
LEFT_RIGHT_PAIRS = (('4', '3'), ('3', '2'), ('5', '6'), ('6', '1'))
FRONT_ROW = ('2', '3', '4')
# Base lanes after the serve, across in the team's frame: setter and opposite on the right,
# middles in the middle, outsides on the left, in both rows (owner's system; no libero).
BASE_LANES = {'S': 7.5, 'OPP': 7.5, 'MB': 4.5, 'OH': 1.5}
CENTER_WEIGHT = 0.5
OVERLAP_WEIGHT = 3.0
OVERLAP_TOL_M = 0.3
MISSING_POSITION_COST = 1.0
EXTRA_TRACK_COST = 1.5
FORMATION_MAX_PLAYERS = 7
REBIND_MAX_PX = 180.0


def params_with(overrides=None):
    """Return ``DEFAULT_PARAMS`` updated with ``overrides`` (unknown keys raise ValueError)."""
    params = dict(DEFAULT_PARAMS)
    for key, value in (overrides or {}).items():
        if key not in params:
            raise ValueError(f'unknown decoder parameter {key!r}')
        params[key] = tuple(value) if isinstance(params[key], tuple) else value
    return params


def params_sha(params):
    """Short, stable hash of a parameter set (recorded in ``generator.config_sha``)."""
    text = json.dumps(params, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]


def _clamp(value, low, high):
    return max(low, min(high, value))


def _records_for(seconds, fps, frame_step):
    return max(1, int(round(seconds * fps / max(1, frame_step))))


# --- 1. touch peaks ---------------------------------------------------------------------


def touch_peaks(frames, tracks, fps, frame_step, params):
    """Find local maxima of each track's smoothed touch score.

    Returns:
        list[dict]: Candidates ``{i, f, t, tid, touch, box}`` sorted by time, where ``i`` is
            the record index, ``f`` the frame and ``touch`` the smoothed peak value.
    """
    half = _records_for(params['smooth_s'], fps, frame_step) // 2
    gap = _records_for(params['peak_gap_s'], fps, frame_step)
    peaks = []
    for track in tracks:
        points = track['frames']
        by_index = {i: box for i, _, box in points}
        smooth = {}
        for i, _, _ in points:
            window = [by_index[j][5] for j in range(i - half, i + half + 1) if j in by_index]
            smooth[i] = sum(window) / len(window)
        for i, frame, box in points:
            value = smooth[i]
            if value < params['peak_min']:
                continue
            neighbours = [smooth[j] for j in range(i - gap, i + gap + 1) if j in smooth]
            if value < max(neighbours):
                continue
            if any(j in smooth and smooth[j] == value for j in range(i - gap, i)):
                continue
            peaks.append(
                {
                    'i': i,
                    'f': frame,
                    't': frame / fps,
                    'tid': track['id'],
                    'touch': value,
                    'box': list(box[:4]),
                }
            )
    peaks.sort(key=lambda c: (c['t'], -c['touch']))
    return peaks


# --- 2. grounding, playing area and ball fit --------------------------------------------


def ground_all(tracks, court, image_height, fps, frame_step, params):
    """Court position of every track's feet at every record it appears in.

    Walks outward from each record within ``ground_s``, stopping on sudden box-bottom jumps
    (``ground_jump_ratio``) that indicate a track-ID swap across the net, then takes the
    ``ground_quantile`` box bottom (feet on the floor, not mid-jump or a single-frame outlier).

    Returns:
        dict: ``(record index, track id) -> ((x, y) or None, clipped)``; ``clipped`` means
            the feet are cut off by the bottom of the image, so the player stands closer to
            the camera than ``y``. Feet at or above the floor's horizon have no court position
            (the homography would wrap them through infinity), so they map to ``None``.
    """
    reach = _records_for(params['ground_s'], fps, frame_step)
    jump_ratio = params.get('ground_jump_ratio', 0.25)
    quantile = params.get('ground_quantile', 0.90)
    grounded = {}
    for track in tracks:
        points = track['frames']
        n = len(points)
        for k, (i, _, _) in enumerate(points):
            lo = k
            while lo > 0 and points[lo - 1][0] >= i - reach:
                prev_box = points[lo][2]
                cand_box = points[lo - 1][2]
                scale = max(prev_box[3] - prev_box[1], cand_box[3] - cand_box[1], 1.0)
                if jump_ratio > 0 and abs(cand_box[3] - prev_box[3]) > jump_ratio * scale:
                    break
                lo -= 1
            hi = k
            while hi + 1 < n and points[hi + 1][0] <= i + reach:
                prev_box = points[hi][2]
                cand_box = points[hi + 1][2]
                scale = max(prev_box[3] - prev_box[1], cand_box[3] - cand_box[1], 1.0)
                if jump_ratio > 0 and abs(cand_box[3] - prev_box[3]) > jump_ratio * scale:
                    break
                hi += 1
            ordered = sorted((box for _, _, box in points[lo : hi + 1]), key=lambda b: b[3])
            pick = min(len(ordered) - 1, int(round(quantile * (len(ordered) - 1))))
            best = ordered[pick]
            clipped = best[3] >= image_height - 3
            foot_u = (best[0] + best[2]) / 2.0
            horizon = court.horizon_y(foot_u)
            if horizon is not None and best[3] <= horizon:
                grounded[(i, track['id'])] = (None, clipped)
                continue
            grounded[(i, track['id'])] = (court.court_point(foot_u, best[3]), clipped)
    return grounded


def in_play_area(pos, side, params):
    """False for people beside the court, far in front of it, or at the referee stands."""
    x, y = pos
    if y < params['min_y_m']:
        return False
    margin = params['max_off_x_m'] if side == 'near' else params['far_max_off_x_m']
    if x < -margin or x > COURT_WIDTH_M + margin:
        return False
    near_post = x < -params['post_zone_x_m'] or x > COURT_WIDTH_M + params['post_zone_x_m']
    return not (near_post and abs(y - CENTER_Y_M) < params['post_zone_y_m'])


def ball_fit(frames, i, tid, fps, frame_step, params):
    """How plausible it is that the ball near record ``i`` is at this player's distance.

    Compares the detected ball width with the width a 0.21 m ball would have at the player's
    scale (box height ~ 1.75 m). A ball much smaller than that is far behind the player; a
    much bigger one is in front.

    Returns:
        tuple[float, float | None]: ``(factor in [ball_floor, 1], ratio or None)``.
    """
    reach = _records_for(0.1, fps, frame_step)
    best = None
    for j in range(max(0, i - reach), min(len(frames), i + reach + 1)):
        record = frames[j]
        ball = record.get('b')
        if not ball or ball[2] < params['ball_min_score'] or tid not in record.get('tid', ()):
            continue
        box = record['p'][record['tid'].index(tid)]
        height = box[3] - box[1]
        if height <= 0:
            continue
        ratio = ball[3] / (height * BALL_DIAMETER_M / PLAYER_HEIGHT_M)
        if best is None or ball[2] > best[0]:
            best = (ball[2], ratio)
    if best is None:
        return params['ball_unseen'], None
    ratio = best[1]
    floor = params['ball_floor']
    low, ok = params['ball_ratio_low'], params['ball_ratio_ok']
    high, top = params['ball_ratio_high'], params['ball_ratio_max']
    if ratio < ok:
        factor = floor + (1.0 - floor) * _clamp((ratio - low) / (ok - low), 0.0, 1.0)
    elif ratio > high:
        factor = 1.0 - (1.0 - floor) * _clamp((ratio - high) / (top - high), 0.0, 1.0)
    else:
        factor = 1.0
    return factor, ratio


def expected_ball_net_px(court):
    """Expected apparent diameter (px) of a 0.21 m volleyball at the net plane (y = 9.0 m)."""
    p0 = court.image_point(0.0, CENTER_Y_M)
    p1 = court.image_point(COURT_WIDTH_M, CENTER_Y_M)
    if p0 is None or p1 is None:
        return None
    net_px = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    if net_px <= 0:
        return None
    return BALL_DIAMETER_M * net_px / COURT_WIDTH_M


def ball_side_at(frames, i, court, fps, frame_step, params, exp_net=None):
    """Infer court half (``'near'`` / ``'far'`` / ``None``) from median ball width vs net scale.

    Uses detected ball widths (``ball[2] >= ball_min_score``) within ``±ball_side_window_s``.
    Returns ``(side_or_none, ratio_or_none)``.
    """
    if exp_net is None:
        exp_net = expected_ball_net_px(court)
    min_obs = params.get('ball_side_min_obs', 2)
    if exp_net is None or exp_net <= 0 or min_obs <= 0:
        return None, None
    reach = _records_for(params.get('ball_side_window_s', 0.15), fps, frame_step)
    min_score = params['ball_min_score']
    widths = []
    for j in range(max(0, i - reach), min(len(frames), i + reach + 1)):
        ball = frames[j].get('b')
        if ball and ball[2] >= min_score and ball[3] > 0:
            widths.append(float(ball[3]))
    if len(widths) < min_obs:
        return None, None
    widths.sort()
    mid = len(widths) // 2
    med_w = widths[mid] if len(widths) % 2 == 1 else (widths[mid - 1] + widths[mid]) / 2.0
    ratio = med_w / exp_net
    if ratio < params.get('ball_net_far_ratio', 1.05):
        return 'far', ratio
    if ratio > params.get('ball_net_near_ratio', 1.18):
        return 'near', ratio
    return None, ratio


def _nearest_side_track(
    frames, i, side, grounded, params, fps, frame_step, ref_box, max_px=REBIND_MAX_PX
):
    """Find the in-play, non-clipped track on ``side`` closest to the ball (or ``ref_box``).

    Returns ``(tid, pos, box)`` or ``(None, None, None)`` when no track lies within ``max_px``.
    """
    reach = _records_for(0.1, fps, frame_step)
    target = None
    best_score = -1.0
    for j in range(max(0, i - reach), min(len(frames), i + reach + 1)):
        ball = frames[j].get('b')
        if ball and ball[2] >= params['ball_min_score'] and ball[2] > best_score:
            best_score = ball[2]
            target = (ball[0], ball[1])
    if target is None:
        target = ((ref_box[0] + ref_box[2]) / 2.0, (ref_box[1] + ref_box[3]) / 2.0)

    record = frames[i]
    best = None
    for idx, tid in enumerate(record.get('tid', ())):
        pos, clipped = grounded.get((i, tid), (None, False))
        if pos is None or clipped:
            continue
        if side_of(pos[1]) != side or not in_play_area(pos, side, params):
            continue
        box = record['p'][idx]
        dx = max(box[0] - target[0], 0.0, target[0] - box[2])
        dy = max(box[1] - target[1], 0.0, target[1] - box[3])
        dist = math.hypot(dx, dy)
        if dist <= max_px and (best is None or dist < best[0]):
            best = (dist, tid, pos, list(box[:4]))
    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


def _side_rank(candidate, frames, grounded, params):
    """Players of the candidate's side who stand deeper (farther from the net) than it."""
    record = frames[candidate['i']]
    _, y = candidate['pos']
    rank = 0
    for tid in record.get('tid', ()):
        if tid == candidate['tid']:
            continue
        pos, clipped = grounded[(candidate['i'], tid)]
        if pos is None or clipped or not in_play_area(pos, candidate['side'], params):
            continue
        if side_of(pos[1]) != candidate['side']:
            continue
        deeper = pos[1] < y if candidate['side'] == 'near' else pos[1] > y
        rank += deeper
    return rank


def build_candidates(frames, fps, frame_step, court, image_height, own_side, params):
    """Tracks, peaks, positions, teams and scores for one rally's detections.

    Returns:
        dict: ``candidates`` (see ``touch_peaks`` plus ``pos``, ``clipped``, ``side``,
            ``team``, ``ball_ratio``, ``ball_factor``, ``score``, ``serve_like``), ``tracks``
            (by id) and ``grounded`` (``ground_all``).
    """
    tracks = track_players(frames)
    tracks_by_id = {t['id']: t for t in tracks}
    grounded = ground_all(tracks, court, image_height, fps, frame_step, params)
    exp_net = expected_ball_net_px(court)
    candidates = []
    for cand in touch_peaks(frames, tracks, fps, frame_step, params):
        pos, clipped = grounded[(cand['i'], cand['tid'])]
        if pos is None and not clipped:
            side = None
        else:
            side = 'near' if clipped or pos is None else side_of(pos[1])
        if pos is not None and side is not None and not in_play_area(pos, side, params):
            continue
        cand['pos'] = pos
        cand['clipped'] = clipped
        cand['side'] = side
        cand['team'] = 'unknown' if side is None else ('own' if side == own_side else 'opponent')
        factor, ratio = ball_fit(frames, cand['i'], cand['tid'], fps, frame_step, params)
        cand['ball_factor'], cand['ball_ratio'] = factor, ratio
        serve_like = False
        in_serve_lane = pos is None or (
            -params['serve_max_off_x_m'] <= pos[0] <= COURT_WIDTH_M + params['serve_max_off_x_m']
        )
        if side == 'near' and in_serve_lane:
            serve_like = clipped or (pos is not None and pos[1] <= params['serve_near_max_y'])
        elif (
            side == 'far'
            and pos is not None
            and in_serve_lane
            and pos[1] >= params['serve_far_min_y']
        ):
            rank = _side_rank(cand, frames, grounded, params)
            serve_like = rank <= params['serve_far_max_rank']
        cand['serve_like'] = serve_like
        b_side, b_net_ratio = (
            ball_side_at(frames, cand['i'], court, fps, frame_step, params, exp_net=exp_net)
            if not serve_like
            else (None, None)
        )
        cand['ball_net_ratio'] = b_net_ratio
        if b_side is not None and b_side != side:
            cand['side'] = b_side
            cand['team'] = 'own' if b_side == own_side else 'opponent'
            ntid, npos, nbox = _nearest_side_track(
                frames, cand['i'], b_side, grounded, params, fps, frame_step, cand['box']
            )
            cand['tid'] = ntid
            cand['pos'] = npos
            if nbox is not None:
                cand['box'] = nbox
        # The serving arm makes the box tall and the server's box is often cut off by the
        # image edge, so the ball-size check would punish real serves: ``find_serve`` judges
        # serve-like candidates by their raw ``touch`` and the chosen serve keeps it.
        cand['score'] = cand['touch'] * factor
        candidates.append(cand)
    return {'candidates': candidates, 'tracks': tracks_by_id, 'grounded': grounded}


# --- 3. serve -----------------------------------------------------------------------------


def find_serve(candidates, serving_side, start_log, params):
    """Pick the serve among the serving side's serve-like touches before the log stamp.

    The server's pre-serve ball bounces look like touches too, and an ace has no reply. So:
    find the first serve-like touch that gets a reply (a strong touch on the other side after
    a plausible serve flight) and return the latest serve-like touch before that reply; when
    nothing gets a reply, return the latest serve-like touch.

    Args:
        candidates (list[dict]): From ``build_candidates``.
        serving_side (str): 'near' or 'far' (the serving team's half).
        start_log (float): The rally's logged ``@t:`` start; the logger stamps it after the
            first token is entered, so the serve happened before it.

    Returns:
        dict | None: The serve candidate.
    """
    latest = start_log + params['serve_start_slack_s']
    lo, hi = params['serve_reply_s']
    serve_like = [
        cand
        for cand in candidates
        if cand['serve_like']
        and cand['side'] == serving_side
        and cand['t'] <= latest
        and cand.get('touch', cand['score']) >= params['serve_min_score']
    ]
    for cand in serve_like:
        reply = next(
            (
                other
                for other in candidates
                if other['side'] not in (None, serving_side)
                and lo <= other['t'] - cand['t'] <= hi
                and other['score'] >= params['serve_reply_min']
            ),
            None,
        )
        if reply is not None:
            before = [c for c in serve_like if c['t'] <= reply['t'] - lo]
            return before[-1]
    return serve_like[-1] if serve_like else None


# --- 4. grammar decoding -----------------------------------------------------------------


def suppress_duplicates(candidates, params):
    """Drop weaker peaks of the same team within ``dup_s`` (and any team within ``min_dt_s``).

    Returns:
        list[dict]: Survivors in time order; each may carry ``rival`` (the strongest peak it
            suppressed on another track).
    """
    kept = []
    for cand in sorted(candidates, key=lambda c: -c['score']):
        clash = None
        for other in kept:
            dt = abs(other['t'] - cand['t'])
            if dt < params['min_dt_s'] or (dt < params['dup_s'] and other['team'] == cand['team']):
                clash = other
                break
        if clash is None:
            kept.append(cand)
        elif clash['tid'] != cand['tid'] and 'rival' not in clash:
            clash['rival'] = cand
    kept.sort(key=lambda c: c['t'])
    return kept


def decode_sequence(items, serve, params):
    """Best grammar-consistent subsequence of ``items`` (dynamic programming).

    Args:
        items (list[dict]): Candidates in time order (after the serve, if any).
        serve (dict | None): Forced first contact.

    Returns:
        list[dict]: The kept contacts in time order, each with ``touch_index`` (1-3+ within its
            team's possession).
    """
    seq = ([serve] if serve else []) + [c for c in items if c is not serve]
    n = len(seq)
    if not n:
        return []
    neg = -math.inf
    # best[k][c]: best total for a path that keeps item k as touch c (1..4) of its team.
    best = [[neg] * 5 for _ in range(n)]
    back = [[None] * 5 for _ in range(n)]
    for k in range(n):
        if serve is not None and k > 0:
            continue
        best[k][1] = 0.0 if serve is not None else seq[k]['score'] - params['keep_bias']
    for k in range(1, n):
        reward = seq[k]['score'] - params['keep_bias']
        for j in range(k):
            dt = seq[k]['t'] - seq[j]['t']
            if dt < params['min_dt_s'] or dt > params['max_gap_s']:
                continue
            same_team = seq[k]['team'] == seq[j]['team']
            for c in range(1, 5):
                if best[j][c] == neg:
                    continue
                penalty = 0.0
                if same_team:
                    nc = min(c + 1, 4)
                    if nc > 3:
                        penalty += params['over_three_penalty']
                    if seq[k]['tid'] is not None and seq[k]['tid'] == seq[j]['tid']:
                        penalty += params['same_player_penalty']
                    if serve is not None and j == 0:
                        penalty += params['serve_follow_penalty']
                else:
                    nc = 1
                total = best[j][c] + reward - penalty
                if total > best[k][nc]:
                    best[k][nc] = total
                    back[k][nc] = (j, c)
    # Without a serve anchor an empty path (total 0) beats a chain of negative rewards.
    end, top = None, (neg if serve is not None else 0.0)
    for k in range(n):
        for c in range(1, 5):
            if best[k][c] > top:
                top, end = best[k][c], (k, c)
    path = []
    while end is not None:
        k, c = end
        item = dict(seq[k])
        item['touch_index'] = c
        # Path items are copies, so callers cannot recognise the serve by identity.
        if serve is not None and k == 0:
            item['is_serve'] = True
        path.append(item)
        end = back[k][c]
    path.reverse()
    return path


# --- 5. identity -------------------------------------------------------------------------


def _team_coords(pos, side):
    x, y = pos
    if side == 'near':
        return x, y
    return COURT_WIDTH_M - x, COURT_LENGTH_M - y


def _far_depth_scale(points):
    """Far-half meters are extrapolated from a near-half calibration and distort depth.

    Rescale depths so the deepest player sits on the end line and the net stays at 9 m.
    """
    deepest = min(d for _, d in points)
    if deepest >= 0.0:
        return lambda d: d
    span = CENTER_Y_M - deepest
    return lambda d: CENTER_Y_M - (CENTER_Y_M - d) * CENTER_Y_M / span


def formation_players(frames, i, grounded, side, server_tid, params):
    """The own team's players at record ``i`` in the team's frame ``(across, depth)``.

    Depth runs from the team's end line (0) to the net (9). At most ``FORMATION_MAX_PLAYERS``
    besides the server are kept, the most central first.

    Returns:
        list[tuple[int, tuple[float, float]]]: ``(track id, (across, depth))``.
    """
    players = []
    for tid in frames[i].get('tid', ()):
        pos, clipped = grounded[(i, tid)]
        if pos is None or not _on_side(pos, clipped, side, params):
            continue
        across, depth = _team_coords(pos, side)
        if depth < -3.0 and tid != server_tid:
            continue
        players.append((tid, (across, depth)))
    if server_tid is not None and server_tid not in [t for t, _ in players]:
        players.append((server_tid, (POSITION_CENTERS['1'][0], -1.0)))
    if side == 'far' and players:
        scale = _far_depth_scale([c for _, c in players])
        players = [(tid, (a, scale(d))) for tid, (a, d) in players]
    players.sort(key=lambda item: (item[0] != server_tid, abs(item[1][1] - 4.5)))
    keep = FORMATION_MAX_PLAYERS + (server_tid is not None)
    return players[:keep]


def formation_cost(where, server_position=None):
    """Cost of a formation ``where`` (court position -> ``(across, depth)``).

    The legal overlap order dominates: each front-row player is ahead of (closer to the
    net than) its back-row counterpart, and each left player left of its neighbour. Reception
    formations stack players far from the nominal zone centres, so those only break ties.
    The server is exempt from the overlap rules.
    """
    cost = 0.0
    for position, (across, depth) in where.items():
        if position == server_position:
            continue
        center_across, center_depth = POSITION_CENTERS[position]
        cost += CENTER_WEIGHT * (
            ((across - center_across) / 3.0) ** 2 + ((depth - center_depth) / 3.0) ** 2
        )
    for front, back in FRONT_BACK_PAIRS:
        if front in where and back in where and server_position != back:
            cost += OVERLAP_WEIGHT * max(0.0, where[back][1] - where[front][1] - OVERLAP_TOL_M)
    for left, right in LEFT_RIGHT_PAIRS:
        if left in where and right in where and server_position not in (left, right):
            cost += OVERLAP_WEIGHT * max(0.0, where[left][0] - where[right][0] - OVERLAP_TOL_M)
    return cost


def formation_identity(players, positions, server_tid):
    """Assign the own team's players at the serve to the rotation's court positions.

    Exhaustive search over assignments (at most one position more than players left empty).
    A track's confidence grows with the cost margin to the best assignment that places it
    elsewhere.

    Args:
        players (list): From ``formation_players``.
        positions (dict): Court position '1'..'6' -> jersey (from the rotation).
        server_tid (int | None): The serve's track when the own team served (position 1).

    Returns:
        dict: ``{track id: (jersey, confidence)}``.
    """
    coords = dict(players)
    slots = [p for p in sorted(POSITION_CENTERS) if positions.get(p)]
    fixed = {}
    if server_tid is not None and '1' in slots and server_tid in coords:
        fixed['1'] = server_tid
        slots.remove('1')
    others = [tid for tid, _ in players if tid != server_tid]
    max_empty = max(0, len(slots) - len(others)) + 1
    leaves = []

    def search(k, used, assign, empty):
        if k == len(slots):
            where = {p: coords[t] for p, t in assign.items() if t is not None}
            where.update({p: coords[t] for p, t in fixed.items()})
            cost = formation_cost(where, '1' if fixed else None)
            cost += MISSING_POSITION_COST * empty + EXTRA_TRACK_COST * (len(others) - len(used))
            leaves.append((cost, {t: p for p, t in assign.items() if t is not None}))
            return
        position = slots[k]
        for tid in others:
            if tid not in used:
                assign[position] = tid
                used.add(tid)
                search(k + 1, used, assign, empty)
                used.discard(tid)
        if empty < max_empty:
            assign[position] = None
            search(k + 1, used, assign, empty + 1)
        assign.pop(position, None)

    search(0, set(), {}, 0)
    if not leaves:
        return {}
    best_cost, best = min(leaves, key=lambda leaf: leaf[0])
    alternative = {tid: best_cost + 3.0 for tid in best}
    for cost, placed in leaves:
        for tid, position in best.items():
            if placed.get(tid) != position and cost < alternative[tid]:
                alternative[tid] = cost
    identity = {}
    for tid, position in best.items():
        margin = alternative[tid] - best_cost
        identity[tid] = (positions[position], 0.4 + 0.45 * (1.0 - math.exp(-margin)))
    for position, tid in fixed.items():
        identity[tid] = (positions[position], 0.9)
    return identity


def _span(frames):
    first, last = {}, {}
    for i, record in enumerate(frames):
        for tid in record.get('tid', ()):
            first.setdefault(tid, i)
            last[tid] = i
    return first, last


def _on_side(pos, clipped, side, params):
    """True when a grounded box belongs to ``side``'s playing area.

    Only the bottom image edge clips feet, so a clipped box always stands on the near side;
    its ``pos`` is unreliable, so the play-area check is skipped for it.
    """
    if clipped:
        return side == 'near'
    return side_of(pos[1]) == side and in_play_area(pos, side, params)


def _own_boxes(frames, i, grounded, side, params):
    boxes = {}
    for tid in frames[i].get('tid', ()):
        pos, clipped = grounded[(i, tid)]
        if pos is None or not _on_side(pos, clipped, side, params):
            continue
        boxes[tid] = pos
    return boxes


def follow_identities(identity, anchor, frames, grounded, side, fps, frame_step, params):
    """Carry the formation identities through the rally, forwards and backwards from ``anchor``.

    Each identified player keeps its image track while that track lives. When it ends
    (occlusion, detector miss), the identity moves to a new own-side track that starts after
    it, within running reach (``id_max_speed``) of where it was last seen. The confidence
    decays on every hand-off, more when another identity could claim the same track, and when
    two identified players come within ``id_cross_m`` (the image tracker may swap them).

    Returns:
        dict: ``(record index, track id) -> (jersey, confidence)``.
    """
    first, last = _span(frames)
    seconds = frame_step / fps
    gate_scale = params['id_far_gate_factor'] if side == 'far' else 1.0
    out = {}
    for direction in (1, -1):
        slots = {}
        for tid, (jersey, conf) in identity.items():
            pos = grounded.get((anchor, tid), (None, False))[0]
            slots[jersey] = {'tid': tid, 'pos': pos, 'i': anchor, 'conf': conf}
        owned = {slot['tid'] for slot in slots.values()}
        close = set()
        indices = range(anchor, len(frames)) if direction > 0 else range(anchor, -1, -1)
        for i in indices:
            boxes = _own_boxes(frames, i, grounded, side, params)

            def ended(slot, i=i, direction=direction):
                return last[slot['tid']] < i if direction > 0 else first[slot['tid']] > i

            def after(tid, slot, direction=direction):
                if direction > 0:
                    return first[tid] >= last[slot['tid']] - 1
                return last[tid] <= first[slot['tid']] + 1

            lost = [j for j, slot in slots.items() if slot['pos'] is not None and ended(slot)]
            fresh = [tid for tid in boxes if tid not in owned]
            pairs = []
            for jersey in lost:
                slot = slots[jersey]
                reach = (
                    params['id_max_speed'] * abs(i - slot['i']) * seconds + params['id_gate_m']
                ) * gate_scale
                for tid in fresh:
                    if after(tid, slot):
                        dist = math.dist(slot['pos'], boxes[tid])
                        if dist <= reach:
                            pairs.append((dist, jersey, tid))
            pairs.sort()
            taken_slots, taken_tracks = set(), set()
            for _, jersey, tid in pairs:
                if jersey in taken_slots or tid in taken_tracks:
                    continue
                rivals = sum(1 for _, j, t in pairs if (t == tid) != (j == jersey))
                decay = params['id_ambiguous_decay'] if rivals else params['id_handoff_decay']
                slot = slots[jersey]
                slot['tid'], slot['conf'] = tid, slot['conf'] * decay
                owned.add(tid)
                taken_slots.add(jersey)
                taken_tracks.add(tid)
            seen = []
            for jersey, slot in slots.items():
                if slot['tid'] in boxes:
                    slot['pos'], slot['i'] = boxes[slot['tid']], i
                    seen.append(jersey)
            for a, b in itertools.combinations(seen, 2):
                pair = (a, b)
                dist = math.dist(slots[a]['pos'], slots[b]['pos'])
                if dist < params['id_cross_m'] * gate_scale and pair not in close:
                    close.add(pair)
                    slots[a]['conf'] *= params['id_cross_decay']
                    slots[b]['conf'] *= params['id_cross_decay']
                elif dist > 2.0 * params['id_cross_m'] * gate_scale:
                    close.discard(pair)
            for jersey in seen:
                out[(i, slots[jersey]['tid'])] = (jersey, slots[jersey]['conf'])
    return out


def _softmax(scores, extra=()):
    values = list(scores.values()) + list(extra)
    top = max(values)
    norm = sum(math.exp(v - top) for v in values)
    return {j: math.exp(v - top) / norm for j, v in scores.items()}


def _number_posterior(read, params):
    scores = read.get('s')
    if not scores or not any(c.isdigit() for c in read.get('g', '')):
        return None
    if read.get('r', 1.0) < params['ocr_min_ratio']:
        return None
    if max(scores.values()) < params['ocr_min_logp']:
        return None
    return _softmax(scores, [read['o']] if read.get('o') is not None else [])


def _name_posterior(read, params):
    scores = read.get('n')
    if not scores or params['name_weight'] <= 0:
        return None
    letters = read.get('ng', '')
    allowed = params['name_fit_edits'] if len(letters) >= 4 else 0
    fits = [j for j, value in scores.items() if value[2] <= allowed]
    if len(fits) > 1:
        return None
    penalty = params['name_partial_penalty']
    logits = {}
    for jersey, (full, partial, _) in scores.items():
        top = max(full, partial - penalty)
        logits[jersey] = top + math.log(math.exp(full - top) + math.exp(partial - penalty - top))
    extra = [read['no']] if not fits and read.get('no') is not None else []
    empty = read.get('ne', float('-inf'))
    if _softmax({'': empty}, list(logits.values()) + extra)[''] > params['name_max_empty']:
        return None
    return _softmax(logits, extra)


def track_reads(frames, reads, fps, params):
    """Per-track jersey reads (``jersey.read_rally``) as weighted per-read posteriors.

    A number read counts when its free reading holds a digit, the digits are large enough to
    be a back number (``ocr_min_ratio`` of the box height; chest numbers are too small to
    read) and its best roster number fits (``ocr_min_logp``). Its posterior is a softmax over
    the roster plus "another number" (the read's ``o``), so partial reads spread their mass.

    A name read counts unless its greedy letters fit part of more than one listed name (``SA``
    starts SARI, SAYU and SALCEDO), allowing ``name_fit_edits`` letter edits from four letters
    on, or the band is likely blank (``name_max_empty``). Its posterior is a softmax over the
    listed names (a partial reading costing ``name_partial_penalty``) plus, when the letters
    fit no listed name, "other text" (the greedy reading's path score), so a name that is not
    listed counts against the listed ones. It weighs ``name_weight`` reads.

    Returns:
        dict: ``track id -> [(t, {jersey: probability}, weight), ...]``.
    """
    by_frame = {record['f']: record for record in frames}
    out = {}
    for read in reads or ():
        record = by_frame.get(read['f'])
        tids = (record or {}).get('tid') or []
        if read['k'] >= len(tids):
            continue
        entries = out.setdefault(tids[read['k']], [])
        number = _number_posterior(read, params)
        if number is not None:
            entries.append((read['f'] / fps, number, 1.0))
        name = _name_posterior(read, params)
        if name is not None:
            entries.append((read['f'] / fps, name, params['name_weight']))
    return {tid: entries for tid, entries in out.items() if entries}


def jersey_votes(entries, t, params):
    """Smoothed vote share of each jersey among a track's reads within ``ocr_window_s`` of t.

    Consecutive crops of one back are far from independent and image tracks can jump to
    another player, so reads are pooled only near the touch, as weighted votes rather than as
    multiplied likelihoods, and ``ocr_prior_reads`` pseudo-reads keep a few reads modest.

    Args:
        entries (list): ``track_reads`` entries ``(t, posterior[, weight])``.

    Returns:
        dict | None: ``jersey -> share`` (shares sum to less than 1), or None when the reads
            near t weigh less than ``ocr_min_reads``.
    """
    near = [
        (entry[1], entry[2] if len(entry) > 2 else 1.0)
        for entry in entries or ()
        if abs(entry[0] - t) <= params['ocr_window_s']
    ]
    weight = sum(w for _, w in near)
    if not near or weight < params['ocr_min_reads'] - 1e-9:
        return None
    total = weight + params['ocr_prior_reads']
    votes = {}
    for posterior, w in near:
        for jersey, value in posterior.items():
            votes[jersey] = votes.get(jersey, 0.0) + w * value
    return {j: v / total for j, v in votes.items()}


def pin_identities(identity, votes, allowed, params):
    """Overrule the formation fit with confident jersey reads of tracks present at the anchor.

    A track whose reads give one allowed jersey a vote share of at least ``ocr_pin`` takes
    that jersey; whichever track the formation had given it loses its identity.

    Args:
        identity (dict): ``formation_identity`` output, ``tid -> (jersey, confidence)``.
        votes (dict): ``tid -> jersey_votes(...)`` for own-team tracks at the anchor (not the
            server).
        allowed (set): Jerseys a read may pin (on court, not the server).

    Returns:
        dict: The updated identity.
    """
    pinned = {}
    for tid, shares in votes.items():
        jersey = max(shares, key=shares.get) if shares else None
        if jersey in allowed and shares[jersey] >= params['ocr_pin']:
            if jersey not in pinned or shares[jersey] > pinned[jersey][1]:
                pinned[jersey] = (tid, shares[jersey])
    if not pinned:
        return identity
    pinned_tracks = {tid for tid, _ in pinned.values()}
    updated = {
        tid: value
        for tid, value in identity.items()
        if value[0] not in pinned and tid not in pinned_tracks
    }
    for jersey, (tid, share) in pinned.items():
        updated[tid] = (jersey, min(0.95, share))
    return updated


def base_spots(positions, roles):
    """Each on-court jersey's base spot ``(across, depth)`` in the team's frame.

    The lane comes from the player's role (``BASE_LANES``), the row from the rotation
    (positions 2-4 play in front).

    Args:
        positions (dict): Court position -> jersey (``rotation.analyze_set`` row).
        roles (dict): Jersey -> role (roster position with per-set ``@role:`` overrides).

    Returns:
        dict: ``jersey -> (across, depth)`` for jerseys whose role has a lane.
    """
    spots = {}
    for position, jersey in positions.items():
        lane = BASE_LANES.get((roles.get(jersey) or '').upper()) if jersey else None
        if lane is not None:
            row = '3' if position in FRONT_ROW else '6'
            spots[jersey] = (lane, POSITION_CENTERS[row][1])
    return spots


def base_likelihood(where, spots, on_court, params):
    """How well a touch at ``where`` (team frame) fits each jersey's base spot.

    Returns ``(1 - base_weight) + base_weight * fit`` per on-court jersey, ``fit`` being a
    Gaussian of the distance to the spot relative to the best-fitting jersey, so the factor
    stays in ``[1 - base_weight, 1]``; None when the prior is off or nothing fits.
    """
    weight = params['base_weight']
    if weight <= 0 or where is None or not spots:
        return None
    across, depth = where
    fit = {}
    for jersey in on_court:
        if jersey not in spots:
            continue
        lane, row = spots[jersey]
        d2 = ((across - lane) / params['base_lane_sigma_m']) ** 2 + (
            (depth - row) / params['base_row_sigma_m']
        ) ** 2
        fit[jersey] = math.exp(-0.5 * d2)
    top = max(fit.values(), default=0.0)
    if top <= 0:
        return None
    return {j: (1.0 - weight) + weight * fit.get(j, 0.0) / top for j in on_court}


def identify(
    contact, known, on_court, front_row, setter, params, reads=None, base=None, bench=None
):
    """Jersey scores for one own-team contact.

    Combines the carried identity ``known`` (``(jersey, confidence)`` or None) with role
    priors (the setter for second touches, the front row for third touches), the base-lane
    fit ``base`` (``base_likelihood``, jersey -> factor) and, when given, the jersey-read
    posterior of the contact's own track (``reads``, jersey -> probability).

    When ``bench`` is given (e.g. segmentation-only pass-1 logs where substitutions cannot
    be read from play tokens), bench jerseys join the candidate pool at ``bench_prior`` of
    the mean on-court weight so a clear jersey read can still win while bench players never
    win without reads. When ``on_court`` is empty and ``bench`` is given, the full roster
    is scored with a uniform prior (plus the setter prior when known).

    Returns:
        list[tuple[str, float]]: ``(jersey, probability)`` sorted, highest first.
    """
    extra = [j for j in (bench or ()) if j not in on_court]
    if not on_court and not extra:
        return []
    if not on_court:
        pool = list(extra)
        prior = {j: 1.0 for j in pool}
        if contact.get('touch_index') == 2 and setter in pool and len(pool) > 1:
            rest = (1.0 - params['setter_prior']) / (len(pool) - 1)
            prior = {j: (params['setter_prior'] if j == setter else rest) for j in pool}
        likelihood = {j: 1.0 for j in pool}
        if reads:
            floor, power = params['ocr_floor'], params['ocr_power']
            likelihood = {j: (floor + reads.get(j, 0.0)) ** power for j in pool}
        scores = {j: prior[j] * likelihood[j] for j in pool}
        total = sum(scores.values()) or 1.0
        return sorted(((j, s / total) for j, s in scores.items()), key=lambda js: (-js[1], js[0]))

    prior = {j: 1.0 for j in on_court}
    touch_index = contact.get('touch_index')
    if touch_index == 2 and setter in on_court and len(on_court) > 1:
        rest = (1.0 - params['setter_prior']) / (len(on_court) - 1)
        prior = {j: (params['setter_prior'] if j == setter else rest) for j in on_court}
    elif touch_index == 3 and 0 < len(set(front_row) & set(on_court)) < len(on_court):
        front = [j for j in on_court if j in front_row]
        mass = params['front_row_prior']
        prior = {
            j: (mass / len(front) if j in front else (1.0 - mass) / (len(on_court) - len(front)))
            for j in on_court
        }
    if known and known[0] in on_court:
        jersey, conf = known
        rest = (1.0 - conf) / max(1, len(on_court) - 1)
        likelihood = {j: (conf if j == jersey else rest) for j in on_court}
    else:
        likelihood = {j: 1.0 for j in on_court}
    if base:
        likelihood = {j: likelihood[j] * base.get(j, 1.0) for j in on_court}
    base_scores = {j: prior[j] * likelihood[j] for j in on_court}
    if extra:
        mean_on = (sum(base_scores.values()) / len(on_court)) or 1.0
        bench_weight = params['bench_prior'] * mean_on
        for j in extra:
            base_scores[j] = bench_weight
    if reads:
        floor, power = params['ocr_floor'], params['ocr_power']
        scores = {j: s * (floor + reads.get(j, 0.0)) ** power for j, s in base_scores.items()}
    else:
        scores = base_scores
    total = sum(scores.values()) or 1.0
    return sorted(((j, s / total) for j, s in scores.items()), key=lambda js: (-js[1], js[0]))


def commit_identity(ranked, unread, params):
    """Name an own-team touch from its ranked jerseys, or leave it for review.

    The top jersey is committed when it reaches ``id_commit``. A touch whose number was not
    read (``unread``) is flagged ``occluded_number`` and its confidence capped at
    ``unread_id_cap``; an uncommitted touch is flagged ``low_id_confidence``.

    Returns:
        tuple: ``(jersey or None, id confidence or None, review reasons)``.
    """
    reasons = ['occluded_number'] if unread else []
    if not ranked or ranked[0][1] < params['id_commit']:
        return None, None, reasons + ['low_id_confidence']
    jersey, confidence = ranked[0]
    if unread:
        confidence = min(confidence, params['unread_id_cap'])
    return jersey, confidence, reasons


# --- assembly ---------------------------------------------------------------------------


def _round(value, digits=3):
    return round(float(value), digits)


def decode_rally(
    detections,
    court,
    rally,
    rotation_row,
    own_side,
    roster_positions,
    drift=None,
    params=None,
    jersey_reads=None,
):
    """Decode one rally into contacts (without the document envelope).

    Args:
        detections (dict): A ``detect.detect_window`` document for the rally's window.
        court (court.Court): Drift-corrected calibration for the rally.
        rally (dict): A sample rally (``start``, ``end``, ``run_window``).
        rotation_row (dict | None): ``rotation.analyze_set`` row (``serving``, ``server``,
            ``positions``); None disables the serve and identity priors.
        own_side (str): 'near' or 'far' at the rally.
        roster_positions (dict): Jersey -> role for this set (``team.json`` positions with the
            set's ``@role:`` overrides, ``MatchContext.roles``): picks the setter and the
            base lanes (``BASE_LANES``).
        drift (dict | None): ``camera.DriftTracker`` info (``correlation``).
        params (dict | None): Decoder parameters (``params_with``).
        jersey_reads (dict | None): A ``jersey.read_rally`` document for these detections.

    Returns:
        dict: ``{'contacts': [...], 'debug': {...}}``.
    """
    params = params or params_with()
    frames = detections['frames']
    fps = float(detections['fps'])
    step = int(detections.get('frame_step', 1))
    image_height = detections['image_size'][1]
    window = rally['run_window']
    scene = build_candidates(frames, fps, step, court, image_height, own_side, params)
    candidates = scene['candidates']
    serving = (rotation_row or {}).get('serving')
    other_side = 'far' if own_side == 'near' else 'near'
    serving_side = own_side if serving == 'own' else (other_side if serving else None)
    serve = find_serve(candidates, serving_side, rally['start'], params) if serving_side else None
    if serve is not None:
        serve['score'] = serve.get('touch', serve['score'])

    end_limit = min(window[1], rally['end'] + params['end_slack_s'])
    floor = params['candidate_floor']
    pool = [c for c in candidates if c['score'] >= floor and c['t'] <= end_limit]
    if serve is not None:
        # Filter before duplicate suppression, so a peak at the serve cannot suppress a
        # later real touch and then disappear itself.
        pool = [c for c in pool if c['t'] - serve['t'] >= params['min_dt_s']]
    items = suppress_duplicates([c for c in pool if c is not serve], params)
    path = decode_sequence(items, serve, params)

    inferred = None
    if serve is None and serving == 'own' and rotation_row and rotation_row.get('server'):
        first_opp = next((c for c in path if c['team'] == 'opponent'), None)
        t = (first_opp['t'] if first_opp else rally['start']) - params['inferred_serve_lead_s']
        t = _clamp(t, window[0], window[1])
        path = [c for c in path if c['t'] > t]
        inferred = {
            'i': None,
            'f': int(round(t * fps)),
            't': t,
            'tid': None,
            'team': 'own',
            'score': params['inferred_confidence'],
            'touch_index': 1,
            'inferred': True,
        }
        path.insert(0, inferred)

    positions = (rotation_row or {}).get('positions') or {}
    on_court = sorted({j for j in positions.values() if j}, key=lambda j: (len(j), j))
    lineup_unknown = bool((rotation_row or {}).get('lineup_unknown')) or not on_court
    allow_bench = bool((rotation_row or {}).get('allow_bench')) or lineup_unknown
    bench = []
    if allow_bench:
        roster = sorted(roster_positions, key=lambda j: (len(j), j))
        bench = [j for j in roster if j not in on_court]
    front_row = [positions[p] for p in FRONT_ROW if positions.get(p)]
    setter_pool = on_court if on_court else bench
    setter = next((j for j in setter_pool if (roster_positions.get(j) or '').upper() == 'S'), None)
    spots = base_spots(positions, roster_positions)
    identity, carried = {}, {}
    per_track = track_reads(frames, (jersey_reads or {}).get('reads'), fps, params)
    anchor = serve if serve is not None else next((c for c in path if c.get('i') is not None), None)
    if anchor is not None and positions:
        server_tid = serve['tid'] if serve is not None and serving == 'own' else None
        players = formation_players(
            frames, anchor['i'], scene['grounded'], own_side, server_tid, params
        )
        identity = formation_identity(players, positions, server_tid)
        if per_track:
            server = (rotation_row or {}).get('server') if server_tid is not None else None
            votes = {}
            for tid, _ in players:
                shares = jersey_votes(per_track.get(tid), anchor['t'], params)
                if tid != server_tid and shares:
                    votes[tid] = shares
            identity = pin_identities(identity, votes, set(on_court) - {server}, params)
        carried = follow_identities(
            identity, anchor['i'], frames, scene['grounded'], own_side, fps, step, params
        )

    camera_flag = (
        drift is not None and drift.get('correlation', 1.0) < params['camera_min_correlation']
    )
    threshold = params['review_threshold']
    contacts = []
    own_possessions, last_team = 0, None
    for cand in path:
        team = cand['team']
        if team == 'own' and last_team != 'own':
            own_possessions += 1
        if team != 'unknown':
            last_team = team
        contact_conf = _clamp(cand['score'], 0.0, 1.0)
        jersey, id_conf, candidates_out = None, None, []
        reasons = []
        if team == 'own':
            is_serve = (cand.get('is_serve') and serving == 'own') or cand.get('inferred')
            unread = False
            if is_serve and rotation_row and rotation_row.get('server') in on_court:
                ranked = [(rotation_row['server'], params['server_id_confidence'])]
            else:
                known = carried.get((cand['i'], cand['tid']))
                reads = jersey_votes(per_track.get(cand['tid']), cand['t'], params)
                # Players reach their base lanes once the serve is away: at once when we
                # serve, after our first attack when we receive.
                in_base = serving == 'own' or own_possessions >= 2
                where = _team_coords(cand['pos'], own_side) if cand.get('pos') else None
                base = base_likelihood(where, spots, on_court, params) if in_base else None
                ranked = identify(
                    cand, known, on_court, front_row, setter, params, reads, base, bench or None
                )
                unread = reads is None
            jersey, id_conf, reasons = commit_identity(ranked, unread, params)
            top_jersey = jersey or (ranked[0][0] if ranked else None)
            if lineup_unknown or (bench and top_jersey in bench):
                reasons.append('lineup_unknown')
            candidates_out = [
                {'jersey': j, 'score': _round(s)} for j, s in ranked[: params['max_candidates']]
            ]
        elif team == 'unknown':
            reasons.append('unknown_team')
        if id_conf is not None:
            id_conf = _round(id_conf)
        contact_conf = _round(contact_conf)
        confidence = contact_conf if id_conf is None else min(contact_conf, id_conf)
        if cand.get('inferred'):
            reasons.append('inferred_contact')
        if contact_conf < threshold:
            reasons.append('low_contact_confidence')
        if id_conf is not None and id_conf < threshold:
            reasons.append('low_id_confidence')
        rival = cand.get('rival')
        if rival is not None and rival['score'] >= params['simultaneous_ratio'] * cand['score']:
            reasons.append('simultaneous_contact')
        if camera_flag:
            reasons.append('camera_moved')
        reasons = list(dict.fromkeys(reasons))
        contacts.append(
            {
                't': _round(cand['t']),
                'frame': int(cand['f']),
                'team': team,
                'jersey': jersey,
                'confidence': confidence,
                'contact_confidence': contact_conf,
                'id_confidence': id_conf,
                'candidates': candidates_out,
                'track_id': cand['tid'],
                'source': 'model',
                'needs_review': bool(reasons) or confidence < threshold,
                'review_reasons': reasons,
            }
        )
    contacts = [c for c in contacts if window[0] <= c['t'] <= window[1]]
    contacts.sort(key=lambda c: c['t'])
    for number, contact in enumerate(contacts, 1):
        contact['id'] = number
    debug = {
        'serving': serving,
        'serve_t': None if serve is None else _round(serve['t']),
        'inferred_serve': inferred is not None,
        'candidates': len(candidates),
        'kept': len(contacts),
        'identified_tracks': len(identity),
        'read_tracks': len(per_track),
    }
    return {'contacts': contacts, 'debug': debug}


def contacts_document(
    dataset,
    match_file,
    set_index,
    video_file,
    fps,
    rally,
    contacts,
    model_id,
    params,
    jersey_model=None,
):
    """Wrap decoded contacts in the ``contacts.json`` envelope (see ``contacts.py``)."""
    models = {'players_ball_touch': model_id}
    if jersey_model:
        models['text_recognition'] = jersey_model
    ordered = [
        {
            key: contact[key]
            for key in (
                'id',
                't',
                'frame',
                'team',
                'jersey',
                'confidence',
                'contact_confidence',
                'id_confidence',
                'candidates',
                'track_id',
                'source',
                'needs_review',
                'review_reasons',
            )
        }
        for contact in contacts
    ]
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match_file,
        'set_index': set_index,
        'video': {'file': video_file, 'fps': fps},
        'generator': {
            'name': 'video_ai.phase1',
            'version': DECODER_VERSION,
            'mode': 'assisted',
            'config_sha': params_sha(params),
            'models': models,
            'params': params,
        },
        'review_threshold': params['review_threshold'],
        'rally': {'rally_id': rally['rally_id'], 'run_window': list(rally['run_window'])},
        'contacts': ordered,
    }
