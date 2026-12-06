#!/usr/bin/env python3
"""assistdr 離線測試：用暫存目錄模擬兩台主機（alpha、beta），target 用本機路徑，不碰 ssh。

跑法：python3 tools/assist_dr/test_assistdr.py -v
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import assistdr  # noqa: E402

TOKEN = "sk-THIS-IS-A-FAKE-TOKEN-1234567890"
T0 = dt.datetime(2026, 12, 6, 3, 30, tzinfo=dt.timezone(dt.timedelta(hours=8)))


class Env:
    """模擬兩台主機的設定、資料與 BACKUP_ROOT。"""

    def __init__(self, tmp: Path, with_key=True):
        self.tmp = tmp
        self.a_root = tmp / "alpha_backup"
        self.b_root = tmp / "beta_backup"
        self.data = tmp / "alpha_data"
        self.data.mkdir()
        (self.data / "bank").mkdir()
        (self.data / "bank" / "q001.json").write_text('{"q": "相機掉線怎麼辦"}', encoding="utf-8")
        (self.data / "bank" / "scores.csv").write_text("v1,0.80\n")
        (self.data / "bank" / "__pycache__").mkdir()
        (self.data / "bank" / "__pycache__" / "x.pyc").write_bytes(b"junk")
        self.db = self.data / "loop.sqlite"
        con = sqlite3.connect(self.db)
        con.execute("create table kb(id integer primary key, text text)")
        con.execute("insert into kb(text) values ('RDMA 斷線先查 MTU')")
        con.commit()
        con.close()
        self.envfile = self.data / "agent.env"
        self.envfile.write_text(f"API_TOKEN={TOKEN}\n")
        self.model = self.data / "model"
        self.model.mkdir()
        (self.model / "w.safetensors").write_bytes(b"\x00" * 4096)
        self.key = tmp / "keys" / "secret.key"
        if with_key:
            self.key.parent.mkdir()
            self.key.write_text("test-only-passphrase-0123456789abcdef\n")
            os.chmod(self.key, 0o600)
        self.rel = tmp / "releases" / "kb"
        self.scores = tmp / "scores.json"
        self.hook = tmp / "exam.py"
        self.hook.write_text(
            "import json,sys\n"
            f"s=json.load(open({str(self.scores)!r}))[sys.argv[1]]\n"
            "print('考試中…')\n"
            "print(json.dumps(s))\n")
        self.cfg_path = tmp / "assist_dr.json"
        self.cfg = {
            "backup_root": str(tmp / "unused"),
            "stale_hours": 36,
            "retention": {"daily": 14, "weekly": 8, "min_keep": 3},
            "git_repo": str(tmp / "no_repo"),
            "encryption": {"method": "openssl", "key_file": str(self.key)},
            "hosts": {
                "alpha": {"backup_root": str(self.a_root), "dest": str(self.a_root), "push_to": ["beta"]},
                "beta": {"backup_root": str(self.b_root), "dest": str(self.b_root), "push_to": []},
            },
            "items": {
                "A2": {"name": "題庫", "paths": {"alpha": [str(self.data / "bank"), "TODO: 還沒確定"]},
                       "exclude": ["__pycache__"]},
                "A6": {"name": "知識庫", "sqlite": True, "paths": {"alpha": [str(self.db)]}},
                "A8": {"name": "權重", "mode": "reference", "paths": {"alpha": [str(self.model)]}},
                "A10": {"name": "env", "secret": True, "paths": {"alpha": [str(self.envfile)]}},
                "A13": {"name": "生產狀態", "paths": {"alpha": [str(tmp / "nope.json")]},
                        "commands": {"alpha": {"echo.txt": "echo nmcli-ok"}}},
            },
            "components": {"kb": {"item": "A6", "releases_dir": str(self.rel), "artifact": "loop.sqlite"}},
            "hooks": {"regression_exam": {"kb": f"{sys.executable} {self.hook} {{version}}"}},
        }
        self.save()

    def save(self):
        self.cfg_path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")

    def run(self, host, *argv, at: dt.datetime | None = None) -> tuple[int, str]:
        old = os.environ.get("ASSISTDR_NOW")
        os.environ["ASSISTDR_NOW"] = (at or T0).isoformat()
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = assistdr.main(["--config", str(self.cfg_path), "--host", host, *argv])
        finally:
            if old is None:
                os.environ.pop("ASSISTDR_NOW", None)
            else:
                os.environ["ASSISTDR_NOW"] = old
        return rc, out.getvalue() + err.getvalue()

    def snaps(self, root: Path, owner="alpha") -> list[str]:
        return assistdr.list_snapshots(root / owner / "snapshots")

    def manifest(self, root: Path, sid: str, owner="alpha") -> dict:
        return json.loads((root / owner / "snapshots" / sid / "manifest.json").read_text(encoding="utf-8"))


class Base(unittest.TestCase):
    with_key = True

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="assistdr-test-")
        self.tmp = Path(self._td.name)
        self.e = Env(self.tmp, with_key=self.with_key)

    def tearDown(self):
        self._td.cleanup()


class TestSnapshot(Base):
    def test_snapshot_manifest_and_archives(self):
        rc, out = self.e.run("alpha", "snapshot")
        self.assertEqual(rc, 0, out)
        sids = self.e.snaps(self.e.a_root)
        self.assertEqual(len(sids), 1)
        sid = sids[0]
        self.assertTrue(sid.startswith("20261206-033000_"), sid)
        m = self.e.manifest(self.e.a_root, sid)
        self.assertEqual(m["host"], "alpha")
        self.assertEqual(set(m["items"]), {"A2", "A6", "A8", "A10", "A13"})
        # 每個封存檔的 sha256 都對得上
        for iid, ent in m["items"].items():
            if "archive" in ent:
                f = self.e.a_root / "alpha" / "snapshots" / sid / ent["archive"]
                self.assertEqual(assistdr.sha256_file(f), ent["archive_sha256"], iid)
        self.assertEqual(m["items"]["A2"]["todo_paths"], ["TODO: 還沒確定"])
        self.assertEqual(m["items"]["A2"]["sources"][0]["files"], 2)  # __pycache__ 被排除
        self.assertEqual(m["items"]["A8"]["mode"], "reference")
        self.assertNotIn("archive", m["items"]["A8"])
        self.assertTrue(m["items"]["A6"]["sources"][0]["sqlite_backup"])
        self.assertEqual(m["items"]["A13"]["missing_paths"], [str(self.tmp / "nope.json")])
        self.assertIn("echo.txt", m["items"]["A13"]["commands"])
        # A10 加密：快照目錄裡任何檔都不含明文 token
        self.assertTrue(m["items"]["A10"]["encrypted"])
        self.assertTrue(m["items"]["A10"]["archive"].endswith(".enc"))
        for f in (self.e.a_root).rglob("*"):
            if f.is_file():
                self.assertNotIn(TOKEN.encode(), f.read_bytes(), f)

    def test_inventory(self):
        rc, out = self.e.run("alpha", "inventory", "--json")
        self.assertEqual(rc, 0, out)
        rows = json.loads(out[out.index("{"):])["items"]
        st = {(r["item"], r["status"]) for r in rows}
        self.assertIn(("A2", "TODO"), st)
        self.assertIn(("A13", "不存在"), st)
        ok = [r for r in rows if r["item"] == "A6" and r["status"] == "ok"][0]
        self.assertEqual(len(ok["sha256"]), 64)


class TestSecretNoKey(Base):
    with_key = False

    def test_secret_skipped_without_key(self):
        rc, out = self.e.run("alpha", "snapshot")
        self.assertEqual(rc, 0, out)
        self.assertIn("A10 跳過", out)
        sid = self.e.snaps(self.e.a_root)[0]
        m = self.e.manifest(self.e.a_root, sid)
        self.assertNotIn("A10", m["items"])
        self.assertIn("A10", m["skipped"])
        self.assertFalse((self.e.a_root / "alpha" / "snapshots" / sid / "items" / "A10").exists())
        for f in self.e.a_root.rglob("*"):
            if f.is_file():
                self.assertNotIn(TOKEN.encode(), f.read_bytes(), f)
        # 推送照常（其他項目），verify 回報缺 A10
        rc, out = self.e.run("alpha", "push", "--to", "beta")
        self.assertEqual(rc, 0, out)
        rc, out = self.e.run("alpha", "verify")
        self.assertEqual(rc, 1, out)
        self.assertIn("缺 A10", out)

    def test_push_refuses_plaintext_secret(self):
        self.e.run("alpha", "snapshot")
        sid = self.e.snaps(self.e.a_root)[0]
        leak = self.e.a_root / "alpha" / "snapshots" / sid / "items" / "A10"
        leak.mkdir(parents=True)
        (leak / "agent.env").write_text(f"API_TOKEN={TOKEN}\n")
        rc, out = self.e.run("alpha", "push", "--to", "beta")
        self.assertEqual(rc, 2, out)
        self.assertIn("明文機密", out)
        self.assertFalse((self.e.b_root / "alpha").exists())


class TestPushVerify(Base):
    def test_push_then_verify_clean(self):
        self.assertEqual(self.e.run("alpha", "snapshot")[0], 0)
        rc, out = self.e.run("alpha", "push", "--to", "all")
        self.assertEqual(rc, 0, out)
        sid = self.e.snaps(self.e.a_root)[0]
        self.assertEqual(self.e.snaps(self.e.b_root), [sid])
        rc, out = self.e.run("alpha", "verify")
        self.assertEqual(rc, 0, out)
        self.assertIn("全部一致", out)
        # 從 beta 的角度驗也一致，並可拉回
        rc, out = self.e.run("beta", "verify")
        self.assertEqual(rc, 0, out)

    def test_verify_missing_on_replica(self):
        self.e.run("alpha", "snapshot")
        self.e.run("alpha", "push", "--to", "beta")
        self.e.run("alpha", "snapshot", at=T0 + dt.timedelta(hours=1))  # 新快照沒推
        rc, out = self.e.run("alpha", "verify", at=T0 + dt.timedelta(hours=2))
        self.assertEqual(rc, 1, out)
        self.assertIn("[缺] beta：沒有 alpha 的最新快照", out)

    def test_verify_mismatch(self):
        self.e.run("alpha", "snapshot")
        self.e.run("alpha", "push", "--to", "beta")
        sid = self.e.snaps(self.e.a_root)[0]
        mf = self.e.b_root / "alpha" / "snapshots" / sid / "manifest.json"
        m = json.loads(mf.read_text(encoding="utf-8"))
        m["items"]["A2"]["archive_sha256"] = "0" * 64
        mf.write_text(json.dumps(m), encoding="utf-8")
        rc, out = self.e.run("alpha", "verify")
        self.assertEqual(rc, 1, out)
        self.assertIn("[不一致] beta", out)

    def test_verify_local_corruption(self):
        self.e.run("alpha", "snapshot")
        self.e.run("alpha", "push", "--to", "beta")
        sid = self.e.snaps(self.e.a_root)[0]
        arch = self.e.a_root / "alpha" / "snapshots" / sid / "items" / "A2" / "A2.tar.gz"
        arch.write_bytes(arch.read_bytes() + b"x")
        rc, out = self.e.run("alpha", "verify")
        self.assertEqual(rc, 1, out)
        self.assertIn("sha256 與 manifest 不符", out)

    def test_verify_stale(self):
        self.e.run("alpha", "snapshot")
        self.e.run("alpha", "push", "--to", "beta")
        rc, out = self.e.run("alpha", "verify", at=T0 + dt.timedelta(hours=30))
        self.assertEqual(rc, 0, out)
        rc, out = self.e.run("alpha", "verify", at=T0 + dt.timedelta(hours=40))
        self.assertEqual(rc, 1, out)
        self.assertIn("[過期] alpha", out)

    def test_verify_unreachable_host(self):
        self.e.run("alpha", "snapshot")
        self.e.cfg["hosts"]["beta"]["dest"] = str(self.tmp / "gone")
        self.e.save()
        rc, out = self.e.run("alpha", "verify")
        self.assertEqual(rc, 1, out)
        self.assertIn("[連不到] beta", out)

    def test_pull(self):
        self.e.run("alpha", "snapshot")
        rc, out = self.e.run("beta", "pull", "--from", "alpha")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.e.snaps(self.e.b_root), self.e.snaps(self.e.a_root))


class TestPrune(Base):
    def test_plan_rules(self):
        now = T0
        snaps = [(f"s{i:03d}", now - dt.timedelta(days=i)) for i in range(100)]
        snaps.append(("s000b", now - dt.timedelta(hours=1)))  # 同一天第二份（較舊）
        keep, delete = assistdr.plan_prune(snaps, now, 14, 8, 1)
        kept = dict((s, t) for s, t in snaps if s in keep)
        for i in range(14):
            self.assertIn(f"s{i:03d}", kept)
        self.assertIn("s000b", delete)  # 同一天只留最新
        for s, t in kept.items():
            self.assertLess((now - t).days, 56, s)
        older = {t.isocalendar()[:2] for s, t in kept.items() if (now - t).days >= 14}
        weeks_in_range = {(now - dt.timedelta(days=d)).isocalendar()[:2] for d in range(14, 56)}
        weeks_recent = {(now - dt.timedelta(days=d)).isocalendar()[:2] for d in range(0, 14)}
        self.assertEqual(older, weeks_in_range - weeks_recent)
        self.assertEqual(len(keep) + len(delete), len(snaps))

    def test_min_keep_when_all_old(self):
        snaps = [(f"s{i}", T0 - dt.timedelta(days=400 + i)) for i in range(10)]
        keep, delete = assistdr.plan_prune(snaps, T0, 14, 8, 3)
        self.assertEqual(keep, ["s0", "s1", "s2"])
        self.assertEqual(len(delete), 7)

    def test_prune_dry_run_then_yes(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("不能被刪")
        for d in range(0, 70, 3):
            rc, out = self.e.run("alpha", "snapshot", "--items", "A2", at=T0 - dt.timedelta(days=d))
            self.assertEqual(rc, 0, out)
        before = self.e.snaps(self.e.a_root)
        self.assertEqual(len(before), 24)
        rc, out = self.e.run("alpha", "prune")
        self.assertEqual(rc, 0, out)
        self.assertIn("dry-run", out)
        self.assertEqual(self.e.snaps(self.e.a_root), before)
        rc, out = self.e.run("alpha", "prune", "--yes")
        self.assertEqual(rc, 0, out)
        after = self.e.snaps(self.e.a_root)
        self.assertLess(len(after), len(before))
        times = {s: assistdr.parse_time(self.e.manifest(self.e.a_root, s)["created_at"]) for s in after}
        for s, t in times.items():
            self.assertLess((T0 - t).days, 56)
        for d in range(0, 14, 3):  # 最近 14 天內的每一份都留著
            sid = (T0 - dt.timedelta(days=d)).strftime("%Y%m%d-%H%M%S")
            self.assertTrue(any(s.startswith(sid) for s in after), sid)
        self.assertTrue(outside.exists())
        self.assertTrue(self.e.data.exists())


class TestPromoteRollback(Base):
    def _mk(self, *vers):
        for v in vers:
            (self.e.rel / v).mkdir(parents=True)
            shutil.copy(self.e.db, self.e.rel / v / "loop.sqlite")

    def _scores(self, d):
        self.e.scores.write_text(json.dumps(d))

    def _current(self):
        return os.readlink(self.e.rel / "current")

    def test_promote_blocks_low_score_and_rollback(self):
        self._mk("v1", "v2", "v3", "v4")
        self._scores({"v1": {"score": 0.80, "holdout": 0.75}, "v2": {"score": 0.85, "holdout": 0.80},
                      "v3": {"score": 0.70, "holdout": 0.90}, "v4": {"score": 0.90, "holdout": 0.70}})
        rc, out = self.e.run("alpha", "promote", "--kb", "v1")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self._current(), "v1")
        rc, out = self.e.run("alpha", "promote", "--kb", "v2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self._current(), "v2")
        rc, out = self.e.run("alpha", "promote", "--kb", "v3")  # 抽考較低
        self.assertEqual(rc, 2, out)
        self.assertIn("拒絕上線", out)
        self.assertEqual(self._current(), "v2")
        rc, out = self.e.run("alpha", "promote", "--kb", "v4")  # 抽考高但保留集低
        self.assertEqual(rc, 2, out)
        self.assertIn("保留集", out)
        self.assertEqual(self._current(), "v2")
        rc, out = self.e.run("alpha", "rollback", "--kb")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self._current(), "v1")
        rc, out = self.e.run("alpha", "rollback", "--kb")
        self.assertEqual(rc, 2, out)
        self.assertIn("沒有上一版", out)
        st = json.loads((self.e.rel / ".assistdr_state.json").read_text(encoding="utf-8"))
        self.assertEqual([x["result"] for x in st["log"] if x["action"] == "promote"],
                         ["上線", "上線", "拒絕", "拒絕"])

    def test_promote_equal_score_ok_and_live_link(self):
        self._mk("v1", "v2")
        live = self.tmp / "live" / "loop.sqlite"
        live.parent.mkdir()
        os.symlink(self.e.rel / "v1" / "loop.sqlite", live)
        self.e.cfg["components"]["kb"]["live_link"] = str(live)
        self.e.save()
        self._scores({"v1": {"score": 0.8}, "v2": {"score": 0.8}})
        self.assertEqual(self.e.run("alpha", "promote", "--kb", "v1")[0], 0)
        rc, out = self.e.run("alpha", "promote", "--kb", "v2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(Path(os.readlink(live)), self.e.rel / "v2" / "loop.sqlite")
        self.assertEqual(self.e.run("alpha", "rollback", "--kb")[0], 0)
        self.assertEqual(Path(os.readlink(live)), self.e.rel / "v1" / "loop.sqlite")

    def test_live_link_real_file_refused(self):
        self._mk("v1")
        live = self.tmp / "real.sqlite"
        live.write_bytes(b"real")
        self.e.cfg["components"]["kb"]["live_link"] = str(live)
        self.e.save()
        self._scores({"v1": {"score": 0.8}})
        rc, out = self.e.run("alpha", "promote", "--kb", "v1")
        self.assertEqual(rc, 2, out)
        self.assertEqual(live.read_bytes(), b"real")

    def test_promote_without_hook_refused(self):
        self._mk("v1")
        self.e.cfg["hooks"]["regression_exam"]["kb"] = "TODO"
        self.e.save()
        rc, out = self.e.run("alpha", "promote", "--kb", "v1")
        self.assertEqual(rc, 2, out)
        self.assertIn("沒有回歸考試不得上線", out)
        self.assertFalse((self.e.rel / "current").exists())


class TestRestore(Base):
    def setUp(self):
        super().setUp()
        rc, out = self.e.run("alpha", "snapshot")
        self.assertEqual(rc, 0, out)
        self.sid = self.e.snaps(self.e.a_root)[0]

    def test_restore_dir_dry_run_then_yes(self):
        q = self.e.data / "bank" / "q001.json"
        q.write_text("被改壞了")
        rc, out = self.e.run("alpha", "restore", "--item", "A2", "--version", self.sid[:8])
        self.assertEqual(rc, 0, out)
        self.assertIn("dry-run", out)
        self.assertEqual(q.read_text(), "被改壞了")
        rc, out = self.e.run("alpha", "restore", "--item", "A2", "--version", self.sid, "--yes")
        self.assertEqual(rc, 0, out)
        self.assertIn('相機掉線', q.read_text(encoding="utf-8"))
        trash = list((self.e.a_root / "restore_trash").rglob("q001.json"))
        self.assertEqual(len(trash), 1)
        self.assertEqual(trash[0].read_text(), "被改壞了")

    def test_restore_sqlite(self):
        con = sqlite3.connect(self.e.db)
        con.execute("insert into kb(text) values ('汙染資料')")
        con.commit()
        con.close()
        rc, out = self.e.run("alpha", "restore", "--item", "A6", "--version", "latest", "--yes")
        self.assertEqual(rc, 0, out)
        rows = sqlite3.connect(self.e.db).execute("select text from kb").fetchall()
        self.assertEqual(rows, [("RDMA 斷線先查 MTU",)])

    def test_restore_secret_and_to_dir(self):
        alt = self.tmp / "alt"
        rc, out = self.e.run("alpha", "restore", "--item", "A10", "--to", str(alt), "--yes")
        self.assertEqual(rc, 0, out)
        got = list(alt.iterdir())
        self.assertEqual(len(got), 1)
        self.assertIn(TOKEN, got[0].read_text())
        self.assertEqual(self.e.envfile.read_text(), f"API_TOKEN={TOKEN}\n")

    def test_restore_secret_without_key_refused(self):
        self.e.key.unlink()
        rc, out = self.e.run("alpha", "restore", "--item", "A10", "--yes")
        self.assertEqual(rc, 2, out)
        self.assertIn("沒有解密金鑰", out)

    def test_restore_corrupt_refused(self):
        arch = self.e.a_root / "alpha" / "snapshots" / self.sid / "items" / "A2" / "A2.tar.gz"
        arch.write_bytes(b"garbage")
        q = self.e.data / "bank" / "q001.json"
        before = q.read_bytes()
        rc, out = self.e.run("alpha", "restore", "--item", "A2", "--yes")
        self.assertEqual(rc, 2, out)
        self.assertIn("拒絕還原", out)
        self.assertEqual(q.read_bytes(), before)

    def test_restore_reference_refused(self):
        rc, out = self.e.run("alpha", "restore", "--item", "A8", "--yes")
        self.assertEqual(rc, 2, out)
        self.assertIn("reference", out)

    def test_restore_from_other_host_copy(self):
        self.e.run("alpha", "push", "--to", "beta")
        shutil.rmtree(self.e.data / "bank")
        # beta 的 BACKUP_ROOT 有 alpha 的副本；在「新 alpha」上用 beta 的 root 還原
        rc, out = self.e.run("alpha", "--backup-root", str(self.e.b_root), "restore", "--item", "A2", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.e.data / "bank" / "q001.json").exists())


if __name__ == "__main__":
    unittest.main()
