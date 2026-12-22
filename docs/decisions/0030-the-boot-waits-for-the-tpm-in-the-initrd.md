# 0030 — The boot waits for the TPM in the initrd only, and for `tpm_wait` at most

- **Status:** Accepted.
  - The coordinator accepted it on 2026-12-22, after the review of #80 to #83, as the owner's project manager. It had asked for it on 2026-12-22, from finding 5 of the review of #76 to #78, and left the choice to the developer.
  - The technical choices were delegated.
- **Date:** 2026-12-22
- **Amends:**
  - [ADR-0026](0026-a-reset-clears-the-tpm.md): the image waits for the TPM's device in the initrd only, with `rd.systemd.tpm2_wait=1` where its note of 2026-12-22 has `systemd.tpm2_wait=1`, and for `tpm_wait`, 30 s, at most, where that note has `DefaultDeviceTimeoutSec=`; the running system never waits for it (decisions 1 and 2);
  - [ADR-0025](0025-power-loss.md): the image's configuration file also holds `tpm_wait`, and `health_deadline` also covers a boot whose TPM never comes (decisions 2 and 4).

## Context

- **What waits today.** ADR-0026's note of 2026-12-22 puts `systemd.tpm2_wait=1` on the kernel's command line, and the robot's service starts after `tpm2.target`. In systemd v259's sources:
  - `systemd-tpm2-generator` then adds `Wants=tpm2.target` to `sysinit.target`, which a target also orders after what it wants. `tpm2.target` wants, and comes after, `dev-tpm0.device` and `dev-tpmrm0.device`;
  - the job of a device that never comes ends after `DefaultDeviceTimeoutSec=`, 90 s (systemd.unit(5), `JobRunningTimeoutSec=`);
  - a key without `rd.` applies in the initrd and in the running system alike, one with it in the initrd only (`proc-cmdline.c`).
  - So each boot of a robot whose TPM is broken or missing waits 90 s before any normal service starts, with its screen dark. Once early boot's TPM step exists, with the generator in the initrd, it would wait twice: in the initrd, then again in the running system.
- **What needs the TPM before the robot's software:**
  - **early boot's TPM step,** in the initrd at every boot (ADR-0026, decision 2). It looks for the reset's mark, runs a reset, and turns the platform hierarchy off. It must know whether the TPM answers before the data partition is wiped, recreated or mounted, so the whole boot waits for it in any case. If it gave up on a TPM that is only slow, an update's trial in that boot would fail (decision 3 there), and the platform hierarchy would stay on until the next boot;
  - [ADR-0015](0015-set-up.md)'s follow-up, a data partition encrypted with a key that the TPM seals, would open in the initrd too, after the same wait. It is not designed yet;
  - **nothing else.** systemd's own TPM services run only from a measured UKI (`ConditionSecurity=measured-uki` on `systemd-tpm2-setup-early`, `systemd-pcrphase` and `systemd-pcrlock-make-policy`), which the Pi does not boot. The image has no `crypttab`, LUKS, `systemd-creds` or pcrlock policy.
  - **In the running system, only the robot needs it,** and it tries again to open its identity until the TPM answers (ADR-0026, the note of 2026-12-22).
- **How long a TPM that works takes to come,** in Linux v7.0:
  - the kernel adds `/dev/tpm0` and `/dev/tpmrm0` only once it has started the TPM (`tpm_chip_register`: `tpm_chip_bootstrap`, then `tpm_add_char_device`);
  - it sends seven commands first. `tpm2_probe`'s GET_CAPABILITY, in `tpm_tis_core_init`, tells a TPM 2.0 from a TPM 1.2. After a power-on, no firmware has started the TPM: `tpm2_auto_startup` then sends SELF_TEST; on `TPM_RC_INITIALIZE`, the answer of a TPM that is not started, STARTUP and SELF_TEST again; then GET_CAPABILITY twice, for its table of commands. Last, `tpm_get_pcr_allocation` sends GET_CAPABILITY;
  - the kernel's table of "the maximum amount of time the chip is expected by kernel to take" (`tpm2_ordinal_duration_map`) gives these seven 9.75 s together: 3 s for each SELF_TEST, 750 ms for STARTUP and for each GET_CAPABILITY;
  - the kernel's limits set no bound to the wait, though. `tpm2_probe` goes out before the kernel knows that the TPM is a 2.0, so TPM 1.2's fallback limit, 120 s, applies to it (`tpm1_calc_ordinal_duration`). A TPM 2.0's command may also wait up to 750 ms for its locality and up to 4 s for the TPM to be ready (`timeout_a`, `timeout_b`). And the kernel sends a command again while the TPM answers `TPM_RC_RETRY` or `TPM_RC_TESTING`, with pauses that add up to 2.54 s (`tpm_transmit`: 20 ms, doubled while under 2 s), each send with its whole limit. These limits stop a TPM that fails; they do not say how long one that works takes;
  - Ubuntu's kernel builds no HMAC sessions (`CONFIG_TCG_TPM2_HMAC` off), which would add commands. Its TPM driver, `tpm_tis_spi`, is built in, and the Pi 5's SPI controller, RP1's DesignWare `snps,dw-apb-ssi`, comes from the module `spi-dw-mmio`, which the initrd must hold;
  - the SLB 9672's datasheet gives no time for these commands, and no TPM is on hand to measure them.
