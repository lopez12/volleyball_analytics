import copy
import json
import os

import pytest

from analytics import parse_log
from video_ai.common import ERROR, VIDEOS_DIR_ENV, WARN, read_json, write_json
from video_ai.court import NET_HEIGHT_M
from video_ai.manifest import (
    deciding_set_switch,
    init_manifest,
    load_manifest,
    net_height,
    own_side_at,
    resolve_video,
    validate_manifest,
)

# A 1280x720 view from behind the near end line; the points are an exact homography.
CALIBRATION = {
    'image_size': [1280, 720],
    'points': [
        {'court': [0.0, 0.0], 'image': [-179.0, 593.0]},
        {'court': [9.0, 0.0], 'image': [1840.0, 737.0]},
        {'court': [0.0, 9.0], 'image': [411.0, 376.0]},
        {'court': [9.0, 9.0], 'image': [1092.0, 405.0]},
        {'court': [4.5, 6.0], 'image': [736.7, 428.8]},
    ],
}


@pytest.fixture
def manifest(tmp_path, dataset):
    (tmp_path / 'set1.mp4').write_bytes(b'')
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': '01_alpha',
        'date': '2026-01-10',
        'own_team': {
            'jersey_color': '#1f3a93',
            'libero_color': '#f4d03f',
            'shirt_names': {'12': 'Chacón', '2': 'Sari'},
        },
        'opponent': {'name': 'Alpha', 'jersey_color': '#c0392b'},
        'net_height_m': 2.24,
        'sets': [
            {
                'index': 1,
                'video_file': 'set1.mp4',
                'youtube_url': 'https://youtu.be/AAAAAAAAAAA',
                't_offset_s': 0.0,
                'own_side_at_start': 'near',
                'side_changes': [],
                'start_lineup': {'1': '12', '2': '2', '3': '13', '4': '7', '5': '8', '6': '11'},
                'liberos': ['22'],
                'final_score': '3-1',
            }
        ],
    }


def _errors(data, base_dir, teams_dir, check_video=True):
    issues = validate_manifest(data, base_dir, check_video, teams_dir)
    return [(where, msg) for severity, where, msg in issues if severity == ERROR]


def test_valid_manifest_passes(manifest, tmp_path, teams_dir):
    assert validate_manifest(manifest, tmp_path, True, teams_dir) == []


def test_camera_focal_and_net_height(manifest, tmp_path, teams_dir):
    manifest['camera'] = {'focal_px': 1080, 'description': 'phone on a tripod'}
    assert validate_manifest(manifest, tmp_path, True, teams_dir) == []
    assert net_height(manifest) == 2.24
    manifest['net_height_m'] = None
    assert net_height(manifest) == NET_HEIGHT_M
    manifest['net_height_m'] = 2.43
    assert net_height(manifest) == 2.43


@pytest.mark.parametrize(
    ('focal', 'valid'),
    [
        (100, True),
        (20000.0, True),
        (99.9, False),
        (20000.5, False),
        (-1080, False),
        (True, False),
        ('1080', False),
        (float('nan'), False),
        (float('inf'), False),
    ],
)
def test_camera_focal_must_be_a_number_within_bounds(manifest, tmp_path, teams_dir, focal, valid):
    manifest['camera'] = {'focal_px': focal}
    errors = _errors(manifest, tmp_path, teams_dir)
    if valid:
        assert errors == []
    else:
        [(where, message)] = errors
        assert where == 'camera.focal_px' and 'between 100 and 20000' in message


def test_camera_description_and_duplicate_keys(manifest, tmp_path, teams_dir):
    manifest['camera'] = {'focal_px': 1080, 'description': 7}
    assert _errors(manifest, tmp_path, teams_dir) == [('camera.description', 'expected text')]
    manifest['camera'] = {'focal_px': 1080}
    text = json.dumps(manifest).replace('"focal_px": 1080', '"focal_px": 1080, "focal_px": 1100')
    path = tmp_path / 'manifest.json'
    path.write_text(text, encoding='utf-8')
    _, issues = load_manifest(path, teams_dir=teams_dir)
    assert (ERROR, 'camera', 'duplicate key "focal_px"') in issues


def test_write_json_replaces_a_file_only_when_complete(tmp_path, monkeypatch):
    path = tmp_path / 'manifest.json'
    write_json(path, {'schema_version': 1})

    def interrupted(src, dst):
        raise OSError('disk full')

    monkeypatch.setattr(os, 'replace', interrupted)
    with pytest.raises(OSError, match='disk full'):
        write_json(path, {'schema_version': 2})
    assert read_json(path) == {'schema_version': 1}
    assert [p.name for p in tmp_path.iterdir()] == ['manifest.json']


def _lineup_not_in_roster(m):
    m['sets'][0]['start_lineup']['4'] = '99'


def _jersey_twice(m):
    m['sets'][0]['start_lineup']['4'] = '12'


