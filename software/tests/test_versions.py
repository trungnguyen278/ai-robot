# SPDX-License-Identifier: MIT
"""Versions in SemVer 2.0.0 (core/versions.py). ``test_vectors.py`` runs ai-platform's
cases of SemVer's order; these are the robot's own."""

from __future__ import annotations

import importlib.metadata
import itertools
import json

import pytest

from ai_robot import software_version
from ai_robot.core.config import platform_dir
from ai_robot.core.data import Schema
from ai_robot.core.versions import from_python, newer, readable


@pytest.mark.parametrize(
    ("python", "semver"),
    [
        ("0.8.0", "0.8.0"),
        ("0.8.0a1", "0.8.0-alpha.1"),
        ("0.8.0b2", "0.8.0-beta.2"),
        ("0.8.0rc10", "0.8.0-rc.10"),
        ("0.8.0+abc.1", "0.8.0+abc.1"),
        ("0.8.0rc1+abc", "0.8.0-rc.1+abc"),
        ("10.20.30", "10.20.30"),
    ],
)
def test_a_python_version_has_the_semver_it_reads_as(python: str, semver: str) -> None:
    assert from_python(python) == semver
    assert readable(semver)


@pytest.mark.parametrize(
    "python", ["0.8.0.dev1", "0.8.0.post1", "1!0.8.0", "0.8", "0.8.0.1", "0.8.0rc01", "08.0.0"]
)
def test_a_python_version_that_semver_has_none_for_stays_unreadable(python: str) -> None:
    assert from_python(python) == python
    assert not readable(python)


def test_python_versions_keep_their_order_in_semver() -> None:
    """PEP 440 orders a, b and rc releases before the release, and their numbers as
    numbers; SemVer must order them alike."""
    ordered = ["0.8.0a1", "0.8.0a2", "0.8.0b1", "0.8.0rc2", "0.8.0rc10", "0.8.0", "0.8.1a1"]
    semver = [from_python(version) for version in ordered]
    assert all(newer(after, than=before) for before, after in itertools.pairwise(semver))


def test_a_version_must_be_readable_to_be_newer() -> None:
    with pytest.raises(ValueError, match="SemVer"):
        newer("v1.0.0", than="0.1.0")
    assert newer("0.1.0", than="(not installed)")
    assert not newer("0.1.0", than="0.1.0+build")


def test_the_robots_software_is_given_in_semver() -> None:
    assert software_version() == from_python(importlib.metadata.version("ai-robot"))
    assert readable(software_version())


@pytest.mark.parametrize(
    ("protocol", "where"),
    [
        ("cloud", "#/$defs/software"),
        ("setup", "#/$defs/info/properties/device/properties/software"),
    ],
)
def test_the_robots_software_is_a_version_the_links_carry(protocol: str, where: str) -> None:
    """A longer one would get every hello refused (``bye`` ``invalid_message``), with no
    end: the build refuses it here, rather than the robot at its start."""
    root = json.loads((platform_dir() / protocol / "schema.json").read_text(encoding="utf-8"))
    schema = Schema(f"platform/protocols/{protocol}/schema.json", {**root, "$ref": where})
    assert schema.problem(software_version()) is None
