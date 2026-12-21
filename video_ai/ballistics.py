"""Robust, anchored 3D ballistic fits for image-space ball observations."""

import math
import random
from dataclasses import dataclass
from itertools import combinations

from video_ai.camera_model import Camera
from video_ai.court import CENTER_Y_M, _solve

GRAVITY_MPS2 = 9.81
BALL_RADIUS_M = 0.105
MIN_CONTACT_HEIGHT_M = 0.2
MAX_CONTACT_HEIGHT_M = 3.6
MIN_INLIERS = 6
PIXEL_SIGMA_FLOOR_PX = 2.0
PIXEL_SIGMA_WIDTH_FRACTION = 0.25
HUBER_DELTA = 1.345
RANSAC_TRIALS = 80
LM_ITERATIONS = 60
# Loose rejection limits for degenerate monocular solutions, not coaching thresholds.
MAX_SPEED_MPS = 100.0
MAX_CAMERA_DISTANCE_M = 100.0


@dataclass(frozen=True)
class Observation:
    """One detected ball centre in image pixels at a video time."""

    t: float
    u: float
    v: float
    width_px: float = 0.0


@dataclass(frozen=True)
class Anchor:
    """A soft court-plane anchor for a contact, with independent x/y uncertainty."""

    t: float
    x: float
    y: float
    sigma_x: float = 0.25
    sigma_y: float = 0.5


@dataclass(frozen=True)
class FlightFit:
    """A fitted flight and uncertainty estimates for its derived physical quantities."""

    t0: float
    p0: tuple[float, float, float]
    v0: tuple[float, float, float]
    inliers: tuple[int, ...]
    n_observations: int
    rmse_px: float
    covariance: tuple[tuple[float, ...], ...] | None
    landing_t: float | None
    landing_xyz: tuple[float, float, float] | None
    landing_sigma_xy: tuple[float, float] | None
    apex_t: float
    apex_height: float
    apex_sigma: float | None
    net_crossing_t: float | None
    net_crossing_height: float | None
    net_crossing_sigma: float | None

    def position(self, t):
        """Return the fitted ball centre ``(x, y, z)`` at video time ``t``."""
        dt = t - self.t0
        return (
            self.p0[0] + self.v0[0] * dt,
            self.p0[1] + self.v0[1] * dt,
            self.p0[2] + self.v0[2] * dt - 0.5 * GRAVITY_MPS2 * dt * dt,
        )

    def plane_crossing(self, plane_y, t_lo, t_hi):
        """Where the fitted flight crosses the vertical plane ``y = plane_y`` in a time window.

        Unlike ``net_crossing_t`` (bounded by the fit's own span), the caller chooses the
        window, which may start before ``t0`` when the flight is extrapolated back.

        Returns:
            tuple[float, float, float | None] | None: ``(t, height, height sigma)``, or None
                when the flight does not cross the plane within ``[t_lo, t_hi]``.
        """
        vy, vz = self.v0[1], self.v0[2]
        if abs(vy) <= 1e-12:
            return None
        dt = (plane_y - self.p0[1]) / vy
        t = self.t0 + dt
        if not t_lo <= t <= t_hi:
            return None
        m = -(vz - GRAVITY_MPS2 * dt) / vy
        sigma = _propagated_sigma(self.covariance, (0, m, 1, 0, m * dt, dt))
        return t, self.position(t)[2], sigma


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _as_observations(observations):
    result = []
    for i, observation in enumerate(observations):
        if isinstance(observation, Observation):
            item = observation
        elif isinstance(observation, dict):
            try:
                item = Observation(
                    observation['t'],
                    observation['u'],
                    observation['v'],
                    observation.get('width_px', 0.0),
                )
            except KeyError as exc:
                raise ValueError(f'observation {i} is missing {exc.args[0]!r}') from exc
        else:
            raise ValueError(f'observation {i} must be an Observation or dict')
        if not _finite(item.width_px) or item.width_px < 0:
            raise ValueError(f'observation {i} width_px must be finite and non-negative')
        if not all(_finite(v) for v in (item.t, item.u, item.v, item.width_px)):
            raise ValueError(f'observation {i} values must be finite numbers')
        if item.t < 0:
            raise ValueError(f'observation {i} time must be non-negative')
        result.append(item)
    if any(b.t <= a.t for a, b in zip(result, result[1:], strict=False)):
        raise ValueError('observation times must be strictly increasing')
    return result


