"""Development / held-out split and the seeded random rally sampler (``sample-rallies``).

Development checks start per rally: a seeded sample of certified rallies from the development
matches is run and compared with the human log before anything is run on a whole set. Rallies
come from ``analytics.parse_log(...)['replay']``, so only certified sets (complete outcomes,
valid ``@t:`` windows, reconciled score) are eligible; skipped sets are listed with the
engine's own diagnostics. Held-out and excluded matches are never sampled, and a rally drawn
once for a phase is not drawn again for that phase (memory in the git-ignored work folder); a
``check`` sample also skips every rally drawn for an earlier phase. ``reuse_sample`` builds a
later phase's sample from earlier samples (e.g. Phase 2 tunes on the Phase 1 tune rallies).
"""

import copy
import random
from pathlib import Path

from analytics import parse_log
from video_ai.common import (
    ERROR,
    WARN,
    WORK_DIR,
    dataset_dir,
    match_log_path,
    read_json,
    write_json,
)
from video_ai.manifest import default_manifest_path, get_set, load_manifest, own_side_at

SCHEMA_VERSION = 1
PHASES = (1, 2, 3)
PURPOSES = ('tune', 'check')
DEFAULT_COUNT = {'tune': 10, 'check': 20}
# The logger stamps a rally's start when its first token is entered, after the touch was seen,
# so the real serve is usually 2-5 s before ``@t:``. The run window opens up to PRE_ROLL_S
# earlier, but not before the previous rally's end (unless that leaves less than
# MIN_PRE_ROLL_S).
PRE_ROLL_S = 7.0
MIN_PRE_ROLL_S = 2.0
TAIL_S = 2.0


def load_split(path, teams_dir=None):
    """Read and validate split.json.

    Returns:
        tuple[dict | None, list]: The split (None if unusable) and its issues.
    """
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        return None, [(ERROR, '$', f'cannot read split: {exc}')]
    if not isinstance(data, dict) or data.get('schema_version') != SCHEMA_VERSION:
        return None, [(ERROR, 'schema_version', f'expected schema_version {SCHEMA_VERSION}')]
    issues = []
    try:
        matches_dir = dataset_dir(data.get('dataset'), teams_dir) / 'matches'
        available = {p.stem for p in matches_dir.glob('*.txt')}
        if not available:
            issues.append((ERROR, 'dataset', f'no match logs in {matches_dir}'))
    except ValueError as exc:
        return None, [(ERROR, 'dataset', str(exc))]

    listed = {}
    for key in ('development', 'held_out'):
        names = data.get(key)
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            issues.append((ERROR, key, 'expected a list of match file names'))
            continue
        for i, name in enumerate(names):
            if name not in available:
                issues.append((ERROR, f'{key}[{i}]', f'no match log named "{name}"'))
            if name in listed:
                issues.append((ERROR, f'{key}[{i}]', f'"{name}" is also listed in {listed[name]}'))
            listed[name] = key
    excluded = data.get('excluded')
    seen = set()
    if not isinstance(excluded, list):
        issues.append((ERROR, 'excluded', 'expected a list of {"match": ..., "reason": ...}'))
    else:
        for i, item in enumerate(excluded):
            match = item.get('match') if isinstance(item, dict) else None
            if not isinstance(match, str) or match not in available:
                issues.append((ERROR, f'excluded[{i}].match', f'no match log named {match!r}'))
            elif match in seen:
                issues.append((ERROR, f'excluded[{i}].match', f'"{match}" is excluded twice'))
            seen.add(match)
            reason = item.get('reason') if isinstance(item, dict) else None
            if not isinstance(reason, str) or not reason.strip():
                issues.append((ERROR, f'excluded[{i}].reason', 'give a reason for the exclusion'))
    for name in sorted(available - set(listed) - seen):
        issues.append(
            (WARN, 'development', f'"{name}" is in neither development, held_out nor excluded')
        )
    if any(severity == ERROR for severity, _, _ in issues):
        return None, issues
    return data, issues


