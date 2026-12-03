# Keycap geometry shared by render/render.py and keycaps/keycaps.py, so the render shows the printed caps.
# Layout comes from the PCB's Dwgs.User layer and footprints. Legend style, stem correction and colours come from
# the keyboard config. Needs OpenSCAD and fontconfig's fc-scan.

import math
import os
import re
import subprocess
import sys
import tempfile

import bmesh
import bpy
from mathutils import Vector

CAP_TOP_MM = 10.0  # above the board
CAP_HEIGHT_MM = 4.8


def top_level_blocks(text, tag):
    blocks = []
    for match in re.finditer(r"\n\t\(" + tag + r"[ \n]", text):
        start = end = match.start() + 2
        depth = 0
        while True:
            char = text[end]
            if char == '"':
                end += 1
                while text[end] != '"':
                    end += 2 if text[end] == "\\" else 1
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        blocks.append(text[start:end + 1])
    return blocks


def cap_mesh(name, width, depth, height, radius, top_radius, fillet):
    """A rounded block in mm with a filleted top edge and its base at z = 0."""
    profile = [(0.0, 0.0), (0.0, height - fillet)]
    if fillet:
        for step in range(1, 7):
            angle = math.radians(15 * step)
            profile.append((fillet * (1 - math.cos(angle)), height - fillet + fillet * math.sin(angle)))

    mesh_builder = bmesh.new()
    loops = []
    for inset, z in profile:
        half_width, half_depth = width / 2 - inset, depth / 2 - inset
        corner = radius + (top_radius - radius) * inset / fillet if inset else radius
        corner = min(corner, half_width, half_depth)
        loop = []
        for centre_x, centre_y, start_angle in ((half_width - corner, half_depth - corner, 0),
                                                (corner - half_width, half_depth - corner, 90),
                                                (corner - half_width, corner - half_depth, 180),
                                                (half_width - corner, corner - half_depth, 270)):
            for step in range(9):
                angle = math.radians(start_angle + 90 * step / 8)
                loop.append(mesh_builder.verts.new((centre_x + corner * math.cos(angle),
                                                    centre_y + corner * math.sin(angle), z)))
        loops.append(loop)

    for lower, upper in zip(loops, loops[1:]):
        count = len(lower)
        for i in range(count):
            mesh_builder.faces.new((lower[i], lower[(i + 1) % count], upper[(i + 1) % count], upper[i]))
    mesh_builder.faces.new(loops[-1])
    mesh_builder.faces.new(list(reversed(loops[0])))

    mesh = bpy.data.meshes.new(name)
    mesh_builder.to_mesh(mesh)
    mesh_builder.free()
    return mesh


def mesh_object(name, mesh, location=(0, 0, 0), rotation=(0, 0, 0)):
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    bpy.context.scene.collection.objects.link(obj)
    return obj


def boolean(target, tool, operation):
    modifier = target.modifiers.new(operation, "BOOLEAN")
    modifier.operation = operation
    modifier.solver = "MANIFOLD"
    modifier.object = tool
    mesh = bpy.data.meshes.new_from_object(target.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    target.modifiers.clear()
    target.data = mesh

    # Glyph outlines that touch at a point leave edges with four faces, which slicers reject as non-manifold.
    mesh_builder = bmesh.new()
    mesh_builder.from_mesh(mesh)
    shared = [edge for edge in mesh_builder.edges if len(edge.link_faces) > 2]
    if shared:
        bmesh.ops.split_edges(mesh_builder, edges=shared, use_verts=True)
        mesh_builder.to_mesh(mesh)
    mesh_builder.free()
    bpy.data.objects.remove(tool)


def scad_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def outlines_2d(font_path, shapes):
    """OpenSCAD merges overlapping and self-crossing glyph outlines into simple polygons."""
    with tempfile.TemporaryDirectory(prefix="keycaps-scad-") as directory:
        scad_path = os.path.join(directory, "legend.scad")
        svg_path = os.path.join(directory, "legend.svg")
        with open(scad_path, "w") as scad:
            scad.write(f"use <{font_path}>\n{shapes}\n")
        subprocess.run(["openscad", "-q", "-o", svg_path, scad_path], check=True)
        svg = open(svg_path).read()

    polygons = []
    for path in re.findall(r'<path d="([^"]*)"', svg):
        for subpath in re.findall(r"M([^Mz]*)z", path):
            points = [(float(x), -float(y)) for x, y in re.findall(r"(-?[\d.e+-]+),(-?[\d.e+-]+)", subpath)]
            if len(points) > 2:
                polygons.append(points)
    return polygons


def signed_area(polygon):
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1])) / 2


