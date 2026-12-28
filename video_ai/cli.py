"""Command-line interface: ``python -m video_ai <command> ...`` (run from the repo root)."""

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from video_ai import __version__
from video_ai.common import (
    ERROR,
    MANIFESTS_DIR,
    SPLIT_PATH,
    WORK_DIR,
    format_issues,
    has_errors,
    load_roster,
    read_json,
    write_json,
    write_text,
)


def _print_issues(source, issues):
    for line in format_issues(source, issues):
        print(line)


def _refuse_overwrite(path, force):
    """Print an error and return True when ``path`` exists and ``--force`` was not given."""
    if path and Path(path).exists() and not force:
        print(f'{path} already exists; pass --force to overwrite it', file=sys.stderr)
        return True
    return False


def _same_path(a, b):
    """True when two output paths resolve to the same file (case-insensitive on Windows)."""
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def _write_text(path, text, force):
    path = Path(path)
    if _refuse_overwrite(path, force):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    return True


def cmd_validate_manifest(args):
    from video_ai.manifest import load_manifest

    _, issues = load_manifest(args.manifest, check_video=not args.no_video_check)
    _print_issues(args.manifest, issues)
    print('manifest OK' if not has_errors(issues) else 'manifest has errors')
    return 1 if has_errors(issues) else 0


def cmd_init_manifest(args):
    from video_ai.manifest import default_manifest_path, init_manifest

    data = init_manifest(args.dataset, args.match)
    out = Path(args.out) if args.out else default_manifest_path(args.dataset, args.match)
    text = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
    if not _write_text(out, text, args.force):
        return 1
    print(f'wrote {out}')
    print('fill in jersey colors and own_side_at_start for each set; add video_file,')
    print('start_lineup (0-0 lineup) and court_calibration when you have them,')
    print(f'then run: python -m video_ai validate-manifest {out.as_posix()}')
    return 0


def cmd_probe(args):
    from video_ai.manifest import get_set, load_manifest, resolve_video
    from video_ai.probe import ProbeError, check_probe, format_probe, probe_video

    if args.video:
        video = Path(args.video)
    else:
        manifest, issues = load_manifest(args.manifest, check_video=False)
        if manifest is None or has_errors(issues):
            _print_issues(args.manifest, issues)
            return 1
        entry = get_set(manifest, args.set)
        if entry is None:
            print(f'the manifest has no set {args.set}', file=sys.stderr)
            return 1
        video = resolve_video(Path(args.manifest).parent, entry)
        if video is None:
            print(f'set {args.set} has no video_file', file=sys.stderr)
            return 1
    try:
        summary = probe_video(video)
    except ProbeError as exc:
        print(f'probe failed: {exc}', file=sys.stderr)
        return 1
    issues = check_probe(summary, args.min_short_side, args.min_fps)
    print(video)
    print(format_probe(summary, issues))
    return 0


def _load_contacts_or_report(path, use_corrections):
    from video_ai.contacts import load_contacts

    data, issues = load_contacts(path, use_corrections=use_corrections)
    _print_issues(path, issues)
    return data, issues


def cmd_validate_contacts(args):
    data, issues = _load_contacts_or_report(args.contacts, not args.no_corrections)
    if data is None or has_errors(issues):
        print('contacts have errors')
        return 1
    flagged = sum(c['needs_review'] for c in data['contacts'])
    merged = ' (corrections merged)' if 'corrections_applied' in data else ''
    print(f'contacts OK{merged}: {len(data["contacts"])} contacts, {flagged} need review')
    return 0


def cmd_contacts_csv(args):
    from video_ai.contacts import contacts_to_csv

    data, issues = _load_contacts_or_report(args.contacts, not args.no_corrections)
    if data is None or has_errors(issues):
        return 1
    text = contacts_to_csv(data)
    if not args.out:
        sys.stdout.write(text)
        return 0
    if not _write_text(args.out, text, args.force):
        return 1
    print(f'wrote {args.out}')
    return 0


def cmd_sample_rallies(args):
    from video_ai.rallies import (
        default_sample_path,
        drawn_path,
        load_drawn,
        load_split,
        record_drawn,
        reuse_sample,
        sample_rallies,
    )

    split, issues = load_split(args.split)
    _print_issues(args.split, issues)
    if split is None:
        return 1
    dataset = split['dataset']
    drawn_file = drawn_path(dataset, args.work_dir)
    try:
        if args.reuse:
            if args.count is not None or args.seed is not None or args.match:
                raise ValueError('--reuse takes no --count, --seed or --match')
            sample = reuse_sample(
                split, [read_json(p) for p in args.reuse], args.phase, args.purpose
            )
        else:
            sample = sample_rallies(
                dataset,
                split,
                args.phase,
                args.purpose,
                count=args.count,
                seed=args.seed,
                pre_roll_s=args.pre_roll,
                tail_s=args.tail,
                drawn=load_drawn(drawn_file),
                matches=args.match,
                manifests_dir=args.manifests_dir,
            )
    except (OSError, ValueError) as exc:
        print(f'sample-rallies: {exc}', file=sys.stderr)
        return 1
    seed_label = 'reuse' if args.reuse else sample['seed']
    out = (
        Path(args.out)
        if args.out
        else default_sample_path(dataset, args.phase, args.purpose, seed_label, args.work_dir)
    )
    text = json.dumps(sample, indent=2, ensure_ascii=False) + '\n'
    if not _write_text(out, text, args.force):
        return 1
    if not args.no_record:
        record_drawn(drawn_file, dataset, sample)
    if args.reuse:
        print(f'reused {len(sample["rallies"])} rallies from {len(args.reuse)} sample(s)')
    else:
        print(
            f'seed {seed_label}: {len(sample["rallies"])} of {sample["pool_size"]} undrawn rallies'
        )
    for rally in sample['rallies']:
        tokens = ' '.join(rally['human_tokens']) or '(no own touches)'
        lo, hi = rally['run_window']
        print(f'  {rally["rally_id"]:<22} run {lo:.1f}-{hi:.1f}  {tokens}')
    for skipped in sample['skipped_sets']:
        print(f'  skipped {skipped["match_file"]} set {skipped["set"]} (not certified):')
        for reason in skipped['diagnostics']:
            print(f'    - {reason}')
    recorded = 'not recorded (--no-record)' if args.no_record else f'recorded in {drawn_file}'
    print(f'wrote {out}; drawn rallies {recorded}')
    return 0


def cmd_eval_contacts(args):
    from video_ai.evaluation import evaluate_contacts, format_contacts_report, load_gold

    if _refuse_overwrite(args.json, args.force):
        return 1
    data, issues = _load_contacts_or_report(args.pred, not args.no_corrections)
    if data is None or has_errors(issues):
        return 1
    rows, gold_issues = load_gold(args.gold, load_roster(data['dataset']))
    _print_issues(args.gold, gold_issues)
    if has_errors(gold_issues):
        return 1
    try:
        report = evaluate_contacts(rows, data, tuple(args.window) if args.window else None)
    except ValueError as exc:
        print(f'eval-contacts: {exc}', file=sys.stderr)
        return 1
    print(format_contacts_report(report))
    if args.json:
        write_json(args.json, report)
        print(f'wrote {args.json}')
    return 0


def cmd_weak_labels(args):
    from video_ai.evaluation import format_weak_label_report, weak_label_report

    if _refuse_overwrite(args.json, args.force):
        return 1
    data, issues = _load_contacts_or_report(args.pred, not args.no_corrections)
    if data is None or has_errors(issues):
        return 1
    try:
        report = weak_label_report(data, margin_s=args.margin)
    except ValueError as exc:
        print(f'weak-labels: {exc}', file=sys.stderr)
        return 1
    print(format_weak_label_report(report))
    if args.json:
        write_json(args.json, report)
        print(f'wrote {args.json}')
    return 0


