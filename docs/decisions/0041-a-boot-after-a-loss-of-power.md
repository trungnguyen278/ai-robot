# 0041 — The reset flags tell a boot that follows a loss of power

- **Status:** Proposed
- **Date:** 2026-12-27
- **Amends:** [ADR-0025](0025-power-loss.md): what tells a boot that follows a power cut (decisions 2 and 7), and when the battery's power path is no longer optional (decision 10)

## Context

[ADR-0025](0025-power-loss.md) must tell a boot that follows a loss of power from a restart, so that a battery that sags never leads to an erase. It would ask the Pi 5's power controller (PMIC), whose answer the bootloader hides on the robot, as its note of 2026-12-16 found. It knew of no other sign. The sources read on 2026-12-27 name one:

| What the robot can read once it runs | What it says of a past brownout |
|---|---|
| `power_reset`, in the device tree | Nothing here. The bootloader "clears fatal PMIC events at power on and passes them on" there, but hides under and over voltage on a Pi powered through the 40-pin header, as the robot's is. |
| The PMIC's event register, `vcgencmd pmicrd 0x3018` | Nothing: it holds the events "latched since boot". Secure boot refuses it, and an engineer of Raspberry Pi says that it "may well get deleted". |
| The PMIC's ADC: `vcgencmd pmic_read_adc`, or Linux's `raspberrypi-pmic-hwmon` | Nothing: it gives the voltages of the moment, with no alarm and no history. |
| `get_throttled` | Nothing: under-voltage now, or since its bit was last cleared, which Linux does every 2 s. "The reset controller (RSTS) is the only state that survives a reboot" (2018). |
| `rsts`, in the device tree (`/proc/device-tree/chosen/bootloader/rsts`; `pm_rsts` in ADR-0025): that register, as the boot found it | **That the power was lost, not why.** Bit 12 is "the power-on reset flag", and bit 5, the watchdog's, "being set means there has been a reboot since power-on". |
| The journal of the boot before | **That the voltage sagged, if the board ran on for a moment.** Within 2 s of a supply below 4.63 V (±5 %), the kernel logs "Undervoltage detected!" as critical, and journald puts such a line on the disk at once. |

- **What `rsts` reads:** `0x1000` after a power-on, `0x1020` after the first restart, and `0x20` after each later one: a `reboot`, a panic or a watchdog's reset. The reporter of rpi-eeprom's issue 926 measured it on a Pi 5 with `BOOT_WATCHDOG_TIMEOUT`, which ADR-0025 sets, on a test build (`ca7e0523`) of the fix that the bootloader of 2026-11-16 then took in. An older bootloader gives 0 with that setting.
- **The count does not tell the two apart.** A healthy boot clears it, so the restart after one reads the same as a power-on: a robot whose reset did not run at its restart asks for it once more than it should.
- **A brownout may leave the board off,** which ADR-0025 does not cover, since no software runs then. A Pi 5 on a battery's 5 V, beside twelve servos, "needed a power cycle to come back" (2026-09-18). Its `power_reset` read `0x2`, under voltage, which proves little: that Pi is fed through its header, with a bootloader from before 2026-08-12, which may set the bit falsely. Two others stayed off for hours after they lost their power, until their owner cycled it, for a cause not proven (2026-08-13). The Compute Module 5's datasheet gives a likely reason: its power-up "begins after the 5 V rail is above 4.75 V and the PMIC_EN signal rises", and that signal, pulled up to the 5 V itself, is off under 0.4 V. A supply that sags and comes back without falling so far may bring no rise (inference: the Pi 5 has no such document).
- **The robot's 5 V can sag so,** by its [regulator's figures](../../hardware/components/pololu-d24v90f5.md) (inference): it needs 0.5 to 1.5 V more than it gives, and works down to about 4.2 V. A battery that stalled servos pull below about 6 V lowers the Pi's 5 V, and does not cut it.

## Decision

