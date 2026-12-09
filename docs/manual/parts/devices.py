"""「認識機器背面」章（維修保養手冊）設備頁資料：原廠產品圖（vendor_img/）＋ 疊在圖上的編號註解＋ 每個編號的說明。

build_manual.py 讀這個檔：{{DEVICE:key}} = 產品圖＋註解頁；{{DEVCARE:key}} = 插拔注意 / 看到狀況先查哪 / 線材辨識頁。

座標規則（2026-12-06 量測；每張圖都用 Read 看過、gridcrop 格線圖量孔位）：
  crop = (x0, y0, x1, y1) 原圖像素，可超出原圖（超出部分是空白，用來放編號圈）
  marks = (編號, x%, y%, 圈 x%, 圈 y%, 色, 框(w%, h%) 或 None)；% 以 crop 框為 0–100
  色：acc = 要接的孔（強調色）、main = 要知道的孔、warn = 不用接 / 不要動
  dw = 這張圖在 1920 寬頁面上的顯示寬度（px），編號圈大小依它換算，放大縮小都一樣大
燈號 / 規格以 cfaoi-assist/dl_manuals/ 的官方手冊為準（各設備 src 欄）；實體孔 ↔ 系統名稱沿用同章對照頁。
"""

# ── 線材（線材辨識卡）：圖 = vendor_img 原廠圖；沒有官方圖的用 icon（build_manual.CABLE_ICONS）
CABLES = {
    "dac": dict(name="100G 粗線（QSFP28 DAC）", img="nvidia_mcp1600_dac.jpg", size=(836, 836), crop=(0, 0, 836, 836),
                lines=["黑色、約 7.4 mm 粗（3 m 款 28AWG）", "兩頭是銀色大方頭＋藍色拉環", "最小彎曲半徑 7.4 cm（約一個拳頭）"],
                src="NVIDIA MCP1600 產品簡介 Table：MCP1600-C003 = 3 m、28AWG、7.4 mm、反覆彎 74 mm / 單次彎 37 mm"),
    "sfp": dict(name="1G 小模組（SFP 轉網路孔）", img="nvidia_mc3208411-t_sfp.jpg", size=(592, 127), crop=(0, 0, 592, 127),
                lines=["銀色小金屬條，約一根手指長", "一頭是網路孔（插網路線）", "插進交換機右區小孔，聽到「喀」"],
                src="通用示意：NVIDIA MC3208411-T 產品簡介；現場是 OEM SFP-GE-T，外觀同類"),
    "rj45": dict(name="細網路線（RJ45）", icon="rj45",
                 lines=["約 6 mm 粗，透明水晶頭", "頭上有卡榫：壓住卡榫再拔", "線皮顏色依現場（未盤點）"], src="通用"),
    "usbc": dict(name="ip（DGX Spark）電源線（USB-C）", icon="usbc",
                 lines=["原廠 240 W 變壓器附的線", "插背面有「⎓」記號的 USB-C", "一插上就開機"], src="DGX Spark User Guide §2.2.1、p.13"),
    "ac": dict(name="一般電源線（AC）", icon="ac",
               lines=["三孔插頭 ↔ 電腦電源頭（C13）", "交換機、Grab 主機用", "兩個電源模組各插一條"], src="通用"),
    "cl": dict(name="Camera Link 影像線", icon="cl",
               lines=["扁梯形頭、兩邊各一顆螺絲", "L803k（26 針 MDR）↔ iPORT（SDR-26）", "螺絲要鎖緊"], src="L800k 手冊 §2.1；iPORT DS-0014"),
    "hirose": dict(name="相機電源線（圓形 6 針）", icon="hirose",
                   lines=["金屬圓頭，對準缺口再推", "racer 12–24 V；L803k 12 V", "插拔前先關電源"], src="racer 手冊 §7.2；L800k 手冊 Table 2-2"),
    "console": dict(name="console 線（設定用）", icon="console",
                    lines=["一頭 RJ45、一頭 USB", "交換機 CONSOLE ↔ 上Grab 的 USB", "平常不用動"], src="盤點（/dev/ttyUSB0，9600 8N1）"),
}

# 共用插拔注意（每台設備頁都會帶）
CARE_COMMON = [
    ("esd", "摸背板前先摸一下機殼金屬放靜電（有靜電環就戴上）。"),
    ("stop", "拔任何線前先確認<b>這片做完、上位機已暫停送料</b>（產線在送料時不要拔線；主控台沒有「取像中」燈，要問產線）。"),
    ("hand", "拔線拉<b>頭</b>不拉線；有卡榫的先壓卡榫；有拉環的拉拉環。"),
]

