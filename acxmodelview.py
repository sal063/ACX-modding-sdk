#!/usr/bin/env python3
"""A 3D viewer for Ace Combat X aircraft.

    python tools/acxmodelview.py game
    python tools/acxmodelview.py game --fig 2
    python tools/acxmodelview.py game --selftest      needs no display
    python tools/acxmodelview.py                      no path: reuses the
                                                        last folder you
                                                        picked, or asks

Left drag orbits, right drag or middle drag pans, wheel dollies. The right-hand
panel lists the draw batches with their vertex type and decoded material flags,
which is the thing to look at when something renders wrong.

Skinning is done the way the engine does it: `palette[i] = inverseBind[i] *
animated[i]` (`sub_1E24D8`), uploaded per batch, up to eight bones. Winding is
reversed on upload because the game draws CW front faces -- see
`acxmodel/convert.py`.

Needs PySide6 and numpy. The library underneath (`acxmodel`) needs neither
beyond numpy, so a headless export never imports Qt.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from acxmodel import Archive                       # noqa: E402
from acxmodel import convert, pdw as pdw_mod        # noqa: E402
from acxmodel import pmd as pmd_mod, scene          # noqa: E402

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLShader,
                                  QOpenGLShaderProgram, QOpenGLTexture,
                                  QOpenGLVertexArrayObject)
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
    HAVE_QT = True
except ImportError:                                  # noqa: BLE001
    HAVE_QT = False


VERT = """
#version 330 core
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNrm;
layout(location=2) in vec2 aUV;
layout(location=3) in vec4 aJoint;
layout(location=4) in vec4 aWeight;
uniform mat4 uViewProj;
uniform mat4 uBones[40];
uniform int  uSkinned;
out vec3 vNrm;
out vec2 vUV;
void main() {
    vec4 p = vec4(aPos, 1.0);
    vec3 n = aNrm;
    if (uSkinned == 1) {
        mat4 m = uBones[int(aJoint.x)] * aWeight.x
               + uBones[int(aJoint.y)] * aWeight.y
               + uBones[int(aJoint.z)] * aWeight.z
               + uBones[int(aJoint.w)] * aWeight.w;
        p = m * p;
        n = mat3(m) * n;
    }
    vNrm = n;
    vUV = aUV;
    gl_Position = uViewProj * p;
}
"""

FRAG = """
#version 330 core
in vec3 vNrm;
in vec2 vUV;
uniform sampler2D uTex;
uniform int   uHasTex;
uniform int   uUnlit;
uniform int   uWire;
uniform vec4  uTint;
uniform float uCutoff;
out vec4 oColor;
void main() {
    vec4 c = uHasTex == 1 ? texture(uTex, vUV) : vec4(0.75, 0.76, 0.80, 1.0);
    c *= uTint;
    if (c.a < uCutoff) discard;
    if (uWire == 1) { oColor = vec4(0.2, 0.9, 0.6, 1.0); return; }
    if (uUnlit == 0) {
        // Two-sided: the game's meshes are open shells and the engine does not
        // cull, so a backface must light as if its normal were flipped.
        vec3 n = normalize(vNrm);
        if (!gl_FrontFacing) n = -n;
        float d = max(dot(n, normalize(vec3(0.4, 0.75, 0.55))), 0.0);
        float b = max(dot(n, normalize(vec3(-0.5, -0.2, -0.6))), 0.0);
        c.rgb *= (0.30 + 0.60 * d + 0.12 * b);
    }
    oColor = c;
}
"""

LINE_VERT = """
#version 330 core
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aCol;
uniform mat4 uViewProj;
out vec3 vCol;
void main() { vCol = aCol; gl_Position = uViewProj * vec4(aPos, 1.0); }
"""

LINE_FRAG = """
#version 330 core
in vec3 vCol; out vec4 oColor;
void main() { oColor = vec4(vCol, 1.0); }
"""


# -- maths ------------------------------------------------------------------

def perspective(fovy, aspect, znear, zfar):
    f = 1.0 / np.tan(np.radians(fovy) / 2.0)
    m = np.zeros((4, 4), np.float32)
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (zfar + znear) / (znear - zfar)
    m[2, 3] = 2 * zfar * znear / (znear - zfar)
    m[3, 2] = -1.0
    return m


def look_at(eye, target, up):
    f = target - eye
    f = f / np.linalg.norm(f)
    s = np.cross(f, up)
    n = np.linalg.norm(s)
    s = s / n if n > 1e-8 else np.array([1.0, 0, 0])
    u = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m


def skin_palette(model, locals_):
    """`palette[i] = inverseBind[i] * animatedWorld[i]`, as `sub_1E24D8` builds it."""
    world = []
    for b, lm in zip(model.bones, locals_):
        world.append(lm if b.parent < 0 else lm @ world[b.parent])
    return [b.inverse_bind @ w for b, w in zip(model.bones, world)], world


# -- GL view ----------------------------------------------------------------

class View(QOpenGLWidget if HAVE_QT else object):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = None
        self.prog = None
        self.line_prog = None
        self.batches = []
        self.textures = {}
        self.yaw, self.pitch, self.dist = 38.0, 22.0, 3.0
        self.centre = np.zeros(3, np.float32)
        self.pan = np.zeros(3, np.float32)
        self.last = None
        self.show_sockets = True
        self.show_bones = False
        self.show_conditional = False
        self.wireframe = False
        self.textured = True
        self.selected = -1
        self.palette = None
        self.world = None
        self._lines = None
        self._line_vbo = None
        self._line_n = 0
        # -- editing
        self.pick = None            # ("socket", i) | ("bone", i) | None
        self.on_pick = None         # callback(kind, index)
        self.on_drag = None         # callback(kind, index, delta) in world units
        self.axis = None            # 0, 1, 2 or None -- constrain a drag
        self._dragging = None
        self.setFocusPolicy(QtCore.Qt.StrongFocus if HAVE_QT else 0)
        self.setMinimumSize(560, 400)
        if HAVE_QT:
            fmt = QtGui.QSurfaceFormat()
            fmt.setVersion(3, 3)
            fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
            fmt.setDepthBufferSize(24)
            fmt.setSamples(4)
            self.setFormat(fmt)

    # -- setup
    def initializeGL(self):
        from OpenGL import GL
        self.GL = GL
        self.prog = QOpenGLShaderProgram(self)
        self.prog.addShaderFromSourceCode(QOpenGLShader.Vertex, VERT)
        self.prog.addShaderFromSourceCode(QOpenGLShader.Fragment, FRAG)
        if not self.prog.link():
            raise RuntimeError("shader link failed: " + self.prog.log())
        self.line_prog = QOpenGLShaderProgram(self)
        self.line_prog.addShaderFromSourceCode(QOpenGLShader.Vertex, LINE_VERT)
        self.line_prog.addShaderFromSourceCode(QOpenGLShader.Fragment, LINE_FRAG)
        self.line_prog.link()
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_MULTISAMPLE)
        if self.model is not None:
            self._upload()

    def set_model(self, model):
        self.model = model
        self.selected = -1
        self.pick = None
        self.axis = None
        self._dragging = None
        lo, hi = model.bounds()
        self.centre = ((lo + hi) / 2).astype(np.float32)
        self.dist = float(max(np.linalg.norm(hi - lo), 1.0)) * 1.4
        self.pan[:] = 0
        self.set_pose(None)
        if self.prog is not None:
            self.makeCurrent()
            self._upload()
            self.doneCurrent()
        self.update()

    def set_pose(self, clip, frame=0.0):
        if self.model is None:
            return
        locals_ = ([b.local for b in self.model.bones] if clip is None
                   else clip.pose(frame))
        self.palette, self.world = skin_palette(self.model, locals_)
        self._lines = None
        self.update()

    def _upload(self):
        from OpenGL import GL
        for b in self.batches:
            b["vao"].destroy()
        self.batches = []
        for t in self.textures.values():
            t.destroy()
        self.textures = {}

        m = self.model
        if m.texture is not None:
            for sub in m.texture.images:
                # sub.rgba() is already top-down (row 0 = the image's top row,
                # same as pdw.write_png()), and so are the mesh's raw UVs --
                # export/obj.py's `1.0 - v` flip only makes sense if V=0 means
                # "top" in the source data, and export/gltf.py passes UVs
                # through unflipped for the same reason. QOpenGLTexture(QImage)
                # does not flip on upload (it just forwards to setData()), so
                # flipping here put the texture a half-turn out of sync with
                # every batch whose UV islands aren't symmetric about V=0.5 --
                # that's the "rotated" look. Upload as decoded, no flip.
                img = QtGui.QImage(bytes(sub.rgba()), sub.width, sub.height,
                                   QtGui.QImage.Format_RGBA8888)
                tex = QOpenGLTexture(img)
                tex.setMinificationFilter(QOpenGLTexture.LinearMipMapLinear)
                tex.setMagnificationFilter(QOpenGLTexture.Linear)
                tex.setWrapMode(QOpenGLTexture.Repeat)
                self.textures[sub.index] = tex

        for i, sm in enumerate(m.meshes):
            nv = len(sm.positions)
            nrm = sm.normals if sm.normals is not None else np.zeros((nv, 3), np.float32)
            uv = sm.uvs if sm.uvs is not None else np.zeros((nv, 2), np.float32)
            data = np.hstack([sm.positions.astype(np.float32),
                              nrm.astype(np.float32),
                              uv.astype(np.float32),
                              sm.joints.astype(np.float32),
                              sm.weights.astype(np.float32)]).astype(np.float32)
            idx = convert.flip_winding(sm.indices).astype(np.uint32).reshape(-1)

            vao = QOpenGLVertexArrayObject()
            vao.create()
            vao.bind()
            vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            vbo.create()
            vbo.bind()
            vbo.allocate(data.tobytes(), data.nbytes)
            stride = 16 * 4
            for loc, size, off in ((0, 3, 0), (1, 3, 3), (2, 2, 6),
                                   (3, 4, 8), (4, 4, 12)):
                GL.glEnableVertexAttribArray(loc)
                GL.glVertexAttribPointer(loc, size, GL.GL_FLOAT, GL.GL_FALSE,
                                         stride, ctypes.c_void_p(off * 4))
            ibo = QOpenGLBuffer(QOpenGLBuffer.IndexBuffer)
            ibo.create()
            ibo.bind()
            ibo.allocate(idx.tobytes(), idx.nbytes)
            vao.release()
            self.batches.append({"vao": vao, "vbo": vbo, "ibo": ibo,
                                 "n": len(idx), "sm": sm, "i": i})
        print(f"[acxmodelview] uploaded {len(self.batches)} batch(es), "
              f"{sum(b['n'] for b in self.batches)} indices, "
              f"{len(self.textures)} texture(s)")

    # -- camera
    def _view_proj(self):
        y, p = np.radians(self.yaw), np.radians(self.pitch)
        eye = self.centre + self.pan + self.dist * np.array(
            [np.cos(p) * np.sin(y), np.sin(p), np.cos(p) * np.cos(y)], np.float32)
        v = look_at(eye, self.centre + self.pan, np.array([0, 1, 0], np.float32))
        aspect = max(self.width(), 1) / max(self.height(), 1)
        far = max(self.dist * 6.0, 100.0)
        return perspective(42.0, aspect, max(self.dist * 0.002, 0.02), far) @ v

    def paintGL(self):
        GL = self.GL
        GL.glClearColor(0.10, 0.11, 0.14, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        if self.model is None or self.prog is None:
            return
        vp = self._view_proj()

        self.prog.bind()
        self.prog.setUniformValue1i(self.prog.uniformLocation("uSkinned"), 1)
        self._set_mat(self.prog, "uViewProj", vp)
        if self.palette:
            for i, pm in enumerate(self.palette[:40]):
                self._set_mat(self.prog, f"uBones[{i}]",
                              np.ascontiguousarray(pm.T, np.float32))

        GL.glEnable(GL.GL_DEPTH_TEST)
        for b in sorted(self.batches, key=lambda x: x["sm"].material.blended):
            sm = b["sm"]
            if sm.material.conditional and not self.show_conditional:
                continue
            mat = sm.material
            if mat.blended:
                GL.glEnable(GL.GL_BLEND)
                GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
                GL.glDepthMask(GL.GL_FALSE)
            else:
                GL.glDisable(GL.GL_BLEND)
                GL.glDepthMask(GL.GL_TRUE)
            tex = self.textures.get(mat.subimage) if self.textured else None
            if tex is None and self.textured:
                tex = next(iter(self.textures.values()), None)
            hi = (self.selected == b["i"])
            self.prog.setUniformValue1i(self.prog.uniformLocation("uHasTex"),
                                        1 if tex else 0)
            self.prog.setUniformValue1i(self.prog.uniformLocation("uUnlit"),
                                        1 if mat.unlit else 0)
            self.prog.setUniformValue1i(self.prog.uniformLocation("uWire"),
                                        1 if (self.wireframe or hi) else 0)
            self.prog.setUniformValue1f(self.prog.uniformLocation("uCutoff"),
                                        (1.0 / 255.0) if mat.alpha_tested else 0.0)
            self.prog.setUniformValue(self.prog.uniformLocation("uTint"),
                                      QtGui.QVector4D(1.0, 1.0, 1.0, 1.0))
            if tex:
                tex.bind(0)
                self.prog.setUniformValue1i(self.prog.uniformLocation("uTex"), 0)
            GL.glPolygonMode(GL.GL_FRONT_AND_BACK,
                             GL.GL_LINE if (self.wireframe or hi) else GL.GL_FILL)
            b["vao"].bind()
            GL.glDrawElements(GL.GL_TRIANGLES, b["n"], GL.GL_UNSIGNED_INT, None)
            b["vao"].release()
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
        GL.glDepthMask(GL.GL_TRUE)
        GL.glDisable(GL.GL_BLEND)
        self.prog.release()

        if self.show_sockets or self.show_bones:
            self._draw_lines(vp)

    def _set_mat(self, prog, name, m):
        loc = prog.uniformLocation(name)
        if loc >= 0:
            prog.setUniformValue(loc, QtGui.QMatrix4x4(
                *np.ascontiguousarray(m, np.float32).reshape(-1)))

    def handles(self):
        """Every draggable point in world space: (kind, index, position)."""
        out = []
        m, world = self.model, self.world
        if m is None or not world:
            return out
        if self.show_bones:
            for b in m.bones:
                out.append(("bone", b.index, world[b.index][3, :3]))
        if self.show_sockets:
            for i, s in enumerate(m.sockets):
                base = world[s.bone] if s.bone < len(world) else np.eye(4)
                out.append(("socket", i, (s.matrix @ base)[3, :3]))
        return out

    def _build_lines(self):
        segs = []
        m, world = self.model, self.world
        picked = self.pick or (None, None)
        if self.show_bones and world:
            for b in m.bones:
                if b.parent < 0:
                    continue
                a = world[b.parent][3, :3]
                c = world[b.index][3, :3]
                segs.append((a, c, (1.0, 0.72, 0.2)))
            for b in m.bones:
                w = world[b.index]
                p = w[3, :3]
                hot = picked == ("bone", b.index)
                d = max(self.dist * (0.02 if hot else 0.008), 0.05)
                for ax, col in (((d, 0, 0), (1, .3, .3)),
                                ((0, d, 0), (.3, 1, .3)),
                                ((0, 0, d), (.4, .6, 1))):
                    segs.append((p, p + np.array(ax),
                                 (1, 1, 1) if hot else col))
        if self.show_sockets:
            L = max(self.dist * 0.03, 0.4)
            for i, s in enumerate(m.sockets):
                base = world[s.bone] if world and s.bone < len(world) else np.eye(4)
                mat = s.matrix @ base
                o = mat[3, :3]
                hot = picked == ("socket", i)
                for k, col in ((0, (1, .35, .35)), (1, (.35, 1, .35)),
                               (2, (.45, .65, 1))):
                    segs.append((o, o + mat[k, :3] * (L * 2 if hot else L),
                                 (1, 1, 1) if hot else col))
        # The locked axis, drawn through whatever is selected.
        if self.axis is not None and self.pick and world:
            for kind, idx, p in self.handles():
                if (kind, idx) != self.pick:
                    continue
                d = np.zeros(3)
                d[self.axis] = max(self.dist * 0.5, 1.0)
                col = [(1, .3, .3), (.3, 1, .3), (.45, .65, 1)][self.axis]
                segs.append((p - d, p + d, col))
        if not segs:
            self._line_n = 0
            return
        arr = np.zeros((len(segs) * 2, 6), np.float32)
        for i, (a, b, c) in enumerate(segs):
            arr[2 * i, :3] = a
            arr[2 * i, 3:] = c
            arr[2 * i + 1, :3] = b
            arr[2 * i + 1, 3:] = c
        self._lines = arr
        self._line_n = len(arr)
        if self._line_vbo is None:
            self._line_vao = QOpenGLVertexArrayObject()
            self._line_vao.create()
            self._line_vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            self._line_vbo.create()
        self._line_vao.bind()
        self._line_vbo.bind()
        self._line_vbo.allocate(arr.tobytes(), arr.nbytes)
        GL = self.GL
        for loc, size, off in ((0, 3, 0), (1, 3, 3)):
            GL.glEnableVertexAttribArray(loc)
            GL.glVertexAttribPointer(loc, size, GL.GL_FLOAT, GL.GL_FALSE,
                                     24, ctypes.c_void_p(off * 4))
        self._line_vao.release()

    def _draw_lines(self, vp):
        if self._lines is None:
            self._build_lines()
        if not self._line_n:
            return
        GL = self.GL
        self.line_prog.bind()
        self._set_mat(self.line_prog, "uViewProj", vp)
        GL.glDisable(GL.GL_DEPTH_TEST)
        self._line_vao.bind()
        GL.glDrawArrays(GL.GL_LINES, 0, self._line_n)
        self._line_vao.release()
        GL.glEnable(GL.GL_DEPTH_TEST)
        self.line_prog.release()

    # -- input
    def _basis(self):
        """The camera's right and up vectors, and world units per pixel."""
        y, p = np.radians(self.yaw), np.radians(self.pitch)
        right = np.array([np.cos(y), 0.0, -np.sin(y)])
        fwd = -np.array([np.cos(p) * np.sin(y), np.sin(p), np.cos(p) * np.cos(y)])
        up = np.cross(right, fwd)
        per_px = 2.0 * self.dist * np.tan(np.radians(42.0) / 2.0) \
            / max(self.height(), 1)
        return right, up, per_px

    def _pick_at(self, pos, radius=14.0):
        """The nearest overlay handle within `radius` screen pixels."""
        handles = self.handles()
        if not handles:
            return None
        vp = self._view_proj()
        w, h = max(self.width(), 1), max(self.height(), 1)
        best, best_d = None, radius
        for kind, idx, p in handles:
            c = vp @ np.array([p[0], p[1], p[2], 1.0])
            if c[3] <= 1e-6:
                continue
            sx = (c[0] / c[3] * 0.5 + 0.5) * w
            sy = (1.0 - (c[1] / c[3] * 0.5 + 0.5)) * h
            d = np.hypot(sx - pos.x(), sy - pos.y())
            if d < best_d:
                best, best_d = (kind, idx), d
        return best

    def mousePressEvent(self, e):
        self.last = e.position()
        self._dragging = None
        if e.button() == QtCore.Qt.LeftButton and (self.show_sockets
                                                   or self.show_bones):
            hit = self._pick_at(e.position())
            if hit is not None:
                self.pick = hit
                self._dragging = hit
                self._lines = None
                if self.on_pick:
                    self.on_pick(*hit)
                self.update()

    def mouseMoveEvent(self, e):
        if self.last is None:
            return
        d = e.position() - self.last
        self.last = e.position()
        if self._dragging is not None and (e.buttons() & QtCore.Qt.LeftButton):
            right, up, per_px = self._basis()
            fine = 0.2 if e.modifiers() & QtCore.Qt.ShiftModifier else 1.0
            delta = (right * d.x() - up * d.y()) * per_px * fine
            if self.axis is not None:
                ax = np.zeros(3)
                ax[self.axis] = 1.0
                delta = ax * float(np.dot(delta, ax))
            if self.on_drag:
                self.on_drag(self._dragging[0], self._dragging[1], delta)
            return
        if e.buttons() & QtCore.Qt.LeftButton:
            self.yaw -= d.x() * 0.4
            self.pitch = max(-89.0, min(89.0, self.pitch + d.y() * 0.4))
        elif e.buttons() & (QtCore.Qt.RightButton | QtCore.Qt.MiddleButton):
            y = np.radians(self.yaw)
            right = np.array([np.cos(y), 0, -np.sin(y)], np.float32)
            self.pan += (-right * d.x() + np.array([0, 1, 0]) * d.y()) \
                * self.dist * 0.0016
        self._lines = None
        self.update()

    def mouseReleaseEvent(self, e):
        self._dragging = None

    def keyPressEvent(self, e):
        k = e.key()
        if k in (QtCore.Qt.Key_X, QtCore.Qt.Key_Y, QtCore.Qt.Key_Z):
            want = {QtCore.Qt.Key_X: 0, QtCore.Qt.Key_Y: 1,
                    QtCore.Qt.Key_Z: 2}[k]
            self.axis = None if self.axis == want else want
            self._lines = None
            self.update()
            return
        if k == QtCore.Qt.Key_Escape:
            self.axis = None
            self.pick = None
            self._lines = None
            self.update()
            return
        step = {QtCore.Qt.Key_Left: (-1, 0), QtCore.Qt.Key_Right: (1, 0),
                QtCore.Qt.Key_Up: (0, 1), QtCore.Qt.Key_Down: (0, -1)}.get(k)
        if step and self.pick and self.on_drag:
            right, up, _ = self._basis()
            n = max(self.dist * 0.002, 1e-3)
            if e.modifiers() & QtCore.Qt.ShiftModifier:
                n *= 0.2
            delta = (right * step[0] + up * step[1]) * n
            if self.axis is not None:
                ax = np.zeros(3)
                ax[self.axis] = 1.0
                delta = ax * float(np.dot(delta, ax))
            self.on_drag(self.pick[0], self.pick[1], delta)
            return
        super().keyPressEvent(e)

    def wheelEvent(self, e):
        self.dist *= 0.88 if e.angleDelta().y() > 0 else 1.14
        self.dist = max(self.dist, 1e-3)
        self._lines = None
        self.update()


