# SPDX-License-Identifier: MIT
"""The body: its moving parts behind their emergency stop, the distance sensor, the
battery and the status lights.

These parts sit behind the body controller, which is not chosen yet
(docs/decisions/0004); until then only simulated adapters exist.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ai_robot.ports.base import Port
from ai_robot.ports.image import Color


@dataclass(frozen=True, slots=True)
class Pose:
    """Position on the floor, relative to where odometry started."""

    x: float = 0.0  # metres, forward at the start
    y: float = 0.0  # metres, to the left at the start
    heading: float = 0.0  # radians, counter-clockwise, above -pi and up to pi


class EmergencyStop(StrEnum):
    """Where the body stands with its emergency stop
    (docs/decisions/0036-the-emergency-stop.md)."""

    ENGAGED = "engaged"  # pressed: the body refuses to move
    RELEASED = "released"  # released, and the body refuses to move until a restart
    READY = "ready"  # the body moves on a command


class MotionRefused(RuntimeError):
    """The body refused to move because of its emergency stop, and nothing moved."""


class EmergencyStopEngaged(MotionRefused):
    """The emergency stop is engaged."""


class RestartNeeded(MotionRefused):
    """The emergency stop was released, and the body waits for a person's restart."""


class DriveBase(ABC):
    """The tracked chassis, driven like a differential-drive robot: the ``body`` port's."""

    @abstractmethod
    async def drive(self, linear: float, angular: float, *, ttl: float) -> None:
        """Move at ``linear`` m/s (forward is positive) and ``angular`` rad/s
        (counter-clockwise is positive) for at most ``ttl`` seconds.

        The command expires: the chassis stops after ``ttl`` unless a new command
        arrives, so a caller that hangs can never leave the robot driving. Speeds beyond
        the chassis's limits are clamped, and so is a ``ttl`` beyond the longest command
        allowed (the ``max_ttl`` setting). A value that is not a finite number, or a
        ``ttl`` that is not positive, raises ``ValueError``; a command the emergency stop
        forbids raises ``MotionRefused`` (``Body``). Either way the chassis does not
        move.
        """

    @abstractmethod
    async def stop(self) -> None:
        """Stop now, whatever the emergency stop's state."""

    @abstractmethod
    async def odometry(self) -> Pose:
        """The pose estimated from the wheel encoders."""


@dataclass(frozen=True, slots=True)
class JointInfo:
    """A joint and its limits, in radians."""

    name: str
    lower: float
    upper: float
    home: float = 0.0

    def __post_init__(self) -> None:
        if not self.lower <= self.home <= self.upper:
            raise ValueError(
                f"joint {self.name!r}: expected lower <= home <= upper, "
                f"got {self.lower}, {self.home}, {self.upper}"
            )


def parse_joints(entries: Iterable[Mapping[str, Any]]) -> tuple[JointInfo, ...]:
    """The joint list from the configuration: the ``joints`` setting of [ports.body]."""
    joints: list[JointInfo] = []
    for index, entry in enumerate(entries):
        try:
            joints.append(JointInfo(**entry))
        except TypeError as error:
            raise ValueError(f"joints[{index}]: {error}") from None
    names = [joint.name for joint in joints]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"duplicate joint names: {', '.join(duplicates)}")
    return tuple(joints)


class Joints(ABC):
    """The neck and arm joints: the ``body`` port's."""

    @property
    @abstractmethod
    def info(self) -> Sequence[JointInfo]:
        """Every joint, with its limits."""

    @abstractmethod
    async def move(self, targets: Mapping[str, float], duration: float) -> None:
        """Start moving joints to the angles in ``targets`` so that they arrive after
        ``duration`` seconds; returns without waiting for them.

        Angles beyond a joint's limits are clamped. An unknown joint name raises
        ``KeyError``, and a value that is not a finite number (or a negative duration)
        raises ``ValueError``; a move the emergency stop forbids raises
        ``MotionRefused`` (``Body``). Either way nothing moves.
        """

    @abstractmethod
    async def hold(self) -> None:
        """Stop every joint where it is, whatever the emergency stop's state."""

    @abstractmethod
    async def positions(self) -> dict[str, float]:
        """The current angle of every joint."""


class Body(Port):
    """The body's moving parts, the chassis and the joints, and the emergency stop that
    cuts their power (CONTRIBUTING.md, design rule 4).

    One controller drives them and one stop cuts them, so one port holds them, as one
    ros2_control hardware component holds the joints its controllers drive
    (docs/decisions/0036-the-emergency-stop.md). Once the stop is pressed:
    - what moved has stopped: the chassis no longer drives, and the joints no longer go
      to their targets;
    - the body refuses every command that would move it, with ``EmergencyStopEngaged``
      while the stop is engaged, then with ``RestartNeeded`` once it is released, until
      a person restarts it (``restart``). Releasing the stop only permits a restart, and
      a restart only permits motion: neither moves the body (ISO 13850, 4.1.1.2).

    Commands that stop (``stop``, ``hold``) and readings (``odometry``, ``positions``)
    work whatever the stop's state.
    """

    @property
    @abstractmethod
    def chassis(self) -> DriveBase:
        """The tracked chassis."""

    @property
    @abstractmethod
    def joints(self) -> Joints:
        """The neck and arm joints."""

    @abstractmethod
    async def emergency_stop(self) -> EmergencyStop:
        """Where the body stands with its emergency stop."""

    @abstractmethod
    async def restart(self) -> None:
        """Let the body move again after its emergency stop was released: a person's
        deliberate act, which no loop, retry or timer makes. It moves nothing itself.

        While the stop is engaged, it raises ``EmergencyStopEngaged`` and counts for
        nothing once the stop is released, as PLCopen's SF_EmergencyStop takes only a
        reset that comes after the stop's release. With the body ready, it does
        nothing."""


class RangeSensor(Port):
    """Distance to the nearest obstacle ahead."""

    @abstractmethod
    async def distance(self) -> float | None:
        """Distance in metres, or ``None`` if nothing is in range."""


@dataclass(frozen=True, slots=True)
class BatteryStatus:
    voltage: float  # volts
    percent: float | None = None  # state of charge from 0 to 100, if known
    charging: bool | None = None  # if known


class Power(Port):
    """Battery monitoring."""

    @abstractmethod
    async def battery(self) -> BatteryStatus:
        """The battery's present state."""


class Lights(Port):
    """Status LEDs."""

    @abstractmethod
    async def fill(self, color: Color) -> None:
        """Set every LED to ``color``."""
