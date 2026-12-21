"""trajectories.json: Phase 2's ball flights between Phase 1 contacts (standard library only).

For every contact of a rally (after human corrections) this module fits the ball's flight to
the cached image-space ball detections (``ballistics.fit_flight``), anchored softly at the
toucher's feet, and records where the ball went:

- ``origin``: the toucher's court position and the fitted ball height at the contact;
- ``destination``: the next contact, the floor (first landing), the net, or out of view;
- ``net_crossing`` and ``floor_contact`` events, with propagated uncertainties;
- ``contact_check``: physical evidence about the Phase 1 contact itself (read-only: this
  module never changes ``contacts.json``).

Locations are facts, not verdicts: ``region: "out"`` says where a point lies. Grades, action
letters and outcomes belong to Phase 3, so the validator rejects them anywhere in the file.
The landing is the gravity-only extrapolation of the fitted flight, not an observed bounce.
"""

import hashlib
import json
import math

from video_ai.ballistics import (
    BALL_RADIUS_M,
    MAX_CONTACT_HEIGHT_M,
    MIN_CONTACT_HEIGHT_M,
    Anchor,
    Observation,
    fit_flight,
)
from video_ai.common import ERROR, WARN, is_confidence, is_number
from video_ai.contacts import forbidden_keys
from video_ai.court import (
    CENTER_Y_M,
    COURT_LENGTH_M,
    COURT_WIDTH_M,
    between_antennae,
    floor_region,
)
from video_ai.phase1 import ground_all, params_with
from video_ai.tracking import track_players

SCHEMA_VERSION = 1
GENERATOR_NAME = 'video_ai.phase2'
GENERATOR_VERSION = '0.1.0'
DESTINATION_KINDS = ('next_contact', 'floor', 'net', 'out_of_view', 'unknown')
REGIONS = ('court', 'out', 'net', 'unknown')
OUT_KINDS = ('long', 'side', 'long_side')
SIDES = ('near', 'far')
DEFENDING = ('own', 'opponent')
ORIGIN_SOURCES = ('toucher_feet', 'unknown')
REVIEW_REASONS = (
    'ball_lost',
    'fit_failed',
    'near_line',
    'extrapolated_landing',
    'implausible_landing',
    'offscreen',
    'calibration_uncertain',
    'ball_far_from_toucher',
    'closer_player_exists',
    'after_floor_contact',
    'team_net_mismatch',
    'upstream_unidentified',
)
# Phase 2 records locations (zones, coordinates); judging them is Phase 3's job.
FORBIDDEN_FIELDS = ('grade', 'action', 'outcome', 'quality', 'point_won', 'won', 'lost')
# The net (9.5-10 m long) reaches up to 0.5 m beyond each sideline; its mesh is 1 m deep.
NET_OVERHANG_M = 0.5
NET_MESH_HEIGHT_M = 1.0
TOP_LEVEL_FIELDS = (
    'schema_version',
    'dataset',
    'match_file',
    'set_index',
    'rally',
    'generator',
    'inputs',
    'camera',
    'review_threshold',
    'segments',
)
SEGMENT_FIELDS = (
    'contact_id',
    't_start',
    't_end',
    'origin',
    'destination',
    'net_crossing',
    'floor_contact',
    'fit',
    'contact_check',
    'confidence',
    'needs_review',
    'review_reasons',
)
DEFAULT_PARAMS = {
    # Frames skipped on each side of a contact (the ball is in the player's hands).
    'contact_gap_frames': 2,
    # The last contact's flight is fitted over at most this long (later frames are play-out).
    'last_segment_max_s': 3.0,
    'ball_min_score': 0.25,
    # Uncertainty of a box bottom (px) and of the ball's offset from the feet at a touch (m).
    'foot_sigma_px': 8.0,
    'reach_sigma_m': 0.5,
    'clipped_extra_sigma_m': 1.0,
    # contact_check: a ball farther than this from the toucher at every plausible height.
    'reach_m': 1.2,
    'closer_margin_m': 0.5,
    'contact_window_frames': 2,
    # Painted lines are 5 cm wide; a call closer than max(line, 2 sigma) is near_line.
    'line_width_m': 0.05,
    'edge_margin_px': 12.0,
    # A landing this long after the last fitted observation is an extrapolation.
    'extrapolation_s': 0.25,
    'floor_before_contact_s': 0.15,
    # A predicted landing farther than this outside the court lines is a degenerate depth fit
    # (no out ball in these gyms lands that far); it is dropped as implausible_landing.
    'landing_max_out_m': 5.0,
    # A floor contact ends the rally: a mid-rally landing followed by this many crossings above
    # the tape is a misfit (one crossing can be a post-rally toss back over the net).
    'landing_rejected_after_crossings': 2,
    # A crossing more than this far below the tape (a positive depth) cannot precede another
    # contact: the mesh is there.
    'crossing_max_below_tape_m': 0.6,
    # A ball fitted this far past the net after crossing it did not stop at the net.
    'net_pass_margin_m': 0.5,
    # A net ball is tracked up to the net: a hit predicted later than this is extrapolated.
    'net_support_s': 0.1,
    # Faster than any spike or serve in these leagues: a degenerate depth fit.
    'max_horizontal_speed_mps': 28.0,
    'rmse_scale_px': 6.0,
    'review_threshold': 0.6,
    'ransac_trials': 80,
    'seed': 0,
}


