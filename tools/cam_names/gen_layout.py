"""產生 shared/camera_layout.json：上排 37 台相機的「名稱 ↔ 全線位置 ↔ CCD 編號」對照（2026-12-08）。

資料來源（UpGrab 桌面「多模組一鍵取像」交接包，2026-12-08 唯讀查得）：
- 06_參考資料/模組標號.xlsx：名稱 → 相機序號（xlsx 的「CCD編號」欄其實是 Basler 序號）。
- 說明圖片/ccd_numbering.png：正視圖由左到右 M1(#1–6)、M2(#7–12)、M3(#13–18)、C1(#19)、M4(#20–25)、M5(#26–31)、M6(#32–37)。
- 02_原始碼/cam_trigger/modules.py auto_order()：模組內畫面由左到右 _6 → _1。

CCD 編號 = 全線位置 #n → CCDnn（1 起算；和手冊上排 CCD01–37、配方 IP01–IPnn 一致）。
⚠ 模組內方向（_6 在左）取自 modules.py 的「畫面」順序，實體方向待現場核對（遮一支鏡頭看哪個位置變黑）。
⚠ xlsx 的 M4 序號是 25564162–167，UpGrab 實機 M4 是 25563162–167（差一位數），以實機為準，xlsx 待 Addis 確認。

用法：python tools/cam_names/gen_layout.py   （寫 shared/camera_layout.json）
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "..", "shared", "camera_layout.json")

XLSX_SERIAL = {
    "M1": [25563143, 25563144, 25563145, 25563146, 25563147, 25563148],
    "M2": [25564093, 25564150, 25564151, 25564152, 25564153, 25564154],
    "M3": [25564156, 25564157, 25564158, 25564159, 25564160, 25564161],
    "C1": [25564094],
    "M4": [25564162, 25564163, 25564164, 25564165, 25564166, 25564167],
    "M5": [25564168, 25564169, 25564170, 25564171, 25564172, 25564173],
    "M6": [25564174, 25564175, 25564176, 25564177, 25564178, 25564179],
}
# UpGrab CCD_IP紀錄_最新.csv（2026-12-08）：實機已接的相機
SITE = {
    "M4_6": {"serial": 25563167, "mac": "00:30:53:54:e3:1f", "ip": "192.168.5.2", "nic": "enp9s0"},
    "M4_5": {"serial": 25563166, "mac": "00:30:53:54:e3:1e", "ip": "192.168.7.2", "nic": "enp2s0f1"},
    "M4_4": {"serial": 25563165, "mac": "00:30:53:54:e3:1d", "ip": "192.168.9.2", "nic": "enp2s0f3"},
    "M4_3": {"serial": 25563164, "mac": "00:30:53:54:e3:1c", "ip": "192.168.8.1", "nic": "enp2s0f2"},
    "M4_2": {"serial": 25563163, "mac": "00:30:53:54:e3:1b", "ip": "192.168.6.1", "nic": "enp2s0f0"},
    "M4_1": {"serial": 25563162, "mac": "00:30:53:54:e3:1a", "ip": "192.168.11.2", "nic": "enp7s0"},
}
ORDER = ["M1", "M2", "M3", "C1", "M4", "M5", "M6"]


def build():
    cams, pos = [], 0
    for mod in ORDER:
        names = ["C1"] if mod == "C1" else [f"{mod}_{k}" for k in range(6, 0, -1)]   # 模組內由左到右 _6 → _1
        for name in names:
            pos += 1
            k = 1 if mod == "C1" else int(name.split("_")[1])
            c = {"name": name, "module": mod, "pos": pos, "cam_id": pos, "ccd_id": f"CCD{pos:02d}",
                 "half": "左" if pos <= 18 else ("中" if pos == 19 else "右"),
                 "serial_xlsx": XLSX_SERIAL[mod][k - 1]}
            if name in SITE:
                c["site"] = dict(SITE[name], host="UpGrab")
                c["serial_mismatch"] = SITE[name]["serial"] != c["serial_xlsx"]
            cams.append(c)
    return {
        "_comment": "上排 37 台相機：一鍵取像名稱（DeviceUserID）↔ 全線位置 #1–#37（正視圖由左到右）↔ CCDnn。由 tools/cam_names/gen_layout.py 產生，不要手改。",
        "_direction": "模組內由左到右 _6 → _1（取自 modules.py 的畫面順序）；實體方向待現場核對。",
        "_serial_note": "serial_xlsx = 模組標號.xlsx 的序號；site = UpGrab CCD_IP紀錄_最新.csv 的實機資料。M4 兩邊差一位數（xlsx 25564xxx、實機 25563xxx），以實機為準。",
        "modules": ORDER,
        "cameras": cams,
    }


if __name__ == "__main__":
    d = build()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"寫入 {os.path.normpath(OUT)}：{len(d['cameras'])} 台")
