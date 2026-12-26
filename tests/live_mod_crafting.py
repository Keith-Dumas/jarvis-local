"""Exercise synthetic Forge builds with a locally installed Minecraft Java 26.2 runtime.

Manual integration test. Run with the project Python. No launcher, online access,
third-party mod execution, EULA acceptance, user profiles, saves or accounts.
"""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from jarvis import mod_compile, mod_workshop
from jarvis.sandbox import CommandSandbox
from jarvis.workspace import Workspace

# Decode and match with the game's own crafting implementation. The only mod
# classes visible to Java are fresh copies of the built-in workshop template.
_CHECK = """
import com.google.gson.JsonParser;
import com.mojang.serialization.JsonOps;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.List;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.item.*;
import net.minecraft.world.item.crafting.*;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraftforge.fml.common.Mod;

public class RecipeCheck {
    static void check(String id, Item first, Item second, Item expected) throws Exception {
        var type = Class.forName("local." + id + ".PrivateMod", false,
                                 RecipeCheck.class.getClassLoader());
        if (!type.getDeclaredAnnotation(Mod.class).value().equals(id))
            throw new AssertionError("incorrect mod ID");
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var ops = registry.createSerializationContext(JsonOps.INSTANCE);
        String path = "/data/" + id + "/recipe/craft_1.json";
        try (var input = type.getResourceAsStream(path)) {
            var reader = new InputStreamReader(input, StandardCharsets.UTF_8);
            var json = JsonParser.parseReader(reader);
            var recipe = (ShapelessRecipe) Recipe.CODEC.parse(ops, json).getOrThrow();
            for (boolean swap : new boolean[]{false, true}) {
                var pair = List.of(new ItemStack(swap ? second : first),
                                   new ItemStack(swap ? first : second));
                var grid = CraftingInput.of(2, 1, pair);
                if (!recipe.matches(grid, null)) throw new AssertionError("input rejected");
                var made = recipe.assemble(grid);
                if (made.getItem()!=expected || made.getCount()!=2)
                    throw new AssertionError("wrong output");
            }
            var incomplete = CraftingInput.of(1, 1, List.of(new ItemStack(first)));
            if (recipe.matches(incomplete, null)) throw new AssertionError("invalid input accepted");
        }
        System.out.println("PASS " + id + " loader ID, both slot orders, result and invalid input");
    }
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var registries = net.minecraft.data.registries.VanillaRegistries.createLookup();
        BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(registries).forEach(c -> c.apply());
        check("field_kit", Items.GRAVEL, Items.STICK, Items.FLINT);
        var black = BuiltInRegistries.ITEM.get(Identifier.parse("minecraft:black_dye"));
        check("field_kit_ink", Items.CHARCOAL, Items.PAPER, black.orElseThrow().value());
    }
}
"""


def _build(root, key, name, base, inputs, output):
    data = mod_workshop.build(
        Workspace(root),
        dict(
            folder="",
            loader="forge",
            minecraft="26.2",
            mod_id=key,
            name=name,
            dependency=base,
            recipes=[
                dict(
                    inputs=["minecraft:" + i for i in inputs], output="minecraft:" + output, count=2
                )
            ],
        ),
    )
    return root / data["jar"]


def _snapshot(root, game):
    """Bind copies of installed libraries checked against the local launcher manifest."""
    client = game / "versions/26.2/26.2.jar"
    manifest = json.loads(client.with_suffix(".json").read_bytes())
    paths = [(client, manifest["downloads"]["client"])]
    for row in manifest["libraries"]:
        artifact = row.get("downloads", {}).get("artifact")
        if artifact:
            path = game / "libraries" / artifact["path"]
            if path.is_file():
                paths.append((path, artifact))
    if not 1 < len(paths) <= 300:
        raise ValueError("Check the installed game libraries.")
    for index, (path, metadata) in enumerate(paths):
        if not (
            path.is_relative_to(game)
            and path.resolve(strict=True) == path
            and path.suffix == ".jar"
            and 0 < path.stat().st_size == metadata["size"] <= 128 * 1024**2
        ):
            raise ValueError("Unexpected game library path or size.")
        with path.open("rb") as source:
            data = source.read(metadata["size"] + 1)
        if hashlib.sha1(data, usedforsecurity=False).hexdigest() != metadata["sha1"]:
            raise ValueError("Installed game library differs from launcher metadata.")
        (root / f"{index}.jar").write_bytes(data)


def run(root):
    home = Path.home()
    deps = root / "jars"
    deps.mkdir()
    _snapshot(deps, home / ".minecraft")
    (deps / "forge.jar").write_bytes(
        mod_compile._library(Workspace(home), "forge-libs/26.2-65.1.10.jar")
    )
    mods = [
        _build(root, "field_kit", "Field Kit", "", ["gravel", "stick"], "flint"),
        _build(
            root, "field_kit_ink", "Field Kit Ink", "field_kit", ["charcoal", "paper"], "black_dye"
        ),
    ]
    for mod in mods:
        (deps / mod.name).write_bytes(mod.read_bytes())
    source = root / "RecipeCheck.java"
    source.write_text(_CHECK)
    command = CommandSandbox.base() + [
        "--hostname",
        "localhost",
        "--ro-bind",
        str(home / ".local/share/jarvis-kits/jdk-25"),
        "/jdk",
        "--ro-bind-try",
        "/etc/java-25-openjdk",
        "/etc/java-25-openjdk",
        "--ro-bind",
        str(source),
        "/src/RecipeCheck.java",
        "--ro-bind",
        str(deps),
        "/jars",
        "--chdir",
        "/workspace",
        "/usr/bin/prlimit",
        "--cpu=45",
        "--fsize=16777216",
        "--",
        "/jdk/bin/java",
        "-Xmx1200m",
        "-XX:ActiveProcessorCount=2",
        "-Djava.awt.headless=true",
        "-cp",
        "/jars/*",
        "/src/RecipeCheck.java",
    ]
    subprocess.run(command, check=True, timeout=60, stdin=subprocess.DEVNULL)
    return mods


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
