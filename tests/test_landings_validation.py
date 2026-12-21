"""Unit tests for R13 (.landings.json) validation and CSP media-src."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import analytics
import generate
import validate_logs


def _valid_doc(**overrides):
    doc = {
        'kind': 'va-landings',
        'schema_version': 1,
        'dataset': 'nova/test',
        'match_file': '01_rival',
        'sets': [
            {
                'set_index': 1,
                'image_size': [1920, 1080],
                'calibration_sha256': '3f2a' * 16,
                'landings': [
                    {
                        'rally_index': 1,
                        'kind': 'floor',
                        't': 15.2,
                        'image_px': [812.4, 655.0],
                        'court_xy_m': [4.21, 15.37],
                        'suggestion': {
                            't': 15.1,
                            'image_px': [790.2, 648.1],
                            'court_xy_m': [4.5, 15.1],
                        },
                        'accepted': False,
                        'note': '',
                    },
                    {
                        'rally_index': 2,
                        'kind': 'floor',
                        't': 30.0,
                        'image_px': [500.0, 400.0],
                        'court_xy_m': None,
                        'suggestion': None,
                        'accepted': False,
                        'note': 'raw export without calibration',
                    },
                    {
                        'rally_index': 3,
                        'kind': 'net',
                        't': 45.5,
                        'image_px': None,
                        'court_xy_m': None,
                        'suggestion': None,
                        'accepted': False,
                        'note': '',
                    },
                    {
                        'rally_index': 4,
                        'kind': 'not_visible',
                        't': None,
                        'image_px': None,
                        'court_xy_m': None,
                        'suggestion': None,
                        'accepted': False,
                        'note': 'behind players',
                    },
                    {
                        'rally_index': 5,
                        'kind': 'none',
                        't': None,
                        'image_px': None,
                        'court_xy_m': None,
                        'suggestion': None,
                        'accepted': False,
                        'note': '',
                    },
                ],
            }
        ],
    }
    doc.update(overrides)
    return doc


def _pass1_replay():
    # Intentionally NOT replay-eligible (no @set:, no tokens) to verify source-rally indexing.
    log = (
        '@youtube: https://youtu.be/abcdefghijk\n'
        '@won @t:10-16\n'
        '@lost @t:25-32\n'
        '@lost @t:40-47\n'
        '@won @t:55-62\n'
        '@won:se @t:70-72\n'
    )
    return analytics.parse_log(log)['replay']


class LandingsValidationTests(unittest.TestCase):
    def test_csp_allows_blob_media_for_local_video(self):
        self.assertIn("media-src 'self' blob:", generate._CSP)

    def test_landings_sidecar_path_mapping(self):
        txt = Path('teams/nova/cup/matches/01_atlas_a.txt')
        expected = Path('teams/nova/cup/video/01_atlas_a.landings.json')
        self.assertEqual(analytics.landings_sidecar_path(txt), expected)

    def test_valid_pass1_landings_produce_no_warnings(self):
        replay = _pass1_replay()
        self.assertFalse(replay['sets'][0]['eligible'])
        doc = _valid_doc()
        valid, warnings = analytics.validate_landings_sidecar(
            replay, doc, expected_match_file='01_rival'
        )
        self.assertEqual(warnings, [])
        self.assertEqual(sorted(valid[1].keys()), [1, 2, 3, 4, 5])

    def test_optional_dataset_omitted_is_valid(self):
        doc = _valid_doc()
        doc.pop('dataset')
        _, warnings = analytics.validate_landings_sidecar(
            _pass1_replay(), doc, expected_match_file='01_rival'
        )
        self.assertEqual(warnings, [])

    def test_required_by_kind_and_bounds_warnings(self):
        doc = _valid_doc()
        doc['sets'][0]['landings'] = [
            {
                'rally_index': 1,
                'kind': 'floor',
                't': None,
                'image_px': [2000.0, 500.0],
                'court_xy_m': 'bad',
                'suggestion': {'t': 15.0, 'image_px': [1.0, 2.0]},
                'accepted': True,
                'note': '',
            },
            {
                'rally_index': 2,
                'kind': 'net',
                't': 100.0,
                'image_px': [100.0, 200.0],
                'court_xy_m': [1.0, 2.0],
                'suggestion': None,
                'accepted': True,
                'note': '',
            },
            {
                'rally_index': 3,
                'kind': 'none',
                't': True,
                'image_px': None,
                'court_xy_m': None,
                'zone': 4,
                'accepted': False,
                'note': 123,
            },
        ]
        _, warnings = analytics.validate_landings_sidecar(
            _pass1_replay(), doc, expected_match_file='01_rival'
        )
        msgs = [m for m, _ in warnings]
        self.assertTrue(any('requires t' in m for m in msgs), msgs)
        self.assertTrue(any('outside image_size' in m for m in msgs), msgs)
        self.assertTrue(any('court_xy_m must be' in m for m in msgs), msgs)
        self.assertTrue(any('must have image_px: null' in m for m in msgs), msgs)
        self.assertTrue(any('must have court_xy_m: null' in m for m in msgs), msgs)
        self.assertTrue(any('outside rally' in m for m in msgs), msgs)
        self.assertTrue(any('non-floor kind' in m for m in msgs), msgs)
        self.assertTrue(any('finite number >= 0' in m for m in msgs), msgs)
        self.assertTrue(any('forbidden field' in m for m in msgs), msgs)
        self.assertTrue(any('note must be a string' in m for m in msgs), msgs)

    def test_duplicate_missing_and_boolean_indices(self):
        doc = _valid_doc()
        doc['sets'][0]['landings'] = [
            {
                'rally_index': True,
                'kind': 'none',
                't': None,
                'image_px': None,
                'court_xy_m': None,
                'accepted': False,
                'note': '',
            },
            {
                'rally_index': 1,
                'kind': 'none',
                't': None,
                'image_px': None,
                'court_xy_m': None,
                'accepted': False,
                'note': '',
            },
            {
                'rally_index': 1,
                'kind': 'none',
                't': None,
                'image_px': None,
                'court_xy_m': None,
                'accepted': False,
                'note': '',
            },
            {
                'rally_index': 99,
                'kind': 'none',
                't': None,
                'image_px': None,
                'court_xy_m': None,
                'accepted': False,
                'note': '',
            },
            {
                'rally_index': 2,
                'kind': 'floor',
                't': 500.0,
                'image_px': [10.0, 20.0],
                'court_xy_m': None,
                'suggestion': None,
                'accepted': True,
                'note': '',
            },
        ]
        _, warnings = analytics.validate_landings_sidecar(
            _pass1_replay(), doc, expected_match_file='other_match'
        )
        msgs = [m for m, _ in warnings]
        self.assertTrue(any('does not match log stem' in m for m in msgs), msgs)
        self.assertTrue(any('invalid rally_index' in m for m in msgs), msgs)
        self.assertTrue(any('duplicate rally_index' in m for m in msgs), msgs)
        self.assertTrue(any('not found in match log' in m for m in msgs), msgs)
        self.assertTrue(any('exceeds set video range' in m for m in msgs), msgs)
        self.assertTrue(any('without a suggestion' in m for m in msgs), msgs)

    def test_warned_floor_entry_excluded_from_valid(self):
        doc = _valid_doc()
        doc['sets'][0]['landings'] = [
            {
                'rally_index': 1,
                'kind': 'floor',
                't': 500.0,
                'image_px': [5000.0, 2000.0],
                'court_xy_m': [1.0, 'a'],
                'suggestion': None,
                'accepted': False,
                'note': '',
            }
        ]
        valid, warnings = analytics.validate_landings_sidecar(
            _pass1_replay(), doc, expected_match_file='01_rival'
        )
        self.assertEqual(len(warnings), 3, warnings)
        self.assertEqual(valid, {})

    def test_accepted_must_match_suggestion_within_rounding(self):
        doc = _valid_doc()
        doc['sets'][0]['landings'] = [
            {
                'rally_index': 1,
                'kind': 'floor',
                't': 15.101,
                'image_px': [790.3, 648.0],
                'court_xy_m': [4.5, 15.1],
                'suggestion': {
                    't': 15.1,
                    'image_px': [790.2, 648.1],
                    'court_xy_m': [4.5, 15.1],
                },
                'accepted': True,
                'note': '',
            },
            {
                'rally_index': 2,
                'kind': 'floor',
                't': 29.5,
                'image_px': [810.0, 660.0],
                'court_xy_m': [4.5, 15.1],
                'suggestion': {
                    't': 29.0,
                    'image_px': [790.0, 648.0],
                    'court_xy_m': [4.5, 15.1],
                },
                'accepted': True,
                'note': '',
            },
        ]
        _, warnings = analytics.validate_landings_sidecar(
            _pass1_replay(), doc, expected_match_file='01_rival'
        )
        msgs = [m for m, _ in warnings]
        self.assertEqual(len(msgs), 2, msgs)
        self.assertTrue(any('t differs from suggestion' in m for m in msgs), msgs)
        self.assertTrue(any('image_px differs from suggestion' in m for m in msgs), msgs)

    def test_validate_logs_r13_warn_only_budget_and_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ds = root / 'teams' / 'nova' / 'cup'
            matches = ds / 'matches'
            video = ds / 'video'
            matches.mkdir(parents=True)
            video.mkdir(parents=True)
            (ds / 'team.json').write_text(
                json.dumps({'team': 'Nova', 'tournament': 'Cup', 'roster': {'7': {'name': 'Gio'}}}),
                encoding='utf-8',
            )
            txt = matches / '01_rival.txt'
            txt.write_text(
                '@set: 1-0\n@youtube: https://youtu.be/abcdefghijk\n7A# @won @t:10-16\n',
                encoding='utf-8',
            )
            sidecar = video / '01_rival.landings.json'

            # Valid sidecar -> 0 errors, 0 warnings.
            doc = _valid_doc()
            doc['sets'][0]['landings'] = [doc['sets'][0]['landings'][0]]
            sidecar.write_text(json.dumps(doc), encoding='utf-8')
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = validate_logs.main([str(txt)])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn('0 error(s), 0 warning(s)', buf.getvalue())

            # Malformed JSON -> R13 WARN (exit 0 normally, exit 1 with --strict).
            sidecar.write_text('{bad json', encoding='utf-8')
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = validate_logs.main([str(txt)])
            self.assertEqual(rc, 0)
            self.assertIn('[WARN] R13', buf.getvalue())
            buf_strict = io.StringIO()
            with redirect_stdout(buf_strict):
                rc_strict = validate_logs.main(['--strict', str(txt)])
            self.assertEqual(rc_strict, 1)
            self.assertIn('[ERROR] R13', buf_strict.getvalue())

            # Wrong kind / schema_version.
            sidecar.write_text(
                json.dumps({'kind': 'wrong', 'schema_version': 1, 'sets': []}), encoding='utf-8'
            )
            _, load_warns = analytics.load_landings_sidecar(sidecar)
            self.assertTrue(any('kind' in w for w in load_warns))
            sidecar.write_text(
                json.dumps({'kind': 'va-landings', 'schema_version': 2, 'sets': []}),
                encoding='utf-8',
            )
            _, load_warns = analytics.load_landings_sidecar(sidecar)
            self.assertTrue(any('schema_version' in w for w in load_warns))

            # Over 100 KB budget -> R13 WARN, still validates entries.
            big_doc = _valid_doc()
            big_doc['sets'][0]['landings'] = [
                {
                    **big_doc['sets'][0]['landings'][0],
                    'note': 'x' * (analytics.LANDINGS_MAX_BYTES + 1024),
                }
            ]
            sidecar.write_text(json.dumps(big_doc), encoding='utf-8')
            issues = validate_logs.validate_file(txt, {'7'})
            self.assertTrue(
                any(
                    rule == 'R13' and sev == 'WARN' and 'size budget' in msg
                    for _, sev, rule, msg, _ in issues
                ),
                issues,
            )

            # Orphan sidecar detected in explicit, directory, and whole-repo scans.
            sidecar.write_text(json.dumps(doc), encoding='utf-8')
            orphan = video / '99_missing.landings.json'
            orphan.write_text(json.dumps(doc), encoding='utf-8')
            for args in ([str(orphan)], [str(ds)]):
                buf_o = io.StringIO()
                with redirect_stdout(buf_o):
                    rc_o = validate_logs.main(args)
                self.assertEqual(rc_o, 0)
                self.assertIn('R13', buf_o.getvalue())
                self.assertIn('no matching matches/*.txt log', buf_o.getvalue())

            buf_repo = io.StringIO()
            with (
                patch.object(validate_logs, 'TEAMS_ROOT', root / 'teams'),
                redirect_stdout(buf_repo),
            ):
                rc_repo = validate_logs.main([])
            self.assertEqual(rc_repo, 0)
            self.assertIn('99_missing.landings.json', buf_repo.getvalue())
            self.assertIn('[WARN] R13', buf_repo.getvalue())


if __name__ == '__main__':
    unittest.main()
