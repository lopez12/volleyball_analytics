"""Unit and CLI tests for Phase 3 (video_ai/phase3.py, Issue #74)."""

import copy
import csv
import importlib
import io
import sys

import pytest

from analytics import parse_log
from validate_logs import validate_file
from video_ai import cli, phase3
from video_ai.common import ERROR, read_json, write_json
from video_ai.compare import REVIEW_COLUMNS, compare_sample, review_csv
from video_ai.court import floor_region


def _rules(**overrides):
    rules = copy.deepcopy(phase3.load_rules())
    for section, vals in overrides.items():
        if isinstance(vals, dict) and isinstance(rules.get(section), dict):
            rules[section].update(vals)
        else:
            rules[section] = vals
    return rules


def _make_contact(
    cid,
    t,
    team,
    jersey=None,
    id_conf=None,
    c_conf=0.92,
    candidates=None,
    reasons=None,
    fps=30.0,
):
    if team == 'own' and jersey is not None and id_conf is None:
        id_conf = 0.9
    if team != 'own':
        jersey = None
        id_conf = None
    conf = c_conf if id_conf is None else min(c_conf, id_conf)
    review_reasons = list(reasons or [])
    if id_conf is not None and id_conf < 0.6 and 'low_id_confidence' not in review_reasons:
        review_reasons.append('low_id_confidence')
    if c_conf < 0.6 and 'low_contact_confidence' not in review_reasons:
        review_reasons.append('low_contact_confidence')
    return {
        'id': cid,
        't': t,
        'frame': int(round(t * fps)),
        'team': team,
        'jersey': jersey,
        'confidence': conf,
        'contact_confidence': c_conf,
        'id_confidence': id_conf,
        'candidates': list(candidates or []),
        'track_id': cid,
        'source': 'model',
        'needs_review': conf < 0.6 or bool(review_reasons),
        'review_reasons': review_reasons,
    }


def _zone(region='court', side='near', defending='own', number=6, out_kind=None):
    return {
        'region': region,
        'out_kind': out_kind,
        'side': side,
        'defending': defending,
        'number': number,
    }


def _make_seg(
    cid,
    t_start,
    t_end,
    *,
    origin_xy=(4.5, 4.0),
    origin_h=1.2,
    dest_kind='next_contact',
    dest_cid=None,
    dest_xy=(6.0, 8.0),
    dest_sigma=(0.15, 0.15),
    dest_zone=None,
    boundary_margin=1.0,
    apex_h=4.0,
    apex_sigma=0.2,
    v0=(1.0, 4.0, 5.0),
    net_crossing=None,
    floor_contact=None,
    needs_review=False,
    review_reasons=None,
    include_fit=True,
):
    fit = None
    if include_fit and apex_h is not None:
        fit = {
            'ok': True,
            'apex_height_m': apex_h,
            'apex_t': (t_start + t_end) / 2.0,
            'apex_sigma_m': apex_sigma,
            'rmse_px': 2.0,
            'n_inliers': 10,
            'n_obs': 12,
            'p0_m': [origin_xy[0], origin_xy[1], origin_h] if origin_xy else [0.0, 0.0, 1.0],
            'v0_mps': list(v0),
            't0': t_start,
        }
    return {
        'contact_id': cid,
        't_start': t_start,
        't_end': t_end,
        'origin': {
            'court_xy_m': list(origin_xy) if origin_xy is not None else None,
            'ball_height_m': origin_h,
            'source': 'toucher_feet' if origin_xy is not None else 'unknown',
            'zone': _zone(),
        },
        'destination': {
            'kind': dest_kind,
            'contact_id': dest_cid,
            'court_xy_m': list(dest_xy) if dest_xy is not None else None,
            'sigma_xy_m': list(dest_sigma) if dest_sigma is not None else None,
            'ball_height_m': 1.5,
            'boundary_margin_m': boundary_margin,
            'zone': dest_zone if dest_zone is not None else _zone(),
        },
        'net_crossing': net_crossing,
        'floor_contact': floor_contact,
        'fit': fit,
        'contact_check': {
            'ball_to_toucher_m': 0.3,
            'closer_track': None,
            'after_floor_contact': False,
            'net_crossings_since_previous': 1 if net_crossing else 0,
        },
        'confidence': 0.85 if not needs_review else 0.4,
        'needs_review': needs_review,
        'review_reasons': list(review_reasons or []),
    }


def _contacts_doc(contacts, dataset='demo/cup', match_file='01_alpha', set_index=1, rally_id=None):
    rid = rally_id or f'{match_file}:s{set_index}-r1'
    t0 = contacts[0]['t'] - 1.0 if contacts else 10.0
    t1 = contacts[-1]['t'] + 2.0 if contacts else 12.0
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match_file,
        'set_index': set_index,
        'video': {'file': 'set1.mp4', 'fps': 30.0},
        'generator': {
            'name': 'video_ai.phase1',
            'version': '0.4.2',
            'mode': 'assisted',
            'config_sha': 'abc123def456',
            'models': {},
            'params': {},
        },
        'review_threshold': 0.6,
        'rally': {'rally_id': rid, 'run_window': [max(0.0, t0), t1]},
        'contacts': contacts,
    }


