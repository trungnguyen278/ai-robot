# SPDX-License-Identifier: MIT
"""The robot's JSON files: written whole, and on the disk once written, with the folders
made for them (fsync(2)); and nothing else in the robot writes a file
(docs/decisions/0025-power-loss.md, decision 9)."""

from __future__ import annotations

import ast
import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from power_cut import STEPS, Cut, PowerCut

import ai_robot
from ai_robot.adapters.files import json_file

WRITERS = {"write": json_file.write, "create": json_file.create}


def test_a_file_written_is_on_the_disk_with_the_folders_made_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state" / "robot" / "value.json"
    synced: list[tuple[Path, bool]] = []  # each folder synced, and whether the file was there
    monkeypatch.setattr(
        json_file, "sync_folder", lambda folder: synced.append((folder, path.exists()))
    )
    json_file.write(path, {"name": "Robot"})
    assert synced == [(path.parent, True), (tmp_path / "state", True), (tmp_path, True)]
    synced.clear()
    json_file.write(path, {"name": "Robbie"})
    assert synced == [(path.parent, True)]
    assert json_file.read(path) == {"name": "Robbie"}
    assert [entry.name for entry in path.parent.iterdir()] == ["value.json"]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux says which file a descriptor is")
def test_a_folder_is_synced_and_let_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[str] = []
    fsync = os.fsync

    def recording(handle: int) -> None:
        synced.append(os.readlink(f"/proc/self/fd/{handle}"))
        fsync(handle)

    monkeypatch.setattr(os, "fsync", recording)
    open_before = len(os.listdir("/proc/self/fd"))
    json_file.sync_folder(tmp_path)
    assert synced == [str(tmp_path)]
    assert len(os.listdir("/proc/self/fd")) == open_before


def test_a_file_created_is_on_the_disk_with_the_folders_made_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "keys" / "identity.json"
    synced: list[tuple[Path, bool]] = []  # each folder synced, and whether the file was there
    monkeypatch.setattr(
        json_file, "sync_folder", lambda folder: synced.append((folder, path.exists()))
    )
    json_file.create(path, {"id": "r1"})
    assert synced == [(path.parent, True), (tmp_path, True)]
    assert json_file.read(path) == {"id": "r1"}


def test_a_file_created_never_replaces_another(tmp_path: Path) -> None:
    path = tmp_path / "identity.json"
    json_file.create(path, {"id": "r1"})
    with pytest.raises(FileExistsError):
        json_file.create(path, {"id": "r2"})
    assert json_file.read(path) == {"id": "r1"}
    assert [entry.name for entry in tmp_path.iterdir()] == ["identity.json"]


