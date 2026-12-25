# SPDX-License-Identifier: MIT
"""The application: builds the robot from the configuration and runs it."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Coroutine, Iterable, Mapping
from typing import Any

from ai_robot.adapters import create_adapter
from ai_robot.core.bus import Bus, Subscription
from ai_robot.core.config import ConfigError, get_table
from ai_robot.core.factory import create, import_object
from ai_robot.core.module import Module, ModuleContext, RobotInfo
from ai_robot.messages import PortOpened, RestartRequested
from ai_robot.modules import MODULES
from ai_robot.ports import Port

log = logging.getLogger(__name__)

# The forms the protocols give a device's kind and model: $defs/code and $defs/name in the
# schemas of ai-platform's protocols/cloud and protocols/setup.
DEVICE_KIND = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
DEVICE_MODEL = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class ModuleError(Exception):
    """A module failed, so the robot was stopped."""


class App:
    """The robot: the enabled modules, the adapters of the ports they own, and the bus.

    An App runs once; create a new one to run the robot again. A module may ask for that
    (``RestartRequested``): the App then stops as if stopped, with ``restart`` set.
    """

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config
        self.bus: Bus  # once built, with the configured queue
        self.robot = RobotInfo(display_name="", kind="", model="")
        self.shutdown_timeout = 0.0  # seconds for each step of the shutdown, once built
        # Seconds before an optional port that did not open is tried again: the first wait,
        # which doubles after each failure, and the longest, once built.
        self.reopen_first = self.reopen_max = 0.0
        self.adapters: dict[str, Port] = {}
        self.modules: list[Module] = []
        # The optional ports that have not opened: their modules run without them.
        self.unopened: set[str] = set()
        self._optional: set[str] = set()  # the ports whose modules run without them
        self.restart = False  # a module asked to start the robot again
        self._built = False
        self._ran = False

    def build(self) -> None:
        """Create the enabled modules and the adapters of the ports they own.

        Any mistake in the configuration raises ``ConfigError`` here, before any
        hardware is touched.
        """
        if self._built:
            return
        robot_table = get_table(self.config, "robot")
        app_table = get_table(self.config, "app")
        modules_table = get_table(self.config, "modules")
        ports_table = get_table(self.config, "ports")
        name = robot_table.get("display_name")
        if not isinstance(name, str) or not name:
            raise ConfigError("robot.display_name must be the name shown to people")
        kind, model = robot_table.get("kind"), robot_table.get("model")
        if not isinstance(kind, str) or not DEVICE_KIND.match(kind):
            raise ConfigError(f"robot.kind must be a kind of device, such as robot, got {kind!r}")
        if not isinstance(model, str) or not DEVICE_MODEL.match(model):
            raise ConfigError(f"robot.model must be its model's name, got {model!r}")
        robot = RobotInfo(display_name=name, kind=kind, model=model)
        queue = app_table.get("bus_queue")
        if isinstance(queue, bool) or not isinstance(queue, int) or queue < 1:
            raise ConfigError(f"app.bus_queue must be a whole number from 1, got {queue!r}")
        self.bus = Bus(queue)
        timeout = _seconds(app_table, "shutdown_step_timeout")
        reopen_first = _seconds(app_table, "reopen_first")
        reopen_max = _seconds(app_table, "reopen_max")
        if reopen_max < reopen_first:
            raise ConfigError("app.reopen_max must be at least app.reopen_first")

        enabled = _module_names(modules_table, "enabled")
        # What a profile, or one machine, leaves out, without repeating the whole list.
        disabled = _module_names(modules_table, "disabled")
        classes: dict[str, type[Module]] = {}
        owners: dict[str, str] = {}
        for name in enabled:
            if name in disabled:
                continue
            classes[name] = cls = import_object(MODULES[name])
            stray = [port for port in cls.optional if port not in cls.owns]
            if stray:
                raise TypeError(f"module {name!r} names ports it does not own optional: {stray}")
            for port in cls.owns:
                if port in owners:
                    raise ConfigError(
                        f"port {port!r} is claimed by both {owners[port]!r} and {name!r}"
                    )
                owners[port] = name

        for name, cls in classes.items():
            missing = [needed for needed in cls.needs if needed not in classes]
            if missing:
                raise ConfigError(
                    f"modules.enabled: {name!r} needs {', '.join(map(repr, missing))}"
                )

        adapters: dict[str, Port] = {}
        for port, owner in owners.items():
            if port not in ports_table:
                raise ConfigError(f"[ports.{port}] is missing; module {owner!r} needs it")
            adapters[port] = create_adapter(port, get_table(ports_table, port, f"ports.{port}"))

        modules: list[Module] = []
        for name, cls in classes.items():
            ctx = ModuleContext(
                name=name,
                bus=self.bus,
                ports={port: adapters[port] for port in cls.owns},
                robot=robot,
                log=logging.getLogger(f"ai_robot.modules.{name}"),
                unopened=self.unopened,
            )
            settings = get_table(modules_table, name, f"modules.{name}")
            modules.append(create(cls, f"modules.{name}", ctx, **settings))

        self.robot, self.adapters, self.modules = robot, adapters, modules
        self._optional = {port for cls in classes.values() for port in cls.optional}
        self.shutdown_timeout = timeout
        self.reopen_first, self.reopen_max = reopen_first, reopen_max
        self._built = True

    async def run(self, stop: asyncio.Event) -> None:
        """Run the robot until ``stop`` is set, or a module asks for a restart.

        Setting ``stop`` also interrupts the startup (opening the adapters, starting the
        modules). If a module fails, or an adapter that its module cannot run without
        (``Module.optional``), the robot is stopped the same way and the error is raised
        (``ModuleError`` for a module). Whatever happens, every started module is stopped
        and every opened adapter closed, in reverse order, each step within
        ``shutdown_step_timeout`` seconds (``[app]`` in the configuration).
        """
        if self._ran:
            raise RuntimeError("an App runs only once; create a new one")
        self._ran = True
        self.build()
        opened: list[Port] = []
        started: list[Module] = []
        timeout = self.shutdown_timeout
        halt = asyncio.Event()  # stopped, or asked to restart
        restarts = self.bus.subscribe(RestartRequested)
        watchers = [
            asyncio.create_task(self._until(stop, halt), name="stop"),
            asyncio.create_task(self._restart_on(restarts, halt), name="restart"),
        ]
        try:
            startup = asyncio.create_task(self._start(opened, started), name="startup")
            if not await _until_stopped([startup], halt, timeout):
                return
            log.info("running: %s", ", ".join(module.name for module in self.modules))
            tasks = [
                asyncio.create_task(_run_module(module), name=f"module {module.name}")
                for module in self.modules
            ]
            tasks += [
                asyncio.create_task(self._reopen(port, opened), name=f"opening port {port}")
                for port in sorted(self.unopened)
            ]
            if await _until_stopped(tasks, halt, timeout):
                await halt.wait()  # every module has returned: wait until stopped
        finally:
            await _cancel(watchers, timeout)
            restarts.close()
            for module in reversed(started):
                await _cleanup(module.stop(), f"stopping module {module.name!r}", timeout)
            for adapter in reversed(opened):
                await _cleanup(adapter.close(), f"closing {type(adapter).__name__}", timeout)
            log.info("stopped")

    @staticmethod
    async def _until(stop: asyncio.Event, halt: asyncio.Event) -> None:
        await stop.wait()
        halt.set()

    async def _restart_on(
        self, restarts: Subscription[RestartRequested], halt: asyncio.Event
    ) -> None:
        await restarts.get()
        log.info("restarting, as asked")
        self.restart = True
        halt.set()

    async def _start(self, opened: list[Port], started: list[Module]) -> None:
        """Open every adapter, then start every module, recording each success. A port
        that does not open stops the robot, unless its module runs without it: then the
        robot starts all the same (docs/decisions/0026-a-reset-clears-the-tpm.md,
        decision 7), its adapter, which holds nothing, is not closed, and ``run`` tries it
        again."""
        for port, adapter in self.adapters.items():
            try:
                await adapter.open()
            except Exception as error:
                if port not in self._optional:
                    raise
                log.error("port %r did not open; its module runs without it: %s", port, error)
                self.unopened.add(port)
                continue
            opened.append(adapter)
        for module in self.modules:
            try:
                await module.start()
            except Exception as error:
                raise ModuleError(f"module {module.name!r} failed to start") from error
            started.append(module)

    async def _reopen(self, port: str, opened: list[Port]) -> None:
        """Try the optional port ``port``, which did not open, until it opens, ever less
        often, then tell its module. A failure is logged when it says something new."""
        adapter, wait, logged = self.adapters[port], self.reopen_first, ""
        while port in self.unopened:
            await asyncio.sleep(wait)
            wait = min(2 * wait, self.reopen_max)
            try:
                await adapter.open()
            except Exception as error:
                if str(error) != logged:
                    logged = str(error)
                    log.warning("port %r still does not open: %s", port, error)
                continue
            opened.append(adapter)
            self.unopened.discard(port)
            log.info("port %r has opened", port)
            self.bus.publish(PortOpened(port))


async def _run_module(module: Module) -> None:
    try:
        await module.run()
    except Exception as error:
        raise ModuleError(f"module {module.name!r} failed") from error
    log.info("module %r has nothing more to do", module.name)


async def _until_stopped(
    tasks: list[asyncio.Task[None]], stop: asyncio.Event, timeout: float
) -> bool:
    """Wait until every task has finished (return True) or ``stop`` is set (False).

    If a task fails, its error is raised. On the way out, the tasks still running are
    cancelled, and given ``timeout`` seconds to finish.
    """
    stopping = asyncio.create_task(stop.wait(), name="stop")
    pending = set(tasks)
    try:
        while pending and not stopping.done():
            done, pending = await asyncio.wait(
                {stopping, *pending}, return_when=asyncio.FIRST_COMPLETED
            )
            pending.discard(stopping)
            errors: list[tuple[str, BaseException]] = []
            for task in done - {stopping}:
                if not task.cancelled() and (error := task.exception()) is not None:
                    errors.append((task.get_name(), error))
            for name, error in errors[1:]:
                log.error("%s also failed", name, exc_info=error)
            if errors:
                raise errors[0][1]
        return not stop.is_set()
    finally:
        await _cancel([stopping, *pending], timeout)


async def _cancel(tasks: Iterable[asyncio.Task[Any]], timeout: float) -> None:
    """Cancel ``tasks`` and wait up to ``timeout`` seconds for them to finish.

    Errors raised while they finish are logged. A task that ignores its cancellation is
    logged and left behind, so that the shutdown can go on.
    """
    running = [task for task in tasks if not task.done()]
    if not running:
        return
    for task in running:
        task.cancel()
    done, pending = await asyncio.wait(running, timeout=timeout)
    for task in done:
        if not task.cancelled() and task.exception() is not None:
            log.error("%s failed while stopping", task.get_name(), exc_info=task.exception())
    for task in pending:
        log.error("%s did not stop within %s s; leaving it behind", task.get_name(), timeout)


async def _cleanup(step: Coroutine[Any, Any, None], what: str, timeout: float) -> None:
    """Run one shutdown step for up to ``timeout`` seconds, logging its failure instead
    of raising it, so that the remaining steps still run."""
    task = asyncio.create_task(step, name=what)
    await asyncio.wait([task], timeout=timeout)
    if not task.done():
        task.cancel()
        task.add_done_callback(_consume)
        log.error("%s took more than %s s; moving on", what, timeout)
    elif not task.cancelled() and task.exception() is not None:
        log.error("error while %s", what, exc_info=task.exception())


def _seconds(app_table: Mapping[str, Any], key: str) -> float:
    """The time at ``app.<key>``."""
    value = app_table.get(key)
    if not (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    ):
        raise ConfigError(f"app.{key} must be a positive number of seconds, got {value!r}")
    return float(value)


def _module_names(modules_table: Mapping[str, Any], key: str) -> list[str]:
    """The list of modules at ``modules.<key>``, each known and listed once."""
    names = modules_table.get(key, [])
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ConfigError(f"modules.{key} must be a list of module names")
    for index, name in enumerate(names):
        if name not in MODULES:
            known = ", ".join(sorted(MODULES))
            raise ConfigError(f"modules.{key}: unknown module {name!r} (known: {known})")
        if name in names[:index]:
            raise ConfigError(f"modules.{key}: {name!r} is listed twice")
    return names


def _consume(task: asyncio.Task[Any]) -> None:
    """Retrieve the outcome of a task nobody waits for, so asyncio does not warn about it."""
    if not task.cancelled():
        task.exception()
