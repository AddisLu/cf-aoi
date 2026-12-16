import sys, json
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import six_cam_trigger as m, cam_setup as cs
rig = m.CameraRig(); rig.open()
try:
    print("names", rig.names, rig.mode, rig.ip_fixes)
    r = cs.run_job(rig, dict(kind="read"))
    for nm in rig.names:
        d = r["data"][nm]; idn = d["id"]; p = d["params"]
        print(nm, idn["model"], idn["serial"], idn["mac"], idn["ip"], "persist", idn["persistent_ip"], idn["persistent_mask"], idn["persistent_on"], "dhcp", idn["dhcp_on"], idn["iface"], idn["iface_net"],
              "| exp", p["exposure"] and p["exposure"]["value"], "gain", p["gain"] and p["gain"]["value"], "rate", p["rate"] and p["rate"]["value"], "res", p["resulting_rate"], "h", p["height"] and p["height"]["value"])
    print("others", r["data"]["_others"])
    rows = [dict(cam=nm, name=nm, ip=r["data"][nm]["id"]["persistent_ip"], iface_net=r["data"][nm]["id"]["iface_net"]) for nm in rig.names]
    print("validate current", cs.validate_identity(rows, others=r["data"]["_others"]))
    # 套用「同樣的值」（不改變）：apply 只寫有變的 → 這裡直接測 set_param 讀回
    cam = rig.cams[0]; inf = cs.param_info(cam, "exposure"); print("exp info", inf)
    rig.cams.StopGrabbing(); print("set same", cs.set_param(cam, "exposure", inf["value"])); rig.set_frames(rig.frames)
    e = cs.run_job(rig, dict(kind="export_pfs", folder="/tmp/claude-1000/-home-user-Addis/136b7020-3a52-4839-9b4c-19afc419f141/scratchpad", speed=106, frames=5)); print(e["msg"])
    rig.set_frames(5)
    s = rig.shoot()
    print({k: (v.shape if v is not None else None) for k, v in s["images"].items()}, s["errors"])
    for nm, h in s["health"].items(): print(nm, cs.health_text(h), h)
finally:
    rig.close()