def test_a_cut_after_the_link_leaves_a_second_name_that_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut between the link and the removal of the new file's name leaves that name as
    a second name of the key: ``leftovers`` finds it, so that a reset erases it too."""
    path = tmp_path / "identity.json"
    (tmp_path / "identity.json.bak").write_bytes(b"")  # not the writer's: no leftover
    (tmp_path / ".identity.json").write_bytes(b"")
    (tmp_path / ".identity.json.d").mkdir()  # a folder is never the writer's
    assert json_file.leftovers(path) == []

    def cut(*args: object, **kwargs: object) -> None:
        raise Cut

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", cut)  # the power goes before any name is removed
        with pytest.raises(Cut):
            json_file.create(path, {"id": "r1"})
    (left,) = json_file.leftovers(path)
    assert left.name.startswith(".identity.json.")
    assert left.samefile(path)
    assert json_file.leftovers(tmp_path / "missing" / "identity.json") == []


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize(
    ("writer", "old"), [("write", {"name": "Robot"}), ("write", None), ("create", None)]
)
def test_a_power_cut_leaves_the_old_file_whole_or_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, writer: str, old: object
) -> None:
    """Wherever the power goes, the file is the old one whole, or none if there was none;
    and once it is back, the robot writes again."""
    path = tmp_path / "value.json"
    if old is not None:
        json_file.write(path, old)
    before = path.read_bytes() if old is not None else None
    with monkeypatch.context() as patch:
        power = PowerCut(path, step, patch)
        with pytest.raises(Cut):
            WRITERS[writer](path, {"name": "Robbie"})
    assert power.cut
    assert power.left == before
    assert [entry.name for entry in tmp_path.iterdir()] == ([] if old is None else [path.name])
    json_file.write(path, {"name": "Robbie"})
    assert json_file.read(path) == {"name": "Robbie"}


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX's")
@pytest.mark.parametrize("writer", WRITERS)
def test_files_and_the_folders_made_for_them_are_open_to_their_owner_only(
    tmp_path: Path, writer: str
) -> None:
    tmp_path.chmod(0o755)
    path = tmp_path / "state" / "robot" / "value.json"
    WRITERS[writer](path, {"name": "Robot"})
    modes = {item: stat.S_IMODE(item.stat().st_mode) for item in (path, *path.parents[:3])}
    assert modes == {
        path: 0o600,
        path.parent: 0o700,
        tmp_path / "state": 0o700,
        tmp_path: 0o755,  # there before: as it was
    }


# Writes that are not to the robot's files: the module, the function, and why.
NOT_FILES = {
    ("adapters/wake/helper.py", "Keyboard.__init__"): "the uinput device",
}
# The flags with which os.open never changes a file (open(2), Linux man-pages 6.19; the
# os module's flags, Python 3.13; read 2026-12-20). An os.open whose flags are anything
# else, a variable as much as O_WRONLY, writes (ADR-0025, decision 9).
READ_FLAGS = {
    "O_RDONLY",
    "O_CLOEXEC",
    "O_DIRECTORY",
    "O_NOFOLLOW",
    "O_NONBLOCK",
    "O_NDELAY",
    "O_NOCTTY",
    "O_NOATIME",
    "O_PATH",
    "O_BINARY",
    "O_TEXT",
    "O_NOINHERIT",
    "O_RANDOM",
    "O_SEQUENTIAL",
}
# What opens a file in the mode of its second argument, or of ``mode``; each reads when
# no mode is given (the standard library's documentation, Python 3.13).
OPENERS = {
    "open",
    "io.open",
    "io.FileIO",
    "os.fdopen",
    "pathlib.Path.open",  # called on the class, with the path first
    "codecs.open",
    "gzip.open",
    "gzip.GzipFile",
    "bz2.open",
    "bz2.BZ2File",
    "lzma.open",
    "lzma.LZMAFile",
    "tarfile.open",
    "zipfile.ZipFile",
}
# What writes a file whatever its arguments.
WRITERS_OF_FILES = {
    "os.truncate",
    "shutil.copy",
    "shutil.copy2",
    "shutil.copyfile",
    "shutil.copytree",
    "shutil.move",
    "tempfile.NamedTemporaryFile",
    "tempfile.TemporaryFile",
    "tempfile.SpooledTemporaryFile",
    "tempfile.mkstemp",
}
# Methods that write a file, on whatever they are called: Path's.
WRITING_METHODS = {"write_text", "write_bytes", "touch"}


def writes(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Each write to a file in ``tree``: the function that makes it, and its line."""
    imported = _imports(tree)

    def visit(node: ast.AST, scope: str) -> Iterator[tuple[str, int]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                yield from visit(child, f"{scope}.{child.name}".lstrip("."))
                continue
            if isinstance(child, ast.Call) and _writes(child, imported):
                yield scope, child.lineno
            yield from visit(child, scope)

    yield from visit(tree, "")


def _imports(tree: ast.AST) -> dict[str, str]:
    """What each name that an import binds in ``tree`` stands for: ``_os`` for ``os``
    after ``import os as _os``, ``os.open`` for ``os_open`` after ``from os import open
    as os_open``."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is None:
                    root = alias.name.partition(".")[0]
                    names[root] = root
                else:
                    names[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module is not None and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _qualified(node: ast.expr, imported: dict[str, str]) -> str | None:
    """The full name of what ``node`` names through an import, such as ``os.open``;
    ``None`` for anything else, such as a method of an object."""
    if isinstance(node, ast.Name):
        return imported.get(node.id)
    if isinstance(node, ast.Attribute):
        owner = _qualified(node.value, imported)
        return None if owner is None else f"{owner}.{node.attr}"
    return None


def _writes(call: ast.Call, imported: dict[str, str]) -> bool:
    function = call.func
    if isinstance(function, ast.Attribute) and function.attr in WRITING_METHODS:
        return True
    name = _qualified(function, imported)
    if name is None and isinstance(function, ast.Name):
        name = function.id  # a builtin, such as open
    if name is None:
        # A method of an object. ``open`` is taken for Path's, whose mode comes first,
        # only with a mode written out: other objects open too, an AEAD for one.
        if not (isinstance(function, ast.Attribute) and function.attr == "open"):
            return False
        mode = _argument(call, 0, "mode")
        return isinstance(mode, ast.Constant) and _writing_mode(mode)
    if name == "os.open":
        return not _read_flags(_argument(call, 1, "flags"))
    if name in WRITERS_OF_FILES:
        return True
    if name in OPENERS:
        mode = _argument(call, 1, "mode")
        return mode is not None and (not isinstance(mode, ast.Constant) or _writing_mode(mode))
    return False  # Image.open or webbrowser.open: no file of the robot's is written


def _argument(call: ast.Call, position: int, keyword: str) -> ast.expr | None:
    """The argument at ``position``, or by ``keyword``; ``None`` if there is none."""
    found = next((word.value for word in call.keywords if word.arg == keyword), None)
    if found is None and len(call.args) > position:
        found = call.args[position]
    return found


def _writing_mode(mode: ast.Constant) -> bool:
    """Whether the mode ``mode`` lets a file be changed: anything but reading, as in
    ``rb`` or tarfile's ``r:gz``."""
    if not isinstance(mode.value, str):
        return True
    return not set(mode.value.split(":")[0].split("|")[0]) <= set("rbtU")


def _read_flags(flags: ast.expr | None) -> bool:
    """Whether ``flags`` are only names of ``READ_FLAGS``, joined by ``|``."""
    if isinstance(flags, ast.BinOp) and isinstance(flags.op, ast.BitOr):
        return _read_flags(flags.left) and _read_flags(flags.right)
    if isinstance(flags, ast.Attribute):
        return flags.attr in READ_FLAGS
    return isinstance(flags, ast.Name) and flags.id in READ_FLAGS


def test_only_the_writer_writes_files() -> None:
    """A write to a file outside ``json_file`` may be cut half done: every write of the
    robot's goes through it, as the review checklist asks."""
    package = Path(ai_robot.__file__).parent
    found: dict[tuple[str, str], int] = {}
    for module in sorted(package.rglob("*.py")):
        name = module.relative_to(package).as_posix()
        if name == "adapters/files/json_file.py":
            continue
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        for scope, line in writes(tree):
            found[(name, scope)] = line
    assert set(found) == set(NOT_FILES), found


# Each line of ``writes`` writes a file; no line of ``reads`` does.
SAMPLE = """
import gzip, io, os, shutil, tarfile, tempfile, webbrowser, zipfile
import os as _os
from io import FileIO
from os import O_CREAT, O_RDONLY, O_WRONLY
from os import open as os_open
from pathlib import Path
from PIL import Image
def writes(path, handle, flags, mode):
    open(path, "w")
    open(path, mode="a")
    path.open("x")
    os.fdopen(handle, "w")
    io.open(path, "r+")
    path.write_text("")
    path.write_bytes(b"")
    os.open(path, os.O_WRONLY | os.O_CREAT)
    os.open(path, os.O_RDWR)
    open(path, mode)
    os.open(path, flags)
    os.open(path, flags=os.O_WRONLY)
    os.open(path, O_WRONLY | O_CREAT)
    _os.open(path, _os.O_WRONLY)
    os_open(path, O_RDONLY | flags)
    os.open(path, os.O_RDONLY | os.O_TRUNC)
    os.open(path)
    path.touch()
    shutil.copy(path, path)
    shutil.copy2(path, path)
    shutil.copyfile(path, path)
    shutil.copytree(path, path)
    shutil.move(path, path)
    tempfile.NamedTemporaryFile()
    tempfile.TemporaryFile()
    tempfile.mkstemp()
    gzip.open(path, "wb")
    io.FileIO(path, "w")
    FileIO(path, mode="a")
    tarfile.open(path, "w:gz")
    zipfile.ZipFile(path, "a")
    os.truncate(path, 0)
    Path(path).open("w")
    Path.open(path, "a")
def reads(path, handle):
    open(path)
    open(path, "rb")
    path.open()
    path.open(mode="r")
    os.fdopen(handle)
    os.open(path, os.O_RDONLY)
    os.open(path, flags=os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    _os.open(path, O_RDONLY | _os.O_NONBLOCK)
    path.read_text()
    aead.open(data)
    records.open(nonce, data)
    Image.open("face.png")
    webbrowser.open("http://x")
    gzip.open(path)
    gzip.open(path, "rt")
    tarfile.open(path, "r:xz")
    zipfile.ZipFile(path)
    io.FileIO(path, mode="rb")
    shutil.rmtree(path)
    Path.open(path)
"""


def test_the_check_finds_each_kind_of_write() -> None:
    tree = ast.parse(SAMPLE)
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    found = [line for scope, line in writes(tree) if scope == "writes"]
    assert found == [statement.lineno for statement in functions["writes"].body]
    assert [line for scope, line in writes(tree) if scope == "reads"] == []