- **Prior art for bounding one device's wait:** dracut 110 bounds its wait for the root device with a drop-in on that device's unit, `JobTimeoutSec=` and `JobRunningTimeoutSec=`, from `rd.timeout` (`rootfs-generator.sh`). Raspberry Pi's A/B images set `rd.timeout=60` (ADR-0025).

## Decision

1. **Only the initrd waits for the TPM:** the image puts `rd.systemd.tpm2_wait=1` on the kernel's command line, where ADR-0026's note has `systemd.tpm2_wait=1`.
   - The initrd holds the generator, `tpm2.target`, the TPM's drivers and decision 2's drop-in:
     - dracut's `tpm2-tss` module, for the generator and `tpm2.target`. It is opt-in (its `check` returns 255) and needs the `tpm2` binary, so the image names it (`add_dracutmodules+=`) and installs tpm2-tools;
     - `spi-dw-mmio`, the SPI controller's module;
     - the drop-in, named with `install_items+=` (dracut.conf(5)). Only the initrd waits, so a drop-in in the root file system alone bounds nothing, and the initrd would wait 90 s.
   - Early boot's TPM step orders itself after `tpm2.target`, and does not pull it in, as systemd.special(7) asks of "early boot programs that intend to access the TPM2 device".
   - The running system's generator then adds no wait: the TPM's device is there already, or the firmware reports no TPM (`tpm2-generator.c`, when the key is not set).
   - The robot's service keeps `After=tpm2.target`. It orders the robot after a TPM that udev found, and pulls nothing in.
