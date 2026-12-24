# 0034 — A refused shutdown, in words: a notice of the screen's protocol

- **Status:** Accepted.
  - The coordinator's brief of 2026-12-24 decides the notice and its words, from KDE Plasma, Windows and Microsoft's guidance. The technical choices were delegated.
- **Date:** 2026-12-24
- **Amends:** [ADR-0033](0033-set-up-from-the-power-button.md), decision 2: a shutdown that the system refuses is still answered with `refused_expression`, and now also with a notice that says the robot cannot shut down and names what blocks it.

## Context

- **ADR-0033 answers a refused shutdown with a face alone,** `confused` for `refused_seconds`, because the screen's protocol had no way to show words. The owner who pressed the button learns that something went wrong, but not what.
- **When logind refuses** (systemd v259, `verify_shutdown_creds` in `logind-dbus.c`, lines 2186-2274):
  - a lock in `block` mode on `shutdown` refuses the call with `org.freedesktop.login1.BlockedByInhibitorLock` (lines 2245-2252);
  - a lock in `block-weak` mode counts only if another user holds it, since the caller's own weak locks are ignored (`manager_is_inhibited` in `logind-inhibit.c`, lines 401-451; the user is the lock taker's effective uid, `method_inhibit`, line 3861). Such a lock does not refuse by itself: logind asks polkit whether the caller may ignore it, `org.freedesktop.login1.power-off-ignore-inhibit` (lines 2254-2268; `logind-action.c`, line 34). The refusal then comes from polkit, while a lock is to blame;
  - polkit also refuses a shutdown that no lock blocks, when the caller may not shut down at all; its refusals are D-Bus errors of their own, not `BlockedByInhibitorLock`;
  - `ListInhibitors()` returns `a(ssssuu)`: what, who, why, mode, uid and pid of each lock, `what` separated by colons, in the order of a hash map (org.freedesktop.login1(5)).
- **Prior art:**
  - **KDE Plasma 6.9** shows a critical notification titled "Cannot Shut Down" (plasma-workspace merge request 7184, merged as `e7e23d44`; bug 523719). Its text has two forms (`SessionManagement::formatShutdownInhibitors`):
    - when one program blocks: "%1 is currently blocking shutdown: %2", or "%1 is currently blocking shutdown." without a reason;
    - when several do: "The following applications are currently blocking shutdown:", then one line each, "%1: %2", or the program's name alone without a reason;
    - with none named: "An unknown application is currently preventing it.".

    It keeps the locks that logind's own rule keeps: shutdown's, in `block` mode, or `block-weak` held by another user.
  - **Windows** shows a full screen that "identifies all applications blocking shutdown and their reasons for doing so", each on its own row ("Shutdown changes for Windows Vista"). Its reasons are short ("A CD burn is in progress."), and a long one is cut to show it (`ShutdownBlockReasonCreate`).
  - **GNOME** shows a notification "at the top of the screen" (GNOME help, shell-notifications). Its banner fades in over 200 ms, growing from nine tenths of its size (`ANIMATION_TIME`, gnome-shell `js/ui/messageTray.js`).
  - Devices and consoles never refuse a shutdown, and a long hold forces one: the Pi 5's board does that too (ADR-0033).
- **Reading time:** adults read non-fiction silently at 238 words a minute (Brysbaert 2019).
- **The robot's own locks:** today it takes only `handle-power-key`, which logind never counts against a shutdown. A lock it takes later on `shutdown`, such as during an update's install, would block itself, and its `why` is English that the robot wrote. The robot's texts come from its catalogs: English the source, Vietnamese a translation, in MessageFormat 2 (ai-platform ADR-0002 and ADR-0007).

## Decision

1. **A notice in the screen's protocol** (`protocol/screen/`): `state` carries `notice`, `{name, data}` or null, and the vocabulary lists each notice with its data.
   - The renderer draws it as a card at the top of the screen, as GNOME does, below the status row, over the face, a scene and a panel. Touch passes through it.
   - The software takes it away: the `screen` module keeps the newest notice asked, for the seconds asked (`NoticeRequest.duration`, required). None shows over the Drop In's sign ([ADR-0031](0031-drop-in-chime-and-sign.md)), while the robot sleeps, or while the link is down.
   - Its look, shared by every notice, is the renderer's design data (`LOOK` in `ui/src/notices/index.js`, a tone of `tones.js`), shown in the studio; its fade is in `ui/src/settings.js`, GNOME's 200 ms. Each notice's file turns its data into words.
   - The cloud cannot ask for one; a notice is the robot's.
2. **`shutdown_refused`, in KDE's words and its two forms,** the blockers in the order logind lists them:
   - the title, "Cannot shut down": KDE's, in the sentence case of the robot's catalogs;
   - when one blocks it and no more: "<who> is currently blocking shutdown: <why>", or "<who> is currently blocking shutdown." without a why;
   - when several do: "The following applications are currently blocking shutdown:", then a line each, "<who>: <why>", or the who alone without a why;
   - in the list, up to `refused_blockers` lines, then "And N more": KDE lists every blocker, but its notification has no room limit, and the card does. Windows lists each one too. A single blocker with more beyond it takes the list's form, since several block;
   - without a who, "An unknown application" in its place, KDE's words for an application it cannot name. The robot's own locks have "The robot" as who, and their reason's words as why;
   - with none named, "Something on the robot is preventing it.".

   Nothing else is shortened: the card wraps a long line.
