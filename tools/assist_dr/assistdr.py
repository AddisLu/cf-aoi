#!/usr/bin/env python3
"""assistdr — CF-AOI 維運小助手的備援與復原工具。

目標：任何一台機器（spark-03 / spark-02 / DownGrab / UpGrab / 上位 PC）掛掉，
小助手的資料（A1–A13）都還在、能還原；壞掉的更新（知識庫 / Loop / 模型）能擋下或退回。

子命令：
  inventory                 列出本機負責的 A1–A13 實際路徑、大小、sha256
  snapshot                  把本機負責的項目打包成帶版本的快照（日期 + git SHA）並寫 manifest
  push --to <host|all>      用 rsync over ssh 把快照推到其他主機（機密項目只推加密檔）
  pull --from <host>        從其他主機拉快照回來
  verify                    比對各主機 manifest：缺的、不一致的、過期的（> stale_hours）
  prune [--yes]             依保留規則清舊快照（只動 BACKUP_ROOT 底下；預設 dry-run）
  promote --kb|--loop|--model <ver>   跑回歸考試，分數不低於目前版本才把 current 換過去
  rollback --kb|--loop|--model        把 current 指回上一版
  restore --item A6 --version X [--yes]  還原單一項目（預設 dry-run；覆寫前先備份到 BACKUP_ROOT）

只用 Python 3 標準庫；外部指令只用 rsync / ssh / git / openssl 或 age。
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

TOOL_VERSION = "1"
ITEM_IDS = [f"A{i}" for i in range(1, 14)]
SNAP_RE = re.compile(r"^(\d{8}-\d{6})_([0-9A-Za-z]+)$")
ENC_EXT = {"openssl": ".enc", "age": ".age"}
# 這些檔名出現在快照目錄就代表有明文機密，push 會拒絕
PLAINTEXT_SECRET_PATTERNS = (".env", "*.env", ".env.*", "*.pem", "*.key", "*token*", "*.identity")
COMPONENTS = ("kb", "loop", "model")
HERE = Path(__file__).resolve().parent


class DRError(Exception):
    """可預期的錯誤：印訊息、回傳非 0。"""


class SkipItem(Exception):
    """這個項目這次跳過（TODO 路徑、檔案不存在、機密沒有金鑰…）。"""


# ───────────────────────── 共用小工具 ─────────────────────────

def info(msg: str) -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print(f"[警告] {msg}", file=sys.stderr, flush=True)


def now() -> dt.datetime:
    """目前時間（帶時區）。測試可用 ASSISTDR_NOW=ISO 時間 模擬。"""
    s = os.environ.get("ASSISTDR_NOW")
    if s:
        t = dt.datetime.fromisoformat(s)
        return t if t.tzinfo else t.astimezone()
    return dt.datetime.now().astimezone()


def parse_time(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.astimezone()


def is_todo(p) -> bool:
    return not isinstance(p, str) or not p.strip() or "TODO" in p


def expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p)))


def human(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return f"{f:.0f}{unit}" if unit == "B" else f"{f:.1f}{unit}"
        f /= 1024
    return f"{n}B"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def excluded(rel: str, patterns) -> bool:
    if not patterns:
        return False
    parts = rel.split("/")
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat):
            return True
        for i in range(len(parts)):
            if fnmatch.fnmatch(parts[i], pat) or fnmatch.fnmatch("/".join(parts[: i + 1]), pat):
                return True
    return False


class HashCache:
    """以 (size, mtime_ns) 快取 sha256，避免每天重算幾十 GB 的模型檔。"""

    def __init__(self, path: Path | None):
        self.path = path
        self.data: dict = {}
        self.dirty = False
        if path and path.exists():
            try:
                self.data = json.loads(path.read_text())
            except (OSError, ValueError):
                self.data = {}

    def sha(self, p: Path) -> str:
        st = p.stat()
        key = str(p.resolve())
        hit = self.data.get(key)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            return hit[2]
        s = sha256_file(p)
        self.data[key] = [st.st_size, st.st_mtime_ns, s]
        self.dirty = True
        return s

    def save(self) -> None:
        if self.path and self.dirty:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data))
            os.replace(tmp, self.path)
            self.dirty = False


def tree_info(path: Path, exclude=(), cache: HashCache | None = None) -> dict:
    """檔案：size + sha256；目錄：總大小、檔數、tree sha256（排序後 rel\\0sha 串起來）。"""
    sha = cache.sha if cache else sha256_file
    if path.is_file():
        return {"kind": "file", "bytes": path.stat().st_size, "files": 1, "sha256": sha(path)}
    total, count = 0, 0
    h = hashlib.sha256()
    for root, dirs, files in os.walk(path, followlinks=False):
        rroot = Path(root)
        relroot = rroot.relative_to(path).as_posix()
        dirs[:] = sorted(d for d in dirs
                         if not excluded(d if relroot == "." else f"{relroot}/{d}", exclude))
        for name in sorted(files):
            fp = rroot / name
            rel = name if relroot == "." else f"{relroot}/{name}"
            if excluded(rel, exclude):
                continue
            if fp.is_symlink():
                h.update(f"{rel}\0link:{os.readlink(fp)}\n".encode())
                continue
            if not fp.is_file():
                continue
            total += fp.stat().st_size
            count += 1
            h.update(f"{rel}\0{sha(fp)}\n".encode())
    return {"kind": "dir", "bytes": total, "files": count, "sha256": h.hexdigest()}


def run(cmd: list[str], check=True, capture=True, timeout=None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=capture, text=True, timeout=timeout)


# ───────────────────────── 設定 ─────────────────────────

class Config:
    def __init__(self, path: Path, host: str | None = None, backup_root: str | None = None):
        if not path.exists():
            raise DRError(f"找不到設定檔 {path}（先複製 assist_dr.example.json 成 assist_dr.json 再改）")
        try:
            self.raw = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise DRError(f"設定檔 {path} JSON 格式錯：{e}")
        self.path = path
        self.hosts: dict = {k: v for k, v in self.raw.get("hosts", {}).items() if not k.startswith("_")}
        self.items: dict = {k: v for k, v in self.raw.get("items", {}).items() if not k.startswith("_")}
        self.host = self._resolve_host(host)
        root = backup_root or os.environ.get("ASSISTDR_BACKUP_ROOT") \
            or self.hosts[self.host].get("backup_root") or self.raw.get("backup_root")
        if is_todo(root):
            raise DRError("BACKUP_ROOT 未設定（hosts.<host>.backup_root 或 backup_root）")
        self.backup_root = expand(root)
        r = self.raw.get("retention", {})
        self.keep_daily = int(r.get("daily", 14))
        self.keep_weekly = int(r.get("weekly", 8))
        self.min_keep = int(r.get("min_keep", 3))
        self.stale_hours = float(self.raw.get("stale_hours", 36))

    def _resolve_host(self, host):
        cand = host or os.environ.get("ASSISTDR_HOST") or self.raw.get("this_host")
        if cand:
            if cand not in self.hosts:
                raise DRError(f"主機 {cand} 不在設定檔 hosts 裡（有：{', '.join(self.hosts)}）")
            return cand
        hn = socket.gethostname().lower()
        for name, h in self.hosts.items():
            aliases = [name.lower()] + [a.lower() for a in h.get("hostnames", [])]
            if hn in aliases or hn.split(".")[0] in aliases:
                return name
        raise DRError(f"認不出本機（hostname={hn}）；請用 --host 指定，或在 hosts.<名稱>.hostnames 加上別名")

    # 項目與路徑
    def item_paths(self, iid: str, host: str | None = None) -> list[str]:
        return list(self.items.get(iid, {}).get("paths", {}).get(host or self.host, []))

    def item_commands(self, iid: str, host: str | None = None) -> dict:
        return dict(self.items.get(iid, {}).get("commands", {}).get(host or self.host, {}))

    def items_for(self, host: str | None = None) -> list[str]:
        host = host or self.host
        out = []
        for iid in ITEM_IDS:
            it = self.items.get(iid)
            if not it:
                continue
            if host in it.get("paths", {}) or host in it.get("commands", {}):
                out.append(iid)
        return out

    def enabled(self, host: str) -> bool:
        return bool(self.hosts.get(host, {}).get("enabled", True))

    def dest(self, host: str) -> str | None:
        d = self.hosts.get(host, {}).get("dest")
        return None if is_todo(d) else d

    def push_targets(self, to: str) -> list[str]:
        if to == "all":
            return [h for h in self.hosts[self.host].get("push_to", []) if self.enabled(h)]
        if to not in self.hosts:
            raise DRError(f"目標主機 {to} 不在設定檔裡")
        return [to]

    def snap_dir(self, owner: str | None = None, root: Path | None = None) -> Path:
        return (root or self.backup_root) / (owner or self.host) / "snapshots"

    def cache(self) -> HashCache:
        return HashCache(self.backup_root / ".cache" / f"hash_{self.host}.json")

    def git_sha(self) -> str:
        repo = self.raw.get("git_repo")
        repo = expand(repo) if repo and not is_todo(repo) else HERE.parents[1]
        try:
            return run(["git", "-C", str(repo), "rev-parse", "--short=8", "HEAD"]).stdout.strip() or "nogit"
        except (OSError, subprocess.CalledProcessError):
            return "nogit"


# ───────────────────────── 加解密（A10 機密） ─────────────────────────

def enc_cfg(cfg: Config) -> dict:
    return cfg.raw.get("encryption", {}) or {}


def encryption_ready(cfg: Config, decrypt=False) -> tuple[bool, str]:
    e = enc_cfg(cfg)
    method = e.get("method", "openssl")
    if method == "openssl":
        if not shutil.which("openssl"):
            return False, "找不到 openssl"
        kf = e.get("key_file")
        if is_todo(kf) or not expand(kf).is_file():
            return False, f"加密金鑰不存在（encryption.key_file={kf}）"
        mode = expand(kf).stat().st_mode
        if mode & 0o077:
            warn(f"金鑰 {kf} 權限太寬（{oct(mode & 0o777)}），建議 chmod 600")
        return True, "openssl"
    if method == "age":
        if not shutil.which("age"):
            return False, "找不到 age"
        key = e.get("identity_file") if decrypt else e.get("recipients_file")
        if is_todo(key) or not expand(key).is_file():
            which = "identity_file" if decrypt else "recipients_file"
            return False, f"age 金鑰不存在（encryption.{which}={key}）"
        return True, "age"
    return False, f"不認得的加密方式 {method}"


def encrypt_file(cfg: Config, src: Path, dst: Path) -> str:
    e = enc_cfg(cfg)
    method = e.get("method", "openssl")
    if method == "openssl":
        run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt",
             "-in", str(src), "-out", str(dst), "-pass", f"file:{expand(e['key_file'])}"])
    else:
        run(["age", "-R", str(expand(e["recipients_file"])), "-o", str(dst), str(src)])
    return method


def decrypt_file(cfg: Config, method: str, src: Path, dst: Path) -> None:
    e = enc_cfg(cfg)
    if method == "openssl":
        run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
             "-in", str(src), "-out", str(dst), "-pass", f"file:{expand(e['key_file'])}"])
    else:
        run(["age", "-d", "-i", str(expand(e["identity_file"])), "-o", str(dst), str(src)])


# ───────────────────────── manifest ─────────────────────────

def load_manifest(snapdir: Path) -> dict | None:
    mf = snapdir / "manifest.json"
    try:
        return json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_snapshots(snaps: Path) -> list[str]:
    if not snaps.is_dir():
        return []
    return sorted(d.name for d in snaps.iterdir() if d.is_dir() and SNAP_RE.match(d.name))


def collect_manifests(root: Path) -> dict:
    """{owner: {snapshot_id: manifest}}，讀 root/<owner>/snapshots/*/manifest.json。"""
    out: dict = {}
    if not root.is_dir():
        return out
    for owner_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        snaps = owner_dir / "snapshots"
        for sid in list_snapshots(snaps):
            m = load_manifest(snaps / sid)
            if m is not None:
                out.setdefault(owner_dir.name, {})[sid] = m
    return out


def fingerprint(m: dict) -> str:
    fp = {iid: e.get("archive_sha256") or [s.get("sha256") for s in e.get("sources", [])]
          for iid, e in sorted(m.get("items", {}).items())}
    return hashlib.sha256(json.dumps(fp, sort_keys=True).encode()).hexdigest()


# ───────────────────────── inventory ─────────────────────────

def cmd_inventory(cfg: Config, args) -> int:
    cache = None if args.no_hash else cfg.cache()
    rows = []
    for iid in ITEM_IDS:
        it = cfg.items.get(iid)
        if not it:
            continue
        paths = cfg.item_paths(iid)
        cmds = cfg.item_commands(iid)
        if not paths and not cmds:
            continue
        for p in paths:
            row = {"item": iid, "name": it.get("name", ""), "path": p, "mode": it.get("mode", "archive"),
                   "secret": bool(it.get("secret"))}
            if is_todo(p):
                row["status"] = "TODO"
            else:
                ap = expand(p)
                if not ap.exists():
                    row["status"] = "不存在"
                else:
                    row["status"] = "ok"
                    if args.no_hash:
                        row.update({"kind": "file" if ap.is_file() else "dir",
                                    "bytes": ap.stat().st_size if ap.is_file() else None})
                    else:
                        row.update(tree_info(ap, it.get("exclude", []), cache))
            rows.append(row)
        for name, c in cmds.items():
            rows.append({"item": iid, "name": it.get("name", ""), "path": f"$ {c}", "mode": "command",
                         "status": "command", "output": name})
    if cache:
        cache.save()
    if args.json:
        print(json.dumps({"host": cfg.host, "items": rows}, ensure_ascii=False, indent=2))
        return 0
    info(f"主機 {cfg.host}　BACKUP_ROOT={cfg.backup_root}")
    for r in rows:
        tag = "[密]" if r.get("secret") else "    "
        if r["status"] == "ok":
            size = human(r["bytes"]) if r.get("bytes") is not None else "-"
            sha = (r.get("sha256") or "")[:16]
            extra = f"{r.get('files', '')} 檔" if r.get("kind") == "dir" else ""
            info(f"{r['item']:>3} {tag} {r['path']}  [{r.get('kind')}] {size} {extra} sha256={sha or '(略)'}"
                 f"  mode={r['mode']}")
        else:
            info(f"{r['item']:>3} {tag} {r['path']}  [{r['status']}]")
    todo = sum(1 for r in rows if r["status"] in ("TODO", "不存在"))
    if todo:
        warn(f"{todo} 個路徑是 TODO 或不存在，這些不會進快照")
    return 0


# ───────────────────────── snapshot ─────────────────────────

def _sqlite_copy(src: Path, dst: Path) -> None:
    """用 SQLite online backup API 取得一致性的副本（服務還在寫也不會拿到半套）。"""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _git_meta(p: Path) -> dict | None:
    if not (p.is_dir() and (p / ".git").exists()):
        return None
    try:
        sha = run(["git", "-C", str(p), "rev-parse", "HEAD"]).stdout.strip()
        br = run(["git", "-C", str(p), "rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
        dirty = bool(run(["git", "-C", str(p), "status", "--porcelain"]).stdout.strip())
        return {"sha": sha, "branch": br, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return None


def snapshot_item(cfg: Config, iid: str, out_dir: Path, cache: HashCache) -> dict:
    it = cfg.items[iid]
    mode = it.get("mode", "archive")
    secret = bool(it.get("secret"))
    exclude = it.get("exclude", [])
    raw_paths = cfg.item_paths(iid)
    cmds = cfg.item_commands(iid)
    todo = [p for p in raw_paths if is_todo(p)]
    for p in todo:
        warn(f"{iid} 路徑尚未確定（{p}），跳過該路徑")
    real = [p for p in raw_paths if not is_todo(p)]
    missing = [p for p in real if not expand(p).exists()]
    for p in missing:
        warn(f"{iid} 路徑不存在：{p}")
    present = [p for p in real if p not in missing]
    if not present and not cmds:
        raise SkipItem("沒有可用路徑（TODO / 不存在）")
    if secret:
        ok, why = encryption_ready(cfg)
        if not ok:
            raise SkipItem(f"機密項目沒有可用的加密金鑰，不備份（{why}）")

    entry: dict = {"name": it.get("name", ""), "mode": mode, "secret": secret,
                   "todo_paths": todo, "missing_paths": missing, "sources": []}
    if mode == "reference":
        # 大檔（模型、映像）只記 sha256，內容靠 Spark 之間直連複製；verify 用來比兩台是否一致
        for i, p in enumerate(present):
            ap = expand(p)
            entry["sources"].append({"index": i, "path": p, **tree_info(ap, exclude, cache)})
        entry["commands"] = {}
        for name, c in cmds.items():  # 例如 docker image ls：輸出小，直接記在 manifest
            try:
                r = subprocess.run(shlex.split(c), capture_output=True, text=True, timeout=120)
                out, rc = r.stdout[-65536:], r.returncode
            except (OSError, subprocess.TimeoutExpired) as e:
                out, rc = f"# 指令失敗：{e}\n", -1
            entry["commands"][name] = {"cmd": c, "rc": rc, "output": out,
                                       "sha256": hashlib.sha256(out.encode()).hexdigest()}
        return entry

    work = Path(tempfile.mkdtemp(prefix="assistdr-"))  # 明文暫存在 BACKUP_ROOT 外、權限 700，結束即刪
    try:
        os.chmod(work, 0o700)
        tar_path = work / f"{iid}.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            for i, p in enumerate(present):
                ap = expand(p)
                src = {"index": i, "path": p}
                if it.get("sqlite") and ap.is_file():
                    cp = work / f"sqlite_{i}"
                    _sqlite_copy(ap, cp)
                    src.update(tree_info(cp))
                    src["sqlite_backup"] = True
                    tf.add(cp, arcname=str(i))
                else:
                    src.update(tree_info(ap, exclude, cache))

                    def _filter(ti, _ex=exclude):
                        rel = ti.name.split("/", 1)[1] if "/" in ti.name else ""
                        return None if rel and excluded(rel, _ex) else ti

                    tf.add(ap, arcname=str(i), filter=_filter)
                g = _git_meta(ap)
                if g:
                    src["git"] = g
                entry["sources"].append(src)
            entry["commands"] = {}
            for name, c in cmds.items():
                try:
                    r = subprocess.run(shlex.split(c), capture_output=True, timeout=120)
                    data, rc = r.stdout, r.returncode
                except (OSError, subprocess.TimeoutExpired) as e:
                    data, rc = f"# 指令失敗：{e}\n".encode(), -1
                if rc != 0:
                    warn(f"{iid} 指令 `{c}` 回傳 {rc}")
                f = work / f"cmd_{len(entry['commands'])}"
                f.write_bytes(data)
                tf.add(f, arcname=f"cmd/{name}")
                entry["commands"][name] = {"cmd": c, "rc": rc, "sha256": sha256_file(f)}
        out_dir.mkdir(parents=True, exist_ok=True)
        if secret:
            method = enc_cfg(cfg).get("method", "openssl")
            dst = out_dir / f"{iid}.tar.gz{ENC_EXT[method]}"
            encrypt_file(cfg, tar_path, dst)
            entry.update({"encrypted": True, "enc_method": method})
        else:
            dst = out_dir / f"{iid}.tar.gz"
            shutil.move(str(tar_path), dst)
            entry["encrypted"] = False
        entry["archive"] = dst.relative_to(out_dir.parent.parent).as_posix()
        entry["archive_sha256"] = sha256_file(dst)
        entry["archive_bytes"] = dst.stat().st_size
        return entry
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cmd_snapshot(cfg: Config, args) -> int:
    ids = args.items or cfg.items_for()
    unknown = [i for i in ids if i not in cfg.items]
    if unknown:
        raise DRError(f"設定檔沒有這些項目：{unknown}")
    t = now()
    sha = cfg.git_sha()
    sid = f"{t.strftime('%Y%m%d-%H%M%S')}_{sha}"
    snaps = cfg.snap_dir()
    final = snaps / sid
    if final.exists():
        raise DRError(f"快照 {sid} 已存在")
    tmp = snaps / f".tmp-{sid}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    cache = cfg.cache()
    manifest = {"format": 1, "tool_version": TOOL_VERSION, "host": cfg.host, "snapshot_id": sid,
                "created_at": t.isoformat(timespec="seconds"), "git_sha": sha,
                "items": {}, "skipped": {}}
    for iid in ids:
        try:
            manifest["items"][iid] = snapshot_item(cfg, iid, tmp / "items" / iid, cache)
            e = manifest["items"][iid]
            size = human(e.get("archive_bytes", sum(s.get("bytes", 0) for s in e["sources"])))
            info(f"  {iid} ok（{e['mode']}，{size}{'，已加密' if e.get('encrypted') else ''}）")
        except SkipItem as e:
            manifest["skipped"][iid] = str(e)
            warn(f"{iid} 跳過：{e}")
    cache.save()
    (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
                                       encoding="utf-8")
    os.replace(tmp, final)
    info(f"快照完成：{final}（{len(manifest['items'])} 項，跳過 {len(manifest['skipped'])} 項）")
    return 0


# ───────────────────────── push / pull ─────────────────────────

def rsync_base(dry: bool) -> list[str]:
    if not shutil.which("rsync"):
        raise DRError("找不到 rsync")
    cmd = ["rsync", "-a", "--partial", "-e", "ssh -o BatchMode=yes -o ConnectTimeout=10",
           "--exclude=.tmp-*", "--exclude=.cache/", "--exclude=restore_staging/", "--exclude=restore_trash/"]
    for pat in PLAINTEXT_SECRET_PATTERNS:
        cmd.append(f"--exclude={pat}")
    if dry:
        cmd.append("-n")
    return cmd


def is_remote(dest: str) -> bool:
    return bool(re.match(r"^[^/]*:", dest))


def join_dest(dest: str, *parts: str) -> str:
    return dest.rstrip("/") + "/" + "/".join(parts)


def find_plaintext_secrets(cfg: Config, owner_dir: Path) -> list[str]:
    bad = []
    snaps = owner_dir / "snapshots"
    for sid in list_snapshots(snaps):
        sd = snaps / sid
        m = load_manifest(sd) or {}
        for iid, e in m.get("items", {}).items():
            if e.get("secret") and e.get("mode", "archive") == "archive":
                arch = e.get("archive", "")
                if not e.get("encrypted") or not arch.endswith(tuple(ENC_EXT.values())):
                    bad.append(f"{sid}/{iid}: 機密項目沒有加密")
        for f in sd.rglob("*"):
            if f.is_file() and any(fnmatch.fnmatch(f.name, p) for p in PLAINTEXT_SECRET_PATTERNS):
                bad.append(f"{f}: 檔名像明文機密")
        secret_ids = [i for i, it in cfg.items.items() if it.get("secret")]
        for iid in secret_ids:
            d = sd / "items" / iid
            if d.is_dir():
                for f in d.iterdir():
                    if not f.name.endswith(tuple(ENC_EXT.values())):
                        bad.append(f"{f}: 機密項目目錄裡有未加密檔")
    return bad


def _rsync(cmd: list[str], dest_for_mkdir: str | None) -> bool:
    if dest_for_mkdir and not is_remote(dest_for_mkdir):
        Path(dest_for_mkdir).mkdir(parents=True, exist_ok=True)
    elif dest_for_mkdir:
        cmd = cmd[:1] + ["--mkpath"] + cmd[1:]
    info("  $ " + " ".join(shlex.quote(c) for c in cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        warn(f"rsync 失敗（{r.returncode}）：{r.stderr.strip()[-400:]}")
        return False
    return True


def cmd_push(cfg: Config, args) -> int:
    targets = cfg.push_targets(args.to)
    owners = [cfg.host]
    if args.all:
        owners = sorted(p.name for p in cfg.backup_root.iterdir()
                        if p.is_dir() and not p.name.startswith(".") and p.name in cfg.hosts) \
            if cfg.backup_root.is_dir() else []
    bad = []
    for o in owners:
        bad += find_plaintext_secrets(cfg, cfg.backup_root / o)
    if bad:
        for b in bad:
            warn(b)
        raise DRError("快照裡有明文機密，拒絕推送（先刪掉該快照或修好加密設定）")
    ok = True
    for t in targets:
        if t == cfg.host:
            continue
        dest = cfg.dest(t)
        if not dest or not cfg.enabled(t):
            warn(f"{t} 沒有設定 dest 或已停用，跳過")
            continue
        for o in owners:
            src = cfg.backup_root / o
            if not src.is_dir():
                warn(f"本機沒有 {o} 的快照，略過")
                continue
            info(f"push {o} → {t}")
            ok &= _rsync(rsync_base(args.dry_run) + [f"{src}/", join_dest(dest, o) + "/"], join_dest(dest, o))
    return 0 if ok else 1


def cmd_pull(cfg: Config, args) -> int:
    src_host = args.from_host
    if src_host == cfg.host:
        raise DRError("不能從自己拉")
    if src_host not in cfg.hosts:
        raise DRError(f"主機 {src_host} 不在設定檔裡")
    dest = cfg.dest(src_host)
    if not dest:
        raise DRError(f"{src_host} 沒有設定 dest")
    cfg.backup_root.mkdir(parents=True, exist_ok=True)
    if args.all:
        cmd = rsync_base(args.dry_run) + [f"--exclude=/{cfg.host}/", dest.rstrip("/") + "/", f"{cfg.backup_root}/"]
        info(f"pull 全部（自己的 {cfg.host} 除外）← {src_host}")
    else:
        cmd = rsync_base(args.dry_run) + [join_dest(dest, src_host) + "/", f"{cfg.backup_root / src_host}/"]
        info(f"pull {src_host} ← {src_host}")
    return 0 if _rsync(cmd, None) else 1


# ───────────────────────── verify ─────────────────────────

def fetch_manifests(cfg: Config, host: str, tmp: Path) -> Path | None:
    dest = cfg.dest(host)
    if not dest:
        return None
    if not is_remote(dest):
        p = Path(dest)
        return p if p.is_dir() else None
    out = tmp / host
    out.mkdir(parents=True)
    cmd = ["rsync", "-a", "-m", "-e", "ssh -o BatchMode=yes -o ConnectTimeout=10",
           "--include=*/", "--include=manifest.json", "--exclude=*", dest.rstrip("/") + "/", f"{out}/"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return out if r.returncode == 0 else None


