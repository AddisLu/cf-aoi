#!/usr/bin/env python3
"""
verify_ip_regress.py — cfaoi_ip offline-file 回歸：觸頂判 NG（db4a16c）＋結果可重現（不變式 5）

需要 GPU（CUDA）：DownGrab 沒有 GPU，請在 spark-03（或任一台有 cfaoi_ip build 的 GPU 機）執行。

用法：
  python3 scripts/verify_ip_regress.py --ip <cfaoi_ip 執行檔路徑> [--ini <default_zone.ini>] [--work <工作目錄>] [--keep]

  例（spark-03，repo 根目錄）：
    python3 scripts/verify_ip_regress.py --ip ip/build/cfaoi_ip
  只產生合成影像 + 配方、不跑 cfaoi_ip（無 GPU 機器檢查用）：
    python3 scripts/verify_ip_regress.py --gen-only --work /tmp/ipreg

參數：
  --ip <path>     （必填，--gen-only 除外）cfaoi_ip 執行檔，通常是 ip/build/cfaoi_ip
  --ini <path>    （選填）傳給 cfaoi_ip 的 --ini；不給則 cfaoi_ip 自己錨定 <執行檔>/../config/default_zone.ini
  --work <dir>    （選填）合成影像 / 配方 / 輸出放這裡；不給用暫存目錄，結束後刪除（--keep 保留）
  --timeout <s>   （選填）單次 cfaoi_ip 逾時秒數，預設 300
  依賴：Python 3 + numpy（影像以 8-bit 灰階 BMP 自行寫出，不需要 OpenCV）

測試案例：
  [A] 觸頂判 NG（db4a16c 回歸）
      合成：2×2 亮點陣列，實際週期 26×19，加高斯雜訊（σ=4，固定 seed）。
      配方：故意把 Pitch 設錯成 30×23（不變式 14 爆量陷阱）、SearchX/Y=0、BlobMinSize=80。
      → 每顆亮點的 8 個鄰居都落在背景 → 全部判亮缺陷 → GPU 觸頂 MAX_DEFECTS=10000。
      斷言：DefectCnt == 10000 且 pass == false。
      （db4a16c 之前：觸頂後仍做 Blob 過濾，4 px 亮點全被 BlobMinSize=80 洗掉 → DefectCnt=0、判 PASS = 靜默假 PASS）
      ROI 只取約 2800×4600（約 2.6 萬顆亮點）：遠超 10000 觸頂，又不至於把 CCL 的 65536 label 雜湊表塞爆。
  [B] 結果可重現（不變式 5）
      合成：同樣亮點陣列（σ=3），埋 3 顆亮、3 顆暗 10×10 缺陷；配方 Pitch 正確 26×19、BlobMinSize=80。
      跑兩次（兩個獨立行程、兩個輸出夾）＋行程內 --verify-deterministic：
      斷言：兩次的 DefectCnt / pass / 每顆缺陷的位置、大小、型別完全相同；--verify-deterministic 結束碼 0；
            且 0 < DefectCnt < 10000（不是空跑、也沒觸頂）。埋入 6 顆、實得幾顆僅列出供參考，不斷言。

結束碼：全部 PASS = 0，任一 FAIL = 1，參數 / 環境錯 = 2。
"""
import argparse
import glob
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np

W, H = 8192, 5000                     # = ip/config/default_zone.ini [Image] width/height
TRUE_PX, TRUE_PY = 26, 19             # 合成影像真實週期
WRONG_PX, WRONG_PY = 30, 23           # 案例 A 故意設錯的 Pitch
BG, DOT = 60, 220
DEFECT_CAP = 10000                    # = GPU MAX_DEFECTS（不變式 6）

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if detail:
        print(f"  {detail}")


# ── 合成影像 ─────────────────────────────────────────────────────────────────

def dot_grid(sigma, seed):
    """背景 BG、每 TRUE_PX×TRUE_PY 一顆 2×2 亮點（DOT），加高斯雜訊（固定 seed → 每次產生同一張）。"""
    img = np.full((H, W), BG, dtype=np.float32)
    for dy in range(2):
        for dx in range(2):
            img[dy::TRUE_PY, dx::TRUE_PX] = DOT
    rng = np.random.default_rng(seed)
    img += rng.normal(0.0, sigma, size=img.shape).astype(np.float32)
    return np.clip(np.rint(img), 0, 255).astype(np.uint8)


def make_flood_image():
    return dot_grid(sigma=4.0, seed=20261205)


NORMAL_DEFECTS = [  # (x, y, 值)：10×10 方塊，3 亮 3 暗，位置避開 zone 邊緣死區
    (1500, 1200, 250), (4000, 2500, 250), (6500, 3800, 250),
    (2500, 3600, 5), (5200, 1000, 5), (7000, 2000, 5),
]


def make_normal_image():
    img = dot_grid(sigma=3.0, seed=20261206)
    for x, y, v in NORMAL_DEFECTS:
        img[y:y + 10, x:x + 10] = v
    return img


