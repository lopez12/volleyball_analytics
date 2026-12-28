"""Phase 3: action classification, grading, outcomes and draft log export (stdlib only).

Combines Phase 1 contacts (``contacts.json``) with Phase 2 trajectories (``trajectories.json``)
and optional human landing labels (``landings.json``) to produce:

- ``events.json``: structured rallies with action letters, pure trajectory metrics, graded
  touches, inferred outcomes, confidences and review flags;
- ``<match>.draft.txt``: draft match log in the existing grammar (never written under ``teams/``,
  gated by ``validate_logs.validate_file`` and an ``analytics.parse_log`` round trip);
- ``review.json``: every flagged rally/touch with draft line numbers, ``@t:`` windows, contact
  ids and scoreboard reconciliation hints.

Every rule threshold lives in a versioned JSON file (``grading_rules.v1.json``). This module
uses only the Python standard library and never mutates canonical match logs or root modules.
"""

import hashlib
import json
import math
from pathlib import Path

from analytics import (
    ACTIONS,
    GRADES,
    landings_sidecar_path,
    load_team_config,
    parse_log,
)
from validate_logs import validate_file
from video_ai.common import (
    ERROR,
    REPO_ROOT,
    TEAMS_DIR,
    WORK_DIR,
    dataset_dir,
    is_confidence,
    is_number,
    load_roster,
    match_log_path,
    read_json,
    write_json,
    write_text,
)
from video_ai.compare import rally_contacts_path, rally_trajectories_path
from video_ai.contacts import load_contacts
from video_ai.court import CENTER_Y_M, COURT_LENGTH_M, COURT_WIDTH_M, floor_region
from video_ai.landings import landing_for_rally, read_landings
from video_ai.manifest import default_manifest_path, get_set, load_manifest, net_height, own_side_at
from video_ai.trajectories import file_sha256, validate_trajectories

KIND = 'va-events'
SCHEMA_VERSION = 1
GENERATOR_NAME = 'video_ai.phase3'
GENERATOR_VERSION = '0.1.0'
DEFAULT_RULES_PATH = Path(__file__).resolve().with_name('grading_rules.v1.json')

ACTION_SET = frozenset(ACTIONS)
GRADE_ORDER = tuple(GRADES)  # ('#', '+', '!', '-')
GRADE_SET = frozenset(GRADES)
OUTCOME_RESULTS = ('won', 'lost')
OUTCOME_CAUSES = (None, 're', 'se')
TERMINAL_ACTIONS = frozenset(('A', 'S', 'B'))
VALID_BLOCK_TOUCH_OUT = ('kill_flagged', 'rival_error_flagged')
VALID_ID_BELOW = ('team_token',)

REQUIRED_RULE_SECTIONS = (
    'reception',
    'defense',
    'attack',
    'serve',
    'block',
    'set',
    'rally',
    'id_policy',
    'ungraded_policy',
    'review',
)


class ExportValidationError(ValueError):
    """Raised when an exported draft fails ``validate_logs`` or ``parse_log`` round trip."""

    def __init__(self, message, issues=None):
        super().__init__(message)
        self.issues = issues or []


def _r(value, digits=3):
    return None if value is None else round(float(value), digits)


def _clamp01(value):
    return max(0.0, min(1.0, float(value)))


def _add_reason(reasons, reason):
    if reason and reason not in reasons:
        reasons.append(reason)


def _opponent_side(side):
    if side == 'near':
        return 'far'
    if side == 'far':
        return 'near'
    return None


def _defending_for(side, own_side):
    if side not in ('near', 'far') or own_side not in ('near', 'far'):
        return None
    return 'own' if side == own_side else 'opponent'


def _team_frame_zone(zone, own_side):
    """Ensure ``zone`` dict has ``region``, ``out_kind``, ``side``, ``defending``, ``number``."""
    if not isinstance(zone, dict):
        return {
            'region': 'unknown',
            'out_kind': None,
            'side': None,
            'defending': None,
            'number': None,
        }
    side = zone.get('side')
    defending = zone.get('defending')
    if defending is None and side in ('near', 'far') and own_side in ('near', 'far'):
        defending = _defending_for(side, own_side)
    return {
        'region': zone.get('region', 'unknown'),
        'out_kind': zone.get('out_kind'),
        'side': side,
        'defending': defending,
        'number': zone.get('number'),
    }


def _xy_from_point(pt):
    if isinstance(pt, (list, tuple)) and len(pt) == 2 and is_number(pt[0]) and is_number(pt[1]):
        return float(pt[0]), float(pt[1])
    return None


def _margin_confidence(value, threshold, sigma, min_base=0.65, max_conf=0.95):
    """Map distance-to-threshold / uncertainty to ``(confidence, near_threshold)``."""
    dist = abs(float(value) - float(threshold))
    if sigma is None or not is_number(sigma) or sigma <= 0:
        eff_sigma = max(0.05, 0.1 * abs(float(threshold)) if threshold else 0.1)
    else:
        eff_sigma = max(0.01, float(sigma))
    z = dist / eff_sigma
    if z < 1.0:
        # Uncertainty straddles the threshold: cap below typical review threshold (0.6).
        conf = 0.35 + 0.2 * z
        return _r(_clamp01(conf), 3), True
    # Smoothly rise from min_base up to max_conf as separation grows.
    frac = min(1.0, (z - 1.0) / 3.0)
    conf = min_base + frac * (max_conf - min_base)
    return _r(_clamp01(conf), 3), False


def _downgrade_grade(grade, steps, floor_grade='!'):
    if grade not in GRADE_ORDER or steps <= 0:
        return grade
    idx = GRADE_ORDER.index(grade)
    floor_idx = GRADE_ORDER.index(floor_grade)
    return GRADE_ORDER[min(idx + steps, floor_idx)]


# --- Rules loading & validation -------------------------------------------------------------


def rules_sha(rules):
    """Return a 12-hex SHA-256 digest of a canonicalized rules dictionary."""
    payload = json.dumps(rules, sort_keys=True).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:12]


def validate_rules(rules):
    """Validate a Phase 3 grading-rules dictionary; returns ``(severity, path, msg)`` list."""
    issues = []
    if not isinstance(rules, dict):
        return [(ERROR, '$', 'rules must be a JSON object')]
    if type(rules.get('schema_version')) is not int or rules['schema_version'] != 1:
        issues.append((ERROR, 'schema_version', 'expected integer 1'))
    if not isinstance(rules.get('rules_version'), str) or not rules['rules_version'].strip():
        issues.append((ERROR, 'rules_version', 'expected non-empty string'))
    for section in REQUIRED_RULE_SECTIONS:
        if not isinstance(rules.get(section), dict):
            issues.append((ERROR, section, 'expected object'))
    if issues:
        return issues

    for family in ('reception', 'defense'):
        cfg = rules[family]
        target = cfg.get('target')
        if not isinstance(target, dict):
            issues.append((ERROR, f'{family}.target', 'expected object'))
        else:
            bz = target.get('between_zones')
            if (
                not isinstance(bz, list)
                or len(bz) != 2
                or not all(type(z) is int and 1 <= z <= 6 for z in bz)
            ):
                issues.append((ERROR, f'{family}.target.between_zones', 'expected two zones 1..6'))
            dist = target.get('distance_from_net_m')
            if not is_number(dist) or not (0.0 <= dist <= 9.0):
                issues.append((ERROR, f'{family}.target.distance_from_net_m', 'expected 0..9 m'))
        perf = cfg.get('perfect_radius_m')
        pos = cfg.get('positive_radius_m')
        if not is_number(perf) or perf <= 0:
            issues.append((ERROR, f'{family}.perfect_radius_m', 'expected finite number > 0'))
        if not is_number(pos) or pos <= 0:
            issues.append((ERROR, f'{family}.positive_radius_m', 'expected finite number > 0'))
        if is_number(perf) and is_number(pos) and perf > pos:
            issues.append((ERROR, f'{family}.positive_radius_m', 'must be >= perfect_radius_m'))
        arc = cfg.get('arc')
        if not isinstance(arc, dict):
            issues.append((ERROR, f'{family}.arc', 'expected object'))
        else:
            lo = arc.get('min_apex_height_m')
            hi = arc.get('max_apex_height_m')
            ft = arc.get('min_flight_time_s')
            if not is_number(lo) or lo <= 0:
                issues.append((ERROR, f'{family}.arc.min_apex_height_m', 'expected > 0'))
            if not is_number(hi) or hi <= 0:
                issues.append((ERROR, f'{family}.arc.max_apex_height_m', 'expected > 0'))
            if is_number(lo) and is_number(hi) and lo > hi:
                issues.append((ERROR, f'{family}.arc.max_apex_height_m', 'must be >= min'))
            if not is_number(ft) or ft < 0:
                issues.append((ERROR, f'{family}.arc.min_flight_time_s', 'expected >= 0'))
        steps = cfg.get('arc_failure_downgrade_steps')
        if type(steps) is not int or steps < 0:
            issues.append((ERROR, f'{family}.arc_failure_downgrade_steps', 'expected int >= 0'))

    attack = rules['attack']
    if not is_number(attack.get('line_uncertainty_m')) or attack['line_uncertainty_m'] < 0:
        issues.append((ERROR, 'attack.line_uncertainty_m', 'expected number >= 0'))
    if attack.get('block_touch_out') not in VALID_BLOCK_TOUCH_OUT:
        issues.append((ERROR, 'attack.block_touch_out', f'expected one of {VALID_BLOCK_TOUCH_OUT}'))
    pg = attack.get('pressured_reception_grades')
    if not isinstance(pg, list) or not all(g in GRADE_SET for g in pg):
        issues.append((ERROR, 'attack.pressured_reception_grades', 'expected valid grade list'))

    serve = rules['serve']
    if not is_number(serve.get('behind_endline_margin_m')) or serve['behind_endline_margin_m'] < 0:
        issues.append((ERROR, 'serve.behind_endline_margin_m', 'expected number >= 0'))
    spg = serve.get('pressured_reception_grades')
    if not isinstance(spg, list) or not all(g in GRADE_SET for g in spg):
        issues.append((ERROR, 'serve.pressured_reception_grades', 'expected valid grade list'))

    block = rules['block']
    if not is_number(block.get('max_net_distance_m')) or block['max_net_distance_m'] <= 0:
        issues.append((ERROR, 'block.max_net_distance_m', 'expected > 0'))
    if not is_number(block.get('min_above_tape_m')):
        issues.append((ERROR, 'block.min_above_tape_m', 'expected finite number'))
    if not is_number(block.get('window_s')) or block['window_s'] <= 0:
        issues.append((ERROR, 'block.window_s', 'expected > 0'))

    set_cfg = rules['set']
    for key in ('max_net_distance_m', 'perfect_net_distance_m', 'positive_net_distance_m'):
        if not is_number(set_cfg.get(key)) or set_cfg[key] <= 0:
            issues.append((ERROR, f'set.{key}', 'expected > 0'))
    if (
        is_number(set_cfg.get('perfect_net_distance_m'))
        and is_number(set_cfg.get('positive_net_distance_m'))
        and set_cfg['perfect_net_distance_m'] > set_cfg['positive_net_distance_m']
    ):
        issues.append((ERROR, 'set.positive_net_distance_m', 'must be >= perfect_net_distance_m'))
    if not is_confidence(set_cfg.get('default_confidence')):
        issues.append((ERROR, 'set.default_confidence', 'expected float in [0, 1]'))

    rally = rules['rally']
    for key in ('lead_s', 'tail_s', 'dead_gap_s'):
        if not is_number(rally.get(key)) or rally[key] < 0:
            issues.append((ERROR, f'rally.{key}', 'expected number >= 0'))

    id_pol = rules['id_policy']
    if not is_confidence(id_pol.get('min_id_confidence')):
        issues.append((ERROR, 'id_policy.min_id_confidence', 'expected float in [0, 1]'))
    if id_pol.get('below') not in VALID_ID_BELOW:
        issues.append((ERROR, 'id_policy.below', f'expected one of {VALID_ID_BELOW}'))

    ungraded = rules['ungraded_policy']
    if ungraded.get('placeholder_grade') not in GRADE_SET:
        issues.append((ERROR, 'ungraded_policy.placeholder_grade', f'expected one of {GRADES}'))
    if not isinstance(ungraded.get('flag'), bool):
        issues.append((ERROR, 'ungraded_policy.flag', 'expected bool'))

    review = rules['review']
    for key in ('min_grade_confidence', 'min_action_confidence', 'min_outcome_confidence'):
        if not is_confidence(review.get(key)):
            issues.append((ERROR, f'review.{key}', 'expected float in [0, 1]'))
    return issues


