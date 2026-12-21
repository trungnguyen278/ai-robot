# 0028 — A second reset goes on; a reset the system refuses changes nothing, and the screen says so

- **Status:** Accepted.
  - The coordinator accepted it on 2026-12-22, as the owner's project manager, and chose its direction: a person who resets the robot twice gets the second reset, or a clear answer, and never a robot that stops.
  - The technical choices were delegated.
- **Date:** 2026-12-20
- **Revised:** 2026-12-22, for the review of #75: a third line for the refusal, a time limit on the call to systemd, and a plan for what decision 4 leaves open. No decision changes.
  - The refusal's words end with "Try again later" (3): "I cannot reset now", "Nothing was changed", "Try again later".
  - The call to systemd's Varlink service has a time limit, `varlink_timeout` in `[ports.factory_reset.systemd]`: 45 s, as systemd's own Varlink calls (`VARLINK_DEFAULT_TIMEOUT_USEC`, v259, `src/libsystemd/sd-varlink/sd-varlink.c`). Past it, the reset is refused, as by a service that does not answer (1).
  - **What decision 4 leaves open:** a reset cut short that the system then refuses stops the robot at each start, until ADR-0025's count escalates (the consequences). It is left to the ADR that adds ADR-0025's health check, which will amend decision 4. The plan, from the review of #75:
    - the robot would catch the refusal, keep its record, and keep running, but never count as healthy, so that the count still escalates;
    - its screen would say what [ADR-0026](0026-a-reset-clears-the-tpm.md)'s decision 6 has it say of a reset that could not finish;
    - it would ask the system again, waiting longer each time up to a bound, and go on with the reset once it may.
- **Amends:** [ADR-0023](0023-factory-reset.md): the `systemd` adapter goes on in the mode `complete`, as systemd's own request does, and the robot asks the mode before the reset begins, so that a refusal changes nothing and its screen says so, instead of the robot stopping with an error (decision 6)

## Context

- ADR-0023 refused the mode `complete` with `on`: "this boot is a reset's, and the record outlived it" (decision 6). But `complete` says only that a factory reset ran in this boot, and finished: the mode is `complete` once `/run/systemd/factory-reset-complete` exists (systemd v259, `src/shared/factory-reset.c`, `factory_reset_mode()`, read 2026-12-20).
- A robot reset in that boot meets `complete` too when its owner resets it again, set up anew or not. It holds no record, since the wipe took it. The adapter refused, and the reset module stopped with the error: the app stopped, systemd started it again, and the owner had no answer (the review of #71 and #72).
- A record that outlived a reset is caught another way: it names an earlier boot (decision 6, as ADR-0025 amended it).
- systemd's own request, `systemd-factory-reset request`, refuses only `on`: "System is currently in factory reset mode, refusing to request another one." It skips `pending`, and goes on in `complete` (v259, `src/factory-reset/factory-reset-tool.c`, `verb_request`, read 2026-12-20). `unsupported` says that the system has no factory reset logic ([systemd-factory-reset(8)](https://www.freedesktop.org/software/systemd/man/latest/systemd-factory-reset.html), read 2026-12-20), as an image may say in `$SYSTEMD_FACTORY_RESET_SUPPORTED` (`factory_reset_supported()`).
- The adapter read the mode only in `erase`, once the robot had kept its record and left its home. A refusal there could not be undone: the next start went on with the record, and met the same refusal.
- A start that fails counts towards ADR-0025's escalation, which ends in the reset itself.

## Decision

1. **`complete` goes on,** as systemd's request does. `unsupported`, `on`, a mode systemd did not name and a Varlink service that does not answer are refused.
2. **The robot asks before the reset begins.** The `factory_reset` port gains `check()`, which raises `ResetRefused` if the system cannot reset the robot now and changes nothing. By default it always can: the `files` and `sim` adapters keep it. The reset module asks it each time the owner presses Erase, before it keeps its record. A refusal leaves everything as it was: no record, no leaving, the robot running, the settings and set-up as before.
3. **The screen says it:** the reset scene's new state `refused`, in orange, "I cannot reset now" over "Nothing was changed", for the reset's `note` seconds (`[modules.reset]`, 10 s); then the scene goes, and the owner may ask again from the settings. Windows' Reset this PC says the same when it cannot: "There was a problem resetting your PC. No changes were made." (as its users quote it on [Microsoft Q&A](https://learn.microsoft.com/en-us/answers/questions/2777347/windows-10-reset-error), read 2026-12-20).
4. **`erase` still checks,** for a reset cut short, which goes on at start without the owner. A refusal there stops the robot with an error, as before: its record and its leaving cannot be undone, and ADR-0025 counts the start.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keep refusing `complete`, and answer on the screen instead of stopping | The owner who resets twice never gets the second reset in that boot, though systemd allows it, and nothing tells them to restart first. The record's boot already catches a record that outlived a reset. |
| Go on in `on` too | systemd's request refuses it: the reset of this boot has not finished, and a second request would race it. |
| Say the refusal in the settings panel | The panel closes when Erase is pressed, and the reset's own scene already speaks of the reset, at alert priority. |
| Restart the system to leave `complete` | A boot spent on nothing, and the robot gone from its screen without a word. |

## Consequences

- Positive:
  - a second reset in the boot that finished a first one goes on;
  - a refusal changes nothing, and the owner learns it on the screen; the robot no longer stops, nor counts a failed start, for a reset it could not begin;
  - a Varlink service that does not answer no longer takes the robot out of its home before the refusal.
- Negative / accepted trade-offs:
  - a robot whose app starts before the reset of its boot has finished (`on`) refuses until it has: the owner tries again;
  - a reset cut short that the system then refuses still stops the robot at each start, until ADR-0025's count escalates.
- Follow-up:
  - the screen protocol gains the reset scene's value `refused`, an addition that keeps version 1 (`protocol/screen/README.md`);
  - when ADR-0025's request in `boot_arg1` replaces `factory-reset.target`, its adapter keeps `check()`.

## References

- systemd v259: `src/shared/factory-reset.c` (`factory_reset_mode()`, `factory_reset_supported()`) and `src/factory-reset/factory-reset-tool.c` (`verb_request`, `verb_complete`), read 2026-12-20.
- [systemd-factory-reset(8)](https://www.freedesktop.org/software/systemd/man/latest/systemd-factory-reset.html).
- [Microsoft Q&A: Windows 10 reset error](https://learn.microsoft.com/en-us/answers/questions/2777347/windows-10-reset-error), read 2026-12-20.
- [ADR-0023](0023-factory-reset.md), [ADR-0025](0025-power-loss.md), [ADR-0026](0026-a-reset-clears-the-tpm.md).
