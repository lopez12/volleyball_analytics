"""Tests for ``eval-touch-review`` (video_ai/touch_review.py): human touch marks vs contacts."""

import copy
import csv
import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from analytics import parse_log
from video_ai import cli
from video_ai.common import write_json
from video_ai.compare import rally_contacts_path
from video_ai.contacts import corrections_path
from video_ai.manifest import default_manifest_path, init_manifest
from video_ai.touch_review import (
    CSV_COLUMNS,
    TouchReviewError,
    court_contact,
    evaluate_touch_review,
    format_touch_review_report,
    gap_zones,
    human_events,
    manifest_offsets,
    run_touch_review,
    scoring_window,
    token_hits,
    touch_review_csv,
)

MATCH = '01_alpha'


def _contact(cid, t, team, jersey=None, conf=0.9, id_conf=None, candidates=None, reasons=()):
    if team == 'own' and jersey is not None and id_conf is None:
        id_conf = 0.9
    reasons = list(reasons)
    if team == 'own' and jersey is None and not reasons:
        reasons = ['low_id_confidence']
    if conf < 0.6 and not reasons:
        reasons = ['low_contact_confidence']
    confidence = conf if id_conf is None else min(conf, id_conf)
    contact = {
        'id': cid,
        't': t,
        'frame': round(t * 60),
        'team': team,
        'jersey': jersey,
        'confidence': confidence,
        'contact_confidence': conf,
        'id_confidence': id_conf,
        'track_id': cid,
        'source': 'model',
        'needs_review': bool(reasons),
        'review_reasons': reasons,
    }
    if candidates is not None:
        contact['candidates'] = candidates
    return contact


def _contacts_doc(rally_id, contacts, set_index=1, run_window=(0.0, 60.0)):
    return {
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': MATCH,
        'set_index': set_index,
        'video': {'file': f'set{set_index}.mp4', 'fps': 60.0},
        'review_threshold': 0.6,
        'rally': {'rally_id': rally_id, 'run_window': list(run_window)},
        'contacts': contacts,
    }


# 01_alpha set 1: r1 2S# @t:1.5-3; r2 2S+ 12D+ 8E# 2A# @t:10-20.5; r3 22R! 2E+ 8A- @t:30-34;
# r4 13R+ 12E# 7A! @t:40-48. Set 2: r1 @won:se @t:5-6; r2 11S- @t:12-14; r3 5S+ 5D+ 12E+ 2A#.
CONTACTS = {
    (1, 1): [_contact(1, 1.62, 'own', '2')],
    # Counts equal (4 own vs 4 own) but the 2nd predicted own is the rival touch: order wrong.
    (1, 2): [
        _contact(1, 11.0, 'own', '2'),
        _contact(2, 12.5, 'own', '12'),
        _contact(3, 14.0, 'opponent'),
        _contact(4, 15.0, 'own', '8'),
        _contact(5, 16.0, 'own', '2'),
    ],
    # correct (jersey ok), correct (own extra, abstained), wrong team, unknown team,
    # missed rival, low-confidence false detection, and one contact outside the window.
    (1, 3): [
        _contact(1, 30.55, 'own', '22'),
        _contact(2, 31.02, 'own', None, id_conf=0.4, candidates=[{'jersey': '2', 'score': 0.4}]),
        _contact(3, 31.6, 'opponent'),
        _contact(4, 32.45, 'unknown', reasons=['unknown_team']),
        _contact(5, 34.0, 'opponent', conf=0.4),
        _contact(6, 40.0, 'opponent'),
    ],
}


def _review():
    return {
        'kind': 'va-touch-review',
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': MATCH,
        'sets': [
            {
                'set_index': 1,
                'fps': 30.0,
                't_offset_s': 0.0,
                'rallies': [
                    {
                        'rally_index': 1,
                        'tokens': ['2S#'],
                        'status': 'complete',
                        'own': [{'t': 1.6}],
                        'own_extra': [],
                        'rival': [],
                        'note': None,
                    },
                    {
                        'rally_index': 2,
                        'tokens': ['2S+', '12D+', '8E#', '2A#'],
                        'status': 'complete',
                        'own': [{'t': 11.0}, {'t': 14.0}, {'t': 15.0}, {'t': 16.0}],
                        'own_extra': [],
                        'rival': [{'t': 12.5}],
                        'note': None,
                    },
                    {
                        'rally_index': 3,
                        'tokens': ['22R!', '2E+', '8A-'],
                        'status': 'complete',
                        'own': [{'t': 30.5}, {'t': 31.5}, {'t': 32.5}],
                        'own_extra': [{'t': 31.0}],
                        'rival': [{'t': 33.5}],
                        'note': None,
                    },
                    {
                        'rally_index': 4,
                        'tokens': ['13R+', '12E#', '7A!'],
                        'status': 'complete',
                        'own': [{'t': 40.5}, {'t': None, 'skip': 'not_visible'}, {'t': 42.0}],
                        'own_extra': [],
                        'rival': [],
                        'note': None,
                    },
                ],
            },
            {
                'set_index': 2,
                'fps': None,
                't_offset_s': 0.0,
                'rallies': [
                    {
                        'rally_index': 1,
                        'tokens': [],
                        'status': 'partial',
                        'own': [],
                        'own_extra': [],
                        'rival': [{'t': 5.2}],
                        'note': None,
                    },
                    {
                        'rally_index': 2,
                        'tokens': ['11S-'],
                        'status': 'complete',
                        'own': [{'t': 12.3}],
                        'own_extra': [],
                        'rival': [],
                        'note': None,
                    },
                ],
            },
        ],
    }