def load_rules(path=None):
    """Load and validate a Phase 3 grading-rules JSON file."""
    target = Path(path) if path else DEFAULT_RULES_PATH
    rules = read_json(target)
    issues = validate_rules(rules)
    errors = [f'{where}: {msg}' for sev, where, msg in issues if sev == ERROR]
    if errors:
        raise ValueError(f'invalid grading rules in {target}: ' + '; '.join(errors))
    return rules


# --- Geometry & pure metrics (Part C) -------------------------------------------------------

# Zone-border x coordinates in the defending team's frame (facing the net: 0 left, 9 right).
_ZONE_BORDER_ACROSS = {
    (2, 3): 6.0,
    (3, 2): 6.0,
    (3, 4): 3.0,
    (4, 3): 3.0,
    (1, 6): 6.0,
    (6, 1): 6.0,
    (6, 5): 3.0,
    (5, 6): 3.0,
}


def target_point_m(side, between_zones=(2, 3), distance_from_net_m=1.0):
    """Resolve a defending-team-relative target point to court ``(x, y)`` meters.

    On the ``'near'`` half facing the net, the border between zones 2 and 3 is ``x = 6.0`` and
    ``distance_from_net_m = 1.0`` gives ``y = 8.0``. On the ``'far'`` half it mirrors to
    ``(3.0, 10.0)``.
    """
    if side not in ('near', 'far'):
        return None
    pair = tuple(between_zones)
    across = _ZONE_BORDER_ACROSS.get(pair)
    if across is None:
        return None
    depth = CENTER_Y_M - float(distance_from_net_m)
    if side == 'near':
        return (round(across, 3), round(depth, 3))
    return (round(COURT_WIDTH_M - across, 3), round(COURT_LENGTH_M - depth, 3))


def compute_segment_metrics(segment, next_contact, side, rules, fps=None):
    """Compute pure physical metrics for one contact's outgoing flight segment."""
    metrics = {
        'flight_time_s': None,
        'flight_time_sigma_s': None,
        'apex_height_m': None,
        'apex_sigma_m': None,
        'target_distance_m': None,
        'target_distance_sigma_m': None,
        'net_distance_m': None,
        'speed_mps': None,
    }
    if not isinstance(segment, dict):
        return metrics

    t_start = segment.get('t_start')
    t_end = segment.get('t_end')
    floor = segment.get('floor_contact')
    dest = segment.get('destination') or {}
    if next_contact is not None and is_number(next_contact.get('t')) and is_number(t_start):
        ft = max(0.0, float(next_contact['t']) - float(t_start))
        metrics['flight_time_s'] = _r(ft, 3)
        frame_sigma = (1.0 / float(fps)) if is_number(fps) and fps > 0 else 0.05
        metrics['flight_time_sigma_s'] = _r(frame_sigma, 3)
    elif isinstance(floor, dict) and is_number(floor.get('t')) and is_number(t_start):
        ft = max(0.0, float(floor['t']) - float(t_start))
        metrics['flight_time_s'] = _r(ft, 3)
        frame_sigma = (1.0 / float(fps)) if is_number(fps) and fps > 0 else 0.05
        metrics['flight_time_sigma_s'] = _r(frame_sigma, 3)
    elif is_number(t_start) and is_number(t_end) and dest.get('kind') in ('net', 'floor'):
        metrics['flight_time_s'] = _r(max(0.0, float(t_end) - float(t_start)), 3)
        metrics['flight_time_sigma_s'] = _r(
            (1.0 / float(fps)) if is_number(fps) and fps > 0 else 0.05, 3
        )

    fit = segment.get('fit')
    if isinstance(fit, dict):
        if is_number(fit.get('apex_height_m')):
            metrics['apex_height_m'] = _r(fit['apex_height_m'], 2)
        if is_number(fit.get('apex_sigma_m')):
            metrics['apex_sigma_m'] = _r(fit['apex_sigma_m'], 2)
        v0 = fit.get('v0_mps')
        if isinstance(v0, (list, tuple)) and len(v0) == 3 and all(is_number(v) for v in v0):
            metrics['speed_mps'] = _r(math.sqrt(sum(float(v) ** 2 for v in v0)), 2)

    dest_xy = _xy_from_point(dest.get('court_xy_m'))
    dest_sigma = _xy_from_point(dest.get('sigma_xy_m'))
    if dest_xy is not None:
        metrics['net_distance_m'] = _r(abs(dest_xy[1] - CENTER_Y_M), 2)
        rec_target = (rules.get('reception') or {}).get('target') or {}
        bz = rec_target.get('between_zones', [2, 3])
        dn = rec_target.get('distance_from_net_m', 1.0)
        target = target_point_m(side, bz, dn)
        if target is not None:
            dx = dest_xy[0] - target[0]
            dy = dest_xy[1] - target[1]
            dist = math.hypot(dx, dy)
            metrics['target_distance_m'] = _r(dist, 2)
            if dest_sigma is not None and dist > 1e-6:
                sx, sy = dest_sigma
                sigma_r = math.hypot((dx / dist) * sx, (dy / dist) * sy)
                metrics['target_distance_sigma_m'] = _r(sigma_r, 2)
            elif dest_sigma is not None:
                metrics['target_distance_sigma_m'] = _r(max(dest_sigma), 2)

    return metrics


# --- Human-first landing resolution ---------------------------------------------------------


def resolve_rally_landing(segments, own_side, human_landing=None, line_uncertainty_m=0.15):
    """Resolve a rally's terminal landing: human label first, unflagged model fallback second.

    An explicit human ``net``, ``not_visible`` or ``none`` mark is authoritative and **never**
    falls back to a Phase 2 model floor estimate.
    """
    if isinstance(human_landing, dict) and human_landing.get('source') == 'human':
        kind = human_landing.get('kind')
        if kind == 'floor':
            xy = _xy_from_point(human_landing.get('court_xy_m'))
            if xy is not None:
                reg = floor_region(xy[0], xy[1])
                zone = _team_frame_zone(reg, own_side)
                margin = reg['boundary_margin_m']
                near_line = abs(margin) <= float(line_uncertainty_m)
                return {
                    'kind': 'floor',
                    'source': 'human',
                    't': _r(human_landing.get('t'), 3),
                    'court_xy_m': [_r(xy[0], 2), _r(xy[1], 2)],
                    'sigma_xy_m': [0.05, 0.05],
                    'zone': zone,
                    'boundary_margin_m': _r(margin, 2),
                    'near_line': near_line,
                    'flagged': near_line,
                    'model_hint': None,
                }
            # Human said floor, but no projected court coordinate is available.
            return {
                'kind': 'unknown',
                'source': 'human',
                't': _r(human_landing.get('t'), 3),
                'court_xy_m': None,
                'sigma_xy_m': None,
                'zone': _team_frame_zone(None, own_side),
                'boundary_margin_m': None,
                'near_line': False,
                'flagged': True,
                'model_hint': None,
            }
        if kind in ('net', 'not_visible', 'none'):
            return {
                'kind': kind,
                'source': 'human',
                't': _r(human_landing.get('t'), 3),
                'court_xy_m': None,
                'sigma_xy_m': None,
                'zone': _team_frame_zone({'region': 'net'} if kind == 'net' else None, own_side),
                'boundary_margin_m': None,
                'near_line': False,
                'flagged': kind != 'net',
                'model_hint': None,
            }

    last_seg = segments[-1] if segments else None
    if isinstance(last_seg, dict):
        dest = last_seg.get('destination') or {}
        dest_kind = dest.get('kind')
        if not last_seg.get('needs_review') and dest_kind in ('floor', 'net'):
            zone = _team_frame_zone(dest.get('zone'), own_side)
            margin = dest.get('boundary_margin_m')
            near_line = is_number(margin) and abs(float(margin)) <= float(line_uncertainty_m)
            floor = last_seg.get('floor_contact') or {}
            t_val = floor.get('t') if dest_kind == 'floor' else last_seg.get('t_end')
            return {
                'kind': dest_kind,
                'source': 'model',
                't': _r(t_val, 3),
                'court_xy_m': dest.get('court_xy_m'),
                'sigma_xy_m': dest.get('sigma_xy_m'),
                'zone': zone,
                'boundary_margin_m': _r(margin, 2),
                'near_line': near_line,
                'flagged': near_line,
                'model_hint': None,
            }
        # Flagged or non-landing terminal segment: keep as unverified hint only.
        hint = None
        if dest_kind in ('floor', 'net'):
            hint = {
                'kind': dest_kind,
                'zone': _team_frame_zone(dest.get('zone'), own_side),
                'boundary_margin_m': _r(dest.get('boundary_margin_m'), 2),
                'review_reasons': list(last_seg.get('review_reasons') or []),
            }
        return {
            'kind': 'unknown',
            'source': 'none',
            't': _r((last_seg.get('floor_contact') or {}).get('t'), 3),
            'court_xy_m': None,
            'sigma_xy_m': None,
            'zone': _team_frame_zone(None, own_side),
            'boundary_margin_m': None,
            'near_line': False,
            'flagged': True,
            'model_hint': hint,
        }

    return {
        'kind': 'unknown',
        'source': 'none',
        't': None,
        'court_xy_m': None,
        'sigma_xy_m': None,
        'zone': _team_frame_zone(None, own_side),
        'boundary_margin_m': None,
        'near_line': False,
        'flagged': True,
        'model_hint': None,
    }


# --- Timestamp formatting & rally segmentation (Part A) -------------------------------------


def format_log_time(seconds):
    """Format a timestamp in the logger's ``@t:`` convention: 1 decimal, trailing ``.0`` dropped."""
    rounded = round(float(seconds), 1)
    if rounded == 0.0:
        rounded = 0.0
    text = f'{rounded:.1f}'
    return text[:-2] if text.endswith('.0') else text


