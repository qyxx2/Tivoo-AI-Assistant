import math
import build123d as bd
from cad import model

# Overall envelope, deliberately following Tivoo's rounded-rect proportions.
BASE_L = model.param("base_length", 136.0, min=120, max=150, unit="mm", step=1)
BASE_W = model.param("base_width", 114.0, min=108, max=135, unit="mm", step=1)
BASE_H = model.param("base_height", 42.0, min=42, max=50, unit="mm", step=1)
CORNER_R = model.param("corner_radius", 25.0, min=16, max=32, unit="mm", step=1)
WALL = 3.0
BOTTOM = 3.0

PLATTER_D = model.param("platter_diameter", 108.0, min=104, max=116, unit="mm", step=1)
PLATTER_T = 4.0
PLATTER_GAP = 0.6
POSE = model.param("rotation_deg", 0.0, min=-170, max=170, unit="deg", step=5)
TRAY_Z = 29.0
TRAY_T = 1.5
WIRE_R = 2.0  # 4 mm envelope, not a specified cable
OUTER_R, INNER_R = 41.0, 17.0
BEND_R = (OUTER_R - INNER_R) / 2
WIRE_Z = 34.25
WIRE_LENGTH = math.pi * (OUTER_R + INNER_R + BEND_R)


# 2:1 reduction, module 1 conceptual envelopes (50T : 25T)
MAIN_GEAR_PD = 50.0
PINION_PD = 25.0
GEAR_T = 5.0
SERVO_SHAFT_X = (MAIN_GEAR_PD + PINION_PD) / 2.0


