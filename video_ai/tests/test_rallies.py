import pytest

from video_ai.common import ERROR, SPLIT_PATH, WARN, write_json
from video_ai.manifest import default_manifest_path, init_manifest
from video_ai.rallies import (
    drawn_path,
    load_drawn,
    load_split,
    record_drawn,
    reuse_sample,
    sample_rallies,
)


def _sample(split, teams_dir, tmp_path, **kwargs):
    kwargs.setdefault('phase', 1)
    kwargs.setdefault('purpose', 'tune')
    return sample_rallies(
        split['dataset'],
        split,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'manifests',
        **kwargs,
    )


def test_sample_is_deterministic_and_uses_certified_development_rallies(split, teams_dir, tmp_path):
    first = _sample(split, teams_dir, tmp_path, count=5, seed=3)
    assert first == _sample(split, teams_dir, tmp_path, count=5, seed=3)
    assert first['pool_size'] == 10
    assert {r['match_file'] for r in first['rallies']} <= {'01_alpha', '02_beta'}
    ids = [r['rally_id'] for r in first['rallies']]
    assert ids == sorted(ids, key=lambda i: (i.split(':')[0], i))
    [skipped] = first['skipped_sets']
    assert (skipped['match_file'], skipped['set']) == ('04_delta', 1)
    assert any(d.startswith('Jugada 2:') for d in skipped['diagnostics'])


@pytest.mark.parametrize('seed', range(1, 16))
def test_sample_spreads_over_matches_then_sets(split, teams_dir, tmp_path, seed):
    picked = _sample(split, teams_dir, tmp_path, count=3, seed=seed)['rallies']
    assert {r['match_file'] for r in picked} == {'01_alpha', '02_beta'}
    assert len({(r['match_file'], r['set']) for r in picked}) == 3


def test_rally_fields_and_run_window(split, teams_dir, tmp_path):
    rallies = {
        r['rally_id']: r for r in _sample(split, teams_dir, tmp_path, count=10, seed=1)['rallies']
    }
    first = rallies['01_alpha:s1-r1']
    assert first['run_window'] == [0.0, 5.0]
    assert first['human_tokens'] == ['2S#']
    assert first['own_side'] is None
    assert first['youtube_url'] == 'https://youtu.be/AAAAAAAAAAA'
    serve_fault = rallies['01_alpha:s2-r1']
    assert (serve_fault['human_tokens'], serve_fault['outcome']) == (
        [],
        {'result': 'won', 'cause': 'se'},
    )
    assert rallies['02_beta:s1-r1']['run_window'] == [0.0, 14.0]


def test_drawn_rallies_are_not_drawn_again_for_the_same_phase(split, teams_dir, tmp_path):
    memory = drawn_path(split['dataset'], tmp_path / 'work')
    record_drawn(memory, split['dataset'], _sample(split, teams_dir, tmp_path, count=8, seed=2))
    drawn = load_drawn(memory)
    assert len(drawn[1]) == 8
    rest = _sample(split, teams_dir, tmp_path, count=2, seed=9, drawn=drawn)
    assert not {r['rally_id'] for r in rest['rallies']} & drawn[1]
    with pytest.raises(ValueError, match='only 2 undrawn'):
        _sample(split, teams_dir, tmp_path, count=3, seed=9, drawn=drawn)
    assert (
        len(_sample(split, teams_dir, tmp_path, phase=2, count=10, seed=9, drawn=drawn)['rallies'])
        == 10
    )


def test_excluded_matches_are_never_sampled(split, teams_dir, tmp_path):
    split['excluded'] = [{'match': '02_beta', 'reason': 'different camera angle'}]
    picked = _sample(split, teams_dir, tmp_path, count=7, seed=4)['rallies']
    assert {r['match_file'] for r in picked} == {'01_alpha'}
    with pytest.raises(ValueError, match='only 7 undrawn'):
        _sample(split, teams_dir, tmp_path, count=8, seed=4)


def test_own_side_comes_from_a_valid_manifest(split, teams_dir, tmp_path, dataset):
    manifest = init_manifest(dataset, '01_alpha', teams_dir)
    manifest['own_team']['jersey_color'] = '#1f3a93'
    manifest['opponent']['jersey_color'] = '#c0392b'
    for entry in manifest['sets']:
        entry['video_file'] = f'set{entry["index"]}.mp4'
        entry['own_side_at_start'] = 'near' if entry['index'] == 1 else 'far'
        entry['start_lineup'] = {'1': '12', '2': '2', '3': '13', '4': '7', '5': '8', '6': '11'}
    manifest['sets'][0]['side_changes'] = [35.0]
    write_json(default_manifest_path(dataset, '01_alpha', tmp_path / 'manifests'), manifest)
    rallies = {
        r['rally_id']: r for r in _sample(split, teams_dir, tmp_path, count=10, seed=1)['rallies']
    }
    assert [rallies[f'01_alpha:s1-r{n}']['own_side'] for n in (1, 3, 4)] == ['near', 'near', 'far']
    assert rallies['01_alpha:s2-r1']['own_side'] == 'far'
    assert rallies['02_beta:s1-r1']['own_side'] is None


