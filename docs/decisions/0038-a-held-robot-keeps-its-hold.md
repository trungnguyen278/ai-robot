# 0038 — A held robot keeps its hold across restarts, and set-up that it opened before it knew closes

- **Status:** Accepted, 2026-12-26, delegated: the coordinator's brief of 2026-12-25 asks that the code follow ADR-0037's decision 8, or that the ADR be changed by its rule where it is wrong (the review of #97, finding 1); the choices below were left to the assistant.
- **Date:** 2026-12-26
- **Supersedes:** [ADR-0037](0037-held-for-its-home.md), in part: decision 3's last sentence, that held is not kept across restarts, and the alternative "Keep the hold across restarts", which it rejected.
- **Amends:** [ADR-0037](0037-held-for-its-home.md): set-up that a held robot opened by itself, before it learnt that its home holds it, closes once it learns it (decision 8).
- **Amends:** [ADR-0015](0015-set-up.md): set-up that opened by itself because the robot is not bound closes once the robot learns that its home holds it (decision 3); the robot keeps that its home holds it, as it keeps that it is bound, so as to work offline (decision 5).

## Context

- **ADR-0037's decisions 3 and 8 could not both hold** (the review of #97, finding 1, 2026-12-25). Held was not kept, so at the robot's start its binding said only that it was not bound. Set-up then opened from the start, as [set-up 2.5](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/setup/README.md#when-set-up-is-open) has it ("From start, while the device is not bound"). The server's first answer then said that the robot is held, and nothing closed set-up: its code stayed on the screen, and kept the screen awake, for `window`, 900 s. That is against decision 8, "A held robot does not open set-up by itself".
- **ADR-0015's decision 5:** the robot keeps that it is bound "so as to work offline". The binding store says the same: it "keeps the binding across restarts, so that the robot knows that it is bound while it is offline". Held is the server's other answer to the same request for a token.
- **ADR-0037 rejected keeping the hold** because the robot "would say that it is held while offline, after its home may have confirmed it". A robot held that goes offline without a restart does that already: the link keeps `held` until the server's next answer (`adapters/websocket/cloud.py`). A restart changes nothing that the robot knows.
- **The cloud link 3.18** ([Held for its home](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/cloud/README.md#held-for-its-home)): the device held "keeps its `server` and its `registration` across its restarts, and still opens set-up on request". Nothing there has it forget the hold.
- **Android keeps Factory Reset Protection's state** in its persistent data partition, so that a phone knows after a reboot that it is still held: `PersistentDataBlockManager.isFactoryResetProtectionActive` "Returns true if FactoryResetProtection (FRP) is active, meaning the device rebooted and has not been able to deactivate FRP because the deactivation secrets were wiped by an untrusted factory reset" ([developer.android.com](https://developer.android.com/reference/android/service/persistentdata/PersistentDataBlockManager), API level 35, read 2026-12-26).
- **A robot can still open set-up before it learns** that it is held, whatever it keeps: one whose binding file a release before wrote, and one that restarts between a registration and the server's first answer to it.

## Decision

1. **The binding keeps the hold.** The cloud module saves `held` with the rest of the binding whenever the server's answer changes it, and tells it at its start in `BindingChanged`. The binding file holds `held: true` only while the robot is held. A file of before, or one whose value is not a boolean, which is logged without the value, counts as not held. A new registration keeps the hold until the server answers for it, as the other modules were last told. At its start, the robot still asks the server at once, as at any start, so online it learns within seconds whether its home lifted the hold meanwhile. Its screen says `held` from its start.
2. **Set-up that the robot opened by itself because it was not bound closes once the robot learns that its home holds it,** unless a session runs or someone has asked for set-up since, as set-up closes once the robot is bound. It opened so, from the robot's start or on its unbinding, only because the robot did not know. Set-up that someone asked for, with a tap, from the settings, on the power button or from the app, stays open for its window.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Close set-up at the server's first answer only, and keep no hold | A robot offline at its start would open set-up for its whole window. One online would show its code at every restart, for the seconds before the answer. |
| Keep the hold, but show `closed` until the server says it again | The robot would say "Tap to set me up" while the last word of its server is that its home holds it. Running offline, it says `held` already. |
| At its start, wait for the server's first answer before opening set-up, for a robot that keeps a server | Offline, the answer never comes. A time limit would be a new setting, while the answer that the robot kept already says what to do. |
| Close set-up when the robot learns that it is held, whoever opened it | A person who asked for set-up, as decision 8 of ADR-0037 lets a person of its home do, would lose it. |

## Consequences

- A robot held shows `held` from its start, offline too, and opens no set-up by itself. A robot that its home confirmed while it was off says `held` until the server's first answer, within seconds online.
- The binding file gains `held`. A release before reads past it, and saves the binding without it. A robot that falls back to such a release and then moves forward again opens set-up once at its start, and closes it at the server's first answer (decision 2).
- No protocol changes, and ai-platform owes nothing: the cloud link already has the device keep its server and its registration across its restarts.

## References

- [ADR-0015](0015-set-up.md), decisions 3 and 5; [ADR-0037](0037-held-for-its-home.md), decisions 3, 7 and 8.
- ai-platform, [the cloud link](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/cloud/README.md#held-for-its-home), Held for its home, and [set-up](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/setup/README.md#when-set-up-is-open), When set-up is open (cloud/v3.18, a65e7d4).
- Android, [`PersistentDataBlockManager`](https://developer.android.com/reference/android/service/persistentdata/PersistentDataBlockManager) (read 2026-12-26).
