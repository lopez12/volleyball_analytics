"""Unit tests for #77 v1 feedback validation, import round trip and labels (stdlib only)."""

from pathlib import Path

import pytest

from video_ai.common import ERROR, has_errors, read_json, write_json
from video_ai.contacts import load_contacts
from video_ai.feedback import (
    DEFAULT_LABELS_DIR,
    format_feedback_summary,
    import_feedback,
    validate_feedback,
    validate_labels,
    validate_touches,
)
from video_ai.suggestions import raw_file_sha256


def _sample_contacts(dataset):
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': '01_alpha',
        'set_index': 1,
        'video': {'file': 'set1.mp4', 'fps': 30.0, 'width': 1280, 'height': 720},
        'generator': {'name': 'video_ai.phase1', 'version': '0.4.0', 'config_sha': 'cfg1'},
        'review_threshold': 0.6,
        'rally': {'rally_id': '01_alpha:s1-r1', 'run_window': [3.0, 20.0]},
        'contacts': [
            {
                'id': 1,
                't': 8.5,
                'frame': 255,
                'team': 'own',
                'jersey': '2',
                'confidence': 0.9,
                'contact_confidence': 0.9,
                'id_confidence': 0.9,
                'track_id': 1,
                'source': 'model',
                'needs_review': False,
                'review_reasons': [],
            },
            {
                'id': 2,
                't': 10.2,
                'frame': 306,
                'team': 'own',
                'jersey': '5',
                'confidence': 0.5,
                'contact_confidence': 0.9,
                'id_confidence': 0.5,
                'track_id': 2,
                'source': 'model',
                'needs_review': True,
                'review_reasons': ['low_id_confidence'],
            },
            {
                'id': 3,
                't': 12.0,
                'frame': 360,
                'team': 'own',
                'jersey': '8',
                'confidence': 0.45,
                'contact_confidence': 0.9,
                'id_confidence': 0.45,
                'track_id': 3,
                'source': 'model',
                'needs_review': True,
                'review_reasons': ['occluded_number'],
            },
            {
                'id': 4,
                't': 18.0,
                'frame': 540,
                'team': 'own',
                'jersey': '12',
                'confidence': 0.75,
                'contact_confidence': 0.75,
                'id_confidence': 0.85,
                'track_id': 4,
                'source': 'model',
                'needs_review': False,
                'review_reasons': [],
            },
        ],
    }


def _feedback(dataset, sha):
    return {
        'schema_version': 1,
        'kind': 'va-feedback',
        'dataset': dataset,
        'match_file': '01_alpha',
        'suggestions_ref': {'schema_version': 1, 'config_sha': 'cfg1'},
        'sets': [
            {
                'set_index': 1,
                'rallies': [
                    {
                        'rally_id': '01_alpha:s1-r1',
                        'rally_index': 1,
                        'window': [10.0, 19.0],
                        'run_window': [3.0, 20.0],
                        'contacts_sha256': sha,
                        'status': 'reviewed',
                        'decisions': [
                            {
                                'op': 'confirm',
                                'contact_id': 1,
                                'original': {
                                    't': 8.5,
                                    'team': 'own',
                                    'jersey': '2',
                                    'needs_review': False,
                                },
                                'final': {'t': 8.5, 'team': 'own', 'jersey': '2'},
                            },
                            {
                                'op': 'confirm',
                                'contact_id': 2,
                                'original': {
                                    't': 10.2,
                                    'team': 'own',
                                    'jersey': '5',
                                    'needs_review': True,
                                },
                                'final': {'t': 10.2, 'team': 'own', 'jersey': '5'},
                            },
                            {
                                'op': 'edit',
                                'contact_id': 3,
                                'original': {
                                    't': 12.0,
                                    'team': 'own',
                                    'jersey': '8',
                                    'needs_review': True,
                                },
                                'final': {'t': 12.1, 'team': 'own', 'jersey': '11'},
                            },
                            {
                                'op': 'delete',
                                'contact_id': 4,
                                'delete_reason': 'pickup',
                                'original': {
                                    't': 18.0,
                                    'team': 'own',
                                    'jersey': '12',
                                    'needs_review': False,
                                },
                                'note': 'after whistle',
                            },
                            {
                                'op': 'add',
                                'contact_id': None,
                                'final': {'t': 4.5, 'team': 'own', 'jersey': '13'},
                                'note': 'serve before @t:start',
                            },
                        ],
                    }
                ],
            }
        ],
    }


