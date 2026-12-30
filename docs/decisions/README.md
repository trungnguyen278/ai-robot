# Architecture decision records (ADRs)

Each significant decision is a short file: context, decision, alternatives considered and consequences — so that years from now we still know **why**.

- Template: [0000-template.md](0000-template.md). How to write one: the `adr` checklist (`.claude/skills/adr/SKILL.md`).
- Never rewrite an accepted ADR's text. A later change supersedes it, wholly or in part, through a new ADR; amends it through a new ADR, the two naming each other (`Amends:`, `Amended by:`); or revises a detail, in a dated `Revised:` note that says what changes and why, the text staying as it was. Each is recorded in the ADR's header and named in its row below, and each repository marks only its own ADRs; how: the `adr` checklist, step 6.
- From 2026-10-28, a decision that spans the project's repositories (a protocol between them, identity, languages) is recorded in [ai-platform](https://github.com/trungnguyen278/ai-platform/tree/main/docs/decisions) ([ai-platform ADR-0001](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0001-repositories.md)); the robot's own decisions stay here.

| # | Decision | Status | Date |
|---|---|---|---|
| [0001](0001-raspberry-pi-5-8gb.md) | Raspberry Pi 5 (8 GB) as the robot's brain | Accepted; revised 2026-10-15 | 2026-10-15 |
| [0002](0002-esp32-s3-body-controller.md) | ESP32-S3 as body controller for real-time I/O only | Superseded by [0004](0004-pi-software-first.md); revised 2026-10-15 | 2026-10-15 |
| [0003](0003-neutral-repo-naming.md) | Descriptive repository names without the product name | Superseded by [ai-platform ADR-0001](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0001-repositories.md) for the repositories' names; its rule against product names stays; revised 2026-10-15 | 2026-10-15 |
| [0004](0004-pi-software-first.md) | Raspberry Pi software first; body controller not chosen yet | Accepted | 2026-10-15 |
| [0005](0005-pi-software-platform.md) | Pi software platform: Raspberry Pi OS, Python with C++ extensions, no ROS 2 for now | Superseded by [0017](0017-ros-2.md) | 2026-10-15 |
| [0006](0006-screen-renderer.md) | Screen: a browser renderer with a procedural face, driven by the Pi software | Accepted | 2026-10-16 |
| [0007](0007-cloud-link-transport.md) | Cloud link transport: one WebSocket over TLS, opened by the robot, with the audio kept separable | Superseded by [0009](0009-cloud-link-webrtc.md) | 2026-10-16 |
| [0008](0008-cloud-link-messages.md) | Cloud link messages: typed JSON, MCP for capabilities, binary audio frames | Accepted; the audio frames superseded by [0009](0009-cloud-link-webrtc.md); amended by ai-platform [ADR-0001](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0001-repositories.md), [ADR-0003](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0003-compatibility.md) and [ADR-0006](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0006-two-channels.md) | 2026-10-16 |
| [0009](0009-cloud-link-webrtc.md) | Cloud link transport: WebRTC through a LiveKit server | Accepted; amended by [ai-platform ADR-0006](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0006-two-channels.md) | 2026-10-22 |
| [0010](0010-device-identity.md) | Device identity: a key in a TPM, short-lived tokens from signed assertions | Accepted | 2026-10-22 |
| [0011](0011-audio-voice-processor.md) | Audio: a USB voice processor (XMOS XVF3800) that the robot also speaks through | Accepted; amended by [0032](0032-echo.md) | 2026-10-22 |
| [0012](0012-end-of-speech.md) | The end of the user's speech: the cloud decides, the robot falls back | Accepted; amended by [ai-platform ADR-0006](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0006-two-channels.md) and [0018](0018-conversations.md) | 2026-10-23 |
| [0013](0013-listening-on-the-robot.md) | Listening on the robot: microWakeWord, Silero VAD, and PipeWire | Accepted; amended by [0018](0018-conversations.md) and [0032](0032-echo.md) | 2026-10-23 |
| [0014](0014-updates.md) | Updates: whole signed images in two slots, with RAUC | Accepted; amended by [ai-platform ADR-0001](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0001-repositories.md), [ai-platform ADR-0017](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0017-update-channels.md), [0025](0025-power-loss.md), [0027](0027-trials-rehearse-the-reset.md) and [0029](0029-download-then-install.md); revised 2026-10-27, 2026-10-28, 2026-12-04, 2026-12-14, 2026-12-16 and 2026-12-26 | 2026-10-24 |
| [0015](0015-set-up.md) | Set-up: the app over Bluetooth LE, secured by a code on the robot's screen | Accepted; amended by ai-platform [ADR-0001](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0001-repositories.md) and [ADR-0005](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0005-homes.md), and by [0019](0019-setup-button.md), [0033](0033-set-up-from-the-power-button.md), [0037](0037-held-for-its-home.md) and [0038](0038-a-held-robot-keeps-its-hold.md) | 2026-10-24 |
| [0016](0016-settings.md) | Settings: declared by the modules, shown as a panel on the touch screen | Accepted; amended by [0023](0023-factory-reset.md); revised 2026-11-19 | 2026-10-25 |
| [0017](0017-ros-2.md) | ROS 2 on the robot: every module a node, the body through ros2_control, on Ubuntu | Accepted | 2026-10-27 |
| [0018](0018-conversations.md) | Conversations on the robot: one wake word, many turns | Accepted; amended by [0032](0032-echo.md); revised 2026-12-30 | 2026-10-28 |
| [0019](0019-setup-button.md) | Set-up without the touch screen: hold the microphones' mute button | Superseded by [0033](0033-set-up-from-the-power-button.md) | 2026-10-29 |
| [0020](0020-patched-bluez.md) | BlueZ: Ubuntu's package with upstream's fix, until Ubuntu ships it | Accepted | 2026-11-13 |
| [0021](0021-sleep-and-wake.md) | Sleep and wake: the robot decides, the kiosk turns the screen off and on | Accepted; revised 2026-11-16, 2026-11-21 and 2026-12-25 | 2026-11-14 |
| [0022](0022-a-removed-robot-keeps-its-data.md) | A robot removed in the app keeps its data: only its own reset erases it (PROV-4) | Accepted | 2026-11-12 |
| [0023](0023-factory-reset.md) | The factory reset: on the robot's screen, leaving its home first, erased by its image | Accepted; amended by [0025](0025-power-loss.md), [0026](0026-a-reset-clears-the-tpm.md), [0028](0028-a-second-reset-goes-on.md), [0039](0039-the-erase-waits-for-the-saves.md) (Proposed) and [0040](0040-the-robots-own-wi-fi-profiles.md) (Proposed) | 2026-11-19 |
| [0024](0024-provisioning-for-development.md) | Setting the robot up on a developer's own cloud, without Bluetooth: `ai-robot provision` | Accepted | 2026-12-03 |
| [0025](0025-power-loss.md) | Power loss: the robot always comes back by itself, never at a prompt | Accepted; amended by [0026](0026-a-reset-clears-the-tpm.md), [0029](0029-download-then-install.md), [0030](0030-the-boot-waits-for-the-tpm-in-the-initrd.md) and [0041](0041-a-boot-after-a-loss-of-power.md) (Proposed); revised 2026-12-15, 2026-12-16, 2026-12-22 and 2026-12-25 | 2026-12-14 |
| [0026](0026-a-reset-clears-the-tpm.md) | A reset always ends with a new identity: the TPM cleared by early boot, or the clear owed | Accepted; amended by [0027](0027-trials-rehearse-the-reset.md) and [0030](0030-the-boot-waits-for-the-tpm-in-the-initrd.md); revised 2026-12-16 and 2026-12-22 | 2026-12-15 |
| [0027](0027-trials-rehearse-the-reset.md) | An update's trial rehearses the reset and judges the TPM by the boot that installed it; a clear once made is owed no more | Accepted | 2026-12-16 |
| [0028](0028-a-second-reset-goes-on.md) | A second reset goes on; a reset the system refuses changes nothing, and the screen says so | Accepted; revised 2026-12-22 | 2026-12-20 |
| [0029](0029-download-then-install.md) | An update is downloaded whole, then installed; installs held after a loss of data wait 7 days at most | Accepted; revised 2026-12-22, twice, and 2026-12-27 | 2026-12-22 |
| [0030](0030-the-boot-waits-for-the-tpm-in-the-initrd.md) | The boot waits for the TPM in the initrd only, and for `tpm_wait` at most | Accepted | 2026-12-22 |
| [0031](0031-drop-in-chime-and-sign.md) | A Drop In's chime, sign and hang-up on the robot | Proposed | 2026-12-23 |
| [0032](0032-echo.md) | Echo: PipeWire's canceller, a device's own, or none, chosen in the configuration | Accepted | 2026-12-23 |
| [0033](0033-set-up-from-the-power-button.md) | Set-up without the touch screen: the power button, a lost network, the app | Accepted; amended by [0034](0034-the-words-of-a-refused-shutdown.md), [0035](0035-set-up-on-a-lost-network.md) | 2026-12-24 |
| [0034](0034-the-words-of-a-refused-shutdown.md) | A refused shutdown, in words: a notice of the screen's protocol | Accepted | 2026-12-24 |
| [0035](0035-set-up-on-a-lost-network.md) | Set-up on a lost network and from the app: the robot's side of set-up 2.3 | Accepted | 2026-12-24 |
| [0036](0036-the-emergency-stop.md) | The emergency stop: a state of the body port, which refuses motion until a person restarts the body | Accepted | 2026-12-25 |
| [0037](0037-held-for-its-home.md) | Held for its home: the robot names its registration, and serves no one while its home holds it | Accepted; decision 3's last sentence, held not kept across restarts, superseded by [0038](0038-a-held-robot-keeps-its-hold.md); amended by [0038](0038-a-held-robot-keeps-its-hold.md) | 2026-12-25 |
| [0038](0038-a-held-robot-keeps-its-hold.md) | A held robot keeps its hold across restarts, and set-up that it opened before it knew closes | Accepted | 2026-12-26 |
| [0039](0039-the-erase-waits-for-the-saves.md) | The factory reset erases once the saves under way have landed | Proposed | 2026-12-26 |
| [0040](0040-the-robots-own-wi-fi-profiles.md) | The robot's Wi-Fi profiles have UUIDs of its own, and are kept only once they work | Proposed | 2026-12-26 |
| [0041](0041-a-boot-after-a-loss-of-power.md) | The reset flags tell a boot that follows a loss of power | Proposed | 2026-12-27 |