def _check_anchor(anchor, name):
    if anchor is None:
        return
    if not isinstance(anchor, Anchor):
        raise ValueError(f'{name} must be an Anchor or None')
    if not all(_finite(v) for v in (anchor.t, anchor.x, anchor.y, anchor.sigma_x, anchor.sigma_y)):
        raise ValueError(f'{name} values must be finite numbers')
    if anchor.t < 0 or anchor.sigma_x <= 0 or anchor.sigma_y <= 0:
        raise ValueError(f'{name} time must be non-negative and uncertainties positive')


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _mat_vec(matrix, vector):
    return [_dot(row, vector) for row in matrix]


def _quadratic(matrix, vector):
    return _dot(vector, _mat_vec(matrix, vector))


def _initial_params(camera, observations, t0, indices, anchors):
    # Cross-multiply each pinhole equation. With gravity fixed, each bearing gives two
    # linear constraints on position relative to the camera and on velocity. Use nominal
    # depth to put the initial image and anchor residuals on comparable scales.
    nominal_depth_m = 12.0
    rows, rhs = [], []
    axes = (camera.r1, camera.r2, camera.r3)
    for i in indices:
        obs = observations[i]
        dt = obs.t - t0
        scale = camera.focal_px / (nominal_depth_m * _sigma(obs))
        for axis, pixel in enumerate((obs.u - camera.cx, obs.v - camera.cy)):
            ratio = pixel / camera.focal_px
            row = [scale * (r[axis] - ratio * r[2]) for r in axes]
            rows.append(row + [dt * value for value in row])
            rhs.append(row[2] * 0.5 * GRAVITY_MPS2 * dt**2)
    for anchor in anchors:
        for axis, value, sigma in ((0, anchor.x, anchor.sigma_x), (1, anchor.y, anchor.sigma_y)):
            row = [0.0] * 6
            row[axis] = 1.0 / sigma
            row[axis + 3] = (anchor.t - t0) / sigma
            rows.append(row)
            rhs.append((value - camera.center[axis]) / sigma)
    try:
        matrix, vector = _normal_equations(rows, rhs, [1.0] * len(rhs))
        params = _solve(matrix, vector)
    except ValueError:
        return None
    return [params[i] + camera.center[i] for i in range(3)] + params[3:]


def _plausible(camera, params, t0, times, *, require_visible=True):
    if not all(math.isfinite(value) for value in params):
        return False
    for t in times:
        point = _position(params, t, t0)
        velocity = (*params[3:5], params[5] - GRAVITY_MPS2 * (t - t0))
        if (
            math.hypot(*velocity) > MAX_SPEED_MPS
            or math.dist(camera.center, point) > MAX_CAMERA_DISTANCE_M
            or (require_visible and camera.depth(*point) <= 1e-9)
        ):
            return False
    return True


def _position(params, t, t0):
    dt = t - t0
    return (
        params[0] + params[3] * dt,
        params[1] + params[4] * dt,
        params[2] + params[5] * dt - 0.5 * GRAVITY_MPS2 * dt * dt,
    )


def _sigma(obs):
    return max(PIXEL_SIGMA_FLOOR_PX, PIXEL_SIGMA_WIDTH_FRACTION * obs.width_px)


def _residuals(camera, params, t0, observations, indices, anchors):
    residuals = []
    pair_count = len(indices)
    for index in indices:
        obs = observations[index]
        point = camera.project(*_position(params, obs.t, t0))
        if point is None:
            return None, pair_count
        sigma = _sigma(obs)
        residuals.extend(((point[0] - obs.u) / sigma, (point[1] - obs.v) / sigma))
    for anchor in anchors:
        point = _position(params, anchor.t, t0)
        residuals.extend(
            ((point[0] - anchor.x) / anchor.sigma_x, (point[1] - anchor.y) / anchor.sigma_y)
        )
    for anchor in anchors:
        z = _position(params, anchor.t, t0)[2]
        residuals.append(max(MIN_CONTACT_HEIGHT_M - z, 0.0) / 0.25)
        residuals.append(max(z - MAX_CONTACT_HEIGHT_M, 0.0) / 0.25)
    return residuals, pair_count


