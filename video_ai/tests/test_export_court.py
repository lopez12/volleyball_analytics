"""Replay clock, court orientation and conservative flight limits for #78 M2."""

import pytest

from video_ai.camera import drift_record
from video_ai.common import match_log_path, write_json
from video_ai.court import Court
from video_ai.detect import write_detections
from video_ai.export_court import build_ball_timeline, build_players, export_court
from video_ai.manifest import default_manifest_path, init_manifest
from video_ai.trajectories import file_sha256


def _segment(
    *, start=10.4, end=13.0, last_observed=11.6, destination='floor', extrapolated=False, reasons=()
):
    return {
        'contact_id': 2,
        'confidence': 0.9,
        't_start': start,
        't_end': end,
        'destination': {'kind': destination},
        'floor_contact': {'t': 12.0, 'court_xy_m': [6.0, 3.0], 'extrapolated': extrapolated},
        'net_crossing': {
            't': 11.3,
            'x_m': 5.0,
            'height_above_tape_m': 0.3,
            'between_antennae': True,
        },
        'fit': {
            'ok': True,
            't0': 10.6,
            'p0_m': [3.0, 13.0, 2.0],
            'v0_mps': [2.0, -4.0, 3.0],
            **({'last_inlier_t': last_observed} if last_observed is not None else {}),
        },
        'needs_review': bool(reasons),
        'review_reasons': list(reasons),
    }


def test_fit_and_markers_are_mirrored_and_shifted_to_replay_time():
    timeline = build_ball_timeline([_segment()], (10.0, 13.0), 'far', offset_s=1.0)

    (piece,) = timeline['ball']
    assert (piece['from_t'], piece['to_t']) == (10.0, 11.0)
    assert piece['fit'] == {
        't0': 9.6,
        'p0_m': [6.0, 5.0, 2.0],
        'v0_mps': [-2.0, 4.0, 3.0],
        'g_mps2': 9.81,
    }
    (crossing,) = timeline['net_crossings']
    assert (crossing['x_m'], crossing['t']) == (4.0, 10.3)
    assert timeline['landing'] == {'t': 11.0, 'court_xy_m': [3.0, 15.0], 'source': 'model'}


@pytest.mark.parametrize(
    ('segment', 'end'),
    [
        (_segment(extrapolated=True, reasons=['extrapolated_landing']), 11.6),
        (_segment(destination='net'), 11.3),
        (_segment(destination='unknown'), 11.6),
        (_segment(destination='unknown', last_observed=None), None),
        (_segment(reasons=['calibration_uncertain']), None),
    ],
)
def test_flights_stop_at_supported_evidence_and_never_show_a_phantom_floor(segment, end):
    timeline = build_ball_timeline([segment], (10.0, 13.0), 'near')

    if end is None:
        assert timeline['ball'] == timeline['net_crossings'] == []
    else:
        assert timeline['ball'][0]['to_t'] == end
    assert timeline['landing'] is None


def test_manual_landing_time_cuts_off_model_path_without_moving_fit_to_click():
    human = {'kind': 'floor', 't': 11.1, 'court_xy_m': [7.0, 4.0]}

    timeline = build_ball_timeline([_segment()], (10.0, 13.0), 'far', human_landing=human)

    assert timeline['ball'][0]['to_t'] == 11.1
    assert timeline['ball'][0]['fit']['p0_m'] == [6.0, 5.0, 2.0]
    assert timeline['net_crossings'] == []
    assert timeline['landing'] == {'t': 11.1, 'court_xy_m': [2.0, 14.0], 'source': 'human'}


@pytest.mark.parametrize('kind', ['net', 'not_visible', 'none'])
def test_human_non_floor_labels_veto_a_model_landing(kind):
    timeline = build_ball_timeline(
        [_segment()], (10.0, 13.0), 'near', human_landing={'kind': kind, 't': None}
    )

    assert timeline['landing'] is None
    assert timeline['ball'][0]['to_t'] == 11.6


