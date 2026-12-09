"""Bộ kit 3D dựng bằng code cho cách dựng hình "Mô phỏng sự việc" (pipeline recon) của Creater Vid.

Không tải asset ngoài: nhà, đường, cây, xe, người nộm không mặt đều sinh từ script. Một bối cảnh dựng một lần, dùng cho
mọi góc máy của phim. Chạy bằng Python của Blender (bpy), không cần cài thêm thư viện.

Một file cảnh của dự án (film/blender/<tên>.py, mẫu: example_street.py cạnh file này):

    import os, sys
    sys.path.insert(0, os.environ["RECONKIT_DIR"])
    import reconkit as rk
    A = rk.cli({"toan_canh": 135, "mo_cua": 135})     # tên cảnh -> số khung (30 fps)
    rk.start(A, day=False)
    ... dựng bối cảnh bằng rk.box / rk.house / rk.tree / rk.Person / rk.suv ...
    if A.shot == "toan_canh":
        rk.camera([(1, (x, y, z), (điểm nhìn)), (A.n, ..., ...)], lens=40, fstop=0.1)
    rk.finish(A)

    "$BLENDER_EXE" -b --factory-startup --python film/blender/<tên>.py -- <cảnh> --frames <thư mục> --still 1,60 --pct 50
    "$BLENDER_EXE" -b --factory-startup --python film/blender/<tên>.py -- <cảnh> --frames <thư mục> --mp4 film/public/blender/<cảnh>.mp4
    ... -- <cảnh> --save film/blender/<tên>.blend       (lưu để người dùng mở bằng tay)

Trục: +Z lên, mặt đất z = 0, đơn vị mét. Nhà và người quay mặt về -Y; đầu xe hướng +X.
"""
import argparse
import math
import os
import random
import subprocess
import sys

import bpy  # có sẵn trong Python của Blender  # may-phu-ok
from mathutils import Vector  # có sẵn trong Python của Blender  # may-phu-ok

S = None            # scene, có sau start()
DAY = False
N = 1
rnd = random.Random(7)
cam = C = None
TREE = None


def cli(shots: dict):
    """Đọc tham số sau dấu `--`. shots = {tên cảnh: số khung}. Trả về args có thêm .n (số khung của cảnh)."""
    ap = argparse.ArgumentParser()
    ap.add_argument("shot", choices=sorted(shots))
    ap.add_argument("--frames", help="thư mục ghi khung PNG")
    ap.add_argument("--still", help="chỉ render các khung này, VD 1,60 (ảnh thử)")
    ap.add_argument("--pct", type=int, default=100, help="phần trăm độ phân giải (ảnh thử: 50)")
    ap.add_argument("--spp", type=int, default=48)
    ap.add_argument("--engine", default="CYCLES", choices=("CYCLES", "EEVEE"))
    ap.add_argument("--size", default="1920x880", help="1920x880 = dải nhìn thấy giữa hai thanh letterbox; 1920x1080 nếu không letterbox")
    ap.add_argument("--save", help="lưu file .blend")
    ap.add_argument("--mp4", help="sau khi render đủ khung thì ghép thành MP4 này (cần ffmpeg: biến FFMPEG hoặc PATH)")
    a = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    a.n = shots[a.shot]
    return a


def start(a, day=False, seed=7, exposure=None):
    """Cảnh trống + cấu hình render (Cycles trên GPU nếu có, AgX, khử nhiễu) + vật liệu + camera."""
    global S, DAY, N, rnd, cam, C, TREE
    DAY, N, rnd, TREE = day, a.n, random.Random(seed), None
    bpy.ops.wm.read_factory_settings(use_empty=True)
    S = bpy.context.scene
    S.frame_start, S.frame_end = 1, N
    S.render.fps = 30
    if a.engine == "CYCLES":
        import addon_utils  # có sẵn trong Python của Blender  # may-phu-ok
        addon_utils.enable("cycles", default_set=True)
        S.render.engine = "CYCLES"
        p = bpy.context.preferences.addons["cycles"].preferences
        gpu = None
        for kind in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):      # máy không có GPU hợp lệ thì render bằng CPU
            try:
                p.compute_device_type = kind
            except TypeError:
                continue
            p.get_devices()
            if any(d.type == kind for d in p.devices):
                gpu = kind
                break
        if gpu:
            for d in p.devices:
                d.use = d.type == gpu
            S.cycles.device = "GPU"
        else:
            S.cycles.device = "CPU"
        print(f"reconkit: Cycles trên {gpu or 'CPU'}")
        S.cycles.samples = a.spp
        S.cycles.use_adaptive_sampling = True
        S.cycles.use_denoising = True
        S.cycles.denoiser = "OPENIMAGEDENOISE"
        S.cycles.denoising_use_gpu = bool(gpu)
        S.cycles.max_bounces = 6
        S.cycles.sample_clamp_indirect = 3
        S.render.use_persistent_data = True
    else:
        S.render.engine = "BLENDER_EEVEE"
        S.eevee.taa_render_samples = a.spp
    w, h = (int(x) for x in a.size.lower().split("x"))
    S.render.resolution_x, S.render.resolution_y = w, h
    S.render.resolution_percentage = a.pct
    S.view_settings.view_transform = "AgX"
    S.view_settings.look = "AgX - Medium High Contrast"
    S.view_settings.exposure = exposure if exposure is not None else (0.35 if DAY else 0.85)
    _materials()
    cam = bpy.data.cameras.new("cam")
    C = bpy.data.objects.new("cam", cam)
    S.collection.objects.link(C)
    S.camera = C
    cam.dof.use_dof = True
    cam.clip_end = 400


