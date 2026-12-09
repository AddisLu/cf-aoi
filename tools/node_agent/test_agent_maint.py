#!/usr/bin/env python3
"""離線測試「備份還原 / 換版」（cfaoi_maint.py ＋ 代理 MAINT 來源限制 ＋ cfaoi-apply 寫回範圍）。不碰任何機台。

A. cfaoi_maint 在本行程內跑，代理 context 全部假的：systemctl show / restart、service_info、git、sudo cfaoi-apply
   都由 FakeCtx 模擬；部署的執行檔、編譯產物、~/cf-aoi/maint 全在暫存資料夾。執行檔內容含 b"CRASH" → 重啟後服務起不來。
   涵蓋：正常換版、重複換版、換回（Control 自動 / 手動 / 舊版無紀錄）、服務起不來自動換回、換到一半失敗、磁碟不足、
   編譯產物被改、跑貨中、sha 對不上、代理重啟後狀態遺失、兩個服務同一支執行檔、已是新版、repo 有修改、
   換版進行中又送 rollback（要等換版結束）、備份失敗不留半個檔、上傳分段 / sha 不符、還原預覽與寫回
   （只備份的 /etc 不給寫、staging 被改 → 一個檔都不寫、cfaoi-apply 失敗 → 家目錄不動、解包到一半 → 重新解）。
B. 真的啟動 cfaoi_agent.py：MAINT_ALLOW 不含本機時，put_* / restore_* / update_* / self_restart / delete_out 被拒，
   info / fetch / backup / update_status 照常（不被來源限制擋）。
C. scripts/deploy/cfaoi-apply write（有 Git Bash 才跑；install / mv / systemctl 等全換成只記錄的假指令）：
   systemd / polkit / sysctl 路徑略過，/etc/default/cfaoi-*、netplan、NM 才寫。

跑法（Windows 也可以）：python -I -X utf8 tools/node_agent/test_agent_maint.py    預期「全數通過」、exit 0
"""
import base64
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cfaoi_maint as M  # noqa: E402

FAIL = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


def expect_err(fn, *a, contains=""):
    try:
        fn(*a)
    except Exception as e:  # noqa: BLE001
        return contains in str(e), str(e)
    return False, "沒有丟例外"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def rd(p):
    with open(p, "rb") as f:
        return f.read()


def wr(p, b):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b)


# ── 假的代理 context ─────────────────────────────────────────────────────────
class FakeCtx:
    def __init__(self, root, units):
        self.ROLE, self.RELEASE = "ip", "V.Agent.test"
        self.REPO = os.path.join(root, "repo").replace(os.sep, "/")
        self.OUTPUT_DIR = root
        self.UNITS = {u: u for u in units}
        self.exe = {}                      # unit → 執行檔路徑
        self.calls = []
        self.restarts = []
        self.state = {}                    # unit → active（重啟後依執行檔內容決定）
        self.git = {"head": "a" * 40, "dirty": "", "ancestor": True, "changed": ["ip/src/main.cpp"]}
        self.apply_rc = 0
        self.apply_written = []
        self.restart_hook = None

    # 代理提供的介面
    def run(self, args, timeout=30):
        self.calls.append(list(args))
        if args[:2] == ["systemctl", "show"]:
            return 0, f"{{ path={self.exe[args[2]]} ; argv[]=/usr/bin/stdbuf -oL {self.exe[args[2]]} --production ; }}", ""
        if args[:3] == ["systemctl", "--no-ask-password", "restart"]:
            return self._restart(args[3])
        if args[0] == "git":
            return self._git(args[3:])
        if args[:2] == ["sudo", "-n"] and args[2] == M.APPLY:
            if args[3] == "write":
                for r, _, fs in os.walk(args[4]):
                    for f in fs:
                        self.apply_written.append("/" + os.path.relpath(os.path.join(r, f), args[4]).replace(os.sep, "/"))
                return self.apply_rc, "✓ 寫回", ("✗ 模擬失敗" if self.apply_rc else "")
            if args[3] == "check":
                return 0, "ok", ""
            return 4, "", ""
        if args[:3] == ["sudo", "-n", "-l"]:
            return 0, "", ""
        if args[0] == "diff":
            return 1, "--- a\n+++ b\n-old\n+new\n", ""
        return 127, "", f"找不到指令：{args[0]}"

    def user_systemctl(self, *args, timeout=60):
        self.calls.append(["systemctl", "--user", *args])
        return 0, "", ""

    def unit_is_user(self, _u):
        return False

    def service_info(self, u):
        return {"active": self.state.get(u, "active"), "enabled": "enabled"}

    def _restart(self, u):
        self.restarts.append(u)
        if self.restart_hook:
            self.restart_hook(u)
        self.state[u] = "failed" if b"CRASH" in rd(self.exe[u]) else "active"
        return 0, "", ""

    def _git(self, a):
        g = self.git
        if a[:2] == ["rev-parse", "HEAD"]:
            return 0, g["head"] + "\n", ""
        if a[:1] == ["status"]:
            return 0, g["dirty"], ""
        if a[:2] == ["merge-base", "--is-ancestor"]:
            return (0 if g["ancestor"] else 1), "", ""
        if a[:2] == ["diff", "--name-only"]:
            return 0, "\n".join(g["changed"]), ""
        if a[:1] == ["merge"]:
            g["head"] = a[-1]
            return 0, "", ""
        if a[:1] == ["reset"]:
            g["head"] = a[-1]
            return 0, "", ""
        return 1, "", "unknown git"


