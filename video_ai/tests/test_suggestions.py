"""Unit tests for #77 v1 suggestions export and validation (stdlib only)."""

import pytest

from video_ai.camera import drift_record
from video_ai.common import ERROR, write_json
from video_ai.court import Court
from video_ai.manifest import default_manifest_path
from video_ai.suggestions import (
    export_suggestions,
    raw_file_sha256,
    validate_suggestions,
)


def _contacts_doc(dataset, match_file='01_alpha', set_index=1, rally_id='01_alpha:s1-r1'):
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match_file,
        'set_index': set_index,
        'video': {'file': 'set1.mp4', 'fps': 30.0, 'width': 1280, 'height': 720},
        'generator': {
            'name': 'video_ai.phase1',
            'version': '0.4.0',
            'config_sha': 'abc123',
            'models': {'contact': 'ravel-vb-013'},
        },
        'review_threshold': 0.6,
        'rally': {'rally_id': rally_id, 'run_window': [3.0, 20.0]},
        'contacts': [
            {
                'id': 1,
                't': 10.5,
                'frame': 315,
                'team': 'own',
                'jersey': '2',
                'confidence': 0.9,
                'contact_confidence': 0.92,
                'id_confidence': 0.9,
                'candidates': [{'jersey': '2', 'score': 0.9}],
                'track_id': 1,
                'source': 'model',
                'needs_review': False,
                'review_reasons': [],
            },
            {
                'id': 2,
                't': 11.4,
                'frame': 342,
                'team': 'opponent',
                'jersey': None,
                'confidence': 0.88,
                'contact_confidence': 0.88,
                'id_confidence': None,
                'track_id': 2,
                'source': 'model',
                'needs_review': False,
                'review_reasons': [],
            },
        ],
    }


def _calibration():
    return {
        'image_size': [1280, 720],
        't': 0.0,
        'points': [
            {'court': [0.0, 0.0], 'image': [-179.0, 593.0]},
            {'court': [9.0, 0.0], 'image': [1840.0, 737.0]},
            {'court': [0.0, 9.0], 'image': [411.0, 376.0]},
            {'court': [9.0, 9.0], 'image': [1092.0, 405.0]},
            {'court': [4.5, 6.0], 'image': [736.7, 428.8]},
        ],
    }


def _manifest(dataset, calibration):
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': '01_alpha',
        'date': '2026-01-10',
        'own_team': {'jersey_color': '#1f3a93', 'shirt_names': {'12': 'Fer'}},
        'opponent': {'name': 'Alpha', 'jersey_color': '#c0392b'},
        'sets': [
            {
                'index': 1,
                'video_file': 'set1.mp4',
                'youtube_url': 'https://youtu.be/AAAAAAAAAAA',
                't_offset_s': 0.0,
                'own_side_at_start': 'near',
                'side_changes': [],
                'start_lineup': {
                    '1': '12',
                    '2': '2',
                    '3': '13',
                    '4': '7',
                    '5': '8',
                    '6': '11',
                },
                'liberos': [],
                'final_score': '3-1',
                'court_calibration': calibration,
            }
        ],
    }


