"""Court assets are optional and must match the certified watch timeline."""

import json

import pytest

import generate
import validate_logs
from analytics import parse_log
from replay_court import court_json, load_court_sidecar

LOG = '@youtube: https://youtu.be/abcdefghijk\n7A# @won @t:10-15\n7A- @lost @t:30-38\n@set: 1-1'


def _rally(number, start):
    return {
        'rally_id': f's1-r{number}',
        't0': start,
        'players': [{'team': 'own', 'jersey': '7', 'xy_dm': [[45, 21], None, [46, 22]]}],
        'ball': [],
        'touches': [],
        'net_crossings': [],
        'landing': {'source': 'human', 't': start + 1, 'court_xy_m': [5.0, 17.0]},
    }


def _court_doc():
    return {
        'schema_version': 1,
        'kind': 'va-court',
        'match': '01_test',
        'court': {'width_m': 9, 'length_m': 18, 'own_half': 'bottom', 'net_height_m': 2.24},
        'sets': [
            {
                'set': 1,
                'video_id': 'abcdefghijk',
                'hz': 5,
                'rallies': [_rally(1, 10), _rally(2, 30)],
            }
        ],
    }


@pytest.mark.parametrize(
    'bad_evidence', ['stale_start', 'future_landing', 'opponent_id', 'duplicate']
)
def test_bad_rally_is_omitted_without_losing_valid_neighbor(tmp_path, bad_evidence):
    sidecar = tmp_path / '01_test.court.json'
    doc = _court_doc()
    rallies = doc['sets'][0]['rallies']
    if bad_evidence == 'stale_start':
        rallies[0]['t0'] = 11
    elif bad_evidence == 'future_landing':
        rallies[0]['landing']['t'] = 16
    elif bad_evidence == 'opponent_id':
        rallies[0]['players'][0]['team'] = 'opponent'
    else:
        rallies.append(rallies[0])
    sidecar.write_text(court_json(doc), encoding='utf-8')
    replay = parse_log(LOG)['replay']

    sets, warnings = load_court_sidecar(sidecar, replay, '01_test', {'7'})

    assert len(warnings) == 1 and 's1-r1' in warnings[0]
    assert [r['rally_id'] for r in sets[1]['rallies']] == ['s1-r2']
    assert sets[1]['rallies'][0]['end'] == 38
    assert replay['sets'][0]['snapshots'][-1]['score'] == [1, 1]


def test_build_publishes_lazy_asset_and_cleans_up_when_invalid(tmp_path, monkeypatch, capsys):
    dataset = tmp_path / 'teams' / 'demo' / 'cup'
    (dataset / 'matches').mkdir(parents=True)
    (dataset / 'video').mkdir()
    log = dataset / 'matches' / '01_test.txt'
    log.write_text(LOG, encoding='utf-8')
    (dataset / 'team.json').write_text(
        json.dumps({'team': 'Demo', 'tournament': 'Cup', 'roster': {'7': {'name': 'Player'}}}),
        encoding='utf-8',
    )
    sidecar = dataset / 'video' / '01_test.court.json'
    monkeypatch.setattr(generate, 'DOCS_ROOT', tmp_path / 'docs')
    monkeypatch.setattr(generate, 'DATA_ROOT', tmp_path / 'data')
    out = generate.DOCS_ROOT / 'demo' / 'cup'
    watch = out / '01_test_watch.html'
    asset = out / '01_test_set1_court.json'

    generate._generate_dataset('demo', 'cup', dataset, '21/12/2026')
    baseline = watch.read_bytes()
    assert not asset.exists() and b'Vista de cancha' not in baseline

    sidecar.write_text(court_json(_court_doc()), encoding='utf-8')
    generate._generate_dataset('demo', 'cup', dataset, '21/12/2026')
    page = watch.read_text(encoding='utf-8')
    assert 'Vista de cancha' in page and '"court_url": "01_test_set1_court.json"' in page
    assert '"xy_dm"' not in page
    assert len(json.loads(asset.read_bytes())['rallies']) == 2

    stale = _court_doc()
    stale['sets'][0]['video_id'] = 'zzzzzzzzzzz'
    sidecar.write_text(court_json(stale), encoding='utf-8')
    assert validate_logs.main([str(sidecar)]) == 0
    assert '[WARN] R14' in capsys.readouterr().out
    generate._generate_dataset('demo', 'cup', dataset, '21/12/2026')
    assert watch.read_bytes() == baseline and not asset.exists()

    sidecar.rename(sidecar.with_name('orphan.court.json'))
    assert validate_logs.main([str(dataset)]) == 0
    assert 'court sidecar has no matching' in capsys.readouterr().out