def params_with_overrides(overrides=None):
    """``DEFAULT_PARAMS`` with ``overrides`` applied (unknown keys raise ValueError)."""
    params = dict(DEFAULT_PARAMS)
    for key, value in (overrides or {}).items():
        if key not in params:
            raise ValueError(f'unknown trajectories parameter {key!r}')
        params[key] = value
    return params


def params_sha(params):
    """Short digest of the parameters, recorded as ``generator.config_sha``."""
    payload = json.dumps(params, sort_keys=True).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:12]


def file_sha256(path):
    """SHA-256 of a file's raw bytes (provenance of a consumed input)."""
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 16), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _r(value, digits):
    return None if value is None else round(float(value), digits)


def _m(value):
    return _r(value, 2)


def _s(value):
    return _r(value, 3)


# --- observations, feet and anchors -------------------------------------------------------


def ball_observations(frames, fps, t_lo, t_hi, min_score):
    """Ball detections with ``t_lo <= t <= t_hi`` and score >= ``min_score``, in time order."""
    result = []
    for record in frames:
        ball = record.get('b')
        if not ball or ball[2] < min_score:
            continue
        t = record['f'] / fps
        if t_lo <= t <= t_hi:
            result.append(Observation(t, ball[0], ball[1], max(0.0, ball[3])))
    return result


def floor_sigma(court, x, y, sigma_px):
    """Court-plane (sigma_x, sigma_y) of a floor point whose pixel is known to ``sigma_px``.

    Numerically propagates an isotropic pixel error through the image -> court homography, so
    far-court points get the larger depth uncertainty the low camera implies.
    """
    pixel = court.image_point(x, y)
    if pixel is None:
        return None
    u, v = pixel
    step = 1.0
    grads = []
    for du, dv in ((step, 0.0), (0.0, step)):
        plus = court.court_point(u + du, v + dv)
        minus = court.court_point(u - du, v - dv)
        if plus is None or minus is None:
            return None
        grads.append(((plus[0] - minus[0]) / (2 * step), (plus[1] - minus[1]) / (2 * step)))
    sx = sigma_px * math.hypot(grads[0][0], grads[1][0])
    sy = sigma_px * math.hypot(grads[0][1], grads[1][1])
    return sx, sy


def _record_index(frames, frame, max_gap):
    """Index of the cached frame nearest ``frame``, or None when none is within ``max_gap``."""
    best, best_gap = None, None
    for i, record in enumerate(frames):
        gap = abs(record['f'] - frame)
        if best_gap is None or gap < best_gap:
            best, best_gap = i, gap
    return best if best_gap is not None and best_gap <= max_gap else None


def _max_gap(params, step):
    return params['contact_window_frames'] * max(1, step)


def toucher_feet(contact, frames, grounded, court, params, step=1):
    """The toucher's feet ``{xy, sigma, clipped}`` at the contact, or None when unknown.

    Uses the contact's ``track_id`` (None for human-added contacts and inferred serves).
    """
    tid = contact.get('track_id')
    if tid is None or not frames:
        return None
    index = _record_index(frames, contact['frame'], _max_gap(params, step))
    if index is None:
        return None
    pos, clipped = grounded.get((index, tid), (None, False))
    if pos is None:
        return None
    sigma = floor_sigma(court, pos[0], pos[1], params['foot_sigma_px'])
    if sigma is None:
        return None
    extra = params['clipped_extra_sigma_m'] if clipped else 0.0
    return {
        'xy': pos,
        'sigma': (sigma[0], math.hypot(sigma[1], extra)),
        'clipped': clipped,
        'index': index,
    }


def _anchor(t, feet, params):
    if feet is None:
        return None
    reach = params['reach_sigma_m']
    return Anchor(
        t,
        feet['xy'][0],
        feet['xy'][1],
        sigma_x=math.hypot(feet['sigma'][0], reach),
        sigma_y=math.hypot(feet['sigma'][1], reach),
    )


# --- zones and line calls -----------------------------------------------------------------


def _is_near_line(x, y, sigma_xy, kind, width):
    """Whether a floor point is within ``max(width, 2 sigma)`` of the line that decides it.

    sigma is taken along each deciding boundary's normal: inside the court both the nearest
    sideline (x) and the nearest endline (y) can decide, so each axis is checked on its own;
    a point beyond a corner (``long_side``) is plausibly in only when both axes are close.
    """
    sx, sy = sigma_xy
    across = min(x, COURT_WIDTH_M - x)
    depth = min(y, COURT_LENGTH_M - y)
    near_x = abs(across) < max(width, 2.0 * sx)
    near_y = abs(depth) < max(width, 2.0 * sy)
    if kind == 'long':
        return near_y
    if kind == 'side':
        return near_x
    if kind == 'long_side':
        return near_x and near_y
    return near_x or near_y


def floor_zone(x, y, sigma_xy, own_side, params):
    """Zone object, signed boundary margin and the ``near_line`` flag for a floor point.

    Returns:
        tuple[dict, float, bool]: ``zone``, ``boundary_margin_m`` (positive inside; lines are
            in) and whether the call is within ``max(line_width_m, 2 sigma)`` of a deciding
            boundary, with sigma taken along that boundary's normal.
    """
    region = floor_region(x, y)
    zone = {
        'region': region['region'],
        'out_kind': region['out_kind'],
        'side': region['side'],
        'defending': 'own' if region['side'] == own_side else 'opponent',
        'number': region['number'],
    }
    margin = region['boundary_margin_m']
    near = False
    if sigma_xy is not None:
        near = _is_near_line(x, y, sigma_xy, region['out_kind'], params['line_width_m'])
    return zone, margin, near


