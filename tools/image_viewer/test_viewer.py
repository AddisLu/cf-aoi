#!/usr/bin/env python3
"""讀圖工具測試：假的小原圖＋真的 HTTP；不連任何主機。"""
import base64
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import quote

from PIL import Image

import viewer as V

W, H = 64, 40


def make(d, ccds, panel="0A1B2C3D", passes=2, total=3, t0=1_800_000_000):
    for p in range(passes):
        for c in ccds:
            for s in range(total):
                f = os.path.join(d, f"P{panel}_CCD{c:02d}_S{s:04d}-{total:04d}_Q{p * 1000 + s:06d}_{W}x{H}_source.bin")
                f = f.replace("_Q", f"_Q{c:02d}")
                with open(f, "wb") as fh:
                    fh.write(bytes([c * 3 + s]) * (W * H - 1) + b"\xff")
                os.utime(f, (t0 + p * 30 + s, t0 + p * 30 + s))


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        make(self.d.name, [1, 6, 19, 32, 37])
        self.app = V.App("/nonexistent.json", self.d.name)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), V.BaseHTTPRequestHandler)
        self.port = self.srv.server_address[1]
        self.srv.RequestHandlerClass = V.handler(self.app, self.port)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.d.cleanup()

    def req(self, path, method="GET", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, headers=headers)
        r = c.getresponse()
        return r.status, r.read(), r.headers

    def test_layout_order(self):
        r = V.rows([{"ccd": c} for c in range(38, 0, -1)])
        self.assertEqual([x["module"] for x in r], ["M1", "M2", "M3", "C1", "M4", "M5", "M6", "M7"])
        self.assertEqual([i["name"] for i in r[0]["items"]], [f"M1_{n}" for n in range(1, 7)])
        self.assertEqual(len(r[3]["items"]), 1)

    def test_passes_thumbs_full(self):
        ps = json.loads(self.req("/api/passes")[1])["passes"]
        self.assertEqual([(p["cams"], p["files"], p["expected"]) for p in ps], [(5, 15, 15)] * 2)
        self.assertGreater(ps[0]["t"], ps[1]["t"])
        d = json.loads(self.req(f"/api/thumbs?slice=1&ids={quote(json.dumps(ps[0]['ids']))}")[1])
        self.assertEqual([[i["name"] for i in r["items"]] for r in d["rows"]], [["M1_1", "M1_6"], ["C1"], ["M6_1", "M6_6"]])
        im = Image.open(io.BytesIO(base64.b64decode(d["rows"][0]["items"][0]["png"])))
        self.assertEqual((im.size, im.getpixel((0, 0))), ((W, H), 6 * 3 + 1))
        st, body, hd = self.req(f"/api/full?src=0&id={ps[0]['ids']['0']}&slice=2&ccd=19&save=1")
        im = Image.open(io.BytesIO(body))
        self.assertEqual((st, im.size, im.getpixel((0, 0)), im.getpixel((W - 1, H - 1))), (200, (W, H), 59, 255))
        self.assertIn(".png", hd["Content-Disposition"])
        self.assertIn("CCD19_S0002", hd["X-Source-File"])

    def test_errors_are_shown(self):
        self.assertEqual(self.req("/api/full?src=0&id=bad&slice=0&ccd=1")[0], 400)
        self.assertEqual(self.req("/api/full?src=9&id=x&slice=0&ccd=1")[0], 400)
        self.app.use_ips()
        self.assertIn("還沒設定", json.loads(self.req("/api/passes")[1])["errors"][0])

    def test_one_ip_down_keeps_the_other(self):
        self.app.sources.append(V.IpSource({"label": "下 ip", "host": "127.0.0.1", "port": 1}))
        d = json.loads(self.req("/api/passes")[1])
        self.assertEqual((len(d["passes"]), len(d["errors"])), (2, 1))

    def test_only_this_page(self):
        self.assertEqual(self.req("/api/passes", Host="evil.example")[0], 403)
        self.assertEqual(self.req("/api/folder?path=/", "POST")[0], 403)
        self.assertEqual(self.req(f"/api/folder?path={quote(self.d.name)}", "POST", **{"X-Viewer": "1"})[0], 200)

    def test_png_folder(self):
        with tempfile.TemporaryDirectory() as d:
            make(d, [6, 19], passes=2)
            for n in sorted(os.listdir(d)):                # 原始檔 → 子資料夾裡的 PNG
                sub = os.path.join(d, n.split("_")[1])
                os.makedirs(sub, exist_ok=True)
                with open(os.path.join(d, n), "rb") as f:
                    Image.frombytes("L", (W, H), f.read()).save(os.path.join(sub, n.replace("_source.bin", ".png")))
                os.remove(os.path.join(d, n))
            self.app.use_folder(d)
            ps = self.app.passes()["passes"]
            self.assertEqual([(p["cams"], p["files"], p["expected"]) for p in ps], [(2, 6, 6)] * 2)
            r = self.app.thumbs(ps[0]["ids"], 2)
            self.assertEqual([i["name"] for x in r["rows"] for i in x["items"]], ["M1_1", "C1"])
            body, name = self.app.full(0, ps[0]["ids"]["0"], 2, 19)
            self.assertEqual((Image.open(io.BytesIO(body)).getpixel((0, 0)), name[-4:]), (59, ".png"))

    def test_merge_two_ips(self):
        p = lambda t, n: {"id": f"AAAAAAAA-{t}000000000", "panel": "AAAAAAAA", "time": "", "ccds": [0] * n, "files": n, "expected": n, "total": 1}
        m = V.merge([(0, [p(130, 27), p(100, 27)]), (1, [p(131, 10), p(101, 10)])])
        self.assertEqual([(x["cams"], sorted(x["ids"])) for x in m], [(37, ["0", "1"])] * 2)


if __name__ == "__main__":
    unittest.main()
