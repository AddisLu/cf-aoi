import os, sys
os.environ["CAM_DEVICE_CLASS"] = "BaslerCamEmu"; os.environ["PYLON_CAMEMU"] = "6"
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import six_cam_trigger as m
from PySide6 import QtWidgets, QtCore
OUT = sys.argv[1]
app = QtWidgets.QApplication(["x"]); m.theme.apply_theme(app)
_QS = QtCore.QSettings
class _TS(_QS):
    def __init__(self, *a, **k): super().__init__(OUT + "/ui.ini", _QS.IniFormat)
m.QtCore.QSettings = _TS
rig = m.CameraRig(); rig.open()
w = m.MainWindow(rig); w.resize(1500, 980); w.show(); w.tabs.setCurrentWidget(w.help_tab)
def a():
    w.grab().save(OUT + "/h1.png"); v = w.help_tab.view.verticalScrollBar(); v.setValue(int(v.maximum() * 0.55)); QtCore.QTimer.singleShot(500, b)
def b():
    w.grab().save(OUT + "/h2.png"); v = w.help_tab.view.verticalScrollBar(); v.setValue(v.maximum()); QtCore.QTimer.singleShot(500, c)
def c():
    w.grab().save(OUT + "/h3.png"); w.close(); app.quit()
QtCore.QTimer.singleShot(1500, a)
app.exec()