def development_matches(split):
    """Return the development matches that are not excluded, in file order."""
    excluded = {item['match'] for item in split['excluded']}
    return sorted(name for name in split['development'] if name not in excluded)


def drawn_path(dataset, work_dir=None):
    """Return the drawn-rally memory file for a dataset (git-ignored work folder)."""
    return Path(work_dir or WORK_DIR, *dataset.split('/'), 'drawn_rallies.json')


def default_sample_path(dataset, phase, purpose, seed, work_dir=None):
    """Return the conventional output path of a rally sample."""
    name = f'phase{phase}-{purpose}-seed{seed}.json'
    return Path(work_dir or WORK_DIR, *dataset.split('/'), 'samples', name)


def load_drawn(path):
    """Return ``{phase: set(rally_id)}`` from the drawn-rally memory (empty when absent)."""
    path = Path(path)
    if not path.is_file():
        return {}
    data = read_json(path)
    return {
        int(phase): {entry['rally_id'] for entry in entries}
        for phase, entries in data.get('drawn', {}).items()
    }


def record_drawn(path, dataset, sample):
    """Append a sample's rallies to the drawn-rally memory."""
    path = Path(path)
    data = read_json(path) if path.is_file() else {}
    data = {'schema_version': SCHEMA_VERSION, 'dataset': dataset, 'drawn': data.get('drawn', {})}
    entries = data['drawn'].setdefault(str(sample['phase']), [])
    for rally in sample['rallies']:
        entries.append(
            {'rally_id': rally['rally_id'], 'purpose': sample['purpose'], 'seed': sample['seed']}
        )
    write_json(path, data)


def outcome_class(outcome):
    """Return 'won', 'won:re', 'won:se' or 'lost' for a replay outcome."""
    if outcome['result'] == 'won' and outcome['cause']:
        return f'won:{outcome["cause"]}'
    return outcome['result']


def touch_bucket(tokens):
    """Bucket a rally by its number of own-team touches: '0', '1-2', '3-4' or '5+'."""
    n = len(tokens)
    if n == 0:
        return '0'
    if n <= 2:
        return '1-2'
    if n <= 4:
        return '3-4'
    return '5+'


def _match_manifest(dataset, match_file, manifests_dir, teams_dir):
    path = default_manifest_path(dataset, match_file, manifests_dir)
    if not path.is_file():
        return None
    manifest, issues = load_manifest(path, check_video=False, teams_dir=teams_dir)
    if manifest is None or any(severity == ERROR for severity, _, _ in issues):
        return None
    return manifest


def build_pool(dataset, matches, teams_dir=None, manifests_dir=None):
    """Collect every certified rally of ``matches``.

    Returns:
        tuple[list[dict], list[dict]]: Candidate rallies and the skipped (uncertified) sets.
    """
    pool, skipped = [], []
    for match_file in matches:
        text = match_log_path(dataset, match_file, teams_dir).read_text(encoding='utf-8')
        manifest = _match_manifest(dataset, match_file, manifests_dir, teams_dir)
        for replay_set in parse_log(text)['replay']['sets']:
            number = replay_set['number']
            if not replay_set['eligible']:
                skipped.append(
                    {
                        'match_file': match_file,
                        'set': number,
                        'diagnostics': replay_set['diagnostics'],
                    }
                )
                continue
            set_entry = get_set(manifest, number) if manifest else None
            previous_end = None
            for rally in replay_set['rallies']:
                pool.append(
                    {
                        'rally_id': f'{match_file}:{rally["id"]}',
                        'match_file': match_file,
                        'set': number,
                        'rally': rally['number'],
                        'start': rally['start'],
                        'end': rally['end'],
                        'human_tokens': list(rally['tokens']),
                        'outcome': dict(rally['outcome']),
                        'own_side': own_side_at(set_entry, rally['start']) if set_entry else None,
                        'youtube_url': f'https://youtu.be/{replay_set["video_id"]}',
                        'previous_end': previous_end,
                    }
                )
                previous_end = rally['end']
    return pool, skipped


