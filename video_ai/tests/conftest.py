"""Shared fixtures: a tiny fake dataset under a temporary teams/ root."""

import json

import pytest

DATASET = 'demo/cup'
ROSTER = {
    '2': {'name': 'Ana', 'position': 'OH'},
    '5': {'name': 'Bea', 'position': 'OH'},
    '7': {'name': 'Cris', 'position': 'OPP'},
    '8': {'name': 'Dani', 'position': 'OH'},
    '11': {'name': 'Eli', 'position': 'MB'},
    '12': {'name': 'Fer', 'position': 'S'},
    '13': {'name': 'Gabi', 'position': 'MB'},
    '22': {'name': 'Hana', 'position': 'MB'},
}
LOGS = {
    # Two certified sets (outcomes, @t: windows and scores reconcile).
    '01_alpha': """@date: 2026-01-10
@set: 3-1
@youtube: https://youtu.be/AAAAAAAAAAA
2S# @won @t:1.5-3
2S+ 12D+ 8E# 2A# @won @t:10-20.5
22R! 2E+ 8A- @lost @t:30-34
13R+ 12E# 7A! @won:re @t:40-48
---
@set: 2-1
@youtube: https://youtu.be/BBBBBBBBBBB
@won:se @t:5-6
11S- @lost @t:12-14
5S+ 5D+ 12E+ 2A# @won @t:20-31
""",
    '02_beta': """@date: 2026-01-17
@set: 2-1
@youtube: https://youtu.be/CCCCCCCCCCC
7S+ 2D! 12E+ 8A# @won @t:3-12
22R- @lost @t:20-21
13R# 12E+ 2A+ @won:re @t:30-38
""",
    '03_gamma': """@date: 2026-01-24
@set: 1-0
@youtube: https://youtu.be/DDDDDDDDDDD
2S# @won @t:2-4
""",
    # Not certified: the second rally has no outcome.
    '04_delta': """@date: 2026-01-31
@set: 2-0
@youtube: https://youtu.be/EEEEEEEEEEE
2S# @won @t:2-4
12E+ 2A# @t:9-15
""",
}


@pytest.fixture
def teams_dir(tmp_path):
    """Write the demo dataset and return its teams/ root."""
    root = tmp_path / 'teams'
    base = root / 'demo' / 'cup'
    (base / 'matches').mkdir(parents=True)
    team = {'team': 'Demo', 'tournament': 'Cup', 'type': 'tournament', 'roster': ROSTER}
    (base / 'team.json').write_text(json.dumps(team), encoding='utf-8')
    for name, text in LOGS.items():
        (base / 'matches' / f'{name}.txt').write_text(text, encoding='utf-8')
    return root


@pytest.fixture
def dataset():
    """The demo dataset id."""
    return DATASET


@pytest.fixture
def split():
    """A demo split: 01, 02 and 04 for development, 03 held out."""
    return {
        'schema_version': 1,
        'dataset': DATASET,
        'development': ['01_alpha', '02_beta', '04_delta'],
        'held_out': ['03_gamma'],
        'excluded': [],
    }
