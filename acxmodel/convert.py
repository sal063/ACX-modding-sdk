"""Matrix, axis, winding and unit conventions -- decided once, here.

**Matrices are row-major with the translation in row 3**, and vectors multiply
on the left: `v' = v * M`. `sub_1F0F5C` (`0x1f0f5c`) builds a locator's
transform as

    M = I;  M = M * Rx;  M = M * Ry;  M = M * Rz;   M[12..14] = position;

-- translation into the fourth row, rotations composed by right-multiplication.
The matrix palette uses the same layout, which the bind-pose check confirms:
accumulating `local` down the parent chain and inverting reproduces the stored
inverse bind for **3,516 of 3,516 bones to within 7.3e-5**, while treating
`local` as already-world is out by up to 260 units.

glTF and Blender are column-major with `v' = M * v`, so every matrix leaving
here is transposed exactly once.

**Axes: the game is already glTF's convention, +X right, +Y up, -Z forward.**
Measured, not assumed. On `FIG02P.PMD` (the F-22):

    bone LFL1 (left flap)  x = -23.77      so +X is starboard
    bone RFL1 (right flap) x = +23.77
    z = -67.7 slice        half-width 2.3   a point: the nose
    z = +15.0              ELVL / ELVR      the stabilators
    z = +11.1              ABEFF            the afterburner

Nose at -Z, tail at +Z, right at +X, up at +Y -- that is exactly OpenGL/glTF.
So `to_gltf_*` does not rotate anything. Blender is Z-up, but its glTF importer
performs the Y-up to Z-up step itself, so applying one here as well would rotate
the model twice; `BLENDER_AXIS` exists for the add-on, which reads `.PMD` files
directly and gets no such help.

**Winding is clockwise.** `cross(v1-v0, v2-v0)` points *opposite* to the stored
vertex normal in **7,384 of 7,384** triangles measured across seven aircraft --
not most, all. The game draws with CW front faces; glTF, OBJ and Blender all
want CCW, so exporters reverse the index order. `flip_winding` is the one place
that happens.

**Units.** Positions are model units, exported unchanged by default. Terrain
multiplies by `MODEL_SCALE` (512) to reach world units; aircraft do not.
`METRES_PER_UNIT` is a measurement offered to `--scale`, not a fact the game
states anywhere.
"""

from __future__ import annotations

import numpy as np

MODEL_SCALE = 512.0        # model units -> world units, for terrain

# FIG02P.PMD (F-22A) is 93.2 model units nose to tail and 67.8 across. The real
# aircraft is 18.92 m long and 13.56 m in span: 0.203 and 0.200 m per unit, and
# the two axes agreeing to 1.5% is what makes this a measurement rather than a
# guess. Only ever applied when the caller asks.
METRES_PER_UNIT = 0.2

# Game -> glTF is the identity; see the module docstring.
GLTF_AXIS = np.eye(4)

# Game -> Blender: +Y up becomes +Z up. Row-vector matrix, determinant +1, so
# it changes neither handedness nor winding.
BLENDER_AXIS = np.array([[1.0, 0.0, 0.0, 0.0],
                         [0.0, 0.0, 1.0, 0.0],
                         [0.0, -1.0, 0.0, 0.0],
                         [0.0, 0.0, 0.0, 1.0]], np.float64)


def flip_winding(indices: np.ndarray) -> np.ndarray:
    """(T, 3) game triangles -> CCW-front triangles. See the docstring."""
    out = np.asarray(indices).copy()
    out[:, [1, 2]] = out[:, [2, 1]]
    return out


# -- glTF target (game axes unchanged) --------------------------------------

def to_gltf_matrix(m: np.ndarray, scale: float = 1.0) -> np.ndarray:
    """Row-major game matrix -> column-major glTF matrix."""
    out = np.array(m, np.float64).T
    if scale != 1.0:
        out[:3, 3] *= scale
    return out


