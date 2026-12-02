# Builds the printable keycaps as a Bambu Studio project from a TOML config.
# Usage: blender -b -P keycaps/keycaps.py -- keycaps/keycaps.toml
# Needs OpenSCAD, fontconfig's fc-scan and Bambu Studio, and Bambu Studio must have been opened once.

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keycap_geometry  # noqa: E402


def triangles(obj, transform):
    mesh = obj.data
    mesh.calc_loop_triangles()
    vertices = [transform @ obj.matrix_world @ vertex.co for vertex in mesh.vertices]
    return vertices, [tuple(triangle.vertices) for triangle in mesh.loop_triangles]


def preset(index, kind, name):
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
printer = config["printer"]
height = keyboard["keycap"]["thickness_mm"]
work_dir = tempfile.mkdtemp(prefix="keycaps-")

# Bambu Studio presets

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

# Keycaps

bpy.ops.wm.read_factory_settings(use_empty=True)
keys, _ = keycap_geometry.build(keyboard, os.path.dirname(keyboard_path))

# Filaments, legend colours first so legends print first on every layer

colours = []
for colour in [key["legend_colour"] for key in keys if key["legends"]] + [key["colour"] for key in keys]:
    colour = colour.upper()
    if colour not in colours:
        colours.append(colour)

# Face down on the bed

placed = []
for key in keys:
    x1, y1, x2, y2 = key["outline"]
    centre = Vector(((x1 + x2) / 2, -(y1 + y2) / 2, 0))
    to_print = Matrix.Translation((0, 0, height)) @ Matrix.Rotation(math.pi, 4, "X") @ Matrix.Translation(-centre)
    placed.append({"key": key, "size": (x2 - x1, y2 - y1),
                   "parts": [(role, colours.index(colour.upper()) + 1, *triangles(obj, to_print))
                             for role, colour, obj in key["parts"]]})

# Plate layout. The prime tower goes in the front right corner, where it has room to grow with each added
# filament and misses the front left excluded area on X1 beds.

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

# Geometry 3MF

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

# Bambu Studio project

preset_paths = []
process.update(wipe_tower_x=[f"{bed_x + bed_width - 15 - float(process['prime_tower_width'])}"],
               wipe_tower_y=[f"{bed_y + 15}"], sparse_infill_density="100%",
               sparse_infill_pattern="zig-zag",
               top_surface_pattern="hilbertcurve", bottom_surface_pattern="hilbertcurve")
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
