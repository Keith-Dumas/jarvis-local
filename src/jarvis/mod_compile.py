"""Offline compilation for the single-file mod editor. Never load the resulting classes.

Compile-only artifacts, verified against their upstream .jar.sha256 sidecars:
https://maven.minecraftforge.net/net/minecraftforge/javafmllanguage/V/javafmllanguage-V.jar
https://maven.fabricmc.net/net/fabricmc/fabric-loader/0.20.1/fabric-loader-0.20.1.jar
V is the game and Forge version joined by a hyphen. Forge 26.4.1-68.0.2
uses javafmllanguage 26.4.1-68.0.1 per the official installer's version.json.
"""

import hashlib
import os
import re
import stat
import subprocess
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

from .sandbox import CommandSandbox
from .workspace import Workspace

FORGE = {"1.20.1": "47.4.32", "1.21.1": "52.1.22", "26.2": "65.1.10", "26.4.1": "68.0.2"}
FABRIC = dict.fromkeys(("1.20.1", "1.21.1", "26.1", "26.2"), "0.20.1")
_RELEASE = {"1.20.1": 17, "1.21.1": 21, "26.1": 25, "26.2": 25, "26.4.1": 25}
_HASHES = {
    "forge-libs/1.20.1-47.4.32.jar": "2f3f46dd869d9621f388c489c250c09ecf18202b6b837a623df66b6e714e41f9",
    "forge-libs/1.21.1-52.1.22.jar": "3d73d51c2296776301f4b7168cf5e8943dad06695b09e8714785e9ec4a625d15",
    "forge-libs/26.2-65.1.10.jar": "b7ca1ce6a4b333f5531604933165d7b86a34c55ca1b3836b976e104f1429d8f0",
    "forge-libs/26.4.1-68.0.2.jar": "9fd53b1be8c46d58a8d475724d9422fa3ac8e504a1c93f433a3547d5ea0a7eb4",
    "fabric-loader-0.20.1.jar": "d0c5a082e07410aaff9de7ab196aa6b4236002870f9ba3ad5c1260fcce5110ad",
}
_KITS = ".local/share/jarvis-kits"
_MAX_CLASS = 256 * 1024
_MAX_CLASSES = 64
_MAX_TOTAL = 1024 * 1024
MAX_SOURCE_BYTES = 128 * 1024
_SLOTS = threading.BoundedSemaphore(2)
JAVA_RESERVED = frozenset(
    "abstract assert boolean break byte case catch char class const continue default do double "
    "else enum extends final finally float for goto if implements import instanceof int interface "
    "long native new package private protected public return short static strictfp super switch "
    "synchronized this throw throws transient try void volatile while true false null".split()
)
# At most 16 small, immutable built-in entry points, never edited Java or JARs from disk.
_TEMPLATES = OrderedDict()
_TEMPLATE_LOCK = threading.Lock()


def project_source(loader, mod_id):
    """Only this exact generated source is eligible for fast recipe rebuilds."""
    base = f"package local.{mod_id};\n\n"
    log = (
        f'        System.getLogger("{mod_id}").log(System.Logger.Level.INFO, "Private mod loaded");'
    )
    if loader == "fabric":
        return (
            base
            + """import net.fabricmc.api.ModInitializer;

public final class PrivateMod implements ModInitializer {
    @Override
    public void onInitialize() {
"""
            + log
            + "\n    }\n}\n"
        )
    return (
        base
        + f'''import net.minecraftforge.fml.common.Mod;

@Mod("{mod_id}")
public final class PrivateMod {{
    public PrivateMod() {{
{log}
    }}
}}
'''
    )


def _trusted(info, *, directory=False):
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Check permissions on the installed mod compiler and loader.")


def _library(home, name):
    with home.opened(f"{_KITS}/{name}") as fd:
        _trusted(os.fstat(fd))
        with os.fdopen(os.dup(fd), "rb") as source:
            data = source.read(2 * 1024**2 + 1)
    if hashlib.sha256(data).hexdigest() != _HASHES[name]:
        raise ValueError("The installed loader did not pass its checksum. Reinstall this version.")
    return data


