"""Jersey reader scoring: color bounds and closed-set CTC scores (no model, no OpenCV)."""

import math

import pytest

from video_ai.jersey import (
    color_ranges,
    ctc_log_likelihood,
    hsv_target,
    other_score,
    roster_scores,
)

ROSTER = ['2', '5', '7', '11', '13', '22']


def _columns(*rows):
    """Log-probability columns over ``[blank, '0'..'9']`` from ``{symbol: p}`` rows."""
    columns = []
    for row in rows:
        rest = (1.0 - sum(row.values())) / (11 - len(row))
        index = {('-' if k == 0 else str(k - 1)): k for k in range(11)}
        probs = [rest] * 11
        for symbol, p in row.items():
            probs[index[symbol]] = p
        columns.append([math.log(p) for p in probs])
    return columns


def test_measured_gold_number_color_is_hue_31_and_skin_is_outside_its_band():
    hue, saturation, _ = hsv_target('#bcbe64')
    assert hue == 31 and saturation > 60
    ((low, high),) = color_ranges('#bcbe64')
    assert low[0] == 25 and high[0] == 37
    assert not low[0] <= 18 <= high[0]


def test_red_numbers_wrap_around_hue_zero_and_white_numbers_match_on_saturation():
    assert len(color_ranges('#e01010')) == 2
    ((low, high),) = color_ranges('#f0f0f0')
    assert high[1] == 60 and low[2] >= 140


def test_ctc_needs_a_blank_between_repeated_digits():
    one_one = _columns({'1': 0.9}, {'1': 0.9})
    assert ctc_log_likelihood(one_one, [2, 2]) == float('-inf')
    assert ctc_log_likelihood(one_one, [2]) > math.log(0.8)


def test_ctc_single_column_is_the_symbol_probability():
    column = _columns({'7': 0.6})
    assert ctc_log_likelihood(column, [8]) == pytest.approx(math.log(0.6))


def test_roster_scores_prefer_the_number_the_crop_shows():
    thirteen = _columns({'1': 0.9}, {'-': 0.9}, {'3': 0.9})
    scores = roster_scores(thirteen, ROSTER)
    assert max(scores, key=scores.get) == '13'
    assert scores['13'] - scores['11'] > 3


def test_one_digit_numbers_also_score_their_leading_zero_form():
    zero_two = _columns({'0': 0.9}, {'-': 0.9}, {'2': 0.9})
    scores = roster_scores(zero_two, ROSTER)
    assert max(scores, key=scores.get) == '2'
    assert scores['2'] >= ctc_log_likelihood(zero_two, [1, 3])


@pytest.mark.parametrize(
    ('rows', 'is_other'),
    [
        (({'4': 0.9},), True),
        (({'3': 0.9}, {'7': 0.9}), True),
        (({'3': 0.9},), False),
        (({'1': 0.9}, {'-': 0.9}, {'3': 0.9}), False),
        (({'-': 0.9},), False),
    ],
)
def test_other_score_only_for_readings_outside_the_roster(rows, is_other):
    assert (other_score(_columns(*rows), ROSTER) is not None) is is_other
