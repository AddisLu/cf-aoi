#!/usr/bin/env python3
"""
CF-AOI 讀圖（off-line）：看 ip 存下的原圖，或任何資料夾裡的 *_source.bin。

不開 Control、不連相機、不取像；只讀，不改也不刪任何檔。
來源：
  - ip：經節點代理的 IMAGES 命令（passes / thumbs / full），上下兩台的同一趟合成一趟。主機位址寫在設定檔，不寫在程式裡
  - 資料夾：直接讀本機（或掛載進來的）資料夾
畫面 index.html 由本程式在 127.0.0.1 提供，用 Chrome 的 app 視窗開；沒有視窗連著 10 分鐘後自己結束。

用法：viewer.py [--port 8320] [--config 檔] [--folder 資料夾]
設定檔（預設 ~/.config/cf-aoi/image_viewer.json）：{"ips": [{"label": "上 ip", "host": "…", "port": 8300}, …]}
"""
import argparse
import base64
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "V.Viewer.2026.12.02"
SAME_PASS_S = 15            # 兩台 ip 同片號、開始時間差在這以內 = 同一趟
IDLE_EXIT_S = 600


def _find(*names):
    """安裝後檔案都在同一夾；在 repo 裡則用原本的位置。"""
    for n in names:
        p = os.path.normpath(os.path.join(HERE, n))
        if os.path.exists(p):
            return p
    raise FileNotFoundError(names[0])