def test_import_feedback_round_trip_writes_valid_corrections_and_labels(
    tmp_path, teams_dir, dataset
):
    rallies_dir = tmp_path / 'rallies'
    c_path = rallies_dir / 's1-r1.contacts.json'
    write_json(c_path, _sample_contacts(dataset))
    sha = raw_file_sha256(c_path)
    fb = _feedback(dataset, sha)
    labels_out = tmp_path / 'labels' / '01_alpha.labels.json'

    summary = import_feedback(
        fb,
        rallies_dir=rallies_dir,
        labels_path=labels_out,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    assert summary['rallies_reviewed'] == 1
    assert summary['confirmed'] == 2
    assert summary['edited'] == 1
    assert summary['deleted'] == 1
    assert summary['deleted_by_reason'] == {'pickup': 1}
    assert summary['added'] == 1
    assert summary['unflagged_errors'] == 1 and summary['unflagged_total'] == 2
    assert summary['flagged_errors'] == 1 and summary['flagged_total'] == 2
    assert 'unflagged 1/2 (50.0%)' in format_feedback_summary(summary)

    # Merged contacts validate cleanly and keep human provenance on flagged confirm, edit, add.
    merged, issues = load_contacts(c_path, use_corrections=True, teams_dir=teams_dir)
    assert issues == []
    by_t = {c['t']: c for c in merged['contacts']}
    assert by_t[4.5]['jersey'] == '13' and by_t[4.5]['source'] == 'human'
    assert by_t[10.2]['source'] == 'human' and by_t[10.2]['needs_review'] is False
    assert by_t[12.1]['jersey'] == '11' and by_t[12.1]['source'] == 'human'
    assert len(merged['deleted_contacts']) == 1
    assert validate_labels(read_json(labels_out), teams_dir=teams_dir) == []

    # Second run without --force refuses to overwrite.
    with pytest.raises(FileExistsError, match='--force'):
        import_feedback(
            fb,
            rallies_dir=rallies_dir,
            labels_path=labels_out,
            teams_dir=teams_dir,
            manifests_dir=tmp_path / 'no_manifests',
        )


def test_import_feedback_rejects_mismatched_contacts_sha(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    c_path = rallies_dir / 's1-r1.contacts.json'
    write_json(c_path, _sample_contacts(dataset))
    fb = _feedback(dataset, '0' * 64)
    with pytest.raises(ValueError, match='contacts_sha256 mismatch'):
        import_feedback(
            fb,
            rallies_dir=rallies_dir,
            labels_path=tmp_path / 'labels.json',
            teams_dir=teams_dir,
            manifests_dir=tmp_path / 'no_manifests',
        )


def test_validate_feedback_rejects_time_only_edit_on_flagged_own_contact(teams_dir, dataset):
    fb = _feedback(dataset, 'a' * 64)
    fb['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'edit',
            'contact_id': 2,
            'original': {'t': 10.2, 'team': 'own', 'jersey': '5', 'needs_review': True},
            'final': {'t': 10.3, 'team': 'own', 'jersey': None},
        }
    ]
    issues = validate_feedback(fb, teams_dir=teams_dir)
    assert any(s == ERROR and 'time-only nudge' in m for s, _, m in issues)


def test_validate_touches_allows_serve_inside_run_window():
    doc = {
        'schema_version': 1,
        'kind': 'va-touch-times',
        'sets': [
            {
                'set_index': 1,
                'rallies': [
                    {
                        'rally_index': 1,
                        'window': [10.0, 18.0],
                        'run_window': [3.0, 20.0],
                        'tokens': ['2S+', '12E#'],
                        't': [5.5, 11.2],
                    }
                ],
            }
        ],
    }
    assert validate_touches(doc) == []
    doc['sets'][0]['rallies'][0]['t'] = [11.2, 5.5]
    assert has_errors(validate_touches(doc))


def test_committed_labels_are_valid():
    root = Path(DEFAULT_LABELS_DIR)
    if not root.is_dir():
        return
    for path in sorted(root.rglob('*.labels.json')):
        issues = validate_labels(read_json(path))
        assert not has_errors(issues), (path, issues)