@pytest.fixture
def setup(tmp_path, teams_dir, dataset):
    work = tmp_path / 'work'
    for (set_index, rally_index), contacts in CONTACTS.items():
        rally_id = f'{MATCH}:s{set_index}-r{rally_index}'
        write_json(
            rally_contacts_path(dataset, rally_id, work),
            _contacts_doc(rally_id, contacts, set_index),
        )
    video = teams_dir / 'demo' / 'cup' / 'video'
    video.mkdir()
    review_path = video / f'{MATCH}.touch-review.json'
    write_json(review_path, _review())
    return {
        'work': work,
        'review': review_path,
        'teams': teams_dir,
        'manifests': tmp_path / 'no_manifests',
        'dataset': dataset,
    }


def _run(setup, **kwargs):
    return run_touch_review(
        setup['dataset'],
        MATCH,
        work_dir=setup['work'],
        teams_dir=setup['teams'],
        manifests_dir=setup['manifests'],
        **kwargs,
    )


def _row(report, rally_id):
    return next(r for r in report['rallies'] if r['rally_id'] == rally_id)


def test_human_events_and_window():
    entry = _review()['sets'][0]['rallies'][2]
    events = human_events(entry)
    assert [(e['kind'], e['t'], e['jersey']) for e in events] == [
        ('own', 30.5, '22'),
        ('own_extra', 31.0, None),
        ('own', 31.5, '2'),
        ('own', 32.5, '8'),
        ('rival', 33.5, None),
    ]
    assert scoring_window({'timestamps': [{'start': 30.0, 'end': 34.0}]}, events) == [29.7, 34.3]
    late = [{**events[0], 't': 35.0}]
    assert scoring_window({'timestamps': [{'start': 30.0, 'end': 34.0}]}, late) == [29.7, 35.3]
    assert scoring_window({'timestamps': []}, []) is None
    team_token = {'tokens': ['S#'], 'own': [{'t': 1.0}], 'own_extra': [], 'rival': []}
    assert human_events(team_token)[0]['jersey'] is None


def test_court_filter_matches_export_court():
    assert court_contact({'source': 'human', 'contact_confidence': 0.1}, 0.6)
    assert court_contact({'source': 'model', 'contact_confidence': 0.6}, 0.6)
    assert not court_contact({'source': 'model', 'contact_confidence': 0.59}, 0.6)


def test_buckets_and_categories(setup):
    report = _run(setup)
    b = report['buckets']
    assert b['valid'] == 6
    assert b['clean'] == 4
    assert b['scored'] == 3
    # s1-r4 skips one own token as not_visible: a gap rally (no contacts file here).
    assert b['gap'] == 1
    assert b['complete_with_skips'] == 0
    assert b['partial'] == 1
    assert b['no_detector_output'] == 2
    assert report['lists']['complete_with_skips'] == []
    assert report['lists']['partial'] == ['01_alpha:s2-r1']
    assert report['lists']['no_detector_output'] == ['01_alpha:s1-r4', '01_alpha:s2-r2']
    assert report['warnings'] == []

    r3 = _row(report, '01_alpha:s1-r3')['all']
    assert (r3['correct'], r3['wrong_team'], r3['false_detection'], r3['missed']) == (2, 2, 1, 1)
    assert r3['predictions'] == 5  # the contact at 40.0 is outside the window

    events = [e for e in report['events']['all'] if e['rally_id'] == '01_alpha:s1-r3']
    by_t = {(e['event'], e['t_human'] or e['t_pred']): e for e in events}
    assert by_t[('own', 30.5)]['category'] == 'correct'
    assert by_t[('own_extra', 31.0)]['category'] == 'correct'
    assert by_t[('own', 31.5)]['category'] == 'wrong_team'
    assert by_t[('own', 32.5)]['team_pred'] == 'unknown'
    assert by_t[('rival', 33.5)]['category'] == 'missed'
    assert by_t[('prediction', 34.0)]['category'] == 'false_detection'

    m = report['metrics']['all']
    assert m['categories'] == {
        'correct': 2 + 3 + 1,
        'wrong_team': 2 + 2,
        'false_detection': 1,
        'missed': 1,
        'wrong_team_unknown': 1,
    }
    assert m['human_events'] == 1 + 5 + 5
    assert m['predictions'] == 1 + 5 + 5
    assert m['detection']['0.15']['tp'] == 10
    assert m['detection']['0.15']['precision'] == round(10 / 11, 4)
    assert m['teams']['team_accuracy'] == 0.6
    # Team-agnostic: own r1 1/1, r2 4/4, r3 4/4 matched; opponent: r2 1/1, r3 0/1.
    assert m['teams']['detection_recall'] == {'own': 1.0, 'opponent': 0.5}
    # Team-correct: own matched as own 1 + 3 + 2 of 9; no rival touch predicted opponent.
    assert m['teams']['recall'] == {'own': round(6 / 9, 4), 'opponent': 0.0}
    # own predictions: r1 1, r2 4, r3 2 -> matched same team 1 + 3 + 2.
    assert m['teams']['precision']['own'] == round(6 / 7, 4)
    assert m['teams']['precision']['opponent'] == 0.0
    assert m['teams']['predicted']['unknown'] == 1
    # numbered own matched to own predictions: r1 2S#, r2 2S+ 8E# 2A#, r3 22R!.
    assert m['jersey']['matched_own_numbered'] == 5
    assert m['jersey']['committed_accuracy'] == 1.0
    assert m['jersey']['top1_accuracy'] == 1.0
    assert m['jersey']['abstain_rate'] == 0.0
    assert m['timing']['pairs'] == 10
    assert m['timing']['median_abs_dt_frames'] is not None