1. **A boot follows a loss of power when `rsts` has the power-on flag without the watchdog's:** `(rsts & 0x1020) == 0x1000`. That replaces both signs of ADR-0025, the PMIC's bit and the count's value:
   - the initrd's first step then starts the count again, whatever a brownout did to it (2);
   - an update's trial that such a boot follows was ended by a cut, not by a failure (2);
   - a robot whose reset record names an earlier boot asks again at such a boot, and stops with an error at any other (7).

   With neither flag, the count decides, as in ADR-0025. The robot's bootloader is to be that of 2026-11-16 or later, as every default release since 2026-11-23 is.
2. **The robot never acts on why its power went.** A cut and a brownout ask the same of it, so it reads neither `power_reset` nor the PMIC's events. Whoever looks for the cause reads the journal. Ubuntu's kernel has the driver that writes the line, `raspberrypi-hwmon`, and the image keeps it.
3. **A brownout must end in a cut, or in a board that starts again by itself.** If the Pi's measurement shows that the board stays off, the battery's power path ([hardware open issue 6](../../hardware/README.md)) becomes what the owner's requirement rests on: it cuts the Pi's 5 V before the regulator loses it, until that 5 V has fallen far enough for the board to start again, and gives it back once the battery can run the robot. Its purchase stays the owner's (ADR-0025, decision 11); without it, a robot that browned out waits for a person to cut its power and give it back, or to press its button, if the measurement shows that a press starts it.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Power the Pi through its USB-C port, where `power_reset` tells under voltage | It would add only why, on which nothing acts. |
| Read the PMIC's event register | The bootloader has cleared it before the robot starts. |
| The count alone | Above. No source says that a brownout clears it either. |
| A mark on the disk at each clean stop, whose absence tells a cut | A hang leaves none either. It takes a write at each start and stop, and the first step runs before the data partition is mounted. |
| The body's microcontroller cuts the Pi's 5 V when the Pi's heartbeat stays away | It needs the same switch as the power path. What drives that switch is settled with the microcontroller, which is not chosen yet ([ADR-0004](0004-pi-software-first.md)). |
| An RTC alarm kept a few minutes ahead while the robot runs, to wake a board that a brownout left off | It would also wake a robot whose owner held its button to force it off, which ADR-0025 rejects for a shutdown. No source says that it wakes a board in that state. |

Prior art: barebox's bootchooser, whose three attempts ADR-0025 follows, starts its counters again where `reset_attempts` holds `power-on`: "If a power-on reset (`$global.system.reset="POR"`) is detected", which is the processor's own reset reason (v2026.12.0). Raspberry Pi's desktop and Ubuntu's `pemmican` tell a person of a brownout from `power_reset & 0x2`, which a Pi on header power no longer gives.

## Consequences

- Positive:
  - One value, which stays readable for the whole boot, tells a loss of power from a restart, however the Pi is powered. The count and the PMIC did not.
  - A battery that sags until the board loses its power never leads to an erase, the risk that ADR-0025's first note names.
- Negative / accepted trade-offs:
  - That a brownout sets the power-on flag and clears the other is inferred from what they mean: both are the processor's, which loses its power. A halt that powers the board off, and its wake, should read so too, and neither is a failed boot. If the measurement shows otherwise for a brownout, the count decides alone, and that risk stands.
  - A sag that hangs the board without cutting its power ends in the watchdog's reset, and counts as a failed boot.
  - A restart that turns the board's power off and on may read as a cut. The bootloader made one after a fatal error of its own, by the board's global reset, until its release of 2026-12-15, not yet the default one, which takes a warm boot instead. With an older one, such a boot starts the count again, and the trial that it ended is tried once more.
  - A power-on whose boot the bootloader's own watchdog resets reads as a restart, as it does by the count: a trial then counts as failed, and a reset is finished by ADR-0025's sequence.
  - The journal's line may be missing: a fast fall leaves no time to write it.
- Follow-up:
  - on the Pi, its bootloader (2025-12-08) first updated: `rsts`, `count`, `arg1` and `power_reset` at each boot of ADR-0025's sequence; whether the board starts by itself when a supply that sagged, to several depths down to 0.4 V, comes back, and, where it does not, whether a press of its button starts it; and whether the journal has the kernel's line;
  - `rsts` where ADR-0025's follow-up reads the count: the initrd's first step, the RAUC backend's trial, and the reset adapter. The `pi5-platform` checklist's oldest bootloader moves with it;
  - if the board stays off, the power path's threshold, its hysteresis and how long it cuts, in hardware open issue 6, which names two regulators whose enable pin can make it.

