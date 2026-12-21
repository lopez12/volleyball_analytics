"""Unit tests for #77 v1 feedback validation, import round trip and labels (stdlib only)."""

from pathlib import Path

import pytest

from video_ai.common import ERROR, has_errors, read_json, write_json
from video_ai.contacts import corrections_path, load_contacts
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

    # Re-running stale round-1 feedback after corrections changed is rejected.
    with pytest.raises(ValueError, match='original does not match'):
        import_feedback(
            fb,
            rallies_dir=rallies_dir,
            labels_path=labels_out,
            teams_dir=teams_dir,
            manifests_dir=tmp_path / 'no_manifests',
        )

    # A valid round-2 feedback against the merged state refuses to overwrite without --force.
    fb_fresh = _feedback(dataset, sha)
    fb_fresh['sets'][0]['rallies'][0]['corrections_sha256'] = raw_file_sha256(
        rallies_dir / 's1-r1.contacts.corrections.json'
    )
    fb_fresh['sets'][0]['rallies'][0]['decisions'] = [_confirm(c) for c in merged['contacts']]
    with pytest.raises(FileExistsError, match='--force'):
        import_feedback(
            fb_fresh,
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


def _shown(doc):
    return sorted((c['t'], c['team'], c['jersey']) for c in doc['contacts'])


def _confirm(c):
    keys = ('t', 'team', 'jersey')
    return {
        'op': 'confirm',
        'contact_id': c['id'],
        'original': {**{k: c[k] for k in keys}, 'needs_review': c['needs_review']},
        'final': {k: c[k] for k in keys},
    }


def test_second_round_keeps_first_round_corrections_and_edits_added_contact(
    tmp_path, teams_dir, dataset
):
    rallies_dir = tmp_path / 'rallies'
    c_path = rallies_dir / 's1-r1.contacts.json'
    write_json(c_path, _sample_contacts(dataset))
    sha = raw_file_sha256(c_path)
    labels = tmp_path / 'labels.json'
    kw = {
        'rallies_dir': rallies_dir,
        'labels_path': labels,
        'teams_dir': teams_dir,
        'manifests_dir': tmp_path / 'no_manifests',
    }

    # Round 1: edit #3, delete #4, add a serve (#5); leave flagged #2 for later.
    fb1 = _feedback(dataset, sha)
    rally = fb1['sets'][0]['rallies'][0]
    rally['decisions'] = [d for d in rally['decisions'] if d.get('contact_id') != 2]
    import_feedback(fb1, **kw)
    round1, _ = load_contacts(c_path, use_corrections=True, teams_dir=teams_dir)
    corr_sha = raw_file_sha256(rallies_dir / 's1-r1.contacts.corrections.json')

    # Round 2 on the re-exported (merged) state: confirm every touch as shown, resolving #2.
    fb2 = _feedback(dataset, sha)
    r2 = fb2['sets'][0]['rallies'][0]
    r2['corrections_sha256'] = corr_sha
    r2['decisions'] = [_confirm(c) for c in round1['contacts']]
    summary2 = import_feedback(fb2, force=True, **kw)
    round2, _ = load_contacts(c_path, use_corrections=True, teams_dir=teams_dir)

    assert _shown(round2) == _shown(round1)
    assert len(round2['deleted_contacts']) == 1
    # Only model contacts (#1 unflagged, #2 flagged) count toward error rates in round 2.
    assert (summary2['unflagged_total'], summary2['flagged_total']) == (1, 1)
    # Round-2 labels keep round-1 edits, deletes and adds against raw model predictions.
    ops = {row['contact_id']: row['op'] for row in read_json(labels)['contacts']}
    assert ops[3] == 'edit' and ops[4] == 'delete' and ops[None] == 'add'

    # Round 3: edit the previously added #5 contact and delete nothing else.
    corr_sha2 = raw_file_sha256(rallies_dir / 's1-r1.contacts.corrections.json')
    added = next(c for c in round2['contacts'] if c['id'] == 5)
    fb3 = _feedback(dataset, sha)
    r3 = fb3['sets'][0]['rallies'][0]
    r3['corrections_sha256'] = corr_sha2
    r3['decisions'] = [
        {
            'op': 'edit',
            'contact_id': 5,
            'original': {
                't': added['t'],
                'team': added['team'],
                'jersey': added['jersey'],
                'needs_review': False,
            },
            'final': {'t': 4.8, 'team': 'own', 'jersey': '22'},
        }
    ]
    import_feedback(fb3, force=True, **kw)
    round3, _ = load_contacts(c_path, use_corrections=True, teams_dir=teams_dir)
    assert next(c for c in round3['contacts'] if c['id'] == 5)['jersey'] == '22'


def test_second_feedback_keeps_earlier_labels(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    labels = tmp_path / 'labels.json'
    for idx in (1, 2):
        doc = _sample_contacts(dataset)
        doc['rally']['rally_id'] = f'01_alpha:s1-r{idx}'
        c_path = rallies_dir / f's1-r{idx}.contacts.json'
        write_json(c_path, doc)
        fb = _feedback(dataset, raw_file_sha256(c_path))
        rally = fb['sets'][0]['rallies'][0]
        rally['rally_id'] = f'01_alpha:s1-r{idx}'
        rally['rally_index'] = idx
        import_feedback(
            fb,
            rallies_dir=rallies_dir,
            labels_path=labels,
            teams_dir=teams_dir,
            manifests_dir=tmp_path / 'no_manifests',
            force=idx == 2,
        )

    assert {row['rally_index'] for row in read_json(labels)['contacts']} == {1, 2}


def test_corrections_sha_mismatch_and_confirm_change_and_ignored_rally(
    tmp_path, teams_dir, dataset
):
    rallies_dir = tmp_path / 'rallies'
    c_path = rallies_dir / 's1-r1.contacts.json'
    write_json(c_path, _sample_contacts(dataset))
    sha = raw_file_sha256(c_path)

    # Confirm changing jersey or team is rejected; filling null jersey is allowed.
    bad_confirm = _feedback(dataset, sha)
    bad_confirm['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'confirm',
            'contact_id': 1,
            'original': {'t': 8.5, 'team': 'own', 'jersey': '2', 'needs_review': False},
            'final': {'t': 8.5, 'team': 'own', 'jersey': '7'},
        },
        {
            'op': 'confirm',
            'contact_id': 2,
            'original': {'t': 10.2, 'team': 'own', 'jersey': '5', 'needs_review': True},
            'final': {'t': 10.2, 'team': 'opponent', 'jersey': None},
        },
    ]
    issues = validate_feedback(bad_confirm, teams_dir=teams_dir)
    assert any('confirm cannot change jersey' in m for s, _, m in issues if s == ERROR)
    assert any('confirm cannot change team' in m for s, _, m in issues if s == ERROR)

    null_confirm = _feedback(dataset, sha)
    null_confirm['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'confirm',
            'contact_id': 2,
            'original': {'t': 10.2, 'team': 'own', 'jersey': None, 'needs_review': True},
            'final': {'t': 10.2, 'team': 'own', 'jersey': '5'},
        }
    ]
    assert validate_feedback(null_confirm, teams_dir=teams_dir) == []

    # Forbidden field rejected in feedback.
    bad_fb = _feedback(dataset, sha)
    bad_fb['sets'][0]['rallies'][0]['decisions'][0]['grade'] = '#'
    assert has_errors(validate_feedback(bad_fb, teams_dir=teams_dir))

    # Mismatched corrections_sha256 is hard-rejected.
    bad_corr = _feedback(dataset, sha)
    bad_corr['sets'][0]['rallies'][0]['corrections_sha256'] = 'f' * 64
    with pytest.raises(ValueError, match='corrections_sha256 mismatch'):
        import_feedback(
            bad_corr,
            rallies_dir=rallies_dir,
            labels_path=tmp_path / 'labels.json',
            teams_dir=teams_dir,
            manifests_dir=tmp_path / 'no_manifests',
        )

    # Ignored rally writes no corrections or label rows.
    ignored_fb = _feedback(dataset, sha)
    ignored_fb['sets'][0]['rallies'][0]['status'] = 'ignored'
    ignored_fb['sets'][0]['rallies'][0]['decisions'] = []
    summary = import_feedback(
        ignored_fb,
        rallies_dir=rallies_dir,
        labels_path=tmp_path / 'ign_labels.json',
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    assert summary['rallies_ignored'] == 1 and summary['rallies_reviewed'] == 0
    assert summary['written_corrections'] == []
    assert read_json(tmp_path / 'ign_labels.json')['contacts'] == []


def test_import_feedback_raises_on_invalid_manifest(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    c_path = rallies_dir / 's1-r1.contacts.json'
    write_json(c_path, _sample_contacts(dataset))
    manifests_dir = tmp_path / 'manifests'
    m_path = manifests_dir.joinpath(*dataset.split('/'), '01_alpha.json')
    write_json(m_path, {'schema_version': 99})
    fb = _feedback(dataset, raw_file_sha256(c_path))
    with pytest.raises(ValueError, match='schema_version'):
        import_feedback(
            fb,
            rallies_dir=rallies_dir,
            labels_path=tmp_path / 'labels.json',
            teams_dir=teams_dir,
            manifests_dir=manifests_dir,
        )


def test_deleting_only_added_touch_clears_corrections_and_labels(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    labels = tmp_path / 'labels.json'
    c_path = rallies_dir / 's1-r1.contacts.json'
    corr_path = corrections_path(c_path)
    write_json(c_path, _sample_contacts(dataset))
    sha = raw_file_sha256(c_path)

    round1 = _feedback(dataset, sha)
    round1['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'add',
            'contact_id': None,
            'final': {'t': 14.0, 'team': 'own', 'jersey': '7'},
        }
    ]
    import_feedback(
        round1,
        rallies_dir=rallies_dir,
        labels_path=labels,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    merged1, issues1 = load_contacts(c_path, use_corrections=True, teams_dir=teams_dir)
    assert not has_errors(issues1)
    assert 5 in [c['id'] for c in merged1['contacts']]

    round2 = _feedback(dataset, sha)
    round2['sets'][0]['rallies'][0]['corrections_sha256'] = raw_file_sha256(corr_path)
    round2['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'delete',
            'contact_id': 5,
            'delete_reason': 'duplicate',
            'original': {'t': 14.0, 'team': 'own', 'jersey': '7', 'needs_review': False},
        }
    ]
    summary = import_feedback(
        round2,
        rallies_dir=rallies_dir,
        labels_path=labels,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
        force=True,
    )
    assert summary['deleted'] == 1
    assert len(summary['written_corrections']) == 1
    assert read_json(corr_path)['corrections'] == []
    merged2, issues2 = load_contacts(c_path, use_corrections=True, teams_dir=teams_dir)
    assert not has_errors(issues2)
    assert [c['id'] for c in merged2['contacts']] == [1, 2, 3, 4]
    assert read_json(labels)['contacts'] == []


def test_partial_rereview_preserves_earlier_unflagged_confirmations(tmp_path, teams_dir, dataset):
    rallies_dir = tmp_path / 'rallies'
    labels = tmp_path / 'labels.json'
    c_path = rallies_dir / 's1-r1.contacts.json'
    corr_path = corrections_path(c_path)
    write_json(c_path, _sample_contacts(dataset))
    sha = raw_file_sha256(c_path)

    round1 = _feedback(dataset, sha)
    round1['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'confirm',
            'contact_id': 1,
            'original': {'t': 8.5, 'team': 'own', 'jersey': '2', 'needs_review': False},
            'final': {'t': 8.5, 'team': 'own', 'jersey': '2'},
        }
    ]
    import_feedback(
        round1,
        rallies_dir=rallies_dir,
        labels_path=labels,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
    )
    assert [(r['contact_id'], r['op']) for r in read_json(labels)['contacts']] == [(1, 'confirm')]

    round2 = _feedback(dataset, sha)
    round2['sets'][0]['rallies'][0]['corrections_sha256'] = None
    round2['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'edit',
            'contact_id': 3,
            'original': {'t': 12.0, 'team': 'own', 'jersey': '8', 'needs_review': True},
            'final': {'t': 12.0, 'team': 'own', 'jersey': '12'},
        }
    ]
    import_feedback(
        round2,
        rallies_dir=rallies_dir,
        labels_path=labels,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
        force=True,
    )
    assert [(r['contact_id'], r['op']) for r in read_json(labels)['contacts']] == [
        (1, 'confirm'),
        (3, 'edit'),
    ]

    round3 = _feedback(dataset, sha)
    round3['sets'][0]['rallies'][0]['corrections_sha256'] = raw_file_sha256(corr_path)
    round3['sets'][0]['rallies'][0]['decisions'] = [
        {
            'op': 'edit',
            'contact_id': 1,
            'original': {'t': 8.5, 'team': 'own', 'jersey': '2', 'needs_review': False},
            'final': {'t': 8.5, 'team': 'own', 'jersey': '7'},
        }
    ]
    import_feedback(
        round3,
        rallies_dir=rallies_dir,
        labels_path=labels,
        teams_dir=teams_dir,
        manifests_dir=tmp_path / 'no_manifests',
        force=True,
    )
    assert [(r['contact_id'], r['op']) for r in read_json(labels)['contacts']] == [
        (1, 'edit'),
        (3, 'edit'),
    ]