DEVICES = {
    # ─────────────────────────────── DGX Spark ───────────────────────────────
    "spark": dict(
        figs=[
            dict(img="nvidia_dgx-spark_rear.png", size=(2283, 1219), crop=(110, 90, 2140, 726), dw=1000,
                 cap="DGX Spark 背面（NVIDIA 官方線稿；兩台長一樣）",
                 marks=[(1, 70.5, 60, 66, 20, "acc", (11.5, 27)), (2, 82.8, 60, 88, 20, "acc", (11.5, 27)),
                        (3, 55.6, 63, 55.6, 20, "main", (8.8, 22)), (4, 17.2, 60, 17.2, 20, "main", (2.8, 16)),
                        (5, 12.4, 60, 9, 20, "main", (2.4, 15)), (6, 26.8, 60, 29, 20, "warn", (13.5, 17)),
                        (6, 42.1, 62.6, 42.1, 20, "warn", (10.5, 12))]),
            dict(img="nvidia_dgx-spark_front.jpg", size=(1920, 1080), crop=(1070, 610, 1610, 870), dw=300, thumb=True,
                 cap="正面：NVIDIA 標誌朝前（正面沒有孔）", marks=[]),
            dict(img="nvidia_dgx-spark_stack.jpg", size=(1100, 619), crop=(470, 160, 790, 510), dw=190, thumb=True,
                 cap="官方情境圖：疊放、背面 QSFP 用粗線互接", marks=[]),
        ],
        items=[
            dict(n=1, name="左 QSFP（靠網路孔那個）", cable="100G 粗線", to="上ip → 上Grab 網卡「1」；下ip → 下Grab 網卡「1」",
                 led="官方沒寫燈號 → 看 Control 網口清單", tone="acc"),
            dict(n=2, name="右 QSFP", cable="100G 粗線", to="另一台 ip 的右 QSFP（兩台互接）", led="生產時沒在用，也不要拔", tone="acc"),
            dict(n=3, name="網路孔（RJ45）", cable="細網路線", to="控制網交換機任一孔（上ip .11、下ip .12）", tone="main"),
            dict(n=4, name="電源孔（有 ⎓ 記號的 USB-C）", cable="原廠 240 W 變壓器", to="插座", led="一插上就開機", tone="main"),
            dict(n=5, name="電源鍵", to="關機照操作手冊「開機 / 關機」順序", tone="main"),
            dict(n=6, name="其他 USB-C ×3、HDMI", to="平常不接（工程師接螢幕鍵盤用）", tone="warn"),
        ],
        tips=[("warn", "拔粗線前：先等這片做完、上位機停送料"),
              ("acc", "插粗線：拉環朝上，滑順推到底；推不進去不要硬推"),
              ("info", "哪台在上 / 下：看機身貼的名稱")],
        src="圖片：NVIDIA DGX Spark Hardware Overview（rear-panel.png）、nvidia.com DGX Spark 產品頁（原廠著作權，內部使用）・ 編號為本手冊加註。"
            "說明：DGX Spark User Guide §2.3.3.1 p.13–14、§2.5.3.1.2 p.25（左 = 靠近網路孔、拉環朝上、不可硬推）、Table 4 p.28。",
        photo="photo_spark_rear",
        eng="""<table><tr><th>實體孔</th><th>系統名稱 / 位址</th><th>依據</th></tr>
<tr><td>① 左 QSFP</td><td><span class='mono'>enp1s0f0np0 + enP2p1s0f0np0</span>（Port 0）｜上ip 192.168.3.1、下ip 192.168.17.1</td><td><span class="st-doc">文件確定</span></td></tr>
<tr><td>② 右 QSFP</td><td><span class='mono'>enp1s0f1np1 + enP2p1s0f1np1</span>（Port 1）｜192.168.177.12 / 178.12（上ip）、.13（下ip）</td><td><span class="st-doc">文件確定</span></td></tr>
<tr><td>③ RJ45</td><td><span class='mono'>enP7s7</span>｜控制網：上ip 192.168.10.11、下ip 192.168.10.12（接控制網交換機，Addis 2026-12-09）；上ip 介面名待實機核對</td><td><span class="st-doc">文件確定</span></td></tr></table>
<p class="src">盤點 2026-12-06：上ip 右 QSFP 兩個介面在線（177/178）、左 QSFP DOWN → 上Grab ↔ 上ip 粗線目前沒接。MTU 9000、RDMA 埠 18515。</p>""",
        care=[("qsfp", "QSFP 粗線<b>拉環朝上</b>插（官方 p.25）；滑不進去 = 方向反了，翻面再試，<b>不可硬推</b>（會弄壞孔）。"),
              ("qsfp", "拔粗線：拉藍色拉環，應該很輕鬆就出來。"),
              ("bend", "粗線彎曲半徑 ≥ <b>7.4 cm</b>（約一個拳頭），不要對折、不要壓在機器下面。"),
              ("power", "ip（DGX Spark）<b>一插電就開機</b>：先接好網路線、粗線，最後才插電源。")],
        trouble=[("主控台 ip 斷線紅字 / P01", "③ 網路孔有沒有插好（下ip）、④ 電源線", "sec-offline"),
                 ("取不到檢測結果 / P08", "① 左 QSFP 粗線兩頭插到底", "code-P08"),
                 ("小助手開不起來", "② 右 QSFP 兩台互接線", "sec-assist"),
                 ("開不了機", "④ 是原廠 240 W 變壓器、插座有電", ""),
                 ("不知道哪條粗線接哪", "讓燈閃找孔；ip QSFP 看不到燈 → 拔一頭看哪個變斷線", "sub-hw-blink")],
        cables=["dac", "rj45", "usbc"],
    ),

    # ─────────────────────────────── 上Grab ───────────────────────────────
    "upgrab": dict(
        figs=[
            dict(img="nvidia_cx5_dual_bracket.png", size=(166, 500), crop=(4, 195, 110, 410), dw=180,
                 cap="網卡擋板（NVIDIA 官方圖）",
                 marks=[(1, 43, 30, 86, 22, "acc", (26, 17)), (2, 43, 66, 86, 74, "acc", (26, 17))]),
            dict(img="adlink_imb-m47_io.png", size=(480, 320), crop=(8, 140, 250, 232), dw=820,
                 cap="主機板背面 I/O：ADLINK IMB-M47（官網產品圖）",
                 marks=[(3, 10, 49, 10, 12, "main", (11, 30)), (3, 68.5, 51, 66, 12, "main", (10, 28)),
                        (3, 82, 51, 82, 12, "main", (10, 28)), (4, 29, 50, 29, 12, "warn", None),
                        (4, 51, 50, 46, 12, "warn", None), (4, 93, 61, 95, 12, "warn", (6, 66))]),
        ],
        items=[
            dict(n=1, name="網卡「1」孔", cable="100G 粗線", to="上ip 左 QSFP",
                 led="綠亮＝接通・綠閃＝有資料・黃慢閃＝被閃燈點到・黃快閃＝錯誤", tone="acc"),
            dict(n=2, name="網卡「2」孔", cable="100G 粗線", to="交換機中間大孔「25」", led="同 ①", tone="acc"),
            dict(n=3, name="主機板網口 LAN3 / LAN2 / LAN1", cable="細網路線（其中一個）", to="控制網交換機任一孔",
                 led="一顆：亮＝接通、閃＝有資料；另一顆：橘＝1G、綠＝2.5G", tone="main"),
            dict(n=4, name="COM、VGA、HDMI、USB、音源孔", to="平常不接", tone="warn"),
        ],
        tips=[("warn", "拔粗線前：先等這片做完、上位機停送料"),
              ("acc", "擋板上有印小字 1 / 2，照印字插"),
              ("info", "控制網是哪個網口 → 讓燈閃找")],
        src="圖片：NVIDIA ConnectX-5 EN User Manual Specifications（Dual-port Tall Bracket）、ADLINK 官網 IMB-M47 產品頁（原廠著作權，內部使用）・ 編號為本手冊加註。"
            "燈號：ConnectX-5 EN LED Interface p.15；IMB-M47 Manual §4.1.5 p.17（LAN 由左到右 LAN3、LAN2、LAN1，Figure 2 / Table 1 p.9）。",
        photo="photo_upgrab_rear",
        eng="""<table><tr><th>實體孔</th><th>系統名稱 / 位址</th><th>依據</th></tr>
<tr><td>① 網卡印 1</td><td><span class='mono'>enp1s0f0np0</span>（f0）｜192.168.3.2 → 上ip</td><td><span class="st-blink">待閃燈確認</span></td></tr>
<tr><td>② 網卡印 2</td><td><span class='mono'>enp1s0f1np1</span>（f1）｜192.168.5.200、192.168.4.2 → HGE1/0/25</td><td><span class="st-blink">待閃燈確認</span></td></tr>
<tr><td>③ LAN3 / LAN2 / LAN1</td><td><span class='mono'>enp3s0 / enp4s0 / enp5s0</span>；控制網 = enp3s0（192.168.10.21）</td><td><span class="st-blink">待閃燈確認</span></td></tr></table>
<p class="src">網卡 MCX516A-CCAT（lspci）。盤點 2026-12-06：enp1s0f0np0 No cable、enp1s0f1np1 100G 連線中。MTU 9000。</p>""",
        care=[("qsfp", "QSFP 粗線：對準後滑順推到底，「喀」一聲；推不進去先翻面，<b>不可硬推</b>。"),
              ("qsfp", "拔粗線拉<b>拉環</b>，不要拉線身。"),
              ("bend", "粗線彎曲半徑 ≥ <b>7.4 cm</b>；主機背後留空間，不要讓線卡在機櫃門。"),
              ("stop", "拔網卡「1」= 這台 Grab 的影像送不到 ip；拔「2」= 這排相機全斷。")],
        trouble=[("掃描時這台 Grab 的相機全部沒有 / S11", "② 網卡「2」→ 交換機中間大孔 25 的粗線；燈要綠", "code-S11"),
                 ("取不到檢測結果 / P08", "① 網卡「1」→ 上ip 左 QSFP 的粗線", "code-P08"),
                 ("主控台 Grab 離線 / P01", "③ 控制網那個網口：兩顆燈都不亮 = 線沒接通", "sec-offline"),
                 ("網卡黃燈快閃", "那個孔有錯誤 → 重插粗線；仍閃 → 換一條", ""),
                 ("不知道哪個網口", "讓燈閃找孔", "sub-hw-blink")],
        cables=["dac", "rj45", "ac"],
    ),

    # ─────────────────────────────── 下Grab ───────────────────────────────
    "downgrab": dict(
        figs=[
            dict(img="nvidia_cx6dx_dual_bracket.png", size=(874, 256), crop=(120, 60, 870, 250), dw=560,
                 cap="網卡擋板 ConnectX-6 Dx（NVIDIA 官方圖；裝進主機後是直立的）",
                 marks=[(1, 47.5, 38, 40, 88, "acc", (15.5, 34)), (2, 65, 38, 72, 88, "acc", (16, 34))]),
            dict(img="adlink_imb-m47_io.png", size=(480, 320), crop=(8, 140, 250, 232), dw=780,
                 cap="主機板背面 I/O：ADLINK IMB-M47（官網產品圖）",
                 marks=[(3, 10, 49, 10, 12, "main", (11, 30)), (3, 68.5, 51, 66, 12, "main", (10, 28)),
                        (3, 82, 51, 82, 12, "main", (10, 28)), (5, 29, 50, 29, 12, "warn", None),
                        (5, 51, 50, 46, 12, "warn", None), (5, 93, 61, 95, 12, "warn", (6, 66))]),
        ],
        items=[
            dict(n=1, name="網卡「1」孔", cable="100G 粗線", to="下ip 左 QSFP",
                 led="綠亮＝接通・黃亮＝接通但較慢・黃慢閃＝被閃燈點到・黃快閃＝錯誤", tone="acc"),
            dict(n=2, name="網卡「2」孔", cable="100G 粗線", to="交換機中間大孔「27」", led="同 ①", tone="acc"),
            dict(n=3, name="主機板網口 LAN3 / LAN2 / LAN1", cable="細網路線（其中一個）", to="控制網交換機任一孔",
                 led="一顆：亮＝接通、閃＝有資料；另一顆：橘＝1G、綠＝2.5G", tone="main"),
            dict(n=4, name="PoE 網卡（4 孔＋2 孔）", cable="細網路線", to="調機用模組相機；生產不用",
                 led="沒有官方照片 → 位置看下一頁線稿", tone="main"),
            dict(n=5, name="COM、VGA、HDMI、USB、音源孔", to="平常不接", tone="warn"),
        ],
        tips=[("warn", "拔粗線前：先等這片做完、上位機停送料"),
              ("acc", "照擋板印的 1 / 2 插（上下方向待現場照片）"),
              ("info", "控制網是哪個網口 → 讓燈閃找")],
        src="圖片：NVIDIA ConnectX-6 Dx User Manual Specifications（Dual-Port QSFP56 Tall Bracket）、ADLINK 官網 IMB-M47 產品頁（原廠著作權，內部使用）・ 編號為本手冊加註。"
            "燈號：ConnectX-6 Dx User Manual §2.3.2 LED Scheme 2 p.17–18；型號 MCX623106AN-CDAT。PoE 卡沒有官方外觀圖。",
        photo="photo_downgrab_rear",
        eng="""<table><tr><th>實體孔</th><th>系統名稱 / 位址</th><th>依據</th></tr>
<tr><td>① 網卡印 1</td><td><span class='mono'>enp1s0f0np0</span>（f0）｜192.168.17.2 → 下ip</td><td><span class="st-blink">待閃燈確認</span></td></tr>
<tr><td>② 網卡印 2</td><td><span class='mono'>enp1s0f1np1</span>（f1）｜192.168.4.3 → HGE1/0/27</td><td><span class="st-blink">待閃燈確認</span></td></tr>
<tr><td>③ LAN3 / LAN2 / LAN1</td><td><span class='mono'>enp11s0 / enp12s0 / enp13s0</span>；控制網 = enp13s0（192.168.10.22）；enp11s0 / enp12s0 = 調機相機槽 7 / 8（192.168.12.200 / 13.200，沒接線是正常）</td><td><span class="st-blink">待閃燈確認</span></td></tr>
<tr><td>④ 4 孔 PoE 卡（I350）</td><td><span class='mono'>enp2s0f0–f3</span>｜192.168.6–9.200｜模組槽 1–4</td><td><span class="st-blink">待閃燈確認</span>＋照片</td></tr>
<tr><td>④ 2 孔 PoE 卡（82574L）</td><td><span class='mono'>enp7s0 / enp9s0</span>｜192.168.11.200 / 16.200｜模組槽 5–6</td><td><span class="st-blink">待閃燈確認</span>＋照片</td></tr></table>
<p class="src">盤點 2026-12-06：enp1s0f0np0 與 enp1s0f1np1 都 UP（100G）。官方擋板圖印字 1 在左、2 在右（水平畫法）；直立後哪個在上待照片。</p>""",
        care=[("qsfp", "QSFP 粗線：對準後滑順推到底；推不進去先翻面，<b>不可硬推</b>。"),
              ("qsfp", "拔粗線拉<b>拉環</b>，不要拉線身。"),
              ("bend", "粗線彎曲半徑 ≥ <b>7.4 cm</b>。"),
              ("stop", "PoE 網卡有供電給模組相機：插拔模組相機前先在 Control 停該槽（調機時）。")],
        trouble=[("掃描時這台 Grab 的相機全部沒有 / S11", "② 網卡「2」→ 交換機中間大孔 27 的粗線", "code-S11"),
                 ("取不到檢測結果 / P08", "① 網卡「1」→ 下ip 左 QSFP 的粗線", "code-P08"),
                 ("主控台 Grab 離線 / P01", "③ 控制網那個網口的燈", "sec-offline"),
                 ("調機模組相機沒畫面", "④ PoE 網卡那一孔的燈（沒亮 = 沒供電或沒接通）", ""),
                 ("網卡黃燈快閃", "那個孔有錯誤 → 重插；仍閃 → 換線", "")],
        cables=["dac", "rj45", "ac"],
        extra_svg="hw_grab_down",
    ),

    # ─────────────────────────────── HPE 5945 正面 ───────────────────────────────
    "switch": dict(
        figs=[
            dict(img="hpe_5945_front.png", size=(1100, 1027), crop=(30, 470, 1068, 665), dw=1000,
                 cap="HPE 5945 正面（HPE 官網產品圖）：左區 1–24・中間大孔 25–32・右區 33–56",
                 marks=[(1, 79, 66, 79, 16, "acc", (39.5, 36)), (2, 43.2, 58.3, 40.5, 16, "acc", (4.3, 16)),
                        (3, 47.6, 58.3, 50.5, 16, "acc", (4.3, 16)), (4, 21, 66, 21, 16, "warn", (38.7, 36))]),
            dict(img="hpe_5945_front.png", size=(1100, 1027), crop=(20, 330, 1080, 720), dw=520, thumb=True,
                 cap="整台外觀（黑色、1U 機架式）", marks=[]),
        ],
        items=[
            dict(n=1, name="右區小孔（印 33–56，單號上、雙號下）", cable="先插 1G 小模組，再插相機網路線",
                 to="任一台相機：哪個孔都可以", led="有亮＝接上（1G 燈色面板沒印）", tone="acc"),
            dict(n=2, name="中間大孔「25」（左起第 1 個、上面）", cable="100G 粗線", to="上Grab 網卡「2」",
                 led="綠＝100G、黃＝40 / 10G（面板印字）", tone="acc"),
            dict(n=3, name="中間大孔「27」（左起第 2 個、上面）", cable="100G 粗線", to="下Grab 網卡「2」", led="同 ②", tone="acc"),
            dict(n=4, name="左區小孔 1–24", to="空著（相機請插右區）", tone="warn"),
        ],
        tips=[("acc", "相機在右區裡換孔不算錯，系統自動跟上"),
              ("warn", "插之前對照面板上印的號碼"),
              ("info", "背面（電源、風扇）看下一台設備頁")],
        src="圖片：HPE 官網 S3K87A（HPE Networking Comware Switch 48p SFP28 8p QSFP28 5945）產品圖（原廠著作權，內部使用）・ 編號為本手冊加註。"
            "說明：HPE 5945 QuickSpecs a00047323enw JQ074A 正面圖 p.2 面板絲印（△1 2▽…、QSFP28 △25…32▽）與燈色印字。",
        photo="photo_switch_front",
        eng="""<table><tr><th>實體孔</th><th>系統名稱</th><th>依據</th></tr>
<tr><td>② 中間大孔印 25</td><td><span class='mono'>HundredGigE1/0/25</span>｜desc「UpGrab 相機網 100G」</td><td>面板絲印推定，現場對印字</td></tr>
<tr><td>③ 中間大孔印 27</td><td><span class='mono'>HundredGigE1/0/27</span>｜desc「DownGrab 相機網 100G」</td><td>面板絲印推定，現場對印字</td></tr>
<tr><td>① 右區 33–56</td><td><span class='mono'>Twenty-FiveGigE1/0/33–56</span>（WGE），已設 speed 1000＋stp edged-port</td><td>絲印＋盤點</td></tr>
<tr><td>④ 左區 1–24</td><td><span class='mono'>Twenty-FiveGigE1/0/1–24</span>：未用</td><td>絲印</td></tr></table>
<p class="src">兩條 100G 為 Mellanox MCP1600-C003（交換機回報非 HPE 原廠模組，可用）。plantctl 對「右區內換孔」只更新宣告檔。</p>""",
        care=[("sfp", "1G 小模組：金屬面朝上推進右區小孔，聽到「喀」；拔前先拔網路線，再拉模組拉扣。"),
              ("qsfp", "中間大孔的粗線：推到底；拔時拉藍色拉環。"),
              ("bend", "粗線彎曲半徑 ≥ <b>7.4 cm</b>；整理線時不要綁太緊。"),
              ("stop", "拔中間大孔粗線 = 那一排相機全部斷線：一定要先停線。")],
        trouble=[("掃描少了幾台相機 / S12", "那台相機的右區孔燈有沒有亮；沒亮 → 小模組插緊 → 換右區另一孔", "code-S12"),
                 ("某排相機全部沒有 / S11", "② ③ 中間大孔 25 / 27 的燈：綠才正常", "code-S11"),
                 ("這片有缺張 / P05", "偶爾：不用處理；每片都缺 → 那台相機的線、換右區另一孔", "code-P05"),
                 ("交換機整台沒燈", "背面兩個電源模組（下一頁）", "sub-hw-switch-rear")],
        cables=["sfp", "rj45", "dac"],
    ),

    # ─────────────────────────────── HPE 5945 背面 ───────────────────────────────
    "switchrear": dict(
        figs=[
            dict(img="hpe_5945_rear.png", size=(1100, 1027), crop=(44, 470, 1056, 665), dw=1000,
                 cap="HPE 5945 背面（HPE 官網產品圖）：管理區・風扇 ×5・電源 ×2",
                 marks=[(1, 81.9, 62.8, 81.9, 14, "acc", (8, 24)), (1, 95.6, 62.8, 95.6, 14, "acc", (6, 24)),
                        (2, 7.3, 49, 7.3, 14, "main", (4, 15)), (3, 45.7, 56, 45.7, 14, "main", (52, 44)),
                        (4, 5.3, 69.6, 3, 92, "warn", (3.4, 14)), (4, 10.4, 70, 10.4, 92, "warn", (3.6, 14)),
                        (4, 14.4, 62, 16, 92, "warn", (3.4, 40))]),
            dict(img="hpe_5945_rear.png", size=(1100, 1027), crop=(20, 330, 1080, 720), dw=520, thumb=True,
                 cap="整台背面外觀", marks=[]),
        ],
        items=[
            dict(n=1, name="電源模組 ×2（右邊，有把手）", cable="一般電源線（C13）各一條", to="兩個不同插座最好（互為備援）",
                 led="燈號以模組上的標示為準（HPE 安裝手冊下載被擋）", tone="acc"),
            dict(n=2, name="CONSOLE 孔", cable="console 線", to="上Grab 的 USB（工程師設定用）", tone="main"),
            dict(n=3, name="風扇 ×5", to="不用動；風向看風扇上的箭頭", led="盤點：機箱風扇與電源風向相反 → 現場確認", tone="main"),
            dict(n=4, name="管理口 MGMT 1 / 2、SFP 57 / 58", to="空著", tone="warn"),
        ],
        tips=[("warn", "交換機斷電 = 全部相機斷線"),
              ("acc", "兩條電源線都要插"),
              ("info", "console 線平常不用動")],
        src="圖片：HPE 官網 S3K87A 產品圖（背面，原廠著作權，內部使用）・ 編號為本手冊加註。數量依 QuickSpecs：電源 2、風扇 5、console 1、管理口 2、1G SFP 2。",
        photo="photo_switch_rear",
        eng="""<table><tr><th>實體孔</th><th>系統名稱 / 位址</th><th>依據</th></tr>
<tr><td>② console</td><td>接上Grab <span class='mono'>/dev/ttyUSB0</span>，9600 8N1</td><td>盤點</td></tr>
<tr><td>④ SFP 57 / 58</td><td><span class='mono'>GigabitEthernet1/0/57–58</span>：未用</td><td>產品圖印字 ＋ 盤點</td></tr>
<tr><td>① 電源 ×2</td><td>JC680A 650W AC ×2</td><td>盤點</td></tr></table>
<p class="src">盤點：機箱風扇 Port-to-power、電源風扇 PowerToPort，方向相反 → 請現場看風扇與電源模組的風向標示。</p>""",
        care=[("power", "換電源模組：另一個還在供電時可以單獨換（兩個是備援）；先拔該模組的電源線。"),
              ("hand", "風扇模組拉藍色把手取出；生產中不要拔。"),
              ("esd", "console 線只在工程師設定時接。")],
        trouble=[("交換機整台沒燈", "① 兩條電源線、插座", ""),
                 ("交換機很吵 / 很燙", "③ 風扇有沒有一個不轉；風向", ""),
                 ("工程師連不上交換機設定", "② console 線兩頭", "")],
        cables=["ac", "console"],
    ),

    # ─────────────────────────────── NVIDIA SN2201（正式上線用，尚未到貨） ───────────────────────────────
    "sn2201": dict(
        figs=[
            dict(img="nvidia_sn2201_front.png", size=(1487, 152), crop=(0, -62, 1487, 152), dw=1000,
                 cap="SN2201 正面（NVIDIA 官方圖）：網路孔 1–48・大孔 49–52",
                 marks=[(1, 41.9, 66, 41.9, 13, "acc", (80.6, 44)), (2, 87, 66, 86, 13, "acc", (9.6, 44)),
                        (3, 92.7, 66, 92, 13, "main", (1.8, 38)), (4, 96.8, 66, 98, 13, "warn", (3.4, 44))]),
            dict(img="nvidia_sn2201_rear.png", size=(1502, 147), crop=(0, -62, 1502, 147), dw=1000,
                 cap="SN2201 背面（NVIDIA 官方圖）：風扇 ×4・電源 ×2",
                 marks=[(5, 64.6, 67.6, 64.6, 13, "acc", (17, 60)), (5, 83.6, 67.6, 83.6, 13, "acc", (17, 60)),
                        (6, 26, 65, 26, 13, "main", (41, 60))]),
        ],
        items=[
            dict(n=1, name="網路孔 1–48（三組）", cable="相機網路線直接插（不用小模組）", to="這一排的相機（UP / DOWN 各一台）",
                 led="熄＝沒接通・黃＝接通・綠＝接通・綠閃＝有資料", tone="acc"),
            dict(n=2, name="大孔 49–52（QSFP28 100G）", cable="100G 粗線", to="這一排 Grab 網卡「2」（用哪孔到貨後定）",
                 led="綠＝接通・綠閃＝有資料・橘閃＝連線有問題", tone="acc"),
            dict(n=3, name="狀態燈", led="System：綠＝正常、綠閃＝開機中（最多 5 分鐘）、紅＝故障", tone="main"),
            dict(n=4, name="MGT 網路孔、USB、Console", to="工程師設定用", tone="warn"),
            dict(n=5, name="背面電源 ×2", cable="一般電源線 ×2", led="綠＝正常", tone="acc"),
            dict(n=6, name="背面風扇 ×4", to="不用動", led="綠＝正常", tone="main"),
        ],
        tips=[("warn", "尚未到貨：到貨前機台用 HPE 5945"),
              ("acc", "到貨後上、下排各一台，不再共用"),
              ("info", "相機插 1–48 任一孔")],
        src="圖片：NVIDIA SN2201 User Manual（networking-docs）Front / Rear View（原廠著作權，內部使用）・ 編號為本手冊加註。燈號：SN2201 User Manual §4.8 LED Notifications（Port LEDs、System Status LED）。",
        photo="photo_sn2201",
        eng="""<table><tr><th>項目</th><th>規劃</th><th>依據</th></tr>
<tr><td>SN2201-UP / SN2201-DOWN</td><td>target 階段：上排 相機 → SN2201-UP → 上Grab → 上ip；下排同理</td><td>tools/plant/plant.example.json</td></tr>
<tr><td>驅動</td><td><span class='mono'>Sn2201Driver</span>（Cumulus / NVUE）尚未實作</td><td>tools/plant/drivers.py</td></tr>
<tr><td>到貨要做</td><td>設好 1G 埠 / MTU 9000、更新 runbook、重跑故障注入</td><td>docs/fab_move_checklist.md</td></tr></table>""",
        care=[("power", "開機後 System 燈綠閃最多 5 分鐘；5 分鐘後還是紅 → 拔電、找工程師（官方）。"),
              ("qsfp", "大孔粗線：推到底，拉藍色拉環拔出。"),
              ("bend", "粗線彎曲半徑 ≥ <b>7.4 cm</b>。")],
        trouble=[("相機掃不到", "① 那一孔的燈：熄 = 線沒接通", "code-S12"),
                 ("整排相機都沒有", "② 大孔燈：橘閃 = 連線有問題、換線", "code-S11"),
                 ("開機後一直紅燈", "③ System 燈：5 分鐘後仍紅 → 找工程師", "")],
        cables=["rj45", "dac", "ac"],
    ),

    # ─────────────────────────────── 上排相機 racer ───────────────────────────────
    "racer": dict(
        figs=[
            dict(img="basler_racer_fig16.png", size=(1218, 636), crop=(335, 0, 935, 600), dw=560,
                 cap="Basler racer 背面（Basler 官方手冊 Fig. 16）",
                 marks=[(1, 33.3, 55, 6, 44, "acc", (29, 27)), (2, 25.8, 65.5, 6, 68, "acc", None),
                        (2, 40.8, 65.5, 6, 68, "acc", None), (3, 35.5, 20, 6, 10, "main", (15, 24)),
                        (4, 64.5, 21.3, 94, 8, "main", (20, 29)), (5, 17.2, 80.5, 6, 92, "warn", None)]),
        ],
        items=[
            dict(n=1, name="網路孔（RJ45）", cable="細網路線（1G）", to="交換機右區任一孔（先插 1G 小模組）", tone="acc"),
            dict(n=2, name="網路孔下方兩顆燈", led="綠亮＝有接通；黃亮＝有在傳影像", tone="acc"),
            dict(n=3, name="電源孔（圓形 6 針）", cable="相機電源線", to="電源供應器 12–24 V", tone="main"),
            dict(n=4, name="I/O 孔（圓形 12 針）", cable="觸發線", to="觸發 / 編碼器", tone="main"),
            dict(n=5, name="FE 接地點", cable="接地線（如有）", to="機台接地", tone="warn"),
        ],
        tips=[("acc", "相機的編號和位址存在相機裡：插哪個孔都可以"),
              ("warn", "電源線插拔前先關電源"),
              ("info", "掃描少這台 → 先看 ② 綠燈")],
        src="圖片：Basler racer GigE User's Manual AW00118308 Fig. 16 p.53（Basler 官網產品頁 403，改用官方手冊圖；原廠著作權，內部使用）・ 編號為本手冊加註。燈號：同手冊 §7.1。",
        photo="photo_cam_racer",
        eng="""<table><tr><th>實體孔</th><th>系統名稱 / 位址</th><th>依據</th></tr>
<tr><td>① RJ45</td><td>192.168.5.nn（nn = CCD 編號），名稱 CCDnn 存在相機（DeviceUserID + persistent IP）</td><td><span class="st-doc">文件確定</span></td></tr></table>""",
        care=[("power", "電源線（圓形 6 針）：對準缺口再推；插拔前先關電源。"),
              ("hand", "網路線壓住卡榫再拔；相機那頭不要被線拉著（加固定夾）。"),
              ("esd", "不要碰鏡頭面；手先摸機殼放靜電。")],
        trouble=[("掃描少了這台 / S12", "② 綠燈：不亮 → 網路線兩頭、交換機右區那孔的燈", "code-S12"),
                 ("取像中斷線 / P03", "③ 電源線、① 網路線有沒有鬆", "code-P03"),
                 ("這片有缺張 / P05", "② 黃燈應該在取像時閃；每片都缺 → 換網路線", "code-P05")],
        cables=["rj45", "sfp", "hirose"],
    ),

    # ─────────────────────────────── 下排相機 L803k + iPORT ───────────────────────────────
    "iport": dict(
        figs=[
            dict(img="basler_l800k_fig2-1.png", size=(855, 609), crop=(110, 0, 560, 609), dw=370,
                 cap="Basler L803k 背面（L800k 官方手冊 Figure 2-1）",
                 marks=[(1, 70.7, 73, 40, 94, "acc", (31, 12)), (2, 90, 47.6, 88, 14, "main", (14, 14)),
                        (3, 51.8, 60.8, 18, 40, "acc", None)]),
            dict(img="pleora_iport_cl-gige.png", size=(1100, 893), crop=(0, 0, 1100, 893), dw=440,
                 cap="Pleora iPORT CL-GigE（Pleora 官網產品圖）",
                 marks=[(1, 17.5, 41.4, 6, 8, "acc", (9, 30)), (5, 26.9, 24.2, 30, 6, "main", None),
                        (6, 36.4, 48, 56, 8, "warn", (10, 46))]),
        ],
        items=[
            dict(n=1, name="影像孔（L803k ↔ iPORT「CL1」）", cable="Camera Link 線", to="兩頭都鎖螺絲", tone="acc"),
            dict(n=2, name="L803k 電源孔（圓形 6 針）", cable="相機電源線", to="12 V 電源", led="插拔前先關電源（官方警告）", tone="main"),
            dict(n=3, name="L803k 狀態燈", led="橘恆亮＝正常・紅閃＝電壓過高・橘閃＝錯誤", tone="acc"),
            dict(n=4, name="iPORT 網路孔（另一面，照片看不到）", cable="細網路線（RJ45，有鎖螺絲）", to="交換機右區任一孔", tone="acc"),
            dict(n=5, name="iPORT「PoCL1」燈", led="經影像線供電給相機的功能燈；意義以現場為準", tone="main"),
            dict(n=6, name="撥桿 Differential Type、旋鈕 I/O Level", to="不要動（工程師設定）", tone="warn"),
        ],
        tips=[("warn", "L803k：先關電源再插拔（官方）"),
              ("acc", "iPORT 的編號存在 iPORT 裡：插右區哪個孔都可以"),
              ("info", "iPORT 電源：12 針圓頭或 PoE")],
        src="圖片：Basler L800k User's Manual Figure 2-1 p.2-1（官方手冊圖）、Pleora 官網 iPORT CL-GigE 產品圖（原廠著作權，內部使用）・ 編號為本手冊加註。"
            "說明：L800k 手冊 Table 2-2 / 6-1；Pleora DS-0014 Connectors（Video SDR-26、Network RJ-45 with locking screw、GPIO 12-pin、PoE 或 12-pin 供電）。",
        photo="photo_cam_iport",
        eng="""<table><tr><th>實體孔</th><th>系統名稱 / 位址</th><th>依據</th></tr>
<tr><td>④ iPORT RJ45</td><td>192.168.4.nn（nn = CCD 編號），用 <span class='mono'>iport_provision set &lt;SN&gt; CCDnn</span> 寫入</td><td><span class="st-doc">文件確定</span>（接頭）；位置待照片</td></tr></table>""",
        care=[("power", "L803k <b>先關電源再插拔任何線</b>（官方：帶電插拔會損壞相機；沒有反接保護）。"),
              ("hand", "Camera Link 線兩頭螺絲鎖到底，不要只插不鎖。"),
              ("esd", "iPORT 的撥桿 / 旋鈕不要動。")],
        trouble=[("掃描少了這台 / S12", "④ iPORT 網路線、交換機右區那孔的燈", "code-S12"),
                 ("相機沒影像", "③ L803k 燈：紅閃 = 電壓過高；① Camera Link 線螺絲", ""),
                 ("取像中斷線 / P03", "② 電源線、④ 網路線", "code-P03")],
        cables=["cl", "rj45", "hirose"],
    ),
}

# 設備頁順序（「認識機器背面」章入口卡片也照這個）
ORDER = ["spark", "upgrab", "downgrab", "switch", "switchrear", "sn2201", "racer", "iport"]