def _traj_doc(segments, contacts_doc):
    return {
        'schema_version': 1,
        'dataset': contacts_doc['dataset'],
        'match_file': contacts_doc['match_file'],
        'set_index': contacts_doc['set_index'],
        'rally': copy.deepcopy(contacts_doc['rally']),
        'generator': {
            'name': 'video_ai.phase2',
            'version': '0.1.0',
            'config_sha': 'fedcba654321',
            'params': {},
        },
        'inputs': {
            'contacts': 's1-r1.contacts.json',
            'contacts_sha256': '0' * 64,
            'corrections': None,
            'corrections_sha256': None,
            'detections': 's1-r1.json.gz',
            'detections_sha256': '1' * 64,
        },
        'camera': {
            'focal_px': 1080.0,
            'center_m': [4.5, -4.5, 1.8],
            'drift_shift_px': 0.0,
            'drift_correlation': 0.99,
            'calibration_trusted': True,
            'net_height_m': 2.24,
        },
        'review_threshold': 0.6,
        'segments': segments,
    }


def _write_demo_team(tmp_path):
    team_dir = tmp_path / 'teams' / 'demo' / 'cup'
    team_dir.mkdir(parents=True, exist_ok=True)
    write_json(
        team_dir / 'team.json',
        {
            'team': 'Demo',
            'tournament': 'Cup',
            'type': 'tournament',
            'active': True,
            'roster': {
                '2': {'name': 'Sari', 'position': 'OH'},
                '5': {'name': 'Eva', 'position': 'OH'},
                '7': {'name': 'Gio', 'position': 'OPP'},
                '8': {'name': 'Gis', 'position': 'OH'},
                '11': {'name': 'Chacon', 'position': 'MB'},
                '12': {'name': 'Salcedo', 'position': 'S'},
                '13': {'name': 'Sayu', 'position': 'MB'},
            },
            'objectives': [],
        },
    )
    return tmp_path / 'teams'


def test_stdlib_only_import(monkeypatch):
    for mod in ('numpy', 'cv2', 'onnxruntime'):
        monkeypatch.setitem(sys.modules, mod, None)
    reloaded = importlib.reload(phase3)
    assert reloaded.load_rules()['rules_version'] == 'grading_rules.v1'


def test_rules_load_and_validation():
    rules = _rules()
    assert phase3.validate_rules(rules) == []
    assert len(phase3.rules_sha(rules)) == 12

    bad = _rules(reception={'perfect_radius_m': 4.0, 'positive_radius_m': 2.0})
    issues = phase3.validate_rules(bad)
    assert any(sev == ERROR and 'positive_radius_m' in where for sev, where, _ in issues)

    bad2 = _rules(ungraded_policy={'placeholder_grade': 'X', 'flag': True})
    issues2 = phase3.validate_rules(bad2)
    assert any(sev == ERROR and 'placeholder_grade' in where for sev, where, _ in issues2)


def test_target_point_and_line_boundary():
    assert phase3.target_point_m('near', (2, 3), 1.0) == (6.0, 8.0)
    assert phase3.target_point_m('far', (2, 3), 1.0) == (3.0, 10.0)
    # Exactly on the court boundary counts as IN (margin == 0.0).
    reg = floor_region(0.0, 9.0)
    assert reg['region'] == 'court'
    assert reg['boundary_margin_m'] == 0.0


