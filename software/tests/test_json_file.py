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
WRITE_FLAGS = {"O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC"}


def writes(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Each write to a file in ``tree``: the function that makes it, and its line."""

    def visit(node: ast.AST, scope: str) -> Iterator[tuple[str, int]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                yield from visit(child, f"{scope}.{child.name}".lstrip("."))
                continue
            if isinstance(child, ast.Call) and _writes(child):
                yield scope, child.lineno
            yield from visit(child, scope)

    yield from visit(tree, "")


def _writes(call: ast.Call) -> bool:
    function = call.func
    if isinstance(function, ast.Attribute):
        name = function.attr
        owner = function.value.id if isinstance(function.value, ast.Name) else ""
    elif isinstance(function, ast.Name):
        name, owner = function.id, None
    else:
        return False
    if name in ("write_text", "write_bytes"):
        return True
    if name == "open" and owner == "os":  # os.open(path, flags)
        return len(call.args) > 1 and any(
            isinstance(part, ast.Attribute) and part.attr in WRITE_FLAGS
            for part in ast.walk(call.args[1])
        )
    if name not in ("open", "fdopen"):
        return False
    # open(file, mode), os.fdopen(fd, mode) and io.open; a method's, as Path's, has it
    # first, and is taken for a file's only with a mode written out: other objects open too.
    method = owner not in (None, "os", "io")
    mode = next((word.value for word in call.keywords if word.arg == "mode"), None)
    if mode is None and len(call.args) > (0 if method else 1):
        mode = call.args[0 if method else 1]
        if method and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
            return False
    if mode is None:
        return False
    return not (isinstance(mode, ast.Constant) and set(str(mode.value)) <= set("rbt"))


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


def test_the_check_finds_each_kind_of_write() -> None:
    source = """
def f(path, handle):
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
def g(path, handle):
    open(path)
    open(path, "rb")
    path.open()
    path.open(mode="r")
    os.fdopen(handle)
    os.open(path, os.O_RDONLY)
    path.read_text()
    aead.open(data)
    records.open(nonce, data)
"""
    found = [line for scope, line in writes(ast.parse(source)) if scope == "f"]
    assert found == list(range(3, 13))
    assert [scope for scope, _ in writes(ast.parse(source)) if scope == "g"] == []