def _unknown_jersey_twice(m):
    m['sets'][0]['start_lineup']['4'] = m['sets'][0]['start_lineup']['5'] = 'x'


def _bad_side(m):
    m['sets'][0]['own_side_at_start'] = 'left'


def _missing_video(m):
    m['sets'][0]['video_file'] = 'missing.mp4'


def _libero_on_court(m):
    m['sets'][0]['liberos'] = ['11']


def _libero_not_in_roster(m):
    m['sets'][0]['liberos'] = ['99']


def _schema(m):
    m['schema_version'] = 2


def _missing_position(m):
    del m['sets'][0]['start_lineup']['6']


def _side_changes_backwards(m):
    m['sets'][0]['side_changes'] = [300, 200]


def _bad_color(m):
    m['own_team']['jersey_color'] = 'blue'


def _bad_number_color(m):
    m['own_team']['number_color'] = 'gold'


def _shirt_name_not_in_roster(m):
    m['own_team']['shirt_names'] = {'99': 'Sayu'}


def _shirt_name_without_letters(m):
    m['own_team']['shirt_names'] = {'12': '12'}


def _empty_video(m):
    m['sets'][0]['video_file'] = ''


def _three_points(m):
    m['sets'][0]['court_calibration'] = {
        'image_size': [1280, 720],
        'points': CALIBRATION['points'][:3],
    }


def _collinear_points(m):
    m['sets'][0]['court_calibration'] = {
        'image_size': [1280, 720],
        'points': [{'court': [x, 0.0], 'image': [100.0 * x, 600.0]} for x in range(4)],
    }


def _camera_not_object(m):
    m['camera'] = 1080


def _focal_out_of_range(m):
    m['camera'] = {'focal_px': 5}


def _camera_unknown_key(m):
    m['camera'] = {'focal_px': 1080, 'fov': 60}


def _time_offset(m):
    m['sets'][0]['t_offset_s'] = 1.5


@pytest.mark.parametrize(
    ('mutate', 'where', 'text'),
    [
        (_lineup_not_in_roster, 'sets[0].start_lineup.4', 'not in the team.json roster'),
        (_jersey_twice, 'sets[0].start_lineup', 'more than one court position'),
        (_unknown_jersey_twice, 'sets[0].start_lineup', 'more than one court position'),
        (_bad_side, 'sets[0].own_side_at_start', '"near" or "far"'),
        (_missing_video, 'sets[0].video_file', 'video file not found'),
        (_libero_on_court, 'sets[0].liberos[0]', 'also in the lineup'),
        (_libero_not_in_roster, 'sets[0].liberos[0]', 'not in the team.json roster'),
        (_schema, 'schema_version', 'unsupported schema_version'),
        (_missing_position, 'sets[0].start_lineup', 'missing court position "6"'),
        (_side_changes_backwards, 'sets[0].side_changes', 'strictly increasing'),
        (_bad_color, 'own_team.jersey_color', '#rrggbb'),
        (_bad_number_color, 'own_team.number_color', '#rrggbb'),
        (_shirt_name_not_in_roster, 'own_team.shirt_names.99', 'not in the team.json roster'),
        (_shirt_name_without_letters, 'own_team.shirt_names.12', 'at least 2 letters'),
        (_empty_video, 'sets[0].video_file', 'a file name or null'),
        (_three_points, 'sets[0].court_calibration.points', 'at least 4'),
        (_collinear_points, 'sets[0].court_calibration.points', 'degenerate'),
        (_camera_not_object, 'camera', 'expected an object'),
        (_focal_out_of_range, 'camera.focal_px', 'focal length in pixels'),
        (_camera_unknown_key, 'camera.fov', 'unknown key'),
        (_time_offset, 'sets[0].t_offset_s', 'not supported yet'),
    ],
)
def test_manifest_rejects(manifest, tmp_path, teams_dir, mutate, where, text):
    data = copy.deepcopy(manifest)
    mutate(data)
    errors = _errors(data, tmp_path, teams_dir)
    assert any(w == where and text in msg for w, msg in errors), errors


def test_duplicate_court_position_key_is_an_error(manifest, tmp_path, teams_dir):
    text = json.dumps(manifest).replace('"1": "12"', '"1": "12", "1": "5"')
    path = tmp_path / 'manifest.json'
    path.write_text(text, encoding='utf-8')
    data, issues = load_manifest(path, teams_dir=teams_dir)
    assert data is not None
    assert (ERROR, 'sets[0].start_lineup', 'duplicate court position "1"') in issues


def test_missing_video_is_allowed_with_no_video_check(manifest, tmp_path, teams_dir):
    _missing_video(manifest)
    assert _errors(manifest, tmp_path, teams_dir, check_video=False) == []


def test_null_video_and_lineup_are_warnings(manifest, tmp_path, teams_dir):
    manifest['sets'][0]['video_file'] = None
    manifest['sets'][0]['start_lineup'] = None
    manifest['sets'][0]['liberos'] = []
    issues = validate_manifest(manifest, tmp_path, True, teams_dir)
    assert [(s, w) for s, w, _ in issues] == [
        (WARN, 'sets[0].video_file'),
        (WARN, 'sets[0].start_lineup'),
    ]


