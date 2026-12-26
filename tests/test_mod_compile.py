"""Synthetic compiler boundary tests. Set JARVIS_TEST_LOCAL_COMPILER=1 for real javac."""

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import mod_compile as compiler

FORGE_SOURCE = """package local.synthetic;
@net.minecraftforge.fml.common.Mod("synthetic")
public final class PrivateMod {
    public PrivateMod() {}
    static class Helper {}
}
"""
FABRIC_SOURCE = """package local.synthetic;
public final class PrivateMod implements net.fabricmc.api.ModInitializer {
    public void onInitialize() {}
}
"""
MAIN = "local/synthetic/PrivateMod.class"
INNER = "local/synthetic/PrivateMod$Helper.class"
HEADER = bytes.fromhex("cafebabe00000045")


class CompilerTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.root = home / ".local/share/jarvis-kits"
        self.root.mkdir(parents=True, mode=0o700)
        self.jdk = self.root / "jdk-25"
        self.jdk.mkdir(mode=0o700)
        (self.jdk / "bin").mkdir(mode=0o700)
        (self.jdk / "bin/javac").touch(mode=0o700)
        (self.root / "forge-libs").mkdir(mode=0o700)
        self.loader = self.root / "forge-libs/26.2-65.1.10.jar"
        self.loader.write_bytes(b"synthetic library")
        self.loader.chmod(0o600)
        digest = hashlib.sha256(self.loader.read_bytes()).hexdigest()
        self.enterContext(patch.dict(compiler._HASHES, {"forge-libs/" + self.loader.name: digest}))
        self.base = self.enterContext(
            patch.object(
                compiler.CommandSandbox, "base", return_value=["/test/bwrap", "--unshare-all"]
            )
        )
        self.run = self.enterContext(patch.object(compiler.subprocess, "run"))

    def compile(self):
        return compiler.compile_source("forge", "26.2", FORGE_SOURCE, "synthetic")

    @staticmethod
    def generate(command, **options):
        folder = Path("/proc/self/fd") / command[command.index("--bind-fd") + 1]
        (folder / MAIN).parent.mkdir(parents=True)
        for name in (MAIN, INNER):
            entry = folder / name
            entry.write_bytes(HEADER + b"synthetic")
            entry.chmod(0o600)
        return subprocess.CompletedProcess(command, 0)

    def test_rejects_unknown_targets_bad_names_and_invalid_sources_before_launch(self):
        for args in (
            ("quilt", "26.2", FORGE_SOURCE, "synthetic"),
            ("forge", "26.1", FORGE_SOURCE, "synthetic"),
            ("fabric", "../../26.2", FABRIC_SOURCE, "synthetic"),
            ("forge", "26.2", "", "synthetic"),
            ("forge", "26.2", 3, "synthetic"),
            ("forge", "26.2", "abc\x00", "synthetic"),
            ("forge", "26.2", "\udfff", "synthetic"),
            ("forge", "26.2", "é" * 70_000, "synthetic"),
            ("forge", "26.2", "x" * 132_000, "synthetic"),
            ("forge", "26.2", FORGE_SOURCE, "../escape"),
            ("forge", "26.2", FORGE_SOURCE, "wrong-package"),
        ):
            with self.assertRaises(ValueError):
                compiler.compile_source(*args)
        self.base.assert_not_called()
        self.run.assert_not_called()

    def test_sandbox_uses_fixed_arguments_anonymous_inputs_and_fresh_output(self):
        def run(command, **options):
            self.assertEqual(command[:2], ["/test/bwrap", "--unshare-all"])
            self.assertEqual(command[command.index("--release") + 1], "25")
            self.assertIn("-proc:none", command)
            self.assertEqual(command[command.index("--processor-path") + 1], "/empty")
            self.assertIn("-implicit:none", command)
            self.assertIn("/usr/bin/prlimit", command)
            self.assertEqual(command[command.index("--class-path") + 1], "/loader.jar")
            self.assertEqual(command[-1], "/src/PrivateMod.java")
            self.assertEqual(command.count("/jdk/bin/javac"), 1)
            self.assertNotIn(str(self.root), repr(command))
            self.assertNotIn(FORGE_SOURCE, repr(command))
            self.assertEqual(options["stdin"], subprocess.DEVNULL)
            self.assertLessEqual(options["timeout"], 20)
            self.assertFalse(options.get("shell"))
            for file, expected in (
                ("/src/PrivateMod.java", FORGE_SOURCE.encode()),
                ("/loader.jar", b"synthetic library"),
            ):
                fd = int(command[command.index(file) - 1])
                self.assertIn(fd, options["pass_fds"])
                self.assertEqual(os.pread(fd, 2000, 0), expected)
            return self.generate(command, **options)

        self.run.side_effect = run
        self.assertEqual(set(self.compile()), {MAIN, INNER})
        self.assertEqual(set(self.compile()), {MAIN, INNER})

    def test_modified_loader_link_or_untrusted_compiler_cannot_run(self):
        self.loader.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.compile()
        self.loader.write_bytes(b"synthetic library")
        self.jdk.chmod(0o720)
        with self.assertRaises(ValueError):
            self.compile()
        self.jdk.chmod(0o700)
        real = self.loader.rename(self.loader.with_suffix(".original"))
        self.loader.symlink_to(real)
        with self.assertRaises(ValueError):
            self.compile()
        self.run.assert_not_called()

    def test_sandbox_failure_does_not_fall_back_to_host(self):
        self.base.side_effect = PermissionError("/private/path")
        with self.assertRaisesRegex(ValueError, "Bubblewrap") as failure:
            self.compile()
        self.assertNotIn("/private/path", str(failure.exception))
        self.run.assert_not_called()

    def test_timeout_releases_capacity_even_after_repeated_failures(self):
        self.run.side_effect = subprocess.TimeoutExpired("javac", 18)
        for _ in range(3):
            with self.assertRaisesRegex(ValueError, "18 seconds"):
                self.compile()
        with compiler._SLOTS, compiler._SLOTS, self.assertRaisesRegex(ValueError, "busy"):
            self.compile()
        self.assertEqual(self.run.call_count, 3)

    def test_diagnostics_have_line_numbers_without_copying_source_or_traceback(self):
        def run(command, **options):
            options["stdout"].write(
                b"/private/path\n/src/PrivateMod.java:9: error: expected ;\x1b\n"
                b"secret source excerpt\n   ^\n" + b"/src/PrivateMod.java:10: error: " + b"*" * 9000
            )
            return subprocess.CompletedProcess(command, 1)

        self.run.side_effect = run
        with self.assertRaisesRegex(ValueError, "Line 9") as failure:
            self.compile()
        message = str(failure.exception)
        self.assertIn("Line 10", message)
        self.assertLess(len(message), 400)
        for marker in ("private/path", "secret source excerpt", "\x1b"):
            self.assertNotIn(marker, message)

    def template(self):
        self.enterContext(patch.dict(compiler._TEMPLATES, clear=True))
        (self.jdk / "lib").mkdir(mode=0o700)
        modules = self.jdk / "lib/modules"
        modules.write_bytes(b"synthetic JDK modules")

        def generate_main(command, **options):
            result = self.generate(command, **options)
            folder = Path("/proc/self/fd") / command[command.index("--bind-fd") + 1]
            (folder / INNER).unlink()
            return result

        self.run.side_effect = generate_main
        source = compiler.project_source("forge", "synthetic")

        def build(extra=""):
            return compiler.compile_source("forge", "26.2", source + extra, "synthetic")

        return build, modules

    def test_unedited_template_reuses_only_validated_class_and_returns_new_dict(self):
        build, modules = self.template()
        first = build()
        first[MAIN] = b"changed by caller"
        self.assertEqual(build(), {MAIN: HEADER + b"synthetic"})
        self.run.assert_called_once()
        for _ in range(2):
            build("// editor change")
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(len(compiler._TEMPLATES), 1)
        modules.write_bytes(b"updated JDK modules")
        build()
        self.assertEqual(self.run.call_count, 4)
        (self.jdk / "bin/javac").write_bytes(b"updated javac")
        build()
        self.assertEqual(self.run.call_count, 5)

    def test_cached_template_still_checks_loader_executable_and_sandbox(self):
        build, _ = self.template()
        build()
        self.base.side_effect = PermissionError("Sandbox unavailable")
        with self.assertRaisesRegex(ValueError, "Bubblewrap"):
            build()
        self.base.side_effect = None
        javac = self.jdk / "bin/javac"
        javac.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "executable"):
            build()
        javac.chmod(0o700)
        self.loader.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            build()
        self.run.assert_called_once()

    def test_failed_template_compile_can_be_retried(self):
        build, _ = self.template()
        success = self.run.side_effect
        self.run.side_effect = subprocess.TimeoutExpired("javac", 18)
        with self.assertRaisesRegex(ValueError, "18 seconds"):
            build()
        self.assertFalse(compiler._TEMPLATES)
        self.run.side_effect = success
        self.assertEqual(set(build()), {MAIN})
        self.assertEqual(self.run.call_count, 2)

    def test_extra_packages_unexpected_classes_and_symlinks_are_rejected(self):
        for entry in (
            "another",
            "local/other",
            "local/synthetic/Extra.class",
            "local/synthetic/PrivateMod$Linked.class",
        ):

            def run(command, **options):
                result = self.generate(command, **options)
                folder = Path("/proc/self/fd") / command[command.index("--bind-fd") + 1]
                if "Linked" in entry:
                    (folder / entry).symlink_to("PrivateMod.class")
                else:
                    (folder / entry).touch(mode=0o600)
                return result

            self.run.side_effect = run
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.compile()

    def test_class_version_count_and_size_limits(self):
        self.run.side_effect = self.generate
        with (
            patch.dict(compiler._RELEASE, {"26.2": 17}),
            self.assertRaisesRegex(ValueError, "Invalid Java"),
        ):
            self.compile()
        for setting in ("_MAX_CLASSES", "_MAX_CLASS", "_MAX_TOTAL"):
            with (
                self.subTest(limit=setting),
                patch.object(compiler, setting, 1),
                self.assertRaises(ValueError),
            ):
                self.compile()


