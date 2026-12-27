"""Tests for the private ``va-touch-prefill`` v1 document contract."""

import copy
import json
from pathlib import Path

import pytest

import analytics

FIXTURE = Path(__file__).parent / 'fixtures' / 'va-touch-prefill-v1.json'


def _document():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def _rally(doc):
    return doc['sets'][0]['rallies'][0]


def test_document_fixture_is_valid():
    assert analytics.validate_touch_prefill_document(_document()) == []


@pytest.mark.parametrize(
    ('change', 'fragment'),
    [
        (lambda doc: doc.update(kind='wrong-kind'), '$.kind'),
        (lambda doc: doc.update(schema_version=True), '$.schema_version'),
        (lambda doc: doc.update(dataset=' '), '$.dataset'),
        (lambda doc: doc.update(generator=[]), '$.generator'),
        (lambda doc: doc.update(sets={}), '$.sets'),
        (lambda doc: _rally(doc).update(tokens='12S+'), '.tokens'),
        (lambda doc: _rally(doc).update(own=[]), 'own length'),
        (lambda doc: _rally(doc).update(video='clip.mp4'), "unsupported key 'video'"),
    ],
)
def test_bad_document_shape_is_reported(change, fragment):
    doc = _document()
    change(doc)
    errors = analytics.validate_touch_prefill_document(doc)
    assert any(fragment in error for error in errors), errors


@pytest.mark.parametrize('bad_time', [-0.01, float('nan'), float('inf')])
def test_non_finite_or_negative_touch_times_are_rejected(bad_time):
    doc = _document()
    _rally(doc)['own'][0]['t'] = bad_time
    errors = analytics.validate_touch_prefill_document(doc)
    assert any('.own[0].t' in error and 'finite number >= 0' in error for error in errors)


def test_non_finite_set_offset_is_rejected():
    doc = _document()
    doc['sets'][0]['t_offset_s'] = float('nan')
    errors = analytics.validate_touch_prefill_document(doc)
    assert any('t_offset_s must be a finite number' in error for error in errors)


@pytest.mark.parametrize('confidence', [-0.01, 1.01, float('nan'), float('inf')])
def test_confidence_must_be_finite_and_in_range(confidence):
    doc = _document()
    _rally(doc)['own'][0]['confidence'] = confidence
    errors = analytics.validate_touch_prefill_document(doc)
    assert any('.confidence must be a finite number in [0, 1]' in error for error in errors)


@pytest.mark.parametrize('bad_id', [True, '3', 3.0])
def test_contact_id_must_be_an_integer_not_a_boolean(bad_id):
    doc = _document()
    _rally(doc)['own'][0]['contact_id'] = bad_id
    errors = analytics.validate_touch_prefill_document(doc)
    assert any('.contact_id must be an integer' in error for error in errors)


def test_set_and_rally_indexes_must_be_unique_and_ascending():
    doc = _document()
    second_set = copy.deepcopy(doc['sets'][0])
    second_set['set_index'] = 1
    doc['sets'].append(second_set)
    errors = analytics.validate_touch_prefill_document(doc)
    assert any('set_index must be unique and in ascending order' in e for e in errors)

    doc = _document()
    rallies = doc['sets'][0]['rallies']
    rallies.append(copy.deepcopy(rallies[0]))
    errors = analytics.validate_touch_prefill_document(doc)
    assert any('rally_index must be unique and in ascending order' in e for e in errors)


def test_non_object_document_is_rejected():
    assert analytics.validate_touch_prefill_document([]) == ['touch prefill must be a JSON object']
