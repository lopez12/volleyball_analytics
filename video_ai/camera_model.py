"""Pinhole camera recovered from a set's floor calibration (standard library only).

The court calibration (``court.Court``) is a homography between the floor and the image. It
is exact for points on the floor, but an airborne ball projected through it lands in the
wrong place. A pinhole camera with a known focal length turns the same homography into a
3D camera (rotation + position), so a point at any height can be projected into the image
and a pixel can be turned into a ray.

Assumptions: square pixels, no skew, the principal point at the image center and no lens
distortion. A four-point calibration fits the floor exactly, which leaves the focal length
poorly determined by the orthogonality of the rotation; the equal-norm constraint (both
floor axes have the same scale) is far steadier, so ``estimate_focal`` uses that, and a
match pins one ``focal_px`` for all its sets (same camera and zoom).

Court frame (meters, as in ``court.py``): ``x`` across (0 = the camera's left sideline),
``y`` along (0 = near end line, 9 = net, 18 = far end line), ``z`` up from the floor.
"""

import math

from video_ai.court import Court, _solve

MIN_FOCAL_PX = 100.0
MAX_FOCAL_PX = 20000.0
FOCAL_SPREAD_WARN = 0.05
FIT_ITERATIONS = 50
COURT_CENTER = (4.5, 9.0)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a):
    return math.sqrt(_dot(a, a))


