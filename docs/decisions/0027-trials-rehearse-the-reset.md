# 0027 — An update's trial rehearses the reset and judges the TPM by the boot that installed it; a clear once made is owed no more

- **Status:** Accepted.
  - The coordinator accepted it on 2026-12-16, as the owner's project manager, and chose its direction: the calls on ADR-0026's second review.
  - The technical choices were delegated.
- **Date:** 2026-12-16
- **Amends:**
  - [ADR-0026](0026-a-reset-clears-the-tpm.md): an update's trial also rehearses the reset's path, short of the clear, and a release whose rehearsal fails is tried again, without it, only if the release in use fails it too; a trial counts the TPM, the rehearsal and the identity only if the TPM answered in the boot that installed the release, so that a robot that is set up and whose TPM, or its reset line, has failed still takes updates (decision 7 and the consequences); `clear-owed` says whether an older note could remain beside it, and after a clear, early boot leaves a note on the new data partition that cancels only a `clear-owed` from before the clear, whether or not its partition can be read (decisions 1, 3 and 6); what never changes from one release to the next also covers the note, what `clear-owed` holds and the rehearsal's file, `tpm-rehearse` (the note of 2026-12-16);
  - [ADR-0014](0014-updates.md): a release's notes say whether one real reset ran with it, and its signing is approved only if they do and that reset did not fail (decision 7); the update record also keeps whether the TPM answered in the boot that installed the release, and a release whose trial failed only on a rehearsal that the release in use failed too is tried again (decision 8)

## Context

- **ADR-0026's second review** (#72, 2026-12-15) left three gaps that are more than details:
  - **An update's trial checks only that the TPM answers.** The reset's own path, the `RST#` pulse, the driver bound again and platform authorization, runs only at a reset. A release that broke one of them would commit, and every robot that reset after it would end out of service, its clear owed.
  - **A clear that worked can still be owed.** The reset's last step deletes `clear-owed`, and fails the boot if it cannot (3.5). If the partition that holds `autoboot.txt` stops mounting, which ADR-0025 survives ("A marks' partition that will not mount holds no mark", decision 2), a reset that worked runs again at every boot. After it, a robot that is not set up counts the clear as owed while that partition cannot be read (decision 6): out of service, with its new identity.
  - **A robot that is set up and whose TPM has died takes no update,** security fixes included: each trial falls back (decision 7, and the consequences).
- **What a trial may send the TPM** (TCG's Library, revision 1.59):
  - `TPM2_ClearControl` writes `disableClear`, part of the TPM's permanent state. The command is marked `{NV}`: it "may result in an update of NV memory" (Part 3, 4.2 and 24.7). TCG's reference implementation writes it at every call, even when it does not change (`NV_SYNC_PERSISTENT(disableClear)`).
  - Of a power cut during a write, the Library says only that the TPM may lose the index being written, and that it is "not allowed to affect the integrity of other Indices" (Part 1, 37.7.1). Of the TPM's permanent state, it says nothing.
  - `TPM2_GetCapability` writes nothing: it has no `{NV}`. `TPM2_HierarchyControl(platform, platform, NO)` already ends every boot (ADR-0026, decision 2).
  - **Unbinding the driver shuts the TPM down first:** Linux sends `TPM2_Shutdown(SU_CLEAR)` when it removes the chip (`tpm_del_char_device`). A pulse that follows is thus a reset after an orderly shutdown. After one that was not, "the TPM will increment failedTries", the count that leads to its lockout (Part 1, 19.8.6).
- **The update channel needs no identity.** The robot reads its channel's file with "a `GET`, with no identifier and no cookie" (ai-platform's update channels, Reading the file). Only a release's phase uses the identifier, and the robot puts a device whose identifier it does not know in whole phases only (`within_phase`, in `core/releases.py`). Without its identity, the robot loses the cloud: its notices, the updates that it requires, and its owner's requests from the app.
- **Prior art, on a device whose TPM or secure element has failed** (the dev log of 2026-12-16 has the details):
  - **ChromeOS** leaves its normal boot. Its firmware goes to recovery on a TPM that it cannot read or write, and when "Rebooting did not correct TPM_E_FAIL or TPM_E_FAILEDSELFTEST" (`VB2_RECOVERY_TPM_E_FAIL`): its verified boot keeps its rollback versions in the TPM.
  - **Mender** authenticates a device by a request signed with its key, which may be kept "in Hardware Security Modules (HSM) or in Trusted Platform Modules (TPM)", and attaches the token that it gets "to every API call". A device whose key store fails gets no token, and so no deployment.
  - Both stop updating because their updates rest on that chip: ChromeOS's boot, Mender's server. Here neither does. The robot's boot does not use the TPM, RAUC checks a bundle against the certificate in the image (ADR-0014, decision 7), and the channel's file is public. Only the cloud link rests on the TPM.

