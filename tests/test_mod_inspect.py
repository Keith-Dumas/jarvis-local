"""Synthetic archives only. No installed mods, downloads or owner files."""

import io
import json
import stat
import struct
import unittest
import zipfile
from unittest.mock import patch

from jarvis import mod_inspect as inspect

FABRIC = {
    "schemaVersion": 1,
    "id": "demo-mod",
    "version": "2.2+mc1.21",
    "name": "Demo Forge",
    "depends": {"minecraft": [">=1.21 <1.22", "26.1.x"]},
}
FORGE = """
modLoader="javafml"
loaderVersion="[47,)"
[[mods]]
modId="example_1"
displayName="Demo trees"
version="$PLACEHOLDER"
[[mods]]
modId="example_2"
version="2.0.1-rc1"
[[dependencies.example_1]]
modId="minecraft"
versionRange="[1.20.1,1.21)"
[[dependencies.example_2]]
modId="forge"
versionRange="[47,)"
""".replace("$PLACEHOLDER", "$" + "{file.jarVersion}")
PACK = {
    "manifestType": "minecraftModpack",
    "manifestVersion": 1,
    "name": "Demo Pack",
    "version": "1.0.0",
    "minecraft": {"version": "1.20.1", "modLoaders": [{"id": "forge-47.2.0", "primary": True}]},
    "files": [
        {"projectID": 12, "fileID": 21, "required": True},
        {"projectID": 45, "fileID": 57, "required": False},
    ],
}
JSON = "fabric.mod.json"
TOML = "META-INF/mods.toml"
NEO = "META-INF/neoforge.mods.toml"
MANIFEST = "META-INF/MANIFEST.MF"


def archive(entries, compression=zipfile.ZIP_DEFLATED, comment=b""):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression) as z:
        z.comment = comment
        for key, value in entries.items():
            z.writestr(key, json.dumps(value) if isinstance(value, dict) else value)
    return stream


def read(entries, *args, **kwargs):
    return inspect.inspect_archive(archive(entries, *args, **kwargs))


