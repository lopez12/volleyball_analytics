"""Synthetic end-to-end coverage of the private, development-only prefill exporter."""

import pytest

from analytics import parse_log, validate_touch_prefill_document
from video_ai import cli, touch_prefill
from video_ai.align_contacts import aligned_document
from video_ai.common import read_json, write_json
from video_ai.manifest import init_manifest

MATCH = '01_alpha'
LOG = """@date: 2026-01-10
@set: 3-0
22R+ 12E# 8A# @won @t:30-34
5S# @won @t:40-41
2S# @won @t:50-52
---
@set: 1-0
@won:se @t:20-22
"""


@pytest.fixture
def trial(tmp_path, teams_dir, dataset, split):
    log = teams_dir.joinpath(*dataset.split('/'), 'matches', f'{MATCH}.txt')
    log.write_text(LOG, encoding='utf-8')
    split['development'] = [MATCH]
    split['excluded'] = [{'match': '02_beta', 'reason': 'test exclusion'}]
    split_path = tmp_path / 'split.json'
    write_json(split_path, split)
    work = tmp_path / 'work'
    folder = work.joinpath(*dataset.split('/'), MATCH)
    return {
        'dataset': dataset,
        'log': log,
        'rallies': folder / 'rallies',
        'target': folder / f'{MATCH}.touch-prefill.json',
        'manifests': tmp_path / 'manifests',
        'args': [
            'export-touch-prefill',
            '--dataset',
            dataset,
            '--work-dir',
            str(work),
            '--teams-dir',
            str(teams_dir),
            '--split',
            str(split_path),
            '--manifests-dir',
            str(tmp_path / 'manifests'),
        ],
    }


def _alignment(trial, set_index=1, rally_index=1, offset=0, detections=None):
    """Make actual align-contacts output, without footage or cached detector inputs."""
    if detections is None:
        detections = [
            (81, 28.5, 'opponent', None, 1),
            (-12, 30.125, 'own', '22', 1),
            (32, 30.126, 'own', None, 0),  # Too close to the preceding touch: unassigned.
            (9, 33.375, 'own', '8', 1),
            (44, 44.0, 'own', None, 1),  # Outside the window.
        ]
    replay_set = parse_log(LOG)['replay']['sets'][set_index - 1]
    source = replay_set['source']['rallies'][rally_index - 1]
    return aligned_document(
        {
            'dataset': trial['dataset'],
            'match_file': MATCH,
            'set_index': set_index,
            'rally': {'rally_id': f'{MATCH}:s{set_index}-r{rally_index}'},
            'contacts': [
                {
                    'id': i,
                    'team': team,
                    'jersey': jersey,
                    't': t + offset,
                    'contact_confidence': confidence,
                    'source': 'model',
                }
                for i, t, team, jersey, confidence in detections
            ],
        },
        source,
        offset,
        {'config_sha': 'synthetic'},
    )


def _save(trial, doc):
    write_json(trial['rallies'] / f's{doc["set_index"]}-r{doc["rally_index"]}.aligned.json', doc)


def _cli(trial, *flags, match=MATCH):
    return cli.main([*trial['args'], '--match', match, *flags])


def test_export_preserves_exact_log_times_and_sparse_token_positions(trial, capsys):
    doc = _alignment(trial, offset=2.0625)
    # These row orders are irrelevant: own proposals are keyed by token_index.
    doc['contacts'].reverse()
    doc['tokens'].reverse()
    local = next(row for row in doc['contacts'] if row['contact_id'] == -12)
    assert local['t'] - doc['t_offset_s'] != local['t_log']
    doc['dropped'].append({'contact_id': 90, 't': 33.062, 't_log': 31.0, 'reason': 'no_log'})
    rival_only = _alignment(trial, 2, 1, -1.5, [(81, 20.25, 'opponent', None, 1)])
    _save(trial, rival_only)  # Write the sets out of order.
    _save(trial, doc)

    assert _cli(trial) == 0
    result = read_json(trial['target'])
    assert validate_touch_prefill_document(result) == []
    assert result['generator'] == {
        'aligner': doc['aligner']['name'],
        'aligner_version': doc['aligner']['version'],
        'config_sha': 'synthetic',
    }
    one, two = result['sets']
    assert (one['set_index'], one['t_offset_s'], two['set_index'], two['t_offset_s']) == (
        1,
        2.0625,
        2,
        -1.5,
    )
    kept = {row['contact_id']: row for row in doc['contacts']}
    assert one['rallies'] == [
        {
            'rally_index': 1,
            'tokens': ['22R+', '12E#', '8A#'],
            'own': [
                {'t': 30.125, 'contact_id': -12, 'confidence': kept[-12]['alignment_confidence']},
                None,
                {'t': 33.375, 'contact_id': 9, 'confidence': kept[9]['alignment_confidence']},
            ],
            'rival': [
                {'t': 28.5, 'contact_id': 81, 'confidence': kept[81]['alignment_confidence']},
            ],
            'unassigned': [{'t': 30.126, 'contact_id': 32}],
        },
    ]
    assert two['rallies'][0]['own'] == two['rallies'][0]['tokens'] == []
    assert two['rallies'][0]['rival'][0]['t'] == 20.25
    captured = capsys.readouterr()
    assert '2 aligned rallies' in captured.out
    assert 's1-r2: missing' in captured.err
    assert 's1-r3: missing' in captured.err

    original = trial['target'].read_bytes()
    assert _cli(trial) == 0  # Rebuilding the same private artifact is supported.
    assert trial['target'].read_bytes() == original


