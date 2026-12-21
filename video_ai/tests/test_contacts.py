import copy

import pytest

from video_ai.common import ERROR, write_json
from video_ai.contacts import (
    apply_corrections,
    contacts_to_csv,
    corrections_path,
    load_contacts,
    validate_contacts,
)


def _contact(cid, t, team='own', jersey='12', contact_conf=0.9, id_conf=0.85, **extra):
    if team != 'own':
        id_conf = None
        jersey = None
    confidence = contact_conf if id_conf is None else min(contact_conf, id_conf)
    contact = {
        'id': cid,
        't': t,
        'frame': round(t * 60),
        'team': team,
        'jersey': jersey,
        'confidence': confidence,
        'contact_confidence': contact_conf,
        'id_confidence': id_conf,
        'track_id': cid,
        'source': 'model',
        'needs_review': False,
        'review_reasons': [],
    }
    contact.update(extra)
    return contact


@pytest.fixture
def doc(dataset):
    return {
        'schema_version': 1,
        'dataset': dataset,
        'match_file': '01_alpha',
        'set_index': 1,
        'video': {'file': 'set1.mp4', 'fps': 60.0, 'width': 1920, 'height': 1080},
        'generator': {'version': '0.1.0'},
        'review_threshold': 0.6,
        'contacts': [
            _contact(1, 10.5, jersey='2', candidates=[{'jersey': '2', 'score': 0.85}]),
            _contact(2, 12.0, team='opponent'),
            _contact(
                3,
                14.2,
                jersey=None,
                id_conf=0.41,
                candidates=[{'jersey': '5', 'score': 0.41}, {'jersey': '8', 'score': 0.33}],
                needs_review=True,
                review_reasons=['low_id_confidence', 'occluded_number'],
            ),
            _contact(4, 16.0, jersey='8'),
        ],
    }


def _errors(data, teams_dir):
    return [(w, m) for s, w, m in validate_contacts(data, teams_dir) if s == ERROR]


def test_valid_contacts_pass(doc, teams_dir):
    assert validate_contacts(doc, teams_dir) == []


@pytest.mark.parametrize('field', ['grade', 'action', 'outcome', 'zone', 'coordinates', 'quality'])
def test_forbidden_fields_are_rejected_anywhere(doc, teams_dir, field):
    doc['contacts'][1][field] = 'x'
    doc['generator'][field] = 'x'
    errors = _errors(doc, teams_dir)
    assert (f'$.contacts[1].{field}', f'"{field}" is not allowed in Phase 1 contacts') in errors
    assert (f'$.generator.{field}', f'"{field}" is not allowed in Phase 1 contacts') in errors


def test_low_confidence_must_be_flagged_with_a_reason(doc, teams_dir):
    low = doc['contacts'][3]
    low['contact_confidence'] = low['confidence'] = 0.5
    errors = _errors(doc, teams_dir)
    assert any(w == 'contacts[3].needs_review' for w, _ in errors)
    low['needs_review'] = True
    assert ('contacts[3].review_reasons', 'a flagged contact needs at least one reason') in _errors(
        doc, teams_dir
    )
    low['review_reasons'] = ['low_contact_confidence']
    assert _errors(doc, teams_dir) == []


def test_hard_reason_flags_even_a_confident_contact(doc, teams_dir):
    doc['contacts'][0]['review_reasons'] = ['simultaneous_contact']
    assert any(w == 'contacts[0].needs_review' for w, _ in _errors(doc, teams_dir))
    doc['contacts'][0]['needs_review'] = True
    assert _errors(doc, teams_dir) == []


def _not_in_roster(d):
    d['contacts'][0]['jersey'] = '99'


def _opponent_jersey(d):
    d['contacts'][1]['jersey'] = '5'


def _unsorted(d):
    d['contacts'][2]['t'] = 9.0


def _duplicate_id(d):
    d['contacts'][3]['id'] = 1


def _confidence_not_min(d):
    d['contacts'][0]['confidence'] = 0.9


def _out_of_range(d):
    d['contacts'][0]['contact_confidence'] = 1.2


def _unknown_reason(d):
    d['contacts'][2]['review_reasons'] = ['blurry']


def _candidates_unsorted(d):
    d['contacts'][2]['candidates'].reverse()


def _outside_rally_window(d):
    d['rally'] = {'rally_id': '01_alpha:s1-r2', 'run_window': [7.0, 15.0]}


def _jersey_without_id_confidence(d):
    contact = d['contacts'][0]
    contact['id_confidence'] = None
    contact['confidence'] = contact['contact_confidence']


def _unnamed_own_contact_not_flagged(d):
    contact = d['contacts'][3]
    contact['jersey'] = contact['id_confidence'] = None
    contact['confidence'] = contact['contact_confidence']


def _list_id(d):
    d['contacts'][3]['id'] = [4]


def _list_candidate_jersey(d):
    d['contacts'][2]['candidates'][0]['jersey'] = ['13']