# -- editors ----------------------------------------------------------------

class Vec3(QtWidgets.QWidget if HAVE_QT else object):
    """Three spin boxes that report one value when any of them moves."""

    if HAVE_QT:
        changed = QtCore.Signal()

    def __init__(self, step=0.1, decimals=4, limit=1e6, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        self.boxes = []
        for label in "XYZ":
            lay.addWidget(QtWidgets.QLabel(label))
            b = QtWidgets.QDoubleSpinBox()
            b.setRange(-limit, limit)
            b.setDecimals(decimals)
            b.setSingleStep(step)
            b.setKeyboardTracking(False)
            b.setMinimumWidth(78)
            b.valueChanged.connect(lambda *_: self.changed.emit())
            lay.addWidget(b, 1)
            self.boxes.append(b)

    def value(self):
        return np.array([b.value() for b in self.boxes], np.float64)

    def set_value(self, v):
        for b, x in zip(self.boxes, np.asarray(v, np.float64)):
            b.blockSignals(True)
            b.setValue(float(x))
            b.blockSignals(False)

    def set_enabled(self, on):
        for b in self.boxes:
            b.setEnabled(on)


class SocketEditor(QtWidgets.QWidget if HAVE_QT else object):
    """The `.PMD` locator table, editable.

    A locator is 48 bytes: the node it rides, an eleven-character name, a
    position and three Euler angles applied X then Y then Z. All of that is
    here, and the name is the part that matters most -- the engine looks a
    hardpoint up with `str_casecmp` (`sub_1F10E4`), so `WEP24_00` is a missile
    rail because of what it is called and nothing else.
    """

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._filling = False
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["name", "rides", "position", ""])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QTableWidget.SelectRows)
        self.table.setEditTriggers(QtWidgets.QTableWidget.NoEditTriggers)
        self.table.currentCellChanged.connect(
            lambda r, *a: self._select(r))
        lay.addWidget(self.table, 1)

        form = QtWidgets.QFormLayout()
        form.setContentsMargins(0, 6, 0, 0)
        self.name = QtWidgets.QLineEdit()
        self.name.setMaxLength(11)
        self.name.setToolTip("Eleven characters, matched case-insensitively. "
                             "This is what the engine looks the mount up by.")
        self.name.editingFinished.connect(self._apply_name)
        self.bone = QtWidgets.QComboBox()
        self.bone.setToolTip("The bone this mount rides. Its transform is "
                             "relative to that bone, so a mount on a nozzle "
                             "moves with the nozzle.")
        self.bone.currentIndexChanged.connect(self._apply_bone)
        self.pos = Vec3(step=0.25)
        self.pos.changed.connect(self._apply_xf)
        self.rot = Vec3(step=1.0, decimals=2, limit=3600)
        self.rot.changed.connect(self._apply_xf)
        form.addRow("name", self.name)
        form.addRow("rides", self.bone)
        form.addRow("position", self.pos)
        form.addRow("rotation", self.rot)
        lay.addLayout(form)

        row = QtWidgets.QHBoxLayout()
        for label, fn, tip in (
                ("Add", self._add, "A new mount at the selected bone's origin"),
                ("Duplicate", self._dup, "Copy the selected mount"),
                ("Mirror X", self._mirror, "Copy it across the centreline"),
                ("Delete", self._del, "Remove the selected mount")):
            b = QtWidgets.QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        hint = QtWidgets.QLabel(
            "Click a mount in the 3D view to select it, drag to move it. "
            "X / Y / Z locks an axis, arrow keys nudge, Shift is finer.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888;")
        lay.addWidget(hint)
        self._select(-1)

    # -- filling
    def refresh(self, keep=None):
        m = self.win.model()
        self._filling = True
        self.bone.clear()
        for b in (m.bones if m else ()):
            self.bone.addItem(f"{b.index:2d}  {b.name}", b.index)
        socks = m.sockets if m else []
        self.table.setRowCount(len(socks))
        for i, s in enumerate(socks):
            p = np.asarray(s.matrix[3, :3]).round(2)
            for c, v in enumerate((s.name, m.bones[s.bone].name if
                                   s.bone < len(m.bones) else str(s.bone),
                                   f"{p[0]:g}, {p[1]:g}, {p[2]:g}", "")):
                self.table.setItem(i, c, QtWidgets.QTableWidgetItem(v))
        self.table.resizeColumnsToContents()
        self._filling = False
        if keep is None:
            keep = self.table.currentRow()
        if 0 <= keep < len(socks):
            self.table.selectRow(keep)
        else:
            self._select(-1)

    def index(self) -> int:
        r = self.table.currentRow()
        m = self.win.model()
        return r if m and 0 <= r < len(m.sockets) else -1

    def _select(self, row):
        m = self.win.model()
        ok = bool(m) and 0 <= row < len(m.sockets)
        for w in (self.name, self.bone):
            w.setEnabled(ok)
        self.pos.set_enabled(ok)
        self.rot.set_enabled(ok)
        if not ok:
            return
        s = m.sockets[row]
        self._filling = True
        self.name.setText(s.name)
        self.bone.setCurrentIndex(min(s.bone, self.bone.count() - 1))
        self.pos.set_value(s.matrix[3, :3])
        self.rot.set_value(np.degrees(pmd_mod.euler_xyz(s.matrix)))
        self._filling = False
        self.win.view.pick = ("socket", row)
        self.win.view._lines = None
        self.win.view.update()

    # -- edits
    def _apply_name(self):
        i = self.index()
        if i < 0 or self._filling:
            return
        self.win.model().sockets[i].name = self.name.text()[:11]
        self.win.socket_changed(i)

    def _apply_bone(self):
        i = self.index()
        if i < 0 or self._filling:
            return
        self.win.model().sockets[i].bone = max(self.bone.currentIndex(), 0)
        self.win.socket_changed(i)

    def _apply_xf(self):
        i = self.index()
        if i < 0 or self._filling:
            return
        s = self.win.model().sockets[i]
        s.matrix = pmd_mod.Locator(
            0, s.bone, s.name, tuple(self.pos.value()),
            tuple(np.radians(self.rot.value()))).matrix()
        self.win.socket_changed(i)

    def moved(self, i, delta_bone):
        """A drag in the 3D view moved mount `i` by `delta_bone`."""
        s = self.win.model().sockets[i]
        s.matrix = s.matrix.copy()
        s.matrix[3, :3] += delta_bone
        if i == self.index():
            self._filling = True
            self.pos.set_value(s.matrix[3, :3])
            self._filling = False
        self.win.socket_changed(i)

    def _add(self):
        m = self.win.model()
        if not m:
            return
        bone = max(self.bone.currentIndex(), 0)
        m.sockets.append(scene.Socket(self.win.free_socket_name("WEP00_00"),
                                      np.eye(4), bone))
        self.win.sockets_changed()
        self.refresh(len(m.sockets) - 1)

    def _dup(self):
        i = self.index()
        m = self.win.model()
        if i < 0:
            return
        s = m.sockets[i]
        m.sockets.insert(i + 1, scene.Socket(
            self.win.free_socket_name(s.name), s.matrix.copy(), s.bone))
        self.win.sockets_changed()
        self.refresh(i + 1)

    def _mirror(self):
        i = self.index()
        m = self.win.model()
        if i < 0:
            return
        s = m.sockets[i]
        # Mirroring a mount across the centreline is negating X and the two
        # angles that would otherwise send it the wrong way round.
        rx, ry, rz = pmd_mod.euler_xyz(s.matrix)
        p = np.asarray(s.matrix[3, :3]).copy()
        p[0] = -p[0]
        mirrored = pmd_mod.Locator(0, s.bone, s.name, tuple(p),
                                   (rx, -ry, -rz)).matrix()
        name = s.name
        if name and name[-1].isdigit():
            name = name[:-1] + str((int(name[-1]) + 1) % 10)
        m.sockets.insert(i + 1, scene.Socket(self.win.free_socket_name(name),
                                             mirrored, s.bone))
        self.win.sockets_changed()
        self.refresh(i + 1)

    def _del(self):
        i = self.index()
        m = self.win.model()
        if i < 0:
            return
        del m.sockets[i]
        self.win.sockets_changed()
        self.refresh(min(i, len(m.sockets) - 1))