@pytest.mark.parametrize(
    ('old', 'new', 'field'),
    [
        ('22R+', '22R#', 'tokens'),
        ('8A# @won', '8A# @lost', 'outcomes'),
        ('@t:30-34', '@t:31-34', 'timestamps'),
    ],
)
def test_changed_log_snapshot_is_reported_and_skipped(trial, capsys, tmp_path, old, new, field):
    stale = _alignment(trial)
    stale['inputs']['config_sha'] = 'old-run'
    _save(trial, stale)
    _save(trial, _alignment(trial, 1, 3, detections=[(0, 50.25, 'own', '2', 1)]))
    removed = trial['rallies'] / 's3-r2.aligned.json'
    write_json(removed, {'obsolete': True})
    trial['log'].write_text(LOG.replace(old, new), encoding='utf-8')
    out = tmp_path / 'local-export.json'

    assert _cli(trial, '--out', str(out)) == 0
    assert not trial['target'].exists()
    doc = read_json(out)
    assert [r['rally_index'] for r in doc['sets'][0]['rallies']] == [3]
    assert doc['sets'][0]['rallies'][0]['own'][0]['contact_id'] == 0
    err = capsys.readouterr().err
    assert f's1-r1: stale alignment (changed log {field})' in err
    assert 's3-r2: stale alignment (rally no longer in log)' in err
    assert 's1-r2: missing aligned.json' in err


@pytest.mark.parametrize('match', ['02_beta', '03_gamma', '04_delta', '05_unknown'])
def test_protected_or_unlisted_match_is_refused_before_reading_log(
    trial, capsys, monkeypatch, match
):
    def unexpected_log(*args):
        pytest.fail('must not read the log of a match outside development')

    monkeypatch.setattr(touch_prefill, 'match_log_path', unexpected_log)
    assert _cli(trial, match=match) == 1
    assert 'not in the selected development split' in capsys.readouterr().err
    assert not trial['rallies'].parent.parent.exists()


def test_custom_split_cannot_reclassify_a_repository_held_out_match(
    trial, teams_dir, split, tmp_path, monkeypatch, capsys
):
    base = tmp_path / 'canonical-split.json'
    write_json(base, split)
    monkeypatch.setattr(touch_prefill, 'SPLIT_PATH', base)
    monkeypatch.setattr(touch_prefill, 'TEAMS_DIR', teams_dir)
    custom = tmp_path / 'split.json'
    data = read_json(custom)
    data['held_out'].remove('03_gamma')
    data['development'].append('03_gamma')
    write_json(custom, data)
    assert _cli(trial, match='03_gamma') == 1
    assert 'not in the repository development split' in capsys.readouterr().err


@pytest.mark.parametrize('area', ['teams', 'docs', 'logger', 'video_ai', '.git', 'root'])
def test_output_refuses_source_or_site_but_allows_ignored_work(
    trial, tmp_path, area, monkeypatch, capsys
):
    root = tmp_path / 'checkout'
    monkeypatch.setattr(touch_prefill, 'REPO_ROOT', root)
    local_work = root / 'video_ai' / 'work'
    monkeypatch.setattr(touch_prefill, 'WORK_DIR', local_work)
    _save(trial, _alignment(trial))
    target = (root if area == 'root' else root / area) / 'new' / 'prefill.json'
    assert _cli(trial, '--out', str(target)) == 1
    assert 'output inside the repository' in capsys.readouterr().err
    assert not target.parent.exists()
    safe = local_work / 'prefill.json'
    assert _cli(trial, '--out', str(safe)) == 0
    assert safe.is_file()


