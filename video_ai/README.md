# Video AI (experimental)

Offline tooling for the **automated match analysis from video** epic
([#71](https://github.com/lopez12/volleyball_analytics/issues/71)). This folder holds
**Phase 1: ball contact & player identification**
([#72](https://github.com/lopez12/volleyball_analytics/issues/72)). For each rally it finds the
ball contacts in the set video and names our player who made each one, with a confidence and
review flags. It never assigns a grade, an action letter or an outcome; those belong to Phase 3.

Nothing in the static-site build imports this package (enforced by
`tests/test_video_ai_layering.py`), and it never writes to `teams/`, `data/` or `docs/`. Its
standard-library parts (contracts, validators, sampler, decoder, evaluation) run anywhere; the
computer-vision steps need the optional packages in `requirements-video.txt`. Videos, model
weights and everything under `video_ai/work/` are git-ignored.

## Layout

```
video_ai/
├── cli.py           # python -m video_ai <command>
├── common.py        # paths, JSON helpers, line-style issues
├── manifest.py      # per-match manifest: videos, sides, lineups, colors, calibration
├── manifests/       # COMMITTED manifests: <dataset>/<match>.json
├── court.py         # court coordinates + court <-> image homography
├── calibrate.py     # calib-frame: median background frame with the court overlay
├── rotation.py      # serving team, server and on-court positions per rally, from the log
├── rallies.py       # split.json + seeded rally sampler (sample-rallies)
├── contacts.py      # contacts.json contract, human corrections, CSV export
├── runtime.py       # model registry, machine profiles, verified downloads (env, fetch-models)
├── detect.py        # contact model on a rally window (OpenCV + onnxruntime)
├── camera.py        # camera drift correction for the calibration (+ per-rally sidecar)
├── camera_model.py  # 3D pinhole camera from the floor calibration + focal length (stdlib)
├── ballistics.py    # robust 3D constant-gravity fit for one ball flight (stdlib)
├── trajectories.py  # Phase 2 trajectories.json: flights, destinations, zones, checks (stdlib)
├── phase2.py        # trajectories: contacts + cached detections -> trajectories.json (stdlib)
├── phase3.py        # Phase 3: actions, grading rules, outcomes, draft export (stdlib)
├── grading_rules.v1.json  # versioned Phase 3 grading rules (initial defaults, uncalibrated)
├── topdown.py       # top-down SVG of a rally's trajectories (stdlib)
├── tracking.py      # player tracks across frames (stdlib)
├── jersey.py        # closed-set jersey-number and shirt-name reader (OCR model + CTC scoring)
├── phase1.py        # decoder: detections + log priors -> contacts (stdlib)
├── pipeline.py      # run-rallies: detections -> contacts.json -> review sheet
├── review.py        # review sheet: one tile per contact
├── compare.py       # compare-rallies: human log vs model, rally_review.csv
├── evaluation.py    # gold-clip P/R/F1 + identity metrics, weak labels vs the human log
├── touch_review.py  # eval-touch-review: contacts vs the logger's human touch marks
├── log_align.py     # log-guided alignment: contacts <-> logged tokens (stdlib, #72)
├── align_contacts.py # align-contacts: writes sN-rM.aligned.json beside contacts.json
├── touch_prefill.py # export-touch-prefill: private proposals for development matches (#94)
├── probe.py         # video quality check (needs ffprobe)
├── models.json      # registered model weights: URL, license, size, SHA-256
├── profiles.json    # machine profiles (cpu-low / cpu / gpu)
├── split.json       # development / held-out / excluded matches
├── tests/           # stdlib unit tests (run by `python -m pytest`)
├── videos/          # GIT-IGNORED: local set videos (or $VIDEO_AI_VIDEOS_DIR)
├── models/          # GIT-IGNORED: downloaded weights (or $VIDEO_AI_MODELS_DIR)
└── work/            # GIT-IGNORED: samples, cached detections, contacts, review sheets
```

## Setup on a machine

The video steps use a separate virtual environment, so the site build stays dependency-free.
The commands are for bash (Git Bash or MSYS2 on Windows; on Linux/macOS use `.venv-video/bin/python`).

```bash
python -m venv .venv-video
PY=.venv-video/Scripts/python                          # Linux/macOS: PY=.venv-video/bin/python
$PY -m pip install -r requirements-video.txt           # pick ONE onnxruntime build, see below
$PY -m video_ai fetch-models                           # downloads + verifies the weights
$PY -m video_ai env                                    # machine, packages, profile, models
```

`requirements-video.txt` installs the CPU build of onnxruntime. Replace it with exactly one of
`onnxruntime-directml` (Windows, any DirectX 12 GPU) or `onnxruntime-gpu` (NVIDIA, CUDA 12).
Copy the set videos into `video_ai/videos/` (or point `VIDEO_AI_VIDEOS_DIR` at their folder);
the file names are the `video_file` values in the manifests.

### Machine profiles

`profiles.json` sets how much work a run does, so the same commands run on a laptop, a stronger
workstation or a cloud VM. Pick one with `--profile NAME` or `VIDEO_AI_PROFILE=NAME`; the default
`auto` takes the first available onnxruntime provider (CUDA or DirectML → `gpu`, else `cpu`).

| Profile | Providers | Frames | Use |
| --- | --- | --- | --- |
| `cpu-low` | CPU | every 2nd | slow or shared CPU; about half the time, coarser contact timing |
| `cpu` | CPU | every frame | any modern CPU (about 40 fps on an 8-core laptop) |
| `gpu` | CUDA, DirectML, CPU fallback | every frame | NVIDIA or DirectX 12 GPU |

Each profile also names its contact and jersey models (ids from `models.json`), so a stronger
machine can get a bigger model by adding a profile; nothing else changes. `env` prints the
resolved profile and whether each model file is present and verified.

A GPU makes runs faster, not more accurate: both profiles run the same models, and a test rally
gave the same number of contacts with both. Measured on a laptop with an NVIDIA T1200 (4 GB) and
Intel UHD graphics (`onnxruntime-directml`, 270 frames of 1280x720):

| Provider | Contact model | Number reader |
| --- | --- | --- |
| CPU | 38 fps | 4.9 ms per crop |
| DirectML, NVIDIA T1200 (the default adapter) | 118 fps | 28.8 ms per crop |
| DirectML, Intel UHD (`device_id` 0) | 28 fps | 39.5 ms per crop |

One 26 s rally window end to end took 38.9 s with `cpu` and 24.5 s with `gpu`. The number and
name reader always runs on the CPU (number crops vary in width, which is slow on DirectML). A
stronger GPU pays off for whole sets and for fine-tuning models on reviewed rallies.

A GPU provider that fails to start falls back to the CPU. `run-rallies` therefore names the
provider that actually ran the contact model in each `detected … frames` line (e.g.
`provider CPUExecutionProvider`) and warns when it differs from the profile's first choice. When
CUDA is requested, the pipeline first calls `onnxruntime.preload_dlls()` (onnxruntime 1.21 and
later) so the CUDA and cuDNN DLLs installed from pip wheels are found on Windows; a failure there
is only logged.

## Commands

Run from the repository root. Commands that only read logs and JSON work with the system Python;
`run-rallies`, `calib-frame`, `env` and `fetch-models` are meant for the video environment.

```bash
python -m video_ai init-manifest --dataset nova/atlas-chapalita-cup-2026 --match 07_omega
python -m video_ai validate-manifest video_ai/manifests/nova/atlas-chapalita-cup-2026/07_omega.json
python -m video_ai rotations --dataset nova/atlas-chapalita-cup-2026 --match 07_omega
$PY -m video_ai calib-frame --dataset nova/atlas-chapalita-cup-2026 --match 07_omega --set 1 --grid
python -m video_ai camera-check --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano   # --overlay: $PY
python -m video_ai probe --manifest video_ai/manifests/nova/atlas-chapalita-cup-2026/07_omega.json --set 1
python -m video_ai sample-rallies --phase 1 --purpose tune            # 10 rallies, prints its seed
$PY -m video_ai run-rallies --sample video_ai/work/nova/atlas-chapalita-cup-2026/samples/phase1-tune-seed7.json
python -m video_ai compare-rallies --sample video_ai/work/nova/atlas-chapalita-cup-2026/samples/phase1-tune-seed7.json
python -m video_ai validate-contacts path/to/contacts.json             # merges *.corrections.json
python -m video_ai contacts-csv path/to/contacts.json --out contacts.csv
python -m video_ai eval-contacts --gold video_ai/gold/clipA.csv --pred path/to/contacts.json
python -m video_ai weak-labels --pred path/to/contacts.json            # whole-set run vs the log
python -m video_ai eval-touch-review --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano
python -m video_ai align-contacts --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano
python -m video_ai export-touch-prefill --dataset nova/atlas-chapalita-cup-2026 --match 04_cuervas
python -m video_ai trajectories --sample video_ai/work/nova/atlas-chapalita-cup-2026/samples/phase1-tune-seed7.json
python -m video_ai validate-trajectories path/to/s1-r5.trajectories.json --contacts path/to/s1-r5.contacts.json
python -m video_ai events --sample video_ai/work/nova/atlas-chapalita-cup-2026/samples/phase1-tune-seed7.json
python -m video_ai validate-events path/to/s1-r5.events.json
python -m video_ai export-log --sample video_ai/work/nova/atlas-chapalita-cup-2026/samples/phase1-tune-seed7.json
```

`python -m video_ai <command> --help` lists every option. `run-rallies` caches detections and
jersey reads per rally (`--redetect` ignores the cache), and stores the rally's camera drift in
`detections/<sN-rM>.camera.json` so later stages need neither the video nor OpenCV. The record
names the set's video file and keeps the `camera_min_correlation` threshold, so a weak
registration keeps the set calibration in every stage, as in the decoder. `run-rallies` takes
decoder overrides as `--param key=JSON` (e.g. `--param ocr_window_s=1.0`), `--rally
07_omega:s1-r5` to run a single rally, `--no-jersey` to skip number reading and `--no-sheet` to
skip review images. Commands never overwrite an existing output file without `--force`; that
includes `eval-contacts --json`, `weak-labels --json`, the `calib-frame` image (re-running
`calib-frame` for the same set needs `--force` or another `--out`) and the `camera-check
--overlay` images. Validators print issues in
`validate_logs.py`'s style (`file:json.path: [ERROR] message`) and exit with 1 on an error.

## Inputs

**Manifests** (`video_ai/manifests/<dataset>/<match>.json`, committed): what the match log does
not know. `init-manifest` prefills the date and one entry per set (YouTube URL, final and start
scores, the deciding set's side switch); a person fills in the rest:

| Field | Meaning |
| --- | --- |
| `own_team.jersey_color`, `secondary_color`, `libero_color` | `#rrggbb`, documentation of our kit |
| `own_team.number_color` | `#rrggbb` of our jersey numbers **as they appear on camera**; turns on jersey reading (Nova's gold numbers measure `#bcbe64`) |
| `own_team.shirt_names` | optional, jersey → the name **printed on the back of the shirt** (e.g. `"5": "MEDINA"`), which can differ from the `team.json` name; read with the numbers. Accents and case are ignored. Leave out players whose printed name is unknown |
| `opponent.name`, `jersey_color`, `secondary_color` | the opponent's kit |
| `*.description` | free text, e.g. "black with golden stripes and numbers; no libero" |
| `sets[].video_file` | file name, looked up beside the manifest, then in `video_ai/videos/` (the tool never downloads) |
| `sets[].t_offset_s` | reserved; must be `0` (the local file is the uploaded video). A non-zero offset is a validation ERROR until the pipeline applies it (#77) |
| `sets[].own_side_at_start` | `near` or `far`: our side as seen from the camera at t = 0 |
| `sets[].side_changes` | video times (s) when the teams change sides, e.g. at 8 points in set 3 |
| `sets[].start_lineup` | our six, court positions `"1"`–`"6"` → jersey: at **0-0**, or at the recording start when the video starts mid-set (any rotation of the right serve order works; the rotations already played are voted) |
| `sets[].liberos` | libero jerseys (not in the lineup) |
| `sets[].start_score`, `final_score` | from the log's `@start:` and `@set:` lines |
| `sets[].court_calibration` | `image_size`, a frame time `t` and at least four `{court, image}` point pairs |
| `net_height_m` | optional, e.g. 2.24; when null the women's 2.24 m is used |
| `camera.focal_px` | optional focal length in pixels for every set of the match (same camera and zoom); when absent, `camera-check` and Phase 2 use the median estimate from the set calibrations |

Every jersey must exist in the dataset's `team.json`, which stays the roster authority.

`rotations` replays the log from `start_lineup`: we rotate on every side-out, the previous
rally's winner serves, and when the video starts mid-set the rotations already played are voted
from the servers seen. It warns when the serve order does not fit the lineup, which is a quick
check of a lineup read off the video (in a 5-1 the setter is opposite the opposite hitter,
the two middles opposite each other, and the two outsides opposite each other). It also infers
substitutions from who touches the ball; when several overlap (e.g. 05 set 2) it can pick the
wrong player going out, which shows up as serve warnings.

**Court calibration.** Court coordinates are meters fixed to the camera: `x` 0–9 from the
camera's left sideline to its right, `y` 0 = the near end line, 9 = the center line, 18 = the far
end line. `calib-frame` writes a median background frame (players averaged out) with the current
calibration drawn on it; `--grid` adds a labeled pixel grid for reading off image points. Points
may lie outside the image (extrapolated corners). The near half is reliable; far-half depths are
extrapolated and only coarse.

**3D camera.** The calibration only maps the floor; an airborne ball needs a camera.
`camera_model.py` recovers one from the floor homography and a focal length (principal point at
the image center, no lens distortion). The focal length is estimated per set from the
homography (equal-norm constraint) and pinned per match; the pose is then fitted to the
calibration points. `camera-check` prints, per set, the focal length, the camera position, the
residual at the calibration points and the gap between the camera and the homography over the
visible court; `--overlay` (video environment) draws the homography court in red and the
camera's court, net tape, net bottom and antennae in green, cyan and magenta on the calibration
frame. In our footage f ≈ 1072–1108 px (spread under 5 % per match), the camera stands about
4.7 m behind the near end line and 1.6–1.8 m high, residuals are at most 5.7 px, and the net tape
lands on the real tape. The camera and the homography differ only along the lines, by at most
0.17 m on the floor (the near end line, whose corners are extrapolated off-screen).

**Ballistic fit (M2, experimental).** `ballistics.py` fits one flight to ordered image-space
ball-centre observations and optional soft court-position anchors for the contacts. It assumes
constant gravity (`9.81 m/s²`) and uses seeded RANSAC with a linear camera-bearing initializer
(3 observations per sample with a contact anchor, 4 without one, because 3 bearings cannot fix a
flight in a vertical plane through the camera) followed by a Huber-weighted Levenberg–Marquardt refinement. Pixel uncertainty is
`max(2 px, 0.25 × width_px)`. The result includes inliers, pixel RMSE, the extrapolated floor
landing (not an observed bounce), apex and net-crossing height, plus covariance-propagated
uncertainties. The apex and net crossing are bounded by the next contact or predicted floor
impact; without a next contact, a crossing can be extrapolated beyond the last observation.
Uncertainty is conditional on the gravity-only model: in one exact synthetic serve with
effective `1.3g`, the `1g` fit still had 0.21 px RMSE but underpredicted landing depth by 3.56 m
and missed a crossing. This stress probe is not a real-video accuracy result. The fitter is a
math API only: it does not read video or write
trajectory files, classify actions, grade touches or decide point outcomes. `trajectories.py`
(M3, below) connects these fits to cached detections and the trajectory contract. Ball width currently sets the
pixel-error scale only; it is not yet a depth measurement, because the bias-corrected size prior
needs validation against the manual video annotations.

**`split.json`**: development matches (`01`, `03`, `04`, `05`) are used for tuning and checks;
held-out matches (`07`, `08`, `09`) are kept for the final evaluation. `02_tacs` and
`06_teletubbies` were recorded from a different camera angle and are excluded.

## Outputs and the Phase 1 contract

**`contacts.json`** (one per rally in `work/<dataset>/<match>/rallies/<sN-rM>.contacts.json`):
a time-sorted list of contacts with `t` (seconds, same base as `@t:`), `frame`, `team`
(`own`/`opponent`/`unknown`), `jersey` (a roster number or `null`), `contact_confidence`,
`id_confidence`, `confidence` (= the minimum of the two), top-k `candidates`, `track_id`,
`needs_review` and `review_reasons`. `generator` records the decoder version, the models, every
decoder parameter and their hash (`config_sha`), so a run can be reproduced. The validator
enforces the rules from #72: **grades,
action letters, outcomes, zones and coordinates are forbidden**, and every contact below
`review_threshold` must be flagged with at least one reason (`low_contact_confidence`,
`low_id_confidence`, `occluded_number`, `simultaneous_contact`, `near_miss`, `ball_lost`,
`unknown_team`, `camera_moved`, `inferred_contact`).

A **review sheet** (`<sN-rM>.review.jpg`) beside it shows one tile per contact: the frame with
the chosen player's box (green own, red opponent, grey unknown), the detected ball when it is
confident, and a caption with time, team, jersey and confidences (orange when flagged). When no
jersey is committed, the caption also lists the candidate jerseys with their scores as text;
their boxes are not drawn.

**`*.corrections.json`** (beside a contacts file): reviewer fixes, merged on load with
`source: "human"` provenance; the model output itself is never edited.

```json
{"schema_version": 1, "corrections": [
  {"id": 5, "jersey": "5", "note": "number hidden by the arm"},
  {"id": 7, "delete": true},
  {"add": {"t": 21.4, "team": "own", "jersey": "12"}}
]}
```

**Gold clips** (`video_ai/gold/<clip>.csv`, committed; footage stays outside git): one row per
contact, header exactly `set,t,team,jersey` (`jersey` empty for opponent contacts), annotated
frame by frame.

## Phase 2 trajectories (M3, experimental)

`trajectories --sample …` runs after `run-rallies` on the same sample. It is standard library
only: it reads each rally's `contacts.json` (with `*.corrections.json` merged unless
`--no-corrections`), the cached detections and the camera sidecar, and never re-detects or
changes `contacts.json`. A sidecar written before the current schema (or for another rally
start, video or calibration) is refused with a hint; `--refresh-camera` re-measures it with the
video (video environment). `--param key=JSON` overrides a parameter (see `DEFAULT_PARAMS` in
`trajectories.py`); `--no-svg` skips the drawings.

**`trajectories.json`** (`rallies/<sN-rM>.trajectories.json`, schema 1) has one segment per
contact, in time order, from the contact to the next one (the last is capped at 3 s):

| Field | Meaning |
| --- | --- |
| `origin` | the toucher's feet (`source: toucher_feet`) or `unknown` (human-added contact, no track), its zone, and the fitted ball height at the touch |
| `destination.kind` | `next_contact` (the next toucher's feet), `floor` (first predicted landing), `net` (the last flight crosses the net plane below the tape, within the net's span, tracked up to the net, at most 0.1 s extrapolated, and not seen more than 0.5 m past it afterwards; there is no floor landing after it, and a rebound is not modelled), `out_of_view` (extrapolated past the image edge) or `unknown` (no fit, a fit faster than 28 m/s horizontally, or an `implausible_landing`) |
| `zone` | `region` `court`/`out`/`net`/`unknown`, `out_kind` `long`/`side`/`long_side`, `side` `near`/`far`, `defending` `own`/`opponent`, `number` 1–6 (court only) |
| `boundary_margin_m` | signed distance to the court boundary, positive inside (lines are in) |
| `net_crossing` | the crossing within the segment's own time span (contact to next contact or landing): time, `x_m`, `height_above_tape_m` (ball bottom over the tape) and `between_antennae`; dropped when play continues after a crossing more than 0.6 m below the tape (the mesh is there) |
| `floor_contact` | the predicted landing with its 1-sigma `sigma_xy_m` and `extrapolated` (more than 0.25 s past the last fitted observation); for the last segment also past the 3 s cap. Before a next contact it must come more than 0.15 s earlier (closer, it is a low dig or pickup). Dropped as `implausible_landing` when it is more than 5 m outside the court lines (unless the ball left the image), or when it is mid-rally and play later crosses the net over the tape at least twice (a floor contact ends the rally; one crossing can be a toss back after it) |
| `fit` | apex height and time, pixel RMSE, inliers, `last_inlier_t` (latest frame that supported the fit) and fitted initial state (`p0_m`, `v0_mps`, `t0`) |
| `contact_check` | Phase 1 evidence: `ball_to_toucher_m` (horizontal distance from the feet to the ball's ray at 0.2–3.6 m), a `closer_track`, `after_floor_contact`, `net_crossings_since_previous` |

`inputs` stores the SHA-256 of the raw `contacts.json`, the corrections, detections and camera
registration record, so
`validate-trajectories --contacts …` reports a trajectories file that is older than its
contacts or than the corrections merged into them. A segment needs review below `review_threshold` (confidence = inlier share ×
exp(−(RMSE / 6 px)²)) or with a reason: `ball_lost`, `fit_failed`, `near_line` (closer to a
deciding boundary than max(5 cm, 2σ along its normal); inside the court the sideline and the
endline are checked separately), `extrapolated_landing`, `implausible_landing`, `offscreen`,
`calibration_uncertain`, `ball_far_from_toucher` (more than 1.2 m), `closer_player_exists`
(another track 0.5 m closer), `after_floor_contact`, `team_net_mismatch` (the team changed
without a net crossing, or the reverse) and `upstream_unidentified`. Locations are facts, not
verdicts: the validator rejects `grade`, `action`, `outcome`, `quality`, `point_won`, `won` and
`lost` anywhere in the file.

A **top-down SVG** (`<sN-rM>.topdown.svg`) draws every segment as a straight line (the floor
projection of a drag-free flight) from origin to destination, own team blue and opponent red,
dashed when flagged, with landing ellipses and net crossings.

On the 30 cached tune rallies of `01`, `03` and `04`, 147 of 221 segments fit; most of the 67
failures span more than 2 s, i.e. a contact Phase 1 missed. The median toucher distance is
0.3 m. These are development numbers before M4's manual checks, not an evaluation. Not yet
done: a second parabola after a bounce.

### Manual landing and net checks (M4)

Phase 2 is checked on the rallies already used to tune Phase 1, so no new detection is needed:

1. `sample-rallies --phase 2 --purpose tune --reuse <phase1 sample> [--reuse …]` copies those
   rallies unchanged (same `run_window`, so the cached detections stay valid) into
   `phase2-tune-seedreuse.json`. Only tune samples can reuse rallies, and only from the
   development matches. A `--purpose check` sample never contains a rally drawn for
   this phase or an earlier one.
2. `trajectories --sample … --strips` also writes `<sN-rM>.landing.jpg`: three frames around each
   predicted landing (±6 frames) and net crossing (±3 frames), cropped to 640×360 around the
   point. The tiles show the court lines, the zone lines (x = 3 m, x = 6 m), the net tape
   (cyan), the fitted flight (yellow) and the 2σ landing ellipse.
3. `compare-rallies --sample <phase 2 sample>` writes one row per target to
   `rally_review.csv`:
   - `c<id>_landing`: model `<code> <margin m>` (`n5`, `f6`, `nout`, `fout`, or `net`). `auto` is
     `clear` (more than 0.30 m from a boundary), `close`, `near_line` or `net`, plus
     `,flagged` when the segment needs review. A landing that is only extrapolated before the
     next contact is not listed. Verdict: `ok`, the code the reviewer sees,
     `none` (no landing there) or `?` / `invisible`.
   - `c<id>_crossing`: model `x<x m> <height above the tape>`. Verdict: `ok` or `none`.
   - `end_state`: the model's first landing (ignoring extrapolated landings before a next
     contact) as `floor_own` / `floor_opp` (by the team defending that half), `out` or `net`,
     compared with the end states the log allows (for example `@won:se` allows `net` or `out`,
     and an own `A#` allows `floor_opp` or `out`). `auto` is `consistent`, `inconsistent`,
     `no_landing`, `unverifiable` (also when the team sides are unknown) or `no_output`. Leave
     the verdict empty or `ok` to accept it, or write `invisible` / `?`.
   - `error_category`: `calibration`, `wrong_zone`, `wrong_region`, `missed_floor_contact`,
     `missed_net_crossing`, `fit_failed`, `ball_lost` or `upstream` (a Phase 1 error,
     counted separately and left out of the bars).
4. `review-summary --review rally_review.csv [--json out.json]` reports the historical M4
   landing, end-state, and crossing metrics. The automatic landing and end-state targets from
   [the M4 check](EVALUATION.md) are no longer release gates. Phase 2 still fits the paths and
   net crossings; final floor impacts are reviewed by a person in the Match Logger. Use
   `compare-landings` to measure landing suggestions on labeled development rallies before
   considering another tuning round.

### Resolve touches and export a sampled court replay (#78 M2 rework)

Resolve each cached rally to the best available whole-rally touch source (`review` from a complete
`video/<match>.touch-review.json`, else `log_aligned` from `log_align.align_rally`, else raw
`model` fallback), re-run Phase 2 on the resolved contacts, and export `<match>.court.json`:

```shell
python -m video_ai resolve-touches --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano --force
python -m video_ai trajectories --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano --resolved --no-svg
python -m video_ai export-court --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano --force
```

`resolve-touches` writes sibling `sN-rM.resolved.json` files (and `trajectories --resolved`
writes `sN-rM.resolved.trajectories.json`), leaving raw `sN-rM.contacts.json`,
`*.corrections.json`, `sN-rM.trajectories.json`, and `eval-touch-review` independent scoring
untouched. `export-court` prefers resolved files when present (`--raw` forces raw model output),
does not load a model or access video, and writes `<match>.court.json` in the match's cache
directory (`--work-dir` locates another cache, `--out` sets the output path).

- `va-court` v1 is sparse: only cached rallies in watch-eligible sets are exported. Each set
  identifies its YouTube video and has a `hz: 5` sample rate. Each rally names its source
  `rally_id`; `t0` starts at the recorded `@t:` start or earlier (up to 10 s pre-roll, never
  before the previous rally's end) when a resolved serve/touch precedes `@t:`.
- Every touch carries `source: "review" | "log_aligned" | "model"`. `review` and `log_aligned`
  touches bypass the 0.6 confidence filter and take own jersey numbers from log tokens; `model`
  touches remain the fallback. Unlinked touches fall back to the ball position from adjacent
  usable ballistic fits when available.
- The court uses metres with our team at the bottom, including after side switches. Player
  `xy_dm` entries are integer decimetres at `t0 + i / hz`; `null` and omitted trailing samples
  are gaps. Own player dots link jerseys from corroborated same-team touches.
- Ball pieces include `from_t`, `to_t` and `fit: {p0_m, v0_mps, t0, g_mps2}`. They end at
  supported evidence, not the last-segment time cap. Legacy caches without `last_inlier_t`
  omit unresolved final flights; rerun `trajectories` to recover supported portions.
  `--min-flight-confidence` can require more evidence for displayed flights.
- A human mark in `video/<match>.landings.json` takes precedence over a model landing and is
  reprojected from its raw image click. Explicit `net`, `not_visible` and `none` labels
  suppress model landings. No grades, outcomes, image pixels, or cache paths are exported.

For local watch-page preview, place the reviewed export at
`teams/<team>/<tournament>/video/<match>.court.json`, validate it with `python validate_logs.py`,
and run `python generate.py`. Open **Vista de cancha** on the match's watch page over HTTP(S).
The build publishes one compact JSON per usable set, without needing the cache or footage.
Do not commit `.court.json` until the owner signs off on the 10-rally check.

## How Phase 1 works

1. **Contacts.** One open model, RAVEL-VB-013 (see [MODELS.md](MODELS.md)), runs on 9-frame clips
   of the rally window and returns player boxes, the ball and a per-player touch score. Players
   are tracked across frames (`tracking.py`), grounded with a continuity-guarded `p90` box bottom
   (`ground_jump_ratio` stops cross-net track swaps from pulling a far-side player onto the near
   half), and touch-score peaks become contact candidates. Candidates off the court (referee,
   benches) are dropped, each score is scaled by how well the apparent ball size fits a ball at
   that player's distance, and for non-serve candidates the median ball width against the
   calibrated net-plane scale (`ball_side_at`) corrects near-net side/team mis-assignments caused
   by foreground parallax or landing/swap grounding errors, rebinding `track_id`/`pos` to the
   nearest in-play track on the corrected side (or `null` when none is within reach).
2. **Serve and sequence.** The serve is the serving team's last touch at its end line before the
   first reply. After it, the decoder keeps the best sequence that follows the rules of play:
   possessions alternate, at most three touches per side, nobody touches twice in a row, and a
   long silence ends the rally.
3. **Who touched it.** *Assisted mode* uses log facts that say nothing about the touches: the
   rally's `@t:` window, which team served, and the rotation (server and court positions). The
   rally's play tokens are never read; only `compare-rallies` uses them afterwards. The server
   comes from the rotation. Other own touches combine the formation at the serve, an identity
   carried along each player track, role priors (setter on second touches, front row on third
   touches), **base lanes** and **jersey-number reads**. Roles are the `team.json` positions with
   the set's `@role:` lines on top. Base lanes follow the team's system: once we are in base (from
   our serve, or from our second possession when we receive) the setter and opposite stand on the
   right, the middles in the middle and the outsides on the left, the rotation's front row near the
   net. A touch's court position is scored against each player's spot (`base_weight` 0.9,
   `base_lane_sigma_m` 1.0, `base_row_sigma_m` 2.5). The number reader reads crops of the number
   color on each own player box, scored only against the roster's numbers (`13` vs `11`, `2` vs
   `02`).
   When the manifest lists `shirt_names`, the band of letters above a back number is read too
   and scored only against those names, whole or in part (`VALE…`, `…AYU`). A fragment that
   fits several names (`SA` starts SARI, SAYU and SALCEDO) does not count, and letters that fit
   no listed name count against all of them. Reads of the touching player's track within
   ±1.5 s vote for the jersey.
4. **Flags.** A touch without number or name reads near it is flagged `occluded_number` and its
   identity confidence is capped at 0.55, because the formation and the carried identity alone
   were right only about a quarter of the time.

All decoder numbers are in `phase1.DEFAULT_PARAMS`; `run-rallies --param` overrides them.

## Current results (tune samples, not an evaluation)

Tune samples `phase1-tune-seed101` (10 development rallies) and `phase1-tune-seed202` (20 rallies
of 01, 03 and 04), `gpu` profile. The "gold" rows use the contacts of 4 seed-101 rallies, checked
frame by frame and corrected after the team owner's review (not yet a committed gold clip); the
other rows align our touches with the human log's 102 own touches, in order. "Before" is decoder
0.2.0; "now" (0.3.0) adds the `@role:` roles and base lanes. The Phase 1 targets are not met yet.

| Metric | Before | Now | Target (#72) |
| --- | --- | --- | --- |
| Contact precision / recall / F1 (gold) | 0.62 / 0.91 / 0.74 | same | F1 ≥ 0.80 |
| Top-1 jersey on own touches (gold) | 8/15 | 9/15 (0.60) | ≥ 0.85 |
| … without number reads | 3/15 | 5/15 | — |
| Log touches with the logged jersey | 39 | 47 | — |
| … of them not flagged for review | 20 | 19 | — |
| Log touches with another jersey (flagged) | 19 (12) | 23 (15) | ≥ 90% flagged |
| Log touches with no jersey (flagged) | 32 | 20 | — |
| Log touches missed / extra own touches | 12 / 38 | same | — |
| Rallies with the logged own-touch count | 9/30 | same | — |

The base lanes mostly name touches that stay flagged for review: net 12 fewer unnamed touches,
8 more with the logged jersey and 4 more with another. The unflagged answers barely change.
Without number reads, the logged jersey goes from 30 to 37 of 102.

With cached detections a rally takes about 2 s (decoding plus its review sheet). The whole
20-rally sample, detections and reads included, took 358 s with the `gpu` profile.

**Tried and dropped** (measured on the same 30 rallies, no gain):

- *Track-level reads.* Of the 51 log touches where we named nobody or another player, the
  touching track's reads over the whole rally named another jersey in 27 and nothing in 21; they
  named the logged player in only 3. Re-pinning a track's identity from its confident reads
  gave 38–39 matches (thresholds 0.4–0.7), no better than without it.
- *Team by shirt color.* The share of gold pixels on the torso overlaps between Nova and the
  opponents on the same side (01: a tenth of Nova's near-side tracks score below 0.004, a tenth
  of Atlas A's near-side tracks above 0.007) and is about 0 on the far side (04 set 3: Nova's
  median 0.000).
- *An "ambiguous touch" flag* when another own player is next to the ball: another own box
  within 0.6 box heights fired on 17 of 51 wrong or unnamed touches and on 20 of 38 right ones.

**Shirt names** leave the rows above unchanged. They are read correctly: on the same player
track, 79 of 87 confident name reads agree with the number reads, and 7 of the 8 disagreements
are VALENCIA on #22, whose half-hidden number read as `2`. Names only adjust confidences, e.g.
#22's attack in 03 set 2 rally 34 rises from 0.80 to 0.83. Short names (GIO, GIS) count only
when read whole, because their fragments fit other names.

The remaining identity errors are not reading errors: the touch is given to the wrong player
track (a neighbour's, e.g. #5's track for #8's dig in 03 set 2 rally 34, or the player who only
moved for the ball), or the name and number are hidden (by hair, an arm or another player) or
too small to read on the far side. The next lever is the ball path of Phase 2: the player whose
box the ball changes direction at.

## Known limits

- **Numbers are readable only on the near side, front-facing.** Far-court players (third sets
  after the side switch, Nova in 01 set 2 where Atlas A is the near team) and back-turned
  players get few or no reads. Their touches are flagged `occluded_number`. Printed names help
  only from behind and only for the listed players.
- **Post-rally pickups** (players catching or collecting the ball after the point) are the main
  source of false contacts. Neither ball height nor ball speed separates them; that needs the
  floor-contact detection of Phase 2.
- **Log timing:** a `@t:` start lags the serve by 0.5–6.5 s and its end can be up to ~8 s after
  the last contact, so run windows are padded (up to 7 s before, 2 s after).
- **Far-half calibration** is extrapolated; depths beyond the net are coarse.
- **A touch is not always on the side it looks:** a ball at a far player's hands can sit on a
  near player's head in the image (e.g. 03 set 2 rally 34 around 1003.2 s), so team and player
  for touches near the net need review.

## Development checks (per rally first)

Model output is checked by hand on random rallies before it is run on a whole set. These checks
are a development and tuning tool, not a CI job.

1. `sample-rallies --phase 1 --purpose tune` draws 10 certified rallies from the development
   matches, spread over matches, sets, outcomes, rally length and side. Drawn rallies are
   remembered per phase in `work/<dataset>/drawn_rallies.json` and not drawn again (`--no-record`
   skips that). Each rally gets a `run_window`: the `@t:` window opened up to 7 s earlier (not
   before the previous rally's end, but always at least 2 s) and closed 2 s later.
2. `run-rallies` runs only those windows and writes a contacts file and a review sheet per rally.
3. `compare-rallies` prints the human jersey order next to the model's contacts and pre-fills
   `rally_review.csv`. The reviewer watches each clip and fills `verdict`, `error_category`
   (`missed_contact`, `false_contact`, `timing`, `wrong_team`, `wrong_jersey_unflagged`,
   `wrong_jersey_flagged`, `ball_lost`) and `note`.
4. Tune and repeat with new tune samples. Then freeze the settings and run
   `--purpose check` (20 new rallies). Only those check runs are recorded, in
   [EVALUATION.md](EVALUATION.md).
5. After the check passes: one whole set, then one whole match (`weak-labels`), then the gold
   clips (`eval-contacts`) and the held-out matches.

## Tests

`python -m pytest -q` runs `video_ai/tests/` with the rest of the suite. They need only the
standard library and use synthetic fixtures (plus read-only checks of the committed Nova logs,
manifests and `split.json`); no video, model or onnxruntime is needed.

## Logger suggestions and feedback (#77)

Standard-library commands that bridge Phase 1 outputs and the Match Logger on pass-1 segmented
logs (`@t:` windows and outcomes, no play tokens):

```bash
python -m video_ai export-suggestions --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano
python -m video_ai import-feedback path/to/03_arcano.feedback.json
python -m video_ai validate-labels video_ai/labels
python -m video_ai validate-landings path/to/03_arcano.landings.json --suggestions path/to/03_arcano.suggestions.json
python -m video_ai compare-landings path/to/03_arcano.landings.json --suggestions path/to/03_arcano.suggestions.json
```

- **`export-suggestions`** reads per-rally `sN-rM.contacts.json` (merging sibling
  `*.corrections.json`), records raw `contacts_sha256` before corrections, shifts times from
  local video time to the YouTube / `@t:` base using `t_offset_s`, splits opponent contacts into
  context-only `opponent_contacts`, and writes `<match>.suggestions.json` (`kind:
  "va-suggestions"`, `schema_version: 1`). When a set has a court calibration, it also exports
  `image_size`, `fps`, `own_side`, a SHA-256 calibration fingerprint and a row-major 3x3
  image-to-court `floor_homography` (homogeneous divide by `w`). Each rally may include its
  drift-corrected homography and `landing_suggestion: {t, image_px, court_xy_m}`. A landing
  suggestion is emitted only for an unflagged final `floor_contact`; otherwise it is `null`.
  Rally homographies are rebuilt from the existing camera-drift sidecars, so export does not
  need the video or OpenCV. The camera record is tied to the `@t:` start, not the pre-rolled
  run window. Stale artifacts produce a warning and are not used; the contact suggestions and
  set calibration remain available. Suggestions outside the visible frame keep their time and
  court point but have `image_px: null`, so the logger cannot accept them as floor clicks.
  Missing calibration metadata is omitted for backward compatibility.
- **Human landing labels** are `teams/<team>/<tournament>/video/<match>.landings.json`
  (`kind: "va-landings"`, `schema_version: 1`). The logger stores the clicked `image_px` as the
  source of truth; `court_xy_m` may be null in a raw export. A `floor` label needs `t` and
  `image_px`; `net`, `not_visible` and `none` have no floor point. Rallies omitted from the file
  are unlabeled; an explicit non-floor kind never falls back to the model suggestion.
- **`validate-landings`** checks the sidecar schema, source points and reprojection against the
  matching suggestions export. **`compare-landings`** scores independently marked floor
  clicks with mean/median distance error and 0.5 m / 1.0 m tolerance rates. It counts unchanged
  accepted suggestions separately so they cannot inflate model accuracy. If calibration
  changed, the raw click is reprojected using the current homography; points with a mismatched
  source resolution or on the wrong side of the horizon are not scored.
- **`import-feedback`** validates `<match>.feedback.json` (`kind: "va-feedback"`), rejects any
  rally whose local raw `contacts_sha256` changed, writes valid sibling `*.corrections.json`
  files (including flagged `confirm` ops promoted to `source: "human"`, while rejecting
  time-only edits on flagged own contacts without a jersey), writes text-only labels to
  `video_ai/labels/<dataset>/<match>.labels.json` (`kind: "va-touch-labels"`, no names or
  media), and prints acceptance and unflagged-vs-flagged error rates.
- **`validate-labels`** checks one `.labels.json` file or every `*.labels.json` under a folder.
- **Segmentation-only rotation:** manifests accept optional `sets[].first_serving`
  (`"own"` / `"opponent"`) and `sets[].start_rotation` (`0`–`5`, an `r0` override = side-outs
  since `start_lineup` at the first recorded rally; token votes still win when serves exist).
  When a lineup is unknown or incomplete, Phase 1 widens the candidate pool to the full roster
  (`bench_prior`, default `0.1×` on-court mean weight) and flags `lineup_unknown`.

## Evaluate against human touch marks

The Match Logger's touch-marking mode exports `teams/<dataset>/video/<match>.touch-review.json`
(`kind: "va-touch-review"`, `schema_version: 1`, R15 in `validate_logs.py`): for each reviewed
rally, the time of every logged own touch (`own[i]` is the contact of `tokens[i]`), own contacts
missing from the log (`own_extra`) and rival contacts, all in the `@t:` / YouTube time base
(a local video time is `t_local = t_youtube + t_offset_s`).
`eval-touch-review` scores the Phase 1 detector against those marks. It needs only the standard
library.

```bash
python -m video_ai eval-touch-review --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano \
    --review-mode unassisted
python -m video_ai eval-touch-review --dataset nova/atlas-chapalita-cup-2026 --match 04_cuervas \
    --review path/to/04_cuervas.touch-review.json --with-corrections --json r.json --csv r.csv
```

- **Provenance and independent metrics (`--review-mode`).** Independent detector P/R/F1 is
  reported **only** when `--review-mode unassisted` is passed, the sidecar carries no prefill
  evidence (schema v1, no `prefill` / `prefill_adjusted` marks, no `contact_id`), **and** the
  predictions are raw model output (not `--with-corrections` and no scored contacts file with
  `source: "human"`, `corrections_applied`, or `deleted_contacts`). In `auto` mode (the default),
  schema v2 / prefill sidecars are classified `assisted`, and schema v1 sidecars are classified
  `unverified` — because the Match Logger emits v1 whenever zero proposals are accepted, absence
  of prefill metadata does not prove a blind review. Passing `--review-mode unassisted` on a
  sidecar with prefill evidence fails (exit 1); passing `--review-mode assisted` forces
  diagnostic mode even when a session had zero accepted proposals. Passing `--with-corrections`
  (or scoring any contacts file with human corrections) sets
  `provenance.prediction_source = "corrections_merged"`, keeps `independent.available = false`,
  withholds `metrics` / `metrics_clean`, and routes output to the non-independent `diagnostic`
  comparison even when `--review-mode unassisted` is given. In both `assisted`, `unverified`,
  and `corrections_merged` runs, `metrics` / `metrics_clean` are `null`,
  `independent.available` is `false`, and `diagnostic` / `diagnostic_clean` report only
  non-independent counts at 0.15 s broken down by mark source (`prefill`, `prefill_adjusted`,
  `manual`) with unmatched predictions labelled `unmatched_prediction` rather than
  `false_detection`. A manual mark inside an assisted rally stays `assisted_mixed` (and a
  zero-prefill rally inside an assisted session stays `assisted_manual_only`), never
  independent. Rejected proposals are not recorded in the sidecar (`rejections_recorded:
  false`) and are never inferred from absent acceptances.
- **Inputs.** The sidecar (default beside the log; `--review` overrides it) is loaded and
  validated against the log; its R15 warnings are printed and only valid rallies are used. A
  sidecar whose `match_file` is not `--match`, or whose non-null `dataset` is not `--dataset`, is
  refused (exit 1). The detector output is
  `<work>/<dataset>/<match>/rallies/<sN-rM>.contacts.json` (`--work-dir`),
  **without** corrections by default (the goal is tuning the raw model); `--with-corrections`
  merges `*.corrections.json`. A rally without a contacts file is listed as `no detector output`;
  an unreadable one, or one whose `dataset`, `match_file`, `set_index` or `rally.rally_id` is not
  that rally's, is listed under `contacts errors`. Contact times are converted to the log time
  base with the `t_offset_s` of the match manifest under `--manifests-dir` (0 when there is no
  manifest or set entry): `t_youtube = t_local - t_offset_s`. A set whose sidecar `t_offset_s`
  differs from that value is skipped with a message.
- **Buckets and scopes.** Scored rallies have `status: "complete"` and are either *clean* (no
  skipped own token) or *gap* rallies (every skip is `not_visible`). In a gap rally each skipped
  token's gap, the open interval between the previous and the next **marked own** touch
  (open-ended when there is none; identical zones from consecutive skips count once), is a
  "don't care" zone: predictions are matched first as
  usual, and only the predictions left unpaired inside a zone are `ignored` (neither matched
  nor a false detection); the skipped token is not a missed event; marks inside the zone (e.g.
  rival touches) are still scored. Own marks bound the zone because the skipped touch's
  position among the rival marks is unknown. Headline metrics (`metrics` in `--json`) use
  scope `clean+gap`; `metrics_clean` (and the `scope clean only` summary) keeps the previous
  clean-only behaviour. Complete rallies with a `log_mismatch` skip, or whose own tokens are
  all skipped (nothing marked to bound a zone), are not scored, only counted and listed
  (`complete_with_skips`, "complete with unscorable skips" in the text report); partial rallies are only listed. A scorable rally
  with neither an `@t:` timestamp nor any mark has no scoring window and is listed as
  `no_window`.
- **Window and prediction sets.** Per rally, predictions are scored inside
  `[min(@t: start, first mark) - 0.30 s, max(@t: end, last mark) + 0.30 s]`. Three prediction
  sets are reported: `all` (every contact), `court` (what the court view draws:
  `source == "human"` or `contact_confidence >= review_threshold`) and `aligned` (the contacts
  `log_align` keeps, with the team of their aligned slot; see
  [Log-guided alignment](#log-guided-alignment-align-contacts)). `aligned` uses its own `@t:`
  window, never the marks, and is not clipped to the scoring window; its jersey metric still
  reads the detector's jersey, not the token's.
- **Matching** is `evaluation.match_events` (optimal, one-to-one, order-preserving, team-agnostic)
  at each tolerance (0.05 / 0.15 / 0.30 s), as for gold clips. At 0.15 s every human contact is
  `correct` (matched, same team), `wrong_team` (matched, other team; `unknown` is broken out) or
  `missed`, and every unmatched prediction is a `false_detection`.
- **Metrics** (`all` and `court`, over all scored rallies): detection precision / recall / F1
  per tolerance; per-team `recall` (human contacts of the team matched to a prediction of the
  same team / human contacts of the team), `detection_recall` (team-agnostic: human contacts of
  the team matched to any prediction / human contacts of the team) and `precision` (predictions
  of the team matched to a human contact of the same team / predictions of the team); team accuracy over matched pairs; own jersey committed accuracy,
  top-1 accuracy and abstain rate (matched own contacts with a numbered token and an own
  prediction); timing median and p90 `|dt|`, mean signed `dt` (prediction - human, the bias)
  and the median in frames when the sidecar records `fps`; and, per rally,
  `own_count_equal_share` (predicted own count equals the marked `own` + `own_extra` count) and
  `order_alignment_correct_share` (counts equal **and** the i-th predicted own contact matched
  the i-th human own contact), i.e. how often count-only alignment would label correctly.
  `tokens` (per set, and per rally as `tok`): the share of marked own tokens (`own[i]` with a
  time) whose assigned prediction lies within 0.15 s of the mark. For `aligned` the assignment
  is the aligner's `token_index`; for `all` and `court` it is the naive count order (the i-th
  own prediction is token i, positional over every own prediction, including one the gap
  ignores), the baseline the aligner must beat. `ignored_predictions` counts the gap-zone
  predictions left out of `predictions` (totals and per-rally rows alike).
- **Outputs.** A text report on stdout; `--json` writes the full report (including `provenance`,
  `independent`, `metrics`/`metrics_clean` when `independent.available` or
  `diagnostic`/`diagnostic_clean` otherwise, per-event rows for every prediction set with
  `mark_source`, gap-zone rows with category `ignored`, and per rally `provenance`,
  `mark_sources`, `scope` and `gap_zones`, with `null` for an open end; `scope` is `null` for
  unscored rallies); `--csv` writes one row per event of the `all` set (gap-zone predictions as
  `category=ignored`, non-independent unmatched predictions as `category=unmatched_prediction`)
  with
  `rally_id,set,rally,event,team_human,team_pred,t_human,t_pred,dt,category,token,jersey_pred,mark_source`
  (`event` is `own`, `own_extra`, `rival` or `prediction`; `mark_source` is `prefill`,
  `prefill_adjusted`, `manual`, or empty for unmatched/ignored predictions). Existing
  `--json`/`--csv` files are not overwritten without `--force`, and `--json` and `--csv` must
  name different files. The exit code is 1 when the sidecar is missing, unusable or for another
  match/dataset, `--review-mode unassisted` contradicts prefill evidence, the manifest is
  invalid, an output file cannot be written, or no rally could be scored (in which case any
  partial report still prints `independent evaluation: not available`).

Example (synthetic test data, abridged):

```text
eval-touch-review demo/cup 01_alpha (raw model)
review: teams/demo/cup/video/01_alpha.touch-review.json
rallies: 6 valid; clean 4 + not_visible gaps 1 (scored 3, no detector output 2, contacts errors 0, no window 0), complete with unscorable skips 0, partial 1
scope clean+gap (gap rallies scored with "don't care" zones):
[all] 3 rallies, 11 human contacts, 11 predictions
  tol 0.05s: P 0.818  R 0.818  F1 0.818  (tp 9, fp 2, fn 2)
  tol 0.15s: P 0.909  R 0.909  F1 0.909  (tp 10, fp 1, fn 1)
  tol 0.30s: P 0.909  R 0.909  F1 0.909  (tp 10, fp 1, fn 1)
  categories @0.15s: correct 6, wrong team 4 (unknown 1), false detection 1, missed 1
  teams: own recall 0.667 (detected 1.000) precision 0.857; opponent recall 0.000 (detected 0.500) precision 0.000; team accuracy 0.600; unknown predictions 1
  own jersey (n=5): committed 1.000 top-1 1.000 abstain 0.000
  timing: median |dt| 0.010s (0.3 frames), p90 0.050s, bias 0.014s
  rallies: own count equal 0.667, order alignment correct 0.333
  own tokens (count order): 5/8 within 0.15s = 0.625
[court] ...
[aligned] 3 rallies, 11 human contacts, 8 predictions
  ...
  own tokens (log alignment): 6/8 within 0.15s = 0.750
scope clean only (rallies without skips, @0.15s):
  [all] 3 rallies, 11 human, 11 pred: P 0.909 R 0.909 F1 0.909; team accuracy 0.600; own tokens 5/8
  [court] 3 rallies, 11 human, 10 pred: P 1.000 R 0.909 F1 0.952; team accuracy 0.600; own tokens 5/8
  [aligned] 3 rallies, 11 human, 8 pred: P 1.000 R 0.727 F1 0.842; team accuracy 0.875; own tokens 6/8
per rally (@0.15s; all | court | aligned; tok = own tokens hit/marked):
  01_alpha:s1-r2         complete own 4/4 skip 0 extra 0 rival 1 | pred 5 (own 4) ok 3 team 2 fd 0 miss 0 count = order no tok 3/4 | ...
  01_alpha:s1-r4         complete own 2/3 skip 1 extra 0 rival 0 | no_detector_output
partial (not scored): 1
  01_alpha:s2-r1
```

Results of real runs go to [EVALUATION.md](EVALUATION.md) once a reviewed match exists.

## Log-guided alignment (align-contacts)

`log_align.py` (standard library only) aligns one rally's detector contacts with what the log
says happened, so a later consumer (court view, logger pre-fill, #94 F2) can label contacts by
token instead of by count.

- **Window.** Contacts outside `[@t: start - 6.0 s, @t: end + 0.3 s]` are dropped
  (`outside_window`): `@t:` timers often start late, so the first touch can be seconds earlier.
  When the first logged token is our serve, alignment looks back up to 6.4 s for that serve
  slot only; earlier candidates cannot shift later tokens. This bounded extension was checked
  against the Cuervas development review after a high-confidence serve fell 6.267 s before the
  timer start. A rally without `@t:` keeps every contact; a point stamp (no end) leaves the
  window open above, and an inverted stamp spans its smallest to largest time. A rally with
  neither tokens nor an outcome has nothing to align: every contact is dropped with reason
  `no_log`.
- **Expected sequence.** The tokens are split into possessions: a serve `S` alone and a
  block `B` alone (a block sends the ball back over, so a following dig is a new possession,
  normally with rival touches between); a new possession starts at `R`/`D` and closes after
  `A` or its third touch. Rival slots go
  around them: the rival serve first when our first token is not `S` (plus up to two more rival
  touches unless we receive it with `R`); one required plus two optional rival touches between
  our possessions (zero required after our block); at the end, by outcome: lost on our `-`
  (0 + 1 optional), other lost or `@won:re` (1 + 2), won on our `#` (0 + 2), other won (0 + 3).
  `@won:se` without tokens is exactly one rival contact.
- **Alignment.** A dynamic program over the time-ordered contacts and the expected slots: each
  contact is matched to an own token, to a rival slot, or dropped. Costs: the detector team vs
  the slot team (an `own` label becoming a rival touch costs less than the reverse, because
  near-net rival touches are often labelled own); jersey agreement with the token; dropping
  costs `0.1 + contact_confidence` (2.1 for a human-sourced contact, which also never changes
  team); an unmatched own token costs 1.0, a required rival slot 0.6; consecutive matched
  contacts closer than 0.5 s, or outside a plausible pace (same team 1.1-2.3 s, team change
  0.6-2.4 s, any pair with a block 0-2.4 s with no minimum gap: a block touches the attack
  almost at once), pay a timing cost; the pace check also applies across skipped optional
  rival slots (they are skipped in a canonical order, so leaving one out cannot hide a gap).
  A total cost can be negative (agreeing jerseys earn a bonus). No learning.
  `TEAM_COST` (own label to rival slot 0.6, the reverse 1.0) was set on Arcano dev: lowering
  the first from 0.9 to 0.6 raised aligned team accuracy from 0.836 to 0.862 there. The block
  pace is domain-based, not tuned: no second dev review exists to check it.
- **Confidence.** For each matched contact the program is re-run with that pairing forbidden
  (for a rival contact: every rival slot of the same group, so interchangeable sibling slots do
  not give a zero margin); `cost_margin` is the extra cost and `alignment_confidence = 1 - exp(-cost_margin)`.

All constants are module-level (`log_align.PARAMS`). Alignment costs were hand-set on the 03
Arcano development touch review; the serve-only window extension was checked on the 04 Cuervas
development review. These settings are not an accuracy claim and must not be tuned on held-out
matches.

```bash
python -m video_ai align-contacts --dataset nova/atlas-chapalita-cup-2026 --match 03_arcano \
    [--rally s1-r12 ...] [--work-dir ...] [--manifests-dir ...] [--no-corrections] [--force]
```

For every `<work>/<dataset>/<match>/rallies/<sN-rM>.contacts.json` (merging
`*.corrections.json` unless `--no-corrections`) it writes `<sN-rM>.aligned.json` beside it and
prints one line per rally. Existing files are kept without `--force` (exit 1); an unknown
`--rally` exits 1. Format (`kind: "va-aligned-contacts"`, `schema_version: 1`):

- `dataset`, `match_file`, `set_index`, `rally_index`, `rally_id`; `aligner` (`name`,
  `version`, `params`); `inputs` (`contacts` file name and `contacts_sha256`; `corrections`
  and its sha256, or null; the detector's `config_sha` from `contacts.json` `generator`, or
  null); `t_offset_s` (manifest); `log` (`tokens`, `outcomes`, `timestamps`);
  `window_log` (`[lo, hi]`, either may be null when open); `cost` (null for `no_log`).
- `contacts`: the kept contacts in time order, each with `t` (local video time, like
  `contacts.json`), `t_log` (`@t:` base, `t - t_offset_s`), `contact_id`, `team` (from the
  alignment), `token_index` / `token` / `jersey` (own: from the log; otherwise null),
  `possession`, `detector_team`, `detector_jersey`, `candidates`, `contact_confidence`,
  `cost_margin`, `alignment_confidence`, `detector_source` (the contact's own `source`,
  e.g. `model` or `human`) and `source: "log_align"`.
- `tokens`: one row per logged token (`token_index`, `token`, `t`, `t_log`, `contact_id`,
  `alignment_confidence`); `t` and `contact_id` are null when the token was not found.
- `dropped`: `contact_id`, `t`, `t_log`, `reason` (`outside_window`, `unaligned` or `no_log`).

## Export touch proposals (export-touch-prefill)

Run `align-contacts` first; the exporter reads the resulting `rallies/sN-rM.aligned.json`
files, not footage, raw contacts or touch reviews. It uses only Python's standard library.

```bash
python -m video_ai export-touch-prefill --dataset nova/atlas-chapalita-cup-2026 --match 04_cuervas \
    [--out ...] [--work-dir ...] [--teams-dir ...] [--split ...] [--manifests-dir ...]
```

By default it writes `<work>/<dataset>/<match>/<match>.touch-prefill.json`, git-ignored when
using `video_ai/work`. An explicit `--out` can point to an external local file, not to a teams
directory, the generated site, or repository paths outside `video_ai/work`. A successful
rerun atomically replaces a prefill for the same dataset and match, never an unrelated file.
Keep the output private; it is not a review sidecar or ground truth.

- Only matches in the development split are allowed. Held-out, excluded and unlisted
  matches are refused before reading any rallies. A custom `--split` cannot relax the
  repository split for its dataset.
- Missing alignment files and stale rallies are listed on stderr and omitted. Freshness
  checks the log's tokens, outcomes and `@t:` stamps. Other invalid inputs fail the run:
  re-align affected rallies with `align-contacts --force`. Alignments must agree on aligner
  name, version and parameters and detector `config_sha`. Offsets must agree within each
  set and with the current manifest when present; without a manifest, the offsets recorded
  by the aligner are used.
- Proposals copy `t_log`, `contact_id` and `alignment_confidence` without recalculation.
  Own contacts are indexed by token and opponent contacts become `rival` proposals.
  Drops marked `unaligned` are neutral `unassigned` hints, never proposals. The output is
  validated against the v1 contract below before writing.
- Exit `0` writes the prefill, even if some rallies were skipped. Exit `1` writes nothing
  if validation fails or there are no usable proposals or hints. Exit `2` means invalid CLI
  arguments.

## F2 touch-prefill contract (v1)

The private `va-touch-prefill` document is the handoff from aligned contacts to the future
logger importer. It is generated per match under the ignored work cache, is not committed
under `teams/`, and contains **no video, frames, or file paths**. Exporting it does not add
marks to a review or change the match log.

```json
{
  "kind": "va-touch-prefill",
  "schema_version": 1,
  "dataset": "example/team-event",
  "match_file": "01_demo",
  "generator": {"aligner": "log_align", "aligner_version": "1", "config_sha": null},
  "sets": [{
    "set_index": 1,
    "t_offset_s": 0.0,
    "rallies": [{
      "rally_index": 2,
      "tokens": ["12S+", "7E#", "9A+"],
      "own": [
        {"t": 512.34, "contact_id": 3, "confidence": 0.82},
        null,
        {"t": 515.02, "contact_id": 7, "confidence": 0.93}
      ],
      "rival": [{"t": 513.2, "contact_id": 5, "confidence": 0.66}],
      "unassigned": [{"t": 516.8, "contact_id": 9}]
    }]
  }]
}
```

`own[i]` corresponds to `tokens[i]`; `null` means no model proposal. `rival` carries matched
rival contacts, while `unassigned` carries in-window detections the aligner could not match.
Only aligned rallies are exported, so rally indexes can have gaps. Set and rally indexes must
be positive, unique and ascending. `own` length must equal `tokens` length. Proposal `t` values
are finite non-negative seconds on the log's `@t:` / YouTube time base; `t_offset_s` is copied
metadata (finite, and possibly negative) used only for the local-video mapping.
`confidence` must be finite in `[0, 1]`; `contact_id` must be an integer (not a boolean).
The validator rejects fields outside this contract so the artifact cannot carry score,
action, grade, outcome, zone, video or frame data.

The standard-library API is `analytics.validate_touch_prefill_document(document)`. It returns
a list of validation-error strings; an empty list means valid. It validates document shape,
not freshness against the current log. The importer must compare each rally's `tokens` snapshot
with the current log before showing proposals. A synthetic example is kept in
`tests/fixtures/va-touch-prefill-v1.json`.

Touch-review schema v2 extends R15 only: marks in `own`, `own_extra` and `rival` may carry
`source: "human" | "prefill" | "prefill_adjusted"` (omitted means `"human"`). Prefill sources
require an integer `contact_id`; human marks forbid it. These fields are metadata only and do
not add team, action, grade, outcome or zone labels. R15 continues to accept v1 unchanged;
the logger's export behavior is outside this contract step.

## Phase 3: action classification, grading & draft log export (#74)

`video_ai/phase3.py` (standard library only) turns Phase 1 `contacts.json` and Phase 2
`trajectories.json` (plus optional human labels from `teams/<dataset>/video/<match>.landings.json`)
into structured events, a validated draft `.txt` match log, and a `review.json` checklist.

```bash
python -m video_ai events --contacts s1-r5.contacts.json --traj s1-r5.trajectories.json --own-side near --out s1-r5.events.json
python -m video_ai events --sample video_ai/work/<dataset>/samples/phase1-tune-seed7.json
python -m video_ai validate-events s1-r5.events.json
python -m video_ai events --dataset <dataset> --match <match> --resolved
python -m video_ai export-log --dataset <dataset> --match <match> --resolved
python -m video_ai eval-log --dataset <dataset> --match <match> --resolved
python -m video_ai export-log --events s1-r5.events.json --manifest video_ai/manifests/<dataset>/<match>.json --out video_ai/work/<dataset>/<match>/
python -m video_ai export-log --sample video_ai/work/<dataset>/samples/phase1-tune-seed7.json
python -m video_ai compare-rallies --sample video_ai/work/<dataset>/samples/phase3-tune-seedreuse.json
```

- **Match mode & `--resolved` (`events`, `export-log`, `eval-log`).** Pass `--dataset` + `--match`
  to sweep all cached rallies of a match (skipping rallies without cached trajectories unless
  `--rally` is explicit or `--allow-missing-traj` is passed). Add `--resolved` to read
  `sN-rM.resolved.json` + `.resolved.trajectories.json` and write sibling
  `sN-rM.resolved.events.json`, `<match>.resolved.draft.txt`, and `<match>.resolved.review.json`
  without touching raw caches. `eval-log` aligns the draft to the canonical human log by `@t:`
  window IoU ≥ 0.5 and reports *agreement* (not accuracy): 4-class outcome confusion matrix,
  action/jersey agreement, exact & ±1 grade agreement, linearly weighted Cohen's kappa,
  flagging recall, and `analytics.py` engine deltas (team rating, attack efficiency, points).
  Held-out matches (`video_ai/split.json`) are refused unless `--allow-held-out` is passed.

- **Configurable, versioned rules (`grading_rules.v1.json`).** Thresholds for reception/defense
  target radii and arc windows, attack line uncertainty and `block_touch_out`, serve, block and
  set heuristics, rally lead/tail/dead-gap timing, `id_policy` (`min_id_confidence` → bare team
  token), `ungraded_policy` (flagged placeholder grade) and review confidence floors live in one
  JSON file. Values are initial uncalibrated defaults; tuning bumps `rules_version`.
- **Human-first landing resolution.** Explicit human labels in `*.landings.json` always take
  precedence via `video_ai.landings.landing_for_rally`. A human `net`, `not_visible` or `none`
  label never falls back to a Phase 2 model floor estimate. Without a human label, Phase 2's
  terminal landing is used only when unflagged; flagged or missing landings produce `OUT-6`
  (`ambiguous_outcome`).
- **Action state machine & grading rules.** Classifies `S`/`R`/`E`/`A`/`D`/`B` (`ACT-1..ACT-7`;
  block touches do not consume a possession touch), computes pure trajectory metrics
  (`flight_time_s`, `apex_height_m`, target distance, net distance, speed with uncertainty),
  grades passes (`REC-1..REC-4`), attacks (`AT-1..AT-5`), serves (`SRV-1..SRV-3`), blocks
  (`BLK-1..BLK-3`) and sets (`SET-1..SET-2`), and infers outcomes (`OUT-1..OUT-6`). Hard
  invariants enforce "grade the touch, not the scoreboard": `#` on the final own `A`/`S`/`B`
  requires `@won`, `@won:re` never carries `#` on the last own touch, `@won:se` has zero own
  touches, and `-` on the final own `A`/`S`/`B` requires `@lost` (no non-final `A-`/`S-`/`B-`).
- **Safe, gated export.** `export-log` imports `ACTIONS`/`GRADES` from `analytics.py`, formats
  `@t:` to 1 decimal (dropping `.0`, rounded before clamping to `>= 0` and `>= prev_end`), emits
  no comments in `.draft.txt`, refuses to write under `teams/`, `docs/` or `data/`, runs
  `validate_logs.validate_file` (failing and removing the draft on any `ERROR`), and verifies
  an exact `analytics.parse_log` round trip. `review.json` lists every flagged rally/touch with
  draft line numbers, `@t:` windows, contact ids, validator warnings and per-set scoreboard
  reconciliation hints (never auto-corrected).
- **Phase 3 comparison view.** `compare-rallies` on a `--phase 3` sample aligns human and draft
  tokens (`touch<N>_action`, `touch<N>_jersey`, `touch<N>_grade`, `extra<N>`/`missing<N>`,
  `outcome`) and writes `rally_review.csv` with the Phase 3 error categories.
