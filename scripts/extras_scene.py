"""Generate the original four-piece starter in an empty, offline Blender session."""

import math
import sys
from pathlib import Path


def make(target):
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    for name, x, y, radius, height, rgb in (
        ("Slate", 0, 0, 1.54, 0.20, (0.06, 0.12, 0.18)),
        ("Indigo", -0.51, 0.32, 0.55, 2.14, (0.22, 0.15, 0.62)),
        ("Jade", 0.55, 0.05, 0.52, 1.59, (0.06, 0.59, 0.45)),
        ("Amber", -0.40, -0.54, 0.34, 1.04, (0.99, 0.49, 0.09)),
    ):
        points = []
        faces = [list(range(5, -1, -1))]
        for z, scale in ((0, 1), (0.74, 0.92), (1, 0.85 if name == "Slate" else 0.11)):
            for index in range(6):
                angle = index * math.pi / 3 + height
                points.append(
                    (
                        x + radius * scale * math.cos(angle),
                        y + radius * scale * math.sin(angle),
                        z * height,
                    )
                )
        for base in (0, 6):
            for i in range(6):
                a, b = base + i, base + (i + 1) % 6
                faces.append([a, b, b + 6, a + 6])
        faces.append(list(range(12, 18)))
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(points, [], faces)
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.collection.objects.link(obj)
        mat = bpy.data.materials.new(name)
        mat.diffuse_color = (*rgb, 1)
        mesh.materials.append(mat)
    bpy.ops.wm.obj_export(
        filepath=str(target / "Grove.obj"), export_materials=False, forward_axis="Y", up_axis="Z"
    )
    bpy.ops.wm.save_as_mainfile(filepath=str(target / "Grove.blend"))


if __name__ == "__main__":
    make(Path(sys.argv[sys.argv.index("--") + 1]))
