# 0025 — Power loss: the robot always comes back by itself, never at a prompt

- **Status:** Accepted.
  - The owner set the requirement on 2026-12-14. The coordinator accepted the ADR on 2026-12-15, as the owner's project manager, after its review.
  - The technical choices were delegated.
- **Date:** 2026-12-14
- **Amends:**
  - [ADR-0014](0014-updates.md): the image's layout (a read-only system in each slot, the writable state and how each partition is written); what "healthy" means and by when every boot must reach it (decision 2); a fallback to the other slot and a recreated data partition, both driven by the firmware's boot counter (decisions 2 and 4); an update's trial that a power cut ended is tried once more, and recorded as `rolled_back` if that trial ends too (decision 8);
  - [ADR-0023](0023-factory-reset.md): the reset's request reaches the next boot in the firmware's `boot_arg1`, not in a written `cmdline.txt`, and early boot clears the TPM before it wipes the data partition (decision 6 and the follow-up); a robot whose reset record names an earlier boot asks again when this boot followed a power cut, and stops with an error only otherwise (decision 6).
- **Amended by:**
  - [ADR-0026](0026-a-reset-clears-the-tpm.md): a reset also leaves a mark in the TPM, or else in a file on the partition that holds `autoboot.txt`, and early boot finishes a reset whose mark it finds; the reset wipes the data partition before it clears the TPM, with platform authorization, and its request stays set until it is done; where the data partition would be recreated, the reset runs instead if the request, a mark or a reset record is there (decisions 2, 6 and 7); a boot that keeps a reset record is never healthy, nor is one of a robot that is not set up whose TPM step left no result, and an update's trial is healthy only if that step ran, the TPM answered and the identity opened (decision 3); a clear that still fails at the sequence's third step is owed, and the robot stays out of service (decision 7);
  - [ADR-0029](0029-download-then-install.md): the data partition also holds the bundle being downloaded, with room for 2 GiB (decision 5), a download that a writer of its own appends, not state (decision 9); the slots' compression is chosen by the bundle's size and the writes of adaptive updates (decision 4);
  - [ADR-0030](0030-the-boot-waits-for-the-tpm-in-the-initrd.md): the image's configuration file also holds `tpm_wait`, how long the initrd waits for the TPM, and `health_deadline` also covers a boot whose TPM never comes (decisions 2 and 4);
  - [ADR-0041](0041-a-boot-after-a-loss-of-power.md), Proposed: the processor's reset flags, `rsts`, tell a boot that follows a power cut, in place of `power_reset`'s bit and of the count's value (decisions 2 and 7); a brownout may leave the board off, and the battery's power path is then no longer optional (decision 10)
