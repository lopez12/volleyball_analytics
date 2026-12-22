"""Unit tests for R15 (.touch-review.json) validation."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import analytics
import validate_logs

LOG = (
    '@set: 2-1\n'
    '@youtube: https://youtu.be/abcdefghijk\n'
    '7S+ 3D# 7A# @won @t:10-16\n'
    '@lost @t:25-32\n'
    '3R! 7E+ 3A- @lost @t:40-47\n'
)


def _replay(text=LOG):
    return analytics.parse_log(text)['replay']


def _pass1_replay():
    # Intentionally NOT replay-eligible (no @set:, no tokens) to verify source-rally indexing.
    log = '@youtube: https://youtu.be/abcdefghijk\n@won @t:10-16\n@lost @t:25-32\n'
    return analytics.parse_log(log)['replay']


def _valid_doc(**overrides):
    doc = {
        'kind': 'va-touch-review',
        'schema_version': 1,
        'dataset': 'nova/test',
        'match_file': '01_rival',
        'sets': [
            {
                'set_index': 1,
                'fps': 29.97,
                't_offset_s': 0.0,
                'rallies': [
                    {
                        'rally_index': 1,
                        'tokens': ['7S+', '3D#', '7A#'],
                        'status': 'complete',
                        'own': [{'t': 10.2}, {'t': 13.1}, {'t': 13.1}],
                        'own_extra': [{'t': 12.0}],
                        'rival': [{'t': 11.5}, {'t': 14.0}],
                        'note': None,
                    },
                    {
                        'rally_index': 2,
                        'tokens': [],
                        'status': 'complete',
                        'own': [],
                        'own_extra': [],
                        'rival': [{'t': 25.4}],
                        'note': 'Saque rival a la red',
                    },
                    {
                        'rally_index': 3,
                        'tokens': ['3R!', '7E+', '3A-'],
                        'status': 'partial',
                        'own': [{'t': 41.0}, {'t': None, 'skip': 'not_visible'}, {'t': None}],
                        'own_extra': [],
                        'rival': [],
                        'note': None,
                    },
                ],
            }
        ],
    }
    doc.update(overrides)
    return doc


def _rally(doc, index):
    for entry in doc['sets'][0]['rallies']:
        if entry['rally_index'] == index:
            return entry
    raise KeyError(index)


def _validate(doc, replay=None, expected='01_rival'):
    return analytics.validate_touch_review_sidecar(
        replay or _replay(), doc, expected_match_file=expected
    )


class TouchReviewValidationTests(unittest.TestCase):
    def assertWarn(self, warnings, fragment, token=None):
        hits = [(m, t) for m, t in warnings if fragment in m]
        self.assertTrue(hits, warnings)
        if token is not None:
            self.assertIn(token, [t for _, t in hits], hits)

    def test_constants(self):
        self.assertEqual(analytics.TOUCH_REVIEW_KIND, 'va-touch-review')
        self.assertEqual(analytics.TOUCH_REVIEW_SCHEMA_VERSION, 2)
        self.assertEqual(analytics.TOUCH_REVIEW_SUPPORTED_SCHEMA_VERSIONS, (1, 2))
        self.assertEqual(analytics.TOUCH_REVIEW_MAX_BYTES, 200 * 1024)
        self.assertEqual(analytics.TOUCH_REVIEW_SKIPS, ('not_visible', 'log_mismatch'))
        self.assertEqual(analytics.TOUCH_REVIEW_STATUSES, ('complete', 'partial'))
        self.assertEqual(
            set(analytics.TOUCH_REVIEW_FORBIDDEN_KEYS),
            {'jersey', 'team', 'action', 'grade', 'outcome', 'zone', 'source', 'contact_id'},
        )
        self.assertEqual(
            analytics.TOUCH_REVIEW_RALLY_PRE_SLACK_S, analytics.LANDING_RALLY_PRE_SLACK_S
        )
        self.assertEqual(
            analytics.TOUCH_REVIEW_RALLY_POST_SLACK_S, analytics.LANDING_RALLY_POST_SLACK_S
        )
        self.assertEqual(
            analytics.TOUCH_REVIEW_SET_TAIL_SLACK_S, analytics.LANDING_SET_TAIL_SLACK_S
        )

    def test_sidecar_path_mapping(self):
        txt = Path('teams/nova/cup/matches/03_arcano.txt')
        expected = Path('teams/nova/cup/video/03_arcano.touch-review.json')
        self.assertEqual(analytics.touch_review_sidecar_path(txt), expected)

    def test_valid_document_has_no_warnings(self):
        valid, warnings = _validate(_valid_doc())
        self.assertEqual(warnings, [])
        self.assertEqual(sorted(valid[1]), [1, 2, 3])

    def test_dataset_optional_and_null_fps_valid(self):
        doc = _valid_doc()
        doc.pop('dataset')
        doc['sets'][0]['fps'] = None
        _, warnings = _validate(doc)
        self.assertEqual(warnings, [])

    def test_pass1_and_ineligible_set_still_validates(self):
        replay = _pass1_replay()
        self.assertFalse(replay['sets'][0]['eligible'])
        doc = _valid_doc()
        doc['sets'][0]['rallies'] = [
            {
                'rally_index': 2,
                'tokens': [],
                'status': 'complete',
                'own': [],
                'own_extra': [],
                'rival': [{'t': 26.0}],
                'note': None,
            }
        ]
        valid, warnings = _validate(doc, replay=replay)
        self.assertEqual(warnings, [])
        self.assertEqual(list(valid[1]), [2])

    def test_wrong_kind_version_and_match_file(self):
        _, warnings = _validate(_valid_doc(kind='va-landings'))
        self.assertWarn(warnings, 'unexpected touch review sidecar kind', '')
        _, warnings = _validate(_valid_doc(schema_version=3))
        self.assertWarn(warnings, 'schema_version', '')
        _, warnings = _validate(_valid_doc(schema_version=True))
        self.assertWarn(warnings, 'schema_version', '')
        valid, warnings = _validate(_valid_doc(), expected='02_other')
        self.assertWarn(warnings, 'does not match log stem')
        self.assertEqual(sorted(valid[1]), [1, 2, 3])
        _, warnings = _validate(_valid_doc(match_file=''))
        self.assertWarn(warnings, 'match_file must be a non-empty string', '')
        _, warnings = _validate(_valid_doc(dataset=' '))
        self.assertWarn(warnings, 'dataset must be a non-empty string', '')

    def test_set_index_rules(self):
        doc = _valid_doc()
        base = doc['sets'][0]
        doc['sets'] = [
            base,
            copy.deepcopy(base),
            {**copy.deepcopy(base), 'set_index': True},
            {**copy.deepcopy(base), 'set_index': 0},
            {**copy.deepcopy(base), 'set_index': 9},
        ]
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'duplicate set_index 1', 's1')
        self.assertWarn(warnings, 'invalid set_index True')
        self.assertWarn(warnings, 'invalid set_index 0')
        self.assertWarn(warnings, 'set 9 not found in match log', 's9')
        self.assertEqual(list(valid), [1])

    def test_set_level_fps_and_offset(self):
        doc = _valid_doc()
        doc['sets'][0]['fps'] = 0
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'fps must be a number > 0 or null', 's1')
        self.assertIn(1, valid)
        doc = _valid_doc()
        doc['sets'][0]['t_offset_s'] = None
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 't_offset_s must be a finite number', 's1')
        self.assertEqual(valid, {})
        doc = _valid_doc()
        doc['sets'][0]['rallies'] = {}
        _, warnings = _validate(doc)
        self.assertWarn(warnings, 'rallies must be a list', 's1')

    def test_rally_index_rules(self):
        doc = _valid_doc()
        rallies = doc['sets'][0]['rallies']
        rallies.append({**copy.deepcopy(rallies[0]), 'rally_index': True})
        rallies.append({**copy.deepcopy(rallies[0]), 'rally_index': 0})
        rallies.append(copy.deepcopy(rallies[0]))
        rallies.append({**copy.deepcopy(rallies[1]), 'rally_index': 4})
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'invalid rally_index True', 's1')
        self.assertWarn(warnings, 'invalid rally_index 0', 's1')
        self.assertWarn(warnings, 'duplicate rally_index 1', 's1-r1')
        self.assertWarn(warnings, 'rally s1-r4 not found in match log', 's1-r4')
        self.assertEqual(sorted(valid[1]), [1, 2, 3])

    def test_own_length_mismatch_excluded(self):
        doc = _valid_doc()
        _rally(doc, 1)['own'] = [{'t': 10.2}, {'t': 13.1}]
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'own has 2 entries but the rally has 3 token(s)', 's1-r1')
        self.assertNotIn(1, valid[1])

    def test_stale_tokens_excluded(self):
        doc = _valid_doc()
        _rally(doc, 1)['tokens'] = ['7S+', '3D#', '7A+']
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'stale', 's1-r1')
        self.assertNotIn(1, valid[1])
        doc = _valid_doc()
        _rally(doc, 1)['tokens'] = '7S+ 3D# 7A#'
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'tokens must be a list of strings', 's1-r1')
        self.assertNotIn(1, valid[1])

    def test_status_and_pending_rules(self):
        doc = _valid_doc()
        _rally(doc, 3)['status'] = 'complete'
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'own[2] is pending but status is', 's1-r3')
        self.assertNotIn(3, valid[1])
        doc = _valid_doc()
        _rally(doc, 1)['status'] = 'done'
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, "invalid status 'done'", 's1-r1')
        self.assertNotIn(1, valid[1])

    def test_skip_rules(self):
        doc = _valid_doc()
        _rally(doc, 3)['own'][1] = {'t': None, 'skip': 'blurry'}
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, "invalid skip 'blurry'", 's1-r3')
        self.assertNotIn(3, valid[1])
        doc = _valid_doc()
        _rally(doc, 3)['own'][1] = {'t': 42.0, 'skip': 'log_mismatch'}
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'cannot have both t and skip', 's1-r3')
        self.assertNotIn(3, valid[1])
        doc = _valid_doc()
        _rally(doc, 3)['own'][2] = {'t': None, 'skip': 'log_mismatch'}
        _rally(doc, 3)['status'] = 'complete'
        valid, warnings = _validate(doc)
        self.assertEqual(warnings, [])
        self.assertIn(3, valid[1])

    def test_decreasing_times_excluded(self):
        doc = _valid_doc()
        _rally(doc, 1)['own'] = [{'t': 12.0}, {'t': 11.0}, {'t': 13.0}]
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'own times must be non-decreasing', 's1-r1')
        self.assertNotIn(1, valid[1])
        for field in ('rival', 'own_extra'):
            doc = _valid_doc()
            _rally(doc, 1)[field] = [{'t': 14.0}, {'t': 11.0}]
            valid, warnings = _validate(doc)
            self.assertWarn(warnings, f'{field} times must be sorted', 's1-r1')
            self.assertNotIn(1, valid[1])

    def test_times_outside_window_or_invalid(self):
        # Rally 1 is @t:10-16, so the window is [0.0, 31.0].
        cases = [
            ('own', [{'t': 10.2}, {'t': 13.1}, {'t': 31.5}], 'outside rally @t:10.0-16.0'),
            ('rival', [{'t': -1.0}], 'finite number >= 0'),
            ('own_extra', [{'t': float('nan')}], 'finite number >= 0'),
            ('rival', [{'t': True}], 'finite number >= 0'),
            ('rival', [{}], 'finite number >= 0'),
            ('rival', [5.0], 'must be an object'),
            ('own_extra', None, 'own_extra must be a list'),
        ]
        for field, value, fragment in cases:
            with self.subTest(field=field, value=value):
                doc = _valid_doc()
                _rally(doc, 1)[field] = value
                valid, warnings = _validate(doc)
                self.assertWarn(warnings, fragment, 's1-r1')
                self.assertNotIn(1, valid[1])

    def test_own_mark_missing_t_key_excluded(self):
        for status, mark in (
            ('partial', {}),
            ('partial', {'time': 41.0}),
            ('complete', {'skip': 'not_visible'}),
        ):
            with self.subTest(status=status, mark=mark):
                doc = _valid_doc()
                entry = _rally(doc, 3)
                entry['status'] = status
                entry['own'] = [{'t': 41.0}, mark, {'t': None, 'skip': 'log_mismatch'}]
                valid, warnings = _validate(doc)
                self.assertWarn(warnings, 'own[1] is missing the t key', 's1-r3')
                self.assertNotIn(3, valid[1])

    def test_logger_mark_shapes_stay_valid(self):
        # Backward compatibility with Match Logger exports: {"t": s} and
        # {"t": null, "skip": ...} marks, and pending {"t": null} when partial.
        valid, warnings = _validate(_valid_doc())
        self.assertEqual(warnings, [])
        self.assertIn(3, valid[1])
        self.assertEqual(_rally(_valid_doc(), 3)['status'], 'partial')

    def test_window_lower_bound_pre_slack(self):
        # Rally 3 is @t:40-47, so the window starts at 40 - 10 = 30.0.
        doc = _valid_doc()
        _rally(doc, 3)['own'][0] = {'t': 29.9}
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'own[0] time 29.9 is outside rally @t:40.0-47.0', 's1-r3')
        self.assertNotIn(3, valid[1])
        doc = _valid_doc()
        _rally(doc, 3)['own'][0] = {'t': 30.0}
        valid, warnings = _validate(doc)
        self.assertEqual(warnings, [])
        self.assertIn(3, valid[1])

    def test_decreasing_own_across_skipped_slot(self):
        doc = _valid_doc()
        entry = _rally(doc, 3)
        entry['status'] = 'complete'
        entry['own'] = [{'t': 43.0}, {'t': None, 'skip': 'not_visible'}, {'t': 42.0}]
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'own[2]=42.0 < own[0]=43.0', 's1-r3')
        self.assertNotIn(3, valid[1])

    def test_ordering_warning_reports_index_and_times(self):
        doc = _valid_doc()
        _rally(doc, 1)['rival'] = [{'t': 14.0}, {'t': 11.0}]
        _, warnings = _validate(doc)
        self.assertWarn(warnings, 'rival[1]=11.0 < rival[0]=14.0', 's1-r1')

    def test_time_zero_valid_and_inf_invalid(self):
        # Rally 1 is @t:10-16, so 0.0 is inside [0.0, 31.0].
        doc = _valid_doc()
        _rally(doc, 1)['own_extra'] = [{'t': 0.0}]
        valid, warnings = _validate(doc)
        self.assertEqual(warnings, [])
        self.assertIn(1, valid[1])
        for field in ('own_extra', 'rival'):
            doc = _valid_doc()
            _rally(doc, 1)[field] = [{'t': float('inf')}]
            valid, warnings = _validate(doc)
            self.assertWarn(warnings, f'{field}[0] time must be a finite number >= 0', 's1-r1')
            self.assertNotIn(1, valid[1])
        doc = _valid_doc()
        _rally(doc, 1)['own'][2] = {'t': float('inf')}
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'own[2] time must be a finite number >= 0', 's1-r1')
        self.assertNotIn(1, valid[1])

    def test_negative_t_offset_valid_and_not_applied(self):
        # t values stay on the @t: base; a negative offset neither shifts nor rejects them.
        doc = _valid_doc()
        doc['sets'][0]['t_offset_s'] = -12.5
        valid, warnings = _validate(doc)
        self.assertEqual(warnings, [])
        self.assertEqual(sorted(valid[1]), [1, 2, 3])

    def test_fps_bool_rejected(self):
        doc = _valid_doc()
        doc['sets'][0]['fps'] = True
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'fps must be a number > 0 or null', 's1')
        self.assertIn(1, valid)

    def test_skip_on_extra_or_rival_mark_warns_but_keeps(self):
        for field in ('own_extra', 'rival'):
            with self.subTest(field=field):
                doc = _valid_doc()
                _rally(doc, 1)[field][0]['skip'] = 'not_visible'
                valid, warnings = _validate(doc)
                self.assertWarn(warnings, f'{field}[0] has unexpected skip', 's1-r1')
                self.assertIn(1, valid[1])

    def test_set_tail_slack_without_complete_window(self):
        log = '@set: 1-0\n@youtube: https://youtu.be/abcdefghijk\n7A# @won @t:10\n'
        doc = _valid_doc()
        doc['sets'][0]['rallies'] = [
            {
                'rally_index': 1,
                'tokens': ['7A#'],
                'status': 'complete',
                'own': [{'t': 69.0}],
                'own_extra': [],
                'rival': [{'t': 71.0}],
                'note': None,
            }
        ]
        valid, warnings = _validate(doc, replay=_replay(log))
        self.assertWarn(warnings, 'exceeds set video range', 's1-r1')
        self.assertEqual(valid, {})

    def test_forbidden_keys_warn_but_keep(self):
        for key in analytics.TOUCH_REVIEW_FORBIDDEN_KEYS:
            with self.subTest(level='rally', key=key):
                doc = _valid_doc()
                _rally(doc, 1)[key] = 'x'
                valid, warnings = _validate(doc)
                self.assertWarn(warnings, f'$.s1.r1.{key}', 's1-r1')
                self.assertIn(1, valid[1])
            with self.subTest(level='mark', key=key):
                doc = _valid_doc()
                _rally(doc, 1)['own'][0][key] = 'x'
                _rally(doc, 1)['rival'][0][key] = 'x'
                valid, warnings = _validate(doc)
                self.assertWarn(warnings, f'$.s1.r1.own[0].{key}', 's1-r1')
                self.assertWarn(warnings, f'$.s1.r1.rival[0].{key}', 's1-r1')
                self.assertIn(1, valid[1])
        doc = _valid_doc()
        doc['sets'][0]['source'] = 'model'
        doc['contact_id'] = 3
        _, warnings = _validate(doc)
        self.assertWarn(warnings, '$.s1.source', 's1')
        self.assertWarn(warnings, '$.contact_id', '')

    def test_schema_v2_mark_sources_and_contact_ids(self):
        doc = _valid_doc(schema_version=2)
        rally = _rally(doc, 1)
        rally['own'][0].update(source='prefill', contact_id=3)
        rally['own_extra'][0].update(source='prefill_adjusted', contact_id=5)
        rally['rival'][0].update(source='prefill', contact_id=7)
        valid, warnings = _validate(doc)
        self.assertEqual(warnings, [])
        self.assertIn(1, valid[1])

    def test_schema_v2_invalid_mark_metadata_warns_but_keeps(self):
        doc = _valid_doc(schema_version=2)
        rally = _rally(doc, 1)
        rally['own'][0].update(source='prefill')
        rally['own'][1].update(source='prefill_adjusted', contact_id=True)
        rally['own'][2].update(source='automatic', contact_id=8)
        rally['own_extra'][0].update(source='human', contact_id=9)
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, "source 'prefill' requires contact_id", 's1-r1')
        self.assertWarn(warnings, 'contact_id must be an integer', 's1-r1')
        self.assertWarn(warnings, "unknown source 'automatic'", 's1-r1')
        self.assertWarn(warnings, 'human mark cannot have contact_id', 's1-r1')
        self.assertIn(1, valid[1])

    def test_schema_v2_scans_nested_metadata_for_forbidden_fields(self):
        doc = _valid_doc(schema_version=2)
        rally = _rally(doc, 1)
        rally['own'][0].update(source={'team': 'own'}, contact_id={'action': 'attack'})

        valid, warnings = _validate(doc)

        self.assertWarn(warnings, '$.s1.r1.own[0].source.team', 's1-r1')
        self.assertWarn(warnings, '$.s1.r1.own[0].contact_id.action', 's1-r1')
        self.assertIn(1, valid[1])

    def test_schema_v1_rejects_v2_mark_fields_as_before(self):
        doc = _valid_doc()
        _rally(doc, 1)['own'][0].update(source='prefill', contact_id=3)
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, '$.s1.r1.own[0].source', 's1-r1')
        self.assertWarn(warnings, '$.s1.r1.own[0].contact_id', 's1-r1')
        self.assertIn(1, valid[1])

    def test_bad_note_warns_but_keeps(self):
        doc = _valid_doc()
        _rally(doc, 1)['note'] = 12
        valid, warnings = _validate(doc)
        self.assertWarn(warnings, 'note must be a string or null', 's1-r1')
        self.assertIn(1, valid[1])

    def test_loader_hard_fails_and_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / '01_rival.touch-review.json'
            cases = [
                ('{bad json', 'could not read'),
                ('[]', 'must be a JSON object'),
                (json.dumps(_valid_doc(schema_version=3)), 'schema_version'),
                (json.dumps(_valid_doc(schema_version=True)), 'schema_version'),
                (json.dumps(_valid_doc(kind='va-landings')), 'kind'),
                (json.dumps(_valid_doc(sets={})), 'sets list'),
            ]
            for text, fragment in cases:
                with self.subTest(fragment=fragment, text=text[:20]):
                    path.write_text(text, encoding='utf-8')
                    doc, warns = analytics.load_touch_review_sidecar(path)
                    self.assertIsNone(doc)
                    self.assertTrue(any(fragment in w for w in warns), warns)
            doc, warns = analytics.load_touch_review_sidecar(Path(tmp) / 'missing.json')
            self.assertIsNone(doc)
            self.assertTrue(warns)

            path.write_text(json.dumps(_valid_doc()), encoding='utf-8')
            doc, warns = analytics.load_touch_review_sidecar(path)
            self.assertEqual(warns, [])
            self.assertEqual(doc['kind'], 'va-touch-review')

            path.write_text(json.dumps(_valid_doc(schema_version=2)), encoding='utf-8')
            doc, warns = analytics.load_touch_review_sidecar(path)
            self.assertEqual(warns, [])
            self.assertEqual(doc['schema_version'], 2)

            big = _valid_doc()
            _rally(big, 1)['note'] = 'x' * (analytics.TOUCH_REVIEW_MAX_BYTES + 1)
            path.write_text(json.dumps(big), encoding='utf-8')
            doc, warns = analytics.load_touch_review_sidecar(path)
            self.assertIsNotNone(doc)
            self.assertTrue(any('200 KB size budget' in w for w in warns), warns)

    def test_validate_logs_r15_warn_only_strict_and_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ds = root / 'teams' / 'nova' / 'cup'
            matches = ds / 'matches'
            video = ds / 'video'
            matches.mkdir(parents=True)
            video.mkdir(parents=True)
            (ds / 'team.json').write_text(
                json.dumps(
                    {
                        'team': 'Nova',
                        'tournament': 'Cup',
                        'roster': {'3': {'name': 'Ana'}, '7': {'name': 'Gio'}},
                    }
                ),
                encoding='utf-8',
            )
            txt = matches / '01_rival.txt'
            txt.write_text(LOG, encoding='utf-8')
            sidecar = video / '01_rival.touch-review.json'

            sidecar.write_text(json.dumps(_valid_doc()), encoding='utf-8')
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = validate_logs.main([str(txt)])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn('0 error(s), 0 warning(s)', buf.getvalue())

            # A broken rally -> R15 WARN, exit 0; --strict promotes it to an error.
            bad = _valid_doc()
            _rally(bad, 1)['tokens'] = ['7S+']
            _rally(bad, 1)['jersey'] = '7'
            sidecar.write_text(json.dumps(bad), encoding='utf-8')
            issues = validate_logs.validate_file(txt, {'3', '7'})
            r15 = [i for i in issues if i[2] == 'R15']
            self.assertTrue(r15, issues)
            self.assertTrue(all(sev == validate_logs.WARN for _, sev, _, _, _ in r15), r15)
            self.assertIn('s1-r1', [tok for *_, tok in r15])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = validate_logs.main([str(txt)])
            self.assertEqual(rc, 0)
            self.assertIn('[WARN] R15', buf.getvalue())
            self.assertNotIn('[ERROR]', buf.getvalue())
            buf_strict = io.StringIO()
            with redirect_stdout(buf_strict):
                rc_strict = validate_logs.main(['--strict', str(txt)])
            self.assertEqual(rc_strict, 1)
            self.assertIn('[ERROR] R15', buf_strict.getvalue())

            # Malformed JSON never produces an ERROR either.
            sidecar.write_text('{bad json', encoding='utf-8')
            issues = validate_logs.validate_file(txt, {'3', '7'})
            self.assertTrue(
                any(rule == 'R15' and sev == validate_logs.WARN for _, sev, rule, _, _ in issues)
            )
            self.assertFalse(any(sev == validate_logs.ERROR for _, sev, _, _, _ in issues))

            # Over the 200 KB budget -> R15 WARN through validate_file.
            big = _valid_doc()
            _rally(big, 1)['note'] = 'x' * (analytics.TOUCH_REVIEW_MAX_BYTES + 1024)
            sidecar.write_text(json.dumps(big), encoding='utf-8')
            issues = validate_logs.validate_file(txt, {'3', '7'})
            self.assertTrue(
                any(
                    rule == 'R15' and sev == validate_logs.WARN and 'size budget' in msg
                    for _, sev, rule, msg, _ in issues
                ),
                issues,
            )

            # Orphan sidecar detected in explicit, directory and whole-repo scans.
            sidecar.write_text(json.dumps(_valid_doc()), encoding='utf-8')
            orphan = video / '99_missing.touch-review.json'
            orphan.write_text(json.dumps(_valid_doc()), encoding='utf-8')
            for args in ([str(orphan)], [str(ds)]):
                buf_o = io.StringIO()
                with redirect_stdout(buf_o):
                    rc_o = validate_logs.main(args)
                self.assertEqual(rc_o, 0)
                self.assertIn('[WARN] R15', buf_o.getvalue())
                self.assertIn(
                    'touch review sidecar has no matching matches/*.txt log', buf_o.getvalue()
                )

            # An explicit paired sidecar path validates its log.
            buf_p = io.StringIO()
            with redirect_stdout(buf_p):
                rc_p = validate_logs.main([str(sidecar)])
            self.assertEqual(rc_p, 0)
            self.assertIn('0 error(s), 0 warning(s) across 1 file(s) checked', buf_p.getvalue())

            buf_repo = io.StringIO()
            with (
                patch.object(validate_logs, 'TEAMS_ROOT', root / 'teams'),
                redirect_stdout(buf_repo),
            ):
                rc_repo = validate_logs.main([])
            self.assertEqual(rc_repo, 0)
            self.assertIn('99_missing.touch-review.json', buf_repo.getvalue())
            self.assertIn('[WARN] R15', buf_repo.getvalue())


if __name__ == '__main__':
    unittest.main()