ROOT = tempfile.mkdtemp(prefix="agent_maint_test_")
HOME = os.path.join(ROOT, "home")
DEPLOY = os.path.join(ROOT, "deploy")
BUILD = os.path.join(ROOT, "build")
NEW = "b" * 40
OLD_BIN, NEW_BIN, OLD_LIB, NEW_LIB = b"V.IP.2026.12.01 old-ip", b"V.IP.2026.12.09 new-ip", b"oldlib", b"newlib"


def fresh(units=("cfaoi-ip-production",), shared_exe=False):
    """每個情境重建：暫存目錄、部署舊版、編譯好新版、_JOB = built。"""
    shutil.rmtree(ROOT, ignore_errors=True)
    os.makedirs(HOME)
    M.HOME = HOME
    M.MAINT = os.path.join(HOME, "cf-aoi", "maint")
    M.OUT_DIR, M.UP_DIR = os.path.join(M.MAINT, "out"), os.path.join(M.MAINT, "uploads")
    M.STAGE_DIR, M.REL_DIR = os.path.join(M.MAINT, "staging"), os.path.join(M.MAINT, "releases")
    M.STATUS_DIR = os.path.join(ROOT, "shm")
    M.APPLY = os.path.join(ROOT, "sbin", "cfaoi-apply")
    wr(M.APPLY, b"#!/bin/sh\n")
    M.RESTART_CHECK_S = (0, 0)
    ctx = FakeCtx(ROOT, units)
    M.init(ctx)
    os.makedirs(ctx.REPO, exist_ok=True)
    for i, u in enumerate(units):
        exe = os.path.join(DEPLOY, "cfaoi_ip" if (shared_exe or i == 0) else f"cfaoi_ip{i}")
        ctx.exe[u] = exe
        if not os.path.exists(exe):
            wr(exe, OLD_BIN)
    wr(os.path.join(DEPLOY, "libcfaoi_core.so"), OLD_LIB)
    arts = {}
    for name, data in (("cfaoi_ip", NEW_BIN), ("libcfaoi_core.so", NEW_LIB)):
        p = os.path.join(BUILD, name)
        wr(p, data)
        arts[name] = {"path": p, "sha256": sha(data)}
    M._JOB.update(state="built", sha=NEW, artifacts=arts, log=[], error="")
    return ctx


EXE = lambda: os.path.join(DEPLOY, "cfaoi_ip")          # noqa: E731
LIB = lambda: os.path.join(DEPLOY, "libcfaoi_core.so")  # noqa: E731

# ════════════════════════════════════════════════════════════════════════════
print("A1. 正常換版")
ctx = fresh()
ctx.git["changed"] = ["ip/src/a.cpp", "tools/node_agent/cfaoi_agent.py"]
r = M.cmd_maint({"action": "update_switch", "sha": NEW})
check("ok、執行檔與 .so 都換成新版", r["ok"] and rd(EXE()) == NEW_BIN and rd(LIB()) == NEW_LIB, r)
check(".prev 是舊版", rd(EXE() + ".prev") == OLD_BIN and rd(LIB() + ".prev") == OLD_LIB)
check("重啟一次", ctx.restarts == ["cfaoi-ip-production"], ctx.restarts)
merge_i = next((i for i, c in enumerate(ctx.calls) if c[:1] == ["git"] and "merge" in c), -1)
restart_i = next((i for i, c in enumerate(ctx.calls) if "restart" in c), -1)
check("原始碼 fast-forward 在重啟確認之後", 0 <= restart_i < merge_i and ctx.git["head"] == NEW, (restart_i, merge_i))
check("代理有改 → agent_changed", r["agent_changed"] is True)
rec = json.load(open(os.path.join(M.MAINT, "last_switch.json"), encoding="utf-8"))
check("last_switch.json：switched、檔案清單、換版前 HEAD", rec["state"] == "switched" and set(rec["files"]) == {EXE(), LIB()}
      and rec["head_before"] == "a" * 40 and rec["src_ff"], rec)
