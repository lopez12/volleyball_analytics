import pytest

from video_ai.common import ERROR, write_json
from video_ai.compare import (
    align,
    compare_rally,
    compare_sample,
    expected_end,
    format_sheet_block,
    model_end,
    rally_contacts_path,
    review_csv,
)

RALLY = {
    'rally_id': '01_alpha:s1-r3',
    'match_file': '01_alpha',
    'set': 1,
    'rally': 3,
    'start': 30.0,
    'end': 34.0,
    'run_window': [27.0, 36.0],
    'human_tokens': ['22R!', '2E+', '8A-'],
    'outcome': {'result': 'lost', 'cause': None},
}
SAMPLE = {'dataset': 'demo/cup', 'phase': 1, 'purpose': 'tune', 'seed': 7, 'rallies': [RALLY]}


def _contact(cid, t, team, jersey, conf, id_conf=None, candidates=None, reasons=()):
    contact = {
        'id': cid,
        't': t,
        'frame': round(t * 60),
        'team': team,
        'jersey': jersey,
        'confidence': conf if id_conf is None else min(conf, id_conf),
        'contact_confidence': conf,
        'id_confidence': id_conf,
        'track_id': cid,
        'source': 'model',
        'needs_review': bool(reasons),
        'review_reasons': list(reasons),
    }
    if candidates is not None:
        contact['candidates'] = candidates
    return contact


def _doc(rally_id='01_alpha:s1-r3'):
    return {
        'schema_version': 1,
        'dataset': 'demo/cup',
        'match_file': '01_alpha',
        'set_index': 1,
        'video': {'file': 'set1.mp4', 'fps': 60.0},
        'review_threshold': 0.6,
        'rally': {'rally_id': rally_id, 'run_window': [27.0, 36.0]},
        'contacts': [
            _contact(1, 30.2, 'own', '22', 0.95, 0.91),
            _contact(2, 31.0, 'opponent', None, 0.8),
            _contact(
                3,
                31.9,
                'own',
                None,
                0.9,
                0.44,
                [{'jersey': '2', 'score': 0.44}, {'jersey': '12', 'score': 0.38}],
                ['low_id_confidence'],
            ),
            _contact(4, 32.5, 'opponent', None, 0.7),
            _contact(5, 33.4, 'own', '8', 0.9, 0.86),
        ],
    }


def test_align_prefers_matching_jerseys_and_marks_gaps():
    def own(jersey):
        return {'jersey': jersey}

    assert align(['22', '2', '8'], [own('22'), own(None), own('8')]) == [(0, 0), (1, 1), (2, 2)]
    assert align(['22', '2', '8'], [own('22'), own('8')]) == [(0, 0), (1, None), (2, 1)]
    assert align(['2'], [own('5'), own('2')]) == [(None, 0), (0, 1)]


def test_sheet_block_matches_the_issue_example():
    result = compare_rally(RALLY, _doc(), 1, 'tune')
    assert format_sheet_block(RALLY, result, SAMPLE).splitlines() == [
        '01_alpha:s1-r3   @t:30-34   run 27.0-36.0   tune, seed 7',
        'human own touches : 22         2                    8',
        'model own touches : 22 (.91)   ? (2 .44 | 12 .38)   8 (.86)     opponent contacts: 2',
        'auto              : own count 3/3 · jersey 2/3 · 1 flagged (low_id_confidence)',
    ]
    assert [(r['item'], r['human'], r['model'], r['auto']) for r in result['rows']] == [
        ('own_count', 3, 3, 'match'),
        ('touch1_jersey', '22', '22', 'match'),
        ('touch2_jersey', '2', '?(2|12)', 'flagged'),
        ('touch3_jersey', '8', '8', 'match'),
        ('opponent_count', '', 2, 'video_only'),
        ('unknown_team_count', '', 0, 'video_only'),
    ]