@unittest.skipUnless(os.getenv("JARVIS_TEST_LOCAL_COMPILER") == "1", "Requires local compiler kits")
class LocalCompilerTests(unittest.TestCase):
    def test_every_supported_target_compiles_without_loading_the_generated_classes(self):
        for loader, versions, source, expected in (
            ("forge", compiler.FORGE, FORGE_SOURCE, {MAIN, INNER}),
            ("fabric", compiler.FABRIC, FABRIC_SOURCE, {MAIN}),
        ):
            for game in versions:
                with self.subTest(loader=loader, game=game):
                    result = compiler.compile_source(loader, game, source, "synthetic")
                    self.assertEqual(set(result), expected)
                    major = {"1.20.1": 61, "1.21.1": 65}.get(game, 69)
                    for data in result.values():
                        self.assertEqual(data[:4], b"\xca\xfe\xba\xbe")
                        self.assertEqual(int.from_bytes(data[6:8], "big"), major)

    def test_invalid_syntax_unavailable_game_api_and_wrong_package(self):
        for loader, source, message in (
            (
                "forge",
                FORGE_SOURCE.replace("PrivateMod() {}", "PrivateMod() { int x = ; }"),
                "Line 4",
            ),
            (
                "fabric",
                FABRIC_SOURCE.replace(
                    "onInitialize() {}", "onInitialize() { net.minecraft.Foo x; }"
                ),
                "Line 3",
            ),
            (
                "fabric",
                FABRIC_SOURCE.replace("local.synthetic", "local.other"),
                "package local.synthetic",
            ),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                compiler.compile_source(
                    loader,
                    "26.2",
                    source,
                    "synthetic",
                )
