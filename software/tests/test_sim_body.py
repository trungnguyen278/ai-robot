# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Coroutine
from typing import Any, TypeVar

import pytest
from buses import QUEUE

from ai_robot.adapters.sim.body import SimBody, SimDriveBase, SimJoints, SimRangeSensor
from ai_robot.core.bus import Bus
from ai_robot.core.module import ModuleContext, RobotInfo
from ai_robot.modules.motion import MotionModule
from ai_robot.ports.body import (
    EmergencyStop,
    EmergencyStopEngaged,
    Pose,
    RestartNeeded,
    parse_joints,
)

T = TypeVar("T")


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def sync(coroutine: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coroutine)


JOINTS = [
    {"name": "neck_pan", "lower": -1.0, "upper": 1.0},
    {"name": "neck_tilt", "lower": -0.5, "upper": 0.5, "home": 0.2},
]


def body(clock: FakeClock, max_ttl: float = 10.0, *, engaged: bool = False) -> SimBody:
    return SimBody(
        max_linear=0.5,
        max_angular=2.0,
        max_ttl=max_ttl,
        joints=JOINTS,
        engaged=engaged,
        clock=clock,
    )


def drive_base(clock: FakeClock, max_ttl: float = 10.0) -> SimDriveBase:
    return body(clock, max_ttl).chassis


def sim_joints(clock: FakeClock) -> SimJoints:
    return body(clock).joints


def test_drives_straight_until_the_command_expires() -> None:
    clock = FakeClock()
    base = drive_base(clock)
    sync(base.drive(0.2, 0.0, ttl=1.0))
    clock.advance(0.5)
    assert sync(base.odometry()).x == pytest.approx(0.1)
    clock.advance(10.0)
    pose = sync(base.odometry())
    assert (pose.x, pose.y, pose.heading) == pytest.approx((0.2, 0.0, 0.0))


def test_a_new_command_extends_the_motion() -> None:
    clock = FakeClock()
    base = drive_base(clock)
    sync(base.drive(0.2, 0.0, ttl=1.0))
    clock.advance(0.5)
    sync(base.drive(0.2, 0.0, ttl=1.0))
    clock.advance(10.0)
    assert sync(base.odometry()).x == pytest.approx(0.3)


def test_stop_is_immediate() -> None:
    clock = FakeClock()
    base = drive_base(clock)
    sync(base.drive(0.2, 0.0, ttl=5.0))
    clock.advance(1.0)
    sync(base.stop())
    clock.advance(1.0)
    assert sync(base.odometry()).x == pytest.approx(0.2)


def test_speeds_are_clamped_to_the_limits() -> None:
    clock = FakeClock()
    base = drive_base(clock)
    sync(base.drive(-9.0, 0.0, ttl=1.0))
    clock.advance(1.0)
    assert sync(base.odometry()).x == pytest.approx(-0.5)


def test_ttl_is_clamped_to_the_longest_command() -> None:
    clock = FakeClock()
    base = drive_base(clock, max_ttl=1.0)
    sync(base.drive(0.2, 0.0, ttl=60.0))
    clock.advance(60.0)
    assert sync(base.odometry()).x == pytest.approx(0.2)


@pytest.mark.parametrize(
    ("linear", "angular", "ttl"),
    [
        (0.2, 0.0, math.nan),
        (0.2, 0.0, math.inf),
        (0.2, 0.0, 0.0),
        (math.nan, 0.0, 1.0),
        (0.0, math.inf, 1.0),
    ],
)
def test_invalid_commands_are_rejected(linear: float, angular: float, ttl: float) -> None:
    clock = FakeClock()
    base = drive_base(clock)
    with pytest.raises(ValueError):
        sync(base.drive(linear, angular, ttl=ttl))
    clock.advance(1.0)
    assert sync(base.odometry()).x == 0.0


def test_follows_an_arc() -> None:
    # A quarter circle of radius 1 m: 0.5 m/s and 0.5 rad/s for pi seconds.
    clock = FakeClock()
    base = drive_base(clock)
    sync(base.drive(0.5, 0.5, ttl=math.pi))
    clock.advance(math.pi)
    pose = sync(base.odometry())
    assert (pose.x, pose.y, pose.heading) == pytest.approx((1.0, 1.0, math.pi / 2))


def test_heading_stays_within_one_turn() -> None:
    clock = FakeClock()
    base = drive_base(clock)
    sync(base.drive(0.0, 2.0, ttl=2.0))
    clock.advance(2.0)
    assert sync(base.odometry()).heading == pytest.approx(4.0 - 2 * math.pi)


def test_joints_start_at_home() -> None:
    joints = sim_joints(FakeClock())
    assert sync(joints.positions()) == {"neck_pan": 0.0, "neck_tilt": 0.2}