def test_action_classification_all_rules_and_block_count():
    rules = _rules()
    # Opponent serve -> own R -> E -> A -> opponent A -> own B -> own D -> E -> A
    contacts = [
        _make_contact(1, 10.0, 'opponent'),
        _make_contact(2, 11.4, 'own', '2'),
        _make_contact(3, 12.6, 'own', '12'),
        _make_contact(4, 13.7, 'own', '7'),
        _make_contact(5, 14.9, 'opponent'),
        _make_contact(6, 15.2, 'own', '11'),  # Block at net right after opponent hit
        _make_contact(7, 16.2, 'own', '8'),  # Dig (possession touch 1 after block!)
        _make_contact(8, 17.5, 'own', '12'),  # Set (touch 2)
        _make_contact(9, 18.6, 'own', '5'),  # Attack (touch 3)
    ]
    segs = {
        1: _make_seg(
            1,
            10.0,
            11.4,
            origin_xy=(4.5, 18.5),
            origin_h=2.4,
            net_crossing={
                't': 10.7,
                'x_m': 4.5,
                'height_above_tape_m': 0.5,
                'between_antennae': True,
            },
        ),
        2: _make_seg(2, 11.4, 12.6, origin_xy=(4.5, 2.0), dest_xy=(6.0, 8.0), apex_h=4.0),
        3: _make_seg(3, 12.6, 13.7, origin_xy=(6.0, 8.0), dest_xy=(1.5, 8.5), apex_h=3.8),
        4: _make_seg(
            4,
            13.7,
            14.9,
            origin_xy=(1.5, 8.5),
            dest_xy=(4.5, 14.0),
            net_crossing={
                't': 14.1,
                'x_m': 3.0,
                'height_above_tape_m': 0.4,
                'between_antennae': True,
            },
        ),
        5: _make_seg(
            5,
            14.9,
            15.2,
            origin_xy=(4.0, 10.5),
            origin_h=2.8,
            dest_xy=(4.0, 8.9),
            net_crossing={
                't': 15.1,
                'x_m': 4.0,
                'height_above_tape_m': 0.3,
                'between_antennae': True,
            },
        ),
        6: _make_seg(6, 15.2, 16.2, origin_xy=(4.0, 8.8), origin_h=2.4, dest_xy=(4.0, 4.0)),
        7: _make_seg(7, 16.2, 17.5, origin_xy=(4.0, 4.0), dest_xy=(6.0, 8.0), apex_h=3.8),
        8: _make_seg(8, 17.5, 18.6, origin_xy=(6.0, 8.0), dest_xy=(2.0, 8.5), apex_h=4.1),
        9: _make_seg(
            9,
            18.6,
            19.6,
            origin_xy=(2.0, 8.5),
            dest_kind='floor',
            dest_xy=(4.5, 14.0),
            dest_zone=_zone('court', 'far', 'opponent', 6),
            floor_contact={
                't': 19.6,
                'court_xy_m': [4.5, 14.0],
                'sigma_xy_m': [0.2, 0.2],
                'extrapolated': False,
            },
        ),
    }
    classified, serving, _ = phase3.classify_actions(contacts, segs, 'near', 2.24, rules)
    assert serving == 'opponent'
    assert [c['action'] for c in classified] == ['S', 'R', 'E', 'A', 'D', 'B', 'D', 'E', 'A']
    assert classified[0]['action_rule'] == 'ACT-1'
    assert classified[1]['action_rule'] == 'ACT-2'
    assert classified[2]['action_rule'] == 'ACT-4'
    assert classified[3]['action_rule'] == 'ACT-5'
    assert classified[5]['action_rule'] == 'ACT-6'
    assert classified[5]['possession_touch'] == 0
    assert classified[6]['action_rule'] == 'ACT-3'
    assert classified[6]['possession_touch'] == 1
    assert classified[7]['possession_touch'] == 2
    assert classified[8]['possession_touch'] == 3

    # 2nd-ball attack (ACT-5)
    c2 = [
        _make_contact(1, 10.0, 'opponent'),
        _make_contact(2, 11.4, 'own', '2'),
        _make_contact(3, 12.6, 'own', '12'),
        _make_contact(4, 13.8, 'opponent'),
    ]
    s2 = {
        1: _make_seg(
            1,
            10.0,
            11.4,
            origin_xy=(4.5, 18.5),
            net_crossing={
                't': 10.7,
                'x_m': 4.5,
                'height_above_tape_m': 0.5,
                'between_antennae': True,
            },
        ),
        2: _make_seg(2, 11.4, 12.6, origin_xy=(4.0, 3.0), dest_xy=(6.0, 8.0)),
        3: _make_seg(
            3,
            12.6,
            13.8,
            origin_xy=(6.0, 8.0),
            dest_xy=(4.5, 15.0),
            net_crossing={
                't': 13.1,
                'x_m': 5.0,
                'height_above_tape_m': 0.3,
                'between_antennae': True,
            },
        ),
        4: _make_seg(4, 13.8, 15.0),
    }
    cl2, _, _ = phase3.classify_actions(c2, s2, 'near', 2.24, rules)
    assert cl2[2]['action'] == 'A'
    assert cl2[2]['action_rule'] == 'ACT-5'

    # Contradicting/ambiguous (ACT-7): 4 consecutive own touches -> flagged
    c3 = [
        _make_contact(1, 10.0, 'own', '2'),
        _make_contact(2, 11.0, 'own', '12'),
        _make_contact(3, 12.0, 'own', '7'),
        _make_contact(4, 13.0, 'own', '8'),
    ]
    cl3, _, rflags = phase3.classify_actions(c3, {}, 'near', 2.24, rules)
    assert cl3[3]['action_rule'] == 'ACT-7'
    assert 'ambiguous_action' in cl3[3]['action_flags']
    assert 'count_mismatch' in rflags