def prism(polygon, bottom, top):
    mesh_builder = bmesh.new()
    lower = [mesh_builder.verts.new((x, y, bottom)) for x, y in polygon]
    upper = [mesh_builder.verts.new((x, y, top)) for x, y in polygon]
    if signed_area(polygon) < 0:
        lower.reverse()
        upper.reverse()
    mesh_builder.faces.new(list(reversed(lower)))
    mesh_builder.faces.new(upper)
    count = len(lower)
    for i in range(count):
        mesh_builder.faces.new((lower[i], lower[(i + 1) % count], upper[(i + 1) % count], upper[i]))

    mesh = bpy.data.meshes.new("prism")
    mesh_builder.to_mesh(mesh)
    mesh_builder.free()
    return mesh_object("prism", mesh)


def build(config, config_dir):
    """Builds every keycap in the scene from a keyboard config and returns the keys and the touchpad outline.
    Each key's parts are (role, colour, object), in mm with x right and y up from the PCB origin and the cap's
    base at z = 0. Outlines are (x1, y1, x2, y2) in PCB coordinates."""
    keycap = config["keycap"]
    overrides = config.get("keys", {})
    height = CAP_HEIGHT_MM
    stroke = keycap["legend_stroke_mm"]
    contact = 8.0 - (CAP_TOP_MM - height)  # Choc stem top is 8.0 mm above the board, from the PG1350 drawing.

    # Layout

    pcb_text = open(os.path.join(config_dir, config["pcb"])).read()
    outlines = []
    for block in top_level_blocks(pcb_text, "gr_rect"):
        if '(layer "Dwgs.User")' not in block:
            continue

        x1, y1 = map(float, re.search(r"\(start ([-\d.]+) ([-\d.]+)\)", block).groups())
        x2, y2 = map(float, re.search(r"\(end ([-\d.]+) ([-\d.]+)\)", block).groups())
        outlines.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))

    texts = []
    for block in top_level_blocks(pcb_text, "gr_text"):
        if '(layer "Dwgs.User")' not in block:
            continue

        body = re.sub(r"\\(.)", r"\1", re.match(r'\(gr_text "((?:[^"\\]|\\.)*)"', block).group(1))
        x, y = map(float, re.search(r"\(at ([-\d.]+) ([-\d.]+)", block).groups())
        texts.append((body, x, y))

    keys = []
    for block in top_level_blocks(pcb_text, "footprint"):
        if '"footprints:PG1350"' not in block:
            continue

        reference = re.search(r'\(property "Reference" "([^"]+)"', block).group(1)
        at = re.search(r"\n\t\t\(at ([-\d.]+) ([-\d.]+)( [-\d.]+)?\)", block)
        x, y = float(at.group(1)), float(at.group(2))
        if at.group(3) and float(at.group(3)) % 180:
            sys.exit(f"{reference}: the stem legs need a switch rotated by 0 or 180 degrees")

        caps = [o for o in outlines if o[0] < x < o[2] and o[1] < y < o[3] and o[3] - o[1] < 20]
        if len(caps) != 1:
            sys.exit(f"{reference}: expected one keycap outline, found {len(caps)}")

        outline = caps[0]
        legends = sorted((t for t in texts if outline[0] < t[1] < outline[2] and outline[1] < t[2] < outline[3]),
                         key=lambda t: t[2])
        name = legends[-1][0] if legends else reference
        override = overrides.get(reference, overrides.get(name, {}))
        keys.append({"reference": reference, "name": name, "switch": (x, y), "outline": outline,
                     "legends": legends, "colour": override.get("colour", keycap["colour"]),
                     "legend_colour": override.get("legend_colour", keycap["legend_colour"])})

    touchpads = [o for o in outlines if o[2] - o[0] > 60 and o[3] - o[1] > 40]
    if len(touchpads) != 1:
        sys.exit(f"expected one touchpad outline, found {len(touchpads)}")

    # Legend font, measured on its H so each legend gets its exact cap height and stroke width.

    font_path = os.path.join(config_dir, keycap["legend_font"])
    font_name = subprocess.run(["fc-scan", "--format", "%{family[0]}:style=%{style[0]}\n", font_path], check=True,
                               capture_output=True, text=True).stdout.split("\n")[0]
    h_points = [point for polygon in outlines_2d(font_path, f"text(\"H\", size=10, font={scad_string(font_name)});")
                for point in polygon]
    cap_height_per_size = (max(y for x, y in h_points) - min(y for x, y in h_points)) / 10
    h_xs = sorted({x for x, y in h_points})
    stem_per_size = (h_xs[1] - h_xs[0]) / 10

    # Keycaps

    for key in keys:
        x1, y1, x2, y2 = key["outline"]
        width, depth = x2 - x1, y2 - y1
        centre = Vector(((x1 + x2) / 2, -(y1 + y2) / 2, 0))
        stem = Vector((key["switch"][0], -key["switch"][1], 0))

        # The skirt clears the 13.8 mm switch housing. The cavity roof rests on the stem top.
        cap = mesh_object(f"Keycap {key['reference']}", cap_mesh("cap", width, depth, height, 1.2, 0.8, 0.7), centre)
        cavity = mesh_object("cavity", cap_mesh("cavity", width - 2.0, depth - 2.0, contact + 1, 0.3, 0.3, 0.0),
                             centre + Vector((0, 0, -1)))
        boolean(cap, cavity, "DIFFERENCE")

        # Home keys get a notch in the middle of their front top edge.
        if key["name"] in ("F", "J"):
            notch = mesh_object("notch", cap_mesh("notch", 5.0, 3.0, 2.0, 0.2, 0.2, 0.0),
                                centre + Vector((0, -depth / 2, height - 1.0)))
            boolean(cap, notch, "DIFFERENCE")

        # I-shaped 1.3 × 3.0 mm legs like moulded Choc caps, for the stem's slots 5.7 mm apart. The correction
        # grows the whole outline.
        for side in (-1, 1):
            for leg_width, leg_length, offset in ((0.8, 3.0, 0.0), (1.3, 0.6, -1.2), (1.3, 0.6, 1.2)):
                leg = mesh_object("leg", cap_mesh("leg", leg_width + keycap["stem_correction_mm"],
                                                  leg_length + keycap["stem_correction_mm"], 2.8 + 0.5, 0.1, 0.1, 0.25),
                                  stem + Vector((side * 5.7 / 2, offset, contact + 0.5)), (math.pi, 0, 0))
                boolean(cap, leg, "UNION")

        key["parts"] = [("cap", key["colour"], cap)]
        if not key["legends"]:
            continue

        # Legend, two 0.2 mm layers deep. Characters, shifted characters and words have their own cap heights,
        # which include the outline offset that sets the stroke width. Legends run top to bottom, so the first of
        # a stacked pair is the shifted character.
        shapes = []
        for index, (body, x, y) in enumerate(key["legends"]):
            cap_height = keycap["character_height_mm"]
            if len(body) > 1:
                cap_height = keycap["word_height_mm"]
            elif index == 0 and len(key["legends"]) > 1:
                cap_height = keycap["shifted_height_mm"]
            size = (cap_height - stroke) / (cap_height_per_size - stem_per_size)
            shapes.append(f"translate([{x}, {-y - size * cap_height_per_size / 2}]) "
                          f"offset(delta={(stroke - size * stem_per_size) / 2}) "
                          f"text({scad_string(body)}, size={size}, font={scad_string(font_name)}, "
                          f"halign=\"center\", valign=\"baseline\");")
        polygons = outlines_2d(font_path, "\n".join(shapes))
        outer_sign = math.copysign(1, signed_area(max(polygons, key=lambda p: abs(signed_area(p)))))
        outers = [p for p in polygons if signed_area(p) * outer_sign > 0]
        holes = [p for p in polygons if signed_area(p) * outer_sign < 0]

        solids = [prism(polygon, height - 0.4, height + 0.2) for polygon in outers]
        for hole in holes:
            px, py = hole[0]
            owner = None
            for i, outer in enumerate(outers):
                crossings = sum(1 for (ax, ay), (bx, by) in zip(outer, outer[1:] + outer[:1])
                                if (ay > py) != (by > py) and px < ax + (py - ay) * (bx - ax) / (by - ay))
                if crossings % 2 and (owner is None or abs(signed_area(outer)) < abs(signed_area(outers[owner]))):
                    owner = i
            boolean(solids[owner], prism(hole, height - 0.5, height + 0.3), "DIFFERENCE")
        legend = solids[0]
        legend.name = f"Legend {key['reference']}"
        for solid in solids[1:]:
            boolean(legend, solid, "UNION")

        legend_copy = legend.copy()
        legend_copy.data = legend.data.copy()
        bpy.context.scene.collection.objects.link(legend_copy)
        boolean(cap, legend_copy, "DIFFERENCE")
        boolean(legend, mesh_object("cap copy", cap_mesh("cap copy", width, depth, height, 1.2, 0.8, 0.7), centre),
                "INTERSECT")
        key["parts"].append(("legend", key["legend_colour"], legend))

    return keys, touchpads[0]
