"""Mẫu dùng reconkit: một con phố ngoại ô với năm cảnh (toàn cảnh từ trên, mở cửa, buổi chiều, xe tới, người tới cửa).
Chép file này vào film/blender/ của dự án rồi sửa bối cảnh và các cảnh theo hồ sơ sự việc của phim.

  "$BLENDER_EXE" -b --factory-startup --python example_street.py -- mo_cua --frames <thư mục> --still 110 --pct 50
"""
import math
import os
import sys

sys.path.insert(0, os.environ.get("RECONKIT_DIR") or os.path.dirname(os.path.abspath(__file__)))
import reconkit as rk  # noqa: E402

A = rk.cli({"tren_cao": 135, "mo_cua": 135, "chieu": 206, "xe_den": 195, "truoc_cua": 284})
N = A.n
rk.start(A, day=A.shot == "chieu")

# ---------- bối cảnh: dựng một lần, mọi cảnh dùng chung ----------
rk.ground()
rk.road(-60, 60, -16.4, -8.9)
HERO, HINGE, HALL = rk.house((0, 0, 0), hero=True)
rk.box(0.0, 1.2, -7.1, -1.7, -0.05, 0.03, rk.CONC, None, 0.02)               # lối vào
rk.box(5.3, 8.2, -7.6, 4, -0.05, 0.025, rk.CONC, None, 0.02)                 # đường xe vào
rk.fence(-6.6, -0.25, -6.6)
rk.fence(1.45, 5.1, -6.6)
for x in (-6.5, -3.6, -0.5, 1.7, 4.9):
    rk.box(x - 0.17, x + 0.17, -6.77, -6.43, 0, 0.8, rk.BRICK2, None, 0.02)
rk.grass(-6.6, -0.05, -6.4, -0.1, 520)
rk.grass(1.25, 5.2, -6.4, -0.1, 520)
rk.grass(-6.6, -4.6, 0, 6, 250)
for x in (-3.9, -3.0, -2.1, -1.2, 2.2, 3.1, 4.0):
    rk.bush(x, -0.55, 0.34)
for k, x in enumerate((-30, -15, 17, 32)):
    rk.house((x, 0.5 * (k % 2), 0), m=(rk.BRICK2, rk.BRICK)[k % 2], tile=(rk.TILE2, rk.TILE)[k % 2])
    rk.box(x + 5.3, x + 8, -7.6, 4, -0.05, 0.025, rk.CONC, None, 0.02)
    rk.fence(x - 6.2, x + 5, -6.6)
    rk.grass(x - 6.2, x + 5, -6.4, -0.1, 130)
for k, x in enumerate((-36, -22, -8, 7, 21, 36)):
    rk.house((x, -25, 0), math.pi, m=(rk.BRICK, rk.BRICK2)[k % 2], tile=(rk.TILE, rk.TILE2)[k % 2], lit=(k == 4))
    rk.fence(x - 5, x + 5, -18.8)
    rk.house((x + 4, 20, 0), m=(rk.BRICK2, rk.BRICK)[k % 2], tile=(rk.TILE2, rk.TILE)[k % 2], lit=(k == 1))
for x, y, s in ((-6.2, -4.5, 0.85), (9.4, -2, 1.0), (-9, 5, 1.2), (4, 12, 1.3), (-4, 12, 1.1), (-20, -4.5, 1), (24, -5, 1.1), (11, 11, 1.2),
                (-13, -20.5, 1.1), (1, -20.5, 0.9), (14, -20.5, 1.1), (28, -21, 1), (-28, -21, 1), (-22, 10, 1.3), (22, 12, 1.2), (38, 8, 1.3), (-38, 6, 1.2)):
    rk.tree(x, y, s)
for x in (-18, -4.6, 13, 30):
    rk.lamp(x, -8.4)
for x in (-11, 20):
    rk.lamp(x, -17, 1)
rk.world()

# ---------- từng cảnh: diễn viên, hành động, camera ----------
if A.shot == "tren_cao":                      # hạ cần xuống căn nhà duy nhất sáng đèn
    rk.camera([(1, (-17, -33, 19), (0, -4, 0)), (N, (-11, -25, 11.5), (0.2, -2.5, 0.8))], 40, 0.10)