2. **The wait lasts `tpm_wait` at most, 30 s.** A drop-in on `dev-tpm0.device` and `dev-tpmrm0.device` sets their `JobTimeoutSec=` and `JobRunningTimeoutSec=` to it, as dracut does for the root device. The value is in the image's configuration file (ADR-0025's follow-up), with its reason:
   - the kernel's limits give no floor to derive it from (Context). 30 s is about three times the 9.75 s that the kernel expects a TPM 2.0 that works to take at most for the seven commands of its start. That leaves room for loading the SPI controller's module, for the waits for locality and readiness, and for a few commands sent again;
   - the Pi checks it: over many boots, the slowest TPM comes within a third of `tpm_wait`, or `tpm_wait` grows, and `health_deadline` with it ([the module's notes](../../hardware/components/letstrust-tpm.md));
   - shorter, a TPM that is only slow would count as one that does not answer, and an update's trial in that boot would fail;
   - longer only delays a robot whose TPM is broken. That robot is out of service anyway (ADR-0026, 7's table).
   - Once that time is up, systemd cancels the device's job, and the boot goes on: `tpm2.target` only wants the device (systemd.unit(5)).
3. **What a broken or missing TPM costs at boot:** `tpm_wait`, once, in the initrd, with the screen dark, at each boot.
   - Then the robot starts, says that a part inside it is not responding, and tries again to open its identity (ADR-0026).
   - A TPM that comes later in that boot is the robot's to open. Early boot's step sees it only at the next boot.
4. **`health_deadline` also covers `tpm_wait`.** It counts from the kernel's start, the initrd included (ADR-0025, decision 3), so the longest healthy boot includes one whose TPM never comes. Shorter, each boot of a robot with a broken TPM would count as failed, and could fall back, then reach the erase.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keep `systemd.tpm2_wait=1`, with systemd's 90 s | A broken TPM costs 90 s at each boot, where only the robot needs the TPM, and it tries again by itself; and twice, once the initrd holds the generator. |
| No wait at all | Early boot's step would run before a TPM that is only slow, and take it for one that does not answer: an update's trial would fail in that boot, and the platform hierarchy would stay on until the next one. |
| The step waits for the device by itself, with a deadline of its own | The same wait, in code of our own. `tpm2.target` is systemd's synchronization point for it, and a drop-in bounds it as dracut bounds the root device. |
| `DefaultDeviceTimeoutSec=` in the initrd | It would also bound every other device that the initrd waits for, such as the root device, which `rd.timeout` bounds. |
| `rd.timeout` for the TPM too | One setting for two waits that end differently. Without its root device, the boot fails and restarts (ADR-0025); without its TPM, it goes on. The TPM's wait is worth keeping short; the root's is not. |
| A few seconds, near the time a TPM usually takes | Not measured: no TPM is on hand. The kernel expects up to 9.75 s for its start, and the Pi checks that the slowest boot stays within a third of `tpm_wait`. |

## Consequences

- Positive:
  - a broken or missing TPM costs at most 30 s at each boot, once, where it cost 90 s, and would have cost it twice;
  - the wait is where the TPM is needed, and its bound is a value with a reason, not systemd's default;
  - the running system starts the robot's screen without waiting for the TPM.
- Negative / accepted trade-offs:
  - each boot of a robot whose TPM is broken stays dark for 30 s, then shows that the robot is out of service;
  - a TPM that takes longer than 30 s to come counts as one that does not answer, in early boot, and its platform hierarchy stays on until the next boot.
- Follow-up:
  - the image: `rd.systemd.tpm2_wait=1`; in the initrd, dracut's `tpm2-tss` module, with tpm2-tools installed, `spi-dw-mmio` and the drop-in; and `tpm_wait` in its configuration file with its reason;
  - early boot's TPM step: `After=tpm2.target`, without `Wants=`;
  - on the Pi, once the module is fitted: the checks in [the module's notes](../../hardware/components/letstrust-tpm.md);
  - ADR-0015's encrypted data partition, when it is designed, waits for the same target.

## References

- systemd v259, read 2026-12-22: [`tpm2-generator.c`](https://github.com/systemd/systemd/blob/v259/src/tpm2-setup/tpm2-generator.c) and [systemd-tpm2-generator(8)](https://github.com/systemd/systemd/blob/v259/man/systemd-tpm2-generator.xml); [`tpm2.target`](https://github.com/systemd/systemd/blob/v259/units/tpm2.target) and [systemd.special(7)](https://github.com/systemd/systemd/blob/v259/man/systemd.special.xml); [systemd.unit(5)](https://github.com/systemd/systemd/blob/v259/man/systemd.unit.xml), `JobTimeoutSec=`; [systemd-system.conf(5)](https://github.com/systemd/systemd/blob/v259/man/systemd-system.conf.xml), `DefaultDeviceTimeoutSec=`; [`proc-cmdline.c`](https://github.com/systemd/systemd/blob/v259/src/basic/proc-cmdline.c); the units [`systemd-tpm2-setup-early.service.in`](https://github.com/systemd/systemd/blob/v259/units/systemd-tpm2-setup-early.service.in), [`systemd-pcrphase.service.in`](https://github.com/systemd/systemd/blob/v259/units/systemd-pcrphase.service.in) and [`systemd-pcrlock-make-policy.service.in`](https://github.com/systemd/systemd/blob/v259/units/systemd-pcrlock-make-policy.service.in).
- dracut 110, read 2026-12-22: [`73tpm2-tss/module-setup.sh`](https://github.com/dracut-ng/dracut-ng/blob/110/modules.d/73tpm2-tss/module-setup.sh), [`77dracut-systemd/rootfs-generator.sh`](https://github.com/dracut-ng/dracut-ng/blob/110/modules.d/77dracut-systemd/rootfs-generator.sh) and [dracut.conf(5)](https://github.com/dracut-ng/dracut-ng/blob/110/man/dracut.conf.5.adoc) (`add_dracutmodules+=`, `install_items+=`).
- Linux v7.0, read 2026-12-22: [`tpm-chip.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/char/tpm/tpm-chip.c), [`tpm2-cmd.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/char/tpm/tpm2-cmd.c), [`tpm-interface.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/char/tpm/tpm-interface.c), [`tpm1-cmd.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/char/tpm/tpm1-cmd.c), [`tpm_tis_core.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/char/tpm/tpm_tis_core.c), [`include/linux/tpm.h`](https://github.com/torvalds/linux/blob/v7.0/include/linux/tpm.h) and [`spi-dw-mmio.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/spi/spi-dw-mmio.c).
- Ubuntu's kernel for the Pi, tag Ubuntu-raspi-7.0.0-1022.22, read 2026-12-22: [`debian.master/config/annotations`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.master/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22) (`CONFIG_TCG_TIS_SPI`, `CONFIG_TCG_TPM2_HMAC`, `CONFIG_SPI_DW_MMIO`), which [`debian.raspi/config/annotations`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.raspi/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22) includes.
- raspberrypi/linux, branch rpi-6.12.y, read 2026-12-22: [`rp1.dtsi`](https://github.com/raspberrypi/linux/blob/rpi-6.12.y/arch/arm64/boot/dts/broadcom/rp1.dtsi), the SPI controllers.
- [OPTIGA TPM SLB 9672 data sheet](https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/7160/SLB9672XU20FW1612XTMA1.pdf), revision 1.1, 2023-04-27: section 5.5, Timing, gives no command's time.
- The review of #76 to #78, finding 5, and the review of #80 to #83, findings F81-1 and F81-2 (the coordinator's notes, 2026-12-22).
