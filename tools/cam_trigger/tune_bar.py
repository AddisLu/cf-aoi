"""即時調整列：對焦輔助分頁上方，邊看影像邊改 L803K 的曝光 / 增益 / Line Rate（CAM_IPORT_EBUS=1 才出現）。

改數字 → 按 Enter 或點箭頭，停 0.3 秒就送出；畫面上的數字一律是相機讀回的實際值。
"""
from PySide6 import QtCore, QtWidgets

import theme
from iport_ebus_cam import FIXED

KEYS = (("exposure", "☀ 曝光", " µs", 1, 5.0), ("gain", "✚ 增益", " dB", 1, 0.5), ("rate", "≡ Line Rate", " Hz", 0, 100.0))


class TuneBar(QtWidgets.QFrame):
    request = QtCore.Signal(object)        # dict(op=read/set, names, key, value) → Worker.tune_job
    view_changed = QtCore.Signal(str)      # 換看哪一支

    def __init__(self, names):
        super().__init__()
        self.names = list(names)
        self.cur = self.names[0]
        self.states, self.fixed, self.problems = {}, {}, []
        self.pending = {}
        self.busy = 0
        self.timer = QtCore.QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self._flush)

        self.cam = QtWidgets.QComboBox()
        self.cam.addItems([f"📷 {n}" for n in self.names])
        self.cam.setToolTip("看哪一支、調哪一支")
        # 名稱不能被截斷：M7_10 截成 M7_1 會調錯支
        self.cam.setMinimumWidth(max(self.cam.fontMetrics().horizontalAdvance(f"📷 {n}") for n in self.names) + 70)
        self.cam.currentIndexChanged.connect(self._cam_changed)
        self.read_btn = QtWidgets.QPushButton("⟳ 讀取參數")
        self.read_btn.setToolTip("連到相機讀目前的曝光、增益、Line Rate。讀到之後才能調整")
        self.read_btn.clicked.connect(self.read)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.cam)
        row.addWidget(self.read_btn)
        self.spins = {}
        for key, label, unit, dec, step in KEYS:
            s = QtWidgets.QDoubleSpinBox()
            s.setDecimals(dec); s.setSingleStep(step); s.setSuffix(unit); s.setRange(-1e6, 1e6)
            s.setKeyboardTracking(False)              # 打字中不送，按 Enter 才送
            s.setSpecialValueText("—"); s.setMinimumWidth(120); s.setEnabled(False)
            s.installEventFilter(self)
            s.valueChanged.connect(lambda v, k=key: self._changed(k, v))
            self.spins[key] = s
            row.addWidget(QtWidgets.QLabel(f"<b>{label}</b>"))
            row.addWidget(s)
        self.all = QtWidgets.QCheckBox("全部一起改")
        self.all.setToolTip("改一次，套用到全部相機")
        self.all.setVisible(len(self.names) > 1)
        self.all.clicked.connect(self._all_clicked)
        row.addWidget(self.all)
        self.mode_btn = QtWidgets.QPushButton("⚠ 切成可調曝光")
        self.mode_btn.setToolTip("這支相機目前的曝光模式不吃曝光設定；按一下切成「自由取像、可調曝光」")
        self.mode_btn.clicked.connect(lambda: self._send(dict(op="set", key="mode", value=0)))
        theme.role(self.mode_btn, "warn")
        self.mode_btn.hide()
        row.addWidget(self.mode_btn)
        self.msg = QtWidgets.QLabel("")
        self.msg.setWordWrap(True)
        row.addWidget(self.msg, 1)
        self.more = QtWidgets.QPushButton("固定項目")
        self.more.setCheckable(True)
        self.more.setToolTip("每支都應該一樣的相機內部設定")
        theme.role(self.more, "subtle")
        self.more.toggled.connect(lambda on: self.detail.setVisible(on))
        self.more.hide()
        row.addWidget(self.more)
        self.detail = QtWidgets.QLabel("")
        self.detail.setWordWrap(True)
        self.detail.hide()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(row)
        lay.addWidget(self.detail)
        self._refresh()

    # 滑鼠滾輪不改值（看影像時常用滾輪，誤碰就會改到相機）
    def eventFilter(self, w, e):
        if e.type() == QtCore.QEvent.Wheel:
            e.ignore()
            return True
        return super().eventFilter(w, e)

    # ------------------------------------------------------------ 使用者動作
    def targets(self):
        return list(self.names) if self.all.isChecked() else [self.cur]

    def _send(self, job):
        self.busy += 1
        self.msg.setText("⏳ " + ("讀取中…" if job["op"] == "read" else "套用中…"))
        self.request.emit(dict(job, names=job.get("names") or self.targets()))

    def read(self):
        self._send(dict(op="read"))

    def _changed(self, key, v):
        self.spins[key].lineEdit().setModified(False)
        self.pending[key] = v
        self.timer.start()

    def _flush(self):
        self.timer.stop()
        todo, self.pending = self.pending, {}
        for key in ("rate", "exposure", "gain"):      # 曝光上限跟著 Line Rate 走，先改 Line Rate
            if key in todo:
                self._send(dict(op="set", key=key, value=todo[key]))

    def _cam_changed(self, i):
        self._flush()                                 # 還沒送出的先送給原本那支
        self.cur = self.names[i]
        self._refresh()
        self.msg.setText("")
        self.view_changed.emit(self.cur)

    def _all_clicked(self, on):
        self._flush_before_all()
        new = [n for n in self.names if n not in self.states]
        if on and new:
            r = QtWidgets.QMessageBox.question(
                self, "全部一起改", f"還有 {len(new)} 支沒讀過參數，要現在全部連線讀取嗎？\n\n"
                "第一次請先單支確認可以正常調整，再連全部。")
            if r != QtWidgets.QMessageBox.Yes:
                self.all.setChecked(False)
                return
            self._send(dict(op="read", names=new))

    def _flush_before_all(self):
        if self.pending:                              # 勾選前改的值只屬於目前這支
            todo, self.pending = self.pending, {}
            self.timer.stop()
            for k, v in todo.items():
                self._send(dict(op="set", key=k, value=v, names=[self.cur]))

    # ------------------------------------------------------------ Worker 回來
    def on_result(self, r):
        self.busy = max(0, self.busy - 1)
        self.states.update(r["states"])
        self.fixed.update(r["fixed"])
        self.problems = r["problems"]
        self._refresh()
        errs, notes = r["errors"], r["notes"]
        if errs:
            n, e = next(iter(errs.items()))
            more = f"（另有 {len(errs) - 1} 支失敗）" if len(errs) > 1 else ""
            self.msg.setText(f"<span style='color:{theme.BAD}'><b>✗ {n}</b>：{e}{more}</span>")
            self.msg.setToolTip("\n".join(f"{n}：{e}" for n, e in errs.items()))
        elif not self.busy:
            note = next((f"{n}：{t}" for n, t in notes.items() if t), "")
            self.msg.setText(f"<span style='color:{theme.WARN_TX}'>⚠ {note}</span>" if note else
                             f"<span style='color:{theme.OK}'><b>✓</b> {'已讀取' if r['job']['op'] == 'read' else '已套用'}"
                             + (f" {len(r['states'])} 支" if len(r["states"]) > 1 else "") + "</span>")
            self.msg.setToolTip("")

    def _refresh(self):
        st = self.states.get(self.cur)
        for key, s in self.spins.items():
            s.setEnabled(st is not None)
            if st is None:
                s.blockSignals(True); s.setValue(s.minimum()); s.blockSignals(False)
                continue
            if key in self.pending or s.lineEdit().isModified():
                continue                              # 使用者正在改，不要蓋掉
            v, lo, hi = st[key]
            s.blockSignals(True)
            s.setValue(v)
            s.blockSignals(False)
            s.setToolTip(f"可用範圍 {lo:.0f}–{hi:.0f}" + ("（Line Rate 越高，曝光上限越短）" if key == "exposure" else
                                                       "（全部相機要一樣，影像比例才會一致）" if key == "rate" else ""))
        self.mode_btn.setVisible(bool(st) and st["mode"] != 0)
        theme.role(self.read_btn, "subtle" if st else "primary")
        self.more.setVisible(bool(self.fixed))
        self.more.setText("固定項目 ⚠" if self.problems else "固定項目 ✓")
        fx = self.fixed.get(self.cur)
        self.detail.setText(
            ("<br>".join(f"<span style='color:{theme.WARN_TX}'>⚠ {p}</span>" for p in self.problems) + "<br>"
             if self.problems else "")
            + (f"{self.cur}：" + "　".join(f"{lab} {fx[k]:g}" for k, (lab, _w) in FIXED.items() if k in fx) if fx else ""))