def _scale(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _unit(a):
    n = _norm(a)
    if n < 1e-12:
        raise ValueError('degenerate vector')
    return _scale(a, 1.0 / n)


def _check_focal(focal_px):
    """Return ``focal_px`` as a float; ValueError unless it is a positive finite number."""
    if (
        isinstance(focal_px, bool)
        or not isinstance(focal_px, (int, float))
        or not math.isfinite(focal_px)
        or focal_px <= 0
    ):
        raise ValueError(f'focal length must be a positive finite number, got {focal_px!r}')
    return float(focal_px)


def _normalized_columns(to_image, image_size, focal_px=None):
    """Columns of ``K^-1 H`` (``K`` without the focal when ``focal_px`` is None)."""
    cx, cy = image_size[0] / 2.0, image_size[1] / 2.0
    f = focal_px or 1.0
    cols = []
    for j in range(3):
        h0, h1, h2 = to_image[0][j], to_image[1][j], to_image[2][j]
        cols.append(((h0 - cx * h2) / f, (h1 - cy * h2) / f, h2))
    return cols


def estimate_focal(to_image, image_size):
    """Focal length (px) from a floor homography with the equal-norm constraint.

    With ``K = diag(f, f, 1)`` around the image center, the first two columns of
    ``K^-1 H`` are the scaled floor axes ``r1``, ``r2`` and must have the same length:
    ``(a1² + b1²) / f² + c1² = (a2² + b2²) / f² + c2²``.

    Args:
        to_image (list[list[float]]): Court meters -> image pixels homography.
        image_size (tuple[int, int]): ``(width, height)``.

    Returns:
        float | None: The focal length, or None when the view does not determine it (the
            floor axes are foreshortened alike, e.g. a camera looking straight down).
    """
    (a1, b1, c1), (a2, b2, c2), _ = _normalized_columns(to_image, image_size)
    den = c2 * c2 - c1 * c1
    num = a1 * a1 + b1 * b1 - a2 * a2 - b2 * b2
    if abs(den) < 1e-15:
        return None
    f2 = num / den
    if f2 <= 0:
        return None
    f = math.sqrt(f2)
    return f if MIN_FOCAL_PX <= f <= MAX_FOCAL_PX else None


def match_focal(calibrations):
    """Median ``estimate_focal`` over a match's set calibrations.

    Returns:
        tuple[float | None, list[float | None]]: The median (None when no set gives one)
            and the per-set estimates, in input order.
    """
    estimates = []
    for calibration in calibrations:
        court = Court(calibration)
        estimates.append(estimate_focal(court.to_image, court.image_size))
    valid = sorted(f for f in estimates if f is not None)
    if not valid:
        return None, estimates
    mid = len(valid) // 2
    median = valid[mid] if len(valid) % 2 else (valid[mid - 1] + valid[mid]) / 2.0
    return median, estimates


def resolve_focal(manifest):
    """The focal length to use for a match, and where it came from.

    The manifest's ``camera.focal_px`` wins; otherwise the median per-set estimate.

    Returns:
        dict: ``{'focal_px': float | None, 'source': 'manifest' | 'estimate' | None,
            'estimates': {set index: float | None}, 'spread': float | None,
            'warning': str | None}``; ``spread`` is (max - min) / median of the estimates
            and a warning is set above ``FOCAL_SPREAD_WARN`` or when nothing is known.
    """
    sets = [s for s in manifest.get('sets') or [] if s.get('court_calibration')]
    median, values = match_focal([s['court_calibration'] for s in sets])
    estimates = {s['index']: f for s, f in zip(sets, values, strict=True)}
    valid = [f for f in values if f is not None]
    spread = (max(valid) - min(valid)) / median if valid else None
    configured = (manifest.get('camera') or {}).get('focal_px')
    focal, source = (float(configured), 'manifest') if configured else (median, 'estimate')
    if focal is None:
        source = None
    warning = None
    if focal is None:
        warning = 'no focal length: set camera.focal_px or calibrate a set'
    elif spread is not None and spread > FOCAL_SPREAD_WARN:
        advice = (
            'check the calibrations (camera.focal_px is used)'
            if source == 'manifest'
            else 'check the calibrations or set camera.focal_px'
        )
        warning = (
            f'per-set focal estimates differ by {spread:.0%} (> {FOCAL_SPREAD_WARN:.0%}); ' + advice
        )
    return {
        'focal_px': focal,
        'source': source,
        'estimates': estimates,
        'spread': spread,
        'warning': warning,
    }


def _rotate(w, v):
    """Rotate ``v`` by the axis-angle vector ``w`` (Rodrigues)."""
    theta = _norm(w)
    if theta < 1e-15:
        return v
    k = _scale(w, 1.0 / theta)
    cos, sin = math.cos(theta), math.sin(theta)
    return _add(
        _add(_scale(v, cos), _scale(_cross(k, v), sin)),
        _scale(k, _dot(k, v) * (1.0 - cos)),
    )


class Camera:
    """A pinhole camera (court meters <-> image pixels at any height) for one set's view.

    ``r1``, ``r2``, ``r3`` are the court axes expressed in the camera frame (x right, y down,
    z forward) and ``t`` the court origin there, so ``X_cam = x*r1 + y*r2 + z*r3 + t``.
    """

    def __init__(self, image_size, focal_px, r1, r2, t):
        self.focal_px = _check_focal(focal_px)
        self.image_size = (int(image_size[0]), int(image_size[1]))
        self.cx = self.image_size[0] / 2.0
        self.cy = self.image_size[1] / 2.0
        self._set_pose(r1, r2, t)

    def _set_pose(self, r1, r2, t):
        self.r1, self.r2, self.t = tuple(r1), tuple(r2), tuple(t)
        self.r3 = _cross(self.r1, self.r2)
        self.center = (-_dot(self.r1, t), -_dot(self.r2, t), -_dot(self.r3, t))

    @classmethod
    def from_homography(cls, to_image, image_size, focal_px, anchor=COURT_CENTER):
        """Closed-form camera from a court -> image homography and a focal length.

        The floor axes are scaled to unit length on average, made exactly orthonormal by the
        symmetric (closest-pair) rule, and the vertical axis is their cross product. This
        reproduces the homography only approximately when the focal length does not fit
        the view exactly; ``refine`` then fits the pose to the floor points.

        A homography is only known up to its sign, so the sign is chosen to put ``anchor``,
        a floor point the camera sees, in front of the camera. Any visible point works; the
        court's near corner does not (a camera beside or inside the court can have it behind
        its image plane).

        Args:
            anchor (tuple[float, float]): A visible floor point (court meters); by default
                the court center.

        Raises:
            ValueError: Invalid focal length, a degenerate homography, or a mirrored
                calibration (the camera would come out below the floor).
        """
        focal_px = _check_focal(focal_px)
        c1, c2, c3 = _normalized_columns(to_image, image_size, focal_px)
        norms = _norm(c1) + _norm(c2)
        if not math.isfinite(norms) or norms < 1e-12:
            raise ValueError('degenerate homography: the floor axes have no length')
        scale = 2.0 / norms
        x, y = anchor
        if (c1[2] * x + c2[2] * y + c3[2]) * scale < 0:
            scale = -scale
        a, b = _unit(_scale(c1, scale)), _unit(_scale(c2, scale))
        c, d = _unit(_add(a, b)), _unit(_sub(a, b))
        root = 1.0 / math.sqrt(2.0)
        r1, r2 = _scale(_add(c, d), root), _scale(_sub(c, d), root)
        camera = cls(image_size, focal_px, r1, r2, _scale(c3, scale))
        if camera.center[2] <= 0:
            raise ValueError(
                'the calibration is mirrored (the camera comes out below the floor); '
                'check that the clicked points match their court landmarks'
            )
        return camera

    @classmethod
    def from_calibration(cls, calibration, focal_px, refine=True):
        """Camera for a manifest ``court_calibration`` (possibly drift-corrected).

        Args:
            calibration (dict): ``{'image_size': [w, h], 'points': [...]}``.
            focal_px (float): The match's focal length.
            refine (bool): Fit the pose to the calibration points (recommended); False keeps
                the closed-form pose.

        Raises:
            ValueError: See ``from_homography``.
        """
        court = Court(calibration)
        # Every clicked point is in view, so their centroid is in front of the camera.
        anchor = (
            sum(x for (x, _), _ in court.points) / len(court.points),
            sum(y for (_, y), _ in court.points) / len(court.points),
        )
        camera = cls.from_homography(court.to_image, court.image_size, focal_px, anchor)
        if refine:
            camera.refine(court.points)
        return camera

    def _residuals(self, points, r1, r2, t):
        out = []
        for (x, y), (u, v) in points:
            xc = r1[0] * x + r2[0] * y + t[0]
            yc = r1[1] * x + r2[1] * y + t[1]
            zc = r1[2] * x + r2[2] * y + t[2]
            if zc <= 1e-9:
                return None
            out.append(self.focal_px * xc / zc + self.cx - u)
            out.append(self.focal_px * yc / zc + self.cy - v)
        return out

    def refine(self, points, iterations=FIT_ITERATIONS):
        """Fit the 6-DOF pose (focal fixed) to floor points by Levenberg-Marquardt.

        Args:
            points (list): ``((x, y), (u, v))`` floor point / pixel pairs, at least three.
            iterations (int): Iteration cap.

        Returns:
            Camera: ``self``, with the refined pose.
        """
        if len(points) < 3:
            return self

        def pose(params):
            w, dt = params[:3], params[3:]
            return (
                _rotate(w, self.r1),
                _rotate(w, self.r2),
                _add(self.t, dt),
            )

        def cost(res):
            return sum(e * e for e in res)

        base = self._residuals(points, self.r1, self.r2, self.t)
        if base is None:
            return self
        current = cost(base)
        damping = 1e-3
        for _ in range(iterations):
            if current <= 1e-18:
                break
            jac = []
            for k in range(6):
                step = 1e-6 if k < 3 else 1e-5
                params = [0.0] * 6
                params[k] = step
                res = self._residuals(points, *pose(params))
                if res is None:
                    return self
                jac.append([(a - b) / step for a, b in zip(res, base, strict=True)])
            jtj = [
                [sum(a * b for a, b in zip(jac[i], jac[j], strict=True)) for j in range(6)]
                for i in range(6)
            ]
            jtr = [-sum(a * b for a, b in zip(jac[i], base, strict=True)) for i in range(6)]
            improved = False
            previous = current
            while damping < 1e8:
                # The floor keeps the damping effective on a parameter the points do not
                # constrain (a zero diagonal would leave its step undamped).
                lhs = [
                    [
                        jtj[i][j] + (damping * max(jtj[i][i], 1e-6) if i == j else 0.0)
                        for j in range(6)
                    ]
                    for i in range(6)
                ]
                try:
                    delta = _solve(lhs, jtr)
                except ValueError:
                    damping *= 10.0
                    continue
                r1, r2, t = pose(delta)
                # Judge the step on the orthonormalized pose that would actually be kept.
                a = _unit(r1)
                b = _unit(_cross(_cross(a, r2), a))
                res = self._residuals(points, a, b, t)
                if res is not None and cost(res) < current:
                    self._set_pose(a, b, t)
                    base, current = res, cost(res)
                    damping = max(damping / 10.0, 1e-9)
                    improved = True
                    break
                damping *= 10.0
            if not improved or previous - current < 1e-10 * max(previous, 1e-12):
                break
        return self

    def to_camera(self, x, y, z):
        """Court meters -> camera frame (x right, y down, z forward, meters)."""
        return _add(
            _add(_scale(self.r1, x), _scale(self.r2, y)),
            _add(_scale(self.r3, z), self.t),
        )

    def depth(self, x, y, z):
        """Distance in front of the camera along its optical axis (negative = behind)."""
        return self.to_camera(x, y, z)[2]

    def project(self, x, y, z=0.0):
        """Court meters -> image pixels; None for points at or behind the camera plane."""
        xc, yc, zc = self.to_camera(x, y, z)
        if zc <= 1e-9:
            return None
        return (self.focal_px * xc / zc + self.cx, self.focal_px * yc / zc + self.cy)

    def ray(self, u, v):
        """Unit direction (court frame) of the ray from ``center`` through pixel ``(u, v)``."""
        d = ((u - self.cx) / self.focal_px, (v - self.cy) / self.focal_px, 1.0)
        # World direction = R^T d, where R's columns are r1, r2, r3.
        return _unit((_dot(self.r1, d), _dot(self.r2, d), _dot(self.r3, d)))

    def point_at_height(self, u, v, z=0.0):
        """Where the ray through ``(u, v)`` reaches height ``z``; None if it never does."""
        d = self.ray(u, v)
        if abs(d[2]) < 1e-12:
            return None
        s = (z - self.center[2]) / d[2]
        if s <= 0:
            return None
        return (self.center[0] + s * d[0], self.center[1] + s * d[1])

    def apparent_width(self, x, y, z, diameter_m):
        """Image width (px) of a sphere of ``diameter_m`` at a court point (None if behind)."""
        depth = self.depth(x, y, z)
        if depth <= 1e-9:
            return None
        return self.focal_px * diameter_m / depth

    def floor_residuals(self, points):
        """Pixel distance between floor points and their projection by this camera.

        Args:
            points (list[tuple[tuple[float, float], tuple[float, float]]]): ``(court, image)``
                pairs, as in ``Court.points``.
        """
        errors = []
        for (x, y), image in points:
            projected = self.project(x, y, 0.0)
            errors.append(math.inf if projected is None else math.dist(projected, image))
        return errors


def homography_gap(camera, court, step=1.5):
    """Largest pixel gap between the camera and the floor homography over the visible court.

    The two agree exactly only when the calibration is a perfect pinhole view; the gap shows
    where lens distortion or imprecise (e.g. extrapolated off-screen) points bend the
    homography away from a camera.

    Returns:
        dict: ``{'max_px', 'at': (x, y) | None, 'near_max_px', 'far_max_px'}`` over the
            court grid points that the homography puts inside the image.
    """
    width, height = court.image_size
    worst = {'max_px': 0.0, 'at': None, 'near_max_px': 0.0, 'far_max_px': 0.0}
    steps_x = max(1, int(round(9.0 / step)))
    steps_y = max(1, int(round(18.0 / step)))
    for i in range(steps_x + 1):
        for j in range(steps_y + 1):
            x, y = 9.0 * i / steps_x, 18.0 * j / steps_y
            image = court.image_point(x, y)
            if image is None or not (0 <= image[0] <= width and 0 <= image[1] <= height):
                continue
            projected = camera.project(x, y, 0.0)
            gap = math.inf if projected is None else math.dist(projected, image)
            half = 'near_max_px' if y <= 9.0 else 'far_max_px'
            worst[half] = max(worst[half], gap)
            if gap > worst['max_px']:
                worst['max_px'], worst['at'] = gap, (x, y)
    return worst


def camera_report(calibration, focal_px, net_height_m, camera=None):
    """Summary of the camera recovered for one set (for ``camera-check`` and tests).

    Args:
        camera (Camera | None): The set's camera if already fitted (``from_calibration``);
            by default it is fitted here.

    Returns:
        dict: focal, camera center (m), tilt below the horizon (deg), calibration residuals,
            homography gap and the image positions of the net tape's center and ends.

    Raises:
        ValueError: See ``Camera.from_homography``.
    """
    court = Court(calibration)
    if camera is None:
        camera = Camera.from_calibration(calibration, focal_px)
    residuals = camera.floor_residuals(court.points)
    forward = (camera.r1[2], camera.r2[2], camera.r3[2])
    tilt = math.degrees(math.asin(max(-1.0, min(1.0, -forward[2]))))
    gap = homography_gap(camera, court)
    tape = [camera.project(x, 9.0, net_height_m) for x in (0.0, 4.5, 9.0)]
    return {
        'focal_px': focal_px,
        'center_m': [round(v, 2) for v in camera.center],
        'tilt_deg': round(tilt, 1),
        'residual_max_px': round(max(residuals), 1),
        'residual_mean_px': round(sum(residuals) / len(residuals), 1),
        'gap_max_px': round(gap['max_px'], 1),
        'gap_at_m': gap['at'],
        'gap_near_max_px': round(gap['near_max_px'], 1),
        'gap_far_max_px': round(gap['far_max_px'], 1),
        'net_tape_px': [None if p is None else [round(p[0]), round(p[1])] for p in tape],
    }