# ---------- vật liệu ----------
def mat(name, col, rough=0.75, bump=0.0, scale=40, emit=0.0, metal=0.0, coat=0.0, vary=0.12):
    m = bpy.data.materials.get(name)
    if m:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*col, 1)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    b.inputs["Coat Weight"].default_value = coat
    if emit:
        b.inputs["Emission Color"].default_value = (*col, 1)
        b.inputs["Emission Strength"].default_value = emit
        return m
    if bump or vary:
        tc = nt.nodes.new("ShaderNodeTexCoord")
        nz = nt.nodes.new("ShaderNodeTexNoise")
        nz.inputs["Scale"].default_value = scale
        nz.inputs["Detail"].default_value = 6
        nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
        if vary:
            hs = nt.nodes.new("ShaderNodeHueSaturation")
            hs.inputs["Color"].default_value = (*col, 1)
            mr = nt.nodes.new("ShaderNodeMapRange")
            mr.inputs["To Min"].default_value = 1 - vary * 2
            mr.inputs["To Max"].default_value = 1 + vary * 2
            nt.links.new(nz.outputs[0], mr.inputs["Value"])
            nt.links.new(mr.outputs[0], hs.inputs["Value"])
            nt.links.new(hs.outputs[0], b.inputs["Base Color"])
        if bump:
            bp = nt.nodes.new("ShaderNodeBump")
            bp.inputs["Strength"].default_value = bump
            bp.inputs["Distance"].default_value = 0.03
            nt.links.new(nz.outputs[0], bp.inputs["Height"])
            nt.links.new(bp.outputs[0], b.inputs["Normal"])
    return m


def brick(name, c1, c2):
    m = bpy.data.materials.get(name)
    if m:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    b.inputs["Roughness"].default_value = 0.85
    geo = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    add = nt.nodes.new("ShaderNodeMath")
    com = nt.nodes.new("ShaderNodeCombineXYZ")
    br = nt.nodes.new("ShaderNodeTexBrick")
    nt.links.new(geo.outputs["Object"], sep.inputs[0])
    nt.links.new(sep.outputs[0], add.inputs[0])
    nt.links.new(sep.outputs[1], add.inputs[1])
    nt.links.new(add.outputs[0], com.inputs[0])
    nt.links.new(sep.outputs[2], com.inputs[1])
    nt.links.new(com.outputs[0], br.inputs["Vector"])
    for k, v in (("Scale", 1.0), ("Brick Width", 0.34), ("Row Height", 0.13), ("Mortar Size", 0.012)):
        br.inputs[k].default_value = v
    br.inputs["Color1"].default_value = (*c1, 1)
    br.inputs["Color2"].default_value = (*c2, 1)
    br.inputs["Mortar"].default_value = (0.16, 0.13, 0.11, 1)
    nt.links.new(br.outputs["Color"], b.inputs["Base Color"])
    bp = nt.nodes.new("ShaderNodeBump")
    bp.invert = True
    bp.inputs["Strength"].default_value = 0.7
    bp.inputs["Distance"].default_value = 0.02
    nt.links.new(br.outputs["Fac"] if "Fac" in br.outputs else br.outputs[1], bp.inputs["Height"])
    nt.links.new(bp.outputs[0], b.inputs["Normal"])
    return m


def _materials():
    """Bảng vật liệu dùng chung (biến toàn cục của module: rk.BRICK, rk.CONC…). Vật liệu riêng của phim: rk.mat(...)."""
    global BRICK, BRICK2, TILE, TILE2, WHITE, DOOR, CONC, ROAD, SOIL, GRASS, LEAF, BARK, IRON, PAINT, GLASS, CHROME, RUBBER, CLAY, CLAYW, HAIR, BULB, GLOW, REM, GLOWDIM, DARKW, WARMWALL, HEADL, TAIL
    BRICK = brick("gach", (0.235, 0.098, 0.068), (0.165, 0.066, 0.048))
    BRICK2 = brick("gach2", (0.36, 0.22, 0.13), (0.28, 0.17, 0.10))
    TILE = mat("ngoi", (0.19, 0.06, 0.045), 0.55, 0.3, 25, coat=0.15)
    TILE2 = mat("ngoi2", (0.035, 0.055, 0.07), 0.5, 0.3, 25, coat=0.15)
    WHITE = mat("son_trang", (0.62, 0.58, 0.50), 0.55, 0.1, 30)
    DOOR = mat("cua", (0.20, 0.085, 0.03), 0.45, 0.25, 18, coat=0.3)
    CONC = mat("be_tong", (0.28, 0.265, 0.24), 0.85, 0.5, 22)
    ROAD = mat("duong", (0.022, 0.024, 0.028), 0.33, 0.8, 60, coat=0.25)
    SOIL = mat("dat", (0.035, 0.05, 0.018), 0.95, 0.6, 12)
    GRASS = mat("co", (0.075, 0.125, 0.03), 0.8, vary=0.3, scale=3)
    LEAF = mat("la", (0.055, 0.095, 0.032), 0.8, 0.5, 18, vary=0.25)
    BARK = mat("vo_cay", (0.085, 0.05, 0.03), 0.9, 0.8, 12)
    IRON = mat("sat", (0.02, 0.02, 0.022), 0.45, metal=0.6, vary=0)
    PAINT = mat("son_xe", (0.014, 0.016, 0.02), 0.25, coat=1.0, vary=0)
    GLASS = mat("kinh", (0.01, 0.013, 0.018), 0.05, coat=1.0, vary=0)
    CHROME = mat("crom", (0.55, 0.55, 0.55), 0.2, metal=1, vary=0)
    RUBBER = mat("lop", (0.012, 0.012, 0.012), 0.8, vary=0)
    CLAY = mat("nguoi_nom", (0.045, 0.047, 0.052), 0.65, 0.15, 30)
    CLAYW = mat("nguoi_nom_nu", (0.20, 0.18, 0.165), 0.7, 0.15, 30)
    HAIR = mat("toc", (0.02, 0.015, 0.012), 0.5, 0.3, 40)
    BULB = mat("bong_den", (1.0, 0.55, 0.2), emit=40)
    GLOW = mat("cua_so_sang", (1.0, 0.40, 0.09), emit=0.75 if not DAY else 0.25)
    REM = mat("rem", (0.42, 0.22, 0.10), 0.9, emit=0.0 if DAY else 0.28)
    GLOWDIM = mat("cua_so_mo", (1.0, 0.5, 0.2), emit=0.5 if not DAY else 0.1)
    DARKW = mat("cua_so_toi", (0.02, 0.028, 0.04), 0.08, coat=1.0, vary=0)
    WARMWALL = mat("tuong_trong", (0.62, 0.48, 0.32), 0.8)
    HEADL = mat("den_pha", (1.0, 0.9, 0.72), emit=25)
    TAIL = mat("den_hau", (1.0, 0.03, 0.02), emit=7)


