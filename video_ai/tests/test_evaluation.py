import pytest

from video_ai.common import ERROR
from video_ai.evaluation import (
    evaluate_contacts,
    format_trajectory_review,
    load_gold,
    match_events,
    summarize_trajectory_review,
    weak_label_report,
)

ROSTER = {'2', '5', '7', '8', '11', '12', '13', '22'}


def test_matching_maximizes_pairs_before_minimizing_error():
    # A greedy "smallest error first" pass would pair 0.2 with 0.1 and match only once.
    assert match_events([0.0, 0.2], [0.1, 0.32], 0.15) == [(0, 0), (1, 1)]
    assert match_events([1.0], [0.9, 1.05], 0.15) == [(0, 1)]
    assert match_events([1.0, 2.0], [5.0], 0.15) == []
    assert match_events([], [1.0], 0.15) == []


def _c(cid, t, team='own', jersey=None, candidates=None, needs_review=False):
    return {
        'id': cid,
        't': t,
        'team': team,
        'jersey': jersey,
        'candidates': candidates or [],
        'needs_review': needs_review,
    }


def test_detection_and_identity_metrics():
    gold = [
        {'line': 2, 'set': 1, 't': 10.0, 'team': 'own', 'jersey': '2'},
        {'line': 3, 'set': 1, 't': 12.0, 'team': 'opponent', 'jersey': None},
        {'line': 4, 'set': 1, 't': 14.0, 'team': 'own', 'jersey': '5'},
        {'line': 5, 'set': 1, 't': 16.0, 'team': 'own', 'jersey': '8'},
        {'line': 6, 'set': 1, 't': 18.0, 'team': 'own', 'jersey': '12'},
        {'line': 7, 'set': 2, 't': 1.0, 'team': 'own', 'jersey': '2'},
    ]
    doc = {
        'set_index': 1,
        'contacts': [
            _c(1, 10.10, jersey='2'),
            _c(2, 12.05, team='opponent'),
            _c(3, 14.20, candidates=[{'jersey': '5', 'score': 0.5}], needs_review=True),
            _c(4, 16.02, jersey='13'),
            _c(5, 17.98, candidates=[{'jersey': '12', 'score': 0.4}], needs_review=True),
            _c(6, 20.00, jersey='2'),
        ],
    }
    report = evaluate_contacts(gold, doc)
    assert report['window'] == [9.0, 19.0]
    assert (report['gold_contacts'], report['pred_contacts']) == (5, 5)
    det = report['detection']
    assert (det['0.05']['tp'], det['0.15']['tp'], det['0.30']['tp']) == (3, 4, 5)
    assert (det['0.15']['precision'], det['0.15']['recall'], det['0.15']['f1']) == (0.8, 0.8, 0.8)
    ident = report['identity']
    assert ident['team_accuracy'] == 1.0
    assert ident['matched_own'] == 3
    assert ident['top1_jersey_accuracy'] == 0.6667
    assert ident['committed_jersey_accuracy'] == 0.5
    assert ident['abstain_rate'] == 0.3333
    assert (ident['wrong_identities'], ident['review_coverage']) == (2, 0.5)
    assert ident['unflagged_wrong'] == [{'t': 16.02, 'gold_line': 5, 'id': 4}]

    wide = evaluate_contacts(gold, doc, window=(0.0, 30.0))
    assert wide['pred_contacts'] == 6
    with pytest.raises(ValueError, match='no contacts for set 3'):
        evaluate_contacts(gold, {**doc, 'set_index': 3})


def test_wrong_team_on_an_own_contact_is_wrong_not_abstained():
    gold = [
        {'line': 2, 'set': 1, 't': 10.0, 'team': 'own', 'jersey': '2'},
        {'line': 3, 'set': 1, 't': 12.0, 'team': 'own', 'jersey': '5'},
        {'line': 4, 'set': 1, 't': 14.0, 'team': 'own', 'jersey': '8'},
        {'line': 5, 'set': 1, 't': 16.0, 'team': 'own', 'jersey': '12'},
        {'line': 6, 'set': 1, 't': 18.0, 'team': 'opponent', 'jersey': None},
    ]
    doc = {
        'set_index': 1,
        'contacts': [
            _c(1, 10.0, jersey='2'),
            _c(2, 12.0),
            _c(3, 14.0, team='opponent'),
            _c(4, 16.0, team='unknown', needs_review=True),
            _c(5, 18.0, jersey='7'),
        ],
    }
    ident = evaluate_contacts(gold, doc)['identity']
    assert (ident['matched'], ident['matched_own']) == (5, 4)
    assert ident['team_accuracy'] == 0.4
    assert ident['committed_jersey_accuracy'] == 1.0
    assert ident['abstain_rate'] == 0.25
    assert ident['own_wrong_team'] == 2
    assert ident['top1_jersey_accuracy'] == 0.25
    assert (ident['wrong_identities'], ident['review_coverage']) == (4, 0.25)
    assert [item['id'] for item in ident['unflagged_wrong']] == [2, 3, 5]


