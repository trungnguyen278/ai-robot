"""Mutants of the fix of #121's review, for a temporary branch's CI only."""

from __future__ import annotations

import subprocess
import sys
import time

import mut_ci
from mut_ci import ENV, ROOM, TALKS, VOICE

NEW = [
    "tests/test_conversation_room.py",
    "tests/test_websocket_conversations.py",
    "tests/test_voice.py",
    "-k",
    "ends_its_run or publication_that_fails or closes_as_the_robot_leaves or link_that_stops"
    " or whose_room_closed_is_taken or while_the_connection_is_down or after_a_stopped_answer",
]

LEAVE_TIMER = (
    "        if conversation.timer is not None:\n            conversation.timer.cancel()\n"
    "        if conversation.room is not None:\n            await conversation.room.leave()\n",
    "        if conversation.room is not None:\n            await conversation.room.leave()\n",
)
END_TIMER = (
    "        self.current = None\n        if conversation.timer is not None:\n"
    "            conversation.timer.cancel()\n",
    "        self.current = None\n",
)
WAIT = "            await asyncio.wait({task})  # the caller's own cancellation goes through\n"

FIXES = [
    ("X01 waits for the publication alone", ROOM, [("await asyncio.wait({publishing, self._ended}, return_when=asyncio.FIRST_COMPLETED)", "await asyncio.wait({publishing})")]),
    ("X02 the failure comes first", ROOM, [("            if self._ended.done():\n                return False\n            publishing.result()  # raises why it failed\n", "            if publishing.done():\n                publishing.result()\n            if self._ended.done():\n                return False\n")]),
    ("X03 a failure is not seen", ROOM, [("            publishing.result()  # raises why it failed\n", "")]),
    ("X04 the publication goes on", ROOM, [("            publishing.cancel()\n", "")]),
    ("X05 an end is not seen", ROOM, [("            if self._ended.done():\n                return False\n            publishing.result()", "            if self._ended.done():\n                return True\n            publishing.result()")]),
    ("X06 main's wait in _leave", TALKS, [(WAIT, "            try:\n                await task\n            except asyncio.CancelledError:\n                pass\n")]),
    ("X07 no wait in _leave", TALKS, [(WAIT, "            pass\n")]),
    ("X08 still muted", VOICE, [("        self._voice_run = 0\n        self._muted = False\n", "        self._voice_run = 0\n")]),
    ("X09 no timer cancelled", TALKS, [LEAVE_TIMER, END_TIMER]),
    ("X10 a stop leaves the timer", TALKS, [LEAVE_TIMER]),
    ("X11 no end while down", TALKS, [('        if self.current is conversation:\n            log.warning("no end came', '        if self.current is conversation and not self._down:\n            log.warning("no end came')]),
    ("X12 tells the cloud while down", TALKS, [("        if self._down and session.protocol", "        if False and session.protocol")]),
]


def run(selection: list[str], timeout: float = 400) -> tuple[bool, list[str], str]:
    command = [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *selection]
    try:
        done = subprocess.run(command, env=ENV, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, ["hung"], "hung"
    lines = done.stdout.splitlines()
    failed = [line.split("::")[-1][:150] for line in lines if line.startswith(("FAILED", "ERROR"))]
    return done.returncode == 0, failed, lines[-1] if lines else ""


def fixes() -> int:
    for name, path, edits in FIXES:
        text = path.read_bytes().decode()
        for old, _ in edits:
            if text.count(old) != 1:
                print("ANCHOR", name, text.count(old), flush=True)
                return 2
    passed, failed, last = run([*NEW, "-v"])
    print("baseline", passed, failed, last, flush=True)
    if not passed:
        return 3
    alive = []
    for name, path, edits in FIXES:
        original = path.read_bytes()
        began = time.monotonic()
        try:
            text = original.decode()
            for old, new in edits:
                text = text.replace(old, new)
            path.write_bytes(text.encode())
            passed, failed, last = run(NEW)
        finally:
            path.write_bytes(original)
        if passed:
            alive.append(name)
        print(f"{'ALIVE ' if passed else 'killed'} {name} ({time.monotonic() - began:.0f} s): {last}", flush=True)
        for each in failed:
            print("       ", each, flush=True)
    print(f"{len(FIXES) - len(alive)} of {len(FIXES)} killed; alive: {alive}", flush=True)
    return 0


def steady() -> int:
    """The tests against the real server, many times, three runs at once."""
    command = [
        sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--durations=2",
        "tests/test_conversation_room.py", "-k", "answers_a_publication or closes_is_not_lost",
    ]
    bad, slowest = 0, []
    for _ in range(20):
        three = [subprocess.Popen(command, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(3)]
        for each in three:
            said, _ = each.communicate(timeout=300)
            slowest += [line for line in said.splitlines() if " call " in line and "answers_a_publication" in line]
            if each.returncode:
                bad += 1
                print(said[-3000:], flush=True)
    print(f"steady: {bad} of 60 runs failed", *sorted(slowest)[-4:], sep="\n", flush=True)
    return bad


if __name__ == "__main__":
    shard = sys.argv[1]
    if shard == "X":
        sys.exit(fixes())
    if shard == "S":
        sys.exit(steady())
    sys.exit(mut_ci.main())