def test_pass_grading_boundaries_arc_and_uncertainty():
    rules = _rules()
    rec_cfg = rules['reception']
    nxt_own = {'team': 'own', 't': 11.5}
    nxt_opp = {'team': 'opponent', 't': 11.5}

    # Exact perfect_radius_m (1.5 m) with good arc -> REC-1 '#'
    m_perf = {
        'target_distance_m': 1.5,
        'target_distance_sigma_m': 0.05,
        'apex_height_m': 4.0,
        'apex_sigma_m': 0.2,
        'flight_time_s': 1.3,
        'flight_time_sigma_s': 0.05,
    }
    g = phase3.grade_pass(m_perf, _make_seg(1, 10.0, 11.3), nxt_own, rec_cfg, 0.6, rules)
    assert g['grade'] == '#' and g['rule'] == 'REC-1'

    # REC-1 geometry with arc failure (low apex) -> downgraded 1 step to '+' (REC-2)
    m_bad_arc = {**m_perf, 'target_distance_m': 0.8, 'apex_height_m': 2.2}
    g2 = phase3.grade_pass(m_bad_arc, _make_seg(1, 10.0, 11.3), nxt_own, rec_cfg, 0.6, rules)
    assert g2['grade'] == '+' and g2['rule'] == 'REC-2'

    # Exact positive_radius_m (3.0 m) -> REC-2 '+'; arc failure downgrades to '!' (REC-3)
    m_pos = {**m_perf, 'target_distance_m': 3.0}
    g3 = phase3.grade_pass(m_pos, _make_seg(1, 10.0, 11.3), nxt_own, rec_cfg, 0.6, rules)
    assert g3['grade'] == '+' and g3['rule'] == 'REC-2'
    m_pos_low = {**m_pos, 'flight_time_s': 0.5}
    g4 = phase3.grade_pass(m_pos_low, _make_seg(1, 10.0, 11.3), nxt_own, rec_cfg, 0.6, rules)
    assert g4['grade'] == '!' and g4['rule'] == 'REC-3'

    # Free ball sent straight over net -> REC-3 '!'
    g5 = phase3.grade_pass(m_perf, _make_seg(1, 10.0, 11.3), nxt_opp, rec_cfg, 0.6, rules)
    assert g5['grade'] == '!' and g5['rule'] == 'REC-3'

    # Terminal reception error (REC-4 '-')
    seg_dead = _make_seg(
        1, 10.0, 11.0, dest_kind='floor', dest_zone=_zone('court', 'near', 'own', 5)
    )
    g6 = phase3.grade_pass(m_perf, seg_dead, None, rec_cfg, 0.6, rules)
    assert g6['grade'] == '-' and g6['rule'] == 'REC-4'

    # Uncertainty straddling perfect_radius_m -> flagged near_threshold & confidence < 0.6
    m_unc = {**m_perf, 'target_distance_m': 1.45, 'target_distance_sigma_m': 0.5}
    g7 = phase3.grade_pass(m_unc, _make_seg(1, 10.0, 11.3), nxt_own, rec_cfg, 0.6, rules)
    assert 'near_threshold' in g7['flags'] and g7['grade_confidence'] < 0.6

    # Defense uses looser positive_radius_m (4.0 m)
    m_def = {**m_perf, 'target_distance_m': 3.5}
    g8 = phase3.grade_pass(m_def, _make_seg(1, 10.0, 11.3), nxt_own, rules['defense'], 0.6, rules)
    assert g8['grade'] == '+' and g8['rule'] == 'REC-2'

    # Missing target distance -> flagged placeholder
    g9 = phase3.grade_pass(
        {'target_distance_m': None}, _make_seg(1, 10.0, 11.3), nxt_own, rec_cfg, 0.6, rules
    )
    assert g9['rule'] == 'PLACEHOLDER' and 'ungraded_placeholder' in g9['flags']