class BoneEditor(QtWidgets.QWidget if HAVE_QT else object):
    """The bone table and the matrix palette, editable.

    Renaming is the operation with the most reach, and the most leverage. A
    clip binds to bones by name, and so does the control-surface mixer through
    the animation node table, so calling a bone `ELVL` is what makes the game's
    own elevator logic drive it. The rename is tracked rather than merely
    applied, so the clip channel and the mixer rule follow it out into the mod.

    Moving a bone edits the **bind pose**, which is a different thing from
    posing it: the inverse bind is recomputed, so the skinned geometry moves
    with the bone, and any clip that drives it is retargeted at pack time
    (`replace.retarget_node`).
    """

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._filling = False
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "name", "parent", "position"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QTableWidget.SelectRows)
        self.table.setEditTriggers(QtWidgets.QTableWidget.NoEditTriggers)
        self.table.currentCellChanged.connect(lambda r, *a: self._select(r))
        lay.addWidget(self.table, 1)

        form = QtWidgets.QFormLayout()
        form.setContentsMargins(0, 6, 0, 0)
        self.name = QtWidgets.QLineEdit()
        self.name.setMaxLength(11)
        self.name.setToolTip(
            "Clips and the .MPD control-surface mixer bind by name. Name a "
            "bone ELVL and the game's elevator mixer drives it.")
        self.name.editingFinished.connect(self._apply_name)
        self.parent_box = QtWidgets.QComboBox()
        self.parent_box.setToolTip(
            "Reparenting keeps the bone where it is in space; only what it "
            "hangs off changes.")
        self.parent_box.currentIndexChanged.connect(self._apply_parent)
        self.pos = Vec3(step=0.25)
        self.pos.changed.connect(self._apply_xf)
        self.rot = Vec3(step=1.0, decimals=2, limit=3600)
        self.rot.changed.connect(self._apply_xf)
        form.addRow("name", self.name)
        form.addRow("parent", self.parent_box)
        form.addRow("position", self.pos)
        form.addRow("rotation", self.rot)
        lay.addLayout(form)

        row = QtWidgets.QHBoxLayout()
        for label, fn, tip in (
                ("Add child", self._add, "A new bone under the selected one"),
                ("Delete", self._del,
                 "Remove it; its children and its skin weights go to its parent")):
            b = QtWidgets.QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        hint = QtWidgets.QLabel(
            "Editing a bone edits the bind pose, so the mesh follows it and "
            "the aircraft's clips are retargeted when the mod is packed. "
            "Turn on the bones overlay to drag them in the 3D view.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888;")
        lay.addWidget(hint)
        self._select(-1)

    def refresh(self, keep=None):
        m = self.win.model()
        bones = m.bones if m else []
        self._filling = True
        self.parent_box.clear()
        self.parent_box.addItem("(root)", -1)
        for b in bones:
            self.parent_box.addItem(f"{b.index:2d}  {b.name}", b.index)
        self.table.setRowCount(len(bones))
        for i, b in enumerate(bones):
            p = np.asarray(b.local[3, :3]).round(2)
            for c, v in enumerate((str(b.index), b.name,
                                   bones[b.parent].name if b.parent >= 0 else "-",
                                   f"{p[0]:g}, {p[1]:g}, {p[2]:g}")):
                self.table.setItem(i, c, QtWidgets.QTableWidgetItem(v))
        self.table.resizeColumnsToContents()
        self._filling = False
        if keep is None:
            keep = self.table.currentRow()
        if 0 <= keep < len(bones):
            self.table.selectRow(keep)
        else:
            self._select(-1)

    def index(self) -> int:
        r = self.table.currentRow()
        m = self.win.model()
        return r if m and 0 <= r < len(m.bones) else -1

    def _select(self, row):
        m = self.win.model()
        ok = bool(m) and 0 <= row < len(m.bones)
        self.name.setEnabled(ok)
        self.parent_box.setEnabled(ok)
        self.pos.set_enabled(ok)
        self.rot.set_enabled(ok)
        if not ok:
            return
        b = m.bones[row]
        self._filling = True
        self.name.setText(b.name)
        self.parent_box.setCurrentIndex(b.parent + 1)
        self.pos.set_value(b.local[3, :3])
        self.rot.set_value(np.degrees(pmd_mod.euler_xyz(b.local)))
        self._filling = False
        self.win.view.pick = ("bone", row)
        self.win.view._lines = None
        self.win.view.update()

    # -- edits
    def _apply_name(self):
        i = self.index()
        if i < 0 or self._filling:
            return
        self.win.rename_bone(i, self.name.text()[:11])
        self.refresh(i)

    def _apply_parent(self):
        i = self.index()
        if i < 0 or self._filling:
            return
        self.win.reparent_bone(i, self.parent_box.currentIndex() - 1)
        self.refresh()

    def _apply_xf(self):
        i = self.index()
        if i < 0 or self._filling:
            return
        m = convert.compose(self.pos.value(),
                            convert.decompose(pmd_mod.Locator(
                                0, 0, "", (0, 0, 0),
                                tuple(np.radians(self.rot.value()))).matrix())[1])
        self.win.set_bone_local(i, m)
        self.refresh(i)

    def moved(self, i, delta_world):
        """A drag in the 3D view moved bone `i` by `delta_world`."""
        self.win.move_bone(i, delta_world)
        if i == self.index():
            self._filling = True
            self.pos.set_value(self.win.model().bones[i].local[3, :3])
            self._filling = False
        self.refresh(self.table.currentRow())

    def _add(self):
        self.win.add_bone(self.index())
        self.refresh()

    def _del(self):
        i = self.index()
        if i >= 0:
            self.win.delete_bone(i)
            self.refresh(min(i, len(self.win.model().bones) - 1))


