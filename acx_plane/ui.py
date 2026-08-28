"""The window.

A thin shell over `project`, `stats`, `catalog`, `build` and `glview`: every
control edits the project and asks the viewport to redraw, and nothing here
knows a file format.  That is what lets `acxplane.py --selftest` drive the
whole thing with no display.

Tabs, in the order they earn their keep:

    Stats      every one of the 392 bytes, grouped, with the engine arithmetic
               beside it -- the speed envelope solved by altitude, the control
               rates in degrees per second, and the clamp rows a fitted part
               will be held to.
    Loadout    the five weapon slots against WPN_PRM, the gun against GUN_PRM,
               and the hardpoints those weapons hang on.
    Art        glTF in, PNG skins in, per level of detail and per livery.
    Surfaces   the .MPD mixer, live: drag pitch and watch the elevators.
    Slot       add a roster entry rather than replacing one.
    Build      what the mod will contain, and writing it.
"""

from __future__ import annotations

import traceback
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from . import build as build_mod
from . import lua as lua_mod
from . import stats as stats_mod
from .catalog import CEILING_ROW, FLOOR_ROW, WEAPON_EMPTY, Catalog
from .glview import Viewport
from .paths import ensure_acxmodel, repo_root
from .project import (AIRFRAME_LODS, ALL_LODS, ArtEdit, NEW_SLOT, REPLACE,
                      Project, SkinEdit, SocketEdit)

ensure_acxmodel()

from acxmodel import Archive, scene                            # noqa: E402

TIER_COLOUR = {"traced": "#5fd07a", "inferred": "#d8b34a", "unknown": "#8b8b93"}


def _mono():
    f = QtGui.QFont("Consolas")
    f.setStyleHint(QtGui.QFont.Monospace)
    return f


#: Qt spin boxes are 32-bit signed, so a u32 field cannot offer its whole
#: range.  Every u32 in this table is a price and the ceiling row reads
#: 9,999,999, so nothing real is lost -- but the bound has to come from
#: somewhere, and it is better that it comes from here with a reason.
SPIN_MAX = 2 ** 31 - 1


def _spin(label: str, lo: int | None = None, hi: int | None = None):
    """A spin box bounded by what the field can actually hold.

    Taking the range off the schema rather than typing it in is what stops the
    loadout tab and `PL_PARAM.toml` drifting apart: change a field from u8 to
    u16 and the widget follows."""
    box = QtWidgets.QSpinBox()
    lim = stats_mod.limits_for(label)
    a, b = (lim if lim else (0, 255))
    box.setRange(max(int(a), -SPIN_MAX - 1) if lo is None else lo,
                 min(int(b), SPIN_MAX) if hi is None else hi)
    box.setToolTip(f"{label}: {int(a)} .. {int(b)}")
    return box