def _net_zone(side, own_side):
    return {
        'region': 'net',
        'out_kind': None,
        'side': side,
        'defending': 'own' if side == own_side else 'opponent',
        'number': None,
    }


def _unknown_zone():
    return {'region': 'unknown', 'out_kind': None, 'side': None, 'defending': None, 'number': None}


# --- contact check ------------------------------------------------------------------------


def _ball_at_contact(frames, index, frame, params):
    """The best-scoring ball within ``contact_window_frames`` video frames of ``frame``."""
    reach = params['contact_window_frames']
    best = None
    for j in range(max(0, index - reach), min(len(frames), index + reach + 1)):
        if abs(frames[j]['f'] - frame) > reach:
            continue
        ball = frames[j].get('b')
        if ball and ball[2] >= params['ball_min_score'] and (best is None or ball[2] > best[2]):
            best = ball
    return best


def _reach_distance(camera, ball, xy):
    """Smallest horizontal distance (m) from ``xy`` to the ball's ray at contact heights.

    The ray's part between ``MIN_CONTACT_HEIGHT_M`` and ``MAX_CONTACT_HEIGHT_M`` (in front of
    the camera) projects to a floor segment; the distance to it is exact, which matters for
    far-court touches whose nearly horizontal rays span meters per decimeter of height.
    """
    origin = camera.center
    d = camera.ray(ball[0], ball[1])
    lo, hi = 0.0, math.inf
    if abs(d[2]) < 1e-12:
        if not MIN_CONTACT_HEIGHT_M <= origin[2] <= MAX_CONTACT_HEIGHT_M:
            return None
    else:
        a = (MIN_CONTACT_HEIGHT_M - origin[2]) / d[2]
        b = (MAX_CONTACT_HEIGHT_M - origin[2]) / d[2]
        lo, hi = max(lo, min(a, b)), max(a, b)
    if hi <= lo:
        return None
    horizontal = d[0] * d[0] + d[1] * d[1]
    s = lo
    if horizontal > 1e-12:
        s = ((xy[0] - origin[0]) * d[0] + (xy[1] - origin[1]) * d[1]) / horizontal
        s = min(max(s, lo), hi)
    return math.hypot(origin[0] + s * d[0] - xy[0], origin[1] + s * d[1] - xy[1])


def contact_check(contact, frames, grounded, camera, feet, previous, params, step=1):
    """Physical evidence about one Phase 1 contact (no changes to the contact).

    Args:
        previous (dict | None): ``{'team', 'fit', 'net_crossing', 'floor_contact'}`` of the
            previous segment; its crossing is already bounded to that segment's time span.
        step (int): The detections' ``frame_step``.

    Returns:
        tuple[dict, list[str]]: The ``contact_check`` object and its review reasons.
    """
    reasons = []
    distance = closer = None
    best_other = None
    index = (
        feet['index'] if feet else _record_index(frames, contact['frame'], _max_gap(params, step))
    )
    ball = _ball_at_contact(frames, index, contact['frame'], params) if index is not None else None
    if ball is not None and feet is not None:
        distance = _reach_distance(camera, ball, feet['xy'])
        record = frames[index]
        for tid in record.get('tid', ()):
            if tid == contact.get('track_id'):
                continue
            pos, _ = grounded.get((index, tid), (None, False))
            if pos is None:
                continue
            other = _reach_distance(camera, ball, pos)
            if other is None or distance is None:
                continue
            if other < distance - params['closer_margin_m'] and other <= params['reach_m']:
                if best_other is None or other < best_other:
                    best_other = other
                    closer = {'track_id': tid, 'distance_m': _m(other)}
    if distance is not None and distance > params['reach_m']:
        reasons.append('ball_far_from_toucher')
    if closer is not None:
        reasons.append('closer_player_exists')

    after_floor = False
    crossings = None
    if previous is not None:
        landing = previous['floor_contact']
        after_floor = (
            landing is not None and landing['t'] < contact['t'] - params['floor_before_contact_s']
        )
        if previous['fit'] is not None:
            crossings = 0 if previous['net_crossing'] is None else 1
            teams = (previous['team'], contact.get('team'))
            if all(team in DEFENDING for team in teams):
                changed = teams[0] != teams[1]
                if changed != (crossings == 1):
                    reasons.append('team_net_mismatch')
    if after_floor:
        reasons.append('after_floor_contact')
    check = {
        'ball_to_toucher_m': _m(distance),
        'closer_track': closer,
        'after_floor_contact': after_floor,
        'net_crossings_since_previous': crossings,
    }
    return check, reasons


# --- segments -----------------------------------------------------------------------------


def _fit_segment(camera, observations, start, end, net_y, params):
    try:
        return fit_flight(
            camera,
            observations,
            start_anchor=start,
            end_anchor=end,
            net_y=net_y,
            seed=params['seed'],
            ransac_trials=params['ransac_trials'],
        )
    except ValueError:
        return None


