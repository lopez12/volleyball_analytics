"""Jersey-number reader for own-team players (optional deps: numpy, OpenCV, onnxruntime).

Phase 1 identifies who touched the ball mostly from court positions, which amateur teams
break as soon as the rally starts. Near-side players show their back number to the camera,
so this module reads it, as *evidence* for the decoder (``phase1.track_reads`` and
``phase1.jersey_votes``):

1. every ``every``-th detection frame, each player box tall enough to show a number is cropped
   to its upper back;
2. pixels close to the manifest's ``own_team.number_color`` (the color the numbers have *on
   camera*) locate the digits; the crop is tightened around them, so opponents and players
   facing the camera are mostly skipped;
3. a text-line recognizer (PP-OCRv4 English, ``models.json`` role ``text_recognition``) turns
   the crop into per-column character probabilities;
4. instead of trusting its free reading, every roster number (with a leading zero for one-digit
   numbers: ``2`` and ``02``) is scored by its CTC log-likelihood over the digit alphabet: a
   closed-set decision, which is far more robust than open OCR on blurry, stylized digits;
5. when the manifest lists the names printed on the shirts (``own_team.shirt_names``), the
   band above the number is read the same way over the letters A-Z (``name_band``,
   ``name_scores``): every listed name is scored in full and by its prefixes and suffixes
   (hair often hides one end), against an empty band and against "some other text".

The reads are cached per rally beside the detections; the decoder pools them per track around
each touch.
"""

import gzip
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

from video_ai.common import LETTERS
from video_ai.runtime import create_session, model_files, verify_model

SCHEMA_VERSION = 4
# The recognizer emits one CTC step per 8 input columns. A repeated-digit number ("11",
# "22") needs a blank between its digits, so at least 3 steps (24 px).
MIN_CROP_WIDTH = 24
JERSEY_MODEL = 'pp-ocrv4-rec-en'
DEFAULT_SETTINGS = {
    'every': 3,
    'min_box_height': 0.15,
    'hue_tolerance': 6,
    'min_saturation': 70,
    'min_value': 90,
    'min_pixels': 25,
    'input_height': 48,
    'name_min_letters': 2,
    'name_min_partial': 3,
}
_TORSO = (0.12, 0.55, 0.12, 0.88)
# The name search area: the top of the box down to 0.6 of its height, a little wider than it.
_NAME_AREA = (0.0, 0.6, -0.05, 1.05)
# Digit components: at least this share of the area's height, starting below its top part
# (a gold hair bow sits there).
_DIGIT_MIN_HEIGHT = 0.15
_DIGIT_MIN_TOP = 0.12
_NEG_INF = float('-inf')


def _deps():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        from video_ai.runtime import INSTALL_HINT

        raise ImportError(INSTALL_HINT) from exc
    return cv2, np


def hsv_target(color):
    """``'#rrggbb'`` -> OpenCV HSV ``(hue 0-179, saturation 0-255, value 0-255)``."""
    r, g, b = (int(color[k : k + 2], 16) / 255.0 for k in (1, 3, 5))
    high, low = max(r, g, b), min(r, g, b)
    delta = high - low
    if delta == 0:
        hue = 0.0
    elif high == r:
        hue = 60.0 * (((g - b) / delta) % 6)
    elif high == g:
        hue = 60.0 * ((b - r) / delta + 2)
    else:
        hue = 60.0 * ((r - g) / delta + 4)
    saturation = 0.0 if high == 0 else delta / high
    return round(hue / 2) % 180, round(saturation * 255), round(high * 255)


def color_ranges(color, settings=None):
    """OpenCV ``inRange`` bounds for number pixels of ``color``.

    Saturated colors match on hue (wrapping around red); white or grey numbers match on low
    saturation and high value.

    Returns:
        list[tuple[tuple, tuple]]: ``[(low, high), ...]`` HSV bounds.
    """
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    hue, saturation, value = hsv_target(color)
    if saturation < 60:
        return [((0, 0, max(140, value - 60)), (179, 60, 255))]
    tol = settings['hue_tolerance']
    low_s, low_v = settings['min_saturation'], settings['min_value']
    lo, hi = hue - tol, hue + tol
    if lo < 0:
        return [((0, low_s, low_v), (hi, 255, 255)), ((180 + lo, low_s, low_v), (179, 255, 255))]
    if hi > 179:
        return [((lo, low_s, low_v), (179, 255, 255)), ((0, low_s, low_v), (hi - 180, 255, 255))]
    return [((lo, low_s, low_v), (hi, 255, 255))]