def test_f1_comes_from_raw_counts():
    # One gold contact and six predictions: P 1/6 and R 1 round to an F1 of 0.2858 when it is
    # computed from the rounded ratios; from the counts it is 2 / 7 = 0.2857.
    gold = [{'line': 2, 'set': 1, 't': 10.0, 'team': 'own', 'jersey': '2'}]
    times = (9.1, 9.4, 9.7, 10.0, 10.4, 10.7)
    doc = {'set_index': 1, 'contacts': [_c(i, t, jersey='2') for i, t in enumerate(times, 1)]}
    for det in evaluate_contacts(gold, doc)['detection'].values():
        assert (det['tp'], det['precision'], det['recall'], det['f1']) == (1, 0.1667, 1.0, 0.2857)

    empty = evaluate_contacts(gold, doc, window=(30.0, 40.0))['detection']['0.15']
    assert (empty['precision'], empty['recall'], empty['f1']) == (None, None, None)
    no_gold = evaluate_contacts(gold, doc, window=(9.0, 9.5))['detection']['0.15']
    assert (no_gold['precision'], no_gold['recall'], no_gold['f1']) == (0.0, None, 0.0)


@pytest.mark.parametrize('window', [(20.0, 10.0), (float('nan'), 10.0)])
def test_evaluate_contacts_rejects_a_reversed_window(window):
    gold = [{'line': 2, 'set': 1, 't': 10.0, 'team': 'own', 'jersey': '2'}]
    with pytest.raises(ValueError, match='is after its end'):
        evaluate_contacts(gold, {'set_index': 1, 'contacts': []}, window=window)


def test_load_gold_accepts_an_excel_bom(tmp_path):
    path = tmp_path / 'clip.csv'
    path.write_text('set,t,team,jersey\n1,10.0,own,2\n1,11.5,opponent,\n', encoding='utf-8-sig')
    assert path.read_bytes().startswith(b'\xef\xbb\xbf')
    rows, issues = load_gold(path, ROSTER)
    assert issues == []
    assert [(r['t'], r['team'], r['jersey']) for r in rows] == [
        (10.0, 'own', '2'),
        (11.5, 'opponent', None),
    ]


def test_load_gold(tmp_path):
    path = tmp_path / 'clip.csv'
    path.write_text(
        'set,t,team,jersey\n1,10.0,own,2\n1,9.0,opponent,\n1,11,own,\n1,12,opponent,5\n1,x,own,2\n',
        encoding='utf-8',
    )
    rows, issues = load_gold(path, ROSTER)
    assert [r['line'] for r in rows] == [2, 3]
    assert [line for _, line, _ in issues] == [4, 5, 6, 3]
    path.write_text('t,team,jersey\n', encoding='utf-8')
    assert load_gold(path, ROSTER) == ([], [(ERROR, 1, 'header must be exactly set,t,team,jersey')])


def _own(t, jersey, cid):
    return {'id': cid, 't': t, 'team': 'own', 'jersey': jersey}


def test_weak_labels_compare_rally_windows_and_player_totals(teams_dir, dataset):
    contacts = [
        _own(2.0, '2', 1),
        _own(10.5, '2', 2),
        _own(12.0, '12', 3),
        {'id': 4, 't': 13.0, 'team': 'opponent', 'jersey': None},
        _own(14.0, '8', 5),
        _own(16.0, '2', 6),
        _own(30.5, '22', 7),
        _own(32.0, None, 8),
        _own(33.0, '8', 9),
        _own(41.0, '13', 10),
        _own(43.0, '12', 11),
    ]
    doc = {'dataset': dataset, 'match_file': '01_alpha', 'set_index': 1, 'contacts': contacts}
    report = weak_label_report(doc, teams_dir)
    assert report['certified'] is True
    assert [(r['count_equal'], r['edit_distance']) for r in report['rallies']] == [
        (True, 0),
        (True, 0),
        (True, 1),
        (False, 1),
    ]
    assert (report['count_equal_share'], report['mean_edit_distance']) == (0.75, 0.5)
    assert [(p['jersey'], p['human'], p['model']) for p in report['players']] == [
        ('2', 4, 3),
        ('7', 1, 0),
        ('8', 2, 2),
        ('12', 2, 2),
        ('13', 1, 1),
        ('22', 1, 1),
        ('?', 0, 1),
    ]