## Decision

1. **An update's trial rehearses the reset's path, short of the clear.** At a trial (ADR-0026, decision 7) in which it has no reset to run, the TPM step, once the TPM answers:
   1. turns the platform hierarchy off, if it is on, with platform authorization, as at the end of every boot;
   2. resets the TPM as the reset does (ADR-0026, 3.1): it unbinds the driver, pulls `RST#` (GPIO24) low, then high, and binds the driver again, which starts the TPM;
   3. reads `phEnable`: it must be on, which shows that the pulse reset the TPM;
   4. ends as every boot does: it turns the hierarchy off, with the platform authorization that the clear uses. That must succeed.
   - **Its result says how the rehearsal went** (ADR-0026, decision 6). Decisions 2 and 4 say when a trial counts it.
   - **It stops before `TPM2_ClearControl`.** That command writes the TPM's permanent state, and no source says that a power cut during the write leaves the TPM whole. A trial runs on every robot that updates, most of which never reset, so a cut there must harm nothing. The rehearsal thus sends the TPM nothing that an ordinary boot does not, but the reset of its chip, after an orderly shutdown.
   - **Each release's notes say whether one real reset ran with it,** on the development Pi with the TPM module: set up, reset from the screen, then set up again with a new identifier. It covers what the rehearsal leaves out: `TPM2_ClearControl`, `TPM2_Clear`, and the image's tools that send them.
     - **The notes of its GitHub release** (ADR-0014, decision 7) say either that it ran, on which date, and passed, or that it did not run, and why, such as a development Pi without the module. The dev log's entry for the release says the same.
     - **The maintainer approves the signing job** in the protected environment, whose key "only a release a maintainer approves can use" (ADR-0014, decision 7), only for a release whose notes say it, and never after a real reset that failed. A release whose real reset did not run is not held back: the rehearsal still checks the rest of the path on every robot.
2. **A rehearsal judges the release, never the robot: a release whose rehearsal fails is tried again, without it, only if the release in use fails it too.**
   - **When a rehearsal that counts fails** (4), the trial is not healthy, and the next boot returns to the release in use (ADR-0026, decision 7). Before the robot fails its start, it records in the update record which of the trial's conditions failed, and leaves the rehearsal's file, `tpm-rehearse`: an empty file of its own on the data partition, in a folder that the configuration names.
   - **A boot that finds `tpm-rehearse` rehearses in the release in use,** as at a trial (1). The step looks for it at every boot, as it looks for the reset record. The robot records the outcome in the update record, then deletes the file; the outcome fails nothing in the release in use. A cut before the deletion leaves the file, and the next boot rehearses again.
   - **The robot then judges the release that it left:**
     - if the release in use passed, the release on trial broke the reset's path. It is `rolled_back`, and the robot installs only a newer release by itself (ADR-0014, decision 8);
     - if the release in use failed too, the fault is not the release's. If the rehearsal was the only condition that the trial failed, the release is tried again at the next check, as after `install_failed`, and its next trial does not count the rehearsal; otherwise it is as any release that rolled back. It still reports `rolled_back`, which is what happened (the cloud link's Updates);
     - if that boot left no outcome, the release is `rolled_back`, as when the release in use passed. A missing outcome shows nothing of the robot: the file may have been deleted, or never written, the TPM may have been silent at that boot (1), or the release in use may mishandle the file. Only an outcome that shows the release in use failing too lets a release go on without its rehearsal; otherwise a release that broke the reset could commit on a sound robot, and a later release broken the same way would pass the comparison against it. A faulty robot whose comparison leaves no outcome thus skips that release. If its release in use mishandles the file, every comparison leaves none, and that robot takes no release until it is serviced: only a rehearsal that passes, on mended parts, then lets a release commit. Any way out without an outcome would let a robot mended since commit a release that broke the reset.
   - **The owner learns of it** from the robot's screen and its settings, which read the update record, never the file:
     - after a rehearsal that the release in use failed too, that a part inside needs service, and that its updates go on, until a rehearsal passes;
     - after a comparison that left no outcome, that an update was held back because a check of a part inside could not be finished, and that the robot may need service, until a release commits or a comparison leaves an outcome. The robot knows it at its start in that boot: the update record holds the trial's failed rehearsal, and its step's result no outcome.
   - **Why compare, at that boot:** a fault of the robot's own, such as an `RST#` line or a module that no longer resets, fails every release's rehearsal. Judged alone, each release would roll back, and the robot, which tries again only a newer one, would never update again, security fixes included: what decision 4 rules out for a dead TPM. The release in use runs on the same parts, and the boot right after the failed trial is the nearest to it in time, so a fault that came after an earlier pass is seen. A robot whose rehearsals pass never leaves the file.