class LodDialog(QtWidgets.QDialog if HAVE_QT else object):
    """Which of an aircraft's model sets the replacement goes into.

    Not all six are the aircraft. `G` is the landing gear -- `LDGN`, `LG`,
    `FSUS` bones and the `GRND` ground-contact points -- and `F` is a single
    triangle with a `LUBR` bone. Putting a fuselage in either is not a
    lower-detail anything; it parks a second aircraft where the wheels go. So
    the default is the four that *are* the airframe, and the rest are here to be
    ticked deliberately.
    """

    def __init__(self, win, fig, available, chosen):
        super().__init__(win)
        self.setWindowTitle("Which models to replace")
        self.resize(560, 340)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(
            "An aircraft is several model sets. Replacing the ones that are "
            "the airframe keeps it from popping back to stock at distance or "
            "in the hangar."))
        self.boxes = []
        for lod in available:
            try:
                src = scene.build_model(win.ar, f"FIG{fig:02d}{lod}.PMD")
                detail = (f"{src.triangle_count()} triangles, "
                          f"{len(src.bones)} bones, {len(src.sockets)} mounts")
            except (KeyError, ValueError):
                detail = ""
            cb = QtWidgets.QCheckBox(
                f"{lod}  --  {scene.LOD_ROLES.get(lod, '')}")
            cb.setChecked(lod in chosen)
            cb.setToolTip(detail)
            lay.addWidget(cb)
            sub = QtWidgets.QLabel("        " + detail)
            sub.setStyleSheet("color: #888;")
            lay.addWidget(sub)
            self.boxes.append((lod, cb))
        lay.addStretch(1)
        row = QtWidgets.QHBoxLayout()
        for label, want in (("Airframe only", set(scene.AIRFRAME_LODS)),
                            ("Everything", set(available)),
                            ("This one only", {win.lod.currentText()})):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(lambda _c=False, w=want: self._set(w))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _set(self, want):
        for lod, cb in self.boxes:
            cb.setChecked(lod in want)

    def chosen(self) -> str:
        return "".join(lod for lod, cb in self.boxes if cb.isChecked())


