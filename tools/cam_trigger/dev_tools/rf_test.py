import sys, json, cv2, numpy as np
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import ruler_analysis as ra
D = sys.argv[1]
a = json.load(open(D + "/analysis.json")); cs = a["cams"]; cs = cs if isinstance(cs, list) else list(cs.values())
for c in sorted(cs, key=lambda c: c["name"]):
    im = cv2.imread(f"{D}/{c['name']}.png", 0)
    fb = ra.find_band(im); band = fb[0] if fb else (0, 0)
    r = ra.ruler_focus(im, band)
    print(c["name"], band, "整體 %.0f (%.2f px)  左 %.0f 右 %.0f" % (r["overall"], r["width_all"], r["left"], r["right"]), " ".join("%3.0f" % v for v in r["score"]))
