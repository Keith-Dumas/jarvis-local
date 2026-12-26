"""Build local, reusable, offline starters. No project code is executed.

This installer runs from the desktop, never through an HTTP endpoint. It
requires the local JDK and Blender documented in UNIFIED.md.
"""

import hashlib
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path.home() / ".local/share/jarvis-kits"
LOADER = ROOT / "fabric-loader-0.20.1.jar"
JDK = ROOT / "jdk-25/bin"
BLENDER = ROOT / "blender-5.2.6/blender"

JAVA = """package local.starter;

import net.fabricmc.api.ModInitializer;

/** A small, loader-only mod that works without client classes. */
public final class HelloMod implements ModInitializer {
    @Override
    public void onInitialize() {
        System.getLogger("jarvis-starter").log(System.Logger.Level.INFO,
                "Hello from my first Fabric mod!");
    }
}
"""
META = {
    "schemaVersion": 1,
    "id": "jarvis_starter",
    "version": "1.0.0",
    "name": "Hello, Fabric",
    "description": "A starter that logs one greeting at initialization.",
    "environment": "*",
    "entrypoints": {"main": ["local.starter.HelloMod"]},
    "depends": {"fabricloader": ">=0.20.1", "java": ">=25", "minecraft": "26.1"},
}


def mod(folder):
    if (
        hashlib.sha256(LOADER.read_bytes()).hexdigest()
        != "d0c5a082e07410aaff9de7ab196aa6b4236002870f9ba3ad5c1260fcce5110ad"
    ):
        raise ValueError("Check the installed Fabric Loader 0.20.1 dependency")
    (folder / "HelloMod.java").write_text(JAVA)
    (folder / "fabric.mod.json").write_text(json.dumps(META, indent=2) + "\n")
    (folder / "README.md").write_text("""# Hello, Fabric

This folder contains a compiled example and the two editable source files.
The entry point writes one greeting to the game log. Target Minecraft Java
26.1 with Fabric Loader 0.20.1 and Java 25. No game or loader is bundled.

To rebuild after editing, open a terminal in this directory and run

```sh
set -e
tools="$HOME/.local/share/jarvis-kits"
out=$(mktemp -d)
"$tools/jdk-25/bin/javac" -proc:none --release 25 -cp "$tools/fabric-loader-0.20.1.jar" -d "$out" HelloMod.java
"$tools/jdk-25/bin/jar" --create --file "$out/rebuilt.jar" -C "$out" local -C . fabric.mod.json
echo "$out/rebuilt.jar"
```

Use a separate test game profile and install only one version of the mod.
For game APIs, assets and a full Gradle development environment, start
with [Fabric's guide](https://docs.fabricmc.net/develop/getting-started/creating-a-project).
Change the project ID before building a different mod.
""")
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(
            [
                JDK / "javac",
                "-proc:none",
                "--release",
                "25",
                "-cp",
                LOADER,
                "-d",
                out,
                folder / "HelloMod.java",
            ],
            check=True,
        )
        jar = folder / "hello-fabric.jar"
        subprocess.run(
            [
                JDK / "jar",
                "--create",
                "--file",
                jar,
                "-C",
                out,
                "local",
                "-C",
                folder,
                "fabric.mod.json",
            ],
            check=True,
        )
        # Exercise the packaged entry point without starting or downloading the game.
        probe = Path(out) / "Check.java"
        probe.write_text(
            "public class Check {public static void main(String[] x){new local.starter.HelloMod().onInitialize();}}"
        )
        subprocess.run([JDK / "java", "-cp", f"{LOADER}:{jar}", probe], check=True)


def scene(folder):
    # Three faceted crystals on a low hexagonal plinth, Z-up, in metres.
    lines = ["# Dusk grove | Z up, units in metres"]
    offset = 0

    def gem(name, x, y, width, high, top, spin):
        nonlocal offset
        lines.append("o " + name)
        for z, r in [
            (0, width),
            (high, width * 0.92),
            (top, width * 0.12 if top > high + 0.1 else width * 0.88),
        ]:
            for n in range(6):
                t = math.tau * n / 6 + spin
                lines.append(f"v {x + r * math.cos(t):.6f} {y + r * math.sin(t):.6f} {z:.6f}")

        def face(positions):
            lines.append("f " + " ".join(str(offset + i + 1) for i in positions))

        face(reversed(range(6)))
        for i in range(6):
            k = (i + 1) % 6
            for n in (0, 6):
                face([n + i, n + k, n + k + 6, n + i + 6])
        face(range(12, 18))
        offset += 18

    gem("Slate", 0, 0, 1.52, 0.15, 0.2, 0.25)
    gem("Indigo", -0.24, 0.24, 0.55, 1.69, 2.4, 0.2)
    gem("Jade", 0.57, -0.01, 0.4, 1.07, 1.59, 0.48)
    gem("Amber", -0.4, -0.54, 0.31, 0.72, 1.04, 0.08)
    (folder / "Grove.obj").write_text("\n".join(lines) + "\n")
    (folder / "README.md").write_text("""# Dusk grove

Open Grove.blend in Blender to edit the four objects independently.
Use the material preview to see their colours. The plinth and crystals
are original, low-poly meshes. Grove.obj is a plain geometry exchange
file with Z up, suitable for importing into other modelling tools.
""")
    expression = """import bpy, sys, pathlib
p=pathlib.Path(sys.argv[-1])
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.obj_import(filepath=str(p/'Grove.obj'),forward_axis='NEGATIVE_Y',up_axis='Z')
colours={'Slate':(.08,.11,.17),'Indigo':(.22,.27,.92),'Jade':(.06,.62,.5),'Amber':(.95,.42,.1)}
assert len(bpy.data.objects)==4
for o in bpy.data.objects:
 m=bpy.data.materials.new(o.name);m.diffuse_color=(*colours[o.name],1);m.roughness=.32;o.data.materials.append(m)
 assert len(o.data.polygons)==14
bpy.ops.object.select_all(action='DESELECT')
for screen in bpy.data.screens:
 for area in screen.areas:
  if area.type=='VIEW_3D':
   space=area.spaces.active;space.shading.color_type='MATERIAL';space.region_3d.view_distance=6;space.region_3d.view_location=(0,0,.85)
bpy.ops.wm.save_as_mainfile(filepath=str(p/'Grove.blend'),compress=True)
"""
    subprocess.run(
        [
            BLENDER,
            "--background",
            "--offline-mode",
            "--factory-startup",
            "--disable-autoexec",
            "-t",
            "2",
            "--python-exit-code",
            "1",
            "--python-expr",
            expression,
            "--",
            folder,
        ],
        check=True,
        timeout=90,
    )
    if not (folder / "Grove.blend").is_file():
        raise RuntimeError("Scene was not saved")


def main():
    os.umask(0o077)
    destination = ROOT / "starters"
    if destination.exists():
        raise SystemExit("Starters already exist. Existing files left intact.")
    with tempfile.TemporaryDirectory(dir=ROOT) as build:
        ready = Path(build) / "starters"
        ready.mkdir()
        for name, task in [("mod", mod), ("scene", scene)]:
            sub = ready / name
            sub.mkdir()
            task(sub)
        ready.rename(destination)


if __name__ == "__main__":
    main()