def run_window(rally, pre_roll_s=PRE_ROLL_S, tail_s=TAIL_S):
    """Seconds to process for a pool rally: ``[start - pre-roll, end + tail]``.

    The pre-roll stops at the previous rally's end, unless that would leave less than
    ``MIN_PRE_ROLL_S`` before ``start``.
    """
    lo = rally['start'] - pre_roll_s
    previous_end = rally.get('previous_end')
    if previous_end is not None:
        lo = max(lo, min(previous_end, rally['start'] - min(MIN_PRE_ROLL_S, pre_roll_s)))
    return [round(max(0.0, lo), 3), round(rally['end'] + tail_s, 3)]


def _spread_pick(candidates, count, rng):
    """Pick ``count`` rallies, greedily balancing match, set, outcome, length and side."""
    order = list(candidates)
    rng.shuffle(order)
    keys = (
        lambda r: r['match_file'],
        lambda r: (r['match_file'], r['set']),
        lambda r: outcome_class(r['outcome']),
        lambda r: touch_bucket(r['human_tokens']),
        lambda r: r['own_side'],
    )
    counts = [{} for _ in keys]
    picked = []
    for _ in range(count):
        best = min(
            range(len(order)),
            key=lambda i: tuple(c.get(k(order[i]), 0) for c, k in zip(counts, keys, strict=True)),
        )
        rally = order.pop(best)
        for c, k in zip(counts, keys, strict=True):
            c[k(rally)] = c.get(k(rally), 0) + 1
        picked.append(rally)
    return picked


def sample_rallies(
    dataset,
    split,
    phase,
    purpose,
    count=None,
    seed=None,
    pre_roll_s=PRE_ROLL_S,
    tail_s=TAIL_S,
    drawn=None,
    matches=None,
    teams_dir=None,
    manifests_dir=None,
):
    """Draw a seeded, spread-out random sample of certified development rallies.

    Args:
        dataset (str): ``'<team>/<tournament>'``; must match the split's dataset.
        split (dict): A validated split (see ``load_split``).
        phase (int): Video AI phase (1-3); drawn-rally memory is per phase.
        purpose (str): 'tune' (default 10 rallies) or 'check' (default 20 new rallies).
        count (int | None): Number of rallies; defaults by purpose.
        seed (int | None): Random seed; a random one is chosen (and returned) when None.
        pre_roll_s (float): Seconds processed before each rally's ``@t:`` start (see
            ``run_window``).
        tail_s (float): Seconds processed after each rally's ``@t:`` end.
        drawn (dict | None): ``{phase: set(rally_id)}`` already drawn (see ``load_drawn``).
        matches (list[str] | None): Only these development matches (e.g. those with video).
        teams_dir, manifests_dir: Overrides of the ``teams/`` and manifests roots (tests).

    Returns:
        dict: The rally sample document (rallies sorted by match, set and rally).

    Raises:
        ValueError: Bad arguments, or fewer undrawn rallies left than requested.
    """
    if dataset != split['dataset']:
        raise ValueError(f'split.json is for {split["dataset"]}, not {dataset}')
    if phase not in PHASES:
        raise ValueError(f'phase must be one of {PHASES}')
    if purpose not in PURPOSES:
        raise ValueError(f'purpose must be one of {PURPOSES}')
    count = DEFAULT_COUNT[purpose] if count is None else count
    if count < 1:
        raise ValueError('count must be at least 1')
    if pre_roll_s < 0 or tail_s < 0:
        raise ValueError('pre_roll_s and tail_s must be >= 0')
    if seed is None:
        seed = random.SystemRandom().randrange(1, 1_000_000)

    pool_matches = development_matches(split)
    if matches:
        unknown = sorted(set(matches) - set(pool_matches))
        if unknown:
            raise ValueError(
                f'not development matches: {", ".join(unknown)} '
                f'(development: {", ".join(pool_matches)})'
            )
        pool_matches = [m for m in pool_matches if m in matches]
    pool, skipped = build_pool(dataset, pool_matches, teams_dir, manifests_dir)
    drawn = drawn or {}
    if purpose == 'check':
        # A check needs rallies never seen while tuning this phase or an earlier one.
        already = set().union(*(ids for p, ids in drawn.items() if p <= phase))
    else:
        already = drawn.get(phase, set())
    candidates = [r for r in pool if r['rally_id'] not in already]
    if count > len(candidates):
        raise ValueError(
            f'only {len(candidates)} undrawn certified development rallies are left for '
            f'phase {phase} ({len(pool)} in total); ask for fewer'
        )
    picked = _spread_pick(candidates, count, random.Random(seed))
    for rally in picked:
        rally['run_window'] = run_window(rally, pre_roll_s, tail_s)
    picked.sort(key=lambda r: (r['match_file'], r['set'], r['rally']))
    return {
        'schema_version': SCHEMA_VERSION,
        'seed': seed,
        'purpose': purpose,
        'phase': phase,
        'dataset': dataset,
        'pre_roll_s': pre_roll_s,
        'tail_s': tail_s,
        'pool_size': len(candidates),
        'rallies': picked,
        'skipped_sets': skipped,
    }