def test_attack_serve_block_set_and_outcome_rules():
    rules = _rules()

    # AT-1 + OUT-1: kill in opponent court
    c_kill = [_make_contact(1, 10.0, 'own', '7')]
    s_kill = [
        _make_seg(
            1,
            10.0,
            11.0,
            origin_xy=(2.0, 8.0),
            dest_kind='floor',
            dest_xy=(4.5, 14.0),
            dest_zone=_zone('court', 'far', 'opponent', 6),
            boundary_margin=4.0,
            floor_contact={
                't': 11.0,
                'court_xy_m': [4.5, 14.0],
                'sigma_xy_m': [0.1, 0.1],
                'extrapolated': False,
            },
        )
    ]
    c_kill_doc = _contacts_doc(c_kill)
    ev_kill = phase3.build_rally_event(
        c_kill_doc, _traj_doc(s_kill, c_kill_doc), rules, own_side='near'
    )
    assert ev_kill['touches'][0]['action'] == 'S'
    assert ev_kill['touches'][0]['grade'] == '#' and ev_kill['touches'][0]['rule'] == 'SRV-1'
    assert ev_kill['outcome']['result'] == 'won' and ev_kill['outcome']['cause'] is None

    # AT-2 + OUT-2: own attack out
    landing_out = {
        'kind': 'floor',
        'source': 'human',
        't': 13.0,
        'court_xy_m': [4.5, 19.5],
        'zone': _zone('out', 'far', 'opponent', None, 'long'),
        'boundary_margin_m': -1.5,
        'near_line': False,
        'flagged': False,
        'model_hint': None,
    }
    entry_a = {'action': 'A', 'team': 'own', 'id': 3}
    g_at2 = phase3.grade_attack(entry_a, 0, [entry_a], landing_out, rules)
    assert g_at2['grade'] == '-' and g_at2['rule'] == 'AT-2'
    out2 = phase3.infer_outcome(
        [entry_a], [{'action': 'A', 'grade': '-', 'rule': 'AT-2'}], landing_out, rules
    )
    assert out2['result'] == 'lost' and out2['rule'] == 'OUT-2'

    # AT-5: block touch out (kill_flagged vs rival_error_flagged)
    opp_blk = {'action': 'B', 'team': 'opponent', 'id': 4}
    g_at5_kill = phase3.grade_attack(entry_a, 0, [entry_a, opp_blk], landing_out, rules)
    assert (
        g_at5_kill['grade'] == '#'
        and g_at5_kill['rule'] == 'AT-5'
        and 'block_touch_out' in g_at5_kill['flags']
    )
    out_at5 = phase3.infer_outcome(
        [entry_a, opp_blk], [{'action': 'A', 'grade': '#', 'rule': 'AT-5'}], landing_out, rules
    )
    assert out_at5['result'] == 'won' and out_at5['cause'] is None and out_at5['rule'] == 'AT-5'

    rules_re = _rules(attack={'block_touch_out': 'rival_error_flagged'})
    g_at5_re = phase3.grade_attack(entry_a, 0, [entry_a, opp_blk], landing_out, rules_re)
    assert g_at5_re['grade'] == '+' and g_at5_re['rule'] == 'AT-5'

    # AT-3: blocked back onto our floor
    landing_own = {
        'kind': 'floor',
        'source': 'human',
        't': 13.0,
        'court_xy_m': [4.5, 5.0],
        'zone': _zone('court', 'near', 'own', 6),
        'boundary_margin_m': 4.0,
        'near_line': False,
        'flagged': False,
        'model_hint': None,
    }
    g_at3 = phase3.grade_attack(entry_a, 0, [entry_a, opp_blk], landing_own, rules)
    assert g_at3['grade'] == '-' and g_at3['rule'] == 'AT-3'

    # AT-4: opponent keeps ball in play (A+ vs A!)
    opp_dig_poor = {
        'action': 'D',
        'team': 'opponent',
        'id': 4,
        'side': 'far',
        'segment': _make_seg(4, 12.0, 13.2, dest_xy=(8.5, 16.0)),
    }
    opp_set = {'action': 'E', 'team': 'opponent', 'id': 5, 'side': 'far'}
    g_at4_plus = phase3.grade_attack(
        entry_a, 0, [entry_a, opp_dig_poor, opp_set], landing_own, rules
    )
    assert g_at4_plus['grade'] == '+' and g_at4_plus['rule'] == 'AT-4'

    # SRV-2 (fault in net) & SRV-3 (in play)
    landing_net = {
        'kind': 'net',
        'source': 'human',
        't': 11.0,
        'court_xy_m': None,
        'zone': _zone('net', None, None, None),
        'boundary_margin_m': None,
        'near_line': False,
        'flagged': False,
        'model_hint': None,
    }
    g_srv2 = phase3.grade_serve(
        {'action': 'S', 'team': 'own', 'id': 1}, 0, [{'action': 'S'}], landing_net, rules
    )
    assert g_srv2['grade'] == '-' and g_srv2['rule'] == 'SRV-2'
    g_srv3 = phase3.grade_serve(
        {'action': 'S', 'team': 'own', 'id': 1},
        0,
        [{'action': 'S'}, opp_dig_poor, opp_set],
        landing_net,
        rules,
    )
    assert g_srv3['grade'] == '+' and g_srv3['rule'] == 'SRV-3'

    # BLK-1, BLK-2, BLK-3
    landing_opp = {
        'kind': 'floor',
        'source': 'human',
        't': 13.0,
        'court_xy_m': [4.5, 13.0],
        'zone': _zone('court', 'far', 'opponent', 6),
        'boundary_margin_m': 4.0,
        'near_line': False,
        'flagged': False,
        'model_hint': None,
    }
    b_entry = {'action': 'B', 'team': 'own', 'id': 5}
    assert phase3.grade_block(b_entry, 0, [b_entry], landing_opp, rules)['rule'] == 'BLK-1'
    assert (
        phase3.grade_block(b_entry, 0, [b_entry, {'team': 'own'}], landing_opp, rules)['rule']
        == 'BLK-2'
    )
    g_blk3 = phase3.grade_block(b_entry, 0, [b_entry], landing_own, rules)
    assert g_blk3['rule'] == 'BLK-3' and 'ambiguous_block' in g_blk3['flags']

    # SET-1 & SET-2 (always low confidence)
    assert (
        phase3.grade_set(
            {'net_distance_m': 1.0, 'apex_height_m': 3.5}, _make_seg(1, 10, 11), None, rules
        )['rule']
        == 'SET-1'
    )
    g_set2 = phase3.grade_set(
        {'net_distance_m': 1.0, 'apex_height_m': 3.5}, _make_seg(1, 10, 11), {'team': 'own'}, rules
    )
    assert g_set2['rule'] == 'SET-2' and g_set2['grade'] == '#' and g_set2['grade_confidence'] < 0.6

    # OUT-4 (@won:re) and OUT-5 (@won:se touchless)
    out4 = phase3.infer_outcome(
        [{'team': 'opponent', 'action': 'A'}],
        [{'action': 'D', 'grade': '+'}],
        landing_out,
        rules,
    )
    assert out4['result'] == 'won' and out4['cause'] == 're' and out4['rule'] == 'OUT-4'
    out5 = phase3.infer_outcome([{'team': 'opponent', 'action': 'S'}], [], landing_net, rules)
    assert out5['result'] == 'won' and out5['cause'] == 'se' and out5['rule'] == 'OUT-5'


def test_human_first_landing_never_falls_back_on_non_floor():
    model_seg = _make_seg(
        1,
        10.0,
        11.0,
        dest_kind='floor',
        dest_xy=(4.5, 14.0),
        dest_zone=_zone('court', 'far', 'opponent', 6),
        boundary_margin=4.0,
        floor_contact={
            't': 11.0,
            'court_xy_m': [4.5, 14.0],
            'sigma_xy_m': [0.2, 0.2],
            'extrapolated': False,
        },
        needs_review=False,
    )
    for kind in ('net', 'not_visible', 'none'):
        res = phase3.resolve_rally_landing(
            [model_seg], 'near', human_landing={'source': 'human', 'kind': kind, 't': 11.1}
        )
        assert res['source'] == 'human'
        assert res['kind'] == kind
        assert res['court_xy_m'] is None

    # Flagged model floor_contact is NOT trusted as a verified landing.
    flagged_seg = {**model_seg, 'needs_review': True, 'review_reasons': ['extrapolated_landing']}
    res_flag = phase3.resolve_rally_landing([flagged_seg], 'near', human_landing=None)
    assert res_flag['source'] == 'none'
    assert res_flag['kind'] == 'unknown'
    assert res_flag['flagged'] is True
    assert res_flag['model_hint'] is not None


