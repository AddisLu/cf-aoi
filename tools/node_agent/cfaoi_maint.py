"""cfaoi_maint — 節點代理的「備份還原 / 換版」命令（MAINT；Control「系統設定 → 備份還原」分頁用）。

2026-12-09 Addis：備份、還原、換版、映像、換新機全部集中在 Control 操作，**一律手動、不排程**（機台都在 run 貨）。
Control 只經代理 8300 做事，不用 ssh、不用到各台終端機。

動作（MAINT {"action": ...}）：
  info                 本機狀態：角色、版本、部署的執行檔與雜湊、是否跑貨中、權限是否裝好、暫存區、可用空間
  backup               收集設定（含 root 檔、netplan）＋（選擇）部署中的執行檔 → tgz，回 id / 大小 / sha256 / 檔案清單
  fetch                Control 分段取回檔案（id, offset, length ≤ 4 MB）→ base64
  put_begin/put_chunk/put_end   Control 分段上傳（還原包、換版包）；put_end 驗 sha256
  restore_preview      上傳的備份包 → 解到暫存區 → 逐檔比對目前的狀態（不需 root）
  restore_apply        寫回選定的檔：家目錄的直接寫；/etc 的經 root 小程式 cfaoi-apply（白名單）；先做 pre-restore 備份
  update_stage         上傳的 git bundle → 驗證 → fetch 到 refs/cfaoi/incoming（不動工作樹）→ 回新版本、改了什麼
  update_build         背景：在 ~/cf-aoi/maint/releases/<sha> 開 worktree、沿用目前 build 的 cmake 設定、編譯（不影響執行中的程式）
  update_status        編譯進度 / 結果 / log 尾
  update_switch        跑貨中拒絕 → 現行執行檔留 .prev → 原子換上新的 → （工作樹乾淨就 fast-forward 原始碼）→ 重啟 → 驗證
  update_rollback      換回 .prev → 重啟
  self_restart         1.5 秒後重啟代理（換版改了代理本身時）

安全：
  - 跑貨中（Grab 狀態 ARMED / GRABBING）一律拒絕 backup 以外的寫入動作；Control 端另外再擋一次。
  - 上傳只寫進 ~/cf-aoi/maint/uploads，檔名由代理產生；上限 4 GB；put_end 必驗 sha256。
  - 還原只寫「備份包 MANIFEST 列的、且在白名單內」的路徑；/etc 由 root 小程式再檢查一次白名單。
  - root 小程式 /usr/local/sbin/cfaoi-apply 與 sudoers 由 scripts/deploy/install_maint.sh 安裝（每台一次 sudo）。
只用標準函式庫。
"""
import base64
import fnmatch
import glob
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tarfile
import threading
import time

C = None                     # 代理注入的 context（run、ROLE、REPO、OUTPUT_DIR、UNITS、unit_is_user、user_systemctl、release）
HOME = os.path.expanduser("~")
MAINT = os.path.join(HOME, "cf-aoi", "maint")
OUT_DIR = os.path.join(MAINT, "out")             # backup 產出（Control fetch 完就可刪）
UP_DIR = os.path.join(MAINT, "uploads")          # Control 上傳
STAGE_DIR = os.path.join(MAINT, "staging")       # 還原暫存（cfaoi-apply 只接受這底下）
REL_DIR = os.path.join(MAINT, "releases")        # 換版編譯 worktree
APPLY = "/usr/local/sbin/cfaoi-apply"
CHUNK_MAX = 4 * 1024 * 1024
UPLOAD_MAX = 4 * 1024 ** 3
KEEP_OUT = 6                                     # out/ 最多留幾份（舊的自動刪）
FILE_CAP = 64 * 1024 * 1024                      # 單檔上限（recipes 底下的大圖不收）
STATUS_DIR = os.environ.get("CFAOI_STATUS_DIR", "/dev/shm/cfaoi")

# 還原可寫回的路徑（家目錄的 ~ 在比對時展開；/etc 的另外由 cfaoi-apply 再檢查一次）
RESTORE_ALLOW = [
    "/etc/default/cfaoi-*", "/etc/systemd/system/cfaoi-*", "/etc/sysctl.d/*cfaoi*",
    "/etc/netplan/*.yaml", "/etc/polkit-1/rules.d/50-cfaoi.rules", "/etc/NetworkManager/system-connections/*",
    "~/.config/systemd/user/cfaoi-*", "~/.config/cfaoi-agent.env", "~/cf-aoi/node.env",
    "{REPO}/grab/cam_config.json", "{REPO}/grab/cam_map.json", "{REPO}/ip/config/*.ini", "{REPO}/recipes/*",
]
ROOT_PREFIXES = ("/etc/",)

