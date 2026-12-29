"""Mutants of #116's review fixes, run in CI (Linux, D-Bus). A temp branch only."""

import os
import pathlib
import shutil
import subprocess
import sys

R = "src/ai_robot/adapters/rauc/"
T = "tests/test_rauc_updater.py"
MUTANTS = [
    ("R1 no UnknownMethod", R + "service.py",
     "return error.name == UNKNOWN_METHOD or (refused(error) and UNSUPPORTED in str(error))",
     "return refused(error) and UNSUPPORTED in str(error)", "older_than"),
    ("R2 no Unsupported key", R + "service.py",
     "return error.name == UNKNOWN_METHOD or (refused(error) and UNSUPPORTED in str(error))",
     "return error.name == UNKNOWN_METHOD", "older_than"),
    ("R3 no too-old", R + "service.py",
     "if interface == INSTALLER and too_old(error):", "if False:", "older_than"),
    ("R4 inspect once", R + "updater.py", "INSPECTIONS = 2", "INSPECTIONS = 1",
     "someone_elses_that_ends or signature_rauc_refuses"),
    ("R5 no version None", R + "updater.py",
     "elif version is None or precedence(version) != precedence(release.version):",
     "elif precedence(version) != precedence(release.version):", "not_the_releases_update"),
    ("R6 no hash check", R + "service.py",
     "if not isinstance(compatible, str) or not isinstance(hash_, str):",
     "if not isinstance(compatible, str):", "does_not_say"),
    ("R7 no compatible check", R + "service.py",
     "if not isinstance(compatible, str) or not isinstance(hash_, str):",
     "if not isinstance(hash_, str):", "does_not_say"),
    ("R8 no busy check on refusal", R + "updater.py",
     "if not refused(refusal) or await service.busy():", "if not refused(refusal):",
     "busy_judges_no_bundle"),
]

ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}


def pytest(*args: str) -> int:
    cmd = [sys.executable, "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *args]
    try:
        return subprocess.run(cmd, env=ENV, timeout=300).returncode
    except subprocess.TimeoutExpired:
        return -1


def clear() -> None:
    for cache in pathlib.Path(".").rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)


base = pytest(T, "tests/test_dbus.py", "tests/test_rauc_download.py")
print(f"BASELINE rc={base}", flush=True)
survived = []
for name, file, old, new, k in MUTANTS:
    path = pathlib.Path(file)
    original = path.read_bytes()
    text = original.decode()
    assert text.count(old) == 1, name
    try:
        path.write_bytes(text.replace(old, new).encode())
        clear()
        rc = pytest(T, "-k", k)
    finally:
        path.write_bytes(original)
        clear()
    verdict = "KILLED" if rc != 0 else "SURVIVED"
    if rc == 0:
        survived.append(name)
    print(f"MUTANT {name}: {verdict} (rc={rc})", flush=True)
print(f"SUMMARY baseline={base} killed={len(MUTANTS) - len(survived)}/{len(MUTANTS)} survived={survived}")
sys.exit(1 if base != 0 or survived else 0)
