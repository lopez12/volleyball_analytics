"""Validate optional court reconstructions against the certified watch timeline."""

import json
from pathlib import Path

COURT_MAX_SET_BYTES = 300_000
COURT_HZ = 5
COURT_TOUCH_SOURCES = ('review', 'log_aligned', 'model')
COURT_MAX_PREROLL_S = 10.0


def court_sidecar_path(match_path):
    """Return the optional court sidecar beside a dataset's match logs."""
    path = Path(match_path)
    return path.parent.parent / 'video' / f'{path.stem}.court.json'


def court_json(data):
    """Serialize a court asset compactly, using the same encoding for its size check."""
    return json.dumps(data, separators=(',', ':'), allow_nan=False) + '\n'


def _number(value):
    return type(value) in (float, int) and float('-inf') < value < float('inf')


def _point(value, size=2, check=_number):
    return isinstance(value, list) and len(value) == size and all(map(check, value))


def _identity(item, teams, roster):
    team = item.get('team')
    jersey = item.get('jersey')
    return team in teams and (
        jersey is None or (team == 'own' and isinstance(jersey, str) and jersey in roster)
    )


def _id(value):
    return type(value) is int and value > 0


def _rally_error(item, source, roster, prev_end=0.0):
    start, end = source['start'], source['end']
    min_t0 = max(0.0, float(prev_end), start - COURT_MAX_PREROLL_S)
    t0 = item.get('t0')
    if not _number(t0) or not (min_t0 - 1e-8 <= t0 <= start + 1e-8):
        return 't0 must lie within [max(prev_end, start - 10s), start]'
    players = item.get('players')
    if not isinstance(players, list):
        return 'expected a players list'
    for track in players:
        if (
            not isinstance(track, dict)
            or track.keys() != {'team', 'jersey', 'xy_dm'}
            or not _identity(track, ('own', 'opponent'), roster)
        ):
            return 'invalid player track identity'
        points = track['xy_dm']
        if (
            not isinstance(points, list)
            or not points
            or t0 + (len(points) - 1) / COURT_HZ > end + 1e-8
        ):
            return 'player samples do not fit the rally window'
        if any(
            p is not None and not _point(p, check=lambda n: type(n) is int and abs(n) <= 1000)
            for p in points
        ):
            return 'expected integer decimetre points or null track gaps'

    def in_window(t):
        return _number(t) and t0 - 1e-8 <= t <= end + 1e-8

    flights = item.get('ball')
    if not isinstance(flights, list):
        return 'expected a ball list'
    previous_end = t0
    for flight in flights:
        if (
            not isinstance(flight, dict)
            or flight.keys()
            != {'segment_contact_id', 'from_t', 'to_t', 'kind', 'needs_review', 'fit'}
            or not _id(flight.get('segment_contact_id'))
            or not in_window(flight.get('from_t'))
            or not in_window(flight.get('to_t'))
            or not previous_end <= flight['from_t'] < flight['to_t']
            or flight['kind'] not in ('floor', 'net', 'next_contact', 'out_of_view', 'unknown')
            or type(flight['needs_review']) is not bool
        ):
            return 'invalid or overlapping ball flight outside the rally window'
        previous_end = flight['to_t']
        fit = flight['fit']
        if (
            not isinstance(fit, dict)
            or fit.keys() != {'t0', 'p0_m', 'v0_mps', 'g_mps2'}
            or not _number(fit['t0'])
            or not _point(fit['p0_m'], 3)
            or not _point(fit['v0_mps'], 3)
            or not _number(fit['g_mps2'])
            or fit['g_mps2'] <= 0
        ):
            return 'invalid ballistic fit'

    for key in ('touches', 'net_crossings'):
        markers = item.get(key)
        if not isinstance(markers, list):
            return f'expected a {key} list'
        previous = t0
        for marker in markers:
            if (
                not isinstance(marker, dict)
                or not in_window(marker.get('t'))
                or marker['t'] < previous
                or not _id(marker.get('segment_contact_id'))
            ):
                return f'invalid {key} timestamp or contact id'
            previous = marker['t']
            if key == 'touches':
                if (
                    marker.keys()
                    != {'t', 'team', 'jersey', 'court_xy_m', 'segment_contact_id', 'source'}
                    or not _identity(marker, ('own', 'opponent', 'unknown'), roster)
                    or (marker['court_xy_m'] is not None and not _point(marker['court_xy_m']))
                    or marker['source'] not in COURT_TOUCH_SOURCES
                ):
                    return 'invalid touch marker'
            elif (
                marker.keys()
                != {'t', 'x_m', 'height_above_tape_m', 'between_antennae', 'segment_contact_id'}
                or not _number(marker['x_m'])
                or not _number(marker['height_above_tape_m'])
                or type(marker['between_antennae']) is not bool
            ):
                return 'invalid net crossing'

    landing = item.get('landing')
    if landing is not None and (
        not isinstance(landing, dict)
        or landing.keys() != {'t', 'court_xy_m', 'source'}
        or not in_window(landing['t'])
        or not _point(landing['court_xy_m'])
        or landing['source'] not in ('human', 'model')
    ):
        return 'invalid landing marker'
    return None


