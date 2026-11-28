import math
import build123d as bd
from cad import model

# Overall envelope, deliberately following Tivoo's rounded-rect proportions.
BASE_L = model.param("base_length", 136.0, min=120, max=150, unit="mm", step=1)
BASE_W = model.param("base_width", 114.0, min=108, max=135, unit="mm", step=1)
BASE_H = 38.0
UPPER_COVER_H = model.param("upper_cover_height", 5.0, min=3.0, max=8.0, unit="mm", step=0.5)
PLATTER_RISE = model.param("platter_rise", 2.5, min=1.0, max=4.0, unit="mm", step=0.5)
PLATTER_VISIBLE_T = 2.0
ROTOR_HUB_R = 18.0
ROTOR_HUB_CLEARANCE = 0.8
CORNER_R = model.param("corner_radius", 25.0, min=16, max=32, unit="mm", step=1)
WALL = 3.0
BOTTOM = 3.0

PLATTER_D = model.param("platter_diameter", 108.0, min=104, max=116, unit="mm", step=1)
PLATTER_T_BASE = 4.0
PLATTER_GAP = 0.6
JOURNAL_R = 9.8
JOURNAL_CLEARANCE = model.param("journal_diametral_clearance",0.5,min=0.3,max=0.8,unit="mm",step=0.1)
SHOULDER_R = 11.7
SHOULDER_T = 1.6
GEAR_BOTTOM = 29.0
SPINDLE_TOP_OVER_PLATTER = 1.5
POSE = model.param("rotation_deg", 0.0, min=-170, max=170, unit="deg", step=5)
S3_PRIMARY_MIC_SPACING = model.param(
    "s3_primary_mic_spacing", 50.0, min=40.0, max=65.0, unit="mm", step=1.0
)
BORE_R = 8.0
# 20T : 25T external spur pair.  Module 1.5 keeps enough radial material
# around the Ø16 mm hollow spindle while preserving the required 4:5 ratio.
GEAR_MODULE = 1.5
MAIN_GEAR_TEETH = 20
PINION_TEETH = 25
MAIN_GEAR_PD = MAIN_GEAR_TEETH * GEAR_MODULE
PINION_PD = PINION_TEETH * GEAR_MODULE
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


