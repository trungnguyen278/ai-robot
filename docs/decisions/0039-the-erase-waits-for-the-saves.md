# 0039 — The factory reset erases once the saves under way have landed

- **Status:** Proposed
- **Date:** 2026-12-26
- **Amends:** [ADR-0023](0023-factory-reset.md): once a reset began, no module begins a save of what it erases (decision 4, step 2), and the robot erases itself only once the last save of each has landed or failed; past `saves_timeout` it erases nothing, and stops with an error (decision 4, step 5).

## Context

- **A save could land after the erase** (the review of #109, finding 2). Four modules save what the reset erases: `cloud` the binding, `settings` the settings, `setup` its count of failed attempts and `updates` its record. Each writes in a thread, which nothing stops once it has begun. A write in its thread as the erase began could put its file back after it, in folders that it made again: something of the last owner, on a robot that starts as a new one (PRIV-6).
- **The first three skipped a save whose turn came after the reset began; `updates` skipped none.** A robot that leaves its home is no longer bound, so `updates` forgets its owner's choices and saves its record just as the erase begins. Of 400 resets of a robot whose owner had made such choices, 12 at a time on 4 processors, 18 left `update.json` behind, which says that the new robot need not wait for its cloud before it installs (measured 2026-12-26).
- **Where it matters.** The `files` adapter erases while the robot runs: on a development computer, or a Pi that runs the robot from its repository. On the image, systemd wipes the data partition in early boot, with nothing running (ADR-0023, decision 6).
- **How others end the writes first** (read 2026-12-26):
  - PostgreSQL's `DROP DATABASE` keeps new sessions out, then waits for the others to leave, "a maximum of 5 seconds", since "dropping the DB while active backends remain would be a Bad Thing" and "we mustn't wait indefinitely". Past that it fails, and drops nothing.
  - Linux, freezing a file system, blocks new writes first, then waits "for all writes to complete and then proceed to the next stage".
  - systemd's and Android's resets erase after a restart: "from a well-defined "clean" state", says systemd.
- **A process ends only once its threads have.** At its exit, Python joins the threads that `asyncio.to_thread` runs its calls in, with no time limit (CPython 3.11.18, 3.13.18 and 3.14.6, `concurrent.futures.thread._python_exit`). A robot that stops while a write is stuck cannot start again before that write has ended.
- **Modules will be processes** that share no memory ([ADR-0017](0017-ros-2.md), decision 7).

## Decision

1. **The modules that save say so, and say when they have ended,** on the bus. Each says as it starts that it saves what a reset erases (`SavesBegan`). Once a reset began, it begins no other save, and once its last has landed, or failed, it says so (`SavesEnded`). One class does this for all four, `Saves` (`core/saves.py`), which already saved in the order asked and held a stop until the last had landed.
2. **The reset erases only once each of them has ended.** It waits for the modules that run, and for no other: a profile may disable one.
3. **The wait is bounded** by `[modules.reset] saves_timeout`: 5 s, as long as a stop gives the same saves (`[app] shutdown_step_timeout`).
4. **Past it, the robot erases nothing.** It stops with an error that names the modules, and its record says that the reset goes on. Its process ends once the write has. The next start goes on with the reset before any module runs (ADR-0023, decision 5), and erases what that write left: a save made as a module starts, as `updates` makes, is waited for and erased. On the Pi, systemd starts the robot again (`tools/pi/kiosk/ai-robot.service`, `Restart=on-failure`).

## Alternatives considered

| Alternative | Why not |
|---|---|
| Past the bound, erase anyway | The save could still land after the erase: the fault that this decision ends. |
| Wait without a bound | A robot whose disk does not answer would say that it erases itself, for ever, with nothing in its log to say why. |
| The reset lists the modules that it waits for | It would wait in vain for one that a profile disables, and forget the next module that comes to save. |
| A gate in memory, which each store passes and the erase closes | The modules will share no memory (ADR-0017). Messages become topics as they are, though under ROS 2 `SavesBegan` needs "transient local" durability: each module says it as it starts, maybe before the reset listens. Without it, the reset asks each module. |
| The app erases, once it has stopped every module | A stop is bounded too, and goes on past its bound with the save still under way. The screen is a module: it could no longer say that the robot erases itself. |
| Past the bound, start again in the same process | The write would outlive the start, and land in the new robot's state. |
| No wait with the `systemd` adapter, which erases with nothing running | The reset would go differently on the robot and in its tests. The wait takes no time unless a write is stuck, and the reset then goes on at the next start. |

## Consequences

- Positive:
  - Nothing that a module saves comes back: of 400 resets like those measured, none left a file.
  - `updates` also lands its last change before a stop ends, as the other three did.
  - A module that comes to save something uses `Saves`. One that never said that it saves cannot: its first save fails, in its tests.
- Negative / accepted trade-offs:
  - A disk that takes more than 5 s to land a write makes the reset take one more start.
  - If a write never ends, neither does the robot's process: its owner cuts the power, and the reset goes on at the next start.
- It covers what the modules save. The identity's key file is made only by a robot that has none, so one made during an erase holds nothing of the last owner. The Wi-Fi profiles are NetworkManager's, and the reset has them deleted (ADR-0023, decision 6).

## References

- PostgreSQL 18.0: [`CountOtherDBBackends`](https://github.com/postgres/postgres/blob/REL_18_0/src/backend/storage/ipc/procarray.c) and [`dropdb`](https://github.com/postgres/postgres/blob/REL_18_0/src/backend/commands/dbcommands.c) (read 2026-12-26).
- Linux 6.18: [`freeze_super`](https://github.com/torvalds/linux/blob/v6.18/fs/super.c) (read 2026-12-26).
- systemd v259: [Factory Reset](https://github.com/systemd/systemd/blob/v259/docs/FACTORY_RESET.md) (read 2026-12-26).
- Android 16: [`RecoverySystem.rebootWipeUserData`](https://android.googlesource.com/platform/frameworks/base/+/refs/tags/android-16.0.0_r1/core/java/android/os/RecoverySystem.java), which "Reboots the device and wipes the user data and cache partitions" (read 2026-12-26).
- ROS 2: [About Quality of Service settings](https://github.com/ros2/ros2_documentation/blob/rolling/source/ROS-Framework/interfaces/topics/About-Quality-of-Service-Settings.rst): with "transient local" durability "the publisher becomes responsible for persisting samples for 'late-joining' subscriptions"; topics are "volatile" by default, and both sides must agree on "transient local" (read 2026-12-29).
- CPython: [`concurrent/futures/thread.py`](https://github.com/python/cpython/blob/v3.13.18/Lib/concurrent/futures/thread.py), `_python_exit`.
