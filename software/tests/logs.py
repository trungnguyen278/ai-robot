# SPDX-License-Identifier: MIT
"""What a test logged, for a fixture that checks it once the test has ended."""

from __future__ import annotations

import pytest


def of_the_test(caplog: pytest.LogCaptureFixture, logger: str = "") -> list[str]:
    """The lines logged while the test itself ran, by the loggers whose names begin with
    ``logger``. ``caplog.messages`` has none of them after a fixture's ``yield``: pytest
    empties it before each phase of a test (``LoggingPlugin._runtest_for``, pytest 9.2.0).

    Without ``logger``, asyncio's may be among them, which tells of an error that no one
    heard only once Python collects it: during a later test, perhaps."""
    records = caplog.get_records("call")
    return [record.getMessage() for record in records if record.name.startswith(logger)]