def write_bmp_gray8(path, img):
    """8-bit 灰階調色盤 BMP（OpenCV IMREAD_UNCHANGED 讀回為 CV_8UC1，像素與 img 逐位元相同）。"""
    h, w = img.shape
    row = (w + 3) & ~3
    pal = b"".join(bytes((i, i, i, 0)) for i in range(256))
    off = 14 + 40 + len(pal)
    size = off + row * h
    with open(path, "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", size, 0, 0, off))
        f.write(struct.pack("<IiiHHIIiiII", 40, w, h, 1, 8, 0, row * h, 2835, 2835, 256, 256))
        f.write(pal)
        pad = bytes(row - w)
        for r in range(h - 1, -1, -1):          # BMP 由下往上
            f.write(img[r].tobytes())
            if pad:
                f.write(pad)


# ── 配方 ─────────────────────────────────────────────────────────────────────

def recipe_xml(name, pitch_x, pitch_y, search, roi, blob_min=80):
    """mode0 DIV（Awc_None + AlgorithmCompare=DIV = 自動調參格式；守門必過）。"""
    sx, sy, ex, ey = roi
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Recipe>
  <RecipeName>{name}</RecipeName>
  <M_AlignRoi><AlignEnable>false</AlignEnable></M_AlignRoi>
  <DetectRoiList>
    <DetectRoi>
      <StartX>{sx}</StartX><StartY>{sy}</StartY><EndX>{ex}</EndX><EndY>{ey}</EndY>
      <M_ImagePreproc>Ip_None</M_ImagePreproc>
      <DarkThreshold>0.6</DarkThreshold>
      <BrightThreshold>1.4</BrightThreshold>
      <AlgorithmWay>8-Way-Star</AlgorithmWay>
      <AlgorithmCompare>DIV</AlgorithmCompare>
      <M_AlgorithmWayCompare>Awc_None</M_AlgorithmWayCompare>
      <PitchX>{pitch_x}</PitchX><PitchY>{pitch_y}</PitchY>
      <SearchX>{search}</SearchX><SearchY>{search}</SearchY>
      <BlobMinSize>{blob_min}</BlobMinSize>
      <BlobMaxSize>0</BlobMaxSize>
      <BlobAllMergeDistance>0</BlobAllMergeDistance>
    </DetectRoi>
  </DetectRoiList>
  <DetectIoiList />
