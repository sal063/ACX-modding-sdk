"""The OpenGL viewport: the aircraft, its skin, its hardpoints, and the
control surfaces actually deflecting.

GL 3.3 core through a `QOpenGLWidget`, GPU skinning with a `mat4[40]` uniform
per draw, matching what `sub_1E61A4` uploads.

Three things a plain model viewer does not do:

  * The mixer runs.  `FIG##.MPD` is the control-surface blend table
    (`Anim_BlendEval`, 0x1b1ce8): each slot maps the control inputs through up
    to five terms onto a 0..1 value, which seeks the aircraft's own clip for
    the bones that slot names.  Moving the pitch slider deflects the elevators
    at the speed-dependent authority the shipped table carries, so a
    replacement whose bones were renamed shows up as a model welded solid.
  * Hardpoints are named.  A `WEP%02d_%02d` locator is the rail for that row of
    `WPN_PRM`, so rails the current loadout will use are drawn differently from
    ones nothing looks up.
  * The hit shape is drawn.  PL_PARAM +216..+287 is six collision probes, and
    `sub_7015C` sweeps those rather than the mesh against the world.
"""

from __future__ import annotations

import ctypes

import numpy as np

from .paths import ensure_acxmodel

ensure_acxmodel()

from acxmodel import convert                                  # noqa: E402

try:
    from PySide6 import QtCore, QtGui
    from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLShader,
                                  QOpenGLShaderProgram, QOpenGLTexture,
                                  QOpenGLVertexArrayObject)
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
    HAVE_QT = True
except ImportError:                                            # noqa: BLE001
    HAVE_QT = False
    QOpenGLWidget = object

