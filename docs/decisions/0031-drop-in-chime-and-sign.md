# 0031 — A Drop In's chime, sign and hang-up on the robot

- **Status:** Proposed. The robot's part of the cloud link 3.15's Drop In is built as described here, but the chime's sound and the sign's look are choices people will notice that [ai-platform ADR-0027](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0027-drop-in.md) leaves to the device: the owner accepts or changes them. The technical choices were delegated.
- **Date:** 2026-12-23
- **Follows:** ai-platform ADR-0027, decision 3 (what the device plays and shows), decision 5 (the guards) and its ends; [ADR-0016](0016-settings.md) (the settings panel).

## Context

- ADR-0027 asks, as Alexa's Drop In does, for "a chime first", before the microphone is published, and "a sign for as long as it lasts", on the face "and on a light if it has one", with the name of the person who dropped in and that the device listens (decision 3). It ends by the person, a touch, the mute, `longest`, or at once when the setting or the `privacy` class goes (ADR-0026, decision 5). Amazon's help pages, as ADR-0027 quotes them (read 2026-12-23): "the light indicator on your Echo pulses green", one "first hear[s] a 'chime'", and "To end the Drop In, touch the screen and select Hang Up".
- The brief for this work rules out any vendor's sound: the robot either makes its chime or uses a licensed asset listed in `THIRD_PARTY_NOTICES.md`.
- The robot has a face on its screen and an LED strip in its BOM, but no software port for a light yet.

## Decision

1. **The chime is made by the robot,** two notes rising a fifth, E5 then B5 (659.26 Hz, 987.77 Hz), each 0.3 s, rising over 5 ms and then fading to silence, at half of full scale (`[modules.voice]` `drop_in_*` in `software/config/base.toml`). It plays at the owner's volume, but never below 50 % (`drop_in_least_volume`), so that a robot turned down still warns the people near it. No sound file, so no notice. If the chime cannot play, the speaker failing, the Drop In ends at once with `error`, the cloud link's reason for anything else: nobody near was warned, so nothing may go out, and nobody waits for `longest`.
2. **The sign is the screen protocol's `drop_in` scene,** robot-only, so that the cloud can neither show nor hide it: a green ring that sends out a wave, as an Echo's light "pulses green", with a microphone in it, the words "Drop In", the person's name ("From Linh"; someone of the home when the name shows nothing, by ai-platform ADR-0021) and "Listening. Touch the screen to hang up". Nothing covers it while the Drop In lasts, as Android draws its microphone indicator over every app, in immersive mode too ([Android](https://developer.android.com/training/permissions/explaining-access#indicators), read 2026-12-23):
   - it is asked at a priority of its own, `PRIVACY`, above the alert and asked by nothing else, so that set-up's screen and every other request stay beneath it; set-up goes on there, under its own time-outs, and shows again once the sign goes;
   - the screen draws no panel over it, from the state that first shows it;
   - the settings panel, open as it comes, closes, and opens for nothing until it ends: neither for a press held nor for the cloud's `settings.open`, which the robot refuses then with the tool error it gives the `physical` and `privacy` calls (a capability that `covers_screen`), so that the refusal tells the cloud nothing more.

   The face watches from the corner, listening. Its shape, motion and colour are the renderer's (`ui/src/scenes/drop_in.js`, `tones.js`), its words the catalogs' (`ui/locales/`).
3. **One touch anywhere on the screen hangs up** (`user`), where an Echo Show asks for a touch and then Hang Up: ADR-0026 says "a touch", the robot's screen shows only the sign during a Drop In, and a touch by mistake ends it, which errs towards the people near the robot.
4. **The setting's control on the robot** is a line of the settings panel's cloud section, `cloud.drop_in`: an action, "Turn off Drop In", with a confirmation, while it is on; a line that reads "Off", while it is off, since only the owner turns it on, in the app (ADR-0027, decision 1.2). The setting lives with the binding (`binding.json`), so it goes with the registration.
5. **A light, once the robot has one,** shows the same sign; until then the face alone does.
6. **A Drop In that comes while the robot is muted** ends at once with `muted`, with no sign and no chime. The link refuses one with `not_allowed` once it knows of the mute, but it learns of it by a message, so a Drop In may reach voice just after; voice then ends it as it ends one on the mute.

## Consequences

- The chime, the sign's words and its look are the owner's to change: in `base.toml`, the catalogs and the scene file, with no code changed.
- The Vietnamese words ("Ghé thăm" for Drop In) are the developer's, and wait for a native speaker.
- The echo is handled as [ADR-0032](0032-echo.md) decides. With PipeWire's canceller in place (the `pi` profile's), or a device that cancels its own echo, the robot streams its microphone while it plays the person's voice. Without one, the two sides take turns, as a speakerphone without a canceller does: the robot streams nothing while the person's voice plays and dies away, so the person does not hear themselves back, nor anyone who speaks over them at the robot.
- The Pi checks owed: the chime's loudness on the robot's speaker, and the sign on the 7" display.
- No `physical` or `privacy` capability exists yet, and the link refuses those calls when they arrive during a Drop In. When the first one lands, a Drop In's start must also stop those queued or running, and the guard must apply when a call starts, not only when it arrives.

## Alternatives considered

| Option | Why not |
|---|---|
| A sound file | It needs a licence and a notice, and the robot can make two notes. |
| A touch, then a Hang Up button, as an Echo Show | Two steps where ADR-0026 says a touch; a button would need a panel over the sign. |
| The sign at the alert priority | Set-up's screen asks there too, and the newest request wins among equals, so a new code or a phone connecting would cover the sign. |
| A state field for the sign, beside `interaction` | A scene already fills the screen and the face watches from the corner; a robot-only scene keeps the cloud from faking it with no new field. |