def test_human_landing_never_extends_a_fit_beyond_its_observed_window():
    timeline = build_ball_timeline(
        [_segment(destination='unknown')],
        (10.0, 13.0),
        'near',
        human_landing={'kind': 'floor', 't': 12.1, 'court_xy_m': None},
    )

    assert timeline['ball'][0]['to_t'] == 11.6
    assert timeline['landing'] is None


def _calibration():
    return {
        'image_size': [460, 540],
        'points': [
            {'court': [x, y], 'image': [30 + 40 * x, 510 - 20 * y]}
            for x, y in ((0, 0), (0, 9), (0, 18), (9, 0), (9, 18))
        ],
    }


def _frames():
    near, far = [100, 400, 120, 470, 0.9, 0.0], [140, 180, 160, 230, 0.9, 0.0]
    return [{'f': f, 'p': [near, far] if f != 102 else [near]} for f in range(100, 107)]


def _contact(cid, frame, jersey):
    return {
        'id': cid,
        't': frame / 10,
        'frame': frame,
        'track_id': 1,
        'team': 'own',
        'jersey': jersey,
        'confidence': 0.9,
        'contact_confidence': 0.9,
        'id_confidence': 0.9,
        'candidates': [{'jersey': jersey, 'score': 0.9}],
        'source': 'model',
        'needs_review': False,
        'review_reasons': [],
    }


@pytest.mark.parametrize(
    ('other_jersey', 'reference', 'expected_jersey'),
    [
        ('2', [3.0, 14.0], '2'),
        ('7', [3.0, 14.0], None),
        ('2', [7.0, 14.0], None),
    ],
)
def test_grounded_tracks_leave_gaps_and_abstain_on_conflicting_or_mismatched_identity(
    other_jersey, reference, expected_jersey
):
    contacts = {
        'review_threshold': 0.6,
        'contacts': [_contact(1, 100, '2'), _contact(2, 104, other_jersey)],
    }
    segments = [{'contact_id': i, 'origin': {'court_xy_m': reference}} for i in (1, 2)]

    players, _ = build_players(
        {'frames': _frames(), 'fps': 10, 'frame_step': 1},
        Court(_calibration()),
        contacts,
        segments,
        (10, 10.6),
        'far',
    )

    assert players == [
        {'team': 'opponent', 'jersey': None, 'xy_dm': [[70, 160]] * 4},
        {'team': 'own', 'jersey': expected_jersey, 'xy_dm': [[60, 40], None, [60, 40], [60, 40]]},
    ]