## References

All read 2026-12-27.

- `raspberrypi/utils` at `c766eb3`: [`rpi-pmic`](https://github.com/raspberrypi/utils/blob/c766eb31efe79da8ad9043ca058351f3811f0382/rpi-pmic/rpi-pmic), what the PMIC keeps and what the bootloader does with it; [its pull request](https://github.com/raspberrypi/utils/pull/207), on `pmicrd` (timg236, 2026-07-28).
- [The Pi 5's EEPROM release notes](https://github.com/raspberrypi/rpi-eeprom/blob/21f50c3f080d2429ecb0d29f5a428ebb6c234dc8/firmware-2712/release-notes.md): 2026-06-17 (`pmicrd` with secure boot), 2026-08-12 (`power_reset`), 2026-11-16 (`rsts`), 2026-11-23 (that release made the default) and 2026-12-15 (the restart after a fatal error).
- [rpi-eeprom's issue 926](https://github.com/raspberrypi/rpi-eeprom/issues/926): the flags (popcornmix, 2026-11-13) and their values after each kind of reset (mtrimarchi, 2026-11-16). Their names, `PM_RSTS_HADPOR_SET` and `PM_RSTS_HADWRF_SET`: [`platform.h`](https://github.com/raspberrypi/linux/blob/rpi-3.6.y/arch/arm/mach-bcm2708/include/mach/platform.h).
- [raspberrypi/linux's issue 2367](https://github.com/raspberrypi/linux/issues/2367): `get_throttled`, its bits, and what survives a reboot (popcornmix, 2018-02-05 to 2018-02-14).
- Linux: [`raspberrypi-hwmon.c`](https://github.com/raspberrypi/linux/blob/ba32401d1a428be5a16e4900d03ec8334f8e5a42/drivers/hwmon/raspberrypi-hwmon.c), a module of Ubuntu's `linux-modules-7.0.0-1024-raspi` too; [`raspberrypi-pmic-hwmon`](https://github.com/torvalds/linux/commit/a2227d693bb80e4aed6e5f9293e4a8722db7ca8f), 2026-12-07.
- Raspberry Pi documentation: [power supply warnings](https://github.com/raspberrypi/documentation/blob/691dd2728542b8fe9942d92e195616a04547ee27/documentation/asciidoc/computers/raspberry-pi/power-supplies.adoc).
- Raspberry Pi's product documents: the [Compute Module 5's datasheet](https://pip-assets.raspberrypi.com/categories/944-raspberry-pi-compute-module-5/documents/RP-008180-DS-9-cm5-datasheet.pdf), release 5 of 2026-12-17 (sections 2.12.2 and 3.1, table 9, pin 99); [Extra PMIC features](https://pip.raspberrypi.com/documents/RP-004340-WP), release 1.1 of 2024-07-07, which names the PMIC's ADC and its temperature, and nothing of the past.
- systemd v259, [`journald.conf`](https://github.com/systemd/systemd/blob/v259/man/journald.conf.xml), `SyncIntervalSec=`.
- Boards that stayed off: [picrawler's pull request 17](https://github.com/rickhlx/picrawler/pull/17) (with its `docs/pi-config.md`: how that Pi is fed, and its bootloader; read again 2026-12-30) and [JTS's issue 2408](https://github.com/jaspercurry/JTS/issues/2408), both secondary.
- barebox v2026.12.0, [bootchooser](https://github.com/barebox/barebox/blob/v2026.12.0/Documentation/user/bootchooser.rst) and [reset reason](https://github.com/barebox/barebox/blob/v2026.12.0/Documentation/user/reset-reason.rst); [Raspberry Pi's desktop](https://github.com/raspberrypi-ui/wfplug-power/blob/0e7ab50699ec97b44730e4d554b92ad1509e85e3/src/power.c) (`check_brownout`); [`pemmican` 1.0.3](https://github.com/waveform80/pemmican/blob/v1.0.3/pemmican/power.py).
