# Builds the printable keycaps as a Bambu Studio project from a TOML config.
# Usage: blender -b -P keycaps/keycaps.py -- keycaps/keycaps.toml
# Needs OpenSCAD, fontconfig's fc-scan and Bambu Studio, and Bambu Studio must have been opened once.
# Each cap prints face down with its legend inlaid in the top. Legend filaments print first on every layer.

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

import bmesh
import bpy
from mathutils import Matrix, Vector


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


def cap_mesh(name, width, depth, height, radius, top_radius, taper, fillet):
    """A rounded block in mm with a filleted top edge and its base at z = 0. Same shape as render.py."""
    profile = [(0.0, 0.0), (taper, height - fillet)]
    for step in range(1, 7):
        angle = math.radians(15 * step)
        profile.append((taper + fillet * (1 - math.cos(angle)), height - fillet + fillet * math.sin(angle)))

    mesh_builder = bmesh.new()
    loops = []
    for inset, z in profile:
        half_width, half_depth = width / 2 - inset, depth / 2 - inset
        corner = min(radius + (top_radius - radius) * inset / (taper + fillet), half_width, half_depth)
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


def triangles(obj, transform):
    mesh = obj.data
    mesh.calc_loop_triangles()
    vertices = [transform @ obj.matrix_world @ vertex.co for vertex in mesh.vertices]
    return vertices, [tuple(triangle.vertices) for triangle in mesh.loop_triangles]


def scad_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def outlines_2d(font_path, shapes):
    """OpenSCAD's polygons for 2D shapes, in mm with y up. OpenSCAD merges overlapping and self-crossing
    glyph outlines, which Inter has, into simple polygons."""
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


def preset(index, kind, name):
    """A Bambu Studio system preset with everything it inherits merged in."""
    if (kind, name) not in index:
        sys.exit(f'no {kind} preset named "{name}" in the Bambu Studio presets')

    settings = index[kind, name]
    merged = preset(index, kind, settings["inherits"]) if settings.get("inherits") else {}
    merged.update(settings)
    merged.pop("inherits", None)
    return merged


# Config

arguments = sys.argv[sys.argv.index("--") + 1:]
config_path = os.path.abspath(arguments[0])
with open(config_path, "rb") as config_file:
    config = tomllib.load(config_file)
config_dir = os.path.dirname(config_path)
keyboard_path = os.path.join(config_dir, config["keyboard"])
with open(keyboard_path, "rb") as keyboard_file:
    keyboard = tomllib.load(keyboard_file)
keyboard_dir = os.path.dirname(keyboard_path)
keycap = keyboard["keycap"]
overrides = keyboard.get("keys", {})
printer = config["printer"]
height = keycap["thickness_mm"]
contact = 8.0 - (keycap["top_mm"] - height)  # Choc stem top is 8.0 mm above the board, from the PG1350 drawing.
work_dir = tempfile.mkdtemp(prefix="keycaps-")

# Layout: keycap outlines and legends on Dwgs.User, switch positions from the footprints, as in render.py.

pcb_text = open(os.path.join(keyboard_dir, keyboard["pcb"])).read()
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
    size = float(re.search(r"\(size ([-\d.]+) ", block).group(1))
    texts.append((body, x, y, size))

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
    keys.append({"reference": reference, "name": name, "switch": (x, y), "outline": outline, "legends": legends,
                 "colour": override.get("colour", keycap["colour"]).upper(),
                 "legend_colour": override.get("legend_colour", keycap["legend_colour"]).upper()})

# Filaments: one per colour, legend colours first so they print first on every layer.

colours = []
for colour in [key["legend_colour"] for key in keys if key["legends"]] + [key["colour"] for key in keys]:
    if colour not in colours:
        colours.append(colour)

# Legend font: legend_font, or Blender's built-in Inter as in render.py. OpenSCAD only loads a font file named
# .ttf or .otf, but FreeType reads the real format.