check("沒有殘留 .cfaoi-new", not [f for f in os.listdir(DEPLOY) if f.endswith(".cfaoi-new")])
check("info 帶 last_switch", M.cmd_maint({"action": "info"})["last_switch"]["sha"] == NEW)

print("A2. 重複按換版（Control 連按兩次 / 重送）")
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="已經換上")
check("第二次被拒", ok, msg)
check(".prev 仍是舊版（沒被蓋成新版）", rd(EXE() + ".prev") == OLD_BIN)

print("A3. 換回（Control 自動退版帶 sha）")
r = M.cmd_maint({"action": "update_rollback", "sha": NEW, "force_idle": True})
check("執行檔 / .so 換回舊版", rd(EXE()) == OLD_BIN and rd(LIB()) == OLD_LIB, r)
check("原始碼退回換版前（reset --keep）", ctx.git["head"] == "a" * 40 and any("reset" in c for c in ctx.calls))
check("代理檔有退 → agent_changed（Control 要重啟代理）", r["agent_changed"] is True)
check("紀錄 rolled_back", json.load(open(os.path.join(M.MAINT, "last_switch.json"), encoding="utf-8"))["state"] == "rolled_back")
r = M.cmd_maint({"action": "update_rollback", "sha": NEW})
check("再送一次帶 sha 的換回 → 什麼都不做", r.get("nothing") and rd(EXE()) == OLD_BIN, r)
ok, msg = expect_err(M.cmd_maint, {"action": "update_rollback"}, contains="已經換回過")
check("手動換回（已換回過）→ 清楚拒絕", ok, msg)
check("退版後可再換一次（_JOB 回到 built）", M._JOB["state"] == "built")

print("A4. 新版服務起不來 → 代理自己換回（Control 斷線 / 中途關掉也不會留在壞版）")
ctx = fresh()
wr(os.path.join(BUILD, "cfaoi_ip"), NEW_BIN + b" CRASH")
M._JOB["artifacts"]["cfaoi_ip"]["sha256"] = sha(NEW_BIN + b" CRASH")
r = M.cmd_maint({"action": "update_switch", "sha": NEW})
check("ok=false、auto_rolled_back", r["ok"] is False and r.get("auto_rolled_back"), r)
check("執行檔 / .so 已是舊版", rd(EXE()) == OLD_BIN and rd(LIB()) == OLD_LIB)
check("重啟兩次（新版一次、舊版一次）且舊版起來", len(ctx.restarts) == 2 and ctx.state["cfaoi-ip-production"] == "active")
check("原始碼沒動", ctx.git["head"] == "a" * 40 and not any("merge" in c for c in ctx.calls))
r = M.cmd_maint({"action": "update_rollback", "sha": NEW})
check("Control 再送自動退版 → 什麼都不做", r.get("nothing") and len(ctx.restarts) == 2, r)

print("A5. 換到一半失敗（第二個檔寫不進去）")
ctx = fresh()
orig_copy = M._copy_atomic
cnt = {"n": 0}


def flaky(src, dst, mode=None):
    if mode == 0o755 and src.startswith(BUILD):
        cnt["n"] += 1
        if cnt["n"] == 2:
            raise OSError(28, "No space left on device")
    return orig_copy(src, dst, mode)


M._copy_atomic = flaky
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="已換回")
M._copy_atomic = orig_copy
check("回錯誤（已換回）", ok, msg)
check("兩個檔都是舊版、沒重啟", rd(EXE()) == OLD_BIN and rd(LIB()) == OLD_LIB and ctx.restarts == [], ctx.restarts)
check("紀錄 rolled_back、_JOB 仍 built（可重試）", json.load(open(os.path.join(M.MAINT, "last_switch.json"), encoding="utf-8"))["state"] == "rolled_back"
      and M._JOB["state"] == "built")

print("A6. 磁碟不足 → 一個檔都不動")
ctx = fresh()
M._free_bytes, orig_free = (lambda _p: 1024), M._free_bytes
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="磁碟空間不夠")
M._free_bytes = orig_free
check("拒絕", ok, msg)
check("沒有 .prev、執行檔不變、沒重啟", not os.path.exists(EXE() + ".prev") and rd(EXE()) == OLD_BIN and not ctx.restarts)