def _diagnostic(data):
    # Never forward source excerpts, host paths, stack traces or raw terminal output.
    errors = []
    for line in data.decode("utf-8", "replace").splitlines():
        match = re.match(r"^/src/PrivateMod\.java:(\d{1,7}): error: (.+)", line)
        if match:
            detail = "".join(ch for ch in match[2][:170] if ch.isprintable() and ch not in "<>")
            errors.append(f"Line {match[1]} — {detail}")
            if len(errors) == 4:
                break
    return "\n".join(errors) or (
        "PrivateMod.java could not compile. Check the source, compiler and sandbox limits."
    )


def _compile(jdk, library, source, output, release):
    base = CommandSandbox.base()
    # Snapshots avoid binding a mutable library path after its digest has been checked.
    with (
        tempfile.TemporaryFile() as code,
        tempfile.TemporaryFile() as jar,
        tempfile.TemporaryFile() as diagnostics,
    ):
        code.write(source)
        code.seek(0)
        jar.write(library)
        jar.seek(0)
        command = base + [
            "--ro-bind-fd",
            str(jdk),
            "/jdk",
            "--ro-bind-try",
            "/etc/java-25-openjdk",
            "/etc/java-25-openjdk",
            "--ro-bind-data",
            str(jar.fileno()),
            "/loader.jar",
            "--ro-bind-data",
            str(code.fileno()),
            "/src/PrivateMod.java",
            "--bind-fd",
            str(output),
            "/output",
            "--dir",
            "/empty",
            "--chdir",
            "/workspace",
            "--setenv",
            "MALLOC_ARENA_MAX",
            "1",
            "--remount-ro",
            "/",
            "--",
            "/usr/bin/prlimit",
            "--as=1610612736",
            "--cpu=12",
            "--nproc=128",
            f"--fsize={_MAX_CLASS}",
            "--nofile=96",
            "--core=0",
            "--",
            "/jdk/bin/javac",
            "-J-Xmx192m",
            "-J-XX:+UseSerialGC",
            "-J-XX:ActiveProcessorCount=2",
            "-J-XX:MaxMetaspaceSize=160m",
            "-J-XX:CompressedClassSpaceSize=32m",
            "-J-XX:ReservedCodeCacheSize=32m",
            "-J-XX:-UsePerfData",
            "-proc:none",
            "--processor-path",
            "/empty",
            "-implicit:none",
            "-encoding",
            "UTF-8",
            "-Xmaxerrs",
            "5",
            "-Xmaxwarns",
            "2",
            "-Xdiags:compact",
            "--release",
            str(release),
            "--source-path",
            "/empty",
            "--class-path",
            "/loader.jar",
            "-d",
            "/output",
            "/src/PrivateMod.java",
        ]
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=diagnostics,
            stderr=subprocess.STDOUT,
            timeout=18,
            pass_fds=(jdk, output, code.fileno(), jar.fileno()),
            env={"PATH": "/usr/bin:/bin"},
            cwd="/",
            umask=0o077,
            start_new_session=True,
        )
        if result.returncode:
            diagnostics.seek(0)
            raise ValueError(_diagnostic(diagnostics.read(16384)))


def _classes(output, mod_id, release):
    # All levels are closed to extra paths. Workspace rejects links and special files.
    package = f"local/{mod_id}"
    with output.opened(".", os.O_DIRECTORY) as folder:
        if os.listdir(folder) != ["local"]:
            raise ValueError(f"Keep PrivateMod.java in package local.{mod_id}.")
    with output.opened("local", os.O_DIRECTORY) as folder:
        if os.listdir(folder) != [mod_id]:
            raise ValueError(f"Keep PrivateMod.java in package local.{mod_id}.")
    with output.opened(package, os.O_DIRECTORY) as folder:
        names = os.listdir(folder)
    if len(names) > _MAX_CLASSES or "PrivateMod.class" not in names:
        raise ValueError("Use one PrivateMod class and at most 63 nested classes.")
    header = b"\xca\xfe\xba\xbe\x00\x00" + (44 + release).to_bytes(2, "big")
    classes = {}
    total = 0
    for name in sorted(names):
        if not re.fullmatch(r"PrivateMod(?:\$[A-Za-z0-9_]+)*\.class", name):
            raise ValueError("Only PrivateMod and its nested classes can be packaged.")
        entry = f"{package}/{name}"
        with output.opened(entry) as fd:
            info = os.fstat(fd)
            _trusted(info)
            total += info.st_size
            if info.st_size > _MAX_CLASS or total > _MAX_TOTAL:
                raise ValueError("The compiled classes exceed the mod editor size limit.")
            with os.fdopen(os.dup(fd), "rb") as read:
                data = read.read(info.st_size + 1)
        if len(data) != info.st_size or not data.startswith(header):
            raise ValueError("Invalid Java class output for this Minecraft version.")
        classes[entry] = data
    return classes