font_path = os.path.join(work_dir, "legend.ttf")
shutil.copyfile(os.path.join(keyboard_dir, keycap["legend_font"]) if keycap["legend_font"] else
                os.path.join(bpy.utils.system_resource("DATAFILES", path="fonts"), "Inter.woff2"), font_path)
font_name = subprocess.run(["fc-scan", "--format", "%{family[0]}:style=Regular\n", font_path], check=True,
                           capture_output=True, text=True).stdout.split("\n")[0]
h_points = [point for polygon in outlines_2d(font_path, f"text(\"H\", size=10, font={scad_string(font_name)});")
            for point in polygon]
cap_height_per_size = (max(y for x, y in h_points) - min(y for x, y in h_points)) / 10

# Presets: Bambu Studio's system presets, from the folder in the config or the copy in Bambu Studio's user folder.

profiles_dir = printer["profiles"]
if not profiles_dir and sys.platform == "darwin":
    profiles_dir = os.path.expanduser("~/Library/Application Support/BambuStudio/system")
elif not profiles_dir and sys.platform == "win32":
    profiles_dir = os.path.join(os.environ["APPDATA"], "BambuStudio", "system")
elif not profiles_dir:
    profiles_dir = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                                "BambuStudio", "system")
if not os.path.isdir(profiles_dir):
    sys.exit(f"no Bambu Studio presets in {profiles_dir}: open Bambu Studio once, or set profiles in {config_path}")

preset_index = {}
for directory, _, files in os.walk(profiles_dir):
    for file_name in files:
        if not file_name.endswith(".json"):
            continue

        with open(os.path.join(directory, file_name)) as preset_file:
            settings = json.load(preset_file)
        if settings.get("type") in ("machine", "process", "filament") and "name" in settings:
            preset_index[settings["type"], settings["name"]] = settings

machine = preset(preset_index, "machine", printer["machine"])
process = preset(preset_index, "process", printer["process"])
filament = preset(preset_index, "filament", printer["filament"])
bed = [tuple(map(float, point.split("x"))) for point in machine["printable_area"]]
bed_x, bed_y = min(x for x, y in bed), min(y for x, y in bed)
bed_width, bed_depth = max(x for x, y in bed) - bed_x, max(y for x, y in bed) - bed_y

# Keycaps, modelled in board coordinates (x right, y up, z up) with each cap's base at z = 0.