3. **A clear that the TPM step has made is owed no more.**
   - **After the clear succeeds** (ADR-0026, 3.4), the step writes a note, `tpm-cleared`, on the new data partition: an empty file of root's, in a folder of the image's own that its configuration names. It writes it as it writes `clear-owed`: a temporary file, an fsync and a rename.
   - **Before it writes `clear-owed`** (3.2), the step deletes the note, if the data partition mounts, then fsyncs the note's folder, as an install does with a slot's mark (ADR-0025, decision 2). A deletion lasts through a cut only once its folder is synced (fsync(2)): without that, a cut could bring the note back beside an empty `clear-owed`.
   - **If `clear-owed` is the mark and the step could not do both, it writes `clear-owed` holding `unsure`,** even over one that is there, and goes on: the data partition did not mount, or refused the deletion or the sync. An older note may then survive on that partition until the wipe, or past it if a cut comes first. The step never fails the boot on that partition here, since the wipe that follows recreates it, and `clear-owed` lives on the partition that holds `autoboot.txt` (ADR-0026, decision 1), which the data partition's refusal does not reach. Otherwise `clear-owed` is empty, as before. The step makes it empty again once no older note can remain: right after the wipe (3.3), and at a later boot's 3.2, once it has deleted the note and synced its folder, or found none, on a data partition that mounts.
   - **A note cancels every `clear-owed` that is empty, and none that holds `unsure`.** A `clear-owed` that holds anything else counts as one that holds `unsure`. An empty one is written only when no older note can remain, so a note beside it came after it. **A note thus cancels only a `clear-owed` from before the clear that it follows.**
   - **A cancelled `clear-owed` is stale.** The step never runs a reset for it, and deletes it when its partition can be read. In the reset's last step (3.5), a `clear-owed` that cannot be deleted fails the boot only if the note could not be written. The record and the request must still go.
   - **ADR-0026's decision 6 counts the file thus:** a clear is owed by the file if a `clear-owed` is there that no note cancels or, for a robot that is not set up, if its partition cannot be read and the data partition holds no note. The step's result says whether the note is there. The reset's index counts by itself, as before: the note never answers for it.
   - So the boot whose step has just cleared the TPM owes nothing, and neither does a later one, until a new reset begins, whatever the partition that holds `autoboot.txt` shows, but in one case (the consequences).
   - **What never changes from one release to the next** (ADR-0026's note of 2026-12-16) also covers what a boot of either slot reads: what `clear-owed` holds, the note's folder and name, and the folder and name of `tpm-rehearse`.
4. **A trial counts the TPM against the new release only if the TPM answered in the boot that installed it.**
   - **At an install,** the update record keeps whether the TPM step's result, in that boot, said that the TPM answered. A boot without a result counts as one in which it did not.
   - **At the trial,** the health check reads it:

     | In the boot that installed the release | The trial is healthy only if |
     |---|---|
     | The TPM answered | The step left a result, the TPM answered, the rehearsal passed or does not count (2), the robot opened its identity, and no clear is owed |
     | The TPM did not answer | The step left a result. The TPM then counts as at any other boot (ADR-0026, decision 7's table), and the rehearsal does not count |

   - **A robot that is set up and whose TPM has died thus still updates.** By itself, when its owner allows automatic updates, which is on as shipped, it installs the releases whose phase takes in every robot. Its owner installs any release that is available, from the settings on its screen. Nothing reaches it through the cloud.
   - **A TPM that dies between an install and its trial** fails that trial. The release is recorded as `rolled_back`, and the robot installs the next one by itself, which the record then judges by the boot that installed it.

## Alternatives considered

| Alternative | Why not |
|---|---|
| The rehearsal up to `TPM2_ClearControl(platform, NO)`, as the review proposed | It writes the TPM's permanent state at every call, and no source says that a cut during that write harms nothing. A trial runs on robots that never reset. |
| Only the real reset on the development Pi, with no rehearsal on the robots | It checks one chip, on one board. The rehearsal checks each robot's own TPM and wiring, with the release that it installs, before that release commits. |
| A rehearsal at every boot | ADR-0026 rejected pulling `RST#` at every boot: a part reset for nothing can only add faults. A trial is the one boot after which a release can still fall back. |
| A rehearsal that judges the release alone | A fault of the robot's own would roll back every release, for good. |
| The rehearsal counted only once it has passed on the robot, as the review proposed | A line that fails after one pass still holds back every later release, for good. |
| A comparison that leaves no outcome counted as the robot's fault | A release that broke the reset, or how the file is handled, could commit on a sound robot, and a later release broken the same way would pass the comparison against it. |
| A comparison that leaves no outcome counted as the robot's fault once an earlier outcome showed a fault, so that a release in use that mishandles the file cannot hold a faulty robot | A robot mended since, whose release in use mishandles the file, would commit a release that broke the reset. |
| A note that cannot be deleted, or a folder that cannot be synced, failing the boot | A data partition that mounts but refuses them would fail every boot of a reset whose mark is `clear-owed`, though the wipe that follows removes the note: the robot would not come back by itself (ADR-0025). |
| A robot that failed the comparison never counts the rehearsal again, until one passes | A release that broke the reset's path would commit on a robot whose line was mended since, and leave it unable to reset. Comparing at each failure costs a faulty robot a trial for each release, and a sound one nothing. |
| The release in use rehearsed before each install | The running system would open the platform hierarchy, which stays closed after early boot (ADR-0026, decision 2), or each install would cost a restart. |
| Delete `clear-owed` or fail the boot, as ADR-0026's 3.5 does | A partition that stops mounting turns a reset that worked into one that runs again at every boot. |
| The note as an index in the TPM, defined after the clear | `clear-owed` is written when the TPM refuses an index or does not answer, so the step could not delete that index before writing it. |
| The note on the partition that holds `autoboot.txt` | That partition's failing to mount is the case to cover. |
| A `clear-owed` stale only when the data partition holds no reset record, as the review proposed | A record that cannot be read is none (ADR-0026's note of 2026-12-16), so beside an old note a damaged record would still leave the reset without its mark. |
| A token in each `clear-owed`, which the note names | The note cannot name one whose partition it cannot read, the case to cover. It leaves open the case that `unsure` leaves, with more to keep. |
| A trial always counts the TPM, as ADR-0026 has it | A robot whose TPM has died never takes another release, security fixes included. |
| A trial never counts the TPM | A release that broke the TPM's driver, or the step, would commit, and leave each robot that it reaches without its cloud. |
| The TPM's answer kept from the old slot's last boot, rather than at the install | Nothing would keep it: the step writes to no storage at a boot with no reset to run (ADR-0025, decision 2), and the update record is written at the install anyway. |

## Consequences

- Positive:
  - A release that breaks the reset's path, short of the clear, falls back on every robot that installs it, before it can strand one.
  - A fault of the robot's own in that path does not by itself stop its updates, and its owner learns of it.
  - A reset that worked never ends out of service because the partition that holds `autoboot.txt` stopped mounting.
  - A robot whose TPM has died stays patched, as long as the release needs no cloud to reach it.
- Negative / accepted trade-offs:
  - Each trial resets the TPM. It waits for the driver twice, within `health_deadline`, and empties the PCRs, which nothing of the robot's uses. A trial whose rehearsal fails costs one more reset, at the boot after it.
  - On a robot whose `RST#` line or module has failed while its TPM answers, each release takes two trials, a check period apart, and is installed twice. Its screen says that a part needs service.
  - A line that fails only at times may fail a trial's rehearsal, then pass in the release in use: that release rolls back, and the next is judged afresh.
  - `TPM2_ClearControl`, `TPM2_Clear` and their tools are checked only by the real reset on the development Pi, once for each release, on one chip, and by nothing in a release whose notes say that it did not run.
  - A `clear-owed` that holds `unsure` stays owed if its partition cannot be read when the wipe ends, nor when the reset ends, since no note cancels it: once that partition reads again, the robot runs a reset that it did not need. So does a stale one that stays on a partition that cannot be read, after a data partition recreated as a repair drops the note; until that partition reads again, a robot that is not set up counts the clear as owed. As after an offline reset, a home that the robot had joined since still lists it.
  - A robot whose TPM died between an install and its trial skips that release.
  - A faulty robot whose boot after a failed rehearsal leaves no outcome, such as one whose TPM is silent at that boot, skips that release too. One whose release in use mishandles the file takes no release until it is serviced, and its screen says that an update was held back.
  - A robot without its TPM installs a phased release by itself only once the phase takes in every robot.
- Follow-up:
  - ADR-0026 and ADR-0014 gain their `Amended by:` lines (done at acceptance, 2026-12-16);
  - the image: the rehearsal, at a trial and at a boot that finds `tpm-rehearse`; the note, and `clear-owed`'s `unsure`; all in the step's result; the note's folder and `tpm-rehearse`'s folder in the configuration;
  - the robot: the update record's new fields (the TPM's answer at the install, the trial's failed conditions, the outcome in the release in use); `tpm-rehearse`; the health check by decision 4's table; the release tried again; the screen's notices and the settings' lines;
  - the release workflow, with the image's build in CI (ADR-0014's follow-up): the release's notes on the real reset, and the approval that reads them;
  - tests of the image, with a software TPM:
    - a trial whose rehearsal fails at each of its steps is not healthy, and one that passes leaves `phEnable` off;
    - a boot that finds `tpm-rehearse` rehearses, and one that does not find it does not;
    - a reset that clears while `clear-owed`'s partition cannot be read, then boots with it unreadable, then readable: each boot is healthy with set-up open, and the stale file goes;
    - a `clear-owed` written while the data partition does not mount, beside an old note, with a cut before the wipe: the next boot counts it, and runs the reset; and one made empty after the wipe;
    - a note that cannot be deleted, or whose folder cannot be synced: `clear-owed` holds `unsure`, and the boot goes on; a `clear-owed` that holds neither nothing nor `unsure`;
  - tests of the robot: each row of decision 4's table; a TPM that dies between an install and its trial; a failed rehearsal, then a release in use that passes, one that fails, and one whose boot leaves no outcome.

## References

All read 2026-12-16.

- TCG, [TPM 2.0 Library, Part 3: Commands](https://trustedcomputinggroup.org/wp-content/uploads/TCG_TPM2_r1p59_Part3_Commands_pub.pdf), revision 1.59: 4.2, "{NV} … the command may result in an update of NV memory … If the command code does not have this notation, then a write to NV memory does not occur"; 24.2 `TPM_CC_HierarchyControl {NV E}`; 24.7 `TPM_CC_ClearControl {NV}`; 30.2 `TPM2_GetCapability`, without `{NV}`.
- TCG, [TPM 2.0 Library, Part 1: Architecture](https://trustedcomputinggroup.org/wp-content/uploads/TCG_TPM2_r1p59_Part1_Architecture_pub.pdf), revision 1.59: 19.8.6, Non-orderly Shutdown; 37.7.1, Power Interruption.
- TCG's reference implementation, [`ClearControl.c`](https://github.com/TrustedComputingGroup/TPM/blob/3b1f0e623f244abe2015df9e3ba86de5c9118524/TPMCmd/tpm/src/command/Hierarchy/ClearControl.c) at `3b1f0e6`.
- Linux at `741be8d29b7e`, [`drivers/char/tpm/tpm-chip.c`](https://github.com/torvalds/linux/blob/741be8d29b7ed4f9410ff8e70589e93b816f150a/drivers/char/tpm/tpm-chip.c): `tpm_chip_unregister` calls `tpm_del_char_device`, which sends `tpm2_shutdown(chip, TPM2_SU_CLEAR)`.
- [fsync(2)](https://man7.org/linux/man-pages/man2/fsync.2.html), Linux man-pages: "Calling fsync() does not necessarily ensure that the entry in the directory containing the file has also reached disk."
- ai-platform at `983ee37` (cloud/v3.11, this repository's `platform/`), [`protocols/updates/README.md`](https://github.com/trungnguyen278/ai-platform/blob/983ee373f9bc2ae994d86dfcb0f1d6154628c659/protocols/updates/README.md): Phased releases, and Reading the file.
- ChromeOS, [`vboot_reference`](https://chromium.googlesource.com/chromiumos/platform/vboot_reference/+/99ef91ab434f0bdf494b768db7ce76fbd2556a1e/firmware/2lib/include/2recovery_reasons.h) at `99ef91ab`: `firmware/2lib/include/2recovery_reasons.h`, `VB2_RECOVERY_TPM_E_FAIL` (0x49) and the TPM's read and write errors.
- Mender's documentation at `94807f3`: [Security](https://github.com/mendersoftware/mender-docs/blob/94807f3dc35cc96fe958af53337fff7aadbf1ce8/02.Overview/11.Security/docs.md), Hardware security; [Device authentication](https://github.com/mendersoftware/mender-docs/blob/94807f3dc35cc96fe958af53337fff7aadbf1ce8/02.Overview/14.Device-authentication/docs.md), Identification and authentication, and Authentication Token.
