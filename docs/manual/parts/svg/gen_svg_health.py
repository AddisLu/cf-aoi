#!/usr/bin/env python3
"""機台狀況（硬體健康監控，2026-12-08）與維修保養手冊用的圖解 SVG。

  hl_strip     頂端「機台狀況燈列」與燈號意義（操作手冊、維修保養手冊共用）
  hl_detail    按燈進去的「機台狀況」細項頁示意（數值為舉例）
  hl_flow      監控資料怎麼來：四台節點代理 → Control；交換機 → 上Grab console → Control；Control 本機感測排程
  hl_debounce  為什麼燈不會馬上變：連 2 次轉壞、連 3 次轉好、灰燈、重讀中保持上次顏色
  sw_optics    交換機光模組 / 埠：什麼情況亮什麼燈（含 OPTMOD 紀錄）
  mt_update    Linux 節點更新部署（apply_update.sh）與 Control 更新

畫法與 gen_svg_ops.py 相同（1600 寬、顏色只用 s-* class、每張 aria-label）；不是截圖。
用法：python -I -X utf8 docs/manual/parts/svg/gen_svg_health.py（gen_svg_ops.py 也會一起跑）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_svg_ops import (S, T, TL, N, lamp, btn_ghost, cursor, ok_mark, bad_mark, tip,  # noqa: E402
                         ic_pc, ic_server, ic_spark, ic_switch, arrow, arrow_p)

LV = {"ok": "正常", "warn": "注意", "bad": "異常", "line": "無資料"}


def dot(s, x, y, tone, r=12):
    """燈號圓點：灰（無資料）用細框。"""
    if tone == "line":
        s.circ(x, y, r, "s-f-card2")
        s.circ(x, y, r, "s-k-ink2")
    else:
        s.circ(x, y, r, f"s-f-{tone}")


# ════════════════════════════════════════════════════════════════════
def hl_strip():
    s = S("hs", 1600, 640, "主控台頂端的機台狀況燈列：上Grab、下Grab、上ip、下ip、交換機、Control 各一顆燈。"
                          "綠 = 可以生產；黃 = 注意、可以繼續跑，排時間修（Control 黃也可能是有沒關的異常卡、上位機沒連）；紅 = 不能生產或硬體有立即風險，通知維修工程師；"
                          "灰 = 剛啟動還沒資料。整台的燈是這台最差的一項；按燈進入機台狀況細項頁。")
    # Control 視窗頂部示意
    s.rect(40, 24, 1520, 62, "s-f-ink2", 12)
    T(s, 66, 66, "CF-AOI Control", 26, "s-on", b=True)
    T(s, 1534, 66, "主控台", 22, "s-on", "e")
    s.rect(40, 96, 1520, 96, "s-box2", 12)
    T(s, 62, 152, "機台狀況", 22, "s-txt2", b=True)
    chips = [("上Grab", "ok"), ("下Grab", "ok"), ("上ip", "warn"), ("下ip", "bad"), ("交換機", "line"), ("Control", "ok")]
    for i, (n, tone) in enumerate(chips):
        x = 180 + i * 180
        s.rect(x, 114, 166, 60, "s-s-bad" if tone == "bad" else "s-box", 30)
        dot(s, x + 34, 144, tone, 13)
        T(s, x + 58, 153, n, 26, "s-txt", b=True)
    T(s, 1290, 138, "1 台紅燈、1 台黃燈", 22, "s-t-bad", b=True)
    T(s, 1290, 172, "更新 10:42:15", 20, "s-txt2", mono=True)
    # 按燈 → 細項頁
    cursor(s, 852, 150, 1.0)
    arrow_p(s, "M866,204 L866,232 L1180,232", "acc", 3)
    s.rect(1186, 206, 374, 54, "s-s-acc", 27)
    T(s, 1373, 242, "按燈 → 機台狀況細項頁", 24, "s-txt", "m", True)
    # 四種燈號
    cards = [("ok", "綠：正常", ["可以生產，照常跑"]),
             ("warn", "黃：注意", ["注意，可以繼續跑", "排時間請維修處理"]),
             ("bad", "紅：異常", ["不能生產或硬體有", "立即風險 → 通知維修"]),
             ("line", "灰：無資料", ["剛啟動還沒讀到", "不影響整台燈號"])]
    for i, (tone, t, ls) in enumerate(cards):
        x = 40 + i * 385
        s.rect(x, 290, 365, 220, "s-ghostbox" if tone == "line" else f"s-s-{tone}", 18)
        if tone == "line":
            dot(s, x + 60, 350, "line", 28)
        else:
            lamp(s, x + 60, 350, 26, tone)
        T(s, x + 124, 362, t, 32, "s-txt", b=True)
        TL(s, x + 34, 432, ls, 26, "s-txt", lh=40)
    # 整台 = 最差一項
    s.rect(40, 536, 1520, 84, "s-s-info", 16)
    s.circ(86, 578, 20, "s-f-info")
    T(s, 86, 587, "i", 26, "s-on", "m", True)
    T(s, 124, 588, "一台的燈 = 這台裡最差的一項（溫度、風扇、硬碟、網路、服務…）；最右邊寫幾台紅、幾台黃", 26, "s-txt", b=True)
    s.save("hl_strip.svg")


# ════════════════════════════════════════════════════════════════════
def hl_detail():
    s = S("hd", 1600, 860, "機台狀況細項頁示意（數值為舉例）：左邊每台一列（燈、名稱、一句話）；右邊是選到那台的監控項目表，"
                          "欄位：類別、項目、目前值、注意 / 異常門檻、說明；讀不到的項目顯示灰點、不影響燈號；"
                          "下面是換燈紀錄（最近 10 次）。右上「立即更新」「到系統狀態操作」。")
    T(s, 40, 62, "機台狀況", 40, "s-txt", b=True)
    T(s, 240, 60, "1 台紅燈、1 台黃燈", 26, "s-t-bad", b=True)
    T(s, 960, 58, "更新 10:42:15", 20, "s-txt2", mono=True)
    btn_ghost(s, 1110, 26, 170, 50, "立即更新", "acc", 22)
    btn_ghost(s, 1296, 26, 264, 50, "到系統狀態操作", "acc", 22)
    T(s, 1560, 104, "示意圖・數值為舉例", 19, "s-txt2", "e")
    # 左：各台
    rows = [("上Grab", "ok", "全部正常"), ("下Grab", "ok", "全部正常"), ("上ip", "warn", "磁碟 /data 88%"),
            ("下ip", "bad", "NVMe 溫度 82°C"), ("交換機", "line", "等待第一次讀取"), ("Control", "ok", "全部正常")]
    for i, (n, tone, sm) in enumerate(rows):
        y = 120 + i * 104
        sel = n == "下ip"
        s.rect(40, y, 360, 92, "s-s-bad" if sel else "s-box", 12)
        dot(s, 70, y + 32, tone, 11)
        T(s, 94, y + 41, n, 26, "s-txt", b=True)
        T(s, 384, y + 41, LV[tone], 20, {"ok": "s-t-ok", "warn": "s-t-warn", "bad": "s-t-bad"}.get(tone, "s-txt2"), "e", True)
        T(s, 94, y + 76, sm, 20, "s-txt2")
    # 右：選到那台
    x0 = 430
    s.rect(x0, 120, 1130, 110, "s-s-bad", 14)
    lamp(s, x0 + 40, 160, 15, "bad")
    T(s, x0 + 72, 170, "下ip", 32, "s-txt", b=True)
    T(s, x0 + 160, 168, "異常", 24, "s-t-bad", b=True)
    T(s, x0 + 240, 168, "NVMe 溫度 82°C，超過異常門檻 80°C", 24, "s-txt")
    T(s, x0 + 72, 210, "agent · 192.168.17.1:8300 · 最後更新 10:42:12", 19, "s-txt2", mono=True)
    s.rect(x0, 246, 1130, 470, "s-box", 14)
    T(s, x0 + 24, 284, "監控項目", 24, "s-txt", b=True)
    cols = [(x0 + 60, "類別"), (x0 + 160, "項目"), (x0 + 440, "目前值"), (x0 + 620, "注意 / 異常"), (x0 + 800, "說明")]
    for cx, h in cols:
        T(s, cx, 326, h, 20, "s-txt2", b=True)
    items = [("bad", "溫度", "NVMe nvme0", "82 °C", "70 / 80", "連 2 次超過異常門檻"),
             ("warn", "磁碟", "/data 使用率", "88 %", "85 / 95", "快滿了，清舊結果"),
             ("ok", "溫度", "CPU", "61 °C", "85 / 95", ""),
             ("ok", "溫度", "GPU", "55 °C", "83 / 90", ""),
             ("ok", "NVMe", "已用壽命", "3 %", "80 / 95", ""),
             ("ok", "網路", "粗線直連 左 QSFP", "連線 200G", "", "錯誤數沒增加"),
             ("line", "GPU", "Xid 錯誤", "讀不到", "", "（讀不到，不影響燈號）")]
    for j, (tone, cat, it, val, th, why) in enumerate(items):
        y = 344 + j * 52
        s.line(x0 + 16, y, x0 + 1114, y, "s-hair")
        dot(s, x0 + 32, y + 26, tone, 9)
        T(s, x0 + 60, y + 34, cat, 21, "s-txt2")
        T(s, x0 + 160, y + 34, it, 22, "s-txt", b=tone in ("bad", "warn"))
        T(s, x0 + 440, y + 34, val, 22, "s-txt", mono=True)
        T(s, x0 + 620, y + 34, th, 21, "s-txt2", mono=True)
        T(s, x0 + 800, y + 34, why, 21, {"bad": "s-t-bad", "warn": "s-t-warn"}.get(tone, "s-txt2"))
    s.rect(x0, 730, 1130, 112, "s-box2", 14)
    T(s, x0 + 24, 766, "換燈紀錄（最近 10 次）", 22, "s-txt", b=True)
    T(s, x0 + 24, 800, "10:41:57  注意 → 異常　NVMe 溫度 82°C", 20, "s-txt", mono=True)
    T(s, x0 + 24, 830, "10:39:12  正常 → 注意　NVMe 溫度 74°C", 20, "s-txt2", mono=True)
    s.save("hl_detail.svg")


# ════════════════════════════════════════════════════════════════════
def hl_flow():
    s = S("hf", 1600, 820, "監控資料怎麼來：四台主機（上Grab、下Grab、上ip、下ip）的節點代理（8300 埠）每 15 秒回報 HEALTH 給 Control；"
                          "交換機由上Grab 的節點代理經 console 線（/dev/ttyUSB0）每 60 秒唯讀一次，跟著上Grab 的回報送到 Control；"
                          "Control 本機的溫度、風扇、硬碟由排程 CfAoi-HostSensors（SYSTEM，每 30 秒）寫到 host_sensors.json；"
                          "Control 的 HealthService 判燈（防抖）後更新燈列、細項頁、H01–H03 異常卡，並存 health_last.json。")
    # 交換機
    s.rect(40, 50, 300, 110, "s-s-info", 14)
    ic_switch(s, 100, 105, "info", 0.9)
    T(s, 150, 100, "交換機", 28, "s-txt", b=True)
    T(s, 150, 136, "HPE 5945", 20, "s-txt2")
    arrow(s, 344, 105, 436, 105, "info", 3)
    TL(s, 40, 200, ["console 線", "/dev/ttyUSB0", "每 60 秒・唯讀"], 21, "s-t-info", lh=30)
    T(s, 40, 300, "溫度・風扇・電源", 20, "s-txt2")
    T(s, 40, 328, "埠狀態・CRC・光模組", 20, "s-txt2")
    # 四台節點
    nodes = [("上Grab", "upper", "srv"), ("下Grab", "lower", "srv"), ("上ip", "upper", "spark"), ("下ip", "lower", "spark")]
    for i, (n, tone, ic) in enumerate(nodes):
        y = 50 + i * 120
        s.rect(440, y, 380, 100, f"s-s-{tone}", 14)
        (ic_server if ic == "srv" else ic_spark)(s, 490, y + 50, tone, 0.8)
        T(s, 540, y + 46, n, 28, "s-txt", b=True)
        T(s, 540, y + 80, "節點代理 :8300", 20, "s-txt2", mono=True)
        arrow(s, 824, y + 50, 956, y + 50, "ink", 3)
    T(s, 890, 40, "HEALTH", 20, "s-txt", "m", True, mono=True)
    T(s, 890, 158, "每 15 秒", 20, "s-txt2", "m")
    # Control
    s.rect(960, 50, 340, 460, "s-s-acc", 16)
    ic_pc(s, 1010, 100, "acc", 0.9)
    T(s, 1056, 108, "Control", 30, "s-txt", b=True)
    TL(s, 984, 176, ["HealthService", "判燈：最差一項", "壞連 2 次才轉", "好連 3 次才回", "連不上 2 次 → 紅", "也看自己的連線：", "ip / Grab 心跳、", "上位機 8787"], 22, "s-txt", lh=38)
    # 輸出
    outs = [("頂端燈列", "6 顆燈"), ("機台狀況頁", "細項・門檻"), ("異常卡", "H01・H02・H03"), ("health_last.json", "重開沿用 60 分鐘內")]
    for i, (t, sub) in enumerate(outs):
        y = 50 + i * 120
        s.rect(1340, y, 220, 100, "s-box", 14)
        T(s, 1450, y + 44, t, 22 if i == 3 else 26, "s-txt", "m", True, mono=(i == 3))
        T(s, 1450, y + 78, sub, 19, "s-txt2", "m")
        arrow(s, 1304, y + 50, 1336, y + 50, "acc", 3)
    # Control 本機感測
    s.rect(40, 600, 1520, 200, "s-box2", 16)
    T(s, 64, 638, "Control 本機（Windows）", 24, "s-txt", b=True)
    s.rect(64, 660, 440, 118, "s-box", 12)
    T(s, 84, 698, "CfAoiSensors.exe", 24, "s-txt", b=True, mono=True)
    T(s, 84, 732, "排程 CfAoi-HostSensors", 20, "s-txt2")
    T(s, 84, 762, "SYSTEM・每 30 秒・需 PawnIO 驅動", 20, "s-txt2")
    arrow(s, 508, 719, 576, 719, "ink", 3)
    s.rect(580, 660, 380, 118, "s-box", 12)
    T(s, 600, 704, "host_sensors.json", 24, "s-txt", b=True, mono=True)
    T(s, 600, 744, "D:\\cf-aoi\\control", 20, "s-txt2", mono=True)
    arrow_p(s, "M964,719 L1130,719 L1130,514", "acc", 3)
    TL(s, 1160, 664, ["CPU・主機板溫度、風扇、", "硬碟溫度與剩餘壽命", "超過 180 秒沒更新 → 讀不到"], 20, "s-txt2", lh=30)
    s.save("hl_flow.svg")


# ════════════════════════════════════════════════════════════════════
def hl_debounce():
    s = S("hb", 1600, 800, "為什麼燈不會馬上變：每 15 秒讀一次。變差要連續 2 次超標才轉黃或紅；變好要連續 3 次正常才回綠；"
                          "連續 2 次連不上該台就轉紅（開 H01）。灰燈 = 剛開還沒資料。重新讀取中保持上次顏色。"
                          "交換機 3 分鐘讀不到轉黃、10 分鐘轉紅；Control 重開沿用 60 分鐘內的上次燈號。")
    T(s, 40, 52, "每 15 秒讀一次 →", 24, "s-txt2", b=True)
    for i in range(7):
        T(s, 500 + i * 130, 52, f"第 {i + 1} 次", 20, "s-txt2", "m")
    rows = [("變差：連 2 次才轉", ["ok", "bad", "ok", "bad", "bad", "bad", "bad"], ["ok", "ok", "ok", "ok", "bad", "bad", "bad"], 4, "第 2 次連續 → 轉紅"),
            ("變好：連 3 次才回", ["bad", "ok", "ok", "bad", "ok", "ok", "ok"], ["bad", "bad", "bad", "bad", "bad", "bad", "ok"], 6, "連 3 次 → 回綠"),
            ("連不上：連 2 次", ["ok", "miss", "miss", "miss", "ok", "ok", "ok"], ["ok", "ok", "bad", "bad", "bad", "bad", "ok"], 2, "開 H01")]
    for r, (label, reads, lamps, hit, note) in enumerate(rows):
        y = 80 + r * 170
        s.rect(40, y, 1520, 150, "s-box" if r != 1 else "s-box2", 14)
        T(s, 64, y + 52, label, 28, "s-txt", b=True)
        T(s, 400, y + 54, "讀值", 20, "s-txt2", "e")
        T(s, 400, y + 120, "燈號", 20, "s-txt2", "e")
        for i, (rd, lp) in enumerate(zip(reads, lamps)):
            cx = 500 + i * 130
            if rd == "ok":
                ok_mark(s, cx, y + 46, 15)
            elif rd == "bad":
                bad_mark(s, cx, y + 46, 15)
            else:
                s.circ(cx, y + 46, 15, "s-k-ink2")
                T(s, cx, y + 54, "?", 22, "s-txt2", "m", True)
            lamp(s, cx, y + 112, 16, lp)
        hx = 500 + hit * 130
        s.rect(hx - 40, y + 84, 80, 56, "s-redframe" if lamps[hit] == "bad" else "s-k-ok", 12)
        T(s, 1544, y + 88, note, 24, "s-t-bad" if lamps[hit] == "bad" else "s-t-ok", "e", True)
    cards = [("灰燈", ["剛開機、還沒資料", "不影響整台燈號"], "line"),
             ("重新讀取中", ["保持上次顏色，標", "「上次狀態 HH:mm」"], "info"),
             ("交換機", ["讀不到 3 分鐘 → 黃", "讀不到 10 分鐘 → 紅"], "warn"),
             ("Control 重開", ["沿用 60 分鐘內的", "上次燈號再接著讀"], "acc")]
    for i, (t, ls, tone) in enumerate(cards):
        x = 40 + i * 385
        s.rect(x, 600, 365, 180, "s-ghostbox" if tone == "line" else f"s-s-{tone}", 16)
        T(s, x + 28, 646, t, 28, "s-txt", b=True)
        TL(s, x + 28, 696, ls, 23, "s-txt", lh=36)
    s.save("hl_debounce.svg")


# ════════════════════════════════════════════════════════════════════
def sfp(s, x, y, tone="ink2", k=1.0):
    s.rect(x, y, 70 * k, 30 * k, f"s-f-{tone}", 4)
    s.rect(x + 70 * k, y + 6 * k, 18 * k, 18 * k, "s-f-ink2", 3)
    s.rect(x + 10 * k, y + 10 * k, 40 * k, 10 * k, "s-f-card", 2)


def sw_optics():
    s = S("so", 1600, 820, "交換機光模組與埠什麼情況亮什麼燈：模組讀不到（UNKNOWN_SFP_PLUS）→ 紅；模組有告警 → 紅或黃；"
                          "24 小時內有 OPTMOD 錯誤：同一顆還插著且之後沒拔插過 → 紅，拔插或換過 → 黃；應該有模組的孔空著 → 黃（上行 25、27 → 紅）；"
                          "模組剛被拔掉 → 黃 1 小時；第三方銅模組讀不到溫度 → 列「需人工巡檢」不影響燈號。")
    T(s, 40, 52, "上Grab 每 60 秒經 console 讀一次交換機：模組清單、告警、紀錄（logbuffer）", 26, "s-txt", b=True)
    rows = [("模組讀不到", "顯示 UNKNOWN_SFP_PLUS、讀不到型號", [("bad", "紅")]),
            ("模組自己報告警", "溫度、收光 / 發光過高或過低", [("bad", "紅：alarm"), ("warn", "黃：warning")]),
            ("24 小時內有 OPTMOD 錯誤", "交換機紀錄裡這個孔的模組出錯", [("bad", "紅：同一顆還插著、沒重插"), ("warn", "黃：之後拔插 / 換過")]),
            ("應該有模組的孔空著", "設定上有用、現在沒插", [("warn", "黃"), ("bad", "紅：上行 25 / 27")]),
            ("模組剛被拔掉", "MODULE_OUT", [("warn", "黃 1 小時")]),
            ("第三方銅模組 SFP-GE-T", "不回報溫度（nodiag）", [("line", "需人工巡檢，不影響燈號")])]
    for i, (t, sub, outs) in enumerate(rows):
        y = 84 + i * 100
        s.rect(40, y, 1520, 88, "s-box" if i % 2 == 0 else "s-box2", 12)
        sfp(s, 64, y + 29, "bad" if i == 2 else "ink2", 1.0)
        T(s, 180, y + 40, t, 26, "s-txt", b=True)
        T(s, 180, y + 74, sub, 20, "s-txt2")
        arrow(s, 760, y + 44, 830, y + 44, "ink", 3)
        for j, (tone, lab) in enumerate(outs):
            ox = 850 + j * 360
            if tone == "line":
                dot(s, ox + 18, y + 44, "line", 14)
            else:
                lamp(s, ox + 18, y + 44, 14, tone)
            T(s, ox + 44, y + 52, lab, 22, "s-txt", b=True)
    s.rect(40, 700, 1520, 100, "s-s-bad", 16)
    s.warn_icon(92, 750, 1.0)
    TL(s, 140, 740, ["案例 2026-12-07：36 埠第三方 SFP-GE-T 燒毀。第三方銅模組不回報溫度 → 定期用手摸、聞焦味；",
                     "有焦味、模組燙手 → 停線，不要再插拔，通知維修（docs/troubleshooting/cases/20261207_…）"], 22, "s-txt", lh=34)
    s.save("sw_optics.svg")


# ════════════════════════════════════════════════════════════════════
def mt_update():
    s = S("mu", 1600, 760, "Linux 主機更新部署：在 Grab 上執行 scripts/deploy/apply_update.sh 更新包（--spark 順便更新 ip，--no-restart 只編譯不重啟）。"
                          "依序：驗證更新包 → 工作目錄要乾淨 → 只允許往前更新（fast-forward）→ 編譯 → 重啟服務與節點代理 → 印新版號。任何一步失敗就停。"
                          "--spark 預設送上ip（CFAOI_SPARK_SSH）；印的是 git 短碼，V. 版號看系統狀態；cfaoi-ip-manual 與 --user 服務不會自動重啟。"
                          "第一次裝健康監控：各台跑 install_health_sudoers.sh 後重啟節點代理。Control：解壓 zip 後雙擊 Install.cmd（自動備份、保留 appsettings.json 與 config）。")
    s.rect(40, 30, 1520, 74, "s-f-ink2", 14)
    T(s, 64, 78, "$ scripts/deploy/apply_update.sh <更新包> [--spark] [--no-restart]", 26, "s-on", b=True, mono=True)
    steps = [("驗證", "更新包沒壞", "info"), ("乾淨", "沒有現場手改", "warn"), ("往前", "只 fast-forward", "acc"),
             ("編譯", "cmake --build", "acc"), ("重啟", "系統層服務＋代理", "ok"), ("印短碼", "git 短碼", "ok")]
    for i, (t, sub, tone) in enumerate(steps):
        x = 40 + i * 258
        s.rect(x, 140, 230, 170, f"s-s-{tone}", 16)
        N(s, x + 40, 180, i + 1, tone, 22, 26)
        T(s, x + 115, 246, t, 32, "s-txt", "m", True)
        T(s, x + 115, 286, sub, 20, "s-txt2", "m", mono=i in (2, 3, 5))
        if i < 5:
            arrow(s, x + 232, 225, x + 256, 225, "ink", 3)
    s.rect(40, 330, 1520, 70, "s-s-bad", 14)
    s.warn_icon(84, 365, 0.8)
    T(s, 120, 374, "任何一步失敗就停：編譯失敗不會重啟，機台照跑舊程式（畫面會印回退指令）", 24, "s-txt", b=True)
    # 下排：三種情況
    boxes = [("第一次裝健康監控", ["四台 Linux 各跑一次：", "install_health_sudoers.sh", "→ 重啟 cfaoi-agent"], "warn"),
             ("服務名稱", ["Grab：cfaoi-grab", "ip：-production / -offline", "-manual、--user 要手動重啟"], "info"),
             ("Control（Windows）", ["解壓 cfaoi-control-win-x64", "雙擊 Install.cmd", "自動備份・保留設定"], "acc")]
    for i, (t, ls, tone) in enumerate(boxes):
        x = 40 + i * 513
        s.rect(x, 430, 494, 300, f"s-s-{tone}", 16)
        T(s, x + 28, 482, t, 30, "s-txt", b=True)
        for j, l in enumerate(ls):
            T(s, x + 28, 548 + j * 52, l, 24, "s-txt", mono=("." in l or "cfaoi" in l or "\\" in l))
    s.save("mt_update.svg")


ALL = [hl_strip, hl_detail, hl_flow, hl_debounce, sw_optics, mt_update]


def main():
    for f in ALL:
        f()
    return len(ALL)


if __name__ == "__main__":
    print(f"ok：{main()} 張")