class Window(QtWidgets.QMainWindow):
    def __init__(self, game, fig: int = 11, lang: str = "EN"):
        super().__init__()
        self.setWindowTitle("Ace Combat X -- aircraft workbench")
        self.catalog = Catalog.open(game, lang)
        self.archive = Archive(game, stock=True)
        self.project = Project(self.catalog, REPLACE, fig)
        self.craft = None
        self.lod = "P"
        self.colour = 0
        self._loading = False

        self.view = Viewport()
        self.view.picked.connect(self._socket_picked)
        self.setCentralWidget(self._centre())
        self._roster_dock()
        self._panel_dock()
        self._status()
        self.select(fig)

    # -- layout -----------------------------------------------------------

    def _centre(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 0)
        self.lod_box = QtWidgets.QComboBox()
        self.lod_box.currentTextChanged.connect(self._lod_changed)
        self.col_box = QtWidgets.QComboBox()
        self.col_box.currentTextChanged.connect(self._colour_changed)
        bar.addWidget(QtWidgets.QLabel("LOD"))
        bar.addWidget(self.lod_box)
        bar.addWidget(QtWidgets.QLabel("livery"))
        bar.addWidget(self.col_box)
        bar.addSpacing(12)
        for label, attr, on in (("sockets", "show_sockets", True),
                                ("bones", "show_bones", False),
                                ("hit shape", "show_hitshape", False),
                                ("gear/damage", "show_conditional", False),
                                ("wire", "wireframe", False),
                                ("texture", "textured", True)):
            cb = QtWidgets.QCheckBox(label)
            cb.setChecked(on)
            cb.toggled.connect(
                lambda v, a=attr: (setattr(self.view, a, v),
                                   self.view.refresh_overlay()))
            bar.addWidget(cb)
        bar.addStretch(1)
        lay.addLayout(bar)
        lay.addWidget(self.view, 1)
        lay.addWidget(self._transport())
        lay.addWidget(self._controls())
        return w

    def _transport(self) -> QtWidgets.QWidget:
        """Clip playback, so an imported animation can be watched.

        A clip and the mixer are alternatives, not layers: the mixer seeks the
        clip itself, so picking a clip here takes it over and `(mixer)` gives
        it back."""
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.addWidget(QtWidgets.QLabel("clip"))
        self.clip_box = QtWidgets.QComboBox()
        self.clip_box.setMinimumWidth(200)
        self.clip_box.currentIndexChanged.connect(self._clip_changed)
        lay.addWidget(self.clip_box)
        self.play_btn = QtWidgets.QPushButton("play")
        self.play_btn.setCheckable(True)
        self.play_btn.toggled.connect(self._play)
        lay.addWidget(self.play_btn)
        self.frame_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.frame_slider.setRange(0, 100)
        self.frame_slider.valueChanged.connect(self._scrub)
        lay.addWidget(self.frame_slider, 1)
        self.frame_label = QtWidgets.QLabel("-")
        self.frame_label.setFont(_mono())
        self.frame_label.setMinimumWidth(130)
        lay.addWidget(self.frame_label)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        return w

    def _refresh_clips(self) -> None:
        self._loading = True
        try:
            self.clip_box.clear()
            self.clip_box.addItem("(mixer)", None)
            if self.craft is not None:
                # A record keeps its name when its contents are replaced, so
                # an imported clip still reads as `FIG11P00.ANM`. Say which
                # ones the import rewrote, or it looks like the old aircraft's
                # animation is still playing.
                over = getattr(self, "_preview_over", {})
                for i, cl in enumerate(self.craft.model.clips):
                    self.clip_box.addItem(
                        f"{cl.name}  {cl.frame_count}f  "
                        f"{len(cl.channels)} bones"
                        + ("  loop" if cl.loops else "")
                        + ("  [imported]" if cl.name.upper() in over else ""), i)
        finally:
            self._loading = False
        self.view.clip = None
        self.view.frame = 0.0
        self.play_btn.setChecked(False)
        self.frame_label.setText("-")

    def _clip_changed(self, i: int) -> None:
        if self._loading or self.craft is None:
            return
        idx = self.clip_box.itemData(i)
        if idx is None:
            self.view.clip = None
            self.play_btn.setChecked(False)
            self.frame_label.setText("-")
        else:
            self.view.clip = self.craft.model.clips[idx]
            self.frame_slider.setRange(0, max(self.view.clip.frame_count - 1, 1))
            self.frame_slider.setValue(0)
            self.view.frame = 0.0
            self._label()
        self.view.repose()

    def _play(self, on: bool) -> None:
        if on and self.view.clip is not None:
            self.timer.start()
        else:
            self.timer.stop()

    def _tick(self) -> None:
        cl = self.view.clip
        if cl is None:
            return
        # The clip cursor advances 60 frames per second on both engine paths,
        # so the timeline is integer-framed at 60 Hz whatever the game runs at.
        f = self.view.frame + 60.0 * self.timer.interval() / 1000.0
        if f >= cl.frame_count - 1:
            f = 0.0 if cl.loops else float(cl.frame_count - 1)
            if not cl.loops:
                self.play_btn.setChecked(False)
        self.frame_slider.blockSignals(True)
        self.frame_slider.setValue(int(f))
        self.frame_slider.blockSignals(False)
        self.view.frame = f
        self._label()
        self.view.repose()

    def _scrub(self, v: int) -> None:
        if self.view.clip is None:
            return
        self.view.frame = float(v)
        self._label()
        self.view.repose()

    def _label(self) -> None:
        cl = self.view.clip
        if cl is None:
            self.frame_label.setText("-")
        else:
            self.frame_label.setText(
                f"{self.view.frame:6.1f} / {cl.frame_count}  "
                f"{self.view.frame / 60.0:5.2f}s")

    def _controls(self) -> QtWidgets.QWidget:
        """The control inputs the .MPD mixer runs on.

        Inputs 1 and 3 are recentred as (v - 50) / 50 by the engine, so they
        are 0..100 sticks about a neutral of 50; input 6 is an s16 airspeed
        every shipped rule maps over [1000..2000].
        """
        box = QtWidgets.QGroupBox("control surfaces -- drag to see them move")
        lay = QtWidgets.QGridLayout(box)
        lay.setContentsMargins(8, 4, 8, 4)
        self.sliders = {}
        rows = (("pitch", 1, 0, 100, 50), ("yaw", 2, 0, 100, 50),
                ("roll", 3, 0, 100, 50), ("input4", 4, 0, 100, 0),
                ("input5", 5, 0, 100, 0), ("speed", 6, 0, 3000, 1000))
        for r, (name, idx, lo, hi, init) in enumerate(rows):
            s = QtWidgets.QSlider(QtCore.Qt.Horizontal)
            s.setRange(lo, hi)
            s.setValue(init)
            val = QtWidgets.QLabel(str(init))
            val.setMinimumWidth(42)
            val.setFont(_mono())
            s.valueChanged.connect(
                lambda v, i=idx, l=val: self._input_changed(i, v, l))
            lay.addWidget(QtWidgets.QLabel(name), r // 3, (r % 3) * 3)
            lay.addWidget(s, r // 3, (r % 3) * 3 + 1)
            lay.addWidget(val, r // 3, (r % 3) * 3 + 2)
            self.sliders[idx] = s
        return box

    def _roster_dock(self) -> None:
        self.roster = QtWidgets.QListWidget()
        self.roster.setFont(_mono())
        for i in range(self.catalog.aircraft_count()):
            if i == CEILING_ROW:
                text = f"{i:2d}  -- parts CEILING --"
            elif i == FLOOR_ROW:
                text = f"{i:2d}  -- parts FLOOR --"
            else:
                text = f"{i:2d}  {self.catalog.short_name(i):<12}"
            it = QtWidgets.QListWidgetItem(text)
            if i in (CEILING_ROW, FLOOR_ROW):
                it.setForeground(QtGui.QColor("#c98"))
            elif stats_mod.has_parts(i):
                it.setForeground(QtGui.QColor("#8cf"))
            self.roster.addItem(it)
        self.roster.currentRowChanged.connect(self.select)
        d = QtWidgets.QDockWidget("roster", self)
        d.setWidget(self.roster)
        d.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable)
        self.addDockWidget(QtCore.Qt.LeftDockWidgetArea, d)

    def _panel_dock(self) -> None:
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self._stats_tab(), "Stats")
        self.tabs.addTab(self._loadout_tab(), "Loadout")
        self.tabs.addTab(self._art_tab(), "Art")
        self.tabs.addTab(self._surfaces_tab(), "Surfaces")
        self.tabs.addTab(self._slot_tab(), "Slot")
        self.tabs.addTab(self._text_tab(), "Text")
        self.tabs.addTab(self._build_tab(), "Build")
        d = QtWidgets.QDockWidget("aircraft", self)
        d.setWidget(self.tabs)
        d.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable)
        d.setMinimumWidth(560)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, d)

    def _status(self) -> None:
        self.status = QtWidgets.QLabel("")
        self.statusBar().addWidget(self.status, 1)

    # -- stats ------------------------------------------------------------

    def _stats_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.summary = QtWidgets.QLabel()
        self.summary.setFont(_mono())
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        row = QtWidgets.QHBoxLayout()
        self.filter = QtWidgets.QLineEdit()
        self.filter.setPlaceholderText("filter fields")
        self.filter.textChanged.connect(self._refresh_stats)
        row.addWidget(self.filter, 1)
        self.only_known = QtWidgets.QCheckBox("only fields with a reader")
        self.only_known.toggled.connect(self._refresh_stats)
        row.addWidget(self.only_known)
        lay.addLayout(row)

        self.stat_tree = QtWidgets.QTreeWidget()
        self.stat_tree.setColumnCount(5)
        self.stat_tree.setHeaderLabels(["field", "value", "real", "stock",
                                        "clamp"])
        self.stat_tree.setFont(_mono())
        self.stat_tree.setAlternatingRowColors(True)
        self.stat_tree.itemChanged.connect(self._stat_edited)
        lay.addWidget(self.stat_tree, 1)

        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("revert this row")
        b.clicked.connect(self._revert_row)
        row.addWidget(b)
        b = QtWidgets.QPushButton("copy from...")
        b.clicked.connect(self._copy_from)
        row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        note = QtWidgets.QLabel(
            "green = a reader was found in the binary and the note names it; "
            "amber = named from the parts table rather than from a reader; "
            "grey = no reader anywhere, which for the flight block is a "
            "measurement rather than a shrug. Hover for the evidence.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888;")
        lay.addWidget(note)
        return w

    def _refresh_stats(self) -> None:
        self._loading = True
        try:
            self.stat_tree.clear()
            fig = self.project.fig
            row = self.project.row(fig)
            stock = self.catalog.aircraft_rows()[fig] \
                if fig < self.catalog.aircraft_count() else row
            rows = self.catalog.aircraft_rows()
            edited = self.project.edited_fields(fig)
            needle = self.filter.text().strip().lower()
            for group, fs in stats_mod.grouped():
                parent = QtWidgets.QTreeWidgetItem([group])
                parent.setFirstColumnSpanned(True)
                parent.setForeground(0, QtGui.QColor("#aab"))
                shown = 0
                for f in fs:
                    if self.only_known.isChecked() and not f.traced:
                        continue
                    if needle and needle not in (f.label + f.note).lower():
                        continue
                    v = row.get(f.label)
                    sv = stock.get(f.label)
                    clamp = stats_mod.clamp_range(rows, f)
                    it = QtWidgets.QTreeWidgetItem([
                        f"+{f.off:<4}{f.label}",
                        _fmt(v),
                        f.display(v) if f.scale and isinstance(v, (int, float))
                        else "",
                        _fmt(sv),
                        "" if clamp is None else f"{_fmt(clamp[0])} .. "
                                                 f"{_fmt(clamp[1])}",
                    ])
                    it.setFlags(it.flags() | QtCore.Qt.ItemIsEditable)
                    it.setData(0, QtCore.Qt.UserRole, f.off)
                    it.setForeground(0, QtGui.QColor(TIER_COLOUR[f.tier]))
                    if f.label in edited:
                        it.setForeground(1, QtGui.QColor("#ffd24a"))
                    lim = f.limits
                    tip = f"{f.type}"
                    if lim and not f.is_float:
                        tip += f", holds {lim[0]} .. {lim[1]}"
                    tip += "\n\n" + (f.note or "no note")
                    if clamp is not None:
                        tip += ("\n\nA fitted part can move this, and "
                                "Aircraft_ApplyParts clamps the result between "
                                "row 41 (floor) and row 40 (ceiling).")
                    for c in range(5):
                        it.setToolTip(c, tip)
                    parent.addChild(it)
                    shown += 1
                if shown:
                    self.stat_tree.addTopLevelItem(parent)
                    parent.setExpanded(group not in ("Hit points", "Unread",
                                                     "Padding"))
            self.stat_tree.resizeColumnToContents(0)
            self._refresh_summary()
        finally:
            self._loading = False

    def _refresh_summary(self) -> None:
        fig = self.project.fig
        row = self.project.row(fig)
        flight = stats_mod.Flight(row)
        short, long = self.project.name_of(fig)
        head = [f"FIG{fig:02d}  {short}   {long}"]
        if stats_mod.is_clamp_row(fig):
            head.append("This row is not an aircraft -- it is the parts "
                        + ("CEILING" if fig == CEILING_ROW else "FLOOR")
                        + " that Aircraft_ApplyParts clamps against.")
        else:
            head += flight.summary()
            head.append("upgrade parts: "
                        + ("yes" if stats_mod.has_parts(fig) else
                           "none -- Aircraft_ApplyParts only serves rows 24..30"))
        self.summary.setText("\n".join(head))

    def _stat_edited(self, item, column) -> None:
        if self._loading or column not in (1,):
            return
        off = item.data(0, QtCore.Qt.UserRole)
        if off is None:
            return
        f = next((x for x in stats_mod.fields() if x.off == off), None)
        if f is None:
            return
        text = item.text(1).strip()
        try:
            value = float(text) if f.is_float else int(text, 0)
        except ValueError:
            self._loading = True
            item.setText(1, _fmt(self.project.row(self.project.fig)
                                 .get(f.label)))
            self._loading = False
            self.status.setText(
                f"{f.label} (+{f.off}, {f.type}) takes a "
                f"{'number' if f.is_float else 'whole number'} -- {text!r} is "
                f"not one, so the field was left alone")
            return
        # Most of a 392-byte row is one-byte fields, and 999 in a hangar bar is
        # the first thing anybody tries. Clamp and say so, rather than storing
        # it and failing at build time with struct's own message, which names
        # neither the field nor the row.
        value, moved = f.clamp(value)
        self.project.set_stat(self.project.fig, f.label, value)
        item.setForeground(1, QtGui.QColor("#ffd24a"))
        self._loading = True
        if moved:
            item.setText(1, _fmt(value))
            lo, hi = f.limits
            self.status.setText(
                f"{f.label} is {f.type}, so it holds {lo} .. {hi} -- "
                f"{text} was clamped to {_fmt(value)}")
        else:
            self.status.setText("")
        item.setText(2, f.display(value) if f.scale else "")
        self._loading = False
        self._refresh_summary()
        self._refresh_hitshape()
        self._refresh_build()

    def _revert_row(self) -> None:
        self.project.stat_edits.pop(self.project.fig, None)
        self._refresh_stats()
        self._refresh_build()

    def _copy_from(self) -> None:
        names = [f"{i:2d}  {self.catalog.short_name(i)}"
                 for i in range(self.catalog.aircraft_count())]
        pick, ok = QtWidgets.QInputDialog.getItem(
            self, "copy stats from", "row", names, 0, False)
        if not ok:
            return
        src = int(pick.split()[0])
        row = self.catalog.aircraft_rows()[src]
        keep = {"hangar_order", "price"}
        for f in stats_mod.fields():
            if f.label in keep or not f.name:
                continue
            self.project.set_stat(self.project.fig, f.label, row[f.label])
        self._refresh_stats()
        self._refresh_build()

    # -- loadout ----------------------------------------------------------

    def _loadout_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.weapons = self.catalog.weapons()
        self.guns = self.catalog.guns()

        gun = QtWidgets.QGroupBox("gun")
        gl = QtWidgets.QFormLayout(gun)
        self.gun_box = QtWidgets.QComboBox()
        for g in self.guns:
            self.gun_box.addItem(f"{g.index}  {g.label}", g.index)
        self.gun_box.currentIndexChanged.connect(
            lambda i: self._set("gun_type", self.gun_box.itemData(i)))
        gl.addRow("GUN_PRM row (+314)", self.gun_box)
        self.gun_rounds = _spin("gun_rounds")
        self.gun_rounds.valueChanged.connect(
            lambda v: self._set("gun_rounds", v))
        gl.addRow("rounds (+316)", self.gun_rounds)
        self.gun_mount = _spin("gun_mount", hi=8)
        self.gun_mount.valueChanged.connect(lambda v: self._set("gun_mount", v))
        gl.addRow("muzzle preset (+290, 7-8 = twin)", self.gun_mount)
        self.missile_ammo = _spin("missile_ammo")
        self.missile_ammo.valueChanged.connect(
            lambda v: self._set("missile_ammo", v))
        gl.addRow("standard missiles (+313)", self.missile_ammo)
        lay.addWidget(gun)

        slots = QtWidgets.QGroupBox("special weapon slots -- the engine walks "
                                    "five of them")
        sl = QtWidgets.QGridLayout(slots)
        for c, h in enumerate(("", "weapon (WPN_PRM row)", "rounds",
                               "air-to-air", "air-to-ground", "price")):
            sl.addWidget(QtWidgets.QLabel(h), 0, c)
        self.slot_widgets = []
        for k in range(5):
            combo = QtWidgets.QComboBox()
            combo.addItem("255  (empty)", WEAPON_EMPTY)
            for wr in self.weapons:
                combo.addItem(f"{wr.index:3d}  {wr.name}", wr.index)
            combo.currentIndexChanged.connect(
                lambda _i, kk=k: self._slot_changed(kk))
            rounds = _spin(f"rounds_slot_{k}")
            rounds.valueChanged.connect(lambda _v, kk=k: self._slot_changed(kk))
            a2a = _spin(f"air_to_air_slot_{k}")
            a2a.valueChanged.connect(lambda _v, kk=k: self._slot_changed(kk))
            a2g = _spin(f"air_to_ground_slot_{k}")
            a2g.valueChanged.connect(lambda _v, kk=k: self._slot_changed(kk))
            price = _spin(f"price_slot_{k}")
            price.setSingleStep(100)
            price.valueChanged.connect(lambda _v, kk=k: self._slot_changed(kk))
            sl.addWidget(QtWidgets.QLabel(f"slot {k}"), k + 1, 0)
            for c, wdg in enumerate((combo, rounds, a2a, a2g, price), start=1):
                sl.addWidget(wdg, k + 1, c)
            self.slot_widgets.append((combo, rounds, a2a, a2g, price))
        lay.addWidget(slots)

        note = QtWidgets.QLabel(
            "Slots 3 and 4 are 0xFF on all forty shipped aircraft, but the "
            "loop that reads them, the TP_PARAM ammunition multipliers and the "
            "ceiling row all provide for five -- so filling them works. "
            "air-to-air and air-to-ground are not decoration: Aircraft_LockOn "
            "turns (the hangar bar + this) into the lock-on cone, bar/20 "
            "degrees, and into the reticle slew rate.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888;")
        lay.addWidget(note)

        hp = QtWidgets.QGroupBox("hardpoints on this model")
        hl = QtWidgets.QVBoxLayout(hp)
        self.socket_list = QtWidgets.QTableWidget(0, 5)
        self.socket_list.setHorizontalHeaderLabels(
            ["name", "rides", "x", "y", "z"])
        self.socket_list.setFont(_mono())
        self.socket_list.horizontalHeader().setStretchLastSection(True)
        self.socket_list.currentCellChanged.connect(
            lambda r, *a: self._socket_row(r))
        self.socket_list.itemChanged.connect(self._socket_edited)
        hl.addWidget(self.socket_list)
        row = QtWidgets.QHBoxLayout()
        for label, fn in (("add", self._socket_add),
                          ("duplicate", self._socket_dup),
                          ("mirror to other side", self._socket_mirror),
                          ("delete", self._socket_del)):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        hl.addLayout(row)
        hint = QtWidgets.QLabel(
            "A rail is found by name (sub_1F10E4): WEP12_00 is the mount for "
            "row 12 of WPN_PRM. Orange = a name the current loadout will look "
            "up; grey = nothing looks it up.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#888;")
        hl.addWidget(hint)
        lay.addWidget(hp, 1)
        return w

    def _slot_changed(self, k: int) -> None:
        if self._loading:
            return
        combo, rounds, a2a, a2g, price = self.slot_widgets[k]
        self.project.set_weapon(self.project.fig, k,
                                row=combo.currentData(),
                                rounds=rounds.value(),
                                air_to_air=a2a.value(),
                                air_to_ground=a2g.value(),
                                price=price.value())
        self._refresh_hardpoint_highlight()
        self._refresh_build()

    def _set(self, label: str, value) -> None:
        if self._loading:
            return
        self.project.set_stat(self.project.fig, label, value)
        self._refresh_build()

    def _refresh_loadout(self) -> None:
        self._loading = True
        try:
            row = self.project.row(self.project.fig)
            self.gun_box.setCurrentIndex(
                max(0, self.gun_box.findData(row.get("gun_type", 0))))
            self.gun_rounds.setValue(int(row.get("gun_rounds", 0)))
            self.gun_mount.setValue(int(row.get("gun_mount", 0)))
            self.missile_ammo.setValue(int(row.get("missile_ammo", 0)))
            for k, (combo, rounds, a2a, a2g, price) in \
                    enumerate(self.slot_widgets):
                w = int(row.get(f"weapon_slot_{k}", WEAPON_EMPTY))
                combo.setCurrentIndex(max(0, combo.findData(w)))
                rounds.setValue(int(row.get(f"rounds_slot_{k}", 0)))
                a2a.setValue(int(row.get(f"air_to_air_slot_{k}", 0)))
                a2g.setValue(int(row.get(f"air_to_ground_slot_{k}", 0)))
                price.setValue(int(row.get(f"price_slot_{k}", 0)))
        finally:
            self._loading = False
        self._refresh_sockets()

    def _refresh_sockets(self) -> None:
        self._loading = True
        blocked = self.socket_list.blockSignals(True)
        try:
            self.socket_list.setRowCount(0)
            if self.craft is None:
                return
            m = self.craft.model
            self.socket_list.setRowCount(len(m.sockets))
            for i, s in enumerate(m.sockets):
                bone = m.bones[s.bone].name if s.bone < len(m.bones) else "?"
                p = s.matrix[3, :3]
                for c, v in enumerate((s.name, bone, f"{p[0]:.3f}",
                                       f"{p[1]:.3f}", f"{p[2]:.3f}")):
                    it = QtWidgets.QTableWidgetItem(v)
                    if c == 1:
                        it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
                    self.socket_list.setItem(i, c, it)
            self.socket_list.resizeColumnsToContents()
        finally:
            self.socket_list.blockSignals(blocked)
            self._loading = False
        self._refresh_hardpoint_highlight()

    def _refresh_hardpoint_highlight(self) -> None:
        """Which mount names the current loadout will actually look up.

        The signals have to be blocked: recolouring a cell emits itemChanged
        exactly like a typed edit does, and without this every repaint would
        record eighteen hardpoint "edits" that change nothing and drag the
        whole .PMD into the mod."""
        live = set()
        row = self.project.row(self.project.fig)
        for k in range(5):
            w = int(row.get(f"weapon_slot_{k}", WEAPON_EMPTY))
            if w == WEAPON_EMPTY:
                continue
            for j in range(8):
                live.add(f"WEP{w:02d}_{j:02d}")
        self.view.live_hardpoints = live
        self.view.refresh_overlay()
        blocked = self.socket_list.blockSignals(True)
        try:
            for i in range(self.socket_list.rowCount()):
                it = self.socket_list.item(i, 0)
                if it is None:
                    continue
                colour = "#ff9030" if it.text().upper() in live else "#9a9aa2"
                it.setForeground(QtGui.QColor(colour))
        finally:
            self.socket_list.blockSignals(blocked)

    def _socket_row(self, r: int) -> None:
        self.view.selected_socket = r
        self.view.refresh_overlay()

    def _socket_picked(self, kind: str, i: int) -> None:
        if kind == "socket" and i < self.socket_list.rowCount():
            self.socket_list.setCurrentCell(i, 0)

    def _socket_edited(self, item) -> None:
        if self._loading or self.craft is None:
            return
        r = item.row()
        m = self.craft.model
        if r >= len(m.sockets):
            return
        s = m.sockets[r]
        name = self.socket_list.item(r, 0).text().strip()[:11]
        try:
            pos = tuple(float(self.socket_list.item(r, c).text())
                        for c in (2, 3, 4))
        except (ValueError, AttributeError):
            return
        bone = m.bones[s.bone].name if s.bone < len(m.bones) else ""
        from acxmodel import pmd as pmd_mod
        rot = pmd_mod.euler_xyz(s.matrix)
        self._replace_socket(SocketEdit(name=name, bone=bone, position=pos,
                                        rotation=rot, lod=self.lod))
        s.name = name
        s.matrix[3, :3] = pos
        self.view.refresh_overlay()
        self._refresh_hardpoint_highlight()
        self._refresh_build()

    def _replace_socket(self, edit: SocketEdit) -> None:
        self.project.sockets = [e for e in self.project.sockets
                                if not (e.lod == edit.lod
                                        and e.name.upper() == edit.name.upper())]
        self.project.sockets.append(edit)

    def _socket_add(self) -> None:
        if self.craft is None:
            return
        name, ok = QtWidgets.QInputDialog.getText(
            self, "new hardpoint",
            "name (WEP<row>_<index> is the rail for that WPN_PRM row)")
        if not ok or not name.strip():
            return
        from acxmodel import pmd as pmd_mod
        import numpy as np
        s = scene.Socket(name.strip()[:11], np.eye(4), 0)
        self.craft.model.sockets.append(s)
        self._replace_socket(SocketEdit(name=s.name, bone="", lod=self.lod))
        self._refresh_sockets()
        self._refresh_build()

    def _socket_dup(self) -> None:
        r = self.socket_list.currentRow()
        if self.craft is None or r < 0:
            return
        import numpy as np
        s = self.craft.model.sockets[r]
        name = self._free_socket_name(s.name)
        new = scene.Socket(name, np.array(s.matrix, copy=True), s.bone)
        self.craft.model.sockets.append(new)
        self._push_socket(new)
        self._refresh_sockets()
        self._refresh_build()

    def _socket_mirror(self) -> None:
        """The other side of the aircraft.  +X is starboard (convert.py)."""
        r = self.socket_list.currentRow()
        if self.craft is None or r < 0:
            return
        import numpy as np
        s = self.craft.model.sockets[r]
        m = np.array(s.matrix, copy=True)
        m[3, 0] = -m[3, 0]
        new = scene.Socket(self._free_socket_name(s.name), m, s.bone)
        self.craft.model.sockets.append(new)
        self._push_socket(new)
        self._refresh_sockets()
        self._refresh_build()

    def _push_socket(self, s) -> None:
        from acxmodel import pmd as pmd_mod
        bone = (self.craft.model.bones[s.bone].name
                if s.bone < len(self.craft.model.bones) else "")
        self._replace_socket(SocketEdit(
            name=s.name, bone=bone, position=tuple(float(x) for x in
                                                   s.matrix[3, :3]),
            rotation=pmd_mod.euler_xyz(s.matrix), lod=self.lod))

    def _socket_del(self) -> None:
        r = self.socket_list.currentRow()
        if self.craft is None or r < 0:
            return
        s = self.craft.model.sockets.pop(r)
        self._replace_socket(SocketEdit(name=s.name, lod=self.lod, delete=True))
        self._refresh_sockets()
        self._refresh_build()

    def _free_socket_name(self, base: str) -> str:
        taken = {s.name.upper() for s in self.craft.model.sockets}
        stem = base.rstrip("0123456789") or "WEP"
        for i in range(100):
            cand = f"{stem}{i:02d}"[:11]
            if cand.upper() not in taken:
                return cand
        return base

    # -- art --------------------------------------------------------------

    def _art_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)

        g = QtWidgets.QGroupBox("model -- glTF in")
        gl = QtWidgets.QVBoxLayout(g)
        self.art_list = QtWidgets.QListWidget()
        self.art_list.setFont(_mono())
        gl.addWidget(self.art_list)
        form = QtWidgets.QFormLayout()
        self.art_lods = QtWidgets.QLineEdit("".join(AIRFRAME_LODS))
        form.addRow("levels of detail", self.art_lods)
        self.art_fit = QtWidgets.QCheckBox(
            "scale to this aircraft's bounding sphere")
        self.art_fit.setChecked(True)
        form.addRow("", self.art_fit)
        self.art_skel = QtWidgets.QComboBox()
        self.art_skel.addItems(["auto", "keep", "gltf"])
        form.addRow("skeleton", self.art_skel)
        self.art_anim = QtWidgets.QComboBox()
        self.art_anim.addItems(["auto", "keep", "gltf", "retarget"])
        form.addRow("animation", self.art_anim)
        self.art_sock = QtWidgets.QComboBox()
        self.art_sock.addItems(["auto", "keep", "gltf"])
        form.addRow("mount points", self.art_sock)
        gl.addLayout(form)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("add glTF...")
        b.clicked.connect(self._add_gltf)
        row.addWidget(b)
        b = QtWidgets.QPushButton("remove")
        b.clicked.connect(lambda: self._drop(self.art_list, self.project.art))
        row.addWidget(b)
        b = QtWidgets.QPushButton("export this aircraft as glTF...")
        b.clicked.connect(self._export_gltf)
        row.addWidget(b)
        self.export_all_lods = QtWidgets.QCheckBox(
            "every level of detail, one file each")
        self.export_all_lods.setToolTip(
            "The levels do not share a skeleton -- P has 13 bones and K has "
            "one -- so they are written as separate files, named for the "
            "record each came from. Each one imports back on its own.")
        row.addWidget(self.export_all_lods)
        row.addStretch(1)
        gl.addLayout(row)
        lay.addWidget(g)

        g = QtWidgets.QGroupBox("skin -- PNG in, one .PDW out")
        gl = QtWidgets.QVBoxLayout(g)
        self.skin_list = QtWidgets.QListWidget()
        self.skin_list.setFont(_mono())
        gl.addWidget(self.skin_list)
        form = QtWidgets.QFormLayout()
        self.skin_lods = QtWidgets.QLineEdit("".join(AIRFRAME_LODS))
        form.addRow("levels of detail", self.skin_lods)
        self.skin_colour = QtWidgets.QComboBox()
        self.skin_colour.addItem("every livery", None)
        for c in range(4):
            self.skin_colour.addItem(f"livery {c}", c)
        form.addRow("livery", self.skin_colour)
        gl.addLayout(form)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("add PNG...")
        b.clicked.connect(self._add_skin)
        row.addWidget(b)
        b = QtWidgets.QPushButton("remove")
        b.clicked.connect(lambda: self._drop(self.skin_list,
                                             self.project.skins))
        row.addWidget(b)
        b = QtWidgets.QPushButton("export current skin as PNG...")
        b.clicked.connect(self._export_skin)
        row.addWidget(b)
        row.addStretch(1)
        gl.addLayout(row)
        lay.addWidget(g)

        note = QtWidgets.QLabel(
            "Width must be a multiple of 16 and height a multiple of 8 -- the "
            "PSP swizzle block. The importer quantises to 256 colours with "
            "alpha as a fourth dimension, because these textures use alpha for "
            "canopy glass and for the cut-outs on ordnance.\n"
            "G is the landing gear and F a one-triangle marker, so neither is "
            "in the default level-of-detail set: putting a fuselage in G parks "
            "a second aircraft where the wheels go.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888;")
        lay.addWidget(note)
        lay.addStretch(1)
        return w

    def _drop(self, widget, table) -> None:
        r = widget.currentRow()
        if 0 <= r < len(table):
            table.pop(r)
            widget.takeItem(r)
            self._reload_art()

    def _reload_art(self) -> None:
        """An import changed: rebuild the overlay and redraw."""
        self._preview_key = None
        lods = scene.available_lods(self._preview_archive(),
                                    self.project.art_source
                                    if self.project.mode == NEW_SLOT
                                    else self.project.fig)
        if lods and self.lod not in lods:
            self.lod = lods[0]
        self._load_model()
        self._refresh_build()

    def _add_gltf(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "import glTF", "", "glTF (*.gltf *.glb)")
        if not path:
            return
        lods = tuple(c for c in self.art_lods.text().upper() if c in ALL_LODS)
        self.project.art.append(ArtEdit(
            path=path, lods=lods or AIRFRAME_LODS, fit=self.art_fit.isChecked(),
            skeleton=self.art_skel.currentText(),
            animation=self.art_anim.currentText(),
            sockets=self.art_sock.currentText()))
        self.art_list.addItem(f"{Path(path).name}  -> {''.join(lods)}")
        self._reload_art()

    def _add_skin(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "import skin", "", "PNG (*.png)")
        if not path:
            return
        lods = tuple(c for c in self.skin_lods.text().upper() if c in ALL_LODS)
        self.project.skins.append(SkinEdit(
            path=path, lods=lods or AIRFRAME_LODS,
            colour=self.skin_colour.currentData()))
        self.skin_list.addItem(
            f"{Path(path).name}  -> {''.join(lods)} "
            f"{self.skin_colour.currentText()}")
        self._refresh_build()

    def _export_gltf(self) -> None:
        """The model as it is on screen, clips included.

        The writer has one entry point per container, so the extension picks
        it: .glb is self-contained, .gltf writes a sidecar .bin, and the
        embedded form inlines the buffer as a data URI."""
        if self.craft is None:
            return
        row = (self.project.art_source if self.project.mode == NEW_SLOT
               else self.project.fig)
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "export glTF", f"FIG{row:02d}{self.lod}.glb",
            "glTF binary (*.glb);;glTF + .bin (*.gltf)")
        if not path:
            return
        from acx_plane import artexport
        ar = self._preview_archive()
        try:
            if self.export_all_lods.isChecked():
                ext = ".gltf" if path.lower().endswith(".gltf") else ".glb"
                done, failed = artexport.export_all(
                    ar, row, Path(path).parent, self.colour, ext)
                self.status.setText(
                    f"wrote {len(done)} level(s) of detail to "
                    f"{Path(path).parent}"
                    + (f"  ({len(failed)} failed)" if failed else ""))
                for line in artexport.summary(done, failed):
                    print(line)
                return
            info = artexport.export_one(ar, row, self.lod, path, self.colour)
        except Exception as e:                                  # noqa: BLE001
            self.status.setText(f"export failed: {e}")
            return
        self.status.setText(
            f"wrote {path}  --  {info['triangles']} triangles, "
            f"{info['bones']} bones, {info['sockets']} mount points, "
            f"{info['clips']} clip(s)")

    def _export_skin(self) -> None:
        if self.craft is None or self.craft.model.texture is None:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "export skin",
            f"FIG{self.project.fig:02d}{self.lod}_{self.colour}.png",
            "PNG (*.png)")
        if not path:
            return
        from acxmodel import pdw as pdw_mod
        sub = self.craft.model.texture.images[0]
        pdw_mod.write_png(path, sub.width, sub.height, sub.rgba())
        self.status.setText(f"wrote {path}")

    # -- surfaces ---------------------------------------------------------

    def _surfaces_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.surface_head = QtWidgets.QLabel()
        self.surface_head.setWordWrap(True)
        lay.addWidget(self.surface_head)
        self.surface_table = QtWidgets.QTableWidget(0, 6)
        self.surface_table.setHorizontalHeaderLabels(
            ["slot", "bones", "driven by", "value", "verts", "state"])
        self.surface_table.setFont(_mono())
        self.surface_table.horizontalHeader().setStretchLastSection(True)
        self.surface_table.setEditTriggers(
            QtWidgets.QTableWidget.NoEditTriggers)
        lay.addWidget(self.surface_table, 1)
        note = QtWidgets.QLabel(
            "Three things have to line up for a control surface to deflect: a "
            "bone of that name exists, the clip moves it, and geometry is "
            "skinned to it. Get the first two and skip the third and the "
            "aircraft flies with a working, invisible elevator.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888;")
        lay.addWidget(note)
        return w

    def _refresh_surfaces(self) -> None:
        self.surface_table.setRowCount(0)
        mx = self.view.mixer
        if mx is None or mx.blend is None:
            self.surface_head.setText("This model has no .MPD "
                                      "control-surface table.")
            return
        rows = mx.report()
        working = sum(1 for r in rows if r["moves"])
        self.surface_head.setText(
            f"<b>{working} of {len(rows)}</b> mixer rules will visibly move "
            f"something. Values update as you drag the sliders below the "
            f"viewport.")
        self.surface_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            state = ("moves" if r["moves"]
                     else ("no bone of that name" if not r["bones"]
                           else "nothing is skinned to it"))
            vals = (str(r["slot"]), ", ".join(r["bones"]) or "-",
                    ", ".join(r["inputs"]) or "-", f"{r['value']:.3f}",
                    str(r["verts"]), state)
            for c, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                if not r["moves"]:
                    it.setForeground(QtGui.QColor("#c66"))
                self.surface_table.setItem(i, c, it)
        self.surface_table.resizeColumnsToContents()

    def _input_changed(self, index: int, value: int, label) -> None:
        label.setText(str(value))
        if self.view.mixer is not None:
            self.view.mixer.inputs[index] = float(value)
            self.view.repose()
            self._refresh_surfaces()

    # -- slot -------------------------------------------------------------

    def _slot_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        form = QtWidgets.QFormLayout()
        self.mode_box = QtWidgets.QComboBox()
        self.mode_box.addItem("replace this row", REPLACE)
        self.mode_box.addItem("add a roster slot", NEW_SLOT)
        self.mode_box.currentIndexChanged.connect(self._mode_changed)
        form.addRow("what this mod does", self.mode_box)

        self.slot_row = QtWidgets.QSpinBox()
        self.slot_row.setRange(FLOOR_ROW + 1, 63)
        self.slot_row.setValue(FLOOR_ROW + 1)
        self.slot_row.valueChanged.connect(self._slot_row_changed)
        form.addRow("new PL_PARAM row", self.slot_row)

        self.donor_box = QtWidgets.QComboBox()
        for i in range(min(self.catalog.aircraft_count(), CEILING_ROW)):
            self.donor_box.addItem(f"{i:2d}  {self.catalog.short_name(i)}", i)
        self.donor_box.setCurrentIndex(11)
        self.donor_box.currentIndexChanged.connect(
            lambda i: setattr(self.project, "donor",
                              self.donor_box.itemData(i)))
        form.addRow("start its stats from", self.donor_box)

        self.art_slot_box = QtWidgets.QComboBox()
        # The donor first, and by a distance: FIG40's five non-P sets are
        # FIG01 placeholders at half the size, so an aircraft cloned from it
        # changes shape when the camera switches level of detail, and its
        # WEP00/WEP02 rails do not match any real loadout.
        self.art_slot_box.addItem("same as the donor (recommended)", None)
        self.art_slot_box.addItem("40  NULLFIG -- only its P set is real", 40)
        for i in range(CEILING_ROW):
            self.art_slot_box.addItem(f"{i:2d}  {self.catalog.short_name(i)}", i)
        self.art_slot_box.currentIndexChanged.connect(self._art_slot_changed)
        form.addRow("borrow art from", self.art_slot_box)

        self.short_name = QtWidgets.QLineEdit()
        self.short_name.editingFinished.connect(self._names_changed)
        form.addRow("short name (MMES 762+i)", self.short_name)
        self.long_name = QtWidgets.QLineEdit()
        self.long_name.editingFinished.connect(self._names_changed)
        form.addRow("long name (MMES 351+i)", self.long_name)
        self.lang_box = QtWidgets.QComboBox()
        self.lang_box.addItem("EN only", ("EN",))
        self.lang_box.addItem("every language",
                              ("JP", "EN", "IT", "KR", "SP", "FR", "GE"))
        self.lang_box.currentIndexChanged.connect(
            lambda i: setattr(self.project, "languages",
                              self.lang_box.itemData(i)))
        form.addRow("write names to", self.lang_box)
        lay.addLayout(form)

        self.slot_note = QtWidgets.QLabel()
        self.slot_note.setWordWrap(True)
        self.slot_note.setFont(_mono())
        lay.addWidget(self.slot_note)

        explain = QtWidgets.QLabel(
            "<b>How a forty-first aircraft works.</b><br>"
            "The data half is ordinary. PL_PARAM grows; rows 40 and 41 stay "
            "exactly where Aircraft_ApplyParts addresses them by byte offset, "
            "so the upgrade system is untouched; the new row goes after them "
            "and the -1 sentinel in the +368 column moves past it, which is "
            "what lets Aircraft_RowForHangarSlot reach it. MMES grows and gets "
            "the names.<br><br>"
            "<b>Three things are not data</b>, and the generated script "
            "handles all three from Lua rather than by patching the binary:"
            "<ul>"
            "<li><b>The cursor.</b> Menu_ListStep splits the cursor as "
            "row = c % 20, column = c / 20 and flips columns with "
            "<tt>column ^= 1</tt>, so the list is a hard 2x20 grid and entry "
            "40 draws but cannot be reached. The script replaces that one leaf "
            "for lists longer than 40 and leaves every stock list to the "
            "original.</li>"
            "<li><b>Ownership.</b> Config_TestUnlock is unlockFlags[40] with "
            "fittedPart right after it, so row 42 reads into the fitted parts "
            "and the writers would corrupt them. The script answers the three "
            "accessors from its own table and suppresses the writers.</li>"
            "<li><b>Assets.</b> sub_69F34 builds FIG%02d from the row index, "
            "so row 42 asks for records the disc has not got. The whole set is "
            "cloned from the art slot into new/, which is what that directory "
            "is for -- no new regions, no reindexing.</li>"
            "</ul>"
            "It needs the mod-hosting build, because a --no-moddable build "
            "only honours hooks on indirect calls.")
        explain.setWordWrap(True)
        explain.setStyleSheet("color:#9a9;")
        lay.addWidget(explain)
        lay.addStretch(1)
        return w

    def _mode_changed(self, i: int) -> None:
        self.project.mode = self.mode_box.itemData(i)
        # Hardpoint edits belong to one model. Switching between replacing a
        # row and adding a slot changes which model that is, so carrying them
        # across would silently move another aircraft's rails.
        self.project.sockets = []
        if self.project.mode == NEW_SLOT:
            self.project.fig = self.slot_row.value()
        else:
            self.project.fig = max(0, self.roster.currentRow())
        self.select(self.project.fig if self.project.mode == REPLACE
                    else self.project.art_source)
        self._refresh_all()

    def _art_slot_changed(self, i: int) -> None:
        self.project.art_slot = self.art_slot_box.itemData(i)
        self.project.sockets = []          # they belonged to the old model
        if self.project.mode == NEW_SLOT:
            self.select(self.project.art_source)

    def _slot_row_changed(self, v: int) -> None:
        if self.project.mode == NEW_SLOT:
            self.project.fig = v
            self._refresh_all()

    def _names_changed(self) -> None:
        self.project.set_name(self.project.fig,
                              short=self.short_name.text(),
                              long=self.long_name.text())
        self._refresh_build()
        self._refresh_summary()

    # -- build ------------------------------------------------------------

    # -- the hangar description -------------------------------------------

    def _text_tab(self) -> QtWidgets.QWidget:
        """The blurb the hangar shows, and what each font makes of it.

        It is measured live because the game does not wrap: a line wider than
        the box runs off the right of the screen and the rest is unreadable,
        and there is no way to find that out from inside the game except by
        looking at it in seven languages."""
        from acx_plane.description import DESC_LINES, DESC_WIDTH

        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.addWidget(QtWidgets.QLabel(
            "Shown in the hangar, the shop and the livery screen. One editor "
            "line is one\ngame line -- the game does not wrap, so the breaks "
            "here are the breaks there.\nEvery shipped description is %d "
            "lines of at most %d half-width units."
            % (DESC_LINES, DESC_WIDTH)))

        self.desc_edit = QtWidgets.QPlainTextEdit()
        self.desc_edit.setFont(_mono())
        self.desc_edit.setPlaceholderText(
            "Leave empty to keep the donor's words.")
        self.desc_edit.textChanged.connect(self._description_changed)
        lay.addWidget(self.desc_edit, 1)

        self.desc_fold = QtWidgets.QCheckBox(
            "substitute a character a font has no cell for, when one is "
            "derivable (',' becomes '，' for Japanese)")
        self.desc_fold.setChecked(True)
        self.desc_fold.stateChanged.connect(lambda _: self._refresh_description())
        lay.addWidget(self.desc_fold)

        self.desc_table = QtWidgets.QTableWidget(0, 4)
        self.desc_table.setHorizontalHeaderLabels(
            ["language", "line", "width", "what the font makes of it"])
        self.desc_table.horizontalHeader().setStretchLastSection(True)
        self.desc_table.verticalHeader().setVisible(False)
        lay.addWidget(self.desc_table, 1)
        return w

    def _description_changed(self) -> None:
        text = self.desc_edit.toPlainText()
        self.project.description = text if text.strip() else None
        self._refresh_description()

    def _refresh_description(self) -> None:
        """One row per language per line: the measured width and any folding."""
        from acx_mes.fold import fold_to_font, describe as fold_note
        from acx_mes.game import LANG_ORDER, load_font
        from acx_mes.width import text_width
        from acx_plane.description import DESC_WIDTH

        t = getattr(self, "desc_table", None)
        if t is None:
            return
        lines = [l for l in self.desc_edit.toPlainText().split("\n")]
        if not any(l.strip() for l in lines):
            t.setRowCount(0)
            return
        rows = []
        for lang in LANG_ORDER:
            try:
                font = load_font(self.catalog.game, lang)
            except KeyError:
                continue
            for i, raw in enumerate(lines):
                if self.desc_fold.isChecked():
                    shown, subs, missing = fold_to_font(raw, font)
                else:
                    shown, subs = raw, []
                    missing = font.missing(raw)
                width = text_width(shown, lang)
                note = []
                if missing:
                    note.append("no cell for " + " ".join(repr(c)
                                                          for c in missing))
                elif subs:
                    note.append(fold_note(subs))
                if width > DESC_WIDTH:
                    note.append("runs off the box")
                rows.append((lang, i, width, missing or width > DESC_WIDTH,
                             "; ".join(note)))
        t.setRowCount(len(rows))
        for r, (lang, i, width, bad, note) in enumerate(rows):
            cells = [lang, str(i), f"{width} / {DESC_WIDTH}", note]
            for c, txt in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(txt)
                if bad:
                    item.setForeground(QtGui.QBrush(QtGui.QColor("#c8503c")))
                t.setItem(r, c, item)
        t.resizeColumnsToContents()

    def _build_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        form = QtWidgets.QFormLayout()
        self.mod_name = QtWidgets.QLineEdit(self.project.name)
        self.mod_name.textChanged.connect(
            lambda t: (setattr(self.project, "name", t or "mod"),
                       self._refresh_build()))
        form.addRow("mod folder name", self.mod_name)
        self.author = QtWidgets.QLineEdit()
        self.author.textChanged.connect(
            lambda t: setattr(self.project, "author", t))
        form.addRow("author", self.author)
        self.want_lua = QtWidgets.QCheckBox("emit the Lua half")
        self.want_lua.setChecked(True)
        self.want_lua.toggled.connect(
            lambda v: (setattr(self.project, "emit_lua", v),
                       self._refresh_build()))
        form.addRow("", self.want_lua)
        lay.addLayout(form)

        self.build_text = QtWidgets.QPlainTextEdit()
        self.build_text.setReadOnly(True)
        self.build_text.setFont(_mono())
        lay.addWidget(self.build_text, 1)

        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("preview")
        b.clicked.connect(lambda: self._refresh_build(deep=True))
        row.addWidget(b)
        b = QtWidgets.QPushButton("write to game/mods")
        b.clicked.connect(self._write_mod)
        row.addWidget(b)
        b = QtWidgets.QPushButton("write .acxm...")
        b.clicked.connect(self._write_acxm)
        row.addWidget(b)
        b = QtWidgets.QPushButton("show the Lua")
        b.clicked.connect(self._show_lua)
        row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        return w

    def _refresh_build(self, deep: bool = False) -> None:
        lines = list(self.project.report())
        if deep:
            try:
                out = build_mod.build(self.project, self.archive)
                lines += [""] + out.summary()
            except Exception as e:                             # noqa: BLE001
                lines += ["", "BUILD FAILED: " + str(e), traceback.format_exc()]
        else:
            lines += ["", "press preview to build it in memory"]
        self.build_text.setPlainText("\n".join(lines))

    def _write_mod(self) -> None:
        root = repo_root()
        mods = (root / "game" / "mods") if root else \
            Path(self.catalog.game) / "mods"
        try:
            out = build_mod.build(self.project, self.archive)
            path = build_mod.write_mod(out, mods, self.project.name)
        except Exception as e:                                 # noqa: BLE001
            QtWidgets.QMessageBox.critical(self, "build failed", str(e))
            return
        self.build_text.setPlainText(
            "\n".join(out.summary() + ["", f"written to {path}"]))
        self.status.setText(f"wrote {path}")

    def _write_acxm(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "write .acxm", f"{self.project.name}.acxm",
            "ACX mod (*.acxm)")
        if not path:
            return
        try:
            out = build_mod.build(self.project, self.archive)
            build_mod.write_acxm(out, path, self.project)
        except Exception as e:                                 # noqa: BLE001
            QtWidgets.QMessageBox.critical(self, "build failed", str(e))
            return
        self.status.setText(f"wrote {path}")

    def _show_lua(self) -> None:
        text = lua_mod.emit(self.project, 41)
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("the generated Lua")
        dlg.resize(860, 700)
        lay = QtWidgets.QVBoxLayout(dlg)
        ed = QtWidgets.QPlainTextEdit(text)
        ed.setReadOnly(True)
        ed.setFont(_mono())
        lay.addWidget(ed)
        dlg.exec()

    # -- selection --------------------------------------------------------

    def select(self, fig: int) -> None:
        # `art_slot` is None for "borrow the donor's art", so every caller has
        # to go through `art_source` to turn that into a row. Guarding here as
        # well because a None reaching `available_lods` fails inside a format
        # string, three frames away from the mistake.
        if fig is None:
            fig = self.project.art_source
        if fig is None or fig < 0:
            return
        if self.project.mode == REPLACE:
            self.project.fig = fig
        art = self.project.art_source if self.project.mode == NEW_SLOT else fig
        lods = scene.available_lods(self.archive, art)
        self._loading = True
        self.lod_box.clear()
        self.lod_box.addItems(lods or ["P"])
        self._loading = False
        self.lod = lods[0] if lods else "P"
        self._load_model()
        self._refresh_all()

    def _lod_changed(self, text: str) -> None:
        if self._loading or not text:
            return
        self.lod = text
        self._load_model()
        self._refresh_sockets()
        self._refresh_surfaces()

    def _colour_changed(self, text: str) -> None:
        if self._loading or not text:
            return
        try:
            self.colour = int(text)
        except ValueError:
            return
        self._load_model()

    def _preview_archive(self):
        """The stock archive, or it plus whatever the project has imported.

        Rebuilt only when an import actually changes, since it runs the real
        pipeline rather than a preview of one."""
        key = (tuple((a.path, a.lods, a.fit, a.scale, a.skeleton, a.geometry)
                     for a in self.project.art),
               tuple((s.path, s.lods, s.colour) for s in self.project.skins),
               tuple((s.lod, s.name, s.bone, s.delete, s.position)
                     for s in self.project.sockets),
               self.project.art_source, self.project.fig, self.project.mode)
        if key != getattr(self, "_preview_key", None):
            self._preview_key = key
            self._preview_over, self._preview_warnings = {}, []
            if self.project.art or self.project.skins or self.project.sockets:
                try:
                    self._preview_over, self._preview_warnings = \
                        build_mod.preview_records(self.project, self.archive)
                except Exception as e:                          # noqa: BLE001
                    self.status.setText(f"import failed: {e}")
        if not self._preview_over:
            return self.archive
        return build_mod.PreviewArchive(self.archive, self._preview_over)

    def _load_model(self) -> None:
        art = (self.project.art_source if self.project.mode == NEW_SLOT
               else self.project.fig)
        ar = self._preview_archive()
        try:
            self.craft = scene.load_aircraft(ar, art, self.lod, self.colour)
        except KeyError:
            self.craft = None
            self.view.set_model(None)
            self.status.setText(f"FIG{art:02d} has no model on this disc")
            return
        self._loading = True
        cols = scene.available_colours(ar, art, self.lod)
        self.col_box.clear()
        self.col_box.addItems([str(c) for c in cols] or ["0"])
        self._loading = False
        self.view.set_model(self.craft.model)
        self._refresh_clips()
        self._refresh_hitshape()
        m = self.craft.model
        imported = f"FIG{art:02d}{self.lod}.PMD" in getattr(
            self, "_preview_over", {})
        line = (f"FIG{art:02d}{self.lod}  {len(m.bones)} bones  "
                f"{m.triangle_count()} triangles  {len(m.sockets)} mount "
                f"points  {len(m.clips)} clip(s)"
                + ("   [imported]" if imported else "   [stock]"))

        # A mixer whose rules lost their bones leaves the sliders doing
        # nothing, and the sliders are the first thing anyone tries. Say it
        # here rather than only in the Surfaces tab.
        mx = self.view.mixer
        dead = 0
        if mx is not None and mx.blend is not None:
            rows = mx.report()
            dead = sum(1 for r in rows if not r["moves"])
            line += f"   control surfaces {len(rows) - dead}/{len(rows)}"
        self.status.setText(line)
        self.status.setStyleSheet("color:#c66;" if dead and imported else "")
        if dead and imported:
            self._warn_surfaces(dead)

    def _warn_surfaces(self, dead: int) -> None:
        """Why the sliders stopped doing anything, once and in plain terms."""
        names = []
        for w in getattr(self, "_preview_warnings", []):
            if ".MPD" in w and "lost their bone" in w:
                names = [n.strip() for n in w.rpartition(":")[2].split(",")]
                break
        if getattr(self, "_warned_surfaces", None) == (dead, tuple(names)):
            return
        self._warned_surfaces = (dead, tuple(names))
        msg = (f"{dead} control-surface rule(s) have no bone on the imported "
               f"model, so the sliders will not move anything.\n\n"
               f"FIG##.MPD drives its bones by name. The imported skeleton "
               f"uses different names, so the rules have nothing to address.")
        if names:
            msg += "\n\nThe mixer is looking for: " + ", ".join(names[:10])
        msg += ("\n\nRename the bones in the source file to match, or import "
                "with skeleton = keep to hold on to this aircraft's own.")
        QtWidgets.QMessageBox.warning(self, "control surfaces", msg)

    def _refresh_hitshape(self) -> None:
        """PL_PARAM +216..+287 -- the six probes sub_7015C actually sweeps."""
        row = self.project.row(self.project.fig)
        pts = []
        for k in range(6):
            pts.append(tuple(float(row.get(f"hit_point{k}_{a}", 0.0))
                             for a in "xyz"))
        self.view.hit_points = pts
        self.view.refresh_overlay()

    def _refresh_all(self) -> None:
        self._refresh_stats()
        self._refresh_loadout()
        self._refresh_surfaces()
        self._refresh_build()
        short, long = self.project.name_of(self.project.fig)
        self._loading = True
        self.short_name.setText(short)
        self.long_name.setText(long)
        self._loading = False
        if self.project.mode == NEW_SLOT:
            self.slot_note.setText(
                f"row {self.project.fig}, hangar position "
                f"{self.project.hangar_position()}, art from "
                f"FIG{self.project.art_source:02d}"
                + ("" if self.project.art_slot is not None
                   else "  (the donor's)"))
        else:
            self.slot_note.setText("")


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)