def compute_rally_window(contacts, landing, rules, prev_end=None, t_offset_s=0.0):
    """Compute rounded, non-overlapping ``(t_start, t_end)`` in the log's ``@t:`` time base."""
    rally_cfg = rules['rally']
    lead_s = float(rally_cfg['lead_s'])
    tail_s = float(rally_cfg['tail_s'])
    offset = float(t_offset_s or 0.0)

    times = [float(c['t']) - offset for c in contacts if is_number(c.get('t'))]
    landing_t = None
    if isinstance(landing, dict) and is_number(landing.get('t')):
        landing_t = float(landing['t']) - offset

    if times:
        raw_start = min(times) - lead_s
        raw_end = max(times[-1], landing_t if landing_t is not None else times[-1]) + tail_s
    elif landing_t is not None:
        raw_start = landing_t - lead_s
        raw_end = landing_t + tail_s
    else:
        raw_start = 0.0
        raw_end = 0.0

    # Round BEFORE clamping so floating-point precision cannot push t_start below prev_end.
    t_start = round(raw_start, 1)
    t_end = round(raw_end, 1)
    if t_start < 0.0:
        t_start = 0.0
    if prev_end is not None:
        bound = round(float(prev_end), 1)
        if t_start < bound:
            t_start = bound
    if t_end < t_start:
        t_end = t_start
    return (0.0 if t_start == 0.0 else t_start, 0.0 if t_end == 0.0 else t_end)


def segment_rallies(contacts, segments, rules):
    """Group a whole-set contact timeline into rallies using dead-ball events and silence gaps.

    Returns a list of ``list[dict]`` contact lists in chronological order.
    """
    if not contacts:
        return []
    ordered = sorted(contacts, key=lambda c: (c['t'], c['id']))
    seg_by_id = {s['contact_id']: s for s in (segments or []) if isinstance(s, dict)}
    dead_gap_s = float(rules['rally']['dead_gap_s'])

    groups = [[ordered[0]]]
    for prev, cur in zip(ordered, ordered[1:], strict=False):
        seg = seg_by_id.get(prev['id'])
        gap = float(cur['t']) - float(prev['t'])
        dest_kind = (seg.get('destination') or {}).get('kind') if seg else None
        ball_dead = (
            seg is not None and not seg.get('needs_review') and dest_kind in ('floor', 'net')
        )
        if gap > dead_gap_s or (ball_dead and gap >= float(rules['rally']['tail_s'])):
            groups.append([cur])
        else:
            groups[-1].append(cur)
    return groups


# --- Action classification state machine (Part B: ACT-1..ACT-7) -----------------------------


def _is_behind_endline(seg, side, margin_m):
    if not isinstance(seg, dict):
        return False
    origin = seg.get('origin') or {}
    xy = _xy_from_point(origin.get('court_xy_m'))
    if xy is None or side not in ('near', 'far'):
        return False
    _, y = xy
    if side == 'near':
        return y <= margin_m
    return y >= COURT_LENGTH_M - margin_m


def _is_at_net_block(seg, prev_seg, net_height_m, block_cfg, dt_prev):
    """True when geometry and timing support a block contact above/near the net tape."""
    if not isinstance(seg, dict):
        return False
    origin = seg.get('origin') or {}
    xy = _xy_from_point(origin.get('court_xy_m'))
    h = origin.get('ball_height_m')
    if xy is None:
        return False
    near_net = abs(xy[1] - CENTER_Y_M) <= float(block_cfg['max_net_distance_m'])
    above_tape = is_number(h) and float(h) >= float(net_height_m) + float(
        block_cfg['min_above_tape_m']
    )
    in_window = dt_prev is not None and 0.0 <= dt_prev <= float(block_cfg['window_s'])
    if prev_seg is not None and prev_seg.get('net_crossing') is not None:
        in_window = in_window or (
            is_number(seg.get('t_start'))
            and is_number(prev_seg['net_crossing'].get('t'))
            and abs(float(seg['t_start']) - float(prev_seg['net_crossing']['t']))
            <= float(block_cfg['window_s'])
        )
    return near_net and above_tape and in_window


def _crossed_net(seg, prev_team, cur_team):
    if isinstance(seg, dict) and seg.get('net_crossing') is not None:
        return True
    return (
        prev_team in ('own', 'opponent')
        and cur_team in ('own', 'opponent')
        and (prev_team != cur_team)
    )


def classify_actions(contacts, segments_by_id, own_side, net_height_m, rules):
    """Classify contacts into ``S``, ``R``, ``E``, ``A``, ``D``, ``B`` (rules ``ACT-1..ACT-7``).

    Returns ``(classified, serving_team, rally_flags)``. Every contact in ``classified`` is a
    dict containing the original contact fields plus ``action``, ``action_confidence``,
    ``action_rule``, ``action_flags`` and ``possession_touch``.
    """
    ordered = sorted(contacts, key=lambda c: (c['t'], c['id']))
    if not ordered:
        return [], 'unknown', []

    serve_cfg = rules['serve']
    block_cfg = rules['block']
    set_cfg = rules['set']
    min_act_conf = float(rules['review']['min_action_confidence'])
    rally_flags = []

    first = ordered[0]
    serving_team = first.get('team') if first.get('team') in ('own', 'opponent') else 'unknown'
    if serving_team == 'unknown':
        _add_reason(rally_flags, 'unknown_team_contact')

    classified = []
    possession_team = None
    possession_touch = 0
    incoming_is_serve = False
    prev_seg = None
    prev_contact = None
    prev_action = None

    for idx, contact in enumerate(ordered):
        cid = contact['id']
        team = contact.get('team')
        seg = segments_by_id.get(cid)
        nxt = ordered[idx + 1] if idx + 1 < len(ordered) else None
        nxt_team = nxt.get('team') if nxt is not None else None
        side = own_side if team == 'own' else _opponent_side(own_side)
        flags = []
        action = None
        rule = None
        conf = 0.0

        if team not in ('own', 'opponent'):
            _add_reason(rally_flags, 'unknown_team_contact')
            _add_reason(flags, 'unknown_team')
            classified.append(
                {
                    **contact,
                    'action': None,
                    'action_confidence': 0.0,
                    'action_rule': 'ACT-7',
                    'action_flags': flags,
                    'possession_touch': None,
                    'segment': seg,
                    'side': None,
                }
            )
            prev_seg = seg
            prev_contact = contact
            continue

        dt_prev = (
            float(contact['t']) - float(prev_contact['t'])
            if prev_contact is not None and is_number(prev_contact.get('t'))
            else None
        )
        crossed = idx > 0 and _crossed_net(prev_seg, possession_team, team)
        sends_over = isinstance(seg, dict) and (
            seg.get('net_crossing') is not None
            or (
                nxt_team in ('own', 'opponent')
                and nxt_team != team
                and (prev_action != 'B' or nxt is not None)
            )
        )

        # ACT-1: first contact of the rally (serve).
        if idx == 0:
            behind = _is_behind_endline(seg, side, float(serve_cfg['behind_endline_margin_m']))
            has_cross = isinstance(seg, dict) and seg.get('net_crossing') is not None
            is_last_serve = nxt is None
            if behind and (has_cross or is_last_serve):
                action, rule, conf = 'S', 'ACT-1', 0.92
            elif behind:
                action, rule, conf = 'S', 'ACT-1', 0.78
            elif has_cross:
                action, rule, conf = 'S', 'ACT-1', 0.65
                _add_reason(flags, 'ambiguous_action')
            else:
                action, rule, conf = 'S', 'ACT-7', 0.5
                _add_reason(flags, 'ambiguous_action')
            possession_team = team
            possession_touch = 1
            incoming_is_serve = True
            cur_touch_num = 1

        # Team switched (or net crossed) -> check ACT-6 block first.
        elif crossed or possession_team != team:
            is_block = (
                not incoming_is_serve
                and prev_action != 'S'
                and _is_at_net_block(seg, prev_seg, net_height_m, block_cfg, dt_prev)
            )
            if is_block:
                action, rule, conf = 'B', 'ACT-6', 0.78
                # Block does NOT count as a possession touch.
                possession_team = team
                possession_touch = 0
                cur_touch_num = 0
                incoming_is_serve = False
            elif incoming_is_serve:
                # ACT-2: first contact after opponent serve.
                action, rule, conf = 'R', 'ACT-2', 0.9
                possession_team = team
                possession_touch = 1
                cur_touch_num = 1
                incoming_is_serve = False
            else:
                # ACT-3: first contact after opponent non-serve ball.
                action, rule, conf = 'D', 'ACT-3', 0.85
                possession_team = team
                possession_touch = 1
                cur_touch_num = 1
                incoming_is_serve = False

        # Same team continuing a possession.
        else:
            next_num = possession_touch + 1
            cur_touch_num = next_num
            possession_touch = next_num
            incoming_is_serve = False

            if next_num == 1:
                # After a block touch (possession_touch was reset to 0), first play is a dig.
                action, rule, conf = 'D', 'ACT-3', 0.82
            elif next_num == 2:
                # ACT-5 allows a 2nd-ball attack when the ball crosses the net to opponent.
                if sends_over and nxt_team != team and nxt is not None:
                    action, rule, conf = 'A', 'ACT-5', 0.72
                else:
                    # ACT-4: second touch directed toward net area with upward arc.
                    dest_xy = _xy_from_point(
                        ((seg or {}).get('destination') or {}).get('court_xy_m')
                    )
                    near_net = dest_xy is not None and abs(dest_xy[1] - CENTER_Y_M) <= float(
                        set_cfg['max_net_distance_m']
                    )
                    fit = (seg or {}).get('fit') if isinstance(seg, dict) else None
                    apex = fit.get('apex_height_m') if isinstance(fit, dict) else None
                    upward = is_number(apex) and float(apex) >= float(set_cfg['min_apex_height_m'])
                    if near_net and upward:
                        action, rule, conf = 'E', 'ACT-4', 0.88
                    elif dest_xy is None and apex is None:
                        # No trajectory data: standard structural guess is E, flagged ambiguous.
                        action, rule, conf = 'E', 'ACT-7', 0.52
                        _add_reason(flags, 'ambiguous_action')
                    elif near_net or upward:
                        action, rule, conf = 'E', 'ACT-4', 0.68
                    else:
                        action, rule, conf = 'E', 'ACT-7', 0.48
                        _add_reason(flags, 'ambiguous_action')
            elif next_num == 3:
                # ACT-5: third touch (usually attack).
                if sends_over or nxt is None:
                    action, rule, conf = 'A', 'ACT-5', 0.88
                else:
                    action, rule, conf = 'A', 'ACT-7', 0.5
                    _add_reason(flags, 'ambiguous_action')
            else:
                # More than 3 touches without crossing: ambiguous.
                action, rule, conf = 'A', 'ACT-7', 0.35
                _add_reason(flags, 'ambiguous_action')
                _add_reason(rally_flags, 'count_mismatch')

        if conf < min_act_conf:
            _add_reason(flags, 'ambiguous_action')
        if 'ambiguous_action' in flags:
            _add_reason(rally_flags, 'ambiguous_action')

        classified.append(
            {
                **contact,
                'action': action,
                'action_confidence': _r(conf, 3),
                'action_rule': rule,
                'action_flags': flags,
                'possession_touch': cur_touch_num,
                'segment': seg,
                'side': side,
            }
        )
        prev_seg = seg
        prev_contact = contact
        prev_action = action

    return classified, serving_team, rally_flags