print("A7. 編譯產物被改 / 不見")
ctx = fresh()
wr(os.path.join(BUILD, "cfaoi_ip"), b"tampered")
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="被改過")
check("sha 不符 → 拒絕、不動", ok and rd(EXE()) == OLD_BIN, msg)

print("A8. 跑貨中")
ctx = fresh()
wr(os.path.join(M.STATUS_DIR, "grab_status.json"), json.dumps({"state": "GRABBING", "ts_ms": time.time() * 1000}).encode())
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="跑貨中")
check("換版被拒", ok and rd(EXE()) == OLD_BIN, msg)
ok, msg = expect_err(M.cmd_maint, {"action": "update_rollback"}, contains="跑貨中")
check("手動換回也被拒（以前沒擋）", ok, msg)
r = M.cmd_maint({"action": "update_rollback", "sha": NEW})
check("自動退版（帶 sha）不被擋（這版沒換上 → 不動）", r.get("nothing"), r)
os.remove(os.path.join(M.STATUS_DIR, "grab_status.json"))

print("A9. sha 對不上 / 代理重啟過（_JOB 遺失）/ 沒部署")
ctx = fresh()
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": "c" * 40}, contains="重新「上傳並編譯」")
check("Control 要換的 sha ≠ 代理編好的 → 拒絕", ok, msg)
M._JOB.update(state="idle")
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="還沒編譯好")
check("代理重啟後（idle）→ 拒絕並說要重新編譯", ok, msg)
ctx = fresh()
ctx.exe["cfaoi-ip-production"] = os.path.join(DEPLOY, "not_there")
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="找不到部署中的執行檔")
check("讀不到部署 → 拒絕（以前回 ok=true 卻什麼都沒換）", ok, msg)

print("A10. 兩個服務用同一支執行檔")
ctx = fresh(units=("cfaoi-ip-production", "cfaoi-ip-manual"), shared_exe=True)
r = M.cmd_maint({"action": "update_switch", "sha": NEW})
check("只換一次、.prev 是舊版", r["ok"] and rd(EXE() + ".prev") == OLD_BIN and rd(EXE()) == NEW_BIN, r)
r = M.cmd_maint({"action": "update_rollback", "sha": NEW})
check("換回得了舊版", rd(EXE()) == OLD_BIN, r)

print("A11. 已是新版 / repo 有修改 / 舊版代理沒紀錄")
ctx = fresh()
wr(EXE(), NEW_BIN)
wr(LIB(), NEW_LIB)
r = M.cmd_maint({"action": "update_switch", "sha": NEW})
check("已是新版 → ok、nothing、不重啟、不寫 .prev", r.get("nothing") and not ctx.restarts and not os.path.exists(EXE() + ".prev"), r)
ctx = fresh()
ctx.git["dirty"] = " M ip/config/x.ini\n"
r = M.cmd_maint({"action": "update_switch", "sha": NEW})
check("repo 有修改 → 只換執行檔、原始碼不動", r["ok"] and ctx.git["head"] == "a" * 40 and any("未提交" in l for l in r["log"]), r["log"])
r = M.cmd_maint({"action": "update_rollback", "sha": NEW})
check("換回不 reset 原始碼", not any("reset" in c for c in ctx.calls) and rd(EXE()) == OLD_BIN)
ctx = fresh()
wr(EXE() + ".prev", b"older")
r = M.cmd_maint({"action": "update_rollback"})
check("沒有紀錄（舊版代理換的）→ 手動換回照舊用 .prev", rd(EXE()) == b"older", r)
ctx = fresh()
wr(EXE() + ".prev", b"older")
r = M.cmd_maint({"action": "update_rollback", "sha": NEW})
check("沒有紀錄時自動退版（帶 sha）不會誤退到更舊的 .prev", r.get("nothing") and rd(EXE()) == OLD_BIN, r)

print("A12. 換版還在跑（重啟卡住）時 Control 逾時、送 rollback → 等換版結束才換回")
ctx = fresh()
gate, entered = threading.Event(), threading.Event()


def slow(_u):
    if not entered.is_set():
        entered.set()
        gate.wait(10)


