"""Dependency-free replay regression tests; synthetic logs never alter teams/."""

import json
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import generate
import validate_logs
from analytics import (
    TOUCH_REVEAL_DELAY_S,
    TOUCHES_MAX_BYTES,
    _new_stats,
    _record,
    _record_assists,
    apply_touches_to_replay,
    calculate_efficiency,
    calculate_player_rating,
    calculate_rating,
    load_touches_sidecar,
    parse_log,
    validate_and_align_touches,
    youtube_video_id,
)
from renderer import render_match_page, render_watch_page
from validate_logs import validate_file

VIDEO = '@youtube: https://youtu.be/abcdefghijk\n'
LOG = VIDEO + '7A# @won @t:10-15\n7A- @lost @t:30-38\n@set: 1-1'


def replay(text):
    """Return the first source set from a synthetic log."""
    return parse_log(text)['replay']['sets'][0]


class ReplayAnalyticsTests(unittest.TestCase):
    def test_legacy_outputs(self):
        parsed = parse_log('7A# 8R+\nS-\n@won:se\n@date: 2026-10-01')
        self.assertEqual(parsed['rallies'], [['7A#', '8R+'], ['S-'], []])
        self.assertEqual(parsed['team']['total'], 3)
        self.assertEqual(parsed['players']['7']['total'], 1)
        self.assertEqual(parsed['match_date'], '2026-10-01')
        self.assertEqual(parsed['rally_timestamps'], [None, None, None])
        self.assertEqual(parsed['rally_outcomes'][0], {'result': None, 'cause': None})
        self.assertFalse(parsed['replay']['sets'][0]['eligible'])

    def test_all_logs_legacy_parity(self):
        source = subprocess.check_output(
            ['git', 'show', '05667c40d4f4afd9bbf011df72d02f4c372e6950:analytics.py'],
            encoding='utf-8',
        )
        legacy = {'__name__': 'legacy_analytics'}
        exec(compile(source, 'legacy_analytics.py', 'exec'), legacy)
        paths = sorted(Path('teams').glob('**/matches/*.txt'))
        # Lower bound only: guards against an empty glob without breaking on new matches.
        self.assertGreaterEqual(len(paths), 17)
        for path in paths:
            text = path.read_text(encoding='utf-8')
            old = legacy['parse_log'](text)
            for variant in (text, text.replace('@start: 7-4\n', '')):
                parsed = parse_log(variant)
                # Additive #56 keys are absent from the legacy parser.
                for stats in [parsed['team'], *parsed['players'].values()]:
                    del stats['assists'], stats['role_blocks']
                for key in old.keys() - {'replay'}:
                    with self.subTest(path=path, key=key):
                        self.assertEqual(
                            json.dumps(parsed[key], ensure_ascii=False),
                            json.dumps(old[key], ensure_ascii=False),
                        )

    def test_start_score_offsets_only_score(self):
        item = replay('@start: 7-4\n' + LOG.replace('1-1', '8-5'))
        self.assertTrue(item['eligible'])
        self.assertEqual(item['start_score'], [7, 4])
        self.assertEqual([s['score'] for s in item['snapshots']], [[7, 4], [8, 4], [8, 5]])
        original = replay(LOG)
        for offset, normal in zip(item['snapshots'], original['snapshots'], strict=True):
            for key in ('team', 'players', 'longest'):
                self.assertEqual(offset[key], normal[key])
        self.assertEqual(item['rallies'], original['rallies'])
        zero = replay('@start: 0-0\n' + LOG)
        self.assertEqual(
            {k: v for k, v in zero.items() if k != 'source'},
            {k: v for k, v in original.items() if k != 'source'},
        )
        json.dumps(item, allow_nan=False)

    def test_start_without_final_and_header_order(self):
        item = replay(VIDEO + '@START: 7-4\n7A# @won @t:1-2')
        self.assertTrue(item['eligible'])
        self.assertFalse(item['reconciled'])
        self.assertEqual(item['snapshots'][-1]['score'], [8, 4])
        self.assertTrue(
            replay('@set: 8-5\n@start: 7-4\n' + LOG.replace('@set: 1-1', ''))['eligible']
        )

    def test_start_misuse_and_hint(self):
        for text, reason in [
            ('@start: 0-0\n@start: 0-0\n' + LOG, 'más de un'),
            (LOG + '\n@start: 0-0', 'antes de la primera'),
            ('@start: 2-0\n' + LOG, 'supera'),
            ('@start: broken\n' + LOG, 'Formato'),
        ]:
            with self.subTest(text=text):
                item = replay(text)
                self.assertFalse(item['eligible'])
                self.assertTrue(any(reason in d for d in item['diagnostics']))
        item = replay(LOG.replace('1-1', '8-5'))
        self.assertIn(
            'Faltan 7 ganados y 4 perdidos; si la grabación empezó tarde, agrega `@start: 7-4`.',
            item['diagnostics'],
        )
        self.assertFalse(
            any('Faltan' in d for d in replay(LOG.replace('1-1', '0-1'))['diagnostics'])
        )

    def test_hint_replaces_existing_offset(self):
        item = replay('@start: 7-4\n' + LOG.replace('1-1', '8-6'))
        self.assertFalse(item['eligible'])
        self.assertIn(
            'Faltan 7 ganados y 5 perdidos; si la grabación empezó tarde, agrega `@start: 7-5`.',
            item['diagnostics'],
        )
        self.assertTrue(replay('@start: 7-5\n' + LOG.replace('1-1', '8-6'))['eligible'])

    def test_validator_r10(self):
        cases = [
            ('@start: bad\n' + LOG, ['ERROR']),
            ('@start: 0-0\n@start: 0-0\n' + LOG, ['WARN']),
            (LOG + '\n@start: 0-0', ['WARN']),
            ('@start: 2-0\n' + LOG, ['WARN']),
            ('@start: 0-0\n' + LOG, []),
            ('@start: 7-4\n7A# @won', []),
            (LOG + '\n---\n@start: 0-0\n' + LOG, []),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'match.txt'
            for text, expected in cases:
                path.write_text(text, encoding='utf-8')
                issues = validate_file(path, {'7'})
                self.assertEqual([i[1] for i in issues if i[2] == 'R10'], expected)

    def test_eligible_and_snapshot_boundaries(self):
        item = replay(LOG)
        self.assertTrue(item['eligible'])
        self.assertTrue(item['reconciled'])
        self.assertEqual([s['score'] for s in item['snapshots']], [[0, 0], [1, 0], [1, 1]])
        self.assertEqual(item['snapshots'][0]['team']['touches'], 0)
        self.assertIsNone(item['snapshots'][0]['team']['attack_efficiency'])
        self.assertIsNone(item['snapshots'][0]['players'][0]['rating'])
        self.assertIsNone(item['snapshots'][0]['longest'])
        self.assertEqual(item['snapshots'][-1]['longest']['id'], 's1-r2')
        json.dumps(item, allow_nan=False)

    def test_all_prefix_formulas(self):
        lines = [
            '7S# @won @t:1-3',
            '8R- 7E+ A# @won @t:4-6',
            '8B# @won @t:7-9',
            '7A- D- @lost @t:10-12',
            '@won:se @t:12-12',
        ]
        item = replay(VIDEO + '\n'.join(lines))
        self.assertTrue(item['eligible'])
        for index, snapshot in enumerate(item['snapshots'][1:], 1):
            prefix = parse_log('\n'.join(lines[:index]))
            team = snapshot['team']
            self.assertEqual(team['touches'], prefix['team']['total'])
            self.assertEqual(team['rating'], calculate_rating(prefix['team']))
            self.assertEqual(
                team['attack_efficiency'], calculate_efficiency(prefix['team'])['attack_eff']
            )
            self.assertEqual(team['errors'], prefix['team']['grades']['-'])
            for row in snapshot['players']:
                stats = prefix['players'].get(row['number'])
                self.assertEqual(row['touches'], stats['total'] if stats else 0)
                self.assertEqual(
                    row['rating'], calculate_player_rating(stats, 'U') if stats else None
                )
        final = item['snapshots'][-1]
        self.assertEqual(final['team']['aces'], 1)
        self.assertEqual(final['team']['kills'], 1)
        self.assertEqual(final['team']['blocks'], 1)
        self.assertEqual(final['team']['errors'], 3)
        self.assertEqual(sum(p['touches'] for p in final['players']), 5)
        self.assertEqual(final['team']['touches'], 7)
        self.assertEqual(final['longest']['id'], 's1-r1')  # first duration tie

    def test_points_in_every_team_and_player_snapshot(self):
        item = replay(VIDEO + '7S# @won @t:1-2\n7A# @won @t:3-4\n8B# @won @t:5-6')
        self.assertTrue(item['eligible'])
        for snapshot in item['snapshots']:
            for counts in [snapshot['team'], *snapshot['players']]:
                self.assertEqual(
                    counts['points'], counts['aces'] + counts['kills'] + counts['blocks']
                )
                self.assertEqual(
                    set(counts) - {'number'},
                    {
                        'touches',
                        'aces',
                        'kills',
                        'blocks',
                        'points',
                        'errors',
                        'attack_efficiency',
                        'rating',
                    },
                )
        final = item['snapshots'][-1]
        self.assertEqual(final['team']['points'], 3)
        self.assertEqual([p['points'] for p in final['players']], [2, 1])

    def test_missing_final_score_is_not_reconciled(self):
        item = replay(VIDEO + 'S# @won @t:0-0')
        self.assertTrue(item['eligible'])
        self.assertFalse(item['reconciled'])
        self.assertEqual(item['snapshots'][1]['score'], [1, 0])
        self.assertEqual(item['snapshots'][1]['longest']['duration'], 0)
        self.assertEqual(item['snapshots'][1]['players'], [])

    def test_each_ineligibility_condition(self):
        bad = [
            '7A# @t:1-2',
            '7A# @won @lost @t:1-2',
            '7A# @won @t:1',
            '7A# @won @t:2-1',
            '7A# @won @t:-1-2',
            '7A# @won @t:nan-inf',
            '7A# @won @t:1-2 @t:3-4',
            '7A# @won @t:1-2 garbage',
            '@won @t:1-2',
            '@lost @t:1-2',
            '@won:re @t:1-2',
            '@t:1-2',
            '7A# @won @t:1-5\n7A- @lost @t:4-6',
            '7A# @won @t:10-15\n7A- @lost @t:1-2',
            '7A# @won @t:1-2\n@set: 0-1',
            '7A# @won @t:1-2\n@set: 1-0\n@set: 2-0',
            '7A# @won @t:1-2\n--- SEGUNDO SET ---',
            '7A# @won @t:1-2\n(Sin registro)',
            '7A# @won @t:1-2\n@set: broken',
            '7A# @won:other @t:1-2',
            '7A# @won @t:' + '9' * 400 + '-999',
            '',
        ]
        for line in bad:
            with self.subTest(line=line):
                item = replay(VIDEO + line)
                self.assertFalse(item['eligible'])
                self.assertTrue(item['diagnostics'])
                self.assertEqual(item['snapshots'], [])

    def test_video_validation(self):
        for url in [
            'https://youtu.be/abcdefghijk',
            'https://www.youtube.com/watch?v=abcdefghijk&t=10',
            'https://youtube.com/embed/abcdefghijk',
            'https://youtube.com/shorts/abcdefghijk',
        ]:
            self.assertEqual(youtube_video_id(url), 'abcdefghijk')
        for url in [
            'https://youtu.be/short',
            'https://youtube.com.evil/watch?v=abcdefghijk',
            'javascript:abcdefghijk',
            'https://youtube.com/watch?v=abcdefghijk&v=abcdefghijk',
            'https://youtube.com/other/abcdefghijk',
            'https://user@youtube.com/watch?v=abcdefghijk',
        ]:
            self.assertIsNone(youtube_video_id(url))
            self.assertFalse(replay('@youtube: ' + url + '\n7A# @won @t:1-2')['eligible'])
        self.assertFalse(replay(VIDEO + VIDEO + '7A# @won @t:1-2')['eligible'])
        self.assertFalse(replay('7A# @won @t:1-2')['eligible'])

    def test_set_associations_and_empty_blocks(self):
        text = (
            '---\n---\n' + LOG + '\n---\n---\n'
            '@youtube: https://youtu.be/ABCDEFGHIJK\n'
            '8S# @won @t:0-0\n@set: 1-0\n---\n'
        )
        sets = parse_log(text)['replay']['sets']
        self.assertEqual(len(sets), 2)
        self.assertEqual([s['number'] for s in sets], [1, 2])
        self.assertEqual([s['video_id'] for s in sets], ['abcdefghijk', 'ABCDEFGHIJK'])
        self.assertEqual(sets[1]['rallies'][0]['id'], 's2-r1')
        self.assertTrue(all(s['eligible'] for s in sets))

    def test_mixed_sets_and_comments(self):
        sets = parse_log(LOG + '\n---\n' + VIDEO + '8S#\n')['replay']['sets']
        self.assertEqual([s['eligible'] for s in sets], [True, False])
        self.assertTrue(replay(VIDEO + '# comment\n7A# @won @t:1-2 # comment')['eligible'])
        self.assertEqual(parse_log('# comment\n---\n---')['replay']['sets'], [])


class ReplayRenderingTests(unittest.TestCase):
    def test_safe_payload_and_initial_html(self):
        name = '</script><img src=x onerror=alert(1)>&\u2028'
        page = render_watch_page(
            '<Test & Match>',
            parse_log(LOG)['replay'],
            {'7': name},
            'a".html',
            'Test & Team',
            'Opponent <One>',
        )
        self.assertIn('&lt;Test &amp; Match&gt;', page)
        self.assertIn('href="a&quot;.html"', page)
        self.assertNotIn(name, page)
        data = re.search(
            r'<script id="replay-data" type="application/json">(.*?)</script>', page, re.S
        )
        self.assertEqual(json.loads(data.group(1))['names']['7'], name)
        self.assertNotIn('final_score', data.group(1))
        self.assertNotIn('"source"', data.group(1))
        self.assertIn('Contiene resultados finales', page)
        self.assertIn('Test &amp; Team', page)
        self.assertIn('Opponent &lt;One&gt;', page)
        self.assertIn('aria-live="polite">0 ' + chr(0x2013) + ' 0', page)
        self.assertLess(page.index('report-header'), page.index('replay-workspace'))
        self.assertLess(page.index('replay-scoreboard'), page.index('replay-workspace'))
        self.assertLess(page.index('replay-video'), page.index('replay-context'))
        self.assertLess(page.index('replay-context'), page.index('id="replay-current"'))
        self.assertLess(page.index('id="replay-current"'), page.index('replay-controls'))
        self.assertNotIn('replay-subtitle', page)
        scoreboard = re.search(
            r'<div class="stat-card replay-scoreboard".*?</div>\s*</div>', page, re.S
        ).group(0)
        self.assertNotIn('replay-current', scoreboard)
        self.assertNotIn('replay-start-note', scoreboard)
        self.assertLess(page.index('replay-playback'), page.index('replay-video'))
        self.assertLess(page.index('replay-controls'), page.index('replay-details'))
        self.assertLess(page.index('replay-controls'), page.index('Jugadores'))
        self.assertLess(page.index('Jugadores'), page.index('Estadísticas del set'))
        self.assertLess(page.index('Estadísticas del set'), page.index('Jugadas del set'))
        self.assertEqual(
            re.findall(r'<th scope="col">(.*?)</th>', page),
            ['Jugador', 'Toques', 'Puntos', 'Errores', 'Rating'],
        )
        self.assertNotIn('Bloqueos', page)
        self.assertIn('Toques registrados, no estadísticas del rival</p>', page)
        self.assertIn(
            '<a href="a&quot;.html" title="Contiene resultados finales">Reporte completo</a>',
            page,
        )
        self.assertLess(page.index('</table>'), page.index('Detalle por acción'))
        self.assertLess(page.index('Detalle por acción'), page.index('Estadísticas del set'))
        controls = re.search(r'<nav class="replay-controls".*?</nav>', page, re.S).group(0)
        self.assertNotIn('replay-youtube', controls)
        self.assertIn('id="replay-youtube" class="replay-link" hidden', page)
        self.assertIn('id="replay-scope" class="replay-muted" hidden></p>', page)
        self.assertIn('id="replay-reconciliation" class="replay-muted" hidden></p>', page)
        self.assertNotIn('Estadísticas del set hasta este momento', page)
        self.assertNotIn('Set verificado contra el marcador registrado', page)
        self.assertIn('Abrir el video en YouTube ↗</a>', page)
        self.assertLess(page.index('id="replay-status"'), page.index('id="replay-youtube"'))
        self.assertLess(page.index('id="replay-youtube"'), page.index('Jugadores'))
        self.assertIn('data-replay="next" aria-label="Siguiente jugada ▶"', page)
        self.assertIn('data-replay="repeat" aria-label="◀ Repetir jugada"', page)
        self.assertIn('class="replay-label-short" aria-hidden="true">◀ Repetir</span>', page)
        self.assertIn('class="replay-label-short" aria-hidden="true">Siguiente ▶</span>', page)
        self.assertIn('disabled><span class="replay-label-full">Siguiente', page)
        self.assertNotIn('data-replay="longest"', page)
        self.assertNotIn('replay-longest', page)
        self.assertIn('id="replay-rallies"', page)
        self.assertIn('+ Punto ganado · - Punto perdido', page)
        self.assertIn('class="section-title collapsed"', page)

    def test_replay_link_styles_are_scoped(self):
        css = (Path(__file__).resolve().parents[1] / 'styles.css').read_text(encoding='utf-8')
        link_rules = [
            (selector.strip(), declarations)
            for selectors, declarations in re.findall(r'([^{}]+)\{([^{}]*)\}', css)
            for selector in selectors.split(',')
            if '.replay-link' in selector
        ]
        report_rules = [
            declarations
            for selector, declarations in link_rules
            if '.replay-viewer' not in selector
        ]
        self.assertEqual(len(report_rules), 1)
        self.assertEqual(
            dict(re.findall(r'([\w-]+):\s*([^;]+);', report_rules[0])),
            {
                'background': 'var(--surface-2)',
                'color': 'var(--text-main)',
                'border': '1px solid var(--primary)',
                'border-radius': '6px',
                'padding': '10px',
                'font': 'inherit',
            },
        )
        self.assertTrue(any('.replay-viewer .replay-link' == s for s, _ in link_rules))

    def test_replay_detail_link_styles_are_scoped(self):
        css = (Path(__file__).resolve().parents[1] / 'styles.css').read_text(encoding='utf-8')
        link_rules = {
            selector.strip(): dict(re.findall(r'([\w-]+):\s*([^;]+);', declarations))
            for selectors, declarations in re.findall(r'([^{}]+)\{([^{}]*)\}', css)
            for selector in selectors.split(',')
            if '.replay-detail-note a' in selector
        }
        self.assertEqual(
            link_rules,
            {
                '.replay-viewer .replay-detail-note a': {
                    'color': 'var(--primary)',
                    'font-weight': '600',
                    'text-decoration': 'none',
                },
                '.replay-viewer .replay-detail-note a:hover': {
                    'text-decoration': 'underline',
                },
            },
        )

    def test_start_score_initial_html(self):
        page = render_watch_page(
            'Test',
            parse_log('@start: 7-4\n' + LOG.replace('1-1', '8-5'))['replay'],
            {},
            'report.html',
        )
        self.assertIn('aria-live="polite">7 ' + chr(0x2013) + ' 4', page)
        self.assertIn('La grabación inicia con el marcador 7–4.', page)
        self.assertIn('Estadísticas registradas en la grabación', page)
        self.assertNotIn('Estadísticas del set hasta este momento', page)
        self.assertIn('id="replay-reconciliation" class="replay-muted" hidden></p>', page)

    def test_unreconciled_set_keeps_only_the_missing_score_warning(self):
        log = VIDEO + '7A# @won @t:10-15'
        page = render_watch_page('Test', parse_log(log)['replay'], {}, 'report.html')
        self.assertIn(
            'id="replay-reconciliation" class="replay-muted">'
            'Sin marcador final registrado; no hay reconciliación independiente del resultado.</p>',
            page,
        )
        self.assertIn('id="replay-scope" class="replay-muted" hidden></p>', page)
        self.assertNotIn('Set verificado contra el marcador registrado', page)

    def test_scoreboard_opponent_fallback(self):
        page = render_watch_page(
            'Title without separator', parse_log(LOG)['replay'], {}, 'report.html'
        )
        self.assertIn('class="replay-side-label">Equipo</span>', page)
        self.assertIn('class="replay-side-label">Rival</span>', page)

    def test_report_stats_pill_is_first_and_escaped(self):
        parsed = parse_log(LOG)
        page = render_match_page(
            'Test', parsed, '22/10/2026', parsed['replay'], 'match_watch.html?a="1"&b=2'
        )
        links = re.search(r'<div class="youtube-banner__links">(.*?)</div>', page).group(1)
        pill = re.search(
            r'<a\b[^>]*><span class="youtube-set-link__surface">.*?</span></a>', links
        ).group(0)
        self.assertTrue(links.startswith(pill))
        self.assertIn('class="youtube-set-link youtube-set-link--stats"', pill)
        self.assertIn('>▶ Ver con estadísticas</span>', pill)
        self.assertIn('href="match_watch.html?a=&quot;1&quot;&amp;b=2"', pill)
        self.assertNotIn('target=', pill)
        self.assertNotIn('rel=', pill)
        self.assertIn('<div class="youtube-banner__sets">', links)
        self.assertLess(links.index(pill), links.index('>▶ Set 1</span>'))
        self.assertEqual(page.count('Ver con estadísticas'), 1)
        self.assertNotIn('<aside class="replay-notice">', page)

    def test_report_stats_pill_without_video_urls(self):
        parsed = parse_log(LOG)
        parsed['youtube_urls'] = []
        page = render_match_page('Test', parsed, '22/10/2026', parsed['replay'], 'watch.html')
        links = re.search(r'<div class="youtube-banner__links">(.*?)</div>', page).group(1)
        self.assertIn('youtube-set-link--stats', links)
        self.assertIn('href="watch.html"', links)
        self.assertIn('>▶ Ver con estadísticas</span>', links)
        self.assertNotIn('>Set ', links)
        self.assertNotIn('youtube-banner__sets', links)
        self.assertEqual(links.count('<a '), 1)
        self.assertNotIn('<aside class="replay-notice">', page)

    def test_report_groups_sets_without_viewer_and_escapes_video_urls(self):
        parsed = parse_log(LOG)
        parsed['youtube_urls'] = ['https://youtu.be/abcdefghijk?a="x"&b=2'] * 3
        page = render_match_page('Test', parsed, '17/11/2026')
        group = re.search(r'<div class="youtube-banner__sets">(.*?)</div>', page).group(1)
        self.assertEqual(group.count('class="youtube-set-link"'), 3)
        self.assertIn('href="https://youtu.be/abcdefghijk?a=&quot;x&quot;&amp;b=2"', group)
        self.assertEqual(group.count('class="youtube-set-link__surface"'), 3)
        self.assertEqual(group.count('target="_blank" rel="noopener noreferrer"'), 3)
        self.assertNotIn('youtube-set-link--stats', page)

    def test_mixed_exclusions_and_legacy_report(self):
        parsed = parse_log(LOG + '\n---\n' + VIDEO + '8S# @won @t:1')
        old = render_match_page('Test', parsed, '21/10/2026')
        self.assertNotIn('Ver con estadísticas', old)
        page = render_match_page('Test', parsed, '21/10/2026', parsed['replay'], 'match_watch.html')
        self.assertIn('Ver con estadísticas', page)
        notice = re.search(r'<aside class="replay-notice">(.*?)</aside>', page).group(1)
        self.assertTrue(notice.startswith('<details>'))
        self.assertIn('Set 2:', notice)
        self.assertNotIn('Ver con estadísticas', notice)
        viewer = render_watch_page('Test', parsed['replay'], {}, 'match.html')
        self.assertIn('Set 2:', viewer)
        self.assertNotIn('Reproducción sincronizada no disponible.', viewer)
        data = re.search(r'type="application/json">(.*?)</script>', viewer, re.S)
        self.assertEqual(len(json.loads(data.group(1))['sets']), 1)
        bad = parse_log(VIDEO + '7A#')
        report = render_match_page('Test', bad, '21/10/2026', bad['replay'])
        self.assertNotIn('Ver con estadísticas', report)
        self.assertNotIn('youtube-set-link--stats', report)
        self.assertIn('Reproducción sincronizada no disponible.', report)


class ReplayIntegrationTests(unittest.TestCase):
    def test_source_to_output_and_precise_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            matches = source / 'matches'
            matches.mkdir(parents=True)
            (source / 'team.json').write_text(
                json.dumps(
                    {
                        'team': 'Test',
                        'tournament': 'Synthetic',
                        'roster': {'7': {'name': 'Player', 'position': 'OH'}},
                    }
                ),
                encoding='utf-8',
            )
            path = matches / '01_test.txt'
            path.write_text(LOG, encoding='utf-8')
            out = root / 'docs' / 'test' / 'synthetic'
            with (
                patch.object(generate, 'DOCS_ROOT', root / 'docs'),
                patch.object(generate, 'DATA_ROOT', root / 'data'),
                patch.object(generate, 'parse_log', wraps=parse_log) as parser,
                redirect_stdout(StringIO()),
            ):
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
                self.assertEqual(parser.call_count, 1)
                report = (out / '01_test.html').read_text(encoding='utf-8')
                self.assertIn('href="01_test_watch.html"', report)
                watch = out / '01_test_watch.html'
                self.assertTrue(watch.exists())
                content = watch.read_bytes()
                self.assertEqual((out / 'viewer.js').read_bytes(), Path('viewer.js').read_bytes())
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
                self.assertEqual(watch.read_bytes(), content)
                # Known ineligible stem loses only its own stale watch page.
                neighbor = out / 'unrelated_watch.html'
                neighbor.write_text('preserve', encoding='utf-8')
                path.write_text('7A#', encoding='utf-8')
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
                self.assertFalse(watch.exists())
                self.assertEqual(neighbor.read_text(encoding='utf-8'), 'preserve')
                self.assertNotIn(
                    'Ver con estadísticas', (out / '01_test.html').read_text(encoding='utf-8')
                )
                # Even a zero-touch known source cleans up its stale watch file.
                watch.write_text('stale', encoding='utf-8')
                path.write_text('@won @t:0-1', encoding='utf-8')
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
                self.assertFalse(watch.exists())
                # A fully graded touchless serve-fault set is publishable.
                path.write_text(VIDEO + '@won:se @t:0-0\n@set: 1-0', encoding='utf-8')
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
                self.assertTrue(watch.exists())


class TouchLiveStatsTests(unittest.TestCase):
    def _touches_doc(self, rallies, set_index=1, kind='va-touch-times', schema_version=1):
        return {
            'schema_version': schema_version,
            'kind': kind,
            'dataset': 'test/synthetic',
            'match_file': '01_test',
            'sets': [{'set_index': set_index, 'rallies': rallies}],
        }

    def test_no_sidecar_leaves_replay_and_html_without_touch_events(self):
        parsed = parse_log(LOG)
        self.assertNotIn('touch_events', parsed['replay']['sets'][0])
        html = render_watch_page('Test', parsed['replay'], {'7': 'Player'}, '01_test.html')
        self.assertNotIn('touch_events', html)

    def test_touch_events_match_engine_ratings_and_respect_role_override(self):
        text = (
            '@youtube: https://youtu.be/abcdefghijk\n'
            '@role: 5 S\n'
            '7R+ 5E# 8A# @won @t:10-16\n'
            '7A- @lost @t:20-26\n'
            '@set: 1-1'
        )
        positions = {'7': 'OH', '5': 'OH', '8': 'MB'}
        touches = self._touches_doc(
            [
                {
                    'rally_index': 1,
                    'run_window': [3.0, 18.0],
                    'tokens': ['7R+', '5E#', '8A#'],
                    't': [10.0, 11.5, 13.0],
                },
                {
                    'rally_index': 2,
                    'run_window': [18.0, 28.0],
                    'tokens': ['7A-'],
                    't': [21.0],
                },
            ]
        )
        parsed = parse_log(text, positions)
        apply_touches_to_replay(parsed['replay'], touches, positions)
        rset = parsed['replay']['sets'][0]
        self.assertIn('touch_events', rset)
        r1_events, r2_events = rset['touch_events']
        self.assertEqual([ev['t'] for ev in r1_events], [11.0, 12.5, 14.0])
        self.assertEqual([ev['t'] for ev in r2_events], [22.0])

        # Independently compute cumulative team & player ratings for each prefix.
        expected_team = _new_stats()
        expected_players = {'5': _new_stats(), '7': _new_stats(), '8': _new_stats()}
        prefixes = [
            ('7R+', None),
            ('5E#', ('7R+', '5E#')),
            ('8A#', ('5E#', '8A#')),
        ]
        for ev, (tok, pair) in zip(r1_events, prefixes, strict=True):
            num, action, grade = tok[:-2], tok[-2], tok[-1]
            _record(expected_team, action, grade)
            _record(expected_players[num], action, grade)
            if pair is not None:
                _record_assists(list(pair), expected_players, expected_team)
            self.assertEqual(ev['team']['rating'], calculate_rating(expected_team))
            for row in ev['players']:
                pstats = expected_players[row['number']]
                block = {
                    'touches': pstats['total'],
                    'sets': pstats['actions']['E']['tot'],
                    'role': 'S' if row['number'] == '5' else None,
                }
                expected_rating = calculate_player_rating(
                    {**pstats, 'role_blocks': [block]}, positions[row['number']]
                )
                self.assertEqual(row['rating'], expected_rating)

        # Rally-end snapshots stay untouched: score & longest remain rally-end only.
        self.assertEqual(rset['snapshots'][0]['score'], [0, 0])
        self.assertEqual(rset['snapshots'][1]['score'], [1, 0])
        self.assertIsNone(rset['snapshots'][0]['longest'])
        self.assertEqual(rset['snapshots'][1]['longest']['duration'], 6.0)

        # Second rally inherits completed rally 1 stats (including setter assist).
        _record(expected_team, 'A', '-')
        _record_players = expected_players['7']
        _record(_record_players, 'A', '-')
        self.assertEqual(r2_events[0]['team']['rating'], calculate_rating(expected_team))
        self.assertEqual(r2_events[0]['team']['errors'], 1)
        self.assertEqual(r2_events[0]['players'][0]['number'], '7')
        self.assertEqual(r2_events[0]['players'][0]['touches'], 2)

        # Watch page HTML forwards touch_events.
        html = render_watch_page(
            'Test', parsed['replay'], {'5': 'S', '7': 'OH', '8': 'MB'}, 'x.html'
        )
        self.assertIn('"touch_events"', html)

    def test_overlap_serve_touch_warns_and_clamps_to_prev_rally_end(self):
        text = (
            '@youtube: https://youtu.be/abcdefghijk\n'
            '7A# @won @t:10-15\n'
            '7S+ 7A# @won @t:16-22\n'
            '@set: 2-0'
        )
        # run_window starts at 14.0 (< prev_rally.end 15.0) and holds a serve touch at 14.2.
        touches = self._touches_doc(
            [
                {
                    'rally_index': 2,
                    'run_window': [14.0, 24.0],
                    'tokens': ['7S+', '7A#'],
                    't': [14.2, 21.8],
                }
            ]
        )
        replay = parse_log(text)['replay']
        warnings = apply_touches_to_replay(replay, touches, {'7': 'OH'})
        self.assertTrue(any('overlaps adjacent rally window' in msg for msg, _ in warnings))
        # First touch: 14.2 + 1.0 = 15.2 (>= prev_end 15.0). Second: 21.8 + 1.0 capped at 22.0.
        r2_events = replay['sets'][0]['touch_events'][1]
        self.assertEqual([ev['t'] for ev in r2_events], [15.2])

        # Touch even earlier (13.0 + 1.0 = 14.0 < prev_end 15.0) clamps reveal_t up to 15.0.
        touches['sets'][0]['rallies'][0]['run_window'] = [12.0, 24.0]
        touches['sets'][0]['rallies'][0]['t'] = [13.0, 18.0]
        replay2 = parse_log(text)['replay']
        warnings2 = apply_touches_to_replay(replay2, touches, {'7': 'OH'})
        self.assertTrue(any('overlaps adjacent rally window' in msg for msg, _ in warnings2))
        self.assertEqual([ev['t'] for ev in replay2['sets'][0]['touch_events'][1]], [15.0, 19.0])

        # Older sidecar without run_window falls back to [prev_end, rally.end + 2.0].
        old_doc = self._touches_doc(
            [{'rally_index': 2, 'tokens': ['7S+', '7A#'], 't': [15.5, 19.0]}]
        )
        aligned, old_warnings = validate_and_align_touches(parse_log(text)['replay'], old_doc)
        self.assertEqual(old_warnings, [])
        self.assertEqual(aligned[1][2], [15.5, 19.0])
        bad_old = self._touches_doc(
            [{'rally_index': 2, 'tokens': ['7S+', '7A#'], 't': [14.5, 19.0]}]
        )
        aligned_bad, bad_warnings = validate_and_align_touches(parse_log(text)['replay'], bad_old)
        self.assertEqual(aligned_bad, {})
        self.assertTrue(any('fallback window' in msg for msg, _ in bad_warnings))

    def test_four_decimal_end_clamps_without_rounding_below_prev_end(self):
        text = (
            '@youtube: https://youtu.be/abcdefghijk\n'
            '7A# @won @t:1-10.0004\n'
            '7S+ 7A# @won @t:12-20.0004\n'
            '@set: 2-0'
        )
        touches = self._touches_doc(
            [
                {
                    'rally_index': 2,
                    'run_window': [8.0, 22.0],
                    'tokens': ['7S+', '7A#'],
                    't': [8.9, 18.0],
                }
            ]
        )
        replay = parse_log(text, {'7': 'OH'})['replay']
        warnings = apply_touches_to_replay(replay, touches, {'7': 'OH'})
        self.assertTrue(any('overlaps adjacent rally window' in msg for msg, _ in warnings))
        r2_events = replay['sets'][0]['touch_events'][1]
        self.assertEqual(r2_events[0]['t'], 10.0004)
        self.assertGreaterEqual(r2_events[0]['t'], 10.0004)
        self.assertLess(r2_events[0]['t'], 20.0004)

    def test_validate_logs_r12_warn_only_and_generate_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            matches = source / 'matches'
            video = source / 'video'
            matches.mkdir(parents=True)
            video.mkdir(parents=True)
            (source / 'team.json').write_text(
                json.dumps(
                    {
                        'team': 'Test',
                        'tournament': 'Synthetic',
                        'roster': {'7': {'name': 'Player', 'position': 'OH'}},
                    }
                ),
                encoding='utf-8',
            )
            txt = matches / '01_test.txt'
            txt.write_text(LOG, encoding='utf-8')
            sidecar = video / '01_test.touches.json'
            # Mismatched tokens -> R12 WARN, exit 0 without --strict, exit 1 with --strict.
            sidecar.write_text(
                json.dumps(
                    self._touches_doc(
                        [
                            {
                                'rally_index': 1,
                                'run_window': [3.0, 17.0],
                                'tokens': ['7S+'],
                                't': [11.0],
                            }
                        ]
                    )
                ),
                encoding='utf-8',
            )
            buf = StringIO()
            with redirect_stdout(buf):
                rc = validate_logs.main([str(sidecar)])
            self.assertEqual(rc, 0)
            self.assertIn('[WARN] R12', buf.getvalue())
            buf_strict = StringIO()
            with redirect_stdout(buf_strict):
                rc_strict = validate_logs.main(['--strict', str(sidecar)])
            self.assertEqual(rc_strict, 1)
            self.assertIn('[ERROR] R12', buf_strict.getvalue())

            # Corrupt JSON also warns and generate still builds without touch_events.
            sidecar.write_text('{bad json', encoding='utf-8')
            issues = validate_logs.validate_file(txt, {'7'})
            self.assertTrue(any(rule == 'R12' and sev == 'WARN' for _, sev, rule, _, _ in issues))
            with (
                patch.object(generate, 'DOCS_ROOT', root / 'docs'),
                patch.object(generate, 'DATA_ROOT', root / 'data'),
                redirect_stdout(StringIO()),
            ):
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
            watch = root / 'docs' / 'test' / 'synthetic' / '01_test_watch.html'
            self.assertNotIn('touch_events', watch.read_text(encoding='utf-8'))

            # Valid sidecar is picked up by generate._generate_dataset.
            sidecar.write_text(
                json.dumps(
                    self._touches_doc(
                        [
                            {
                                'rally_index': 1,
                                'run_window': [3.0, 17.0],
                                'tokens': ['7A#'],
                                't': [11.0],
                            }
                        ]
                    )
                ),
                encoding='utf-8',
            )
            with (
                patch.object(generate, 'DOCS_ROOT', root / 'docs'),
                patch.object(generate, 'DATA_ROOT', root / 'data'),
                redirect_stdout(StringIO()),
            ):
                generate._generate_dataset('test', 'synthetic', source, '21/10/2026')
            self.assertIn('"touch_events"', watch.read_text(encoding='utf-8'))

            # Orphan sidecar without paired .txt warns with R12 (explicit and directory mode).
            orphan = video / '99_missing.touches.json'
            orphan.write_text('{}', encoding='utf-8')
            buf_orphan = StringIO()
            with redirect_stdout(buf_orphan):
                rc_orphan = validate_logs.main([str(orphan)])
            self.assertEqual(rc_orphan, 0)
            self.assertIn('R12', buf_orphan.getvalue())
            self.assertIn('no matching', buf_orphan.getvalue())

            buf_dir = StringIO()
            with redirect_stdout(buf_dir):
                rc_dir = validate_logs.main([str(source)])
            self.assertEqual(rc_dir, 0)
            self.assertIn('99_missing.touches.json', buf_dir.getvalue())
            self.assertIn('[WARN] R12', buf_dir.getvalue())

            # Size budget warns while still loading the valid sidecar.
            big_doc = self._touches_doc(
                [
                    {
                        'rally_index': 1,
                        'run_window': [3.0, 17.0],
                        'tokens': ['7A#'],
                        't': [11.0],
                    }
                ]
            )
            big_doc['padding'] = 'x' * TOUCHES_MAX_BYTES
            sidecar.write_text(json.dumps(big_doc), encoding='utf-8')
            loaded, load_warnings = load_touches_sidecar(sidecar)
            self.assertIsNotNone(loaded)
            self.assertTrue(any('size budget' in msg for msg in load_warnings))
            issues = validate_logs.validate_file(txt, {'7'})
            self.assertTrue(
                any(
                    rule == 'R12' and sev == 'WARN' and 'size budget' in msg
                    for _, sev, rule, msg, _ in issues
                )
            )

    def test_timed_45_rally_payload_within_4x_budget(self):
        lines = ['@youtube: https://youtu.be/abcdefghijk']
        rallies = []
        t = 10.0
        for i in range(1, 46):
            lines.append(f'7A# @won @t:{t:.1f}-{t + 6.0:.1f}')
            rallies.append(
                {
                    'rally_index': i,
                    'run_window': [t - 2.0, t + 8.0],
                    'tokens': ['7A#'],
                    't': [t + 1.0],
                }
            )
            t += 10.0
        lines.append('@set: 45-0')
        text = '\n'.join(lines)
        base_set = parse_log(text, {'7': 'OH'})['replay']['sets'][0]
        timed_replay = parse_log(text, {'7': 'OH'})['replay']
        apply_touches_to_replay(timed_replay, self._touches_doc(rallies), {'7': 'OH'})
        timed_set = timed_replay['sets'][0]
        base_bytes = len(json.dumps(base_set, ensure_ascii=False))
        timed_bytes = len(json.dumps(timed_set, ensure_ascii=False))
        self.assertLessEqual(timed_bytes, base_bytes * 4)
        self.assertEqual(TOUCH_REVEAL_DELAY_S, 1.0)


if __name__ == '__main__':
    unittest.main()