# ---------- hình khối ----------
def link(me, m, par=None, loc=(0, 0, 0), bevel=0.0, smooth=False):
    o = bpy.data.objects.new(me.name, me)
    S.collection.objects.link(o)
    o.location = loc
    if m:
        me.materials.append(m)
    if par:
        o.parent = par
    if bevel:
        b = o.modifiers.new("b", "BEVEL")
        b.width, b.segments, b.limit_method = bevel, 3, "ANGLE"
    if smooth:
        me.shade_smooth()
    return o


def mesh(v, f):
    me = bpy.data.meshes.new("m")
    me.from_pydata([tuple(x) for x in v], [], f)
    me.update()
    return me


def box(x0, x1, y0, y1, z0, z1, m, par=None, bevel=0.015):
    v = [(x, y, z) for z in (z0, z1) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    f = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return link(mesh(v, f), m, par, bevel=bevel)


def prim(kind, m, par=None, loc=(0, 0, 0), scale=(1, 1, 1), rot=(0, 0, 0), **k):
    getattr(bpy.ops.mesh, f"primitive_{kind}_add")(**k)
    o = bpy.context.object
    o.data.materials.append(m)
    o.data.shade_smooth()
    if par:
        o.parent = par
    o.location, o.scale, o.rotation_euler = loc, scale, rot
    return o


def empty(loc=(0, 0, 0), rz=0.0, par=None):
    e = bpy.data.objects.new("e", None)
    S.collection.objects.link(e)
    e.location, e.rotation_euler = loc, (0, 0, rz)
    e.parent = par
    return e


def key(o, path, f, val, idx=-1):
    if idx >= 0:
        getattr(o, path)[idx] = val
    else:
        setattr(o, path, val)
    o.keyframe_insert(path, index=idx, frame=f)


def light(kind, loc, energy, col, size=0.2, par=None, rot=(0, 0, 0), **k):
    L = bpy.data.lights.new("l", kind)
    L.energy, L.color = energy, col
    if kind == "AREA":
        L.size = size
    elif kind != "SUN":
        L.shadow_soft_size = size
    for a, v in k.items():
        setattr(L, a, v)
    o = bpy.data.objects.new("l", L)
    S.collection.objects.link(o)
    o.location, o.rotation_euler, o.parent = loc, rot, par
    return o


# ---------- nhà ----------
def hip_roof(par, x0, x1, y0, y1, z, h, m, rows=13):
    """Mái bốn dốc lợp từng hàng ngói gối nhau; mỗi hàng là một dải, mép dưới nhô lên."""
    d = min(x1 - x0, y1 - y0) / 2
    v, f = [], []
    for k in range(rows):
        a, b = k / rows, (k + 1.12) / rows
        b = min(b, 1)
        ring = []
        for t, up in ((a, 0.045), (b, 0.0)):
            q = [(x0 + d * t, y0 + d * t), (x1 - d * t, y0 + d * t), (x1 - d * t, y1 - d * t), (x0 + d * t, y1 - d * t)]
            ring.append([(x, y, z + h * t + up) for x, y in q])
        for i in range(4):
            p0, p1 = Vector(ring[0][i]), Vector(ring[0][(i + 1) % 4])
            q0, q1 = Vector(ring[1][i]), Vector(ring[1][(i + 1) % 4])
            n = max(2, int((p1 - p0).length / 0.11))
            s = len(v)
            for j in range(n + 1):                      # sóng ngói theo chiều ngang
                w = 0.022 * (1 + math.cos(j * math.pi)) / 2
                a1, b1 = p0.lerp(p1, j / n), q0.lerp(q1, j / n)
                v += [(a1.x, a1.y, a1.z + w - 0.045), (a1.x, a1.y, a1.z + w), (b1.x, b1.y, b1.z + w)]
            for j in range(n):
                c = s + j * 3
                f += [(c, c + 3, c + 4, c + 1), (c + 1, c + 4, c + 5, c + 2)]
    link(mesh(v, f), m, par)
    # nóc
    ridge = [((x0 + d, (y0 + y1) / 2), (x1 - d, (y0 + y1) / 2))] if (x1 - x0) >= (y1 - y0) else []
    for (ax, ay), (bx, by) in ridge:
        prim("cylinder", m, par, ((ax + bx) / 2, ay, z + h + 0.02), rot=(0, math.pi / 2, 0), radius=0.11, depth=bx - ax + 0.2)
    for cx, cy, sx, sy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x1, y1, -1, -1), (x0, y1, 1, -1)):
        a1, b1 = Vector((cx, cy, z + 0.03)), Vector((cx + sx * d, cy + sy * d, z + h + 0.03))
        o = prim("cylinder", m, par, (a1 + b1) / 2, radius=0.09, depth=(b1 - a1).length, vertices=16)
        o.rotation_euler = (b1 - a1).to_track_quat("Z", "Y").to_euler()