# --- Grading rules (Part D: REC-*, AT-*, SRV-*, BLK-*, SET-*) ------------------------------


def _pass_grade_result(grade, conf, rule_id, flags):
    return {
        'grade': grade,
        'grade_confidence': _r(_clamp01(conf), 3),
        'rule': rule_id,
        'flags': flags,
    }


def _placeholder_result(rules, reason='ungraded_placeholder'):
    pol = rules['ungraded_policy']
    flags = [reason] if pol.get('flag', True) else []
    return {
        'grade': pol['placeholder_grade'],
        'grade_confidence': 0.25,
        'rule': 'PLACEHOLDER',
        'flags': flags,
    }


def grade_pass(metrics, seg, next_contact, cfg, min_conf, rules, is_defense=False):
    """Grade reception (``R``) or defense (``D``) using defending-team-relative geometry.

    Depends only on the pass's own trajectory/next-contact evidence, never on the scoreboard.
    """
    flags = []
    dest = (seg or {}).get('destination') or {}
    dest_kind = dest.get('kind')
    zone = dest.get('zone') or {}

    # REC-4: no second own contact — terminal pass error (floor in own court, out, or net).
    if next_contact is None:
        if dest_kind == 'net' or (dest_kind == 'floor' and zone.get('region') in ('court', 'out')):
            return _pass_grade_result('-', 0.85, 'REC-4', flags)
        # Missing trajectory/landing on final touch: honest placeholder + flag.
        return _placeholder_result(rules)

    # Sent straight over the net as a free ball / overpass (opponent gets next contact).
    if next_contact.get('team') == 'opponent':
        return _pass_grade_result('!', 0.72, 'REC-3', flags)

    dist = metrics.get('target_distance_m')
    dist_sigma = metrics.get('target_distance_sigma_m')
    if dist is None:
        return _placeholder_result(rules)

    perf_r = float(cfg['perfect_radius_m'])
    pos_r = float(cfg['positive_radius_m'])
    arc_cfg = cfg['arc']
    min_apex = float(arc_cfg['min_apex_height_m'])
    max_apex = float(arc_cfg['max_apex_height_m'])
    min_ft = float(arc_cfg['min_flight_time_s'])
    downgrade_steps = int(cfg['arc_failure_downgrade_steps'])

    apex = metrics.get('apex_height_m')
    apex_sigma = metrics.get('apex_sigma_m')
    ft = metrics.get('flight_time_s')
    ft_sigma = metrics.get('flight_time_sigma_s')

    arc_failed = False
    arc_near = False
    if apex is not None:
        lo_ok = apex >= min_apex
        hi_ok = apex <= max_apex
        if not (lo_ok and hi_ok):
            arc_failed = True
        _, near_lo = _margin_confidence(apex, min_apex, apex_sigma)
        _, near_hi = _margin_confidence(apex, max_apex, apex_sigma)
        if near_lo or near_hi:
            arc_near = True
    if ft is not None:
        ft_ok = ft >= min_ft
        if not ft_ok:
            arc_failed = True
        _, near_ft = _margin_confidence(ft, min_ft, ft_sigma)
        if near_ft:
            arc_near = True

    if arc_near:
        _add_reason(flags, 'arc_near_threshold')

    if dist <= perf_r:
        conf, near = _margin_confidence(dist, perf_r, dist_sigma, min_base=0.72, max_conf=0.95)
        if near:
            _add_reason(flags, 'near_threshold')
        if arc_failed:
            grade = _downgrade_grade('#', downgrade_steps, floor_grade='!')
            rule = 'REC-2' if grade == '+' else 'REC-3'
            if arc_near:
                conf = min(conf, 0.55)
            return _pass_grade_result(grade, conf, rule, flags)
        if arc_near:
            conf = min(conf, 0.55)
        return _pass_grade_result('#', conf, 'REC-1', flags)

    if dist <= pos_r:
        conf_p, near_p = _margin_confidence(dist, perf_r, dist_sigma, min_base=0.68, max_conf=0.92)
        conf_o, near_o = _margin_confidence(dist, pos_r, dist_sigma, min_base=0.68, max_conf=0.92)
        conf = min(conf_p, conf_o)
        if near_p or near_o:
            _add_reason(flags, 'near_threshold')
        if arc_failed:
            grade = _downgrade_grade('+', downgrade_steps, floor_grade='!')
            if arc_near:
                conf = min(conf, 0.55)
            return _pass_grade_result(grade, conf, 'REC-3', flags)
        if arc_near:
            conf = min(conf, 0.55)
        return _pass_grade_result('+', conf, 'REC-2', flags)

    # In play, outside positive_radius_m.
    conf, near = _margin_confidence(dist, pos_r, dist_sigma, min_base=0.7, max_conf=0.92)
    if near:
        _add_reason(flags, 'near_threshold')
    return _pass_grade_result('!', conf, 'REC-3', flags)


def grade_set(metrics, seg, next_contact, rules):
    """Minimal structural set grading (``SET-1`` / ``SET-2``, low confidence by design)."""
    cfg = rules['set']
    if next_contact is None or next_contact.get('team') != 'own':
        return _pass_grade_result('-', 0.72, 'SET-1', [])
    dest = (seg or {}).get('destination') or {}
    if dest.get('kind') in ('floor', 'net'):
        return _pass_grade_result('-', 0.78, 'SET-1', [])

    net_dist = metrics.get('net_distance_m')
    apex = metrics.get('apex_height_m')
    flags = ['low_grade_confidence']
    conf = float(cfg['default_confidence'])
    if net_dist is None:
        return _pass_grade_result('+', min(conf, 0.45), 'SET-2', flags)

    perf_d = float(cfg['perfect_net_distance_m'])
    pos_d = float(cfg['positive_net_distance_m'])
    min_apex = float(cfg['min_apex_height_m'])
    max_apex = float(cfg['max_apex_height_m'])
    arc_ok = apex is None or (min_apex <= apex <= max_apex)
    if net_dist <= perf_d and arc_ok:
        grade = '#'
    elif net_dist <= pos_d:
        grade = '+'
    else:
        grade = '!'
    return _pass_grade_result(grade, conf, 'SET-2', flags)


def _opponent_pass_grade(opp_entry, opp_next, opp_seg, rules):
    """Grade an opponent's first contact using the reception/defense pass family."""
    if opp_entry is None:
        return None
    opp_metrics = compute_segment_metrics(opp_seg, opp_next, opp_entry.get('side'), rules)
    cfg = rules['defense'] if opp_entry.get('action') == 'D' else rules['reception']
    res = grade_pass(
        opp_metrics,
        opp_seg,
        opp_next,
        cfg,
        rules['review']['min_grade_confidence'],
        rules,
        is_defense=opp_entry.get('action') == 'D',
    )
    return res['grade']


def grade_attack(entry, idx, classified, landing, rules):
    """Grade an own attack (``AT-1``..``AT-5``)."""
    cfg = rules['attack']
    line_u = float(cfg['line_uncertainty_m'])
    pressured = set(cfg['pressured_reception_grades'])
    flags = []

    after = classified[idx + 1 :]
    if not after:
        # Terminal attack: decided by resolved landing.
        if landing['kind'] == 'floor':
            zone = landing['zone']
            margin = landing.get('boundary_margin_m')
            near = is_number(margin) and abs(float(margin)) <= line_u
            if near:
                _add_reason(flags, 'near_line')
            if zone['region'] == 'court' and zone['defending'] == 'opponent':
                conf = 0.45 if near else 0.9
                return _pass_grade_result('#', conf, 'AT-1', flags)
            if zone['region'] == 'out':
                conf = 0.45 if near else 0.88
                return _pass_grade_result('-', conf, 'AT-2', flags)
            if zone['region'] == 'court' and zone['defending'] == 'own':
                return _pass_grade_result('-', 0.8, 'AT-3', flags)
        if landing['kind'] == 'net':
            return _pass_grade_result('-', 0.86, 'AT-2', flags)
        return _placeholder_result(rules)

    # Opponent touched after our attack.
    opp_first = after[0]
    opp_action = opp_first.get('action')
    if opp_action == 'B' and len(after) == 1:
        # Blocked back or deflected out off the opponent block.
        if landing['kind'] == 'floor':
            zone = landing['zone']
            if zone['region'] == 'court' and zone['defending'] == 'own':
                return _pass_grade_result('-', 0.82, 'AT-3', flags)
            if zone['region'] == 'out':
                _add_reason(flags, 'block_touch_out')
                if cfg['block_touch_out'] == 'kill_flagged':
                    return _pass_grade_result('#', 0.45, 'AT-5', flags)
                return _pass_grade_result('+', 0.45, 'AT-5', flags)
            if zone['region'] == 'court' and zone['defending'] == 'opponent':
                return _pass_grade_result('#', 0.78, 'AT-1', flags)
        if landing['kind'] == 'net':
            return _pass_grade_result('-', 0.75, 'AT-2', flags)
        _add_reason(flags, 'block_touch_out')
        return _pass_grade_result('+', 0.4, 'AT-5', flags)

    # Opponent kept the ball in play (AT-4): grade our attack by their reception quality.
    opp_after = after[1] if len(after) >= 2 else None
    opp_grade = _opponent_pass_grade(opp_first, opp_after, opp_first.get('segment'), rules)
    if opp_grade in pressured:
        return _pass_grade_result('+', 0.74, 'AT-4', flags)
    return _pass_grade_result('!', 0.72, 'AT-4', flags)


def grade_serve(entry, idx, classified, landing, rules):
    """Grade an own serve (``SRV-1``..``SRV-3``)."""
    cfg = rules['serve']
    pressured = set(cfg['pressured_reception_grades'])
    flags = []
    after = classified[idx + 1 :]
    if not after:
        if landing['kind'] == 'floor':
            zone = landing['zone']
            if zone['region'] == 'court' and zone['defending'] == 'opponent':
                return _pass_grade_result('#', 0.9, 'SRV-1', flags)
            if zone['region'] == 'out':
                return _pass_grade_result('-', 0.88, 'SRV-2', flags)
        if landing['kind'] == 'net':
            return _pass_grade_result('-', 0.9, 'SRV-2', flags)
        return _placeholder_result(rules)

    opp_first = after[0]
    opp_after = after[1] if len(after) >= 2 else None
    opp_grade = _opponent_pass_grade(opp_first, opp_after, opp_first.get('segment'), rules)
    if opp_grade == '-' and opp_after is None:
        return _pass_grade_result('#', 0.82, 'SRV-1', flags)
    if opp_grade in pressured:
        return _pass_grade_result('+', 0.72, 'SRV-3', flags)
    return _pass_grade_result('!', 0.7, 'SRV-3', flags)