def _near_edge(camera, observation, margin):
    width, _ = camera.image_size
    return observation.u < margin or observation.u > width - margin or observation.v < margin


def _confidence(fit, params):
    if fit is None:
        return 0.0
    share = len(fit.inliers) / max(1, fit.n_observations)
    return share * math.exp(-((fit.rmse_px / params['rmse_scale_px']) ** 2))


def build_segment(
    contact, nxt, frames, fps, grounded, court, camera, own_side_at, net_height_m, params, step=1
):
    """One segment: the ball's flight from ``contact`` until ``nxt`` (or the end of play).

    Returns:
        tuple[dict, dict, dict | None, list[str]]: The segment, internal state for the next
            contact's check (``fit``, ``net_crossing``, ``floor_contact``, ``team``), the
            toucher's feet and the segment's review reasons.
    """
    gap = params['contact_gap_frames'] / fps
    t_start = contact['t']
    t_end = nxt['t'] if nxt else t_start + params['last_segment_max_s']
    observations = ball_observations(
        frames, fps, t_start + gap, t_end - gap, params['ball_min_score']
    )
    feet = toucher_feet(contact, frames, grounded, court, params, step)
    next_feet = toucher_feet(nxt, frames, grounded, court, params, step) if nxt else None
    start_anchor = _anchor(t_start, feet, params)
    end_anchor = _anchor(t_end, next_feet, params) if nxt else None
    fit = None
    reasons = []
    if len(observations) < 6:
        reasons.append('ball_lost')
    else:
        fit = _fit_segment(camera, observations, start_anchor, end_anchor, CENTER_Y_M, params)
        if (
            fit is not None
            and math.hypot(fit.v0[0], fit.v0[1]) > params['max_horizontal_speed_mps']
        ):
            fit = None
        if fit is None:
            reasons.append('fit_failed')
    if contact.get('team') == 'unknown':
        reasons.append('upstream_unidentified')

    own_side = own_side_at(t_start)
    origin = {
        'court_xy_m': None,
        'ball_height_m': None,
        'source': 'unknown',
        'zone': _unknown_zone(),
    }
    if feet is not None:
        zone, _, _ = floor_zone(*feet['xy'], feet['sigma'], own_side, params)
        origin.update(
            {'court_xy_m': [_m(feet['xy'][0]), _m(feet['xy'][1])], 'source': 'toucher_feet'}
        )
        origin['zone'] = zone
    if fit is not None:
        origin['ball_height_m'] = _m(fit.position(t_start)[2])

    # The flight ends at the next contact or the predicted landing (the last segment, which
    # has no next contact, at the landing); a crossing outside [t_start, end] is not real.
    flight_end = t_end
    if fit is not None and fit.landing_t is not None:
        flight_end = min(t_end, fit.landing_t) if nxt is not None else fit.landing_t
    net_crossing = None
    hits_net = False
    crossing = fit.plane_crossing(CENTER_Y_M, t_start, flight_end) if fit is not None else None
    if crossing is not None:
        net_t, height, sigma = crossing
        x = fit.position(net_t)[0]
        above_tape = height - BALL_RADIUS_M - net_height_m
        if nxt is not None and -above_tape > params['crossing_max_below_tape_m']:
            # Play went on, so the ball did not go through the mesh: a poorly fitted depth.
            crossing = None
    if crossing is not None:
        net_crossing = {
            't': _s(net_t),
            'x_m': _m(x),
            'height_above_tape_m': _m(above_tape),
            'sigma_m': _m(sigma),
            'between_antennae': between_antennae(x, BALL_RADIUS_M),
        }
        # A ball seen well past the net after the crossing went over (e.g. off the tape). The
        # horizontal velocity is constant, so the last inlier is the farthest past the net.
        last_t = observations[fit.inliers[-1]].t
        past_net = (fit.position(last_t)[1] - CENTER_Y_M) * math.copysign(1.0, fit.v0[1])
        passed = last_t > net_t and past_net > params['net_pass_margin_m']
        hits_net = (
            not passed
            and net_t <= last_t + params['net_support_s']
            and -NET_OVERHANG_M <= x <= COURT_WIDTH_M + NET_OVERHANG_M
            and -(NET_MESH_HEIGHT_M + 2.0 * BALL_RADIUS_M) <= above_tape < 0
        )

    floor_contact = None
    last_inlier = observations[fit.inliers[-1]] if fit is not None else None
    landed = fit is not None and fit.landing_t is not None
    # Mid-rally, a "landing" just before the next touch is a low dig or pickup, not the floor
    # (the same margin, on the same rounded time, contact_check uses for after_floor_contact).
    before_next = nxt is None or (
        landed and _s(fit.landing_t) < t_end - params['floor_before_contact_s']
    )
    if landed and not (nxt is None and hits_net) and before_next:
        x, y, _ = fit.landing_xyz
        extrapolated = fit.landing_t - last_inlier.t > params['extrapolation_s']
        sigma = fit.landing_sigma_xy
        # A ball that left the image is out_of_view below; its landing is already uncertain.
        leaves_image = extrapolated and _near_edge(camera, last_inlier, params['edge_margin_px'])
        if (
            not leaves_image
            and floor_region(x, y)['boundary_margin_m'] < -params['landing_max_out_m']
        ):
            reasons.append('implausible_landing')
        else:
            floor_contact = {
                't': _s(fit.landing_t),
                'court_xy_m': [_m(x), _m(y)],
                'sigma_xy_m': None if sigma is None else [_m(sigma[0]), _m(sigma[1])],
                'extrapolated': extrapolated,
            }

    destination = {
        'kind': 'unknown',
        'contact_id': None,
        'court_xy_m': None,
        'sigma_xy_m': None,
        'ball_height_m': None,
        'boundary_margin_m': None,
        'zone': _unknown_zone(),
    }
    if nxt is not None:
        destination['kind'] = 'next_contact'
        destination['contact_id'] = nxt['id']
        if fit is not None:
            destination['ball_height_m'] = _m(fit.position(t_end)[2])
        if next_feet is not None:
            zone, margin, _ = floor_zone(
                *next_feet['xy'], next_feet['sigma'], own_side_at(t_end), params
            )
            destination.update(
                {
                    'court_xy_m': [_m(next_feet['xy'][0]), _m(next_feet['xy'][1])],
                    'sigma_xy_m': [_m(next_feet['sigma'][0]), _m(next_feet['sigma'][1])],
                    'boundary_margin_m': _m(margin),
                    'zone': zone,
                }
            )
    elif fit is not None:
        origin_side = 'near' if fit.position(t_start)[1] <= CENTER_Y_M else 'far'
        if hits_net:
            destination.update(
                {
                    'kind': 'net',
                    'court_xy_m': [net_crossing['x_m'], _m(CENTER_Y_M)],
                    'ball_height_m': _m(crossing[1]),
                    'zone': _net_zone(origin_side, own_side),
                }
            )
        elif floor_contact is not None:
            x, y, _ = fit.landing_xyz
            sigma = fit.landing_sigma_xy
            zone, margin, near = floor_zone(x, y, sigma, own_side_at(fit.landing_t), params)
            out_of_view = floor_contact['extrapolated'] and _near_edge(
                camera, last_inlier, params['edge_margin_px']
            )
            destination.update(
                {
                    'kind': 'out_of_view' if out_of_view else 'floor',
                    'court_xy_m': [_m(x), _m(y)],
                    'sigma_xy_m': None if sigma is None else [_m(sigma[0]), _m(sigma[1])],
                    'ball_height_m': _m(BALL_RADIUS_M),
                    'boundary_margin_m': _m(margin),
                    'zone': zone,
                }
            )
            if out_of_view:
                reasons.append('offscreen')
            if floor_contact['extrapolated']:
                reasons.append('extrapolated_landing')
            if near or sigma is None:
                reasons.append('near_line')

    segment = {
        'contact_id': contact['id'],
        't_start': _s(t_start),
        't_end': _s(t_end),
        'origin': origin,
        'destination': destination,
        'net_crossing': net_crossing,
        'floor_contact': floor_contact,
        'fit': None
        if fit is None
        else {
            'ok': True,
            'apex_height_m': _m(fit.apex_height),
            'apex_t': _s(fit.apex_t),
            'apex_sigma_m': _m(fit.apex_sigma),
            'rmse_px': _r(fit.rmse_px, 2),
            'n_inliers': len(fit.inliers),
            'n_obs': fit.n_observations,
            'last_inlier_t': _s(last_inlier.t),
            'p0_m': [_m(v) for v in fit.p0],
            'v0_mps': [_m(v) for v in fit.v0],
            't0': _s(fit.t0),
        },
        'confidence': _r(_confidence(fit, params), 3),
    }
    state = {
        'fit': fit,
        'net_crossing': net_crossing,
        'floor_contact': floor_contact,
        'team': contact.get('team'),
    }
    return segment, state, feet, reasons