def window(par, x0, x1, z0, z1, y, glow):
    box(x0, x1, y + 0.10, y + 0.12, z0, z1, glow, par, 0)
    if glow is GLOW:                                  # rèm hai bên
        w = (x1 - x0) * 0.2
        for k in range(4):
            for a in (x0 + k * w / 4, x1 - (k + 1) * w / 4):
                box(a, a + w / 4, y + 0.06 + 0.02 * (k % 2), y + 0.095, z0, z1, REM, par, 0)
    for a, b, c, d in ((x0 - 0.07, x1 + 0.07, z1, z1 + 0.09), (x0 - 0.12, x1 + 0.12, z0 - 0.1, z0),
                       (x0 - 0.07, x0, z0, z1), (x1, x1 + 0.07, z0, z1), ((x0 + x1) / 2 - 0.025, (x0 + x1) / 2 + 0.025, z0, z1),
                       (x0, x1, (z0 + z1) / 2 - 0.025, (z0 + z1) / 2 + 0.025)):
        box(a, b, y - 0.05, y + 0.09, c, d, WHITE, par)


def wall_with_holes(par, x0, x1, y, z1, holes, m):
    xs = sorted({x0, x1, *[h[0] for h in holes], *[h[1] for h in holes]})
    for a, b in zip(xs, xs[1:]):
        hs = [h for h in holes if h[0] <= a and h[1] >= b]
        if not hs:
            box(a, b, y, y + 0.2, 0, z1, m, par, 0)
        for h in hs:
            if h[2] > 0:
                box(a, b, y, y + 0.2, 0, h[2], m, par, 0)
            box(a, b, y, y + 0.2, h[3], z1, m, par, 0)


def house(loc, rz=0.0, hero=False, m=None, tile=None, lit=False):
    """Nhà gạch một tầng mái ngói. hero=True: có sảnh bên trong, cánh cửa xoay được và đèn sảnh.
    Trả về (gốc, bản lề cửa, đèn sảnh); nhà thường trả (gốc, None, None)."""
    m, tile = m or BRICK, tile or TILE
    e = empty(loc, rz)
    x0, x1, dep, H = -4.4, 4.4, 6.4, 2.75
    holes = [(-3.4, -1.6, 0.95, 2.15), (0.1, 1.1, 0.0, 2.12), (2.0, 3.6, 0.95, 2.15)]
    wall_with_holes(e, x0, x1, 0, H, holes, m)
    for a, b, c, d in ((x0, x0 + 0.2, 0.2, dep), (x1 - 0.2, x1, 0.2, dep), (x0, x1, dep, dep + 0.2)):
        box(a, b, c, d, 0, H, m, e, 0)
    box(x0 - 0.45, x1 + 0.45, -0.45, dep + 0.65, H, H + 0.14, WHITE, e, 0.02)
    hip_roof(e, x0 - 0.5, x1 + 0.5, -0.5, dep + 0.7, H + 0.14, 1.75, tile)
    g = GLOW if (hero or lit) else DARKW
    window(e, *holes[0], 0, g)
    window(e, *holes[2], 0, g)
    for a, b, c, d in ((0.02, 0.1, 0, 2.2), (1.1, 1.18, 0, 2.2), (0.02, 1.18, 2.12, 2.22)):
        box(a, b, -0.04, 0.14, c, d, WHITE, e)
    box(-0.5, 1.7, -1.3, 0, -0.02, 0.14, CONC, e, 0.02)
    box(-0.25, 1.45, -1.7, -1.3, -0.02, 0.07, CONC, e, 0.02)
    # mái hiên nhỏ
    box(-0.55, 1.75, -1.25, 0, 2.48, 2.58, WHITE, e, 0.02)
    for px in (-0.45, 1.6):
        box(px, px + 0.1, -1.2, -1.1, 0.14, 2.5, WHITE, e, 0.015)
    if not hero:
        box(0.1, 1.1, 0.08, 0.13, 0, 2.12, DOOR, e, 0.01)
        return e, None, None
    # trong nhà: sảnh ấm
    box(-0.6, 1.9, 2.9, 3.0, 0, 2.6, WARMWALL, e, 0)
    box(-0.7, -0.6, 0.2, 3, 0, 2.6, WARMWALL, e, 0)
    box(1.9, 2.0, 0.2, 3, 0, 2.6, WARMWALL, e, 0)
    box(-0.7, 2.0, 0.2, 3, 2.55, 2.65, WARMWALL, e, 0)
    box(-0.7, 2.0, 0.1, 3, 0.0, 0.14, DOOR, e, 0)
    box(0.95, 1.6, 2.86, 2.9, 1.2, 1.75, DOOR, e, 0.01)
    # cánh cửa xoay quanh bản lề trái
    hinge = empty((0.1, 0.06, 0), par=e)
    box(0, 1.0, 0, 0.06, 0.14, 2.12, DOOR, hinge, 0.012)
    for zx in (0.35, 1.25):
        for xx in (0.12, 0.55):
            box(xx, xx + 0.33, -0.02, 0, zx, zx + 0.68, DOOR, hinge, 0.018)
    prim("uv_sphere", CHROME, hinge, (0.9, -0.05, 1.1), radius=0.045)
    prim("uv_sphere", mat("so_nha", (0.5, 0.38, 0.15), 0.3, metal=1, vary=0), hinge, (0.5, -0.03, 1.72), radius=0.03)
    prim("uv_sphere", BULB if not DAY else WHITE, e, (0.6, -0.6, 2.4), radius=0.075)
    box(-0.1, 1.3, -1.0, -0.35, 0.14, 0.17, mat("tham", (0.12, 0.07, 0.03), 0.95, 0.8, 60), e, 0.01)
    for px in (-0.2, 1.4):
        prim("cone", mat("chau", (0.32, 0.12, 0.06), 0.8, 0.3, 20), e, (px, -0.85, 0.32), radius1=0.13, radius2=0.19, depth=0.36)
        for _ in range(12):
            a = rnd.random() * 6.28
            prim("ico_sphere", LEAF, e, (px + 0.14 * math.cos(a), -0.85 + 0.14 * math.sin(a), 0.56 + rnd.random() * 0.25),
                 radius=0.10, subdivisions=2)
    if not DAY:
        light("POINT", (0.6, -0.6, 2.28), 26, (1.0, 0.56, 0.22), 0.06, e)
    hall = light("AREA", (0.65, 1.6, 2.5), 0 if DAY else 70, (1.0, 0.62, 0.28), 1.2, e)
    return e, hinge, hall


