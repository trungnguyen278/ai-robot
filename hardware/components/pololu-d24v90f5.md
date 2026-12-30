# Pololu D24V90F5 — 5 V step-down regulator

> Last updated: 2026-12-27.

- **Role in the robot:** produces the 5 V rail for the Pi 5 and peripherals from the 3S battery.
- **Exact model / variant:** Pololu D24V90F5 (item #2866).
- **Quantity:** 1
- **Connected to:** the 3S battery (after the fuse and emergency stop) → 5 V rail.

## Key specifications

| Parameter | Value | Source |
|---|---|---|
| Input voltage | 5–38 V; in practice ≥ 5 V plus a 0.5–1.5 V dropout that grows with load; undervoltage lockout ~4.2 V | Pololu |
| Output voltage | 5 V | Pololu |
| Output current | "~9 A" (headline); typical continuous 4–8 A depending on input voltage and cooling | Pololu |
| Efficiency | 80–95 % | Pololu |
| Protection | Reverse voltage, short circuit, thermal shutdown (~160 °C), soft start | Pololu |
| Enable pin (`ENABLE`) | On by default, through 100 kΩ to the input. Under 0.6 V it turns the regulator off, which then draws 10 to 20 µA for each volt of input | Pololu, 2026-12-27 |
| Power good (`PG`) | Open drain, low while the output is under 90 % of its setting, 4.5 V here; it needs a pull-up | Pololu, 2026-12-27 |

## Notes for this robot

- A 3S pack (9.0–12.6 V depending on charge) sits comfortably inside the input range.
- **A deep sag lowers the 5 V before it cuts it** (inference). Between about 5.5–6.5 V in, by the load, and the lockout at ~4.2 V, the output follows the input down. A battery that stalled servos (~21.6 A) pull that low browns the Pi out rather than cutting its power, and the Pi may then stay off ([ADR-0041](../../docs/decisions/0041-a-boot-after-a-loss-of-power.md)).
- **Its enable pin can switch the battery's power path** ([hardware open issue 6](../README.md)): held under 0.6 V, it cuts the Pi's 5 V. Pololu gives it no precise threshold, as it does the D36V50F5's, so a divider from the battery would not set the cut-off by itself.
- Do not design around 9 A: the Pi 5 (up to 5 A under heavy load with USB) plus display, HAT, amplifier, ESP32-S3 and LEDs → keep a power budget in [`hardware/README.md`](../README.md) with headroom.

## References (retrieved 2026-10-15; the control pins, 2026-12-27)

- [Pololu — D24V90F5](https://www.pololu.com/product/2866)
