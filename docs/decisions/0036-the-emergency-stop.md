# 0036 — The emergency stop: a state of the body port, which refuses motion until a person restarts the body

- **Status:** Accepted, 2026-12-25, delegated: the coordinator's brief of 2026-12-25 (the safety audit of 2026-12-25, findings F1 and F2) asks that the emergency stop be a state the body port reports, that the port refuse motion while it is engaged, and that releasing it restart nothing; the review of the pull request (#95) asks for a restart that only a person's act makes. The brief leaves the design below to the developer.
- **Date:** 2026-12-25

## Context

- **The robot's rule** (CONTRIBUTING.md, design rule 4): "The emergency stop must cut motors and servos. The body controller must bring the robot to a safe state when the Pi's heartbeat is lost." The stop is an HY57B that cuts the motors and servos, not the Pi ([hardware/README.md](../../hardware/README.md), open issue 5).
- **What the software had:** three ports, `drive`, `joints` and `safety`, each with its own adapter. Nothing read `safety`. The simulated stop was a flag that halted neither the chassis nor the joints, and simulated joints went on to their targets after a stop (audit F1, F2).
- **ISO 13850:2015**, 4.1.1.2 (the official preview, page 3): once the emergency stop function is active, "it shall be maintained until it is manually reset; it shall not be possible for any start command to be effective on those operations stopped by the initiation of the emergency stop function … The reset shall not initiate machine start up." 4.1.1.3: it is a complementary measure, not a substitute for safeguarding. 4.1.1.5: hazardous motion stops in a manner chosen by stop category (4.1.3).
- **IEC 60204-1:2016**, 9.2.3.4, as ABB's AC500-S help quotes it: "The reset of the command shall not restart the machinery but only permit restarting."
- **Stop categories** (EN 60204-1, as Schneider Electric's FAQ FA122781 explains them): category 0 stops "by immediate cutting off of power to the actuators"; category 1 is a controlled stop with power kept until the machine has stopped, then cut; category 2 keeps the power. That an emergency stop must be category 0 or 1 is IEC 60204-1's rule by secondary sources only: its text was not read.
- **PLCopen's SF_EmergencyStop**, the safety function block, as ABB's AC500-S help describes it: once the stop's input returns, the block waits for a rising edge of `Reset` ("Wait for rising trigger of Reset"), unless `S_AutoReset` is set, before it enables its output again. It "detects a static TRUE signal at Reset input" as an error, so a reset held through the release does not count.
- **ros2_control** (Jazzy, controller_manager's user documentation): a hardware component that deactivates itself deactivates every controller using its interfaces (`deactivate_controllers_on_hardware_self_deactivate`, true by default, "not recommended to set this parameter to false for safety reasons"), and an error from its `read` or `write` stops them. The page names no reactivation of its own: controllers start again through a `switch_controllers` request. The robot's body is one such component (docs/architecture.md: "one hardware interface for the body").
- **Boston Dynamics' Spot** (its SDK's E-Stop service and Robot services pages): `CUT` cuts actuator power at once, and `SETTLE_THEN_CUT` first makes the robot sit. Lifting the stop (`NONE`) allows the actuators to power on, but "does NOT turn the actuators on": a client turns them on with a separate `PowerCommandRequest`, `REQUEST_ON`.

## Decision

1. **One port, `body`, holds the chassis, the joints and their emergency stop.** One controller drives them and one stop cuts them, as one ros2_control hardware component holds the joints its controllers drive. It replaces the `drive`, `joints` and `safety` ports. The distance sensor, the battery and the lights stay ports of their own: the stop does not cut them, and the system module owns the battery and the lights.
2. **The port reports the stop:** `emergency_stop()` is `engaged` from the press until the release, `released` from the release until a restart, and `ready` otherwise. A body whose stop is not engaged as it starts is ready.
3. **From the press until a restart, the port refuses every command that would move the body,** `drive` and `move`: with `EmergencyStopEngaged` while the stop is engaged, then with `RestartNeeded` once it is released, both a `MotionRefused`, and nothing moves. A command that is wrong in itself is refused for that first, as it would be with the body ready. Commands that stop (`stop`, `hold`) and readings (`odometry`, `positions`) work whatever the stop's state.
4. **Pressing the stop ends what moves:** the chassis no longer drives and the joints no longer go to their targets. The hardware cuts the power. The body controller drops the commands it holds, and refuses every motion command from the press until the restart, whatever the Pi believes: a command that left the Pi before it heard of the press finds nothing to keep, and the power's return finds no command.
5. **The release only permits a restart, and the restart only permits motion.** `restart()` is a call of its own, never part of a motion command, and moves nothing: the body moves again on the next command after it. It counts only after the release: while the stop is engaged it is refused, and it does not carry over, as SF_EmergencyStop takes only a rising edge of `Reset` after the release. Spot likewise moves again only after a `REQUEST_ON` of its own once its stop is lifted, and ros2_control's controllers after a `switch_controllers` request.
6. **A restart is a person's deliberate act:** no loop, retry, timer or release makes it. Where a person asks for it comes with the motion work, a choice people notice and the owner's: the robot's screen, the app and the voice are its candidate callers. No module calls it, and no module commands motion, today.
7. **The simulated body honours all of it:** its stop starts as `[ports.body.sim] engaged` says, and tests and tools press and release it. Pressing it stops the chassis and the joints where they are, as a category 0 cut does.
8. **The heartbeat stays with the body link:** the body's controller goes to its safe state when the Pi's heartbeats stop (protocol/body), on the body's side of the link, where the Pi cannot be needed.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keeping `safety` a port of its own, read by the motion module before each command | A command could pass between the read and the stop; the adapter that moves the body is the one that knows the stop at the moment it moves. Two adapters cannot share the simulated stop either. |
| Accepting the next command after the release (this ADR's first version) | A loop that sends a command each camera frame, or retries a refused one, would start the body as the stop is released: the reset would start the machine (ISO 13850, 4.1.1.2), and the release would do what Spot's `REQUEST_ON` and SF_EmergencyStop's `Reset` keep apart. |
| Resuming the last command on release | The same, without even a new command. |
| The latch in the motion module only | The body controller must hold it itself (decision 4), and a module's gate leaves out any other caller of the port; the port refuses as it refuses while the stop is engaged. |
| A restart that counts while the stop is engaged | A restart asked for, or held, through the release would let the release start the body; SF_EmergencyStop treats a reset held through it as an error. |
| Refusing `stop` and `hold` while the stop forbids motion | A stop is never a hazard, and a caller that stops on its way out must not fail because of the stop. |
| Checking the stop before the command's own arguments | A wrong command would be reported as refused for the stop, and a caller would send it again after the restart. |

## Consequences

- Positive:
  - nothing can move the body from the press of the stop until a person restarts it, whatever module asks; neither the release nor a loop starts it;
  - the simulator shows the stop and the restart, so the motion work to come is tested against them.
- Negative / accepted trade-offs:
  - after each emergency stop, a person restarts the body before it moves;
  - a category 0 cut leaves the servos without power: the neck and the arms may sag under their weight. Whether the body needs a category 1 stop is for the body's risk assessment, with its hardware.
- Follow-up:
  - the body link's adapter, and the body controller that ADR-0004 has yet to choose (protocol/body): report the stop the hardware reads, drop the commands as it engages, refuse motion until the restart, and carry the restart;
  - the restart's callers, the screen, the app or the voice, and the stop's state shown to people, with the motion work;
  - whether the body waits for a person after a loss of power (ISO 12100:2010, 6.2.11.4, which ABB's help lists; its text was not read), with the motion work.

## References

Retrieved 2026-12-25:

- ISO 13850:2015, *Safety of machinery — Emergency stop function — Principles for design*, [the official preview](https://cdn.standards.iteh.ai/samples/59970/06ad76004ab746ff90b82cf44a8b0752/ISO-13850-2015.pdf), 4.1.1.2, 4.1.1.3, 4.1.1.5.
- IEC 60204-1:2016, 9.2.3.4, and PLCopen's SF_EmergencyStop, in [ABB's AC500-S help, SF_EmergencyStop](https://help.plc.abb.com/sf_emergencystop.html).
- Schneider Electric, [FAQ FA122781](https://www.se.com/us/en/faqs/FA122781): the stop categories of EN 60204-1.
- ros2_control Jazzy, [controller_manager's user documentation](https://control.ros.org/jazzy/doc/ros2_control/controller_manager/doc/userdoc.html).
- Boston Dynamics, Spot SDK: [E-Stop](https://dev.bostondynamics.com/docs/concepts/estop_service) and [Robot services](https://dev.bostondynamics.com/docs/concepts/robot_services) (power).
