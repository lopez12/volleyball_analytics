from analytics import parse_log
from video_ai.common import WARN
from video_ai.rotation import analyze_set, serving_from_tokens

LINEUP = {'1': '12', '2': '2', '3': '13', '4': '7', '5': '8', '6': '11'}


def _set(lines, start=None):
    header = '@set: 9-9\n@youtube: https://youtu.be/AAAAAAAAAAA\n'
    if start:
        header += f'@start: {start}\n'
    log = header + ''.join(f'{line} @t:{10 * i}-{10 * i + 5}\n' for i, line in enumerate(lines))
    [replay_set] = parse_log(log)['replay']['sets']
    return replay_set['source']['rallies'], replay_set['start_score']


def test_serving_team_from_the_first_touch():
    assert serving_from_tokens(['7S+', '2D+'], {'result': 'won', 'cause': None}) == ('own', '7')
    assert serving_from_tokens(['13R-'], {'result': 'lost', 'cause': None}) == ('opponent', None)
    assert serving_from_tokens([], {'result': 'won', 'cause': 'se'}) == ('opponent', None)
    assert serving_from_tokens(['2D+'], None) == (None, None)


def test_rotation_follows_side_outs_and_tracks_a_substitution():
    rallies, start = _set(
        [
            '12S+ 2D+ 8E# 2A# @won',
            '12S- @lost',
            '13R+ 12E# 7A# @won',
            '2S# @won',
            '2S- @lost',
            '22R+ 12E+ 7A# @won',
            '22S+ @won',
        ]
    )
    result = analyze_set(rallies, start, LINEUP)
    assert result['r0'] == 0
    assert [r['serving'] for r in result['rallies']] == ['own'] * 2 + ['opponent'] + ['own'] * 2 + [
        'opponent',
        'own',
    ]
    assert [r['rotation'] for r in result['rallies']] == [0, 0, 0, 1, 1, 1, 2]
    assert result['substitutions'] == [{'rally': 6, 'in': '22', 'out': '13', 'evidence': 'serve'}]
    assert result['rallies'][6]['positions'] == {
        '1': '22',
        '2': '7',
        '3': '8',
        '4': '11',
        '5': '12',
        '6': '2',
    }
    assert result['issues'] == []


def test_a_returning_player_replaces_their_replacement():
    rallies, start = _set(
        [
            '12S+ @won',
            '12S- @lost',
            '13R+ 12E# 7A# @won',
            '2S- @lost',
            '22R+ 12E+ 7A# @won',
            '22S- @lost',
            '13R+ 12E# 8A# @won',
        ]
    )
    result = analyze_set(rallies, start, LINEUP)
    assert result['substitutions'] == [
        {'rally': 5, 'in': '22', 'out': '13', 'evidence': 'serve'},
        {'rally': 7, 'in': '13', 'out': '22', 'evidence': 'return'},
    ]
    assert result['rallies'][6]['positions']['1'] == '13'


def test_rotations_played_before_the_recording_are_voted_from_servers():
    rallies, start = _set(['7S+ @won', '7S- @lost', '13R+ 7A# @won', '8S+ @won'], start='5-3')
    result = analyze_set(rallies, start, LINEUP)
    assert result['r0'] == 3
    assert result['rallies'][3]['positions']['1'] == '8'


def test_without_a_lineup_the_serve_order_is_inferred():
    rallies, start = _set(['7S+ @won', '7S- @lost', '13R+ 7A# @won', '8S+ @won'])
    result = analyze_set(rallies, start, None)
    assert result['lineup_source'] == 'inferred'
    assert result['lineup'][:2] == ['7', '8']
    assert (WARN, 'set 1', "lineup only partly known: ['7', '8', None, None, None, None]") in (
        result['issues']
    )


def test_a_serve_out_of_turn_is_reported():
    rallies, start = _set(['12S+ @won', '12S- @lost', '13R+ 7A# @won', '13S+ @won'])
    result = analyze_set(rallies, start, LINEUP)
    assert any('#13 served but rotation 1' in message for _, _, message in result['issues'])


def test_a_first_rally_opening_with_a_dig_was_their_serve():
    rallies, start = _set(['2D! 13B# @won', '2S+ @won', '2S- @lost'])
    result = analyze_set(rallies, start, LINEUP)
    assert [r['serving'] for r in result['rallies']] == ['opponent', 'own', 'own']
    assert result['r0'] == 0
    assert result['rallies'][1]['rotation'] == 1
    assert result['issues'] == []


