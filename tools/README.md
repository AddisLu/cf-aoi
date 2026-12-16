# CF-AOI tools/

小工具目錄。各工具不依賴 ip/grab/control 的內部模組，獨立編譯。

---

## golden_maker

**用途**：製作對位 Golden Pattern（搜尋 Mark 截圖）並輸出 RecipeInfo.xml `<M_AlignRoi>` 片段。

**對應流程**：Step 1 調 Recipe 前，用一張代表幀截出 Mark 區域 → 嵌入 RecipeInfo.xml → Control 端 LOAD_RECIPE 時以 base64 傳給 IP。

### 編譯

```bash
cd tools/golden_maker
mkdir -p build && cd build
cmake .. -DCMAKE_BUILD_TYPE=Release
make -j4
```

依賴：OpenCV（只需 core/highgui/imgcodecs/imgproc）。

### 用法

**GUI 模式**（有桌面）：

```bash
./golden_maker --image /path/to/frame.png [--output mark.png] [--search-margin 3]
```

- 滑鼠拖拽框選 Mark 區域
- `S` → 存 8-bit 灰階 PNG + 把 AlignRoi XML 印到 stdout
- `R` → 重設框選
- `Q` / ESC → 離開

> ⚠️ **已知限制（2026-08-02 複查 T1）**：GUI 存出的 golden 取自**縮放後**顯示圖（>2000px 自動縮，
> 線掃 8192 寬約 0.24×），XML 座標卻已還原成全解析度 → 兩者尺度不符、對位會失分。
> **正式產 golden 請用下方 CLI `--mark-rect`**（原圖裁切，尺度正確）。

**CLI fallback**（SSH server / headless，知道 Mark 座標；**亦為推薦的正式路徑**）：

```bash
./golden_maker --image frame.png --mark-rect x,y,w,h [--output mark.png] [--search-margin 3]
# 例：
./golden_maker --image frame.png --mark-rect 1170,770,60,60
```

### stdout 輸出（貼入 RecipeInfo.xml `<M_AlignRoi>`）

```xml
<!-- 貼入 RecipeInfo.xml <M_AlignRoi> -->
<PatternPath>mark.png</PatternPath>
<ReferX>1200</ReferX>
<ReferY>800</ReferY>
<SearchWidth>180</SearchWidth>
<SearchHeight>180</SearchHeight>
```

`SearchWidth/Height` = Mark 尺寸 × `--search-margin`（預設 3），給影像移動足夠搜尋空間。

### 參數說明

| 參數 | 說明 | 預設 |
|------|------|------|
| `--image <path>` | 來源影像（任何 OpenCV 支援格式） | 必填 |
| `--output <path>` | 輸出 Golden PNG | `mark.png` |
| `--mark-rect x,y,w,h` | CLI fallback：直接指定 Mark 矩形（整數像素） | — |
| `--search-margin N` | SearchWidth/Height = Mark 尺寸 × N | `3` |

---

## upstream_tester（上位機對測）

**用途**：Grab 桌面跟 Control／真上位機對測 `CF_` 交握（Client／Server 雙模式、參數監控、Log、指令新增、一鍵流程）。

一鍵安裝（桌面圖示 + 直接開啟）：`bash tools/upstream_tester/install.sh`
完整說明：[`upstream_tester/README.md`](upstream_tester/README.md)

---

*未來其他小工具也記在這裡。*

---

## cam_trigger（多模組一鍵取像）

**用途**：光學人員調機用。多支 Basler raL8192（pylon）＋ iPORT/L803K（GigE Vision 直連，模組共用 `cam_align/`）一鍵同時取像、對焦輔助、尺規分析（解析度 / 視野 / 水平度 / 前後落差 / 接縫）、相機參數設定。
PySide6 桌面程式，PyInstaller 打包成免安裝資料夾；桌面捷徑叫「相機工具」。說明與交接見 `cam_trigger/交接文件.md`、`cam_trigger/CLAUDE.md`。

```bash
cd tools/cam_trigger
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # 第一次
./run.sh                      # 從原始碼執行
./build_app.sh --install      # 打包並安裝到 桌面/工具與設定/程式與交接/
./build_release.sh            # 產生帶到別台電腦的安裝包
.venv/bin/python six_cam_trigger.py --selftest   # 不開視窗：開相機 → 取像 → 分析
```

---

## node_ops（四台節點的開啟 / 關閉 / 備份 / 還原）

各機 `~/cf-aoi/bin/` 的 `cfaoi-open/close/backup/restore.sh` 與桌面捷徑；機台差異在 `~/cf-aoi/node.env`。部署方式見 `node_ops/README.md`。