def test_missing_and_extra_contacts_and_csv():
    doc = _doc()
    doc['contacts'][0]['jersey'] = '13'
    del doc['contacts'][4]
    result = compare_rally({**RALLY, 'human_tokens': ['22R!', '2E+', '8A-']}, doc, 1, 'check')
    autos = [(r['item'], r['auto']) for r in result['rows']]
    assert autos[:4] == [
        ('own_count', 'mismatch'),
        ('touch1_jersey', 'mismatch'),
        ('touch2_jersey', 'flagged'),
        ('touch3_jersey', 'missing'),
    ]
    lines = review_csv(result['rows']).splitlines()
    assert lines[0] == 'rally_id,phase,purpose,item,human,model,auto,verdict,error_category,note'
    assert lines[1] == '01_alpha:s1-r3,1,check,own_count,3,2,mismatch,,,'


def test_compare_sample_loads_per_rally_files(tmp_path, teams_dir):
    work = tmp_path / 'work'
    sheet, rows, issues = compare_sample(SAMPLE, work_dir=work, teams_dir=teams_dir)
    assert issues == []
    assert [(r['item'], r['auto']) for r in rows] == [('own_count', 'no_output')]
    assert 'no model output for this rally' in sheet

    path = rally_contacts_path('demo/cup', RALLY['rally_id'], work)
    assert path.parts[-3:] == ('01_alpha', 'rallies', 's1-r3.contacts.json')
    write_json(path, _doc())
    sheet, rows, issues = compare_sample(SAMPLE, work_dir=work, teams_dir=teams_dir)
    assert issues == []
    assert rows[0]['auto'] == 'match'

    write_json(path, _doc('01_alpha:s1-r4'))
    _, rows, issues = compare_sample(SAMPLE, work_dir=work, teams_dir=teams_dir)
    assert [severity for severity, _, _ in issues] == [ERROR]
    assert rows[0]['auto'] == 'no_output'


@pytest.mark.parametrize(
    ('tokens', 'outcome', 'allowed'),
    [
        (['5A#'], ('won', None), {'floor_opp'}),
        (['2R+', '5A+'], ('won', 're'), {'floor_opp', 'net', 'out'}),
        ([], ('won', 'se'), {'net', 'out'}),
        (['5A+'], ('won', None), None),
        (['5A-'], ('lost', None), {'floor_own', 'net', 'out'}),
        (['5B!'], ('lost', None), {'floor_own', 'out'}),
        (['2R-'], ('lost', None), {'floor_own', 'out'}),
        (['2R+', '5A+'], ('lost', None), {'floor_own'}),
        (['5A+'], (None, None), None),
    ],
)
def test_expected_end_follows_the_consistency_reference(tokens, outcome, allowed):
    rally = {'human_tokens': tokens, 'outcome': {'result': outcome[0], 'cause': outcome[1]}}
    found, _ = expected_end(rally)
    assert found == (None if allowed is None else frozenset(allowed))


def _target(cid, code, destination='floor', extrapolated=False, kind='landing'):
    return {
        'kind': kind,
        'contact_id': cid,
        'code': code,
        'destination': destination,
        'extrapolated': extrapolated,
        'segment': {'needs_review': False},
    }


def test_model_end_skips_landings_predicted_before_the_next_touch():
    contacts = {'contacts': [{'id': 1, 'team': 'own'}, {'id': 4, 'team': 'opponent'}]}
    targets = [
        _target(1, 'f3', 'next_contact', extrapolated=True),
        _target(2, 'x4.5', kind='crossing'),
        _target(4, 'nout'),
    ]
    end = model_end(targets, contacts, 'near')
    assert (end['state'], end['contact_id'], end['team']) == ('out', 4, 'opponent')
    targets[0]['extrapolated'] = False
    assert model_end(targets, contacts, 'near')['state'] == 'floor_opp'
    assert model_end(targets, contacts, 'far')['state'] == 'floor_own'
    assert model_end([], contacts, 'near')['state'] == 'none'
