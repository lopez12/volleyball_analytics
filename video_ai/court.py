"""Court geometry and the court <-> image homography (standard library only).

Court coordinates are meters on the floor, fixed relative to the camera, not to a team:
``x`` runs across the court, 0 = the sideline on the camera's left and 9 = the one on its
right; ``y`` runs along it, 0 = the end line nearest the camera, 9 = the center line (under
the net) and 18 = the far end line. A team on the ``far`` side therefore faces the camera.

A set's ``court_calibration`` in the manifest pairs at least four court points with their
pixel positions in that set's video; the homography is solved from them by least squares.
"""

import math

from video_ai.common import is_number

COURT_WIDTH_M = 9.0
COURT_LENGTH_M = 18.0
CENTER_Y_M = 9.0
ATTACK_LINE_FROM_NET_M = 3.0
MIN_POINTS = 4
# Women's net height (FIVB). A manifest's ``net_height_m`` overrides it.
NET_HEIGHT_M = 2.24
# The antennae stand on the outer edges of the sidelines (x = 0 and x = 9) and rise 0.80 m
# above the net tape; the ball must cross the net between them.
ANTENNA_HEIGHT_ABOVE_NET_M = 0.80

# Named floor landmarks that are usually visible from a camera behind an end line.
LANDMARKS = {
    'near_left_corner': (0.0, 0.0),
    'near_right_corner': (9.0, 0.0),
    'near_attack_left': (0.0, 6.0),
    'near_attack_right': (9.0, 6.0),
    'center_left': (0.0, 9.0),
    'center_right': (9.0, 9.0),
    'far_attack_left': (0.0, 12.0),
    'far_attack_right': (9.0, 12.0),
    'far_left_corner': (0.0, 18.0),
    'far_right_corner': (9.0, 18.0),
}

# The court lines as segments in court coordinates (for overlays).
COURT_LINES = (
    ((0.0, 0.0), (9.0, 0.0)),
    ((0.0, 18.0), (9.0, 18.0)),
    ((0.0, 0.0), (0.0, 18.0)),
    ((9.0, 0.0), (9.0, 18.0)),
    ((0.0, 9.0), (9.0, 9.0)),
    ((0.0, 6.0), (9.0, 6.0)),
    ((0.0, 12.0), (9.0, 12.0)),
)


