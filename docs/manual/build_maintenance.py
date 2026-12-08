#!/usr/bin/env python3
"""產生《CF-AOI 維修保養手冊》單一 HTML（2026-12-08 從操作手冊拆出；對象：維修工程師）。

用法：python -I -X utf8 docs/manual/build_maintenance.py [截圖資料夾] [輸出檔]
  截圖資料夾預設 docs/manual/shots（<名稱>.png / .jpg）；輸出預設 docs/manual/CF-AOI_Maintenance.html

版型、樣式、SVG、設備資料、故障代碼全部沿用 build_manual.py（import 進來，只換模板、導覽卡、症狀表）；
內容在 maintenance_template.html。兩本手冊互相連結：本書寫 href="@op#頁id" / {{XREF:op:頁id}}，
build 時換成操作手冊檔名並檢查頁 id 存在（操作手冊寫 @mt#…）。兩個 HTML 要放在同一個資料夾。
SVG 改了先跑 parts/svg/gen_svg_ops.py（含 gen_svg_hw.py、gen_svg_health.py）。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_manual as bm  # noqa: E402

# 導覽頁任務卡：(圖示, 一行字, 一句提示, 目標頁 id, 大卡?)；目標寫 "@op#頁id" = 連到操作手冊
NAV_TASKS = [
    ("lamp", "燈列紅燈・黃燈", "看項目、門檻、原因", "sub-mon-host", True),
    ("tree", "故障排除樹", "先跑一鍵健檢", "sec-tree", True),
    ("sfp", "交換機・光模組", "焦味、讀不到", "sec-switch", False),
    ("net", "網路健檢", "由近到遠一層層查", "sec-netcheck", False),
    ("plug", "機器背面・接線", "哪個孔接什麼", "sec-hw", False),
    ("tool", "裝機設定", "機台對照・檢查整台機台", "sec-setup", False),
    ("update", "更新部署", "apply_update.sh", "sec-deploy", False),
    ("ver", "版號查核", "四台要一致", "sec-ver", False),
    ("cal", "定期保養", "每日・週・月・季", "sec-pm", False),
    ("back", "備份與還原", "C01・小助手", "sec-backup", False),
]
# 依症狀找：(症狀, 代碼 or "", 目標頁 id)
SYMPTOMS = [
    ("主機溫度・風扇・硬碟黃 / 紅", "H01", "sub-mon-host"),
    ("交換機紅燈、模組讀不到、焦味", "H02", "sec-switch"),
    ("Control 紅燈、感測讀不到", "H03", "sub-mon-control"),
    ("掃描相機少了幾台", "S12", "code-S12"),
    ("ip 負載超過 100%", "S06", "sub-setup-colors"),
    ("100G 粗線插反、上下對調", "", "sub-wiring-swap"),
    ("相機插到別的孔", "", "sub-wiring-port"),
    ("不知道線該插哪個孔", "", "sub-hw-blink"),
    ("連線燈 IP 紅、Grab 綠", "P01", "sub-tree-rdma"),
    ("結果檔讀不到一直出現", "P12", "sub-tree-host"),
    ("設定檔損毀", "C01", "sub-backup-cfg"),
    ("下ip 掛了（小助手）", "", "sub-dr-spark03"),
    ("健康項目一直灰（讀不到）", "", "sub-deploy-sudoers"),]
HOT_CH = {"8", "11"}   # 目錄卡上醒目：機台狀況監控細項、故障排除樹


def main():
    shots = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "shots")
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, bm.BOOKS["mt"]["file"])
    bm.use_book("mt", NAV_TASKS=NAV_TASKS, SYMPTOMS=SYMPTOMS, HOT_CH=HOT_CH)
    return bm.build(bm.BOOKS["mt"]["template"], out, shots)


if __name__ == "__main__":
    sys.exit(main())
