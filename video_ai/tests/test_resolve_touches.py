"""Unit tests for video_ai/resolve_touches.py (#78 M2 rework)."""

from analytics import parse_log
from video_ai.common import match_log_path, write_json
from video_ai.contacts import validate_contacts
from video_ai.resolve_touches import resolve_match, resolve_rally_touches, resolved_contacts_path


def _raw_contact(cid, t, team, jersey=None, c_conf=0.8, id_conf=None, track_id=None, fps=30.0):
    if team == 'own' and jersey is not None and id_conf is None:
        id_conf = 0.85
    if team != 'own':
        jersey = None
        id_conf = None
    conf = c_conf if id_conf is None else min(c_conf, id_conf)
    reasons = []
    if c_conf < 0.6:
        reasons.append('low_contact_confidence')
    if id_conf is not None and id_conf < 0.6:
        reasons.append('low_id_confidence')
    if team == 'own' and jersey is None:
        reasons.append('occluded_number')
    return {
        'id': cid,
        't': t,
        'frame': int(round(t * fps)),
        'team': team,
        'jersey': jersey,
        'confidence': round(conf, 3),
        'contact_confidence': round(c_conf, 3),
        'id_confidence': round(id_conf, 3) if id_conf is not None else None,
        'candidates': [{'jersey': jersey, 'score': round(id_conf, 3)}] if jersey else [],
        'track_id': track_id,
        'source': 'model',
        'needs_review': conf < 0.6 or bool(reasons),
        'review_reasons': reasons,
    }


def _contacts_doc(contacts, dataset='demo/cup', match='01_alpha', set_idx=1, rw=(5.0, 20.0)):
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match,
        'set_index': set_idx,
        'video': {'file': 'set1.mp4', 'fps': 30.0},
        'generator': {
            'name': 'video_ai.phase1',
            'version': '0.4.2',
            'mode': 'assisted',
            'config_sha': 'abc123def456',
            'models': {'players_ball_touch': 'synthetic'},
            'params': {},
        },
        'review_threshold': 0.6,
        'rally': {'rally_id': f'{match}:s{set_idx}-r1', 'run_window': list(rw)},
        'contacts': contacts,
    }


def test_priority1_review_replaces_all_contacts_and_links_tracks():
    raw = _contacts_doc(
        [
            _raw_contact(1, 10.0, 'opponent', track_id=4),
            _raw_contact(2, 11.4, 'own', '22', track_id=7),  # wrong CV jersey 22
            _raw_contact(3, 12.6, 'own', '12', track_id=9),
            _raw_contact(4, 15.0, 'opponent', track_id=2),  # extra model contact (dropped!)
        ]
    )
    review_entry = {
        'rally_index': 1,
        'status': 'complete',
        'tokens': ['7R+', '12E#', 'A#'],
        'own': [
            {'t': 10.5},  # local = 11.5 with offset 1.0 -> links track 7, jersey 7 (from token)
            {'t': None, 'skip': 'not_visible'},  # omitted completely
            {'t': 12.0},  # bare team token -> own jersey None, needs_review True
        ],
        'own_extra': [{'t': 13.0}],
        'rival': [{'t': 9.1}],  # local = 10.1 -> links track 4
    }
    doc = resolve_rally_touches(raw, None, review_entry, offset_s=1.0, contacts_sha256='0' * 64)
    assert doc['resolution']['source'] == 'review'
    assert len(doc['contacts']) == 4
    c0, c1, c2, c3 = doc['contacts']
    assert (c0['team'], c0['t'], c0['track_id'], c0['jersey']) == ('opponent', 10.1, 4, None)
    assert (c1['team'], c1['t'], c1['track_id'], c1['jersey']) == ('own', 11.5, 7, '7')
    assert (c2['team'], c2['t'], c2['jersey'], c2['needs_review']) == ('own', 13.0, None, True)
    assert (c3['team'], c3['t'], c3['jersey'], c3['needs_review']) == ('own', 14.0, None, True)


def test_priority2_log_aligned_drops_extras_and_clears_flipped_track_id():
    raw = _contacts_doc(
        [
            _raw_contact(1, 10.0, 'own', '2', c_conf=0.9, track_id=3),  # flipped to opponent
            _raw_contact(2, 11.4, 'own', '22', c_conf=0.45, track_id=7),  # kept despite conf < 0.6
            _raw_contact(3, 12.6, 'own', '5', c_conf=0.8, track_id=8),
            _raw_contact(4, 18.0, 'opponent', c_conf=0.9, track_id=1),  # unassigned extra
        ]
    )
    rally_source = {
        'number': 1,
        'start': 9.5,
        'end': 15.0,
        'tokens': ['7R+', '12A#'],
        'outcome': {'result': 'won', 'cause': None},
    }
    doc = resolve_rally_touches(raw, rally_source, review_entry=None, offset_s=0.0)
    assert doc['resolution']['source'] == 'log_aligned'
    teams = [(c['team'], c['jersey'], c['track_id']) for c in doc['contacts']]
    # Rival serve got flipped from own -> opponent, so track_id 3 MUST be cleared.
    assert teams[0] == ('opponent', None, None)
    assert teams[1] == ('own', '7', 7)
    assert teams[2] == ('own', '12', 8)
    assert len(doc['contacts']) == 3