class MatchDialog(QtWidgets.QDialog if HAVE_QT else object):
    """Review which bone of an imported rig takes each of the aircraft's names.

    An imported rig calls its elevators `ELVL`/`ELVR` where this aircraft says
    `ELV`, its flaps `LWG1` where this one says `LFL1`. Every rule in the
    control-surface mixer binds by name, so the whole table goes quiet -- and
    the repair is a rename, which is a thing the bone editor already does. This
    is that, twelve at a time, with a starting guess.

    The guess is geometric: both skeletons are normalised by their own size and
    each of the aircraft's driven bones takes the nearest bone on the same side
    of the centreline. It is right often enough to be worth showing and wrong
    often enough that it is shown rather than applied.
    """

    def __init__(self, win, proposal, wanted):
        super().__init__(win)
        self.setWindowTitle("Match control surfaces")
        self.resize(560, 460)
        self.win = win
        m = win.model()
        lay = QtWidgets.QVBoxLayout(self)
        head = QtWidgets.QLabel(
            f"This aircraft's mixer drives <b>{len(wanted)}</b> named bones. "
            f"Renaming the imported rig's bones to those names is what hands "
            f"them back their rules -- the clips, the mixer and the mount "
            f"points all bind by name.<br><br>"
            f"The proposal below is a guess from where the bones sit. "
            f"Check it, and set anything wrong to <i>(leave alone)</i>.")
        head.setWordWrap(True)
        lay.addWidget(head)

        self.table = QtWidgets.QTableWidget(len(m.bones), 3)
        self.table.setHorizontalHeaderLabels(
            ["bone in the model", "becomes", "rule"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.boxes = []
        rule_of = {w.upper(): w for w in wanted}
        for r, b in enumerate(m.bones):
            self.table.setItem(r, 0, QtWidgets.QTableWidgetItem(b.name))
            box = QtWidgets.QComboBox()
            box.addItem("(leave alone)", "")
            for w in wanted:
                box.addItem(w, w)
            want = proposal.get(b.name)
            if want:
                box.setCurrentIndex(box.findData(want))
            box.currentIndexChanged.connect(self._retally)
            self.table.setCellWidget(r, 1, box)
            self.boxes.append((b.index, b.name, box))
            self.table.setItem(r, 2, QtWidgets.QTableWidgetItem(
                "already has one" if b.name.upper() in rule_of else ""))
        self.table.resizeColumnsToContents()
        lay.addWidget(self.table, 1)

        self.tally = QtWidgets.QLabel()
        lay.addWidget(self.tally)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.wanted = wanted
        self._retally()

    def _retally(self):
        chosen = {b.currentData() for _i, _n, b in self.boxes if b.currentData()}
        have = {n.upper() for _i, n, b in self.boxes if not b.currentData()}
        live = sum(1 for w in self.wanted
                   if w in chosen or w.upper() in have)
        self.tally.setText(
            f"<b>{live} of {len(self.wanted)}</b> driven bones would have a "
            f"home after this.")

    def result_map(self):
        """[(bone index, new name)], skipping anything left alone."""
        out = []
        for index, name, box in self.boxes:
            want = box.currentData()
            if want and want.upper() != name.upper():
                out.append((index, want))
        return out


class SurfaceView(QtWidgets.QWidget if HAVE_QT else object):
    """What the `.MPD` mixer drives, checked against the skeleton in front of you.

    This is the panel to look at when a replacement flies but nothing on it
    moves. A control surface deflects because a mixer slot names an animation
    node, seeks the clip to a frame the stick position picks, and the clip's
    track for that node moves it. Three things in a row, all keyed on the bone's
    **name**, and the mod pipeline can only preserve what it can find:

      * `ELVL` present  -> `Anim_BlendEval` drives it from pitch and roll,
        with the speed-dependent authority the shipped table already carries;
      * `ELVL` renamed or gone -> `sub_1B1804` never runs for that slot and the
        part is welded to the fuselage. The geometry is fine. Nothing moves.

    So the fix for a static aircraft is almost always a rename in the bones tab,
    and this is the list of names worth renaming *to*.
    """

    def __init__(self, win):
        super().__init__()
        self.win = win
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.summary = QtWidgets.QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["bones", "driven by", "clip moves it", "verts", "state"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QtWidgets.QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QTableWidget.SelectRows)
        self.table.currentCellChanged.connect(lambda r, *a: self._select(r))
        lay.addWidget(self.table, 1)
        hint = QtWidgets.QLabel(
            "Three things have to line up: a bone of that name exists, the clip "
            "moves it, and geometry is skinned to it. Rename a bone in the bones "
            "tab to hand it a rule -- call one ELVL and the game's elevator "
            "mixer drives it, speed-dependent authority and all -- but weight "
            "the mesh to it too, or the bone moves an empty space.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888;")
        lay.addWidget(hint)
        self._rows = []

    def _select(self, row):
        if not 0 <= row < len(self._rows):
            return
        bone = self._rows[row]
        if bone is None:
            return
        self.win.view.pick = ("bone", bone)
        self.win.view._lines = None
        self.win.view.update()

    def refresh(self):
        m = self.win.model()
        blend = getattr(m, "blend", None) if m else None
        self.table.setRowCount(0)
        self._rows = []
        if m is None or blend is None:
            self.summary.setText("This model has no .MPD control-surface table.")
            return

        # The ids index the animation node table, which the shipped data keeps
        # equal to the bone table; the aircraft's own clip is the authority on
        # what those ids meant.
        src = next((c for c in m.clips if c.source is not None), None)
        node_names = ([n.name for n in src.source.nodes] if src is not None
                      else [b.name for b in m.bones])
        by_name = {b.name.upper(): b.index for b in m.bones}
        census = m.weight_census()
        rows = []
        for s in blend.slots:
            named = [node_names[i] if i < len(node_names) else f"node{i}"
                     for i in s.nodes]
            live = [n for n in named if n.upper() in by_name]
            keyed = []
            for n in live:
                bi = by_name[n.upper()]
                moves = any(len(getattr(c.channels.get(bi), a).frames) > 1
                            for c in m.clips if c.channels.get(bi) is not None
                            for a in ("rotation", "translation", "scale"))
                if moves:
                    keyed.append(n)
            verts = sum(census.get(by_name[n.upper()], 0) for n in live)
            rows.append((named, live, keyed, verts,
                         ", ".join(sorted({t.input_name for t in s.terms
                                           if t.input_name != "zero"}))))

        working = sum(1 for _n, _l, k, v, _i in rows if k and v)
        note = ""
        if working < len(rows):
            missing = sum(1 for _n, live, _k, _v, _i in rows if not live)
            unskinned = sum(1 for _n, _l, k, v, _i in rows if k and not v)
            bits = []
            if missing:
                bits.append(f"{missing} name a bone this model does not have")
            if unskinned:
                bits.append(f"{unskinned} move a bone with no geometry "
                            f"skinned to it")
            note = ("  <span style='color:#c66'>" + "; ".join(bits)
                    + ". Those parts will look welded to the fuselage.</span>")
        self.summary.setText(
            f"<b>{working} of {len(rows)}</b> control-surface rules will "
            f"visibly move something.{note}")

        self.table.setRowCount(len(rows))
        for r, (named, live, keyed, verts, inputs) in enumerate(rows):
            if not live:
                state, colour = "no bone of that name", "#c66"
            elif not keyed:
                state, colour = "the clip never moves this bone", "#c93"
            elif not verts:
                state, colour = "nothing is skinned to it", "#c66"
            else:
                state, colour = "moves", None
            self._rows.append(by_name.get(live[0].upper()) if live else None)
            for c, v in enumerate((", ".join(named), inputs,
                                   ", ".join(keyed) or "-", str(verts), state)):
                it = QtWidgets.QTableWidgetItem(v)
                if colour:
                    it.setForeground(QtGui.QColor(colour))
                self.table.setItem(r, c, it)
        self.table.resizeColumnsToContents()


# -- window -----------------------------------------------------------------

class Window(QtWidgets.QMainWindow if HAVE_QT else object):
    def __init__(self, archive, fig=None, lang="EN"):
        super().__init__()
        self.ar = archive
        self.craft = None
        self.clip = None
        self.setWindowTitle("Ace Combat X -- aircraft viewer")
        self.resize(1360, 840)

        self.view = View(self)
        self.setCentralWidget(self.view)

        # left: the roster
        self.list = QtWidgets.QListWidget()
        self.list.setMinimumWidth(220)
        self.roster = scene.roster(archive, lang)
        for i, short, long in self.roster:
            it = QtWidgets.QListWidgetItem(f"FIG{i:02d}   {short or '?'}")
            it.setToolTip(long)
            it.setData(QtCore.Qt.UserRole, i)
            self.list.addItem(it)
        self.list.currentRowChanged.connect(self._pick)
        dock = QtWidgets.QDockWidget("aircraft", self)
        dock.setWidget(self.list)
        self.addDockWidget(QtCore.Qt.LeftDockWidgetArea, dock)

        # right: batches and sockets
        self.tabs = QtWidgets.QTabWidget()
        self.batch_table = QtWidgets.QTableWidget(0, 6)
        self.batch_table.setHorizontalHeaderLabels(
            ["#", "vtype", "verts", "tris", "material", "bones"])
        self.batch_table.horizontalHeader().setStretchLastSection(True)
        self.batch_table.currentCellChanged.connect(
            lambda r, *a: (setattr(self.view, "selected", r), self.view.update()))
        self.sockets = SocketEditor(self)
        self.bones = BoneEditor(self)
        self.surfaces = SurfaceView(self)
        self.info = QtWidgets.QPlainTextEdit()
        self.info.setReadOnly(True)
        self.info.setFont(QtGui.QFont("Consolas", 9))
        self.tabs.addTab(self.batch_table, "batches")
        self.tabs.addTab(self.sockets, "sockets")
        self.tabs.addTab(self.bones, "bones")
        self.tabs.addTab(self.surfaces, "control surfaces")
        self.tabs.addTab(self.info, "info")
        self.tabs.currentChanged.connect(self._tab_changed)
        dock = QtWidgets.QDockWidget("model", self)
        dock.setWidget(self.tabs)
        dock.setMinimumWidth(430)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, dock)

        # bottom: transport + options
        bar = QtWidgets.QToolBar()
        bar.setMovable(False)
        self.addToolBar(QtCore.Qt.BottomToolBarArea, bar)
        self.lod = QtWidgets.QComboBox()
        self.lod.currentTextChanged.connect(lambda _: self._reload())
        self.col = QtWidgets.QComboBox()
        self.col.currentTextChanged.connect(lambda _: self._reload())
        self.clips = QtWidgets.QComboBox()
        self.clips.currentIndexChanged.connect(self._pick_clip)
        self.play = QtWidgets.QToolButton()
        self.play.setText("play")
        self.play.setCheckable(True)
        self.play.toggled.connect(self._toggle_play)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.valueChanged.connect(self._scrub)
        self.frame_label = QtWidgets.QLabel("0")
        self.frame_label.setMinimumWidth(90)
        for w, label in ((self.lod, "LOD"), (self.col, "colour"),
                         (self.clips, "clip")):
            bar.addWidget(QtWidgets.QLabel(f"  {label} "))
            bar.addWidget(w)
        bar.addSeparator()
        bar.addWidget(self.play)
        bar.addWidget(self.slider)
        bar.addWidget(self.frame_label)

        opts = QtWidgets.QToolBar()
        opts.setMovable(False)
        self.addToolBar(QtCore.Qt.TopToolBarArea, opts)
        for label, attr, default in (("sockets", "show_sockets", True),
                                     ("bones", "show_bones", False),
                                     ("gear / damage", "show_conditional", False),
                                     ("textured", "textured", True),
                                     ("wireframe", "wireframe", False)):
            cb = QtWidgets.QCheckBox(label)
            cb.setChecked(default)
            cb.toggled.connect(
                lambda v, a=attr: (setattr(self.view, a, v),
                                   setattr(self.view, "_lines", None),
                                   self.view.update()))
            opts.addWidget(cb)
        self.fit_import = QtWidgets.QCheckBox("fit on import")
        self.fit_import.setChecked(True)
        self.fit_import.setToolTip(
            "Scale an imported model so it matches this aircraft's bounding "
            "sphere. Turn it off if it is already in model units.")
        opts.addWidget(self.fit_import)
        opts.addSeparator()

        # What a packed mod is allowed to replace. `auto` changes what was
        # asked for and nothing else -- move a hardpoint and the mod is one
        # .PMD; bring a new rig and it is the clips and the mixer too.
        self.policy = {}
        for label, key, items, tip in (
                ("skeleton", "skeleton", ("auto", "keep", "gltf"),
                 "auto: take the glTF's bones only when they are not the "
                 "aircraft's own. keep: never touch the bone table."),
                ("animation", "animation", ("auto", "keep", "gltf", "retarget"),
                 "auto: rewrite the clips when the skeleton moved, or when the "
                 "glTF brings a better one. gltf: always use the glTF's. "
                 "retarget: always rebase the aircraft's own onto the new rig."),
                ("sockets", "sockets", ("auto", "keep", "gltf"),
                 "Where mount points come from.")):
            opts.addWidget(QtWidgets.QLabel(f"  {label} "))
            c = QtWidgets.QComboBox()
            c.addItems(items)
            c.setToolTip(tip)
            opts.addWidget(c)
            self.policy[key] = c
        opts.addSeparator()
        # QAction.triggered carries a `checked` bool on some Qt builds, which
        # would arrive as `fmt`; bind the format explicitly rather than relying
        # on the default argument.
        opts.addAction("Export glTF...").triggered.connect(
            lambda *_: self._export("glb"))
        opts.addAction("Export OBJ...").triggered.connect(
            lambda *_: self._export("obj"))
        opts.addSeparator()
        opts.addAction("Import glTF...").triggered.connect(
            lambda *_: self._import_gltf())
        opts.addAction("Match control surfaces...").triggered.connect(
            lambda *_: self.match_surfaces())
        self.act_pack = opts.addAction("Make mod (.acxm)...")
        self.act_pack.triggered.connect(lambda *_: self._pack())
        self.act_pack.setEnabled(False)
        self.act_revert = opts.addAction("Back to stock")
        self.act_revert.triggered.connect(lambda *_: self._revert())
        self.act_revert.setEnabled(False)
        opts.addSeparator()
        opts.addAction("Change game folder...").triggered.connect(
            lambda *_: self._change_game_folder())

        self.pending = None      # (meshes, texture, info, source path)
        self.edits = None        # replace.Edits for the level of detail shown
        self.renames = {}        # old bone name -> new, for this level
        self.pack_lods = ""      # which model sets the last pack chose
        self.edited = False
        self.view.on_pick = self._picked
        self.view.on_drag = self._dragged
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.setInterval(16)

        start = 0
        if fig is not None:
            start = next((k for k, (i, _s, _l) in enumerate(self.roster)
                          if i == fig), 0)
        self.list.setCurrentRow(start)

    # -- editing ---------------------------------------------------------
    def model(self):
        return self.craft.model if self.craft else None

    def _tab_changed(self, i):
        """Show the overlay the tab is about, so what is being edited is visible."""
        name = self.tabs.tabText(i)
        if name == "sockets" and not self.view.show_sockets:
            self._set_overlay(sockets=True)
        elif name in ("bones", "control surfaces") and not self.view.show_bones:
            self._set_overlay(bones=True)

    def _set_overlay(self, sockets=None, bones=None):
        for cb in self.findChildren(QtWidgets.QCheckBox):
            if sockets is not None and cb.text() == "sockets":
                cb.setChecked(sockets)
            if bones is not None and cb.text() == "bones":
                cb.setChecked(bones)

    def _bind_pose(self):
        """Edits are edits to the bind pose, so stop showing a clip over it."""
        if self.clip is not None:
            self.play.setChecked(False)
            self.clips.setCurrentIndex(0)

    def mark_edited(self, geometry=False):
        self.edited = True
        self.act_pack.setEnabled(True)
        self.act_revert.setEnabled(True)
        self.view.set_pose(None)
        if geometry:
            self.view.makeCurrent()
            self.view._upload()
            self.view.doneCurrent()
        self.view._lines = None
        self.view.update()

    def free_socket_name(self, base: str) -> str:
        taken = {s.name.upper() for s in self.model().sockets}
        if base.upper() not in taken:
            return base
        stem = base.rstrip("0123456789") or "WEP"
        for i in range(100):
            cand = f"{stem}{i:02d}"[:11]
            if cand.upper() not in taken:
                return cand
        return base[:11]

    def socket_changed(self, i):
        self._bind_pose()
        self.mark_edited()
        self.sockets.refresh(i)
        self._refresh_info()

    def sockets_changed(self):
        self._bind_pose()
        self.mark_edited()
        self._refresh_info()

    # -- bone edits
    def _rebuild_skeleton(self, specs, joint_remap=None):
        """Put a new bone table in place and carry everything that indexes it.

        `specs` is (name, parent, local) in the new order. Weights, sockets and
        the clips all address bones -- by index in the first two cases -- so
        they are remapped here rather than left to go quietly wrong.
        """
        from acxmodel import build_pmd
        m = self.model()
        try:
            bones = build_pmd.make_bones(specs)
        except build_pmd.BuildError as e:
            QtWidgets.QMessageBox.warning(self, "Cannot do that", str(e))
            return False
        if joint_remap is not None:
            lut = np.asarray(joint_remap, np.int64)
            for sm in m.meshes:
                sm.joints = lut[np.clip(sm.joints, 0, len(lut) - 1)].astype(
                    sm.joints.dtype)
            for s in m.sockets:
                s.bone = int(lut[s.bone]) if s.bone < len(lut) else 0
        m.source.bones = bones
        m.bones = bones
        for c in m.clips:
            c.skeleton_bones = bones
            by_name = {b.name.upper(): b.index for b in bones}
            old = c.channels
            c.channels = {}
            for node in c.source.nodes:
                nm = self.renames.get(node.name.upper(), node.name).upper()
                if nm in by_name:
                    c.channels[by_name[nm]] = node
            del old
        self._bind_pose()
        self.mark_edited(geometry=joint_remap is not None)
        self.surfaces.refresh()
        self._refresh_info()
        return True

    def _specs(self):
        return [(b.name, b.parent, b.local) for b in self.model().bones]

    def match_surfaces(self):
        """Hand the aircraft's control-surface names to the imported rig."""
        from acxmodel import replace
        m = self.model()
        if m is None:
            return
        donor = scene.build_model(
            self.ar, f"FIG{self.craft.index:02d}{self.lod.currentText()}.PMD")
        clip = next((c.source for c in donor.clips if c.source is not None), None)
        wanted = replace.control_bones(donor.source, donor.blend, clip)
        if not wanted:
            QtWidgets.QMessageBox.information(
                self, "Nothing to match",
                "This aircraft has no .MPD control-surface table.")
            return
        have = {b.name.upper() for b in m.bones}
        if all(w.upper() in have for w in wanted):
            QtWidgets.QMessageBox.information(
                self, "Already matched",
                "Every bone the mixer drives is already here by name -- "
                "there is nothing to rename.")
            return
        proposal = replace.propose_bone_map(donor.source, m.bones, wanted)
        dlg = MatchDialog(self, proposal, wanted)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return
        pairs = dlg.result_map()
        for index, name in pairs:
            # Not recorded as a rename: these names are the aircraft's own, so
            # its clips and its mixer find them by name with no help.
            self.rename_bone(index, name, record=False)
        self.bones.refresh()
        self.surfaces.refresh()
        self.tabs.setCurrentWidget(self.surfaces)
        self.statusBar().showMessage(
            f"renamed {len(pairs)} bone(s) to this aircraft's control-surface "
            f"names", 8000)

    def rename_bone(self, i, name, record=True):
        m = self.model()
        name = (name or "").strip()[:11]
        if not name or name == m.bones[i].name:
            return
        if any(b.name.upper() == name.upper() and b.index != i
               for b in m.bones):
            QtWidgets.QMessageBox.warning(
                self, "Name taken",
                f"Another bone is already called {name!r}. Clips and the "
                f"control-surface mixer bind by name, so two bones cannot "
                f"share one.")
            return
        old = m.bones[i].name
        if self.pending is not None:
            # An imported mesh names the bone each weight belongs to, and
            # `build_pmd` resolves those names against whatever skeleton it is
            # writing. Rename the bone and leave the list alone and every vertex
            # that rode it silently falls back to the body -- the part is in the
            # right place, moves nowhere, and nothing reports a problem.
            names = self.pending[2].get("joint_names")
            if names:
                self.pending[2]["joint_names"] = [
                    name if n.upper() == old.upper() else n for n in names]
        if record:
            # Track it back to the name the shipped files use, so a bone renamed
            # twice still finds its clip channel.
            original = next((k for k, v in self.renames.items()
                             if v.upper() == old.upper()), old)
            self.renames[original.upper()] = name
        specs = self._specs()
        specs[i] = (name, specs[i][1], specs[i][2])
        self._rebuild_skeleton(specs)

    def set_bone_local(self, i, local):
        specs = self._specs()
        specs[i] = (specs[i][0], specs[i][1], np.asarray(local, np.float64))
        self._rebuild_skeleton(specs)

    def move_bone(self, i, delta_world):
        """Drag in world space; the bind local is relative to the parent."""
        m = self.model()
        world = m.world_bind()
        b = m.bones[i]
        d = delta_world
        if b.parent >= 0:
            d = delta_world @ np.linalg.inv(world[b.parent])[:3, :3]
        local = b.local.copy()
        local[3, :3] += d
        self.set_bone_local(i, local)

    def reparent_bone(self, i, parent):
        m = self.model()
        if parent == m.bones[i].parent:
            return
        if parent == i or self._is_descendant(parent, i):
            QtWidgets.QMessageBox.warning(
                self, "Cannot do that",
                "A bone cannot hang off one of its own children.")
            self.bones.refresh(i)
            return
        world = m.world_bind()
        specs = self._specs()
        # Keep the bone where it is: the world bind is what the mesh is skinned
        # against, so only the chain that produces it changes.
        new_local = world[i] if parent < 0 else world[i] @ np.linalg.inv(
            world[parent])
        specs[i] = (specs[i][0], parent, new_local)
        order, remap = self._reorder([s[1] for s in specs], i, parent)
        specs = [(specs[o][0], remap[specs[o][1]] if specs[o][1] >= 0 else -1,
                  specs[o][2]) for o in order]
        self._rebuild_skeleton(specs, remap)

    def _is_descendant(self, node, of):
        m = self.model()
        while node is not None and node >= 0:
            if node == of:
                return True
            node = m.bones[node].parent
        return False

    def _reorder(self, parents, moved, new_parent):
        """Parents must precede children in the table; re-sort if one no longer does."""
        parents = list(parents)
        parents[moved] = new_parent
        kids = {}
        for i, p in enumerate(parents):
            kids.setdefault(p, []).append(i)
        order = []

        def walk(p):
            for i in kids.get(p, ()):
                order.append(i)
                walk(i)
        walk(-1)
        for i in range(len(parents)):
            if i not in order:
                order.append(i)
        remap = np.zeros(len(parents), np.int64)
        for new, old in enumerate(order):
            remap[old] = new
        return order, remap

    def add_bone(self, after):
        m = self.model()
        from acxmodel import build_pmd
        if len(m.bones) >= build_pmd.MAX_BONES:
            QtWidgets.QMessageBox.warning(
                self, "Full",
                f"{build_pmd.MAX_BONES} bones is the ceiling -- the largest "
                f"the disc ships is FIG34G with exactly that many.")
            return
        taken = {b.name.upper() for b in m.bones}
        name = next(f"BONE{i:02d}" for i in range(100)
                    if f"BONE{i:02d}" not in taken)
        parent = after if after >= 0 else -1
        specs = self._specs()
        specs.append((name, parent, np.eye(4)))
        self._rebuild_skeleton(specs)
        self.bones.refresh(len(m.bones) - 1)

    def delete_bone(self, i):
        m = self.model()
        if len(m.bones) <= 1:
            QtWidgets.QMessageBox.warning(
                self, "Cannot do that", "A model needs at least one bone.")
            return
        parent = m.bones[i].parent
        world = m.world_bind()
        specs = []
        for b in m.bones:
            if b.index == i:
                continue
            p = b.parent
            local = b.local
            if p == i:
                # Adopt the orphan without moving it.
                p = parent
                local = world[b.index] if parent < 0 else \
                    world[b.index] @ np.linalg.inv(world[parent])
            specs.append((b.name, p, local))
        keep = [b.index for b in m.bones if b.index != i]
        old_to_new = {}
        for new, old in enumerate(keep):
            old_to_new[old] = new
        old_to_new[i] = old_to_new.get(parent, 0) if parent >= 0 else 0
        specs = [(n, old_to_new[p] if p >= 0 else -1, l) for n, p, l in specs]
        remap = np.array([old_to_new[k] for k in range(len(m.bones))], np.int64)
        self._rebuild_skeleton(specs, remap)

    # -- 3D view callbacks
    def _picked(self, kind, index):
        if kind == "socket":
            self.tabs.setCurrentWidget(self.sockets)
            self.sockets.table.selectRow(index)
        else:
            self.tabs.setCurrentWidget(self.bones)
            self.bones.table.selectRow(index)

    def _dragged(self, kind, index, delta):
        m = self.model()
        if m is None:
            return
        self._bind_pose()
        if kind == "socket":
            s = m.sockets[index]
            world = m.world_bind()
            d = delta
            if s.bone < len(world):
                d = delta @ np.linalg.inv(world[s.bone])[:3, :3]
            self.sockets.moved(index, d)
        else:
            self.bones.moved(index, delta)

    # -- loading
    def _pick(self, row):
        if row < 0:
            return
        fig = self.roster[row][0]
        lods = scene.available_lods(self.ar, fig)
        self.lod.blockSignals(True)
        self.lod.clear()
        self.lod.addItems(lods)
        self.lod.blockSignals(False)
        cols = scene.available_colours(self.ar, fig, lods[0])
        self.col.blockSignals(True)
        self.col.clear()
        self.col.addItems([str(c) for c in cols] or ["0"])
        self.col.blockSignals(False)
        self._reload()

    def _reload(self):
        row = self.list.currentRow()
        if row < 0 or not self.lod.count():
            return
        fig = self.roster[row][0]
        try:
            self.craft = scene.load_aircraft(
                self.ar, fig, self.lod.currentText(),
                int(self.col.currentText() or 0))
        except KeyError as e:
            QtWidgets.QMessageBox.warning(self, "load failed", str(e))
            return
        m = self.craft.model
        self.view.set_model(m)
        self.setWindowTitle(f"Ace Combat X -- {self.craft.label}")
        self.pending = None
        self.renames = {}
        self.pack_lods = ""
        self.edited = False
        if hasattr(self, "act_pack"):
            self.act_pack.setEnabled(False)
            self.act_revert.setEnabled(False)
        self._refresh_tables()
        self.sockets.refresh(-1)
        self.bones.refresh(-1)
        self.surfaces.refresh()
        self.clips.blockSignals(True)
        self.clips.clear()
        self.clips.addItem("(bind pose)")
        for c in m.clips:
            self.clips.addItem(c.name)
        self.clips.blockSignals(False)
        self.clips.setCurrentIndex(1 if m.clips else 0)

    def _refresh_tables(self):
        m = self.craft.model
        self.batch_table.setRowCount(len(m.meshes))
        for i, sm in enumerate(m.meshes):
            for c, v in enumerate((str(i), f"{sm.source.fmt.vtype:#06x}",
                                   str(len(sm.positions)), str(len(sm.indices)),
                                   sm.material.name(),
                                   ",".join(m.bones[b].name for b in sm.bones))):
                self.batch_table.setItem(i, c, QtWidgets.QTableWidgetItem(v))
        self.batch_table.resizeColumnsToContents()
        self._refresh_info()

    def _refresh_info(self):
        m = self.craft.model
        lo, hi = m.bounds()
        self.info.setPlainText("\n".join([
            f"{m.name}   ({self.craft.long_name})",
            f"texture           {m.texture_name or '(none)'}",
            f"bounding radius   {m.radius:.4f} model units",
            f"bounds            {lo.round(2)} .. {hi.round(2)}",
            f"size              {(hi - lo).round(2)}  "
            f"({(hi - lo)[2]:.1f} long, {(hi - lo)[0]:.1f} span)",
            f"geometry          {m.vertex_count()} verts, "
            f"{m.triangle_count()} triangles, {len(m.meshes)} batches",
            f"bones             {len(m.bones)}",
            f"sockets           {len(m.sockets)}",
            "",
            "bones:",
            *(f"  {b.index:2d} {b.name:12s} parent "
              f"{m.bones[b.parent].name if b.parent >= 0 else '-'}"
              for b in m.bones),
            "",
            "clips:",
            *(f"  {c.name:16s} {c.frame_count:5d} frames  "
              f"{len(c.channels):2d} bones"
              + (" loop" if c.loops else "")
              + (f"  ({len(c.unmatched)} nodes unmatched)" if c.unmatched else "")
              for c in m.clips),
            *(["", "renamed bones (clips and the .MPD mixer follow these):"]
              + [f"  {k} -> {v}" for k, v in sorted(self.renames.items())]
              if self.renames else []),
        ]))


    def _pick_clip(self, i):
        m = self.craft.model if self.craft else None
        self.clip = m.clips[i - 1] if (m and i > 0) else None
        n = self.clip.frame_count if self.clip else 0
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(n - 1, 0))
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.view.set_pose(self.clip, 0)
        self._label(0)

    def _label(self, f):
        n = self.clip.frame_count if self.clip else 0
        self.frame_label.setText(f"{f} / {n}   {f / 60.0:5.2f}s" if n else "-")

    def _scrub(self, v):
        self.view.set_pose(self.clip, float(v))
        self._label(v)

    def _toggle_play(self, on):
        self.timer.start() if on and self.clip else self.timer.stop()

    def _tick(self):
        if not self.clip:
            return
        v = self.slider.value() + 1
        if v > self.slider.maximum():
            v = 0
        self.slider.setValue(v)

    # -- replacement: import, preview, pack ------------------------------
    def _import_gltf(self):
        """Load a glTF over the selected aircraft and show it, before packing.

        Previewing is the point. Everything that usually goes wrong -- wrong
        scale, model facing the wrong way, bones named something the aircraft
        has never heard of -- is obvious here and invisible in a .acxm.
        """
        if not self.craft:
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Import glTF over " + self.craft.label, "",
            "glTF (*.glb *.gltf)")
        if not path:
            return
        from acxmodel import gltf_import
        try:
            meshes, tex, info = gltf_import.load(
                path, self.craft.model.source, fit=self.fit_import.isChecked())
        except Exception as e:                            # noqa: BLE001
            QtWidgets.QMessageBox.critical(self, "Import failed", str(e))
            return
        self.pending = (meshes, tex, info, path)
        self._show_pending()

    def _show_pending(self):
        """Build exactly what the mod would contain, and show that.

        Not something close to it: the same skeleton decision, the same mount
        points, so what is in the viewport is what ends up in the `.acxm`.
        """
        from acxmodel import build_pdw, build_pmd, replace
        meshes, tex, info, path = self.pending
        donor = self.craft.model
        use_rig = replace.wants_gltf_skeleton(
            info.get("bones"), donor.source.bones,
            self.policy["skeleton"].currentText())
        locs = info.get("locators") or None
        if locs and self.policy["sockets"].currentText() == "keep":
            locs = None
        if locs is not None:
            locs = replace.remap_locators(
                locs, [b.name for b in (info["bones"] or donor.source.bones)],
                [b.name for b in ((info["bones"] if use_rig
                                   else donor.source.bones))])
        try:
            blob = build_pmd.build(donor.source, meshes, locators=locs,
                                   bones=info["bones"] if use_rig else None,
                                   joint_names=info["joint_names"])
            src = pmd_mod.parse(blob, Path(path).name)
        except Exception as e:                            # noqa: BLE001
            QtWidgets.QMessageBox.critical(self, "Build failed", str(e))
            self.pending = None
            return

        preview = scene.Model(Path(path).name, src)
        for b in src.batches:
            sm = scene._flatten(b)
            if sm is not None:
                preview.meshes.append(sm)
        preview.sockets += scene.sockets_from(src)
        preview.texture, preview.texture_name = donor.texture, donor.texture_name
        if tex is not None:
            rgba, w, h = tex
            try:
                preview.texture = pdw_mod.parse(
                    build_pdw.build([(rgba, w, h)]), "imported")
                preview.texture_name = "imported %dx%d" % (w, h)
            except Exception:                             # noqa: BLE001
                pass
        # Clips bind by name, so they follow whichever skeleton is in place --
        # which is the point of keeping the aircraft's names when you can.
        for c in donor.clips:
            preview.clips.append(scene.bind_clip(preview, c.source, c.name))
        # And the glTF's own animations, so an imported one can actually be
        # looked at. Without this the clip list shows only the aircraft's, which
        # reads as the importer not having found the animation at all.
        for c in info.get("clips") or ():
            bound = self._bind_imported(preview, c)
            if bound is not None:
                preview.clips.insert(0, bound)
        preview.blend = donor.blend

        self.craft.model = preview
        self.renames = {}
        self.edited = False
        self.view.set_model(preview)
        self._refresh_tables()
        self.sockets.refresh(-1)
        self.bones.refresh(-1)
        self.surfaces.refresh()
        self.clips.blockSignals(True)
        self.clips.clear()
        self.clips.addItem("(bind pose)")
        for c in preview.clips:
            self.clips.addItem(c.name)
        self.clips.blockSignals(False)
        self.clips.setCurrentIndex(0)
        self.act_pack.setEnabled(True)
        self.act_revert.setEnabled(True)
        bits = ["%s: %d triangles" % (Path(path).name, preview.triangle_count())]
        if info["scale"] != 1.0:
            bits.append("scaled x%.4f" % info["scale"])
        if use_rig:
            bits.append("%d bones from the glTF, clips will be retargeted"
                        % len(info["bones"]))
        elif info["unmatched_bones"]:
            bits.append("%d bone(s) with no counterpart here, folded onto the "
                        "body: %s" % (len(info["unmatched_bones"]),
                                      ", ".join(info["unmatched_bones"][:5])))
        if info.get("clips"):
            bits.append("%d animation(s) in the file" % len(info["clips"]))
        self.statusBar().showMessage("   |   ".join(bits))

        # The failure nobody sees coming: the model arrives, the skeleton is
        # right, the clips are right, and every vertex is weighted to the body,
        # so the aircraft flies with its control surfaces moving inside a mesh
        # that does not follow them.
        census = preview.weight_census()
        idle = [b.name for b in preview.bones
                if not census.get(b.index) and b.parent >= 0]
        driven = self._driven_bones(preview)
        # Some driven bones carry no geometry in the shipped model either --
        # the F-22's ABEFF is an afterburner effect anchor -- so only say
        # something when geometry was actually lost.
        sc = donor.weight_census()
        bare = {b.name.upper() for b in donor.bones if not sc.get(b.index)}
        stuck = [n for n in idle if n.upper() in driven and n.upper() not in bare]
        if stuck:
            QtWidgets.QMessageBox.warning(
                self, "Nothing is weighted to the moving parts",
                "The model imported, and the aircraft's %d control-surface "
                "rules are intact -- but %d of the bones they drive have no "
                "vertices weighted to them:\n\n    %s\n\n"
                "In game those bones will move and the mesh will not follow, "
                "so the aircraft looks completely rigid. Weight the flaps, "
                "elevators and rudders to bones of these names in your "
                "modelling package and import again.\n\n"
                "The control surfaces tab lists all of them."
                % (len(driven), len(stuck), ", ".join(stuck[:12])))
            self.tabs.setCurrentWidget(self.surfaces)

    def _driven_bones(self, model) -> set:
        """Bone names the `.MPD` mixer drives, uppercased."""
        blend = getattr(model, "blend", None)
        if blend is None:
            return set()
        src = next((c for c in model.clips if c.source is not None), None)
        names = ([n.name for n in src.source.nodes] if src is not None
                 else [b.name for b in model.bones])
        return {names[i].upper() for s in blend.slots for i in s.nodes
                if i < len(names)}

    def _bind_imported(self, model, clip):
        """A glTF animation, made playable in the viewport.

        It goes through the `.ANM` writer and straight back through the reader
        rather than being wired up directly, so what plays here is what the
        format can actually hold -- the 1/32766 quantisation, the 60 Hz frames
        and the terminator convention included. A clip that looks right in this
        window is a clip that will look right in the game.
        """
        from acxmodel import anm as anm_mod, build_anm
        try:
            blob = build_anm.build(clip.nodes, clip.frame_count, loop=clip.loop)
            src = anm_mod.parse(blob, clip.name)
        except Exception:                                 # noqa: BLE001
            return None
        bound = scene.bind_clip(model, src, f"{clip.name}   (imported)")
        return bound if bound.channels else None

    def _revert(self):
        self.pending = None
        self._reload()
        self.statusBar().showMessage("back to the stock model", 4000)

    def _edits(self):
        """The current level of detail's edits, as `replace.Edits`."""
        from acxmodel import build_pmd, replace
        m = self.model()
        ed = replace.Edits()
        if not self.edited or m is None:
            return ed
        lod = self.lod.currentText()
        kw = {"bones": list(m.bones),
              "locators": [s.locator(i) for i, s in enumerate(m.sockets)],
              "locator_names": [b.name for b in m.bones],
              "renames": dict(self.renames)}
        if self.pending is None:
            # No import: the aircraft's own geometry is re-encoded against the
            # edited skeleton, so a rename or a reparent carries the weights.
            kw["meshes"] = build_pmd.meshes_from(m)
            kw["joint_names"] = [b.name for b in m.bones]
        ed.set(lod, **kw)
        return ed

    def _plan(self, lods=None):
        from acxmodel import replace
        if lods is None:
            # Edits belong to the level of detail they were made on; an import
            # goes wherever the pack dialog said.
            lods = (self.pack_lods or "airframe") if self.pending \
                else self.lod.currentText()
        return replace.plan(
            self.ar, self.craft.index, self.pending[:3] if self.pending else None,
            self._edits(), lods=lods,
            skeleton=self.policy["skeleton"].currentText(),
            animation=self.policy["animation"].currentText(),
            sockets=self.policy["sockets"].currentText())

    def _pack(self):
        if not self.craft or not (self.pending or self.edited):
            return
        from acxmodel import replace
        fig = self.craft.index
        available = scene.available_lods(self.ar, fig)
        if self.pending:
            # Edits are per level of detail and go where they were made; an
            # imported model has to be told which sets it belongs in.
            want = self.pack_lods or "".join(
                x for x in available if x in scene.AIRFRAME_LODS)
            dlg = LodDialog(self, fig, available, set(want))
            if dlg.exec() != QtWidgets.QDialog.Accepted:
                return
            self.pack_lods = dlg.chosen()
            if not self.pack_lods:
                QtWidgets.QMessageBox.warning(
                    self, "Nothing selected",
                    "Pick at least one model to replace.")
                return
        try:
            plan = self._plan()
        except (replace.PlanError, Exception) as e:       # noqa: BLE001
            QtWidgets.QMessageBox.critical(self, "Packing failed", str(e))
            return

        body = "\n".join(f"   {r:16s} {w}" for r, w in plan.actions)
        warn = ("\n\nWorth knowing:\n"
                + "\n".join("   " + w for w in plan.warnings)
                if plan.warnings else "")
        where = ""
        if self.pending:
            left = [x for x in available if x not in self.pack_lods]
            where = (f"Models: {', '.join(self.pack_lods)}"
                     + (f"   (leaving {', '.join(left)} alone)" if left else "")
                     + "\n\n")
        if QtWidgets.QMessageBox.question(
                self, "Make mod",
                f"{where}This mod will replace {len(plan.entries)} record(s):"
                f"\n\n{body}{warn}\n\nWrite it?",
                QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel
        ) != QtWidgets.QMessageBox.Ok:
            return

        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Make mod", "FIG%02d_replacement.acxm" % fig,
            "Ace Combat X model mod (*.acxm)")
        if not path:
            return
        default = (Path(self.pending[3]).stem if self.pending
                   else f"{self.craft.short_name or 'FIG%02d' % fig} edit")
        name, ok = QtWidgets.QInputDialog.getText(
            self, "Mod details", "Name:", text=default)
        if not ok:
            return
        author, _ = QtWidgets.QInputDialog.getText(
            self, "Mod details", "Author (optional):")
        try:
            replace.write(path, plan, {
                "name": name, "author": author,
                "aircraft": self.craft.short_name,
                "source": Path(self.pending[3]).name if self.pending else "",
                "triangles": self.model().triangle_count(),
                "tool": "acxmodelview"})
        except Exception as e:                            # noqa: BLE001
            QtWidgets.QMessageBox.critical(self, "Packing failed", str(e))
            return
        QtWidgets.QMessageBox.information(
            self, "Mod written",
            "%s\n\n%d record(s), %s.\n\nDrop it into your game's mods "
            "folder and start the game -- there is nothing else to do."
            % (path, len(plan.entries), _human(Path(path).stat().st_size)))

    def _change_game_folder(self):
        chosen = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Pick the game folder (game/ or game/cdi)")
        if not chosen:
            return
        _save_game_path(chosen)
        QtWidgets.QMessageBox.information(
            self, "Folder saved",
            "The new folder was saved. Close and reopen the program to "
            "load it.")

    def _export(self, fmt="glb"):
        if not self.craft:
            return
        fmt = fmt if fmt in ("glb", "obj") else "glb"
        stem = self.craft.model.name.rpartition(".")[0]
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export", f"{stem}.{fmt}",
            "glTF binary (*.glb)" if fmt == "glb" else "Wavefront OBJ (*.obj)")
        if not path:
            return
        from acxmodel.export import write_glb, write_obj
        (write_glb if fmt == "glb" else write_obj)(self.craft.model, path)
        self.statusBar().showMessage(f"wrote {path}", 5000)


