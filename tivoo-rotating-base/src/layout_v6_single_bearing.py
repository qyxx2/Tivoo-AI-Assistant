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
    # No peripheral supports or rollers. Rim clears the rotating platter.
    outer = rounded_box(BASE_L,BASE_W,top,CORNER_R)
    inner = moved(rounded_box(BASE_L-2*WALL,BASE_W-2*WALL,
                              underside-BOTTOM,max(2,CORNER_R-WALL)),z=BOTTOM)
    shell = outer-inner-cyl(PLATTER_D/2+PLATTER_GAP,PLATTER_T,underside)
    # Koyo 6704ZZ: 20 x 27 x 4, shaft abutment da >=21.6,
    # AST inner-ring shoulder max 22.4. Use OD22, ID16, 1.5 mm axial height.
    # The shoulder contacts ONLY the stationary inner race.
    spindle = annulus(9.8,BORE_R,19,3)+annulus(11,BORE_R,1.5,22)
    spindle = spindle+annulus(10,BORE_R,4,23.5)+annulus(9.7,BORE_R,1,27.5)
    inlet = moved(bd.Box(12,7,7,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),x=-8,z=4)
    spindle = spindle-inlet
    shell = shell+spindle
    # Integrally printed local root ribs, outside the central wire passage
    # and between the two existing carrier boards.
    # Low root rib on the +X side, within y +/- 3 mm clear corridor.
    root_rib = moved(bd.Box(12,6,5,align=(bd.Align.CENTER,bd.Align.CENTER,bd.Align.MIN)),x=13,z=3)
    shell = shell+root_rib
    parts.append(color(shell,"#66727b","stationary_shell_integral_spindle_OD22_load_shoulder"))
    # One bearing transmits the load: platter -> upper outer-race cap ->
    # outer race -> balls -> inner race -> fixed shoulder -> bottom shell.
    # Split proxy rings expose correct mounting surfaces; race internals
    # represented by a separate clearance envelope, not real bearing geometry.
    parts.append(color(annulus(11.2,10,4,23.5),"#bbc4cc","6704ZZ_stationary_inner_ring_proxy"))
    parts.append(color(annulus(13.5,12.7,4,23.5),"#b1bcc4","6704ZZ_rotating_outer_ring_proxy"))
    parts.append(color(annulus(12.7,11.2,4,23.5),"#87939e","6704ZZ_internal_ball_shield_envelope"))
    # Removable threaded-cap proxy, engaging the reduced spindle tip.
    # Actual thread and print fit are intentionally deferred.
    parts.append(color(annulus(11,9.7,1,27.5),"#7e8891","stationary_inner_ring_retainer_proxy"))
    # Koyo housing abutment Da <=25.4. Set ID25.4; both caps contact
    # only the outer ring, no contact with the shield or inner ring.
    main_gear=annulus(26,13.5,GEAR_T,23)+annulus(13.5,12.7,0.5,23)
    hub=annulus(20,12.7,1.5,27.5)
    hub=hub-annulus(20,13.5,0.5,27.5)
    # Removable rotating plate + hub + gear joined by three M2 screws.
    platter=annulus(PLATTER_D/2,BORE_R,PLATTER_T,underside)
    # Thin stationary retainer has clearance below plate (z28.5 to z29).
    for i in range(3):
        a=theta+math.radians(90+120*i)
        x,y=17*math.cos(a),17*math.sin(a)
        main_gear=main_gear-cyl(1,GEAR_T,23,x,y)
        hub=hub-cyl(1.15,1.5,27.5,x,y)
        platter=platter-cyl(1.15,PLATTER_T,underside,x,y)
        # Flat-bottom counterbore proxy with flush head; no visible protrusion.
        platter=platter-cyl(2,1.4,top-1.4,x,y)
        screw=cyl(1,top-1.4-23.5,23.5,x,y)+cyl(2,1.4,top-1.4,x,y)
        parts.append(color(screw,"#8a929b",f"M2_flush_drive_screw_{i+1}"))
    parts.append(color(platter,"#d7d9da","rotating_platter_108_flush_bore16"))
    parts.append(color(hub,"#c9953f","removable_drive_hub_outer_race_cap"))
    parts.append(color(main_gear,"#e2b84b","main_gear_50T_m1_bearing_seat"))
    # Wire guides independent of torque-transmitting and support parts.
    parts.append(color(annulus(7,4.8,2,3),"#526c80","fixed_lower_wire_guide_proxy"))
    parts.append(color(annulus(7,4.8,2,top-2),"#526c80","rotating_upper_wire_guide_proxy"))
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

    return bd.Compound(children=parts, label="Tivoo rotating base layout V6 single center bearing")


@model
def tivoo_base_layout_v6_single_bearing():
    return assembly(POSE)


@model
def tivoo_base_layout_v6_minus170():
    return assembly(-170)


@model
def tivoo_base_layout_v6_plus170():
    return assembly(170)


if __name__ == "__main__":
    tivoo_base_layout_v6_single_bearing()
    tivoo_base_layout_v6_minus170()
    tivoo_base_layout_v6_plus170()

