# Power button on the Pi 5's J2 pads

> Component note, created with the `hardware-change` checklist. Last updated: 2026-12-27. No switch is chosen or bought: its model and ratings are **unverified**.

- **Role in the robot:** the robot's power button, reachable through its shell. Two presses open set-up, one shuts the robot down ([ADR-0033](../../docs/decisions/0033-set-up-from-the-power-button.md)). It is needed only if the shell hides the board's own button, which does the same.
- **Exact model / variant:** not chosen. Raspberry Pi asks for a normally open (NO) momentary switch.
- **Quantity:** 1 ([BOM](../bom.csv), row 22, planned).
- **Connected to:** the two J2 pads of the Raspberry Pi 5, between the RTC battery connector and the board's edge. No header pin and no power rail.

## Key specifications

| Parameter | Value | Source |
|---|---|---|
| Type | Normally open (NO), momentary | Raspberry Pi documentation, power button |
| What it does | "Briefly closing this switch will perform the same actions as the onboard power button" | Same |
| Voltage and current across its contacts | Not documented: **unverified** until measured on the board | — |
| Mounting, travel, life | Chosen with the shell: **unverified** | — |

## Pins and wiring

- Two wires from the switch to the J2 pads; no other connection. Raspberry Pi's documentation shows the pads, and says nothing of their polarity.
- The board's button and the switch are the same input for the OS: the `pwr_button` input device, a `gpio-keys` device that sends `KEY_POWER` (116), on GPIO 20 of the BCM2712's `gio` controller, active low, debounced for 50 ms, with no autorepeat. The 40-pin header carries the RP1's GPIOs instead (`gpio: &rp1_gpio`), so the button takes none of its pins ([pin map](../pinmap.md)).

## Notes for this robot

- **One press** shuts the robot down cleanly, as Raspberry Pi OS Lite does on one press. **Two presses** within 0.3 s open set-up, as Vector's double tap opens pairing. Raspberry Pi Desktop gives two quick presses another meaning, a shutdown, and the robot does not follow it ([ADR-0033](../../docs/decisions/0033-set-up-from-the-power-button.md), Alternatives).
- **A hold forces the power off.** Raspberry Pi documents it without a time: "To force a hard shutdown, press and hold the power button". For the Compute Module 5, whose button signal replicates "the power button on Raspberry Pi 5", it says "more than 5 seconds"; a forum user, not staff, gives the Pi 5 the same 5 s: **unverified** on the Pi 5 itself. The robot gives a hold no meaning of its own.
- **When the board is off** but powered, a press starts it.
- The robot reads the button and takes it from logind while its software runs; otherwise logind shuts the Pi down on a press ([tools/pi](../../tools/pi/README.md#the-power-button)).

## Open questions

- The hold that forces the power off: its time, measured on the robot's Pi.
- What the J2 pads carry, measured, before a switch with a light or a long cable is chosen.
- The switch itself, chosen with the shell.

## References (retrieved 2026-12-24)

- [Raspberry Pi documentation, power button](https://github.com/raspberrypi/documentation/blob/df51d428b9/documentation/asciidoc/computers/raspberry-pi/power-button.adoc), at `df51d428b9` (file last changed 2024-02-01): Desktop and Lite, the forced shutdown, a press on a board that is off, the J2 pads.
- Ubuntu 26.04's Raspberry Pi kernel at tag `Ubuntu-raspi-7.0.0-1022.22`: [`bcm2712-rpi-5-b.dts`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/arch/arm64/boot/dts/broadcom/bcm2712-rpi-5-b.dts?h=Ubuntu-raspi-7.0.0-1022.22) (`pwr_button`, `KEY_POWER`, `gio` 20, `debounce-interval`), and [`gpio_keys.c`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/drivers/input/keyboard/gpio_keys.c?h=Ubuntu-raspi-7.0.0-1022.22) (the device's name, and autorepeat only with `autorepeat` in the device tree).
- [Hard power off by holding the button](https://forums.raspberrypi.com/viewtopic.php?t=365889), Raspberry Pi forums, trejan, 2024-02-17 (secondary: 5 s).
- [Compute Module 5 datasheet](https://pip-assets.raspberrypi.com/categories/944-raspberry-pi-compute-module-5/documents/RP-008180-DS-9-cm5-datasheet.pdf), release 5 of 2026-12-17, tables 3 and 14 (retrieved 2026-12-27).
- [Troubleshooting Vector's connection](https://support.anki.bot/article/104-troubleshooting-vectore28099s-connection), Anki support, article 104 (a double tap of the back button opens pairing).
