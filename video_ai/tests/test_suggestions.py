"""Unit tests for #77 v1 suggestions export and validation (stdlib only)."""

import pytest

from video_ai.common import ERROR, write_json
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