def _color_mask(cv2, np, image, ranges):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = None
    for low, high in ranges:
        part = cv2.inRange(hsv, np.array(low, np.uint8), np.array(high, np.uint8))
        mask = part if mask is None else cv2.bitwise_or(mask, part)
    return mask


def number_crop(image, box, ranges, settings=None):
    """Tight BGR crop around the number on a player's upper back, or None.

    Args:
        image: BGR frame.
        box (list): ``[x1, y1, x2, y2, ...]`` player box in pixels.
        ranges (list): From ``color_ranges``.

    Returns:
        tuple | None: ``(crop upscaled 2x, digit height / box height)``; None without enough
            number pixels. Chest numbers are small (ratio about 0.1), back numbers large.
    """
    cv2, np = _deps()
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    x1, y1, x2, y2 = (int(round(v)) for v in box[:4])
    h, w = y2 - y1, x2 - x1
    top, bottom, left, right = _TORSO
    ty1, ty2 = max(0, y1 + int(top * h)), min(image.shape[0], y1 + int(bottom * h))
    tx1, tx2 = max(0, x1 + int(left * w)), min(image.shape[1], x1 + int(right * w))
    if ty2 - ty1 < 10 or tx2 - tx1 < 6:
        return None
    torso = image[ty1:ty2, tx1:tx2]
    mask = _color_mask(cv2, np, torso, ranges)
    ys, xs = np.nonzero(mask)
    if len(xs) < settings['min_pixels']:
        return None
    bx1, bx2 = (int(v) for v in np.percentile(xs, [3, 97]))
    by1, by2 = (int(v) for v in np.percentile(ys, [3, 97]))
    if by2 - by1 < 6 or bx2 - bx1 < 3:
        return None
    pad = max(3, int(0.2 * (by2 - by1)))
    crop = torso[max(0, by1 - pad) : by2 + pad + 1, max(0, bx1 - pad) : bx2 + pad + 1]
    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    return crop, (by2 - by1) / max(1, h)