def test_grade_the_touch_not_the_scoreboard_and_invariants():
    rules = _rules()
    c_doc = _contacts_doc(
        [
            _make_contact(1, 10.0, 'opponent'),
            _make_contact(2, 11.4, 'own', '2'),
            _make_contact(3, 12.6, 'own', '12'),
            _make_contact(4, 13.7, 'own', '7'),
        ]
    )
    t_doc = _traj_doc(
        [
            _make_seg(
                1,
                10.0,
                11.4,
                origin_xy=(4.5, 18.5),
                net_crossing={
                    't': 10.7,
                    'x_m': 4.5,
                    'height_above_tape_m': 0.5,
                    'between_antennae': True,
                },
            ),
            _make_seg(2, 11.4, 12.6, origin_xy=(4.5, 2.0), dest_xy=(6.0, 8.0), apex_h=4.0),
            _make_seg(3, 12.6, 13.7, origin_xy=(6.0, 8.0), dest_xy=(1.5, 8.5), apex_h=3.8),
            _make_seg(4, 13.7, 14.5, origin_xy=(1.5, 8.5), dest_kind='unknown', dest_xy=None),
        ],
        c_doc,
    )
    won = phase3.build_rally_event(
        c_doc,
        t_doc,
        rules,
        own_side='near',
        human_landing={'source': 'human', 'kind': 'floor', 't': 14.5, 'court_xy_m': [4.5, 14.0]},
    )
    lost = phase3.build_rally_event(
        c_doc,
        t_doc,
        rules,
        own_side='near',
        human_landing={'source': 'human', 'kind': 'floor', 't': 14.5, 'court_xy_m': [4.5, 20.0]},
    )
    assert won['outcome']['result'] == 'won'
    assert lost['outcome']['result'] == 'lost'
    # Earlier pass & set grades depend on their own geometry, NOT the scoreboard outcome.
    assert won['touches'][0]['grade'] == lost['touches'][0]['grade'] == '#'
    assert won['touches'][1]['grade'] == lost['touches'][1]['grade']

    # Hard invariant: @won:re never carries '#' on final own touch.
    touches = [{'action': 'D', 'grade': '#', 'grade_confidence': 0.8, 'flags': []}]
    outcome = {'result': 'won', 'cause': 're', 'confidence': 0.8}
    fixed_t, fixed_o = phase3._enforce_invariants(touches, outcome, [])
    assert fixed_t[-1]['grade'] != '#'
    assert phase3._check_invariants(fixed_t, fixed_o) == []


def test_timestamp_formatting_and_rally_segmentation():
    rules = _rules()
    assert phase3.format_log_time(400.0) == '400'
    assert phase3.format_log_time(39.6) == '39.6'
    # 4-decimal raw prev_end rounds before clamping so t_start never dips below prev_end.
    t0, t1 = phase3.compute_rally_window([{'t': 10.2}], None, rules, prev_end=10.04, t_offset_s=0.0)
    assert t0 == 10.0 and t1 >= t0
    t0b, _ = phase3.compute_rally_window([{'t': 0.1}], None, rules, prev_end=None, t_offset_s=0.0)
    assert t0b == 0.0

    # Segmentation splits on > dead_gap_s
    cs = [
        _make_contact(1, 10.0, 'own', '2'),
        _make_contact(2, 11.0, 'opponent'),
        _make_contact(3, 25.0, 'opponent'),
    ]
    groups = phase3.segment_rallies(cs, [], rules)
    assert len(groups) == 2 and len(groups[0]) == 2 and len(groups[1]) == 1