def grade_block(entry, idx, classified, landing, rules):
    """Grade an own block (``BLK-1``..``BLK-3``)."""
    flags = []
    after = classified[idx + 1 :]
    if after and after[0].get('team') == 'own':
        return _pass_grade_result('+', 0.68, 'BLK-2', flags)
    if not after:
        if landing['kind'] == 'floor':
            zone = landing['zone']
            if zone['region'] == 'court' and zone['defending'] == 'opponent':
                return _pass_grade_result('#', 0.8, 'BLK-1', flags)
            if zone['region'] in ('out', 'court') and zone['defending'] != 'opponent':
                _add_reason(flags, 'ambiguous_block')
                return _pass_grade_result('-', 0.45, 'BLK-3', flags)
        if landing['kind'] == 'net':
            _add_reason(flags, 'ambiguous_block')
            return _pass_grade_result('-', 0.45, 'BLK-3', flags)
        return _placeholder_result(rules)
    # Opponent got the ball back after our block touch.
    return _pass_grade_result('+', 0.55, 'BLK-2', ['low_grade_confidence'])


# --- Outcome inference (Part E: OUT-1..OUT-6) & hard invariants -----------------------------


def infer_outcome(classified, own_touches, landing, rules):
    """Infer rally outcome ``{'result', 'cause', 'confidence', 'rule', 'evidence'}``."""
    line_u = float(rules['attack']['line_uncertainty_m'])
    last_contact = classified[-1] if classified else None
    last_team = last_contact.get('team') if last_contact else None
    last_own = own_touches[-1] if own_touches else None
    kind = landing['kind']
    zone = landing['zone']
    margin = landing.get('boundary_margin_m')
    near = is_number(margin) and abs(float(margin)) <= line_u

    # OUT-5: touchless opponent serve error.
    if not own_touches:
        if kind in ('net', 'unknown') or zone['region'] in ('out', 'net'):
            if kind == 'unknown' or landing.get('flagged'):
                return {
                    'result': 'won',
                    'cause': 'se',
                    'confidence': 0.45,
                    'rule': 'OUT-6',
                    'evidence': 'no_own_touches_unverified_landing',
                    'flags': ['ambiguous_outcome'],
                }
            ev = 'opponent_serve_net' if kind == 'net' else 'opponent_serve_out'
            return {
                'result': 'won',
                'cause': 'se',
                'confidence': 0.88,
                'rule': 'OUT-5',
                'evidence': ev,
                'flags': [],
            }
        if zone['region'] == 'court' and zone['defending'] == 'own':
            return {
                'result': 'lost',
                'cause': None,
                'confidence': 0.72,
                'rule': 'OUT-3',
                'evidence': 'floor_contact_own_court_no_touch',
                'flags': ['ambiguous_outcome'],
            }

    # Ambiguous or missing landing -> OUT-6 best guess from last own touch or model hint.
    if kind in ('unknown', 'not_visible', 'none') or near:
        evidence = f'landing_{kind}' if not near else 'near_line'
        hint = landing.get('model_hint')
        if last_own and last_own['action'] in TERMINAL_ACTIONS and last_own['grade'] == '#':
            return {
                'result': 'won',
                'cause': None,
                'confidence': 0.48,
                'rule': 'OUT-6',
                'evidence': evidence,
                'flags': ['ambiguous_outcome'],
            }
        if last_own and last_own['action'] in TERMINAL_ACTIONS and last_own['grade'] == '-':
            return {
                'result': 'lost',
                'cause': None,
                'confidence': 0.48,
                'rule': 'OUT-6',
                'evidence': evidence,
                'flags': ['ambiguous_outcome'],
            }
        if hint and hint.get('kind') == 'floor':
            hz = hint.get('zone') or {}
            if hz.get('region') == 'court' and hz.get('defending') == 'opponent':
                res = ('won', 're') if last_team == 'opponent' else ('won', None)
            else:
                res = ('lost', None)
            return {
                'result': res[0],
                'cause': res[1],
                'confidence': 0.4,
                'rule': 'OUT-6',
                'evidence': f'{evidence}_model_hint',
                'flags': ['ambiguous_outcome'],
            }
        return {
            'result': 'lost' if last_team == 'own' else 'won',
            'cause': None,
            'confidence': 0.35,
            'rule': 'OUT-6',
            'evidence': evidence,
            'flags': ['ambiguous_outcome'],
        }

    # Verified floor contact or net hit.
    if kind == 'net':
        if last_team == 'opponent':
            return {
                'result': 'won',
                'cause': 're',
                'confidence': 0.86,
                'rule': 'OUT-4',
                'evidence': 'opponent_into_net',
                'flags': [],
            }
        return {
            'result': 'lost',
            'cause': None,
            'confidence': 0.86,
            'rule': 'OUT-2',
            'evidence': 'own_into_net',
            'flags': [],
        }

    # kind == 'floor'
    if zone['region'] == 'court' and zone['defending'] == 'opponent':
        if last_team == 'opponent':
            return {
                'result': 'won',
                'cause': 're',
                'confidence': 0.84,
                'rule': 'OUT-4',
                'evidence': 'floor_contact_opponent_court_after_opponent',
                'flags': [],
            }
        return {
            'result': 'won',
            'cause': None,
            'confidence': 0.88,
            'rule': 'OUT-1',
            'evidence': 'floor_contact_opponent_court',
            'flags': [],
        }

    if zone['region'] == 'court' and zone['defending'] == 'own':
        return {
            'result': 'lost',
            'cause': None,
            'confidence': 0.88,
            'rule': 'OUT-3',
            'evidence': 'floor_contact_own_court',
            'flags': [],
        }

    if zone['region'] == 'out':
        out_kind = zone.get('out_kind') or 'out'
        if last_team == 'opponent':
            # Block-touch-out check: our attack followed by single opponent block -> AT-5.
            if (
                last_contact is not None
                and last_contact.get('action') == 'B'
                and last_own is not None
                and last_own.get('rule') == 'AT-5'
                and rules['attack']['block_touch_out'] == 'kill_flagged'
            ):
                return {
                    'result': 'won',
                    'cause': None,
                    'confidence': 0.45,
                    'rule': 'AT-5',
                    'evidence': f'block_touch_out_{out_kind}',
                    'flags': ['block_touch_out', 'ambiguous_outcome'],
                }
            return {
                'result': 'won',
                'cause': 're',
                'confidence': 0.85,
                'rule': 'OUT-4',
                'evidence': f'opponent_out_{out_kind}',
                'flags': [],
            }
        return {
            'result': 'lost',
            'cause': None,
            'confidence': 0.85,
            'rule': 'OUT-2',
            'evidence': f'floor_contact_out_{out_kind}',
            'flags': [],
        }

    return {
        'result': 'lost' if last_team == 'own' else 'won',
        'cause': None,
        'confidence': 0.35,
        'rule': 'OUT-6',
        'evidence': 'unknown_landing_region',
        'flags': ['ambiguous_outcome'],
    }


def _check_invariants(touches, outcome):
    """Return a list of invariant violations for one rally's ``(touches, outcome)``."""
    errors = []
    result = outcome.get('result')
    cause = outcome.get('cause')
    if cause == 'se' and touches:
        errors.append('touchless @won:se rally cannot carry own touches')
    if not touches:
        return errors
    last = touches[-1]
    if last.get('action') in TERMINAL_ACTIONS and last.get('grade') == '#':
        if result != 'won' or cause is not None:
            errors.append(
                f'{last["action"]}# on final own touch requires @won, got {result}:{cause}'
            )
    if result == 'won' and cause == 're' and last.get('grade') == '#':
        errors.append('@won:re rally cannot carry # on its last own touch')
    if last.get('action') in TERMINAL_ACTIONS and last.get('grade') == '-':
        if result != 'lost':
            errors.append(f'{last["action"]}- on final own touch requires @lost, got {result}')
    for touch in touches[:-1]:
        if touch.get('action') in TERMINAL_ACTIONS and touch.get('grade') == '-':
            errors.append(f'non-final {touch["action"]}- is illegal')
    return errors


def _enforce_invariants(touches, outcome, rally_flags):
    """Reconcile rare edge cases (e.g. flagged OUT-6 guesses) to satisfy rally invariants."""
    if not touches:
        return touches, outcome
    # Non-final terminal error on A/S/B -> downgrade to '!' with flag (unlikely upstream glitch).
    for touch in touches[:-1]:
        if touch.get('action') in TERMINAL_ACTIONS and touch.get('grade') == '-':
            touch['grade'] = '!'
            touch['grade_confidence'] = min(touch['grade_confidence'], 0.4)
            _add_reason(touch['flags'], 'invariant_adjusted')
            _add_reason(rally_flags, 'ambiguous_outcome')

    last = touches[-1]
    if outcome.get('cause') == 'se':
        outcome['cause'] = None
        _add_reason(rally_flags, 'ambiguous_outcome')

    if last.get('action') in TERMINAL_ACTIONS and last.get('grade') == '#':
        if outcome['result'] != 'won' or outcome.get('cause') is not None:
            outcome['result'] = 'won'
            outcome['cause'] = None
            outcome['confidence'] = min(outcome['confidence'], 0.45)
            _add_reason(rally_flags, 'ambiguous_outcome')

    if last.get('action') in TERMINAL_ACTIONS and last.get('grade') == '-':
        if outcome['result'] != 'lost':
            outcome['result'] = 'lost'
            outcome['cause'] = None
            outcome['confidence'] = min(outcome['confidence'], 0.45)
            _add_reason(rally_flags, 'ambiguous_outcome')

    if outcome['result'] == 'won' and outcome.get('cause') == 're' and last.get('grade') == '#':
        # Never award '#' on a rival-error rally (honest-grade invariant).
        last['grade'] = '+'
        last['grade_confidence'] = min(last['grade_confidence'], 0.45)
        _add_reason(last['flags'], 'honest_grade_cap')
        _add_reason(rally_flags, 'ambiguous_outcome')

    return touches, outcome


# --- Rally & document builders --------------------------------------------------------------