@pytest.mark.parametrize(
    ('kind', 'stale_trajectory'), [('floor', False), ('floor', True), ('not_visible', False)]
)
def test_export_checks_camera_provenance_and_reprojects_human_click(
    tmp_path, teams_dir, dataset, kind, stale_trajectory
):
    match, local_id, model = '01_alpha', 's1-r2', 'synthetic'
    rally_id, video_name = f'{match}:{local_id}', 'set1.mp4'
    manifest = init_manifest(dataset, match, teams_dir)
    manifest['own_team']['jersey_color'] = '#1f3a93'
    manifest['opponent']['jersey_color'] = '#c0392b'
    cal = _calibration()
    manifest['sets'][0].update(
        video_file=video_name, own_side_at_start='far', court_calibration=cal
    )
    manifest['sets'][1]['own_side_at_start'] = 'near'
    manifests = tmp_path / 'manifests'
    write_json(default_manifest_path(dataset, match, manifests), manifest)
    work = tmp_path / 'work'
    cache = work.joinpath(*dataset.split('/'), match)
    window = [10.0, 10.6]
    contacts_path = cache / 'rallies' / f'{local_id}.contacts.json'
    doc = {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match,
        'set_index': 1,
        'video': {'file': video_name, 'fps': 10.0},
        'rally': {'rally_id': rally_id, 'run_window': window},
        'generator': {'models': {'players_ball_touch': model}},
        'review_threshold': 0.6,
        'contacts': [_contact(2, 104, '2')],
    }
    write_json(contacts_path, doc)
    detections = cache / 'detections' / f'{local_id}.json.gz'
    write_detections(
        detections,
        {
            'video': video_name,
            'model': model,
            'window': window,
            'image_size': cal['image_size'],
            'fps': 10.0,
            'frame_step': 1,
            'frames': _frames(),
        },
    )
    camera = cache / 'detections' / f'{local_id}.camera.json'
    write_json(camera, drift_record(rally_id, 10, cal, {'correlation': 0.9}, video=video_name))
    segment = _segment(last_observed=10.6)
    zone = {'region': 'unknown', 'side': None, 'defending': None, 'number': None}
    segment.update(
        origin={'court_xy_m': [3.0, 14.0], 'source': 'toucher_feet', 'zone': zone},
        destination={'kind': 'floor', 'court_xy_m': [6.0, 3.0], 'zone': zone},
        contact_check={'after_floor_contact': False},
    )
    write_json(
        cache / 'rallies' / f'{local_id}.trajectories.json',
        {
            'schema_version': 1,
            'dataset': dataset,
            'match_file': match,
            'set_index': 1,
            'rally': doc['rally'],
            'review_threshold': 0.6,
            'inputs': {
                'contacts_sha256': file_sha256(contacts_path),
                'corrections_sha256': None,
                'detections_sha256': file_sha256(detections),
                'camera_sha256': '0' * 64 if stale_trajectory else file_sha256(camera),
            },
            'camera': {
                'calibration_trusted': True,
                'drift_correlation': 0.9,
                'drift_shift_px': 0.0,
            },
            'segments': [segment],
        },
    )
    video_dir = match_log_path(dataset, match, teams_dir).parent.parent / 'video'
    label = {
        'rally_index': 2,
        'kind': kind,
        'image_px': None,
        'court_xy_m': None,
        'suggestion': None,
        'accepted': False,
    }
    if kind == 'floor':
        label.update(t=10.55, image_px=[190.0, 210.0], court_xy_m=[99.0, 99.0])
    write_json(
        video_dir / f'{match}.landings.json',
        {
            'schema_version': 1,
            'kind': 'va-landings',
            'dataset': dataset,
            'match_file': match,
            'sets': [
                {
                    'set_index': 1,
                    'image_size': cal['image_size'],
                    'landings': [label],
                }
            ],
        },
    )
    warnings = []

    exported = export_court(
        dataset,
        match,
        work_dir=work,
        teams_dir=teams_dir,
        manifests_dir=manifests,
        log=warnings.append,
    )

    (set_entry,) = exported['sets']
    (rally,) = set_entry['rallies']
    assert (rally['rally_id'], rally['t0'], set_entry['video_id']) == (
        local_id,
        10.0,
        'AAAAAAAAAAA',
    )
    if kind == 'floor':
        assert rally['landing'] == {'source': 'human', 't': 10.55, 'court_xy_m': [5.0, 3.0]}
        assert len(rally['players'][0]['xy_dm']) == 3  # No player samples after the floor click.
    else:
        assert rally['landing'] is None
        assert len(rally['players'][0]['xy_dm']) == 4
    if stale_trajectory:
        assert rally['ball'] == [] and rally['players'][1]['jersey'] is None
        assert any('camera record are stale' in warning for warning in warnings)
    else:
        assert rally['ball'][0]['to_t'] == (10.55 if kind == 'floor' else 10.6)
        assert rally['touches'][0]['jersey'] == rally['players'][1]['jersey'] == '2'
        assert warnings == []


def test_next_contact_with_floor_contact_clamps_to_supported_evidence():
    # Post-rally pickup after floor contact: unflagged floor clamps to floor['t'] (12.0),
    # while extrapolated/flagged floor clamps to last_inlier_t (11.6).
    clean = _segment(destination='next_contact', end=13.0, extrapolated=False)
    timeline = build_ball_timeline([clean], (10.0, 13.0), 'near')
    assert timeline['ball'][0]['to_t'] == 12.0

    extrap = _segment(
        destination='next_contact',
        end=13.0,
        last_observed=11.6,
        extrapolated=True,
        reasons=['extrapolated_landing'],
    )
    timeline_extrap = build_ball_timeline([extrap], (10.0, 13.0), 'near')
    assert timeline_extrap['ball'][0]['to_t'] == 11.6