def cmd_compare_rallies(args):
    from video_ai.compare import compare_sample, review_csv

    sample = read_json(args.sample)
    sheet, rows, issues = compare_sample(sample, work_dir=args.work_dir)
    _print_issues(args.sample, issues)
    print(sheet, end='')
    out = (
        Path(args.out)
        if args.out
        else Path(args.sample).with_name(Path(args.sample).stem + '.rally_review.csv')
    )
    if not _write_text(out, review_csv(rows), args.force):
        return 1
    print(f'wrote {out} ({len(rows)} rows to review)')
    return 1 if any(severity == ERROR for severity, _, _ in issues) else 0


def cmd_review_summary(args):
    from video_ai.evaluation import format_trajectory_review, summarize_trajectory_review

    try:
        with open(args.review, encoding='utf-8-sig', newline='') as handle:
            rows = list(csv.DictReader(handle))
    except (OSError, UnicodeError, csv.Error) as exc:
        print(f'review-summary: {exc}', file=sys.stderr)
        return 1
    if not any(str(row.get('phase') or '').strip() == '2' for row in rows):
        print(f'review-summary: {args.review} has no phase 2 rows', file=sys.stderr)
        return 1
    if _refuse_overwrite(args.json, args.force):
        return 1
    summary = summarize_trajectory_review(rows)
    print(format_trajectory_review(summary))
    if args.json:
        write_json(args.json, summary)
        print(f'wrote {args.json}')
    return 0


def cmd_rotations(args):
    from video_ai.common import match_log_path
    from video_ai.manifest import default_manifest_path, load_manifest
    from video_ai.rotation import analyze_match

    path = Path(args.manifest) if args.manifest else default_manifest_path(args.dataset, args.match)
    manifest = None
    if path.is_file():
        manifest, issues = load_manifest(path, check_video=False)
        if manifest is None or has_errors(issues):
            _print_issues(path, issues)
            return 1
    else:
        print(f'no manifest at {path}; lineups are inferred from the serve order')
    text = match_log_path(args.dataset, args.match).read_text(encoding='utf-8')
    for result in analyze_match(text, manifest):
        lineup = ', '.join(j or '?' for j in result['lineup'])
        print(
            f'set {result["set"]}: lineup ({result["lineup_source"]}) {lineup}; '
            f'rotations before the recording r0={result["r0"]}'
        )
        for sub in result['substitutions']:
            print(f'  rally {sub["rally"]}: #{sub["in"]} in for #{sub["out"]} ({sub["evidence"]})')
        if args.verbose:
            for row in result['rallies']:
                positions = row['positions'] or {}
                court = ' '.join(f'{p}:{positions.get(p) or "?"}' for p in sorted(positions))
                print(
                    f'  r{row["number"]:<3} serve={row["serving"] or "?":<8} '
                    f'rot={row["rotation"]} {court}  {" ".join(row["tokens"])}'
                )
        _print_issues(f'{args.match} set {result["set"]}', result['issues'])
    return 0


def cmd_calib_frame(args):
    from video_ai import calibrate
    from video_ai.common import match_log_path
    from video_ai.manifest import default_manifest_path, get_set, load_manifest, resolve_video

    out = (
        Path(args.out)
        if args.out
        else WORK_DIR / args.dataset / args.match / f's{args.set}-calib.jpg'
    )
    if _refuse_overwrite(out, args.force):
        return 1
    path = Path(args.manifest) if args.manifest else default_manifest_path(args.dataset, args.match)
    manifest, issues = load_manifest(path, check_video=True)
    if manifest is None or has_errors(issues):
        _print_issues(path, issues)
        return 1
    entry = get_set(manifest, args.set)
    video = resolve_video(path.parent, entry) if entry else None
    if video is None:
        print(f'set {args.set} has no video in {path}', file=sys.stderr)
        return 1
    calibration = entry.get('court_calibration')
    t = args.t
    if t is None and calibration:
        t = calibration.get('t', 0.0)
    if t is None:
        from analytics import parse_log

        replay = parse_log(match_log_path(args.dataset, args.match).read_text(encoding='utf-8'))
        rallies = replay['replay']['sets'][args.set - 1]['source']['rallies']
        stamps = [r['timestamps'][0]['start'] for r in rallies if r['timestamps']]
        t = max(0.0, stamps[0] - 1.0) if stamps else 0.0
    frame = calibrate.background_frame(video, t, args.median, args.span)
    image = calibrate.draw_grid(frame) if args.grid else frame
    if calibration:
        image = calibrate.draw_court(image, calibration)
    out.parent.mkdir(parents=True, exist_ok=True)
    calibrate.write_image(out, image)
    print(f'wrote {out} (t={t:.1f}s, median of {args.median} frames over {args.span:.0f}s)')
    return 0


def _camera_overlay_path(args, index):
    if args.out_dir:
        return Path(args.out_dir) / f'{args.match}-s{index}-camera.jpg'
    return WORK_DIR / args.dataset / args.match / f's{index}-camera.jpg'


def cmd_camera_check(args):
    from video_ai.camera_model import Camera, camera_report, resolve_focal
    from video_ai.manifest import (
        default_manifest_path,
        get_set,
        load_manifest,
        net_height,
        resolve_video,
    )

    path = Path(args.manifest) if args.manifest else default_manifest_path(args.dataset, args.match)
    manifest, issues = load_manifest(path, check_video=False)
    if manifest is None or has_errors(issues):
        _print_issues(path, issues)
        return 1
    if args.set is not None:
        entry = get_set(manifest, args.set)
        if entry is None:
            print(f'the manifest has no set {args.set}', file=sys.stderr)
            return 1
        entries = [entry]
    else:
        entries = manifest['sets']
    if args.overlay:
        for entry in entries:
            if entry.get('court_calibration') and _refuse_overwrite(
                _camera_overlay_path(args, entry['index']), args.force
            ):
                return 1
    focal = resolve_focal(manifest)
    estimates = ', '.join(
        f's{index} ' + ('-' if f is None else f'{f:.0f}') for index, f in focal['estimates'].items()
    )
    value = '-' if focal['focal_px'] is None else f'{focal["focal_px"]:.0f}'
    print(
        f'focal: {value} px ({focal["source"] or "unknown"}); '
        f'per-set estimates: {estimates or "none"}'
    )
    if focal['warning']:
        print(f'WARN: {focal["warning"]}')
    if focal['focal_px'] is None:
        return 1
    height = net_height(manifest)
    origin = 'manifest' if manifest.get('net_height_m') else 'default'
    print(f'net height: {height:.2f} m ({origin})')
    status = 0
    for entry in entries:
        calibration = entry.get('court_calibration')
        if not calibration:
            print(f'set {entry["index"]}: no court_calibration')
            continue
        try:
            camera = Camera.from_calibration(calibration, focal['focal_px'])
        except ValueError as exc:
            print(f'set {entry["index"]}: no camera: {exc}', file=sys.stderr)
            status = 1
            continue
        report = camera_report(calibration, focal['focal_px'], height, camera)
        x, y, z = report['center_m']
        tape = report['net_tape_px'][1]
        gap_at = report['gap_at_m']
        print(
            f'set {entry["index"]}: camera at x {x:.2f} y {y:.2f} z {z:.2f} m, '
            f'tilt {report["tilt_deg"]:.1f} deg; calibration residual max '
            f'{report["residual_max_px"]:.1f} px; camera vs homography gap near '
            f'{report["gap_near_max_px"]:.1f} / far {report["gap_far_max_px"]:.1f} px'
            + (f' (max at {gap_at[0]:.1f},{gap_at[1]:.1f} m)' if gap_at else '')
            + (f'; net tape center at {tape[0]},{tape[1]} px' if tape else '')
        )
        if report['residual_max_px'] > args.max_residual:
            print(f'WARN: set {entry["index"]} residual above {args.max_residual:.0f} px')
        if not args.overlay:
            continue
        video = resolve_video(path.parent, entry)
        if video is None or not Path(video).is_file():
            what = 'no video_file' if video is None else f'video not found: {Path(video).name}'
            print(f'  set {entry["index"]}: {what}; overlay skipped', file=sys.stderr)
            status = 1
            continue
        from video_ai import calibrate

        out = _camera_overlay_path(args, entry['index'])
        try:
            frame = calibrate.background_frame(
                video,
                max(0.0, float(calibration.get('t', 0.0)) - args.span / 2),
                args.median,
                args.span,
            )
            image = calibrate.draw_court(frame, calibration)
            image = calibrate.draw_camera(image, camera, height)
            out.parent.mkdir(parents=True, exist_ok=True)
            calibrate.write_image(out, image)
        except ValueError as exc:
            print(f'  set {entry["index"]}: overlay skipped: {exc}', file=sys.stderr)
            status = 1
            continue
        print(f'  wrote {out}')
    return status