_LOCK = threading.Lock()
_UPLOADS = {}                # id → {path, size, sha256, name, kind, got}
_JOB = {"state": "idle", "sha": "", "log": [], "started": 0.0, "ended": 0.0, "error": "", "artifacts": {}}


def init(ctx):
    global C
    C = ctx
    for d in (OUT_DIR, UP_DIR, STAGE_DIR, REL_DIR):
        os.makedirs(d, mode=0o700, exist_ok=True)


# ── 共用 ─────────────────────────────────────────────────────────────────────
def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _expand(pat):
    return os.path.expanduser(pat.replace("{REPO}", C.REPO))


def _allowed(path):
    path = os.path.normpath(path)
    if ".." in path.split(os.sep):
        return False
    for pat in RESTORE_ALLOW:
        p = _expand(pat)
        if fnmatch.fnmatch(path, p) or (p.endswith("/*") and path.startswith(p[:-1])):
            return True
    return False


def busy():
    """跑貨中？Grab：狀態檔 state ARMED / GRABBING（且 5 秒內有更新）。IP：狀態檔 RECEIVING（有的話）。"""
    for name, states in (("grab_status.json", ("ARMED", "GRABBING")), ("ip_status.json", ("RECEIVING",))):
        try:
            with open(os.path.join(STATUS_DIR, name), encoding="utf-8") as f:
                st = json.load(f)
            if time.time() - st.get("ts_ms", 0) / 1000.0 < 5 and st.get("state") in states:
                return f"{name.split('_')[0]} 狀態 {st.get('state')}（跑貨中）"
        except (OSError, ValueError):
            pass
    return ""


def _guard(p):
    why = busy()
    if why and not p.get("force_idle"):
        raise RuntimeError(f"機台跑貨中，先不動：{why}。等這片做完再試。")


def _main_units():
    """本機主程式服務：已啟用或執行中的（ip 可能是 production 或 manual）。"""
    out = []
    for u in C.UNITS:
        info = C.service_info(u)
        if info.get("active") == "active" or info.get("enabled") in ("enabled", "enabled-runtime", "linked"):
            out.append(u)
    return out or list(C.UNITS)[:1]


def _exec_path(unit):
    """服務 ExecStart 的執行檔路徑（stdbuf 包裝的取真正的程式）。"""
    args = ["show", unit, "-p", "ExecStart", "--value"]
    rc, out, _ = C.user_systemctl(*args, timeout=5) if C.unit_is_user(unit) else C.run(["systemctl", *args], 5)
    m = re.search(r"argv\[\]=([^;]+)", out or "")
    words = (m.group(1) if m else (out or "")).split()
    for w in words:
        if os.path.basename(w).startswith("cfaoi_") and os.path.isfile(w):
            return w
    return ""


def deployed():
    """部署中的執行檔：{unit: {path, sha256, version, libs[]}}。"""
    res = {}
    for u in _main_units():
        path = _exec_path(u)
        if not path:
            continue
        libs = sorted(glob.glob(os.path.join(os.path.dirname(path), "libcfaoi_*.so")))
        ver = ""
        try:
            with open(path, "rb") as f:
                m = re.search(rb"V\.(Grab|IP)\.\d{4}\.\d{2}\.\d{2}", f.read())
                ver = m.group(0).decode() if m else ""
        except OSError:
            pass
        res[u] = {"path": path, "sha256": _sha256(path), "version": ver, "libs": libs,
                  "prev": os.path.isfile(path + ".prev")}
    return res


def _sudo_ok(args):
    rc, _, _ = C.run(["sudo", "-n", "-l", *args], 5)
    return rc == 0


def cmd_info(_p):
    du = shutil.disk_usage(HOME)
    rc, head, _ = C.run(["git", "-C", C.REPO, "rev-parse", "HEAD"], 5)
    rc2, dirty, _ = C.run(["git", "-C", C.REPO, "status", "--porcelain", "--untracked-files=no"], 10)
    return {
        "host": socket.gethostname(), "role": C.ROLE, "repo": C.REPO, "release": C.RELEASE,
        "head": head.strip() if rc == 0 else "", "repo_dirty": bool(dirty.strip()) if rc2 == 0 else None,
        "busy": busy(), "deployed": deployed(),
        "apply_installed": os.path.isfile(APPLY) and _sudo_ok([APPLY, "check"]),
        "free_gb": round(du.free / 1e9, 1),
        "out": _list_out(), "job": _job_view(),
    }