def check_local_integrity(cfg: Config, deep: bool) -> list[tuple[str, str]]:
    issues = []
    if not cfg.backup_root.is_dir():
        return issues
    for owner_dir in sorted(p for p in cfg.backup_root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        snaps = owner_dir / "snapshots"
        sids = list_snapshots(snaps)
        for sid in (sids if deep else sids[-1:]):
            m = load_manifest(snaps / sid)
            if m is None:
                issues.append(("缺", f"本機 {owner_dir.name}/{sid} 沒有 manifest.json"))
                continue
            for iid, e in m.get("items", {}).items():
                if "archive" not in e:
                    continue
                f = snaps / sid / e["archive"]
                if not f.is_file():
                    issues.append(("缺", f"本機 {owner_dir.name}/{sid} {iid} 封存檔不見了：{f.name}"))
                elif sha256_file(f) != e["archive_sha256"]:
                    issues.append(("不一致", f"本機 {owner_dir.name}/{sid} {iid} sha256 與 manifest 不符（檔案損毀？）"))
    return issues


def cmd_verify(cfg: Config, args) -> int:
    issues: list[tuple[str, str]] = []
    t_now = now()
    tmp = Path(tempfile.mkdtemp(prefix="assistdr-verify-"))
    try:
        views: dict[str, dict] = {cfg.host: collect_manifests(cfg.backup_root)}
        for h in cfg.hosts:
            if h == cfg.host or not cfg.enabled(h):
                continue
            if not cfg.dest(h):
                continue
            root = fetch_manifests(cfg, h, tmp)
            if root is None:
                issues.append(("連不到", f"{h}：讀不到 manifest（{cfg.dest(h)}）"))
                continue
            views[h] = collect_manifests(root)

        owners = [h for h in cfg.hosts if cfg.enabled(h) and cfg.items_for(h)]
        summary = {}
        for o in owners:
            all_sids = set()
            for v in views.values():
                all_sids |= set(v.get(o, {}))
            if not all_sids:
                issues.append(("缺", f"{o}：任何主機上都找不到它的快照"))
                continue
            latest = max(all_sids)
            ref = views.get(o, {}).get(o, {}).get(latest) \
                or next(v[o][latest] for v in views.values() if latest in v.get(o, {}))
            age_h = (t_now - parse_time(ref["created_at"])).total_seconds() / 3600
            summary[o] = {"latest": latest, "age_hours": round(age_h, 1)}
            if age_h > cfg.stale_hours:
                issues.append(("過期", f"{o}：最新快照 {latest} 已 {age_h:.0f} 小時（上限 {cfg.stale_hours:.0f}）"))
            for iid in cfg.items_for(o):
                if iid not in ref.get("items", {}):
                    why = ref.get("skipped", {}).get(iid, "manifest 沒有")
                    issues.append(("缺", f"{o} {latest}：缺 {iid}（{why}）"))
            fp = fingerprint(ref)
            replicas = [o] + [r for r in cfg.hosts[o].get("push_to", []) if cfg.enabled(r)]
            for r in replicas:
                if r not in views:
                    continue
                m = views[r].get(o, {}).get(latest)
                if m is None:
                    issues.append(("缺", f"{r}：沒有 {o} 的最新快照 {latest}"))
                elif fingerprint(m) != fp:
                    issues.append(("不一致", f"{r}：{o} {latest} 的 manifest 與來源不同"))
        issues += check_local_integrity(cfg, args.deep)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if args.json:
        print(json.dumps({"host": cfg.host, "checked_at": t_now.isoformat(timespec="seconds"),
                          "summary": summary, "issues": [{"type": a, "detail": b} for a, b in issues]},
                         ensure_ascii=False, indent=2))
    else:
        for o, s in summary.items():
            info(f"{o:>9}：最新 {s['latest']}（{s['age_hours']} 小時前）")
        if issues:
            info(f"發現 {len(issues)} 個問題：")
            for a, b in issues:
                info(f"  [{a}] {b}")
        else:
            info("全部一致 ✓")
    return 1 if issues else 0


# ───────────────────────── prune ─────────────────────────

def plan_prune(snaps: list[tuple[str, dt.datetime]], t_now: dt.datetime,
               daily: int, weekly: int, min_keep: int) -> tuple[list[str], list[str]]:
    """回傳 (keep, delete)。最近 daily 天每天留最新一份、最近 weekly 週每週留最新一份，至少留 min_keep 份。"""
    order = sorted(snaps, key=lambda x: x[1], reverse=True)
    keep: set[str] = set(s for s, _ in order[:min_keep])
    days, weeks = set(), set()
    tz = t_now.tzinfo
    for sid, t in order:
        lt = t.astimezone(tz)
        d = lt.date()
        if (t_now.date() - d).days < daily and d not in days:
            days.add(d)
            keep.add(sid)
        wk = lt.isocalendar()[:2]
        if (t_now - lt).days < weekly * 7 and wk not in weeks:
            weeks.add(wk)
            keep.add(sid)
    k = [s for s, _ in order if s in keep]
    dl = [s for s, _ in order if s not in keep]
    return k, dl


def _inside(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def cmd_prune(cfg: Config, args) -> int:
    root = cfg.backup_root
    if not root.is_dir():
        info("BACKUP_ROOT 不存在，沒東西可清")
        return 0
    t_now = now()
    total = 0
    for owner_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        snaps = owner_dir / "snapshots"
        rows = []
        for sid in list_snapshots(snaps):
            m = load_manifest(snaps / sid)
            if m and m.get("created_at"):
                t = parse_time(m["created_at"])
            else:
                t = dt.datetime.strptime(SNAP_RE.match(sid).group(1), "%Y%m%d-%H%M%S").astimezone()
            rows.append((sid, t))
        keep, delete = plan_prune(rows, t_now, cfg.keep_daily, cfg.keep_weekly, cfg.min_keep)
        # 半途中斷留下的 .tmp-* 超過一天也清
        stale_tmp = [d for d in (snaps.iterdir() if snaps.is_dir() else [])
                     if d.is_dir() and d.name.startswith(".tmp-")
                     and (t_now.timestamp() - d.stat().st_mtime) > 86400]
        info(f"{owner_dir.name}：保留 {len(keep)}、刪除 {len(delete)}" +
             (f"、殘留暫存 {len(stale_tmp)}" if stale_tmp else ""))
        for sid in delete:
            target = snaps / sid
            if not (_inside(root, target) and target.parent.name == "snapshots" and SNAP_RE.match(sid)):
                raise DRError(f"安全檢查失敗，拒絕刪除 {target}")
            info(f"  {'刪除' if args.yes else '[dry-run] 會刪'} {target}")
            if args.yes:
                shutil.rmtree(target)
            total += 1
        for d in stale_tmp:
            if not _inside(root, d):
                raise DRError(f"安全檢查失敗，拒絕刪除 {d}")
            info(f"  {'刪除' if args.yes else '[dry-run] 會刪'} {d}")
            if args.yes:
                shutil.rmtree(d)
    if not args.yes and total:
        info("這是 dry-run；確認無誤後加 --yes 才會真的刪")
    return 0


# ───────────────────────── promote / rollback ─────────────────────────

def comp_cfg(cfg: Config, kind: str) -> dict:
    c = cfg.raw.get("components", {}).get(kind)
    if not c:
        raise DRError(f"設定檔沒有 components.{kind}")
    if is_todo(c.get("releases_dir")):
        raise DRError(f"components.{kind}.releases_dir 尚未設定（TODO）")
    return c


def load_state(rdir: Path) -> dict:
    p = rdir / ".assistdr_state.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"current": None, "history": [], "scores": {}, "log": []}


def save_state(rdir: Path, st: dict) -> None:
    p = rdir / ".assistdr_state.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _atomic_symlink(target: str | Path, link: Path) -> None:
    tmp = link.with_name(f".{link.name}.assistdr-tmp")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    os.symlink(target, tmp)
    os.replace(tmp, link)


def set_current(c: dict, kind: str, version: str) -> None:
    rdir = expand(c["releases_dir"])
    live = c.get("live_link")
    if live and not is_todo(live):
        lp = expand(live)
        if lp.exists() and not lp.is_symlink():
            raise DRError(f"{lp} 是實體檔/目錄不是 symlink；請先依 docs/runbook/assistant_dr.md 轉成 symlink，"
                          "assistdr 不會覆寫實體檔")
    _atomic_symlink(version, rdir / "current")
    if live and not is_todo(live):
        artifact = c.get("artifact", "")
        tgt = rdir / version / artifact if artifact else rdir / version
        _atomic_symlink(tgt, expand(live))


def run_exam(cfg: Config, kind: str, version: str, path: Path) -> dict:
    hooks = cfg.raw.get("hooks", {}).get("regression_exam", {})
    tmpl = hooks.get(kind) if isinstance(hooks, dict) else hooks
    if is_todo(tmpl):
        raise DRError(f"hooks.regression_exam.{kind} 未設定；沒有回歸考試不得上線")
    ex = cfg.raw.get("exam", {})
    fill = {"kind": kind, "version": version, "path": str(path),
            "sample": ex.get("sample", 120), "holdout": ex.get("holdout", 60)}
    argv = [os.path.expanduser(a.format(**fill)) for a in shlex.split(tmpl)]
    info(f"  回歸考試 {kind}@{version}：$ {' '.join(shlex.quote(a) for a in argv)}")
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=float(ex.get("timeout_sec", 7200)))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DRError(f"回歸考試執行失敗：{e}")
    if r.returncode != 0:
        raise DRError(f"回歸考試回傳 {r.returncode}：{r.stderr.strip()[-400:]}")
    for line in reversed(r.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
                if "score" in d:
                    return {"score": float(d["score"]),
                            "holdout": float(d["holdout"]) if d.get("holdout") is not None else None}
            except ValueError:
                pass
        else:
            try:
                return {"score": float(line), "holdout": None}
            except ValueError:
                pass
    raise DRError(f"看不懂回歸考試輸出（最後一行要是 JSON {{\"score\":..}} 或數字）：{r.stdout[-300:]}")


def _pick_kind(args) -> tuple[str, str | None]:
    for k in COMPONENTS:
        v = getattr(args, k, None)
        if v:
            return k, (v if isinstance(v, str) else None)
    raise DRError("要指定 --kb / --loop / --model 其中一個")


def cmd_promote(cfg: Config, args) -> int:
    kind, version = _pick_kind(args)
    c = comp_cfg(cfg, kind)
    rdir = expand(c["releases_dir"])
    vdir = rdir / version
    if not vdir.exists():
        raise DRError(f"候選版本不存在：{vdir}")
    st = load_state(rdir)
    cur = st.get("current")
    if cur == version:
        info(f"{kind} 目前已是 {version}")
        return 0
    cand = run_exam(cfg, kind, version, vdir)
    st["scores"][version] = cand
    base = None
    if cur:
        base = st["scores"].get(cur)
        if base is None:
            base = run_exam(cfg, kind, cur, rdir / cur)
            st["scores"][cur] = base
    min_score = c.get("min_score")
    reasons = []
    if base is not None:
        if cand["score"] < base["score"]:
            reasons.append(f"抽考 {cand['score']} < 目前版 {cur} 的 {base['score']}")
        if cand.get("holdout") is not None and base.get("holdout") is not None \
                and cand["holdout"] < base["holdout"]:
            reasons.append(f"保留集 {cand['holdout']} < 目前版 {base['holdout']}")
    if min_score is not None and cand["score"] < float(min_score):
        reasons.append(f"抽考 {cand['score']} 低於門檻 {min_score}")
    entry = {"at": now().isoformat(timespec="seconds"), "action": "promote", "version": version,
             "from": cur, "candidate": cand, "baseline": base}
    if reasons:
        entry["result"] = "拒絕"
        entry["reasons"] = reasons
        st["log"].append(entry)
        save_state(rdir, st)
        info(f"拒絕上線 {kind}@{version}：" + "；".join(reasons))
        return 2
    if args.dry_run:
        info(f"[dry-run] 考試通過，會把 {kind} current 從 {cur} 換成 {version}")
        save_state(rdir, st)
        return 0
    set_current(c, kind, version)
    if cur:
        st["history"].append(cur)
    st["current"] = version
    entry["result"] = "上線"
    st["log"].append(entry)
    save_state(rdir, st)
    info(f"{kind} 已上線 {version}（前一版 {cur or '無'}，可用 rollback --{kind} 退回）")
    return 0


def cmd_rollback(cfg: Config, args) -> int:
    kind, _ = _pick_kind(args)
    c = comp_cfg(cfg, kind)
    rdir = expand(c["releases_dir"])
    st = load_state(rdir)
    if not st.get("history"):
        raise DRError(f"{kind} 沒有上一版可以退回")
    prev = st["history"][-1]
    if not (rdir / prev).exists():
        raise DRError(f"上一版 {prev} 的目錄不見了：{rdir / prev}")
    cur = st.get("current")
    if args.dry_run:
        info(f"[dry-run] 會把 {kind} current 從 {cur} 退回 {prev}")
        return 0
    set_current(c, kind, prev)
    st["history"].pop()
    st["current"] = prev
    st["log"].append({"at": now().isoformat(timespec="seconds"), "action": "rollback",
                      "from": cur, "version": prev})
    save_state(rdir, st)
    info(f"{kind} 已退回 {prev}（原本 {cur}）")
    return 0


# ───────────────────────── restore ─────────────────────────

def resolve_sid(snaps: Path, version: str) -> str:
    sids = list_snapshots(snaps)
    if not sids:
        raise DRError(f"{snaps} 沒有任何快照")
    if version == "latest":
        return sids[-1]
    if version in sids:
        return version
    hits = [s for s in sids if s.startswith(version)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise DRError(f"找不到版本 {version}（有：{', '.join(sids[-5:])} …）")
    raise DRError(f"版本 {version} 不唯一：{hits}；請寫完整 ID")


def _safe_extract(tf: tarfile.TarFile, dest: Path) -> None:
    for m in tf.getmembers():
        n = Path(m.name)
        if n.is_absolute() or ".." in n.parts:
            raise DRError(f"封存檔內有不安全路徑 {m.name}，拒絕解開")
    try:
        tf.extractall(dest, filter="data")
    except TypeError:  # Python < 3.12
        tf.extractall(dest)


def cmd_restore(cfg: Config, args) -> int:
    owner = args.from_host or cfg.host
    iid = args.item
    snaps = cfg.snap_dir(owner)
    sid = resolve_sid(snaps, args.version)
    m = load_manifest(snaps / sid)
    if m is None:
        raise DRError(f"{sid} 沒有 manifest")
    e = m.get("items", {}).get(iid)
    if e is None:
        why = m.get("skipped", {}).get(iid, "")
        raise DRError(f"{owner}/{sid} 沒有 {iid}{('：' + why) if why else ''}")
    if e.get("mode") == "reference":
        lines = [f"  {s['path']} sha256={s['sha256']}" for s in e["sources"]]
        raise DRError(f"{iid} 是 reference 模式，內容不在快照裡；請依 restore_spark.md 從另一台 Spark 複製，"
                      "複製後應符合：\n" + "\n".join(lines))
    arch = snaps / sid / e["archive"]
    if not arch.is_file():
        raise DRError(f"封存檔不見了：{arch}")
    if sha256_file(arch) != e["archive_sha256"]:
        raise DRError(f"封存檔 sha256 與 manifest 不符，拒絕還原（換另一台的副本：pull 後再試）：{arch}")
    if e.get("encrypted"):
        ok, why = encryption_ready(cfg, decrypt=True)
        if not ok:
            raise DRError(f"{iid} 是加密項目，但沒有解密金鑰：{why}")

    stamp = now().strftime("%Y%m%d-%H%M%S")
    plan = []
    for s in e["sources"]:
        if args.to:
            target = expand(args.to) / f"{s['index']}_{Path(s['path'].rstrip('/')).name}"
        else:
            target = expand(s["path"])
        plan.append((s, target))
    info(f"還原 {iid}（{e.get('name', '')}）← {owner}/{sid}")
    for s, target in plan:
        act = "覆寫" if target.exists() or target.is_symlink() else "建立"
        info(f"  {act} {target}" + ("（現有內容先移到 BACKUP_ROOT/restore_trash/）" if act == "覆寫" else ""))
    if e.get("commands"):
        info(f"  指令輸出（{', '.join(e['commands'])}）只放到 BACKUP_ROOT/restore_staging 供人工參考，不自動套用")
    if not args.yes:
        info("這是 dry-run；確認無誤（相關服務已停）後加 --yes 才會真的寫入")
        return 0

    staging = cfg.backup_root / "restore_staging" / f"{stamp}_{owner}_{iid}"
    trash = cfg.backup_root / "restore_trash" / f"{stamp}_{owner}_{iid}"
    staging.mkdir(parents=True)
    os.chmod(staging, 0o700)
    try:
        tar_path = arch
        if e.get("encrypted"):
            tar_path = staging / f"{iid}.tar.gz"
            decrypt_file(cfg, e.get("enc_method", "openssl"), arch, tar_path)
        with tarfile.open(tar_path, "r:gz") as tf:
            _safe_extract(tf, staging / "x")
        if e.get("encrypted"):
            tar_path.unlink()
        for s, target in plan:
            src = staging / "x" / str(s["index"])
            if not src.exists():
                warn(f"封存檔裡沒有 {s['path']}，略過")
                continue
            if target.exists() or target.is_symlink():
                trash.mkdir(parents=True, exist_ok=True)
                moved = trash / f"{s['index']}_{target.name}"
                shutil.move(str(target), moved)
                info(f"  舊內容已移到 {moved}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), target)
            got = tree_info(target, cfg.items.get(iid, {}).get("exclude", []))["sha256"]
            if got != s["sha256"]:
                warn(f"{target} 還原後 sha256 與快照記錄不符（{got[:12]} ≠ {s['sha256'][:12]}）")
            else:
                info(f"  ✓ {target} sha256 相符")
    finally:
        x = staging / "x"
        if x.exists():
            leftover_cmd = x / "cmd"
            if leftover_cmd.exists():
                shutil.move(str(leftover_cmd), staging / "cmd")
                info(f"  指令輸出在 {staging / 'cmd'}")
            shutil.rmtree(x, ignore_errors=True)
        if staging.exists() and not any(staging.iterdir()):
            staging.rmdir()
    info(f"還原完成：{iid} ← {sid}")
    return 0


# ───────────────────────── CLI ─────────────────────────

def default_config() -> Path:
    env = os.environ.get("ASSISTDR_CONFIG")
    if env:
        return expand(env)
    for p in (HERE / "assist_dr.json", expand("~/.config/assist_dr/assist_dr.json")):
        if p.exists():
            return p
    return HERE / "assist_dr.json"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="assistdr", description="CF-AOI 維運小助手 備援與復原")
    ap.add_argument("--config", type=Path, default=None, help="設定檔（預設 assist_dr.json / $ASSISTDR_CONFIG）")
    ap.add_argument("--host", help="本機在設定檔中的名稱（預設依 hostname 判斷）")
    ap.add_argument("--backup-root", help="覆寫 BACKUP_ROOT")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("inventory", help="列出本機 A1–A13 路徑、大小、sha256")
    p.add_argument("--no-hash", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("snapshot", help="打包本機負責的項目成快照")
    p.add_argument("--items", nargs="+", help="只做這些項目（預設本機負責的全部）")

    p = sub.add_parser("push", help="把快照推到其他主機")
    p.add_argument("--to", required=True, help="主機名稱或 all（= push_to 清單）")
    p.add_argument("--all", action="store_true", help="連同本機保管的其他主機快照一起推（中繼）")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("pull", help="從其他主機拉快照")
    p.add_argument("--from", dest="from_host", required=True)
    p.add_argument("--all", action="store_true", help="拉它保管的全部主機快照（自己的除外）")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("verify", help="比對各主機 manifest")
    p.add_argument("--deep", action="store_true", help="本機所有快照都重算 sha256（預設只驗最新）")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("prune", help="依保留規則清舊快照（預設 dry-run）")
    p.add_argument("--yes", action="store_true")

    for name in ("promote", "rollback"):
        p = sub.add_parser(name, help="回歸考試把關上線" if name == "promote" else "退回上一版")
        g = p.add_mutually_exclusive_group(required=True)
        for k in COMPONENTS:
            if name == "promote":
                g.add_argument(f"--{k}", metavar="VERSION")
            else:
                g.add_argument(f"--{k}", action="store_true")
        p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("restore", help="還原單一項目（預設 dry-run）")
    p.add_argument("--item", required=True, choices=ITEM_IDS)
    p.add_argument("--version", default="latest", help="快照 ID、唯一前綴（如 20261206）或 latest")
    p.add_argument("--from-host", help="用哪台主機的快照（預設本機自己的）")
    p.add_argument("--to", help="還原到另一個目錄（不覆寫原位置，適合先比對）")
    p.add_argument("--yes", action="store_true")
    return ap


HANDLERS = {"inventory": cmd_inventory, "snapshot": cmd_snapshot, "push": cmd_push, "pull": cmd_pull,
            "verify": cmd_verify, "prune": cmd_prune, "promote": cmd_promote, "rollback": cmd_rollback,
            "restore": cmd_restore}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = Config(args.config or default_config(), args.host, args.backup_root)
        return HANDLERS[args.cmd](cfg, args)
    except DRError as e:
        print(f"[錯誤] {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