def _solve(matrix, vector):
    """Solve ``matrix @ x = vector`` by Gaussian elimination with partial pivoting."""
    n = len(vector)
    a = [list(row) + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise ValueError('degenerate calibration points (collinear or repeated)')
        a[col], a[pivot] = a[pivot], a[col]
        for row in range(col + 1, n):
            factor = a[row][col] / a[col][col]
            for k in range(col, n + 1):
                a[row][k] -= factor * a[col][k]
    x = [0.0] * n
    for row in range(n - 1, -1, -1):
        x[row] = (a[row][n] - sum(a[row][k] * x[k] for k in range(row + 1, n))) / a[row][row]
    return x


def _normalizer(points):
    """Return a similarity (3x3) that centers points and scales their mean radius to sqrt(2)."""
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    mean = sum(math.hypot(p[0] - cx, p[1] - cy) for p in points) / len(points)
    s = math.sqrt(2) / mean if mean > 1e-12 else 1.0
    return [[s, 0.0, -s * cx], [0.0, s, -s * cy], [0.0, 0.0, 1.0]]


def _matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def invert(h):
    """Return the inverse of a 3x3 matrix.

    Raises:
        ValueError: The matrix is singular.
    """
    (a, b, c), (d, e, f), (g, i, j) = h
    det = a * (e * j - f * i) - b * (d * j - f * g) + c * (d * i - e * g)
    if not math.isfinite(det) or abs(det) < 1e-15:
        raise ValueError('singular homography')
    return [
        [(e * j - f * i) / det, (c * i - b * j) / det, (b * f - c * e) / det],
        [(f * g - d * j) / det, (a * j - c * g) / det, (c * d - a * f) / det],
        [(d * i - e * g) / det, (b * g - a * i) / det, (a * e - b * d) / det],
    ]


def _projection_weight(h, x, y):
    return h[2][0] * x + h[2][1] * y + h[2][2]


def apply(h, x, y):
    """Map a point through a homography; None when it maps to infinity."""
    u = h[0][0] * x + h[0][1] * y + h[0][2]
    v = h[1][0] * x + h[1][1] * y + h[1][2]
    w = _projection_weight(h, x, y)
    if abs(w) < 1e-12:
        return None
    return u / w, v / w


def project_visible(h, point, reference):
    """Project a point only on the same side of the horizon as the reference."""
    weight = _projection_weight(h, *point)
    front = _projection_weight(h, *reference)
    if not (math.isfinite(weight) and math.isfinite(front) and abs(front) >= 1e-12):
        return None
    if (weight > 0) != (front > 0):
        return None
    result = apply(h, *point)
    return result if result is not None and all(map(math.isfinite, result)) else None


def is_point2(value):
    """Whether a JSON value is a finite coordinate pair."""
    return isinstance(value, list) and len(value) == 2 and all(map(is_number, value))


def is_image_size(value):
    """Whether a JSON value is a positive integer width and height."""
    return (
        isinstance(value, list) and len(value) == 2 and all(type(v) is int and v > 0 for v in value)
    )


def pixel_in_image(point, image_size=None):
    """Check known pixel bounds; without a frame size only check the lower bounds."""
    return (
        is_point2(point)
        and min(point) >= 0
        and (image_size is None or all(v <= n for v, n in zip(point, image_size, strict=True)))
    )


def is_homography(value):
    """Whether a JSON value is a finite, invertible 3x3 matrix."""
    if not (
        isinstance(value, list)
        and len(value) == 3
        and all(
            isinstance(row, list) and len(row) == 3 and all(map(is_number, row)) for row in value
        )
    ):
        return False
    try:
        inverse = invert(value)
    except ValueError:
        return False
    return all(math.isfinite(v) for row in inverse for v in row)


def solve_homography(pairs):
    """Least-squares homography from ``[((x_src, y_src), (x_dst, y_dst)), ...]``.

    Points are normalized first (Hartley), then the 8 unknowns (h33 = 1) are solved from the
    normal equations.

    Raises:
        ValueError: Fewer than four pairs, or degenerate points.
    """
    if len(pairs) < MIN_POINTS:
        raise ValueError(f'need at least {MIN_POINTS} point pairs, got {len(pairs)}')
    src_n = _normalizer([p[0] for p in pairs])
    dst_n = _normalizer([p[1] for p in pairs])
    rows, rhs = [], []
    for src, dst in pairs:
        x, y = apply(src_n, *src)
        u, v = apply(dst_n, *dst)
        rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        rhs.append(u)
        rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        rhs.append(v)
    ata = [[sum(r[i] * r[j] for r in rows) for j in range(8)] for i in range(8)]
    atb = [sum(r[i] * b for r, b in zip(rows, rhs, strict=True)) for i in range(8)]
    h = _solve(ata, atb)
    normalized = [h[0:3], h[3:6], [h[6], h[7], 1.0]]
    result = _matmul(_matmul(invert(dst_n), normalized), src_n)
    scale = result[2][2]
    if abs(scale) < 1e-12:
        raise ValueError('degenerate calibration points')
    return [[value / scale for value in row] for row in result]


class Court:
    """A calibrated court view: court meters <-> image pixels for one set's video."""

    def __init__(self, calibration):
        """Build from a manifest ``court_calibration`` object.

        Raises:
            ValueError: Fewer than four points or degenerate points.
        """
        self.image_size = tuple(calibration['image_size'])
        self.points = [
            (tuple(map(float, p['court'])), tuple(map(float, p['image'])))
            for p in calibration['points']
        ]
        self.to_image = solve_homography(self.points)
        self.to_court = invert(self.to_image)

    def image_point(self, x, y):
        """Court meters -> image pixels (None at infinity)."""
        return apply(self.to_image, x, y)

    def court_point(self, u, v):
        """Image pixels -> court meters (None at infinity)."""
        return apply(self.to_court, u, v)

    def reprojection_errors(self):
        """Pixel distance between each calibration point and its projection."""
        errors = []
        for court, image in self.points:
            projected = self.image_point(*court)
            errors.append(
                math.inf if projected is None else math.dist(projected, image),
            )
        return errors

    def horizon_y(self, u=None):
        """Image row of the floor's vanishing line at column ``u`` (default: the image center).

        Points on the floor plane at or above this row are behind the horizon, so anything a
        detector puts there cannot be standing on the court. A rolled camera tilts the line,
        so a box is checked at its own column.
        """
        (a, b, c), (d, e, f), (g, h, i) = self.to_court
        if u is None:
            u = self.image_size[0] / 2.0
        # w(u, v) = g*u + h*v + i = 0 is the horizon line in the image.
        if abs(h) < 1e-12:
            return None
        return -(g * u + i) / h


def side_of(court_y):
    """'near' or 'far' half for a court ``y`` (the center line belongs to neither; 'near')."""
    return 'near' if court_y <= CENTER_Y_M else 'far'


def team_frame(x, y, side):
    """Convert court meters to a team's own frame for the half it defends.

    Returns:
        tuple[float, float]: ``(across, depth)``, where ``across`` runs from the team's left
        sideline (0) to its right (9) while facing the net, and ``depth`` is the distance
        from the team's own end line (0) toward the net (9).
    """
    if side == 'near':
        return x, y
    return COURT_WIDTH_M - x, COURT_LENGTH_M - y


def zone_of(x, y, side):
    """Return the rotation zone (1-6) of a floor point inside a team's half, else None.

    Zones follow the usual numbering seen from that team, facing the net: front row
    4-3-2 (left to right) within 3 m of the net, back row 5-6-1.
    """
    across, depth = team_frame(x, y, side)
    if not (0.0 <= across <= COURT_WIDTH_M and 0.0 <= depth <= CENTER_Y_M):
        return None
    column = min(int(across // 3.0), 2)
    if depth >= CENTER_Y_M - ATTACK_LINE_FROM_NET_M:
        return (4, 3, 2)[column]
    return (5, 6, 1)[column]


def boundary_margin(x, y):
    """Signed distance (m) from a floor point to the court's outer boundary.

    Positive inside the 9 x 18 m court (the lines belong to it, so a point on a line has
    margin 0 and is in), negative outside: the Euclidean distance to the rectangle.
    """
    dx = max(-x, x - COURT_WIDTH_M)
    dy = max(-y, y - COURT_LENGTH_M)
    if dx <= 0 and dy <= 0:
        return min(-dx, -dy)
    return -math.hypot(max(dx, 0.0), max(dy, 0.0))


def out_kind(x, y):
    """How a floor point lies outside the court: 'long', 'side', 'long_side' or None (in).

    'long' is beyond an end line, 'side' beyond a sideline, 'long_side' beyond both (a
    corner region). Lines are in.
    """
    long_ = y < 0.0 or y > COURT_LENGTH_M
    side = x < 0.0 or x > COURT_WIDTH_M
    if long_ and side:
        return 'long_side'
    if long_:
        return 'long'
    if side:
        return 'side'
    return None


def zone_margin(x, y, side):
    """Distance (m) from a point inside a team's half to its nearest zone border.

    Zone borders are the half's outer lines, the attack line and the two conventional
    3 m column borders. Returns None outside that half.
    """
    across, depth = team_frame(x, y, side)
    if not (0.0 <= across <= COURT_WIDTH_M and 0.0 <= depth <= CENTER_Y_M):
        return None
    attack = CENTER_Y_M - ATTACK_LINE_FROM_NET_M
    return min(
        across,
        COURT_WIDTH_M - across,
        depth,
        CENTER_Y_M - depth,
        abs(depth - attack),
        abs(across - 3.0),
        abs(across - 6.0),
    )


def floor_region(x, y):
    """Classify a floor point: region, out kind, half and rotation zone.

    Who defends that half (own team or opponent) is left to the caller, which knows the
    set's sides.

    Returns:
        dict: ``{'region': 'court'|'out', 'out_kind': str|None, 'side': 'near'|'far',
            'number': int|None, 'boundary_margin_m': float}``. ``side`` is the half the point
            lies on (or beyond), ``number`` the zone seen from that half's team (None when
            out). A point exactly on the center line counts as near.
    """
    kind = out_kind(x, y)
    side = side_of(y)
    return {
        'region': 'out' if kind else 'court',
        'out_kind': kind,
        'side': side,
        'number': None if kind else zone_of(x, y, side),
        'boundary_margin_m': boundary_margin(x, y),
    }


def between_antennae(x, radius=0.0):
    """Whether a ball centered at ``x`` crosses the net plane fully between the antennae.

    Args:
        x (float): Ball center across the court (m).
        radius (float): Ball radius (m); 0 checks the center only.
    """
    return radius <= x <= COURT_WIDTH_M - radius