def cmd_env(args):
    from video_ai.runtime import environment_report

    print(environment_report(args.profile))
    return 0


def cmd_fetch_models(args):
    from video_ai.runtime import fetch_models

    try:
        fetch_models(args.model, force=args.force)
    except (OSError, ValueError) as exc:
        print(f'fetch-models: {exc}', file=sys.stderr)
        return 1
    return 0


def _parse_params(pairs):
    params = {}
    for pair in pairs or ():
        key, sep, value = pair.partition('=')
        if not sep:
            raise ValueError(f'--param expects KEY=VALUE, got {pair!r}')
        try:
            params[key] = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f'--param {key}: {value!r} is not a JSON value') from exc
    return params


def cmd_run_rallies(args):
    from video_ai.phase1 import params_with
    from video_ai.pipeline import run_sample

    try:
        params = params_with(_parse_params(args.param))
    except ValueError as exc:
        print(f'run-rallies: {exc}', file=sys.stderr)
        return 1
    try:
        results = run_sample(
            args.sample,
            profile=args.profile,
            params=params,
            redetect=args.redetect,
            sheet=not args.no_sheet,
            only=set(args.rally) if args.rally else None,
            work_dir=args.work_dir,
            jersey=not args.no_jersey,
        )
    except (ImportError, FileNotFoundError, ValueError) as exc:
        print(f'run-rallies: {exc}', file=sys.stderr)
        return 1
    contacts = sum(len(r['contacts']) for r in results)
    flagged = sum(c['needs_review'] for r in results for c in r['contacts'])
    print(f'{len(results)} rallies, {contacts} contacts, {flagged} flagged for review')
    print(f'next: python -m video_ai compare-rallies --sample {Path(args.sample).as_posix()}')
    return 0


def cmd_trajectories(args):
    from video_ai.phase2 import run_match, run_sample
    from video_ai.trajectories import params_with_overrides

    try:
        params = params_with_overrides(_parse_params(args.param))
        if args.sample:
            results = run_sample(
                args.sample,
                params=params,
                only=set(args.rally) if args.rally else None,
                use_corrections=not args.no_corrections,
                refresh_camera=args.refresh_camera,
                svg=not args.no_svg,
                work_dir=args.work_dir,
                strip=args.strips,
                resolved=args.resolved,
            )
        elif args.dataset and args.match:
            results = run_match(
                args.dataset,
                args.match,
                resolved=args.resolved,
                only=set(args.rally) if args.rally else None,
                params=params,
                use_corrections=not args.no_corrections,
                refresh_camera=args.refresh_camera,
                svg=not args.no_svg,
                work_dir=args.work_dir,
                teams_dir=args.teams_dir,
            )
        else:
            print('trajectories: provide --sample or both --dataset and --match', file=sys.stderr)
            return 1
    except (ImportError, FileNotFoundError, ValueError) as exc:
        print(f'trajectories: {exc}', file=sys.stderr)
        return 1
    segments = sum(len(r['doc']['segments']) for r in results)
    flagged = sum(s['needs_review'] for r in results for s in r['doc']['segments'])
    print(f'{len(results)} rallies, {segments} segments, {flagged} flagged for review')
    return 0


def cmd_resolve_touches(args):
    from video_ai.resolve_touches import resolve_match

    try:
        rows = resolve_match(
            args.dataset,
            args.match,
            review_path=args.review,
            work_dir=args.work_dir,
            manifests_dir=args.manifests_dir,
            teams_dir=args.teams_dir,
            rallies=args.rally,
            use_review=not args.no_review,
            force=args.force,
        )
    except (FileExistsError, FileNotFoundError, OSError, ValueError) as exc:
        print(f'resolve-touches: {exc}', file=sys.stderr)
        return 1
    if not rows:
        print(
            f'resolve-touches: no *.contacts.json for {args.dataset} {args.match}',
            file=sys.stderr,
        )
        return 1
    counts = {}
    for row in rows:
        counts[row['source']] = counts.get(row['source'], 0) + 1
    summary = ', '.join(f'{k} {v}' for k, v in sorted(counts.items()))
    print(f'{len(rows)} rallies resolved ({summary})')
    return 0


def cmd_validate_trajectories(args):
    from video_ai.contacts import corrections_path
    from video_ai.trajectories import file_sha256, validate_trajectories

    path = Path(args.trajectories)
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        print(f'{path}: cannot read trajectories: {exc}', file=sys.stderr)
        return 1
    contacts_doc = raw_sha = None
    extra = {}
    if args.contacts:
        contacts_doc, contact_issues = _load_contacts_or_report(
            args.contacts, not args.no_corrections
        )
        if contacts_doc is None or has_errors(contact_issues):
            return 1
        raw_sha = file_sha256(args.contacts)
        corrections = corrections_path(Path(args.contacts))
        used = not args.no_corrections and corrections.is_file()
        extra['corrections_sha256'] = file_sha256(corrections) if used else None
    issues = validate_trajectories(data, contacts_doc, raw_sha, **extra)
    _print_issues(path, issues)
    if has_errors(issues):
        print('trajectories have errors')
        return 1
    flagged = sum(s['needs_review'] for s in data['segments'])
    print(f'trajectories OK: {len(data["segments"])} segments, {flagged} need review')
    return 0


def cmd_export_suggestions(args):
    from video_ai.suggestions import export_suggestions

    out = (
        Path(args.out)
        if args.out
        else Path(
            args.work_dir or WORK_DIR,
            *args.dataset.split('/'),
            args.match,
            f'{args.match}.suggestions.json',
        )
    )
    if _refuse_overwrite(out, args.force):
        return 1
    try:
        doc = export_suggestions(
            args.dataset,
            args.match,
            log_path=args.log,
            rallies_dir=args.rallies_dir,
            work_dir=args.work_dir,
            log=lambda message: print(message, file=sys.stderr),
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f'export-suggestions: {exc}', file=sys.stderr)
        return 1
    write_json(out, doc)
    rallies = sum(len(s['rallies']) for s in doc['sets'])
    print(f'wrote {out} ({len(doc["sets"])} set(s), {rallies} rally/rallies)')
    return 0


def cmd_export_court(args):
    from replay_court import COURT_MAX_SET_BYTES, court_json
    from video_ai.export_court import export_court

    out = (
        Path(args.out)
        if args.out
        else Path(args.work_dir, *args.dataset.split('/'), args.match, f'{args.match}.court.json')
    )
    if _refuse_overwrite(out, args.force):
        return 1
    try:
        doc = export_court(
            args.dataset,
            args.match,
            work_dir=args.work_dir,
            min_flight_confidence=args.min_flight_confidence,
            use_resolved=not args.raw,
        )
        for entry in doc['sets']:
            size = len(court_json(entry).encode('utf-8'))
            if size > COURT_MAX_SET_BYTES:
                print(
                    f'[WARN] set {entry["set"]}: {size} bytes exceeds {COURT_MAX_SET_BYTES} byte budget'
                )
        write_text(out, court_json(doc))
    except (OSError, ValueError) as exc:
        print(f'export-court: {exc}', file=sys.stderr)
        return 1
    count = sum(len(entry['rallies']) for entry in doc['sets'])
    print(f'wrote {out} ({len(doc["sets"])} set(s), {count} rally/rallies)')
    return 0