def test_output_refuses_alternate_teams_and_existing_unrelated_file(trial, tmp_path, capsys):
    target = trial['log'].parent / 'prefill.json'
    _save(trial, _alignment(trial))
    assert _cli(trial, '--out', str(target)) == 1
    assert 'teams directory' in capsys.readouterr().err
    assert not target.exists()
    other = tmp_path / 'other.json'
    write_json(other, {'kind': 'not-prefill'})
    assert _cli(trial, '--out', str(other)) == 1
    assert 'refusing to overwrite' in capsys.readouterr().err
    assert read_json(other) == {'kind': 'not-prefill'}


@pytest.mark.parametrize('scenario', ['missing', 'all-stale', 'no-proposals'])
def test_no_usable_alignment_fails_without_writing(trial, tmp_path, capsys, scenario):
    if scenario == 'all-stale':
        _save(trial, _alignment(trial))
        trial['log'].write_text(LOG.replace('22R+', '22R#'), encoding='utf-8')
    elif scenario == 'no-proposals':
        _save(trial, _alignment(trial, detections=[]))

    out = tmp_path / 'uncreated' / 'prefill.json'
    assert _cli(trial, '--out', str(out)) == 1
    assert not out.parent.exists()
    assert not trial['target'].exists()
    err = capsys.readouterr().err
    assert 's1-r2: missing' in err and 'no usable aligned proposals or hints' in err
    if scenario == 'all-stale':
        assert 's1-r1: stale alignment' in err


@pytest.mark.parametrize(
    ('alter', 'error'),
    [
        (lambda doc: doc.update(schema_version=True), 'kind or schema_version'),
        (lambda doc: doc.update(rally_id=f'{MATCH}:s1-r2'), 'identity does not match'),
        (lambda doc: doc['contacts'][0].update(contact_id=True), 'contact_id must be an integer'),
        (lambda doc: doc['dropped'][0].update(contact_id=-12), 'unique among kept and dropped'),
        (lambda doc: doc['contacts'][0].update(t=29.0), 't and t_log disagree'),
        (lambda doc: doc['tokens'][0].update(contact_id=100), 'disagrees with aligned contacts'),
        (
            lambda doc: doc['contacts'][0].update(alignment_confidence=2),
            'invalid alignment_confidence',
        ),
        (lambda doc: doc['contacts'][0].update(t=-1, t_log=-1), 'invalid touch-prefill'),
    ],
)
def test_bad_alignment_fails_and_keeps_previous_output(trial, capsys, alter, error):
    doc = _alignment(trial)
    _save(trial, doc)
    assert _cli(trial) == 0
    before = trial['target'].read_bytes()
    alter(doc)
    _save(trial, doc)
    assert _cli(trial) == 1
    assert error in capsys.readouterr().err
    assert trial['target'].read_bytes() == before


@pytest.mark.parametrize('conflict', ['offset', 'config', 'version', 'params'])
def test_incompatible_alignments_do_not_write_a_partial_export(trial, capsys, conflict):
    _save(trial, _alignment(trial))
    other = _alignment(trial, 1, 2, 1 if conflict == 'offset' else 0, [(3, 40.1, 'own', '5', 1)])
    if conflict == 'config':
        other['inputs']['config_sha'] = None
    elif conflict == 'version':
        other['aligner']['version'] = 'other'
    elif conflict == 'params':
        other['aligner']['params'] = {**other['aligner']['params'], 'miss_own': 100}
    _save(trial, other)
    assert _cli(trial) == 1
    err = capsys.readouterr().err
    expected = (
        'inconsistent t_offset_s' if conflict == 'offset' else 'incompatible aligner or detector'
    )
    assert expected in err
    assert not trial['target'].exists()


def test_current_manifest_offset_is_checked_if_present(trial, teams_dir, capsys):
    dataset = trial['dataset']
    manifest = init_manifest(dataset, MATCH, teams_dir)
    manifest['own_team']['jersey_color'] = '#ff0000'
    manifest['opponent']['jersey_color'] = '#0000ff'
    for entry in manifest['sets']:
        entry['own_side_at_start'] = 'near'
    write_json(trial['manifests'].joinpath(*dataset.split('/'), f'{MATCH}.json'), manifest)
    _save(trial, _alignment(trial, offset=2.0625))
    assert _cli(trial) == 1
    assert 't_offset_s does not match the current manifest' in capsys.readouterr().err
    assert not trial['target'].exists()

    _save(trial, _alignment(trial))
    assert _cli(trial) == 0
    assert read_json(trial['target'])['sets'][0]['t_offset_s'] == 0