</Recipe>
"""


FLOOD_ROI = (200, 200, 3000, 4800)       # 約 108×242 ≈ 2.6 萬顆亮點
NORMAL_ROI = (-1, -1, -1, -1)            # 全幅


# ── 執行 cfaoi_ip ────────────────────────────────────────────────────────────

def run_ip(a, image, recipe, out_dir, extra=()):
    cmd = [a.ip, "--mode", "offline-file", "--input", image, "--output", out_dir,
           "--recipe", recipe, "--no-save-images", *extra]
    if a.ini:
        cmd += ["--ini", a.ini]
    print("  $ " + " ".join(cmd))
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        return None, "逾時", None
    log = p.stdout
    with open(out_dir + ".log", "w") as f:
        f.write(log)
    files = sorted(glob.glob(os.path.join(out_dir, "**", "*_ResultInfo.json"), recursive=True))
    if len(files) != 1:
        return p.returncode, log, None
    with open(files[0]) as f:
        return p.returncode, log, json.load(f)


def defect_signature(res):
    """每顆缺陷的位置 / 大小 / 型別（排除時間、檔名等非檢測欄位）。"""
    keys = ("GlobalPosX", "GlobalPosY", "Size", "Width", "Height", "Type",
            "X_Min", "X_Max", "Y_Min", "Y_Max", "GC_X", "GC_Y")
    sig = []
    for z in res.get("RoiInfoList", []):
        for d in z.get("DefectInfoList", []):
            sig.append((z.get("RoiIndex"),) + tuple(d.get(k) for k in keys))
    return sig


def tail(log, n=15):
    return "\n    ".join((log or "").strip().splitlines()[-n:])


# ── 案例 ─────────────────────────────────────────────────────────────────────

def case_flood(a, work):
    print("\n── [A] 觸頂判 NG（db4a16c）：Pitch 設錯 30×23 + 雜訊 + BlobMinSize=80 ──")
    img_path = os.path.join(work, "REG_flood.bmp")
    rcp = os.path.join(work, "REG_flood.xml")
    rc, log, res = run_ip(a, img_path, rcp, os.path.join(work, "out_flood"))
    if res is None:
        check("A: cfaoi_ip 跑完且產出 1 份 ResultInfo.json", False, f"rc={rc}\n    {tail(log)}")
        return
    check("A: cfaoi_ip 結束碼 0", rc == 0, f"rc={rc}")
    cnt, ok = res.get("DefectCnt"), res.get("pass")
    check(f"A: DefectCnt == {DEFECT_CAP}（觸頂，未被 Blob 洗掉）", cnt == DEFECT_CAP, f"DefectCnt={cnt}")
    check("A: 判 NG（pass == false）", ok is False, f"pass={ok}")


def case_repro(a, work):
    print("\n── [B] 結果可重現（不變式 5）：正常合成影像跑兩次 ──")
    img_path = os.path.join(work, "REG_normal.bmp")
    rcp = os.path.join(work, "REG_normal.xml")
    runs = []
    for i in (1, 2):
        rc, log, res = run_ip(a, img_path, rcp, os.path.join(work, f"out_normal_{i}"))
        if res is None:
            check(f"B: 第 {i} 次跑完且產出 1 份 ResultInfo.json", False, f"rc={rc}\n    {tail(log)}")
            return
        check(f"B: 第 {i} 次 cfaoi_ip 結束碼 0", rc == 0, f"rc={rc}")
        runs.append(res)
    r1, r2 = runs
    s1, s2 = defect_signature(r1), defect_signature(r2)
    c1, c2 = r1.get("DefectCnt"), r2.get("DefectCnt")
    check("B: 兩次 DefectCnt / pass 相同", (c1, r1.get("pass")) == (c2, r2.get("pass")),
          f"run1=({c1}, pass={r1.get('pass')}) run2=({c2}, pass={r2.get('pass')})")
    diff = next((i for i, (x, y) in enumerate(zip(s1, s2)) if x != y), None)
    check("B: 兩次每顆缺陷位置 / 大小 / 型別完全相同", s1 == s2,
          f"缺陷筆數 {len(s1)} / {len(s2)}" + ("" if diff is None else f"；第一個差異 #{diff}: {s1[diff]} vs {s2[diff]}"))
    check("B: 0 < DefectCnt < 10000（有檢出、未觸頂）", isinstance(c1, int) and 0 < c1 < DEFECT_CAP,
          f"DefectCnt={c1}（埋入 {len(NORMAL_DEFECTS)} 顆，供參考）")

    rc, log, res = run_ip(a, img_path, rcp, os.path.join(work, "out_normal_vd"), ["--verify-deterministic"])
    check("B: 行程內 --verify-deterministic 兩跑 bit-exact（結束碼 0）", rc == 0,
          f"rc={rc}（4 = 偵測到非決定性）" + ("" if rc == 0 else f"\n    {tail(log)}"))
    if res is not None:
        check("B: --verify-deterministic 那次的 DefectCnt 與前兩次相同", res.get("DefectCnt") == c1,
              f"{res.get('DefectCnt')} vs {c1}")


def generate(work):
    print(f"產生合成影像與配方 → {work}")
    write_bmp_gray8(os.path.join(work, "REG_flood.bmp"), make_flood_image())
    write_bmp_gray8(os.path.join(work, "REG_normal.bmp"), make_normal_image())
    with open(os.path.join(work, "REG_flood.xml"), "w") as f:
        f.write(recipe_xml("REG_FLOOD", WRONG_PX, WRONG_PY, 0, FLOOD_ROI))
    with open(os.path.join(work, "REG_normal.xml"), "w") as f:
        f.write(recipe_xml("REG_NORMAL", TRUE_PX, TRUE_PY, 1, NORMAL_ROI))


def main():
    ap = argparse.ArgumentParser(description="cfaoi_ip offline-file 回歸（觸頂判 NG + 可重現）")
    ap.add_argument("--ip", help="cfaoi_ip 執行檔路徑（例 ip/build/cfaoi_ip）")
    ap.add_argument("--ini", help="傳給 cfaoi_ip 的 --ini（選填）")
    ap.add_argument("--work", help="工作目錄（選填；預設暫存目錄）")
    ap.add_argument("--keep", action="store_true", help="保留暫存工作目錄")
    ap.add_argument("--timeout", type=int, default=300, help="單次 cfaoi_ip 逾時秒數（預設 300）")
    ap.add_argument("--gen-only", action="store_true", help="只產生影像與配方，不跑 cfaoi_ip")
    a = ap.parse_args()

    if not a.gen_only:
        if not a.ip:
            ap.error("需要 --ip <cfaoi_ip 執行檔路徑>")
        a.ip = os.path.abspath(a.ip)
        if not (os.path.isfile(a.ip) and os.access(a.ip, os.X_OK)):
            print(f"找不到可執行的 cfaoi_ip：{a.ip}", file=sys.stderr)
            sys.exit(2)
        if a.ini:
            a.ini = os.path.abspath(a.ini)
            if not os.path.isfile(a.ini):
                print(f"找不到 ini：{a.ini}", file=sys.stderr)
                sys.exit(2)

    temp = a.work is None
    work = os.path.abspath(a.work) if a.work else tempfile.mkdtemp(prefix="ip_regress_")
    os.makedirs(work, exist_ok=True)
    try:
        generate(work)
        if a.gen_only:
            print("（--gen-only：不跑 cfaoi_ip）")
            return 0
        case_flood(a, work)
        case_repro(a, work)
    finally:
        if temp and not a.keep:
            shutil.rmtree(work, ignore_errors=True)
        elif not a.gen_only:
            print(f"\n工作目錄保留：{work}（各次 cfaoi_ip log 在 out_*.log）")

    ok = all(results) and results
    print(f"\n{'=' * 54}\nIP 回歸：{sum(results)}/{len(results)} PASS — {'ALL PASS' if ok else 'HAS FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