def test_export_log_gate_roundtrip_team_token_and_path_guard(tmp_path):
    teams_dir = _write_demo_team(tmp_path)
    rules = _rules()
    c_doc = _contacts_doc(
        [
            _make_contact(1, 10.0, 'opponent'),
            _make_contact(2, 11.4, 'own', '2', id_conf=0.92),
            _make_contact(
                3,
                12.6,
                'own',
                '12',
                id_conf=0.35,
                candidates=[{'jersey': '12', 'score': 0.35}, {'jersey': '2', 'score': 0.25}],
            ),
            _make_contact(4, 13.7, 'own', '7', id_conf=0.88),
        ]
    )
    t_doc = _traj_doc(
        [
            _make_seg(
                1,
                10.0,
                11.4,
                origin_xy=(4.5, 18.5),
                dest_cid=2,
                net_crossing={
                    't': 10.7,
                    'x_m': 4.5,
                    'height_above_tape_m': 0.5,
                    'between_antennae': True,
                },
            ),
            _make_seg(
                2, 11.4, 12.6, origin_xy=(4.5, 2.0), dest_cid=3, dest_xy=(6.0, 8.0), apex_h=4.0
            ),
            _make_seg(
                3, 12.6, 13.7, origin_xy=(6.0, 8.0), dest_cid=4, dest_xy=(1.5, 8.5), apex_h=3.8
            ),
            _make_seg(
                4,
                13.7,
                14.5,
                origin_xy=(1.5, 8.5),
                dest_kind='floor',
                dest_xy=(4.5, 14.0),
                dest_zone=_zone('court', 'far', 'opponent', 6),
                boundary_margin=4.0,
                floor_contact={
                    't': 14.5,
                    'court_xy_m': [4.5, 14.0],
                    'sigma_xy_m': [0.1, 0.1],
                    'extrapolated': False,
                },
            ),
        ],
        c_doc,
    )
    ev1 = phase3.build_events_doc(c_doc, t_doc, rules, own_side='near', rally_index=1)
    # Add a touchless @won:se rally in the same doc
    ev1['rallies'].append(
        phase3.build_rally_event(
            _contacts_doc([_make_contact(5, 30.0, 'opponent')]),
            _traj_doc(
                [
                    _make_seg(
                        5, 30.0, 31.0, dest_kind='net', dest_zone=_zone('net', None, None, None)
                    )
                ],
                _contacts_doc([_make_contact(5, 30.0, 'opponent')]),
            ),
            rules,
            own_side='near',
            rally_index=2,
            prev_end=ev1['rallies'][0]['t_end'],
        )
    )
    manifest = {
        'date': '2026-10-13',
        'sets': [
            {
                'index': 1,
                'start_score': '0-0',
                'final_score': '2-0',
                'youtube_url': 'https://youtu.be/Ny45qEbqMgI',
            }
        ],
    }

    # Protected directory refusal
    with pytest.raises(ValueError, match='protected directory'):
        phase3.export_log([ev1], teams_dir / 'demo' / 'cup', rules=rules, teams_dir=teams_dir)

    out_dir = tmp_path / 'out'
    res = phase3.export_log([ev1], out_dir, rules=rules, manifest=manifest, teams_dir=teams_dir)
    draft_text = res['draft_path'].read_text(encoding='utf-8')
    assert '2R#' in draft_text
    assert ' E#' in draft_text  # bare team token for id_conf 0.35 < 0.5
    assert '@won:se' in draft_text
    assert res['review']['summary']['rallies'] == 2
    assert res['review']['reconciliation'][0]['ok'] is True
    assert validate_file(res['draft_path'], {'2', '5', '7', '8', '11', '12', '13'}) == []
    parsed = parse_log(draft_text)
    assert len(parsed['rallies']) == 2

    # Determinism check
    out_dir2 = tmp_path / 'out2'
    res2 = phase3.export_log([ev1], out_dir2, rules=rules, manifest=manifest, teams_dir=teams_dir)
    assert res2['draft_path'].read_text(encoding='utf-8') == draft_text
    assert res2['review_path'].read_text(encoding='utf-8') == res['review_path'].read_text(
        encoding='utf-8'
    )


def test_compare_rallies_phase3_and_cli_round_trip(tmp_path):
    teams_dir = _write_demo_team(tmp_path)
    work_dir = tmp_path / 'work'
    rallies_dir = work_dir / 'demo' / 'cup' / '01_alpha' / 'rallies'
    rallies_dir.mkdir(parents=True)

    c_doc = _contacts_doc(
        [
            _make_contact(1, 10.0, 'opponent'),
            _make_contact(2, 11.4, 'own', '2', id_conf=0.92),
            _make_contact(3, 12.6, 'own', '12', id_conf=0.35),
            _make_contact(4, 13.7, 'own', '7', id_conf=0.9),
        ]
    )
    t_doc = _traj_doc(
        [
            _make_seg(
                1,
                10.0,
                11.4,
                origin_xy=(4.5, 18.5),
                dest_cid=2,
                net_crossing={
                    't': 10.7,
                    'x_m': 4.5,
                    'height_above_tape_m': 0.5,
                    'between_antennae': True,
                },
            ),
            _make_seg(
                2, 11.4, 12.6, origin_xy=(4.5, 2.0), dest_cid=3, dest_xy=(6.0, 8.0), apex_h=4.0
            ),
            _make_seg(
                3, 12.6, 13.7, origin_xy=(6.0, 8.0), dest_cid=4, dest_xy=(1.5, 8.5), apex_h=3.8
            ),
            _make_seg(
                4,
                13.7,
                14.5,
                origin_xy=(1.5, 8.5),
                dest_kind='floor',
                dest_xy=(4.5, 14.0),
                dest_zone=_zone('court', 'far', 'opponent', 6),
                boundary_margin=4.0,
                floor_contact={
                    't': 14.5,
                    'court_xy_m': [4.5, 14.0],
                    'sigma_xy_m': [0.1, 0.1],
                    'extrapolated': False,
                },
            ),
        ],
        c_doc,
    )
    write_json(rallies_dir / 's1-r1.contacts.json', c_doc)
    write_json(rallies_dir / 's1-r1.trajectories.json', t_doc)

    sample = {
        'dataset': 'demo/cup',
        'phase': 3,
        'purpose': 'check',
        'seed': 31,
        'rallies': [
            {
                'rally_id': '01_alpha:s1-r1',
                'match_file': '01_alpha',
                'set': 1,
                'rally': 1,
                'start': 9.5,
                'end': 15.5,
                'human_tokens': ['2R+', '12E+', '7A#'],
                'outcome': {'result': 'won', 'cause': None},
                'own_side': 'near',
                'run_window': [9.0, 16.0],
            }
        ],
    }
    sample_path = tmp_path / 'phase3-check.json'
    write_json(sample_path, sample)

    assert (
        cli.main(
            [
                'events',
                '--sample',
                str(sample_path),
                '--work-dir',
                str(work_dir),
                '--teams-dir',
                str(teams_dir),
            ]
        )
        == 0
    )
    ev_path = rallies_dir / 's1-r1.events.json'
    assert ev_path.is_file()
    assert cli.main(['validate-events', str(ev_path), '--teams-dir', str(teams_dir)]) == 0
    assert (
        cli.main(
            [
                'export-log',
                '--sample',
                str(sample_path),
                '--work-dir',
                str(work_dir),
                '--teams-dir',
                str(teams_dir),
            ]
        )
        == 0
    )
    assert (tmp_path / 'phase3-check.mini.draft.txt').is_file()
    assert (tmp_path / 'phase3-check.review.json').is_file()

    sheet, rows, issues = compare_sample(sample, work_dir=str(work_dir), teams_dir=str(teams_dir))
    assert not any(sev == ERROR for sev, _, _ in issues)
    assert '01_alpha:s1-r1' in sheet
    assert 'draft :' in sheet and 'diff  :' in sheet
    csv_rows = list(csv.DictReader(io.StringIO(review_csv(rows))))
    assert tuple(csv_rows[0].keys()) == REVIEW_COLUMNS
    assert any(r['item'] == 'touch1_grade' and r['phase'] == '3' for r in csv_rows)
    assert any(r['item'] == 'outcome' and r['auto'] == 'match' for r in csv_rows)