- **Revised:**
  - 2026-12-15, for the third review of #68: a risk named, and three details; no new decision.
    - **A stale `power_reset` leaves a risk** (2). If the Pi's measurement shows both that the bit outlives its reset and that a brownout keeps the count, a battery that sags during the boot itself, before the low-battery halt can read it (10), escalates as a lasting fault does: to the other slot, then to an erase. The likeliest case is a robot halted on a low battery and left uncharged, which wakes every `wake_period`.
      - The measurement therefore reads `/chosen/bootloader/pm_rsts` too. [The documentation](https://github.com/raspberrypi/documentation/blob/7ac9aaa9ad2996a53be0dcd65745afc43eb5ea79/documentation/asciidoc/computers/configuration/reference.adoc) says only that it holds "The value of the `PM_RSTS` register during boot", a register that the bootloader checks "to determine if HALT is requested" ([the boot flow](https://github.com/raspberrypi/documentation/blob/7ac9aaa9ad2996a53be0dcd65745afc43eb5ea79/documentation/asciidoc/computers/raspberry-pi/bootflow-eeprom.adoc); both read 2026-12-15). A bit of it set afresh at a brownout would serve as `power_reset`'s bit 1 would.
      - If neither does, the battery's power path ([hardware open issue 6](../../hardware/README.md)) lowers the risk: switched off below a threshold, with hysteresis, it turns a sag into a cut, which clears the count.
    - **Details:** a cut between two of the reset's steps leaves the record or the request, or comes after the reset is done (7); the low-battery halt clears the count and sets the RTC's alarm through a root unit, as the reset's request is set, so that the robot's user never gets the mailbox (10, the follow-up); and the `Amends:` line on ADR-0023, with ADR-0023's `Amended by:`, now also names its decision 6, which states the old order.
  - 2026-12-16, for the bootloader's release notes: `power_reset`'s bit 1 never serves on the robot, and no source names another sign of a past brownout; no new decision.
    - **The robot never sees bit 1** (2). Since its release of 2026-08-12, the bootloader masks the under- and over-voltage bits of `power_reset` on a Pi powered through the 40-pin header, as the robot's is ([`raspberry-pi-5.md`](../../hardware/components/raspberry-pi-5.md)): "it's possible for the under-voltage or under-voltage PMIC reset events to be set even if the PMIC didn't actually reset. Mask out these bits in the device-tree node" ([its release notes](https://github.com/raspberrypi/rpi-eeprom/blob/01cbc9fa3889bcfdd2ec934a283d87c7b2813c54/firmware-2712/release-notes.md), read 2026-12-16). An older bootloader, such as the robot's Pi's of 2025-12-08, may thus set them falsely.
      - So the step does not use the bit, as decision 2 has it for a bit that outlives its reset, and a sagging battery is left to the low-battery halt (10). The first note's risk stands whatever the measurement shows of the bit. Whether a brownout keeps the count, the measurement still shows.
    - **No source names a sign of a past brownout on header power.** None says which bit of `PM_RSTS` a brownout sets. Before the bootloader of 2026-11-16, `pm_rsts` read 0 whenever `BOOT_WATCHDOG_TIMEOUT` was set, as decision 7 sets it (the same release notes), so the measurement runs with that release or a later one.
    - **A sign of a present low voltage exists:** the PMIC's ADC reads the supply's voltage, `EXT5V_V` ([power supplies](https://github.com/raspberrypi/documentation/blob/691dd2728542b8fe9942d92e195616a04547ee27/documentation/asciidoc/computers/raspberry-pi/power-supplies.adoc), read 2026-12-16), and the bootloader of 2026-10-29 lets the mailbox read it, through which the count step already clears the count (the `GET_PMIC_ADC` tag). The measurement shows whether it reads the header's 5 V. A step that used it would be a new decision.
  - 2026-12-22, for the cloud link 3.12: open question 3 answered by [ai-platform ADR-0023](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0023-a-device-that-lost-its-data.md); no new decision.
    - **A robot bound to a home that sets up again** registers again into that home, which keeps its name, and the cloud gives its owner's update choices back at its `hello`, since it keeps them apart from the robot's defaults; the robot reports a fallback as `rolled_back` (its decisions 1 and 2). Its other settings come from the home at set-up's `configure`, as at its first set-up.
    - **The update record stays readable by the release before** (5): from 3.12's release, its reader requires the fields that every release writes, and reads past those that it does not know, such as 3.12's own: the version that started last and the hold on installs. The releases before read only the fields that they wrote, but none of them runs as a release before on a robot, since the images come with this ADR's follow-up.
  - 2026-12-25, for the cloud link 3.17: open question 3 answered further by [ai-platform ADR-0032](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0032-a-device-that-lost-its-data-set-up-again.md); no new decision here.
    - **A robot that lost its data and that someone outside its home sets up** is held for its home: it gets no token, and says so on its screen, until a person of that home sets it up again or confirms it in the app ([ADR-0037](0037-held-for-its-home.md)).

## Context

- **The owner's requirement (2026-12-14):** the robot will lose its power suddenly, and nobody will repair it by hand. It must always come back by itself, and never stop at a prompt. Software is the core; hardware may only lower the risk that remains, and buying it is the owner's choice.
- **What happened:** the development Pi stopped at systemd's emergency prompt after an unclean power-off. The cause is not known yet: the Pi is off.
- **Where Ubuntu 26.04 on the Pi stops and waits** (sources read 2026-12-14):
  - systemd 259: `local-fs.target` has `OnFailure=emergency.target`. A required mount fails it when its check leaves errors, and the default check, `preen`, leaves any error that needs a person (e2fsck's exit status 4).
  - dracut 110, Ubuntu's initrd generator: a failure in the initrd opens a shell. With `rd.shell=0` and no `rd.emergency`, its script powers off. By default, `rd.timeout` waits for a device forever.
  - The kernel: Ubuntu's `linux-raspi` builds `CONFIG_PANIC_TIMEOUT=0`, and `panic=0` waits forever after a panic.
  - The boot partitions are vfat, which has "no recovery mechanism" when a write is cut (Raspberry Pi's white paper).
- **ADR-0014's gap:** a tryboot trial that stops at a prompt is neither marked bad nor left. It stays there until someone pulls the power, so its rollback never fires.
- **How others survive a cut:**

| Project | System | Writable state | After an unclean stop | Never a prompt |
|---|---|---|---|---|
| Home Assistant OS | EROFS, read-only, in RAUC slots | ext4 `overlay` and `data` | `fsck.repair=yes`; a failing Docker reboots the system | Not replaced; repair answers yes |
| Ubuntu Core | Read-only snaps | ext4 `ubuntu-save`, `ubuntu-data` | vfat checked and repaired before it is mounted | `emergency-reboot.service`: waits 10 s, then reboots; the shell only with `dangerous` on the kernel's command line |
| ChromeOS | Read-only, verified | The stateful partition | `e2fsck -p -E journal_only` | A stateful partition that will not mount is wiped (`clobber-state`), after a boot alert, `self_repair` |
| Raspberry Pi's A/B images (`rpi-image-gen`) | EROFS or ext4, read-only, in slots | Per-slot `/var`, shared paths on a persistent ext4 | `fsck` with repair=yes, `errors=remount-ro` | `rd.shell=0 rd.emergency=reboot rd.retry=30 rd.timeout=60`, `panic=5` |
| balenaOS, OpenWrt | Read-only | ext4; jffs2, F2FS or ext4 | An overlay that fails falls back to RAM (OpenWrt) | Not documented |

- **What the Pi 5 offers** (sources in [its component file](../../hardware/components/raspberry-pi-5.md)):
  - `boot_count`, kept in a reset-safe register. The bootloader increments it at each boot, and it is cleared when the power is disconnected. The OS reads it at `/proc/device-tree/chosen/bootloader/count` and sets it through the firmware's mailbox. EEPROM 2025-02-11 and later have it, which Ubuntu 26.04 already needs.
  - tryboot, `PARTITION_WALK` (default 1: a partition that will not boot sends the bootloader to the next one), `BOOT_WATCHDOG_TIMEOUT` (the bootloader only) and `REBOOT_ON_FATAL_ERROR` (default 1).
  - A hardware watchdog whose longest period is just under 16 s.
  - The reason for the last reset of its power controller, at `/proc/device-tree/chosen/power/power_reset`: over voltage, under voltage, over temperature, the enable signal or the watchdog.
  - An RTC wake alarm, which powers a halted board back on.

## Decision

The robot's defence has three layers. The first is the core. It needs no hardware, and with it alone the robot comes back by itself from any cut that leaves the files of its committed slot whole. The Consequences name the cut that does not.

### Survive a loss: the core

1. **No boot stops at a prompt.**
   - **The initrd:** `rd.shell=0 rd.emergency=reboot`, `rd.timeout=`, and the kernel's `panic=`, as Raspberry Pi's A/B images set them. `rd.emergency=reboot` is required: with `rd.shell=0` alone, dracut 110 powers the robot off.
   - **The running system:** emergency and rescue both end in a reboot after `retry_delay`, as Ubuntu Core's `emergency-reboot.service` does (`SuccessAction=reboot`). Their shells run only with a flag on the kernel's command line, set by hand on a development robot, as Ubuntu Core's `dangerous` is.
   - **The hardware watchdog** (`RuntimeWatchdogSec=`) restarts a hung kernel or service manager, from the initrd on. Its hardware's longest period is just under 16 s, but its driver declares `max_hw_heartbeat_ms`, so the kernel feeds it for a longer setting; Home Assistant OS sets 300 s. It does not cure a prompt, since PID 1 still runs there: the units above do.
   - **Every mount but the root and the data partition is `nofail`.** The root is read-only (4), and the data partition is mounted by the initrd (6).
2. **The firmware's `boot_count` counts the failed boots, and the robot escalates by it:**
   - **The sequence:**
     1. the committed slot is tried for `slot_after` boots;
     2. then the other slot boots once, on trial, through tryboot, if it is marked good;
     3. then the data partition is recreated (6);
     4. then the count is cleared and the sequence starts again.

     Every failed boot reboots after `retry_delay`, so the robot never stops trying.
   - **Who acts on it: the initrd's first step,** before the root or the data partition is mounted. It depends only on the count (in the device tree, cleared through the firmware's mailbox), the slots' marks and its own settings, built into the initrd from the configuration. A root or a data partition that will not mount therefore still counts, and escalates.
   - **The slots' marks** are files on the partition that holds `autoboot.txt`, which the step mounts read-only, as Home Assistant OS keeps a `.good` file for each slot (`rpi-tryboot.sh`). An install deletes its target's mark, and fsyncs the folder, before it writes the slot; the commit creates the mark. A half-written slot is thus never tried. A marks' partition that will not mount holds no mark for the step, which then tries no other slot. `autoboot.txt`'s `[tryboot]` section always names the other slot, so a fallback writes nothing.
   - **A healthy boot** marks its slot good, then clears the count, then stops the deadline's timer (3). A reboot in between is safe, since the commit is atomic (7).
   - **Why the firmware's register:** it costs no write to the storage at any boot. A counter on disk would be written, at every boot, to the storage that a cut damages. Since a power cut clears the register, a robot whose power is cut again and again starts afresh each time: no cut alone escalates to the other slot, or to an erase.
   - **A boot that follows an under-voltage reset counts as a power cut,** if `power_reset` describes this boot's reset alone. The step tests `power_reset & 0x2` (bit 1, "Under voltage") and clears the count, so that a battery that sags at boot never escalates to an erase.
     - The documentation does not say whether the firmware sets `power_reset` afresh at each boot. The Pi's measurement decides (follow-up).
     - If the bit outlives its reset, the step does not use it: it would clear the count at every later boot, and no lasting fault would escalate. A sagging battery is then left to the low-battery halt (10).
   - **A power cut during an update's trial is not a failed trial, once.** Tryboot is one-shot, so the committed slot boots next either way. After a cut it boots with the count of a power-on; after a trial that failed and rebooted, with a higher one.
     - The release whose trial a cut ended is tried once more. If that trial ends too, by a cut or a failure, the release records `rolled_back`, as a failed trial does at once. The update record keeps the tries.
     - A trial that only a cut can end, such as a kernel that hangs before the initrd arms the watchdog, thus costs two power cycles, never a loop of installs (ADR-0014's decision 8).
   - **A fallback that becomes healthy commits itself, and marks the slot that failed bad.** The robot records the release that it left as `rolled_back`, so that, by decision 8 of ADR-0014, it is not installed again by itself.
   - **The factory image fills both slots, both marked good,** so that a fallback has a system to go to.
   - **`slot_after` ships at 3**, as barebox's bootchooser (`default_attempts`) and systemd's Automatic Boot Assessment example (`/etc/kernel/tries`) count attempts.
3. **Every boot, on trial or not, must become healthy within `health_deadline`, or it counts as failed.**
   - **Healthy:** the system's units reach `boot-complete.target`, and the robot's modules run. These are what an update or a lost write can break. Never the network, the cloud or a peripheral: a robot without Wi-Fi or with a dead camera can still boot.
   - **The deadline is a timer of its own, counted from the kernel's start** (`OnBootSec=`). It is armed in the initrd, and again in the system: a timer whose time is "already in the past when the timer unit is activated" elapses at once (systemd.timer 259). The initrd's time thus counts too. If the timer fires, it reboots. The health check stops it last (2).
     - One timer covers a boot that stalls and one that fails.
     - `JobTimeoutSec=` on `boot-complete.target` would not: it times the job from when it is queued (systemd.unit 259), and a job that fails is over, with no timeout left to fire. The boot would sit there, degraded.
   - **`health_deadline` covers the longest healthy boot:** a full `e2fsck -y` of the data partition, and a new image's first boot, with its `/var` reset and its snaps' seeding. It is measured on the Pi, with a margin. Shorter, a slow repair would count as a failed boot, and could reach the erase.
4. **The system is read-only: EROFS in each slot, never written and never checked.**
   - **Prior art:** the white paper advises "a native read-only image (SquashFS or EROFS) combined with an overlayfs, rather than an ext4 partition simply marked read-only, with a small dedicated read-write partition". Home Assistant OS and Raspberry Pi's A/B images ship EROFS.
   - **The build, in CI:** `ubuntu-image` outputs a root file system tarball (`rootfs-tarball`), and `mkfs.erofs` (erofs-utils 1.9.1 in Ubuntu 26.04) makes each slot's image from it. Its compression is chosen by measuring the size of RAUC's adaptive updates in CI.
   - **The initrd** includes the `erofs` module: Ubuntu's kernel builds it as a module.
5. **The writable state follows Raspberry Pi's slot-state layout** (`rpi-image-gen`):
   - **`/var` is per slot,** and is reset from the image on a new image's first boot. A fallback then never meets a state that a newer slot migrated.
   - **snapd's state lives in this `/var`, and the image's snaps are preseeded when it is built.**
     - snapd mounts snaps under `/snap`, which is read-only here, and writes their units to `/etc/systemd/system` (snapd's `dirs.go`), where a write after the build goes to RAM and is lost at the next boot.
     - `snap-preseed` runs "the first boot seeding of snaps in an image filesystem chroot", and puts those units in the image (snapd's `tests/main/preseed`).
     - Their refreshes are held for ever (`snap refresh --hold`, "forever, if no value is specified"): snaps change only with the image (ADR-0014).
   - **The data partition holds what both slots share:** NetworkManager's connections, BlueZ's pairings, the robot's state and settings, its journal, the PipeWire setup and the IMX500's firmware.
   - **`/etc` is the image's,** under an overlay whose listed files persist. Any other write to it goes to RAM, as in Raspberry Pi's layout.
   - **The robot's shared files stay readable by the release before,** since a fallback, like ADR-0014's rollback, runs that release on them.
6. **The data partition is ext4. It is repaired without a person, and recreated when it cannot be.**
   - **The file system:** `data=ordered` and barriers, ext4's defaults, which the white paper says to keep. Its options are `errors=panic`, as Android mounts its data partition (Cuttlefish's `fstab.ext4`), and `commit=` from the configuration.
     - An error found while the robot runs thus restarts it, through `panic=`, and the next boot's check repairs the partition.
     - `errors=remount-ro`, which Raspberry Pi's A/B images use, would leave the robot running with every state write failing, and nothing to restart it.
   - **Its repair:** the initrd mounts it after `e2fsck -y`, as Home Assistant OS and Raspberry Pi's A/B images repair with `fsck.repair=yes`.
   - **Its recreation:**
     - It is recreated when the check leaves errors (`status & 4`: e2fsck's exit status is a sum of flags), when it will not mount, or at step 3 of the sequence.
     - An operational error (`status & 8`), or another failure of the check, is not damage: the boot fails and counts, so a lasting one reaches step 3.
     - The recreation reuses the factory reset's partition definition ([ADR-0023](0023-factory-reset.md): systemd-repart's `FactoryReset=`, run with `--factory-reset=yes`), but does not clear the TPM, as ChromeOS's `clobber-state` keeps its image.
     - `x-systemd.makefs` cannot do this: it skips a device that holds any signature.
   - **Afterwards:** the robot starts in set-up with its identity (the TPM), as after a factory reset. Its screen says that it repaired itself, as ChromeOS shows its `self_repair` alert.
7. **The boot partitions are written only when an update needs it, and atomically.**
   - **Each slot's vfat boot partition** is written by RAUC's install into the slot that does not run, and never mounted writable otherwise.
   - **The partition that holds `autoboot.txt` and the slots' marks** is written only when an install starts (its target's mark) and at a commit: checked with `fsck.vfat -a`, then mounted, then written through a temporary file, an fsync and a rename. Home Assistant OS's script rewrites files there in place; ours does not.
   - **A factory reset's request** ([ADR-0023](0023-factory-reset.md)) reaches the next boot in the firmware's `boot_arg1`, a reset-safe register "allowing parameters to be passed across a reboot", not in a written `cmdline.txt`.
     - The service plugged into `factory-reset.target` sets it through the mailbox.
     - Each slot's `config.txt` holds, from the image, an expression filter on `boot_arg1` that selects a `cmdline=` file with `systemd.factory_reset=1`, as Raspberry Pi's documentation selects one by `cust_otp0`. In early boot, the reset clears the TPM first, then wipes the data partition, which takes the record with it, then clears the register. A cut between two steps leaves the record or the request, and the reset goes on: a robot is never wiped and left with its old identity.
     - A cut may clear the register, as it clears the count. So a robot whose reset record names an earlier boot asks again when this boot followed a power cut, read from the count (2), and stops with an error only otherwise, as ADR-0023 decided. Such a start fails, and counts.
   - **The bootloader:**
     - `BOOT_WATCHDOG_TIMEOUT` is set, so a boot that never reaches the OS resets.
     - `POWER_OFF_ON_HALT=1` and `WAKE_ON_GPIO=0` are set, for the RTC's wake alarm (10).
     - `PARTITION_WALK=1`, `REBOOT_ON_FATAL_ERROR=1` and `WAIT_FOR_POWER_BUTTON=0` are kept, as by default. With `POWER_OFF_ON_HALT=1`, `WAIT_FOR_POWER_BUTTON=1` would wait for a press after every power loss.
8. **The journal persists on the data partition, capped.** journald renames a journal file that an unclean stop left or that it finds corrupt, and starts a new one; it syncs at once at `CRIT` and above. A cut thus costs about the entries of the last `SyncIntervalSec=`.
   - `SystemMaxUse=` and `SyncIntervalSec=` come from the configuration, and ship as the white paper's persistent profile: 512M and 2m.
   - A kernel panic's trace goes to pstore, if the Pi 5 keeps it (open question 6).
9. **Atomic writes are a rule for the robot's code.**
   - **State files** are written by one writer, `adapters/files/json_file.py`. It writes a temporary file in the same folder, fsyncs it, renames it over the old one, then fsyncs the folder. "The fsync() call is not optional" (white paper); the folder's fsync makes the rename durable (fsync(2)).
   - **A database** is SQLite in WAL mode with `synchronous=FULL`. With `NORMAL`, a transaction "might roll back following a power loss" (sqlite.org).
   - **How the rule is tested:**
     - **A test of the source** fails on any other write in the package: `open` in a write mode, `Path.write_text` and `write_bytes`, or `os.open` with a write flag, outside the writer. Ruff's `banned-api` checks only imports of modules and their members, so a method called on an object escapes it.
     - **Fault-injection tests of the writer:** a failure at each step leaves the old file whole.
     - **A crash-consistency test on Linux,** with the kernel's `dm-log-writes`, by the method of fstests' generic/455. It records the writer's I/O, replays it to each flush with `replay-log`, and checks that the file is then the old one or the new one, never anything else. It needs root and the module (`=m` in Ubuntu's kernels): on the Pi, or on a CI runner whose kernel has the module.
   - **The power-cut rig, which is not on hand, needs:**
     - a relay or a switched supply in the Pi's 5 V line, driven by another computer;
     - a script that cuts the power at random points (the boot, a write, an install), hundreds of times;
     - a check after each cut that the robot became healthy, over the network or the serial console.

### Avoid a loss

10. **Write little, and shut down cleanly when the robot can.**
    - **Few writes:** the read-only system and the capped journal (4, 8).
    - **On low battery,** the robot reads the battery's voltage and shuts down cleanly before the cut, as UPS and battery products for the Pi do. It comes back by itself, with no hardware of its own:
      - before it halts, it sets the Pi 5's RTC wake alarm (`/sys/class/rtc/rtc0/wakealarm`), which "switches the board to a very low-power state (approximately 3 mA). When the alarm time is reached, the board powers back on" (rtc.adoc). This needs the bootloader's settings of decision 7;
      - awake, it reads the battery again, and halts again with the alarm set, every `wake_period`, until the battery can run it. Each such halt clears the count first: it is not a failed boot (2);
      - only this shutdown sets the alarm. A shutdown that a person asks for leaves the robot off until its button is pressed, as a phone stays off when its owner turns it off.
      - A power path that cuts the Pi's 5 V while the battery charges is optional: it would spare the cells the 3 mA. It belongs to [hardware open issue 6](../../hardware/README.md), the battery's monitoring, as the voltage's reading does.
    - **The e-stop cuts the motors and servos, not the Pi** (hardware open issue 5).
    - **A power switch on the chassis asks for a clean shutdown** through the Pi 5's J2 pads, as its own button does; holding it forces the power off. Which switch, and whether there is one, is the owner's hardware choice (question 8).

### Hardware: it only lowers the rest

11. **Each option is the owner's purchase, and the software depends on none.** With a UPS that signals the loss, the robot shuts down cleanly (10); without one, layer 1 holds.

| Option | What it lowers | Price (date, source) |
|---|---|---|
| Industrial pSLC microSD, e.g. Swissbit S-56u | Damage inside the card at a cut: its datasheet (Rev 1.14, 2024-09-19) claims "a power-loss management feature to prevent data corruption after power-down", without test conditions | 32 GB: $360 at Mouser; Kingston Industrial 32 GB about $78–115. Search results of 2026-12-14, not confirmed on the sellers' pages; the Kingston listings disagree on pSLC |
| NVMe through the M.2 HAT+ | Card wear and card failure | HAT+ "from $12" (raspberrypi.com, 2026-12-14); Raspberry Pi SSD 1 TB $70 (Raspberry Pi news, 2025-09-05), power-loss protection not stated. Booting from NVMe changes ADR-0014's layout |
| Supercapacitor UPS HAT, e.g. Geekworm UPS Scap 5V5A | A cut becomes a clean shutdown, if the hold-up time covers one (question 7): the 100 F model gives "about 9 seconds at 5V/5A", "up to 3.5 minutes at 0.5A", and signals the loss on GPIO26; input 9–24 V DC | 22/60/100 F at $44.90/$46.90/$48.90 (store prices reported by CNX Software, 2026-10-05) |
| Battery UPS HAT, e.g. Waveshare UPS HAT (E) | A cut of the robot's main supply becomes a clean shutdown; four 21700 cells, not included | $32.99 (waveshare.com, 2026-12-14) |

### Open questions

The questions that the research behind this ADR left, 2026-12-14, and its review, 2026-12-15:

| # | Question | Answer |
|---|---|---|
| 1 | Root: EROFS or ext4 read-only; who builds it | EROFS, from `ubuntu-image`'s tarball in CI (4) |
| 2 | `fsck.repair=yes` or preen | `e2fsck -y`, then recreation when errors remain (6) |
| 3 | What recreating the data loses | Wi-Fi profiles, pairings, the home's binding, the owner's settings, the update record and the logs. The IMX500's firmware is fetched again at set-up; the slots and the identity stay. **Open:** what the cloud does when a robot bound to a home sets up again, and whether settings are kept in the cloud: an ai-platform decision |
| 4 | Failed boots before the other slot, then before an erase | `slot_after`, 3 as shipped; then one trial; then the erase (2) |
| 5 | snapd's state; `/boot/firmware` read-only | In the per-slot `/var`; snaps preseeded in each image, their refreshes held (5); boot partitions written only by an install or a commit (7) |
| 6 | The journal; where a crash trace goes | Persistent on data, capped (8). **Open:** whether the Pi 5 keeps a pstore record (Ubuntu's kernel has `CONFIG_PSTORE=y`): a measurement on the Pi |
| 7 | Buy a UPS? How long a clean shutdown takes | **Open:** the purchase is the owner's (11); the shutdown's duration is a measurement on the Pi, with the robot's load |
| 8 | A chassis switch on the power button | J2 asks for a clean shutdown (10). **Open:** the switch, for the owner, with the body's hardware |
| 9 | dracut or initramfs-tools on the Pi; its fstab; the stop's cause | **Open:** a reading on the Pi when it is back (follow-up) |
| 10 | Can the firmware leave a slot whose boot files are damaged, before any of its software runs? | **Open:** `config.txt` accepts `[boot_count>N]`. With Home Assistant OS's layout, one boot partition with a folder for each slot (`os_prefix`), the firmware could boot the other slot after N failed boots. That partition would be written at each commit, against decision 7's partition for each slot. A trial on the Pi decides |
| 11 | How the bootloader's settings (7) reach a robot, and what a cut does while they are written | **Open:** they are set when the robot is made. How an update changes them, and what a cut does during that write, is research for the image's follow-up |

## Alternatives considered

| Alternative | Why not |
|---|---|
| The whole system in RAM | It loses all that is not saved, and copies the image into RAM at every boot. RAUC still writes the slots, so a persistent store is needed anyway. No project in the prior art does it. |
| A read-only ext4 root | The white paper prefers a native read-only image to "an ext4 partition simply marked read-only". |
| SquashFS | Would serve as well; EROFS is what Home Assistant OS and Raspberry Pi's A/B images ship. |
| An overlay whose upper layer is in RAM (raspi-config's) | "All user changes being lost on reboot" (white paper). |
| F2FS for the data | Corruption after an unclean stop "is more commonly reported with F2FS than with a well-tuned ext4" (white paper). |
| btrfs for the data | Its documentation: "Do not use --repair unless you are advised to do so by a developer". No repair runs unattended. |
| systemd's default check, `preen` | It leaves an error that needs a person (exit status 4), which is the prompt. |
| `errors=remount-ro` on the data partition (Raspberry Pi's A/B images) | The robot runs on with every state write failing, and nothing restarts it for the check that would repair it. |
| Clearing the count only after the boot has been healthy for a while | A person's restarts within that while would count as failed boots, and lead to the other slot. |
| Setting the RTC's alarm at every shutdown | A robot that its owner turned off would turn itself on again. |
| A boot counter on the disk | A write at every boot, to the storage that a cut damages. |
| The hardware watchdog alone | PID 1 is alive at the emergency prompt, and keeps feeding it. |
| Rebooting forever, without a counter | A lasting fault would loop forever, without reaching the other slot or a fresh data partition. |
| Clearing the TPM with the data (a full factory reset) | The robot would lose its identity and its registration for a fault that its owner did not choose. Only the owner's reset erases the identity ([ADR-0022](0022-a-removed-robot-keeps-its-data.md)). |
| A UPS as the core | The owner's requirement puts the software at the core. Hardware is the owner's purchase. |

## Consequences

- Positive:
  - no boot stops at a prompt, anywhere. A cut that leaves the committed slot's files whole costs at most the last unsynced writes, and the robot comes back by itself;
  - the robot never writes the slot that it runs, so a cut damages the system only by damage inside the card (below);
  - a low battery ends in a clean halt, and the robot wakes by itself once the battery is charged, with no hardware of its own;
  - a release that fails to boot is left by itself after `slot_after` boots, not only on its trial;
  - one erase serves the owner's reset and the recovery.
- Negative / accepted trade-offs:
  - the image is our work beyond `ubuntu-image`: the EROFS build, the initrd's modules (the count, the data partition's mount and recreation), the slot-state layout and the units;
  - a data partition beyond repair costs the owner a new set-up. Only a check that leaves errors, or a lasting failure to boot, leads there;
  - `e2fsck -y` may discard what it cannot repair. The robot takes a file that it cannot read as absent, and logs its path, as its settings and binding already do;
  - the robot's shared files keep a format that the release before can read;
  - a developer's shell on the image needs a flag on the kernel's command line;
  - the count depends on the Pi 5's firmware. It came as experimental in EEPROM 2025-02-11, and the documentation no longer marks it so (read 2026-12-14);
  - **a cut that damages the committed slot's boot files inside the card is not survived by software.** Nothing writes the kernel, the initrd or the device tree while they run, so only the card's own failure damages them. Then the initrd never runs to read the count; a panic reboots into the same slot; and a kernel that hangs before the initrd arms the watchdog is never reset, since the bootloader's watchdog stops when the Arm CPU starts. The industrial card lowers this risk (11), and question 10 asks whether the firmware itself can leave such a slot;
  - a fault that appears only after the boot became healthy does not escalate: each boot clears the count, then fails later. systemd's Automatic Boot Assessment and barebox's bootchooser also count only until the boot is marked good.
- Follow-up:
  - ADR-0014 and ADR-0023 gain their `Amended by:` lines (done at acceptance, 2026-12-15);
  - the image, with ADR-0014's follow-up: the layout, the EROFS build, the preseeded snaps, the initrd's modules, the units, and one configuration file with comments for `slot_after`, `retry_delay`, `health_deadline`, `wake_period`, `rd.timeout`, `panic`, `RuntimeWatchdogSec`, `BOOT_WATCHDOG_TIMEOUT`, `commit` and the journal's limits;
  - the RAUC backend for tryboot: the slots' marks, an atomic commit, the count cleared, the failing slot marked bad, and a trial that a cut ended tried once more, its tries kept in the update record;
  - the firmware's mailbox (`/dev/vcio`) stays root's: whoever opens it sets the count and the reset's request, and so can force a fallback, an erase or a reset;
  - the reset adapter: `adapters/systemd/factory_reset.py` raises on any record from an earlier boot. It is to ask again when the boot's count is a power-on's (ADR-0023's decision 6, as amended), and a robot whose TPM a cut reset left cleared must still start, to ask;
  - the health check and its timer. A missing device must not fail "the modules run": today `app.py` stops the robot when an adapter's `open()` raises;
  - the low-battery halt with the RTC's alarm, with the battery's monitoring (hardware open issue 6);
  - the `file` identity's key goes the writer's way. `_make` in `adapters/keys/identity.py` creates it with `O_EXCL` and writes it in place, so a cut can leave it empty and stop every start. It is to be written to a temporary file and fsynced, then linked into place with `os.link`, which fails if a key exists, as `O_EXCL` does (the writer's `os.replace` would overwrite one), then the folder fsynced;
  - the tests of the atomic-write rule;
  - the power-cut rig, once the owner buys it;
  - in ai-platform: what the cloud does with a bound robot that sets up again (question 3); and how a fallback is reported in the update state;
  - **on the development Pi, once it is back** (not yet done):
    - read the stop's cause: `systemctl --failed`, `journalctl -b -1 -p err`, `/etc/fstab`, `dpkg -l dracut-core initramfs-tools`, `lsinitrd`;
    - set `fsck.repair=yes`, `rd.shell=0 rd.emergency=reboot`, `rd.timeout=` and `panic=` on its command line;
    - set `nofail` on every mount but `/`;
    - add the emergency-reboot unit, and set `RuntimeWatchdogSec=`;
    - keep `WAIT_FOR_POWER_BUTTON=0` and `PARTITION_WALK=1`, and set `BOOT_WATCHDOG_TIMEOUT`, `POWER_OFF_ON_HALT=1` and `WAKE_ON_GPIO=0`;
    - measure `boot_count` and `power_reset` at each boot of one sequence: a power-on, a brownout (a supply that sags without being removed), then a `reboot`, then a watchdog reset, then a wake by the RTC's alarm. It shows whether `power_reset` is set afresh at each boot (2), and whether a brownout clears `boot_count` and `boot_arg1`;
    - time a halt and a wake by the RTC's alarm, and the longest healthy boot, for `health_deadline`;
    - look for a pstore record after a panic.

## References

All read on 2026-12-14 unless dated otherwise; those of the review's fixes on 2026-12-15.

- Raspberry Pi documentation, at [743d086](https://github.com/raspberrypi/documentation/tree/743d086def0d86e651ec1db7666ba1e4fdcd0ce1):
  - [`autoboot.txt` and tryboot](https://www.raspberrypi.com/documentation/computers/config_txt.html#autoboot-txt);
  - [the expression filter, `boot_count`, `boot_arg1` and `cust_otpN`](https://www.raspberrypi.com/documentation/computers/config_txt.html#the-expression-filter);
  - [the bootloader's configuration](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#raspberry-pi-bootloader-configuration): `BOOT_WATCHDOG_TIMEOUT`, `PARTITION_WALK`, `REBOOT_ON_FATAL_ERROR`, `POWER_OFF_ON_HALT`, `WAKE_ON_GPIO` and `WAIT_FOR_POWER_BUTTON`;
  - [the power button and J2](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#power-button);
  - [the RTC's wake alarm](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#real-time-clock-rtc) (`rtc.adoc`), 2026-12-15;
  - [the device tree's `/chosen` properties](https://www.raspberrypi.com/documentation/computers/configuration.html#part4) (`reference.adoc`): `power_reset`, 2026-12-15.
- [The Pi 5's EEPROM release notes](https://github.com/raspberrypi/rpi-eeprom/blob/master/firmware-2712/release-notes.md): `boot_count` and `boot_arg1` on 2025-02-11.
- Raspberry Pi, [Making a more resilient file system](https://pip-assets.raspberrypi.com/categories/685-app-notes-guides-whitepapers/documents/RP-003610-WP-3-Making%20a%20more%20resilient%20file%20system.pdf), RP-003610-WP, Release 3, 2026-08-07.
- [rpi-image-gen](https://github.com/raspberrypi/rpi-image-gen/tree/bb0ac52a73c5b00fe808dd5bb45ae836c846aac1), at bb0ac52:
  - `image/gpt/ab_userdata` and its `rpi-image-failure.conf` (dracut), `cmdline.d/50-failure` and `slot-perst-generator`;
  - `image/common/slot-state.adoc` and the `slot-shared.d` files of its layers;
  - `layer/rpi/device/ab-slots.adoc`.
- [Home Assistant OS](https://github.com/home-assistant/operating-system/tree/4c128d168a91d0b56ecf9617b700f69cc8ffc431), at 4c128d1:
  - `buildroot-external/board/raspberrypi/rpi5-64/rootfs-overlay/usr/lib/rauc/rpi-tryboot.sh` and `rpi5-64/cmdline.txt`;
  - `buildroot-external/rootfs-overlay/usr/lib/systemd/system.conf.d/watchdog.conf`, `system/mnt-data.mount` and `system/docker.service.d/failure.conf`.
- Ubuntu Core: [canonical/snapd](https://github.com/canonical/snapd/tree/da62d8563e6570eb2ed6a3feef92f3cd7f198889/core-initrd/26.10/factory/usr/lib/systemd/system) at da62d85, `emergency-reboot.service` and `emergency.service.d/core-override.conf`; `tests/core/fsck-on-boot/task.yaml`.
- snapd, at [da62d85](https://github.com/canonical/snapd/tree/da62d8563e6570eb2ed6a3feef92f3cd7f198889): `dirs/dirs.go`, `cmd/snapd/tool/snap-preseed/main.go`, `tests/main/preseed/task.yaml` and `cmd/snapd/cli/cmd_snap_op.go` (`--hold`), 2026-12-15.
- Android: Cuttlefish's [`shared/config/fstab.ext4`](https://android.googlesource.com/device/google/cuttlefish/+/7c0ee378fc431daa751950a3eea9f5018dbeedb7/shared/config/fstab.ext4) at 7c0ee37 (`errors=panic` on `/data`), 2026-12-15.
- ChromeOS: `init/chromeos_startup` in [platform2](https://cos.googlesource.com/mirrors/cros/chromiumos/platform2/) (the COS mirror, at 43b6dc1e).
- systemd 259 manuals: [systemd-fsck@.service(8)](https://www.freedesktop.org/software/systemd/man/259/systemd-fsck@.service.html), [systemd.mount(5)](https://www.freedesktop.org/software/systemd/man/259/systemd.mount.html), [systemd.special(7)](https://www.freedesktop.org/software/systemd/man/259/systemd.special.html), [systemd.unit(5)](https://www.freedesktop.org/software/systemd/man/259/systemd.unit.html), [systemd.timer(5)](https://www.freedesktop.org/software/systemd/man/259/systemd.timer.html) (2026-12-15), [systemd-system.conf(5)](https://www.freedesktop.org/software/systemd/man/259/systemd-system.conf.html), [systemd-journald.service(8)](https://www.freedesktop.org/software/systemd/man/259/systemd-journald.service.html), [repart.d(5)](https://www.freedesktop.org/software/systemd/man/259/repart.d.html); [`units/local-fs.target`](https://github.com/systemd/systemd/blob/v259/units/local-fs.target) at v259; [Automatic Boot Assessment](https://systemd.io/AUTOMATIC_BOOT_ASSESSMENT/).
- dracut: [dracut-ng](https://github.com/dracut-ng/dracut-ng) 110, `modules.d/77dracut-systemd/dracut-emergency.sh` and dracut.cmdline(7); Ubuntu's 110-11ubuntu0.1 patches ([Launchpad](https://launchpad.net/ubuntu/+source/dracut)).
- Ubuntu 26.04's versions on Launchpad: dracut 110-11ubuntu0.1, systemd 259.9-0ubuntu0.1, erofs-utils 1.9.1-1, rauc 1.15.1-1, e2fsprogs 1.47.2-3ubuntu4.
- The kernel:
  - [kernel-parameters](https://docs.kernel.org/admin-guide/kernel-parameters.html) (`panic=`), [ext4](https://docs.kernel.org/admin-guide/ext4.html) and [dm-log-writes](https://docs.kernel.org/admin-guide/device-mapper/log-writes.html);
  - [`bcm2835_wdt.c`](https://github.com/torvalds/linux/blob/master/drivers/watchdog/bcm2835_wdt.c);
  - Ubuntu's `linux-raspi` 7.0.0-1022.22 [annotations](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.raspi/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22), with [debian.master's](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.master/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22).
- [fstests](https://git.kernel.org/pub/scm/fs/xfs/xfstests-dev.git): `tests/generic/455` and `src/log-writes/replay-log.c`.
- [e2fsck(8)](https://man7.org/linux/man-pages/man8/e2fsck.8.html), e2fsprogs 1.47.4; [fsync(2)](https://man7.org/linux/man-pages/man2/fsync.2.html); [btrfs check](https://btrfs.readthedocs.io/en/latest/btrfs-check.html).
- SQLite: [WAL](https://sqlite.org/wal.html) and [`PRAGMA synchronous`](https://sqlite.org/pragma.html#pragma_synchronous).
- [barebox's bootchooser](https://www.barebox.org/doc/latest/user/bootchooser.html) (`default_attempts`).
- [`ubuntu-image`'s image definition](https://github.com/canonical/ubuntu-image/blob/main/internal/imagedefinition/README.rst) (`rootfs-tarball`).
- [Ruff's `banned-api`](https://docs.astral.sh/ruff/rules/banned-api/) (TID251).
- Hardware:
  - Swissbit [S-56u datasheet](https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/6873/1052_S-56u_data_sheet.pdf), Rev 1.14, 2024-09-19;
  - [M.2 HAT+](https://www.raspberrypi.com/products/m2-hat-plus/);
  - [Raspberry Pi SSD 1 TB](https://www.raspberrypi.com/news/1tb-raspberry-pi-ssd-on-sale-now-for-70/), 2025-09-05;
  - [Geekworm UPS Scap 5V5A](https://www.cnx-software.com/2026/10/05/geekworm-ups-scap-5v5a-a-supercapacitor-ups-hat-for-raspberry-pi-5/), CNX Software, 2026-10-05;
  - [Waveshare UPS HAT (E)](https://www.waveshare.com/ups-hat-e.htm).