ctx.restart_hook = slow
res = {}
t1 = threading.Thread(target=lambda: res.setdefault("sw", M.cmd_maint({"action": "update_switch", "sha": NEW})))
t1.start()
entered.wait(5)
ok, msg = expect_err(M.cmd_maint, {"action": "update_switch", "sha": NEW}, contains="進行中")
check("換版進行中再按一次 → 拒絕", ok, msg)
ok, msg = expect_err(M.cmd_maint, {"action": "update_build", "sha": NEW}, contains="")
check("換版進行中 → 不能重新編譯", ok and ("換版" in msg or "版本" in msg), msg)
t2 = threading.Thread(target=lambda: res.setdefault("rb", M.cmd_maint({"action": "update_rollback", "sha": NEW, "force_idle": True})))
t2.start()
time.sleep(0.3)
check("rollback 在等（還沒換回）", t2.is_alive() and rd(EXE()) == NEW_BIN)
gate.set()
t1.join(10)
t2.join(10)
check("換版完成後 rollback 才換回舊版", res.get("sw", {}).get("ok") and rd(EXE()) == OLD_BIN and not res["rb"].get("nothing"), res)

print("A13. 備份：失敗不留半個檔")
ctx = fresh()
r = M.cmd_maint({"action": "backup", "include_binaries": True})
tgz = os.path.join(M.OUT_DIR, r["id"] + ".tgz")
check("備份產出 .tgz、sha 正確、沒有 .part", os.path.isfile(tgz) and sha(rd(tgz)) == r["sha256"]
      and not [f for f in os.listdir(M.OUT_DIR) if f.endswith(".part")], os.listdir(M.OUT_DIR))
with tarfile.open(tgz) as t:
    names = t.getnames()
check("含 MANIFEST 與執行檔", "MANIFEST.json" in names and any(n.startswith("binaries") and n.endswith("cfaoi_ip") for n in names), names)
f = M.cmd_maint({"action": "fetch", "id": r["id"], "offset": 0, "length": 10})
check("fetch 分段", len(base64.b64decode(f["base64"])) == 10 and f["size"] == r["size"] and not f["eof"])
orig_it = M._info_texts
M._info_texts = lambda: (_ for _ in ()).throw(OSError(28, "No space left on device"))
time.sleep(1.1)                                   # 備份 id 以秒為單位
n_before = len(os.listdir(M.OUT_DIR))
ok, msg = expect_err(M.cmd_maint, {"action": "backup"}, contains="No space")
M._info_texts = orig_it
check("磁碟滿 → 錯誤、out/ 沒有多出半個檔", ok and len(os.listdir(M.OUT_DIR)) == n_before, os.listdir(M.OUT_DIR))

print("A14. 上傳")


def upload(data, kind="backup", bad_sha=False, skip_last=False):
    u = M.cmd_maint({"action": "put_begin", "size": len(data), "sha256": ("0" * 64 if bad_sha else sha(data)), "kind": kind})["upload_id"]
    half = len(data) // 2
    M.cmd_maint({"action": "put_chunk", "upload_id": u, "offset": 0, "base64": base64.b64encode(data[:half]).decode()})
    if not skip_last:
        M.cmd_maint({"action": "put_chunk", "upload_id": u, "offset": half, "base64": base64.b64encode(data[half:]).decode()})
    return u


ok, msg = expect_err(upload, b"x" * 100, "backup", False, True)
uid = M.cmd_maint({"action": "put_begin", "size": 10, "sha256": sha(b"0123456789"), "kind": "backup"})["upload_id"]
ok, msg = expect_err(M.cmd_maint, {"action": "put_chunk", "upload_id": uid, "offset": 5, "base64": base64.b64encode(b"abc").decode()},
                     contains="分段位置不對")
check("分段位置錯 → 拒絕", ok, msg)
ok, msg = expect_err(M.cmd_maint, {"action": "put_end", "upload_id": uid}, contains="還沒收完")
check("沒收完就 put_end → 拒絕", ok, msg)
u2 = upload(b"y" * 100, bad_sha=True)
ok, msg = expect_err(M.cmd_maint, {"action": "put_end", "upload_id": u2}, contains="sha256 不符")
check("sha 不符 → 拒絕且刪檔", ok and not os.path.exists(M._UPLOADS[u2]["path"]), msg)
ok, msg = expect_err(M.cmd_maint, {"action": "restore_preview", "upload_id": u2}, contains="上傳未完成")
check("沒驗過的上傳不能拿去還原", ok, msg)

print("A15. 還原預覽與寫回")


