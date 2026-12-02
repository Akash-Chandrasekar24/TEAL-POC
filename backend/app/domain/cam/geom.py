"""Geometry for toolpaths, from the built part's mesh (SolidWorks STL, mm).

- slice(): a plane section of the mesh as closed loops, oriented with the material on the LEFT (outer loops CCW, holes CW).
- fit(): a loop of points -> exact primitives (lines and arcs; the mesh's vertices lie on the true surface, so arcs are recovered exactly).
- offset(): primitives offset away from the material by the tool radius (tool-centre path), with convex corners rounded.
- raster helpers for roughing (OpenCV distance transform).
"""
from __future__ import annotations

import math

import cv2
import numpy as np

EPS = 1e-9


# ------------------------------------------------------------------ mesh
def rotate_to(tri: np.ndarray, up: str) -> tuple[np.ndarray, np.ndarray]:
    """Turn the mesh so the given direction ('+z', '-x', ...) points up (+Z). A proper rotation (never a mirror): G2/G3 keep their meaning."""
    R = {"+z": np.eye(3), "-z": np.diag([1.0, -1, -1]),
         "+x": np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]], float), "-x": np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], float),
         "+y": np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], float), "-y": np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)}[up]
    return tri @ R.T, R


_WELDS: list = []          # (mesh, verts, idx): the last few meshes welded (one weld per mesh, not per slice)


def _weld(tri: np.ndarray):
    for m, verts, idx in _WELDS:
        if m is tri:
            return verts, idx
    v = tri.reshape(-1, 3)
    key = np.round(v / 1e-5).astype(np.int64)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    out = (uniq * 1e-5, inv.reshape(-1, 3))
    _WELDS.insert(0, (tri, *out))
    del _WELDS[6:]
    return out


def slice_mesh(tri: np.ndarray, z: float) -> list[np.ndarray]:
    """Closed loops of the section at height z, material on the left. z is nudged off any vertex height."""
    verts, idx = _weld(tri)
    zs = verts[:, 2]
    while np.any(np.abs(zs - z) < 1e-7):
        z += 3e-7
    d = zs[idx] - z                                                           # (n,3)
    above = d > 0
    cross = above.any(1) & (~above).any(1)
    f, dd = idx[cross], d[cross]
    if not len(f):
        return []
    a, b, c = verts[f[:, 0]], verts[f[:, 1]], verts[f[:, 2]]
    n = np.cross(b - a, c - a)
    # every triangle that crosses has exactly two crossing edges: compute all three edges at once, keep the two
    ei, ej = np.array([0, 1, 2]), np.array([1, 2, 0])
    di, dj = dd[:, ei], dd[:, ej]
    hit = (di > 0) != (dj > 0)
    ok = hit.sum(1) == 2
    f, di, dj, hit, n = f[ok], di[ok], dj[ok], hit[ok], n[ok]
    tt = np.where(hit, di / np.where(hit, di - dj, 1.0), 0.0)
    vi, vj = verts[f[:, ei]], verts[f[:, ej]]                                 # (m,3,3)
    pts = (vi + tt[..., None] * (vj - vi))[..., :2]
    lo_k, hi_k = np.minimum(f[:, ei], f[:, ej]), np.maximum(f[:, ei], f[:, ej])
    order = np.argsort(~hit, axis=1, kind="stable")[:, :2]                    # the two crossing edges, in edge order
    r = np.arange(len(f))[:, None]
    p2, k_lo, k_hi = pts[r, order], lo_k[r, order], hi_k[r, order]
    tdir = np.c_[-n[:, 1], n[:, 0]]                                           # material on the left of the travel direction
    flip = ((p2[:, 1] - p2[:, 0]) * tdir).sum(1) < 0
    p2[flip] = p2[flip][:, ::-1]
    k_lo[flip], k_hi[flip] = k_lo[flip][:, ::-1], k_hi[flip][:, ::-1]
    start = list(zip(k_lo[:, 0].tolist(), k_hi[:, 0].tolist()))
    end = list(zip(k_lo[:, 1].tolist(), k_hi[:, 1].tolist()))
    nxt = {s: i for i, s in enumerate(start)}
    loops, used = [], set()
    for i0 in range(len(start)):
        if start[i0] in used:
            continue
        loop, cur = [], i0
        while cur is not None and start[cur] not in used:
            used.add(start[cur])
            loop.append(cur)
            cur = nxt.get(end[cur])
        if len(loop) >= 3:
            arr = p2[loop, 0]
            keep = np.r_[True, np.linalg.norm(np.diff(arr, axis=0), axis=1) > 1e-6]
            arr = drop_collinear(arr[keep])
            if len(arr) >= 3 and abs(area(arr)) > 1e-6:
                loops.append(arr)
    return loops


