# Renders the keyboard with its keycaps from a TOML config.
# Usage: blender -b -P render/render.py -- render/keyboard.toml [--preview]
# --preview renders a quarter-size image into a temporary directory and prints its path.

import math
import os
import re
import subprocess
import sys
import tempfile
import tomllib

import bmesh
import bpy
from mathutils import Vector

MM = 0.001


def linear(hex_colour):
    channels = []
    for i in (1, 3, 5):
        c = int(hex_colour[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return (*channels, 1.0)


def material(name, colour, roughness, metallic=0.0, coat=0.0, specular=0.5):
    mat = bpy.data.materials.new(name)
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = linear(colour)
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Coat Weight"].default_value = coat
    bsdf.inputs["Specular IOR Level"].default_value = specular
    return mat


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
    """A rounded block in mm with a filleted top edge and its base at z = 0."""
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
    bmesh.ops.scale(mesh_builder, vec=(MM, MM, MM), verts=mesh_builder.verts)

    mesh = bpy.data.meshes.new(name)
    mesh_builder.to_mesh(mesh)
    mesh_builder.free()
    mesh.shade_smooth()
    mesh.set_sharp_from_angle(angle=math.radians(40))
    return mesh


# Config

arguments = sys.argv[sys.argv.index("--") + 1:]
config_path = os.path.abspath(arguments[0])
with open(config_path, "rb") as config_file:
    config = tomllib.load(config_file)
config_dir = os.path.dirname(config_path)
pcb_path = os.path.join(config_dir, config["pcb"])
preview = "--preview" in arguments

board = config["board"]
keycap = config["keycap"]
touchpad = config["touchpad"]
scene_config = config["scene"]
board_top = board["thickness_mm"] * MM
board_bottom = -board["thickness_mm"] * MM

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

# Layout: keycap outlines and legends on Dwgs.User, switch positions from the footprints.

pcb_text = open(pcb_path).read()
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
    x, y = map(float, re.search(r"\n\t\t\(at ([-\d.]+) ([-\d.]+)", block).groups())
    caps = [o for o in outlines if o[0] < x < o[2] and o[1] < y < o[3] and o[3] - o[1] < 20]
    if len(caps) != 1:
        sys.exit(f"{reference}: expected one keycap outline, found {len(caps)}")

    outline = caps[0]
    legends = sorted((t for t in texts if outline[0] < t[1] < outline[2] and outline[1] < t[2] < outline[3]),
                     key=lambda t: t[2])
    keys.append({"reference": reference, "name": legends[-1][0] if legends else reference,
                 "outline": outline, "legends": legends})

touchpads = [o for o in outlines if o[2] - o[0] > 60 and o[3] - o[1] > 40]
if len(touchpads) != 1:
    sys.exit(f"expected one touchpad outline, found {len(touchpads)}")
touchpad_outline = touchpads[0]

# Board: KiCad's 3D export of the top board and parts, and a bare copy below it as the bottom board.

glb_path = os.path.join(tempfile.mkdtemp(prefix="keyboard-render-"), "board.glb")
subprocess.run(["kicad-cli", "pcb", "export", "glb", "-f", "-o", glb_path,
                "--include-tracks", "--include-pads", "--include-zones",
                "--include-silkscreen", "--include-soldermask", "--user-origin", "0x0mm", pcb_path],
               check=True, stdout=subprocess.DEVNULL)
bpy.ops.import_scene.gltf(filepath=glb_path)
os.remove(glb_path)

mask = material("Solder mask", board["mask_colour"], board["mask_roughness"], coat=0.15)
silkscreen = material("Silkscreen", board["silk_colour"], 0.7)
gold = material("ENIG", board["gold_colour"], 0.22, metallic=1.0)
fr4 = material("FR4", board["fr4_colour"], 0.6)
layers = []
for obj in bpy.data.objects:
    if obj.type != "MESH" or obj.parent is None or obj.parent.parent is not None:
        continue

    bottom = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box) / MM
    top = max((obj.matrix_world @ Vector(c)).z for c in obj.bound_box) / MM
    obj.data.materials.clear()
    if top - bottom < 0.001 and top > 1.57:
        obj.data.materials.append(silkscreen)
    elif top - bottom < 0.001:
        obj.data.materials.append(mask)
    elif bottom > -0.01:
        obj.data.materials.append(fr4)
    else:
        obj.data.materials.append(gold)
    layers.append(obj)

switch_housing = material("Switch housing", board["switch_housing_colour"], 0.45)
switch_stem = material("Switch stem", board["switch_stem_colour"], 0.4)
for obj in bpy.data.objects:
    if obj.type != "MESH" or not obj.parent or not obj.parent.name.startswith("SW"):
        continue

    for slot in obj.material_slots:
        colour = slot.material.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value
        if min(colour[:3]) > 0.9:
            slot.material = switch_housing
        elif colour[0] > 0.2 and colour[1] < 0.1:
            slot.material = switch_stem

for obj in layers:
    copy = obj.copy()
    copy.parent = None
    copy.matrix_world = obj.matrix_world.copy()
    copy.location.z -= board["thickness_mm"] * MM
    scene.collection.objects.link(copy)

for obj in bpy.data.objects:
    if obj.type == "MESH":
        obj.data.shade_smooth()
        obj.data.set_sharp_from_angle(angle=math.radians(35))

# Keycaps and legends

font = bpy.data.fonts.load(os.path.join(config_dir, keycap["legend_font"])) if keycap["legend_font"] else None
probe = bpy.data.objects.new("Legend size probe", bpy.data.curves.new("Legend size probe", "FONT"))
probe.data.body = "H"
if font:
    probe.data.font = font
scene.collection.objects.link(probe)
bpy.context.view_layer.update()
probe_ys = [Vector(c).y for c in probe.bound_box]
legend_size = keycap["legend_scale"] / (max(probe_ys) - min(probe_ys))
bpy.data.objects.remove(probe)

cap_base = board_top + (keycap["top_mm"] - keycap["thickness_mm"]) * MM
cap_top = board_top + keycap["top_mm"] * MM
overrides = config.get("keys", {})
meshes = {}
materials = {}
for key in keys:
    x1, y1, x2, y2 = key["outline"]
    override = overrides.get(key["reference"], overrides.get(key["name"], {}))
    cap_colour = override.get("colour", keycap["colour"])
    legend_colour = override.get("legend_colour", keycap["legend_colour"])
    for colour, roughness in ((cap_colour, keycap["roughness"]), (legend_colour, 0.6)):
        if (colour, roughness) not in materials:
            materials[colour, roughness] = material(f"Keycap {colour}", colour, roughness,
                                                    specular=keycap["specular"])

    size = (round(x2 - x1, 3), round(y2 - y1, 3))
    if size not in meshes:
        meshes[size] = cap_mesh(f"Keycap {size[0]} x {size[1]}", *size, keycap["thickness_mm"],
                                keycap["corner_radius_mm"], keycap["top_corner_radius_mm"],
                                keycap["taper_mm"], keycap["top_fillet_mm"])
        meshes[size].materials.append(None)
    cap = bpy.data.objects.new(f"Keycap {key['reference']}", meshes[size])
    cap.location = ((x1 + x2) / 2 * MM, -(y1 + y2) / 2 * MM, cap_base)
    scene.collection.objects.link(cap)
    cap.material_slots[0].link = "OBJECT"
    cap.material_slots[0].material = materials[cap_colour, keycap["roughness"]]

    for body, x, y, text_size in key["legends"]:
        curve = bpy.data.curves.new(f"Legend {key['reference']} {body}", "FONT")
        curve.body = body
        if font:
            curve.font = font
        curve.size = text_size * legend_size * MM
        curve.align_x = "CENTER"
        curve.align_y = "CENTER"
        curve.materials.append(materials[legend_colour, 0.6])
        legend = bpy.data.objects.new(curve.name, curve)
        legend.location = (x * MM, -y * MM, cap_top + 0.01 * MM)
        scene.collection.objects.link(legend)

# Touchpad: a housing on the board with the touch surface set into its top.

x1, y1, x2, y2 = touchpad_outline
housing = bpy.data.objects.new("Touchpad housing", cap_mesh(
    "Touchpad housing", x2 - x1, y2 - y1, touchpad["top_mm"], 2.0, 2.0, 0.0, 0.8))
housing.location = ((x1 + x2) / 2 * MM, -(y1 + y2) / 2 * MM, board_top)
housing.data.materials.append(material("Touchpad housing", touchpad["housing_colour"], keycap["roughness"]))
scene.collection.objects.link(housing)

surface = bpy.data.objects.new("Touchpad surface", cap_mesh(
    "Touchpad surface", touchpad["surface_width_mm"], touchpad["surface_depth_mm"], 0.3, 1.5, 1.5, 0.0, 0.15))
surface.location = ((x1 + x2) / 2 * MM, -(y1 + y2) / 2 * MM, board_top + (touchpad["top_mm"] - 0.25) * MM)
surface.data.materials.append(material("Touchpad surface", touchpad["surface_colour"],
                                       touchpad["surface_roughness"], coat=0.3))
scene.collection.objects.link(surface)

# Desk, lights and camera

xs = [v for outline in [key["outline"] for key in keys] + [touchpad_outline] for v in (outline[0], outline[2])]
ys = [v for outline in [key["outline"] for key in keys] + [touchpad_outline] for v in (outline[1], outline[3])]
centre = Vector(((min(xs) + max(xs)) / 2 * MM, -(min(ys) + max(ys)) / 2 * MM, 0))

bpy.ops.mesh.primitive_plane_add(size=20, location=(centre.x, centre.y, board_bottom))
desk = bpy.context.active_object
desk.name = "Desk"
desk.data.materials.append(material("Desk", scene_config["desk_colour"], scene_config["desk_roughness"]))

world = bpy.data.worlds.new("World")
scene.world = world
environment = world.node_tree.nodes.new("ShaderNodeTexEnvironment")
environment.image = bpy.data.images.load(os.path.join(
    bpy.utils.system_resource("DATAFILES", path="studiolights/world"), scene_config["hdri"] + ".exr"))
background = world.node_tree.nodes["Background"]
background.inputs["Strength"].default_value = scene_config["hdri_strength"]
world.node_tree.links.new(environment.outputs["Color"], background.inputs["Color"])

light = bpy.data.objects.new("Key light", bpy.data.lights.new("Key light", "AREA"))
light.data.shape = "DISK"
light.data.size = 0.6
light.data.energy = scene_config["key_light_w"]
azimuth = math.radians(scene_config["key_light_azimuth_deg"])
elevation = math.radians(scene_config["key_light_elevation_deg"])
light.location = centre + 0.9 * Vector((-math.sin(azimuth) * math.cos(elevation),
                                        -math.cos(azimuth) * math.cos(elevation), math.sin(elevation)))
light.rotation_euler = (centre - light.location).to_track_quat("-Z", "Y").to_euler()
scene.collection.objects.link(light)

camera_config = config["camera"]
target = centre + Vector((0, 0, keycap["top_mm"] * MM / 2))
elevation = math.radians(camera_config["elevation_deg"])
camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
camera.data.lens = camera_config["lens_mm"]
camera.data.sensor_width = 36
camera.location = target + camera_config["distance_mm"] * MM * Vector((0, -math.cos(elevation), math.sin(elevation)))
camera.rotation_euler = (target - camera.location).to_track_quat("-Z", "Y").to_euler()
scene.collection.objects.link(camera)
scene.camera = camera

# Render

render = config["render"]
scene.render.engine = "CYCLES"
scene.cycles.device = "CPU"
scene.render.threads_mode = "FIXED"
scene.render.threads = render["threads"]
scene.render.resolution_x = render["width"] // 4 if preview else render["width"]
scene.render.resolution_y = render["height"] // 4 if preview else render["height"]
scene.render.resolution_percentage = 100
scene.cycles.samples = 32 if preview else render["samples"]
scene.cycles.use_denoising = True
scene.view_settings.exposure = render["exposure"]
scene.view_settings.look = render["look"]
scene.render.image_settings.file_format = "JPEG"
scene.render.image_settings.quality = 95
output_path = os.path.join(config_dir, config["output"])
if preview:
    output_path = os.path.join(tempfile.mkdtemp(prefix="keyboard-preview-"), os.path.basename(output_path))
scene.render.filepath = output_path
bpy.ops.render.render(write_still=True)