def load_court_sidecar(path, replay, match_stem, roster):
    """Return publishable court assets keyed by set number, plus WARN messages.

    A bad envelope or set is not published. Within a valid set, bad rallies are
    skipped individually; normal score and video playback never need this data.
    """
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError) as exc:
        return {}, [f'could not read court sidecar: {exc}']
    if (
        not isinstance(data, dict)
        or data.get('kind') != 'va-court'
        or type(data.get('schema_version')) is not int
        or data['schema_version'] != 1
        or data.get('match') != match_stem
        or not isinstance(data.get('sets'), list)
    ):
        return {}, ['expected va-court v1 for this match with a sets list']
    court = data.get('court')
    if (
        not isinstance(court, dict)
        or court.get('length_m') != 18
        or court.get('width_m') != 9
        or court.get('own_half') != 'bottom'
        or not _number(court.get('net_height_m'))
        or court['net_height_m'] <= 0
    ):
        return {}, ['expected a 9 × 18 m court, own half at the bottom, and positive net height']
    warnings = []
    root_extra = set(data) - {'schema_version', 'kind', 'match', 'court', 'sets'}
    if root_extra:
        warnings.append(f'court sidecar has unexpected keys: {", ".join(sorted(root_extra))}')
    court_extra = set(court) - {'length_m', 'width_m', 'own_half', 'net_height_m'}
    if court_extra:
        warnings.append(f'court geometry has unexpected keys: {", ".join(sorted(court_extra))}')
    court = {key: court[key] for key in ('length_m', 'width_m', 'own_half', 'net_height_m')}

    source_sets = {s['number']: s for s in replay['sets'] if s['eligible']}
    sets, seen_sets = {}, set()
    for entry in data['sets']:
        number = entry.get('set') if isinstance(entry, dict) else None
        if not _id(number) or number not in source_sets:
            warnings.append(f'court set {number!r} is not a watch-eligible set of this match')
            continue
        if number in seen_sets:
            sets.pop(number, None)
            warnings.append(f'duplicate court set {number}; ignored')
            continue
        seen_sets.add(number)
        set_extra = set(entry) - {'set', 'video_id', 'hz', 'rallies'}
        if set_extra:
            warnings.append(
                f'court set {number} has unexpected keys: {", ".join(sorted(set_extra))}'
            )
        source = source_sets[number]
        if (
            entry.get('video_id') != source['video_id']
            or entry.get('hz') != COURT_HZ
            or not isinstance(entry.get('rallies'), list)
        ):
            warnings.append(
                f'court set {number} has a different video, sample rate or invalid rallies'
            )
            continue
        source_rallies = {r['id']: r for r in source['rallies']}
        prev_ends = {}
        running_end = 0.0
        for r in source['rallies']:
            prev_ends[r['id']] = running_end
            running_end = r['end']
        rallies, seen_rallies = {}, set()
        for item in entry['rallies']:
            rid = item.get('rally_id') if isinstance(item, dict) else None
            if not isinstance(rid, str) or rid not in source_rallies:
                warnings.append(f'court set {number}: unknown rally {rid!r}')
                continue
            if rid in seen_rallies:
                rallies.pop(rid, None)
                warnings.append(f'duplicate court rally {rid}; ignored')
                continue
            seen_rallies.add(rid)
            rally = source_rallies[rid]
            rally_extra = set(item) - {
                'rally_id',
                't0',
                'players',
                'ball',
                'touches',
                'net_crossings',
                'landing',
            }
            if rally_extra:
                warnings.append(
                    f'court rally {rid} has unexpected keys: {", ".join(sorted(rally_extra))}'
                )
            error = _rally_error(item, rally, roster, prev_end=prev_ends[rid])
            if error:
                warnings.append(f'court rally {rid}: {error}')
                continue
            rallies[rid] = {
                key: item.get(key)
                for key in (
                    'rally_id',
                    't0',
                    'players',
                    'ball',
                    'touches',
                    'net_crossings',
                    'landing',
                )
            }
            rallies[rid]['end'] = rally['end']
        if not rallies:
            continue
        result = {
            'kind': 'va-court-set',
            'schema_version': 1,
            'set': number,
            'video_id': source['video_id'],
            'hz': COURT_HZ,
            'court': court,
            'rallies': list(rallies.values()),
        }
        size = len(court_json(result).encode('utf-8'))
        if size > COURT_MAX_SET_BYTES:
            warnings.append(f'court set {number} is {size} bytes (budget {COURT_MAX_SET_BYTES})')
        sets[number] = result
    return sets, warnings