def build_trajectories(
    contacts_doc,
    detections,
    court,
    camera,
    own_side_at,
    *,
    inputs,
    drift=None,
    params=None,
    net_height_m=2.24,
):
    """Build a trajectories document for one rally.

    Args:
        contacts_doc (dict): A valid (merged) contacts document.
        detections (dict): The rally's ``detect.detect_window`` document (not modified).
        court (court.Court): The rally's drift-corrected floor calibration.
        camera (camera_model.Camera): The same calibration as a pinhole camera.
        own_side_at (callable): ``t -> 'near' | 'far'``, our half at video time ``t``.
        inputs (dict): Provenance: ``contacts``, ``contacts_sha256``, ``corrections``,
            ``corrections_sha256``, ``detections``, ``detections_sha256``.
        drift (dict | None): The drift sidecar values (``shift_px``, ``correlation``,
            ``min_correlation``, ``error``).
        params (dict | None): ``params_with_overrides`` result.
        net_height_m (float): Net tape height.

    Returns:
        dict: The trajectories document (validate with ``validate_trajectories``).
    """
    params = params or params_with_overrides()
    frames = [dict(record) for record in detections['frames']]
    fps = float(detections['fps'])
    step = int(detections.get('frame_step', 1))
    tracks = track_players(frames)
    phase1_params = params_with((contacts_doc.get('generator') or {}).get('params'))
    grounded = ground_all(tracks, court, detections['image_size'][1], fps, step, phase1_params)

    drift = drift or {}
    correlation = drift.get('correlation', 1.0)
    # Mirrors camera.trusted_calibration: a failed (0) or weak registration was not applied.
    calibration_uncertain = (
        bool(drift.get('error'))
        or not is_number(correlation)
        or correlation <= 0.0
        or correlation < (drift.get('min_correlation') or 0.0)
    )
    contacts = sorted(contacts_doc['contacts'], key=lambda c: c['t'])
    built = []
    for i, contact in enumerate(contacts):
        nxt = contacts[i + 1] if i + 1 < len(contacts) else None
        built.append(
            build_segment(
                contact,
                nxt,
                frames,
                fps,
                grounded,
                court,
                camera,
                own_side_at,
                net_height_m,
                params,
                step,
            )
        )
    # A floor contact ends the rally, so a mid-rally landing before play crossed the net again
    # (over the tape, more than once) was never on the floor.
    for i, (segment, state, _, reasons) in enumerate(built):
        if segment['floor_contact'] is None or segment['destination']['kind'] != 'next_contact':
            continue
        over = sum(
            1
            for later, _, _, _ in built[i + 1 :]
            if later['net_crossing'] is not None
            and later['net_crossing']['height_above_tape_m'] >= 0
        )
        if over >= params['landing_rejected_after_crossings']:
            segment['floor_contact'] = state['floor_contact'] = None
            reasons.append('implausible_landing')
    segments, previous = [], None
    for contact, (segment, state, feet, reasons) in zip(contacts, built, strict=True):
        check, check_reasons = contact_check(
            contact, frames, grounded, camera, feet, previous, params, step
        )
        segment['contact_check'] = check
        reasons = reasons + check_reasons
        if calibration_uncertain:
            reasons.append('calibration_uncertain')
        reasons = [r for r in REVIEW_REASONS if r in reasons]
        segment['review_reasons'] = reasons
        segment['needs_review'] = (
            bool(reasons) or segment['confidence'] < params['review_threshold']
        )
        segments.append({key: segment[key] for key in SEGMENT_FIELDS})
        previous = state

    return {
        'schema_version': SCHEMA_VERSION,
        'dataset': contacts_doc['dataset'],
        'match_file': contacts_doc['match_file'],
        'set_index': contacts_doc['set_index'],
        'rally': contacts_doc.get('rally'),
        'generator': {
            'name': GENERATOR_NAME,
            'version': GENERATOR_VERSION,
            'config_sha': params_sha(params),
            'params': params,
        },
        'inputs': inputs,
        'camera': {
            'focal_px': _r(camera.focal_px, 1),
            'center_m': [_m(v) for v in camera.center],
            'drift_shift_px': _r(drift.get('shift_px'), 1),
            'drift_correlation': _r(drift.get('correlation'), 3),
            'calibration_trusted': not calibration_uncertain,
            'net_height_m': _m(net_height_m),
        },
        'review_threshold': params['review_threshold'],
        'segments': segments,
    }