def spur_gear_proxy(teeth, module, thickness, z, bore_r=0.0, x=0.0, phase_deg=0.0):
    """Printable-looking tooth-count proxy; not a final involute tooth profile."""
    pitch_r = teeth * module / 2.0
    outer_r = pitch_r + module
    root_r = pitch_r - 1.25 * module
    gear = cyl(root_r, thickness, z, x, 0)
    tooth_radial = outer_r - root_r
    tooth_tangent = math.pi * module * 0.46
    tooth = bd.Box(tooth_radial, tooth_tangent, thickness,
                   align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    tooth = moved(tooth, x=(outer_r + root_r) / 2.0, z=z)
    for i in range(teeth):
        ang = phase_deg + 360.0 * i / teeth
        gear = gear + (bd.Pos(x, 0, 0) * bd.Rot(0, 0, ang) * tooth)
    if bore_r > 0:
        gear = gear - cyl(bore_r, thickness + 0.4, z - 0.2, x, 0)
    return gear


def assembly(angle):
    parts = []
    top = BASE_H
    theta = math.radians(angle)

    # V12 separates the visible platter from the lower drive gear.  The
    # visible Ø108 mm disc starts 0.5 mm above the fixed top, while a narrow central
    # rotating hub passes through the cover and connects to the 20T gear below.
    # This lets the upper cover close almost the entire top instead of leaving
    # a platter-sized opening.
    platter_top = BASE_H + PLATTER_RISE
    platter_underside = platter_top - PLATTER_VISIBLE_T

    cover_split_z = BASE_H - UPPER_COVER_H

    # Lower housing remains hollow and stops at the cover seam.
    lower_outer = rounded_box(BASE_L, BASE_W, cover_split_z, CORNER_R)
    lower_inner = moved(
        rounded_box(
            BASE_L - 2 * WALL,
            BASE_W - 2 * WALL,
            cover_split_z - BOTTOM,
            max(2, CORNER_R - WALL),
        ),
        z=BOTTOM,
    )
    lower_shell = lower_outer - lower_inner

    # The removable cover is a real 5 mm plate over nearly the whole top.
    # Only the central rotating hub passes through it.  The two gears reach
    # Z=34 mm while the cover starts at Z=33 mm, so a shallow hidden underside
    # pocket gives them 0.3 mm vertical clearance without opening the top face.
    upper_cover = moved(
        rounded_box(BASE_L, BASE_W, UPPER_COVER_H, CORNER_R),
        z=cover_split_z,
    )
    upper_cover = upper_cover - cyl(
        ROTOR_HUB_R + ROTOR_HUB_CLEARANCE,
        UPPER_COVER_H + 0.4,
        cover_split_z - 0.2,
    )
    gear_relief_h = (GEAR_BOTTOM + GEAR_T - cover_split_z) + 0.3
    upper_cover = upper_cover - cyl(
        MAIN_GEAR_TEETH * GEAR_MODULE / 2 + GEAR_MODULE + 0.8,
        gear_relief_h,
        cover_split_z - 0.1,
    )
    upper_cover = upper_cover - cyl(
        PINION_TEETH * GEAR_MODULE / 2 + GEAR_MODULE + 0.8,
        gear_relief_h,
        cover_split_z - 0.1,
        SERVO_SHAFT_X,
        0,
    )

    # Fixed hollow center spindle.  The Ø16 mm bore is intentionally left open
    # and no illustrative cable bundle is drawn through it.
    shoulder_z = GEAR_BOTTOM - SHOULDER_T
    spindle = annulus(JOURNAL_R, BORE_R, shoulder_z-3.0, 3.0)
    spindle = spindle + annulus(SHOULDER_R, BORE_R, SHOULDER_T, shoulder_z)
    spindle = spindle + annulus(
        JOURNAL_R, BORE_R,
        BASE_H + SPINDLE_TOP_OVER_PLATTER - GEAR_BOTTOM,
        GEAR_BOTTOM,
    )
    inlet=moved(bd.Box(12,7,7,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),x=-8,z=4)
    spindle=spindle-inlet
    root_rib=moved(bd.Box(12,6,5,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),x=13,z=3)
    lower_shell = lower_shell + spindle + root_rib
    parts.append(
        color(
            lower_shell,
            "#C3B4AD",
            "fixed_lower_shell_with_hollow_spindle_and_shoulder",
        )
    )
    parts.append(
        color(
            upper_cover,
            "#CCBDB6",
            "removable_upper_cover_5mm_near_full_top",
        )
    )

    # Rotating stack: visible platter above the cover, a narrow hub through
    # the cover, and the original 20T drive gear below.  Gear height and mesh
    # with the SCS0009 pinion stay unchanged.
    gear_bore = JOURNAL_R + JOURNAL_CLEARANCE / 2
    platter = annulus(
        PLATTER_D / 2,
        gear_bore,
        PLATTER_VISIBLE_T,
        platter_underside,
    )
    hub_bottom = GEAR_BOTTOM + GEAR_T
    hub = annulus(
        ROTOR_HUB_R,
        gear_bore,
        platter_underside - hub_bottom,
        hub_bottom,
    )
    main_gear = spur_gear_proxy(
        MAIN_GEAR_TEETH,
        GEAR_MODULE,
        GEAR_T,
        GEAR_BOTTOM,
        bore_r=gear_bore,
    )
    rotor = platter + hub + main_gear
    parts.append(
        color(
            rotor,
            "#E1CFCA",
            "rotor_platter_center_hub_plus_20T_m1p5_main_gear",
        )
    )

    # Feetech SCS0009.  Main dimensions come from the manufacturer drawing:
    # body/envelope 23.3 x 12.1 mm, body shoulder 16.8 mm high, output stack
    # reaches 25.25 mm; mounting tabs span about 32.5 mm and use Ø2 holes.
    servo_z = 8.0
    servo_body_len = 23.3
    servo_body_w = 12.1
    servo_body_h = 16.8
    # Manufacturer front view places the output axis close to one side;
    # 5.7 mm is used as the axis-to-near-body-edge placement from the drawing.
    servo_body_center_x = SERVO_SHAFT_X + (servo_body_len/2.0 - 5.7)
    servo_body = moved(
        bd.Box(servo_body_len, servo_body_w, servo_body_h,
               align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),
        x=servo_body_center_x, z=servo_z,
    )
    parts.append(color(servo_body,"#3b74b8","FEETECH_SCS0009_body_23p3x12p1x16p8"))

    # Upper gearbox/output-boss and the documented 20T, Ø3.95 mm output spline.
    gearbox = moved(
        bd.Box(11.4, servo_body_w, 4.65,
               align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),
        x=SERVO_SHAFT_X+2.85, z=servo_z+servo_body_h,
    )
    parts.append(color(gearbox,"#4d84c4","SCS0009_upper_gearbox_proxy"))
    output_boss = cyl(5.7, 3.05, servo_z+18.4, SERVO_SHAFT_X, 0)
    parts.append(color(output_boss,"#5d91cc","SCS0009_output_boss_proxy"))
    output_spline = cyl(3.95/2.0, 3.8, servo_z+21.45, SERVO_SHAFT_X, 0)
    parts.append(color(output_spline,"#c7c7c7","SCS0009_output_spline_20T_OD3p95"))

    # Two mounting ears, overall manufacturer top-view span 16.25 + 16.25 mm.
    ear_z = servo_z + 15.2
    ear = bd.Box(32.5, 5.0, 1.6, align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN))
    ear = moved(ear, x=SERVO_SHAFT_X+7.7, z=ear_z)
    # Visual Ø2 mounting holes near the two ends.
    ear = ear - cyl(1.0,2.0,ear_z-0.2,SERVO_SHAFT_X-8.55,0)
    ear = ear - cyl(1.0,2.0,ear_z-0.2,SERVO_SHAFT_X+23.95,0)
    parts.append(color(ear,"#2f66a2","SCS0009_mounting_ear_32p5_span_2xD2"))

    # Required 25T drive gear on the SCS0009 output, meshing with the 20T
    # concentric platform gear.  Ratio = 20:25 = 4:5; center distance 33.75 mm.
    pinion = spur_gear_proxy(PINION_TEETH, GEAR_MODULE, GEAR_T,
                             GEAR_BOTTOM, bore_r=2.15,
                             x=SERVO_SHAFT_X, phase_deg=180.0/PINION_TEETH)
    parts.append(color(pinion,"#e2b84b","servo_drive_gear_25T_m1p5_ratio_4to5"))

    # Slim solderable carrier boards with female sockets.
    s3_carrier = moved(
        bd.Box(76, 34, 1.6, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=-27, z=3.2,
    )
    parts.append(color(s3_carrier, "#295f3a", "S3_carrier_76x34"))
    # S3 plugs into two 10.5 mm female-header rows.  This is the assembled
    # carrier-to-S3-PCB height, so the board pin length is not added again.
    s3_socket_z = 4.8
    s3_socket_h = 10.5
    for yoff in (-11.4, 11.4):
        socket = moved(
            bd.Box(62.0, 2.54, s3_socket_h,
                   align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=-8, y=-27+yoff, z=s3_socket_z,
        )
        parts.append(color(socket, "#222222",
                           f"S3_female_header_10p5mm_{'L' if yoff < 0 else 'R'}"))
    s3_board_z = s3_socket_z + s3_socket_h
    s3_board = moved(
        bd.Box(69.2, 25.4, 5.5, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=-27, z=s3_board_z,
    )
    parts.append(color(s3_board, "#3d9b5a", "ESP32_S3_DevKitC1_envelope"))

    classic_carrier = moved(
        bd.Box(70, 34, 1.6, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=27, z=3.2,
    )
    parts.append(color(classic_carrier, "#295f3a", "classic_carrier_70x34"))
    # Classic ESP32 uses the same 10.5 mm female-header mounting height.
    classic_socket_z = 4.8
    classic_socket_h = 10.5
    for yoff in (-12.4, 12.4):
        socket = moved(
            bd.Box(56.0, 2.54, classic_socket_h,
                   align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=-8, y=27+yoff, z=classic_socket_z,
        )
        parts.append(color(socket, "#222222",
                           f"Classic_female_header_10p5mm_{'L' if yoff < 0 else 'R'}"))
    classic_board_z = classic_socket_z + classic_socket_h
    classic_board = moved(
        bd.Box(61, 28, 5.5, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-8, y=27, z=classic_board_z,
    )
    parts.append(color(classic_board, "#3d9b5a", "ESP32_classic_WROVER_USB_C_envelope"))

    # PCM5102 module and 5 V distribution / buck envelope in the remaining right-side corners.
    dac = moved(
        bd.Box(30, 22, 6, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=45, y=30, z=4.0,
    )
    parts.append(color(dac, "#7a57a5", "PCM5102_module_envelope"))
    # 52 x 36 x 7 mm HUB is moved off the Wi-Fi S3 and above Classic ESP32.
    # Classic top is Z=20.8 mm, so HUB starts at Z=23.8: a real 3 mm gap.
    # Shift +Y to move its inner edge away from the center gear, and keep it
    # toward the Classic USB end in X so the +X Bluetooth antenna end stays open.
    hub_z = 23.8
    hub = moved(
        bd.Box(52, 36, 7, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=-14.6, y=35.5, z=hub_z,
    )
    parts.append(color(hub, "#a85757", "USB_HUB_52x36x7_over_classic_3mm_gap"))

    # Right-angle USB-C plug / local cable-exit keep-outs, not physical parts.
    # Assume both boards face their USB-C ends toward -X; actual port positions
    # and plug overmold must be verified. S3 reserves its entire port-end width.
    for label, x, y, width, plug_z in (
        ("S3_USB_C_right_angle_keepout", -50.6, -27, 30, 13.0),
        ("classic_USB_C_right_angle_keepout", -46.5, 27, 32, 13.0),
    ):
        plug = moved(
            bd.Box(16, width, 11, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=x, y=y, z=plug_z,
        )
        parts.append(color(plug, "#ec9f33", label))

    # Servo bulk capacitor, placed next to the motor branch.
    capacitor = moved(
        bd.Cylinder(6.5, 18, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        x=54, y=-12, z=3.2,
    )
    parts.append(color(capacitor, "#222222", "servo_bulk_cap_1000_2200uF_envelope"))

    # Six stationary microphone boards replace the old five-mic front row.
    #
    # Four ICS-43434 modules form the independent Classic-ESP32 DOA array.
    # The fixed shell is 136 x 114 mm while the rotating platter is Ø108 mm,
    # so a true equal-radius top UCA would intrude into the rotating region.
    # Keep the microphones on the four cardinal fixed walls instead, all at
    # the same height, and use the real acoustic-aperture coordinates in DOA.
    # Board centres sit just behind the 3 mm wall; intended shell apertures are
    # approximately (0,+57), (+68,0), (0,-57), (-68,0) mm.
    mic_z = 11.0
    fb_board_y = BASE_W / 2.0 - WALL - 1.0
    lr_board_x = BASE_L / 2.0 - WALL - 1.0
    ics_specs = [
        ("ICS43434_DOA_FRONT", 0.0, fb_board_y, "y"),
        ("ICS43434_DOA_RIGHT", lr_board_x, 0.0, "x"),
        ("ICS43434_DOA_BACK", 0.0, -fb_board_y, "y"),
        ("ICS43434_DOA_LEFT", -lr_board_x, 0.0, "x"),
    ]
    for name, x, y, normal_axis in ics_specs:
        # Existing module proxy is 10 x 7.6 mm plus about 2 mm thickness.
        # Front/back boards are tangent to X; left/right boards are tangent to Y.
        dims = (10.0, 2.0, 7.6) if normal_axis == "y" else (2.0, 10.0, 7.6)
        mic = moved(
            bd.Box(*dims, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=x, y=y, z=mic_z,
        )
        parts.append(color(mic, "#b14b8d", name))

    # S3 primary speech pair: two identical INMP441 modules on the front wall,
    # same height and same acoustic orientation, symmetric about the centre.
    # 50 mm is the frozen first-build spacing from the AFE design (tunable
    # within the 40-65 mm Espressif guideline range).  Keeping this pair
    # separate from the DOA array preserves the S3 MMNR/BSS geometry.
    primary_half = S3_PRIMARY_MIC_SPACING / 2.0
    for name, x in (
        ("INMP441_S3_PRIMARY_L", -primary_half),
        ("INMP441_S3_PRIMARY_R", primary_half),
    ):
        mic = moved(
            bd.Box(15.0, 2.0, 12.0,
                   align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
            x=x, y=fb_board_y, z=mic_z,
        )
        parts.append(color(mic, "#4b88b1", name))

    # A simple Tivoo foot keep-out proxy: four pads estimated from product photos.
    for x in (-36, 36):
        for y in (-27, 27):
            pad = moved(
                bd.Cylinder(5.5, 1.8, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
                x=x*math.cos(theta)-y*math.sin(theta),
                y=x*math.sin(theta)+y*math.cos(theta), z=platter_top,
            )
            parts.append(color(pad, "#333333", f"Tivoo_foot_proxy_{x}_{y}"))

    return bd.Compound(children=parts, label="Tivoo rotating base layout V12 thin cover with center hub")


@model
def tivoo_base_layout_v12_thin_cover_center_hub():
    return assembly(POSE)


@model
def tivoo_base_layout_v12_minus170():
    return assembly(-170)


@model
def tivoo_base_layout_v12_plus170():
    return assembly(170)


if __name__ == "__main__":
    tivoo_base_layout_v12_thin_cover_center_hub()
    tivoo_base_layout_v12_minus170()
    tivoo_base_layout_v12_plus170()