def tree(x, y, s=1.0):
    """Cây kiểu mô hình: thân + cụm cầu lá (dùng chung mesh)."""
    global TREE
    if TREE is None:
        parts = []
        for i in range(34):
            a, r, h = rnd.random() * 6.28, rnd.random() ** 0.5 * 1.25, rnd.random()
            rr = r * (1.15 - abs(h - 0.4))
            o = prim("ico_sphere", LEAF, None, (rr * math.cos(a), rr * math.sin(a), 2.0 + h * 2.0), radius=0.42 + rnd.random() * 0.25, subdivisions=3)
            for v in o.data.vertices:
                v.co *= 1 + (rnd.random() - 0.5) * 0.24
            parts.append(o)
        parts.append(prim("cone", BARK, None, (0, 0, 1.2), radius1=0.2, radius2=0.09, depth=2.6))
        bpy.ops.object.select_all(action="DESELECT")
        for o in parts:
            o.select_set(True)
        bpy.context.view_layer.objects.active = parts[0]
        bpy.ops.object.join()
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        TREE = parts[0].data
        bpy.data.objects.remove(parts[0])
    o = bpy.data.objects.new("cay", TREE)
    S.collection.objects.link(o)
    o.location, o.scale, o.rotation_euler = (x, y, 0), (s, s, s), (0, 0, rnd.random() * 6)


def bush(x, y, s=0.45):
    for _ in range(9):
        prim("ico_sphere", LEAF, None, (x + rnd.uniform(-s, s), y + rnd.uniform(-s, s) * 0.6, s * 0.4 + rnd.random() * s * 0.6),
             radius=s * rnd.uniform(0.4, 0.62), subdivisions=2)


def lamp(x, y, side=-1, on=True):
    prim("cylinder", IRON, None, (x, y, 2.3), radius=0.05, depth=4.6)
    prim("cylinder", IRON, None, (x, y, 0.15), radius=0.12, depth=0.3)
    prim("cylinder", IRON, None, (x, y + side * 0.5, 4.6), radius=0.035, depth=1.0, rot=(math.pi / 2, 0, 0))
    prim("uv_sphere", IRON, None, (x, y + side * 1.0, 4.62), (1, 1.6, 0.5), radius=0.17)
    if on and not DAY:
        prim("uv_sphere", BULB, None, (x, y + side * 1.0, 4.53), (1, 1.5, 0.35), radius=0.13)
        light("SPOT", (x, y + side * 1.0, 4.4), 1500, (1.0, 0.48, 0.14), 0.12, spot_size=2.3, spot_blend=0.8)


def grass(x0, x1, y0, y1, dens=420):
    v, f = [], []
    for _ in range(int((x1 - x0) * (y1 - y0) * dens)):
        x, y, a, h = rnd.uniform(x0, x1), rnd.uniform(y0, y1), rnd.random() * 6.28, rnd.uniform(0.05, 0.14)
        dx, dy, s = 0.011 * math.cos(a), 0.011 * math.sin(a), len(v)
        v += [(x - dx, y - dy, 0.0), (x + dx, y + dy, 0.0), (x + rnd.uniform(-0.05, 0.05), y + rnd.uniform(-0.05, 0.05), h)]
        f.append((s, s + 1, s + 2))
    link(mesh(v, f), GRASS)