def make_backup(files, deployed=None, bins=None):
    """files: {live 路徑: bytes}；回 tgz bytes。"""
    man = {"host": socket.gethostname(), "time": "t", "note": "", "repo": "/home/old/cf-aoi", "home": "/home/old", "deployed": deployed or {}, "files": []}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p, data in files.items():
            ti = tarfile.TarInfo("files" + p)
            ti.size, ti.mode = len(data), 0o644
            tar.addfile(ti, io.BytesIO(data))
            man["files"].append({"path": p, "size": len(data), "mode": "0o644", "sha256": sha(data), "kind": "root" if p.startswith("/etc") else "user"})
        for p, data in (bins or {}).items():
            ti = tarfile.TarInfo("binaries" + p)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
        md = json.dumps(man).encode()
        ti = tarfile.TarInfo("MANIFEST.json")
        ti.size = len(md)
        tar.addfile(ti, io.BytesIO(md))
    return buf.getvalue()


def put_done(data):
    u = upload(data)
    M.cmd_maint({"action": "put_end", "upload_id": u})
    return u


ctx = fresh()
user_cfg = ctx.REPO + "/ip/config/a.ini"        # 本機（Windows 測試時是 C:/...）
REMOTE_CFG = "/home/old/cf-aoi/ip/config/a.ini"                          # 備份包裡（舊機台）的路徑 → 還原時換成本機 REPO
wr(user_cfg, b"old ini")
pkg = make_backup({REMOTE_CFG: b"new ini", "/etc/default/cfaoi-ip": b"X=1\n", "/etc/systemd/system/cfaoi-ip.service": b"[Service]\n",
                   "/etc/sysctl.d/90-cfaoi.conf": b"kernel.core_pattern=|/tmp/x\n", "/etc/sudoers.d/evil": b"ALL\n"})
uid = put_done(pkg)
pv = M.cmd_maint({"action": "restore_preview", "upload_id": uid})
st = {r["path"]: r["state"] for r in pv["files"]}
check("家目錄設定 → diff", st.get(user_cfg) == "diff", st)
check("/etc/default/cfaoi-* → new（可寫回）", st.get("/etc/default/cfaoi-ip") == "new", st)
check("systemd unit / sysctl → backup_only（不給勾）", st.get("/etc/systemd/system/cfaoi-ip.service") == "backup_only"
      and st.get("/etc/sysctl.d/90-cfaoi.conf") == "backup_only", st)
check("sudoers → not_allowed", st.get("/etc/sudoers.d/evil") == "not_allowed", st)

r = M.cmd_maint({"action": "restore_apply", "upload_id": uid, "restart": True,
                 "files": [user_cfg, "/etc/default/cfaoi-ip", "/etc/systemd/system/cfaoi-ip.service", "/etc/sysctl.d/90-cfaoi.conf"]})
check("寫回：家目錄檔更新", rd(user_cfg) == b"new ini", r)
check("cfaoi-apply 只收到 /etc/default（systemd / sysctl 被代理先擋掉）", ctx.apply_written == ["/etc/default/cfaoi-ip"], ctx.apply_written)
check("log 說明只備份的檔", sum("只備份" in l for l in r["log"]) == 2, r["log"])
check("有 pre-restore 備份、重啟、ok", r["pre_restore"] and r["restarted"] and r["ok"], r)

ctx = fresh()
wr(user_cfg, b"old ini")
uid = put_done(make_backup({REMOTE_CFG: b"new ini", "/etc/netplan/01-cfaoi.yaml": b"network: {}\n"}))
M.cmd_maint({"action": "restore_preview", "upload_id": uid})
staged = os.path.join(M.STAGE_DIR, uid, "files" + REMOTE_CFG)
wr(staged, b"truncated")
n_out = len(os.listdir(M.OUT_DIR))
ok, msg = expect_err(M.cmd_maint, {"action": "restore_apply", "upload_id": uid, "files": [user_cfg, "/etc/netplan/01-cfaoi.yaml"]},
                     contains="不完整")
check("staging 檔被改 / 不完整 → 拒絕", ok, msg)
check("一個檔都沒寫、cfaoi-apply 沒被叫、沒做 pre-restore", rd(user_cfg) == b"old ini" and not ctx.apply_written
      and len(os.listdir(M.OUT_DIR)) == n_out)

ctx = fresh()
wr(user_cfg, b"old ini")
uid = put_done(make_backup({REMOTE_CFG: b"new ini", "/etc/netplan/01-cfaoi.yaml": b"network: {}\n"}))
ctx.apply_rc = 5
ok, msg = expect_err(M.cmd_maint, {"action": "restore_apply", "upload_id": uid, "files": [user_cfg, "/etc/netplan/01-cfaoi.yaml"]},
                     contains="cfaoi-apply 寫回失敗")
check("cfaoi-apply 失敗 → 錯誤、家目錄的檔沒動（不留半套）", ok and rd(user_cfg) == b"old ini", msg)