3. **The blockers are those logind's rule counts,** as KDE keeps them: `shutdown` among a lock's `what`, and `block`, or `block-weak` held by another user than the robot's. A lock that the robot took, with its own name as `who` and one of its reasons as `why`, goes to the screen by that reason's ID, whose words are in the catalogs (`power_key` today). Another program's `who` and `why` go verbatim, cut to 64 and 160 characters with "…", as Windows cuts a reason.
4. **When logind refuses without a lock,** or does not answer `ListInhibitors`, the notice names none, and the robot logs the latter. **A `PowerOff` that logind does not answer** within the adapter's time shows the same notice, naming none: the robot did not shut down, and nothing says why, so "Cannot shut down" and "Something on the robot is preventing it." still hold.
5. **The settings,** required in `[modules.system]` of `software/config/base.toml`, with no default in code:
   - `refused_seconds`, 10: the title and three short blockers, about 37 words, take about 9 s at 238 words a minute;
   - `refused_blockers`, 3, which fit the 7" screen and keep the notice to a few seconds' reading.

## Alternatives considered

| Option | Why not |
|---|---|
| A scene for the refused shutdown | A scene is the robot's own picture, and only one shows. Notices will carry other words too, over whatever is on the screen. |
| A notice of the cloud's | The cloud link has no message for one, and what the robot says of itself needs no network. |
| Every blocker listed | A long list does not fit the 7" screen, nor a few seconds' reading. |
| The robot's own locks in their raw `why` | Their `why` is English for logind; the screen speaks the robot's languages. |
| KDE's "An unknown application is currently preventing it" when none is named | polkit's refusal is a permission, not an application, and a `PowerOff` with no answer names nothing; "Something on the robot" covers all three. |
| KDE's full sentence on every line, as the brief first asked | KDE itself keeps it for a single blocker; a list of sentences repeats "is currently blocking shutdown" on each line, which the card's few seconds cannot spare. |
| A button to shut down anyway, as Windows offers | logind refuses the call; only the forced hold on the board overrides it, as devices and consoles do. |

## Consequences

- Positive:
  - the owner reads why the robot did not shut down, in the robot's language, in the words of the program that blocks it;
  - later notices reuse the protocol, the screen module's arbiter and the card, with their own names and words.
- Negative / accepted trade-offs:
  - a program's `who` and `why` are in whatever language it wrote them;
  - logind's list may change between its refusal and the robot's question: the notice names the locks of that moment.
- Follow-up:
  - on the Pi: a real refused PowerOff, with `systemd-inhibit --what=shutdown --mode=block sleep 60` held by another user and by the robot's, and the notice read on the 7" screen.

## References

Retrieved 2026-12-24:

- systemd v259: [`logind-dbus.c`](https://github.com/systemd/systemd/blob/v259/src/login/logind-dbus.c) (`verify_shutdown_creds`, lines 2186-2274; `method_inhibit`, line 3861), [`logind-inhibit.c`](https://github.com/systemd/systemd/blob/v259/src/login/logind-inhibit.c) (`manager_is_inhibited`, lines 401-451), [`logind-action.c`](https://github.com/systemd/systemd/blob/v259/src/login/logind-action.c) (`power-off-ignore-inhibit`, line 34), [`bus-common-errors.h`](https://github.com/systemd/systemd/blob/v259/src/libsystemd/sd-bus/bus-common-errors.h) (`BlockedByInhibitorLock`) and [org.freedesktop.login1(5)](https://github.com/systemd/systemd/blob/v259/man/org.freedesktop.login1.xml) (`ListInhibitors`).
- KDE: [plasma-workspace merge request 7184](https://invent.kde.org/plasma/plasma-workspace/-/merge_requests/7184), merged as [`e7e23d44`](https://invent.kde.org/plasma/plasma-workspace/-/commit/e7e23d44b3f88f486ee6146104cc5e7092fa2c83) (`formatShutdownInhibitors`, committed 2026-12-02), and [bug 523719](https://bugs.kde.org/show_bug.cgi?id=523719) (fixed in Plasma 6.9.0).
- Microsoft: [Shutdown changes for Windows Vista](https://learn.microsoft.com/en-us/windows/win32/shutdown/shutdown-changes-for-windows-vista) and [`ShutdownBlockReasonCreate`](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-shutdownblockreasoncreate).
- GNOME: [Notifications and the notification list](https://help.gnome.org/users/gnome-help/stable/shell-notifications.html), and gnome-shell [`js/ui/messageTray.js`](https://gitlab.gnome.org/GNOME/gnome-shell/-/blob/119761e55a/js/ui/messageTray.js) at `119761e55a`.
- M. Brysbaert, [How many words do we read per minute?](https://doi.org/10.1016/j.jml.2019.104047), Journal of Memory and Language 109, 104047 (2019).
- ai-platform: [ADR-0002](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0002-languages.md) and [ADR-0007](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0007-catalogs.md), the catalogs.
