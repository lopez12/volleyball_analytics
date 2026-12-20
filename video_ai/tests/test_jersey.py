"""Jersey reader scoring: color bounds and closed-set CTC scores (no model; the crop-padding
test needs numpy and OpenCV and is skipped without them)."""

import math

import pytest

from video_ai.common import LETTERS, normalize_name
from video_ai.jersey import (
    MIN_CROP_WIDTH,
    best_path,
    color_ranges,
    ctc_log_likelihood,
    ctc_prefix_log_likelihoods,
    fit_crop,
    hsv_target,
    name_scores,
    other_score,
    read_reads,
    roster_scores,
    substring_distance,
    write_reads,
)

ROSTER = ['2', '5', '7', '11', '13', '22']
NAMES = {'2': 'SARI', '13': 'SAYU', '22': 'VALENCIA'}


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


def _letters(*rows):
    """Probability columns over ``[blank, 'A'..'Z']``: a string spells one 0.9 column per
    letter (``-`` is a blank column); a ``{symbol: p}`` dict sets one column."""
    columns = []
    for row in rows:
        for spec in [row] if isinstance(row, dict) else [{c: 0.9} for c in row]:
            rest = (1.0 - sum(spec.values())) / (27 - len(spec))
            probs = [rest] * 27
            for symbol, p in spec.items():
                probs[0 if symbol == '-' else LETTERS.index(symbol) + 1] = p
            columns.append(probs)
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


def test_one_prefix_pass_matches_the_forward_algorithm_for_every_prefix():
    probs = _letters({'S': 0.6, 'A': 0.3}, {'A': 0.5, '-': 0.4}, {'Y': 0.7}, {'-': 0.5, 'U': 0.4})
    label = [LETTERS.index(c) + 1 for c in 'SAYU']
    log_probs = [[math.log(p) for p in row] for row in probs]
    expected = [ctc_log_likelihood(log_probs, label[:k]) for k in range(len(label) + 1)]
    assert ctc_prefix_log_likelihoods(probs, label) == pytest.approx(expected)


def test_a_name_with_one_end_hidden_scores_through_its_suffix():
    scores, empty = name_scores(_letters('-AYU-'), NAMES)
    full, partial = scores['13']
    assert partial > full + 3
    assert partial > max(max(scores['2']), max(scores['22'])) + 3
    assert empty < partial - 10
    scores, _ = name_scores(_letters('VALEN-'), NAMES)
    assert scores['22'][1] > max(max(scores['2']), max(scores['13'])) + 3


def test_a_blank_band_scores_as_empty_and_short_names_have_no_partials():
    scores, empty = name_scores(_letters('----'), NAMES)
    assert empty > max(max(pair) for pair in scores.values()) + 5
    scores, _ = name_scores(_letters('GIO'), {'7': 'GIO'})
    assert scores['7'][1] == float('-inf') and scores['7'][0] > math.log(0.5)


def test_best_path_collapses_repeats_and_drops_blanks():
    text, logp = best_path(_letters('SS-A'), LETTERS)
    assert text == 'SA' and logp == pytest.approx(4 * math.log(0.9))


@pytest.mark.parametrize(
    ('text', 'name', 'distance'),
    [('AYU', 'SAYU', 0), ('LEN', 'VALENCIA', 0), ('SAYE', 'SAYU', 1), ('GIO', 'SALCEDO', 2)],
)
def test_substring_distance(text, name, distance):
    assert substring_distance(text, name) == distance


def test_shirt_names_are_compared_without_accents_or_spaces():
    assert normalize_name('Chacón ') == 'CHACON'
    assert normalize_name('de la O') == 'DELAO'


def test_a_narrow_crop_is_padded_with_its_median_color_not_stretched():
    np = pytest.importorskip('numpy')
    cv2 = pytest.importorskip('cv2')
    crop = np.full((40, 10, 3), (200, 100, 50), dtype=np.uint8)
    crop[:, 4:6] = 0  # a thin dark stroke
    x = fit_crop(crop, 48)
    # 10 px wide at 40 px high -> 12 px at 48 px, padded to 24 px: 6 columns on each side.
    assert x.shape == (48, MIN_CROP_WIDTH, 3)
    assert (x[:, :6] == (200, 100, 50)).all() and (x[:, -6:] == (200, 100, 50)).all()
    assert (x[:, 6:18] == cv2.resize(crop, (12, 48))).all()
    # Wide enough crops are only scaled.
    assert fit_crop(np.zeros((40, 40, 3), dtype=np.uint8), 48).shape == (48, 48, 3)


def test_write_reads_is_atomic(tmp_path):
    path = tmp_path / 'rallies' / 's1-r5.reads.json.gz'
    doc = {'schema_version': 1, 'reads': [{'f': 1, 'jersey': '13'}]}
    write_reads(path, doc)
    assert read_reads(path) == doc

    with pytest.raises(TypeError):
        write_reads(path, {'reads': [object()]})
    assert read_reads(path) == doc
    assert [p.name for p in path.parent.iterdir()] == [path.name]
