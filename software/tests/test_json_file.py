# SPDX-License-Identifier: MIT
"""The robot's JSON files: written whole, and on the disk once written, with the folders
made for them (fsync(2)); and nothing else in the robot writes a file, but its download of
an update (docs/decisions/0025-power-loss.md, decision 9; docs/decisions/
0029-download-then-install.md, decision 1)."""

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


def test_a_link_is_never_the_writers(tmp_path: Path) -> None:
    """Whatever its name: what it points to is not the robot's to erase."""
    (tmp_path / "photo.jpg").write_bytes(b"photo")
    try:
        (tmp_path / ".identity.json.photo").symlink_to(tmp_path / "photo.jpg")
    except OSError:
        pytest.skip("this system makes no symbolic links for this user")
    assert json_file.leftovers(tmp_path / "identity.json") == []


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


# Writes that go through no writer of whole files: the module, the function, and why.
DOWNLOAD = "a download, used only once its size and SHA-256 are right (ADR-0029)"
NOT_FILES = {
    ("adapters/wake/helper.py", "Keyboard.__init__"): "the uinput device",
    ("adapters/rauc/bundle.py", "BundleFile.begin"): DOWNLOAD,
    ("adapters/rauc/bundle.py", "BundleFile.resume"): DOWNLOAD,
    ("adapters/rauc/bundle.py", "BundleFile.append"): DOWNLOAD,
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
    "builtins.open",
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
    "tarfile.TarFile",
    "tarfile.TarFile.open",
    "zipfile.ZipFile",
    "zipfile.PyZipFile",
}
# What opens a database in the mode of its ``flag``, its second argument, or else as this
# says: to read only, with a flag of "r" and dbm.gnu's letters after it; to write, with any
# other (the dbm and shelve modules' documentation, Python 3.13, read 2026-12-22).
OPENERS_BY_FLAG = {
    "dbm.open": "r",
    "dbm.gnu.open": "r",
    "dbm.ndbm.open": "r",
    "dbm.sqlite3.open": "r",
    "dbm.dumb.open": "c",
    "shelve.open": "c",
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
    """Each reference to what writes a file in ``tree``, called there or handed to another
    function: the function that holds it, and its line."""
    imported = _imports(tree)
    calls = _calls(tree)

    def visit(node: ast.AST, scope: str) -> Iterator[tuple[str, int]]:
        annotations = (getattr(node, "annotation", None), getattr(node, "returns", None))
        # What an attribute is read from is not used itself: TarFile in TarFile.open.
        owner = node.value if isinstance(node, ast.Attribute) else None
        for child in ast.iter_child_nodes(node):
            if child in annotations:
                continue  # a type is only named there
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                yield from visit(child, f"{scope}.{child.name}".lstrip("."))
                continue
            named = isinstance(child, ast.Name | ast.Attribute) and isinstance(child.ctx, ast.Load)
            if named and child is not owner and _writes(child, calls.get(child), imported):
                yield scope, child.lineno
            yield from visit(child, scope)

    yield from visit(tree, "")


def _calls(tree: ast.AST) -> dict[ast.expr, ast.Call]:
    """How each function that ``tree`` names is called: by its own call, or by the function
    that it is handed to, with the arguments after it, as ``asyncio.to_thread``,
    ``functools.partial`` and ``run_in_executor`` do."""
    calls: dict[ast.expr, ast.Call] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            calls[node.func] = node
            for i, handed in enumerate(node.args, 1):
                calls[handed] = ast.Call(handed, node.args[i:], node.keywords)
    return calls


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


def _writes(function: ast.expr, call: ast.Call | None, imported: dict[str, str]) -> bool:
    """Whether ``function`` writes a file, called as in ``call``; ``None`` if ``tree`` does
    not show how it is called, and then what may write counts as a write."""
    if isinstance(function, ast.Attribute) and function.attr in WRITING_METHODS:
        return True
    name = _qualified(function, imported)
    if name is None and isinstance(function, ast.Name):
        name = function.id  # a builtin, such as open
    if name is None:
        # A method of an object. ``open`` is taken for Path's, whose mode comes first,
        # only with a mode written out: other objects open too, an AEAD for one.
        if call is None or not (isinstance(function, ast.Attribute) and function.attr == "open"):
            return False
        mode = _argument(call, 0, "mode")
        return isinstance(mode, ast.Constant) and _writing_mode(mode)
    if name in WRITERS_OF_FILES:
        return True
    if call is None:
        return name == "os.open" or name in OPENERS or name in OPENERS_BY_FLAG
    if name in OPENERS_BY_FLAG:
        flag = _argument(call, 1, "flag") or ast.Constant(OPENERS_BY_FLAG[name])
        return not (isinstance(flag, ast.Constant) and str(flag.value).startswith("r"))
    if name == "os.open":
        return not _read_flags(_argument(call, 1, "flags"))
    if name in OPENERS:
        mode = _argument(call, 1, "mode")
        return mode is not None and (not isinstance(mode, ast.Constant) or _writing_mode(mode))
    return False  # Image.open or webbrowser.open: no file of the robot's is written


def _argument(call: ast.Call, position: int, keyword: str) -> ast.expr | None:
    """The argument at ``position``, or by ``keyword``; ``None`` if there is none. One that
    ``*arguments`` or ``**options`` may hold is that whole expression."""
    for i, argument in enumerate(call.args[: position + 1]):
        if i == position or isinstance(argument, ast.Starred):
            return argument
    return next((word.value for word in call.keywords if word.arg in (keyword, None)), None)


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
    robot's state goes through it, as the review checklist asks. What ``writes`` does not
    see is in that checklist too."""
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
import asyncio, builtins, dbm, functools, gzip, io, os, shelve, shutil, tarfile
import tempfile, threading, webbrowser, zipfile
import os as _os
from builtins import open as builtin_open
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
    builtins.open(path, "w")
    builtin_open(path, "a")
    tarfile.TarFile(path, "w")
    tarfile.TarFile.open(path, "w:gz")
    zipfile.PyZipFile(path, "w")
    shelve.open(path)
    shelve.open(path, flag=mode)
    dbm.open(path, "c")
    dbm.open(path, flag="n")
    dbm.dumb.open(path)
    dbm.gnu.open(path, "cf")
    dbm.ndbm.open(path, "w")
    dbm.sqlite3.open(path, flag="w")
    asyncio.to_thread(shelve.open, path)
    os.truncate(path, 0)
    Path(path).open("w")
    Path.open(path, "a")
    open(*arguments)
    open(path, **options)
    asyncio.to_thread(path.write_text, text)
    asyncio.to_thread(shutil.move, path, path)
    asyncio.to_thread(open, path, "w")
    asyncio.to_thread(open, path, mode=mode)
    asyncio.to_thread(path.open, "w")
    asyncio.to_thread(os.open, path, flags)
    functools.partial(os_open, path)
    loop.run_in_executor(None, path.open, "w")
    thread(path.touch)
    threading.Thread(target=open, args=(path, "w"))
    save = path.write_bytes
    make = os.open
    keep = shelve.open
    return {"copy": shutil.copy}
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
    builtins.open(path)
    builtin_open(path, "rb")
    tarfile.TarFile(path)
    tarfile.TarFile.open(path, "r:*")
    zipfile.PyZipFile(path)
    shelve.open(path, "r")
    shelve.open(path, flag="r")
    dbm.open(path)
    dbm.open(path, mode=0o600)
    dbm.gnu.open(path, "ru")
    dbm.sqlite3.open(path)
    io.FileIO(path, mode="rb")
    shutil.rmtree(path)
    Path.open(path)
    open(path, encoding="utf-8")
    asyncio.to_thread(path.read_text)
    asyncio.to_thread(path.open)
    asyncio.to_thread(open, path, "rb")
    asyncio.to_thread(os.open, path, os.O_RDONLY)
    start = link.open
    archive: zipfile.ZipFile = found
    panel.touch = None
def names(archive: zipfile.ZipFile) -> io.FileIO: ...
"""


def test_the_check_finds_each_kind_of_write() -> None:
    tree = ast.parse(SAMPLE)
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    found = [line for scope, line in writes(tree) if scope == "writes"]
    assert found == [statement.lineno for statement in functions["writes"].body]
    assert [line for scope, line in writes(tree) if scope != "writes"] == []