bpy.ops.wm.read_factory_settings(use_empty=True)
placed = []
for key in keys:
    x1, y1, x2, y2 = key["outline"]
    width, depth = x2 - x1, y2 - y1
    centre = Vector(((x1 + x2) / 2, -(y1 + y2) / 2, 0))
    stem = Vector((key["switch"][0], -key["switch"][1], 0))
    shape = (keycap["corner_radius_mm"], keycap["top_corner_radius_mm"], keycap["taper_mm"],
             keycap["top_fillet_mm"])

    # The skirt clears the 13.8 mm switch housing. The cavity roof rests on the stem top.
    cap = mesh_object("cap", cap_mesh("cap", width, depth, height, *shape), centre)
    inner_radius = max(keycap["corner_radius_mm"] - 1.0, 0.3)
    cavity = mesh_object("cavity", cap_mesh("cavity", width - 2.0, depth - 2.0, contact + 1, inner_radius,
                                            inner_radius, 0.0, 0.01), centre + Vector((0, 0, -1)))
    boolean(cap, cavity, "DIFFERENCE")

    # Legs for the stem's two 1.2 × 3.0 mm slots, 5.7 mm apart. Each is built tip up and turned over.
    for side in (-1, 1):
        leg = mesh_object("leg", cap_mesh("leg", 1.15, 2.95, 2.8 + 0.5, 0.1, 0.1, 0.0, 0.25),
                          stem + Vector((side * 5.7 / 2, 0, contact + 0.5)), (math.pi, 0, 0))
        boolean(cap, leg, "UNION")

    # Legend: each outline becomes a prism 0.6 mm deep, three 0.2 mm layers. Holes are cut from the outline
    # that holds them, then the outlines are joined and cut into the cap.
    parts = [("cap", colours.index(key["colour"]) + 1, cap)]
    if key["legends"]:
        shapes = []
        for body, x, y, text_size in key["legends"]:
            cap_height = text_size * keycap["legend_scale"]
            shapes.append(f"translate([{x}, {-y - cap_height / 2}]) text({scad_string(body)}, "
                          f"size={cap_height / cap_height_per_size}, font={scad_string(font_name)}, "
                          f"halign=\"center\", valign=\"baseline\");")
        polygons = outlines_2d(font_path, "\n".join(shapes))
        outer_sign = math.copysign(1, signed_area(max(polygons, key=lambda p: abs(signed_area(p)))))
        outers = [p for p in polygons if signed_area(p) * outer_sign > 0]
        holes = [p for p in polygons if signed_area(p) * outer_sign < 0]

        solids = [prism(polygon, height - 0.6, height + 0.2) for polygon in outers]
        for hole in holes:
            px, py = hole[0]
            owner = None
            for i, outer in enumerate(outers):
                crossings = sum(1 for (ax, ay), (bx, by) in zip(outer, outer[1:] + outer[:1])
                                if (ay > py) != (by > py) and px < ax + (py - ay) * (bx - ax) / (by - ay))
                if crossings % 2 and (owner is None or abs(signed_area(outer)) < abs(signed_area(outers[owner]))):
                    owner = i
            boolean(solids[owner], prism(hole, height - 0.7, height + 0.3), "DIFFERENCE")
        legend = solids[0]
        for solid in solids[1:]:
            boolean(legend, solid, "UNION")

        legend_copy = legend.copy()
        legend_copy.data = legend.data.copy()
        bpy.context.scene.collection.objects.link(legend_copy)
        boolean(cap, legend_copy, "DIFFERENCE")
        boolean(legend, mesh_object("cap copy", cap_mesh("cap copy", width, depth, height, *shape), centre),
                "INTERSECT")
        parts.append(("legend", colours.index(key["legend_colour"]) + 1, legend))

    # Face down: turned over about the cap's x axis, so the top sits on the bed.
    to_print = Matrix.Translation((0, 0, height)) @ Matrix.Rotation(math.pi, 4, "X") @ \
        Matrix.Translation(-centre)
    placed.append({"key": key, "size": (width, depth),
                   "parts": [(name, filament_number, *triangles(obj, to_print))
                             for name, filament_number, obj in parts]})

# Plate layout: rows of caps, widest first, against the back of the bed. The prime tower goes in the front right
# corner, where it has room to grow with each added filament and misses the front left excluded area on X1 beds.

gap = 4.0
placed.sort(key=lambda p: (-p["size"][0], p["key"]["reference"]))
rows, row, row_width = [], [], 0.0
for part in placed:
    if row and row_width + gap + part["size"][0] > bed_width - 2 * gap:
        rows.append(row)
        row, row_width = [], 0.0
    row_width += (gap if row else 0) + part["size"][0]
    row.append(part)
rows.append(row)

total_depth = sum(max(p["size"][1] for p in r) for r in rows) + gap * (len(rows) - 1)
if total_depth > bed_depth - 2 * gap:
    sys.exit(f"the caps need {total_depth:.1f} mm of a {bed_depth:.1f} mm deep bed")

y = bed_y + bed_depth - gap
for r in rows:
    row_depth = max(p["size"][1] for p in r)
    x = bed_x + (bed_width - (sum(p["size"][0] for p in r) + gap * (len(r) - 1))) / 2
    for part in r:
        part["position"] = (x + part["size"][0] / 2, y - row_depth / 2)
        x += part["size"][0] + gap
    y -= row_depth + gap

# Geometry 3MF: one mesh object per part, and one object per keycap that joins its parts.

