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