def test_weak_labels_on_an_uncertified_set_still_report_player_totals(teams_dir, dataset):
    doc = {'dataset': dataset, 'match_file': '04_delta', 'set_index': 1, 'contacts': []}
    report = weak_label_report(doc, teams_dir)
    assert report['certified'] is False
    assert report['rallies'] == []
    assert [(p['jersey'], p['human']) for p in report['players']] == [('2', 2), ('12', 1)]


def _review_row(item, model, auto, verdict='', category=''):
    return {
        'rally_id': '01_alpha:s1-r1',
        'phase': '2',
        'item': item,
        'model': model,
        'auto': auto,
        'verdict': verdict,
        'error_category': category,
    }


def test_trajectory_review_summary_scores_the_m4_bars():
    rows = [
        _review_row('c1_landing', 'n5 1.20', 'clear', 'ok'),
        _review_row('c2_landing', 'f6 0.90', 'clear,flagged', 'f5'),
        _review_row('c3_landing', 'f1 2.10', 'clear', 'F1'),
        _review_row('c4_landing', 'fout -0.10', 'near_line', 'f5'),
        _review_row('c5_landing', 'n2 0.20', 'close', 'nout'),
        _review_row('c6_landing', 'n4 3.00', 'clear', ''),
        _review_row('c7_landing', 'n4 3.00', 'clear', 'f4', 'upstream'),
        _review_row('c8_landing', 'net', 'net', '?'),
        _review_row('c9_crossing', 'x4.2 +0.50', 'crossing', 'ok'),
        _review_row('c10_crossing', 'x1.0 -2.00', 'crossing', 'none'),
        _review_row('end_state', 'floor_own n5', 'consistent'),
        _review_row('end_state', 'floor_opp f2', 'inconsistent', 'ok'),
        _review_row('end_state', 'none -', 'no_landing'),
        _review_row('end_state', 'none -', 'no_landing', 'invisible'),
        _review_row('end_state', 'net net', 'unverifiable'),
        {**_review_row('c1_landing', 'n5 1.00', 'clear', 'f5'), 'phase': '1'},
    ]
    summary = summarize_trajectory_review(rows)
    land = summary['landings']
    assert (land['clear']['correct'], land['clear']['n']) == (2, 3)
    assert (land['clear_near']['n'], land['clear_far']['n']) == (1, 2)
    assert (land['close']['correct'], land['close']['n']) == (0, 2)
    assert summary['near_line'] == {'wrong_close': 2, 'carried': 1}
    assert summary['unflagged_errors'] == {'errors': 1, 'scored': 5}
    assert (summary['crossings']['true'], summary['crossings']['n']) == (1, 2)
    end = summary['end_state']
    # A missed visible landing is lost coverage, not counted against the bar; a landing the
    # reviewer cannot see either is the camera's, not the model's.
    assert (end['consistent'], end['n'], end['no_landing'], end['unverifiable']) == (1, 2, 1, 1)
    assert end['invisible'] == 1
    assert end['coverage'] == 0.6667
    assert (summary['upstream'], summary['not_seen'], summary['unreviewed']) == (1, 1, 1)
    text = format_trajectory_review(summary)
    assert 'bar >= 80% -> NOT met' in text and 'carrying near_line 1/2' in text
    assert 'coverage 2/3 (67%) with 1 visible landings missed' in text


def test_trajectory_review_summary_edge_cases():
    rows = [
        _review_row('c1_landing', 'fout -2.50', 'clear', 'f5'),
        _review_row('c2_landing', 'NOUT -1.00', 'clear', 'nout'),
        _review_row('end_state', 'floor_own n5', 'consistent', '?'),
        _review_row('end_state', '', 'no_output'),
        {**_review_row('c3_landing', 'n4 x', 'clear', 'ok', 'Upstream'), 'phase': ' 2 '},
        {'rally_id': 'r', 'phase': '2', 'item': None, 'model': None, 'auto': None},
    ]
    summary = summarize_trajectory_review(rows)
    land = summary['landings']
    # A landing 2.5 m out is a clear call, not a close one.
    assert (land['clear']['correct'], land['clear']['n'], land['close']['n']) == (1, 2, 0)
    assert summary['near_line'] == {'wrong_close': 0, 'carried': 0}
    end = summary['end_state']
    assert (end['n'], end['invisible'], end['no_output'], end['unverifiable']) == (0, 1, 1, 0)
    assert summary['upstream'] == 1
    assert 'bar all -> n/a' in format_trajectory_review(summary)