def test_events_match_resolved_export_and_eval_log_cli(tmp_path):
    from video_ai import cli

    teams_dir = _write_demo_team(tmp_path)
    log_path = teams_dir / 'demo' / 'cup' / 'matches' / '01_alpha.txt'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        '@set: 1-0\n@youtube: https://youtu.be/abcdefghijk\n2R# 12E+ 7A# @won @t:9.5-15.5\n',
        encoding='utf-8',
    )
    work_dir = tmp_path / 'work'
    rallies_dir = work_dir / 'demo' / 'cup' / '01_alpha' / 'rallies'
    rallies_dir.mkdir(parents=True)

    c_doc = _contacts_doc(
        [
            _make_contact(1, 10.0, 'opponent'),
            _make_contact(2, 11.4, 'own', '2', id_conf=0.92),
            _make_contact(3, 12.6, 'own', '12', id_conf=0.9),
            _make_contact(4, 13.7, 'own', '7', id_conf=0.88),
        ]
    )
    c_doc['resolution'] = {'source': 'review', 'contacts_sha256': '0' * 64, 't_offset_s': 0.0}
    res_c_path = rallies_dir / 's1-r1.resolved.json'
    write_json(res_c_path, c_doc)
    t_doc = _traj_doc(
        [
            _make_seg(
                1,
                10.0,
                11.4,
                origin_xy=(4.5, 18.5),
                dest_cid=2,
                net_crossing={
                    't': 10.7,
                    'x_m': 4.5,
                    'height_above_tape_m': 0.5,
                    'between_antennae': True,
                },
            ),
            _make_seg(
                2, 11.4, 12.6, origin_xy=(4.5, 2.0), dest_cid=3, dest_xy=(6.0, 8.0), apex_h=4.0
            ),
            _make_seg(
                3, 12.6, 13.7, origin_xy=(6.0, 8.0), dest_cid=4, dest_xy=(1.5, 8.5), apex_h=3.8
            ),
            _make_seg(
                4,
                13.7,
                14.5,
                origin_xy=(1.5, 8.5),
                dest_kind='floor',
                dest_xy=(4.5, 14.0),
                dest_zone=_zone('court', 'far', 'opponent', 6),
                boundary_margin=4.0,
                floor_contact={
                    't': 14.5,
                    'court_xy_m': [4.5, 14.0],
                    'sigma_xy_m': [0.1, 0.1],
                    'extrapolated': False,
                },
            ),
        ],
        c_doc,
    )
    t_doc['inputs']['contacts_sha256'] = phase3.file_sha256(res_c_path)
    write_json(rallies_dir / 's1-r1.resolved.trajectories.json', t_doc)
    # Add a second resolved rally lacking trajectories -> skipped in full-match sweep.
    write_json(
        rallies_dir / 's1-r2.resolved.json', {**c_doc, 'rally': {'rally_id': '01_alpha:s1-r2'}}
    )

    assert (
        cli.main(
            [
                'events',
                '--dataset',
                'demo/cup',
                '--match',
                '01_alpha',
                '--resolved',
                '--work-dir',
                str(work_dir),
                '--teams-dir',
                str(teams_dir),
            ]
        )
        == 0
    )
    ev_path = rallies_dir / 's1-r1.resolved.events.json'
    assert ev_path.is_file()
    assert not (rallies_dir / 's1-r1.events.json').exists()
    assert read_json(ev_path)['inputs']['resolution_source'] == 'review'
    assert (
        cli.main(
            [
                'export-log',
                '--dataset',
                'demo/cup',
                '--match',
                '01_alpha',
                '--resolved',
                '--work-dir',
                str(work_dir),
                '--teams-dir',
                str(teams_dir),
            ]
        )
        == 0
    )
    draft_path = work_dir / 'demo' / 'cup' / '01_alpha' / '01_alpha.resolved.draft.txt'
    rev_path = work_dir / 'demo' / 'cup' / '01_alpha' / '01_alpha.resolved.review.json'
    assert draft_path.is_file() and rev_path.is_file()
    assert (
        cli.main(
            [
                'eval-log',
                '--dataset',
                'demo/cup',
                '--match',
                '01_alpha',
                '--resolved',
                '--work-dir',
                str(work_dir),
                '--teams-dir',
                str(teams_dir),
            ]
        )
        == 0
    )
