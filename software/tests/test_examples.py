# SPDX-License-Identifier: MIT
"""The inventory of the specification's examples (examples.py): what it misses, and the app
API's examples, of which the robot is no party. Each other protocol's inventory sits beside
the tests that replay its examples: the cloud link's in test_websocket_cloud.py, set-up's in
test_setup_protocol.py, and the update channels' in test_updates.py."""

from __future__ import annotations

from examples import unaccounted

from ai_robot.core.config import platform_dir

# The app API runs between the app and the cloud: the robot speaks none of it.
APP = "The app API runs between the app and the cloud, without the robot."


def test_every_app_example_is_left_out_with_its_reason() -> None:
    names = {path.name for path in (platform_dir() / "app" / "examples").glob("*.json")}
    assert names
    assert unaccounted("app", {}, dict.fromkeys(names, APP)) == []


def test_what_an_inventory_misses_is_named() -> None:
    replayed = {
        "beta.json": "test_updates.py::test_the_robot_reads_the_examples_files_as_their_notes_say",
        "gone.json": "test_updates.py::test_the_robot_reads_the_examples_files_as_their_notes_say",
        "stable.json": "test_gone.py::test_the_stable_example",
    }
    assert unaccounted("updates", replayed, {"beta.json": "Why.", "left.json": "Why."}) == [
        "gone.json: no example",
        "left.json: no example",
        "beta.json: replayed and left out",
        "stable.json: no test test_gone.py::test_the_stable_example",
    ]
    replayed["stable.json"] = "test_updates.py::test_the_example"  # a file without it
    del replayed["beta.json"]
    assert unaccounted("updates", replayed, {}) == [
        "beta.json: neither replayed nor left out",
        "gone.json: no example",
        "stable.json: no test test_updates.py::test_the_example",
    ]
