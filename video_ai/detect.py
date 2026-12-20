"""Player, ball and touch detection over a video window (optional deps: numpy, OpenCV, onnxruntime).

Runs a RAVEL-VB release (``models.json`` role ``players_ball_touch``) on consecutive clips of
``clip_length`` frames and decodes it the way the upstream reference does
(``src/inference_player_ball_openvino.py`` at the pinned revision): softmax player scores,
center-size boxes, NMS, the ball cell with the highest confidence, and the ``Touch`` channel of
``action_logits`` (log-probabilities) per player.

The result is a compact, cacheable detections document:

    {"schema_version": 1, "video": ..., "fps": 30.0, "image_size": [1280, 720],
     "model": "ravel-vb-013", "frame_step": 1, "window": [t0, t1],
     "frames": [{"f": 1234, "p": [[x1, y1, x2, y2, score, touch], ...],
                 "b": [x, y, score, width] or null}, ...]}

Pixel values are in the source video's resolution.
"""

import gzip
import json
import os
import tempfile
import time
from pathlib import Path

from video_ai.runtime import create_session, model_files, verify_model

SCHEMA_VERSION = 1
PLAYER_THRESHOLD = 0.35
BALL_THRESHOLD = 0.15
NMS_IOU = 0.5
MAX_PLAYERS = 16
# The outputs ``decode_outputs`` reads; the session computes only these.
REQUIRED_OUTPUTS = ('logits', 'boxes')
OPTIONAL_OUTPUTS = ('ball_grid', 'ball_size', 'action_logits')


def _deps():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        from video_ai.runtime import INSTALL_HINT

        raise ImportError(INSTALL_HINT) from exc
    return cv2, np


def _nms(np, boxes, scores, threshold):
    order = scores.argsort()[::-1]
    kept = []
    while order.size:
        current = int(order[0])
        kept.append(current)
        rest = order[1:]
        if not rest.size:
            break
        x1 = np.maximum(boxes[current, 0], boxes[rest, 0])
        y1 = np.maximum(boxes[current, 1], boxes[rest, 1])
        x2 = np.minimum(boxes[current, 2], boxes[rest, 2])
        y2 = np.minimum(boxes[current, 3], boxes[rest, 3])
        inter = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
        area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        iou = inter / np.maximum(area[current] + area[rest] - inter, 1e-9)
        order = rest[iou <= threshold]
    return kept


def decode_outputs(outputs, width, height, touch_channel=0):
    """Decode one clip's RAVEL-VB outputs (batch 1) into per-frame records.

    Args:
        outputs (dict[str, ndarray]): ``logits`` [1,T,Q,2], ``boxes`` [1,T,Q,4] (normalized
            cx, cy, w, h), optional ``ball_grid`` [1,T,3,h,w], ``ball_size`` [1,T,2,h,w] and
            ``action_logits`` [1,T,Q,A] (log-probabilities, last channel = no action).
        width, height (int): Source frame size in pixels.
        touch_channel (int): Index of the ``Touch`` action channel.

    Returns:
        list[dict]: Per frame ``{"p": [[x1, y1, x2, y2, score, touch], ...], "b": [...]|None}``.
    """
    _, np = _deps()
    logits = outputs['logits'][0].astype(np.float64)
    shifted = logits - logits.max(axis=-1, keepdims=True)
    probs = np.exp(shifted) / np.exp(shifted).sum(axis=-1, keepdims=True)
    actions = outputs.get('action_logits')
    frames = []
    for k in range(logits.shape[0]):
        scores = probs[k, :, 1]
        cxcywh = outputs['boxes'][0, k].astype(np.float64)
        boxes = np.stack(
            [
                cxcywh[:, 0] - cxcywh[:, 2] / 2,
                cxcywh[:, 1] - cxcywh[:, 3] / 2,
                cxcywh[:, 0] + cxcywh[:, 2] / 2,
                cxcywh[:, 1] + cxcywh[:, 3] / 2,
            ],
            axis=1,
        ).clip(0.0, 1.0)
        players = []
        selected = np.flatnonzero(scores >= PLAYER_THRESHOLD)
        if selected.size:
            keep = _nms(np, boxes[selected], scores[selected], NMS_IOU)
            chosen = sorted((selected[i] for i in keep), key=lambda q: -scores[q])[:MAX_PLAYERS]
            for q in chosen:
                touch = 0.0
                if actions is not None:
                    touch = float(np.exp(actions[0, k, q, touch_channel]))
                x1, y1, x2, y2 = boxes[q]
                players.append(
                    [
                        round(float(x1) * width, 1),
                        round(float(y1) * height, 1),
                        round(float(x2) * width, 1),
                        round(float(y2) * height, 1),
                        round(float(scores[q]), 3),
                        round(min(max(touch, 0.0), 1.0), 3),
                    ]
                )
        ball = None
        if 'ball_grid' in outputs:
            grid = outputs['ball_grid'][0, k]
            confidence = grid[0]
            flat = int(confidence.argmax())
            score = float(confidence.flat[flat])
            if score >= BALL_THRESHOLD:
                row, col = np.unravel_index(flat, confidence.shape)
                cx = (col + float(grid[1, row, col])) / confidence.shape[1]
                cy = (row + float(grid[2, row, col])) / confidence.shape[0]
                size = 0.0
                if 'ball_size' in outputs:
                    size = float(outputs['ball_size'][0, k, 0, row, col])
                ball = [
                    round(cx * width, 1),
                    round(cy * height, 1),
                    round(score, 3),
                    round(size * width, 1),
                ]
        frames.append({'p': players, 'b': ball})
    return frames


