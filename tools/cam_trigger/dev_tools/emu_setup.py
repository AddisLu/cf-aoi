import os, sys, json, tempfile
os.environ["CAM_DEVICE_CLASS"] = "BaslerCamEmu"; os.environ["PYLON_CAMEMU"] = "3"
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import six_cam_trigger as m, cam_setup as cs
rig = m.CameraRig(); rig.open()
print("names", rig.names, "mode", rig.mode)
print("info", json.dumps(rig.info[rig.names[0]], default=str)[:400])
r = cs.run_job(rig, dict(kind="read"))
print("read", r["msg"], {k: {kk: (vv or {}).get("value") if isinstance(vv, dict) else vv for kk, vv in v["params"].items()} for k, v in r["data"].items() if not k.startswith("_")})
nm = rig.names[0]
r = cs.run_job(rig, dict(kind="apply", values={n: dict(exposure=3000, height=200) for n in rig.names}))
print("apply", r["msg"]); print("heights", rig.heights)
d = tempfile.mkdtemp()
r = cs.run_job(rig, dict(kind="export_pfs", folder=d, speed=106, frames=1)); print("export", r["msg"])
pf = [os.path.join(d, f) for f in os.listdir(d)][0]
r = cs.run_job(rig, dict(kind="load_pfs", path=pf)); print("load", r.get("msg"), r.get("error"))
r = cs.run_job(rig, dict(kind="save_userset")); print("save", r.get("msg"))
r = cs.run_job(rig, dict(kind="write_identity", rows=[dict(cam=nm, name="X_1", ip="192.168.6.1")])); print("ident", r.get("msg"), r.get("error"))
s = rig.shoot(); print("shoot", {k: (v.shape if v is not None else None) for k, v in s["images"].items()}, s["errors"])
print("health", s["health"][nm], cs.health_text(s["health"][nm]))
rows = [dict(cam="A", name="M1_1", ip="192.168.6.1", iface_net="192.168.6.0/24"), dict(cam="B", name="M1_1", ip="192.168.7.300", iface_net="192.168.7.0/24"), dict(cam="C", name="M1 3", ip="192.168.5.1", iface_net="192.168.9.0/24")]
print(cs.validate_identity(rows, others=["192.168.6.1"], host_addrs=[]))
print(cs.suggest_ip("169.254.1.2", "192.168.8.0/24", {"192.168.8.1"}), cs.pfs_name("raL8192-12gm", 5, 70, 12195.1, 106))
rig.close()
