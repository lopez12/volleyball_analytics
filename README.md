# Volleyball Analytics

A volleyball analytics dashboard that reads match log files and generates static HTML reports, deployed automatically to GitHub Pages via Python + GitHub Actions.

## Features

- 📊 Parse volleyball match logs from `.txt` files
- 📈 Player and team statistics with ratings (1–10 scale)
- 🎯 Phase analysis: Side-Out and Transition efficiency
- 🏆 Break Point and Side-Out point scoring stats
- 🌙 Dark mode — follows your system preference, with a per-visitor toggle
- 🌐 Auto-deployed to GitHub Pages on every push
- 🐍 Pure Python — no JavaScript knowledge required to maintain

## Tech Stack

- **Python 3.12** (standard library only — no _runtime_ dependencies; pytest and [ruff](https://docs.astral.sh/ruff/) are dev-only test and lint/format tools)
- **HTML/CSS** for report styling
- **GitHub Actions** for automated builds and deployment

## Quick Start (local)

```bash
python generate.py
```

This discovers every dataset under `teams/`, writes static HTML to `docs/`, and opens the root selector page in your browser.

## Data Layout

The project supports **multiple teams**, each playing **multiple tournaments** (and friendly matches). Every `(team, tournament)` pair is an independent **dataset** with its own roster, database, and dashboard. The root selector prioritizes datasets explicitly marked as in progress; unmarked datasets remain reachable in its compact list.

```
teams/
└── <team_slug>/
    └── <tournament_slug>/
        ├── team.json                 # roster + team/tournament metadata
        └── matches/
            ├── 01_<opponent>.txt
            ├── 02_<opponent>.txt
            └── ...
```

- `team_slug` and `tournament_slug` are lowercase, hyphen-separated folder names (e.g. `vodkas`, `atlas-chapalita-cup-2026`).
- Tournament slugs carry a **year suffix** (e.g. `apertura-2026`) so the same competition in different years stays separate.
- Friendly matches go in a dataset whose `type` is `"friendly"` (slug `amistosos`, no year).

The generated output mirrors this layout and is **not committed**:

```
data/<team_slug>/<tournament_slug>/volleyball.db   # SQLite (generated)
data/<team_slug>/<tournament_slug>/*.csv           # CSV export (generated)
docs/<team_slug>/<tournament_slug>/...             # dataset dashboard (generated)
docs/index.html                                    # root team/tournament selector
```

### `team.json` format

```json
{
  "team": "Vodkas",
  "tournament": "Atlas Chapalita Cup",
  "type": "tournament",
  "roster": {
    "7": { "name": "Gio", "position": "OH" },
    "8": { "name": "DaniRdz", "position": "MB" }
  }
}
```

| Field        | Meaning                                                                                |
| ------------ | -------------------------------------------------------------------------------------- |
| `team`       | Display team name (shown on every page).                                               |
| `tournament` | Display competition name (use `"Amistosos"` for friendlies).                           |
| `type`       | `"tournament"` or `"friendly"`.                                                        |
| `roster`     | Maps player number → `{ "name", "position" }`. Positions: `S`, `OH`, `OPP`, `MB`, `L`. |
| `objectives` | Optional. Season goals shown as progress rings on the team/tournament page and summarized on featured landing cards. |
| `active`     | Optional boolean, default `false`. `true` marks an explicitly confirmed in-progress competition; activity is never inferred from dates or results. |

The root landing page shows the site-wide match total and build date in the hero,
without repeating match counts on individual cards. Each **En curso** card shows
Rating, Récord (recorded wins and losses, e.g. `6W - 2L`) and, when there are
valid configured season goals, a chip such as `1 de 3 objetivos cumplidos`.
A goal counts only when its current value reaches or passes the target in the
direction from baseline to target, even if its progress ring already rounds to
100%. With no valid goals, the card shows only Rating and Récord.

The latest-match scoreboard links to the report. Its header shows the title,
with Victoria/Derrota and rating when known. Below it, **Marcador por set:**
lists recorded pairs in order, team score first (e.g. `Set 1  18-25`). Each set
has its own aligned line at widths up to 600px; wider screens show spaced columns
that wrap to fit. The entire scores area is omitted if no pairs are known.
The Temporada, Jugadores and Partidos mini-tiles remain separate navigation links.
Landing-page ratings, card-header ratings and per-action Notas share one **rating pill**:
a centered number on a borderless neutral surface, with tier colors for light and
dark themes. Other datasets show rating and record on smaller hover cards
under **Otros equipos y torneos**, ordered by team with tournaments before friendlies.
With no active dataset the same cards appear under **Equipos y torneos**.
Match logging is a secondary **Herramientas** footer
chip. Hover lifts apply only on hover-capable pointers, and reduced-motion
preferences disable them. Only mark a dataset active after an explicit team/owner decision;
missing metadata remains valid and is treated as unmarked.

Players without a name fall back to `#<number>` in the reports.

### Season objectives (optional)

Add an optional `objectives` array to a dataset's `team.json` to show manually-set
season goals as progress rings at the top of that dataset's team/tournament page.
The section is omitted entirely when `objectives` is absent or empty.

```json
"objectives": [
  { "label": "Top 4 del torneo", "current": 5, "baseline": 12, "target": 4, "display": "5º" },
  { "label": "Ganar 2 derbis",   "current": 1, "target": 2 },
  { "label": "Saques ace",       "current": 87, "target": 130 }
]
```

| Field      | Meaning                                                                                     |
| ---------- | ------------------------------------------------------------------------------------------- |
| `label`    | Required. Short goal name shown under the ring.                                              |
| `current`  | Required. Current value (set by hand; no live calculation).                                  |
| `target`   | Required. Value at 100% fill (the goal).                                                     |
| `baseline` | Optional (default `0`). Value at 0% fill. Lets a **lower** number mean more progress.        |
| `display`  | Optional. Center text override (default `"current / target"`).                               |

Ring fill = `(current − baseline) / (target − baseline)`, clamped to 0–100%. The two
anchors handle both directions: counts rise from `0` toward `target` (e.g. aces `0`→`130`),
while a rank improves as the number **drops** — for a 12-team tournament, set `baseline: 12`
(last place = 0%) and `target: 4` (top 4 = 100%). Fill color is red below 50%, amber 50–99%,
and green at 100%. Malformed entries are skipped without breaking the build.

## Adding a New Team

1. Create `teams/<team_slug>/<tournament_slug>/team.json` with the roster and metadata.
2. Add match logs under `teams/<team_slug>/<tournament_slug>/matches/`.
3. Run `python generate.py` to preview, then commit and push.

## Adding a New Tournament (new season / competition)

1. Create a new dataset folder for the team: `teams/<team_slug>/<new-tournament-slug>/`.
2. Add its `team.json` (roster may differ from other tournaments) and a `matches/` folder.
3. Run `python generate.py`. The new tournament appears under the team on the root selector.

## Recording a Friendly Match

1. Use (or create) the team's `teams/<team_slug>/amistosos/` dataset with `"type": "friendly"` and `"tournament": "Amistosos"` in `team.json`.
2. Drop the match log in its `matches/` folder.
3. Run `python generate.py`. Friendlies are grouped separately under the team on the root selector and labelled **Amistosos**.

## Adding a New Match

1. Create a `.txt` file in the dataset's `matches/` folder using the naming convention below.
2. Paste the match log (see format below).
3. Run `python generate.py` to preview locally.
4. Commit and push — GitHub Actions rebuilds and publishes the site automatically.

### File naming convention

Match files live inside a dataset's `matches/` folder and are named `NN_<opponent>.txt`:

```
teams/vodkas/atlas-chapalita-cup-2026/matches/
├── 01_atlas.txt
├── 02_arcano.txt
├── 03_teletubbies.txt
└── ...
```

The two-digit prefix controls the order in which matches appear. The prefix is stripped and the team name is prepended automatically, so `01_atlas.txt` for team **Vodkas** becomes **"Vodkas vs Atlas"** in the report.

## Match Log Format

Each line is one rally. Tokens within a line are space-separated.

### Token format

```
[PlayerNumber][Action][Grade]   e.g.  7S#
[Action][Grade]                 e.g.  S#   (team action, no player number)
```

### Actions

| Code | Name                          |
| ---- | ----------------------------- |
| `A`  | Ataque (Attack)                |
| `B`  | Bloqueo (Block)                |
| `S`  | Saque (Serve)                  |
| `R`  | Recepción de Saque (Reception) |
| `D`  | Defensa (Defense)              |
| `E`  | Acomodo (Set)                  |

### Grades

| Code | Name                |
| ---- | ------------------- |
| `#`  | Perfecto (Perfect)  |
| `+`  | Positivo (Positive) |
| `!`  | Regular (Regular)   |
| `-`  | Error (Error)       |

Team ratings and player ratings use one shared grade-value table, `PLAYER_GRADE_VALUES` in `analytics.py`:

| Action | `#` | `+`  | `!`  | `-`  |
| ------ | --- | ---- | ---- | ---- |
| `S`    | 1.0 | 0.1  | −0.2 | −1.0 |
| `R`    | 0.5 | 0.25 | −0.2 | −1.0 |
| `E`    | 0.4 | 0.2  | −0.4 | −1.0 |
| `A`    | 1.0 | 0.0  | −0.2 | −1.0 |
| `D`    | 0.5 | 0.25 | 0.0  | −0.8 |
| `B`    | 1.0 | 0.2  | −0.3 | −0.8 |

`WEIGHTS` feeds only the legacy `score_sum` total; it is not used by any rating. Per-action Notas use their own fixed table (see [Per-action Nota](#per-action-nota)).

### Team rating

`calculate_rating()` uses the team's plain touch average over the shared values, with no role weights or shrinkage:

`raw = (Σ_action Σ_grade grade_count[grade][action] × PLAYER_GRADE_VALUES[action][grade]) / total`

`rating = round(clamp(RATING_CENTER + (raw − TEAM_RATING_RAW_MEAN) × TEAM_RATING_SCALE, 1.0, 10.0), 1)`

`RATING_CENTER = 7.0`, `TEAM_RATING_RAW_MEAN = 0.114` and `TEAM_RATING_SCALE = 17.6`. The team scale was fitted on 2026-11-11 data (#57) and is frozen, not recalculated per dataset. No recorded touches returns 0.0.

### Player rating (role-based)

`calculate_player_rating()` grades each player per match on a fixed 1–10 scale centered at 7.0. Grading rules do not change; only the values that turn grades into a rating do.

1. **Per-action values.** Uses the same shared `PLAYER_GRADE_VALUES` table; for example `A+` is worth 0.0 and `E#` 0.4.
2. **Role mix per set.** For each `---` set block the player touched, the role comes from an `@role:` line in that block, or is inferred from the player's set share there (`E` touches / touches): at or below 15% no setter profile, at or above 55% the full setter profile (`ROLE_ACTION_WEIGHTS['S']`), blended in between with her roster position (`S` and unknown codes fall back to `U`). `@role: n=S` forces the full setter profile; any other code forces that profile with no setter share.
3. **Match mix.** Each set's role weights count in proportion to the player's touches in that set.
4. **Shrinkage.** Each action's score is its summed grade values over the match divided by `touches + 3`, so a few touches cannot dominate.
5. **Assists.** A player set immediately followed by an attack on the same line is an assist, graded with that attack's grade; it counts for setters only (scaled by the setter share) at weight 0.30.
6. **Scale.** The weighted score maps to `7.0 + (raw − 0.066) × 11.6`, clamped to `[1.0, 10.0]`. The constants are fixed (#56), so past grades do not move when matches are added.

### Per-action Nota

The action card shows three distinct measurements; the positive-touch rate is not
attack efficiency, and neither value is the action's "Nota":

- **Positive count / percentage:** `good` counts touches graded `#` or `+`;
  the percentage is `good / attempts`. It describes the share of positive
  touches, not kills. Season trend headings label it "Toques positivos (#/+)".
- **Per-action Nota:** `calculate_action_stats()` averages the action's full
  grade distribution over one fixed grade table, `ACTION_NOTA_GRADE_VALUES`,
  identical for all six actions (`#` 1.0, `+` 0.4, `!` −0.3, `-` −1.0), adding
  `ACTION_NOTA_SHRINK = 3` neutral pseudo-attempts (value 0), except blocking
  (`B`), which uses no shrinkage because block touches are infrequent:

`avg = Σ_grade grade_count[grade][action] × ACTION_NOTA_GRADE_VALUES[grade] / (attempts + shrink)`, where `shrink = 0` for `B`, otherwise `3`.

`rating = round(clamp(ACTION_NOTA_BASE + ACTION_NOTA_SPAN × avg, 1.0, 10.0), 1)` with `ACTION_NOTA_BASE = 6.0` and `ACTION_NOTA_SPAN = 4.0`.

- **Attack efficiency:** `calculate_efficiency()` reports `(A# − A-) / A_tot`;
  this is a separate attack metric and is not `good / attempts`.

How to read the Nota:

- **Fixed anchors.** A single touch scores `#` 7.0, `+` 6.4, `!` 5.7, `-` 5.0
  except blocking; repeating one grade approaches its limit — 10.0 / 7.6 /
  4.8 / 2.0 — without exceeding it. Blocks use those anchors immediately, even
  for one touch (`B#` = 10.0, `B+` = 7.6, `B!` = 4.8, `B-` = 2.0).
  It is the same scale for team and player
  cards and for match and season aggregates, and is never re-fitted per dataset,
  position or season. The constants are frozen.
- **Shrinkage = confidence, not a volume bonus.** Few attempts are pulled toward
  6.0; more attempts of the same quality move the Nota toward that grade's
  limit. No number of `S+` can exceed the `S+` limit of 7.6
  (`1/4/6/50 × S+` → 6.4 / 6.9 / 7.1 / 7.5). Trade-off: every small sample sits
  close to 6.0, except blocking, whose Nota depends only on its grade mix.
- **Full grade mix, not the positive percentage.** `5×A+ A! A-` and
  `5×A# A! A-` share `5/7` positive, but score 6.3 and 7.5; errors weigh more
  than regular touches.
- **Not the overall rating.** Position does not affect the action Nota, and it
  is neither the player rating nor the team rating. The player rating has its
  own shrinkage (`RATING_SHRINK = 3`) and role weights; the team rating
  intentionally has no shrinkage (a match has hundreds of team touches).
- **History.** This model replaced the earlier per-action fitted centers and
  scales; rebuilding the site changes historical action Notas, but no overall
  rating or efficiency metric.

For example, in
[`07_omega.txt`](teams/nova/atlas-chapalita-cup-2026/matches/07_omega.txt):

- Player #7 has seven attacks: five `A+`, one `A!`, and one `A-`. The
  positive-touch count is `5/7` (71%) and the attack Nota is 6.3:
  `avg = (5 × 0.4 − 0.3 − 1.0) / (7 + 3) = 0.07`, `6.0 + 4.0 × 0.07 = 6.28 → 6.3`.
  Attack efficiency for the same mix is separately `(0 − 1) / 7 = −1/7`.
- Player #7 serves four `S+`: `avg = 4 × 0.4 / 7`, Nota 6.9.
- Player #12 serves six `S+`: `avg = 6 × 0.4 / 9`, Nota 7.1 — the same quality
  with more evidence ranks higher.

The card's **Resumen por Calidad y Acción** table shows the grade counts used
for the Nota. An action with no attempts keeps `None` for its percentage and Nota.
The action pills above it show, per action with attempts, the positive
count/attempts, positive percentage and Nota. At viewport widths up to 600px,
each pill fills one row: the label sits on the left, the count near the middle,
the percentage about two thirds across and the Nota’s rating pill inset from the
right edge. The numbers are centered in aligned columns, including season counts
such as `123/456`. Wider screens keep the equal-width grid, with right-aligned counts
and percentages and the rating pill centered in the last column. Each outer
action pill's theme-aware green highlight follows its embedded Nota at 8.0 or
above, and its red highlight applies below 6.0. From 6.0 up to (but not
including) 8.0, the outer action pill keeps its default neutral background,
border and text; the inner Nota rating pill remains amber. The positive-touch
percentage remains a separate measurement and does not determine the tint. All
four grades remain in the separate quality breakdown. Both the pills and the
table use **Recepción** without
an asterisk. An unmarked note at the bottom of each card page explains how
**Recepción** differs from **Defensa**; charts keep the full **Recepción de Saque** heading.

### Special lines

- `---` — set separator (resets rally context)
- `@youtube: https://youtu.be/...` — links a YouTube video to this set
- `@set: V-R` — final set score (team score first, rival second), e.g. `@set: 25-18`
- `@start: V-R` — optional score when recording begins, team first (e.g. `@start: 7-4`); before the first rally in its `---`-delimited set block.
- `@role: <num>=<POS>[, <num>=<POS> ...]` — optional per-set role override for the player rating, e.g. `@role: 2=S, 25=MB` (codes from `POSITION_LABELS`). It applies only to its `---` set block, so repeat it in each set where it applies, before the set's first rally. Without it the role is inferred from the set share in that set.
- `@date: YYYY-MM-DD` — optional match play date, e.g. `@date: 2026-05-17`; shown on match and season pages (distinct from the report build date)
- `@won` / `@lost` / `@won:re` / `@won:se` — **rally outcome** (see below)
- `@t:<start>[-<end>]` — optional per-rally **video timestamp** in seconds into that set's video, e.g. `@t:3-9` or `@t:12` (see [Video timestamps](#video-timestamps--two-pass-tagging) below)

### Rally outcome tokens (grade integrity)

A rally line may end with **one** inline outcome token that records who won the point, independent of how the touch was graded. Tokens are case-insensitive.

| Token     | Meaning                                                                                                         |
| --------- | --------------------------------------------------------------------------------------------------------------- |
| `@won`    | We scored the rally by our own play (a kill / ace / stuff block).                                               |
| `@lost`   | The opponent scored the rally.                                                                                  |
| `@won:re` | We scored, but the cause was a **rival error** — a gifted point.                                                |
| `@won:se` | We scored because the opponent **faulted their serve** — a free point we never touched (a subset of `@won:re`). |

```
2R# 25E# 7A#  @won       # real kill terminated the rally — credited to #7
2R# 25E! 7A!  @won:re    # honest execution; point from a rival error; no kill credit
@won:se                  # opponent missed their serve — free point, no touch from us
8A-           @lost      # our attack error gave them the point
20R+ 25E+ 7A+            # no token → engine falls back to the old win heuristic
```

Outcome tokens are **optional**. When present they are ground truth; when absent the engine falls back to the legacy heuristic, so old logs keep working unchanged. A line consisting **only** of an outcome token is a valid _touchless_ rally (used for the opponent serve-fault case). If several outcome tokens appear on one line, the first is used and the rest ignored.

### Grading Philosophy: execution, not outcome

Grade the **touch**, not the **scoreboard**. Ask _"how well was this ball played?"_, never _"did we win the point?"_.

- A great attack that wins → `A#`. A scared lob the opponent then shanks → `A!` (honest) plus `@won:re`. Same scoreboard, different truth.
- On a **terminal** action (`A`, `S`, `B`): `#` = the action _won the point by its own quality_ (kill / ace / stuff block); `-` = the action _lost the point_ (attack error / service fault / blocked back).
- On a **continuation** action (`R`, `E`, `D`): grades are pure execution quality (`#` flawless … `-` shanked); they are never terminal.
- A point won because the **opponent erred** is nobody's `#`. Grade your last touch honestly (`!` / `+`) and mark the rally `@won:re` (or `@won:se` for a free serve fault). Such points are credited to no player.

This keeps a `#` meaning "perfect execution" and never "we happened to win", so attack efficiency and the rating stay honest.

#### Re-grading a legacy match (incremental)

Backfilling is **incremental** — old matches keep working via the heuristic fallback and only gain outcome data as you re-grade them. To re-grade a match:

1. Find `#` grades on terminal actions (`A#`, `S#`, `B#`) that were really won on a **rival error**, and restore the honest grade (`A!` / `A+`).
2. Add the matching outcome token at the end of that rally line (`@won:re`).
3. Add `@won` / `@lost` to the remaining rallies as needed, and a standalone `@won:se` line for each opponent serve fault.

The **earned vs. gifted points** report only appears for matches that carry outcome tokens; un-graded matches show a _"sin marcadores de resultado"_ note.

### Video timestamps & two-pass tagging

Each rally line may carry an optional **video timestamp** token, `@t:<start>[-<end>]`, giving the seconds offset into that set's `@youtube` video, e.g. `@t:3-9` (a 3s→9s segment) or `@t:12` (start only). It is fully **optional and backward-compatible**: legacy logs without it parse and render exactly as before, and a malformed `@t:` is only a warning, never an error.

```
7R+ 12E# 20A#  @won  @t:14-21    # this rally spans 0:14–0:21 of the set video
@won:se  @t:33                   # touchless point, marked at 0:33
```

These timestamps power the **Match Logger's** video features. Timestamp capture and replay only work when the logger is opened over http(s) (e.g. GitHub Pages or a local `python -m http.server`) with a YouTube URL set on the set — YouTube blocks the embed from `file://`.

- **Live capture (while tagging):** with the set video playing, a rally's **start** is stamped when you enter its first touch (or press **⏱ Marcar inicio**) and its **end** when you press **✓ Enviar rally**. When the first touch is a reception, the auto-stamped start moves back by about 4 seconds to include the serve, never below 0:00 or before the previous rally's end. **⏱ Marcar inicio** starts are kept as-is. Nothing extra to do — the times land in the exported `.txt`.
- **Segmentation-only pass:** the **⏱ Marcar inicio** button toggles to **⏱ Marcar fin**, so one person can go through the match marking each rally's start/end and its result (`@won`/`@lost`) **without grading the plays**, then export that file.
- **Grading pass with skip (replay):** **importing** a `.txt` that has timestamps drops you into grading mode. The video seeks to the current rally, you type its plays, and **✓ Siguiente rally** (or Enter) saves them into that rally's timeframe and jumps the video to the next rally — skipping the dead time. Use **◀ Anterior** / **Siguiente ▶** to move around, or **▶ Reproducir rallies** to start the replay from the first rally.

This enables a two-person split: one segments (times + result), another grades the plays quickly while the video auto-advances.

On desktop (from 1024px), the logger shows all six action letters in one compact
row; hover for their full names. The tagging sidebar scrolls independently,
while **Enviar rally** and the review link stay in its footer. Scroll the
workspace into view to keep submission reachable without scrolling through the
rally history. On smaller screens the action names remain visible, the page
scrolls normally, and submission/review appear before registered rallies.
Touch targets remain at least 44px.

### Example log

```
7S# 10R! 2E+ 7A-
25R+ 2E+ 25A#   @won
8S-            @lost
@won:se
@youtube: https://youtu.be/example
---
2R# 25E+ 20A+  @won:re
```

### Validating logs (QA gate)

A validator statically checks every `teams/**/matches/*.txt` file against the grammar above and each dataset's `team.json` roster, so malformed rallies are caught **before merge** instead of being silently dropped by the parser. Run it locally at any time:

```bash
python validate_logs.py            # validate the whole repo
python validate_logs.py --strict   # promote every warning to an error
python validate_logs.py teams/nova # validate a subset (file or folder)
```

It reports two severities:

- **ERROR** (fails the check) — a token that is not `<num?><SREADB><#+!->`, a player number missing from the roster, or a malformed `@set: V-R` / `@start: V-R` line. These are genuinely broken data the engine would drop.
- **WARN** (does not fail) — an outcome token that isn't last / is duplicated, a rally with no `@won`/`@lost` in a file that otherwise uses outcome tokens, an invalid `@youtube:` URL, a malformed `@t:` video timestamp, or a line/token the parser ignores such as `(Sin registro)` or `--- SEGUNDO SET ---`.

**R10 (`@start:`):** malformed syntax is an **ERROR**. Duplicate declarations, a declaration after the block's first rally, or either starting component exceeding the matching final component are **WARN**. The validator imports the pattern from `analytics.py`; header order relative to `@set:` and `@youtube:` does not matter.

**R11 (`@role:`):** malformed syntax or an unknown position code is an **ERROR**, and a player number missing from the roster is an R2 **ERROR**. Assigning the same player twice in one block, an override for a player with no touches in that block, or a `@role:` line after the block's first rally are **WARN**. Only a bare `---` line separates sets, so in a file without one `@role:` applies to the whole match.

**R12 (`video/<match>.touches.json`):** optional per-touch timing sidecar (always **WARN**, never fails a log edit unless `--strict` is given). Checks schema, file size budget (`100 KB`, `TOUCHES_MAX_BYTES`; `.court.json` adds its own budget in M2), `set_index` / `rally_index`, exact `tokens` match against the log, finite non-decreasing times within `run_window` (or `[prev_end, rally.end + 2.0]` when omitted), warns on touches overlapping an adjacent rally window, and reports orphan `video/*.touches.json` files without a paired `matches/*.txt` log (including in directory and whole-repo scans). Missing or mismatched rallies fall back to rally-end updates. On PRs, `qa.yml` also triggers validation when only `teams/*/*/video/*.touches.json` changes.

**R14 (`video/<match>.court.json`):** optional court reconstruction. Checks the video,
rally IDs, optional pre-`@t:` `t0` (`[max(prev_end, start - 10s), start]`), player samples,
touch `source` (`review` / `log_aligned` / `model`), spoiler-free roster-checked jerseys,
and marker/flight times against the watch timeline; mismatched data is skipped, and sets over
300 KB receive a warning. A missing, invalid or orphaned sidecar never blocks normal replay.
Pass the sidecar or its dataset directory to `python validate_logs.py` to check it before
committing.

**R15 (`video/<match>.touch-review.json`):** optional human contact-time review exported by the Match Logger (`kind: "va-touch-review"`, `schema_version: 1`; always **WARN**, never fails a log edit unless `--strict` is given). It records, per set (`set_index`, `fps` or `null`, `t_offset_s`) and rally (`rally_index` in the log's source rallies, so pass-1 and replay-ineligible sets validate too), a `tokens` snapshot, a `status` (`complete` / `partial`), one positional `own[i]` mark per token (`{"t": s}`, `{"t": null, "skip": "not_visible" | "log_mismatch"}`, or pending `{"t": null}` only when `partial`), `own_extra` and `rival` `{"t": s}` mark lists (no `skip`), and an optional `note`. All `t` values are on the log's `@t:` / YouTube time base; `t_offset_s` only maps them onto a local video file as `t_local = t_youtube + t_offset_s`. Checks schema, file size budget (`200 KB`, `TOUCH_REVIEW_MAX_BYTES`), unique in-range `set_index` / `rally_index`, `tokens` equal to the log (otherwise the rally is reported **stale**), `own` length equal to the token count, finite times ≥ 0 (non-decreasing in token order for `own`, sorted for `own_extra` and `rival`) within `[start − 10 s, end + 15 s]` of a complete `@t:start-end` (else ≤ the set's last `@t:` + 60 s), and forbidden fields (`jersey`, `team`, `action`, `grade`, `outcome`, `zone`, `source`, `contact_id`). Every `own` mark must carry the `t` key (skip and pending marks use an explicit `"t": null`). Rallies with a missing `t`, time, length, order, stale or pending problem are dropped from the valid set; structurally valid `partial` rallies stay valid so a review can be resumed, while `python -m video_ai eval-touch-review` scores only `complete` clean rallies. A forbidden field, a `skip` on an `own_extra` / `rival` mark or a bad `note` only warns. Orphan `video/*.touch-review.json` files without a paired `matches/*.txt` log are reported too, and `qa.yml` triggers validation when only such a file changes.

**R15 F2 version note:** validation accepts touch-review schema v1 and v2. The forbidden
`source` / `contact_id` fields noted above remain forbidden in v1 and outside mark objects;
in v2 only, a mark in `own`, `own_extra` or `rival` may have `source: "human"`,
`"prefill"` or `"prefill_adjusted"` (omitted means `"human"`). Prefill sources require an
integer `contact_id`; a human mark must not have one. Unknown sources and human marks carrying
`contact_id` are R15 warnings only. The logger is unchanged by this contract step.

#### Match Logger touch-marking mode

In the Match Logger (`logger/index.html`), importing a `.txt`, `*.suggestions.json`, `*.touch-review.json`, or `*.touch-prefill.json` before setup keeps one pending slot per file kind (persisted on the draft, applied in order log → suggestions → touch-review → touch-prefill), pre-fills Configuración from the log/filename/`datasets.js` manifest, warns on match/dataset mismatch (keeping rejected files waiting and offering discard only for mismatched JSON sidecars), and applies matching files automatically once Configuración is saved (no second import). On the Review screen, a **Guía para marcar toques** checklist tracks log status, per-set local video files (with one picker per set), and per-set timing (`t_offset_s` / `fps`). In Analysis, **👆 Marcar toques** either launches or displays the specific disabled reason as both visible text and tooltip (missing `@t:`, missing local video for the current set, still loading, or unsupported codec via the `<video>` `error` event / zero `videoWidth`). Entering without imported suggestion timing opens an inline per-set confirmation form once per set (defaults `0 s` / `30 fps` because browsers do not expose video FPS, or the prefill's `t_offset_s` if unconfirmed; stored separately from `vaSet` so suggestion imports never overwrite manual timing, though changing the effective offset shifts existing marks on the YouTube base, warns if any fall outside their rally window, and drops unaccepted prefill proposals for that set). Entering flushes any unsaved grading edits, sets playback to `0.25×`, jumps to the first incomplete timestamped rally (or the current one if incomplete), seeks to `start − 4.0 s` paused, and auto-pauses at `end + 2.0 s` (rallies without an end are labeled `sin fin` and capped at `start + 60 s`). Controls (each available as a keyboard shortcut and a ≥ 44 px button): `J` own touch in token order, `K` rival contact, `H` own contact missing from the log, `N` skip *not visible*, button **≠ No coincide** (*log mismatch*), `Backspace` undo, `Space` play/pause, `,`/`.` ±1 frame, `Enter` mark rally complete and skip to the next timestamped rally (showing a completion notice at the end of the set), `Escape` deselect. When a `*.touch-prefill.json` (`va-touch-prefill` v1) is loaded, sets with a confirmed offset mismatch and rallies with stale `tokens` are skipped with a warning; proposals appear as dashed ghost markers on a clickable rally mini-timeline and in the chip rows (lower opacity below `0.5`, **falta marcar** for `null` own slots, neutral seek-only ticks for `unassigned` hints). `[` / `]` jump directly to the previous/next proposal paused (keeping `Tab` free for accessibility), `Y` accepts (`source: "prefill"`), `U` rejects (leaves no trace), `J`/`K` within `0.30 s` of a matching proposal adjust it (`source: "prefill_adjusted"`, keeping `contact_id`), and **Aceptar propuestas ≥ 50%** accepts high-confidence proposals on explicit click only. While a proposal is selected, both the panel and the timeline show its target (`→ <token> (propio X/N)` or `→ Rival`) and the effective timestamp before retargeting; `J` retargets it onto the current pending own token and `K` retargets it to Rival as `prefill_adjusted` (preserving `contact_id` and undoable with `Backspace`). When the playhead is more than `0.30 s` away from the selected proposal, an inline warning discloses the fallback proposal timestamp and offers **Deseleccionar (Esc)** to mark at the playhead manually. Proposals never overwrite human marks and are not exported until accepted; `Enter` asks for inline confirmation while unreviewed rival proposals remain. `#replay-next` / `#replay-prev` also skip untimestamped rallies and bypass `vaCanAdvance()` in this mode. Marks persist in IndexedDB, flag stale rallies if log tokens change (excluding them from export), sanitize/reject invalid entries on import, warn if an exported file exceeds `200 KB`, and export/import as `video/<match>.touch-review.json` — exporting `schema_version: 2` (with `source`/`contact_id`) only when at least one prefill mark exists, and keeping `schema_version: 1` byte-identical otherwise (validated by **R15**).

The _outcome-completeness_ check is intentionally advisory: legacy logs without outcome tokens still work via the heuristic fallback, so they are exempt. Use `--strict` if you want warnings to fail too.

On every pull request to `main`, or to an epic integration branch (`fix_*`, e.g. `fix_71`, which collects a multi-phase epic's PRs before it merges into `main`), `.github/workflows/qa.yml` runs two jobs in parallel:

- **`lint`** — `ruff check` (findings appear as inline PR annotations) and `ruff format --check`. See [Linting & formatting](#linting--formatting-ruff).
- **`qa`** — installs the dev-only test requirements and runs the full engine pytest suite on every PR and manual run. It then validates only the match logs **changed in that PR** (so pre-existing legacy files are left alone). If a dataset's `team.json` changed, that whole dataset folder is validated instead, so a roster edit that orphans a player number is caught. If the grammar itself changed (`analytics.py` or `validate_logs.py`), the **whole repository** is validated, since a grammar change can break any log. It then runs a **smoke build** (`python generate.py`) and checks that `docs/index.html` was written.

The exit code fails the check when any error is present. A newer push to the same PR cancels the in-flight run.

## Engine tests (pytest)

Use Python 3.12 and run these commands from the repository root:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q                         # all engine tests
python -m pytest -q tests/test_parse_log.py  # a single module
```

Pytest is pinned in `requirements-dev.txt` and is **dev-only**. Generation, deployment, and log validation still need only the Python standard library. Use `python -m pytest` so imports resolve the local engine without path changes.

The suite covers parsing and metadata alignment, player/team aggregation, roster configuration, shared-value team ratings and clamps, role-based player ratings, per-action grades, efficiency, phase sequences, explicit outcomes, legacy win inference, and earned/gifted points. Tests use synthetic inputs and temporary files, not production match logs or generated output. The existing log validator and smoke build remain separate QA checks; unit tests do not replace them.

`pytest.ini` also collects `video_ai/tests/`, the standard-library tests of the optional video package.

## Linting & formatting (ruff)

Python code is linted and formatted with [ruff](https://docs.astral.sh/ruff/), configured in `ruff.toml` (Python 3.12, line length 100, single quotes). Ruff is a **dev-only** tool — nothing in the build imports it, and CI installs it on its own.

```bash
pip install ruff          # once
ruff check .              # lint
ruff check --fix .        # lint and apply safe fixes
ruff format .             # format in place (ruff format --check . to only verify)
```

Optional extras:

```bash
pip install pre-commit && pre-commit install          # run ruff + validate_logs.py on every commit
git config blame.ignoreRevsFile .git-blame-ignore-revs # hide the one-time reformat commit from git blame
```

The ruff version is pinned in `.github/workflows/qa.yml` and `.pre-commit-config.yaml`; bump both together.

## Exporting Data to CSV

To export every dataset's match data to CSV files (readable in Excel or Google Sheets):

```bash
python export_csv.py
```

For each dataset, three files are written next to its database in `data/<team_slug>/<tournament_slug>/`:

| File                     | Contents                                      |
| ------------------------ | --------------------------------------------- |
| `matches.csv`            | One row per match — title, date, YouTube URLs |
| `team_match_stats.csv`   | Aggregated team stats for every match         |
| `player_match_stats.csv` | Per-player stats for every match              |

> **Note:** Run `python generate.py` first to make sure the databases are up to date before exporting.

## Video AI (experimental)

`video_ai/` is an optional, offline package for the automated match analysis from video epic (#71). It holds Phase 1 (#72): per-rally ball-contact detection and player (jersey) identification from the set videos, with confidences and review flags. It also includes manifest and `contacts.json` validators, human corrections, a seeded rally sampler for per-rally development checks, and evaluation tools. The computer-vision steps need the optional `requirements-video.txt`, installed in a separate virtual environment; machine profiles (`cpu-low` / `cpu` / `gpu`) let the same commands run on a stronger machine. The site build never imports the package, and it never writes to `teams/`, `data/` or `docs/`. Videos, model weights and `video_ai/work/` are git-ignored.

```bash
python -m video_ai --help
python -m video_ai sample-rallies --phase 1 --purpose tune
```

See [video_ai/README.md](video_ai/README.md) for setup, the workflow, file formats and current results.

## Project Structure

```
volleyball_analytics/
├── analytics.py                 # Parsing + calculations + load_team_config()
├── db.py                        # SQLite persistence (one DB per dataset)
├── renderer.py                  # HTML page builders
├── generate.py                  # Orchestrator: discover datasets → DB → HTML
├── export_csv.py                # Export each dataset's tables to CSV files
├── styles.css                   # Shared CSS for all generated pages
├── validate_logs.py             # Match-log format validator (PR QA gate)
├── tests/                       # Synthetic engine regression tests
├── video_ai/                    # Optional offline video analysis (experimental; see its README)
├── pytest.ini                   # pytest discovery and strict configuration
├── requirements-dev.txt         # Pinned dev-only pytest dependency
├── ruff.toml                    # ruff lint + format config (dev-only tool)
├── .pre-commit-config.yaml      # optional local hooks: ruff + validate_logs.py
├── teams/                       # COMMITTED source data
│   └── <team>/<tournament>/
│       ├── team.json            # roster + metadata
│       └── matches/NN_*.txt     # match logs (prefix controls order)
├── .github/workflows/build.yml  # GitHub Actions: build + deploy on push
├── .github/workflows/qa.yml     # GitHub Actions: ruff lint + validate logs + smoke build on PRs
├── data/                        # GENERATED databases + CSVs (not committed)
│   └── <team>/<tournament>/volleyball.db
├── docs/                        # GENERATED static site (not committed)
│   ├── index.html               # root team/tournament selector
│   └── <team>/<tournament>/...  # per-dataset dashboard
└── README.md
```

The `docs/` folder and the per-dataset `data/**/*.db` and `data/**/*.csv` files are generated automatically and are **not committed** to the repo. Only the `teams/` source tree is committed.

## Deployment to GitHub Pages

**One-time setup:**

1. Push this repository to GitHub
2. Go to **Settings → Pages → Source**
3. Select **"GitHub Actions"** (not "Deploy from a branch")
4. Your site will be live at `https://yourusername.github.io/volleyball_analytics`

After that, every `git push` to `main` triggers an automatic rebuild.

## How It Works

1. `generate.py` discovers every dataset folder under `teams/` that contains a `team.json`
2. For each dataset it parses the `matches/*.txt` logs into a dedicated `data/<team>/<tournament>/volleyball.db`
3. `parse_log()` tokenizes lines into rallies and records per-player and team stats
4. `calculate_rating()` computes the team's plain-touch raw average over `PLAYER_GRADE_VALUES`, then `round(clamp(7.0 + (raw − 0.114) × 17.6, 1.0, 10.0), 1)`. Per-action Notas use the fixed `ACTION_NOTA_GRADE_VALUES` anchors with 3 neutral pseudo-attempts, except blocking which has none (see [Per-action Nota](#per-action-nota)). Player ratings use `calculate_player_rating()` (see [Player rating](#player-rating-role-based)). `calculate_efficiency()` derives per-skill metrics: attack efficiency `(A# − A-) / A_tot`, reception positivity, serve ace/error %, set positivity, and block kills. (Attack efficiency still counts rival-error points as kills until the Phase 2 grade-integrity work lands.)
5. `calculate_phase_stats()` tracks Side-Out and Transition kill sequences
6. `calculate_point_stats()` infers Break Point / Side-Out outcomes from rally order
7. Static HTML is written to `docs/<team>/<tournament>/`, and a root `docs/index.html` selector links to every dataset

Datasets with no valid match data (e.g. a brand-new team folder) are skipped automatically. All data stays in the repository. No server, no external services.

## Dark Mode

Every generated page supports a light and a dark theme:

- **System default.** With no saved choice, the page follows your operating-system / browser color-scheme preference (`prefers-color-scheme`). Switch your OS to dark and the dashboards render dark automatically.
- **Manual toggle.** A round button (🌙 / ☀️) in the top-right corner of every page flips between light and dark without reloading.
- **Persistent.** Your choice is saved in the browser (`localStorage['va-theme']`, value `light` or `dark`) and applies across pages and reloads until you toggle again. Clearing it returns to following the system preference.

Theming is pure CSS custom properties plus a tiny inline script — no build step, no libraries, and it works both from a local `file://` open and from GitHub Pages. Colors live as tokens in `styles.css` (`:root` for light, `:root[data-theme="dark"]` and a `prefers-color-scheme` block for dark).

## Spectator replay: Ver con estadísticas

Published match reports offer **Ver con estadísticas** as the first pill in the
**Ver partido** banner, before the grouped YouTube set links, when at least one
set has a complete, unambiguous replay timeline. At widths up to 767px, the viewer
link is centered at its natural width on its own row; on wider screens the set
group moves below it when the combined links do not fit. Its visible red surface
is compact while the real link retains a 44px touch target.

The separate `<match>_watch.html` page uses the same dashboard components and
theme as the match report. At 1200px and wider it uses a video-dominant 3:2 split:
the 16:9 video and playback controls on the left, players, set statistics and
the collapsed rally list on the right. The playback column stays sticky only
on screens at least 800px tall. Smaller screens use the same reading order in
a single column. The scoreboard (team/opponent labels and live score) appears
above the video/statistics workspace, without a viewer subtitle. Current-set/rally
status remains below the video, together with the recording-start note when
applicable. Set selection, repeat/next controls and
synchronization status follow; statistics scope/reconciliation notes stay
with the statistics. Compact mobile playback controls retain their single row
unless enlarged text requires wrapping.

Choose **Destacar jugador** above the player table to keep one player's live spotlight visible while the match plays. The spotlight and compact player table show touches, points, errors, and rating. Points are direct scoring touches (aces + kills + blocks); errors are touches graded `-`. The spotlight uses four columns on desktop and a 2×2 grid on mobile, and the table fits a 375px screen without sideways scrolling. The selected player's table row moves to the top and is marked with a star. Players with no touches in the current set show zeros
and a no-touches note, without being added to the table. The spotlight’s rating pill shows `—` until the player has a rating.
The selection is saved in `localStorage` (`va-replay-player`) and persists across sets and reloads. Rally chips seek to their starts and mark the active (or latest completed) rally with an independent outline. Only completed rallies show their team point outcome: green with `+` for won, red with `-` for lost, with accessible Spanish labels and a legend. Outcomes appear at the confirmed video end boundary, and disappear again when rewinding before it. In-progress and future chips show only their number, including their accessible text. Keyboard focus stays on a chip when statistics update. These colors describe point outcomes, not touch quality or player points. The longest completed rally appears only as a set-stat value, not as a separate replay control. Set cards show direct points, kills, aces, touches with errors, attack efficiency, and the longest completed rally. For the per-action
breakdown (including blocks and reception), use **Reporte completo** below the player table; its spoiler warning notes that it contains final results.

Routine viewer notes are omitted. A nonzero recording start keeps its score
context; an unverified final score keeps the warning that there is no independent
reconciliation. Verified-set status and ordinary 0–0 scope are not repeated.

Playback starts at 0–0 unless `@start: V-R` records a late recording start: a rally's score and touches appear only when playback reaches its recorded end. Rewinding restores the corresponding earlier snapshot. The full-report backlink contains final results. This is spoiler-safe presentation, not secrecy: the embedded public JSON contains all snapshots.

When an optional `teams/<team>/<tournament>/video/<match>.touches.json` sidecar is present, matched rallies also update player and team statistics **per touch** at `t + 1.0 s` (`TOUCH_REVEAL_DELAY_S`, clamped to `[prev_rally.end, rally.end]`), using the same Python rating formulas. Score, rally outcome chips, and longest rally still change only at the rally's recorded end. Matches without a sidecar (or rallies whose tokens do not match the log) behave identically to rally-end playback.

**Vista de cancha** appears when a set has a checked court reconstruction from
[`export-court`](video_ai/README.md#export-a-sampled-court-replay-78-m2). It loads the
selected set only when opened and follows the same video clock. Your team is drawn at
the bottom, missing samples leave gaps, and touches, net crossings and landings appear
only when playback reaches them. Human-marked landings are distinguished from estimates.
The reduced-motion setting disables trails and steps between samples.
Every touch marker carries its `source` (`review` from a complete human touch review,
`log_aligned` from log-guided alignment, or `model` fallback). All sources are shown (model
markers are drawn hollow/dashed as uncertain, never hidden). Jersey labels on `review` and
`log_aligned` touches come from the log tokens without leaking action letters, grades, or
rally outcomes. A **`2D | 3D`** toggle (starting in `2D`, persisted in `localStorage`) switches
to a pure-SVG pseudo-3D perspective view labelled **Reconstrucción aproximada**: the net plane,
upright player markers, net crossings, floor shadow, vertical drop line, and 3D parabolic ball
trail appear only for trusted ballistic fits (`needs_review` segments are drawn flat on the
floor with a dashed cue). No WebGL, external libraries, or `court.json` schema changes are used.

Eligibility is strict and **per set**, not a new log-validation requirement:

- Exact `---` lines separate independent set/video clocks; empty blocks are ignored. Each set needs one supported YouTube URL with an 11-character ID.
- Every rally needs exactly one explicit outcome and one complete, finite `@t:start-end` interval with `0 ≤ start ≤ end`. Intervals must already be in chronological, non-overlapping order; equal boundaries and zero-duration events are supported. Nothing is inferred, sorted, or corrected.
- Every rally needs graded touches, except touchless `@won:se` opponent serve faults. Outcome/timestamp-only segmentation is not evidence of full grading.
- If `@set: V-R` exists, its score must equal the starting score plus all explicit outcomes. Conflicting final scores, repeated video declarations and unrecognized content exclude that set. Without a final score, the viewer explicitly disclaims independent score reconciliation. Reports explain exclusions in Spanish; mixed matches still offer their eligible sets.

### Late recording starts (`@start:`)

Place the optional initial score before the first recorded rally of its set.
It may come before or after the final-score and video headers:

```text
@set: 23-25
@start: 7-4
@youtube: https://youtu.be/abcdefghijk
7A# @won @t:10-15
```

With 16 recorded wins and 21 recorded losses, that start reconciles to 23-25. Missing `@start:` and explicit `@start: 0-0` are equivalent. Duplicate, misplaced, or over-final starts exclude that set from replay. A non-reconciling score keeps its exclusion message and, when neither count is excessive, suggests the missing wins/losses as an `@start:` hint. This is only a hint: never auto-fill an offset or use it to conceal a mid-set recording gap. Without `@set:`, a valid start is accepted but the result is not independently reconciled.

A nonzero start shows **La grabación inicia con el marcador V–R.** and changes the viewer scope to **Estadísticas registradas en la grabación**. Rewinding before the first rally ends restores the starting score. Only the scoreboard is offset: ratings, touches, points, phases, longest rally and rally numbering still describe recorded rallies only. Existing static report scores and season totals do not change.

In the Match Logger, each set offers optional **Marcador inicial** fields beside the final score, using the same nonnegative-integer V-R check and inline errors. Export puts `@start: V-R` immediately after `@set:` (or first when no final exists), but omits blank and 0-0 starts. Import and IndexedDB drafts preserve the value; old logs and drafts without it continue to work unchanged.

The Match Logger also supports optional Phase 1 **assisted review** (`#77` v1): use **Importar sugerencias** (`va-suggestions` JSON produced by `python -m video_ai export-suggestions`) after configuring the match and importing a pass-1 `.txt` log. Each matched rally displays chronological own-team chips (flagging low-confidence/occluded contacts with `⚠ Revisar` and pre-selecting the top candidate) and muted opponent context pills; clicking a chip seeks the player to `t - 1.0 s`, and inline controls let you confirm, pick a jersey, nudge/edit `t` inside `run_window`, delete with a reason, add missed touches, accept only reliable touches, or ignore suggestions for that rally. A time-only nudge on a flagged touch keeps it flagged until explicitly confirmed or reassigned. Exported `.txt` files remain byte-for-byte unchanged, while the Review screen offers separate **Exportar touches.json** (`va-touch-times`, when a complete 1:1 confirmed timeline exists) and **Exportar feedback.json** (`va-feedback`, consumed by `python -m video_ai import-feedback`) downloads.

Team cards count recorded touches, `S#` aces, `A#` kills, `B#` winning blocks and all `-` touches (**Toques con error**, not points lost). Attack efficiency is the existing `(A# − A-) / A_total`; player ratings use the role-based player rating with that set's `@role:` override. Unattributed touches affect team totals only. Undefined efficiency and no-touch player ratings display `—`. The longest *completed* rally uses the timestamp interval, with the first winning ties; this is not a measurement of exact ball-in-play time.

Season action-quality charts compare exactly two complementary groups:
**Positivas (#/+)** and **Regulares y errores (!/-)**. Their percentages add to
100% only when that action was attempted; a match with no attempts is a gap,
not a fabricated 0/100. Tooltips show each group’s percentage and count out of
attempts. Lines are straight and do not bridge missing matches. A touch changing
from `+` to `#` remains positive rather than being double-counted as a decline.
These charts are distinct from attack efficiency, Nota and overall ratings.
On touch screens, tap a point to show its values; tap it again or tap elsewhere,
scroll, cancel the touch or press Escape to dismiss. Tapping another chart moves
the selection. Desktop hover and legend toggles remain available.

The dataset hub keeps its three destinations (Equipo, Jugadores, Partidos),
objectives, MVP and latest-report row with its gradient hero, emoji tiles and
hover lift.

**Siguiente jugada** seeks to the earliest start strictly after the video's actual current time. **Repetir jugada** replays the active interval or latest completed rally during a gap. Rally chips seek to their rally starts while preserving playing/paused intent subject to YouTube restrictions; clicking a rally before first play starts playback from that rally. Selecting a set resets its statistics and cues its own video at zero. There is no automatic skipping or cross-set advancement.

Playback requires JavaScript, HTTP(S), access to the YouTube IFrame API and permission to embed the selected video. `file://`, API failures, blocked embeds and invalid payloads disable synchronized controls with an explanation and show **Abrir el video en YouTube ↗** below the status line only as a fallback when the player cannot load. This link follows the selected set and stays hidden during normal playback. The static final reports still work without JS. For local playback, run `python -m http.server` and open the generated `docs/` page through localhost, not directly from disk.

Dependency-free replay tests:

```bash
python -m unittest discover -s tests
node tests/viewer_test.js           # optional local Node, no npm dependencies
# Or use an installed Chromium browser (controller + mocked-player DOM checks):
python tests/browser_smoke.py "C:\path\to\msedge.exe"
python -m pytest -q tests/test_engine_helpers.py tests/test_hub_ui.py tests/test_replay.py tests/test_action_display.py
python validate_logs.py
# PowerShell: $env:CI = '1'; python generate.py
CI=1 python generate.py             # POSIX shells
ruff check .
ruff format --check .
```

Before merging, check real YouTube playback and seeking, native paused scrubbing, set switching, blocked embeds, keyboard controls, light/dark themes, mobile (~375px) and desktop (~1440px), and the browser console/CSP on an HTTP(S) preview. Synthetic integration fixtures cover eligible sets without changing real logs. The browser harness tests computed responsive layout (including an actual
375 CSS-pixel iframe viewport), both hubs, report-link/action-pill geometry,
theme tokens, focus, safe player-name rendering, readiness, failure states and
navigation with a **fake** YouTube IFrame API. It also attempts chart data and
touch-tooltip checks against the actual Chart.js script with Chromium touch
events enabled; it reports the Chart.js and browser versions when that library
loads and reports a blocker if the CDN is unavailable. It never loads real
YouTube media or verifies deployment response headers. A mocked IFrame run is
not chart or media verification.

## Troubleshooting

### GitHub Pages not updating?

- Go to the **Actions** tab in GitHub and check the latest workflow run for errors
- Make sure Pages source is set to **GitHub Actions**, not a branch

### A match is skipped during generation?

The script prints `Skipped (no data): filename.txt` if a file contains no valid tokens. Check the log format.

### Browser opens but styles are missing?

Make sure `styles.css` is in the repo root — `generate.py` copies it to `docs/` on each run.

## License

MIT License