MAX_BONES = 40          # build_pmd.MAX_BONES; the largest the disc ships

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
    vec4 c = uHasTex == 1 ? texture(uTex, vUV) : vec4(0.74, 0.76, 0.80, 1.0);
    c *= uTint;
    if (c.a < uCutoff) discard;
    if (uWire == 1) { oColor = vec4(0.25, 0.95, 0.65, 1.0); return; }
    if (uUnlit == 0) {
        // The meshes are open shells and the engine does not cull, so a
        // backface has to light as if its normal were flipped.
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
    s = s / n if n > 1e-8 else np.array([1.0, 0.0, 0.0])
    u = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m


def skin_palette(model, locals_):
    """`palette[i] = inverseBind[i] * animatedWorld[i]` (sub_1E24D8)."""
    world = []
    for b, lm in zip(model.bones, locals_):
        world.append(lm if b.parent < 0 else lm @ world[b.parent])
    return [b.inverse_bind @ w for b, w in zip(model.bones, world)], world


# ---------------------------------------------------------------------------
# the control-surface mixer, as a pose
# ---------------------------------------------------------------------------

class Mixer:
    """`FIG##.MPD` evaluated against live control inputs.

    `Anim_BlendEval` walks the slots, each combining up to five terms into a
    0..1 value, and that value seeks the clip for the animation nodes the slot
    names.  The node table equals the bone table in every shipped model, and
    the aircraft's own clip is the authority on what a node id meant, so the
    mapping is by name through that clip.

    Inputs are the engine's own vector: index 0 is a hardwired zero and 1..6
    are the replayed control state -- 1 pitch, 2 yaw, 3 roll on 0..100 about a
    neutral of 50, and 6 airspeed as an s16 that every shipped rule maps over
    [1000..2000] onto [100..20], which is control authority falling to a fifth
    as speed rises.
    """

    def __init__(self, model):
        self.model = model
        self.blend = getattr(model, "blend", None)
        self.clip = next((c for c in model.clips if c.source is not None), None)
        self.inputs = [0.0, 50.0, 50.0, 50.0, 0.0, 0.0, 1000.0]
        names = ([n.name for n in self.clip.source.nodes] if self.clip
                 else [b.name for b in model.bones])
        by_name = {b.name.upper(): b.index for b in model.bones}
        #: slot -> [bone index], resolved by name the way the engine does
        self.slot_bones = []
        for s in (self.blend.slots if self.blend else []):
            bones = []
            for nid in s.nodes:
                nm = names[nid] if nid < len(names) else ""
                bi = by_name.get(nm.upper())
                if bi is not None:
                    bones.append(bi)
            self.slot_bones.append(bones)

    @property
    def usable(self) -> bool:
        return self.blend is not None and self.clip is not None

    def values(self) -> list:
        if self.blend is None:
            return []
        return [s.evaluate(self.inputs) for s in self.blend.slots]

    def pose(self) -> list:
        """Local matrices for every bone, mixer applied where it reaches."""
        base = [b.local.copy() for b in self.model.bones]
        if not self.usable:
            return base
        frames = max(self.clip.frame_count - 1, 1)
        for slot, bones, value in zip(self.blend.slots, self.slot_bones,
                                      self.values()):
            if not bones:
                continue
            posed = self.clip.pose(value * frames)
            for bi in bones:
                if 0 <= bi < len(base):
                    base[bi] = posed[bi]
        return base

    def report(self) -> list:
        """(names, inputs, value, will it move) per slot, for the panel."""
        out = []
        if self.blend is None:
            return out
        census = self.model.weight_census()
        for slot, bones, value in zip(self.blend.slots, self.slot_bones,
                                      self.values()):
            names = [self.model.bones[b].name for b in bones]
            verts = sum(census.get(b, 0) for b in bones)
            inputs = sorted({t.input_name for t in slot.terms
                             if t.input_name != "zero"})
            moves = bool(bones) and verts > 0 and self.clip is not None
            out.append({"slot": slot.index, "bones": names, "inputs": inputs,
                        "value": value, "verts": verts, "moves": moves,
                        "terms": slot.terms})
        return out


# ---------------------------------------------------------------------------
# the widget
# ---------------------------------------------------------------------------

class Viewport(QOpenGLWidget):
    """Orbit with the left button, pan with the right, wheel dollies."""

    picked = QtCore.Signal(str, int) if HAVE_QT else None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = None
        self.mixer = None
        self.prog = None
        self.line_prog = None
        self.batches = []
        self.textures = {}
        self.yaw, self.pitch, self.dist = 35.0, 20.0, 3.0
        self.centre = np.zeros(3, np.float32)
        self.pan = np.zeros(3, np.float32)
        self.last = None
        self.show_sockets = True
        self.show_bones = False
        self.show_hitshape = False
        self.show_conditional = False
        self.textured = True
        self.wireframe = False
        self.selected_socket = -1
        self.live_hardpoints = set()      # names the current loadout uses
        self.hit_points = []              # six (x, y, z) probes, model units
        self.palette = None
        self.world = None
        self._lines = None
        self._line_vbo = None
        self._line_n = 0
        self.clip = None
        self.frame = 0.0
        self.setMinimumSize(520, 360)
        if HAVE_QT:
            self.setFocusPolicy(QtCore.Qt.StrongFocus)
            fmt = QtGui.QSurfaceFormat()
            fmt.setVersion(3, 3)
            fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
            fmt.setDepthBufferSize(24)
            fmt.setSamples(4)
            self.setFormat(fmt)

    # -- setup ------------------------------------------------------------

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
        self.mixer = Mixer(model) if model is not None else None
        self.selected_socket = -1
        if model is not None:
            lo, hi = model.bounds()
            self.centre = ((lo + hi) / 2).astype(np.float32)
            self.dist = float(max(np.linalg.norm(hi - lo), 1.0)) * 1.4
            self.pan[:] = 0
        self.repose()
        if self.prog is not None:
            self.makeCurrent()
            self._upload()
            self.doneCurrent()
        self.update()

    def repose(self):
        """Rebuild the skinning palette from the clip or the mixer."""
        if self.model is None:
            return
        if self.clip is not None:
            locals_ = self.clip.pose(self.frame)
        elif self.mixer is not None and self.mixer.usable:
            locals_ = self.mixer.pose()
        else:
            locals_ = [b.local for b in self.model.bones]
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
        if m is None:
            return
        if m.texture is not None:
            for sub in m.texture.images:
                # Decoded rows are already top-down and so are the raw UVs;
                # QOpenGLTexture does not flip on upload, so no flip here.
                img = QtGui.QImage(bytes(sub.rgba()), sub.width, sub.height,
                                   QtGui.QImage.Format_RGBA8888)
                tex = QOpenGLTexture(img)
                tex.setMinificationFilter(QOpenGLTexture.LinearMipMapLinear)
                tex.setMagnificationFilter(QOpenGLTexture.Linear)
                tex.setWrapMode(QOpenGLTexture.Repeat)
                self.textures[sub.index] = tex

        for i, sm in enumerate(m.meshes):
            nv = len(sm.positions)
            nrm = sm.normals if sm.normals is not None else np.zeros((nv, 3),
                                                                     np.float32)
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

    # -- camera -----------------------------------------------------------

    def _view_proj(self):
        y, p = np.radians(self.yaw), np.radians(self.pitch)
        eye = self.centre + self.pan + self.dist * np.array(
            [np.cos(p) * np.sin(y), np.sin(p), np.cos(p) * np.cos(y)],
            np.float32)
        v = look_at(eye, self.centre + self.pan,
                    np.array([0, 1, 0], np.float32))
        aspect = max(self.width(), 1) / max(self.height(), 1)
        return perspective(42.0, aspect, max(self.dist * 0.002, 0.02),
                           max(self.dist * 8.0, 200.0)) @ v

    def paintGL(self):
        GL = self.GL
        GL.glClearColor(0.09, 0.10, 0.13, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        if self.model is None or self.prog is None:
            return
        vp = self._view_proj()
        self.prog.bind()
        self.prog.setUniformValue1i(self.prog.uniformLocation("uSkinned"), 1)
        self._set_mat(self.prog, "uViewProj", vp)
        if self.palette:
            for i, pm in enumerate(self.palette[:MAX_BONES]):
                self._set_mat(self.prog, f"uBones[{i}]",
                              np.ascontiguousarray(pm.T, np.float32))
        GL.glEnable(GL.GL_DEPTH_TEST)
        for b in sorted(self.batches, key=lambda x: x["sm"].material.blended):
            sm = b["sm"]
            mat = sm.material
            if mat.conditional and not self.show_conditional:
                continue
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
            P = self.prog
            P.setUniformValue1i(P.uniformLocation("uHasTex"), 1 if tex else 0)
            P.setUniformValue1i(P.uniformLocation("uUnlit"),
                                1 if mat.unlit else 0)
            P.setUniformValue1i(P.uniformLocation("uWire"),
                                1 if self.wireframe else 0)
            P.setUniformValue1f(P.uniformLocation("uCutoff"),
                                (1.0 / 255.0) if mat.alpha_tested else 0.0)
            P.setUniformValue(P.uniformLocation("uTint"),
                              QtGui.QVector4D(1.0, 1.0, 1.0, 1.0))
            if tex:
                tex.bind(0)
                P.setUniformValue1i(P.uniformLocation("uTex"), 0)
            GL.glPolygonMode(GL.GL_FRONT_AND_BACK,
                             GL.GL_LINE if self.wireframe else GL.GL_FILL)
            b["vao"].bind()
            GL.glDrawElements(GL.GL_TRIANGLES, b["n"], GL.GL_UNSIGNED_INT, None)
            b["vao"].release()
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
        GL.glDepthMask(GL.GL_TRUE)
        GL.glDisable(GL.GL_BLEND)
        self.prog.release()
        if self.show_sockets or self.show_bones or self.show_hitshape:
            self._draw_overlay(vp)

    def _set_mat(self, prog, name, m):
        loc = prog.uniformLocation(name)
        if loc >= 0:
            prog.setUniformValue(loc, QtGui.QMatrix4x4(
                *np.ascontiguousarray(m, np.float32).reshape(-1)))

    # -- overlay ----------------------------------------------------------

    def socket_world(self, i):
        s = self.model.sockets[i]
        base = (self.world[s.bone] if self.world and s.bone < len(self.world)
                else np.eye(4))
        return (s.matrix @ base)[3, :3]

    def _build_overlay(self):
        segs = []
        m = self.model
        if m is None or not self.world:
            return np.zeros((0, 6), np.float32)
        span = float(max(np.linalg.norm(m.bounds()[1] - m.bounds()[0]), 1.0))
        k = span * 0.035

        if self.show_bones:
            for b in m.bones:
                w = self.world[b.index]
                p = w[3, :3]
                if b.parent >= 0:
                    q = self.world[b.parent][3, :3]
                    segs.append((q, p, (0.45, 0.55, 0.85)))
                for a, col in ((0, (0.9, 0.3, 0.3)), (1, (0.3, 0.9, 0.3)),
                               (2, (0.35, 0.55, 0.95))):
                    segs.append((p, p + w[a, :3] * k * 0.6, col))

        if self.show_sockets:
            for i, s in enumerate(m.sockets):
                mw = s.matrix @ (self.world[s.bone]
                                 if s.bone < len(self.world) else np.eye(4))
                p = mw[3, :3]
                live = s.name.upper() in self.live_hardpoints
                if i == self.selected_socket:
                    tint = (1.0, 0.95, 0.35)
                elif live:
                    tint = (1.0, 0.55, 0.15)
                else:
                    tint = (0.55, 0.55, 0.6)
                for a in range(3):
                    segs.append((p, p + mw[a, :3] * k, tint))

        if self.show_hitshape and self.hit_points:
            for p in self.hit_points:
                p = np.asarray(p, np.float32)
                for a in range(3):
                    d = np.zeros(3, np.float32)
                    d[a] = k * 0.8
                    segs.append((p - d, p + d, (0.95, 0.35, 0.75)))

        if not segs:
            return np.zeros((0, 6), np.float32)
        out = np.zeros((len(segs) * 2, 6), np.float32)
        for i, (a, b, c) in enumerate(segs):
            out[2 * i, :3] = a
            out[2 * i, 3:] = c
            out[2 * i + 1, :3] = b
            out[2 * i + 1, 3:] = c
        return out

    def _draw_overlay(self, vp):
        GL = self.GL
        if self._lines is None:
            self._lines = self._build_overlay()
            if self._line_vbo is None:
                self._line_vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
                self._line_vbo.create()
                self._line_vao = QOpenGLVertexArrayObject()
                self._line_vao.create()
            self._line_vao.bind()
            self._line_vbo.bind()
            self._line_vbo.allocate(self._lines.tobytes(), self._lines.nbytes)
            for loc, size, off in ((0, 3, 0), (1, 3, 3)):
                GL.glEnableVertexAttribArray(loc)
                GL.glVertexAttribPointer(loc, size, GL.GL_FLOAT, GL.GL_FALSE,
                                         6 * 4, ctypes.c_void_p(off * 4))
            self._line_vao.release()
            self._line_n = len(self._lines)
        if not self._line_n:
            return
        self.line_prog.bind()
        self._set_mat(self.line_prog, "uViewProj", vp)
        GL.glDisable(GL.GL_DEPTH_TEST)
        self._line_vao.bind()
        GL.glDrawArrays(GL.GL_LINES, 0, self._line_n)
        self._line_vao.release()
        GL.glEnable(GL.GL_DEPTH_TEST)
        self.line_prog.release()

    def refresh_overlay(self):
        self._lines = None
        self.update()

    # -- input ------------------------------------------------------------

    def mousePressEvent(self, e):
        self.last = e.position()
        if e.button() == QtCore.Qt.LeftButton and self.show_sockets:
            i = self._pick_socket(e.position())
            if i is not None:
                self.selected_socket = i
                self._lines = None
                if self.picked:
                    self.picked.emit("socket", i)
                self.update()

    def _pick_socket(self, pos, radius=14.0):
        if self.model is None or not self.world:
            return None
        vp = self._view_proj()
        w, h = max(self.width(), 1), max(self.height(), 1)
        best, best_d = None, radius
        for i in range(len(self.model.sockets)):
            p = self.socket_world(i)
            c = vp @ np.append(np.asarray(p, np.float32), 1.0)
            if c[3] <= 1e-6:
                continue
            sx = (c[0] / c[3] * 0.5 + 0.5) * w
            sy = (1.0 - (c[1] / c[3] * 0.5 + 0.5)) * h
            d = float(np.hypot(sx - pos.x(), sy - pos.y()))
            if d < best_d:
                best, best_d = i, d
        return best

    def mouseMoveEvent(self, e):
        if self.last is None:
            return
        dx = e.position().x() - self.last.x()
        dy = e.position().y() - self.last.y()
        self.last = e.position()
        if e.buttons() & QtCore.Qt.LeftButton:
            self.yaw -= dx * 0.4
            self.pitch = max(-89.0, min(89.0, self.pitch + dy * 0.4))
        elif e.buttons() & (QtCore.Qt.RightButton | QtCore.Qt.MiddleButton):
            y = np.radians(self.yaw)
            right = np.array([np.cos(y), 0.0, -np.sin(y)], np.float32)
            up = np.array([0.0, 1.0, 0.0], np.float32)
            k = self.dist * 0.0016
            self.pan += (-dx * k) * right + (dy * k) * up
        self.update()

    def mouseReleaseEvent(self, e):
        self.last = None

    def wheelEvent(self, e):
        self.dist *= 0.88 if e.angleDelta().y() > 0 else 1.14
        self.dist = max(0.05, min(self.dist, 100000.0))
        self.update()