def _objective(residuals, pair_count, robust):
    total = 0.0
    for i in range(pair_count):
        u, v = residuals[2 * i : 2 * i + 2]
        norm = math.hypot(u, v)
        if robust and norm > HUBER_DELTA:
            total += HUBER_DELTA * (norm - 0.5 * HUBER_DELTA)
        else:
            total += 0.5 * norm * norm
    start = 2 * pair_count
    total += 0.5 * sum(value * value for value in residuals[start:])
    return total


def _jacobian(camera, params, t0, observations, indices, anchors, base):
    columns = []
    for j, value in enumerate(params):
        step = 1e-5 * max(1.0, abs(value))
        plus, minus = list(params), list(params)
        plus[j] += step
        minus[j] -= step
        r_plus, _ = _residuals(camera, plus, t0, observations, indices, anchors)
        r_minus, _ = _residuals(camera, minus, t0, observations, indices, anchors)
        if r_plus is None or r_minus is None:
            columns.append([0.0] * len(base))
        else:
            columns.append([(a - b) / (2.0 * step) for a, b in zip(r_plus, r_minus, strict=True)])
    return [[columns[j][i] for j in range(len(params))] for i in range(len(base))]


def _weights(residuals, pair_count, robust):
    weights = [1.0] * len(residuals)
    if robust:
        for i in range(pair_count):
            norm = math.hypot(residuals[2 * i], residuals[2 * i + 1])
            weight = min(1.0, HUBER_DELTA / norm) if norm > 0 else 1.0
            weights[2 * i] = weights[2 * i + 1] = weight
    return weights


def _normal_equations(jacobian, residuals, weights, damping=0.0):
    n_params = len(jacobian[0])
    matrix = [[0.0] * n_params for _ in range(n_params)]
    gradient = [0.0] * n_params
    for row, residual, weight in zip(jacobian, residuals, weights, strict=True):
        for i in range(n_params):
            gradient[i] += weight * row[i] * residual
            for j in range(i, n_params):
                matrix[i][j] += weight * row[i] * row[j]
    for i in range(n_params):
        for j in range(i):
            matrix[i][j] = matrix[j][i]
        matrix[i][i] += damping * max(matrix[i][i], 1.0)
    return matrix, gradient


def _optimise(camera, initial, t0, observations, indices, anchors, robust, iterations):
    params = list(initial)
    residuals, pair_count = _residuals(camera, params, t0, observations, indices, anchors)
    if residuals is None:
        return None
    cost = _objective(residuals, pair_count, robust)
    damping = 1e-3
    for _ in range(iterations):
        jacobian = _jacobian(camera, params, t0, observations, indices, anchors, residuals)
        weights = _weights(residuals, pair_count, robust)
        matrix, gradient = _normal_equations(jacobian, residuals, weights, damping)
        try:
            step = _solve(matrix, [-value for value in gradient])
        except ValueError:
            damping *= 10.0
            if damping > 1e12:
                break
            continue
        candidate = [value + delta for value, delta in zip(params, step, strict=True)]
        next_residuals, _ = _residuals(camera, candidate, t0, observations, indices, anchors)
        next_cost = (
            math.inf if next_residuals is None else _objective(next_residuals, pair_count, robust)
        )
        if next_cost < cost:
            params, residuals, cost = candidate, next_residuals, next_cost
            damping = max(damping / 3.0, 1e-9)
            if math.sqrt(sum(value * value for value in step)) < 1e-7:
                break
        else:
            damping *= 10.0
            if damping > 1e12:
                break
    return params, residuals, pair_count


def _inlier_indices(camera, params, t0, observations):
    inliers = []
    for i, obs in enumerate(observations):
        point = camera.project(*_position(params, obs.t, t0))
        if point is not None and math.dist(point, (obs.u, obs.v)) / _sigma(obs) <= 3.0:
            inliers.append(i)
    return inliers


def _inverse(matrix):
    n = len(matrix)
    columns = []
    for j in range(n):
        rhs = [1.0 if i == j else 0.0 for i in range(n)]
        columns.append(_solve(matrix, rhs))
    return [[columns[j][i] for j in range(n)] for i in range(n)]