def test_calibration_is_checked_for_consistency(manifest, tmp_path, teams_dir):
    manifest['sets'][0]['court_calibration'] = CALIBRATION
    assert validate_manifest(manifest, tmp_path, True, teams_dir) == []
    bad = copy.deepcopy(CALIBRATION)
    bad['points'][4]['image'][1] += 40
    manifest['sets'][0]['court_calibration'] = bad
    [(severity, where, message)] = validate_manifest(manifest, tmp_path, True, teams_dir)
    assert (severity, where) == (WARN, 'sets[0].court_calibration.points')
    assert 'recheck' in message


def test_relative_video_falls_back_to_the_videos_folder(tmp_path, monkeypatch):
    videos = tmp_path / 'videos'
    videos.mkdir()
    monkeypatch.setenv(VIDEOS_DIR_ENV, str(videos))
    entry = {'video_file': 'Nova vs X (primer set).mp4'}
    assert resolve_video(tmp_path, entry) == videos / 'Nova vs X (primer set).mp4'
    (tmp_path / entry['video_file']).write_bytes(b'')
    assert resolve_video(tmp_path, entry) == tmp_path / entry['video_file']
    assert resolve_video(tmp_path, {'video_file': None}) is None


def test_deciding_set_switch_falls_between_rallies():
    rallies = ''.join(
        f'{"2S# @won" if i % 2 else "13R- @lost"} @t:{10 * i}-{10 * i + 5}\n' for i in range(16)
    )
    log = '@set: 8-8\n@youtube: https://youtu.be/AAAAAAAAAAA\n' + rallies
    [replay_set] = parse_log(log)['replay']['sets']
    assert deciding_set_switch(replay_set) == 147.5
    replay_set['start_score'] = [8, 0]
    assert deciding_set_switch(replay_set) is None


def test_own_side_flips_at_each_side_change():
    entry = {'own_side_at_start': 'far', 'side_changes': [100.0, 250.5]}
    sides = [own_side_at(entry, t) for t in (0, 99.9, 100, 250.4, 251)]
    assert sides == ['far', 'far', 'near', 'near', 'far']


def test_init_manifest_prefills_from_log_and_needs_human_fields(tmp_path, teams_dir, dataset):
    data = init_manifest(dataset, '01_alpha', teams_dir)
    assert data['date'] == '2026-01-10'
    assert data['opponent']['name'] == 'Alpha'
    assert [(s['index'], s['youtube_url'], s['final_score']) for s in data['sets']] == [
        (1, 'https://youtu.be/AAAAAAAAAAA', '3-1'),
        (2, 'https://youtu.be/BBBBBBBBBBB', '2-1'),
    ]
    errors = _errors(data, tmp_path, teams_dir, check_video=False)
    assert ('own_team.jersey_color', 'expected a "#rrggbb" color, got None') in errors
    assert any(where == 'sets[1].own_side_at_start' for where, _ in errors)

    data['own_team']['jersey_color'] = '#1f3a93'
    data['opponent']['jersey_color'] = '#c0392b'
    for entry in data['sets']:
        entry['video_file'] = f'set{entry["index"]}.mp4'
        entry['own_side_at_start'] = 'near'
        entry['start_lineup'] = {'1': '12', '2': '2', '3': '13', '4': '7', '5': '8', '6': '11'}
    path = tmp_path / 'manifest.json'
    write_json(path, data)
    assert _errors(read_json(path), tmp_path, teams_dir, check_video=False) == []


def test_optional_first_serving_and_start_rotation_validation(tmp_path, teams_dir, dataset):
    data = init_manifest(dataset, '01_alpha', teams_dir)
    data['own_team']['jersey_color'] = '#1f3a93'
    data['opponent']['jersey_color'] = '#c0392b'
    for entry in data['sets']:
        entry['video_file'] = f'set{entry["index"]}.mp4'
        entry['own_side_at_start'] = 'near'
        entry['start_lineup'] = {'1': '12', '2': '2', '3': '13', '4': '7', '5': '8', '6': '11'}
    data['sets'][0]['first_serving'] = 'opponent'
    data['sets'][0]['start_rotation'] = 0
    data['sets'][1]['first_serving'] = None
    data['sets'][1]['start_rotation'] = 5
    assert _errors(data, tmp_path, teams_dir, check_video=False) == []

    data['sets'][0]['first_serving'] = 'home'
    data['sets'][0]['start_rotation'] = 6
    data['sets'][1]['start_rotation'] = True
    errors = _errors(data, tmp_path, teams_dir, check_video=False)
    paths = [w for w, _ in errors]
    assert 'sets[0].first_serving' in paths
    assert 'sets[0].start_rotation' in paths
    assert 'sets[1].start_rotation' in paths