ctx = fresh()
wr(user_cfg, b"old ini")
uid = put_done(make_backup({REMOTE_CFG: b"new ini"}))
os.makedirs(os.path.join(M.STAGE_DIR, uid, "files"))      # 上次解到一半（沒有 MANIFEST）
pv = M.cmd_maint({"action": "restore_preview", "upload_id": uid})
check("解包到一半的 staging → 重新解", {r["path"]: r["state"] for r in pv["files"]}.get(user_cfg) == "diff", pv["files"])

ctx = fresh()
uid = put_done(make_backup({}, deployed={"cfaoi-ip-production": {"path": "/opt/cfaoi/cfaoi_ip", "sha256": sha(OLD_BIN), "version": "v"}},
                           bins={"/opt/cfaoi/cfaoi_ip": OLD_BIN}))
wr(EXE(), NEW_BIN)
M.cmd_maint({"action": "restore_preview", "upload_id": uid})
wr(os.path.join(M.STAGE_DIR, uid, "binaries", "opt", "cfaoi", "cfaoi_ip"), b"half")
ok, msg = expect_err(M.cmd_maint, {"action": "restore_apply", "upload_id": uid, "binaries": True, "files": []}, contains="不完整")
check("備份包內執行檔不完整 → 拒絕、執行檔不動", ok and rd(EXE()) == NEW_BIN, msg)

ctx = fresh()
wr(user_cfg, b"old ini")
uid = put_done(make_backup({REMOTE_CFG: b"new ini"}))
wr(EXE(), OLD_BIN + b" CRASH")
r = M.cmd_maint({"action": "restore_apply", "upload_id": uid, "files": [user_cfg]})
check("還原後服務起不來 → ok=false、log 指出 pre-restore", r["ok"] is False and any("沒起來" in l and r["pre_restore"] in l for l in r["log"]), r)


# ════════════════════════════════════════════════════════════════════════════
print("B. 代理 MAINT 來源限制（MAINT_ALLOW 不含本機）")


def start_agent(maint_allow):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    home = os.path.join(ROOT, "agent_home")
    os.makedirs(home, exist_ok=True)
    env = dict(os.environ, ROLE="ip", PORT=str(port), OUTPUT_DIR=ROOT, REPO=os.path.join(ROOT, "repo"), ALLOW="127.0.0.0/8",
               MAINT_ALLOW=maint_allow, HOME=home, USERPROFILE=home, CFAOI_STATUS_DIR=os.path.join(ROOT, "shm"),
               PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "cfaoi_agent.py")], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return p, port


