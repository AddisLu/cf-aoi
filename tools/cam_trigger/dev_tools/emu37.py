"""37 支模擬相機：取像頁（存檔只勾 M4）、全線分析、單一模組分析、對焦頁、設定頁截圖與計時。"""
import os, sys, time, random, faulthandler, json
faulthandler.dump_traceback_later(600, exit=True)
os.environ["CAM_DEVICE_CLASS"] = "BaslerCamEmu"; os.environ["PYLON_CAMEMU"] = "37"
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import six_cam_trigger as m
from PySide6 import QtWidgets, QtCore
OUT, FAKE = sys.argv[1], sys.argv[2]
app = QtWidgets.QApplication(["x"])
m.theme.apply_theme(app)
_QS = QtCore.QSettings
class _TS(_QS):
    def __init__(self, *a, **k): super().__init__(OUT + "/ui.ini", _QS.IniFormat)
m.QtCore.QSettings = _TS
rig = m.CameraRig(); rig.open()
print("opened", rig.size(), flush=True)
new = [f"{a}_{i}" for a in ["M1", "M2", "M3", "M4", "M5", "M6"] for i in range(1, 7)] + ["C1"]
random.seed(1); random.shuffle(new)
mp = dict(zip(rig.names, new))
rig.names[:] = [mp[n] for n in rig.names]
for attr in ("heights", "rates", "info", "ifaces"):
    d = getattr(rig, attr)
    setattr(rig, attr, {mp.get(k, k): v for k, v in d.items()})
w = m.MainWindow(rig); w.resize(1600, 1000); w.show()
w.out_edit.setText(OUT + "/caps")
import traceback
_orig_shoot = w.shoot
def _tr_shoot():
    print("SHOOT called from:", "".join(traceback.format_stack(limit=6)), flush=True)
    _orig_shoot()
w.shoot = _tr_shoot
w.request_shot.connect(lambda *a: print("request_shot emitted", a, flush=True))
T = {}
class Mon(QtCore.QObject):
    @QtCore.Slot(object)
    def shot(self, r):
        T["shot"] = time.perf_counter() - T["t0"]
        print(f"shot {T['shot']:.1f}s saved {len(r['meta'].get('saved', []))} files", flush=True)
    @QtCore.Slot(object)
    def ana(self, out):
        T["ana"] = time.perf_counter() - T["ta"]
        res = out["res"]
        print(f"analysis {T['ana']:.1f}s order {len(res['order'])} ref {res['ref']} first {res['order'][:3]} pairs {len(res['pairs'])}", flush=True)
    @QtCore.Slot(str)
    def fail(self, e):
        print("FAIL", e, flush=True)
mon = Mon()
w.worker.shot_done.connect(mon.shot); w.worker.analysis_done.connect(mon.ana); w.worker.analysis_failed.connect(mon.fail)
w.worker.shot_failed.connect(mon.fail)
step = [0]
def go():
    s = step[0]
    print('STEP', s, flush=True)
    if s == 0:
        w.grab().save(f"{OUT}/c0_capture.png")
        for mod, cb in w.save_box.items():
            cb.setChecked(mod == "M4")
        print("save_info:", w.save_info.text(), "worker mods", w.worker.save_mods, flush=True)
        w.ana.auto.setChecked(False)
        T["t0"] = time.perf_counter(); w.shoot()
    elif s == 1:
        w.grab().save(f"{OUT}/c1_capture_done.png")
        w.tabs.setCurrentIndex(1)
        w.ana.speed.setValue(106.0)
        print("scope items:", [w.ana.scope.itemText(i) for i in range(w.ana.scope.count())], flush=True)
        print("order:", w.ana.order.text()[:80], "ref", w.ana.ref.currentText(), flush=True)
        T["ta"] = time.perf_counter(); w.ana._start(w.ana.job(folder=FAKE))
    elif s == 2:
        w.tabs.setCurrentIndex(1); app.processEvents()
        w.grab().save(f"{OUT}/c2_analysis_full.png")
        sa = w.ana.findChild(QtWidgets.QScrollArea)
        sa.verticalScrollBar().setValue(1100); app.processEvents()
        w.grab().save(f"{OUT}/c3_analysis_full2.png")
        sa.verticalScrollBar().setValue(0)
        w.ana.scope.setCurrentIndex(w.ana.scope.findData("M4"))
        print("M4 scope order:", w.ana.order.text(), "ref", w.ana.ref.currentText(), flush=True)
        T["ta"] = time.perf_counter(); w.ana._start(w.ana.job(folder=FAKE))
    elif s == 3:
        w.tabs.setCurrentIndex(1); app.processEvents()
        w.grab().save(f"{OUT}/c4_analysis_m4.png")
        print("files:", sorted(f for f in os.listdir(FAKE) if f.startswith("analysis")), flush=True)
        w.tabs.setCurrentWidget(w.focus_tab)
    elif s == 4:
        print("focus combo:", [w.focus_tab.mod_sel.itemText(i) for i in range(w.focus_tab.mod_sel.count())],
              "board", w.focus_tab.board.names, flush=True)
        w.grab().save(f"{OUT}/c5_focus.png")
        w.tabs.setCurrentWidget(w.setup_tab)
        st = w.setup_tab
        st.all_scope.setCurrentIndex(st.all_scope.findData("M2"))
        st.spins[("*", "gain")].setValue(777)
        changed = [n for n in st.names if st.spins[(n, "gain")].value() == 777]
        print("setup scope M2 changed:", changed, flush=True)
    elif s == 5:
        w.grab().save(f"{OUT}/c6_setup.png")
        w.close(); app.quit(); return
    step[0] += 1
    QtCore.QTimer.singleShot({0: 15000, 1: 50000, 2: 30000}.get(s, 3000), go)
QtCore.QTimer.singleShot(1500, go)
app.exec()
