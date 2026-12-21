"""Robust, anchored 3D ballistic fits for image-space ball observations."""

import math
import random
from dataclasses import dataclass

from video_ai.camera_model import Camera
from video_ai.court import _solve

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
    landing_sigma_xy: tuple[float | None, float | None] | None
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
            raise ValueError(f'observation {i} must be an Observation or mapping')
        if not all(_finite(v) for v in (item.t, item.u, item.v, item.width_px)):
            raise ValueError(f'observation {i} values must be finite numbers')
        if item.t < 0 or item.width_px < 0:
            raise ValueError(f'observation {i} time and width must be non-negative')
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


def _median(values):
    values = sorted(values)
    if not values:
        return 0.0
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2.0


def _linear_slope(points):
    if len(points) < 2:
        return 0.0
    t_mean = sum(t for t, _ in points) / len(points)
    y_mean = sum(y for _, y in points) / len(points)
    den = sum((t - t_mean) ** 2 for t, _ in points)
    return sum((t - t_mean) * (y - y_mean) for t, y in points) / den if den else 0.0


def _initial_params(camera, observations, t0, start_anchor, end_anchor):
    if start_anchor is not None:
        x0, y0 = start_anchor.x, start_anchor.y
    else:
        points = []
        for obs in observations:
            xy = camera.point_at_height(obs.u, obs.v, 2.0)
            if xy is not None:
                points.append((obs.t, xy))
        if points:
            vx = _linear_slope([(t, xy[0]) for t, xy in points])
            vy = _linear_slope([(t, xy[1]) for t, xy in points])
            x0 = _median([xy[0] - vx * (t - t0) for t, xy in points])
            y0 = _median([xy[1] - vy * (t - t0) for t, xy in points])
        else:
            x0, y0, vx, vy = camera.center[0], camera.center[1] + 8.0, 0.0, 0.0

    if end_anchor is not None and end_anchor.t > t0:
        duration = end_anchor.t - t0
        vx = (end_anchor.x - x0) / duration
        vy = (end_anchor.y - y0) / duration
    elif start_anchor is not None:
        points = []
        for obs in observations:
            xy = camera.point_at_height(obs.u, obs.v, 2.0)
            if xy is not None:
                points.append((obs.t, xy))
        vx = _linear_slope([(t, xy[0]) for t, xy in points])
        vy = _linear_slope([(t, xy[1]) for t, xy in points])

    z0 = 2.0
    velocities = []
    for a, b in zip(observations, observations[1:], strict=False):
        dt = b.t - a.t
        if dt > 0:
            velocities.append((b.v - a.v) / dt)
    image_v_rate = _median(velocities)
    base = camera.project(x0, y0, z0)
    if base is not None:
        ex = camera.project(x0 + 0.01, y0, z0)
        ey = camera.project(x0, y0 + 0.01, z0)
        ez = camera.project(x0, y0, z0 + 0.01)
        if ex is not None and ey is not None and ez is not None:
            horizontal_rate = ((ex[1] - base[1]) * vx + (ey[1] - base[1]) * vy) / 0.01
            vertical_rate = (ez[1] - base[1]) / 0.01
            vz = (
                (image_v_rate - horizontal_rate) / vertical_rate
                if abs(vertical_rate) > 1e-6
                else 0.0
            )
        else:
            vz = 0.0
    else:
        vz = 0.0
    vz = max(-15.0, min(15.0, vz))
    return [x0, y0, z0, vx, vy, vz]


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
    residuals, pair_count = _residuals(camera, params, t0, observations, inliers, anchors)
    if residuals is None:
        return None
    jacobian = _jacobian(camera, params, t0, observations, inliers, anchors, residuals)
    matrix, _ = _normal_equations(
        jacobian, [0.0] * len(residuals), _weights(residuals, pair_count, False)
    )
    try:
        covariance = _inverse(matrix)
    except ValueError:
        return None
    dof = max(1, 2 * len(inliers) + 2 * len(anchors) - len(params))
    variance = max(1.0, sum(residuals[i] ** 2 for i in range(2 * pair_count)) / dof)
    return tuple(tuple(value * variance for value in row) for row in covariance)


def _derived(params, t0, end_t, net_y):
    z0, vz = params[2], params[5]
    apex_dt = max(0.0, vz / GRAVITY_MPS2)
    apex_t = t0 + apex_dt
    apex_h = z0 + max(vz, 0.0) ** 2 / (2.0 * GRAVITY_MPS2)
    disc = vz * vz + 2.0 * GRAVITY_MPS2 * (z0 - BALL_RADIUS_M)
    landing_t = landing_xyz = None
    if disc >= 0:
        dt = (vz + math.sqrt(disc)) / GRAVITY_MPS2
        candidate_t = t0 + dt
        if candidate_t >= t0:
            p = _position(params, candidate_t, t0)
            landing_t = candidate_t
            landing_xyz = (p[0], p[1], BALL_RADIUS_M)

    net_crossing_t = net_height = None
    y0, vy = params[1], params[4]
    if abs(vy) < 1e-12:
        roots = []
    else:
        roots = [(net_y - y0) / vy]
    if roots:
        dt = roots[0]
        candidate_t = t0 + dt
        if 0.0 <= dt <= end_t - t0:
            net_crossing_t = candidate_t
            net_height = _position(params, candidate_t, t0)[2]
    return landing_t, landing_xyz, apex_t, apex_h, net_crossing_t, net_height


