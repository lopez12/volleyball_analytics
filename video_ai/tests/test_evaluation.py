import pytest

from video_ai.common import ERROR
from video_ai.evaluation import evaluate_contacts, load_gold, match_events, weak_label_report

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