def test_unexpected_keys_emit_r14_warnings_at_all_levels(tmp_path):
    sidecar = tmp_path / '01_test.court.json'
    doc = _court_doc()
    doc['outcome'] = 'won'
    doc['court']['score'] = '1-1'
    doc['sets'][0]['grade'] = '#'
    doc['sets'][0]['rallies'][0]['won'] = True
    sidecar.write_text(court_json(doc), encoding='utf-8')
    replay = parse_log(LOG)['replay']

    sets, warnings = load_court_sidecar(sidecar, replay, '01_test', {'7'})

    joined = '\n'.join(warnings)
    assert 'outcome' in joined
    assert 'score' in joined
    assert 'grade' in joined
    assert 'won' in joined
    assert 1 in sets
    assert 'won' not in sets[1]['rallies'][0]


def test_r14_validates_touch_source_and_preroll_t0(tmp_path):
    sidecar = tmp_path / '01_test.court.json'
    doc = _court_doc()
    doc['sets'][0]['rallies'][0]['t0'] = 8.5  # valid pre-@t: serve (start=10, prev_end=0)
    doc['sets'][0]['rallies'][0]['touches'] = [
        {
            't': 8.7,
            'team': 'own',
            'jersey': '7',
            'court_xy_m': [4.5, 2.0],
            'segment_contact_id': 1,
            'source': 'review',
        },
        {
            't': 11.0,
            'team': 'opponent',
            'jersey': None,
            'court_xy_m': [4.5, 14.0],
            'segment_contact_id': 2,
            'source': 'log_aligned',
        },
        {
            't': 12.0,
            'team': 'own',
            'jersey': None,
            'court_xy_m': None,
            'segment_contact_id': 3,
            'source': 'model',
        },
    ]
    sidecar.write_text(court_json(doc), encoding='utf-8')
    replay = parse_log(LOG)['replay']
    sets, warnings = load_court_sidecar(sidecar, replay, '01_test', {'7'})
    assert warnings == [] and len(sets[1]['rallies']) == 2

    # Invalid source rejected
    bad = _court_doc()
    bad['sets'][0]['rallies'][0]['touches'] = [
        {
            't': 11.0,
            'team': 'own',
            'jersey': '7',
            'court_xy_m': [4.0, 5.0],
            'segment_contact_id': 1,
            'source': 'guess',
        }
    ]
    sidecar.write_text(court_json(bad), encoding='utf-8')
    sets_bad, warn_bad = load_court_sidecar(sidecar, replay, '01_test', {'7'})
    assert [r['rally_id'] for r in sets_bad[1]['rallies']] == ['s1-r2']
    assert 'invalid touch marker' in warn_bad[0]

    # Pre-@t: t0 earlier than prev_rally.end rejected
    bad_t0 = _court_doc()
    bad_t0['sets'][0]['rallies'][1]['t0'] = 14.0  # prev rally ends at 15
    sidecar.write_text(court_json(bad_t0), encoding='utf-8')
    sets_t0, warn_t0 = load_court_sidecar(sidecar, replay, '01_test', {'7'})
    assert [r['rally_id'] for r in sets_t0[1]['rallies']] == ['s1-r1']
    assert 't0' in warn_t0[0]
