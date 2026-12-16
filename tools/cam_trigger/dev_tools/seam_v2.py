import sys, json, cv2, time
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import ruler_analysis as ra
D = sys.argv[1]
a = json.load(open(D + "/analysis.json"))
order = a["order"]; s = a["settings"]
im = {n: cv2.imread(f"{D}/{n}.png", 0) for n in order}
lr = {n: 12195.12 for n in order}
t = time.time()
res = ra.analyze_rig(im, order, speed_mm_s=s.get("speed_mm_s") or 106, line_rates=lr, ref=a.get("ref"))
print("time", round(time.time() - t, 1))
for p in res["pairs"]:
    print(p["a"], p["b"], "ncc %.2f" % p["ncc"], "ov %.1f" % p["ov_img_px"], "dy", p.get("dy_img"),
          "coarse", p.get("coarse_match"), "blurry", p.get("blurry"), "scale %.4f" % p.get("y_scale", float("nan")),
          "comp", p.get("y_scale_comp"), "acc", p.get("accel"), {k: round(v, 1) for k, v in p.get("sharp", {}).items()})