def test_segmentation_only_uses_first_serving_won_se_and_start_rotation():
    rallies, start = _set(['@won', '@lost', '@won', '@won'])
    result = analyze_set(rallies, start, LINEUP, first_serving='own')
    assert result['segmentation_only'] is True
    assert result['rotation_status'] == 'known'
    assert [r['serving'] for r in result['rallies']] == ['own', 'own', 'opponent', 'own']
    assert [r['rotation'] for r in result['rallies']] == [0, 0, 0, 1]

    # Without first_serving, @won:se identifies opponent serving on rally 1.
    rallies_se, start_se = _set(['@won:se', '@won'])
    result_se = analyze_set(rallies_se, start_se, LINEUP)
    assert result_se['rotation_status'] == 'known'
    assert [r['serving'] for r in result_se['rallies']] == ['opponent', 'own']
    assert [r['rotation'] for r in result_se['rallies']] == [0, 1]

    # Without first_serving or @won:se, status is unknown_first_server.
    unknown = analyze_set(rallies, start, LINEUP)
    assert unknown['rotation_status'] == 'unknown_first_server'

    # Late start without start_rotation leaves r0 unknown; with start_rotation uses override.
    late_rallies, late_start = _set(['@won', '@lost'], start='4-6')
    no_r0 = analyze_set(late_rallies, late_start, LINEUP, first_serving='opponent')
    assert no_r0['r0'] is None
    assert no_r0['rotation_status'] == 'unknown_start_rotation'
    with_r0 = analyze_set(
        late_rallies, late_start, LINEUP, first_serving='opponent', start_rotation=0
    )
    assert with_r0['r0'] == 0
    assert with_r0['rotation_status'] == 'known'
    assert with_r0['rallies'][0]['positions']['1'] == LINEUP['1']


def test_segmentation_only_serving_parity_on_committed_nova_dev_logs():
    from video_ai.common import match_log_path
    from video_ai.manifest import default_manifest_path, load_manifest
    from video_ai.rotation import analyze_match

    dataset = 'nova/atlas-chapalita-cup-2026'
    # Known full-log inconsistencies documented on #77 (kept as explicit exceptions).
    known_exceptions = {
        ('03_arcano', 2, 27),
        ('04_cuervas', 2, 13),
        *(('05_atlas_b', 2, r) for r in range(23, 29)),
        *(('05_atlas_b', 2, r) for r in range(35, 43)),
    }
    for match_file in ('01_atlas_a', '03_arcano', '04_cuervas', '05_atlas_b'):
        log_text = match_log_path(dataset, match_file).read_text(encoding='utf-8')
        manifest, _ = load_manifest(default_manifest_path(dataset, match_file), check_video=False)
        full_sets = analyze_match(log_text, manifest)
        patched = {
            **manifest,
            'sets': [
                {
                    **entry,
                    'first_serving': full_sets[i]['rallies'][0]['serving'],
                    'start_rotation': full_sets[i]['r0'],
                }
                for i, entry in enumerate(manifest['sets'])
            ],
        }
        stripped_sets = []
        for s_entry in full_sets:
            stripped_rallies = [
                {
                    'tokens': [],
                    'outcomes': [r['outcome']] if r['outcome'] else [],
                    'timestamps': (
                        [{'start': r['start'], 'end': r['end']}] if r['start'] is not None else []
                    ),
                }
                for r in s_entry['rallies']
            ]
            m_entry = patched['sets'][s_entry['set'] - 1]
            stripped_sets.append(
                analyze_set(
                    stripped_rallies,
                    (0, 0) if m_entry.get('start_score') in (None, '0-0') else (1, 1),
                    m_entry.get('start_lineup'),
                    s_entry['set'],
                    first_serving=m_entry['first_serving'],
                    start_rotation=m_entry['start_rotation'],
                )
            )
        for full_set, seg_set in zip(full_sets, stripped_sets, strict=True):
            assert seg_set['segmentation_only'] is True
            for fr, sr in zip(full_set['rallies'], seg_set['rallies'], strict=True):
                if (match_file, full_set['set'], fr['number']) in known_exceptions:
                    continue
                assert sr['serving'] == fr['serving'], (match_file, full_set['set'], fr['number'])
