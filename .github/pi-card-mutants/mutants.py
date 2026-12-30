"""Each mutant: written, tested, and the original written back. Survivors fail the run."""
import subprocess
import sys
from pathlib import Path

CARD, SETUP = Path("../tools/pi/card.py"), Path("../tools/pi/setup.sh")
WIN = sys.platform == "win32"
C = [  # (name, old, new[, windows only])
    ("toml error said", "raise CardError(f\"{path.name} is not TOML{f': {where[0]}' if where else ''}\") from None", "raise CardError(f\"{path.name} is not TOML: {e} {path.read_bytes()!r}\") from None"),
    ("bytes error uncaught", "except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:", "except tomllib.TOMLDecodeError as e:"),
    ("password in console's page", 'stream.buffer.readline().decode("utf-8")', "stream.readline()"),
    ("passwords may differ", 'if getpass.getpass("Again: ") != first:', 'if not getpass.getpass("Again: "):'),
    ("empty password", "    if not password:\n        raise", "    if password is None:\n        raise"),
    ("passphrase length", "if not 8 <= len(passphrase) <= 63:", "if not 8 <= len(passphrase) <= 64:"),
    ("fetch error uncaught", "except (OSError, http.client.HTTPException) as e:", "except http.client.HTTPException as e:"),
    ("gpg optional", "    if gpg is None:\n        raise CardError(", "    if gpg is None:\n        return print("),
    ("any valid signer", 's[1] == "VALIDSIG" and s[2] == fingerprint for s', 's[1] == "VALIDSIG" for s'),
    ("revoked key passes", "if result.returncode != 0 or not valid or not good:", "if result.returncode != 0 or not valid:"),
    ("short id passes", "if result.returncode != 0 or not valid or not good:", "if result.returncode != 0 or not good:"),
    ("gpg's status unread", "if result.returncode != 0 or not valid or not good:", "if not valid or not good:"),
    ("signature unchecked", "        check_signature(config, sums, sig, work)\n", ""),
    ("cached image unchecked", "if not path.is_file() or _sha256(path) != digest:", "if not path.is_file():"),
    ("image digest unchecked", "        if _sha256(path) != digest:\n            path.unlink()", "        if False:\n            path.unlink()"),
    ("bad image kept", "            path.unlink()\n", ""),
    ("any bus", 'if disk.bus.lower() not in limits["buses"]:', "if False:"),
    ("empty slot", "    if disk.size == 0:\n", "    if False:\n"),
    ("any size", 'elif not limits["min_gb"] * GB <= disk.size <= limits["max_gb"] * GB:', "elif False:"),
    ("not removable passes", "    if not disk.removable:\n", "    if False:\n"),
    ("SD not removable passes", "    if not disk.removable:\n", '    if disk.bus == "USB" and not disk.removable:\n'),
    ("system passes", "    if disk.system:\n", "    if False:\n"),
    ("no path passes", "    if not disk.path:\n", "    if False:\n"),
    ("held paths by case", "PureWindowsPath(path).drive.upper() in drives", "PureWindowsPath(path).drive in drives"),
    ("removable unknown", 'removable=d["removable"] is True', 'removable=d["removable"] is not False'),
    ("system unknown", 'system=d["system"] is not False', 'system=d["system"] is True'),
    ("signature dropped", 'signature=int(d["signature"] or 0)', "signature=0"),
    ("path dropped", 'path=d["path"],', 'path="x",'),
    ("listing failed passes", "        if result.returncode != 0:\n            raise CardError(\"Windows did not list its disks\")", "        if False:\n            pass", True),
    ("capability", "$_.Capabilities -contains 7", "$_.Capabilities -contains 3", True),
    ("listing goes on", "$ErrorActionPreference = 'Stop'", "$ErrorActionPreference = 'SilentlyContinue'", True),
    ("IsBoot only... none", "[bool]($d.IsBoot -or $d.IsSystem)", "[bool]($d.IsSystem)", True),
    ("bitlocker", 'if head[3:11] == b"-FVE-FS-" or BITLOCKER_ID in head[:512]:', "if BITLOCKER_ID in head[:512]:"),
    ("bitlocker to go", 'if head[3:11] == b"-FVE-FS-" or BITLOCKER_ID in head[:512]:', 'if head[3:11] == b"-FVE-FS-":'),
    ("luks", 'if head[:6] == b"LUKS\\xba\\xbe":', "if False:"),
    ("ntfs, exfat", 'if head[3:11] in (b"NTFS    ", b"EXFAT   "):', "if False:"),
    ("short read", "        if len(data) != length:\n", "        if not data:\n"),
    ("whole-disk file system", ' or file_system(mbr) is not None:', ":"),
    ("no 55AA", 'if mbr[510:512] != b"\\x55\\xaa" or ', "if "),
    ("raw signature", 'if int.from_bytes(mbr[440:444], "little") != disk.signature:', "if False:"),
    ("gpt", "        if kind == 0xEE:\n", "        if False:\n"),
    ("extended 05", "EXTENDED = (0x05, 0x0F, 0x85)", "EXTENDED = (0x0F, 0x85)"),
    ("extended 0F", "EXTENDED = (0x05, 0x0F, 0x85)", "EXTENDED = (0x05, 0x85)"),
    ("extended 85", "EXTENDED = (0x05, 0x0F, 0x85)", "EXTENDED = (0x05, 0x0F)"),
    ("partitions uncounted", "    if len(found) != len(disk.partitions):\n", "    if len(found) < len(disk.partitions):\n"),
    ("fewer than listed", "    if len(found) != len(disk.partitions):\n", "    if len(found) > len(disk.partitions):\n"),
    ("verify off", '        "--disable-eject",\n', '        "--disable-eject",\n        "--disable-verify",\n'),
    ("imager logs", '        "--disable-eject",\n', '        "--disable-eject",\n        "--log-file",\n        "x",\n'),
    ("ejects early", '        "--disable-eject",\n', ""),
    ("gone passes", "    if disk is None:\n        raise CardError(f\"disk {confirmed.id} is gone\")\n", "    if disk is None:\n        return confirmed\n"),
    ("identity path", "(disk.path, disk.serial, disk.size) != (confirmed.path, confirmed.serial, confirmed.size)", "(disk.serial, disk.size) != (confirmed.serial, confirmed.size)"),
    ("identity serial", "(disk.path, disk.serial, disk.size) != (confirmed.path, confirmed.serial, confirmed.size)", "(disk.path, disk.size) != (confirmed.path, confirmed.size)"),
    ("identity size", "(disk.path, disk.serial, disk.size) != (confirmed.path, confirmed.serial, confirmed.size)", "(disk.path, disk.serial) != (confirmed.path, confirmed.serial)"),
    ("identity none", "if (disk.path, disk.serial, disk.size) != (confirmed.path, confirmed.serial, confirmed.size):", "if False:"),
    ("changed passes", "    if disk != planned_disk(plan):\n", "    if False:\n"),
    ("refusals once", "    reasons = refusals(disk, config)\n    if reasons:\n        raise CardError(f\"disk {disk.id} cannot be the card: {'; '.join(reasons)}\")\n    fd,", "    fd,"),
    ("encrypted passes", "    if any(fs in ENCRYPTED for _, fs, _ in labels):\n", "    if False:\n"),
    ("bitlocker allowed", 'ENCRYPTED = ("bitlocker", "luks")', 'ENCRYPTED = ("luks",)'),
    ("luks allowed", 'ENCRYPTED = ("bitlocker", "luks")', 'ENCRYPTED = ("bitlocker",)'),
    ("labels unchecked", "if expected is not None and [label", "if False and [label"),
    ("empty labels unchecked", "if expected is not None and [label", "if expected and any(expected) and [label"),
    ("disk unchecked", "        disk = check_disk_again(plan, config, log)\n", "        disk = planned_disk(plan)\n"),
    ("status unread", "        if result.returncode != 0:\n            raise CardError(\"Imager failed\")", "        if False:\n            pass"),
    ("read-back skipped", "        read_back(root, plan, log)\n", ""),
    ("eject skipped", "        eject_windows(str(root)[:2], log)\n", ""),
    ("failure is 0", '        log(f"stopped: {e}")\n        return 1', '        log(f"stopped: {e}")\n        return 0'),
    ("surprise is 0", '        log(f"stopped: {type(e).__name__}: {e}")\n        return 1', '        log(f"stopped: {type(e).__name__}: {e}")\n        return 0'),
    ("declined", "        if ctypes.get_last_error() == cancelled:\n", "        if False:\n"),
    ("not started passes", "    if not shell.ShellExecuteExW(ctypes.byref(info)):\n", "    if not shell.ShellExecuteExW(ctypes.byref(info)) and False:\n"),
    ("no process", "    if not info.hProcess:\n", "    if False:\n"),
    ("wait failed", "        if waited != ended or not kernel", "        if not kernel"),
    ("exit code unread", "        if waited != ended or not kernel.GetExitCodeProcess(\n            wintypes.HANDLE(info.hProcess), ctypes.byref(code)\n        ):", "        kernel.GetExitCodeProcess(wintypes.HANDLE(info.hProcess), ctypes.byref(code))\n        if waited != ended:"),
    ("Ctrl-C ends it", "            except KeyboardInterrupt:\n", "            except ZeroDivisionError:\n"),
    ("log shown again", "    return len(text)\n", "    return 0\n"),
    ("not overwritten", '                path.write_bytes(b"\\0" * path.stat().st_size)\n', "                pass\n"),
    ("left unsaid", "    if folder.exists():\n        print(", "    if False:\n        print("),
    ("seed kept", "    finally:\n        _wipe(work)\n", "    finally:\n        pass\n"),
    ("yes in small letters", 'if stream.readline().strip() != "YES":', 'if stream.readline().strip().upper() != "YES":'),
    ("labels stand for YES", "    if stream.isatty():\n        print(\"Are", "    if stream.isatty() and expect_labels is None:\n        print(\"Are"),
    ("script unasked", "    elif expect_labels is None:\n", "    elif False:\n"),
    ("unconfirmed", "    confirm(disk, expect_labels)\n", ""),
    ("no such disk", "    if disk is None:\n        raise CardError(f\"there is no disk", "    if disk is None:\n        disk = list_disks()[-1]\n    if False:\n        raise CardError(f\"there is no disk"),
    ("flash refuses nothing", "    if reasons:\n        raise CardError(f\"disk {disk.id} cannot be the card: {'; '.join(reasons)}\")\n    expect_labels", "    expect_labels"),
    ("own files", "    reasons += [\n", "    _ = [\n"),
    ("empty --expect-labels", "None if args.expect_labels is None else", "None if not args.expect_labels else"),
    ("code unread", "        if code != 0:\n", "        if False:\n"),
    ("password in the plan", "        del password\n        plan = {\n", '        plan = {\n            "password": password,\n'),
    ("hash in the plan", '            "log": str(log),\n', '            "log": str(log),\n            "seed": ud.read_text(encoding="utf-8"),\n'),
    ("psk in the plan", '            "log": str(log),\n', '            "log": str(log),\n            "seed": nc.read_text(encoding="utf-8"),\n'),
    ("psk printed", '        print(f"Log: {log}", flush=True)\n', '        print(f"Log: {log}", nc.read_text(encoding="utf-8"), flush=True)\n'),
    ("runcmd gone", '    document["runcmd"] = ["systemctl start --no-block systemd-networkd.service"]\n', ""),
    ("ssh passwords", '"ssh_pwauth": False', '"ssh_pwauth": True'),
    ("sudo unasked", '"sudo": None', '"sudo": "ALL=(ALL) NOPASSWD:ALL"'),
]
B = [
    ("root runs it", "[[ $(id -u) -ne 0 ]] || fail", "[[ $(id -u) -ne 0 ]] || echo"),
    ("waits not", "cloud-init status --wait >/dev/null || status=$?", "true"),
    ("status 2 fails", "$status -eq 0 || $status -eq 2", "$status -eq 0"),
    ("any status", "$status -eq 0 || $status -eq 2", "$status -ge 0"),
    ("full folder", "[[ -d $dir && -z $(ls -A \"$dir\") ]]", "[[ -d $dir ]]"),
    ("user kept as @USER@", "s/@USER@/$user/g", "s/@USER@/@USER@/g"),
    ("seed first", '    as_root "touch $CLOUD_INIT_OFF"\n    as_root "rm -f ${SEED[*]}"\n', '    as_root "rm -f ${SEED[*]}"\n    as_root "touch $CLOUD_INIT_OFF"\n'),
    ("deb-src twice", "s/^Types: deb\\$/Types: deb deb-src/", "s/^Types: deb/Types: deb deb-src/"),
    ("avahi's comment stays", "s/^#?${setting%%=*}=.*/$setting/", "s/^${setting%%=*}=.*/$setting/"),
    ("no undo", '    as_root "systemd-run --collect --unit=$UNDO --on-active=${TRIAL_MINUTES}min" \\\n        "sh -c \'rm -f /run/$RENDERER && netplan apply\'"\n', ""),
    ("undo keeps running", '    as_root "systemctl stop $UNDO.timer"\n', ""),
    ("kept at once", "/$RENDERER /run/$RENDERER\"", "/$RENDERER /etc/$RENDERER\""),
    ("lock timeout", "readonly LOCK_TIMEOUT=1800", "readonly LOCK_TIMEOUT=0"),
    ("exit 0 on a gap", "((problems == 0)) || exit 1", "true"),
    ("cloud-init unchecked", "[[ -e $ROOT$CLOUD_INIT_OFF ]] ||", "true ||"),
    ("seed unchecked", "[[ ! -e $ROOT$name ]] ||", "true ||"),
    ("one seed file", "readonly -a SEED=(/boot/firmware/user-data /boot/firmware/network-config ", "readonly -a SEED=(/boot/firmware/user-data "),
    ("package unchecked", '"$name" 2>/dev/null) == installed ]] ||', '"$name" 2>/dev/null) == installed ]] || true ||'),
    ("deps unchecked", '[[ -z $missing ]] ||', "true ||"),
    ("apt's failure unseen", 'if missing=$(apt-get --simulate build-dep bluez 2>/dev/null | awk', 'if missing=$( (apt-get --simulate build-dep bluez 2>/dev/null || true) | awk'),
    ("sources unchecked", 'problem "$SOURCES offers no sources: bluez cannot be built"', "true"),
    ("snaps unchecked", '>/dev/null 2>&1 || problem "the snaps', '>/dev/null 2>&1 || true "the snaps'),
    ("avahi unchecked", '"$ROOT$AVAHI_CONF" 2>/dev/null || problem', '"$ROOT$AVAHI_CONF" 2>/dev/null || true'),
    ("active unchecked", 'is-active --quiet "$name" || problem', 'is-active --quiet "$name" || true'),
    ("enabled unchecked", 'is-enabled --quiet "$name" || problem', 'is-enabled --quiet "$name" || true'),
    ("polkit unchecked", '--process $$ >/dev/null 2>&1 || problem', '--process $$ >/dev/null 2>&1 || true'),
    ("renderer unchecked", "if [[ ! -e $ROOT/etc/$RENDERER ]]; then", "if false; then"),
    ("network unchecked", "grep -qxE '(wifi|ethernet):connected'", "grep -qE 'connected'"),
    ("reboot unchecked", "[[ ! -e $ROOT/run/reboot-required ]] ||", "true ||"),
]