elif A.shot == "mo_cua":                      # cửa mở, ánh sáng tràn ra, một người bước tới
    P = rk.Person((0.62, 1.5, 0.14), 0, woman=True, h=0.94)
    P.walk(14, 74, (0.62, 2.0, 0.14), (0.62, 0.32, 0.14))
    for f, a in ((1, 0), (22, 0), (62, 1.5), (N, 1.56)):
        rk.key(HINGE, "rotation_euler", f, a, 2)
    for f, e in ((1, 25), (22, 25), (60, 95)):
        rk.key(HALL.data, "energy", f, e)
    rk.camera([(1, (-3.1, -8.6, 2.0), (0.6, -0.4, 1.25)), (N, (-1.5, -5.6, 1.65), (0.6, 0.0, 1.2))], 50, 0.35)
elif A.shot == "chieu":                       # cùng căn nhà dưới nắng chiều
    P = rk.Person((0.6, -8, 0.03), 0, woman=True, h=0.94)
    P.walk(1, N, (0.6, -8.0, 0.03), (0.6, -1.95, 0.03))
    for i, (y, h) in enumerate(((-0.75, 0.82), (-0.95, 0.6))):
        K = rk.Person((0.25 + 0.75 * i, y, 0.14), 0, h=h, child=True)
        K.elb[1].rotation_euler = (-0.5, 0, 0)
        K.arm[1].rotation_euler = (0, -2.5, 0)
        for f in range(1, N, 8):              # vẫy tay
            rk.key(K.arm[1], "rotation_euler", f, -2.5 + 0.28 * math.sin(f / 4 + i), 1)
    rk.key(HINGE, "rotation_euler", 1, 1.5, 2)
    rk.camera([(1, (6.6, -13.2, 3.5), (0.4, -5.8, 0.9)), (N, (4.8, -9.6, 2.3), (0.5, -1.8, 1.0))], 46, 0.28)
elif A.shot == "xe_den":                      # xe trờ tới lề, đèn pha quét qua hàng rào rồi tắt
    car, wh, heads = rk.suv((-20, -10.3, 0), 0)
    rk.light("AREA", (-3, -19, 6), 260, (0.45, 0.6, 1.0), 5, rot=(math.radians(50), 0, 0))      # viền lạnh trên thân xe
    rk.light("SPOT", (3.2, -9.4, 4.6), 1500, (1.0, 0.48, 0.14), 0.15, spot_size=2.3, spot_blend=0.8)
    rk.drive(car, wh, 1, 135, -20, -1.4, -10.3, True)
    rk.headlights(heads, ((1, 1), (162, 1), (165, 0)))
    rk.camera([(1, (4.6, -15.8, 1.5), (-5.5, -10.3, 0.9)), (135, (5.2, -15.2, 1.9), (-1.0, -10.0, 0.9)),
               (N, (6.4, -15.6, 2.7), (-0.4, -7.5, 1.1))], 40, 0.22, 0.015)
elif A.shot == "truoc_cua":                   # bốn bóng người tiến tới cửa, một người gõ
    for i, (dx, dy, h, hood) in enumerate(((0.0, 0.0, 1.03, False), (-0.5, -0.95, 1.0, True), (0.5, -1.1, 1.06, True), (-0.05, -1.9, 0.98, True))):
        p = rk.Person((0, 0, 0), 0, hood=hood, h=h)
        p.walk(1, 176 + i * 8, (0.6 + dx * 0.8, -8.3 + dy, 0.03), (0.6 + dx, -2.2 + dy, 0.03), 0.74)
        if i == 0:
            for f, a in ((190, 0.0), (214, 1.25), (226, 1.5), (232, 1.25), (238, 1.5), (244, 1.25), (250, 1.5), (256, 1.3)):
                rk.key(p.arm[1], "rotation_euler", f, -a, 0)
    rk.camera([(1, (3.0, -15.6, 2.9), (0.5, -6.0, 1.0)), (N, (1.5, -10.0, 1.85), (0.6, -1.4, 1.2))], 50, 0.35, 0.012)

rk.finish(A)