# ── 備份 ─────────────────────────────────────────────────────────────────────
def _collect_paths():
    pats = ["/etc/default/cfaoi-*", "/etc/systemd/system/cfaoi-*", "/etc/sysctl.d/*cfaoi*", "/etc/netplan/*.yaml",
            "~/.config/systemd/user/cfaoi-*", "~/.config/cfaoi-agent.env", "~/cf-aoi/node.env"]
    if C.ROLE == "grab":
        pats += ["{REPO}/grab/cam_config.json", "{REPO}/grab/cam_map.json"]
    else:
        pats += ["{REPO}/ip/config/*.ini"]
    files = []
    for pat in pats:
        for f in sorted(glob.glob(_expand(pat))):
            if os.path.isfile(f):
                files.append(f)
    if C.ROLE == "ip":
        for root, _, names in os.walk(os.path.join(C.REPO, "recipes")):
            for n in names:
                files.append(os.path.join(root, n))
    return files


def _root_tar():
    """root 才讀得到的檔（netplan 600、polkit、NM 連線檔）：優先 cfaoi-apply read；沒裝就試舊的 cfaoi-backup sudoers 那條 tar。"""
    cands = [["sudo", "-n", APPLY, "read"],
             ["sudo", "-n", "/usr/bin/tar", "-C", "/", "-cf", "-", "etc/polkit-1/rules.d",
              "etc/NetworkManager/system-connections", "etc/sudoers.d", "etc/netplan"]]
    for args in cands:
        try:
            p = subprocess.run(args, capture_output=True, timeout=60)
            if p.returncode in (0, 2) and p.stdout:       # tar 讀到一部分（某目錄不存在）回 2
                return p.stdout, " ".join(args[2:4])
        except (OSError, subprocess.TimeoutExpired):
            pass
    return b"", ""


def _info_texts():
    cmds = {"nmcli_con.txt": ["nmcli", "-f", "NAME,UUID,TYPE,DEVICE,AUTOCONNECT", "con", "show"],
            "ip_addr.txt": ["ip", "-br", "addr"], "ip_route.txt": ["ip", "route"],
            "lsblk.txt": ["lsblk", "-o", "NAME,SIZE,TYPE,MOUNTPOINT,MODEL,SERIAL"],
            "hostnamectl.txt": ["hostnamectl"], "git_log.txt": ["git", "-C", C.REPO, "log", "--oneline", "-20"],
            "systemctl_cfaoi.txt": ["systemctl", "--no-pager", "list-units", "cfaoi-*", "--all"],
            "packages.txt": ["dpkg-query", "-W", "-f", "${Package} ${Version}\n"]}
    out = {}
    for name, args in cmds.items():
        _, o, e = C.run(args, 20)
        out[name] = (o or "") + (e or "")
    return out