def rounded_box(length, width, height, radius):
    part = bd.Box(length, width, height, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    vertical_edges = part.edges().filter_by(bd.Axis.Z)
    return part.fillet(radius, vertical_edges)


def color(part, value, label):
    part.color = value
    part.label = label
    return part


def moved(part, x=0, y=0, z=0):
    return bd.Pos(x, y, z) * part


def cyl(r, h, z=0, x=0, y=0):
    return moved(bd.Cylinder(r, h, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
                 x=x, y=y, z=z)


def annulus(ro, ri, h, z):
    return cyl(ro, h, z) - cyl(ri, h, z)


def rotate_xy(x, y, theta):
    return x*math.cos(theta)-y*math.sin(theta), x*math.sin(theta)+y*math.cos(theta)


def cable_loop(angle):
    # Rolling U-loop, fixed outer end and rotating inner end. Two concentric
    # arcs and a tangential semicircle preserve path length at all angles.
    theta = math.radians(angle)
    beta = math.pi + INNER_R * theta / (OUTER_R + INNER_R)
    def pt(r, a):
        # zero points to -X, away from the servo
        return (-r * math.cos(a), -r * math.sin(a), WIRE_Z)
    def arc(r, a, b):
        return bd.Edge.make_three_point_arc(pt(r, a), pt(r, (a+b)/2), pt(r, b))
    mid_r = (OUTER_R + INNER_R) / 2
    c = pt(mid_r, beta)
    u_mid = (c[0] + BEND_R * math.sin(beta),
             c[1] - BEND_R * math.cos(beta), WIRE_Z)
    path = bd.Wire([arc(OUTER_R, 0, beta),
                    bd.Edge.make_three_point_arc(pt(OUTER_R, beta), u_mid, pt(INNER_R, beta)),
                    arc(INNER_R, beta, theta)])
    assert abs(path.length - WIRE_LENGTH) < 0.01
    # Tangent quarter-circle transitions through the fixed tray and rotating
    # plate; same 12 mm centerline bend radius as the rolling loop.
    fixed_start = (-OUTER_R, BEND_R, WIRE_Z-BEND_R)
    fixed_mid = (-OUTER_R, BEND_R/math.sqrt(2),
                 WIRE_Z-BEND_R+BEND_R/math.sqrt(2))
    def moving(y, z):
        x, y = rotate_xy(-INNER_R, y, theta)
        return x, y, z
    moving_end = moving(BEND_R, WIRE_Z+BEND_R)
    moving_mid = moving(BEND_R/math.sqrt(2),
                        WIRE_Z+BEND_R-BEND_R/math.sqrt(2))
    full_path = bd.Wire([bd.Edge.make_three_point_arc(fixed_start, fixed_mid, pt(OUTER_R,0)),
                         *path.edges(),
                         bd.Edge.make_three_point_arc(pt(INNER_R,theta), moving_mid, moving_end)])
    assert abs(full_path.length - (WIRE_LENGTH+math.pi*BEND_R)) < 0.01
    section = bd.Plane(origin=fixed_start, z_dir=(0,0,1)) * bd.Circle(WIRE_R)
    return bd.sweep(section, path=full_path)


def passage_slot(x, y, z, height, angle=0):
    slot = moved(bd.Box(7, 14, height,
                        align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),
                 x=x, y=y, z=z)
    return bd.Rot(0, 0, angle) * slot


def assembly(angle):
    parts = []
    top = BASE_H
    # Raised stationary upper rim. The platter is flush with the top face.
    outer = rounded_box(BASE_L, BASE_W, top, CORNER_R)
    inner = moved(rounded_box(BASE_L - 2*WALL, BASE_W - 2*WALL,
                             top - PLATTER_T - BOTTOM,
                             max(2, CORNER_R - WALL)), z=BOTTOM)
    shell = outer - inner - cyl(PLATTER_D/2 + PLATTER_GAP, PLATTER_T, top-PLATTER_T)
    parts.append(color(shell, "#66727b", "stationary_shell_flush_recess"))
    # Moving slot follows the upward cable bend. Bare leads, connectors later.
    theta = math.radians(angle)
    platter = cyl(PLATTER_D/2, PLATTER_T, top-PLATTER_T) - passage_slot(-INNER_R,10,top-PLATTER_T,PLATTER_T,angle)
    parts.append(color(platter, "#d7d9da", "rotating_platter_108_flush"))
    # Fixed removable cable tray; central opening clears the drive hub.
    tray = moved(rounded_box(BASE_L-2*WALL-0.6, BASE_W-2*WALL-0.6, TRAY_T,
                             max(2,CORNER_R-WALL-0.3)), z=TRAY_Z)
    tray = tray - cyl(12.5, TRAY_T, TRAY_Z) - passage_slot(-OUTER_R,10,TRAY_Z,TRAY_T)
    parts.append(color(tray, "#526c80", "fixed_removable_cable_tray"))
    # Support concept only: fixed ring / low-friction track under platter.
    support_h = top-PLATTER_T-(TRAY_Z+TRAY_T)
    support = annulus(51.5, 45.0, support_h, TRAY_Z+TRAY_T)
    parts.append(color(support, "#7595a0", "stationary_support_ring_proxy"))
    # Direct gear-to-platter hub, no slip ring. Cable stays outside the hub.
    parts.append(color(cyl(9, top-PLATTER_T-28, 28), "#c9953f", "rotating_drive_hub_proxy"))
    parts.append(color(cable_loop(angle), "#e9a333", "rolling_U_loop_cable_258mm_with_bends"))
    # Four fixed tray support ledges, below the tray and outside the gears.
    for x in (-62.5,62.5):
        for y in (-15,15):
            ledge = moved(bd.Box(5,10,1,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),
                          x=x,y=y,z=TRAY_Z-1)
            parts.append(color(ledge,"#66727b",f"tray_ledge_{x}_{y}"))

    # Conceptual 2:1 gear pair, kept above the electronics layer.
    main_gear = moved(
        bd.Cylinder((MAIN_GEAR_PD + 2.0) / 2, GEAR_T, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        z=23.0,
    )
    parts.append(color(main_gear, "#e2b84b", "main_gear_50T_m1_envelope"))
    pinion = moved(
        bd.Cylinder((PINION_PD + 2.0) / 2, GEAR_T, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=SERVO_SHAFT_X,
        z=23.0,
    )
    parts.append(color(pinion, "#e2b84b", "servo_pinion_25T_m1_envelope"))

    # Continuous-rotation micro-servo envelope (FS90R class).
    servo_body = moved(
        bd.Box(23.2, 12.5, 22.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=44.0,
        y=0.0,
        z=3.2,
    )
    parts.append(color(servo_body, "#3b74b8", "FS90R_servo_envelope"))

    # Slim solderable carrier boards with female sockets.
    s3_carrier = moved(
        bd.Box(76, 34, 1.6, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=-27, z=3.2,
    )
    parts.append(color(s3_carrier, "#295f3a", "S3_carrier_76x34"))
    s3_board = moved(
        bd.Box(69.2, 25.4, 5.5, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=-27, z=8.0,
    )
    parts.append(color(s3_board, "#3d9b5a", "ESP32_S3_DevKitC1_envelope"))

    classic_carrier = moved(
        bd.Box(70, 34, 1.6, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=27, z=3.2,
    )
    parts.append(color(classic_carrier, "#295f3a", "classic_carrier_70x34"))
    classic_board = moved(
        bd.Box(61, 28, 5.5, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=27, z=8.0,
    )
    parts.append(color(classic_board, "#3d9b5a", "ESP32_classic_WROVER_USB_C_envelope"))

    # PCM5102 module and 5 V distribution / buck envelope in the remaining right-side corners.
    dac = moved(
        bd.Box(30, 22, 6, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=45, y=30, z=4.0,
    )
    parts.append(color(dac, "#7a57a5", "PCM5102_module_envelope"))
    # New 52 x 36 power board: elevated above the S3, preserving every
    # original component location. Total height (including underside) is a
    # provisional 7 mm envelope; actual PCB/component heights must be measured.
    # 1.5 mm above the S3 envelope and 1 mm below the gear envelope.
    power = moved(
        bd.Box(52, 36, 7, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-14.6, y=-29, z=15.0,
    )
    parts.append(color(power, "#a85757", "power_board_52x36x7_provisional"))

    # Right-angle USB-C plug / local cable-exit keep-outs, not physical parts.
    # Assume both boards face their USB-C ends toward -X; actual port positions
    # and plug overmold must be verified. S3 reserves its entire port-end width.
    for label, x, y, width in (
        ("S3_USB_C_right_angle_keepout", -50.6, -27, 30),
        ("classic_USB_C_right_angle_keepout", -46.5, 27, 32),
    ):
        plug = moved(
            bd.Box(16, width, 11, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=x, y=y, z=6.5,
        )
        parts.append(color(plug, "#ec9f33", label))

    # Servo bulk capacitor, placed next to the motor branch.
    capacitor = moved(
        bd.Cylinder(6.5, 18, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=54, y=-12, z=3.2,
    )
    parts.append(color(capacitor, "#222222", "servo_bulk_cap_1000_2200uF_envelope"))

    # Five stationary microphone boards behind the front wall.
    mic_specs = [
        (-42, 10, 7.6, "ICS43434_L"),
        (-21, 15, 12, "INMP441_L"),
        (0, 10, 7.6, "ICS43434_C"),
        (21, 15, 12, "INMP441_R"),
        (42, 10, 7.6, "ICS43434_R"),
    ]
    for x, sx, sz, name in mic_specs:
        mic = moved(
            bd.Box(sx, 2.0, sz, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=x, y=54.5, z=11.0,
        )
        parts.append(color(mic, "#b14b8d" if "ICS" in name else "#4b88b1", name))

    # A simple Tivoo foot keep-out proxy: four pads estimated from product photos.
    for x in (-36, 36):
        for y in (-27, 27):
            pad = moved(
                bd.Cylinder(5.5, 1.8, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
                x=x*math.cos(theta)-y*math.sin(theta),
                y=x*math.sin(theta)+y*math.cos(theta), z=BASE_H,
            )
            parts.append(color(pad, "#333333", f"Tivoo_foot_proxy_{x}_{y}"))

    return bd.Compound(children=parts, label="Tivoo rotating base layout V3 flush direct cable")


@model
def tivoo_base_layout_v3_flush():
    return assembly(POSE)


@model
def tivoo_base_layout_v3_minus170():
    return assembly(-170)


@model
def tivoo_base_layout_v3_plus170():
    return assembly(170)


if __name__ == "__main__":
    tivoo_base_layout_v3_flush()
    tivoo_base_layout_v3_minus170()
    tivoo_base_layout_v3_plus170()

