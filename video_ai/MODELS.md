# Models and third-party components

Every model or library used by the optional video pipeline is listed here before it is adopted,
with its license checked at the source. Weights are downloaded by `python -m video_ai
fetch-models` into the git-ignored `video_ai/models/` (or `$VIDEO_AI_MODELS_DIR`), checked
against the size and SHA-256 recorded in [`models.json`](models.json), and never committed. A
file that does not match is deleted and the command fails.

## Adopted models

| Id (`models.json`) | Purpose | Version | License (checked) | Source | Files |
| --- | --- | --- | --- | --- | --- |
| `ravel-vb-013` | player boxes, ball, per-player touch score (contacts) | RAVEL-VB-013-9f, commit `c3864156` | MIT (the author's license explicitly covers the ONNX weights) | [asigatchov/fast-volleyball-tracking-inference](https://github.com/asigatchov/fast-volleyball-tracking-inference) | `RAVEL-VB-013-9f.onnx` (8,651,596 B, `f67a693b…e340`), `RAVEL-VB-013-9f.json` sidecar (6,272 B, `7b97f1d3…cf52`) |
| `pp-ocrv4-rec-en` | text-line recognizer used as a closed-set jersey-number and shirt-name reader | PP-OCRv4 English mobile, RapidOCR v3.10.0 | Apache-2.0 (PaddleOCR; RapidOCR's ONNX conversion) | [RapidAI/RapidOCR](https://github.com/RapidAI/RapidOCR) `default_models.yaml`, weights from ModelScope | `en_PP-OCRv4_rec_mobile.onnx` (7,653,044 B, `e8770c96…e318`) |

Full URLs and checksums are in `models.json`; `python -m video_ai env` shows whether each file is
present and verified.

**RAVEL-VB-013.** A 9-frame, 640×360 RGB clip model (about 2 M parameters, ONNX opset 17). It is
RAVEL-VB-012 plus a touch head. It was picked because the touch score gives "who touched the
ball" directly; the ball-only VballNet models from the same repository would need a separate
person detector and a contact heuristic. Runs at about 118 fps with DirectML on the development
laptop's NVIDIA T1200 (per-provider measurements in the [README](README.md#machine-profiles)).
**Provenance note:** the upstream README describes the network's encoder as "yolo26n"
(the sidecar has `"yolo_cfg": "yolo26n.yaml"`). This pipeline runs only the ONNX file with
onnxruntime; no Ultralytics code is installed or imported, and the upstream inference project
does not depend on it. The training code is not published, so it cannot be checked whether the
encoder started from Ultralytics' AGPL-3.0 weights. The weights are used offline and are not
redistributed. Before redistributing the weights or offering the analysis as a service, the
project owner should decide whether to keep this model or replace it. **Owner decision:** keep
RAVEL-VB-013 as is for private, offline analysis; revisit before any redistribution or service.

**PP-OCRv4 English recognizer.** CTC text recognizer; the character list is in the ONNX metadata.
Only crops of the own team's number color are read, and each read is scored against the roster
numbers only (`jersey.py`), not decoded as free text. v4 was chosen over v5, which confused
`02` with `08` on our footage. The same model reads the band of letters above a back number,
using only its A–Z outputs, and scores it against the manifest's `shirt_names` only.

## Evaluated, not adopted

| Component | Why not |
| --- | --- |
| RAVEL-VB-012 (same repository, MIT) | the same network without the touch head |
| VballNet V4c / FastV1 (same repository, MIT) | ball only. These are candidates for Phase 2 ball trajectories. |
| PP-OCRv5 recognizer | confused `02` and `08` on Nova's gold numbers |

## Selection rules (from #71/#72)

- Permissive licenses only (Apache-2.0, MIT, BSD). AGPL/GPL components (for example the
  Ultralytics YOLO packages) are not used.
- Each model is a `models.json` entry, and each machine profile in `profiles.json` names the
  models it uses (`contact_model`, `jersey_model`). A model can therefore be swapped or added for
  a stronger machine without code changes, as long as it has the same role and outputs.
- Small fine-tuning on labelled frames is allowed when a baseline is inadequate; record the data,
  the recipe and the resulting checksum here.