objects, build, settings = [], [], []
next_id = 1
for part in placed:
    components, part_settings = [], []
    for name, filament_number, vertices, faces in part["parts"]:
        vertex_xml = "".join(f'<vertex x="{v.x:.4f}" y="{v.y:.4f}" z="{v.z:.4f}"/>' for v in vertices)
        face_xml = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
        objects.append(f'<object id="{next_id}" type="model"><mesh><vertices>{vertex_xml}</vertices>'
                       f'<triangles>{face_xml}</triangles></mesh></object>')
        components.append(f'<component objectid="{next_id}"/>')
        part_settings.append(f'<part id="{next_id}" subtype="normal_part"><metadata key="name" value="{name}"/>'
                             f'<metadata key="extruder" value="{filament_number}"/></part>')
        next_id += 1

    label = f'{part["key"]["reference"]} {part["key"]["name"]}'.replace("&", "&amp;").replace('"', "&quot;") \
        .replace("<", "&lt;").replace(">", "&gt;")
    objects.append(f'<object id="{next_id}" type="model"><components>{"".join(components)}</components></object>')
    x, y = part["position"]
    build.append(f'<item objectid="{next_id}" transform="1 0 0 0 1 0 0 0 1 {x:.4f} {y:.4f} 0" printable="1"/>')
    # The classic wall generator drops the thin first-layer strokes that form the legend face.
    settings.append(f'<object id="{next_id}"><metadata key="name" value="{label}"/>'
                    f'<metadata key="extruder" value="{part["parts"][0][1]}"/>'
                    f'<metadata key="wall_generator" value="arachne"/>{"".join(part_settings)}</object>')
    next_id += 1

# Filament order on every layer: [first layer, last layer, filaments...] after the first layer.
sequence = " ".join(str(number) for number in range(1, len(colours) + 1))
geometry_path = os.path.join(work_dir, "geometry.3mf")
with zipfile.ZipFile(geometry_path, "w", zipfile.ZIP_DEFLATED) as archive:
    archive.writestr("[Content_Types].xml",
                     '<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" '
                     'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
                     '<Default Extension="config" ContentType="application/xml"/></Types>')
    archive.writestr("_rels/.rels",
                     '<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
                     'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    archive.writestr("3D/3dmodel.model",
                     '<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<model unit="millimeter" xml:lang="en-US" '
                     'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
                     f'<resources>{"".join(objects)}</resources><build>{"".join(build)}</build></model>')
    archive.writestr("Metadata/model_settings.config",
                     '<?xml version="1.0" encoding="UTF-8"?>\n<config>' + "".join(settings) +
                     '<plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value="Keycaps"/>'
                     '<metadata key="locked" value="false"/>'
                     f'<metadata key="first_layer_print_sequence" value="{sequence}"/>'
                     f'<metadata key="other_layers_print_sequence" value="2 2147483646 {sequence}"/>'
                     '<metadata key="other_layers_print_sequence_nums" value="1"/></plate></config>')

# Project: Bambu Studio adds the printer, process and filament settings to the geometry.

preset_paths = []
process.update(wipe_tower_x=[f"{bed_x + bed_width - 15 - float(process['prime_tower_width'])}"],
               wipe_tower_y=[f"{bed_y + 15}"])
for name, settings in [("machine", machine), ("process", process)] + \
        [(f"filament {number}", dict(filament, filament_colour=[colour]))
         for number, colour in enumerate(colours, 1)]:
    preset_paths.append(os.path.join(work_dir, f"{name}.json"))
    with open(preset_paths[-1], "w") as preset_file:
        json.dump(settings, preset_file)

output_path = os.path.join(config_dir, config["output"])
export = subprocess.run([printer["command"], "--load-settings", ";".join(preset_paths[:2]),
                         "--load-filaments", ";".join(preset_paths[2:]), "--arrange", "0", "--outputdir", work_dir,
                         "--export-3mf", "project.3mf", geometry_path], capture_output=True, text=True)
if export.returncode != 0:
    sys.exit(f"Bambu Studio failed to export the project:\n{export.stdout[-2000:]}{export.stderr[-2000:]}")

shutil.move(os.path.join(work_dir, "project.3mf"), output_path)
shutil.rmtree(work_dir)
print(f"{len(placed)} keycaps in {len(colours)} colours {', '.join(colours)}: {output_path}")