def _images_module():
    """和節點代理同一份讀檔規則（檔名、分趟、縮圖），不另外寫一套。"""
    spec = importlib.util.spec_from_file_location("cfaoi_images", _find("cfaoi_images.py", "../node_agent/cfaoi_images.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m._dir = lambda d: d                               # 這裡給的就是放圖的資料夾本身
    return m


IMG = _images_module()


def load_layout():
    with open(_find("camera_layout.json", "../../shared/camera_layout.json"), encoding="utf-8") as f:
        d = json.load(f)
    order = {m: i for i, m in enumerate(d["modules"])}
    return {c["cam_id"]: (order[c["module"]], c["module"], c["name"]) for c in d["cameras"]}


LAYOUT = load_layout()


def place(ccd):
    """CCD → (模組順序, 模組, 模組內第幾支, 名稱)。C1 自己一排；不在對照表的（M7）排最後、照 CCD 號。"""
    if ccd not in LAYOUT:
        return (99, "M7", ccd, f"CCD{ccd:02d}")
    o, module, name = LAYOUT[ccd]
    tail = name.rsplit("_", 1)[-1]
    return (o, module, int(tail) if tail.isdigit() else 0, name)


def rows(items):
    """縮圖 → 一排一個模組，由左而右 _1→_6（與 Control「取像與看圖」相同）。"""
    out = []
    for it in sorted(items, key=lambda i: place(i["ccd"])[:3]):
        _, module, _, name = place(it["ccd"])
        it["name"] = name
        if not out or out[-1]["module"] != module:
            out.append({"module": module, "items": []})
        out[-1]["items"].append(it)
    return out


def png(raw_z, w, h, level=1):
    buf = io.BytesIO()
    Image.frombytes("L", (w, h), zlib.decompress(base64.b64decode(raw_z))).save(buf, "PNG", compress_level=level)
    return buf.getvalue()


class IpSource:
    def __init__(self, cfg):
        self.label, self.host, self.port = cfg["label"], cfg["host"], int(cfg.get("port", 8300))

    def call(self, action, timeout=30, **params):
        msg = json.dumps({"cmd": "IMAGES", "seq": 1, "params": {"action": action, **params}}) + "\n"
        try:
            with socket.create_connection((self.host, self.port), 4) as s:
                s.settimeout(timeout)
                s.sendall(msg.encode())
                with s.makefile("rb") as f:
                    r = json.loads(f.readline())
        except (OSError, ValueError) as e:
            raise ValueError(f"{self.label} 連不上（{e}）")
        if r.get("status") != "OK":
            raise ValueError(f"{self.label}：{r.get('error', '沒有回應')}")
        return r["data"]

    def passes(self, limit):
        return self.call("passes", limit=limit)["passes"]

    def thumbs(self, pid, n, width):
        return self.call("thumbs", id=pid, slice=n, width=width)["items"]

    def full(self, pid, n, ccd):
        return self.call("full", timeout=60, id=pid, slice=n, ccd=ccd)


class FolderSource:
    """本機資料夾：原始檔 *_source.bin，或同檔名的無失真 PNG（含子資料夾）。兩種都有時以原始檔為準。"""
    def __init__(self, path):
        self.label, self.path = "資料夾", path

    def _png_passes(self):
        """PNG 的檔案時間是轉檔時間，不能拿來分趟 → 每支相機照流水號排，張數沒有變大就是下一趟。"""
        files = []
        for d, _, names in os.walk(self.path):
            for n in names:
                m = IMG.NAME.match(n[:-4] + "_source.bin") if n.endswith(".png") else None
                if m:
                    files.append({"panel": m[1], "ccd": int(m[2]), "slice": int(m[3]), "total": int(m[4]), "q": int(m[5]),
                                  "w": int(m[6]), "h": int(m[7]), "name": n, "path": os.path.join(d, n)})
        out, last = {}, {}
        for f in sorted(files, key=lambda f: f["q"]):
            i, s = last.get((f["panel"], f["ccd"]), (0, -1))
            i += f["slice"] <= s
            last[f["panel"], f["ccd"]] = (i, f["slice"])
            out.setdefault(f'{f["panel"]}-{i}', []).append(f)
        return out

    def passes(self, limit):
        raw = IMG.passes(self.path, limit)
        if raw:
            return raw
        res = []
        for pid, ps in self._png_passes().items():
            ccds = sorted({f["ccd"] for f in ps})
            res.append({"id": pid, "panel": ps[0]["panel"], "files": len(ps), "expected": len(ccds) * ps[0]["total"], "ccds": ccds,
                        "total": ps[0]["total"], "time": f'PNG 第 {int(pid.split("-")[1]) + 1} 趟'})
        return res[-limit:]

    def _png(self, pid, n):
        return [f for f in self._png_passes().get(pid, []) if f["slice"] == n]

    def thumbs(self, pid, n, width):
        ps = self._png(pid, n)
        if not ps:
            return IMG.thumbs(self.path, pid, n, width)["items"]

        def one(f):
            it = {"ccd": f["ccd"], "file": f["name"]}
            try:
                with Image.open(f["path"]) as im:
                    step = max(1, im.width // width)
                    im = im.convert("L").resize((-(-im.width // step), -(-im.height // step)), Image.NEAREST)
                px = im.tobytes()
                it.update(tw=im.width, th=im.height, gray_z=base64.b64encode(zlib.compress(px, 1)).decode(),
                          mean=round(sum(px) / len(px), 1), sat_pct=round(px.count(255) * 100 / len(px), 1))
            except (OSError, ValueError) as e:
                it["error"] = str(e)
            return it
        with ThreadPoolExecutor(6) as p:
            return list(p.map(one, ps))

    def full(self, pid, n, ccd):
        f = next((f for f in self._png(pid, n) if f["ccd"] == ccd), None)
        if f is None:
            return IMG.full(self.path, pid, n, ccd)
        with open(f["path"], "rb") as fh:
            return {"png": fh.read(), "file": f["name"]}


def merge(per_source):
    """[(來源序號, passes)] → 同片號、時間相近的合成一趟，新的在前。"""
    out = []
    for si, ps in per_source:
        for p in ps:
            t = int(p["id"].split("-")[1]) / 1e9
            hit = next((m for m in out if m["panel"] == p["panel"] and abs(m["t"] - t) < SAME_PASS_S and str(si) not in m["ids"]), None)
            if hit is None:
                hit = {"panel": p["panel"], "t": t, "time": p["time"], "ids": {}, "cams": 0, "files": 0, "expected": 0, "total": 0}
                out.append(hit)
            hit["ids"][str(si)] = p["id"]
            hit["cams"] += len(p["ccds"])
            hit["files"] += p["files"]
            hit["expected"] += p["expected"]
            hit["total"] = max(hit["total"], p["total"])
    return sorted(out, key=lambda m: -m["t"])


class App:
    def __init__(self, config, folder=""):
        self.config, self.pool, self.seen = config, ThreadPoolExecutor(8), time.time()
        self.sources, self.folder = [], ""
        self.use_folder(folder) if folder else self.use_ips()

    def use_ips(self):
        try:
            with open(self.config, encoding="utf-8") as f:
                self.sources = [IpSource(c) for c in json.load(f)["ips"]]
        except FileNotFoundError:
            self.sources = []
        self.folder = ""

    def use_folder(self, path):
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            raise ValueError(f"沒有這個資料夾：{path}")
        sub = os.path.join(path, "source")             # 選到 cfaoi_output 也可以
        self.sources, self.folder = [FolderSource(sub if os.path.isdir(sub) else path)], path

    def _each(self, jobs):
        """[(來源序號, 函式)] 平行做 → (結果, 錯誤)。一台連不上不影響另一台。"""
        def run(j):
            try:
                return j[0], j[1](), None
            except (ValueError, OSError, KeyError) as e:
                return j[0], None, str(e)
        res = list(self.pool.map(run, jobs))
        return [(i, r) for i, r, e in res if e is None], [e for _, _, e in res if e]

    def passes(self, limit=50):
        src = self.sources
        got, errs = self._each([(i, lambda s=s: s.passes(limit)) for i, s in enumerate(src)])
        if not src:
            errs = [f"還沒設定 ip 位址（{self.config}），可以先按「開資料夾」"]
        return {"folder": self.folder, "passes": merge(got), "errors": errs}

    def thumbs(self, ids, n, width=320):
        src = self.sources
        got, errs = self._each([(int(k), lambda s=src[int(k)], v=v: s.thumbs(v, n, width)) for k, v in ids.items()])
        items = []
        for si, its in got:
            for it in its:
                d = {"ccd": it["ccd"], "src": si, "file": it["file"], "error": it.get("error", ""), "mean": it.get("mean"), "sat": it.get("sat_pct")}
                if not d["error"]:
                    d["png"] = base64.b64encode(png(it["gray_z"], it["tw"], it["th"])).decode()
                items.append(d)
        return {"rows": rows(items), "errors": errs}

    def full(self, src, pid, n, ccd):
        d = self.sources[src].full(pid, n, ccd)
        return d.get("png") or png(d["gray_z"], d["w"], d["h"]), d["file"]


def pick_folder(start):
    """開系統的選資料夾視窗；取消 → 空字串。"""
    r = subprocess.run(["zenity", "--file-selection", "--directory", "--title=選放原圖的資料夾", f"--filename={start}/"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def handler(app, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype, code=200, name="", source=""):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if source:
                self.send_header("X-Source-File", source)
            if name:
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, d, code=200):
            self._send(json.dumps(d, ensure_ascii=False).encode(), "application/json; charset=utf-8", code)

        def _handle(self, post):
            app.seen = time.time()
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            # 只給本機這個畫面用：別的網頁不能借瀏覽器來讀圖或換資料夾
            if self.headers.get("Host") not in hosts or (post and self.headers.get("X-Viewer") != "1"):
                return self._json({"error": "不允許"}, 403)
            try:
                if not post and u.path == "/":
                    with open(os.path.join(HERE, "index.html"), "rb") as f:
                        return self._send(f.read(), "text/html; charset=utf-8")
                if not post and u.path == "/api/ping":
                    return self._json({"app": "cfaoi-viewer", "version": VERSION})
                if not post and u.path == "/api/passes":
                    return self._json(app.passes())
                if not post and u.path == "/api/thumbs":
                    return self._json(app.thumbs(json.loads(q["ids"]), int(q["slice"])))
                if not post and u.path == "/api/full":
                    body, name = app.full(int(q["src"]), q["id"], int(q["slice"]), int(q["ccd"]))
                    return self._send(body, "image/png", name=name.replace("_source.bin", ".png") if q.get("save") else "", source=name)
                if post and u.path == "/api/ips":
                    app.use_ips()
                    return self._json(app.passes())
                if post and u.path == "/api/folder":
                    path = q.get("path") or pick_folder(app.folder or os.path.expanduser("~"))
                    if not path:
                        return self._json({"cancel": True})
                    app.use_folder(path)
                    return self._json(app.passes())
                self._json({"error": "沒有這個功能"}, 404)
            except (ValueError, KeyError, IndexError, OSError) as e:
                self._json({"error": str(e)}, 400)

        def do_GET(self):
            self._handle(False)

        def do_POST(self):
            self._handle(True)

    return H


def main():
    ap = argparse.ArgumentParser(description="CF-AOI off-line 讀圖")
    ap.add_argument("--port", type=int, default=8320)
    ap.add_argument("--config", default=os.path.expanduser("~/.config/cf-aoi/image_viewer.json"))
    ap.add_argument("--folder", default="")
    a = ap.parse_args()
    app = App(a.config, a.folder)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), handler(app, a.port))

    def idle():
        while time.time() - app.seen < IDLE_EXIT_S:
            time.sleep(10)
        srv.shutdown()
    threading.Thread(target=idle, daemon=True).start()
    print(f"[viewer] {VERSION} http://127.0.0.1:{a.port}/", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