def test_export_suggestions_merges_corrections_and_records_raw_sha(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    c_path = rallies_dir / 's1-r1.contacts.json'
    write_json(c_path, _contacts_doc(dataset))
    raw_sha = raw_file_sha256(c_path)
    write_json(
        rallies_dir / 's1-r1.contacts.corrections.json',
        {'schema_version': 1, 'corrections': [{'id': 1, 'jersey': '7'}]},
    )

    doc = export_suggestions(
        dataset,
        '01_alpha',
        rallies_dir=rallies_dir,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    assert validate_suggestions(doc, teams_dir=teams_dir) == []
    rally = doc['sets'][0]['rallies'][0]
    corr_sha = raw_file_sha256(rallies_dir / 's1-r1.contacts.corrections.json')
    assert rally['contacts_sha256'] == raw_sha
    assert rally['corrections_sha256'] == corr_sha
    assert [c['jersey'] for c in rally['contacts']] == ['7']
    assert rally['contacts'][0]['source'] == 'human'
    assert [o['id'] for o in rally['opponent_contacts']] == [2]


def test_validate_suggestions_warns_on_mixed_config_sha_and_null_corrections(
    tmp_path, teams_dir, dataset
):
    rallies_dir = tmp_path / 'rallies'
    write_json(rallies_dir / 's1-r1.contacts.json', _contacts_doc(dataset))
    doc2 = _contacts_doc(dataset, rally_id='01_alpha:s1-r2')
    doc2['generator']['config_sha'] = 'def456'
    write_json(rallies_dir / 's1-r2.contacts.json', doc2)

    doc = export_suggestions(
        dataset,
        '01_alpha',
        rallies_dir=rallies_dir,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    assert doc['sets'][0]['rallies'][0]['corrections_sha256'] is None
    issues = validate_suggestions(doc, teams_dir=teams_dir)
    assert any(s == 'WARN' and 'multiple config_sha' in m for s, _, m in issues)


def test_export_suggestions_missing_files_raises(tmp_path, teams_dir, dataset):
    with pytest.raises(FileNotFoundError, match='no contacts.json'):
        export_suggestions(
            dataset,
            '01_alpha',
            rallies_dir=tmp_path / 'empty',
            teams_dir=teams_dir,
            manifests_dir=tmp_path / 'no_manifests',
        )


def test_validate_suggestions_rejects_forbidden_fields_and_bad_sha(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    write_json(rallies_dir / 's1-r1.contacts.json', _contacts_doc(dataset))
    doc = export_suggestions(
        dataset,
        '01_alpha',
        rallies_dir=rallies_dir,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    doc['sets'][0]['rallies'][0]['contacts'][0]['grade'] = '#'
    doc['sets'][0]['rallies'][0]['contacts_sha256'] = 'short'
    issues = validate_suggestions(doc, teams_dir=teams_dir)
    errors = [(w, m) for s, w, m in issues if s == ERROR]
    assert any('grade' in m for _, m in errors)
    assert any('contacts_sha256' in w for w, _ in errors)


def _trajectories(contacts_file, contacts_doc, floor, *, flagged=False, destination='floor'):
    unknown_zone = {'region': 'unknown', 'side': None, 'defending': None, 'number': None}
    segments = []
    for contact in contacts_doc['contacts']:
        segments.append(
            {
                'contact_id': contact['id'],
                't_start': contact['t'],
                't_end': 20,
                'origin': {'source': 'unknown', 'zone': unknown_zone},
                'destination': {'kind': 'unknown', 'zone': unknown_zone},
                'floor_contact': None,
                'confidence': 0.9,
                'review_reasons': [],
                'needs_review': False,
                'contact_check': {'after_floor_contact': False},
            }
        )
    segments[-1].update(
        floor_contact={'t': 18.0, 'court_xy_m': floor, 'extrapolated': False},
        needs_review=flagged,
        destination={
            'kind': destination,
            'court_xy_m': floor,
            'zone': (
                {'region': 'net', 'side': 'far', 'defending': 'opponent', 'number': None}
                if destination == 'net'
                else unknown_zone
            ),
        },
    )
    return {
        'schema_version': 1,
        'review_threshold': 0.6,
        'dataset': contacts_doc['dataset'],
        'match_file': contacts_doc['match_file'],
        'set_index': contacts_doc['set_index'],
        'inputs': {'contacts_sha256': raw_file_sha256(contacts_file), 'corrections_sha256': None},
        'segments': segments,
    }


@pytest.mark.parametrize(
    ('case', 'expected_suggestion', 'expected_pixel'),
    [
        ('visible', True, True),
        ('start_only', True, True),
        ('flagged', False, False),
        ('net', False, False),
        ('offscreen', True, False),
        ('behind_camera', True, False),
        ('missing_camera', False, False),
        ('stale_camera', False, False),
        ('stale_trajectory', False, False),
    ],
)
def test_export_suggestions_adds_calibration_and_drifted_landing(
    tmp_path, teams_dir, dataset, case, expected_suggestion, expected_pixel
):
    calibration = _calibration()
    manifests_dir = tmp_path / 'manifests'
    manifest = _manifest(dataset, calibration)
    manifest['sets'][0]['side_changes'] = [8.0]
    write_json(
        default_manifest_path(dataset, '01_alpha', manifests_dir),
        manifest,
    )
    rallies_dir = tmp_path / 'rallies'
    contacts_file = rallies_dir / 's1-r2.contacts.json'
    rally_id = '01_alpha:s1-r2'
    contacts_doc = _contacts_doc(dataset, rally_id=rally_id)
    write_json(contacts_file, contacts_doc)
    if case != 'missing_camera':
        write_json(
            tmp_path / 'detections' / 's1-r2.camera.json',
            drift_record(
                rally_id,
                3.0 if case == 'stale_camera' else 10.0,
                calibration,
                {'warp': [[1.0, 0.0, 4.0], [0.0, 1.0, -3.0]], 'correlation': 0.9, 'shift_px': 5.0},
                video='set1.mp4',
            ),
        )
    floor = {'offscreen': [0, 0], 'behind_camera': [4.5, -20.0]}.get(case, [4, 15])
    trajectory = _trajectories(
        contacts_file,
        contacts_doc,
        floor,
        flagged=case == 'flagged',
        destination='net' if case == 'net' else 'floor',
    )
    if case == 'stale_trajectory':
        trajectory['inputs']['contacts_sha256'] = 'f' * 64
    write_json(rallies_dir / 's1-r2.trajectories.json', trajectory)
    log_path = teams_dir.joinpath(*dataset.split('/'), 'matches', '01_alpha.txt')
    if case == 'start_only':
        log_path.write_text(
            log_path.read_text(encoding='utf-8').replace('@t:10-20.5', '@t:10'), encoding='utf-8'
        )
    logs = []

    doc = export_suggestions(
        dataset,
        '01_alpha',
        rallies_dir=rallies_dir,
        teams_dir=teams_dir,
        manifests_dir=manifests_dir,
        log=logs.append,
    )
    set_entry = doc['sets'][0]
    rally = set_entry['rallies'][0]
    assert set_entry['image_size'] == [1280, 720]
    assert set_entry['fps'] == 30.0
    assert set_entry['own_side'] == 'near'
    assert rally['own_side'] == 'far'
    assert rally['run_window'][0] == 3.0
    assert len(set_entry['calibration_sha256']) == 64
    assert set_entry['floor_homography'] == Court(calibration).to_court
    if case in ('missing_camera', 'stale_camera'):
        assert 'floor_homography' not in rally
        assert any('no current rally camera record' in line for line in logs)
    else:
        assert rally['floor_homography'] != set_entry['floor_homography']
    if case == 'stale_trajectory':
        assert any('contacts.json changed' in line for line in logs)
    assert (rally['landing_suggestion'] is not None) is expected_suggestion
    if expected_suggestion:
        assert rally['landing_suggestion']['t'] == 18.0
        assert rally['landing_suggestion']['court_xy_m'] == floor
        assert (rally['landing_suggestion']['image_px'] is not None) is expected_pixel
    if expected_pixel:
        drifted = {
            **calibration,
            'points': [
                {
                    'court': point['court'],
                    'image': [point['image'][0] + 4.0, point['image'][1] - 3.0],
                }
                for point in calibration['points']
            ],
        }
        assert rally['landing_suggestion']['image_px'] == pytest.approx(
            Court(drifted).image_point(4, 15), abs=0.1
        )
    assert validate_suggestions(doc, teams_dir=teams_dir) == []


def test_export_suggestions_without_calibration_remains_backward_compatible(
    tmp_path, teams_dir, dataset
):
    rallies_dir = tmp_path / 'rallies'
    write_json(rallies_dir / 's1-r1.contacts.json', _contacts_doc(dataset))
    doc = export_suggestions(
        dataset,
        '01_alpha',
        rallies_dir=rallies_dir,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    set_entry = doc['sets'][0]
    assert 'floor_homography' not in set_entry
    assert 'image_size' not in set_entry
    assert 'fps' not in set_entry
    assert 'own_side' not in set_entry


def test_validate_suggestions_rejects_invalid_landing_geometry(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    write_json(rallies_dir / 's1-r1.contacts.json', _contacts_doc(dataset))
    doc = export_suggestions(
        dataset,
        '01_alpha',
        rallies_dir=rallies_dir,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    set_entry = doc['sets'][0]
    set_entry.update(
        {
            'image_size': [0, 720],
            'fps': 0,
            'own_side': 'left',
            'floor_homography': [[1, 0, 0], [2, 0, 0], [0, 0, 1]],
        }
    )
    set_entry['rallies'][0]['landing_suggestion'] = {
        't': -1,
        'image_px': [float('nan'), 1],
        'court_xy_m': [1],
    }

    errors = [
        (where, message)
        for severity, where, message in validate_suggestions(doc)
        if severity == ERROR
    ]

    assert any('image_size' in where for where, _ in errors)
    assert any('fps' in where for where, _ in errors)
    assert any('own_side' in where for where, _ in errors)
    assert any('floor_homography' in where for where, _ in errors)
    assert any('landing_suggestion' in where for where, _ in errors)
