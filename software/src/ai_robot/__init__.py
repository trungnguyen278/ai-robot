# SPDX-License-Identifier: MIT
"""Robot software for the Raspberry Pi 5.

- ``core``: configuration, message bus, module base class, factory.
- ``ports``: interfaces to hardware and external services.
- ``adapters``: implementations of the ports, simulated or real, chosen per profile.
- ``modules``: what the robot does (system, motion, voice, vision, screen, cloud,
  behavior).
- ``messages``: what the modules tell each other.
- ``app``: builds the robot from the configuration and runs it.
"""

from importlib.metadata import PackageNotFoundError, version

from ai_robot.core.versions import from_python


def software_version() -> str:
    """The version of the installed package, in SemVer 2.0.0, as the cloud link orders it
    (platform/protocols/cloud/README.md, Update required): ``0.8.0rc1`` is ``0.8.0-rc.1``.
    ``"(not installed)"`` when it runs from source, which SemVer cannot read."""
    try:
        return from_python(version("ai-robot"))
    except PackageNotFoundError:
        return "(not installed)"
