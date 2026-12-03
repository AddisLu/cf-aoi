#!/usr/bin/env python3
"""cam_align 實機全功能掃測 —— 需要真的接著相機（離線版見 test_offline.py）。

    python3 tools/cam_align/test_live.py

掃過：掃描與 CCD 命名 → 兩種相機的參數載入（含 iPORT 的 CL 序列埠附掛）→
Y 每行 µm → 存進相機 → 參數檔 .pfs 匯出載入 → 取像完整度 → 尺規分析端點。

不需要尺：尺規分析只驗「跑得完、回得出合法 JSON」，不驗量出來的數字
（要驗數字得把尺放進視野，見 README）。

刻意不做的事：
  - Basler 的「存進相機 UserSet1」—— 那會覆蓋光學人員存在相機裡的開機預設，
    只驗節點解得出來（UserSetSelector / UserSetSave / UserSetDefaultSelector）。
  - 任何會改到 Basler 參數的寫入 —— 寫入測試只對 iPORT（CCD53）做，而且用它自己
    匯出的 .pfs 再載回去，等於原值回寫。
"""
import os
import sys, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cam_align as ca

P = F = 0
def ck(ok, name, detail=""):
    global P, F
    globals()['P' if ok else 'F'] = (P + 1) if ok else P
    if not ok:
        globals()['F'] = F + 1
    print(("  PASS  " if ok else "  FAIL  ") + name + (("  [" + str(detail)[:90] + "]") if detail else ""))
    return ok

print("=== 1. 掃描 ===")
ca.do_discover()
cams = dict(ca.CAMS)
basler = [c for c in cams.values() if c.info.get("kind") == "basler"]
iport = [c for c in cams.values() if c.info.get("kind") == "iport"]
ck(len(basler) >= 1, f"掃到 Basler {len(basler)} 台")
ck(len(iport) >= 1, f"掃到 iPORT {len(iport)} 台")
ck(all(c.info.get("user_id") for c in cams.values()), "每台都有 CCD 名稱",
   {c.ip: c.info.get("user_id") for c in cams.values()})

print("\n=== 2. 參數載入（兩種相機）===")
for c in list(basler[:1]) + list(iport[:1]):
    tag = c.info.get("user_id")
    c.load_features()
    if not c.ready() or (c.info["kind"] == "iport" and not c.serial):
        time.sleep(3); c.feats = None; c.serial = None; c.load_features()
    keys = {d["key"] for d in c.list_features()}
    ck(c.ready(), f"{tag} 參數載入", c.feat_err)
    ck({"gain", "expo", "lrate", "height"} <= keys, f"{tag} 四個可調參數都在", sorted(keys))
    ck("rlrate" in keys, f"{tag} 實際行頻（新加）在", sorted(keys))
    if c.info["kind"] == "iport":
        ck(c.serial is not None, f"{tag} CL 序列埠已附掛", c.feat_err)

print("\n=== 3. Y 每行 µm（平台速度）===")
with ca.CFG_LOCK:
    old_speed = ca.CFG.get("speed_mm_s")
c0 = (basler + iport)[0]
with ca.CFG_LOCK:
    ca.CFG["speed_mm_s"] = 0.0
ck(not any(d["key"] == "umline" for d in c0.list_features()), "速度沒填 → 不顯示 Y 每行")
with ca.CFG_LOCK:
    ca.CFG["speed_mm_s"] = 95.0
um = next((d for d in c0.list_features() if d["key"] == "umline"), None)
rate = next((d["value"] for d in c0.list_features() if d["key"] in ("rlrate", "lrate")), None)
ck(um is not None, "速度填了 → 出現 Y 每行", um and um["value"])
if um and rate:
    ck(abs(um["value"] - 95 * 1000 / rate) < 1e-3, "Y 每行 = 速度 ÷ 行頻",
       f"{um['value']} vs {95*1000/rate:.4f}")
with ca.CFG_LOCK:
    ca.CFG["speed_mm_s"] = old_speed or 0.0

print("\n=== 4. 存進相機（UserSet）===")
for c in list(basler[:1]) + list(iport[:1]):
    tag = c.info.get("user_id")
    if c.info["kind"] == "iport":
        ok, err = c.save_userset()
        ck(ok is False and "序列埠" in err, f"{tag} 誠實擋下並說明原因", err)
    else:
        nodes = {n: c.dev.resolve(n) is not None
                 for n in ("UserSetSelector", "UserSetSave", "UserSetDefaultSelector")}
        ck(all(nodes.values()), f"{tag} UserSet 三個節點都解得出來（刻意不執行寫入）", nodes)

print("\n=== 5. 參數檔 .pfs 匯出／載入（只對 iPORT 做，原值回寫）===")
if iport:
    c = iport[0]; tag = c.info.get("user_id")
    text = ca.pfs_dump(c)
    ck(text.startswith("# {"), f"{tag} 匯出的是 .pfs 格式")
    ck("# cam_align-serial" in text, f"{tag} 序列埠參數用註解行帶著走")
    before = {d["key"]: d["value"] for d in c.list_features()}
    done, skipped = ca.pfs_apply(c, text)
    after = {d["key"]: d["value"] for d in c.list_features()}
    ck(len(done) >= 3, f"{tag} 載回自己的檔：套用 {len(done)} 項", [d[0] for d in done])
    ck(all(before.get(k) == after.get(k) for k in ("gain", "expo", "lrate")),
       f"{tag} 原值回寫後數值沒變", {k: (before.get(k), after.get(k)) for k in ("gain","expo","lrate")})

print("\n=== 6. 取像 ===")
ips = [c.ip for c in cams.values()]
ca.start_cams(ips)
time.sleep(9)
got = []
for ip, c in cams.items():
    with c.lock:
        f = c.latest
    st = dict(c.stats)
    got.append((c.info.get("user_id"), bool(f), st.get("complete"), st.get("lost")))
ck(all(g[1] for g in got), f"每台都收到畫面（{len(got)} 台）", got)
ck(all((g[2] or 0) >= 99.5 for g in got), "完整度都 ≥ 99.5%", [(g[0], g[2]) for g in got])
ck(all((g[3] or 0) == 0 for g in got), "掉包都是 0", [(g[0], g[3]) for g in got])

print("\n=== 7. 尺規分析端點（鏡頭前沒有尺，只驗不會爆）===")
r = ca.api_analyze({})
ck("err" not in r, "分析跑完沒有例外", r.get("err"))
ck(r.get("cams", 0) == len(cams), f"分析涵蓋 {r.get('cams')} 台")
s = json.dumps(r)
ck("NaN" not in s and "Infinity" not in s, "回傳是合法 JSON（瀏覽器解得開）")

print("\n=== 8. 快照 ===")
ca.stop_cams()
print(f"\n{P} 通過 / {F} 失敗")
sys.exit(1 if F else 0)