def drop_collinear(p: np.ndarray, tol: float = 1e-5) -> np.ndarray:
    """Remove points lying on the straight line between their neighbours (a triangle diagonal's crossing lies on the chord: only the
    vertices on the true surface stay, so a circle's points all lie on it)."""
    while len(p) > 3:
        a, b = np.roll(p, 1, 0), np.roll(p, -1, 0)
        ab = b - a
        L = np.linalg.norm(ab, axis=1) + EPS
        dev = np.abs(ab[:, 0] * (p - a)[:, 1] - ab[:, 1] * (p - a)[:, 0]) / L
        between = ((p - a) * ab).sum(1) > 0
        drop = (dev < tol) & between
        drop &= ~np.roll(drop, 1)                                             # never two neighbours at once
        if not drop.any():
            break
        p = p[~drop]
    return p


def area(p: np.ndarray) -> float:
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


# ------------------------------------------------------------------ raster (roughing, gouge checks)
class Grid:
    def __init__(self, lo, hi, res):
        self.lo, self.res = np.asarray(lo, float), float(res)
        self.w, self.h = int(math.ceil((hi[0] - lo[0]) / res)) + 1, int(math.ceil((hi[1] - lo[1]) / res)) + 1

    def mask(self, loops) -> np.ndarray:
        m = np.zeros((self.h, self.w), np.uint8)
        if loops:
            pts = [np.round((lp - self.lo) / self.res * 16).astype(np.int32) for lp in loops]
            cv2.fillPoly(m, pts, 1, lineType=cv2.LINE_8, shift=4)             # even-odd: holes stay empty
        return m

    def disk(self, cx, cy, r) -> np.ndarray:
        m = np.zeros((self.h, self.w), np.uint8)
        c = np.round((np.array([cx, cy]) - self.lo) / self.res * 16).astype(int)
        cv2.circle(m, (int(c[0]), int(c[1])), int(round(r / self.res * 16)), 1, -1, lineType=cv2.LINE_8, shift=4)
        return m

    def distance(self, keep: np.ndarray) -> np.ndarray:
        """mm from every cell to the nearest kept (material) cell."""
        return cv2.distanceTransform((keep == 0).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE) * self.res

    def at(self, img: np.ndarray, pts: np.ndarray) -> np.ndarray:
        ij = np.round((np.asarray(pts) - self.lo) / self.res).astype(int)
        ij[:, 0] = ij[:, 0].clip(0, self.w - 1)
        ij[:, 1] = ij[:, 1].clip(0, self.h - 1)
        return img[ij[:, 1], ij[:, 0]]

    def iso_loops(self, dist: np.ndarray, level: float, tol: float = 0.0) -> list[np.ndarray]:
        """Closed curves where dist == level (tool-centre loops for roughing), in mm, simplified to tol mm (at least half a cell)."""
        m = (dist >= level).astype(np.uint8)
        cs, _ = cv2.findContours(m, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        out = []
        for c in cs:
            c = cv2.approxPolyDP(c, max(0.5, tol / self.res), True).reshape(-1, 2)
            if len(c) >= 3:
                out.append(c * self.res + self.lo)
        return out


# ------------------------------------------------------------------ exact primitives
# a primitive: ("L", p0, p1) or ("A", p0, p1, centre, ccw: bool)
def _circle(pts: np.ndarray):
    x, y = pts[:, 0], pts[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    sol, *_ = np.linalg.lstsq(A, x * x + y * y, rcond=None)
    cx, cy = sol[0], sol[1]
    r = math.sqrt(max(sol[2] + cx * cx + cy * cy, 0))
    return np.array([cx, cy]), r


_FITS: dict = {}


def fit(loop: np.ndarray, tol: float = 0.003, min_arc_pts: int = 4) -> list[tuple]:
    """Closed loop -> lines and arcs within tol (mm). Starts at the sharpest corner so no arc is split by the start.
    A wall that runs through many heights gives the same loop at each: it is fitted once."""
    key = (len(loop), tol, np.round(loop, 6).tobytes())
    if key not in _FITS:
        if len(_FITS) > 4000:
            _FITS.clear()
        _FITS[key] = _fit(loop, tol, min_arc_pts)
    return list(_FITS[key])


def _arc_ok(p, i, j, tol):
    seg = p[i:j + 1]
    c, r = _circle(seg)
    if r > 5000 or np.max(np.abs(np.linalg.norm(seg - c, axis=1) - r)) > tol:
        return None
    v = seg - c
    steps = np.diff(np.unwrap(np.arctan2(v[:, 1], v[:, 0])))
    if not (np.all(steps > 1e-6) or np.all(steps < -1e-6)) or np.max(np.abs(steps)) > math.radians(46):
        return None
    return c, r, bool(steps[0] > 0)


def _fit(loop, tol, min_arc_pts):
    p = loop
    n = len(p)
    d1 = np.roll(p, -1, 0) - p
    d0 = p - np.roll(p, 1, 0)
    turn = np.abs(np.arctan2(d0[:, 0] * d1[:, 1] - d0[:, 1] * d1[:, 0], (d0 * d1).sum(1)))
    p = np.roll(p, -int(np.argmax(turn)), 0)
    p = np.vstack([p, p[:1]])
    prims, i = [], 0
    while i < n:
        best = None
        j = i + min_arc_pts - 1
        if j <= n and (res := _arc_ok(p, i, j, tol)):                         # grow the arc: double while it holds, then halve back
            best, step = (j, *res), 1
            while j + step <= n and (res := _arc_ok(p, i, j + step, tol)):
                j += step
                best = (j, *res)
                step *= 2
            hi = min(j + step, n + 1)
            while hi - j > 1:
                mid = (j + hi) // 2
                if res := _arc_ok(p, i, mid, tol):
                    j, best = mid, (mid, *res)
                else:
                    hi = mid
        if best:
            j, c, r, ccw = best
            prims.append(("A", p[i].copy(), p[j].copy(), c, ccw))
            i = j
            continue
        j = i + 1                                                             # a line: extend while the points stay on it
        while j + 1 <= n:
            a, b = p[i], p[j + 1]
            L = np.linalg.norm(b - a)
            if L < EPS:
                break
            nrm = np.array([-(b - a)[1], (b - a)[0]]) / L
            if np.max(np.abs((p[i:j + 2] - a) @ nrm)) > tol:
                break
            j += 1
        prims.append(("L", p[i].copy(), p[j].copy()))
        i = j
    return prims


def _tangent(pr, at_end: bool) -> np.ndarray:
    if pr[0] == "L":
        d = pr[2] - pr[1]
    else:
        q = pr[2] if at_end else pr[1]
        r = q - pr[3]
        d = np.array([-r[1], r[0]]) if pr[4] else np.array([r[1], -r[0]])
    return d / (np.linalg.norm(d) + EPS)


def _offset_one(pr, d: float):
    """Shift one primitive to the right of its travel (away from the material) by d. None when an arc collapses (tool too large)."""
    if pr[0] == "L":
        t = _tangent(pr, False)
        nrm = np.array([t[1], -t[0]])
        return ("L", pr[1] + d * nrm, pr[2] + d * nrm)
    c, ccw = pr[3], pr[4]
    r = np.linalg.norm(pr[1] - c)
    r2 = r + d if ccw else r - d                                              # CCW (material inside the arc) grows; CW (a hole, an inside corner) shrinks
    if r2 <= 1e-4:
        return None
    k = r2 / r
    return ("A", c + (pr[1] - c) * k, c + (pr[2] - c) * k, c, ccw)


def _intersect(a, b, near: np.ndarray):
    """The crossing of two primitives' supporting line/circle nearest to `near` (None if they do not meet)."""
    def shapes(pr):
        return ("L", pr[1], pr[2] - pr[1]) if pr[0] == "L" else ("C", pr[3], np.linalg.norm(pr[1] - pr[3]))
    A, B = shapes(a), shapes(b)
    pts = []
    if A[0] == "L" and B[0] == "L":
        M = np.array([A[2], -B[2]]).T
        if abs(np.linalg.det(M)) > 1e-12:
            t = np.linalg.solve(M, B[1] - A[1])
            pts.append(A[1] + t[0] * A[2])
    elif A[0] == "C" and B[0] == "C":
        c0, r0, c1, r1 = A[1], A[2], B[1], B[2]
        dd = np.linalg.norm(c1 - c0)
        if EPS < dd <= r0 + r1 and dd >= abs(r0 - r1):
            aa = (r0 * r0 - r1 * r1 + dd * dd) / (2 * dd)
            h = math.sqrt(max(r0 * r0 - aa * aa, 0))
            m = c0 + aa * (c1 - c0) / dd
            perp = np.array([-(c1 - c0)[1], (c1 - c0)[0]]) / dd
            pts += [m + h * perp, m - h * perp]
    else:
        L, C = (A, B) if A[0] == "L" else (B, A)
        p, v = L[1], L[2]
        f = p - C[1]
        qa, qb, qc = v @ v, 2 * f @ v, f @ f - C[2] ** 2
        disc = qb * qb - 4 * qa * qc
        if disc >= 0 and qa > EPS:
            for s in (-1, 1):
                pts.append(p + (-qb + s * math.sqrt(disc)) / (2 * qa) * v)
    if not pts:
        return None
    return min(pts, key=lambda q: np.linalg.norm(q - near))


def _with_end(pr, start=None, end=None):
    if pr[0] == "L":
        return ("L", pr[1] if start is None else start, pr[2] if end is None else end)
    return ("A", pr[1] if start is None else start, pr[2] if end is None else end, pr[3], pr[4])


def _offset_pass(prims, d):
    off = [_offset_one(p, d) for p in prims]
    if any(o is None for o in off):
        return None
    n = len(off)
    out = [list(o) for o in off]
    joins = []
    for k in range(n):
        a, b = prims[k], prims[(k + 1) % n]
        ta, tb = _tangent(a, True), _tangent(b, False)
        cross = ta[0] * tb[1] - ta[1] * tb[0]
        shared = np.linalg.norm(a[2] - b[1]) < 1e-6
        if shared and abs(cross) < 0.02 and ta @ tb > 0:                      # tangent: the offsets meet (close enough)
            joins.append(None)
            continue
        if shared and cross > 0:                                              # turning left around the material = convex corner: round it
            joins.append(("A", out[k][2].copy(), out[(k + 1) % n][1].copy(), a[2].copy(), True))
            continue
        q = _intersect(off[k], off[(k + 1) % n], (a[2] + b[1]) / 2)           # inside corner (or a removed piece): trim both to their crossing
        if q is None or np.linalg.norm(q - (a[2] + b[1]) / 2) > 4 * d + np.linalg.norm(a[2] - b[1]) + 1:   # (nearly) parallel: bridge them (the
            joins.append(("L", out[k][2].copy(), out[(k + 1) % n][1].copy()))  # distance check afterwards decides whether it is safe)
            continue
        out[k][2] = q
        out[(k + 1) % n][1] = q
        joins.append(None)
    bad = set()
    for k, (o, p) in enumerate(zip(out, prims)):                              # a trimmed piece that now runs backwards was swallowed
        if o[0] == "L":
            if (o[2] - o[1]) @ (p[2] - p[1]) <= 1e-9:
                bad.add(k)
        else:
            sw0 = arc_sweep(("A", p[1], p[2], p[3], p[4]))
            sw1 = arc_sweep(tuple(o))
            if abs(sw0) < 2 * math.pi - 1e-6 and (sw1 * sw0 <= 0 or abs(sw1) > abs(sw0) + 1e-6):
                bad.add(k)
    return out, joins, bad


def offset(prims: list[tuple], d: float) -> list[tuple] | None:
    """Tool-centre path at distance d from a closed loop of primitives (material on the left). Convex corners get an arc of radius d;
    inside corners are trimmed to the crossing. None when the tool does not fit (an arc collapses or a crossing is missing)."""
    prims = [p for p in prims if _offset_one(p, d) is not None]               # an inside arc smaller than the tool is swallowed by its corner
    if not prims:
        return None
    for _ in range(len(prims)):                                               # drop pieces an inside corner swallows, then join their neighbours
        res = _offset_pass(prims, d)
        if res is None:
            return None
        out, joins, bad = res
        if not bad:
            break
        prims = [p for k, p in enumerate(prims) if k not in bad]
        if not prims:
            return None
    else:
        return None
    path = []
    for k in range(len(out)):
        path.append(tuple(out[k]))
        if joins[k]:
            path.append(joins[k])
    for k in range(len(path)):                                                # close tiny gaps left by "tangent" joins
        nxt = path[(k + 1) % len(path)]
        path[k] = _with_end(path[k], end=nxt[1])
    return path


def sample(prims: list[tuple], step: float = 0.05) -> np.ndarray:
    pts = []
    for pr in prims:
        if pr[0] == "L":
            L = np.linalg.norm(pr[2] - pr[1])
            k = max(1, int(L / step))
            pts.append(pr[1] + np.outer(np.arange(k) / k, pr[2] - pr[1]))
        else:
            pts.append(arc_points(pr, step)[:-1])
    return np.vstack(pts) if pts else np.zeros((0, 2))


def arc_sweep(pr) -> float:
    c = pr[3]
    a0 = math.atan2(*(pr[1] - c)[::-1])
    a1 = math.atan2(*(pr[2] - c)[::-1])
    sw = (a1 - a0) % (2 * math.pi) if pr[4] else -((a0 - a1) % (2 * math.pi))
    if abs(sw) < 1e-9 and np.linalg.norm(pr[1] - pr[2]) < 1e-6:
        sw = 2 * math.pi if pr[4] else -2 * math.pi                           # a full circle
    return sw


def arc_points(pr, step: float = 0.05) -> np.ndarray:
    c = pr[3]
    r = np.linalg.norm(pr[1] - c)
    a0 = math.atan2(*(pr[1] - c)[::-1])
    sw = arc_sweep(pr)
    k = max(2, int(abs(sw) * r / step) + 1)
    t = a0 + np.linspace(0, sw, k)
    return c + r * np.c_[np.cos(t), np.sin(t)]


def min_distance(points: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Distance from each point to a closed polyline (vectorised, in chunks)."""
    a, b = poly, np.roll(poly, -1, 0)
    ab = b - a
    L2 = (ab * ab).sum(1) + EPS
    out = np.empty(len(points))
    for s in range(0, len(points), 512):
        P = points[s:s + 512, None, :]
        t = (((P - a) * ab).sum(2) / L2).clip(0, 1)
        q = a + t[..., None] * ab
        out[s:s + 512] = np.sqrt(((P - q) ** 2).sum(2)).min(1)
    return out


def distance_to(points: np.ndarray, prims: list[tuple]) -> np.ndarray:
    """Exact distance from each point to a loop of lines and arcs."""
    out = np.full(len(points), np.inf)
    for pr in prims:
        a, b = pr[1], pr[2]
        if pr[0] == "L":
            ab = b - a
            t = (((points - a) @ ab) / (ab @ ab + EPS)).clip(0, 1)
            d = np.linalg.norm(points - (a + t[:, None] * ab), axis=1)
        else:
            c = pr[3]
            r = np.linalg.norm(a - c)
            v = points - c
            ang = np.arctan2(v[:, 1], v[:, 0])
            a0 = math.atan2(*(a - c)[::-1])
            sw = arc_sweep(pr)
            rel = (ang - a0) % (2 * math.pi) if sw > 0 else (a0 - ang) % (2 * math.pi)
            on = rel <= abs(sw) + 1e-9
            d = np.where(on, np.abs(np.linalg.norm(v, axis=1) - r),
                         np.minimum(np.linalg.norm(points - a, axis=1), np.linalg.norm(points - b, axis=1)))
        out = np.minimum(out, d)
    return out


def raster_offset(prims: list[tuple], d: float, max_cells: float = 2.5e7) -> tuple[list[np.ndarray], float]:
    """Fallback tool-centre loops at distance d from a loop the exact offset cannot do (narrow spots): a fine local raster, as
    straight lines. Returns (loops, cell size): the path is exact to about one cell."""
    pts = sample(prims, 0.01)
    lo, hi = pts.min(0) - d - 2, pts.max(0) + d + 2
    res = max(0.02, math.sqrt((hi - lo).prod() / max_cells))
    g = Grid(lo, hi, res)
    inside = g.mask([pts])
    material = inside if area(pts) > 0 else 1 - inside
    dist = g.distance(material)
    out = []
    for lp in g.iso_loops(dist, d):
        lp = cv2.approxPolyDP(np.round((lp - g.lo) / res * 64).astype(np.int32).reshape(-1, 1, 2), 0.25 * 64, True).reshape(-1, 2) / 64 * res + g.lo
        if len(lp) >= 3 and np.abs(distance_to(lp, prims) - d).max() < 3 * res:
            out.append(lp)
    return out, res


def concave_radii(prims: list[tuple]) -> list[float]:
    """Inside-corner radii of a loop (material on the left): CW arcs, and 0 for each sharp inside corner."""
    out = [float(np.linalg.norm(p[1] - p[3])) for p in prims if p[0] == "A" and not p[4]]
    for k in range(len(prims)):
        ta, tb = _tangent(prims[k], True), _tangent(prims[(k + 1) % len(prims)], False)
        if ta[0] * tb[1] - ta[1] * tb[0] < -0.02:
            out.append(0.0)
    return out


def full_circle(prims: list[tuple]) -> tuple | None:
    """(centre, radius) when the loop is one circle (a hole as the mesh shows it)."""
    arcs = [p for p in prims if p[0] == "A"]
    if not arcs or any(p[0] != "A" for p in prims):
        return None
    c0 = arcs[0][3]
    r0 = np.linalg.norm(arcs[0][1] - c0)
    if all(np.linalg.norm(p[3] - c0) < 0.01 and abs(np.linalg.norm(p[1] - p[3]) - r0) < 0.01 for p in arcs):
        return c0, float(r0)
    return None