def test_build_players_uses_nearest_frame_when_frame_step_gt_1():
    near = [100, 400, 120, 470, 0.9, 0.0]
    far = [140, 180, 160, 230, 0.9, 0.0]
    frames = [{'f': f, 'p': [near, far]} for f in (100, 102, 104, 106)]
    # Retimed contact lands on odd frame 103 (between sampled 102 and 104, within step=2).
    contacts = {'review_threshold': 0.6, 'contacts': [_contact(1, 103, '2')]}
    segments = [{'contact_id': 1, 'origin': {'court_xy_m': [3.0, 14.0]}}]
    detections = {'frames': frames, 'fps': 10.0, 'frame_step': 2}
    players, marker_points = build_players(
        detections, Court(_calibration()), contacts, segments, (10.0, 10.6), 'far'
    )
    assert 1 in marker_points
    assert any(p['team'] == 'own' and p['jersey'] == '2' for p in players)


def test_touch_markers_keep_all_resolved_sources_and_fall_back_to_ball_xy():
    from video_ai.export_court import _touch_markers

    doc = {
        'review_threshold': 0.6,
        'contacts': [
            {
                'id': 1,
                't': 10.6,
                'team': 'own',
                'jersey': '2',
                'contact_confidence': 0.25,  # below 0.6, MUST still be kept for review/log_aligned
                'source': 'model',
                'needs_review': True,
            },
            {
                'id': 2,
                't': 11.2,
                'team': 'opponent',
                'jersey': None,
                'contact_confidence': 0.3,
                'source': 'model',
                'needs_review': True,
            },
        ],
    }
    segs = [{**_segment(start=10.6, end=11.2, destination='next_contact'), 'contact_id': 1}]
    markers = _touch_markers(
        doc, {}, (10.0, 13.0), 0.0, touch_source='log_aligned', segments=segs, own_side='near'
    )
    assert len(markers) == 2
    assert markers[0]['source'] == 'log_aligned'
    assert markers[0]['jersey'] == '2'
    assert markers[0]['court_xy_m'] == [3.0, 13.0]  # evaluated from outgoing fit at t0=10.6
    assert markers[1]['source'] == 'log_aligned'
    assert markers[1]['jersey'] is None

    # Raw model fallback still filters below review_threshold.
    raw_markers = _touch_markers(
        doc, {}, (10.0, 13.0), 0.0, touch_source='model', segments=segs, own_side='near'
    )
    assert raw_markers == []


