"""
cfaoi_images — 存下的原圖：硬碟空間、趟次清單、縮圖、整張（節點代理 IMAGES 命令；只在 IP / Spark）

Control「裝機設定 → 取像與看圖」用（2026-12-29）。不刪、不改任何檔；unlock 只恢復 source/ 的寫入權限。
只用 Python 標準函式庫（Spark 系統 python 沒有 numpy / PIL）：原圖是 raw Mono8，縮圖 = 每隔 N 列、每隔 N 點取一點，
回灰階原始資料（base64），由 Control 畫。

原圖檔名（IP rdma-process 存的）：<OUTPUT_DIR>/source/P{片號8碼}_CCD{編號}_S{第幾張}-{總張數}_Q{流水號}_{寬}x{高}_source.bin
"""
import base64
import os
import re
import shutil
import time
import zlib

NAME = re.compile(r"^P([0-9A-F]{8})_CCD(\d{2})_S(\d{4})-(\d{4})_Q(\d+)_(\d+)x(\d+)_source\.bin$")
MAX_THUMBS = 64
MAX_THUMB_W = 1024
FRAME_BYTES = 8192 * 5000


def _dir(output_dir):
    return os.path.join(output_dir, "source")


def scan(output_dir):
    """source/ 底下檔名合格的檔，依寫入時間由舊到新：[{panel, ccd, slice, total, w, h, name, t, bytes}]。"""
    out = []
    try:
        with os.scandir(_dir(output_dir)) as it:
            for e in it:
                m = NAME.match(e.name)
                if not m:
                    continue
                try:
                    st = e.stat()
                except OSError:                        # 剛好被清掉
                    continue
                out.append({"panel": m[1], "ccd": int(m[2]), "slice": int(m[3]), "total": int(m[4]), "w": int(m[6]),
                            "h": int(m[7]), "name": e.name, "t": st.st_mtime_ns, "bytes": st.st_size, "q": int(m[5])})
    except FileNotFoundError:
        pass
    out.sort(key=lambda f: (f["t"], f["q"]))
    return out


def split_passes(files):
    """分趟（一次 CF_GRAB_START = 一趟）。片號只在 LOAD_RECIPE 時換，來回掃的每一趟片號都一樣（2026-12-28 實況），
    所以看張數：同一支相機的張數變小 = 新的一趟。規則與 IP 的 source_save_guard.h 相同。"""
    passes, last = [], {}
    for f in files:
        new = not passes or f["panel"] != passes[-1][0]["panel"] or (
            f["ccd"] in last and (f["slice"] < last[f["ccd"]] or f["total"] == 1))
        if new:
            passes.append([])
            last = {}
        last[f["ccd"]] = f["slice"]
        passes[-1].append(f)
    return passes


def _pass_id(ps):
    return f'{ps[0]["panel"]}-{ps[0]["t"]}'            # 第一張的時間：之後再存新的一趟也不會變


def passes(output_dir, limit=20):
    """最近存下的幾趟（新 → 舊）。"""
    res = []
    for ps in reversed(split_passes(scan(output_dir))[-max(1, min(int(limit), 200)):]):
        ccds = sorted({f["ccd"] for f in ps})
        res.append({"id": _pass_id(ps), "panel": ps[0]["panel"], "files": len(ps), "expected": len(ccds) * ps[0]["total"],
                    "ccds": ccds, "slices": sorted({f["slice"] for f in ps}), "total": ps[0]["total"],
                    "bytes": sum(f["bytes"] for f in ps),
                    "time": time.strftime("%m/%d %H:%M:%S", time.localtime(ps[0]["t"] / 1e9))})
    return res


def space(output_dir):
    du, d, files = shutil.disk_usage(output_dir), _dir(output_dir), scan(output_dir)
    other = 0                                          # 手動改名留下的 source_*：自動清理不會刪，提醒人員
    for n in os.listdir(output_dir):
        p = os.path.join(output_dir, n)
        if n.startswith("source_") and os.path.isdir(p):
            with os.scandir(p) as it:
                other += sum(e.stat().st_size for e in it if e.is_file())
    return {"total": du.total, "used": du.used, "free": du.free, "source_files": len(files),
            "source_bytes": sum(f["bytes"] for f in files), "other_source_bytes": other, "frame_bytes": FRAME_BYTES,
            "writable": not os.path.isdir(d) or bool(os.stat(d).st_mode & 0o200),
            "last_ccds": sorted({f["ccd"] for f in split_passes(files)[-1]}) if files else []}