def test_order_alignment_shares(setup):
    report = _run(setup)
    r1 = _row(report, '01_alpha:s1-r1')['all']
    r2 = _row(report, '01_alpha:s1-r2')['all']
    r3 = _row(report, '01_alpha:s1-r3')['all']
    assert (r1['own_count_equal'], r1['order_alignment_correct']) == (True, True)
    # Counts equal but the second predicted own is matched to the rival touch.
    assert (r2['own_count_equal'], r2['order_alignment_correct']) == (True, False)
    assert (r3['own_count_equal'], r3['order_alignment_correct']) == (False, False)
    shares = report['metrics']['all']['rally_level']
    assert shares == {
        'own_count_equal_share': round(2 / 3, 4),
        'order_alignment_correct_share': round(1 / 3, 4),
    }


def test_court_prediction_set_drops_low_confidence(setup):
    report = _run(setup)
    court = _row(report, '01_alpha:s1-r3')['court']
    assert court['predictions'] == 4
    assert court['false_detection'] == 0
    assert report['metrics']['court']['categories']['false_detection'] == 0


def test_with_corrections_toggle(setup, dataset):
    contacts = rally_contacts_path(dataset, f'{MATCH}:s1-r3', setup['work'])
    write_json(
        corrections_path(contacts),
        {
            'schema_version': 1,
            'corrections': [{'id': 4, 'team': 'own', 'jersey': '8'}, {'id': 5, 'delete': True}],
        },
    )
    raw = _row(_run(setup), '01_alpha:s1-r3')['all']
    assert (raw['correct'], raw['wrong_team'], raw['false_detection']) == (2, 2, 1)
    fixed_report = _run(setup, use_corrections=True)
    fixed = _row(fixed_report, '01_alpha:s1-r3')['all']
    assert (fixed['correct'], fixed['wrong_team'], fixed['false_detection']) == (3, 1, 0)
    assert fixed_report['with_corrections'] is True


def _evaluate(review, offsets, shift=0.0):
    replay = parse_log(setup_log())['replay']
    docs = {
        key: _contacts_doc(
            f'{MATCH}:s{key[0]}-r{key[1]}',
            [{**c, 't': round(c['t'] + shift, 3)} for c in contacts],
            key[0],
        )
        for key, contacts in CONTACTS.items()
    }
    return evaluate_touch_review(
        review, replay, lambda s, r: (docs.get((s, r)), None), offsets, MATCH
    )


def setup_log():
    from video_ai.tests.conftest import LOGS

    return LOGS[MATCH]


def test_offset_conversion_and_mismatch_skip():
    base = _evaluate(_review(), {})
    review = _review()
    review['sets'][0]['t_offset_s'] = 0.5
    review['sets'][1]['t_offset_s'] = 0.5
    shifted = _evaluate(review, {1: 0.5, 2: 0.5}, shift=0.5)
    assert shifted['metrics']['all']['categories'] == base['metrics']['all']['categories']
    assert shifted['metrics']['all']['timing'] == base['metrics']['all']['timing']

    mismatch = _evaluate(_review(), {1: 0.5})
    assert [s['set'] for s in mismatch['skipped_sets']] == [1]
    assert 'differs from the manifest t_offset_s' in mismatch['skipped_sets'][0]['reason']
    assert mismatch['buckets']['scored'] == 0


def test_invalid_rallies_are_not_used(setup):
    review = _review()
    review['sets'][0]['rallies'][0]['tokens'] = ['2S+']  # stale
    write_json(setup['review'], review)
    report = _run(setup)
    assert any('stale' in msg for msg, _ in report['warnings'])
    assert '01_alpha:s1-r1' not in [r['rally_id'] for r in report['rallies']]
    assert report['buckets']['scored'] == 2


def test_unusable_inputs_raise(setup):
    setup['review'].unlink()
    with pytest.raises(TouchReviewError, match='not found'):
        _run(setup)
    setup['review'].write_text('{"kind": "va-touch-review"}', encoding='utf-8')
    with pytest.raises(TouchReviewError, match='schema_version'):
        _run(setup)
    review = _review()
    review['sets'] = [review['sets'][1]]
    write_json(setup['review'], review)
    with pytest.raises(TouchReviewError, match='no scorable rally') as info:
        _run(setup)
    assert info.value.report['buckets']['no_detector_output'] == 1


def test_bad_contacts_listed_not_scored(setup, dataset):
    path = rally_contacts_path(dataset, f'{MATCH}:s1-r1', setup['work'])
    path.write_text('{"schema_version": 1}', encoding='utf-8')
    report = _run(setup)
    assert report['buckets']['contacts_error'] == 1
    assert report['lists']['contacts_error'][0].startswith('01_alpha:s1-r1: unusable contacts')


