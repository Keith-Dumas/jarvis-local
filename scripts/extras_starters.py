"""Create compact starter files locally without shipping binaries or personal assets."""

import json
import subprocess
import tempfile
import zipfile
from pathlib import Path

HELLO = """package local.starter;

import net.fabricmc.api.ModInitializer;

public final class HelloMod implements ModInitializer {
    @Override
    public void onInitialize() {
        System.getLogger("jarvis-starter").log(System.Logger.Level.INFO,
                "Hello from my first Fabric mod!");
    }
}
"""


def runner(command, cwd):
    # Fresh home and explicit environment avoid reading user add-ons or Java options.
    with tempfile.TemporaryDirectory() as home:
        run = subprocess.run(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=90,
            env={"HOME": home, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": home},
            umask=0o077,
        )
    if run.returncode:
        raise ValueError("Starter build failed. Check the selected tools and their libraries.")


def scene(target, blender):
    target.mkdir()
    script = Path(__file__).resolve().with_name("extras_scene.py")
    runner(
        [
            blender,
            "--background",
            "--factory-startup",
            "--offline-mode",
            "--disable-autoexec",
            "--threads",
            "2",
            "--python-exit-code",
            "1",
            "--python",
            script,
            "--",
            target,
        ],
        target,
    )
    for name in ("Grove.obj", "Grove.blend"):
        if not 0 < (target / name).stat().st_size <= 2 * 1024**2:
            raise ValueError("Check the starter export.")
    (target / "README.md").write_text(
        "# Dusk grove\n\nOpen Grove.blend to edit four original low-poly objects. "
        "Use material preview to see their colours. Grove.obj is a Z-up mesh for exchange.\n"
    )


def mod(target, compiler, library):
    target.mkdir()
    (target / "HelloMod.java").write_text(HELLO)
    metadata = {
        "schemaVersion": 1,
        "id": "jarvis_starter",
        "version": "1.0.0",
        "name": "Hello, Fabric",
        "environment": "*",
        "entrypoints": {"main": ["local.starter.HelloMod"]},
        "depends": {"fabricloader": ">=0.20.1", "java": ">=25", "minecraft": "26.1"},
    }
    (target / "fabric.mod.json").write_text(json.dumps(metadata, indent=2) + "\n")
    with tempfile.TemporaryDirectory() as temp:
        runner(
            [
                compiler,
                "-J-Xmx192m",
                "-J-XX:ActiveProcessorCount=2",
                "-proc:none",
                "-implicit:none",
                "--release",
                "25",
                "-cp",
                library,
                "-d",
                temp,
                "HelloMod.java",
            ],
            target,
        )
        entry = "local/starter/HelloMod.class"
        with zipfile.ZipFile(target / "hello-fabric.jar", "x") as jar:
            jar.write(Path(temp) / entry, entry)
            jar.write(target / "fabric.mod.json", "fabric.mod.json")
    (target / "README.md").write_text("""# Hello, Fabric

Use a private Java 26.1 profile with Java 25 and Fabric Loader 0.20.1.
The mod logs a greeting. Back up your game and test in a new world.
To rebuild after editing, run the following here. Use only one JAR per mod ID.

```sh
set -e
tools="$HOME/.local/share/jarvis-kits"
out=$(mktemp -d)
"$tools/jdk-25/bin/javac" -proc:none --release 25 -cp "$tools/fabric-loader-0.20.1.jar" -d "$out" HelloMod.java
"$tools/jdk-25/bin/jar" --create --file "$out/rebuilt.jar" -C "$out" local -C . fabric.mod.json
echo "$out/rebuilt.jar"
```
""")