def test_joints_move_at_constant_speed_within_their_limits() -> None:
    clock = FakeClock()
    joints = sim_joints(clock)
    sync(joints.move({"neck_pan": 0.8, "neck_tilt": 3.0}, duration=2.0))
    clock.advance(1.0)
    assert sync(joints.positions()) == pytest.approx({"neck_pan": 0.4, "neck_tilt": 0.35})
    clock.advance(5.0)
    assert sync(joints.positions()) == pytest.approx({"neck_pan": 0.8, "neck_tilt": 0.5})


def test_hold_stops_the_joints_where_they_are() -> None:
    clock = FakeClock()
    joints = sim_joints(clock)
    sync(joints.move({"neck_pan": 0.8}, duration=2.0))
    clock.advance(1.0)
    sync(joints.hold())
    clock.advance(5.0)
    assert sync(joints.positions())["neck_pan"] == pytest.approx(0.4)


@pytest.mark.parametrize(
    ("targets", "duration", "error"),
    [
        ({"neck_pan": 0.5, "elbow": 1.0}, 0.0, KeyError),
        ({"neck_pan": 0.5, "neck_tilt": math.nan}, 0.0, ValueError),
        ({"neck_pan": 0.5}, math.nan, ValueError),
        ({"neck_pan": 0.5}, -1.0, ValueError),
    ],
)
def test_an_invalid_move_moves_nothing(
    targets: dict[str, float], duration: float, error: type[Exception]
) -> None:
    joints = sim_joints(FakeClock())
    with pytest.raises(error):
        sync(joints.move(targets, duration=duration))
    assert sync(joints.positions()) == {"neck_pan": 0.0, "neck_tilt": 0.2}


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param(
            [{"name": "a", "lower": 0, "upper": 1}, {"name": "a", "lower": 0, "upper": 1}],
            id="duplicate name",
        ),
        pytest.param([{"name": "a", "lower": 0, "upper": 1, "min": 0}], id="unknown key"),
        pytest.param([{"name": "a", "lower": 0, "upper": 1, "home": 2}], id="home off limits"),
    ],
)
def test_invalid_joint_lists_are_rejected(entries: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError):
        parse_joints(entries)


# ---- the emergency stop (docs/decisions/0036-the-emergency-stop.md) ----


def test_the_emergency_stop_starts_as_configured() -> None:
    assert sync(body(FakeClock()).emergency_stop()) is EmergencyStop.READY
    engaged = body(FakeClock(), engaged=True)
    assert sync(engaged.emergency_stop()) is EmergencyStop.ENGAGED
    with pytest.raises(EmergencyStopEngaged):
        sync(engaged.chassis.drive(0.2, 0.0, ttl=1.0))
    with pytest.raises(ValueError, match="engaged"):
        SimBody(max_linear=0.5, max_angular=2.0, max_ttl=1.0, joints=JOINTS, engaged="no")  # type: ignore[arg-type]


def test_the_emergency_stop_refuses_every_motion_command() -> None:
    clock = FakeClock()
    robot = body(clock)
    robot.press()
    assert sync(robot.emergency_stop()) is EmergencyStop.ENGAGED
    with pytest.raises(EmergencyStopEngaged):
        sync(robot.chassis.drive(0.2, 0.5, ttl=1.0))
    with pytest.raises(EmergencyStopEngaged):
        sync(robot.joints.move({"neck_pan": 0.8}, duration=0.0))
    clock.advance(5.0)
    assert sync(robot.chassis.odometry()) == Pose()
    assert sync(robot.joints.positions()) == {"neck_pan": 0.0, "neck_tilt": 0.2}


def test_pressing_the_emergency_stop_stops_what_moves() -> None:
    clock = FakeClock()
    robot = body(clock)
    sync(robot.chassis.drive(0.2, 0.0, ttl=5.0))
    sync(robot.joints.move({"neck_pan": 0.8}, duration=2.0))
    clock.advance(1.0)
    robot.press()
    clock.advance(10.0)
    assert sync(robot.chassis.odometry()).x == pytest.approx(0.2)
    assert sync(robot.joints.positions())["neck_pan"] == pytest.approx(0.4)


def test_after_a_release_the_body_moves_only_once_a_person_restarts_it() -> None:
    """The reset only permits a restart (ISO 13850:2015, 4.1.1.2; IEC 60204-1:2016,
    9.2.3.4): after the release, a command whose ttl or duration still runs stays
    stopped, and a new one is refused until the restart, which moves nothing itself."""
    clock = FakeClock()
    robot = body(clock)
    sync(robot.chassis.drive(0.2, 0.0, ttl=5.0))
    sync(robot.joints.move({"neck_pan": 0.8}, duration=2.0))
    clock.advance(1.0)
    robot.press()
    clock.advance(0.5)
    robot.release()
    assert sync(robot.emergency_stop()) is EmergencyStop.RELEASED
    with pytest.raises(RestartNeeded):
        sync(robot.chassis.drive(0.2, 0.0, ttl=1.0))
    with pytest.raises(RestartNeeded):
        sync(robot.joints.move({"neck_pan": 0.0}, duration=0.0))
    clock.advance(10.0)
    assert sync(robot.chassis.odometry()).x == pytest.approx(0.2)
    assert sync(robot.joints.positions())["neck_pan"] == pytest.approx(0.4)
    sync(robot.restart())
    assert sync(robot.emergency_stop()) is EmergencyStop.READY
    clock.advance(10.0)
    assert sync(robot.chassis.odometry()).x == pytest.approx(0.2)
    assert sync(robot.joints.positions())["neck_pan"] == pytest.approx(0.4)
    sync(robot.chassis.drive(0.2, 0.0, ttl=1.0))
    sync(robot.joints.move({"neck_pan": 0.0}, duration=0.0))
    clock.advance(10.0)
    assert sync(robot.chassis.odometry()).x == pytest.approx(0.4)
    assert sync(robot.joints.positions())["neck_pan"] == 0.0


