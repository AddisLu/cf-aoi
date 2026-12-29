#!/usr/bin/env python3
"""離線測試 cfaoi_images（原圖空間 / 趟次 / 縮圖 / 整張）。跑法：python3 tools/node_agent/test_agent_images.py，預期全數通過、exit 0。"""
import base64
import os
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cfaoi_images as I  # noqa: E402

FAIL = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name} {detail if not ok else ''}")
    if not ok:
        FAIL.append(name)


def err(p, role="ip"):
    try:
        I.command(p, OUT, role)
    except ValueError as e:
        return str(e)
    return ""


OUT = tempfile.mkdtemp(prefix="agent_images_")
src = os.path.join(OUT, "source")
check("還沒有原圖 → 空清單、不出錯", I.command({"action": "passes"}, OUT, "ip") == {"passes": []}
      and I.command({"action": "space"}, OUT, "ip")["writable"])
os.makedirs(src)
W, H, q, t = 512, 256, 100, 1_700_000_000
for n in range(3):                                     # 三趟，片號相同（12/28 實況）；第 2 趟 CCD02 少中間一張
    for s in range(4):
        for c in (1, 2):
            q, t = q + 1, t + 1
            if (n, s, c) == (1, 2, 2):
                continue
            p = os.path.join(src, f"PC0C67783_CCD{c:02d}_S{s:04d}-0004_Q{q:06d}_{W}x{H}_source.bin")
            with open(p, "wb") as f:
                f.write(bytes([n * 50 + s]) * (W * H // 2) + b"\xff" * (W * H // 2))
            os.utime(p, (t, t))
open(os.path.join(src, "別的檔.bin"), "w").close()
ps = I.command({"action": "passes"}, OUT, "ip")["passes"]
check("片號相同也分得出 3 趟，新的在前", len(ps) == 3 and ps[0]["files"] == 8 and len({p["id"] for p in ps}) == 3, ps)
check("缺張看得出來（7 / 8）", ps[1]["files"] == 7 and ps[1]["expected"] == 8, ps[1])
r = I.command({"action": "thumbs", "id": ps[0]["id"], "slice": 3, "width": 128}, OUT, "ip")["items"]
px = zlib.decompress(base64.b64decode(r[0]["gray_z"]))
check("縮圖：兩支、大小與內容正確", len(r) == 2 and (r[0]["tw"], r[0]["th"]) == (128, 64) and len(px) == 8192
      and px[0] == 103 and px[-1] == 255 and r[0]["sat_pct"] == 50.0, r[0])
check("只要一支", [i["ccd"] for i in I.command({"action": "thumbs", "id": ps[0]["id"], "slice": 0, "ccds": [2]}, OUT, "ip")["items"]] == [2])
f = I.command({"action": "full", "id": ps[2]["id"], "slice": 1, "ccd": 1}, OUT, "ip")
check("整張原圖一致", len(zlib.decompress(base64.b64decode(f["gray_z"]))) == W * H and f["file"].startswith("PC0C67783_CCD01_S0001"))
check("缺的那張 → 說明原因", "找不到" in err({"action": "full", "id": ps[1]["id"], "slice": 2, "ccd": 2}))
check("趟次格式不對 / 跳目錄 → 拒絕", "格式" in err({"action": "thumbs", "id": "../../etc", "slice": 0}))
check("Grab 主機 → 拒絕", "IP" in err({"action": "space"}, "grab"))
os.chmod(src, 0o555)
os.makedirs(os.path.join(OUT, "source_70us"))
open(os.path.join(OUT, "source_70us", "a"), "wb").write(b"x" * 1000)
sp = I.command({"action": "space"}, OUT, "ip")
check("唯讀查得出來、手動改名的資料夾有算", not sp["writable"] and sp["other_source_bytes"] == 1000 and sp["last_ccds"] == [1, 2], sp)
check("unlock → 可寫", I.command({"action": "unlock"}, OUT, "ip")["writable"] and os.access(src, os.W_OK))
print("全數通過" if not FAIL else f"{len(FAIL)} 項失敗")
sys.exit(bool(FAIL))