def cmd_backup(p):
    include_bin = p.get("include_binaries", True)
    note = str(p.get("note", ""))[:200]
    stamp = time.strftime("%Y%m%d_%H%M%S")
    host = socket.gethostname()
    bid = f"{host}_{stamp}"
    path = os.path.join(OUT_DIR, bid + ".tgz")
    manifest = {"host": host, "role": C.ROLE, "time": stamp, "epoch": time.time(), "note": note,
                "release": C.RELEASE, "repo": C.REPO, "home": HOME, "deployed": {}, "files": [], "notes": []}
    seen = set()

    def add(tar, src_path, data=None, kind="user"):
        if src_path in seen:
            return
        seen.add(src_path)
        if data is None:
            st = os.stat(src_path)
            if st.st_size > FILE_CAP:
                manifest["notes"].append(f"太大沒收：{src_path}（{st.st_size // 1048576} MB）")
                return
            with open(src_path, "rb") as f:
                data = f.read()
            mode = st.st_mode & 0o7777
        else:
            mode = 0o600
        ti = tarfile.TarInfo("files" + src_path)
        ti.size, ti.mtime, ti.mode = len(data), int(time.time()), mode
        tar.addfile(ti, io.BytesIO(data))
        manifest["files"].append({"path": src_path, "size": len(data), "mode": oct(mode),
                                  "sha256": hashlib.sha256(data).hexdigest(), "kind": kind})

    with tarfile.open(path, "w:gz") as tar:
        for f in _collect_paths():
            try:
                add(tar, f)
            except PermissionError:
                pass                                   # root 600 的 netplan → 下面 root 段收
            except OSError as e:
                manifest["notes"].append(f"讀不到 {f}：{e}")
        raw, how = _root_tar()
        if raw:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as rt:
                for m in rt.getmembers():
                    if not m.isfile():
                        continue
                    src = "/" + m.name.lstrip("./")
                    if src.startswith("/etc/sudoers.d/") or not _allowed(src):
                        continue                       # sudoers 不收（還原也不准寫）
                    seen.discard(src)
                    manifest["files"] = [x for x in manifest["files"] if x["path"] != src]
                    add(tar, src, rt.extractfile(m).read(), kind="root")
                    manifest["files"][-1]["mode"] = oct(m.mode & 0o7777)
        else:
            manifest["notes"].append("root 檔（netplan 600、polkit、NetworkManager 連線檔）沒收到：這台還沒裝 cfaoi-apply"
                                     "（scripts/deploy/install_maint.sh，要 sudo 一次）")
        dep = deployed()
        manifest["deployed"] = {u: {k: v for k, v in d.items() if k != "libs"} for u, d in dep.items()}
        if include_bin:
            for u, d in dep.items():
                for f in [d["path"], *d["libs"]]:
                    try:
                        with open(f, "rb") as fh:
                            data = fh.read()
                        ti = tarfile.TarInfo("binaries" + f)
                        ti.size, ti.mtime, ti.mode = len(data), int(os.path.getmtime(f)), 0o755
                        tar.addfile(ti, io.BytesIO(data))
                    except OSError as e:
                        manifest["notes"].append(f"執行檔沒收到 {f}：{e}")
        for name, text in _info_texts().items():
            data = text.encode("utf-8", "replace")
            ti = tarfile.TarInfo("info/" + name)
            ti.size, ti.mtime = len(data), int(time.time())
            tar.addfile(ti, io.BytesIO(data))
        mdata = json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8")
        ti = tarfile.TarInfo("MANIFEST.json")
        ti.size, ti.mtime = len(mdata), int(time.time())
        tar.addfile(ti, io.BytesIO(mdata))
    os.chmod(path, 0o600)
    _prune_out()
    return {"id": bid, "size": os.path.getsize(path), "sha256": _sha256(path), "manifest": manifest}


def _list_out():
    items = []
    for f in sorted(glob.glob(os.path.join(OUT_DIR, "*.tgz"))):
        items.append({"id": os.path.basename(f)[:-4], "size": os.path.getsize(f), "mtime": os.path.getmtime(f)})
    return items


def _prune_out():
    files = sorted(glob.glob(os.path.join(OUT_DIR, "*.tgz")), key=os.path.getmtime)
    for f in files[:-KEEP_OUT]:
        try:
            os.remove(f)
        except OSError:
            pass


def _safe_id(s):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,120}", s or ""):
        raise ValueError("id 不合法")
    return s


def cmd_fetch(p):
    path = os.path.join(OUT_DIR, _safe_id(p.get("id", "")) + ".tgz")
    if not os.path.isfile(path):
        raise FileNotFoundError("找不到這份備份（可能已被清掉，重新備份一次）")
    off = max(0, int(p.get("offset", 0)))
    n = max(1, min(int(p.get("length", CHUNK_MAX)), CHUNK_MAX))
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(n)
    return {"offset": off, "size": size, "eof": off + len(data) >= size, "base64": base64.b64encode(data).decode()}


def cmd_delete_out(p):
    path = os.path.join(OUT_DIR, _safe_id(p.get("id", "")) + ".tgz")
    if os.path.isfile(path):
        os.remove(path)
    return {"deleted": True}


# ── 上傳 ─────────────────────────────────────────────────────────────────────
def cmd_put_begin(p):
    size, sha = int(p.get("size", 0)), str(p.get("sha256", "")).lower()
    kind = p.get("kind", "")
    if kind not in ("backup", "bundle"):
        raise ValueError("kind 須為 backup 或 bundle")
    if not 0 < size <= UPLOAD_MAX or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("size / sha256 不合法")
    if shutil.disk_usage(UP_DIR).free < size * 3:
        raise RuntimeError("磁碟空間不夠放上傳檔")
    for f in glob.glob(os.path.join(UP_DIR, "*")):           # 一天以前的上傳殘檔清掉
        if time.time() - os.path.getmtime(f) > 86400:
            shutil.rmtree(f, ignore_errors=True) if os.path.isdir(f) else os.remove(f)
    uid = time.strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(4)
    path = os.path.join(UP_DIR, uid + (".tgz" if kind == "backup" else ".bundle"))
    with open(path, "wb"):
        pass
    os.chmod(path, 0o600)
    with _LOCK:
        _UPLOADS[uid] = {"path": path, "size": size, "sha256": sha, "kind": kind, "got": 0, "done": False,
                         "name": str(p.get("name", ""))[:120]}
    return {"upload_id": uid}


