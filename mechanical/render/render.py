# Renders the keyboard with its keycaps from a TOML config.
# Usage: blender -b -P mechanical/render/render.py -- mechanical/keyboard.toml [--preview]
# --preview renders a quarter-size image into a temporary directory and prints its path.
# Needs KiCad's kicad-cli, OpenSCAD and fontconfig's fc-scan.

import math
import os
import re
import subprocess
import sys
import tempfile
import tomllib

import bmesh
import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "keycaps"))
import keycap_geometry  # noqa: E402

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
pcb_text = open(pcb_path).read()
board_thickness = float(re.search(r"\(general\s+\(thickness ([\d.]+)\)", pcb_text).group(1)) * MM
mask_thickness = {side: float(re.search(rf'\(layer "{side}\.Mask"(?:[^()]|\([^()]*\))*?\(thickness ([\d.]+)\)',
                                        pcb_text).group(1)) * MM for side in ("F", "B")}
board_top = board_thickness
board_bottom = -board_thickness

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

# Keycaps: the printed geometry, raised onto the switches

keys, touchpad_outline = keycap_geometry.build(config, config_dir)
cap_base = Matrix.Translation((0, 0, board_top + (keycap_geometry.CAP_TOP_MM - keycap_geometry.CAP_HEIGHT_MM) * MM)) @ \
    Matrix.Scale(MM, 4)
materials = {}
for key in keys:
    for role, colour, obj in key["parts"]:
        roughness = keycap["roughness"] if role == "cap" else 0.6
        if (colour, roughness) not in materials:
            materials[colour, roughness] = material(f"Keycap {colour}", colour, roughness,
                                                    specular=keycap["specular"])
        obj.matrix_world = cap_base @ obj.matrix_world
        obj.data.materials.clear()
        obj.data.materials.append(materials[colour, roughness])

# Board: KiCad's 3D export of the top board and parts, and a bare copy below it as the bottom board.

glb_path = os.path.join(tempfile.mkdtemp(prefix="keyboard-render-"), "board.glb")
subprocess.run(["kicad-cli", "pcb", "export", "glb", "-f", "-o", glb_path,
                "--include-tracks", "--include-pads", "--include-zones",
                "--include-silkscreen", "--include-soldermask", "--no-extra-pad-thickness", "--user-origin", "0x0mm",
                pcb_path],
               check=True, stdout=subprocess.DEVNULL)
bpy.ops.import_scene.gltf(filepath=glb_path)
os.remove(glb_path)

mask = material("Solder mask", board["mask_colour"], board["mask_roughness"], coat=0.15)
silkscreen = material("Silkscreen", board["silk_colour"], 0.7)
gold = material("ENIG", board["gold_colour"], 0.22, metallic=1.0)
fr4 = material("FR4", board["fr4_colour"], 0.6)
layers = []
mask_faces = []
coppers = []
for obj in bpy.data.objects:
    if obj.type != "MESH" or obj.parent is None or obj.parent.parent is not None:
        continue

    bottom = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box) / MM
    top = max((obj.matrix_world @ Vector(c)).z for c in obj.bound_box) / MM
    obj.data.materials.clear()
    if top - bottom < 0.001 and top > 1.57:
        obj.data.materials.append(silkscreen)
        layers.append(obj)
    elif top - bottom < 0.001:
        mask_faces.append(obj)
    elif bottom > -0.01:
        obj.data.materials.append(fr4)
        fr4_bottom, fr4_top = bottom * MM, top * MM
        layers.append(obj)
    else:
        obj.data.materials.append(gold)
        coppers.append(obj)
        layers.append(obj)

# Solder mask: KiCad's flat mask faces become a layer of the stackup thickness on the FR4, raised over the copper it
# covers.

for copper in coppers:
    builder = bmesh.new()
    builder.from_mesh(copper.data)
    bmesh.ops.remove_doubles(builder, verts=builder.verts, dist=1e-9)
    builder.to_mesh(copper.data)
    builder.free()

