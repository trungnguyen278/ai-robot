"""Mutants of the cloud link 3.19, for a temporary branch's CI only."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

SRC = Path("src/ai_robot")
VOICE = SRC / "modules/voice.py"
TALKS = SRC / "adapters/websocket/conversations.py"
ROOM = SRC / "adapters/websocket/room.py"
CLOUD = SRC / "adapters/websocket/cloud.py"

T_VOICE = ["tests/test_voice.py", "tests/test_conversation_examples.py"]
T_TALKS = [
    "tests/test_websocket_conversations.py",
    "tests/test_websocket_drop_in.py",
    "tests/test_conversation_examples.py",
]
T_ROOM = ["tests/test_conversation_room.py", "tests/test_conversation_examples.py"]
T_CLOUD = [
    "tests/test_websocket_cloud.py",
    "tests/test_websocket_leave.py",
    "tests/test_websocket_conversations.py",
    "-k",
    "failures or leave or end_timeout or refus",
]

MUTANTS = [
    ("V01 streams on", VOICE, "if self.listening and (self.announced", "if self.listen and (self.announced", T_VOICE),
    ("V02 barge-in once closed", VOICE, "if self.listening and self.echo_cancelled and self.response", "if self.listen and self.echo_cancelled and self.response", T_VOICE),
    ("V03 limits in a turn", VOICE, "            self._turn_heard += size  # silence once the cloud drops the turn\n        else:\n", "            self._turn_heard += size\n        if not speaking:\n", T_VOICE),
    ("V04 turn not timed", VOICE, "self._turn_heard += size  #", "pass  #", T_VOICE),
    ("V05 voice once closed", VOICE, "if not (self.listening and voiced):", "if not (self.listen and voiced):", T_VOICE),
    ("V06 nothing_heard not once closed", VOICE, "if self.listen and not self._spoken", "if self.listening and not self._spoken", T_VOICE),
    ("V07 nothing_heard always", VOICE, "if self.listen and not self._spoken and", "if self.listen and", T_VOICE),
    ("V08 answer keeps the turn's time", VOICE, "        self._turn_heard = 0  # answer's end (What counts as silence)\n", "", T_VOICE),
    ("V09 answer keeps the silence", VOICE, "        self._quiet = 0  # the silence, and", "        # the silence, and", T_VOICE),
    ("V10 limits over an answer", VOICE, "        elif speaking:\n            if self.listening and self.echo", "        elif speaking and self.listening:\n            if self.listening and self.echo", T_VOICE),
    ("V11 barge-in shows last", VOICE, "        self._set_state(InteractionState.LISTENING)  # before the wait: an end may come in it\n        await self._stop_answer()\n", "        await self._stop_answer()\n        self._set_state(InteractionState.LISTENING)\n", T_VOICE),
    ("V12 reopening says user", VOICE, '"media_lost" if self.closing else "user"', '"user"', T_VOICE),
    ("V13 never closing", VOICE, "        self.closing = True\n", "", T_VOICE),
    ("V14 the sign stays", VOICE, "        self.closing = True\n        if self.dropping_in:\n            self._hang_up()\n", "        self.closing = True\n", T_VOICE),
    ("V15 state after the drop", VOICE, "        if self._finishing is None:  # before the wait: another conversation may open in it\n            self._set_state(InteractionState.IDLE)\n        if dropped_in:\n            await self.speaker.drop()\n", "        if dropped_in:\n            await self.speaker.drop()\n        if self._finishing is None:\n            self._set_state(InteractionState.IDLE)\n", T_VOICE),
    ("V16 a Drop In plays out", VOICE, "        if dropped_in:\n            await self.speaker.drop()\n", "", T_VOICE),
    ("V17 no DropInChanged", VOICE, "        self.bus.publish(DropInChanged(live=False))\n", "", T_VOICE),
    ("V18 chime goes on", VOICE, "        self._cancel_announcing()\n        self.bus.publish(SceneRequest(self.name, None))\n", "        self.bus.publish(SceneRequest(self.name, None))\n", T_VOICE),
    ("V19 the sign's scene stays", VOICE, "        self._cancel_announcing()\n        self.bus.publish(SceneRequest(self.name, None))\n", "        self._cancel_announcing()\n", T_VOICE),
    ("V20 hangs up twice", VOICE, "if self.dropping_in and not self.closing:", "if self.dropping_in:", T_VOICE),
    ("V21 forgets no Drop In", VOICE, "            self._hang_up()\n        self.dropping_in = False\n", "            self._hang_up()\n", T_VOICE),
    ("V22 forgets no closing", VOICE, "        self.dropping_in = False\n        self.closing = False\n", "        self.dropping_in = False\n", T_VOICE),
    ("V23 a taken turn is silence", VOICE, "if self.turn is not None and not self.thinking:  # one still open", "if self.turn is not None:  # one still open", T_VOICE),
    ("V24 a closed turn again", VOICE, "if self.turn is not None and not self.thinking:  # one still open", "if not self.thinking:  # one still open", T_VOICE),
    ("V25 a replaced turn is lost", VOICE, "                    self._quiet += self._turn_heard\n                self.turn = part.turn\n", "                    pass\n                self.turn = part.turn\n", T_VOICE),
    ("V26 a turn's time runs on", VOICE, "                self._turn_heard = 0\n                self._spoken = True\n", "                self._spoken = True\n", T_VOICE),
    ("V27 a turn is no voice", VOICE, "                self._turn_heard = 0\n                self._spoken = True\n", "                self._turn_heard = 0\n", T_VOICE),
    ("V28 thinks over an answer", VOICE, "                    if not self._speaking():\n                        self._set_state(InteractionState.PROCESSING)\n", "                    self._set_state(InteractionState.PROCESSING)\n", T_VOICE),
    ("V29 any answer closes a turn", VOICE, "if part.turn == self.turn:  # one that no turn", "if part.turn is None or part.turn == self.turn:  # one that no turn", T_VOICE),
    ("V30 an answer still thinks", VOICE, "            self.turn = None\n            self.thinking = False\n        self._spoken = True\n", "            self.turn = None\n        self._spoken = True\n", T_VOICE),
    ("V31 an answer is no voice", VOICE, "            self.thinking = False\n        self._spoken = True\n", "            self.thinking = False\n", T_VOICE),
    ("V32 longest waits for the answer", VOICE, "        if self._heard >= self._longest:\n            await self._end(\"longest\")\n        elif speaking:\n", "        if self._heard >= self._longest and not speaking:\n            await self._end(\"longest\")\n        elif speaking:\n", T_VOICE),
    ("V33 rests attentive once closed", VOICE, "if self.conversation is None or self.closing:", "if self.conversation is None:", T_VOICE),
    ("V34 wake word ignored", VOICE, "        return self.listen and not self.closing\n", "        return self.listen\n", T_VOICE),
    ("V35 closing ignored", VOICE, "                await self._on_closed()\n", "                pass\n", T_VOICE),
    ("V36 the end shows after the waits", VOICE, "        self._set_state(InteractionState.IDLE)  # before the waits: another may open in them\n        await self._stop_answer()\n        if dropped_in:  # nothing of the person, nor of the chime, plays on\n            await self.speaker.drop()\n", "        await self._stop_answer()\n        if dropped_in:\n            await self.speaker.drop()\n        self._set_state(InteractionState.IDLE)\n", T_VOICE),
    ("V37 stops another's answer", VOICE, "        await self._stop_answer()\n        if dropped_in:  # nothing of the person, nor of the chime, plays on\n            await self.speaker.drop()\n", "        if dropped_in:\n            await self.speaker.drop()\n        await self._stop_answer()\n", T_VOICE),
    ("V38 a Drop In idles out", VOICE, "            if self.dropping_in:\n                return  # a call between people has its silences (Drop In, Its end)\n", "", T_VOICE),
    ("V39 an ended Drop In plays on", VOICE, "        if dropped_in:  # nothing of the person, nor of the chime, plays on\n            await self.speaker.drop()\n", "", T_VOICE),
    ("C01 refused once closed", TALKS, "if self.dropping_in and not closed:", "if self.dropping_in:", T_TALKS),
    ("C02 reopening says user", TALKS, 'reason = "media_lost" if closed else "user"', 'reason = "user"', T_TALKS),
    ("C03 always media_lost", TALKS, 'reason = "media_lost" if closed else "user"', 'reason = "media_lost"', T_TALKS),
    ("C04 hears once closed", TALKS, "if not conversation.listen or conversation.closed:", "if not conversation.listen:", T_TALKS),
    ("C05 the room kept", TALKS, "            await room.leave()  #", "            pass  #", T_TALKS),
    ("C06 says more", TALKS, "if self.current is not conversation or conversation.closed:", "if self.current is not conversation:", T_TALKS),
    ("C07 says it after the end", TALKS, "if self.current is not conversation or conversation.closed:", "if conversation.closed:", T_TALKS),
    ("C08 not closed", TALKS, "            conversation.closed = True\n", "", T_TALKS),
    ("C09 start_timeout", TALKS, "self.link.end_timeout, self._end_late", "self.link.start_timeout, self._end_late", T_TALKS),
    ("C10 no wait", TALKS, "self.link.end_timeout, self._end_late", "0.0, self._end_late", T_TALKS),
    ("C11 the cloud not told", TALKS, 'whose room is closed", conversation.id)\n            await self._end(conversation, "media_lost", tell_cloud=True, tell_robot=True)', 'whose room is closed", conversation.id)\n            await self._end(conversation, "media_lost", tell_cloud=False, tell_robot=True)', T_TALKS),
    ("C12 the robot not told", TALKS, 'whose room is closed", conversation.id)\n            await self._end(conversation, "media_lost", tell_cloud=True, tell_robot=True)', 'whose room is closed", conversation.id)\n            await self._end(conversation, "media_lost", tell_cloud=True, tell_robot=False)', T_TALKS),
    ("C13 another reason", TALKS, 'whose room is closed", conversation.id)\n            await self._end(conversation, "media_lost"', 'whose room is closed", conversation.id)\n            await self._end(conversation, "error"', T_TALKS),
    ("C14 a loss is silent", TALKS, "elif reason is not None and self.current is conversation:", "elif False:", T_TALKS),
    ("R01 always a loss", ROOM, "if reason == rtc.DisconnectReason.ROOM_DELETED:", "if False:", T_ROOM),
    ("R02 never a loss", ROOM, "if reason == rtc.DisconnectReason.ROOM_DELETED:", "if True:", T_ROOM),
    ("R03 says nothing", ROOM, "            self.heard(MediaClosed(self.conversation))\n", "", T_ROOM),
    ("R04 ends as a loss", ROOM, "            self.heard(MediaClosed(self.conversation))\n            self._end(None)\n", '            self.heard(MediaClosed(self.conversation))\n            self._end("media_lost")\n', T_ROOM),
    ("R05 publishing fails", ROOM, "            if self._ended.done():  #", "            if self._left:  #", T_ROOM),
    ("L01 counted before", CLOUD, "        backoff = self._long_wait() if banded else self._backoff(self._waits)\n        self._waits += 1\n", "        self._waits += 1\n        backoff = self._long_wait() if banded else self._backoff(self._waits)\n", T_CLOUD),
    ("L02 leave counted before", CLOUD, "        delay = self._backoff(self._leave_refusals)\n        self._leave_refusals += 1\n", "        self._leave_refusals += 1\n        delay = self._backoff(self._leave_refusals)\n", T_CLOUD),
    ("L03 leave never counted", CLOUD, "        self._leave_refusals += 1\n", "", T_CLOUD),
    ("L04 never starts again", CLOUD, "self._waits, self._outage = 0, False", "self._outage = False", T_CLOUD),
    ("L05 end_timeout is start_timeout", CLOUD, 'positive("end_timeout", end_timeout)', 'positive("end_timeout", start_timeout)', T_CLOUD),
]

ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}


def tests(selection: list[str]) -> tuple[str, float]:
    began = time.monotonic()
    command = [sys.executable, "-B", "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *selection]
    try:
        done = subprocess.run(command, env=ENV, capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        return "hung", time.monotonic() - began
    failed = [line for line in done.stdout.splitlines() if line.startswith(("FAILED", "ERROR"))]
    said = failed[0] if failed else done.stdout.splitlines()[-1]
    return f"{'passed' if done.returncode == 0 else 'failed'}: {said[:170]}", time.monotonic() - began


def polled() -> int:
    """The touched tests, polling at every turn of the loop."""
    files = [
        "tests/test_voice.py",
        "tests/test_conversation_examples.py",
        "tests/test_conversation_room.py",
        "tests/test_websocket_conversations.py",
        "tests/test_websocket_drop_in.py",
        "tests/test_websocket_cloud.py",
        "tests/test_websocket_leave.py",
    ]
    code = "import sys; sys.path.insert(0, 'tests'); import pytest, waiting; waiting.POLL = 0; "
    code += "sys.exit(pytest.main(sys.argv[1:]))"
    done = subprocess.run(
        [sys.executable, "-B", "-c", code, "-q", "-p", "no:cacheprovider", *files],
        env=ENV, capture_output=True, text=True, timeout=1200,
    )
    lines = done.stdout.splitlines()
    print("polled", *[each[:200] for each in lines if each.startswith(("FAILED", "ERROR"))], lines[-1], sep="\n", flush=True)
    return done.returncode


def main() -> int:
    if sys.argv[1] == "P":
        return polled()
    MUTANTS[:] = [each for each in MUTANTS if each[0][0] in sys.argv[1]]
    for path in {mutant[1] for mutant in MUTANTS}:
        text = path.read_bytes().decode()
        for name, at, old, *_ in MUTANTS:
            if at == path and text.count(old) != 1:
                print("ANCHOR", name, text.count(old), flush=True)
                return 2
    for selection in [chosen for chosen in (T_VOICE, T_TALKS, T_ROOM, T_CLOUD) if any(each[4] is chosen for each in MUTANTS)]:
        said, took = tests(selection)
        print(f"baseline {said} ({took:.0f} s)", flush=True)
        if not said.startswith("passed"):
            return 3
    alive = []
    for name, path, old, new, selection in MUTANTS:
        original = path.read_bytes()
        try:
            path.write_bytes(original.decode().replace(old, new).encode())
            said, took = tests(selection)
        finally:
            path.write_bytes(original)
        if said.startswith("passed"):
            alive.append(name)
        print(f"{'ALIVE ' if said.startswith('passed') else 'killed'} {name}: {said} ({took:.0f} s)", flush=True)
    print(f"{len(MUTANTS) - len(alive)} of {len(MUTANTS)} killed; alive: {alive}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