def _upload(uid):
    u = _UPLOADS.get(_safe_id(uid))
    if not u:
        raise ValueError("找不到這個上傳（代理重啟過？請重新上傳）")
    return u


def cmd_put_chunk(p):
    u = _upload(p.get("upload_id", ""))
    off = int(p.get("offset", -1))
    data = base64.b64decode(p.get("base64", ""), validate=True)
    if off != u["got"] or len(data) > CHUNK_MAX or off + len(data) > u["size"]:
        raise ValueError(f"分段位置不對（代理收到 {u['got']}，送來 {off}）")
    with open(u["path"], "r+b") as f:
        f.seek(off)
        f.write(data)
    u["got"] = off + len(data)
    return {"got": u["got"]}


def cmd_put_end(p):
    u = _upload(p.get("upload_id", ""))
    if u["got"] != u["size"]:
        raise ValueError(f"還沒收完（{u['got']}/{u['size']}）")
    if _sha256(u["path"]) != u["sha256"]:
        os.remove(u["path"])
        raise RuntimeError("sha256 不符，檔案已刪，請重新上傳")
    u["done"] = True
    return {"upload_id": p.get("upload_id"), "size": u["size"]}


def _done_upload(uid, kind):
    u = _upload(uid)
    if not u["done"] or u["kind"] != kind:
        raise ValueError("上傳未完成或種類不符")
    return u


# ── 還原 ─────────────────────────────────────────────────────────────────────
def _live_state(path):
    """(exists, readable, sha256|None)。讀不到（root 600）→ 試 cfaoi-apply cat。"""
    if not os.path.lexists(path):
        if path.startswith(ROOT_PREFIXES) and os.path.isfile(APPLY):
            rc, out, _ = C.run(["sudo", "-n", APPLY, "sha256", path], 10)
            if rc == 0 and out.strip():
                return True, True, out.strip()
        return False, True, None
    try:
        return True, True, _sha256(path)
    except PermissionError:
        rc, out, _ = C.run(["sudo", "-n", APPLY, "sha256", path], 10)
        if rc == 0 and re.fullmatch(r"[0-9a-f]{64}", out.strip()):
            return True, True, out.strip()
        return True, False, None


def _unpack(uid):
    u = _done_upload(uid, "backup")
    dest = os.path.join(STAGE_DIR, uid)
    if not os.path.isdir(dest):
        os.makedirs(dest, mode=0o700)
        with tarfile.open(u["path"], "r:gz") as tar:
            for m in tar.getmembers():
                n = m.name
                if not (m.isfile() and (n.startswith("files/") or n.startswith("binaries/") or n == "MANIFEST.json")):
                    continue
                if ".." in n.split("/") or n.startswith("/"):
                    continue
                target = os.path.join(dest, n)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with tar.extractfile(m) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.chmod(target, (m.mode & 0o777) | 0o600)
    with open(os.path.join(dest, "MANIFEST.json"), encoding="utf-8") as f:
        return dest, json.load(f)


def _remap(path, man):
    """備份包是別台 / 別帳號的（換新機）→ 家目錄與 REPO 換成本機的。"""
    for old, new in ((man.get("repo", ""), C.REPO), (man.get("home", ""), HOME)):
        if old and path.startswith(old.rstrip("/") + "/"):
            return new.rstrip("/") + path[len(old.rstrip("/")):]
    return path


def cmd_restore_preview(p):
    dest, man = _unpack(p.get("upload_id", ""))
    rows = []
    for f in man.get("files", []):
        src = os.path.join(dest, "files" + f["path"])
        live = _remap(f["path"], man)
        if not os.path.isfile(src):
            continue
        ok = _allowed(live)
        exists, readable, sha = _live_state(live)
        state = ("not_allowed" if not ok else "need_root" if not readable else "new" if not exists
                 else "same" if sha == f["sha256"] else "diff")
        diff = ""
        if state == "diff" and f["size"] < 200_000 and readable and not live.startswith(ROOT_PREFIXES + ("/root",)):
            rc, out, _ = C.run(["diff", "-u", live, src], 10)
            diff = "\n".join(out.splitlines()[2:80])
        elif state == "diff" and live.startswith(ROOT_PREFIXES):
            rc, out, _ = C.run(["sudo", "-n", APPLY, "diff", live, src], 10)
            diff = "\n".join((out or "").splitlines()[2:80])
        rows.append({"path": live, "orig_path": f["path"], "state": state, "kind": f.get("kind", ""),
                     "root": live.startswith(ROOT_PREFIXES), "diff": diff})
    bins = []
    for u, d in (man.get("deployed") or {}).items():
        bins.append({"unit": u, "path": d.get("path"), "version": d.get("version"), "sha256": d.get("sha256"),
                     "in_package": os.path.isfile(os.path.join(dest, "binaries" + (d.get("path") or "")))})
    return {"manifest": {k: man.get(k) for k in ("host", "role", "time", "note", "release", "deployed", "notes")},
            "files": rows, "binaries": bins, "apply_installed": os.path.isfile(APPLY),
            "same_host": man.get("host") == socket.gethostname()}