# --- validation ---------------------------------------------------------------------------


def _check_xy(value, where, issues, required=False):
    if value is None:
        if required:
            issues.append((ERROR, where, 'expected [x, y] meters'))
        return
    if not (isinstance(value, list) and len(value) == 2 and all(is_number(v) for v in value)):
        issues.append((ERROR, where, f'expected [x, y] meters, got {value!r}'))


def _check_sigma(value, where, issues):
    if value is None:
        return
    if not (
        isinstance(value, list) and len(value) == 2 and all(is_number(v) and v >= 0 for v in value)
    ):
        issues.append((ERROR, where, f'expected [sigma_x, sigma_y] >= 0, got {value!r}'))


def _check_zone(zone, where, issues):
    if not isinstance(zone, dict):
        issues.append((ERROR, where, 'expected a zone object'))
        return
    region = zone.get('region')
    if region not in REGIONS:
        issues.append((ERROR, f'{where}.region', f'expected one of {REGIONS}, got {region!r}'))
        return
    kind, side, defending, number = (
        zone.get('out_kind'),
        zone.get('side'),
        zone.get('defending'),
        zone.get('number'),
    )
    if kind is not None and kind not in OUT_KINDS:
        issues.append((ERROR, f'{where}.out_kind', f'unknown out_kind {kind!r}'))
    if (kind is not None) != (region == 'out'):
        issues.append((ERROR, f'{where}.out_kind', 'out_kind is set only for region "out"'))
    if region == 'unknown':
        if any(v is not None for v in (side, defending, number)):
            issues.append((ERROR, where, 'an unknown region has no side, defending or number'))
        return
    if side not in SIDES:
        issues.append((ERROR, f'{where}.side', f'expected near or far, got {side!r}'))
    if defending not in DEFENDING:
        issues.append((ERROR, f'{where}.defending', f'expected own or opponent, got {defending!r}'))
    if region == 'court':
        if type(number) is not int or not 1 <= number <= 6:
            issues.append((ERROR, f'{where}.number', f'expected a zone 1-6, got {number!r}'))
    elif number is not None:
        issues.append((ERROR, f'{where}.number', 'only a court point has a zone number'))


def _is_id(value):
    return type(value) is int and value >= 1


def _nested_duplicate_keys(value, where, issues):
    for key in getattr(value, 'duplicate_keys', ()):
        issues.append((ERROR, where, f'duplicate key "{key}"'))
    if isinstance(value, dict):
        for key, item in value.items():
            _nested_duplicate_keys(item, f'{where}.{key}', issues)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _nested_duplicate_keys(item, f'{where}[{i}]', issues)


