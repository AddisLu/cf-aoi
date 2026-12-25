"""沒有實機時測「即時調整」畫面：3 台軟體假 iPORT（各佔一個網口）＋假 L803K，實際操作介面並截圖。

用法：QT_QPA_PLATFORM=offscreen .venv/bin/python dev_tools/ebus_gui_test.py <輸出資料夾>
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
os.environ.update(CAM_IPORT_EBUS="1", CAM_ONLY_IPORT="1", CAM_FOCUS_IMAGE_ONLY="1", CAM_FOCUS_HEIGHT="3000",
                  CAM_IPORT_SIM_SERIAL="ok")
import ebus_sim_test as T  # noqa: E402
import iport_cam  # noqa: E402
import six_cam_trigger as S  # noqa: E402
from PySide6 import QtCore, QtTest, QtWidgets  # noqa: E402

out = sys.argv[1]
sims, infos = [], []
for i, (nic, name) in enumerate((("enp1s0f0np0", "M7_1"), ("enp2s0f0", "M7_2"), ("enp2s0f1", "M7_10"))):
    T.IFACE = nic
    p, info = T.start_sim(8160, 3000, 2)
    sims.append(p)
    infos.append(dict(info, user_id=name, mac=f"02:00:00:00:00:0{i + 1}"))
iport_cam.discover = lambda: (infos, [])
res = []


def check(name, ok, extra=""):
    res.append(bool(ok))
    print("✓" if ok else "✗", name, extra, flush=True)


def wait(ms):
    """不用 QTest.qWait：PySide 的 qWait 不放 GIL，背景取像執行緒會被餓死（2026-12-25 踩過）。"""
    end = time.time() + ms / 1000
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def until(cond, sec=8):
    end = time.time() + sec
    while time.time() < end and not cond():
        wait(30)
    return cond()


try:
    app = QtWidgets.QApplication(sys.argv)
    S.theme.apply_theme(app)
    rig = S.CameraRig()
    t = time.time(); rig.open()
    check("開 3 支", len(rig.iports) == 3, f"{time.time() - t:.1f}s {rig.names} {rig.ip_fixes}")
    win = next(c for c in vars(S).values() if isinstance(c, type) and issubclass(c, QtWidgets.QWidget)
               and "closeEvent" in vars(c))(rig)
    win.resize(1600, 900); win.show()
    wait(300)
    ft, tb = win.focus_tab, win.focus_tab.tune
    check("相機名稱沒有被截斷", tb.cam.width() >= tb.cam.fontMetrics().horizontalAdvance("📷 M7_10") + 50, tb.cam.width())
    check("順序與預設", tb.names == ["M7_1", "M7_2", "M7_10"] and not tb.spins["gain"].isEnabled(), tb.names)
    win.grab().save(os.path.join(out, "1_開啟.png"))
    ft.btn.click()
    check("看影像，只收選中的一支", until(lambda: ft.frames >= 3) and list(ft.images) == ["M7_1"], ft.status.text())
    tb.read_btn.click()
    check("看影像中讀參數", until(lambda: "M7_1" in tb.states), tb.msg.text())
    n = ft.frames
    e = tb.spins["exposure"]; e.lineEdit().setText("150 µs"); e.lineEdit().setModified(True)
    QtTest.QTest.keyClick(e, QtCore.Qt.Key_Return)
    t = time.time()
    check("改曝光", until(lambda: abs(tb.states["M7_1"]["exposure"][0] - 150) < .1), f"{time.time() - t:.2f}s")
    check("影像沒有停", until(lambda: ft.frames > n + 1), ft.status.text())
    tb.spins["rate"].setValue(12000)
    check("改 Line Rate，曝光跟著縮並顯示", until(lambda: abs(tb.states["M7_1"]["rate"][0] - 12000) < 5)
          and abs(e.value() - 81.3) < .1 and "縮短" in tb.msg.text(), tb.msg.text())
    win.grab().save(os.path.join(out, "2_調整中.png"))
    tb.cam.setCurrentIndex(2)
    check("換看 M7_10", until(lambda: list(ft.images) == ["M7_10"]) and not tb.spins["gain"].isEnabled())
    QtWidgets.QMessageBox.question = staticmethod(lambda *a, **k: QtWidgets.QMessageBox.Yes)
    tb.all.click()
    check("勾全部 → 連線讀取", until(lambda: len(tb.states) == 3), tb.msg.text())
    check("行頻不一致會提醒", any("Line Rate" in x for x in tb.problems), tb.problems)
    tb.spins["rate"].setValue(8000)
    check("全部一起改 Line Rate", until(lambda: all(abs(s["rate"][0] - 8000) < 5 for s in tb.states.values()))
          and not [x for x in tb.problems if "Areascan" not in x], tb.msg.text())
    tb.more.setChecked(True); wait(200)
    win.grab().save(os.path.join(out, "3_全部.png"))
    sims[2].kill()
    check("iPORT 斷線：有訊息、不當掉", until(lambda: "M7_10" in ft.status.text(), 30), ft.status.text()[-90:])
    ft.btn.click()
    check("可停止", until(lambda: "已停止" in ft.status.text(), 30))
    win.close()
    left = [f for f in os.listdir("/proc") if f.isdigit() and os.path.exists(f"/proc/{f}/comm")
            and open(f"/proc/{f}/comm").read().strip() == "iport_ctl"]
    check("關閉後沒有殘留程式", not left, left)
finally:
    for p in sims:
        p.kill()
print(f"\n{sum(res)}/{len(res)} 通過", flush=True)
os._exit(0 if all(res) else 1)