def build_rally_event(
    contacts_doc,
    trajectories_doc,
    rules,
    *,
    own_side,
    net_height_m=2.24,
    human_landing=None,
    rally_index=1,
    t_window=None,
    t_offset_s=0.0,
    prev_end=None,
    contacts_subset=None,
    segments_subset=None,
):
    """Build one rally object for ``events.json``."""
    contacts = (
        list(contacts_subset)
        if contacts_subset is not None
        else list((contacts_doc or {}).get('contacts') or [])
    )
    segments = (
        list(segments_subset)
        if segments_subset is not None
        else list((trajectories_doc or {}).get('segments') or [])
    )
    fps = ((contacts_doc or {}).get('video') or {}).get('fps')
    segments_by_id = {s['contact_id']: s for s in segments if isinstance(s, dict)}
    ordered_segments = [
        segments_by_id[c['id']]
        for c in sorted(contacts, key=lambda x: (x['t'], x['id']))
        if c['id'] in segments_by_id
    ]

    classified, serving_team, rally_flags = classify_actions(
        contacts, segments_by_id, own_side, net_height_m, rules
    )
    landing = resolve_rally_landing(
        ordered_segments,
        own_side,
        human_landing=human_landing,
        line_uncertainty_m=rules['attack']['line_uncertainty_m'],
    )
    if landing.get('near_line'):
        _add_reason(rally_flags, 'near_line')
    if landing.get('source') == 'none' and landing.get('kind') == 'unknown':
        _add_reason(rally_flags, 'unverified_landing')

    min_id_conf = float(rules['id_policy']['min_id_confidence'])
    min_grade_conf = float(rules['review']['min_grade_confidence'])
    min_out_conf = float(rules['review']['min_outcome_confidence'])
    own_touches = []

    for idx, entry in enumerate(classified):
        if entry.get('team') != 'own':
            continue
        seg = entry.get('segment')
        nxt_entry = classified[idx + 1] if idx + 1 < len(classified) else None
        metrics = compute_segment_metrics(seg, nxt_entry, own_side, rules, fps=fps)
        action = entry['action']
        if action in ('R', 'D'):
            family_cfg = rules['defense'] if action == 'D' else rules['reception']
            graded = grade_pass(
                metrics, seg, nxt_entry, family_cfg, min_grade_conf, rules, is_defense=action == 'D'
            )
        elif action == 'A':
            graded = grade_attack(entry, idx, classified, landing, rules)
        elif action == 'S':
            graded = grade_serve(entry, idx, classified, landing, rules)
        elif action == 'B':
            graded = grade_block(entry, idx, classified, landing, rules)
        elif action == 'E':
            graded = grade_set(metrics, seg, nxt_entry, rules)
        else:
            graded = _placeholder_result(rules)

        flags = list(entry.get('action_flags') or []) + list(graded['flags'])
        for reason in entry.get('review_reasons') or []:
            if reason in ('occluded_number', 'simultaneous_contact', 'ball_lost', 'camera_moved'):
                _add_reason(flags, reason)

        id_conf = entry.get('id_confidence')
        jersey = entry.get('jersey')
        if jersey is None or id_conf is None or float(id_conf) < min_id_conf:
            _add_reason(flags, 'low_id_confidence')
            jersey_out = None
        else:
            jersey_out = str(jersey)

        if graded['grade_confidence'] < min_grade_conf:
            _add_reason(flags, 'low_grade_confidence')

        for f in flags:
            _add_reason(rally_flags, f)

        own_touches.append(
            {
                'contact_id': entry['id'],
                't': _r(float(entry['t']) - float(t_offset_s or 0.0), 3),
                'jersey': jersey_out,
                'id_confidence': _r(id_conf, 3) if id_conf is not None else None,
                'candidates': list(entry.get('candidates') or [])[:3],
                'action': action,
                'action_confidence': entry['action_confidence'],
                'action_rule': entry['action_rule'],
                'metrics': metrics,
                'grade': graded['grade'],
                'grade_confidence': graded['grade_confidence'],
                'rule': graded['rule'],
                'flags': flags,
            }
        )

    outcome_raw = infer_outcome(classified, own_touches, landing, rules)
    outcome_flags = list(outcome_raw.pop('flags', ()))
    if outcome_raw['confidence'] < min_out_conf:
        _add_reason(outcome_flags, 'ambiguous_outcome')
    for f in outcome_flags:
        _add_reason(rally_flags, f)

    own_touches, outcome_raw = _enforce_invariants(own_touches, outcome_raw, rally_flags)

    if t_window is not None:
        t_start = round(float(t_window[0]), 1)
        t_end = round(float(t_window[1]), 1)
        if t_start < 0.0:
            t_start = 0.0
        if prev_end is not None and t_start < round(float(prev_end), 1):
            t_start = round(float(prev_end), 1)
        if t_end < t_start:
            t_end = t_start
    else:
        t_start, t_end = compute_rally_window(
            contacts, landing, rules, prev_end=prev_end, t_offset_s=t_offset_s
        )

    rally_id = None
    if isinstance(contacts_doc, dict) and isinstance(contacts_doc.get('rally'), dict):
        rally_id = contacts_doc['rally'].get('rally_id')

    return {
        'index': int(rally_index),
        'rally_id': rally_id,
        't_start': 0.0 if t_start == 0.0 else t_start,
        't_end': 0.0 if t_end == 0.0 else t_end,
        'serving_team': serving_team,
        'landing_source': landing['source'],
        'landing_kind': landing['kind'],
        'touches': own_touches,
        'outcome': outcome_raw,
        'needs_review': bool(rally_flags),
        'review_reasons': rally_flags,
    }


def build_events_doc(
    contacts_doc,
    trajectories_doc,
    rules,
    *,
    own_side,
    net_height_m=2.24,
    human_landing=None,
    set_index=None,
    rally_index=1,
    t_window=None,
    t_offset_s=0.0,
    prev_end=None,
    segment_mode=False,
    resolution_source=None,
):
    """Build a complete ``va-events`` v1 document for a rally or whole set."""
    s_index = set_index if set_index is not None else contacts_doc['set_index']
    if segment_mode:
        contacts = list(contacts_doc.get('contacts') or [])
        segments = list((trajectories_doc or {}).get('segments') or [])
        seg_by_id = {s['contact_id']: s for s in segments if isinstance(s, dict)}
        groups = segment_rallies(contacts, segments, rules)
        rallies = []
        running_end = prev_end
        for idx, group in enumerate(groups, start=1):
            group_segs = [seg_by_id[c['id']] for c in group if c['id'] in seg_by_id]
            event = build_rally_event(
                contacts_doc,
                trajectories_doc,
                rules,
                own_side=own_side,
                net_height_m=net_height_m,
                human_landing=None,
                rally_index=idx,
                t_window=None,
                t_offset_s=t_offset_s,
                prev_end=running_end,
                contacts_subset=group,
                segments_subset=group_segs,
            )
            rallies.append(event)
            running_end = event['t_end']
    else:
        rallies = [
            build_rally_event(
                contacts_doc,
                trajectories_doc,
                rules,
                own_side=own_side,
                net_height_m=net_height_m,
                human_landing=human_landing,
                rally_index=rally_index,
                t_window=t_window,
                t_offset_s=t_offset_s,
                prev_end=prev_end,
            )
        ]

    res_block = contacts_doc.get('resolution')
    eff_source = resolution_source
    if eff_source is None:
        eff_source = (
            res_block.get('source')
            if isinstance(res_block, dict) and res_block.get('source')
            else 'raw'
        )
    doc = {
        'kind': KIND,
        'schema_version': SCHEMA_VERSION,
        'dataset': contacts_doc.get('dataset'),
        'match_file': contacts_doc.get('match_file'),
        'set_index': int(s_index),
        'rules_version': rules['rules_version'],
        'rules_sha': rules_sha(rules),
        'generator': {
            'name': GENERATOR_NAME,
            'version': GENERATOR_VERSION,
            'contacts_config_sha': (contacts_doc.get('generator') or {}).get('config_sha'),
            'trajectories_config_sha': (
                ((trajectories_doc or {}).get('generator') or {}).get('config_sha')
                if trajectories_doc
                else None
            ),
        },
        'inputs': {'resolution_source': eff_source},
        'rallies': rallies,
    }
    return doc


def validate_events(data, rules=None, roster=None):
    """Validate a ``va-events`` v1 document; returns ``(severity, path, message)`` list."""
    issues = []
    if not isinstance(data, dict):
        return [(ERROR, '$', 'events document must be a JSON object')]
    if data.get('kind') != KIND:
        issues.append((ERROR, 'kind', f'expected "{KIND}"'))
    if type(data.get('schema_version')) is not int or data['schema_version'] != SCHEMA_VERSION:
        issues.append((ERROR, 'schema_version', f'expected {SCHEMA_VERSION}'))
    if not isinstance(data.get('rules_version'), str) or not data['rules_version'].strip():
        issues.append((ERROR, 'rules_version', 'expected non-empty string'))
    if type(data.get('set_index')) is not int or data['set_index'] < 1:
        issues.append((ERROR, 'set_index', 'expected integer >= 1'))

    rallies = data.get('rallies')
    if not isinstance(rallies, list):
        issues.append((ERROR, 'rallies', 'expected a list'))
        return issues

    seen_indices = set()
    for rpos, rally in enumerate(rallies):
        rpath = f'rallies[{rpos}]'
        if not isinstance(rally, dict):
            issues.append((ERROR, rpath, 'expected object'))
            continue
        idx = rally.get('index')
        if type(idx) is not int or idx < 1:
            issues.append((ERROR, f'{rpath}.index', 'expected integer >= 1'))
        elif idx in seen_indices:
            issues.append((ERROR, f'{rpath}.index', f'duplicate rally index {idx}'))
        else:
            seen_indices.add(idx)

        t0 = rally.get('t_start')
        t1 = rally.get('t_end')
        if not is_number(t0) or t0 < 0:
            issues.append((ERROR, f'{rpath}.t_start', 'expected finite number >= 0'))
        if not is_number(t1) or t1 < 0:
            issues.append((ERROR, f'{rpath}.t_end', 'expected finite number >= 0'))
        if is_number(t0) and is_number(t1) and t1 < t0:
            issues.append((ERROR, f'{rpath}.t_end', 'must be >= t_start'))

        touches = rally.get('touches')
        if not isinstance(touches, list):
            issues.append((ERROR, f'{rpath}.touches', 'expected list'))
            continue
        for tpos, touch in enumerate(touches):
            tpath = f'{rpath}.touches[{tpos}]'
            if not isinstance(touch, dict):
                issues.append((ERROR, tpath, 'expected object'))
                continue
            if touch.get('action') not in ACTION_SET:
                issues.append((ERROR, f'{tpath}.action', f'expected one of {ACTIONS}'))
            if touch.get('grade') not in GRADE_SET:
                issues.append((ERROR, f'{tpath}.grade', f'expected one of {GRADES}'))
            jersey = touch.get('jersey')
            if jersey is not None:
                if not isinstance(jersey, str) or not jersey.isdigit():
                    issues.append((ERROR, f'{tpath}.jersey', 'expected digit string or null'))
                elif roster is not None and jersey not in roster:
                    issues.append((ERROR, f'{tpath}.jersey', f'jersey {jersey!r} not in roster'))
            for ckey in ('action_confidence', 'grade_confidence'):
                if not is_confidence(touch.get(ckey)):
                    issues.append((ERROR, f'{tpath}.{ckey}', 'expected float in [0, 1]'))
            if touch.get('id_confidence') is not None and not is_confidence(
                touch.get('id_confidence')
            ):
                issues.append((ERROR, f'{tpath}.id_confidence', 'expected float in [0, 1] or null'))

        outcome = rally.get('outcome')
        if not isinstance(outcome, dict):
            issues.append((ERROR, f'{rpath}.outcome', 'expected object'))
            continue
        if outcome.get('result') not in OUTCOME_RESULTS:
            issues.append((ERROR, f'{rpath}.outcome.result', f'expected one of {OUTCOME_RESULTS}'))
        if outcome.get('cause') not in OUTCOME_CAUSES:
            issues.append((ERROR, f'{rpath}.outcome.cause', f'expected one of {OUTCOME_CAUSES}'))
        if not is_confidence(outcome.get('confidence')):
            issues.append((ERROR, f'{rpath}.outcome.confidence', 'expected float in [0, 1]'))

        for msg in _check_invariants(touches, outcome):
            issues.append((ERROR, rpath, msg))
    return issues


# --- Draft export, review.json, validation gate & reconciliation (Parts F, G, H, I) ---------