def cmd_restore_apply(p):
    _guard(p)
    uid = p.get("upload_id", "")
    dest, man = _unpack(uid)
    want = set(p.get("files") or [])
    want_bins = bool(p.get("binaries", False))
    if not want and not want_bins:
        raise ValueError("沒有選要還原的檔")
    pre = cmd_backup({"include_binaries": True, "note": f"pre-restore（還原 {man.get('host')} {man.get('time')} 之前）"})
    log, root_stage, touched_units = [], os.path.join(dest, "_root"), False
    shutil.rmtree(root_stage, ignore_errors=True)
    for f in man.get("files", []):
        live = _remap(f["path"], man)
        if live not in want:
            continue
        if not _allowed(live):
            log.append(f"✗ 不在可還原清單：{live}")
            continue
        src = os.path.join(dest, "files" + f["path"])
        if live.startswith(ROOT_PREFIXES):
            tgt = os.path.join(root_stage, live.lstrip("/"))
            os.makedirs(os.path.dirname(tgt), exist_ok=True)
            shutil.copy2(src, tgt)
            os.chmod(tgt, int(f.get("mode", "0o644"), 8) & 0o777)
            continue
        os.makedirs(os.path.dirname(live), exist_ok=True)
        tmp = live + ".cfaoi-new"
        shutil.copy2(src, tmp)
        os.replace(tmp, live)
        touched_units |= "/systemd/user/" in live
        log.append(f"✓ {live}")
    if os.path.isdir(root_stage):
        if not os.path.isfile(APPLY):
            raise RuntimeError("這台還沒裝 cfaoi-apply，/etc 的檔不能寫回（scripts/deploy/install_maint.sh，sudo 一次）")
        rc, out, err = C.run(["sudo", "-n", APPLY, "write", root_stage], 120)
        log += (out or "").splitlines() + [l for l in (err or "").splitlines() if l.strip()]
        if rc != 0:
            raise RuntimeError("cfaoi-apply 寫回失敗：\n" + "\n".join(log[-20:]))
    if touched_units:
        C.user_systemctl("daemon-reload", timeout=20)
    if want_bins:
        for u, d in (man.get("deployed") or {}).items():
            src = os.path.join(dest, "binaries" + (d.get("path") or ""))
            cur = deployed().get(u)
            if os.path.isfile(src) and cur:
                _swap_file(src, cur["path"])
                log.append(f"✓ 執行檔 {u} → {d.get('version')}")
    restarted = []
    if p.get("restart", True):
        for u in _main_units():
            restarted.append(_restart(u))
    return {"log": log, "pre_restore": pre["id"], "restarted": restarted}


# ── 換版 ─────────────────────────────────────────────────────────────────────
def _git(*args, timeout=120):
    return C.run(["git", "-C", C.REPO, *args], timeout)


def cmd_update_stage(p):
    u = _done_upload(p.get("upload_id", ""), "bundle")
    rc, _, err = C.run(["git", "-C", C.REPO, "bundle", "verify", "-q", u["path"]], 60)
    if rc != 0:
        raise RuntimeError("bundle 驗證失敗：" + err.strip()[-400:])
    rc, _, err = _git("fetch", "-q", u["path"], "+refs/heads/main:refs/cfaoi/incoming")
    if rc != 0:
        raise RuntimeError("讀不到 bundle 裡的 main：" + err.strip()[-400:])
    _, new, _ = _git("rev-parse", "refs/cfaoi/incoming")
    _, head, _ = _git("rev-parse", "HEAD")
    new, head = new.strip(), head.strip()
    rc_anc, _, _ = _git("merge-base", "--is-ancestor", "HEAD", new)
    _, log, _ = _git("log", "--oneline", f"{head}..{new}", "-30")
    comp = "grab" if C.ROLE == "grab" else "ip"
    _, files, _ = _git("diff", "--name-only", head, new)
    files = files.split()
    return {"new": new, "head": head, "forward": rc_anc == 0, "same": new == head, "log": log.strip(),
            "component_changed": any(f.startswith(comp + "/") or f.startswith("shared/") for f in files),
            "agent_changed": any(f.startswith("tools/node_agent/") for f in files),
            "units_changed": any(f in ("scripts/deploy/install_linux_services.sh", "scripts/deploy/install_maint.sh")
                                 for f in files),
            "changed_files": len(files)}


