import os, sys, faulthandler
faulthandler.dump_traceback_later(120, exit=True)
os.environ["CAM_DEVICE_CLASS"] = "BaslerCamEmu"; os.environ["PYLON_CAMEMU"] = "6"
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import six_cam_trigger as m
from PySide6 import QtWidgets, QtCore
OUT = sys.argv[1]; FOLDER = sys.argv[2]
app = QtWidgets.QApplication(["x"])
_QS = QtCore.QSettings
class _TS(_QS):
    def __init__(self, *a, **k): super().__init__(OUT + "/ui.ini", _QS.IniFormat)
m.QtCore.QSettings = _TS
if hasattr(m, "theme"):
    m.theme.apply_theme(app)
rig = m.CameraRig(); rig.open()
from PySide6 import QtWidgets as _W
w = m.MainWindow(rig); w.resize(1500, 980); w.show()
step = [0]
def go():
    s = step[0]
    if s == 0:
        w.grab().save(f"{OUT}/t0_capture.png")
        w.tabs.setCurrentIndex(0)
    elif s == 1:
        w.grab().save(f"{OUT}/t0_capture_done.png")
        w.tabs.setCurrentWidget(w.focus_tab)
    elif s == 2:
        w.grab().save(f"{OUT}/t2_focus.png")
        w.tabs.setCurrentWidget(w.setup_tab)
    elif s == 3:
        w.grab().save(f"{OUT}/t3_setup.png")
        w.tabs.setCurrentIndex(1)
        w.ana.order.setText("M4_6,M4_5,M4_4,M4_3,M4_2,M4_1")
        w.ana.speed.setValue(106.0)
        w.ana._start(w.ana.job(folder=FOLDER))
    elif s == 5:
        w.tabs.setCurrentIndex(1); app.processEvents()
        w.grab().save(f"{OUT}/t1_analysis.png")
        a = w.ana
        a.ch_seam.grab().save(f"{OUT}/seam.png")
        m.write_report_pdf(f"{OUT}/rep.pdf", [x for x in a.report_blocks() if x.isVisibleTo(a.report)], title="測試報告", info="x")
        sa = a.findChild(QtWidgets.QScrollArea)
        if sa:
            sa.verticalScrollBar().setValue(sa.verticalScrollBar().maximum() // 3)
    elif s == 6:
        w.grab().save(f"{OUT}/t1_analysis2.png")
        w.close(); app.quit(); return
    step[0] += 1
    QtCore.QTimer.singleShot(25000 if s == 4 else (2500 if s in (0, 3) else 1200), go)
QtCore.QTimer.singleShot(800, go)
app.exec()