class Formats(unittest.TestCase):
    def test_forge_multi_mod_and_manifest_main_section_continuations(self):
        version = (
            b"Manifest-Version: 1.0\r\nImplementation-version: 1.2.\r\n 3+mc1.20\r\n\r\n"
            b"Name: hidden.class\r\nImplementation-Version: 5.5\r\n"
        )
        stream = archive({TOML: FORGE, MANIFEST: version}, comment=b"comment")
        stream.seek(12)
        result = inspect.inspect_archive(stream)
        self.assertEqual(stream.tell(), 12)
        self.assertFalse(stream.closed)
        self.assertEqual(
            result,
            {
                "kind": "mod",
                "loader": "forge",
                "minecraft": "[1.20.1,1.21)",
                "count": 2,
                "mods": [
                    dict(id="example_1", name="Demo trees", version="1.2.3+mc1.20"),
                    dict(id="example_2", name="example_2", version="2.0.1-rc1"),
                ],
            },
        )
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_legacy_forge_array_and_wrapper_are_inspection_only(self):
        row = dict(modid="old_mod", name="Old Mod", mcversion="1.12.2", version="1.0")
        for doc in ([row], {"modList": [row], "modListVersion": "2"}):
            with self.subTest(wrapper=isinstance(doc, dict)):
                self.assertEqual(
                    read({"mcmod.info": json.dumps(doc), "Demo.class": b"unused"}),
                    dict(
                        kind="mod",
                        loader="forge",
                        legacy=True,
                        minecraft="1.12.2",
                        count=1,
                        mods=[dict(id="old_mod", version="1.0", name="Old Mod")],
                    ),
                )
        unresolved = dict(row, modid="secondary", version="${version}", mcversion="${mcversion}")
        result = read({"mcmod.info": json.dumps([row, unresolved])})
        self.assertEqual(result["minecraft"], "")
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["mods"][1]["version"], "")

    def test_neoforge_modern_and_legacy_descriptor(self):
        for path in (NEO, TOML):
            result = read({path: FORGE.replace('modId="forge"', 'modId="neoforge"')})
            self.assertEqual(result["loader"], "neoforge")
            self.assertEqual(result["mods"][0]["version"], "")
            self.assertEqual(result["minecraft"], "[1.20.1,1.21)")

    def test_maven_ranges_ignore_unrelated_and_incompatible_requirements(self):
        for requirement in ("[1.20.1]", "[1.21,)", "(,1.21]", "(,1.20],[1.21,)", "26.1"):
            extra = """
[[dependencies.example_1]]
modId="minecraft"
type="incompatible"
versionRange="[1.18]"
[[dependencies.unrelated]]
modId="minecraft"
versionRange="[1.17]"
"""
            doc = FORGE.replace("[1.20.1,1.21)", requirement) + extra
            self.assertEqual(read({NEO: doc})["minecraft"], requirement)

    def test_fabric_ranges_and_name_fallback(self):
        result = read({JSON: FABRIC}, zipfile.ZIP_STORED)
        self.assertEqual(result["loader"], "fabric")
        self.assertEqual(result["minecraft"], ">=1.21 <1.22 || 26.1.x")
        self.assertEqual(result["mods"][0]["id"], "demo-mod")
        for value in ("1.20.*", "~1.20.1", "^1.19", ">=26.1-", "*"):
            data = dict(FABRIC, depends={"minecraft": value}, name="<b>markup")
            result = read({JSON: data})
            self.assertEqual(result["minecraft"], value)
            self.assertEqual(result["mods"][0]["name"], "demo-mod")

    def test_missing_version_never_interpolates_or_uses_per_entry_attributes(self):
        for mf in (
            "Implementation-Version: bad; command",
            "Implementation-Version: 1\nImplementation-Version: 2",
            "Manifest-Version: 1.0\n\nName: Demo\nImplementation-Version: 5",
        ):
            result = read({TOML: FORGE, MANIFEST: mf})
            self.assertEqual(result["mods"][0]["version"], "")

    def test_unresolved_build_tokens_never_become_versions_or_ranges(self):
        raw = dict(
            FABRIC,
            version="${version}+mc${minecraft_version}",
            depends={"minecraft": ">=${minimum}"},
        )
        self.assertEqual(read({JSON: raw})["mods"][0]["version"], "")
        result = read({JSON: raw, MANIFEST: "Implementation-Version: 1.0.3"})
        self.assertEqual(result["mods"][0]["version"], "1.0.3")
        self.assertEqual(result["minecraft"], "")
        with self.assertRaises(ValueError):
            read({JSON: dict(raw, version="${version}; bad")})

    def test_pack_summarizes_file_references_without_fabricating_mod_ids(self):
        for tag, loader, build in (
            ("forge-47.2.0", "forge", "47.2.0"),
            ("neoforge-21.1.10", "neoforge", "21.1.10"),
            ("fabric-loader-0.16.4", "fabric", "0.16.4"),
            ("quilt-0.20", "unknown", ""),
        ):
            pack = dict(
                PACK,
                minecraft={
                    "version": "1.20.1",
                    "modLoaders": [
                        {"id": "forge-40.0", "primary": False},
                        {"id": tag, "primary": True},
                    ],
                },
            )
            result = read({"manifest.json": pack, "overrides/mods/unread.jar": b"ignored"})
            self.assertEqual(
                result,
                {
                    "kind": "modpack",
                    "loader": loader,
                    "loader_version": build,
                    "project": "Demo Pack",
                    "version": "1.0.0",
                    "minecraft": "1.20.1",
                    "mods": [],
                    "count": 2,
                    "required_count": 1,
                },
            )

    def test_only_descriptor_read_when_version_is_present(self):
        stream = archive(
            {
                "META-INF/": b"",
                "Demo.class": b"not bytecode",
                JSON: FABRIC,
                "nested.jar": b"ignored",
                "assets/picture.png": b"ignored",
                MANIFEST: b"ignored",
            }
        )
        original = zipfile.ZipFile.open
        reads = []

        def observed(z, info, *args, **kwargs):
            reads.append(info.filename)
            return original(z, info, *args, **kwargs)

        with (
            patch.object(zipfile.ZipFile, "open", observed),
            patch.object(zipfile.ZipFile, "extract", side_effect=AssertionError),
            patch.object(zipfile.ZipFile, "extractall", side_effect=AssertionError),
            patch("socket.socket", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            self.assertEqual(inspect.inspect_archive(stream)["kind"], "mod")
        self.assertEqual(reads, [JSON])


class Reject(unittest.TestCase):
    def test_unsafe_paths_duplicates_special_members_and_conflicting_formats(self):
        for path in (
            "../unsafe",
            "/absolute",
            "C:/demo",
            "a\\b",
            "a//b",
            "./file",
            "FABRIC.MOD.JSON",
            "a\nb",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                read({JSON: FABRIC, path: "extra"})
        for mode in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR):
            item = zipfile.ZipInfo("asset")
            item.external_attr = (mode | 0o600) << 16
            with self.assertRaises(ValueError):
                read({JSON: FABRIC, item: "target"})
        for entries in (
            {TOML: FORGE, JSON: FABRIC},
            {MANIFEST: "not a mod"},
            {"mod/" + JSON: FABRIC},
            {"manifest.json": {"name": "unrelated"}},
        ):
            with self.assertRaises(ValueError):
                read(entries)

    def test_invalid_metadata_identifiers_and_versions(self):
        for value in (
            "A",
            "a",
            "UPPER",
            "path/evil",
            "$(command)",
            "a\n",
            "a" * 65,
            "a.b",
            True,
            {},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                read({JSON: dict(FABRIC, id=value)})
        for value in ("1.2\nnext", "1 + command", "../x", "1;next", "<abc>", ["1"], "v" * 97):
            with self.assertRaises(ValueError):
                read({JSON: dict(FABRIC, version=value)})
        for value in ("1 || evil", ">=1\nbla", "<script>", False, [1], {}):
            with self.assertRaises(ValueError):
                read({JSON: dict(FABRIC, depends={"minecraft": value})})
        for change in (
            FORGE.replace("example_1", "example-1"),
            FORGE.replace("example_2", "example_1"),
            FORGE.replace("[1.20.1,1.21)", "[1.0];exec"),
            '[[mods]]\nmodId="bad',
        ):
            with self.assertRaises(ValueError):
                read({TOML: change})

    def test_legacy_metadata_retains_validation_and_ambiguity_checks(self):
        row = dict(modid="old_mod", name="Old Mod", mcversion="1.12.2", version="1.0")
        for doc in (
            [row, row],
            [],
            {},
            {"modList": None},
            [dict(row, modid="../bad")],
            [dict(row, mcversion="not/a/game")],
            [row] * 65,
            [True],
        ):
            with self.subTest(kind=type(doc).__name__), self.assertRaises(ValueError):
                read({"mcmod.info": json.dumps(doc)})
        with self.assertRaises(ValueError):
            read({"mcmod.info": json.dumps([row]), TOML: FORGE})

    def test_bad_metadata_does_not_leak_archive_text(self):
        for payload in (
            b"{secret",
            b'{"id":"secret","id":"fake"}',
            b'{"id":"secret","x":NaN}',
            b"\xffsecret",
            b"[]",
            b"[" * 5000 + b"]" * 5000,
        ):
            with self.assertRaises(ValueError) as exc:
                read({JSON: payload})
            self.assertNotIn("secret", str(exc.exception))

    def test_bad_pack_file_refs_and_ambiguous_loaders(self):
        item = PACK["files"][0]
        for patch_data in (
            dict(manifestVersion=True),
            dict(manifestType="other"),
            dict(files=[dict(item, projectID=True)]),
            dict(files=[dict(item, fileID=-1)]),
            dict(files=[item, item]),
            dict(files=[dict(item, required="yes")]),
            dict(minecraft={"version": "1.20", "modLoaders": [{"id": "forge"}, {"id": "fabric"}]}),
            dict(minecraft={"version": "1.20", "modLoaders": [{"id": "forge;cmd"}]}),
        ):
            with self.assertRaises(ValueError):
                read({"manifest.json": dict(PACK, **patch_data)})

    def test_size_entry_and_expansion_limits(self):
        with patch.object(inspect, "MAX_ARCHIVE_BYTES", 128), self.assertRaises(ValueError):
            read({JSON: FABRIC})
        with patch.object(inspect, "MAX_ENTRIES", 1), self.assertRaises(ValueError):
            read({JSON: FABRIC, "abc": "other"})
        with self.assertRaises(ValueError):
            read({JSON: " " * (inspect.MAX_METADATA_BYTES + 1)}, zipfile.ZIP_STORED)
        with self.assertRaises(ValueError):
            read({JSON: json.dumps(FABRIC) + " " * 200000})
        with self.assertRaises(ValueError):
            read({JSON: FABRIC, "huge.bin": b"0" * (2 * 1024**2)})

    def test_non_archive_nonseekable_and_corrupt_input(self):
        for stream in (None, io.BytesIO(b""), io.BytesIO(b"not a zip" * 30), io.StringIO("demo")):
            with self.assertRaises(ValueError):
                inspect.inspect_archive(stream)
        data = archive({JSON: FABRIC}, zipfile.ZIP_STORED).getvalue()
        for changed in (
            data[:-2],
            data + b"junk",
            data.replace(b"Demo Forge", b"Demo Alter"),
            data.replace(b"fabric.mod.json", b"fabric.mod\x00json"),
        ):
            stream = io.BytesIO(changed)
            stream.seek(2)
            with self.assertRaises(ValueError):
                inspect.inspect_archive(stream)
            self.assertEqual(stream.tell(), 2)

    def test_rejects_inconsistent_directory_flags_and_encrypted_members(self):
        original = archive({JSON: FABRIC, "other": "unused"}).getvalue()
        central = original.index(b"PK\x01\x02")
        for pos, fmt, val in (
            (-14, "<HH", (1, 1)),
            (-18, "<H", (1,)),
            (central + 8, "<H", (1,)),
            (central + 10, "<H", (12,)),
            (central + 34, "<H", (1,)),
        ):
            buf = bytearray(original)
            struct.pack_into(fmt, buf, pos, *val)
            with self.assertRaises(ValueError):
                inspect.inspect_archive(io.BytesIO(buf))
