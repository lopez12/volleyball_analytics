import json

import pytest

from video_ai import calibrate
from video_ai.cli import main
from video_ai.common import read_json, write_json

NOVA = 'nova/atlas-chapalita-cup-2026'


def _contacts_doc():
    """A valid one-contact Phase 1 document for 07_omega set 1."""
    return {
        'schema_version': 1,
        'dataset': NOVA,
        'match_file': '07_omega',
        'set_index': 1,
        'video': {'file': '07_omega_set1.mp4', 'fps': 59.94},
        'review_threshold': 0.6,
        'contacts': [
            {
                'id': 1,
                't': 13.84,
                'frame': 830,
                'team': 'own',
                'jersey': '13',
                'confidence': 0.88,
                'contact_confidence': 0.93,
                'id_confidence': 0.88,
                'candidates': [{'jersey': '13', 'score': 0.88}, {'jersey': '11', 'score': 0.07}],
                'track_id': 4,
                'source': 'model',
                'needs_review': False,
                'review_reasons': [],
            }
        ],
    }


def test_sample_rallies_writes_sample_and_remembers_drawn_rallies(tmp_path, capsys):
    work = tmp_path / 'work'
    args = ['sample-rallies', '--phase', '1', '--purpose', 'tune', '--count', '3', '--seed', '5']
    assert main([*args, '--work-dir', str(work)]) == 0
    out = capsys.readouterr().out
    assert out.startswith('seed 5: 3 of ')
    sample_path = work / 'nova' / 'atlas-chapalita-cup-2026' / 'samples' / 'phase1-tune-seed5.json'
    first = read_json(sample_path)
    memory = read_json(work / 'nova' / 'atlas-chapalita-cup-2026' / 'drawn_rallies.json')
    assert [d['rally_id'] for d in memory['drawn']['1']] == [
        r['rally_id'] for r in first['rallies']
    ]
    assert {r['match_file'] for r in first['rallies']} <= {
        '01_atlas_a',
        '03_arcano',
        '04_cuervas',
        '05_atlas_b',
    }

    assert main([*args, '--work-dir', str(work)]) == 1
    assert 'pass --force' in capsys.readouterr().err
    assert main([*args, '--work-dir', str(work), '--force', '--no-record']) == 0
    second = read_json(sample_path)
    assert not {r['rally_id'] for r in first['rallies']} & {
        r['rally_id'] for r in second['rallies']
    }
    memory = read_json(work / 'nova' / 'atlas-chapalita-cup-2026' / 'drawn_rallies.json')
    assert len(memory['drawn']['1']) == 3


def test_init_and_validate_manifest(tmp_path, capsys):
    out = tmp_path / 'manifest.json'
    args = ['init-manifest', '--dataset', NOVA, '--match', '04_cuervas', '--out', str(out)]
    assert main(args) == 0
    data = read_json(out)
    assert data['sets'][0]['youtube_url'] == 'https://youtu.be/ybO9huSMuQM'
    assert [bool(entry['side_changes']) for entry in data['sets']] == [False, False, True]
    assert main(args) == 1
    capsys.readouterr()
    assert main(['validate-manifest', str(out)]) == 1
    printed = capsys.readouterr().out
    assert f'  {out}:own_team.jersey_color: [ERROR] expected a "#rrggbb" color, got None' in printed
    assert printed.rstrip().endswith('manifest has errors')


def test_validate_contacts_and_csv(tmp_path, capsys):
    doc = _contacts_doc()
    path = tmp_path / 'contacts.json'
    write_json(path, doc)
    assert main(['validate-contacts', str(path)]) == 0
    assert 'contacts OK: 1 contacts, 0 need review' in capsys.readouterr().out
    assert main(['contacts-csv', str(path)]) == 0
    assert capsys.readouterr().out.splitlines()[1].startswith('1,13.84,830,own,13,0.88')

    doc['contacts'][0]['grade'] = '+'
    path.write_text(json.dumps(doc), encoding='utf-8')
    assert main(['validate-contacts', str(path)]) == 1
    assert '[ERROR] "grade" is not allowed in Phase 1 contacts' in capsys.readouterr().out


