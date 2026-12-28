"""Unit tests for video_ai/eval_phase3.py (#74 Part J)."""

import pytest

from analytics import calculate_efficiency, calculate_rating, parse_log
from video_ai.eval_phase3 import (
    align_rallies_by_iou,
    align_touch_tokens,
    evaluate_phase3_log,
    format_phase3_eval,
    split_role,
    weighted_cohen_kappa,
    window_iou,
)

POSITIONS = {
    '2': 'Sari',
    '5': 'Medina',
    '7': 'Gio',
    '8': 'Gis',
    '11': 'Chacon',
    '12': 'Salcedo',
    '13': 'Sayu',
    '22': 'Valencia',
}


def test_window_iou_and_monotone_alignment():
    assert window_iou((10.0, 20.0), (10.0, 20.0)) == pytest.approx(1.0)
    assert window_iou((10.0, 20.0), (12.0, 22.0)) == pytest.approx(8.0 / 12.0)
    assert window_iou((10.0, 12.0), (15.0, 17.0)) == 0.0
    # Zero-duration point windows match within 0.5 s.
    assert window_iou((15.0, 15.0), (15.3, 15.3)) == 1.0
    assert window_iou((15.0, 15.0), (16.0, 16.0)) == 0.0

    human = [
        {'start': 10.0, 'end': 14.0},
        {'start': 20.0, 'end': 24.0},
        {'start': 30.0, 'end': 30.0},
    ]
    draft = [
        {'start': 10.2, 'end': 13.8},  # IoU = 3.6/4.0 = 0.90
        {'start': 16.0, 'end': 18.0},  # extra (no overlap)
        {'start': 30.2, 'end': 30.2},  # matches point window
    ]
    pairs, un_h, un_d = align_rallies_by_iou(human, draft)
    assert [(p[0], p[1]) for p in pairs] == [(0, 0), (2, 2)]
    assert un_h == [1]
    assert un_d == [1]


def test_align_touch_tokens_handles_missed_touch_without_shift():
    pairs, missed_h, extra_d = align_touch_tokens(
        ['7R+', '12E#', '2A#'],
        ['7R+', '2A#'],
    )
    assert pairs == [(0, 0), (2, 1)]
    assert missed_h == [1]
    assert extra_d == []


def test_weighted_cohen_kappa_exact_values():
    assert weighted_cohen_kappa([]) is None
    # Single-category degenerate case -> None.
    assert weighted_cohen_kappa([('#', '#'), ('#', '#')]) is None
    # Perfect agreement across multiple categories -> 1.0.
    assert weighted_cohen_kappa([('#', '#'), ('+', '+'), ('!', '!'), ('-', '-')]) == 1.0
    # Independent 50/50 predictions over # and - -> expected == observed -> 0.0.
    assert weighted_cohen_kappa([('#', '#'), ('#', '-'), ('-', '#'), ('-', '-')]) == 0.0
    # Hand-computed: 4 pairs (#,#), (#,+), (+,+), (-,-) over k=4 (linear w = |i-j|/3).
    # obs = (1/4)*(1/3) = 1/12; row=[2,1,0,1]/4, col=[1,2,0,1]/4
    # exp = (1*2*2 + 1*1*1 + 2*1*3 + 1*2*1 + 1*3*1 + 2*2*1) / (16*3) = 20/48 = 5/12
    # kappa = 1 - (1/12) / (5/12) = 0.8
    assert weighted_cohen_kappa([('#', '#'), ('#', '+'), ('+', '+'), ('-', '-')]) == pytest.approx(
        0.8, abs=1e-4
    )


def test_evaluate_phase3_log_metrics_confusion_flagging_and_engine_deltas():
    human_log = '\n'.join(
        [
            '@set: 3-1',
            '@youtube: https://youtu.be/abcdefghijk',
            '7R+ 12E# 2A# @won @t:10-14',
            '8S- @lost @t:20-21',
            '5R! @won:re @t:30-32',
            '@won:se @t:40-41',
        ]
    )
    draft_log = '\n'.join(
        [
            '@set: 3-1',
            '@youtube: https://youtu.be/abcdefghijk',
            '7R# E+ 2A+ @won @t:10-14',  # action match, grade +/-1 (1 exact), 1 team token abstain
            '8S- @lost @t:20-21',  # exact match
            '5A- @lost @t:30-32',  # action + outcome disagreement (flagged in review_doc)
            '@won:se @t:40-41',  # exact touchless @won:se
        ]
    )
    review_doc = {
        'rules_version': 'grading_rules.v1',
        'rules_sha': 'deadbeef1234',
        'items': [
            {
                'set_index': 1,
                'rally_index': 3,
                't_start': 30.0,
                't_end': 32.0,
                'reasons': ['ambiguous_outcome'],
            }
        ],
    }
    report = evaluate_phase3_log(
        human_log,
        draft_log,
        POSITIONS,
        dataset='demo/cup',
        match_file='01_atlas_a',
        review_doc=review_doc,
    )
    assert report['split_role'] == 'development'
    assert report['rallies']['aligned'] == 4
    assert report['rallies']['f1'] == 1.0

    out = report['agreement']['outcome']
    assert out['hits'] == 3 and out['total'] == 4
    assert out['confusion']['@won']['@won'] == 1
    assert out['confusion']['@lost']['@lost'] == 1
    assert out['confusion']['@won:re']['@lost'] == 1
    assert out['confusion']['@won:se']['@won:se'] == 1

    act = report['agreement']['action']
    assert act['hits'] == 4 and act['total'] == 5

    jer = report['agreement']['jersey']
    assert jer['total'] == 5
    assert jer['abstained'] == 1
    assert jer['committed'] == 4 and jer['hits'] == 4
    assert jer['committed_accuracy'] == 1.0

    grd = report['agreement']['grade']
    assert grd['total'] == 4
    assert grd['exact_hits'] == 1
    assert grd['within_one_hits'] == 4

    flg = report['agreement']['flagging']
    assert flg['available'] is True
    assert flg['disagreements'] == 1 and flg['flagged'] == 1 and flg['recall'] == 1.0

    # Engine deltas match analytics.py directly.
    h_parsed = parse_log(human_log, positions=POSITIONS)
    d_parsed = parse_log(draft_log, positions=POSITIONS)
    assert report['engine_deltas']['aligned_human']['team_rating'] == calculate_rating(
        h_parsed['team']
    )
    assert report['engine_deltas']['aligned_draft']['team_rating'] == calculate_rating(
        d_parsed['team']
    )
    assert report['engine_deltas']['aligned_human']['attack_efficiency'] == pytest.approx(
        calculate_efficiency(h_parsed['team'])['attack_eff'], abs=1e-4
    )
    text = format_phase3_eval(report)
    assert 'agreement (not accuracy):' in text
    assert 'engine deltas (aligned):' in text


def test_split_guardrail_blocks_held_out_match():
    assert split_role('07_omega') == 'held_out'
    assert split_role('03_arcano') == 'development'
    with pytest.raises(ValueError, match='held-out'):
        evaluate_phase3_log(
            '@set: 1-0\n7A# @won @t:1-2\n',
            '@set: 1-0\n7A# @won @t:1-2\n',
            POSITIONS,
            match_file='07_omega',
        )
    ok = evaluate_phase3_log(
        '@set: 1-0\n7A# @won @t:1-2\n',
        '@set: 1-0\n7A# @won @t:1-2\n',
        POSITIONS,
        match_file='07_omega',
        allow_held_out=True,
    )
    assert ok['split_role'] == 'held_out'