def assert_safe_export_path(path, teams_dir=None):
    """Refuse to write draft logs or review outputs under ``teams/``, ``docs/`` or ``data/``."""
    resolved = Path(path).resolve()
    forbidden = [Path(teams_dir or TEAMS_DIR).resolve()]
    for name in ('docs', 'data'):
        forbidden.append((REPO_ROOT / name).resolve())
    for root in forbidden:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        raise ValueError(f'refusing to write draft output inside protected directory: {resolved}')


def _format_outcome(outcome):
    result = outcome['result']
    cause = outcome.get('cause')
    return f'@{result}:{cause}' if cause else f'@{result}'


def _format_touch_token(touch, rules, roster):
    """Build one play token from ``analytics.ACTIONS`` / ``analytics.GRADES``."""
    action = touch['action']
    grade = touch['grade']
    if action not in ACTION_SET or grade not in GRADE_SET:
        raise ValueError(f'invalid token components: action={action!r}, grade={grade!r}')
    min_id = float(rules['id_policy']['min_id_confidence'])
    jersey = touch.get('jersey')
    id_conf = touch.get('id_confidence')
    use_team = (
        jersey is None
        or (id_conf is not None and float(id_conf) < min_id)
        or (roster is not None and jersey not in roster)
    )
    if use_team:
        return f'{action}{grade}', True
    return f'{jersey}{action}{grade}', False


def _detail_for_rally(rally, touch_tokens):
    parts = []
    for touch, (tok, was_team) in zip(rally.get('touches') or [], touch_tokens, strict=False):
        if was_team and touch.get('candidates'):
            cands = ', '.join(
                f'{c["jersey"]} ({float(c["score"]):.2f})' for c in touch['candidates'][:3]
            )
            parts.append(f'{tok} exported as team token: candidates {cands}')
        elif touch.get('rule') == 'PLACEHOLDER':
            parts.append(f'{tok} used placeholder grade')
    if not parts:
        reasons = ', '.join(rally.get('review_reasons') or [])
        parts.append(f'review: {reasons}' if reasons else 'flagged for review')
    return '; '.join(parts)


def format_draft_lines(events_docs, rules, roster, manifest=None, mini_draft=False):
    """Render draft match-log text and ``review.json`` items for one or more ``events`` docs."""
    lines = []
    review_items = []
    total_rallies = 0
    flagged_rallies = 0
    flagged_touches = 0
    per_set_wins = {}

    if not mini_draft and manifest and manifest.get('date'):
        lines.append(f'@date: {manifest["date"]}')

    # Preserve set ordering cleanly across events docs.
    grouped = []
    seen_sets = {}
    for doc in events_docs:
        s_idx = int(doc['set_index'])
        if s_idx not in seen_sets:
            seen_sets[s_idx] = []
            grouped.append((s_idx, seen_sets[s_idx]))
        seen_sets[s_idx].extend(doc.get('rallies') or [])

    for pos, (s_idx, rallies) in enumerate(grouped):
        if pos > 0:
            lines.append('---')
        set_entry = get_set(manifest, s_idx) if (manifest and not mini_draft) else None
        if not mini_draft and set_entry is not None:
            if set_entry.get('final_score'):
                lines.append(f'@set: {set_entry["final_score"]}')
            start_score = set_entry.get('start_score')
            if start_score and start_score != '0-0':
                lines.append(f'@start: {start_score}')
            if set_entry.get('youtube_url'):
                lines.append(f'@youtube: {set_entry["youtube_url"]}')

        wins = 0
        for rally in rallies:
            total_rallies += 1
            tokens_info = [
                _format_touch_token(t, rules, roster) for t in rally.get('touches') or []
            ]
            tokens = [tok for tok, _ in tokens_info]
            outcome = rally['outcome']
            if outcome['result'] == 'won':
                wins += 1
            ts = f'@t:{format_log_time(rally["t_start"])}-{format_log_time(rally["t_end"])}'
            parts = [*tokens, _format_outcome(outcome), ts]
            lines.append(' '.join(parts))
            line_no = len(lines)

            contact_ids = []
            reasons = list(rally.get('review_reasons') or [])
            for touch, (_, was_team) in zip(rally.get('touches') or [], tokens_info, strict=False):
                t_flags = list(touch.get('flags') or [])
                if was_team:
                    _add_reason(t_flags, 'low_id_confidence')
                    _add_reason(reasons, 'low_id_confidence')
                if t_flags:
                    flagged_touches += 1
                    contact_ids.append(touch['contact_id'])
                    for f in t_flags:
                        _add_reason(reasons, f)

            if rally.get('needs_review') or reasons:
                flagged_rallies += 1
                review_items.append(
                    {
                        'set_index': s_idx,
                        'rally_index': rally['index'],
                        'rally_id': rally.get('rally_id'),
                        'draft_line': line_no,
                        't_start': rally['t_start'],
                        't_end': rally['t_end'],
                        'reasons': reasons,
                        'contact_ids': contact_ids,
                        'detail': _detail_for_rally(rally, tokens_info),
                    }
                )
        per_set_wins[s_idx] = wins

    review_items.sort(key=lambda item: (item['set_index'], item['t_start'], item['draft_line']))
    reconciliation = []
    if not mini_draft and manifest:
        for s_idx, _ in grouped:
            set_entry = get_set(manifest, s_idx)
            if not set_entry:
                continue
            start_s = set_entry.get('start_score') or '0-0'
            final_s = set_entry.get('final_score')
            if not final_s or '-' not in start_s or '-' not in final_s:
                continue
            st_own, st_opp = (int(x) for x in start_s.split('-', 1))
            fn_own, fn_opp = (int(x) for x in final_s.split('-', 1))
            exported_wins = per_set_wins.get(s_idx, 0)
            expected_wins = fn_own - st_own
            n_rallies = len(seen_sets[s_idx])
            exported_losses = n_rallies - exported_wins
            expected_losses = fn_opp - st_opp
            reconciliation.append(
                {
                    'set_index': s_idx,
                    'start_score': start_s,
                    'final_score': final_s,
                    'exported_wins': exported_wins,
                    'expected_wins': expected_wins,
                    'exported_losses': exported_losses,
                    'expected_losses': expected_losses,
                    'delta_wins': exported_wins - expected_wins,
                    'delta_losses': exported_losses - expected_losses,
                    'ok': exported_wins == expected_wins and exported_losses == expected_losses,
                }
            )

    summary = {
        'rallies': total_rallies,
        'rallies_needing_review': flagged_rallies,
        'touches_flagged': flagged_touches,
    }
    return '\n'.join(lines) + ('\n' if lines else ''), review_items, summary, reconciliation


def _verify_round_trip(draft_text, events_docs, rules, roster, positions=None):
    parsed = parse_log(draft_text, positions=positions)
    expected = []
    for doc in events_docs:
        for rally in doc.get('rallies') or []:
            toks = [_format_touch_token(t, rules, roster)[0] for t in rally.get('touches') or []]
            expected.append(
                (
                    toks,
                    {'result': rally['outcome']['result'], 'cause': rally['outcome'].get('cause')},
                    round(float(rally['t_start']), 1),
                    round(float(rally['t_end']), 1),
                )
            )

    actual = []
    for toks, outcome, ts in zip(
        parsed['rallies'],
        parsed['rally_outcomes'],
        parsed['rally_timestamps'],
        strict=False,
    ):
        actual.append(
            (
                list(toks),
                outcome,
                round(float(ts['start']), 1) if ts and ts.get('start') is not None else None,
                round(float(ts['end']), 1) if ts and ts.get('end') is not None else None,
            )
        )
    if len(actual) != len(expected):
        raise ExportValidationError(
            f'round-trip rally count mismatch: expected {len(expected)}, parsed {len(actual)}'
        )
    for i, (exp, act) in enumerate(zip(expected, actual, strict=True), start=1):
        if exp != act:
            raise ExportValidationError(
                f'round-trip mismatch on rally #{i}: expected {exp}, parsed {act}'
            )


def export_log(
    events_docs,
    out_dir,
    *,
    rules=None,
    manifest=None,
    dataset=None,
    match_file=None,
    teams_dir=None,
    mini_draft=False,
    stem=None,
    review_name=None,
    force=False,
):
    """Export ``events.json`` doc(s) to a validated draft ``.txt`` and ``review.json``."""
    if not events_docs:
        raise ValueError('no events documents to export')
    active_rules = rules or load_rules()
    ds = dataset or events_docs[0].get('dataset')
    mf = match_file or events_docs[0].get('match_file')
    if not ds:
        raise ValueError('dataset is required to load team roster for export validation')
    team_cfg = load_team_config(dataset_dir(ds, teams_dir) / 'team.json')
    roster = set(team_cfg['positions'])
    positions = dict(team_cfg['positions'])

    for doc in events_docs:
        issues = validate_events(doc, active_rules, roster=roster)
        errs = [f'{where}: {msg}' for sev, where, msg in issues if sev == ERROR]
        if errs:
            raise ExportValidationError('invalid events document: ' + '; '.join(errs), issues)

    out_root = Path(out_dir)
    base_stem = stem or mf or 'match'
    draft_name = f'{base_stem}.mini.draft.txt' if mini_draft else f'{base_stem}.draft.txt'
    rev_file = review_name or (f'{base_stem}.review.json' if mini_draft else 'review.json')
    draft_path = out_root / draft_name
    review_path = out_root / rev_file

    assert_safe_export_path(draft_path, teams_dir=teams_dir)
    assert_safe_export_path(review_path, teams_dir=teams_dir)
    if not force:
        for p in (draft_path, review_path):
            if p.exists():
                raise FileExistsError(f'{p} already exists; pass --force to overwrite')

    draft_text, review_items, summary, reconciliation = format_draft_lines(
        events_docs, active_rules, roster, manifest=manifest, mini_draft=mini_draft
    )
    _verify_round_trip(draft_text, events_docs, active_rules, roster, positions=positions)

    out_root.mkdir(parents=True, exist_ok=True)
    write_text(draft_path, draft_text)
    val_issues = validate_file(draft_path, roster)
    errors = [item for item in val_issues if item[1] == ERROR]
    if errors:
        draft_path.unlink(missing_ok=True)
        detail = '; '.join(f'L{ln} {rule}: {msg}' for ln, _, rule, msg, _ in errors)
        raise ExportValidationError(f'validate_logs rejected draft: {detail}', errors)

    warnings = [
        {'line': ln, 'rule': rule, 'message': msg, 'token': tok}
        for ln, sev, rule, msg, tok in val_issues
        if sev != ERROR
    ]
    review_doc = {
        'schema_version': SCHEMA_VERSION,
        'rules_version': active_rules['rules_version'],
        'rules_sha': rules_sha(active_rules),
        'dataset': ds,
        'match_file': mf,
        'mini_draft': bool(mini_draft),
        'summary': summary,
        'reconciliation': reconciliation,
        'validator_warnings': warnings,
        'items': review_items,
    }
    write_json(review_path, review_doc)
    return {
        'draft_path': draft_path,
        'review_path': review_path,
        'review': review_doc,
        'warnings': warnings,
    }


# --- Sample runner (Part K: events --sample) ------------------------------------------------


