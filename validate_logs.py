#!/usr/bin/env python3
"""Volleyball Analytics - Match-log format validator (PR QA gate).

Statically validates every ``teams/**/matches/*.txt`` match log against the
canonical grammar defined in ``analytics.py`` and each dataset's ``team.json``
roster, so malformed rallies are caught before merge instead of being silently
dropped by the parser at build time.

Two severities:
    ERROR - fails the gate (non-zero exit).
    WARN  - reported but does not fail (unless ``--strict`` is given).

Rules:
    R1 (ERROR) play-token grammar        - a candidate play token that is not
                                           ``<num?><SREADB><#+!->``.
    R2 (ERROR) roster membership         - a player number absent from team.json.
    R3 (ERROR) ``@set:`` format          - a malformed ``@set: V-R`` line.
    R4 (WARN)  outcome placement         - outcome token not last / duplicated.
    R5 (WARN)  outcome completeness      - a rally with no outcome token in a
                                           file that otherwise uses them.
    R6 (WARN)  ``@youtube:`` URL         - an invalid YouTube URL (link dropped).
    R7 (WARN)  unrecognized line/token   - text the parser silently ignores.
    R8 (WARN)  ``@date:`` format         - a malformed/impossible match date
                                           (dropped; expected ``YYYY-MM-DD``).    R9 (WARN)  ``@t:`` timestamp format    - a malformed per-rally video
                                           timestamp (expected
                                           ``@t:<start>[-<end>]`` in seconds).
    R10 (ERROR/WARN) ``@start:`` format / placement / score bounds.
    R11 (ERROR/WARN) ``@role:`` per-set override - a malformed line or unknown
                                           position code (ERROR); a player
                                           assigned twice in one set, with no
                                           touches in that set, or a line after
                                           the set's first rally (WARN). A
                                           number absent from the roster is R2.
    R12 (WARN) ``.touches.json`` sidecar - optional ``video/<match>.touches.json``
                                           alignment/window check; mismatched
                                           rallies warn and fall back to rally
                                           end so log edits never fail CI.
    R13 (WARN) ``.landings.json`` sidecar - optional ``video/<match>.landings.json``
                                           schema, required-by-kind, bounds,
                                           rally-index and 100 KB budget check.
    R14 (WARN) ``.court.json`` sidecar   - optional court data aligned to watch sets.
    R15 (WARN) ``.touch-review.json`` sidecar - optional
                                           ``video/<match>.touch-review.json``
                                           human contact-time review: schema,
                                           token snapshot (stale), positional
                                           own marks, time order and window,
                                           forbidden fields and 200 KB budget.
Grammar is imported from ``analytics.py`` (single source of truth); it is never
re-hard-coded here.

Usage:
    python validate_logs.py [--strict] [paths ...]

With no paths, the whole repository is validated. ``--strict`` promotes every
warning to an error. Exit code is 1 when any error is present, else 0.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from analytics import (
    _RE_ROLE,
    _RE_SET,
    _RE_START,
    _RE_YT,
    ACTIONS,
    GRADES,
    POSITION_LABELS,
    _parse_date_token,
    _parse_outcome_token,
    _parse_role_line,
    _parse_timestamp_token,
    landings_sidecar_path,
    load_landings_sidecar,
    load_touch_review_sidecar,
    load_touches_sidecar,
    parse_log,
    touch_review_sidecar_path,
    touches_sidecar_path,
    validate_and_align_touches,
    validate_landings_sidecar,
    validate_touch_review_sidecar,
)
from replay_court import court_sidecar_path, load_court_sidecar

TEAMS_ROOT = Path('teams')

# ---------------------------------------------------------------------------
# Grammar derived from analytics.py constants (never hard-coded independently)
# ---------------------------------------------------------------------------
_ACTIONS = ''.join(ACTIONS)
_GRADES = re.escape(''.join(GRADES))
# Strict play token: optional player number + action letter + grade symbol.
PLAY_RE = re.compile(rf'^(\d*)([{_ACTIONS}])([{_GRADES}])$')
# A "team-token shape" (single letter + grade) is enough to look like an
# intended play token even when the letter/grade is wrong (e.g. 'X-', 's#').
TEAM_SHAPE_RE = re.compile(rf'^[A-Za-z][{_GRADES}]$')

# Severity labels.
ERROR = 'ERROR'
WARN = 'WARN'


def _is_candidate(token):
    """Return True if the token looks like an intended play token.

    A candidate is any token that starts with a digit (e.g. '7A#', '12', '253+')
    or has a single-letter + grade shape (e.g. 'S#', 'X-'). Free text such as
    '(Sin', 'SEGUNDO' or '---' is not a candidate and is treated as an ignored
    line (R7) rather than a malformed play token (R1).
    """
    return bool(token[:1].isdigit() or TEAM_SHAPE_RE.match(token))


def _load_roster(team_json_path):
    """Load the roster player-number set from a team.json.

    Returns:
        tuple[set[str] | None, str | None]: (roster_numbers, error_message).
            roster_numbers is None when the file is unreadable or has no valid
            'roster' object, in which case error_message explains why.
    """
    try:
        cfg = json.loads(team_json_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return None, f'unreadable team.json: {exc}'
    roster = cfg.get('roster')
    if not isinstance(roster, dict):
        return None, "team.json has no valid 'roster' object"
    return set(roster.keys()), None


def _rel(path):
    """Return a repo-relative, forward-slash path string for reporting."""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _check_roles(block, first_rally, roster):
    """Check the ``@role:`` lines of one ``---`` set block (rule R11).

    Args:
        block (list[tuple[int, str]]): ``(line_no, trimmed_line)`` pairs.
        first_rally (int | None): Line number of the block's first rally.
        roster (set[str]): Valid player-number keys from team.json.

    Returns:
        list[tuple]: Issues as ``(line_no, severity, rule_id, message, token)``.
    """
    issues = []
    touched = {
        m.group(1)
        for _, line in block
        for token in line.split()
        if (m := PLAY_RE.match(token)) and m.group(1)
    }
    assigned = set()
    for n, line in block:
        if not line.lower().startswith('@role:'):
            continue
        entries = _parse_role_line(line)
        if entries is None:
            reason = 'unknown position code' if _RE_ROLE.match(line) else 'malformed @role: line'
            issues.append(
                (
                    n,
                    ERROR,
                    'R11',
                    f'{reason} (expected "@role: <num>=<POS>[, ...]" with POS in '
                    f'{"/".join(POSITION_LABELS)})',
                    line,
                )
            )
            continue
        if first_rally is not None and n > first_rally:
            issues.append((n, WARN, 'R11', '@role: should precede the first rally', line))
        for num, pos in entries:
            token = f'{num}={pos}'
            if num not in roster:
                issues.append(
                    (n, ERROR, 'R2', f'player #{num} is not in the team.json roster', token)
                )
            if num in assigned:
                issues.append(
                    (
                        n,
                        WARN,
                        'R11',
                        f'player #{num} has more than one @role: in this set '
                        '(only the first is used)',
                        token,
                    )
                )
                continue
            assigned.add(num)
            if num not in touched:
                issues.append(
                    (
                        n,
                        WARN,
                        'R11',
                        f'player #{num} has no touches in this set '
                        '(override has no effect in this set)',
                        token,
                    )
                )
    return issues


def validate_file(txt_path, roster):
    """Validate a single match-log file and return a list of issues.

    Args:
        txt_path (Path): Path to a ``matches/*.txt`` log.
        roster (set[str]): Valid player-number keys from the sibling team.json.

    Returns:
        list[tuple]: Issues as ``(line_no, severity, rule_id, message, token)``.
    """
    issues = []
    text = txt_path.read_text(encoding='utf-8')
    lines = text.splitlines()

    # First pass: does this file use the outcome grammar at all? (D4/R5)
    file_uses_outcomes = any(
        _parse_outcome_token(tok) for line in lines for tok in line.strip().split()
    )

    # Retain whole blocks so a final score may precede or follow the start.
    block = []
    blocks = [block]
    for line_no, raw in enumerate(lines, start=1):
        if raw.strip() == '---':
            block = []
            blocks.append(block)
        else:
            block.append((line_no, raw.strip()))
    for block in blocks:
        starts = [
            (n, line, _RE_START.match(line))
            for n, line in block
            if line.lower().startswith('@start:')
        ]
        finals = [_RE_SET.match(line) for _, line in block if _RE_SET.match(line)]
        first_rally = next(
            (
                n
                for n, line in block
                if any(
                    PLAY_RE.match(token)
                    or _parse_outcome_token(token)
                    or _parse_timestamp_token(token)
                    for token in line.split()
                )
            ),
            None,
        )
        for index, (n, line, match) in enumerate(starts):
            if not match:
                issues.append(
                    (n, ERROR, 'R10', 'malformed @start: line (expected "@start: V-R")', line)
                )
                continue
            if index:
                issues.append((n, WARN, 'R10', 'duplicate @start: in set block', line))
            if first_rally is not None and n > first_rally:
                issues.append((n, WARN, 'R10', '@start: must precede the first rally', line))
            if finals and any(int(match[i]) > int(finals[0][i]) for i in (1, 2)):
                issues.append((n, WARN, 'R10', '@start: exceeds the final score', line))
        issues.extend(_check_roles(block, first_rally, roster))

    for line_no, raw in enumerate(lines, start=1):
        trimmed = raw.strip()
        if not trimmed or trimmed == '---':
            continue

        low = trimmed.lower()
        if low.startswith(('@start:', '@role:')):
            continue
        if low.startswith('@youtube:'):
            url = trimmed[9:].strip()
            if not _RE_YT.match(url):
                issues.append(
                    (line_no, WARN, 'R6', 'invalid YouTube URL (link ignored by parser)', url)
                )
            continue
        if low.startswith('@set:'):
            if not _RE_SET.match(trimmed):
                issues.append(
                    (line_no, ERROR, 'R3', 'malformed @set: line (expected "@set: V-R")', trimmed)
                )
            continue
        if low.startswith('@date:'):
            if _parse_date_token(trimmed) is None:
                issues.append(
                    (
                        line_no,
                        WARN,
                        'R8',
                        'malformed @date: line (expected "@date: YYYY-MM-DD")',
                        trimmed,
                    )
                )
            continue

        tokens = trimmed.split()
        outcome_positions = []
        valid_plays = []  # (token, number) for grammar-valid play tokens
        has_bad_candidate = False
        stray_tokens = []  # non-candidate free text on this line
        ts_positions = []  # positions of '@t:' timestamp metadata tokens

        for idx, token in enumerate(tokens):
            if token[:3].lower() == '@t:':
                # Per-rally video timestamp metadata (Phase 4). Consumed by the
                # parser as timing, never as a play token; WARN when malformed.
                if _parse_timestamp_token(token) is None:
                    issues.append(
                        (
                            line_no,
                            WARN,
                            'R9',
                            'malformed @t: timestamp token '
                            '(expected "@t:<start>[-<end>]" in seconds)',
                            token,
                        )
                    )
                else:
                    ts_positions.append(idx)
                continue
            if _parse_outcome_token(token) is not None:
                outcome_positions.append(idx)
                continue
            if _is_candidate(token):
                m = PLAY_RE.match(token)
                if m:
                    valid_plays.append((token, m.group(1)))
                else:
                    has_bad_candidate = True
                    issues.append(
                        (
                            line_no,
                            ERROR,
                            'R1',
                            'malformed play token (expected <num?><SREADB><#+!->)',
                            token,
                        )
                    )
            else:
                stray_tokens.append(token)

        is_rally = bool(outcome_positions or valid_plays or has_bad_candidate or ts_positions)

        if not is_rally:
            # Whole line yields nothing the parser records - it is silently
            # ignored (e.g. '(Sin registro)', '--- SEGUNDO SET ---').
            issues.append(
                (line_no, WARN, 'R7', 'line ignored by parser (no valid tokens)', trimmed)
            )
            continue

        # R2 - roster membership for player-tagged tokens.
        for token, number in valid_plays:
            if number and number not in roster:
                issues.append(
                    (
                        line_no,
                        ERROR,
                        'R2',
                        f'player #{number} is not in the team.json roster',
                        token,
                    )
                )

        # R7 - stray free-text tokens on an otherwise valid rally line.
        for token in stray_tokens:
            issues.append((line_no, WARN, 'R7', 'token ignored by parser', token))

        # R4 - outcome token placement / duplication.
        if outcome_positions:
            if len(outcome_positions) > 1:
                issues.append(
                    (
                        line_no,
                        WARN,
                        'R4',
                        'multiple outcome tokens (only the first is used)',
                        tokens[outcome_positions[1]],
                    )
                )
            # A trailing '@t:' timestamp is legitimately last, so the outcome
            # only needs to be the last non-timestamp token.
            ts_set = set(ts_positions)
            last_idx = len(tokens) - 1
            while last_idx >= 0 and last_idx in ts_set:
                last_idx -= 1
            if outcome_positions[-1] != last_idx:
                issues.append(
                    (
                        line_no,
                        WARN,
                        'R4',
                        'outcome token should be the last token on the line',
                        tokens[outcome_positions[0]],
                    )
                )

        # R5 - outcome completeness (only in files that use the grammar).
        elif file_uses_outcomes:
            issues.append(
                (
                    line_no,
                    WARN,
                    'R5',
                    'rally has no @won/@lost outcome token (file uses outcome grammar)',
                    trimmed,
                )
            )

    # R12/R13 - optional sibling video/<stem>.touches.json and .landings.json sidecars (WARN only).
    replay = None
    sidecar = touches_sidecar_path(txt_path)
    if sidecar.is_file():
        touches_doc, load_warnings = load_touches_sidecar(sidecar)
        for msg in load_warnings:
            issues.append((0, WARN, 'R12', msg, sidecar.name))
        if touches_doc is not None:
            replay = parse_log(text)['replay']
            _, align_warnings = validate_and_align_touches(replay, touches_doc)
            for msg, token in align_warnings:
                issues.append((0, WARN, 'R12', msg, token))

    l_sidecar = landings_sidecar_path(txt_path)
    if l_sidecar.is_file():
        landings_doc, load_warnings = load_landings_sidecar(l_sidecar)
        for msg in load_warnings:
            issues.append((0, WARN, 'R13', msg, l_sidecar.name))
        if landings_doc is not None:
            if replay is None:
                replay = parse_log(text)['replay']
            _, l_warnings = validate_landings_sidecar(
                replay, landings_doc, expected_match_file=txt_path.stem
            )
            for msg, token in l_warnings:
                issues.append((0, WARN, 'R13', msg, token))

    # R15 - optional sibling video/<stem>.touch-review.json (human contact times, WARN only).
    tr_sidecar = touch_review_sidecar_path(txt_path)
    if tr_sidecar.is_file():
        review_doc, load_warnings = load_touch_review_sidecar(tr_sidecar)
        for msg in load_warnings:
            issues.append((0, WARN, 'R15', msg, tr_sidecar.name))
        if review_doc is not None:
            if replay is None:
                replay = parse_log(text)['replay']
            _, tr_warnings = validate_touch_review_sidecar(
                replay, review_doc, expected_match_file=txt_path.stem
            )
            for msg, token in tr_warnings:
                issues.append((0, WARN, 'R15', msg, token))

    c_sidecar = court_sidecar_path(txt_path)
    if c_sidecar.is_file():
        if replay is None:
            replay = parse_log(text)['replay']
        _, court_warnings = load_court_sidecar(c_sidecar, replay, txt_path.stem, roster)
        issues.extend((0, WARN, 'R14', msg, c_sidecar.name) for msg in court_warnings)

    return issues


_SIDECAR_SPECS = (
    ('.touches.json', 'R12', 'touches'),
    ('.landings.json', 'R13', 'landings'),
    ('.court.json', 'R14', 'court'),
    ('.touch-review.json', 'R15', 'touch review'),
)


def _paired_match_for_sidecar(sidecar_path):
    """Return ``(paired_txt, rule_id, label)`` for a known ``video/`` sidecar, or None."""
    path = Path(sidecar_path)
    if path.parent.name != 'video':
        return None
    for suffix, rule_id, label in _SIDECAR_SPECS:
        if path.name.endswith(suffix):
            stem = path.name[: -len(suffix)]
            return path.parent.parent / 'matches' / f'{stem}.txt', rule_id, label
    return None


def _sidecar_spec(path):
    """Return ``(suffix, rule_id, label)`` for a known sidecar filename, or None."""
    name = Path(path).name
    for spec in _SIDECAR_SPECS:
        if name.endswith(spec[0]):
            return spec
    return None


def _iter_match_files(paths, orphan_sidecars=None):
    """Yield (txt_path, team_json_path) pairs to validate.

    Args:
        paths (list[str]): Explicit files/dirs to validate. Empty -> whole repo.
        orphan_sidecars (list[tuple[Path, str, str]] | None): Optional collector for
            explicit or repo sidecars whose paired ``.txt`` does not exist, as
            ``(path, rule_id, label)``.

    Yields:
        tuple[Path, Path | None]: A match .txt file and its dataset team.json
            (None when no sibling team.json can be located).
    """
    if paths:
        targets = []
        seen = set()
        seen_orphans = set()

        def add_txt(txt):
            key = str(txt.resolve())
            if key not in seen:
                seen.add(key)
                targets.append(txt)

        def add_sidecar(sidecar):
            info = _paired_match_for_sidecar(sidecar)
            if info is not None and info[0].is_file():
                add_txt(info[0])
            elif orphan_sidecars is not None:
                key = str(sidecar.resolve())
                if key not in seen_orphans:
                    seen_orphans.add(key)
                    spec = _sidecar_spec(sidecar)
                    rule_id = spec[1] if spec else 'R12'
                    label = spec[2] if spec else 'sidecar'
                    orphan_sidecars.append((sidecar, rule_id, label))

        for p in paths:
            path = Path(p)
            if path.is_dir():
                for txt in sorted(path.rglob('*.txt')):
                    add_txt(txt)
                for suffix, _, _ in _SIDECAR_SPECS:
                    for sidecar in sorted(path.rglob(f'*{suffix}')):
                        add_sidecar(sidecar)
            elif path.suffix == '.txt':
                add_txt(path)
            elif _sidecar_spec(path) is not None:
                add_sidecar(path)
        for txt in targets:
            yield txt, _find_team_json(txt)
        return

    # Whole-repo mode: mirror generate.py's dataset discovery.
    if not TEAMS_ROOT.is_dir():
        return
    for team_dir in sorted(p for p in TEAMS_ROOT.iterdir() if p.is_dir()):
        for ds_dir in sorted(p for p in team_dir.iterdir() if p.is_dir()):
            team_json = ds_dir / 'team.json'
            if not team_json.exists():
                continue
            matches_dir = ds_dir / 'matches'
            if matches_dir.is_dir():
                for txt in sorted(matches_dir.glob('*.txt')):
                    yield txt, team_json
            video_dir = ds_dir / 'video'
            if orphan_sidecars is not None and video_dir.is_dir():
                for suffix, rule_id, label in _SIDECAR_SPECS:
                    for sidecar in sorted(video_dir.glob(f'*{suffix}')):
                        info = _paired_match_for_sidecar(sidecar)
                        if info is None or not info[0].is_file():
                            orphan_sidecars.append((sidecar, rule_id, label))


def _find_team_json(txt_path):
    """Walk up from a match .txt to find the dataset's team.json, or None."""
    for parent in txt_path.resolve().parents:
        candidate = parent / 'team.json'
        if candidate.exists():
            return candidate
    return None


def main(argv=None):
    """CLI entry point. Returns the process exit code (0 ok, 1 on errors)."""
    parser = argparse.ArgumentParser(description='Validate volleyball match-log .txt files.')
    parser.add_argument(
        'paths', nargs='*', help='files or directories to validate (default: whole repository)'
    )
    parser.add_argument('--strict', action='store_true', help='promote warnings to errors')
    args = parser.parse_args(argv)

    roster_cache = {}
    files_report = {}  # rel_path -> list of issues
    total_errors = 0
    total_warnings = 0
    files_checked = 0

    orphan_sidecars = []
    for txt_path, team_json in _iter_match_files(args.paths, orphan_sidecars=orphan_sidecars):
        files_checked += 1
        rel = _rel(txt_path)
        issues = []

        if team_json is None:
            issues.append((0, ERROR, 'R2', 'no team.json found for this match file', ''))
            roster = set()
        else:
            key = str(team_json.resolve())
            if key not in roster_cache:
                roster_cache[key] = _load_roster(team_json)
            roster, roster_err = roster_cache[key]
            if roster is None:
                issues.append((0, ERROR, 'R2', f'{roster_err} ({_rel(team_json)})', ''))
                roster = set()

        issues.extend(validate_file(txt_path, roster))
        if issues:
            files_report[rel] = issues

    for sidecar, rule_id, label in orphan_sidecars:
        files_checked += 1
        rel = _rel(sidecar)
        files_report[rel] = [
            (0, WARN, rule_id, f'{label} sidecar has no matching matches/*.txt log', sidecar.name)
        ]

    # Emit the grouped report.
    for rel in sorted(files_report):
        print(rel)
        for line_no, severity, rule, message, token in sorted(files_report[rel]):
            effective = ERROR if (args.strict and severity == WARN) else severity
            if effective == ERROR:
                total_errors += 1
            else:
                total_warnings += 1
            loc = f'{rel}:{line_no}'
            token_note = f" (token: '{token}')" if token else ''
            print(f'  {loc}: [{effective}] {rule} {message}{token_note}')
        print()

    print(
        f'{total_errors} error(s), {total_warnings} warning(s) '
        f'across {files_checked} file(s) checked.'
    )
    return 1 if total_errors else 0


if __name__ == '__main__':
    sys.exit(main())