def call(port, cmd, params=None, raw=None):
    with socket.create_connection(("127.0.0.1", port), timeout=120) as c:
        c.sendall(raw or (json.dumps({"cmd": cmd, "seq": 7, "params": params or {}}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


ctx = fresh()
p, port = start_agent("192.168.10.1/32")
try:
    for act, extra in (("put_begin", {"size": 3, "sha256": "0" * 64, "kind": "backup"}), ("put_chunk", {"upload_id": "x"}),
                       ("put_end", {"upload_id": "x"}), ("restore_preview", {"upload_id": "x"}), ("restore_apply", {"upload_id": "x"}),
                       ("update_stage", {"upload_id": "x"}), ("update_build", {"sha": NEW}), ("update_switch", {}),
                       ("update_rollback", {}), ("self_restart", {}), ("delete_out", {"id": "x"})):
        r = call(port, "MAINT", dict(extra, action=act))
        check(f"{act} 非 Control 來源 → 拒絕", r["status"] == "ERR" and "MAINT_ALLOW" in r.get("error", ""), r)
    big = {"cmd": "MAINT", "seq": 1, "params": {"action": "put_chunk", "upload_id": "x", "offset": 0,
                                                "base64": base64.b64encode(b"z" * 200_000).decode()}}
    r = call(port, None, raw=(json.dumps(big) + "\n").encode())
    check("超過 64 KB 的 put_chunk 也被來源限制擋", r["status"] == "ERR" and "MAINT_ALLOW" in r.get("error", ""), r)
    for act, extra in (("info", {}), ("update_status", {}), ("fetch", {"id": "nope"}), ("backup", {"include_binaries": False})):
        r = call(port, "MAINT", dict(extra, action=act))
        check(f"{act} 照常（不被來源限制擋）", "MAINT_ALLOW" not in r.get("error", "") and
              (r["status"] == "OK" or act == "fetch"), r)
    r = call(port, "MAINT", {"action": "fetch", "id": "nope"})
    check("fetch 回的是「找不到這份備份」而不是來源拒絕", "找不到" in r.get("error", ""), r)
finally:
    p.terminate()
    p.wait()
p, port = start_agent("127.0.0.0/8")
try:
    r = call(port, "MAINT", {"action": "put_begin", "size": 3, "sha256": sha(b"abc"), "kind": "backup"})
    check("MAINT_ALLOW 含本機 → put_begin 可以", r["status"] == "OK" and r["data"]["upload_id"], r)
finally:
    p.terminate()
    p.wait()


# ════════════════════════════════════════════════════════════════════════════
print("C. cfaoi-apply write 範圍（Git Bash，假 install / mv / systemctl）")
BASH = next((b for b in (r"C:\Program Files\Git\bin\bash.exe", "/bin/bash", "/usr/bin/bash") if os.path.isfile(b)), "")
APPLY_SRC = os.path.join(HERE, "..", "..", "scripts", "deploy", "cfaoi-apply")
if not BASH:
    print("  （沒有 bash，略過 C）")
else:
    work = os.path.join(ROOT, "capply")
    fake = os.path.join(work, "fakebin")
    os.makedirs(fake)
    logf = os.path.join(work, "calls.log")
    driver = os.path.join(work, "driver.sh")
    with open(driver, "w", newline="\n", encoding="utf-8") as f:
        f.write(r'''set -eu
W="$(cd "$1" && pwd)"; SRC="$2"
H="$W/home"; ST="$H/cf-aoi/maint/staging/u1/_root"
mkdir -p "$ST/etc/default" "$ST/etc/netplan" "$ST/etc/NetworkManager/system-connections" \
         "$ST/etc/systemd/system" "$ST/etc/polkit-1/rules.d" "$ST/etc/sysctl.d"
for f in etc/default/cfaoi-ip etc/netplan/01-cfaoi.yaml etc/NetworkManager/system-connections/ctl.nmconnection \
         etc/systemd/system/cfaoi-ip-production.service etc/polkit-1/rules.d/50-cfaoi.rules etc/sysctl.d/90-cfaoi.conf; do
  echo x > "$ST/$f"; done
FB="$W/fakebin"; LOG="$W/calls.log"
for c in install mv cp mkdir systemctl netplan sysctl nmcli; do
  printf '#!/bin/sh\necho "%s $*" >> "%s"\nexit 0\n' "$c" "$LOG" > "$FB/$c"; chmod +x "$FB/$c"; done
printf '#!/bin/sh\necho "tester:x:1000:1000::%s:/bin/sh"\n' "$H" > "$FB/getent"; chmod +x "$FB/getent"
printf '#!/bin/sh\necho tester\n' > "$FB/stat"; chmod +x "$FB/stat"
PATH="$FB:/usr/bin:/bin" SUDO_USER=tester bash "$SRC" write "$ST"
''')
    pr = subprocess.run([BASH, driver, work.replace("\\", "/"), os.path.abspath(APPLY_SRC).replace("\\", "/")],
                        capture_output=True, timeout=60)
    out = pr.stdout.decode("utf-8", "replace")
    calls = open(logf, encoding="utf-8").read() if os.path.exists(logf) else ""
    written = [l.split()[-1] for l in calls.splitlines() if l.startswith("mv ")]
    check("exit 0", pr.returncode == 0, out + pr.stderr.decode("utf-8", "replace"))
    check("寫回 /etc/default/cfaoi-*、netplan、NM", sorted(written) == sorted(
        ["/etc/default/cfaoi-ip", "/etc/netplan/01-cfaoi.yaml", "/etc/NetworkManager/system-connections/ctl.nmconnection"]), written)
    for pth in ("/etc/systemd/system/cfaoi-ip-production.service", "/etc/polkit-1/rules.d/50-cfaoi.rules", "/etc/sysctl.d/90-cfaoi.conf"):
        check(f"略過 {pth}", f"略過（只能備份、不能遠端寫回，請在現場用 sudo 處理）：{pth}" in out and pth not in written, out)
    check("netplan 只 generate、不 apply", "netplan generate" in calls and "netplan apply" not in calls, calls)
    check("沒有 sysctl --system（sysctl 檔沒寫）", "sysctl --system" not in calls, calls)
    pr2 = subprocess.run([BASH, os.path.abspath(APPLY_SRC).replace("\\", "/"), "write", "/tmp"], capture_output=True, timeout=30,
                         env=dict(os.environ, SUDO_USER=""))
    check("沒經 sudo（SUDO_USER 空）→ 拒絕", pr2.returncode != 0)

shutil.rmtree(ROOT, ignore_errors=True)
print("全數通過" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}")
sys.exit(1 if FAIL else 0)