def cmd_import_feedback(args):
    from video_ai.feedback import format_feedback_summary, import_feedback, read_feedback

    try:
        data = read_feedback(args.feedback)
        summary = import_feedback(
            data,
            rallies_dir=args.rallies_dir,
            work_dir=args.work_dir,
            labels_path=args.labels_out,
            dry_run=args.dry_run,
            force=args.force,
        )
    except (FileNotFoundError, FileExistsError, OSError, ValueError) as exc:
        print(f'import-feedback: {exc}', file=sys.stderr)
        return 1
    print(format_feedback_summary(summary))
    return 0


def cmd_validate_labels(args):
    from video_ai.feedback import DEFAULT_LABELS_DIR, validate_labels

    if args.path is None:
        target = Path(DEFAULT_LABELS_DIR)
        if not target.exists():
            print('labels OK (0 file(s))')
            return 0
    else:
        target = Path(args.path)
    if target.is_dir():
        files = sorted(target.rglob('*.labels.json'))
    elif target.is_file():
        files = [target]
    else:
        print(f'validate-labels: not found: {target}', file=sys.stderr)
        return 1
    bad = 0
    for path in files:
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            print(f'{path}: [ERROR] {exc}')
            bad += 1
            continue
        issues = validate_labels(data)
        _print_issues(path, issues)
        if has_errors(issues):
            bad += 1
    if bad:
        return 1
    print(f'labels OK ({len(files)} file(s))')
    return 0


def _read_landing_inputs(args):
    from video_ai.landings import validate_landings_file

    suggestions = None
    if args.suggestions:
        try:
            suggestions = read_json(args.suggestions)
        except (OSError, ValueError) as exc:
            print(f'{args.suggestions}: cannot read suggestions: {exc}', file=sys.stderr)
            return None, None
        if suggestions is None:
            print(f'{args.suggestions}: suggestions must be a JSON object', file=sys.stderr)
            return None, None
    try:
        data, issues = validate_landings_file(args.landings, suggestions)
    except (OSError, ValueError) as exc:
        print(f'{args.landings}: cannot read landings: {exc}', file=sys.stderr)
        return None, None
    _print_issues(args.landings, issues)
    return (None, None) if has_errors(issues) else (data, suggestions)


def cmd_validate_landings(args):
    data, _ = _read_landing_inputs(args)
    if data is None:
        return 1
    count = sum(len(set_entry['landings']) for set_entry in data['sets'])
    print(f'landings OK: {count} labelled rally/rallies')
    return 0


def cmd_compare_landings(args):
    from video_ai.landings import compare_landings

    landings, suggestions = _read_landing_inputs(args)
    if landings is None:
        return 1
    summary = compare_landings(landings, suggestions)
    print(
        f'floor labels: {summary["human_floor_labels"]}; '
        f'independently compared: {summary["compared"]}; '
        f'missing suggestion/geometry: {summary["missing_suggestion_or_geometry"]}'
    )
    reviewed = summary['reviewed_suggestions']
    if reviewed:
        print(
            f'accepted suggestions: {summary["accepted"]}/{reviewed} ({summary["accepted_rate"]:.0%})'
        )
    print(f'floor suggestions on net/no-landing labels: {summary["false_positive_non_floor"]}')
    if summary['compared']:
        within = summary['within_tolerance']
        rates = summary['within_tolerance_rate']
        print(
            f'distance error (m): mean {summary["mean_error_m"]:.2f}, '
            f'median {summary["median_error_m"]:.2f}; within 0.5 m: {within["0.5"]} '
            f'({rates["0.5"]:.0%}), within 1.0 m: {within["1.0"]} ({rates["1.0"]:.0%})'
        )
    return 0


def cmd_eval_touch_review(args):
    from video_ai.touch_review import (
        TouchReviewError,
        format_touch_review_report,
        run_touch_review,
        touch_review_csv,
    )

    if args.json and args.csv and _same_path(args.json, args.csv):
        print('eval-touch-review: --json and --csv must be different files', file=sys.stderr)
        return 1
    if _refuse_overwrite(args.json, args.force) or _refuse_overwrite(args.csv, args.force):
        return 1
    try:
        report = run_touch_review(
            args.dataset,
            args.match,
            review_path=args.review,
            work_dir=args.work_dir,
            use_corrections=args.with_corrections,
            manifests_dir=args.manifests_dir,
            review_mode=args.review_mode,
        )
    except (TouchReviewError, ValueError) as exc:
        partial = getattr(exc, 'report', None)
        if partial is not None:
            for msg, token in partial['warnings']:
                print(f'  [WARN] R15 {msg}' + (f' ({token})' if token else ''))
            print(format_touch_review_report(partial), end='')
        print(f'eval-touch-review: {exc}', file=sys.stderr)
        return 1
    for msg, token in report['warnings']:
        print(f'  [WARN] R15 {msg}' + (f' ({token})' if token else ''))
    print(format_touch_review_report(report), end='')
    if args.json:
        write_json(args.json, report)
        print(f'wrote {args.json}')
    if args.csv:
        if not _write_text(args.csv, touch_review_csv(report), args.force):
            return 1
        print(f'wrote {args.csv}')
    return 0


def cmd_align_contacts(args):
    from video_ai.align_contacts import AlignError, align_match

    try:
        rows = align_match(
            args.dataset,
            args.match,
            work_dir=args.work_dir,
            manifests_dir=args.manifests_dir,
            use_corrections=not args.no_corrections,
            rallies=args.rally,
            force=args.force,
        )
    except (AlignError, ValueError, OSError) as exc:
        print(f'align-contacts: {exc}', file=sys.stderr)
        return 1
    if not rows:
        print(
            f'align-contacts: no *.contacts.json for {args.dataset} {args.match}', file=sys.stderr
        )
        return 1
    failed = 0
    for row in rows:
        if row['status'] == 'written':
            print(
                f'{row["rally_id"]}: {row["matched_tokens"]}/{row["tokens"]} tokens aligned, '
                f'{row["contacts"]} contacts, {row["dropped"]} dropped -> {row["path"]}'
            )
        else:
            failed += 1
            print(f'{row["rally_id"]}: {row["status"]}: {row["message"]}', file=sys.stderr)
    return 1 if failed else 0


def cmd_export_touch_prefill(args):
    from video_ai.touch_prefill import export_touch_prefill

    try:
        path, count = export_touch_prefill(
            args.dataset,
            args.match,
            out=args.out,
            work_dir=args.work_dir,
            teams_dir=args.teams_dir,
            split_path=args.split,
            manifests_dir=args.manifests_dir,
            warn=lambda msg: print(f'export-touch-prefill: [WARN] {msg}', file=sys.stderr),
        )
    except (ValueError, OSError, OverflowError) as exc:
        print(f'export-touch-prefill: {exc}', file=sys.stderr)
        return 1
    print(f'wrote {path} ({count} aligned rallies)')
    return 0


