"""Bounded, single-file Blender exports of an explicitly selected starter copy."""

import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

from . import project_kits
from .sandbox import CommandSandbox
from .workspace import Workspace

_GATE = threading.Lock()
_LIMIT = 64 * 1024 * 1024
_SOURCES = {"scene": "Grove.blend", "mesh": "Grove.obj"}
_FORMATS = {"glb", "obj", "stl"}

# This fixed script runs only in an offline sandbox. No user-supplied Python,
# script paths, command options, or file paths are interpolated into the script.
_SCRIPT = """
import bpy
import json
import sys

source, fmt = sys.argv[-2:]
path = "/output/Grove." + fmt

def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)

def read_obj(path):
    bpy.ops.wm.obj_import(filepath=path, forward_axis='NEGATIVE_Y', up_axis='Z')

def count():
    objects = [o for o in bpy.context.scene.objects if o.type == 'MESH' and o.visible_get()]
    vertices = sum(len(o.data.vertices) for o in objects)
    triangles = sum(len(o.data.loop_triangles) for o in objects)
    if not 0 < triangles <= 2000000 or not vertices:
        raise ValueError("no supported geometry")
    return len(objects), triangles

reset()
if source == "scene":
    bpy.ops.wm.open_mainfile(filepath="/source/Grove.blend", load_ui=False, use_scripts=False)
    if bpy.data.libraries or any(i.source=='FILE' and not i.packed_file for i in bpy.data.images):
        raise ValueError("linked resources")
else:
    read_obj("/source/Grove.obj")
count()
for obj in bpy.context.view_layer.objects:
    obj.select_set(obj.type == "MESH" and obj.visible_get())
if fmt == "glb":
    bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", export_yup=True, export_animations=False,
                              export_cameras=False, export_lights=False, use_visible=True, use_selection=True, export_apply=True)
elif fmt == "obj":
    bpy.ops.wm.obj_export(filepath=path, forward_axis='NEGATIVE_Y', up_axis='Z', export_materials=False,
                           export_triangulated_mesh=True, export_uv=True, export_normals=True,
                           export_selected_objects=True)
else:
    bpy.ops.wm.stl_export(filepath=path, forward_axis='Y', up_axis='Z', global_scale=1000.0,
                            ascii_format=False, export_selected_objects=True)
reset()
if fmt == "glb":
    bpy.ops.import_scene.gltf(filepath=path)
elif fmt == "obj":
    read_obj(path)
else:
    bpy.ops.wm.stl_import(filepath=path, forward_axis='Y', up_axis='Z', global_scale=0.001)
objects, triangles = count()
with open("/output/checked.json", "x") as f:
    json.dump([objects,triangles], f)
"""


def _run(blender, source, kind, fmt, out):
    cmd = CommandSandbox.base() + [
        "--ro-bind-fd",
        str(blender),
        "/blender",
        "--ro-bind-data",
        str(source),
        "/source/" + _SOURCES[kind],
        "--bind-fd",
        str(out),
        "/output",
        "--chdir",
        "/workspace",
        "--setenv",
        "OMP_NUM_THREADS",
        "2",
        "--setenv",
        "OPENBLAS_NUM_THREADS",
        "1",
        "--setenv",
        "MALLOC_ARENA_MAX",
        "2",
        "/usr/bin/prlimit",
        "--as=4294967296",
        "--cpu=40",
        "--fsize=67108864",
        "--nofile=256",
        "--",
        "/blender/blender",
        "--background",
        "--offline-mode",
        "--factory-startup",
        "--disable-autoexec",
        "--threads",
        "2",
        "--python-exit-code",
        "2",
        "--python-expr",
        _SCRIPT,
        "--",
        kind,
        fmt,
    ]
    subprocess.run(
        cmd,
        pass_fds=(blender, source, out),
        check=True,
        timeout=50,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _read(files, name, limit):
    with files.opened(name) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise ValueError("Check the scene and export size. The limit is 64 MiB.")
        with os.fdopen(os.dup(fd), "rb") as data:
            result = data.read(info.st_size + 1)
        if len(result) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise ValueError("The scene changed during export. Save and try again.")
        return result


def export(files, folder, source, preset):
    if not (
        isinstance(folder, str)
        and re.fullmatch(r"Dusk-Grove-[0-9a-f]{8}", folder)
        and isinstance(source, str)
        and source in _SOURCES
        and isinstance(preset, str)
        and preset in _FORMATS
    ):
        raise ValueError("Choose a saved Dusk Grove scene, source and export format.")
    if not _GATE.acquire(blocking=False):
        raise ValueError("Another scene is exporting. Try again shortly.")
    try:
        binary = project_kits._blender()
        with (
            Workspace(binary.parent.parent).opened(binary.parent.name, os.O_DIRECTORY) as blender,
            tempfile.TemporaryFile() as snapshot,
            tempfile.TemporaryDirectory(prefix="jarvis-scene-") as temp,
        ):
            snapshot.write(_read(files, folder + "/" + _SOURCES[source], _LIMIT))
            snapshot.seek(0)
            scratch = Workspace(Path(temp))
            with scratch.opened(".", os.O_DIRECTORY) as out:
                _run(blender, snapshot.fileno(), source, preset, out)
            counts = json.loads(_read(scratch, "checked.json", 100))
            if (
                not isinstance(counts, list)
                or len(counts) != 2
                or any(type(i) is not int or not 1 <= i <= 2_000_000 for i in counts)
            ):
                raise ValueError("Blender could not verify this mesh.")
            objects, triangles = counts
            name = "Grove." + preset
            result = _read(scratch, name, _LIMIT)
            if preset == "glb" and (
                not result.startswith(b"glTF\x02\0\0\0")
                or len(result) < 20
                or int.from_bytes(result[8:12], "little") != len(result)
            ):
                raise ValueError("Blender could not verify the game model.")
            if preset == "stl" and (
                len(result) != 84 + 50 * triangles
                or int.from_bytes(result[80:84], "little") != triangles
            ):
                raise ValueError("Blender could not verify the STL.")
            saved = "Export-Grove-" + secrets.token_hex(4)
            project_kits._publish(files, saved, {name: result})
            return dict(
                entry=saved + "/" + name, objects=objects, triangles=triangles, size=len(result)
            )
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Export failed. Save a self-contained scene up to 64 MiB and check Blender and Bubblewrap."
        ) from exc
    finally:
        _GATE.release()
