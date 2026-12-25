# SPDX-License-Identifier: MIT
"""Where the robot keeps its binding: the server it was registered with, and whether that
server accepts it (platform/protocols/setup/README.md, The registration), or its home holds
it (platform/protocols/cloud/README.md, Held for its home)."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar

from ai_robot.ports.base import Port


@dataclass(frozen=True, slots=True)
class Binding:
    """The robot's binding: the ``ai-cloud`` it was registered with, if any, and
    whether that server has accepted it since. A robot that was never set up has
    neither.

    ``drop_in`` is its owner's Drop In setting, which goes with the registration:
    ``None`` while the robot holds only its default, off (platform/protocols/cloud/
    README.md, Drop In).

    ``registration`` is the ``jti`` of the registration that the robot signed last, which
    its assertions name from the cloud link 3.17, so that its home knows the set-up that
    bound it (platform/protocols/cloud/README.md, Held for its home): ``None`` if it keeps
    none. A held robot's way back rests on it, so it is never logged (SEC-5), nor shown in
    the binding's ``repr``.

    ``held``: the server last said that the robot's home holds it, so it is not bound. Kept
    as ``bound`` is, so that a robot held knows it from its start, offline too, and does
    not open set-up by itself; it asks the server again at once all the same
    (docs/decisions/0038-a-held-robot-keeps-its-hold.md)."""

    server: str | None = None
    bound: bool = False
    drop_in: bool | None = None
    registration: str | None = field(default=None, repr=False)
    held: bool = False


class BindingStore(Port):
    """Keeps the binding across restarts, so that the robot knows that it is bound, or
    held, while it is offline. A factory reset erases it (PRIV-6)."""

    # Whether a binding saved is there at the robot's next start: one kept in memory only,
    # as the simulated store keeps it, says not (docs/decisions/0024).
    lasting: ClassVar[bool] = True

    @abstractmethod
    async def load(self) -> Binding:
        """The binding last saved; ``Binding()`` if none was, or if it cannot be read."""

    @abstractmethod
    async def save(self, binding: Binding) -> None:
        """Keep ``binding``, replacing the one saved before, whole or not at all."""