def passes(test):
    return subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", test], capture_output=True, timeout=120).returncode == 0


jobs = [(CARD, "tests/test_card.py", m) for m in C if (len(m) == 4) == WIN or (WIN and "--all" in sys.argv)]
if not WIN:
    jobs += [(SETUP, "tests/test_pi_setup.py", m) for m in B]
ONLY = ("identity", "root", "gone", "changed")
jobs = [j for j in jobs if j[2][0].startswith(ONLY)]
for test in {j[1] for j in jobs}:
    assert passes(test), f"{test} fails before any mutant"
survivors, bad = [], []
for path, test, (name, old, new, *_) in jobs:
    original = path.read_bytes()
    text = original.decode()
    if text.count(old) != 1:
        bad.append(f"{name}: {text.count(old)} anchors")
        continue
    try:
        path.write_bytes(text.replace(old, new).encode())
        try:
            survived = passes(test)
        except subprocess.TimeoutExpired:
            survived = False
            print("killed by a hang:", name)
    finally:
        path.write_bytes(original)
    if survived:
        survivors.append(name)
print(f"{len(jobs) - len(bad) - len(survivors)} killed of {len(jobs)}")
for line in bad:
    print("BAD", line)
for line in survivors:
    print("SURVIVED", line)
sys.exit(bool(survivors or bad))
