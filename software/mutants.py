"""Temporary: run the tests that should catch each mutant."""
import os
import pathlib
import subprocess
import sys

VOC = "../protocol/screen/vocabulary.json"
SCREEN = "src/ai_robot/modules/screen.py"
TIMER = '      "robot_only": true,\n      "keeps_awake_until"'
MUTANTS = [
    ("timer offered", VOC, TIMER, '      "keeps_awake_until"'),
    ("filter off", SCREEN, 'if not scene.get("robot_only", False)', "if scene"),
    ("described all", SCREEN, "for name, scene in scenes.items())", 'for name, scene in vocabulary["scenes"].items())'),
    ("enum all", SCREEN, "[*scenes, None]", '[*vocabulary["scenes"], None]'),
    ("data of all", SCREEN, "for name, scene in scenes.items()\n                ]", 'for name, scene in vocabulary["scenes"].items()\n                ]'),
    ("cloud path holds nothing", SCREEN, "None if name is None else self._scene(name, data)", "None if name is None else Scene(name, data)"),
]
ENV = os.environ | {"PYTHONDONTWRITEBYTECODE": "1"}


def run():
    done = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_cloud.py",
         "tests/test_sleep.py"], capture_output=True, text=True, env=ENV, timeout=300)
    lines = [line for line in done.stdout.splitlines() if line.startswith("FAILED") or " passed" in line]
    return done.returncode, [line[:160] for line in lines]


print("clean", *run(), sep="\n  ", flush=True)
for name, path, old, new in MUTANTS:
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    assert text.count(old) == 1, (name, text.count(old))
    try:
        file.write_text(text.replace(old, new), encoding="utf-8")
        code, lines = run()
    finally:
        file.write_text(text, encoding="utf-8")
    print("MUTANT", name, "killed" if code == 1 else f"SURVIVED ({code})", *lines, sep="\n  ", flush=True)
