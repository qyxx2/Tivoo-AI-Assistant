import build123d as bd
from cad import model

BASE_L = 136.0
BASE_W = 114.0
BASE_H = 38.0
CORNER_R = 25.0
PLATTER_D = 108.0
PLATTER_T = 4.0
PLATTER_GAP = 0.6

TIVOO_L = 100.0
TIVOO_W = 83.0
TIVOO_TOTAL_H = 83.0
TIVOO_FOOT_H = 7.0
TIVOO_BODY_H = TIVOO_TOTAL_H - TIVOO_FOOT_H


def rounded_box(length, width, height, radius):
    p = bd.Box(length, width, height,
               align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    return p.fillet(radius, p.edges().filter_by(bd.Axis.Z))


def paint(part, color, label):
    part.color = color
    part.label = label
    return part


@model
def tivoo_base_external_v9_proportion():
    parts = []

    # V9 exterior: 38 mm rounded shell, with the 108 mm rotating platter
    # flush to the top surface as in the current mechanical layout.
    shell = rounded_box(BASE_L, BASE_W, BASE_H, CORNER_R)
    shell = shell - (bd.Pos(0, 0, BASE_H - PLATTER_T)
                     * bd.Cylinder(PLATTER_D / 2 + PLATTER_GAP,
                                   PLATTER_T + 0.2,
                                   align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)))
    parts.append(paint(shell, "#46515a", "V9_base_136x114x38"))

    reveal = bd.Pos(0, 0, BASE_H - PLATTER_T - 0.05) * bd.Cylinder(
        PLATTER_D / 2 + 0.9, PLATTER_T + 0.1,
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    parts.append(paint(reveal, "#22272b", "platter_reveal"))

    platter = bd.Pos(0, 0, BASE_H - PLATTER_T) * bd.Cylinder(
        PLATTER_D / 2, PLATTER_T,
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    parts.append(paint(platter, "#d7d9da", "rotating_platter_108mm"))

    # Tivoo proxy uses the existing project envelope: 100 x 83 x 83 mm total.
    # Four feet remain visual estimates from the earlier proportion model.
    foot_z = BASE_H
    for x in (-36, 36):
        for y in (-27, 27):
            foot = bd.Pos(x, y, foot_z) * bd.Cylinder(
                5.5, TIVOO_FOOT_H,
                align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
            parts.append(paint(foot, "#252525", f"Tivoo_foot_proxy_{x}_{y}"))

    body_z = BASE_H + TIVOO_FOOT_H
    body = bd.Box(TIVOO_L, TIVOO_W, TIVOO_BODY_H,
                  align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    # Rounded-rectangle silhouette; exact industrial-design radii are not used
    # for mechanical decisions.
    try:
        body = body.fillet(14, body.edges())
    except Exception:
        body = body.fillet(14, body.edges().filter_by(bd.Axis.Z))
    body = bd.Pos(0, 0, body_z) * body
    parts.append(paint(body, "#f0eee9", "Tivoo_body_100x83x76_proxy"))

    # Simple front visual cue only, so the scale model reads as a Tivoo rather
    # than an anonymous rounded block. Not a dimensional factory drawing.
    screen = bd.Box(58, 1.2, 50,
                    align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    screen = bd.Pos(-7, -(TIVOO_W / 2 + 0.55), body_z + 15) * screen
    parts.append(paint(screen, "#222629", "Tivoo_front_screen_visual_proxy"))

    knob = bd.Cylinder(
        4.0, 2.2,
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    knob = bd.Pos(33, -(TIVOO_W / 2 + 1.1), body_z + 45) * bd.Rot(90, 0, 0) * knob
    parts.append(paint(knob, "#c7b89d", "Tivoo_front_knob_visual_proxy"))

    return bd.Compound(children=parts,
                       label="V9 base with Tivoo 100x83x83 proportion preview")


if __name__ == "__main__":
    tivoo_base_external_v9_proportion()