def _human(n):
    if n < 1024:
        return "%d bytes" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%.1f MB" % (n / (1024.0 * 1024.0))


def selftest(root, limit=None):
    """Load and flatten every aircraft, with no display and no Qt."""
    ar = Archive(root)
    rows = scene.roster(ar)
    if limit:
        rows = rows[:limit]
    bad = 0
    for i, short, _long in rows:
        craft = scene.load_aircraft(ar, i)
        m = craft.model
        locals_ = [b.local for b in m.bones]
        palette, world = skin_palette(m, locals_)
        ok = (len(palette) == len(m.bones) and m.triangle_count() > 0
              and all(np.isfinite(p).all() for p in palette))
        for c in m.clips:
            for f in (0, c.frame_count // 2, max(c.frame_count - 1, 0)):
                pose = c.pose(float(f))
                ok = ok and all(np.isfinite(p).all() for p in pose)
        print(f"  {'ok  ' if ok else 'FAIL'} FIG{i:02d} {short:14s} "
              f"{m.vertex_count():6d}v {m.triangle_count():6d}t "
              f"{len(m.bones):3d} bones {len(m.sockets):3d} sockets "
              f"{len(m.clips)} clips")
        bad += not ok
    print(f"\n{len(rows)} aircraft, {bad} failures")
    return 1 if bad else 0


def screenshot(root, fig, path, frame=0.0, size=(1000, 720)):
    """Render one aircraft through the real GL path, off screen. Gate G10.

    This exercises the shaders, the skin palette upload and the texture path --
    everything `--selftest` cannot, because it never touches a GL context.
    """
    if not HAVE_QT:
        print("PySide6 is not installed", file=sys.stderr)
        return 2
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    ar = Archive(root)
    craft = scene.load_aircraft(ar, fig)
    view = View()
    view.resize(*size)
    view.set_model(craft.model)
    if craft.model.clips and frame:
        view.set_pose(craft.model.clips[0], frame)
    view.show()
    app.processEvents()
    img = view.grabFramebuffer()
    view.hide()
    img.save(path)
    nonempty = img.width() > 0 and img.height() > 0
    print(f"{craft.label} -> {path} ({img.width()}x{img.height()})")
    return 0 if nonempty else 1


# -- remembered game folder --------------------------------------------------

def _config_path() -> Path:
    """Where the last-picked game folder is stored, so double-clicking the
    launcher never needs a path typed at a command line."""
    base = os.environ.get("APPDATA") or str(Path.home())
    d = Path(base) / "acxmodelview"
    d.mkdir(parents=True, exist_ok=True)
    return d / "config.json"


def _load_saved_game_path():
    try:
        data = json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    p = data.get("game_path")
    return p if p and Path(p).is_dir() else None


def _save_game_path(path):
    try:
        _config_path().write_text(json.dumps({"game_path": str(path)}),
                                  encoding="utf-8")
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("game", nargs="?", default=None,
                    help="an extracted game/ or game/cdi tree; omit to reuse "
                         "the last folder you picked, or to be asked")
    ap.add_argument("--fig", type=int, help="open this aircraft")
    ap.add_argument("--lang", default="EN")
    ap.add_argument("--selftest", action="store_true",
                    help="load everything headlessly and exit")
    ap.add_argument("--screenshot", metavar="PNG",
                    help="render one aircraft to a file and exit (gate G10)")
    ap.add_argument("--frame", type=float, default=0.0,
                    help="clip frame to pose for --screenshot")
    ap.add_argument("--as-installed", action="store_true",
                    help="show the tree as it is, mods and all, instead of "
                         "reading through to the pristine originals")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args(argv)

    if a.selftest:
        if not a.game:
            print("--selftest needs a game path", file=sys.stderr)
            return 2
        return selftest(a.game, a.limit)
    if a.screenshot:
        if not a.game:
            print("--screenshot needs a game path", file=sys.stderr)
            return 2
        return screenshot(a.game, a.fig if a.fig is not None else 2,
                          a.screenshot, a.frame)
    if not HAVE_QT:
        print("PySide6 is not installed; only --selftest and the CLI work.",
              file=sys.stderr)
        return 2
    app = QtWidgets.QApplication(sys.argv[:1])

    # No path on the command line: reuse whatever folder was picked last
    # time, or ask for one with a folder dialog -- so a double-clicked
    # launcher never needs a path typed anywhere.
    game_path = a.game or _load_saved_game_path()
    ar = None
    while ar is None:
        if not game_path:
            game_path = QtWidgets.QFileDialog.getExistingDirectory(
                None, "Pick the game folder (game/ or game/cdi)")
            if not game_path:
                return 0
        try:
            # Author against the aircraft as it shipped. A tree with a mod
            # still applied would otherwise supply that mod as the
            # "original", and a second pass would inherit its renamed bones
            # and missing hardpoints without saying so.
            ar = Archive(game_path, stock=not a.as_installed)
        except Exception as e:                            # noqa: BLE001
            QtWidgets.QMessageBox.critical(
                None, "Couldn't open that folder", str(e))
            game_path = None
    _save_game_path(game_path)
    print(f"[acxmodelview] opened {game_path!r}, "
          f"{len(scene.roster(ar, a.lang))} aircraft found")

    w = Window(ar, a.fig, a.lang)
    w.show()
    if ar.modded:
        w.statusBar().showMessage(
            f"{len(ar.modded)} region(s) in this tree have a mod applied; "
            f"showing the originals from mods/.originals. "
            f"Pass --as-installed to see what is actually in the tree.", 15000)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