def _propagated_sigma(covariance, params, t0, end_t, net_y, metric, index):
    if covariance is None:
        return None
    gradient = []
    for i, value in enumerate(params):
        step = 1e-5 * max(1.0, abs(value))
        plus, minus = list(params), list(params)
        plus[i] += step
        minus[i] -= step
        p_plus = _derived(plus, t0, end_t, net_y)[metric]
        p_minus = _derived(minus, t0, end_t, net_y)[metric]
        if p_plus is None or p_minus is None:
            gradient.append(0.0)
        else:
            vp = p_plus[index] if isinstance(p_plus, tuple) else p_plus
            vm = p_minus[index] if isinstance(p_minus, tuple) else p_minus
            gradient.append((vp - vm) / (2.0 * step))
    variance = _quadratic(covariance, gradient)
    return math.sqrt(max(0.0, variance))


def fit_flight(
    camera,
    observations,
    *,
    start_anchor=None,
    end_anchor=None,
    net_y=9.0,
    seed=0,
    ransac_trials=RANSAC_TRIALS,
):
    """Fit a constant-gravity 3D flight to noisy image points and soft court anchors.

    RANSAC draws observation triples; every candidate includes the supplied contact anchors.
    The winning inliers are refined with a Huber-weighted Levenberg--Marquardt fit.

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
    if len(observations) < MIN_INLIERS:
        return None
    t0 = start_anchor.t if start_anchor else observations[0].t
    anchors = [a for a in (start_anchor, end_anchor) if a is not None]
    if start_anchor and end_anchor and end_anchor.t <= start_anchor.t:
        raise ValueError('end_anchor time must be after start_anchor time')
    if start_anchor and start_anchor.t > observations[0].t:
        raise ValueError('observations must not precede start_anchor')
    if end_anchor and end_anchor.t < observations[-1].t:
        raise ValueError('observations must not follow end_anchor')
    initial = _initial_params(camera, observations, t0, start_anchor, end_anchor)
    rng = random.Random(seed)
    samples = list(range(len(observations)))
    trials = min(ransac_trials, max(1, math.comb(len(samples), 3)))
    best = None
    for _ in range(trials):
        selected = sorted(rng.sample(samples, 3))
        candidate = _optimise(
            camera, initial, t0, observations, selected, anchors, False, LM_ITERATIONS
        )
        if candidate is None:
            continue
        params = candidate[0]
        inliers = _inlier_indices(camera, params, t0, observations)
        if len(inliers) < MIN_INLIERS:
            continue
        all_residuals, pair_count = _residuals(camera, params, t0, observations, inliers, anchors)
        score = (len(inliers), -_objective(all_residuals, pair_count, True))
        if best is None or score > best[0]:
            best = (score, params, inliers)
    if best is None:
        return None
    refined = _optimise(camera, best[1], t0, observations, best[2], anchors, True, LM_ITERATIONS)
    if refined is None:
        return None
    params, residuals, pair_count = refined
    inliers = _inlier_indices(camera, params, t0, observations)
    if len(inliers) < MIN_INLIERS:
        return None
    refined = _optimise(camera, params, t0, observations, inliers, anchors, True, LM_ITERATIONS)
    if refined is None:
        return None
    params, _, _ = refined
    inliers = _inlier_indices(camera, params, t0, observations)
    if len(inliers) < MIN_INLIERS:
        return None

    errors = []
    for i in inliers:
        obs = observations[i]
        point = camera.project(*_position(params, obs.t, t0))
        errors.append(math.dist(point, (obs.u, obs.v)))
    rmse_px = math.sqrt(sum(value * value for value in errors) / len(errors))
    end_t = end_anchor.t if end_anchor else observations[-1].t
    derived = _derived(params, t0, end_t, net_y)
    covariance = _parameter_covariance(camera, params, t0, observations, inliers, anchors)

    landing_sigma = None
    if derived[1] is not None:
        landing_sigma = tuple(
            _propagated_sigma(covariance, params, t0, end_t, net_y, 1, i) for i in (0, 1)
        )
    return FlightFit(
        t0=t0,
        p0=tuple(params[:3]),
        v0=tuple(params[3:]),
        inliers=tuple(inliers),
        n_observations=len(observations),
        rmse_px=rmse_px,
        covariance=covariance,
        landing_t=derived[0],
        landing_xyz=derived[1],
        landing_sigma_xy=landing_sigma,
        apex_t=derived[2],
        apex_height=derived[3],
        apex_sigma=_propagated_sigma(covariance, params, t0, end_t, net_y, 3, 0),
        net_crossing_t=derived[4],
        net_crossing_height=derived[5],
        net_crossing_sigma=_propagated_sigma(covariance, params, t0, end_t, net_y, 5, 0)
        if derived[5] is not None
        else None,
    )