def test_a_restart_before_the_release_counts_for_nothing() -> None:
    """As PLCopen's SF_EmergencyStop takes only a reset that follows the release."""
    robot = body(FakeClock())
    robot.press()
    with pytest.raises(EmergencyStopEngaged):
        sync(robot.restart())
    robot.release()
    assert sync(robot.emergency_stop()) is EmergencyStop.RELEASED
    with pytest.raises(RestartNeeded):
        sync(robot.chassis.drive(0.2, 0.0, ttl=1.0))


def test_a_restart_of_a_ready_body_changes_nothing() -> None:
    robot = body(FakeClock())
    sync(robot.restart())
    robot.release()  # a stop that is not engaged
    assert sync(robot.emergency_stop()) is EmergencyStop.READY
    sync(robot.chassis.drive(0.2, 0.0, ttl=1.0))


def test_stopping_and_reading_work_whatever_the_stop_s_state() -> None:
    robot = body(FakeClock(), engaged=True)
    for _ in range(2):  # engaged, then released
        sync(robot.chassis.stop())
        sync(robot.joints.hold())
        assert sync(robot.chassis.odometry()) == Pose()
        assert sync(robot.joints.positions()) == {"neck_pan": 0.0, "neck_tilt": 0.2}
        robot.release()


@pytest.mark.parametrize("engaged", [True, False], ids=["engaged", "released"])
@pytest.mark.parametrize(
    ("command", "error"),
    [
        (lambda robot: robot.chassis.drive(math.nan, 0.0, ttl=1.0), ValueError),
        (lambda robot: robot.chassis.drive(0.2, math.inf, ttl=1.0), ValueError),
        (lambda robot: robot.chassis.drive(0.2, 0.0, ttl=0.0), ValueError),
        (lambda robot: robot.joints.move({"elbow": 0.0}, duration=0.0), KeyError),
        (lambda robot: robot.joints.move({"neck_pan": 0.0}, duration=-1.0), ValueError),
        (lambda robot: robot.joints.move({"neck_pan": math.nan}, duration=0.0), ValueError),
    ],
    ids=["linear", "angular", "ttl", "joint", "duration", "target"],
)
def test_a_bad_command_is_refused_for_what_it_is_whatever_the_stop_s_state(
    command: Any, error: type[Exception], engaged: bool
) -> None:
    """A wrong command reported as refused for the stop would be sent again after the
    restart (docs/decisions/0036-the-emergency-stop.md, decision 3)."""
    robot = body(FakeClock(), engaged=True)
    if not engaged:
        robot.release()
    with pytest.raises(error):
        sync(command(robot))


def motion(robot: SimBody) -> MotionModule:
    return MotionModule(
        ModuleContext(
            name="motion",
            bus=Bus(QUEUE),
            ports={"body": robot, "range": SimRangeSensor(distance=2.0)},
            robot=RobotInfo(display_name="Robot", kind="robot", model="concept-v0"),
            log=logging.getLogger("test"),
        )
    )


def test_the_motion_module_stops_the_chassis_as_it_starts() -> None:
    clock = FakeClock()
    robot = body(clock)
    sync(robot.chassis.drive(0.2, 0.0, ttl=5.0))
    clock.advance(1.0)
    sync(motion(robot).start())
    clock.advance(10.0)
    assert sync(robot.chassis.odometry()).x == pytest.approx(0.2)


def test_the_motion_module_starts_and_stops_with_the_stop_engaged() -> None:
    """Stopping the body is never refused: the module's start and stop, and a crash's
    stop, work with the emergency stop engaged."""
    clock = FakeClock()
    robot = body(clock)
    sync(robot.chassis.drive(0.2, 0.0, ttl=5.0))
    sync(robot.joints.move({"neck_pan": 0.8}, duration=2.0))
    clock.advance(1.0)
    module = motion(robot)
    sync(module.stop())
    clock.advance(10.0)
    assert sync(robot.chassis.odometry()).x == pytest.approx(0.2)
    assert sync(robot.joints.positions())["neck_pan"] == pytest.approx(0.4)
    robot.press()
    sync(module.start())
    sync(module.stop())