def cmd_events(args):
    from video_ai.phase3 import (
        build_events_doc,
        load_rules,
        run_events_match,
        run_events_sample,
        validate_events,
    )

    try:
        rules = load_rules(args.rules)
    except (OSError, ValueError) as exc:
        print(f'events: {exc}', file=sys.stderr)
        return 1

    if args.dataset or args.match:
        if not (args.dataset and args.match):
            print('events: pass both --dataset and --match', file=sys.stderr)
            return 1
        try:
            results = run_events_match(
                args.dataset,
                args.match,
                resolved=args.resolved,
                rules=rules,
                work_dir=args.work_dir,
                manifests_dir=args.manifests_dir,
                teams_dir=args.teams_dir,
                use_corrections=not args.no_corrections,
                use_landings=not args.no_landings,
                only=set(args.rally) if args.rally else None,
                force=args.force,
                allow_missing_traj=args.allow_missing_traj,
            )
        except (FileNotFoundError, FileExistsError, OSError, ValueError) as exc:
            print(f'events: {exc}', file=sys.stderr)
            return 1
        rallies = sum(len(r['doc']['rallies']) for r in results)
        flagged = sum(rl['needs_review'] for r in results for rl in r['doc']['rallies'])
        print(f'{len(results)} match file(s), {rallies} rally/rallies, {flagged} flagged')
        return 0

    if args.sample:
        try:
            sample = read_json(args.sample)
            results = run_events_sample(
                sample,
                rules=rules,
                work_dir=args.work_dir,
                manifests_dir=args.manifests_dir,
                teams_dir=args.teams_dir,
                use_corrections=not args.no_corrections,
                use_landings=not args.no_landings,
                only=set(args.rally) if args.rally else None,
                force=args.force,
                allow_missing_traj=args.allow_missing_traj,
                resolved=args.resolved,
            )
        except (FileNotFoundError, FileExistsError, OSError, ValueError) as exc:
            print(f'events: {exc}', file=sys.stderr)
            return 1
        rallies = sum(len(r['doc']['rallies']) for r in results)
        flagged = sum(rl['needs_review'] for r in results for rl in r['doc']['rallies'])
        print(f'{len(results)} sample file(s), {rallies} rally/rallies, {flagged} flagged')
        return 0

    if not args.contacts:
        print('events: provide --dataset/--match, --sample, or --contacts', file=sys.stderr)
        return 1
    c_doc, c_issues = _load_contacts_or_report(args.contacts, not args.no_corrections)
    if c_doc is None or has_errors(c_issues):
        return 1
    t_doc = None
    if args.traj:
        from video_ai.trajectories import validate_trajectories

        try:
            t_doc = read_json(args.traj)
        except (OSError, ValueError) as exc:
            print(f'events: cannot read trajectories: {exc}', file=sys.stderr)
            return 1
        t_issues = validate_trajectories(t_doc)
        _print_issues(args.traj, t_issues)
        if has_errors(t_issues):
            return 1
    human_landing = None
    if args.landings:
        from video_ai.landings import landing_for_rally, read_landings

        try:
            ldoc = read_landings(args.landings)
            sdoc = read_json(args.suggestions) if args.suggestions else None
            cand = landing_for_rally(ldoc, sdoc, c_doc['set_index'], args.rally_index)
            if cand is not None and cand.get('source') == 'human':
                human_landing = cand
        except (OSError, ValueError) as exc:
            print(f'events: cannot read landings: {exc}', file=sys.stderr)
            return 1
    doc = build_events_doc(
        c_doc,
        t_doc,
        rules,
        own_side=args.own_side,
        net_height_m=args.net_height,
        human_landing=human_landing,
        rally_index=args.rally_index,
        segment_mode=args.segment,
    )
    issues = validate_events(doc, rules)
    _print_issues(args.out or '<events>', issues)
    if has_errors(issues):
        return 1
    if args.out:
        if _refuse_overwrite(args.out, args.force):
            return 1
        write_json(args.out, doc)
        print(f'wrote {args.out} ({len(doc["rallies"])} rally/rallies)')
    else:
        print(json.dumps(doc, indent=2))
    return 0


def cmd_validate_events(args):
    from video_ai.common import load_roster
    from video_ai.phase3 import load_rules, validate_events

    try:
        data = read_json(args.events)
        rules = load_rules(args.rules) if args.rules else None
    except (OSError, ValueError) as exc:
        print(f'validate-events: {exc}', file=sys.stderr)
        return 1
    roster = None
    if isinstance(data, dict) and data.get('dataset'):
        try:
            roster = load_roster(data['dataset'], teams_dir=args.teams_dir)
        except (OSError, ValueError):
            roster = None
    issues = validate_events(data, rules=rules, roster=roster)
    _print_issues(args.events, issues)
    if has_errors(issues):
        return 1
    count = len(data.get('rallies') or [])
    print(f'events OK: {count} rally/rallies')
    return 0


def cmd_export_log(args):
    from video_ai.compare import rally_events_path
    from video_ai.manifest import default_manifest_path, load_manifest
    from video_ai.phase3 import ExportValidationError, export_log, load_rules

    try:
        rules = load_rules(args.rules)
    except (OSError, ValueError) as exc:
        print(f'export-log: {exc}', file=sys.stderr)
        return 1

    if args.dataset or args.match:
        if not (args.dataset and args.match):
            print('export-log: pass both --dataset and --match', file=sys.stderr)
            return 1
        from video_ai.phase3 import _rally_sort_key

        rallies_dir = Path(args.work_dir, *args.dataset.split('/'), args.match, 'rallies')
        if args.resolved:
            files = sorted(
                rallies_dir.glob('s*-r*.resolved.events.json'),
                key=lambda p: _rally_sort_key(p.name[: -len('.resolved.events.json')]),
            )
        else:
            files = sorted(
                (p for p in rallies_dir.glob('s*-r*.events.json') if '.resolved.' not in p.name),
                key=lambda p: _rally_sort_key(p.name[: -len('.events.json')]),
            )
        if not files:
            hint = 'events --resolved' if args.resolved else 'events'
            print(f'export-log: no events in {rallies_dir}; run {hint} first', file=sys.stderr)
            return 1
        events_docs = [read_json(p) for p in files]
        manifest = None
        if args.manifest:
            manifest, m_issues = load_manifest(
                args.manifest, check_video=False, teams_dir=args.teams_dir
            )
            if manifest is None or has_errors(m_issues):
                _print_issues(args.manifest, m_issues)
                return 1
        else:
            m_path = default_manifest_path(args.dataset, args.match, args.manifests_dir)
            if m_path.is_file():
                manifest, _ = load_manifest(m_path, check_video=False, teams_dir=args.teams_dir)
        out_dir = (
            Path(args.out)
            if args.out
            else Path(args.work_dir, *args.dataset.split('/'), args.match)
        )
        stem = f'{args.match}.resolved' if args.resolved else args.match
        rev_name = f'{args.match}.resolved.review.json' if args.resolved else None
        try:
            res = export_log(
                events_docs,
                out_dir,
                rules=rules,
                manifest=manifest,
                dataset=args.dataset,
                match_file=args.match,
                teams_dir=args.teams_dir,
                mini_draft=args.rallies,
                stem=stem,
                review_name=rev_name,
                force=args.force,
            )
        except (ExportValidationError, FileExistsError, OSError, ValueError) as exc:
            print(f'export-log: {exc}', file=sys.stderr)
            return 1
        s = res['review']['summary']
        print(
            f'wrote {res["draft_path"]} and {res["review_path"]} '
            f'({s["rallies"]} rallies, {s["rallies_needing_review"]} flagged, '
            f'{len(res["warnings"])} validator warnings)'
        )
        return 0

    if args.sample:
        try:
            sample = read_json(args.sample)
        except (OSError, ValueError) as exc:
            print(f'export-log: cannot read sample: {exc}', file=sys.stderr)
            return 1
        events_docs = []
        for rally in sample['rallies']:
            ev_path = rally_events_path(sample['dataset'], rally['rally_id'], args.work_dir)
            if args.resolved:
                ev_path = ev_path.with_name(
                    ev_path.name.replace('.events.json', '.resolved.events.json')
                )
            if not ev_path.is_file():
                print(f'export-log: missing {ev_path}; run events --sample first', file=sys.stderr)
                return 1
            events_docs.append(read_json(ev_path))
        sample_stem = Path(args.sample).stem
        out_dir = Path(args.out) if args.out else Path(args.sample).parent
        try:
            res = export_log(
                events_docs,
                out_dir,
                rules=rules,
                dataset=sample['dataset'],
                match_file=sample_stem,
                teams_dir=args.teams_dir,
                mini_draft=True,
                stem=f'{sample_stem}.resolved' if args.resolved else sample_stem,
                force=args.force,
            )
        except (ExportValidationError, FileExistsError, OSError, ValueError) as exc:
            print(f'export-log: {exc}', file=sys.stderr)
            return 1
        s = res['review']['summary']
        print(
            f'wrote {res["draft_path"]} and {res["review_path"]} '
            f'({s["rallies"]} rallies, {s["rallies_needing_review"]} flagged, '
            f'{len(res["warnings"])} validator warnings)'
        )
        return 0

    if not args.events:
        print('export-log: provide --dataset/--match, --sample, or --events', file=sys.stderr)
        return 1
    try:
        events_docs = [read_json(p) for p in args.events]
    except (OSError, ValueError) as exc:
        print(f'export-log: cannot read events: {exc}', file=sys.stderr)
        return 1
    manifest = None
    if args.manifest:
        manifest, m_issues = load_manifest(
            args.manifest, check_video=False, teams_dir=args.teams_dir
        )
        if manifest is None or has_errors(m_issues):
            _print_issues(args.manifest, m_issues)
            return 1
    elif events_docs[0].get('dataset') and events_docs[0].get('match_file'):
        m_path = default_manifest_path(
            events_docs[0]['dataset'], events_docs[0]['match_file'], args.manifests_dir
        )
        if m_path.is_file():
            manifest, _ = load_manifest(m_path, check_video=False, teams_dir=args.teams_dir)
    out_dir = (
        Path(args.out)
        if args.out
        else Path(
            args.work_dir,
            *events_docs[0]['dataset'].split('/'),
            events_docs[0]['match_file'],
        )
    )
    try:
        res = export_log(
            events_docs,
            out_dir,
            rules=rules,
            manifest=manifest,
            teams_dir=args.teams_dir,
            mini_draft=args.rallies,
            force=args.force,
        )
    except (ExportValidationError, FileExistsError, OSError, ValueError) as exc:
        print(f'export-log: {exc}', file=sys.stderr)
        return 1
    s = res['review']['summary']
    print(
        f'wrote {res["draft_path"]} and {res["review_path"]} '
        f'({s["rallies"]} rallies, {s["rallies_needing_review"]} flagged, '
        f'{len(res["warnings"])} validator warnings)'
    )
    return 0


