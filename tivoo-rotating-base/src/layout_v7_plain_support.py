import math
import build123d as bd
from cad import model

# Overall envelope, deliberately following Tivoo's rounded-rect proportions.
BASE_L = model.param("base_length", 136.0, min=120, max=150, unit="mm", step=1)
BASE_W = model.param("base_width", 114.0, min=108, max=135, unit="mm", step=1)
BASE_H = 33.0
CORNER_R = model.param("corner_radius", 25.0, min=16, max=32, unit="mm", step=1)
WALL = 3.0
BOTTOM = 3.0

PLATTER_D = model.param("platter_diameter", 108.0, min=104, max=116, unit="mm", step=1)
PLATTER_T = 4.0
PLATTER_GAP = 0.6
JOURNAL_R = 11.0
JOURNAL_CLEARANCE = model.param("journal_diametral_clearance",0.4,min=0.2,max=0.8,unit="mm",step=0.1)
SHOULDER_R = 15.0
SHOULDER_BOTTOM = 22.2
GEAR_BOTTOM = 23.5
CAP_UNDERSIDE = 31.3
CAP_CLEARANCE = 0.3
CAP_R = 14.0
POSE = model.param("rotation_deg", 0.0, min=-170, max=170, unit="deg", step=5)
BORE_R = 8.0
WIRE_R = 0.65  # individual flexible insulated conductor proxy
WIRE_Z0 = 5.0
WIRE_COUNT = 5  # provision: power pair + stereo L/R/common, verify actual harness
WIRE_ORBIT = 2.1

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


def direct_wires(angle, top):
    # Loose, individually flexible conductors. A shallow axial bow represents
    # spare length; twist shape is illustrative, not a fatigue simulation.
    theta = math.radians(angle)
    for i in range(WIRE_COUNT):
        phase = 2*math.pi*i/WIRE_COUNT
        pts = []
        for j in range(25):
            t = j/24
            r = WIRE_ORBIT + 1.4*math.sin(math.pi*t)**2
            a = phase + theta*t
            pts.append((r*math.cos(a),r*math.sin(a),WIRE_Z0+(top-WIRE_Z0)*t))
        edge = bd.Edge.make_spline(pts)
        tangent = edge.tangent_at(0)
        section = bd.Plane(origin=pts[0],z_dir=tangent) * bd.Circle(WIRE_R)
        wire = bd.sweep(section, path=bd.Wire([edge]))
        yield color(wire, ("#e64b40","#333333","#e9a333","#eeeeee","#4b92bf")[i],
                    f"flexible_center_lead_{i+1}")


def assembly(angle):
    parts = []
    top = BASE_H
    theta = math.radians(angle)
    underside = top-PLATTER_T
    # Entire rim is relieved: no stationary ledge underneath the platter.
    outer = rounded_box(BASE_L,BASE_W,top,CORNER_R)
    inner = moved(rounded_box(BASE_L-2*WALL,BASE_W-2*WALL,
                              underside-BOTTOM,max(2,CORNER_R-WALL)),z=BOTTOM)
    shell = outer-inner-cyl(PLATTER_D/2+PLATTER_GAP,PLATTER_T,underside)
    shell = shell-cyl(PLATTER_D/2+1.0,1.0,underside-1.0)
    # Fixed hollow spindle: lower stem remains within original clear corridor.
    # Wider 30 mm thrust flange sits 0.2 mm above the power envelope.
    # Journal continues inside the rotor for a longer radial guiding surface.
    spindle=annulus(9.8,BORE_R,SHOULDER_BOTTOM-3,3)
    spindle=spindle+annulus(SHOULDER_R,BORE_R,GEAR_BOTTOM-SHOULDER_BOTTOM,SHOULDER_BOTTOM)
    spindle=spindle+annulus(JOURNAL_R,BORE_R,CAP_UNDERSIDE-GEAR_BOTTOM,GEAR_BOTTOM)
    inlet=moved(bd.Box(12,7,7,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),x=-8,z=4)
    spindle=spindle-inlet
    root_rib=moved(bd.Box(12,6,5,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),x=13,z=3)
    # Two small pilot holes for the optional recessed anti-lift cap.
    # Self-tapping screw / exact print hole diameter to be verified.
    for x in (-9.5,9.5):
        spindle=spindle-cyl(0.8,4.5,CAP_UNDERSIDE-4.5,x,0)
    shell=shell+spindle+root_rib
    parts.append(color(shell,"#66727b","fixed_shell_hollow_spindle_OD30_thrust_shoulder"))
    # Platter and main gear are one printable body, not screwed to each other.
    # Main gear remains a pitch-envelope proxy (not manufactured tooth geometry).
    bore=JOURNAL_R+JOURNAL_CLEARANCE/2
    rotor=annulus(PLATTER_D/2,bore,PLATTER_T,underside)
    rotor=rotor+annulus((MAIN_GEAR_PD+2)/2,bore,underside-GEAR_BOTTOM,GEAR_BOTTOM)
    # Pocket gives the fixed retainer 0.3 mm axial running clearance.
    rotor=rotor-cyl(CAP_R+0.5,top-(CAP_UNDERSIDE-CAP_CLEARANCE),
                   CAP_UNDERSIDE-CAP_CLEARANCE)
    parts.append(color(rotor,"#d7d9da","one_piece_rotor_platter_and_main_gear_50T_proxy"))
    # Simple removable anti-lift cap: fixed to spindle, not load-bearing in
    # normal upright operation. Top is recessed, wiring bore remains open.
    cap=annulus(CAP_R,BORE_R,top-0.2-CAP_UNDERSIDE,CAP_UNDERSIDE)
    for x in (-9.5,9.5):
        cap=cap-cyl(1.1,top-0.2-CAP_UNDERSIDE,CAP_UNDERSIDE,x,0)
    parts.append(color(cap,"#83919e","optional_recessed_fixed_antillift_cap"))
    # Screw heads / exact fastener lengths not modeled at concept stage.
    # The upper cable is secured to the moving device, not the fixed cap.
    parts.append(color(annulus(7,4.8,2,3),"#526c80","fixed_lower_wire_guide_proxy"))
    parts.extend(direct_wires(angle,top))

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

    return bd.Compound(children=parts, label="Tivoo rotating base layout V7 direct sliding support")


@model
def tivoo_base_layout_v7_plain_support():
    return assembly(POSE)


@model
def tivoo_base_layout_v7_minus170():
    return assembly(-170)


@model
def tivoo_base_layout_v7_plus170():
    return assembly(170)


if __name__ == "__main__":
    tivoo_base_layout_v7_plain_support()
    tivoo_base_layout_v7_minus170()
    tivoo_base_layout_v7_plus170()