def fence(x0, x1, y):
    box(x0, x1, y - 0.1, y + 0.1, 0, 0.55, BRICK2, None, 0.02)
    box(x0 - 0.04, x1 + 0.04, y - 0.14, y + 0.14, 0.55, 0.62, CONC, None, 0.015)


# ---------- SUV ----------
def suv(loc, rz):
    """Đầu xe hướng +X. Hai khối loft: thân và cabin (kính)."""
    e = empty(loc, rz)

    def loft(secs, m, bevel, cab=False):
        v, f = [], []
        for x, w, z0, z1, wt in secs:
            v += [(x, -w, z0), (x, w, z0), (x, w * 1.0, (z0 + z1) / 2), (x, wt, z1), (x, -wt, z1), (x, -w * 1.0, (z0 + z1) / 2)]
        for i in range(len(secs) - 1):
            for j in range(6):
                a, b = i * 6 + j, i * 6 + (j + 1) % 6
                f.append((a, b, b + 6, a + 6))
        f += [tuple(range(5, -1, -1)), tuple(range(len(v) - 6, len(v)))]
        o = link(mesh(v, f), m, e, bevel=bevel, smooth=False)
        s = o.modifiers.new("s", "SUBSURF")
        s.levels = s.render_levels = 2
        o.data.shade_smooth()
        return o
    loft([(-2.35, 0.82, 0.48, 1.0, 0.8), (-2.2, 0.92, 0.36, 1.1, 0.88), (-1.0, 0.95, 0.34, 1.13, 0.9), (0.6, 0.95, 0.34, 1.1, 0.9),
          (1.1, 0.94, 0.34, 1.06, 0.88), (2.05, 0.9, 0.38, 0.95, 0.82), (2.32, 0.8, 0.46, 0.84, 0.72)], PAINT, 0.04)
    loft([(-2.2, 0.82, 1.0, 1.12, 0.8), (-2.0, 0.82, 1.0, 1.62, 0.7), (-0.9, 0.84, 1.0, 1.72, 0.70), (0.1, 0.84, 1.0, 1.68, 0.68),
          (0.95, 0.82, 1.0, 1.12, 0.78), (1.1, 0.8, 1.0, 1.06, 0.76)], GLASS, 0.02)
    box(-1.85, 0.12, -0.62, 0.62, 1.66, 1.73, PAINT, e, 0.05)
    for sy in (-1, 1):
        prim("cylinder", CHROME, e, (-0.85, sy * 0.6, 1.77), rot=(0, math.pi / 2, 0), radius=0.022, depth=1.9)
        for px in (-0.9, 0.15):
            box(px, px + 0.16, sy * 0.955 - 0.02, sy * 0.955 + 0.02, 0.88, 0.91, CHROME, e, 0.008)
        box(0.65, 0.8, sy * 0.98 - 0.09, sy * 0.98 + 0.09, 1.08, 1.22, PAINT, e, 0.03)
        box(1.9, 2.335, sy * 0.52 - 0.15, sy * 0.52 + 0.15, 0.66, 0.76, HEADL, e, 0.02)
        box(-2.40, -2.05, sy * 0.62 - 0.15, sy * 0.62 + 0.15, 0.82, 0.95, TAIL, e, 0.02)
    box(2.1, 2.33, -0.34, 0.34, 0.54, 0.75, IRON, e, 0.02)
    box(-2.37, -2.3, -0.26, 0.26, 0.6, 0.72, WHITE, e, 0.01)
    wheels = []
    for x in (-1.42, 1.42):
        for sy in (-1, 1):
            # hốc bánh tối phía sau lốp để bánh tách khỏi thân xe
            prim("cylinder", RUBBER, e, (x, sy * 0.79, 0.4), rot=(math.pi / 2, 0, 0), radius=0.43, depth=0.33)
            w = empty((x, sy * 0.90, 0.36), par=e)
            prim("torus", RUBBER, w, rot=(math.pi / 2, 0, 0), major_radius=0.27, minor_radius=0.105)
            prim("cylinder", CHROME, w, (0, sy * 0.02, 0), rot=(math.pi / 2, 0, 0), radius=0.2, depth=0.1)
            for k in range(5):
                a = k * 2 * math.pi / 5
                o = box(-0.03, 0.03, -0.03, 0.03, 0.03, 0.19, IRON, w, 0.01)
                o.location = (0, sy * 0.07, 0)
                o.rotation_euler = (0, a, 0)
            wheels.append(w)
    heads = []
    for sy in (-1, 1):
        heads.append(light("SPOT", (2.45, sy * 0.58, 0.78), 1100, (1.0, 0.86, 0.62), 0.06, e, (0, math.radians(-85), 0), spot_size=0.9, spot_blend=0.7))
    light("POINT", (-2.6, 0, 0.8), 14, (1, 0.05, 0.03), 0.2, e)
    return e, wheels, heads