def unlock(output_dir):
    """原圖資料夾被設成唯讀（12/28 手動停存圖的做法）→ 恢復可寫。只動 source/ 這一層的權限，不碰檔案。"""
    d = _dir(output_dir)
    if os.path.isdir(d):
        os.chmod(d, os.stat(d).st_mode | 0o200)
    return space(output_dir)


def _pick(output_dir, pass_id, slice_no, ccds):
    if not re.fullmatch(r"[0-9A-F]{8}-\d{1,20}", pass_id or ""):
        raise ValueError("趟次格式不對")
    want = {int(c) for c in ccds} if ccds else None
    for ps in split_passes(scan(output_dir)):
        if _pass_id(ps) == pass_id:
            return sorted((f for f in ps if f["slice"] == slice_no and (want is None or f["ccd"] in want)), key=lambda f: f["ccd"])
    raise ValueError("找不到這一趟（可能已被清理）→ 按「重新整理」")


def shrink(path, w, h, tw):
    """raw Mono8 → 縮圖（tw 寬、等比例）。逐列 seek，不把 41 MB 整張讀進記憶體。回 (寬, 高, bytes)。"""
    step = max(1, w // tw)
    if os.path.getsize(path) != w * h:
        raise ValueError("檔案大小不對（可能還在寫）")
    rows = []
    with open(path, "rb", buffering=0) as f:
        for y in range(0, h, step):
            f.seek(y * w)
            rows.append(f.read(w)[::step])
    return len(rows[0]), len(rows), b"".join(rows)


def thumbs(output_dir, pass_id, slice_no, width=256, ccds=None):
    tw = max(64, min(int(width), MAX_THUMB_W))
    out = []
    for f in _pick(output_dir, pass_id, int(slice_no), ccds)[:MAX_THUMBS]:
        item = {"ccd": f["ccd"], "w": f["w"], "h": f["h"], "file": f["name"]}
        try:
            item["tw"], item["th"], px = shrink(os.path.join(_dir(output_dir), f["name"]), f["w"], f["h"], tw)
            item["gray_z"] = base64.b64encode(zlib.compress(px, 1)).decode()
            item["mean"] = round(sum(px) / len(px), 1)
            item["sat_pct"] = round(px.count(255) * 100 / len(px), 1)
        except (OSError, ValueError) as e:
            item["error"] = str(e)
        out.append(item)
    return {"id": pass_id, "slice": int(slice_no), "items": out}


def full(output_dir, pass_id, slice_no, ccd):
    """整張原圖（zlib 壓過的 raw Mono8）。"""
    fs = _pick(output_dir, pass_id, int(slice_no), [ccd])
    if not fs:
        raise ValueError(f"找不到 CCD{int(ccd):02d} 第 {int(slice_no)} 張（可能沒存到，或已被清理）")
    f = fs[0]
    with open(os.path.join(_dir(output_dir), f["name"]), "rb") as fh:
        px = fh.read()
    if len(px) != f["w"] * f["h"]:
        raise ValueError("檔案大小不對（可能還在寫），稍後再試")
    return {"ccd": f["ccd"], "id": pass_id, "slice": f["slice"], "w": f["w"], "h": f["h"], "file": f["name"],
            "gray_z": base64.b64encode(zlib.compress(px, 1)).decode()}


def command(p, output_dir, role):
    if role != "ip":
        raise ValueError("原圖只存在 IP（Spark）")
    a = p.get("action", "space")
    if a == "space":
        return space(output_dir)
    if a == "unlock":
        return unlock(output_dir)
    if a == "passes":
        return {"passes": passes(output_dir, p.get("limit", 20))}
    if a == "thumbs":
        return thumbs(output_dir, p.get("id", ""), p.get("slice", 0), p.get("width", 256), p.get("ccds"))
    if a == "full":
        return full(output_dir, p.get("id", ""), p.get("slice", 0), p.get("ccd", 0))
    raise ValueError("action 須為 space / unlock / passes / thumbs / full")
