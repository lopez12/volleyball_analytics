"""Tests for human landing labels and model-suggestion comparisons."""

import pytest

from video_ai.cli import main
from video_ai.common import ERROR, WARN, write_json
from video_ai.landings import (
    compare_landings,
    landing_for_rally,
    validate_landings,
    validate_landings_file,
)

HOMOGRAPHY = [[0.1, 0.0, 0.0], [0.0, 0.1, 0.0], [0.0, 0.0, 1.0]]


def _suggestions(landing=None):
    return {
        'kind': 'va-suggestions',
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': '01_alpha',
        'sets': [
            {
                'set_index': 1,
                'calibration_sha256': 'a' * 64,
                'floor_homography': HOMOGRAPHY,
                'rallies': [
                    {
                        'rally_index': 1,
                        'floor_homography': HOMOGRAPHY,
                        'landing_suggestion': landing,
                    }
                ],
            }
        ],
    }


def _landings(kind='floor', **overrides):
    entry = {
        'rally_index': 1,
        'kind': kind,
        't': 12.5 if kind == 'floor' else None,
        'image_px': [40.0, 50.0] if kind == 'floor' else None,
        'court_xy_m': None,
        'suggestion': None,
        'accepted': False,
        'note': '',
    }
    entry.update(overrides)
    return {
        'kind': 'va-landings',
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': '01_alpha',
        'sets': [
            {
                'set_index': 1,
                'image_size': [100, 100],
                'calibration_sha256': 'a' * 64,
                'landings': [entry],
            }
        ],
    }


def test_human_floor_click_is_reprojected_and_takes_priority():
    human = _landings()
    model = _suggestions({'t': 12.0, 'image_px': [45, 50], 'court_xy_m': [4.5, 5.0]})

    result = landing_for_rally(human, model, 1, 1)

    assert result['source'] == 'human'
    assert result['court_xy_m'] == [4.0, 5.0]
    assert result['image_px'] == [40.0, 50.0]


@pytest.mark.parametrize('kind', ['net', 'not_visible', 'none'])
def test_explicit_non_floor_label_does_not_fall_back_to_model(kind):
    result = landing_for_rally(
        _landings(kind),
        _suggestions({'t': 12.0, 'image_px': [45, 50], 'court_xy_m': [4.5, 5.0]}),
        1,
        1,
    )

    assert result['kind'] == kind
    assert result['source'] == 'human'


def test_unlabelled_rally_falls_back_to_model_suggestion():
    model_landing = {'t': 12.0, 'image_px': [45, 50], 'court_xy_m': [4.5, 5.0]}

    result = landing_for_rally(None, _suggestions(model_landing), 1, 1)

    assert result == {
        **model_landing,
        'kind': 'floor',
        'source': 'model',
        'accepted': False,
    }


def test_validator_warns_on_stale_calibration_and_reprojection_mismatch():
    doc = _landings(court_xy_m=[6.0, 5.0])
    suggestions = _suggestions()
    suggestions['sets'][0]['calibration_sha256'] = 'b' * 64

    issues = validate_landings(doc, suggestions)

    assert any(severity == WARN and 'calibration' in message for severity, _, message in issues)
    assert any(severity == WARN and 'reprojection' in message for severity, _, message in issues)


def test_validator_rejects_duplicate_rally_and_invalid_floor_coordinates():
    doc = _landings(image_px=[-1.0, 50.0], court_xy_m=[1.0])
    doc['sets'][0]['landings'].append(dict(doc['sets'][0]['landings'][0]))

    issues = validate_landings(doc, _suggestions())
    errors = [message for severity, _, message in issues if severity == ERROR]

    assert any('outside image_size' in message for message in errors)
    assert any(severity == ERROR and 'court_xy_m' in where for severity, where, _ in issues)
    assert any('duplicate rally' in message for message in errors)


def test_compare_landings_reports_point_error_and_tolerance_rates():
    doc = _landings(court_xy_m=[8.0, 9.0])
    model = _suggestions({'t': 12.0, 'image_px': [43, 54], 'court_xy_m': [4.3, 5.4]})

    summary = compare_landings(doc, model)

    assert summary['human_floor_labels'] == 1
    assert summary['compared'] == 1
    assert summary['mean_error_m'] == pytest.approx(0.5)
    assert summary['within_tolerance'] == {'0.5': 1, '1.0': 1}
    assert summary['within_tolerance_rate'] == {'0.5': 1.0, '1.0': 1.0}


@pytest.mark.parametrize('case', ['different_resolution', 'above_horizon'])
def test_unusable_projection_does_not_keep_stored_coordinates(case):
    doc = _landings(court_xy_m=[8.0, 9.0])
    model = _suggestions({'t': 12.0, 'image_px': [43, 54], 'court_xy_m': [4.3, 5.4]})
    model_set = model['sets'][0]
    if case == 'different_resolution':
        model_set['image_size'] = [200, 200]
        warning = 'skipping reprojection'
    else:
        model_set['rallies'][0]['floor_homography'] = [[1, 0, 0], [0, 0, 1], [0, 1, -60]]
        warning = 'visible floor'

    assert any(warning in message for _, _, message in validate_landings(doc, model))
    assert landing_for_rally(doc, model, 1, 1)['court_xy_m'] is None
    assert compare_landings(doc, model)['compared'] == 0


def test_accepted_suggestion_does_not_inflate_accuracy_and_non_floor_is_counted():
    suggestion = {'t': 12.5, 'image_px': [40.0, 50.0], 'court_xy_m': [4.0, 5.0]}
    doc = _landings(suggestion=suggestion, accepted=True)
    doc['sets'][0]['landings'].append(
        {'rally_index': 2, 'kind': 'net', 'image_px': None, 'court_xy_m': None}
    )
    model = _suggestions(suggestion)
    model['sets'][0]['rallies'].append({'rally_index': 2, 'landing_suggestion': suggestion})

    summary = compare_landings(doc, model)

    assert summary['accepted_rate'] == 1
    assert summary['compared'] == 0
    assert summary['false_positive_non_floor'] == 1
    doc['sets'][0]['landings'][0]['t'] = 12.6
    assert any(where.endswith('.accepted') for _, where, _ in validate_landings(doc, model))


def test_landing_commands_reject_unrelated_suggestions(tmp_path, capsys):
    landing_path = tmp_path / '01_alpha.landings.json'
    suggestions_path = tmp_path / '01_alpha.suggestions.json'
    write_json(landing_path, _landings())
    model = _suggestions({'t': 12.0, 'court_xy_m': [4.3, 5.4]})
    write_json(suggestions_path, model)
    args = [str(landing_path), '--suggestions', str(suggestions_path)]

    assert main(['compare-landings', *args]) == 0
    assert 'independently compared: 1' in capsys.readouterr().out

    model['match_file'] = '02_beta'
    write_json(suggestions_path, model)
    assert main(['validate-landings', *args]) == 1
    assert 'match_file does not match' in capsys.readouterr().out


def test_validate_landings_file_warns_over_size_budget(tmp_path):
    path = tmp_path / 'match.landings.json'
    doc = _landings()
    doc['sets'][0]['landings'][0]['note'] = 'x' * (100 * 1024)
    write_json(path, doc)

    _, issues = validate_landings_file(path)

    assert any(severity == WARN and '100 KB budget' in message for severity, _, message in issues)