for mask_face in mask_faces:
    face_z = (mask_face.matrix_world @ mask_face.data.vertices[0].co).z
    top_side = face_z > fr4_top
    surface = fr4_top if top_side else fr4_bottom
    outward = 1 if top_side else -1
    thickness = mask_thickness["F" if top_side else "B"]

    builder = bmesh.new()
    builder.from_mesh(mask_face.data)
    builder.transform(mask_face.matrix_world)
    bmesh.ops.remove_doubles(builder, verts=builder.verts, dist=1e-9)
    for vertex in builder.verts:
        vertex.co.z = surface
    extruded = bmesh.ops.extrude_face_region(builder, geom=builder.faces[:])
    outer = [element for element in extruded["geom"] if isinstance(element, bmesh.types.BMVert)]
    bmesh.ops.recalc_face_normals(builder, faces=builder.faces[:])

    for vertex in outer:
        vertex.co.z = face_z
    region = bpy.data.objects.new("Mask region", bpy.data.meshes.new("Mask region"))
    builder.to_mesh(region.data)
    scene.collection.objects.link(region)

    for vertex in outer:
        vertex.co.z = surface + outward * thickness
    layer = bpy.data.objects.new("Solder mask", bpy.data.meshes.new("Solder mask"))
    builder.to_mesh(layer.data)
    builder.free()
    layer.data.materials.append(mask)
    scene.collection.objects.link(layer)
    layers.append(layer)

    for copper in coppers:
        intersect = copper.modifiers.new("Mask region", "BOOLEAN")
        intersect.operation = "INTERSECT"
        intersect.solver = "MANIFOLD"
        intersect.object = region
        covered = bpy.data.objects.new("Solder mask over copper", bpy.data.meshes.new_from_object(
            copper.evaluated_get(bpy.context.evaluated_depsgraph_get())))
        copper.modifiers.remove(intersect)
        covered.matrix_world = Matrix.Translation((0, 0, outward * thickness)) @ copper.matrix_world
        covered.data.materials.clear()
        covered.data.materials.append(mask)
        scene.collection.objects.link(covered)
        layers.append(covered)

    bpy.data.objects.remove(region)
    bpy.data.objects.remove(mask_face)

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
    copy.location.z -= board_thickness
    scene.collection.objects.link(copy)

# Touchpad

x1, y1, x2, y2 = touchpad_outline
touchpad_top = 10.0
housing_mesh = keycap_geometry.cap_mesh("Touchpad housing", x2 - x1, y2 - y1, touchpad_top, 2.0, 2.0, 0.8)
housing_mesh.transform(Matrix.Scale(MM, 4))
housing = bpy.data.objects.new("Touchpad housing", housing_mesh)
housing.location = ((x1 + x2) / 2 * MM, -(y1 + y2) / 2 * MM, board_top)
housing.data.materials.append(material("Touchpad housing", touchpad["housing_colour"], keycap["roughness"]))
scene.collection.objects.link(housing)

surface_mesh = keycap_geometry.cap_mesh("Touchpad surface", 65, 49, 0.3, 1.5, 1.5, 0.15)
surface_mesh.transform(Matrix.Scale(MM, 4))
surface = bpy.data.objects.new("Touchpad surface", surface_mesh)
surface.location = ((x1 + x2) / 2 * MM, -(y1 + y2) / 2 * MM, board_top + (touchpad_top - 0.25) * MM)
surface.data.materials.append(material("Touchpad surface", touchpad["surface_colour"],
                                       touchpad["surface_roughness"], coat=0.3))
scene.collection.objects.link(surface)

board_meshes = {layer.data for layer in layers}
for obj in bpy.data.objects:
    if obj.type == "MESH" and obj.data not in board_meshes:
        obj.data.shade_smooth()
        obj.data.set_sharp_from_angle(angle=math.radians(35))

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
target = centre + Vector((0, 0, keycap_geometry.CAP_TOP_MM * MM / 2))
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
output_path = os.path.join(config_dir, render["output"])
if preview:
    output_path = os.path.join(tempfile.mkdtemp(prefix="keyboard-preview-"), os.path.basename(output_path))
scene.render.filepath = output_path
bpy.ops.render.render(write_still=True)
