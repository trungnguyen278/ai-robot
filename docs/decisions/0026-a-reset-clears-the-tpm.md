# 0026 — A reset always ends with a new identity: the TPM cleared by early boot, or the clear owed

- **Status:** Accepted.
  - The coordinator accepted it on 2026-12-15, as the owner's project manager, and chose its direction: a reset keeps its promise of a new identity, which the owner asked for.
  - The technical choices were delegated.
- **Date:** 2026-12-15
- **Amends:**
  - [ADR-0025](0025-power-loss.md): a reset also leaves a mark in the TPM, or else in a file on the partition that holds `autoboot.txt`, and early boot finishes a reset whose mark it finds; the reset wipes the data partition before it clears the TPM, with platform authorization, and its request stays set until it is done; where the data partition would be recreated, the reset runs instead if the request, a mark or a reset record is there (decisions 2, 6 and 7); a boot that keeps a reset record is never healthy, nor is one of a robot that is not set up whose TPM step left no result, and an update's trial is healthy only if that step ran, the TPM answered and the identity opened (decision 3); a clear that still fails at the sequence's third step is owed, and the robot stays out of service (decision 7);
  - [ADR-0023](0023-factory-reset.md): a reset begins with an index in the TPM, before its record (decision 4, step 1); early boot wipes the data partition, then clears the TPM with platform authorization (decision 6 and the follow-up); a clear that keeps failing no longer holds back the wipe: the robot is erased, and stays out of service until the clear succeeds (the consequences)
- **Amended by:**
  - [ADR-0027](0027-trials-rehearse-the-reset.md): an update's trial also rehearses the reset's path, short of the clear, and a release whose rehearsal fails is tried again, without it, only if the release in use fails it too; a trial counts the TPM, the rehearsal and the identity only if the TPM answered in the boot that installed the release, so that a robot that is set up and whose TPM, or its reset line, has failed still takes updates (decision 7 and the consequences); `clear-owed` says whether an older note could remain beside it, and after a clear, early boot leaves a note on the new data partition that cancels only a `clear-owed` from before the clear, whether or not its partition can be read (decisions 1, 3 and 6); what never changes from one release to the next also covers the note, what `clear-owed` holds and the rehearsal's file, `tpm-rehearse` (the note of 2026-12-16);
  - [ADR-0030](0030-the-boot-waits-for-the-tpm-in-the-initrd.md): the image waits for the TPM's device in the initrd only, with `rd.systemd.tpm2_wait=1`, and for `tpm_wait`, 30 s, at most, where the note of 2026-12-22 has `systemd.tpm2_wait=1` and `DefaultDeviceTimeoutSec=`; the running system never waits for it (decisions 1 and 2)