# ---------- người nộm không mặt ----------
def limb(par, r0, r1, length, m):
    """Đoạn chi thuôn, gốc ở khớp trên, hướng xuống."""
    o = prim("cone", m, par, (0, 0, -length / 2), radius1=r1, radius2=r0, depth=length, vertices=24, end_fill_type="NOTHING")
    prim("uv_sphere", m, par, (0, 0, 0), radius=r0)
    prim("uv_sphere", m, par, (0, 0, -length), radius=r1)
    return o


class Person:
    def __init__(self, loc, rz, woman=False, hood=False, h=1.0, child=False):
        m = CLAYW if woman or child else CLAY
        self.e = empty(loc, rz)                       # mặt hướng -Y cục bộ
        self.e.scale = (h, h, h)
        w = 0.15 if woman else 0.2
        prim("uv_sphere", m, self.e, (0, 0, 1.17), (w, 0.115, 0.30), radius=1)
        prim("uv_sphere", m, self.e, (0, 0, 1.33), (w * 1.12, 0.12, 0.14), radius=1)
        prim("uv_sphere", m, self.e, (0, 0, 0.93), (0.155, 0.125, 0.15), radius=1)
        prim("cylinder", m, self.e, (0, 0, 1.48), radius=0.045, depth=0.14)
        for sx in (-1, 1):
            prim("uv_sphere", m, self.e, (sx * w * 0.95, 0, 1.36), (0.085, 0.08, 0.085), radius=1)
            prim("uv_sphere", m, self.e, (sx * 0.085, 0, 0.87), (0.095, 0.1, 0.1), radius=1)
        if woman:
            prim("cone", m, self.e, (0, 0, 0.79), (1, 0.85, 1), radius1=0.22, radius2=0.14, depth=0.44)
        if hood:
            prim("torus", m, self.e, (0, 0.02, 1.45), (1, 0.9, 1.2), major_radius=0.10, minor_radius=0.05)
        parts = [c for c in self.e.children if c.type == "MESH"]
        bpy.ops.object.select_all(action="DESELECT")
        for c in parts:
            c.select_set(True)
        bpy.context.view_layer.objects.active = parts[0]
        bpy.ops.object.join()
        rm = parts[0].modifiers.new("r", "REMESH")
        rm.mode, rm.use_smooth_shade = "VOXEL", True
        rm.voxel_size = 0.012 / 0.15
        sm = parts[0].modifiers.new("s", "SMOOTH")
        sm.factor, sm.iterations = 0.5, 12
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        rm.voxel_size = 0.012
        self.head = empty((0, 0, 1.6), par=self.e)
        prim("uv_sphere", m, self.head, (0, 0, 0.02), (0.095, 0.112, 0.128), radius=1)
        if hood:
            prim("uv_sphere", m, self.head, (0, 0.035, 0.015), (0.125, 0.135, 0.16), radius=1)
        if woman:
            prim("uv_sphere", HAIR, self.head, (0, 0.04, 0.035), (0.115, 0.105, 0.13), radius=1)
            prim("uv_sphere", HAIR, self.head, (0, 0.07, -0.11), (0.105, 0.065, 0.19), radius=1)
        self.hip, self.knee, self.arm, self.elb = [], [], [], []
        for s in (-1, 1):
            hp = empty((s * 0.085, 0, 0.9), par=self.e)
            limb(hp, 0.085, 0.06, 0.43, m)
            kn = empty((0, 0, -0.43), par=hp)
            limb(kn, 0.06, 0.04, 0.4, m)
            prim("uv_sphere", m, kn, (0, -0.06, -0.43), (0.05, 0.13, 0.045), radius=1)
            ar = empty((s * (w + 0.035), 0, 1.36), par=self.e)
            ar.rotation_euler = (0, s * -0.1, 0)
            limb(ar, 0.06, 0.042, 0.3, m)
            el = empty((0, 0, -0.3), par=ar)
            limb(el, 0.042, 0.032, 0.26, m)
            prim("uv_sphere", m, el, (0, 0, -0.31), (0.035, 0.045, 0.06), radius=1)
            el.rotation_euler = (-0.25, 0, 0)
            self.hip.append(hp), self.knee.append(kn), self.arm.append(ar), self.elb.append(el)

    def walk(self, f0, f1, p0, p1, stride=0.68):
        """Đi từ p0 tới p1 giữa hai khung; chu kỳ bước tính từ quãng đường nên chân không trượt."""
        d = (Vector(p1) - Vector(p0))
        self.e.rotation_euler[2] = math.atan2(d.x, -d.y)
        dist = d.length
        for f in range(f0, f1 + 1, 2):
            t = (f - f0) / (f1 - f0)
            u = t * t * (3 - 2 * t) * 0.35 + t * 0.65
            ph = u * dist / stride * math.pi
            fade = min(1, t * 8, (1 - t) * 8)
            p = Vector(p0) + d * u
            self.e.location = (p.x, p.y, p.z - 0.022 * fade * abs(math.sin(ph)))
            self.e.keyframe_insert("location", frame=f)
            for i, s in enumerate((0, math.pi)):
                key(self.hip[i], "rotation_euler", f, -0.46 * fade * math.sin(ph + s), 0)
                key(self.knee[i], "rotation_euler", f, 0.75 * fade * max(0, math.cos(ph + s)), 0)
                key(self.arm[i], "rotation_euler", f, 0.36 * fade * math.sin(ph + s), 0)
        self.e.keyframe_insert("rotation_euler", frame=f0)