def _cmake_flags(build_dir):
    """沿用目前 build 的設定：CMAKE_BUILD_TYPE、CUDA 架構 / 編譯器、各套件 *_DIR / *_ROOT。"""
    flags = {"CMAKE_BUILD_TYPE": "Release"}
    try:
        with open(os.path.join(build_dir, "CMakeCache.txt"), encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"^([A-Za-z0-9_]+):(STRING|PATH|FILEPATH|BOOL)=(.*)$", line.strip())
                if not m:
                    continue
                k, t, v = m.groups()
                if k in ("CMAKE_BUILD_TYPE", "CMAKE_CUDA_ARCHITECTURES", "CMAKE_CUDA_COMPILER") and v:
                    flags[k] = v
                elif (k.endswith("_DIR") or k.endswith("_ROOT")) and not k.startswith("CMAKE_") and v \
                        and "NOTFOUND" not in v and t == "PATH" and os.path.isdir(v):
                    flags[k] = v
    except OSError:
        pass
    extra = os.environ.get("BUILD_ARGS", "").split()
    return [f"-D{k}={v}" for k, v in flags.items()] + extra


def _job_view():
    j = dict(_JOB)
    j["log"] = "\n".join(_JOB["log"][-60:])
    return j


def _job_log(s):
    _JOB["log"].append(time.strftime("%H:%M:%S ") + s)
    del _JOB["log"][:-400]


def _build_worker(sha):
    comp = "grab" if C.ROLE == "grab" else "ip"
    targets = ["cfaoi_grab", "cfaoi_cam_ebus"] if comp == "grab" else ["cfaoi_ip"]
    wt = os.path.join(REL_DIR, sha[:12])
    try:
        if not os.path.isdir(wt):
            rc, out, err = _git("worktree", "add", "--detach", wt, sha, timeout=300)
            if rc != 0:
                raise RuntimeError("建 worktree 失敗：" + (err or out)[-400:])
        _job_log(f"worktree {wt}")
        cur = deployed()
        ref_build = os.path.dirname(next(iter(cur.values()))["path"]) if cur else os.path.join(C.REPO, comp, "build")
        flags = _cmake_flags(ref_build)
        bdir = os.path.join(wt, comp, "build")
        _job_log("cmake " + " ".join(flags))
        rc, out, err = C.run(["cmake", "-S", os.path.join(wt, comp), "-B", bdir, *flags], 600)
        if rc != 0:
            raise RuntimeError("cmake 設定失敗：\n" + (out + err)[-1500:])
        built = {}
        for t in targets:
            _job_log(f"編譯 {t}（{os.cpu_count()} 核）")
            rc, out, err = C.run(["cmake", "--build", bdir, "-j", str(os.cpu_count() or 4), "--target", t], 3600)
            if rc != 0:
                if t == "cfaoi_cam_ebus" and "No rule to make target" in (out + err):
                    continue                                    # 沒有 eBUS SDK 的 Grab 不編這個
                raise RuntimeError(f"編譯 {t} 失敗：\n" + "\n".join(l for l in (out + err).splitlines()
                                                                   if "error" in l.lower())[-2000:])
            warn = sum(1 for l in (out + err).splitlines() if "warning:" in l)
            _job_log(f"✓ {t}（warning {warn}）")
        for f in glob.glob(os.path.join(bdir, "cfaoi_*")) + glob.glob(os.path.join(bdir, "libcfaoi_*.so")):
            if os.path.isfile(f) and (f.endswith(".so") or os.access(f, os.X_OK)):
                built[os.path.basename(f)] = {"path": f, "sha256": _sha256(f)}
        _JOB.update(state="built", artifacts=built, ended=time.time())
        _job_log("✓ 編譯完成，可以換版")
    except Exception as e:  # noqa: BLE001
        _JOB.update(state="failed", error=str(e), ended=time.time())
        _job_log("✗ " + str(e)[:400])