@pytest.mark.parametrize(
    ('mutate', 'where'),
    [
        (_not_in_roster, 'contacts[0].jersey'),
        (_opponent_jersey, 'contacts[1].jersey'),
        (_unsorted, 'contacts[2].t'),
        (_duplicate_id, 'contacts[3].id'),
        (_confidence_not_min, 'contacts[0].confidence'),
        (_out_of_range, 'contacts[0].contact_confidence'),
        (_unknown_reason, 'contacts[2].review_reasons'),
        (_candidates_unsorted, 'contacts[2].candidates[1].score'),
        (_outside_rally_window, 'contacts[3].t'),
        (_jersey_without_id_confidence, 'contacts[0].id_confidence'),
        (_unnamed_own_contact_not_flagged, 'contacts[3].needs_review'),
        (_list_id, 'contacts[3].id'),
        (_list_candidate_jersey, 'contacts[2].candidates[0].jersey'),
    ],
)
def test_contract_violations(doc, teams_dir, mutate, where):
    mutate(doc)
    assert where in [w for w, _ in _errors(doc, teams_dir)]


def test_corrections_override_delete_and_add_with_provenance(doc, teams_dir):
    original = copy.deepcopy(doc)
    corrections = {
        'schema_version': 1,
        'corrections': [
            {'id': 3, 'jersey': '5', 'note': 'number hidden by the arm'},
            {'id': 2, 'delete': True},
            {'add': {'t': 11.0, 'team': 'own', 'jersey': '13'}},
            {'id': 4, 't': 15.9},
        ],
    }
    merged, issues = apply_corrections(doc, corrections, 'x.corrections.json', teams_dir)
    assert issues == []
    assert doc == original
    assert [c['id'] for c in merged['contacts']] == [1, 5, 3, 4]
    fixed = merged['contacts'][2]
    assert (fixed['jersey'], fixed['source'], fixed['confidence'], fixed['needs_review']) == (
        '5',
        'human',
        1.0,
        False,
    )
    assert fixed['original']['jersey'] is None
    assert fixed['original']['candidates'][0] == {'jersey': '5', 'score': 0.41}
    assert 'candidates' not in fixed
    added = merged['contacts'][1]
    assert (added['t'], added['frame'], added['jersey'], added['source']) == (
        11.0,
        660,
        '13',
        'human',
    )
    assert merged['contacts'][3]['frame'] == 954
    assert [c['id'] for c in merged['deleted_contacts']] == [2]
    assert merged['corrections_applied'] == {'file': 'x.corrections.json', 'count': 4}


@pytest.mark.parametrize(
    ('entry', 'where'),
    [
        ({'id': 42, 'jersey': '5'}, 'corrections[0].id'),
        ({'id': [1], 'jersey': '5'}, 'corrections[0].id'),
        ({'id': 2, 'team': 'own'}, 'corrections[0].jersey'),
        ({'id': 1, 'jersey': '99'}, 'corrections[0].jersey'),
        ({'add': {'t': 3.0, 'team': 'opponent', 'jersey': '5'}}, 'corrections[0].add.jersey'),
        ({'id': 1, 'delete': True, 'jersey': '5'}, 'corrections[0]'),
        ({'id': 1}, 'corrections[0]'),
        ({'id': 1, 'jersey': ['5']}, 'corrections[0].jersey'),
        ({'add': {'t': 3.0, 'team': 'own', 'jersey': '5', 'grade': '#'}}, 'corrections[0].add'),
    ],
)
def test_bad_corrections_are_rejected(doc, teams_dir, entry, where):
    merged, issues = apply_corrections(
        doc, {'schema_version': 1, 'corrections': [entry]}, teams_dir=teams_dir
    )
    assert merged is None
    assert where in [w for _, w, _ in issues]


@pytest.mark.parametrize('version', [True, 1.0, '1'])
def test_corrections_need_an_integer_schema_version(doc, teams_dir, version):
    merged, issues = apply_corrections(
        doc, {'schema_version': version, 'corrections': []}, teams_dir=teams_dir
    )
    assert merged is None and issues[0][1] == 'schema_version'


def test_load_contacts_merges_the_sibling_corrections_file(doc, teams_dir, tmp_path):
    path = tmp_path / 's1-r2.contacts.json'
    write_json(path, doc)
    assert corrections_path(path).name == 's1-r2.contacts.corrections.json'
    write_json(
        corrections_path(path), {'schema_version': 1, 'corrections': [{'id': 1, 'jersey': '7'}]}
    )
    merged, issues = load_contacts(path, teams_dir=teams_dir)
    assert issues == []
    assert merged['contacts'][0]['jersey'] == '7'
    raw, _ = load_contacts(path, use_corrections=False, teams_dir=teams_dir)
    assert raw['contacts'][0]['jersey'] == '2'

    write_json(
        corrections_path(path), {'schema_version': 1, 'corrections': [{'id': 9, 'jersey': '7'}]}
    )
    merged, issues = load_contacts(path, teams_dir=teams_dir)
    assert merged is None
    assert issues == [
        (ERROR, 's1-r2.contacts.corrections.json:corrections[0].id', 'no contact with id 9')
    ]


def test_csv_export(doc):
    lines = contacts_to_csv(doc).splitlines()
    assert lines[0] == (
        'id,t,frame,team,jersey,confidence,contact_confidence,id_confidence,candidates,'
        'track_id,source,needs_review,review_reasons'
    )
    assert lines[2] == '2,12.0,720,opponent,,0.9,0.9,,,2,model,false,'
    assert lines[3] == (
        '3,14.2,852,own,,0.41,0.9,0.41,5:0.41|8:0.33,3,model,true,low_id_confidence|occluded_number'
    )