def test_export_falls_back_when_resolved_touches_are_stale(tmp_path, teams_dir, dataset):
    from video_ai.resolve_touches import resolve_match

    match, local_id, model = '01_alpha', 's1-r2', 'synthetic'
    rally_id, video_name = f'{match}:{local_id}', 'set1.mp4'
    manifest = init_manifest(dataset, match, teams_dir)
    manifest['own_team']['jersey_color'] = '#1f3a93'
    manifest['opponent']['jersey_color'] = '#c0392b'
    cal = _calibration()
    manifest['sets'][0].update(
        video_file=video_name, own_side_at_start='far', court_calibration=cal
    )
    manifest['sets'][1]['own_side_at_start'] = 'near'
    manifests = tmp_path / 'manifests'
    write_json(default_manifest_path(dataset, match, manifests), manifest)

    work = tmp_path / 'work'
    cache = work.joinpath(*dataset.split('/'), match)
    window = [10.0, 10.6]
    contacts_path = cache / 'rallies' / f'{local_id}.contacts.json'
    doc = {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match,
        'set_index': 1,
        'video': {'file': video_name, 'fps': 10.0},
        'rally': {'rally_id': rally_id, 'run_window': window},
        'generator': {
            'name': 'video_ai.phase1',
            'version': '0.4.2',
            'mode': 'assisted',
            'config_sha': 'abc123def456',
            'models': {'players_ball_touch': model},
            'params': {},
        },
        'review_threshold': 0.6,
        'contacts': [_contact(1, 104, '2')],
    }
    write_json(contacts_path, doc)
    write_detections(
        cache / 'detections' / f'{local_id}.json.gz',
        {
            'video': video_name,
            'model': model,
            'window': window,
            'image_size': cal['image_size'],
            'fps': 10.0,
            'frame_step': 1,
            'frames': _frames(),
        },
    )
    write_json(
        cache / 'detections' / f'{local_id}.camera.json',
        drift_record(rally_id, 10, cal, {'correlation': 0.9}, video=video_name),
    )

    video_dir = match_log_path(dataset, match, teams_dir).parent.parent / 'video'
    review_path = video_dir / f'{match}.touch-review.json'
    review_doc = {
        'kind': 'va-touch-review',
        'schema_version': 1,
        'dataset': dataset,
        'match_file': match,
        'sets': [
            {
                'set_index': 1,
                'fps': 10.0,
                't_offset_s': 0.0,
                'rallies': [
                    {
                        'rally_index': 2,
                        'status': 'complete',
                        'tokens': ['2S+', '12D+', '8E#', '2A#'],
                        'own': [{'t': 10.1}, {'t': 10.2}, {'t': 10.3}, {'t': 10.4}],
                        'own_extra': [],
                        'rival': [],
                    }
                ],
            }
        ],
    }
    write_json(review_path, review_doc)

    # 1. Fresh resolved touches from review -> no warnings, 4 review markers.
    resolve_match(dataset, match, work_dir=work, manifests_dir=manifests, teams_dir=teams_dir)
    warnings = []
    out = export_court(
        dataset,
        match,
        work_dir=work,
        teams_dir=teams_dir,
        manifests_dir=manifests,
        log=warnings.append,
    )
    touches = out['sets'][0]['rallies'][0]['touches']
    assert not any('stale' in w for w in warnings)
    assert len(touches) == 4 and all(t['source'] == 'review' for t in touches)

    # 2. Editing contacts.json without re-resolving -> warns and falls back to raw model.
    edited = {**doc, 'contacts': [_contact(1, 105, '12')]}
    write_json(contacts_path, edited)
    warnings = []
    out = export_court(
        dataset,
        match,
        work_dir=work,
        teams_dir=teams_dir,
        manifests_dir=manifests,
        log=warnings.append,
    )
    touches = out['sets'][0]['rallies'][0]['touches']
    assert any(
        'resolved touches are stale' in w and 'contacts.json changed' in w for w in warnings
    )
    assert len(touches) == 1
    assert (touches[0]['source'], touches[0]['t']) == ('model', 10.5)

    # 3. Re-resolve, then edit touch-review.json -> warns and falls back to raw model.
    resolve_match(
        dataset, match, work_dir=work, manifests_dir=manifests, teams_dir=teams_dir, force=True
    )
    review_doc['sets'][0]['rallies'][0]['own'][3]['t'] = 10.45
    write_json(review_path, review_doc)
    warnings = []
    out = export_court(
        dataset,
        match,
        work_dir=work,
        teams_dir=teams_dir,
        manifests_dir=manifests,
        log=warnings.append,
    )
    touches = out['sets'][0]['rallies'][0]['touches']
    assert any(
        'resolved touches are stale' in w and 'touch-review.json changed' in w for w in warnings
    )
    assert len(touches) == 1
    assert (touches[0]['source'], touches[0]['t']) == ('model', 10.5)

    # 4. --no-review resolved touches alongside a review sidecar stay fresh (not falsely stale).
    resolve_match(
        dataset,
        match,
        work_dir=work,
        manifests_dir=manifests,
        teams_dir=teams_dir,
        use_review=False,
        force=True,
    )
    warnings = []
    out = export_court(
        dataset,
        match,
        work_dir=work,
        teams_dir=teams_dir,
        manifests_dir=manifests,
        log=warnings.append,
    )
    touches = out['sets'][0]['rallies'][0]['touches']
    assert not any('stale' in w for w in warnings)
    assert touches and all(t['source'] == 'log_aligned' for t in touches)

    # 5. Missing raw contacts.json with dangling resolved.json -> warns and skips rally.
    contacts_path.unlink()
    warnings = []
    with pytest.raises(ValueError, match='no usable court evidence'):
        export_court(
            dataset,
            match,
            work_dir=work,
            teams_dir=teams_dir,
            manifests_dir=manifests,
            log=warnings.append,
        )
    assert any('resolved touches are stale' in w and 'missing' in w for w in warnings)