def cmd_update_build(p):
    sha = str(p.get("sha", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("sha 須為 40 碼")
    _, typ, _ = _git("cat-file", "-t", sha)
    if typ.strip() != "commit":
        raise ValueError("這台沒有這個版本（先 update_stage）")
    with _LOCK:
        if _JOB["state"] == "building":
            raise RuntimeError("已經在編譯中")
        _JOB.update(state="building", sha=sha, log=[], started=time.time(), ended=0.0, error="", artifacts={})
    threading.Thread(target=_build_worker, args=(sha,), daemon=True).start()
    return _job_view()


def cmd_update_status(_p):
    return _job_view()


def _swap_file(src, dst):
    """dst 留 .prev，原子換上 src（正在跑的程式用舊 inode，不受影響）。"""
    if os.path.isfile(dst):
        shutil.copy2(dst, dst + ".prev")
    tmp = dst + ".cfaoi-new"
    shutil.copy2(src, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dst)


def _restart(unit, wait_s=40):
    if C.unit_is_user(unit):
        rc, out, err = C.user_systemctl("restart", unit, timeout=wait_s + 60)
    else:
        rc, out, err = C.run(["systemctl", "--no-ask-password", "restart", unit], wait_s + 60)
    time.sleep(2)
    info = C.service_info(unit)
    return {"unit": unit, "rc": rc, "active": info.get("active"), "error": (err or out).strip()[-300:] if rc else ""}


def cmd_update_switch(p):
    _guard(p)
    if _JOB["state"] != "built":
        raise RuntimeError("還沒編譯好（先 update_build）")
    sha = _JOB["sha"]
    log = []
    cur = deployed()
    for u, d in cur.items():
        for path in [d["path"], *d["libs"]]:
            name = os.path.basename(path)
            art = _JOB["artifacts"].get(name)
            if art:
                _swap_file(art["path"], path)
                log.append(f"✓ 換上 {name}（舊版留 {name}.prev）")
    # 原始碼（含代理、狀態畫面）：工作樹乾淨且能往前 → fast-forward；不乾淨就只換執行檔
    agent_changed = False
    rc_dirty, dirty, _ = _git("status", "--porcelain", "--untracked-files=no")
    rc_anc, _, _ = _git("merge-base", "--is-ancestor", "HEAD", sha)
    if rc_dirty == 0 and not dirty.strip() and rc_anc == 0:
        _, before, _ = _git("rev-parse", "HEAD")
        _, changed, _ = _git("diff", "--name-only", before.strip(), sha)
        rc, _, err = _git("merge", "-q", "--ff-only", sha)
        log.append("✓ 原始碼 fast-forward 到 " + sha[:9] if rc == 0 else "⚠ 原始碼沒更新：" + err.strip()[-200:])
        agent_changed = rc == 0 and any(f.startswith("tools/node_agent/") for f in changed.split())
    else:
        log.append("⚠ 這台 repo 有未提交的修改或分岔 → 只換執行檔，原始碼與代理沒更新")
    restarted = [_restart(u) for u in cur]
    ok = all(r["active"] == "active" for r in restarted)
    after = deployed()
    return {"ok": ok, "log": log, "restarted": restarted, "deployed": after, "agent_changed": agent_changed}


def cmd_update_rollback(p):
    log = []
    cur = deployed()
    for u, d in cur.items():
        for path in [d["path"], *d["libs"]]:
            if os.path.isfile(path + ".prev"):
                tmp = path + ".cfaoi-new"
                shutil.copy2(path + ".prev", tmp)
                os.replace(tmp, path)
                log.append(f"✓ 換回 {os.path.basename(path)}.prev")
    if not log:
        raise RuntimeError("沒有 .prev 可以換回")
    restarted = [_restart(u) for u in cur]
    return {"log": log, "restarted": restarted, "deployed": deployed()}


def cmd_self_restart(_p):
    threading.Timer(1.5, lambda: C.run(["systemctl", "--no-ask-password", "restart", "cfaoi-agent"], 30)
                    if not C.unit_is_user("cfaoi-agent") else C.user_systemctl("restart", "cfaoi-agent", timeout=30)).start()
    return {"in_s": 1.5}


ACTIONS = {
    "info": cmd_info, "backup": cmd_backup, "fetch": cmd_fetch, "delete_out": cmd_delete_out,
    "put_begin": cmd_put_begin, "put_chunk": cmd_put_chunk, "put_end": cmd_put_end,
    "restore_preview": cmd_restore_preview, "restore_apply": cmd_restore_apply,
    "update_stage": cmd_update_stage, "update_build": cmd_update_build, "update_status": cmd_update_status,
    "update_switch": cmd_update_switch, "update_rollback": cmd_update_rollback, "self_restart": cmd_self_restart,
}


def cmd_maint(p):
    action = (p or {}).get("action", "")
    if action not in ACTIONS:
        raise ValueError(f"action 須為 {' / '.join(ACTIONS)}")
    return ACTIONS[action](p)