def name_band(image, box, ranges, settings=None):
    """BGR crop of the name printed above a back number, scaled to the reader's height, or None.

    The name has the number's color, so the number is found as the color's connected
    components tall enough to be digits; the band spans from 0.6 of the digit height above
    them to just above them, and 0.6 of the number width further on each side.

    Returns:
        tuple | None: ``(band, digit height / box height)``; None without a visible number.
    """
    cv2, np = _deps()
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    x1, y1, x2, y2 = (int(round(v)) for v in box[:4])
    h, w = y2 - y1, x2 - x1
    top, bottom, left, right = _NAME_AREA
    ty1, ty2 = max(0, y1 + int(top * h)), min(image.shape[0], y1 + int(bottom * h))
    tx1, tx2 = max(0, x1 + int(left * w)), min(image.shape[1], x1 + int(right * w))
    if ty2 - ty1 < 10 or tx2 - tx1 < 6:
        return None
    area = image[ty1:ty2, tx1:tx2]
    count, _, stats, _ = cv2.connectedComponentsWithStats(_color_mask(cv2, np, area, ranges))
    height = area.shape[0]
    digits = [
        stats[k]
        for k in range(1, count)
        if stats[k, cv2.CC_STAT_HEIGHT] >= _DIGIT_MIN_HEIGHT * height
        and stats[k, cv2.CC_STAT_AREA] >= settings['min_pixels']
        and stats[k, cv2.CC_STAT_TOP] > _DIGIT_MIN_TOP * height
    ]
    if not digits:
        return None
    dx1 = min(int(s[cv2.CC_STAT_LEFT]) for s in digits)
    dx2 = max(int(s[cv2.CC_STAT_LEFT] + s[cv2.CC_STAT_WIDTH]) for s in digits)
    dy1 = min(int(s[cv2.CC_STAT_TOP]) for s in digits)
    dy2 = max(int(s[cv2.CC_STAT_TOP] + s[cv2.CC_STAT_HEIGHT]) for s in digits)
    dh, dw = dy2 - dy1, dx2 - dx1
    by1, by2 = max(0, dy1 - int(0.6 * dh)), max(0, dy1 - int(0.02 * dh))
    bx1, bx2 = max(0, dx1 - int(0.6 * dw)), min(area.shape[1], dx2 + int(0.6 * dw))
    if by2 - by1 < 4 or bx2 - bx1 < 8:
        return None
    band = area[by1:by2, bx1:bx2]
    scale = settings['input_height'] / band.shape[0]
    band = cv2.resize(band, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return band, dh / max(1, h)


def _logsumexp(values):
    top = max(values)
    if top == _NEG_INF:
        return _NEG_INF
    return top + math.log(sum(math.exp(v - top) for v in values))


def ctc_log_likelihood(log_probs, label):
    """log P(label | per-column log-probabilities) by the CTC forward algorithm.

    Args:
        log_probs (list[list[float]]): ``[T][C]`` log-probabilities; class 0 is the CTC blank.
        label (list[int]): Class indices of the label (no blanks).

    Returns:
        float: The log-likelihood (``-inf`` when the label cannot fit in T columns).
    """
    ext = [0]
    for k in label:
        ext += [k, 0]
    states = len(ext)
    alpha = [_NEG_INF] * states
    alpha[0] = log_probs[0][ext[0]]
    if states > 1:
        alpha[1] = log_probs[0][ext[1]]
    for row in log_probs[1:]:
        new = []
        for s in range(states):
            terms = [alpha[s]]
            if s >= 1:
                terms.append(alpha[s - 1])
            if s >= 2 and ext[s] != 0 and ext[s] != ext[s - 2]:
                terms.append(alpha[s - 2])
            new.append(_logsumexp(terms) + row[ext[s]])
        alpha = new
    return _logsumexp(alpha[-2:]) if states > 1 else alpha[0]


def roster_labels(roster):
    """Jersey -> label strings it may be printed as (``'2'`` -> ``['2', '02']``)."""
    return {j: [j] + (['0' + j] if len(j) == 1 else []) for j in roster}


def roster_scores(digit_log_probs, roster):
    """Closed-set scores: jersey -> log-likelihood of its best-fitting printed form.

    Args:
        digit_log_probs (list[list[float]]): ``[T][11]`` log-probabilities over
            ``[blank, '0', ..., '9']``.
        roster (list[str]): Jersey numbers.
    """
    out = {}
    for jersey, labels in roster_labels(roster).items():
        values = [
            ctc_log_likelihood(digit_log_probs, [int(c) + 1 for c in label]) for label in labels
        ]
        out[jersey] = _logsumexp(values)
    return out


def other_score(digit_log_probs, roster):
    """Log-probability of the best-path digit reading when it is no roster number, else None.

    It lets a crop that reads as a number outside the roster (``4``, ``37``) count as "some
    other number" instead of being forced onto the closest roster number. A partial reading
    (``1`` or ``3`` of a half-hidden ``13``) stays None: the roster scores already weigh it.
    """
    text, previous, total = [], 0, 0.0
    for row in digit_log_probs:
        k = max(range(len(row)), key=row.__getitem__)
        total += row[k]
        if k not in (0, previous):
            text.append(str(k - 1))
        previous = k
    reading = ''.join(text)
    labels = {label for labels in roster_labels(roster).values() for label in labels}
    if not reading or any(reading in label for label in labels):
        return None
    return total


def ctc_prefix_log_likelihoods(probs, label):
    """log P(label[:k] | columns) for every k = 0..len(label), in one CTC forward pass.

    After the last column, the two forward states that end prefix k (its last symbol and the
    blank after it) hold exactly that prefix's likelihood, so one pass scores every prefix;
    k = 0 is the all-blank (empty) reading. Linear space with per-column rescaling keeps it
    fast in pure Python. Suffixes are prefixes of the reversed label over reversed columns.

    Args:
        probs (list[list[float]]): ``[T][C]`` probabilities (class 0 is the blank), above 0.
        label (list[int]): Class indices of the label.

    Returns:
        list[float]: ``len(label) + 1`` log-likelihoods (``-inf`` when unreachable).
    """
    ext = [0]
    for k in label:
        ext += [k, 0]
    states = len(ext)
    skip = [s >= 2 and ext[s] != 0 and ext[s] != ext[s - 2] for s in range(states)]
    alpha = [0.0] * states
    alpha[0] = probs[0][0]
    if states > 1:
        alpha[1] = probs[0][ext[1]]
    log_scale = 0.0
    for row in probs[1:]:
        total = sum(alpha)
        if total <= 0.0:
            return [_NEG_INF] * (len(label) + 1)
        log_scale += math.log(total)
        previous = [v / total for v in alpha]
        for s in range(states):
            value = previous[s]
            if s:
                value += previous[s - 1]
                if skip[s]:
                    value += previous[s - 2]
            alpha[s] = value * row[ext[s]]

    def log_of(value):
        return math.log(value) + log_scale if value > 0.0 else _NEG_INF

    return [log_of(alpha[0])] + [
        log_of(alpha[2 * k - 1] + alpha[2 * k]) for k in range(1, len(label) + 1)
    ]


def best_path(probs, alphabet):
    """Greedy CTC reading of ``[T][C]`` probabilities and its path log-probability."""
    text, previous, total = [], 0, 0.0
    for row in probs:
        k = max(range(len(row)), key=row.__getitem__)
        total += math.log(row[k])
        if k not in (0, previous):
            text.append(alphabet[k - 1])
        previous = k
    return ''.join(text), total


def substring_distance(text, name):
    """Fewest single-letter edits that turn ``text`` into some substring of ``name``."""
    previous = [0] * (len(name) + 1)
    for i, c in enumerate(text, 1):
        current = [i] + [0] * len(name)
        for j, d in enumerate(name, 1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (c != d))
        previous = current
    return min(previous)


def name_scores(letter_probs, names, min_partial=3):
    """Closed-set scores of the printed shirt names in a name band.

    Args:
        letter_probs (list[list[float]]): ``[T][27]`` probabilities over ``[blank, 'A', ...,
            'Z']``.
        names (dict): ``jersey -> name`` in ``LETTERS`` (``common.normalize_name``).
        min_partial (int): Shortest prefix or suffix that counts as a partial reading.

    Returns:
        tuple: ``({jersey: [full, partial]}, empty)``: the log-likelihood of the whole name,
            of any of its prefixes or suffixes of ``min_partial`` letters or more (log-summed;
            the decoder adds a penalty), and of a blank band.
    """
    backward = letter_probs[::-1]
    scores, empty = {}, None
    for jersey, name in names.items():
        label = [LETTERS.index(c) + 1 for c in name]
        prefixes = ctc_prefix_log_likelihoods(letter_probs, label)
        suffixes = ctc_prefix_log_likelihoods(backward, label[::-1])
        empty = prefixes[0]
        partial = prefixes[min_partial:-1] + suffixes[min_partial:-1]
        scores[jersey] = [prefixes[-1], _logsumexp(partial) if partial else _NEG_INF]
    if empty is None:
        empty = sum(math.log(row[0]) for row in letter_probs)
    return scores, empty


def fit_crop(crop, height):
    """Scale a BGR crop to ``height`` at its own aspect ratio (the recognizer's input).

    A crop that ends up narrower than ``MIN_CROP_WIDTH`` is padded on both sides with its
    median color rather than stretched, so the digits keep their shape.
    """
    cv2, np = _deps()
    width = max(1, int(math.ceil(height * crop.shape[1] / crop.shape[0])))
    x = cv2.resize(crop, (width, height))
    if width < MIN_CROP_WIDTH:
        left = (MIN_CROP_WIDTH - width) // 2
        fill = [float(v) for v in np.median(x.reshape(-1, x.shape[2]), axis=0)]
        x = cv2.copyMakeBorder(
            x, 0, 0, left, MIN_CROP_WIDTH - width - left, cv2.BORDER_CONSTANT, value=fill
        )
    return x


class JerseyReader:
    """A CTC text recognizer restricted to digits, loaded on CPU (crops are tiny)."""

    def __init__(
        self,
        model_id=JERSEY_MODEL,
        providers=None,
        threads=0,
        registry=None,
        directory=None,
        settings=None,
    ):
        problems = verify_model(model_id, registry, directory)
        if problems:
            raise FileNotFoundError('; '.join(problems))
        files = model_files(model_id, registry, directory)
        onnx = next(p for name, p in files.items() if name.endswith('.onnx'))
        self.session, self.providers = create_session(
            onnx, providers or ['CPUExecutionProvider'], threads
        )
        meta = self.session.get_modelmeta().custom_metadata_map
        chars = meta.get('character', '').split('\n')
        if not all(str(d) in chars for d in range(10)):
            raise ValueError(f'{onnx.name}: no digit character list in the model metadata')
        self.digit_columns = [0] + [chars.index(str(d)) + 1 for d in range(10)]
        self.letter_columns = None
        if all(c in chars for c in LETTERS):
            self.letter_columns = [0] + [chars.index(c) + 1 for c in LETTERS]
        self.chars = chars
        self.input_name = self.session.get_inputs()[0].name
        self.model_id = model_id
        self.settings = {**DEFAULT_SETTINGS, **(settings or {})}

    def probabilities(self, crop):
        """BGR crop -> ``[T][C]`` softmax over the full alphabet (numpy array).

        The crop goes through ``fit_crop`` at the model's input height.
        """
        _, np = _deps()
        x = fit_crop(crop, self.settings['input_height']).astype(np.float32) / 255.0
        x = ((x - 0.5) / 0.5).transpose(2, 0, 1)[None]
        return self.session.run(None, {self.input_name: x})[0][0]

    def text(self, probs):
        """Greedy CTC reading over the full alphabet (for debugging and the digit gate)."""
        out, previous = [], 0
        for k in probs.argmax(1):
            k = int(k)
            if k not in (0, previous) and k - 1 < len(self.chars):
                out.append(self.chars[k - 1])
            previous = k
        return ''.join(out)

    def read(self, crop, roster):
        """Return ``(greedy text, {jersey: log-likelihood}, other)`` for one crop.

        ``other`` is ``other_score`` (None when the best digit reading is a roster number).
        """
        _, np = _deps()
        probs = self.probabilities(crop)
        digits = probs[:, self.digit_columns]
        digits = digits / np.maximum(digits.sum(1, keepdims=True), 1e-9)
        log_probs = np.log(np.maximum(digits, 1e-12)).tolist()
        return (
            self.text(probs),
            roster_scores(log_probs, roster),
            other_score(log_probs, roster),
        )

    def read_name(self, band, names):
        """Score the listed shirt names in a name band (``name_band``).

        Returns:
            tuple | None: ``(greedy letters, {jersey: [full, partial, distance]}, empty,
                other)``: ``name_scores`` plus the ``substring_distance`` from the greedy
                letters to each name and the greedy path's log-probability (``other``). None
                when the band shows fewer than ``name_min_letters`` letters or the model has
                no letters.
        """
        _, np = _deps()
        if self.letter_columns is None or not names:
            return None
        letters = self.probabilities(band)[:, self.letter_columns]
        letters = letters / np.maximum(letters.sum(1, keepdims=True), 1e-9)
        letters = np.maximum(letters, 1e-12).tolist()
        reading, other = best_path(letters, LETTERS)
        if len(reading) < self.settings['name_min_letters']:
            return None
        scores, empty = name_scores(letters, names, self.settings['name_min_partial'])
        for jersey, name in names.items():
            scores[jersey].append(substring_distance(reading, name))
        return reading, scores, empty, other


def detections_digest(detections):
    """Short hash of a detections document's frames (reads refer to its box indices)."""
    blob = json.dumps(detections['frames'], separators=(',', ':'), sort_keys=True)
    return hashlib.sha1(blob.encode('utf-8')).hexdigest()[:16]  # noqa: S324


def _clip(value):
    return round(max(value, -99.0), 2)


def _read_box(image, box, reader, roster, names, ranges):
    read = {}
    found = number_crop(image, box, ranges, reader.settings)
    if found is not None:
        crop, ratio = found
        text, scores, other = reader.read(crop, roster)
        read.update(
            g=text[:12],
            r=round(ratio, 3),
            s={j: _clip(v) for j, v in scores.items()},
            o=None if other is None else _clip(other),
        )
    band = name_band(image, box, ranges, reader.settings) if names else None
    named = reader.read_name(band[0], names) if band is not None else None
    if named is not None:
        letters, scores, empty, other = named
        read.update(
            ng=letters[:16],
            n={j: [_clip(full), _clip(part), dist] for j, (full, part, dist) in scores.items()},
            ne=_clip(empty),
            no=_clip(other),
        )
    return read


def read_rally(video_path, detections, reader, roster, color, log=None, names=None):
    """Read the numbers (and printed names) of every candidate player box in a rally.

    Args:
        video_path (str | Path): The set video.
        detections (dict): A ``detect.detect_window`` document.
        reader (JerseyReader): The loaded recognizer.
        roster (list[str]): Own-team jersey numbers (``team.json``).
        color (str): ``'#rrggbb'`` color of the numbers on camera.
        names (dict | None): ``jersey -> printed name`` in ``LETTERS`` (the manifest's
            ``own_team.shirt_names``, normalized); None or empty skips name reading.

    Returns:
        dict: ``{"schema_version", "model", "color", "roster", "names", "every",
            "detections", "reads": [...]}``. Each read has ``f`` (frame) and ``k`` (box index
            in that detections frame), then the number fields when a number crop was found:
            ``g`` the free reading, ``r`` the digit height / box height, ``s`` jersey ->
            log-likelihood and ``o`` the "other number" score (``other_score``); and the name
            fields when the name band shows letters: ``ng`` the greedy letters, ``n`` jersey
            -> ``[full, partial, distance]`` (``name_scores`` and the ``substring_distance``
            from ``ng`` to that name), ``ne`` the empty-band score and ``no`` the greedy path
            score.
    """
    cv2, _ = _deps()
    settings = reader.settings
    names = dict(names or {})
    ranges = color_ranges(color, settings)
    frames = detections['frames']
    wanted = {r['f']: r for n, r in enumerate(frames) if n % settings['every'] == 0}
    min_height = settings['min_box_height'] * detections['image_size'][1]
    reads = []
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f'cannot open {video_path}')
    try:
        if wanted:
            first, last = min(wanted), max(wanted)
            cap.set(cv2.CAP_PROP_POS_FRAMES, first)
            for index in range(first, last + 1):
                ok, image = cap.read()
                if not ok:
                    break
                record = wanted.get(index)
                if record is None:
                    continue
                for k, box in enumerate(record.get('p', [])):
                    if box[3] - box[1] < min_height:
                        continue
                    read = _read_box(image, box, reader, roster, names, ranges)
                    if read:
                        reads.append({'f': index, 'k': k, **read})
    finally:
        cap.release()
    if log:
        numbers = sum('s' in read for read in reads)
        named = sum('n' in read for read in reads)
        log(f'  read {numbers} number crops' + (f', {named} name bands' if names else ''))
    return {
        'schema_version': SCHEMA_VERSION,
        'model': reader.model_id,
        'color': color,
        'roster': list(roster),
        'names': names,
        'every': settings['every'],
        'detections': detections_digest(detections),
        'reads': reads,
    }


def read_reads(path):
    """Read a gzip JSON jersey-reads document."""
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        return json.load(f)


def write_reads(path, doc):
    """Write a jersey-reads document as compact gzip JSON, atomically (see ``write_detections``)."""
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