def to_gltf_points(p: np.ndarray, scale: float = 1.0) -> np.ndarray:
    p = np.asarray(p, np.float32)
    return (p * scale).astype(np.float32) if scale != 1.0 else p.astype(np.float32)


def to_gltf_vectors(v: np.ndarray) -> np.ndarray:
    return np.asarray(v, np.float32)


def to_gltf_quaternion(q: np.ndarray) -> np.ndarray:
    return np.atleast_2d(np.asarray(q, np.float64)).astype(np.float32)


# -- Blender target (Y-up -> Z-up), for the add-on's direct reader ----------

def to_blender_points(p: np.ndarray, scale: float = 1.0) -> np.ndarray:
    p = np.asarray(p, np.float64)
    out = np.empty_like(p)
    out[:, 0] = p[:, 0]
    out[:, 1] = -p[:, 2]
    out[:, 2] = p[:, 1]
    return (out * scale) if scale != 1.0 else out


def to_blender_quaternion(q: np.ndarray) -> np.ndarray:
    """xyzw in game axes -> wxyz in Blender axes (Blender stores W first)."""
    q = np.atleast_2d(np.asarray(q, np.float64))
    out = np.empty_like(q)
    out[:, 0] = q[:, 3]
    out[:, 1] = q[:, 0]
    out[:, 2] = -q[:, 2]
    out[:, 3] = q[:, 1]
    return out


def to_blender_matrix(m: np.ndarray, scale: float = 1.0) -> np.ndarray:
    a = BLENDER_AXIS
    out = a.T @ np.asarray(m, np.float64).T @ np.linalg.inv(a.T)
    if scale != 1.0:
        out[:3, 3] *= scale
    return out


# -- decomposition ----------------------------------------------------------

def decompose(m: np.ndarray):
    """Row-major game matrix -> (translation, quaternion xyzw, scale), game axes."""
    t = np.array(m[3, :3], np.float64)
    basis = np.array(m[:3, :3], np.float64)     # rows are the transformed axes
    s = np.linalg.norm(basis, axis=1)
    s = np.where(s < 1e-12, 1.0, s)
    r = basis / s[:, None]
    if np.linalg.det(r) < 0:
        s[0] = -s[0]
        r[0] = -r[0]
    return t, _matrix_to_quat(r), s


def _matrix_to_quat(r: np.ndarray) -> np.ndarray:
    m = r.T                                     # to the column convention
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0.0:
        s = np.sqrt(tr + 1.0) * 2.0
        w, x, y, z = (0.25 * s, (m[2, 1] - m[1, 2]) / s,
                      (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s)
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        w, x, y, z = ((m[2, 1] - m[1, 2]) / s, 0.25 * s,
                      (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s)
    elif m[1, 1] > m[2, 2]:
        s = np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        w, x, y, z = ((m[0, 2] - m[2, 0]) / s, (m[0, 1] + m[1, 0]) / s,
                      0.25 * s, (m[1, 2] + m[2, 1]) / s)
    else:
        s = np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        w, x, y, z = ((m[1, 0] - m[0, 1]) / s, (m[0, 2] + m[2, 0]) / s,
                      (m[1, 2] + m[2, 1]) / s, 0.25 * s)
    q = np.array([x, y, z, w], np.float64)
    n = np.linalg.norm(q)
    return q / n if n > 1e-12 else np.array([0.0, 0.0, 0.0, 1.0])


def quat_to_matrix(q) -> np.ndarray:
    """xyzw -> 4x4 row-major rotation, row-vector convention."""
    x, y, z, w = np.asarray(q, np.float64)
    m = np.eye(4)
    m[0, :3] = (1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w))
    m[1, :3] = (2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w))
    m[2, :3] = (2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y))
    return m


def compose(t, q, s=(1.0, 1.0, 1.0)) -> np.ndarray:
    """(translation, quaternion xyzw, scale) -> row-major game matrix."""
    m = quat_to_matrix(q)
    m[:3, :3] *= np.asarray(s, np.float64)[:, None]
    m[3, :3] = t
    return m