def reuse_sample(split, samples, phase, purpose):
    """A tune sample for ``phase`` made of the rallies of earlier samples (e.g. Phase 1 tune).

    Rally entries are copied unchanged, so their ``run_window`` (and the cached detections
    keyed on it) stay valid. Duplicates keep their first occurrence. Only tune samples can
    reuse rallies: a check sample must be fresh.

    Args:
        split (dict): The validated development / held-out split; every reused rally must
            come from one of its (not excluded) development matches.
        samples (list[dict]): Sample documents written by ``sample-rallies``.

    Returns:
        dict: The sample document; ``seed`` is None and ``reused_from`` lists the sources.

    Raises:
        ValueError: Bad arguments, a malformed source sample, a source sample from another
            dataset or a rally outside the development matches.
    """
    if phase not in PHASES:
        raise ValueError(f'phase must be one of {PHASES}')
    if purpose != 'tune':
        raise ValueError('only a tune sample can reuse rallies; a check sample must be fresh')
    if not samples:
        raise ValueError('give at least one sample to reuse')
    dataset = split['dataset']
    allowed = set(development_matches(split))
    rallies, seen, sources = [], set(), []
    for sample in samples:
        try:
            if sample.get('dataset') != dataset:
                raise ValueError(f'a reused sample is for {sample.get("dataset")}, not {dataset}')
            sources.append(
                {'phase': sample['phase'], 'purpose': sample['purpose'], 'seed': sample['seed']}
            )
            for rally in sample['rallies']:
                if rally['match_file'] not in allowed:
                    raise ValueError(
                        f'{rally["rally_id"]} is not from a development match ({rally["match_file"]})'
                    )
                if rally['rally_id'] not in seen:
                    seen.add(rally['rally_id'])
                    rallies.append(copy.deepcopy(rally))
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError(f'not a rally sample: missing or bad {exc}') from exc
    rallies.sort(key=lambda r: (r['match_file'], r['set'], r['rally']))
    return {
        'schema_version': SCHEMA_VERSION,
        'seed': None,
        'purpose': purpose,
        'phase': phase,
        'dataset': dataset,
        'pre_roll_s': samples[0].get('pre_roll_s', PRE_ROLL_S),
        'tail_s': samples[0].get('tail_s', TAIL_S),
        'pool_size': len(rallies),
        'rallies': rallies,
        'skipped_sets': [],
        'reused_from': sources,
    }
