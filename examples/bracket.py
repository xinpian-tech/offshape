"""Example parametric CAD assembly: NEMA-17 L-bracket with counterbored mounting holes,
gusset ribs, mating spacer ring, and a 2020 aluminum extrusion keepout reference.
"""

from __future__ import annotations

import build123d as bd

# Parametric dimensions (mm)
BASE_WIDTH = 64.0
BASE_DEPTH = 48.0
WALL_THICKNESS = 6.0
VERTICAL_HEIGHT = 56.0
NEMA_PILOT_DIAM = 22.4
NEMA_BOLT_SPAN = 31.0
M3_CLEARANCE_DIAM = 3.4
M5_CLEARANCE_DIAM = 5.4
M5_CBORE_DIAM = 9.5
M5_CBORE_DEPTH = 3.2


def _make_l_bracket() -> bd.Part:
    with bd.BuildPart() as bp:
        # Horizontal mounting base
        bd.Box(BASE_WIDTH, BASE_DEPTH, WALL_THICKNESS, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN))

        # Vertical motor faceplate at Y = 0..WALL_THICKNESS
        bd.Box(
            BASE_WIDTH,
            WALL_THICKNESS,
            VERTICAL_HEIGHT,
            align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN),
        )

        # Twin triangular gusset ribs on left & right edges
        for side in (-1, 1):
            x_center = side * (BASE_WIDTH / 2.0 - WALL_THICKNESS / 2.0)
            with bd.BuildSketch(bd.Plane.YZ.offset(x_center)):
                with bd.BuildLine():
                    bd.Polyline(
                        (WALL_THICKNESS, WALL_THICKNESS),
                        (BASE_DEPTH - 4.0, WALL_THICKNESS),
                        (WALL_THICKNESS, VERTICAL_HEIGHT - 8.0),
                        close=True,
                    )
                bd.make_face()
            bd.extrude(amount=WALL_THICKNESS / 2.0, both=True)

        # Vertical outer fillets along Z
        outer_z_edges = (
            bp.edges()
            .filter_by(bd.Axis.Z)
            .filter_by_position(bd.Axis.Y, BASE_DEPTH - 1.0, BASE_DEPTH + 1.0)
        )
        if outer_z_edges:
            bd.fillet(outer_z_edges, radius=4.0)

        # Counterbored M5 mounting holes on horizontal base (4x)
        base_top = (
            bp.faces()
            .filter_by(bd.Axis.Z)
            .filter_by_position(bd.Axis.Z, WALL_THICKNESS - 0.1, WALL_THICKNESS + 0.1)[0]
        )
        with bd.Locations(base_top):
            with bd.Locations((0, 0)):
                for sx in (-19.0, 19.0):
                    for sy in (-6.0, 10.0):
                        with bd.Locations((sx, sy)):
                            bd.CounterBoreHole(
                                radius=M5_CLEARANCE_DIAM / 2.0,
                                counter_bore_radius=M5_CBORE_DIAM / 2.0,
                                counter_bore_depth=M5_CBORE_DEPTH,
                                depth=WALL_THICKNESS + 1.0,
                            )

        # NEMA-17 pilot bore + 4x M3 bolt holes on vertical front face (Y = 0)
        front_face = bp.faces().sort_by(bd.Axis.Y)[0]
        motor_z = VERTICAL_HEIGHT - 24.0
        with bd.Locations(bd.Plane(origin=(0, 0, motor_z), z_dir=(0, -1, 0), x_dir=(1, 0, 0))):
            bd.Hole(radius=NEMA_PILOT_DIAM / 2.0, depth=WALL_THICKNESS + 2.0)
            with bd.GridLocations(NEMA_BOLT_SPAN, NEMA_BOLT_SPAN, 2, 2):
                bd.Hole(radius=M3_CLEARANCE_DIAM / 2.0, depth=WALL_THICKNESS + 2.0)

    part = bp.part
    part.label = "nema17_bracket"
    return part


def _make_isolation_spacer() -> bd.Part:
    """Thin 3mm vibration-damping spacer seated flush on the front face (Y = -3..0)."""
    motor_z = VERTICAL_HEIGHT - 24.0
    spacer_t = 3.0
    with bd.BuildPart() as bp:
        with bd.Locations(bd.Plane(origin=(0, -spacer_t, motor_z), z_dir=(0, 1, 0), x_dir=(1, 0, 0))):
            with bd.BuildSketch():
                bd.RectangleRounded(42.0, 42.0, radius=3.5)
            bd.extrude(amount=spacer_t)
            bd.Hole(radius=NEMA_PILOT_DIAM / 2.0, depth=spacer_t + 1.0)
            with bd.GridLocations(NEMA_BOLT_SPAN, NEMA_BOLT_SPAN, 2, 2):
                bd.Hole(radius=M3_CLEARANCE_DIAM / 2.0, depth=spacer_t + 1.0)
    part = bp.part
    part.label = "motor_spacer"
    return part


def build() -> dict[str, bd.Part]:
    return {
        "nema17_bracket": _make_l_bracket(),
        "motor_spacer": _make_isolation_spacer(),
    }


# Reference 2020 aluminum extrusion sitting underneath Z = -20..0 (non-BOM keepout checked for collisions)
__offshape_keepouts__ = {
    "extrusion_2020_ref": bd.Pos(0, BASE_DEPTH / 2.0, -10.0) * bd.Box(BASE_WIDTH + 30.0, 20.0, 20.0),
}