def cmd_eval_log(args):
    from video_ai.eval_phase3 import format_phase3_eval, run_eval_log

    try:
        report = run_eval_log(
            args.dataset,
            args.match,
            resolved=args.resolved,
            draft_path=args.draft,
            review_path=args.review,
            rules_path=args.rules,
            work_dir=args.work_dir,
            teams_dir=args.teams_dir,
            allow_held_out=args.allow_held_out,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f'eval-log: {exc}', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_phase3_eval(report))
    return 0


def build_parser():
    """Return the argparse parser for every command."""
    parser = argparse.ArgumentParser(
        prog='python -m video_ai',
        description='Offline video analysis for volleyball_analytics (Video AI epic #71).',
    )
    parser.add_argument('--version', action='version', version=f'video_ai {__version__}')
    sub = parser.add_subparsers(dest='command', required=True, metavar='command')

    p = sub.add_parser('init-manifest', help='scaffold manifest.json from a match log')
    p.add_argument('--dataset', required=True, help='e.g. nova/atlas-chapalita-cup-2026')
    p.add_argument('--match', required=True, help='log name without .txt, e.g. 03_arcano')
    p.add_argument('--out', help='default: video_ai/manifests/<dataset>/<match>.json')
    p.add_argument('--force', action='store_true', help='overwrite an existing file')
    p.set_defaults(func=cmd_init_manifest)

    p = sub.add_parser('validate-manifest', help='check a manifest against team.json')
    p.add_argument('manifest')
    p.add_argument('--no-video-check', action='store_true', help='do not require video files')
    p.set_defaults(func=cmd_validate_manifest)

    p = sub.add_parser('probe', help='check video resolution, fps, VFR and audio (needs ffprobe)')
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument('--video', help='a video file')
    source.add_argument('--manifest', help='a manifest; use with --set')
    p.add_argument('--set', type=int, default=1, help='set index in the manifest (default 1)')
    p.add_argument('--min-short-side', type=int, default=1080)
    p.add_argument('--min-fps', type=float, default=30.0)
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser('validate-contacts', help='check a contacts.json (+ corrections)')
    p.add_argument('contacts')
    p.add_argument('--no-corrections', action='store_true', help='ignore *.corrections.json')
    p.set_defaults(func=cmd_validate_contacts)

    p = sub.add_parser('contacts-csv', help='export contacts as CSV for spreadsheet review')
    p.add_argument('contacts')
    p.add_argument('--out', help='output CSV (default: stdout)')
    p.add_argument('--force', action='store_true')
    p.add_argument('--no-corrections', action='store_true')
    p.set_defaults(func=cmd_contacts_csv)

    p = sub.add_parser('sample-rallies', help='seeded random sample of development rallies')
    p.add_argument('--phase', type=int, required=True, choices=(1, 2, 3))
    p.add_argument('--purpose', required=True, choices=('tune', 'check'))
    p.add_argument('--count', type=int, help='default 10 for tune, 20 for check')
    p.add_argument('--seed', type=int, help='random seed (a random one is printed if omitted)')
    p.add_argument('--split', default=str(SPLIT_PATH))
    p.add_argument(
        '--match',
        action='append',
        help='only this development match (repeatable), e.g. the ones with video',
    )
    p.add_argument(
        '--pre-roll',
        type=float,
        default=7.0,
        help='seconds before each @t: start (stops at the previous rally end; default 7)',
    )
    p.add_argument('--tail', type=float, default=2.0, help='seconds after each rally')
    p.add_argument(
        '--out', help='default: <work>/<dataset>/samples/phase<N>-<purpose>-seed<S>.json'
    )
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.add_argument('--no-record', action='store_true', help='do not remember the drawn rallies')
    p.add_argument(
        '--reuse',
        action='append',
        metavar='SAMPLE',
        help='build the sample from these earlier samples instead of drawing (repeatable), '
        'e.g. Phase 2 tuning on the Phase 1 tune rallies',
    )
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_sample_rallies)

    p = sub.add_parser(
        'compare-rallies',
        help='human log vs model output (contacts or trajectories) for a rally sample',
    )
    p.add_argument('--sample', required=True, help='a sample written by sample-rallies')
    p.add_argument('--out', help='review CSV (default: beside the sample)')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_compare_rallies)

    p = sub.add_parser(
        'review-summary', help='score a filled-in Phase 2 rally_review.csv (M4 checks)'
    )
    p.add_argument('--review', required=True, help='rally_review.csv from compare-rallies')
    p.add_argument('--json', help='also write the summary as JSON')
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_review_summary)

    p = sub.add_parser('eval-contacts', help='score contacts against a gold CSV')
    p.add_argument('--gold', required=True)
    p.add_argument('--pred', required=True, help='contacts.json of one set')
    p.add_argument('--window', type=float, nargs=2, metavar=('START', 'END'))
    p.add_argument('--json', help='also write the report as JSON')
    p.add_argument('--force', action='store_true', help='overwrite an existing --json file')
    p.add_argument('--no-corrections', action='store_true')
    p.set_defaults(func=cmd_eval_contacts)

    p = sub.add_parser('weak-labels', help='compare a whole-set run with the human log')
    p.add_argument('--pred', required=True, help='contacts.json of one whole set')
    p.add_argument('--margin', type=float, default=2.0, help='seconds around each @t: window')
    p.add_argument('--json', help='also write the report as JSON')
    p.add_argument('--force', action='store_true', help='overwrite an existing --json file')
    p.add_argument('--no-corrections', action='store_true')
    p.set_defaults(func=cmd_weak_labels)

    p = sub.add_parser('rotations', help='serve order, rotation and substitutions from the log')
    p.add_argument('--dataset', required=True)
    p.add_argument('--match', required=True)
    p.add_argument('--manifest', help='default: video_ai/manifests/<dataset>/<match>.json')
    p.add_argument('-v', '--verbose', action='store_true', help='print every rally')
    p.set_defaults(func=cmd_rotations)

    p = sub.add_parser(
        'calib-frame', help='background frame + court overlay for calibration (needs OpenCV)'
    )
    p.add_argument('--dataset', required=True)
    p.add_argument('--match', required=True)
    p.add_argument('--set', type=int, required=True)
    p.add_argument('--manifest', help='default: video_ai/manifests/<dataset>/<match>.json')
    p.add_argument('--t', type=float, help='seconds (default: calibration t, else first rally)')
    p.add_argument('--median', type=int, default=15, help='frames in the median (1 = raw frame)')
    p.add_argument('--span', type=float, default=60.0, help='seconds the median frames cover')
    p.add_argument('--grid', action='store_true', help='draw a labeled pixel grid')
    p.add_argument('--out', help='default: <work>/<dataset>/<match>/s<N>-calib.jpg')
    p.add_argument('--force', action='store_true', help='overwrite an existing image')
    p.set_defaults(func=cmd_calib_frame)

    p = sub.add_parser(
        'camera-check',
        help='3D camera per set from the calibration and focal length (overlay needs OpenCV)',
    )
    p.add_argument('--dataset', required=True)
    p.add_argument('--match', required=True)
    p.add_argument('--set', type=int, help='only this set')
    p.add_argument('--manifest', help='default: video_ai/manifests/<dataset>/<match>.json')
    p.add_argument('--max-residual', type=float, default=8.0, help='warn above this residual (px)')
    p.add_argument(
        '--overlay',
        action='store_true',
        help='write the calibration frame with the homography court (red) and the camera '
        'court, net and antennae (green, cyan, magenta)',
    )
    p.add_argument('--median', type=int, default=9, help='frames in the overlay median')
    p.add_argument('--span', type=float, default=20.0, help='seconds the median frames cover')
    p.add_argument('--out-dir', help='default: <work>/<dataset>/<match>/s<N>-camera.jpg')
    p.add_argument('--force', action='store_true', help='overwrite existing overlay images')
    p.set_defaults(func=cmd_camera_check)

    p = sub.add_parser('env', help='machine, optional dependencies, profile and model status')
    p.add_argument('--profile', help='profile to resolve (default: $VIDEO_AI_PROFILE or auto)')
    p.set_defaults(func=cmd_env)

    p = sub.add_parser('fetch-models', help='download and verify the registered model weights')
    p.add_argument('--model', action='append', help='only this model id (repeatable)')
    p.add_argument('--force', action='store_true', help='download again even when verified')
    p.set_defaults(func=cmd_fetch_models)

    p = sub.add_parser(
        'run-rallies', help='Phase 1 contacts for a rally sample (needs the video extras)'
    )
    p.add_argument('--sample', required=True, help='a sample written by sample-rallies')
    p.add_argument('--profile', help='machine profile (default: $VIDEO_AI_PROFILE or auto)')
    p.add_argument(
        '--param',
        action='append',
        metavar='KEY=VALUE',
        help='decoder parameter override, VALUE as JSON (repeatable), e.g. ocr_window_s=1.0',
    )
    p.add_argument('--rally', action='append', help='only this rally id (repeatable)')
    p.add_argument('--redetect', action='store_true', help='ignore cached detections and reads')
    p.add_argument('--no-jersey', action='store_true', help='skip jersey-number reading')
    p.add_argument('--no-sheet', action='store_true', help='do not render review sheets')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.set_defaults(func=cmd_run_rallies)

    p = sub.add_parser(
        'trajectories', help='Phase 2 ball flights for a rally sample or match (after run-rallies)'
    )
    p.add_argument('--sample', help='a sample written by sample-rallies')
    p.add_argument('--dataset', help='dataset key (with --match, run all cached rallies)')
    p.add_argument('--match', help='match file stem (with --dataset)')
    p.add_argument('--rally', action='append', help='only this rally id (repeatable)')
    p.add_argument(
        '--param',
        action='append',
        metavar='KEY=VALUE',
        help='trajectories parameter override, VALUE as JSON (repeatable), e.g. reach_m=1.5',
    )
    p.add_argument('--resolved', action='store_true', help='read *.resolved.json contacts (#78)')
    p.add_argument('--no-corrections', action='store_true', help='ignore *.corrections.json')
    p.add_argument(
        '--refresh-camera',
        action='store_true',
        help='re-measure a missing or stale camera sidecar (needs the video extras)',
    )
    p.add_argument('--no-svg', action='store_true', help='do not draw top-down SVGs')
    p.add_argument(
        '--strips',
        action='store_true',
        help='also draw <sN-rM>.landing.jpg overlay strips (needs the video and video extras)',
    )
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--teams-dir', help='override teams directory (match mode)')
    p.set_defaults(func=cmd_trajectories)

    p = sub.add_parser(
        'resolve-touches',
        help='resolve per-rally contacts (review > log_aligned > model) -> *.resolved.json (#78)',
    )
    p.add_argument('--dataset', required=True, help='e.g. nova/atlas-chapalita-cup-2026')
    p.add_argument('--match', required=True, help='log name without .txt, e.g. 03_arcano')
    p.add_argument('--rally', action='append', help='only this rally (sN-rM); repeatable')
    p.add_argument('--review', help='override *.touch-review.json path')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.add_argument('--teams-dir', help='override teams directory')
    p.add_argument(
        '--no-review', action='store_true', help='skip human touch review (test aligned)'
    )
    p.add_argument('--force', action='store_true', help='overwrite existing *.resolved.json')
    p.set_defaults(func=cmd_resolve_touches)

    p = sub.add_parser('validate-trajectories', help='check a trajectories.json')
    p.add_argument('trajectories', help='path to <sN-rM>.trajectories.json')
    p.add_argument(
        '--contacts', help='its contacts.json: check one segment per contact and the sha256'
    )
    p.add_argument('--no-corrections', action='store_true', help='ignore *.corrections.json')
    p.set_defaults(func=cmd_validate_trajectories)

    p = sub.add_parser(
        'export-suggestions', help='export Phase 1 contacts as logger suggestions JSON (#77)'
    )
    p.add_argument('--dataset', required=True)
    p.add_argument('--match', required=True)
    p.add_argument('--log', help='override match log path (e.g. a pass-1 segmented .txt)')
    p.add_argument('--rallies-dir', help='override folder with sN-rM.contacts.json files')
    p.add_argument('--work-dir', help='cache root (default: video_ai/work)')
    p.add_argument('--out', help='default: <work>/<dataset>/<match>/<match>.suggestions.json')
    p.add_argument('--force', action='store_true', help='overwrite an existing output file')
    p.set_defaults(func=cmd_export_suggestions)

    p = sub.add_parser(
        'export-court', help='export a 2D court reconstruction from cached rallies (#78)'
    )
    p.add_argument('--dataset', required=True)
    p.add_argument('--match', required=True)
    p.add_argument('--work-dir', default=str(WORK_DIR), help='cached Phase 1/2 outputs')
    p.add_argument('--out', help='default: <work>/<dataset>/<match>/<match>.court.json')
    p.add_argument('--force', action='store_true', help='overwrite an existing output file')
    p.add_argument('--min-flight-confidence', type=float, default=0.0, metavar='0..1')
    p.add_argument(
        '--raw', action='store_true', help='export raw model contacts instead of resolved'
    )
    p.set_defaults(func=cmd_export_court)

    p = sub.add_parser(
        'import-feedback', help='turn logger feedback.json into corrections and labels (#77)'
    )
    p.add_argument('feedback', help='path to <match>.feedback.json')
    p.add_argument('--rallies-dir', help='override folder with sN-rM.contacts.json files')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--labels-out', help='default: video_ai/labels/<dataset>/<match>.labels.json')
    p.add_argument('--dry-run', action='store_true', help='validate and print stats only')
    p.add_argument('--force', action='store_true', help='overwrite existing outputs')
    p.set_defaults(func=cmd_import_feedback)

    p = sub.add_parser('validate-labels', help='validate committed *.labels.json files (#77)')
    p.add_argument(
        'path', nargs='?', default=None, help='file or folder (default: video_ai/labels)'
    )
    p.set_defaults(func=cmd_validate_labels)

    p = sub.add_parser('validate-landings', help='validate a va-landings v1 sidecar (#73)')
    p.add_argument('landings', help='path to <match>.landings.json')
    p.add_argument(
        '--suggestions', help='matching <match>.suggestions.json for reprojection checks'
    )
    p.set_defaults(func=cmd_validate_landings)

    p = sub.add_parser('compare-landings', help='score model landing suggestions against labels')
    p.add_argument('landings', help='path to <match>.landings.json')
    p.add_argument('--suggestions', required=True, help='matching <match>.suggestions.json')
    p.set_defaults(func=cmd_compare_landings)

    p = sub.add_parser(
        'eval-touch-review',
        help='score Phase 1 contacts against human touch marks (.touch-review.json, #72)',
    )
    p.add_argument('--dataset', required=True, help='e.g. nova/atlas-chapalita-cup-2026')
    p.add_argument('--match', required=True, help='log name without .txt, e.g. 03_arcano')
    p.add_argument('--review', help='default: teams/<dataset>/video/<match>.touch-review.json')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.add_argument(
        '--review-mode',
        choices=('auto', 'unassisted', 'assisted'),
        default='auto',
        help=(
            'auto (default): v2/prefill is assisted, v1 is unverified; '
            'unassisted: confirm blind review (enables independent P/R/F1); '
            'assisted: force diagnostic mode even with 0 prefill marks'
        ),
    )
    p.add_argument(
        '--with-corrections',
        action='store_true',
        help='merge *.corrections.json (default: score the raw model output)',
    )
    p.add_argument('--json', help='also write the full report as JSON')
    p.add_argument('--csv', help='also write one row per event (prediction set "all") as CSV')
    p.add_argument('--force', action='store_true', help='overwrite existing --json/--csv files')
    p.set_defaults(func=cmd_eval_touch_review)

    p = sub.add_parser(
        'align-contacts',
        help='align contacts.json with the logged tokens; writes sN-rM.aligned.json (#72)',
    )
    p.add_argument('--dataset', required=True, help='e.g. nova/atlas-chapalita-cup-2026')
    p.add_argument('--match', required=True, help='log name without .txt, e.g. 03_arcano')
    p.add_argument('--rally', action='append', help='only this rally (sN-rM); repeatable')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.add_argument(
        '--no-corrections',
        action='store_true',
        help='ignore *.corrections.json (default: merge them like the court view)',
    )
    p.add_argument('--force', action='store_true', help='overwrite existing *.aligned.json')
    p.set_defaults(func=cmd_align_contacts)

    p = sub.add_parser(
        'export-touch-prefill', help='export private touch proposals for a development match (#94)'
    )
    p.add_argument('--dataset', required=True, help='e.g. nova/atlas-chapalita-cup-2026')
    p.add_argument('--match', required=True, help='log name without .txt, e.g. 04_cuervas')
    p.add_argument('--out', help='default: <work>/<dataset>/<match>/<match>.touch-prefill.json')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--teams-dir', help='override the teams directory for the match log')
    p.add_argument('--split', help='override the development split for local datasets')
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.set_defaults(func=cmd_export_touch_prefill)

    p = sub.add_parser(
        'events', help='Phase 3 action classification, grading & outcomes -> events.json (#74)'
    )
    p.add_argument('--dataset', help='e.g. nova/atlas-chapalita-cup-2026 (match mode)')
    p.add_argument('--match', help='log name without .txt, e.g. 03_arcano (match mode)')
    p.add_argument('--resolved', action='store_true', help='read *.resolved.json inputs')
    p.add_argument('--sample', help='sample JSON written by sample-rallies (per-rally mode)')
    p.add_argument('--contacts', help='single contacts.json file')
    p.add_argument('--traj', help='matching trajectories.json file (optional with --contacts)')
    p.add_argument('--rules', help='grading rules JSON (default: grading_rules.v1.json)')
    p.add_argument('--landings', help='optional va-landings sidecar (single-file mode)')
    p.add_argument('--suggestions', help='optional va-suggestions file for homography')
    p.add_argument('--own-side', choices=('near', 'far'), default='near')
    p.add_argument('--net-height', type=float, default=2.24)
    p.add_argument('--rally-index', type=int, default=1)
    p.add_argument('--segment', action='store_true', help='segment a whole-set contacts file')
    p.add_argument('--rally', action='append', help='only this rally id (repeatable)')
    p.add_argument('--out', help='output events.json path (single-file mode)')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.add_argument('--teams-dir', help='override teams directory')
    p.add_argument('--no-corrections', action='store_true')
    p.add_argument('--no-landings', action='store_true')
    p.add_argument('--allow-missing-traj', action='store_true')
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_events)

    p = sub.add_parser('validate-events', help='validate a va-events v1 JSON file (#74)')
    p.add_argument('events')
    p.add_argument('--rules', help='grading rules JSON')
    p.add_argument('--teams-dir', help='override teams directory for roster check')
    p.set_defaults(func=cmd_validate_events)

    p = sub.add_parser(
        'export-log', help='export events.json to validated draft .txt + review.json (#74)'
    )
    p.add_argument('--dataset', help='e.g. nova/atlas-chapalita-cup-2026 (match mode)')
    p.add_argument('--match', help='log name without .txt, e.g. 03_arcano (match mode)')
    p.add_argument('--resolved', action='store_true', help='export *.resolved.events.json inputs')
    p.add_argument('--sample', help='sample JSON (writes a mini draft for development checks)')
    p.add_argument('--events', action='append', help='events.json file (repeatable)')
    p.add_argument('--manifest', help='match manifest.json for headers and reconciliation')
    p.add_argument('--rules', help='grading rules JSON (default: grading_rules.v1.json)')
    p.add_argument('--rallies', action='store_true', help='export mini draft without set scores')
    p.add_argument('--out', help='output directory (never under teams/, docs/, or data/)')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--manifests-dir', default=str(MANIFESTS_DIR))
    p.add_argument('--teams-dir', help='override teams directory')
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_export_log)

    p = sub.add_parser(
        'eval-log', help='evaluate a Phase 3 draft log against the canonical human log (#74)'
    )
    p.add_argument('--dataset', required=True, help='e.g. nova/atlas-chapalita-cup-2026')
    p.add_argument('--match', required=True, help='log name without .txt, e.g. 03_arcano')
    p.add_argument('--resolved', action='store_true', help='evaluate *.resolved.draft.txt')
    p.add_argument('--draft', help='override draft .txt path')
    p.add_argument('--review', help='override review.json path')
    p.add_argument('--rules', help='grading rules JSON (for version/sha metadata)')
    p.add_argument('--work-dir', default=str(WORK_DIR))
    p.add_argument('--teams-dir', help='override teams directory')
    p.add_argument('--allow-held-out', action='store_true', help='allow evaluating held-out match')
    p.add_argument('--json', action='store_true', help='print JSON report instead of text')
    p.set_defaults(func=cmd_eval_log)
    return parser


def main(argv=None):
    """Run the CLI; returns the process exit code."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    args = build_parser().parse_args(argv)
    return args.func(args)