- **Revised:** 2026-12-16, for the second review of #72: what early boot and the robot share, and three details; no new decision. And 2026-12-22, for the review of #75: the robot tries its identity again, so the out-of-service state of 7's table lasts until the TPM answers, without a restart (last below).
  - **A reset record that cannot be read, or is not a record, is none for the TPM step too** (2 and 3), as it is for the robot, which logs it and "starts no reset" (`reset_record.py`). The step thus runs the reset for a mark beside a damaged record. Otherwise the robot would start, find the index, and stay out of service at every boot, never wiped.
  - **What early boot and the robot share never changes from one release to the next,** since a slot's early boot may finish a reset that the other slot's release began:
    - **the reset record:** at the path that the configuration gives (`ports.factory_reset.systemd.record`), in the home of the robot's user on the data partition, and that user's file. It is a JSON object whose `resetting` is `true`, with nothing besides but `boot`, a string. Early boot writes it without `boot`;
    - **the reset's index:** the handle `0x01800101`, after the identifier's, with the attributes of decision 1, in the configuration that the robot and the image both read. TCG's registry leaves the owner's range, `0x01800000` to `0x01BFFFFF`, to "OS or application specific usages", and lists no known use there ([Registry of Reserved TPM 2.0 Handles and Localities](https://trustedcomputinggroup.org/wp-content/uploads/Registry-of-Reserved-TPM-2.0-Handles-and-Localities-Version-1.2-Revision-1.00_pub.pdf), version 1.2, tables 2 to 4, read 2026-12-16);
    - **the step's result,** at the path that the image's configuration gives (6).
  - **Details:**
    - a program that may open the TPM's device can also define the reset's index, with the owner's empty authorization, and so have the next boot wipe the robot. Access to the device protects against that too (the consequences);
    - a robot that is not set up and whose TPM does not answer has run no reset, so its screen does not say that a reset could not finish. It says that set-up cannot start, because a part inside the robot does not answer; that cutting its power and giving it back tries again; and that it needs service if this stays (7's table);
    - a robot that is not set up and whose step leaves no result in either slot restarts for ever, with set-up closed: each boot fails, and the sequence goes round its three steps. Only a faulty factory image gets there, since a trial without a result falls back. Service writes a new image to its card (7's table).
  - **2026-12-22: the robot tries again to open its identity.** This changes 7's table: a robot whose TPM does not answer is out of service until the TPM answers, in this boot or a later one, where the table says "until a boot in which the TPM answers".
    - It waits longer after each attempt, up to a bound (`[app]`, `reopen_first` and `reopen_max` in `software/config/base.toml`). Once the identity opens, a robot that is set up connects to its cloud, and one that is not opens its set-up.
    - Each attempt is a whole opening, and what 6 asks holds at each: the adapter looks for the reset's index, and set-up opens only if the result says that the file is not there either.
    - An update's trial is judged by the step's result as before (7, and [ADR-0027](0027-trials-rehearse-the-reset.md)). 7 also fails a trial in which the robot did not open its identity, which, with the attempts, is no longer known at once: ADR-0025's health check sets when the trial is judged.
    - The image asks systemd to wait for the TPM's device, with `systemd.tpm2_wait=1` on the kernel's command line, and the robot's service starts after `tpm2.target`. The wait is bounded by `DefaultDeviceTimeoutSec=` ([the module's notes](../../hardware/components/letstrust-tpm.md)), so nothing here makes a boot wait for a person (ADR-0025).
    - The robot's words are "is not responding" where the notes above say "does not answer".

## Context

- **The promise.** After a factory reset, the robot is a new device: a new key and a new identifier ([ADR-0023](0023-factory-reset.md); [ai-platform ADR-0015](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0015-factory-reset.md), decision 4; PRIV-6: "A factory reset **MUST** erase the robot's credentials"). It matters most for a robot reset offline: its old home still lists it, so a robot that kept its old key would still be that home's robot, in a new owner's hands.
- **What ADR-0025 left open:**
  - a reset whose TPM clear keeps failing reaches the sequence's third step, which recreates the data partition without clearing the TPM. The robot would then open set-up as if it were new, with its old identity;
  - the same happens to a reset whose request never takes effect;
  - ADR-0023 asks for "an authorization that is not kept on the data partition", and names none.
- **Who may clear a TPM 2.0** (TCG's Library, Part 3, revision 1.59):
  - `TPM2_Clear` takes platform or lockout authorization (24.6). It replaces the storage primary seed, from which the robot's key is derived, and deletes the owner's NV indices, which hold its identifier.
  - `TPM2_ClearControl` can forbid it. Lockout authorization may only forbid it; platform authorization may also allow it again (24.7).
  - An index that the owner's authorization created goes with the clear. One that the platform created has `TPMA_NV_PLATFORMCREATE`, and stays (24.6, 31.3).
  - A power cut that interrupts a write to an index may lose that index, and no other (Part 1, 37.7).
  - Platform authorization is empty after each TPM reset, for the platform's firmware to use first. `TPM2_HierarchyControl` turns the platform hierarchy off, and only the TPM's next `_TPM_Init` turns it on again (24.2; Part 1, "phEnable").
- **On a PC, the firmware uses it, then closes it.** TCG's firmware profile (1.06, 8.3.3) has the platform issue a `_TPM_Init` at power-on, and its clause 11 has the firmware either "Disable the platform Hierarchy" or "change platformAuth to a high entropy value prior to executing 3rd party code". coreboot has both commands (`tlcl2_force_clear`, `tlcl2_disable_platform_hierarchy`), and its `vb2ex_tpm_clear_owner` clears the TPM for ChromeOS's verified boot.
- **On the Pi 5, nobody does** (sources read 2026-12-15):
  - Raspberry Pi's documentation and its bootloader's repository, release notes included, never name a TPM. Linux's TPM driver sends no command with platform authorization. The hierarchy is thus open, with an empty authorization, to whatever may open the TPM's device.
  - **A restart may not reset the TPM.** The module wires the chip's `RST#` to GPIO24, where a PC wires it to its own reset ("typically connected to the PCIRST# signal of the host", SLB 9672 datasheet). Neither the overlay nor the driver drives it, and no source says that a reboot cuts the header's 3.3 V. A hierarchy turned off would then still be off in the next boot, the one that must clear.
- **Physical Presence does not stand in the way, as far as the sources go.** A TPM may ask for it on these three commands. TCG's PC Client TPM profile (1.05, 4.4) does not require a TPM to have it, and makes the three commands mandatory. Infineon's own examples, tested on a Pi with the chip's predecessor, clear with platform authorization alone. The SLB 9672's datasheet does not mention it, so its own list is to be read on the Pi (follow-up).

## Decision

A reset leaves a mark in the TPM itself, which only the TPM's clear removes. Early boot acts as the platform's firmware: it finishes a reset whose mark it finds, clears the TPM with platform authorization, then closes the platform hierarchy. If the TPM cannot be cleared, the robot is erased but stays out of service.

1. **The TPM records that a clear is owed: the reset's index.** It is an NV index under the owner hierarchy. `TPM2_Clear` deletes it in the command that replaces the seed, so it is there from the reset's beginning until the TPM has been cleared. No step of ours removes it.
   - **The robot defines it as the reset's first act,** before the reset record (ADR-0023, decision 4, step 1). A cut at any later moment thus finds it. Early boot defines it too, before it wipes anything, if it is not there (3). An index that is already there counts as defined.
   - **Its attributes:** an ordinary index of one byte, next to the identifier's (`0x01800100`), that the owner may read and write, with `TPMA_NV_NO_DA`. It is created with the owner's authorization, which is empty, even by early boot: an index that the platform creates must have `TPMA_NV_PLATFORMCREATE`, and would survive the clear.
   - **That it exists is all that counts.** It is never written, since a TPM may lose an index whose write a power cut interrupts. `TPM2_NV_ReadPublic` finds it, with no authorization.
   - **Only if the TPM refuses the index, or does not answer,** the robot goes on with its record alone, and early boot writes a file instead, `clear-owed`, on the partition that holds `autoboot.txt`, as ADR-0025 writes there (7): a check, a temporary file, an fsync and a rename. An install and a commit leave it as it is.
   - Below, **the mark** is the index, or that file.
2. **The TPM step runs in the initrd at every boot:** after the count step (ADR-0025, decision 2) and the data partition's check, and before that partition is wiped, recreated or mounted for use.
   - **It runs the reset (3) if:**
     - the request is set (ADR-0025, decision 7);
     - or there is a mark, and the data partition, mounted read-only, shows no reset record;
     - or the data partition would be recreated, and there is a request, a mark or a record. A recreation with none of them stays what it was: a repair, which keeps the identity.
   - **A record with no request lets the robot start,** with or without a mark. It goes on with its reset by itself, since it may still have to leave its home (ADR-0023, decision 5).
   - **At every boot,** the step ends by turning the platform hierarchy off, if it is on: `TPM2_HierarchyControl(platform, platform, NO)`. Nothing in the running system can then use platform authorization, as on a PC.
3. **The reset, in this order.** After a cut at any point, the next boot finds the mark, the record or the request, and the reset goes on.
   1. **Reset the TPM:** with the TPM's driver unbound, pull `RST#` (GPIO24) low for longer than the datasheet's warm reset (2 µs), then high, and bind the driver. It finds the TPM not started, and sends `TPM2_Startup(CLEAR)`.
   2. **Make sure of the mark** (1). If neither the index nor the file can be made, the boot fails, and nothing is wiped.
   3. **Wipe the data partition,** and put a reset record on the new one.
   4. **Clear the TPM:** `TPM2_ClearControl(platform, NO)`, then `TPM2_Clear(platform)`. The index goes with the old seed. Platform authorization takes away each refusal that a lockout authorization meets: one that does not match, one in lockout, and a clear that was forbidden. What remains is a TPM that is broken or missing, or that does not reset.
   5. **Delete `clear-owed`, if it is there, and the record, then clear the request.** If one of these fails, the boot fails rather than go on: a robot never opens set-up with something that would wipe it later. Otherwise the same boot goes on to set-up, as a new robot.
   - **The wipe now comes before the clear.** ADR-0025 cleared first because the reset's only lasting trace was on the data partition. The mark outlasts the wipe, so the clear can be the act that ends the reset.
   - **Why the new partition gets a record:** no clause that we found says that a power cut during `TPM2_Clear` leaves either all or nothing done. If it took the index and left the seed, the record makes the robot ask for its reset again.
   - **If the clear fails while the request is set,** in the sequence's first two steps, the boot fails, and counts. The request stays, so the next boot tries again, and the other slot gets its turn. A wipe that fails always fails the boot.
   - **The sequence's third step recreates the data partition,** so it runs the same reset. With both slots marked good, it comes at the latest at boot `slot_after` + 2, unless a power cut starts the count again.
4. **A boot in which the robot keeps a reset record is never healthy,** so it never clears the count. ADR-0025's rule stands: the robot asks again after a power cut, and otherwise stops with an error. Both now lead to the sequence's third step, which finishes the reset.
5. **A clear that still fails at the third step is owed,** and so is one that fails with no request set. The previous owner's data is gone by then. The step deletes the record, clears the request and leaves the mark, and the robot starts out of service. **Every later boot finds the mark alone, and runs the reset again** (2), until the clear succeeds.
6. **While a clear is owed, the robot is out of service.** The old key is still in the TPM, so PRIV-6 ("**MUST** erase the robot's credentials") is not met yet: that is why.
   - **It may** start, be healthy, show its screen, sleep, and turn off. Being healthy, it does not restart by itself again and again, and does not go on to the other slot.
   - **It may not** open its identity, not even to read its identifier. So there is no set-up, no Bluetooth advertising, no registration, no cloud link, no update and no `ai-robot provision`. Its settings stay closed, as during a reset.
   - **Its screen says** that the reset could not finish, that cutting its power and giving it back tries again, and that it needs service if this stays.
   - **How it knows:**
     - the robot's TPM adapter looks for the index itself. If the index is there, the adapter opens the identity only for a robot that keeps a reset record, which may still have to leave its home;
     - the TPM step leaves its result in `/run`, and the image's configuration says where. It adds what the robot cannot see: whether `clear-owed` is there;
     - set-up opens only if the TPM answers, the index is not there, and the result says that the file is not there either. If the partition that holds the file cannot be read, a robot that is not set up counts the clear as owed;
     - a robot that runs from its repository has neither the step nor the setting. Its reset clears no TPM and defines no index (ADR-0023, the `files` adapter).
7. **No release puts robots that are set up out of service: its trial falls back first** (ADR-0014, decision 2). The step writes its result before it sends the TPM anything, saying that the TPM does not answer, and brings it up to date at the end. A missing result thus means that the step did not run, never that the TPM is broken.

   | Boot | No result | The TPM does not answer |
   |---|---|---|
   | **An update's trial** | Not healthy: the next boot returns to the previous slot | The same. So too if the robot did not open its identity, or if a clear is owed |
   | **Any other boot, robot set up** | Healthy, and logged. A robot that owes a clear is never set up, and the adapter looks for the index itself | Healthy, without its identity, so without the cloud |
   | **Any other boot, robot not set up** | Set-up stays closed, and the boot is not healthy. The sequence goes to the other slot, and its third step erases nobody's data | Healthy, with set-up closed: out of service until a boot in which the TPM answers |

   - **A robot is set up here** if its data partition holds what a set-up wrote, even if its home has removed it since ([ADR-0022](0022-a-removed-robot-keeps-its-data.md)). A clear is owed only after a wipe, and set-up stays closed until it is done, so such a robot owes none.
   - **A TPM that does not answer thus never fails an ordinary boot.** Failing it would end in an erase, against ADR-0025's decision 3. The step waits for the TPM for a bounded time, from the configuration.
   - **An update's trial** is a boot through tryboot of a slot that is not marked good: an install deletes its target's mark, and the sequence's fallback only goes to a slot that has one (ADR-0025, decision 2).

## Alternatives considered

| Alternative | Why not |
|---|---|
| `TPM2_Clear` with lockout authorization | Left empty, anything that may open the TPM's device can clear it. Set, it must be kept somewhere that survives a wipe, and it fails if it does not match, in lockout, or once the clear is forbidden. |
| systemd's `systemd-tpm2-clear.service` | It asks the firmware, through ACPI's Physical Presence Interface (`/sys/class/tpm/tpm0/ppi/request`). The Pi has none. |
| Platform authorization, with the hierarchy left open | TCG's firmware profile closes it to later software. Any program that may open the TPM's device could take it with an authorization of its own, or keep in it an NV index that `TPM2_Clear` does not delete, and so carry data past a reset. |
| Counting on the restart to reset the TPM | No source says that it does. If it does not, each boot's closed hierarchy makes the next boot's clear fail. |
| Pulling `RST#` at every boot | A boot with no reset to run needs no open hierarchy, and a part reset for nothing can only add faults. |
| A halt with the RTC's alarm in place of the reset's restart, to cut the TPM's power | Whether the request's register survives it is not known, and the third step has no such restart before it. |
| Only a file to say that a clear is owed, on the partition that holds `autoboot.txt` | This ADR's first answer. A repair of that partition (`fsck.vfat -a`) or a new image on the card drops it, and a cut can fall between the clear and its removal. It stays as the fallback. |
| The request's service defines the index, once the robot has left its home | Until then, only the data partition would say that a reset began. A cut that damaged it beyond repair would bring the robot back with its old identity. |
| An index created by the platform | `TPM2_Clear` does not delete it. |
| A missing result counts as an owed clear | A release whose initrd leaves none would be healthy, commit itself, and put every robot out of service, with no update to repair it. |
| After `slot_after` failed boots, clear the request and recreate the data partition | The first answer to the review of #68. A robot whose clear failed would open set-up with its old identity. |
| Never wipe while the clear fails | The previous owner's data would stay, on a robot that restarts for ever. |
| A new identity beside the old one: another template for the key, and a new identifier | `TPM2_Clear` alone changes the seed. The old key could still be derived by whoever has the owner's authorization. |

## Consequences

- Positive:
  - A reset ends in one of two ways: a new robot, or an erased one that says it needs service. No power cut alone, at any step, leads to set-up with the old identity.
  - The mark survives a repair of either partition and a new image on the card, whose early boot finishes the reset.
  - No secret is kept for the clear.
  - The running system can no longer use the platform hierarchy.
- Negative / accepted trade-offs:
  - A robot with a broken TPM is out of service after a reset, though its other parts work. It could not speak to the cloud without its TPM either. If it is set up, it takes no update: each trial falls back.
  - **Three gaps remain,** each of several faults together. In each, the robot opens set-up with its old identity:
    - the TPM refuses the index, or does not answer, and a power cut before early boot has written `clear-owed` leaves the data partition too damaged to show its record, so it is recreated as a repair. A TPM may not refuse for want of indices: TCG's profile asks for at least 68;
    - a clear is owed by the file alone, for the same reason, and a repair of the vfat partition, or a new image on the card, drops the file before the TPM takes the index. Service must clear such a robot's TPM, or replace it, before it writes the card;
    - a power cut during `TPM2_Clear` takes the index and leaves the seed, if the chip allows that, and also damages the new data partition, with its record.
  - A cut between the index and the record, two writes in a row, finishes the reset without leaving the home. The robot stays in its old home's list, as after an offline reset, but its screen did not say so.
  - If neither mark can be made, nothing is wiped, and the robot restarts for ever, with set-up closed.
  - While a clear is owed, each boot wipes the data partition again, and the journal with it.
  - Each boot waits for the TPM's driver, and `health_deadline` covers that wait.
  - The owner's and the lockout's authorizations stay as they are, empty: a program that may open the TPM's device can still clear it, and so destroy the identity, or delete the reset's index. This decision does not change that; access to the device is what protects both.
  - Whoever is root on the robot can pull GPIO24 and open the hierarchy again. Root can erase the robot anyway.
- Follow-up:
  - the image, with ADR-0025's:
    - the TPM step in the initrd, with `tpm2-tools`, and its one reset for the request, the mark and the third step;
    - the modules that reach the TPM, all built as modules by Ubuntu: the SPI controller's (`spi-dw-mmio`, with `spi-dw`) and the TPM's (`tpm_tis_spi`);
    - a tool that drives GPIO24 through the kernel's GPIO character device, such as libgpiod's `gpioset`. The RP1's pin controller is built into Ubuntu's kernel for the Pi;
    - `clear-owed`, and the result in `/run`;
  - the robot:
    - the reset's beginning defines the index, and the TPM's adapter looks for it and reads the result. One definition of the index serves the robot and the image;
    - the app starts without its identity when the TPM does not answer. Today it stops, since it opens every adapter before its modules;
    - it starts out of service while a clear is owed, and the screen has its scene;
    - the health check follows decisions 4 and 7;
  - **on the development Pi, once the TPM module is there** (it is proposed, not bought), and before the image's TPM step is built. If the first, the third or the fourth does not hold, this decision is taken again:
    - read the chip's Physical Presence list, `tpm2_getcap pp-commands`: none of the three commands may be on it;
    - turn the hierarchy off, then `reboot`, then read `phEnable` (`tpm2_getcap properties-variable`): it shows whether a restart resets the TPM;
    - unbind the driver, pull GPIO24, bind the driver, and read `phEnable` again: it must be on;
    - define the index as the owner, cut the power, and find it there; then clear, and find it gone;
    - with the power-cut rig (ADR-0025, decision 9), cut the power during `TPM2_Clear`, and see whether the index ever goes without the key: the record (3) is there for that;
  - tests of the image, with a software TPM, and one that fails:
    - a cut between any two steps of the reset, and between the index and the record: each ends as a new robot;
    - the clear that fails at each step of the sequence, then succeeds at a later boot;
    - the request that was never set, and a data partition recreated with the index alone;
    - a TPM that refuses the index, and the file that cannot be written or removed;
  - tests of the health check and of set-up, one for each case of decision 7:
    - an update's trial with no result, with a TPM that does not answer, with an identity that does not open, and with an owed clear: each falls back;
    - a robot that is set up, with no result, and with a TPM that does not answer: each boot is healthy, and the count is cleared;
    - a robot that is not set up, with no result: set-up stays closed, and the sequence goes to the other slot;
    - a robot that is not set up, with a TPM that does not answer: the boot is healthy, and set-up stays closed.

## References

All read 2026-12-15.

- TCG, [TPM 2.0 Library, Part 3: Commands](https://trustedcomputinggroup.org/wp-content/uploads/TCG_TPM2_r1p59_Part3_Commands_pub.pdf), revision 1.59:
  - 24.2 `TPM2_HierarchyControl`; 24.7 `TPM2_ClearControl`, "Platform Authorization may be used to SET or CLEAR disableClear"; 26.2 `TPM2_PP_Commands`;
  - 24.6 `TPM2_Clear`, "delete any NV Index with TPMA_NV_PLATFORMCREATE == CLEAR", in the list that also replaces the seed;
  - 31.3 `TPM2_NV_DefineSpace`, "If platformAuth/platformPolicy is used for authorization, then TPMA_NV_PLATFORMCREATE shall be SET"; 31.6 `TPM2_NV_ReadPublic`, "no authorization is required to read this data".
- TCG, [TPM 2.0 Library, Part 1: Architecture](https://trustedcomputinggroup.org/wp-content/uploads/TCG_TPM2_r1p59_Part1_Architecture_pub.pdf), revision 1.59: 19.3 on Physical Presence, which a TPM may ask for only with platform authorization; 37.7, "A TPM is not required to maintain the integrity of the data in an NV Index if a power loss interrupts the write"; and "When phEnable is CLEAR, a _TPM_Init is required to SET it".
- TCG, [PC Client Platform TPM Profile](https://trustedcomputinggroup.org/wp-content/uploads/PC-Client-Specific-Platform-TPM-Profile-for-TPM-2p0-v1p05p_r14_pub.pdf), version 1.05, revision 14: 4.4, "Physical Presence is not required for a PC Client TPM to be compliant to this specification"; 4.5.1, "The TPM SHALL support allocation of at least 68 indices"; and table 8, where the commands used here are mandatory.
- TCG, [PC Client Platform Firmware Profile](https://trustedcomputinggroup.org/wp-content/uploads/TCG-PC-Client-Platform-Firmware-Profile-Version-1.06-Revision-52_pub-3.pdf), version 1.06, revision 52: 8.3.3, and clause 11, "Platform Hierarchy (Physical Presence)".
- Infineon, [SLB 9672 datasheet](https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/7160/SLB9672XU20FW1612XTMA1.pdf), revision 1.1: `RST#`, "Asserting this pin unconditionally resets the device", and table 13. The module: [`letstrust-tpm.md`](../../hardware/components/letstrust-tpm.md), and [LetsTrust's reset script](https://github.com/PaulKissinger/LetsTrust/blob/master/Scripts/TPM_reset_with_GPIO.sh), for development only, since it resets the chip under a running driver.
- Infineon, [optiga-tpm-cheatsheet](https://github.com/Infineon/optiga-tpm-cheatsheet) at `15a3cb1a672f`: `tpm2_clearcontrol -C p c`, `tpm2_clear -c p`, `tpm2_hierarchycontrol -C p phEnable clear`, tested on a Pi 4 with an Iridium 9670.
- Linux at `741be8d29b7e`, [`drivers/char/tpm`](https://github.com/torvalds/linux/tree/master/drivers/char/tpm): `tpm2_auto_startup` sends the start-up only on `TPM2_RC_INITIALIZE`, and `tpm_tis_spi` drives no reset line. Ubuntu 26.04's kernel for the Pi, [`debian.raspi`'s annotations](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.raspi/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22) and the `debian.master` ones that they include, at `Ubuntu-raspi-7.0.0-1022.22`: `TCG_TIS_SPI=m`, `SPI_DW_MMIO=m`, `SPI_DESIGNWARE=m`, `PINCTRL_RP1=y`, `GPIO_CDEV=y`.
- Raspberry Pi: [the documentation](https://github.com/raspberrypi/documentation) at `7ac9aaa9ad29`, with the device tree's `arg1`, "The value of the user defined reboot argument from the previous boot"; [rpi-eeprom](https://github.com/raspberrypi/rpi-eeprom) at `47a606a66c49`.
- coreboot at `9891407e3120`: `src/security/tpm/tss/tcg-2.0/tss.c` and `src/security/vboot/secdata_tpm.c`. systemd at `924ca03fc11a`: `src/tpm2-setup/tpm2-clear.c`.