def _check_segment(segment, where, ids, issues, threshold=None):
    if not isinstance(segment, dict):
        issues.append((ERROR, where, 'expected an object'))
        return
    for key in segment:
        if key not in SEGMENT_FIELDS and key not in FORBIDDEN_FIELDS:
            issues.append((WARN, f'{where}.{key}', f'unknown field "{key}"'))
    if not _is_id(segment.get('contact_id')):
        issues.append((ERROR, f'{where}.contact_id', 'expected a contact id >= 1'))
    for key in ('t_start', 't_end'):
        if not is_number(segment.get(key)) or segment.get(key) < 0:
            issues.append((ERROR, f'{where}.{key}', 'expected seconds >= 0'))
    if is_number(segment.get('t_start')) and is_number(segment.get('t_end')):
        if segment['t_end'] < segment['t_start']:
            issues.append((ERROR, f'{where}.t_end', 't_end is before t_start'))

    origin = segment.get('origin')
    if not isinstance(origin, dict):
        issues.append((ERROR, f'{where}.origin', 'expected an object'))
    else:
        source = origin.get('source')
        if source not in ORIGIN_SOURCES:
            issues.append((ERROR, f'{where}.origin.source', f'unknown source {source!r}'))
        _check_xy(
            origin.get('court_xy_m'),
            f'{where}.origin.court_xy_m',
            issues,
            required=source == 'toucher_feet',
        )
        _check_zone(origin.get('zone'), f'{where}.origin.zone', issues)

    dest = segment.get('destination')
    if not isinstance(dest, dict):
        issues.append((ERROR, f'{where}.destination', 'expected an object'))
    else:
        kind = dest.get('kind')
        if kind not in DESTINATION_KINDS:
            issues.append((ERROR, f'{where}.destination.kind', f'unknown kind {kind!r}'))
        target = dest.get('contact_id')
        if kind == 'next_contact':
            if not _is_id(target) or target not in ids:
                issues.append(
                    (ERROR, f'{where}.destination.contact_id', f'no contact with id {target!r}')
                )
        elif target is not None:
            issues.append(
                (ERROR, f'{where}.destination.contact_id', 'only next_contact names a contact')
            )
        _check_xy(
            dest.get('court_xy_m'),
            f'{where}.destination.court_xy_m',
            issues,
            required=kind in ('floor', 'net', 'out_of_view'),
        )
        _check_sigma(dest.get('sigma_xy_m'), f'{where}.destination.sigma_xy_m', issues)
        _check_zone(dest.get('zone'), f'{where}.destination.zone', issues)
        zone = dest.get('zone') if isinstance(dest.get('zone'), dict) else {}
        if kind == 'net' and zone.get('region') != 'net':
            issues.append((ERROR, f'{where}.destination.zone', 'a net destination has region net'))

    crossing = segment.get('net_crossing')
    if crossing is not None:
        if not isinstance(crossing, dict) or not isinstance(crossing.get('between_antennae'), bool):
            issues.append(
                (ERROR, f'{where}.net_crossing', 'expected {t, x_m, ..., between_antennae}')
            )
        else:
            for key in ('t', 'x_m', 'height_above_tape_m'):
                if not is_number(crossing.get(key)):
                    issues.append((ERROR, f'{where}.net_crossing.{key}', 'expected a number'))

    floor = segment.get('floor_contact')
    if floor is not None:
        if not isinstance(floor, dict) or not isinstance(floor.get('extrapolated'), bool):
            issues.append((ERROR, f'{where}.floor_contact', 'expected {t, court_xy_m, ...}'))
        else:
            if not is_number(floor.get('t')):
                issues.append((ERROR, f'{where}.floor_contact.t', 'expected seconds'))
            _check_xy(floor.get('court_xy_m'), f'{where}.floor_contact.court_xy_m', issues, True)
            _check_sigma(floor.get('sigma_xy_m'), f'{where}.floor_contact.sigma_xy_m', issues)

    fit = segment.get('fit')
    if fit is not None:
        if not isinstance(fit, dict) or fit.get('ok') is not True or not is_number(fit.get('t0')):
            issues.append(
                (ERROR, f'{where}.fit', 'expected a successful ballistic fit with finite t0')
            )
        else:
            for key in ('p0_m', 'v0_mps'):
                vector = fit.get(key)
                if not (
                    isinstance(vector, list) and len(vector) == 3 and all(map(is_number, vector))
                ):
                    issues.append(
                        (ERROR, f'{where}.fit.{key}', 'expected three finite coordinates')
                    )
            if 'last_inlier_t' in fit:
                last_t = fit['last_inlier_t']
                start, end = segment.get('t_start'), segment.get('t_end')
                if not (
                    is_number(last_t)
                    and is_number(start)
                    and is_number(end)
                    and start <= last_t <= end
                ):
                    issues.append(
                        (ERROR, f'{where}.fit.last_inlier_t', 'expected seconds within the segment')
                    )

    if not is_confidence(segment.get('confidence')):
        issues.append((ERROR, f'{where}.confidence', 'expected a number in [0, 1]'))
    reasons = segment.get('review_reasons')
    if not isinstance(reasons, list) or any(r not in REVIEW_REASONS for r in reasons):
        issues.append((ERROR, f'{where}.review_reasons', f'expected reasons from {REVIEW_REASONS}'))
    elif len(set(reasons)) != len(reasons):
        issues.append((ERROR, f'{where}.review_reasons', 'duplicate reasons'))
    if not isinstance(segment.get('needs_review'), bool):
        issues.append((ERROR, f'{where}.needs_review', 'expected true or false'))
    elif reasons and isinstance(reasons, list) and not segment['needs_review']:
        issues.append(
            (ERROR, f'{where}.needs_review', 'a segment with review reasons needs review')
        )
    elif (
        is_confidence(threshold)
        and is_confidence(segment.get('confidence'))
        and segment['confidence'] < threshold
        and not segment['needs_review']
    ):
        issues.append(
            (ERROR, f'{where}.needs_review', 'a segment below review_threshold needs review')
        )
    check = segment.get('contact_check')
    if not isinstance(check, dict) or not isinstance(check.get('after_floor_contact'), bool):
        issues.append((ERROR, f'{where}.contact_check', 'expected a contact_check object'))