def _identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def _template_key(jdk, javac, name, minecraft, encoded):
    # Include the compiler and standard library, including updates to a linked JDK.
    try:
        modules = os.stat("lib/modules", dir_fd=jdk)
    except OSError:
        return None  # Let javac diagnose an incomplete installation.
    return (
        _identity(os.fstat(jdk)),
        _identity(javac),
        _identity(modules),
        name,
        _HASHES[name],
        minecraft,
        _RELEASE[minecraft],
        hashlib.sha256(encoded).digest(),
    )


def compile_source(loader: str, minecraft: str, source: str, mod_id: str) -> dict[str, bytes]:
    """Compile one edited PrivateMod.java into validated, package-relative class entries."""
    if not all(isinstance(value, str) for value in (loader, minecraft, source, mod_id)):
        raise ValueError("Use text for the mod settings and source.")
    if loader == "forge" and minecraft in FORGE:
        name = f"forge-libs/{minecraft}-{FORGE[minecraft]}.jar"
    elif loader == "fabric" and minecraft in FABRIC:
        name = f"fabric-loader-{FABRIC[minecraft]}.jar"
    else:
        raise ValueError("Choose a supported Minecraft version and loader.")
    if not re.fullmatch("[a-z][a-z0-9_]{1,63}", mod_id) or mod_id in JAVA_RESERVED:
        raise ValueError("Use a lowercase Java package name for the mod ID.")
    if len(source) > MAX_SOURCE_BYTES or not source.strip() or "\x00" in source:
        raise ValueError("Provide PrivateMod.java as text up to 128 KiB.")
    try:
        encoded = source.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Use valid UTF-8 source text.") from None
    if len(encoded) > MAX_SOURCE_BYTES:
        raise ValueError("Provide PrivateMod.java as text up to 128 KiB.")
    if not _SLOTS.acquire(blocking=False):
        raise ValueError("The Java compiler is busy. Try again shortly.")
    try:
        home = Workspace(Path.home())
        with (
            home.opened(_KITS, os.O_DIRECTORY) as kits,
            home.opened(f"{_KITS}/jdk-25", os.O_DIRECTORY) as jdk,
        ):
            _trusted(os.fstat(kits), directory=True)
            _trusted(os.fstat(jdk), directory=True)
            _trusted(os.stat("bin", dir_fd=jdk, follow_symlinks=False), directory=True)
            javac = os.stat("bin/javac", dir_fd=jdk, follow_symlinks=False)
            _trusted(javac)
            if not javac.st_mode & stat.S_IXUSR:
                raise ValueError("The installed Java compiler is not executable.")
            library = _library(home, name)
            release = _RELEASE[minecraft]
            key = None
            if source == project_source(loader, mod_id):
                key = _template_key(jdk, javac, name, minecraft, encoded)
                if key:
                    with _TEMPLATE_LOCK:
                        if key in _TEMPLATES:
                            CommandSandbox.base()  # A missing sandbox must still fail closed.
                            _TEMPLATES.move_to_end(key)
                            return _TEMPLATES[key].copy()
            with tempfile.TemporaryDirectory(prefix="jarvis-mod-") as temporary:
                output = Workspace(Path(temporary))
                with output.opened(".", os.O_DIRECTORY) as folder:
                    _compile(jdk, library, encoded, folder, release)
                classes = _classes(output, mod_id, release)
            if key and len(classes) == 1 and len(next(iter(classes.values()))) <= 8192:
                with _TEMPLATE_LOCK:
                    _TEMPLATES[key] = classes.copy()
                    _TEMPLATES.move_to_end(key)
                    if len(_TEMPLATES) > 16:
                        _TEMPLATES.popitem(last=False)
            return classes
    except subprocess.TimeoutExpired:
        raise ValueError("Java compilation exceeded 18 seconds. Simplify the source.") from None
    except OSError:
        raise ValueError(
            "Check the local JDK 25, loader files and Bubblewrap sandbox. No host fallback."
        ) from None
    finally:
        _SLOTS.release()
