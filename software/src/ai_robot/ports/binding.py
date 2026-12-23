# SPDX-License-Identifier: MIT
"""Where the robot keeps its binding: the server it was registered with, and whether that
server accepts it (platform/protocols/setup/README.md, The registration)."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from ai_robot.ports.base import Port


@dataclass(frozen=True, slots=True)
class Binding:
    """The robot's binding: the ``ai-cloud`` it was registered with, if any, and
    whether that server has accepted it since. A robot that was never set up has
    neither.

    ``drop_in`` is its owner's Drop In setting, which goes with the registration:
    ``None`` while the robot holds only its default, off (platform/protocols/cloud/
    README.md, Drop In)."""

    server: str | None = None
    bound: bool = False
    drop_in: bool | None = None


class BindingStore(Port):
    """Keeps the binding across restarts, so that the robot knows that it is bound while
    it is offline. A factory reset erases it (PRIV-6)."""

    # Whether a binding saved is there at the robot's next start: one kept in memory only,
    # as the simulated store keeps it, says not (docs/decisions/0024).
    lasting: ClassVar[bool] = True

    @abstractmethod
    async def load(self) -> Binding:
        """The binding last saved; ``Binding()`` if none was, or if it cannot be read."""

    @abstractmethod
    async def save(self, binding: Binding) -> None:
        """Keep ``binding``, replacing the one saved before, whole or not at all."""
