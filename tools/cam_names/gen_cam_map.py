"""由 shared/camera_layout.json 產生 Grab 的 cam_map.json（名稱對照：user_id → cam_id / ccd_id；V.Grab.2026.12.02 起支援）。

用法：
  python tools/cam_names/gen_cam_map.py --names M4_1,M4_2,M4_3,M4_4,M4_5,M4_6 -o cam_map.json
  python tools/cam_names/gen_cam_map.py --module M4 -o cam_map.json
  python tools/cam_names/gen_cam_map.py --all -o cam_map.json        # 37 台全列（Grab 只用得到自己接的那幾台）
產生的檔要放在 Grab 機 ~/cf-aoi/grab/cam_map.json（exe 上一層），Grab 重啟或 Control 綁定畫面寫入後生效。
⚠ 放檔、重啟 Grab 要 Addis 在該機的 session 親口同意。
"""
import argparse, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
LAYOUT = os.path.join(HERE, "..", "..", "shared", "camera_layout.json")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--names", help="逗號分隔的相機名稱，例 M4_1,M4_2")
    g.add_argument("--module", help="整個模組，逗號分隔，例 M4 或 M4,M5（C1 也可）")
    g.add_argument("--all", action="store_true", help="37 台全列")
    ap.add_argument("-o", "--out", default="-", help="輸出檔（預設印到螢幕）")
    a = ap.parse_args(argv)

    with open(LAYOUT, encoding="utf-8") as f:
        cams = json.load(f)["cameras"]
    by = {c["name"]: c for c in cams}
    if a.all:
        pick = cams
    elif a.module:
        mods = [m.strip() for m in a.module.split(",") if m.strip()]
        bad = [m for m in mods if m not in {c["module"] for c in cams}]
        if bad:
            sys.exit(f"不認得的模組：{', '.join(bad)}（應為 M1…M6 或 C1）")
        pick = [c for c in cams if c["module"] in mods]
    else:
        want = [n.strip() for n in a.names.split(",") if n.strip()]
        bad = [n for n in want if n not in by]
        if bad:
            sys.exit(f"不認得的名稱：{', '.join(bad)}（應為 M1_1…M6_6 或 C1）")
        pick = [by[n] for n in want]
    if not pick:
        sys.exit("沒有選到任何相機")
    doc = {
        "_comment": "相機名稱對照（user_id = 相機 DeviceUserID，一鍵取像寫入的名稱）→ CCD 槽位。由 tools/cam_names/gen_cam_map.py 依 shared/camera_layout.json 產生。",
        "cameras": [{"user_id": c["name"], "cam_id": c["cam_id"], "ccd_id": c["ccd_id"]} for c in pick],
    }
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if a.out == "-":
        sys.stdout.write(text)
    else:
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"寫入 {a.out}：{len(pick)} 筆（{pick[0]['name']}→{pick[0]['ccd_id']} …）")


if __name__ == "__main__":
    main()
