# Video AI – recorded checks

Only frozen `--purpose check` runs are recorded here (see "Development checks" in
[README.md](README.md)). Tune rounds are not. All verdicts are one reviewer's visual judgments
from the landing strips and video frames. The samples are small, so a single rally moves a
percentage by 5–30 points.

The one exception is the [Phase 1 touch-review baseline](#phase-1-touch-review-baseline--2026-12-development-not-a-check)
that #94 asked for. It is recorded for reference and labelled as development data.

## Phase 1 touch-review baseline – 2026-12 (development, not a check)

`03_arcano` has been used to tune the aligner and the decoder (#101, #108, #111). These numbers
are therefore a development reference for later tuning, not a measure of model accuracy. Only
the held-out matches can give that, with frozen settings.

- **Code:** `fix_71` @ `7694d67`. Phase 1 decoder 0.4.2 (`over_three_penalty` 0.25, #111),
  re-decoded from cached detections (`ravel-vb-013`). Aligner 0.3.0.
- **Ground truth:** `teams/nova/atlas-chapalita-cup-2026/video/03_arcano.touch-review.json`.
  The 24 rallies were marked by hand without prefill (v1, 156 own marks, one `not_visible` skip).
- **Run:** `eval-touch-review --match 03_arcano --review-mode unassisted`, raw model output
  without corrections, so the result is independent. 16 of the 24 rallies have detector output
  in this cache (8 in each set, including `s1-r29`). The other 8 (`s1-r2`–`r8`, `s2-r30`) were
  never run here and are not counted as misses.

Results at 0.15 s tolerance, 16 rallies, 109 human contacts:

| Scope | Predictions | P | R | F1 | Team acc. | Own tokens hit |
| --- | --- | --- | --- | --- | --- | --- |
| `all` (raw detector) | 126 | 0.587 | 0.679 | 0.630 | 0.784 | 9/52 |
| `court` (court filter) | 102 | 0.667 | 0.624 | 0.644 | 0.824 | 10/52 |
| `aligned` (log-guided) | 94 | 0.734 | 0.633 | 0.680 | 0.957 | 33/52 |

`aligned` uses the log to assign token slots. It measures the prefill proposals, not standalone
detection.

- **Timing:** median |dt| 0.050 s, p90 0.122 s, bias −0.038 s (raw detector).
- **Tolerance:** `all` F1 is 0.323 at 0.05 s and 0.754 at 0.30 s.
- **Own jersey (`all`, n = 34):** 0.607 committed, 0.500 top-1, 0.176 abstain.
- **Own-touch count equal to the log:** 5 of 16 rallies raw, 15 of 16 aligned.
- **`s1-r29`** (the 20-token rally the issue names) is the hardest: 15 of 42 contacts are
  missed and 8 have the wrong team in `all`. The aligned set hits 10 of 19 own tokens.
- **Errors at 0.15 s (`all`):** 52 false detections, 35 misses and 16 contacts given to the
  wrong team. False detections are the largest error class.

Agent B ran the same command with all 24 rallies cached on another machine. He reported `all`
F1 0.586, `court` 0.576 and `aligned` 0.622 (#111). The two runs cover different rallies, so
they should not be compared rally by rally.

## Phase 2 M4 check – 2026-12 (not met)

- **Code:** `fix_71` @ `d361efb` (Phase 2 tuning #88/#89), `trajectories.DEFAULT_PARAMS`
  unchanged. Phase 1 decoder 0.3.0, `gpu` profile.
- **Sample:** `phase2-check-seed183343.json`. 20 new rallies from the development matches
  (pool of 242): 7 from `01_atlas_a`, 6 from `03_arcano`, 7 from `04_cuervas`. No rally was
  drawn before for either phase. The held-out matches were not used.
- **Run:** `run-rallies` (133 contacts, 57 flagged), `trajectories --strips` (133 segments, 106
  flagged), `compare-rallies` (65 review rows), `review-summary`.

| Bar (#73 M4) | Result | Target |
| --- | --- | --- |
| Clear landings (> 0.30 m) in the zone the reviewer sees | 1/8 (12%): near 1/3, far 0/5 | ≥ 80% – **not met** |
| Wrong close calls flagged `near_line` | 0 wrong of 1 close | all – met |
| End state consistent with the log, visible landing | 1/4 (25%) | ≥ 90% – **not met** |
| End-state coverage (rallies with a predicted landing) | 4/11 (36%) | no bar yet |
| Net crossings that are real | 15/17 (88%) | no bar |
| Wrong landings without a review flag | 0 of 7 wrong | — |

The 65 review rows are 12 landings (10 scored: 8 clear, 1 close, 1 net; 1 `?`; 1 `upstream`),
33 crossings (17 scored, 16 `?`) and 20 end states (4 scored, 7 `no_landing`, 7 `?`, 2
`upstream`).

`fit_failed`, `ball_lost` and `upstream` below are the reviewer's `error_category` tags in
`rally_review.csv`, not `review_reasons` in `trajectories.json`.

### What went wrong

1. **Phantom landings.** 7 of the 10 reviewed landings did not happen (tagged `fit_failed` 5,
   `ball_lost` 2): the ball was still in the air, at head height or in a setter's hands, and
   the fit carried it to the floor, often 10–33 m out of court. All 7 were flagged, but for
   unrelated reasons: `extrapolated_landing` (2), `team_net_mismatch` (3, one also
   `closer_player_exists`), `closer_player_exists` (1) and low confidence only (1, 0.06). Only
   2 were extrapolated, and 106 of 133 segments are flagged, so nothing makes them stand out.
2. **"Consistent by accident."** In 7 rallies the auto end state agreed with the log only because
   it came from one of those phantom or unverified landings. Those rows are marked `?` and left
   out of the rate. Counted at face value, the end state would look far better than it is.
3. **Missed landings.** 7 rallies have no predicted landing, although the fixed camera shows the
   whole court. Occlusion by players was not checked, so coverage is a lower bound.
4. **Net crossings** are mostly real (15/17). Both misses (tagged `fit_failed`) are balls at or
   below the tape: a far-court touch under the tape, and a serve that ran along the tape with the fit
   1.2 m low. Another 16 crossings could not be settled (`?`), mostly near-vertical sets: from
   the endline camera a ball moving toward the net moves vertically in the image.
5. **Upstream.** In `04:s2-r23` and `04:s3-r21` Phase 1 found 1 contact where the rally had 10 or
   more. Phase 2 cannot recover from that.

### Log disagreements (for #76)

- `01_atlas_a` set 2 rally 27: the ball is seen landing at zone 6 on the opponent's floor, but the
  log ends `11A-` (own attack error).
- `04_cuervas` set 1 rally 19: the serve is seen landing at f1, but the log has an own serve error.

Both may be a log error or a mistake of the reviewer; they need a second look against the video.

### Next

Before Phase 2 is re-checked:
- Reject or flag a landing far outside the court, and a landing whose last ball detections are
  still well above the floor, whether or not it is marked extrapolated.
- Give that case its own `review_reasons` entry, so it stands out among the flagged segments.
- Re-check `end_slack_s` and missed contacts in Phase 1.

A new check needs 20 newly drawn rallies; this sample is spent.