def test_priority3_model_fallback_when_no_review_and_no_log():
    raw = _contacts_doc([_raw_contact(1, 10.0, 'own', '7', track_id=5)])
    doc = resolve_rally_touches(raw, rally_source=None, review_entry=None)
    assert doc['resolution']['source'] == 'model'
    assert doc['contacts'] == raw['contacts']


def test_resolve_match_writes_sibling_file_without_touching_raw(tmp_path):
    dataset = 'demo/cup'
    match = '01_alpha'
    teams_dir = tmp_path / 'teams'
    d_dir = teams_dir / 'demo' / 'cup'
    (d_dir / 'matches').mkdir(parents=True)
    (d_dir / 'video').mkdir(parents=True)
    write_json(
        d_dir / 'team.json',
        {
            'team': 'Demo',
            'tournament': 'Cup',
            'type': 'tournament',
            'active': True,
            'roster': {'7': {'name': 'Gio', 'position': 'OPP'}},
            'objectives': [],
        },
    )
    log_text = '@set: 1-0\n@youtube: https://youtu.be/abcdefghijk\n7A# @won @t:10-14\n'
    match_log_path(dataset, match, teams_dir).write_text(log_text, encoding='utf-8')
    write_json(
        d_dir / 'video' / f'{match}.touch-review.json',
        {
            'kind': 'va-touch-review',
            'schema_version': 1,
            'dataset': dataset,
            'match_file': match,
            'sets': [
                {
                    'set_index': 1,
                    'fps': 30.0,
                    't_offset_s': 0.0,
                    'rallies': [
                        {
                            'rally_index': 1,
                            'status': 'complete',
                            'tokens': ['7A#'],
                            'own': [{'t': 11.2}],
                            'own_extra': [],
                            'rival': [],
                        }
                    ],
                }
            ],
        },
    )
    work_dir = tmp_path / 'work'
    rallies_dir = work_dir / 'demo' / 'cup' / match / 'rallies'
    rallies_dir.mkdir(parents=True)
    raw_path = rallies_dir / 's1-r1.contacts.json'
    raw_doc = _contacts_doc(
        [_raw_contact(1, 11.0, 'own', '7', track_id=2)],
        dataset=dataset,
        match=match,
        rw=(3.0, 16.0),
    )
    write_json(raw_path, raw_doc)
    raw_before = raw_path.read_text(encoding='utf-8')

    results = resolve_match(dataset, match, work_dir=work_dir, teams_dir=teams_dir)
    assert len(results) == 1
    assert results[0]['source'] == 'review'
    out_path = resolved_contacts_path(raw_path)
    assert out_path.is_file()
    assert raw_path.read_text(encoding='utf-8') == raw_before
    assert not any(sev == 'ERROR' for sev, _, _ in validate_contacts(results[0]['doc'], teams_dir))
    assert parse_log(log_text)['replay']['sets'][0]['rallies'][0]['tokens'] == ['7A#']


def test_phase2_run_match_skips_missing_camera_unless_only(tmp_path, monkeypatch):
    import video_ai.phase2 as phase2

    dataset = 'demo/cup'
    match = '01_alpha'
    teams_dir = tmp_path / 'teams'
    d_dir = teams_dir / 'demo' / 'cup'
    (d_dir / 'matches').mkdir(parents=True)
    log_text = '@set: 1-0\n@youtube: https://youtu.be/abcdefghijk\n7A# @won @t:10-14\n'
    match_log_path(dataset, match, teams_dir).write_text(log_text, encoding='utf-8')
    work_dir = tmp_path / 'work'
    rallies_dir = work_dir / 'demo' / 'cup' / match / 'rallies'
    det_dir = work_dir / 'demo' / 'cup' / match / 'detections'
    rallies_dir.mkdir(parents=True)
    det_dir.mkdir(parents=True)
    write_json(rallies_dir / 's1-r1.resolved.json', _contacts_doc([], dataset, match))
    (det_dir / 's1-r1.json.gz').write_bytes(b'')

    class _FakeContext:
        def __init__(self, ds, mf, td=None):
            self.dataset = ds
            self.match_file = mf
            self.manifest = {'camera': {}}

    monkeypatch.setattr(phase2, 'MatchContext', _FakeContext)
    monkeypatch.setattr(
        phase2, 'resolve_focal', lambda manifest: {'focal_px': 1000, 'warning': ''}
    )

    logs = []
    results = phase2.run_match(
        dataset, match, resolved=True, work_dir=work_dir, teams_dir=teams_dir, log=logs.append
    )
    assert results == []
    assert any('[SKIP]' in line and 'camera sidecar' in line for line in logs)

    def _fail_run_rally(context, rally, *args, **kwargs):
        raise FileNotFoundError(f'{rally["rally_id"]}: camera sidecar missing')

    monkeypatch.setattr(phase2, 'run_rally', _fail_run_rally)
    try:
        phase2.run_match(
            dataset,
            match,
            resolved=True,
            only=[f'{match}:s1-r1'],
            work_dir=work_dir,
            teams_dir=teams_dir,
            log=logs.append,
        )
    except FileNotFoundError as exc:
        assert 'camera sidecar' in str(exc)
    else:
        raise AssertionError('expected FileNotFoundError when rally is explicitly requested')