def _parameter_covariance(camera, params, t0, observations, inliers, anchors):
    residuals, _ = _residuals(camera, params, t0, observations, inliers, anchors)
    if residuals is None:
        return None
    jacobian = _jacobian(camera, params, t0, observations, inliers, anchors, residuals)
    active = [
        (row, error)
        for i, (row, error) in enumerate(zip(jacobian, residuals, strict=True))
        if i < 2 * (len(inliers) + len(anchors)) or error > 0.0
    ]
    rows, errors = zip(*active, strict=True)
    matrix, _ = _normal_equations(rows, errors, [1.0] * len(errors))
    try:
        covariance = _inverse(matrix)
    except ValueError:
        return None
    dof = max(1, len(errors) - len(params))
    variance = max(1.0, sum(error**2 for error in errors) / dof)
    return tuple(tuple(value * variance for value in row) for row in covariance)


def _landing(params):
    z0, vz = params[2], params[5]
    disc = vz * vz + 2.0 * GRAVITY_MPS2 * (z0 - BALL_RADIUS_M)
    if disc >= 0:
        speed = math.sqrt(disc)
        dt = (vz + speed) / GRAVITY_MPS2
        if dt >= 0.0:
            return dt, speed
    return None, None


def _propagated_sigma(covariance, gradient):
    if covariance is None:
        return None
    variance = _quadratic(covariance, gradient)
    return math.sqrt(max(0.0, variance))


def _sample_subsets(count, size, trials, seed):
    if math.comb(count, size) <= trials:
        yield from combinations(range(count), size)
        return
    rng = random.Random(seed)
    seen = set()
    while len(seen) < trials:
        subset = tuple(sorted(rng.sample(range(count), size)))
        if subset not in seen:
            seen.add(subset)
            yield subset


