# SPDX-License-Identifier: MIT
"""The robot's binding in a JSON file."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from ai_robot.adapters.files import json_file
from ai_robot.ports.binding import Binding, BindingStore

log = logging.getLogger(__name__)


class FileBindingStore(BindingStore):
    """Keeps the binding in the JSON file at ``path`` (``~`` is the user's home).

    A file that cannot be read counts as no binding, and is logged: the robot then
    offers set-up, and setting it up again tells it its server once more.
    """

    def __init__(self, *, path: str) -> None:
        if not path:
            raise ValueError("path must not be empty")
        self.path = Path(path).expanduser()

    async def load(self) -> Binding:
        return await asyncio.to_thread(self._load)

    async def save(self, binding: Binding) -> None:
        value: dict[str, object] = {"server": binding.server, "bound": binding.bound}
        if binding.drop_in is not None:  # unset: the file stays as before Drop In
            value["drop_in"] = binding.drop_in
        if binding.registration is not None:  # none kept: as before the cloud link 3.17
            value["registration"] = binding.registration
        if binding.held:  # not held: the file stays as before docs/decisions/0038
            value["held"] = True
        await asyncio.to_thread(json_file.write, self.path, value)

    def _load(self) -> Binding:
        try:
            data = json_file.read(self.path)
        except (OSError, ValueError) as error:
            log.error("cannot read the robot's binding in %s: %s", self.path, error)
            return Binding()
        if data is None:
            return Binding()
        server = data.get("server") if isinstance(data, dict) else None
        bound = data.get("bound") if isinstance(data, dict) else None
        if not (server is None or isinstance(server, str)) or not isinstance(bound, bool):
            log.error("the robot's binding in %s is not one", self.path)
            return Binding()
        drop_in = data.get("drop_in")  # none in a file of before Drop In: the default
        if not (drop_in is None or isinstance(drop_in, bool)):
            log.error(
                "the Drop In setting in %s is not one: the robot holds its default", self.path
            )
            drop_in = None
        registration = data.get("registration")  # none in a file of before 3.17
        if not (registration is None or (isinstance(registration, str) and registration)):
            # Named nowhere, the value least of all (SEC-5): the robot then names none, and
            # its home holds it if it named one before, until a person of the home acts.
            log.error("the registration in %s is not one: the robot names none", self.path)
            registration = None
        held = data.get("held", False)  # none in a file of before: not held
        if not isinstance(held, bool):
            # Not held then: set-up opens by itself, and closes once the server says that
            # the robot's home holds it (docs/decisions/0038, decision 2).
            log.error("whether the robot's home holds it, in %s, is not said: it is not", self.path)
            held = False
        return Binding(server, bound, drop_in, registration, held)