def _load_optional_landings(dataset, match_file, teams_dir=None, work_dir=None):
    landings_doc = None
    suggestions_doc = None
    try:
        log_path = match_log_path(dataset, match_file, teams_dir)
        sidecar = landings_sidecar_path(log_path)
        if sidecar.is_file():
            landings_doc = read_landings(sidecar)
    except (OSError, ValueError):
        landings_doc = None
    sug_path = Path(
        work_dir or WORK_DIR,
        *dataset.split('/'),
        match_file,
        f'{match_file}.suggestions.json',
    )
    if sug_path.is_file():
        try:
            suggestions_doc = read_json(sug_path)
        except (OSError, ValueError):
            suggestions_doc = None
    return landings_doc, suggestions_doc


def resolved_events_path(contacts_path):
    """Return sibling ``sN-rM.resolved.events.json`` for a rally contacts/resolved path."""
    path = Path(contacts_path)
    for suffix in ('.resolved.json', '.contacts.json'):
        if path.name.endswith(suffix):
            return path.with_name(path.name[: -len(suffix)] + '.resolved.events.json')
    return path.with_name(f'{path.stem}.resolved.events.json')


def events_output_path(contacts_path, *, resolved=False):
    """Return sibling ``sN-rM(.resolved).events.json`` for a rally contacts path."""
    if resolved:
        return resolved_events_path(contacts_path)
    path = Path(contacts_path)
    if path.name.endswith('.contacts.json'):
        return path.with_name(path.name[: -len('.contacts.json')] + '.events.json')
    return path.with_name(f'{path.stem}.events.json')


def _rally_sort_key(local_id):
    s_part, r_part = local_id.split('-r', 1)
    return (int(s_part[1:]), int(r_part))


def run_events_sample(
    sample,
    *,
    rules=None,
    work_dir=None,
    manifests_dir=None,
    teams_dir=None,
    use_corrections=True,
    use_landings=True,
    only=None,
    force=False,
    allow_missing_traj=False,
    resolved=False,
):
    """Run Phase 3 per rally over a sample JSON and write ``sN-rM(.resolved).events.json``."""
    active_rules = rules or load_rules()
    dataset = sample['dataset']
    roster = load_roster(dataset, teams_dir=teams_dir)
    manifest_cache = {}
    landings_cache = {}
    results = []

    for rally in sample['rallies']:
        rid = rally['rally_id']
        if only and rid not in only:
            continue
        match_file = rally['match_file']
        raw_c_path = rally_contacts_path(dataset, rid, work_dir)
        c_path = (
            raw_c_path.with_name(raw_c_path.name.replace('.contacts.json', '.resolved.json'))
            if resolved
            else raw_c_path
        )
        hint = 'resolve-touches' if resolved else 'run-rallies'
        if not c_path.is_file():
            raise FileNotFoundError(f'{rid}: contacts not found at {c_path}; run {hint} first')
        effective_corr = False if resolved else use_corrections
        c_doc, c_issues = load_contacts(c_path, use_corrections=effective_corr, teams_dir=teams_dir)
        if c_doc is None or any(sev == ERROR for sev, _, _ in c_issues):
            detail = '; '.join(f'{w}: {m}' for s, w, m in c_issues if s == ERROR)
            raise ValueError(f'{rid}: invalid contacts file {c_path}: {detail}')

        raw_t_path = rally_trajectories_path(dataset, rid, work_dir)
        t_path = (
            raw_t_path.with_name(
                raw_t_path.name.replace('.trajectories.json', '.resolved.trajectories.json')
            )
            if resolved
            else raw_t_path
        )
        t_doc = None
        if t_path.is_file():
            t_doc = read_json(t_path)
            t_issues = validate_trajectories(t_doc)
            if any(sev == ERROR for sev, _, _ in t_issues):
                detail = '; '.join(f'{w}: {m}' for s, w, m in t_issues if s == ERROR)
                raise ValueError(f'{rid}: invalid trajectories file {t_path}: {detail}')
        elif not allow_missing_traj:
            thint = 'trajectories --resolved' if resolved else 'trajectories'
            raise FileNotFoundError(
                f'{rid}: trajectories not found at {t_path}; run {thint} first '
                '(or pass --allow-missing-traj)'
            )

        if match_file not in manifest_cache:
            m_path = default_manifest_path(dataset, match_file, manifests_dir)
            m_doc = None
            if m_path.is_file():
                m_doc, _ = load_manifest(m_path, check_video=False, teams_dir=teams_dir)
            manifest_cache[match_file] = m_doc
        m_doc = manifest_cache[match_file]
        set_entry = get_set(m_doc, rally['set']) if m_doc else None
        nh = net_height(m_doc) if m_doc else 2.24
        t_off = float(set_entry.get('t_offset_s') or 0.0) if set_entry else 0.0

        human_landing = None
        if use_landings:
            if match_file not in landings_cache:
                landings_cache[match_file] = _load_optional_landings(
                    dataset, match_file, teams_dir=teams_dir, work_dir=work_dir
                )
            ldoc, sdoc = landings_cache[match_file]
            if ldoc is not None:
                candidate = landing_for_rally(ldoc, sdoc, rally['set'], rally['rally'])
                if candidate is not None and candidate.get('source') == 'human':
                    human_landing = candidate

        own_side = rally.get('own_side') or (
            own_side_at(set_entry, rally.get('start', 0.0)) if set_entry else 'near'
        )
        t_win = (
            (rally['start'], rally['end'])
            if is_number(rally.get('start')) and is_number(rally.get('end'))
            else None
        )
        doc = build_events_doc(
            c_doc,
            t_doc,
            active_rules,
            own_side=own_side,
            net_height_m=nh,
            human_landing=human_landing,
            set_index=rally['set'],
            rally_index=rally['rally'],
            t_window=t_win,
            t_offset_s=t_off,
        )
        issues = validate_events(doc, active_rules, roster=roster)
        errs = [f'{where}: {msg}' for sev, where, msg in issues if sev == ERROR]
        if errs:
            raise ValueError(f'{rid}: events validation failed: ' + '; '.join(errs))

        out_path = events_output_path(c_path, resolved=resolved)
        if out_path.exists() and not force:
            raise FileExistsError(f'{out_path} already exists; pass --force to overwrite')
        write_json(out_path, doc)
        results.append({'rally_id': rid, 'path': out_path, 'doc': doc})
    return results


def run_events_match(
    dataset,
    match_file,
    *,
    resolved=False,
    rules=None,
    work_dir=None,
    manifests_dir=None,
    teams_dir=None,
    use_corrections=True,
    use_landings=True,
    only=None,
    force=False,
    allow_missing_traj=False,
    log=print,
):
    """Run Phase 3 across all cached rallies of ``dataset`` / ``match_file``."""
    active_rules = rules or load_rules()
    roster = load_roster(dataset, teams_dir=teams_dir)
    rallies_dir = Path(work_dir or WORK_DIR, *dataset.split('/'), match_file, 'rallies')
    suffix = '.resolved.json' if resolved else '.contacts.json'
    files = sorted(
        rallies_dir.glob(f's*-r*{suffix}'),
        key=lambda p: _rally_sort_key(p.name[: -len(suffix)]),
    )
    if not files:
        hint = 'resolve-touches' if resolved else 'run-rallies'
        raise FileNotFoundError(f'no *{suffix} in {rallies_dir}; run {hint} first')

    log_path = match_log_path(dataset, match_file, teams_dir)
    replay_sets = parse_log(log_path.read_text(encoding='utf-8'))['replay']['sets']
    by_local = {r['id']: (s['number'], r) for s in replay_sets for r in s['rallies']}

    m_path = default_manifest_path(dataset, match_file, manifests_dir)
    m_doc = None
    if m_path.is_file():
        m_doc, _ = load_manifest(m_path, check_video=False, teams_dir=teams_dir)
    nh = net_height(m_doc) if m_doc else 2.24
    ldoc, sdoc = (
        _load_optional_landings(dataset, match_file, teams_dir=teams_dir, work_dir=work_dir)
        if use_landings
        else (None, None)
    )

    wanted = set(only) if only else None
    effective_corr = False if resolved else use_corrections
    prev_end_by_set = {}
    results = []
    for c_path in files:
        local_id = c_path.name[: -len(suffix)]
        rid = f'{match_file}:{local_id}'
        if wanted is not None and rid not in wanted and local_id not in wanted:
            continue
        if local_id not in by_local:
            log(f'[SKIP] {rid}: not found in match log')
            continue

        s_idx, r_obj = by_local[local_id]
        traj_name = (
            f'{local_id}.resolved.trajectories.json'
            if resolved
            else f'{local_id}.trajectories.json'
        )
        t_path = c_path.with_name(traj_name)
        t_doc = None
        if t_path.is_file():
            t_doc = read_json(t_path)
            c_sha = file_sha256(c_path)
            t_issues = validate_trajectories(t_doc, contacts_sha256=c_sha)
            if any(sev == ERROR for sev, _, _ in t_issues):
                detail = '; '.join(f'{w}: {m}' for s, w, m in t_issues if s == ERROR)
                raise ValueError(f'{rid}: invalid trajectories file {t_path}: {detail}')
        elif not allow_missing_traj:
            if wanted is not None:
                thint = 'trajectories --resolved' if resolved else 'trajectories'
                raise FileNotFoundError(
                    f'{rid}: trajectories not found at {t_path}; run {thint} first '
                    '(or pass --allow-missing-traj)'
                )
            log(f'[SKIP] {rid}: no cached {traj_name}')
            continue

        c_doc, c_issues = load_contacts(c_path, use_corrections=effective_corr, teams_dir=teams_dir)
        if c_doc is None or any(sev == ERROR for sev, _, _ in c_issues):
            detail = '; '.join(f'{w}: {m}' for s, w, m in c_issues if s == ERROR)
            raise ValueError(f'{rid}: invalid contacts file {c_path}: {detail}')

        set_entry = get_set(m_doc, s_idx) if m_doc else None
        t_off = float(set_entry.get('t_offset_s') or 0.0) if set_entry else 0.0
        own_side = own_side_at(set_entry, r_obj['start'] + t_off) if set_entry else 'near'
        human_landing = None
        if ldoc is not None:
            candidate = landing_for_rally(ldoc, sdoc, s_idx, r_obj['number'])
            if candidate is not None and candidate.get('source') == 'human':
                human_landing = candidate

        doc = build_events_doc(
            c_doc,
            t_doc,
            active_rules,
            own_side=own_side,
            net_height_m=nh,
            human_landing=human_landing,
            set_index=s_idx,
            rally_index=r_obj['number'],
            t_window=(r_obj['start'], r_obj['end']),
            t_offset_s=t_off,
            prev_end=prev_end_by_set.get(s_idx),
        )
        issues = validate_events(doc, active_rules, roster=roster)
        errs = [f'{where}: {msg}' for sev, where, msg in issues if sev == ERROR]
        if errs:
            raise ValueError(f'{rid}: events validation failed: ' + '; '.join(errs))

        out_path = events_output_path(c_path, resolved=resolved)
        if out_path.exists() and not force:
            raise FileExistsError(f'{out_path} already exists; pass --force to overwrite')
        write_json(out_path, doc)
        if doc['rallies']:
            prev_end_by_set[s_idx] = doc['rallies'][-1]['t_end']
        results.append({'rally_id': rid, 'path': out_path, 'doc': doc})
    return results
