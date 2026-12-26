"""Synthetic game metadata and optional offline checks of the installed compilers."""

import io
import json
import os
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from jarvis import mod_inspect
from jarvis import mod_workshop as shop
from jarvis.workspace import Workspace


def example(**changes):
    return dict(
        {
            "name": "Crafting Table Test",
            "mod_id": "test_craft",
            "folder": "",
            "dependency": "",
            "loader": "forge",
            "minecraft": "26.2",
            "recipes": [
                {
                    "inputs": ["minecraft:dirt", "minecraft:sand"],
                    "output": "minecraft:gravel",
                    "count": 2,
                }
            ],
        },
        **changes,
    )


class WorkshopTests(unittest.TestCase):
    def test_java_keywords_are_rejected_before_starting_the_compiler(self):
        for key in ("int", "enum", "return", "null", "switch", "true", "implements"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Java keyword"):
                shop._validate(example(mod_id=key))
        shop._validate(example(mod_id="switch_kit"))

    def test_versioned_recipes(self):
        recipe = example()["recipes"][0]
        for game in ("1.20.1", "1.21.1", "26.1", "26.2", "26.4.1"):
            with self.subTest(game=game):
                row = shop._recipe(game, recipe)
                result_key = "item" if game == "1.20.1" else "id"
                self.assertEqual(row["result"], {result_key: "minecraft:gravel", "count": 2})
                ingredient = "minecraft:dirt"
                if game.startswith("1."):
                    ingredient = {"item": ingredient}
                self.assertEqual(row["ingredients"][0], ingredient)

    def test_untrusted_item_ids_and_count_types(self):
        for item in ["minecraft:../sand", "/sand", "unknown:dust", "minecraft:sand\n", 1, None]:
            settings = example()
            settings["recipes"][0]["output"] = item
            with self.subTest(item=item), self.assertRaises(ValueError):
                shop._validate(settings)
        for count in [0, True, 65, "1", 1.0]:
            settings = example()
            settings["recipes"][0]["count"] = count
            with self.subTest(count=count), self.assertRaises(ValueError):
                shop._validate(settings)

    def test_distinguish_repeated_ingredients_from_collisions(self):
        d = example(dependency="tree_mod")
        d["recipes"][0]["inputs"] = ["tree_mod:bark", "tree_mod:bark", "minecraft:sand"]
        shop._validate(d)
        d["recipes"].append(dict(d["recipes"][0], inputs=d["recipes"][0]["inputs"][::-1]))
        with self.assertRaisesRegex(ValueError, "same ingredients"):
            shop._validate(d)

    def test_base_mod_required_by_both_loaders(self):
        data = example(dependency="tree_mod")
        forge = tomllib.loads(shop._metadata(data)["META-INF/mods.toml"].decode())
        dep = forge["dependencies"]["test_craft"][-1]
        self.assertEqual(
            (dep["modId"], dep["mandatory"], dep["ordering"]), ("tree_mod", True, "AFTER")
        )
        data["loader"] = "fabric"
        meta = json.loads(shop._metadata(data)["fabric.mod.json"])
        self.assertEqual(meta["depends"]["tree_mod"], "*")
        self.assertEqual(meta["entrypoints"]["main"], ["local.test_craft.PrivateMod"])

    def test_zip_has_reproducible_contents_and_no_local_paths(self):
        data = shop._metadata(example())
        blob = shop._archive(data)
        self.assertEqual(blob, shop._archive(data))
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            self.assertEqual(set(z.namelist()), {"META-INF/mods.toml", "pack.mcmeta"})
            self.assertIsNone(z.testzip())
            self.assertEqual(z.infolist()[0].date_time[:3], (1980, 1, 1))

    @unittest.skipUnless(
        os.environ.get("JARVIS_TEST_LOCAL_COMPILER") == "1", "Needs installed JDK and loader files"
    )
    def test_full_offline_build_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = Workspace(root)
            for loader, games in shop._PROFILES.items():
                for game in games:
                    with self.subTest(loader=loader, game=game):
                        d = example(loader=loader, minecraft=game)
                        result = shop.build(files, d)
                        saved = shop.read(files, result["folder"])
                        self.assertEqual(saved, {**d, "folder": result["folder"]})
                        for part in ("jar", "pack"):
                            with (root / result[part]).open("rb") as f:
                                report = mod_inspect.inspect_archive(f)
                                self.assertEqual(report["loader"], loader)
                                self.assertEqual(report["minecraft"].strip("[]"), game)
                        jar = root / result["jar"]
                        with zipfile.ZipFile(jar) as z:
                            self.assertIsNone(z.testzip())
                            self.assertTrue(
                                z.read("local/test_craft/PrivateMod.class").startswith(
                                    b"\xca\xfe\xba\xbe"
                                )
                            )
                            directory = "recipes" if game == "1.20.1" else "recipe"
                            self.assertEqual(
                                json.loads(z.read(f"data/test_craft/{directory}/craft_1.json")),
                                shop._recipe(game, d["recipes"][0]),
                            )
                        with zipfile.ZipFile(root / result["pack"]) as z:
                            self.assertEqual(z.read("overrides/mods/" + jar.name), jar.read_bytes())