def fit_flight(
    camera,
    observations,
    *,
    start_anchor=None,
    end_anchor=None,
    net_y=CENTER_Y_M,
    seed=0,
    ransac_trials=RANSAC_TRIALS,
):
    """Fit a constant-gravity 3D flight to noisy image points and soft court anchors.

    RANSAC draws observation triples (four observations when unanchored); every candidate
    includes the supplied contact anchors.
    The winning inliers are refined with a Huber-weighted Levenberg--Marquardt fit.
    Landing is the extrapolated gravity-only floor intersection, not a confirmed bounce.
    Apex and net crossing are bounded by the next contact or the predicted floor impact.
    For a reported crossing, ``fit.position(fit.net_crossing_t)[0]`` gives its court x.

    Returns ``None`` if fewer than six observations agree within 3 sigma, or the camera and
    anchors cannot produce a finite fit.
    """
    if not isinstance(camera, Camera):
        raise ValueError('camera must be a Camera')
    observations = _as_observations(observations)
    _check_anchor(start_anchor, 'start_anchor')
    _check_anchor(end_anchor, 'end_anchor')
    if not _finite(net_y) or net_y < 0:
        raise ValueError('net_y must be a finite non-negative number')
    if type(ransac_trials) is not int or ransac_trials < 1:
        raise ValueError('ransac_trials must be a positive integer')
    if type(seed) is not int:
        raise ValueError('seed must be an integer')
    if start_anchor and end_anchor and end_anchor.t <= start_anchor.t:
        raise ValueError('end_anchor time must be after start_anchor time')
    if observations and start_anchor and start_anchor.t > observations[0].t:
        raise ValueError('observations must not precede start_anchor')
    if observations and end_anchor and end_anchor.t < observations[-1].t:
        raise ValueError('observations must not follow end_anchor')
    if len(observations) < MIN_INLIERS:
        return None
    t0 = start_anchor.t if start_anchor else observations[0].t
    anchors = [a for a in (start_anchor, end_anchor) if a is not None]
    end_t = end_anchor.t if end_anchor else observations[-1].t
    # Three bearings leave a rank-5 system when an unanchored flight stays in a vertical
    # plane through the camera; a fourth bearing restores the missing in-plane constraint.
    sample_size = 3 if anchors else 4
    best = None
    for selected in _sample_subsets(len(observations), sample_size, ransac_trials, seed):
        initial = _initial_params(camera, observations, t0, selected, anchors)
        if initial is None or not _plausible(camera, initial, t0, (t0, end_t)):
            continue
        candidate = _optimise(camera, initial, t0, observations, selected, anchors, False, 12)
        if candidate is None or not _plausible(camera, candidate[0], t0, (t0, end_t)):
            continue
        params = candidate[0]
        inliers = _inlier_indices(camera, params, t0, observations)
        if len(inliers) < MIN_INLIERS:
            continue
        all_residuals, pair_count = _residuals(camera, params, t0, observations, inliers, anchors)
        score = (len(inliers), -_objective(all_residuals, pair_count, True))
        if best is None or score > best[0]:
            best = (score, params, inliers)
        if len(inliers) == len(observations):
            break
    if best is None:
        return None
    refined = _optimise(camera, best[1], t0, observations, best[2], anchors, True, LM_ITERATIONS)
    if refined is None:
        return None
    params, _, _ = refined
    inliers = _inlier_indices(camera, params, t0, observations)
    if len(inliers) < MIN_INLIERS or not _plausible(camera, params, t0, (t0, end_t)):
        return None
    refined = _optimise(camera, params, t0, observations, inliers, anchors, True, LM_ITERATIONS)
    if refined is None:
        return None
    params, _, _ = refined
    inliers = _inlier_indices(camera, params, t0, observations)
    if len(inliers) < MIN_INLIERS or not _plausible(camera, params, t0, (t0, end_t)):
        return None

    errors = []
    for i in inliers:
        obs = observations[i]
        point = camera.project(*_position(params, obs.t, t0))
        errors.append(math.dist(point, (obs.u, obs.v)))
    rmse_px = math.sqrt(sum(value * value for value in errors) / len(errors))
    covariance = _parameter_covariance(camera, params, t0, observations, inliers, anchors)
    landing_dt, impact_speed = _landing(params)
    landing_t = landing_xyz = landing_sigma = None
    if landing_dt is not None:
        if not _plausible(camera, params, t0, (t0 + landing_dt,), require_visible=False):
            return None
        landing_t = t0 + landing_dt
        x, y, _ = _position(params, landing_dt, 0.0)
        landing_xyz = (x, y, BALL_RADIUS_M)
        if covariance is not None and impact_speed > 1e-9:
            vx, vy = params[3:5]
            mx, my = vx / impact_speed, vy / impact_speed
            landing_sigma = (
                _propagated_sigma(covariance, (1, 0, mx, landing_dt, 0, mx * landing_dt)),
                _propagated_sigma(covariance, (0, 1, my, 0, landing_dt, my * landing_dt)),
            )
    duration = end_t - t0
    if landing_dt is not None:
        duration = min(duration, landing_dt) if end_anchor else landing_dt
    apex_dt = min(duration, max(0.0, params[5] / GRAVITY_MPS2))
    apex_height = _position(params, apex_dt, 0.0)[2]
    net_t = net_height = net_sigma = None
    vy, vz = params[4:6]
    if abs(vy) > 1e-12:
        dt = (net_y - params[1]) / vy
        if 0.0 <= dt <= duration:
            net_t = t0 + dt
            net_height = _position(params, dt, 0.0)[2]
            # Differentiate the crossing itself, not the segment-boundary inclusion test.
            m = -(vz - GRAVITY_MPS2 * dt) / vy
            net_sigma = _propagated_sigma(covariance, (0, m, 1, 0, m * dt, dt))
    return FlightFit(
        t0=t0,
        p0=tuple(params[:3]),
        v0=tuple(params[3:]),
        inliers=tuple(inliers),
        n_observations=len(observations),
        rmse_px=rmse_px,
        covariance=covariance,
        landing_t=landing_t,
        landing_xyz=landing_xyz,
        landing_sigma_xy=landing_sigma,
        apex_t=t0 + apex_dt,
        apex_height=apex_height,
        apex_sigma=_propagated_sigma(covariance, (0, 0, 1, 0, 0, apex_dt)),
        net_crossing_t=net_t,
        net_crossing_height=net_height,
        net_crossing_sigma=net_sigma,
    )