def test_bad_arguments(split, teams_dir, tmp_path):
    with pytest.raises(ValueError, match='phase'):
        _sample(split, teams_dir, tmp_path, phase=4)
    with pytest.raises(ValueError, match='purpose'):
        _sample(split, teams_dir, tmp_path, purpose='final')
    with pytest.raises(ValueError, match='split.json is for'):
        sample_rallies('other/cup', split, 1, 'tune', teams_dir=teams_dir)


def test_split_validation(split, teams_dir, tmp_path):
    path = tmp_path / 'split.json'
    split['held_out'].append('02_beta')
    split['development'].append('09_nope')
    split['development'].remove('04_delta')
    split['excluded'] = [{'match': '01_alpha', 'reason': ' '}]
    write_json(path, split)
    data, issues = load_split(path, teams_dir)
    assert data is None
    assert (ERROR, 'held_out[1]', '"02_beta" is also listed in development') in issues
    assert (ERROR, 'development[2]', 'no match log named "09_nope"') in issues
    assert (ERROR, 'excluded[0].reason', 'give a reason for the exclusion') in issues
    assert (
        WARN,
        'development',
        '"04_delta" is in neither development, held_out nor excluded',
    ) in issues


def test_excluded_match_needs_no_other_list(split, teams_dir, tmp_path):
    path = tmp_path / 'split.json'
    split['development'].remove('02_beta')
    split['excluded'] = [{'match': '02_beta', 'reason': 'different camera angle'}]
    write_json(path, split)
    data, issues = load_split(path, teams_dir)
    assert data is not None
    assert issues == []


def test_committed_split_is_valid():
    data, issues = load_split(SPLIT_PATH)
    assert issues == []
    assert data['dataset'] == 'nova/atlas-chapalita-cup-2026'
    assert {item['match'] for item in data['excluded']} == {'02_tacs', '06_teletubbies'}


def test_check_sample_skips_rallies_drawn_for_earlier_phases(split, teams_dir, tmp_path):
    tuned = _sample(split, teams_dir, tmp_path, count=8, seed=2)
    drawn = {1: {r['rally_id'] for r in tuned['rallies']}}
    check = _sample(split, teams_dir, tmp_path, phase=2, purpose='check', count=2, drawn=drawn)
    assert not {r['rally_id'] for r in check['rallies']} & drawn[1]
    with pytest.raises(ValueError, match='only 2 undrawn'):
        _sample(split, teams_dir, tmp_path, phase=2, purpose='check', count=3, drawn=drawn)
    # Tuning a later phase may reuse them.
    assert len(_sample(split, teams_dir, tmp_path, phase=2, count=10, drawn=drawn)['rallies']) == 10


def test_reuse_sample_keeps_run_windows_and_drops_duplicates(split, teams_dir, tmp_path):
    first = _sample(split, teams_dir, tmp_path, count=4, seed=1, tail_s=3.0)
    second = _sample(split, teams_dir, tmp_path, count=4, seed=5)
    reused = reuse_sample(split, [first, second], 2, 'tune')
    ids = [r['rally_id'] for r in reused['rallies']]
    assert len(ids) == len(set(ids)) == len({*ids, *(r['rally_id'] for r in first['rallies'])})
    windows = {r['rally_id']: r['run_window'] for r in first['rallies']}
    assert all(
        r['run_window'] == windows[r['rally_id']]
        for r in reused['rallies']
        if r['rally_id'] in windows
    )
    assert (reused['phase'], reused['seed'], reused['tail_s']) == (2, None, 3.0)
    assert reused['reused_from'] == [
        {'phase': 1, 'purpose': 'tune', 'seed': 1},
        {'phase': 1, 'purpose': 'tune', 'seed': 5},
    ]
    with pytest.raises(ValueError, match='not demo/cup'):
        reuse_sample(split, [dict(first, dataset='other/cup')], 2, 'tune')


def test_reuse_sample_rejects_check_samples_and_foreign_rallies(split, teams_dir, tmp_path):
    first = _sample(split, teams_dir, tmp_path, count=4, seed=1)
    with pytest.raises(ValueError, match='only a tune sample'):
        reuse_sample(split, [first], 2, 'check')
    excluded = first['rallies'][0]['match_file']
    split['excluded'] = [{'match': excluded, 'reason': 'different camera angle'}]
    with pytest.raises(ValueError, match='not from a development match'):
        reuse_sample(split, [first], 2, 'tune')
    with pytest.raises(ValueError, match='not a rally sample'):
        reuse_sample(split, [{'dataset': split['dataset']}], 2, 'tune')