@pytest.mark.parametrize(
    ('param', 'text'),
    [
        ('ocr_power', 'expects KEY=VALUE'),
        ('ocr_power=two', 'is not a JSON value'),
        ('ocr_temperature=0.3', 'unknown decoder parameter'),
    ],
)
def test_run_rallies_rejects_bad_decoder_params_before_touching_video(
    tmp_path, capsys, param, text
):
    sample = tmp_path / 'missing.json'
    assert main(['run-rallies', '--sample', str(sample), '--param', param]) == 1
    assert text in capsys.readouterr().err


SENTINEL = 'keep me\n'


@pytest.mark.parametrize('command', ['eval-contacts', 'weak-labels'])
def test_json_reports_do_not_overwrite_without_force(tmp_path, capsys, command):
    pred = tmp_path / 'contacts.json'
    write_json(pred, _contacts_doc())
    gold = tmp_path / 'gold.csv'
    gold.write_text('set,t,team,jersey\n1,13.84,own,13\n', encoding='utf-8')
    report = tmp_path / 'report.json'
    report.write_text(SENTINEL, encoding='utf-8')
    args = [command, '--pred', str(pred), '--json', str(report)]
    if command == 'eval-contacts':
        args += ['--gold', str(gold)]

    assert main(args) == 1
    captured = capsys.readouterr()
    assert f'{report} already exists; pass --force to overwrite it' in captured.err
    assert captured.out == ''
    assert report.read_text(encoding='utf-8') == SENTINEL

    assert main([*args, '--force']) == 0
    assert f'wrote {report}' in capsys.readouterr().out
    assert read_json(report)['set'] == 1


def test_calib_frame_refuses_to_overwrite_before_reading_the_video(tmp_path, capsys, monkeypatch):
    def no_video(*args, **kwargs):
        raise AssertionError('the video must not be read')

    monkeypatch.setattr(calibrate, 'background_frame', no_video)
    image = tmp_path / 'calib.jpg'
    image.write_text(SENTINEL, encoding='utf-8')
    missing = tmp_path / 'missing.json'
    args = ['calib-frame', '--dataset', NOVA, '--match', '07_omega', '--set', '1']
    args += ['--manifest', str(missing), '--out', str(image)]

    assert main(args) == 1
    captured = capsys.readouterr()
    assert f'{image} already exists; pass --force to overwrite it' in captured.err
    assert 'cannot read manifest' not in captured.out
    assert image.read_text(encoding='utf-8') == SENTINEL

    # With --force the command gets past the check and stops at the missing manifest.
    assert main([*args, '--force']) == 1
    assert 'cannot read manifest' in capsys.readouterr().out
    assert image.read_text(encoding='utf-8') == SENTINEL


def test_cli_validate_labels_on_missing_empty_and_valid(tmp_path, capsys, monkeypatch):
    from video_ai import feedback

    # Missing explicit path is an error; missing default labels folder is 0 files (OK).
    assert main(['validate-labels', str(tmp_path / 'does-not-exist')]) == 1
    capsys.readouterr()
    monkeypatch.setattr(feedback, 'DEFAULT_LABELS_DIR', tmp_path / 'default_missing')
    assert main(['validate-labels']) == 0
    assert 'labels OK (0 file(s))' in capsys.readouterr().out
    empty = tmp_path / 'labels'
    empty.mkdir()
    assert main(['validate-labels', str(empty)]) == 0
    assert 'labels OK (0 file(s))' in capsys.readouterr().out


def test_cli_export_suggestions_refuses_overwrite_without_force(tmp_path, capsys):
    out = tmp_path / 'out.suggestions.json'
    out.write_text(SENTINEL, encoding='utf-8')
    args = ['export-suggestions', '--dataset', NOVA, '--match', '03_arcano', '--out', str(out)]
    assert main(args) == 1
    assert f'{out} already exists; pass --force to overwrite it' in capsys.readouterr().err
    assert out.read_text(encoding='utf-8') == SENTINEL