# ---------- trời, đất, camera, xuất ----------
def world(sky=None, strength=None, sun=None):
    """Trời và mặt trời/trăng theo DAY. sun = (năng lượng, màu, góc nghiêng độ, góc quay độ) nếu muốn tự đặt."""
    W = bpy.data.worlds.new("w")
    S.world = W
    W.use_nodes = True
    bg = W.node_tree.nodes["Background"]
    if DAY:
        bg.inputs[0].default_value, bg.inputs[1].default_value = (*(sky or (0.62, 0.50, 0.46)), 1), strength or 0.55
        e, col, tilt, turn = sun or (4.2, (1.0, 0.60, 0.30), 62, -48)
        light("SUN", (0, 0, 20), e, col, rot=(math.radians(tilt), 0, math.radians(turn)), angle=0.03)
    else:
        bg.inputs[0].default_value, bg.inputs[1].default_value = (*(sky or (0.05, 0.10, 0.22)), 1), strength or 0.42
        e, col, tilt, turn = sun or (0.55, (0.38, 0.55, 1.0), 48, 38)
        light("SUN", (0, 0, 20), e, col, rot=(math.radians(tilt), 0, math.radians(turn)), angle=0.05)


def ground(size=90, m=None):
    box(-size, size, -size, size, -0.3, -0.03, m or SOIL, None, 0)


def road(x0, x1, y0, y1, kerb=1.8):
    """Đường nhựa chạy theo trục X giữa y0 và y1, hai vỉa hè rộng `kerb`; vỉa phía +Y có khe lát."""
    box(x0, x1, y0, y1 + 0.05, -0.06, -0.012, ROAD, None, 0)
    box(x0, x1, y1 - 0.05, y1 + kerb, -0.1, 0.035, CONC, None, 0.02)
    box(x0, x1, y0 - kerb, y0, -0.1, 0.035, CONC, None, 0.02)
    for i in range(int(x0 / 1.5), int(x1 / 1.5) + 1):
        box(i * 1.5 - 0.008, i * 1.5 + 0.008, y1 - 0.05, y1 + kerb, 0.03, 0.037, SOIL, None, 0)


def headlights(heads, keys):
    """Bật/tắt đèn pha của rk.suv: keys = [(khung, 0..1)]."""
    sk = HEADL.node_tree.nodes["Principled BSDF"].inputs["Emission Strength"]
    for f, v in keys:
        for h in heads:
            key(h.data, "energy", f, 1100 * v)
        sk.default_value = 25 * v
        sk.keyframe_insert("default_value", frame=f)


def finish(a):
    """Lưu .blend (--save), render ảnh thử (--still) hoặc cả cảnh (--frames), ghép MP4 (--mp4)."""
    if a.save:
        os.makedirs(os.path.dirname(os.path.abspath(a.save)), exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(a.save))
    S.render.image_settings.file_format = "PNG"
    if not a.frames:
        return
    os.makedirs(a.frames, exist_ok=True)
    if a.still:
        for n in a.still.split(","):
            S.frame_set(int(n))
            S.render.filepath = os.path.join(a.frames, f"{a.shot}_{int(n):04d}.png")
            bpy.ops.render.render(write_still=True)
        return
    S.render.filepath = os.path.join(a.frames, "f_####")
    bpy.ops.render.render(animation=True)
    if a.mp4:
        os.makedirs(os.path.dirname(os.path.abspath(a.mp4)), exist_ok=True)
        ff = os.environ.get("FFMPEG") or "ffmpeg"
        subprocess.run([ff, "-v", "error", "-y", "-framerate", "30", "-i", os.path.join(a.frames, "f_%04d.png"),
                        "-c:v", "libx264", "-crf", "14", "-preset", "slow", "-pix_fmt", "yuv420p", a.mp4], check=True)
        print("reconkit: đã ghép", a.mp4)


def camera(keys, lens, fstop, sway=0.0):
    """keys = [(khung, vị trí, điểm nhìn)]; lấy nét ở điểm nhìn. fstop rất nhỏ cho cảm giác mô hình thu nhỏ."""
    cam.lens = lens
    cam.dof.aperture_fstop = fstop
    for f in range(1, N + 1, 2):
        for (a, p0, t0), (b, p1, t1) in zip(keys, keys[1:]):
            if a <= f <= b or b == keys[-1][0] and f > b:
                u = min(1, (f - a) / (b - a))
                u = u * u * u * (u * (6 * u - 15) + 10)
                p, t = Vector(p0).lerp(Vector(p1), u), Vector(t0).lerp(Vector(t1), u)
        p = p + Vector((math.sin(f / 23), 0, math.sin(f / 31 + 1))) * sway
        C.location = p
        C.rotation_euler = (t - p).to_track_quat("-Z", "Y").to_euler()
        cam.dof.focus_distance = (t - p).length
        C.keyframe_insert("location", frame=f)
        C.keyframe_insert("rotation_euler", frame=f)
        cam.dof.keyframe_insert("focus_distance", frame=f)


def drive(car, wheels, f0, f1, x0, x1, y, ease_out):
    for f in range(f0, f1 + 1):
        t = (f - f0) / (f1 - f0)
        u = 1 - (1 - t) ** 2.2 if ease_out else t ** 2
        x = x0 + (x1 - x0) * u
        car.location = (x, y, 0)
        car.keyframe_insert("location", frame=f)
        for w in wheels:
            key(w, "rotation_euler", f, (x - x0) / 0.375, 1)