def test_csv_columns(setup):
    text = touch_review_csv(_run(setup))
    rows = list(csv.reader(io.StringIO(text)))
    assert tuple(rows[0]) == CSV_COLUMNS
    assert len(rows) == 1 + 11 + 1  # 11 human events + 1 unmatched prediction


def _cli(setup, *extra):
    argv = [
        'eval-touch-review',
        '--dataset',
        setup['dataset'],
        '--match',
        MATCH,
        '--review',
        str(setup['review']),
        '--work-dir',
        str(setup['work']),
        '--manifests-dir',
        str(setup['manifests']),
        *extra,
    ]
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def test_cli_report_outputs_and_refuse_overwrite(setup, tmp_path, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    json_path, csv_path = tmp_path / 'r.json', tmp_path / 'r.csv'
    code, out, err = _cli(setup, '--json', str(json_path), '--csv', str(csv_path))
    assert code == 0, err
    assert 'eval-touch-review demo/cup 01_alpha (raw model)' in out
    assert '[all]' in out and '[court]' in out and '[aligned]' in out
    assert '01_alpha:s1-r2' in out
    assert 'partial (not scored): 1' in out
    report = json.loads(json_path.read_text(encoding='utf-8'))
    for key in ('detection', 'teams', 'jersey', 'timing', 'rally_level', 'categories'):
        assert key in report['metrics']['all']
        assert key in report['metrics']['court']
        assert key in report['metrics']['aligned']
        assert key in report['metrics_clean']['all']
    assert csv_path.read_text(encoding='utf-8').startswith(','.join(CSV_COLUMNS))

    before = json_path.read_text(encoding='utf-8')
    code, _, err = _cli(setup, '--json', str(json_path))
    assert code == 1 and 'already exists' in err
    code, _, err = _cli(setup, '--csv', str(csv_path))
    assert code == 1 and 'already exists' in err
    assert json_path.read_text(encoding='utf-8') == before


def test_cli_missing_sidecar_exits_1(setup, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    setup['review'].unlink()
    code, _, err = _cli(setup)
    assert code == 1
    assert 'touch review sidecar not found' in err


def test_review_doc_is_not_mutated(setup):
    review = _review()
    snapshot = copy.deepcopy(review)
    _evaluate(review, {})
    assert review == snapshot


def _evaluate_with(review, docs, log=None, offsets=None, match_file=MATCH, dataset=None):
    replay = parse_log(log or setup_log())['replay']
    return evaluate_touch_review(
        review,
        replay,
        lambda s, r: (docs.get((s, r)), None),
        offsets or {},
        match_file,
        dataset,
    )


def _r4_review(own, status='complete'):
    review = _review()
    review['sets'] = [review['sets'][0]]
    review['sets'][0]['rallies'] = [
        {
            'rally_index': 4,
            'tokens': ['13R+', '12E#', '7A!'],
            'status': status,
            'own': own,
            'own_extra': [],
            'rival': [],
            'note': None,
        }
    ]
    return review


def test_jersey_abstained_committed_wrong_and_top1_fallback():
    # r4 is 13R+ 12E# 7A!: no own_extra, so every own contact is matched to a numbered token.
    review = _r4_review([{'t': 40.5}, {'t': 41.2}, {'t': 42.0}])
    contacts = [
        # abstained, top-1 candidate correct (13)
        _contact(1, 40.5, 'own', None, id_conf=0.4, candidates=[{'jersey': '13', 'score': 0.4}]),
        # committed but wrong (token is 12)
        _contact(2, 41.2, 'own', '7'),
        # abstained, no candidates -> top-1 wrong
        _contact(3, 42.0, 'own', None, id_conf=0.3),
    ]
    docs = {(1, 4): _contacts_doc(f'{MATCH}:s1-r4', contacts)}
    j = _evaluate_with(review, docs)['metrics']['all']['jersey']
    assert j['matched_own_numbered'] == 3
    assert j['committed'] == 1
    assert j['committed_wrong'] == 1
    assert j['committed_accuracy'] == 0.0
    assert j['abstain_rate'] == round(2 / 3, 4)
    assert j['top1_accuracy'] == round(1 / 3, 4)


def test_dt_sign_is_pred_minus_human():
    review = _r4_review([{'t': 40.5}, {'t': 41.2}, {'t': 42.0}])
    contacts = [
        _contact(1, 40.6, 'own', '13'),
        _contact(2, 41.3, 'own', '12'),
        _contact(3, 42.1, 'own', '7'),
    ]
    docs = {(1, 4): _contacts_doc(f'{MATCH}:s1-r4', contacts)}
    report = _evaluate_with(review, docs)
    assert [e['dt'] for e in report['events']['all']] == [0.1, 0.1, 0.1]
    timing = report['metrics']['all']['timing']
    assert timing['mean_dt'] == pytest.approx(0.1)
    # fps 30 -> 0.1 s is 3 frames.
    assert timing['median_abs_dt_frames'] == pytest.approx(3.0)


@pytest.mark.parametrize('fps', [None, float('inf'), float('nan'), True, 0])
def test_unusable_fps_gives_no_frame_timing(fps):
    review = _r4_review([{'t': 40.5}, {'t': 41.2}, {'t': 42.0}])
    review['sets'][0]['fps'] = fps
    contacts = [_contact(1, 40.6, 'own', '13')]
    docs = {(1, 4): _contacts_doc(f'{MATCH}:s1-r4', contacts)}
    timing = _evaluate_with(review, docs)['metrics']['all']['timing']
    assert timing['pairs'] == 1
    assert timing['median_abs_dt_frames'] is None


def test_duplicate_set_index_uses_first_entry():
    review = _review()
    review['sets'].append({'set_index': 1})
    review['sets'].append({**copy.deepcopy(review['sets'][0]), 't_offset_s': 9.0, 'fps': 1.0})
    report = _evaluate(review, {})
    assert any('duplicate set_index 1' in msg for msg, _ in report['warnings'])
    assert report['skipped_sets'] == []
    assert report['buckets']['scored'] == 3
    assert report['metrics']['all'] == _evaluate(_review(), {})['metrics']['all']


def test_log_mismatch_skip_is_complete_with_skips():
    review = _r4_review([{'t': 40.5}, {'t': None, 'skip': 'log_mismatch'}, {'t': 42.0}])
    docs = {(1, 4): _contacts_doc(f'{MATCH}:s1-r4', [_contact(1, 40.5, 'own', '13')])}
    report = _evaluate_with(review, docs)
    assert report['buckets']['complete_with_skips'] == 1
    assert report['lists']['complete_with_skips'] == [f'{MATCH}:s1-r4']
    assert report['buckets']['scored'] == 0


NO_TS_LOG = '@set: 1-0\n@youtube: https://youtu.be/AAAAAAAAAAA\n@won:se\n'


def _touchless_review(rival):
    return {
        'kind': 'va-touch-review',
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': MATCH,
        'sets': [
            {
                'set_index': 1,
                'fps': 30.0,
                't_offset_s': 0.0,
                'rallies': [
                    {
                        'rally_index': 1,
                        'tokens': [],
                        'status': 'complete',
                        'own': [],
                        'own_extra': [],
                        'rival': rival,
                        'note': None,
                    }
                ],
            }
        ],
    }


def test_no_window_bucket_and_summary():
    docs = {(1, 1): _contacts_doc(f'{MATCH}:s1-r1', [_contact(1, 5.0, 'opponent')])}
    report = _evaluate_with(_touchless_review([]), docs, log=NO_TS_LOG)
    assert report['buckets']['clean'] == 1
    assert report['buckets']['no_window'] == 1
    assert report['lists']['no_window'] == [f'{MATCH}:s1-r1']
    assert report['buckets']['scored'] == 0
    text = format_touch_review_report(report)
    assert 'no window 1)' in text
    assert 'no @t: window and no marks: 1' in text


def test_touchless_rally_scores_rival_marks():
    # Set 2 r1 of 01_alpha is a touchless @won:se rally (@t:5-6) with one rival serve mark.
    review = _review()
    review['sets'] = [review['sets'][1]]
    review['sets'][0]['rallies'] = [{**review['sets'][0]['rallies'][0], 'status': 'complete'}]
    docs = {
        (2, 1): _contacts_doc(
            f'{MATCH}:s2-r1', [_contact(1, 5.25, 'opponent'), _contact(2, 5.8, 'own', '2')], 2
        )
    }
    report = _evaluate_with(review, docs)
    assert report['buckets']['scored'] == 1
    row = _row(report, f'{MATCH}:s2-r1')['all']
    assert (row['correct'], row['false_detection'], row['human_own']) == (1, 1, 0)
    assert row['own_count_equal'] is False
    m = report['metrics']['all']
    assert m['teams']['recall']['opponent'] == 1.0
    assert m['teams']['recall']['own'] is None


def test_sidecar_match_file_or_dataset_mismatch_refused():
    review = _review()
    review['match_file'] = '02_beta'
    with pytest.raises(TouchReviewError, match="match_file '02_beta'"):
        _evaluate_with(review, {})
    review = _review()
    del review['match_file']
    with pytest.raises(TouchReviewError, match='match_file None'):
        _evaluate_with(review, {})
    review = _review()
    with pytest.raises(TouchReviewError, match="dataset 'demo/cup'"):
        _evaluate_with(review, {}, dataset='demo/other')
    review = _review()
    review['dataset'] = None
    _evaluate_with(review, {}, dataset='demo/cup')  # null dataset is accepted


def test_run_refuses_sidecar_for_other_match(setup):
    review = _review()
    review['match_file'] = '02_beta'
    write_json(setup['review'], review)
    with pytest.raises(TouchReviewError, match='not .01_alpha.'):
        _run(setup)


@pytest.mark.parametrize(
    'field, value, fragment',
    [
        ('dataset', 'demo/other', 'is for dataset'),
        ('match_file', '02_beta', 'is for match_file'),
        ('rally', {'rally_id': f'{MATCH}:s1-r2', 'run_window': [0.0, 60.0]}, 'is for rally'),
    ],
)
def test_load_rally_rejects_misplaced_contacts(setup, dataset, field, value, fragment):
    rally_id = f'{MATCH}:s1-r1'
    other = setup['teams'] / 'demo' / 'other'
    other.mkdir()
    team_json = (setup['teams'] / 'demo' / 'cup' / 'team.json').read_text(encoding='utf-8')
    (other / 'team.json').write_text(team_json, encoding='utf-8')
    doc = _contacts_doc(rally_id, CONTACTS[(1, 1)])
    doc[field] = value
    write_json(rally_contacts_path(dataset, rally_id, setup['work']), doc)
    report = _run(setup)
    assert report['buckets']['contacts_error'] == 1
    assert fragment in report['lists']['contacts_error'][0]


def test_offset_mismatch_reason_names_default_when_no_manifest_set():
    review = _review()
    review['sets'][1]['t_offset_s'] = 0.5
    report = _evaluate(review, {1: 0.0})
    assert [s['set'] for s in report['skipped_sets']] == [2]
    assert 'default t_offset_s (no manifest set)' in report['skipped_sets'][0]['reason']


def test_manifest_offsets_reads_a_real_manifest(tmp_path, teams_dir, dataset):
    manifests = tmp_path / 'manifests'
    assert manifest_offsets(dataset, MATCH, manifests, teams_dir) == {}
    manifest = init_manifest(dataset, MATCH, teams_dir)
    manifest['own_team']['jersey_color'] = '#1f3a93'
    manifest['opponent']['jersey_color'] = '#c0392b'
    for entry in manifest['sets']:
        entry['own_side_at_start'] = 'near'
    write_json(default_manifest_path(dataset, MATCH, manifests), manifest)
    assert manifest_offsets(dataset, MATCH, manifests, teams_dir) == {1: 0.0, 2: 0.0}
    manifest['sets'][0]['own_side_at_start'] = 'sideways'
    write_json(default_manifest_path(dataset, MATCH, manifests), manifest)
    with pytest.raises(TouchReviewError):
        manifest_offsets(dataset, MATCH, manifests, teams_dir)


def test_cli_rejects_same_json_and_csv_path(setup, tmp_path, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    out = tmp_path / 'r.out'
    code, _, err = _cli(setup, '--json', str(out), '--csv', str(out))
    assert code == 1 and 'must be different files' in err
    assert not out.exists()
    alias = tmp_path / 'sub' / '..' / 'r.out'
    code, _, err = _cli(setup, '--json', str(out), '--csv', str(alias), '--force')
    assert code == 1 and 'must be different files' in err
    assert not out.exists()


def test_cli_force_overwrites(setup, tmp_path, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    json_path, csv_path = tmp_path / 'r.json', tmp_path / 'r.csv'
    json_path.write_text('old', encoding='utf-8')
    csv_path.write_text('old', encoding='utf-8')
    code, out, err = _cli(setup, '--json', str(json_path), '--csv', str(csv_path), '--force')
    assert code == 0, err
    assert f'wrote {json_path}' in out and f'wrote {csv_path}' in out
    assert json.loads(json_path.read_text(encoding='utf-8'))['match_file'] == MATCH
    assert csv_path.read_text(encoding='utf-8').startswith(','.join(CSV_COLUMNS))


def test_cli_csv_write_failure_exits_1(setup, tmp_path, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    monkeypatch.setattr(cli, '_write_text', lambda *a, **k: False)
    code, out, _ = _cli(setup, '--csv', str(tmp_path / 'r.csv'))
    assert code == 1
    assert 'wrote' not in out


def _gap_docs():
    return {
        (1, 4): _contacts_doc(
            f'{MATCH}:s1-r4',
            [
                _contact(1, 40.5, 'own', '13'),
                _contact(2, 41.2, 'own', '12'),  # inside the not_visible gap, unpaired
                _contact(3, 42.02, 'own', '7'),
                _contact(4, 45.0, 'opponent'),  # outside the gap: still a false detection
            ],
        )
    }


def test_gap_zones_ignore_unpaired_predictions_and_skipped_token():
    review = _r4_review([{'t': 40.5}, {'t': None, 'skip': 'not_visible'}, {'t': 42.0}])
    report = _evaluate_with(review, _gap_docs())
    assert report['buckets']['gap'] == 1
    assert report['buckets']['scored'] == 1
    row = _row(report, f'{MATCH}:s1-r4')
    assert row['scope'] == 'gap'
    assert row['gap_zones'] == [[40.5, 42.0]]
    r = row['all']
    assert (r['correct'], r['false_detection'], r['missed'], r['ignored']) == (2, 1, 0, 1)
    m = report['metrics']['all']
    # The skipped 12E# is not a missed event; the prediction at 41.2 is not counted.
    assert m['human_events'] == 2
    assert m['predictions'] == 3
    assert m['ignored_predictions'] == 1
    assert m['categories']['false_detection'] == 1
    assert m['categories']['missed'] == 0
    assert m['detection']['0.15']['precision'] == round(2 / 3, 4)
    events = [(e['t_pred'], e['category']) for e in report['events']['all'] if e['t_human'] is None]
    assert events == [(41.2, 'ignored'), (45.0, 'false_detection')]
    # Clean-only scope keeps the previous behaviour: the gap rally is not scored there.
    assert report['metrics_clean']['all']['human_events'] == 0


def test_gap_zone_open_ended_when_first_token_skipped():
    review = _r4_review([{'t': None, 'skip': 'not_visible'}, {'t': 41.5}, {'t': 42.0}])
    report = _evaluate_with(review, _gap_docs())
    row = _row(report, f'{MATCH}:s1-r4')
    assert row['gap_zones'] == [[None, 41.5]]  # open start serialised as null
    json.dumps(report, allow_nan=False)
    # 40.5 and 41.2 precede the first marked own touch: neither is a false detection.
    assert row['all']['ignored'] == 2


def test_log_mismatch_still_excludes_rally_with_both_skip_kinds():
    review = _r4_review(
        [{'t': 40.5}, {'t': None, 'skip': 'not_visible'}, {'t': None, 'skip': 'log_mismatch'}]
    )
    report = _evaluate_with(review, _gap_docs())
    assert report['buckets']['complete_with_skips'] == 1
    assert report['buckets']['scored'] == 0


def test_aligned_set_token_metric_vs_count_order():
    # 22R! 2E+ 8A- @lost: a rival touch labelled own sits before our reception, so the
    # count-order baseline is off by one while the aligner relabels it as the rival serve.
    review = _review()
    review['sets'] = [review['sets'][0]]
    entry = copy.deepcopy(review['sets'][0]['rallies'][2])
    entry['own_extra'] = []
    entry['rival'] = [{'t': 29.0}]
    review['sets'][0]['rallies'] = [entry]
    docs = {
        (1, 3): _contacts_doc(
            f'{MATCH}:s1-r3',
            [
                _contact(1, 29.0, 'own', '5'),
                _contact(2, 30.5, 'own', '22'),
                _contact(3, 31.5, 'own', '2'),
                _contact(4, 32.5, 'own', '8'),
            ],
        )
    }
    report = _evaluate_with(review, docs)
    assert report['metrics']['all']['tokens'] == {'marked': 3, 'hit': 0, 'accuracy': 0.0}
    assert report['metrics']['aligned']['tokens'] == {'marked': 3, 'hit': 3, 'accuracy': 1.0}
    assert report['metrics']['aligned']['teams']['team_accuracy'] == 1.0
    text = format_touch_review_report(report)
    assert '[aligned]' in text


def _align_cli(setup, *extra):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(
            [
                'align-contacts',
                '--dataset',
                setup['dataset'],
                '--match',
                MATCH,
                '--work-dir',
                str(setup['work']),
                '--manifests-dir',
                str(setup['manifests']),
                *extra,
            ]
        )
    return code, out.getvalue(), err.getvalue()


def test_cli_align_contacts_writes_beside_contacts(setup, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    code, out, err = _align_cli(setup)
    assert code == 0, err
    assert out.count('tokens aligned') == 3
    path = rally_contacts_path(setup['dataset'], f'{MATCH}:s1-r3', setup['work'])
    aligned = json.loads(path.with_name('s1-r3.aligned.json').read_text(encoding='utf-8'))
    assert aligned['kind'] == 'va-aligned-contacts'
    assert aligned['schema_version'] == 1
    assert aligned['rally_id'] == f'{MATCH}:s1-r3'
    assert aligned['aligner']['name'] == 'log_align'
    assert aligned['log']['tokens'] == ['22R!', '2E+', '8A-']
    assert aligned['inputs']['contacts'] == 's1-r3.contacts.json'
    assert len(aligned['inputs']['contacts_sha256']) == 64
    assert [t['token'] for t in aligned['tokens']] == ['22R!', '2E+', '8A-']
    assert all(c['t'] == c['t_log'] for c in aligned['contacts'])  # no manifest: offset 0
    assert {d['reason'] for d in aligned['dropped']} <= {'outside_window', 'unaligned'}

    code, _, err = _align_cli(setup, '--rally', 's1-r3')
    assert code == 1 and 'already exists' in err
    code, out, err = _align_cli(setup, '--rally', 's1-r3', '--force')
    assert code == 0, err
    assert out.count('tokens aligned') == 1


def test_cli_align_contacts_unknown_rally_exits_1(setup, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    code, _, err = _align_cli(setup, '--rally', 's9-r9')
    assert code == 1 and 'no contacts file for s9-r9' in err


def test_count_order_token_hits_stay_positional_in_gap_rally():
    # Regression (review of #101): the detector found the touch the reviewer could not see;
    # count order must still give the i-th own prediction to token i.
    entry = _r4_review([{'t': 40.5}, {'t': None, 'skip': 'not_visible'}, {'t': 42.0}])
    entry = entry['sets'][0]['rallies'][0]
    preds = [{'t': t, 'team': 'own'} for t in (40.5, 41.2, 42.02)]
    assert token_hits(entry, preds, 'count_order') == (2, 2)
    review = _r4_review([{'t': 40.5}, {'t': None, 'skip': 'not_visible'}, {'t': 42.0}])
    docs = {
        (1, 4): _contacts_doc(
            f'{MATCH}:s1-r4',
            [_contact(1, 40.5, 'own', '13'), _contact(2, 41.2, 'own'), _contact(3, 42.02, 'own')],
        )
    }
    report = _evaluate_with(review, docs)
    row = _row(report, f'{MATCH}:s1-r4')['all']
    assert (row['token_hit'], row['token_marked'], row['ignored']) == (2, 2, 1)
    assert row['predictions'] == 2  # the ignored gap prediction is not counted
    assert report['metrics']['all']['predictions'] == 2


def test_all_skipped_rally_is_not_scored():
    review = _r4_review([{'t': None, 'skip': 'not_visible'}] * 3)
    report = _evaluate_with(review, _gap_docs())
    assert report['buckets']['gap'] == 0
    assert report['buckets']['complete_with_skips'] == 1
    assert report['buckets']['scored'] == 0
    assert _row(report, f'{MATCH}:s1-r4')['scope'] is None


def test_consecutive_and_trailing_skips_share_a_zone():
    entry = {'own': [{'t': 40.5}, {'t': None, 'skip': 'not_visible'}] + [{'t': None}]}
    entry['own'][2] = {'t': None, 'skip': 'not_visible'}
    zones = gap_zones(entry)
    assert len(zones) == 1 and zones[0][0] == 40.5 and zones[0][1] == float('inf')
    review = _r4_review([{'t': 40.5}, {'t': None, 'skip': 'not_visible'}] * 1 + [entry['own'][2]])
    report = _evaluate_with(review, _gap_docs())
    row = _row(report, f'{MATCH}:s1-r4')
    assert row['gap_zones'] == [[40.5, None]]
    # Everything after the last marked own touch that the matcher leaves unpaired is ignored.
    assert row['all']['false_detection'] == 0 and row['all']['ignored'] == 3


def test_rival_and_extra_marks_inside_a_gap_are_scored():
    review = _r4_review([{'t': 40.5}, {'t': None, 'skip': 'not_visible'}, {'t': 42.0}])
    entry = review['sets'][0]['rallies'][0]
    entry['rival'] = [{'t': 41.0}]
    entry['own_extra'] = [{'t': 41.6}]
    docs = {
        (1, 4): _contacts_doc(
            f'{MATCH}:s1-r4',
            [
                _contact(1, 40.5, 'own', '13'),
                _contact(2, 41.0, 'opponent'),
                _contact(3, 42.0, 'own', '7'),
            ],
        )
    }
    report = _evaluate_with(review, docs)
    row = _row(report, f'{MATCH}:s1-r4')['all']
    # The rival mark in the gap is matched; the extra own mark in the gap is a miss.
    assert (row['correct'], row['missed'], row['ignored']) == (3, 1, 0)


def test_metrics_clean_excludes_gap_rally_in_mixed_report(setup, dataset):
    rally_id = f'{MATCH}:s1-r4'
    write_json(rally_contacts_path(dataset, rally_id, setup['work']), _gap_docs()[(1, 4)])
    report = _run(setup)
    assert report['buckets']['scored'] == 4
    assert report['metrics']['all']['human_events'] == 11 + 2
    assert report['metrics_clean']['all']['human_events'] == 11
    assert report['metrics']['all']['ignored_predictions'] == 1
    assert report['metrics_clean']['all']['ignored_predictions'] == 0
    rows = list(csv.reader(io.StringIO(touch_review_csv(report))))
    category = CSV_COLUMNS.index('category')
    assert [r[category] for r in rows[1:]].count('ignored') == 1


def test_cli_align_contacts_offset_and_corrections(setup, dataset, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    # Manifest validation still rejects non-zero offsets, so feed one through the lookup
    # to cover the local -> log time-base conversion.
    monkeypatch.setattr('video_ai.align_contacts.manifest_offsets', lambda *a, **k: {1: 2.0})
    contacts = rally_contacts_path(dataset, f'{MATCH}:s1-r3', setup['work'])
    doc = _contacts_doc(f'{MATCH}:s1-r3', [{**c, 't': c['t'] + 2.0} for c in CONTACTS[(1, 3)]])
    doc['generator'] = {'version': 'test', 'config_sha': 'abc123'}
    write_json(contacts, doc)
    write_json(
        corrections_path(contacts),
        {'schema_version': 1, 'corrections': [{'id': 1, 'delete': True}]},
    )
    out_path = contacts.with_name('s1-r3.aligned.json')

    code, _, err = _align_cli(setup, '--rally', 's1-r3')
    assert code == 0, err
    aligned = json.loads(out_path.read_text(encoding='utf-8'))
    assert aligned['t_offset_s'] == 2.0
    assert aligned['rally_index'] == 3 and aligned['set_index'] == 1
    assert aligned['inputs']['config_sha'] == 'abc123'
    assert aligned['inputs']['corrections'] == corrections_path(contacts).name
    assert all(abs(c['t'] - c['t_log'] - 2.0) < 1e-6 for c in aligned['contacts'])
    assert all(c['detector_source'] == 'model' for c in aligned['contacts'])
    ids = {c['contact_id'] for c in aligned['contacts']} | {
        d['contact_id'] for d in aligned['dropped']
    }
    assert 1 not in ids  # deleted by the correction

    code, _, err = _align_cli(setup, '--rally', 's1-r3', '--no-corrections', '--force')
    assert code == 0, err
    aligned = json.loads(out_path.read_text(encoding='utf-8'))
    assert aligned['inputs']['corrections'] is None
    ids = {c['contact_id'] for c in aligned['contacts']} | {
        d['contact_id'] for d in aligned['dropped']
    }
    assert 1 in ids


def test_cli_align_contacts_bad_dataset_exits_1(setup, monkeypatch):
    monkeypatch.setattr('video_ai.common.TEAMS_DIR', setup['teams'])
    code, _, err = _align_cli({**setup, 'dataset': '../escape'})
    assert code == 1 and err.startswith('align-contacts:')