_UNCHECKED = object()


def validate_trajectories(
    data, contacts_doc=None, contacts_sha256=None, corrections_sha256=_UNCHECKED
):
    """Validate a parsed trajectories document.

    Args:
        data: Parsed trajectories.json.
        contacts_doc (dict | None): The merged contacts document it was built from; when given,
            there must be exactly one segment per contact, in time order.
        contacts_sha256 (str | None): SHA-256 of the raw contacts.json, compared with
            ``inputs.contacts_sha256``.
        corrections_sha256 (str | None): SHA-256 of the corrections file that was merged
            (None: no corrections were used), compared with ``inputs.corrections_sha256``;
            omit it to skip the check.

    Returns:
        list[tuple[str, str, str]]: ``(severity, JSON path, message)`` issues.
    """
    if not isinstance(data, dict):
        return [(ERROR, '$', 'trajectories.json must be a JSON object')]
    version = data.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        return [(ERROR, 'schema_version', f'unsupported schema_version {version!r}')]
    issues = []
    _nested_duplicate_keys(data, '$', issues)
    issues += forbidden_keys(data, fields=FORBIDDEN_FIELDS, label='Phase 2 trajectories')
    for key in data:
        if key not in TOP_LEVEL_FIELDS and key not in FORBIDDEN_FIELDS:
            issues.append((WARN, key, f'unknown field "{key}"'))
    for key in ('dataset', 'match_file'):
        if not isinstance(data.get(key), str) or not data.get(key):
            issues.append((ERROR, key, f'{key} is required'))
    if type(data.get('set_index')) is not int or data['set_index'] < 1:
        issues.append((ERROR, 'set_index', 'expected a set number >= 1'))
    if not is_confidence(data.get('review_threshold')):
        issues.append((ERROR, 'review_threshold', 'expected a number in [0, 1]'))
    inputs = data.get('inputs')
    if not isinstance(inputs, dict) or not isinstance(inputs.get('contacts_sha256'), str):
        issues.append((ERROR, 'inputs', 'expected inputs with contacts_sha256'))
    elif contacts_sha256 is not None and inputs['contacts_sha256'] != contacts_sha256:
        issues.append((ERROR, 'inputs.contacts_sha256', 'contacts.json changed since this run'))
    if (
        isinstance(inputs, dict)
        and corrections_sha256 is not _UNCHECKED
        and inputs.get('corrections_sha256') != corrections_sha256
    ):
        issues.append(
            (
                ERROR,
                'inputs.corrections_sha256',
                'the merged corrections differ from this run (changed, added or removed)',
            )
        )

    segments = data.get('segments')
    if not isinstance(segments, list):
        issues.append((ERROR, 'segments', 'expected a list'))
        return issues
    ids = {c['id'] for c in contacts_doc['contacts']} if contacts_doc else None
    seen_ids = [s.get('contact_id') for s in segments if isinstance(s, dict)]
    seen_ids = [i for i in seen_ids if _is_id(i)]
    known = ids if ids is not None else set(seen_ids)
    threshold = data.get('review_threshold')
    previous_t = None
    for i, segment in enumerate(segments):
        where = f'segments[{i}]'
        _check_segment(segment, where, known, issues, threshold)
        if not isinstance(segment, dict):
            continue
        if is_number(segment.get('t_start')):
            if previous_t is not None and segment['t_start'] < previous_t:
                issues.append((ERROR, f'{where}.t_start', 'segments are not in time order'))
            previous_t = segment['t_start']
        dest = segment.get('destination')
        if isinstance(dest, dict) and dest.get('kind') == 'next_contact':
            following = segments[i + 1] if i + 1 < len(segments) else None
            expected = following.get('contact_id') if isinstance(following, dict) else None
            if expected is None or dest.get('contact_id') != expected:
                issues.append(
                    (
                        ERROR,
                        f'{where}.destination.contact_id',
                        f"next_contact must name the next segment's contact ({expected!r})",
                    )
                )
    if len(set(seen_ids)) != len(seen_ids):
        issues.append((ERROR, 'segments', 'more than one segment for a contact'))
    if ids is not None and set(seen_ids) != ids:
        missing = sorted(ids - set(seen_ids))
        extra = sorted(set(seen_ids) - ids, key=str)
        issues.append(
            (
                ERROR,
                'segments',
                f'one segment per contact expected (missing {missing}, unknown {extra})',
            )
        )
    return issues