class ContactModel:
    """A RAVEL-VB release loaded on the providers of a machine profile.

    Attributes:
        providers (list[str]): The session's active providers, in onnxruntime's order.
        active_provider (str): The provider that runs the model (``providers[0]``), e.g.
            ``CPUExecutionProvider`` after a silent CUDA fallback.
        output_names (list[str]): The outputs requested per clip (only those
            ``decode_outputs`` reads).
    """

    def __init__(self, model_id, providers, threads=0, registry=None, directory=None):
        problems = verify_model(model_id, registry, directory)
        if problems:
            raise FileNotFoundError('; '.join(problems))
        files = model_files(model_id, registry, directory)
        onnx = next(p for name, p in files.items() if name.endswith('.onnx'))
        self.metadata = json.loads(onnx.with_suffix('.json').read_text(encoding='utf-8'))
        config = self.metadata['config']
        self.width = int(config['image_width'])
        self.height = int(config['image_height'])
        self.channels = int(config['input_channels'])
        self.clip_length = int(config['clip_length'])
        self.input_name = self.metadata.get('input_name', 'frames')
        available = list(self.metadata['output_names'])
        missing = [name for name in REQUIRED_OUTPUTS if name not in available]
        if missing:
            raise ValueError(f'{onnx.name}: the model has no {", ".join(missing)} output')
        used = REQUIRED_OUTPUTS + OPTIONAL_OUTPUTS
        self.output_names = [name for name in available if name in used]
        names = self.metadata.get('action_names') or []
        self.touch_channel = names.index('Touch') if 'Touch' in names else 0
        self.model_id = model_id
        self.session, self.providers = create_session(onnx, providers, threads)
        self.active_provider = self.providers[0] if self.providers else 'unknown'

    def preprocess(self, frame):
        """BGR frame -> model tensor [C, H, W] in [0, 1] (INTER_AREA when shrinking)."""
        cv2, np = _deps()
        shrinking = self.width <= frame.shape[1] and self.height <= frame.shape[0]
        resized = cv2.resize(
            frame,
            (self.width, self.height),
            interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_LINEAR,
        )
        if self.channels == 1:
            grey = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
            return grey[None].astype(np.float32) / 255.0
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        return rgb.transpose(2, 0, 1).astype(np.float32) / 255.0

    def infer(self, frames):
        """Run one clip of exactly ``clip_length`` BGR frames; returns per-frame records."""
        _, np = _deps()
        clip = np.ascontiguousarray(np.stack([self.preprocess(f) for f in frames])[None])
        result = self.session.run(self.output_names, {self.input_name: clip})
        outputs = dict(zip(self.output_names, result, strict=True))
        height, width = frames[0].shape[:2]
        return decode_outputs(outputs, width, height, self.touch_channel)


def detect_window(video_path, t0, t1, model, frame_step=1, log=None):
    """Detect players, ball and touches on every ``frame_step``-th frame of ``[t0, t1]``.

    The last clip is padded by repeating its final frame; padded results are dropped.

    Returns:
        dict: A detections document (see the module docstring).

    Raises:
        ValueError: The video cannot be opened or the window is empty.
    """
    cv2, _ = _deps()
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f'cannot open {video_path}')
    started = time.perf_counter()
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        f0 = max(0, int(round(t0 * fps)))
        f1 = int(round(t1 * fps))
        if total:
            f1 = min(f1, total - 1)
        if f1 <= f0:
            raise ValueError(f'empty window {t0:.2f}-{t1:.2f}s in {video_path}')
        cap.set(cv2.CAP_PROP_POS_FRAMES, f0)
        size = None
        records, batch, indices = [], [], []
        index = f0
        while index <= f1:
            ok, frame = cap.read()
            if not ok:
                break
            if (index - f0) % frame_step == 0:
                size = size or [int(frame.shape[1]), int(frame.shape[0])]
                batch.append(frame)
                indices.append(index)
                if len(batch) == model.clip_length:
                    records += _with_index(model.infer(batch), indices)
                    batch, indices = [], []
            index += 1
        if batch:
            real = len(batch)
            batch += [batch[-1]] * (model.clip_length - real)
            records += _with_index(model.infer(batch)[:real], indices)
    finally:
        cap.release()
    if not records:
        raise ValueError(f'no frames read from {video_path} at {t0:.2f}-{t1:.2f}s')
    if log:
        log(_speed_line(len(records), time.perf_counter() - started, model))
    return {
        'schema_version': SCHEMA_VERSION,
        'video': Path(video_path).name,
        'fps': round(float(fps), 3),
        'image_size': size,
        'model': model.model_id,
        'frame_step': frame_step,
        'window': [round(float(t0), 3), round(float(t1), 3)],
        'frames': records,
    }


def _speed_line(frames, elapsed, model):
    """The detection log line: frames, time, speed and the provider that ran the model."""
    speed = f'{frames / elapsed:.0f} fps' if elapsed > 0 else 'fps n/a'
    provider = getattr(model, 'active_provider', None) or 'unknown'
    return f'  detected {frames} frames in {elapsed:.1f}s ({speed}, provider {provider})'


def _with_index(frames, indices):
    for record, index in zip(frames, indices, strict=True):
        record['f'] = index
    return frames


def read_detections(path):
    """Read a gzip JSON detections document."""
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        return json.load(f)


def write_detections(path, doc):
    """Write a detections document as compact gzip JSON, atomically.

    The document goes to a temporary file in the target folder first and replaces ``path``
    only when complete, so an interrupted run never leaves a truncated cache behind.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as raw, gzip.open(raw, 'wt', encoding='utf-8') as f:
            json.dump(doc, f, separators=(',', ':'))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
