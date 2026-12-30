# Raspberry Pi 5 (8 GB)

> Last updated: 2026-12-27. Several entries rely on a copy of the product brief and on secondary sources (marked as such); re-check them against the official documentation.

- **Role in the robot:** the brain — audio, vision, face, networking, AI.
- **Exact model / variant:** Raspberry Pi 5, 8 GB RAM.
- **Quantity:** 1
- **Connected to:** 5 V DC-DC through the header; display (DSI), camera (CSI), microphones and speaker (USB; the XVF3800 array is one option), TPM (SPI0 on the header), ESP32-S3 (UART).

## Key specifications

| Parameter | Value | Source |
|---|---|---|
| SoC | Broadcom BCM2712, 4 × Arm Cortex-A76 @ 2.4 GHz; VideoCore VII GPU | Product brief |
| RAM | 8 GB LPDDR4X-4267 | Product brief |
| Wi-Fi / Bluetooth | 802.11ac 2.4/5 GHz; Bluetooth 5.0 / BLE — Infineon CYW43455 over SDIO | Product brief; wifidiving |
| USB | 2 × USB 3.0 + 2 × USB 2.0 | Product brief |
| Camera / display | 2 × 4-lane MIPI transceivers (22-pin connectors), each usable for a camera or a display | Product brief; Waveshare wiki |
| PCIe | PCIe 2.0 x1 (needs an M.2 HAT or adapter) | Product brief |
| Other | RTC (external battery on the J5 BAT connector, `/dev/rtc0`), power button, fan connector, 3-pin debug UART connector | Product brief; Waveshare wiki |
| Power input | 5 V / 5 A over USB-C with Power Delivery | Product brief |
| Header | 40 pins, 28 GPIOs from the RP1 I/O chip; **3.3 V logic, not 5 V tolerant** | CNX Software; zbotic |
| RP1 (whole chip) | 5 × UART, 6 × SPI, 4 × I2C, 2 × I2S (1 clock producer + 1 clock consumer), 4-channel PWM | CNX Software (RP1 datasheet summary) |
| Not present | 3.5 mm audio jack, ADC | Product brief (not listed) |

## Commonly used header pins

| Function | GPIO (physical pin) | Notes |
|---|---|---|
| I2C1 | 2 SDA (3), 3 SCL (5) | Enable with `dtparam=i2c_arm=on` |
| UART0 | 14 TX (8), 15 RX (10) | Full PL011 UART. Raspberry Pi OS keeps its console on the 3-pin debug connector (UART10, `ttyAMA10`), but **Ubuntu 26.04's image puts its kernel console and a serial login on UART0** (`console=ttyAMA0,115200`, `serial-getty@ttyAMA0`; checked 2026-11-02): move them before wiring these pins. Enabled with the `uart0-pi5` overlay, present in Raspberry Pi OS's and Ubuntu 26.04's kernels (checked 2026-10-28) |
| I2S / PCM | 18 BCLK (12), 19 LRCLK (35), 20 DIN (38), 21 DOUT (40) | **The only I2S pin group on the header**; enable with `dtparam=i2s=on` or the HAT's overlay |
| Hardware PWM | 12, 13, 18, 19 | 18/19 overlap with I2S |
| SPI0 | 7–11 | Enable with `dtparam=spi=on` |

## Power

| Item | Value | Source |
|---|---|---|
| Recommended supply | 5 V / 5 A USB-C PD (27 W) | Product brief |
| USB current limit | 3 A supply → ~600 mA total for all USB ports; 5 A PD supply → ~1.6 A | White paper RP-009856 |
| Lifting the limit | `usb_max_current_enable=1` (`config.txt`) or `PSU_MAX_CURRENT=5000` (EEPROM, `sudo rpi-eeprom-config --edit`) — only with a genuine 5 A supply | Secondary sources (Waveshare, forums) |
| Powered through the 5 V header pins | No PD negotiation → likely treated as a supply below 5 A | Inference — to be tested |
| Measured power draw | ~3 W idle (headless, Wi-Fi); ~8.8–9.8 W at full CPU load; 12–16 W with NVMe, video or accelerators | raspberry.tips; Jeff Geerling |
| When halted | ~1.2–1.6 W by default; `POWER_OFF_ON_HALT=1` (EEPROM) → ~0.01 W, may upset some HATs | Jeff Geerling |

## Thermals

- Soft throttling starts around 80 °C and hard throttling around 85 °C. *(secondary sources)*
- Active Cooler fan curve: 0 % below 50 °C → 30 % at 50 °C → 50 % at 60 °C → 70 % at 67.5 °C → 100 % at 75 °C, with 5 °C hysteresis. *(secondary sources)* In a 52Pi test it held the CPU around 60 °C at full load.

## Software

- **OS:** Ubuntu 26.04 LTS Server, 64-bit, chosen in [ADR-0017](../../docs/decisions/0017-ros-2.md) for ROS 2. Canonical certifies it on the Pi 5, which needs a bootloader EEPROM dated 2025-02-11 or later. A March 2026 Ubuntu bug report adds that 2025-12-08 is known to work, so update the EEPROM to the latest before installing.
- **Raspberry Pi OS**, the vendor's own: 64-bit, based on Debian 13 "Trixie" (latest image seen: 2026-04-21, kernel 6.12).
  - Its Pi 5 kernel (`kernel_2712.img`) uses 16 KB memory pages: `getconf PAGESIZE` gives 16384 on the robot's Pi, measured 2026-10-28.
  - Some software costs much more under 16 KB pages: each ROS 2 Python process carries a 128 MB region from LTTng-UST ([ADR-0017](../../docs/decisions/0017-ros-2.md)). `kernel8.img`, shipped beside it, uses 4 KB pages *(secondary source)*, as Ubuntu's kernel does.
- **GPIO:** `RPi.GPIO` **does not work** on the Pi 5 (GPIO lives on the RP1). Use `gpiozero` (with the `lgpio` backend), `lgpio` or `libgpiod`; `rpi-lgpio` runs legacy RPi.GPIO code.
- **gpiochip numbering:** the header used to be `gpiochip4`; newer kernels add a `gpiochip0` alias → never hard-code it, use `gpiodetect`/`gpioinfo`.
- **Camera:** libcamera, Picamera2, rpicam-apps. On Ubuntu, libcamera and rpicam-apps come from Ubuntu's archive, but Picamera2 and the IMX500's firmware do not ([AI Camera notes](raspberry-pi-ai-camera.md)).
- **Bluetooth:** Ubuntu 26.04 ships BlueZ 5.85 (`bluez` 5.85-4ubuntu0.4, checked 2026-11-13). It lacks upstream commit [`f7e2cd91`](https://git.kernel.org/pub/scm/bluetooth/bluez.git/commit/?id=f7e2cd91c2669cf50d07fe05caedf794e88f7476), first released in BlueZ 5.88. Without that commit, a disconnecting app takes another app's notification channel with it. The robot runs Ubuntu's package rebuilt with that commit, and holds it ([ADR-0020](../../docs/decisions/0020-patched-bluez.md), [how](../../tools/pi/README.md#a-patched-bluez)).

## Boot and recovery

What the robot's recovery from a power loss rests on ([ADR-0025](../../docs/decisions/0025-power-loss.md), [ADR-0041](../../docs/decisions/0041-a-boot-after-a-loss-of-power.md)). Sources read 2026-12-14, 2026-12-15 for the RTC's wake alarm and `power_reset`, 2026-12-16 for `power_reset` on header power and the PMIC's ADC, and 2026-12-27 for the PMIC's events, `rsts`, `get_throttled` and the board after a brownout.

| Feature | Fact | Source |
|---|---|---|
| `boot_count` | An 8-bit value in a reset-safe register, incremented at each boot and cleared when the power is disconnected. Read at `/proc/device-tree/chosen/bootloader/count`; set with `vcmailbox 0x0003808d 4 4 N`. Pi 5 and later; EEPROM 2025-02-11 and later, marked experimental then | Raspberry Pi documentation, conditional filters; Pi 5 EEPROM release notes |
| `boot_arg1` | A 32-bit value in a reset-safe register, passed across a reboot | Same |
| tryboot | `autoboot.txt` with `tryboot_a_b=1` and a `[tryboot]` section boots another partition once; `autoboot.txt` takes only the `[all]`, `[none]` and `[tryboot]` filters | Raspberry Pi documentation, `autoboot.txt` |
| `PARTITION_WALK` | If the requested partition will not boot and has no valid `autoboot.txt`, the bootloader tries each partition in turn. Default 1 | Raspberry Pi documentation, bootloader configuration |
| `BOOT_WATCHDOG_TIMEOUT` | Resets the board if the OS has not started within that many seconds. It stops when the Arm CPU starts, so it does not watch the OS. Default 0 (off) | Same |
| `REBOOT_ON_FATAL_ERROR` | After a fatal bootloader error, flashes the pattern three times, then resets. Default 1. Since the release of 2026-12-15, by a warm boot instead of the board's global reset; that release, not yet the default one, also keeps the error's code in its flash, for the OS to read through the mailbox | Same; Pi 5 EEPROM release notes, 2026-12-27 |
| `WAIT_FOR_POWER_BUTTON` | With `POWER_OFF_ON_HALT=1`, waits for the power button after a power loss instead of booting. Default 0: keep it, so that the robot boots when its power returns | Same |
| Power button | The board starts when it is plugged in. A press asks for a clean shutdown; holding it forces the power off. A press also starts a halted board that keeps its power. The J2 pads take a normally open push button of one's own | Raspberry Pi documentation, power button |
| The power button in the OS | The `pwr_button` input device, of the `gpio-keys` driver: `KEY_POWER` (116), on GPIO 20 of the BCM2712's `gio` controller, active low, debounced for 50 ms, without autorepeat. Raspberry Pi OS Lite shuts down on one press, its Desktop on two quick presses. The hold that forces the power off is "more than 5 seconds" on the Compute Module 5, whose button signal replicates "the power button on Raspberry Pi 5"; the Pi 5's own documentation gives no time, and a forum user 5 s: **unverified** on the Pi 5 itself. The robot's use: [ADR-0033](../../docs/decisions/0033-set-up-from-the-power-button.md), [J2 button notes](pi5-j2-power-button.md) | Ubuntu's `bcm2712-rpi-5-b.dts` and `gpio_keys.c`; Raspberry Pi documentation at `df51d428b9`; the Compute Module 5's datasheet; Raspberry Pi forums (secondary) |
| RTC wake alarm | `echo +600 > /sys/class/rtc/rtc0/wakealarm`, then `halt`: the board goes into "a very low-power state (approximately 3 mA)", and powers back on at the alarm's time. Needs `POWER_OFF_ON_HALT=1` and `WAKE_ON_GPIO=0` in the bootloader's configuration | Raspberry Pi documentation, Real Time Clock |
| `power_reset` | `/proc/device-tree/chosen/power/power_reset`: a bit field of why the power controller (PMIC) was last reset: 0 over voltage, 1 under voltage, 2 over temperature, 3 the enable signal, 4 the watchdog. The bootloader "clears fatal PMIC events at power on and passes them on" here. Pi 5 only. On a Pi powered through the 40-pin header, as the robot's is, the bootloader masks bits 0 and 1 since its release of 2026-08-12: before, they could be set "even if the PMIC didn't actually reset" | Raspberry Pi documentation, firmware parameters; Pi 5 EEPROM release notes; Raspberry Pi's `rpi-pmic` |
| The PMIC's events | Register `0x3018`, `vcgencmd pmicrd 0x3018`: what the PMIC saw since the boot, among them the supply below its warning threshold (bit 5) and a shutdown below its critical one (bit 6), two voltages that no source read here gives. Refused with secure boot since 2026-06-17, and may be removed | `rpi-pmic` and its pull request; Pi 5 EEPROM release notes |
| `rsts`, the reset flags | `/proc/device-tree/chosen/bootloader/rsts`, which part of the documentation calls `pm_rsts`: the processor's `PM_RSTS` register as the boot found it. Bit 12 (`0x1000`) is the power-on flag, and bit 5 (`0x20`) the watchdog's, with which every restart is done. It reads `0x1000` after a power-on, `0x1020` after the first restart and `0x20` after each later one, a panic and a watchdog's reset included. That a brownout reads as a power-on is an inference, **unverified**. Before the bootloader of 2026-11-16, it read 0 whenever `BOOT_WATCHDOG_TIMEOUT` was set | Raspberry Pi documentation, conditional filters and firmware parameters; `rpi-eeprom`'s issue 926; Pi 5 EEPROM release notes |
| The PMIC's ADC | Reads each rail's current and voltage, and the supply's voltage `EXT5V_V`: `vcgencmd pmic_read_adc EXT5V_V`, or the mailbox's `GET_PMIC_ADC` tag from the bootloader of 2026-10-29. Whether `EXT5V_V` reads 5 V fed through the header is **unverified**. It gives the voltages of the moment: Linux's driver for it, `raspberrypi-pmic-hwmon` (2026-12-07), has no alarm and no history | Raspberry Pi documentation, `vcgencmd` and power supplies; Pi 5 EEPROM release notes; Linux |
| `get_throttled` | Bit 0: the supply is below 4.63 V (±5%), or was within about the last 3 s. Bit 16: it has been, since the bit was last cleared. Linux's `raspberrypi-hwmon`, which Ubuntu's `linux-raspi` builds, reads and clears it every 2 s, and logs "Undervoltage detected!" at the `crit` level. A restart loses it | Raspberry Pi documentation, `vcgencmd` and power supplies; `raspberrypi/linux`'s issue 2367; `raspberrypi-hwmon.c` |
| After a brownout | A board that its PMIC shut down may stay off until its power is cut and given back: a Pi 5 on a battery's 5 V "needed a power cycle to come back". **Unverified** on the robot's Pi. The Compute Module 5's power-up "begins after the 5 V rail is above 4.75 V and the PMIC_EN signal rises": that signal, pulled up to the 5 V by 100 kΩ, is off under 0.4 V and enabled above 2 V in the datasheet's measurements, which do not say where between them it switches, so a supply that sags less far may bring no new rise (inference for the Pi 5) | picrawler's pull request 17, JTS's issue 2408 (secondary); the Compute Module 5's datasheet |
| Hardware watchdog | `bcm2835_wdt`: the longest period is just under 16 s (a 20-bit count, at 65,536 ticks a second). The driver declares `max_hw_heartbeat_ms`, so the kernel feeds it for a longer `RuntimeWatchdogSec=`. Built in (`CONFIG_BCM2835_WDT=y`) in Ubuntu's `linux-raspi` | `drivers/watchdog/bcm2835_wdt.c`; Ubuntu's kernel annotations |

## Checked on the robot's Pi

Measured on 2026-10-28, under Raspberry Pi OS:
- **The board:** Raspberry Pi 5 Model B Rev 1.1, revision code `d04171` (8 GB), with the BCM2712's D0 stepping: the firmware loads its `bcm2712d0` overlay. Its bootloader EEPROM is dated 2025-12-08.
- **Bluetooth:** HCI version 9 (Bluetooth 5.0), with LE, advertising (5 sets), secure connections and privacy; both the central and the peripheral roles.
- **Overlays the robot needs:** all present, in Raspberry Pi OS and in Ubuntu 26.04's kernel alike: `tpm-slb9670`, `uart0-pi5`, `uart2-pi5`, `spi0-1cs`, `i2c1`, `vc4-kms-dsi-waveshare-panel`, `imx500`.
- **Power, on Raspberry Pi's official 27 W supply:**
  - the Pi received no USB-PD offer at boot: `usbpd_power_data_objects` is empty;
  - so it assumed 3 A (`max_current` 3000 mA) and holds its USB ports to about 600 mA (`usb_max_current_enable=0`), too little for the XVF3800 array at volume ([hardware open issue 10](../README.md));
  - the official supply should offer 5.1 V at 5 A. To check: a power cycle, and the plug and cable between the two.

Checked on 2026-11-02, under Ubuntu 26.04.1 (kernel 7.0.0-1020-raspi):
- **Serial ports:** `ttyAMA0` is RP1's first UART (`serial@30000`, GPIO 14/15) and carries Ubuntu's console; `ttyAMA10` is the BCM2712's UART on the 3-pin debug connector (`serial@7d001000`), without a login.
- **Wi-Fi:** the CYW43455 runs firmware 7.45.265 (`brcm/brcmfmac43455-sdio`). Ubuntu loads brcmfmac with `roamoff=0` and no feature mask, whereas Raspberry Pi OS ships `roamoff=1 feature_disable=0x282000` "for stability" ([dev log](../../docs/devlog/2026-11.md)). The firmware rejects the VN country code.
- **GPU in snaps:** the Chromium snap cannot use the GPU, because snapd's `opengl` interface does not cover the Pi 5's PCIe path ([dev log](../../docs/devlog/2026-11.md)).

## AI performance (estimates, see ADR-0001)

- Theoretical memory bandwidth is ~17 GB/s (LPDDR4X-4267 on a 32-bit bus), so local LLMs run at roughly 1.5–2 tokens/s for 7–8B models, 4–6 tokens/s for 3B and 8–12 tokens/s for 1.5B. Community figures, not measured here.

## Notes for this robot

- Powered from the 5 V DC-DC through the header → see Power; never power servos or motors from the Pi's 5 V rail.
- A metal chassis can weaken Wi-Fi → fallback: a USB Wi-Fi adapter with an external antenna.
- Sudden power loss can corrupt the SD card → shut down cleanly on low battery; consider a read-only/overlay root filesystem or NVMe.

## References (retrieved 2026-10-15)

- [Raspberry Pi 5 product brief](https://cdn.sparkfun.com/assets/9/9/0/d/e/raspberry-pi-5-product-brief.pdf)
- [RP1 datasheet summary — CNX Software](https://cnx-software.com/2023/10/07/raspberry-pi-rp1-datasheet-block-diagram/)
- [USB Power Delivery on Raspberry Pi 5 — white paper RP-009856](https://pip-assets.raspberrypi.com/categories/685-app-notes-guides-whitepapers/documents/RP-009856-WP-1-USB%20Power%20delivery%20on%20Raspberry%20Pi%205.pdf)
- [Raspberry Pi 5 — Waveshare wiki](https://waveshare.com/wiki/Raspberry_Pi_5)
- [Raspberry Pi power consumption — raspberry.tips](https://raspberry.tips/en/?p=9083)
- [New 2GB Pi 5 — Jeff Geerling](https://www.jeffgeerling.com/blog/2024/new-2gb-pi-5-has-33-smaller-die-30-idle-power-savings/)
- [Reducing Raspberry Pi 5's power consumption by 140x — Jeff Geerling](https://www.jeffgeerling.com/blog/2023/reducing-raspberry-pi-5s-power-consumption-140x/)
- [Raspberry Pi 5 in-built Wi-Fi](https://wifidiving.substack.com/p/raspberry-pi-5-in-built-wifi)
- [raspberrypi/linux PR #6144 — gpiochip alias](https://github.com/raspberrypi/linux/pull/6144)
- [RPi.GPIO alternatives on the Pi 5 — raspberry.tips](https://raspberry.tips/en/raspberrypi-tutorials/raspberry-pi-5-gpio-rpigpio-not-working-alternatives)
- [Raspberry Pi UART — zbotic](https://zbotic.in/raspberry-pi-uart-serial-communication-with-sensors/)
- [I2S / PCM pins — pinout.xyz](https://pinout.xyz/pinout/pcm)
- [Active Cooler fan curve — SunFounder docs](https://docs.sunfounder.com/projects/pironman5/en/latest/hardware/fans.html)
- [Raspberry Pi OS downloads](https://www.raspberrypi.com/software/operating-systems/)
- [Ubuntu on the Raspberry Pi](https://ubuntu.com/raspberry-pi) (the Pi 5 certified for 26.04) and [installing Ubuntu on the Raspberry Pi](https://ubuntu.com/hardware/docs/boards/how-to/ubuntu_supported/raspberry-pi/) (the minimum EEPROM dates), retrieved 2026-10-27
- [Pi 5 boards need an EEPROM update to boot kernel 7.0](https://lists.snapcraft.io/archives/foundations-bugs/2026-March/547030.html), Launchpad bug 2146383, March 2026
- [Changing to a 4K page size on the Raspberry Pi](https://pimylifeup.com/raspberry-pi-page-size/) — PiMyLifeUp (secondary), retrieved 2026-10-28
- Ubuntu 26.04's Raspberry Pi kernel, at tag `Ubuntu-raspi-7.0.0-1022.22`: [its configuration](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.master/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22) (16 KB pages off on arm64) and [its overlays](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/arch/arm/boot/dts/overlays/Makefile?h=Ubuntu-raspi-7.0.0-1022.22), retrieved 2026-10-28
- [Raspberry Pi configuration — UARTs](https://www.raspberrypi.com/documentation/computers/configuration.html) (the Pi 5's debug connector is UART10, `ttyAMA10`), retrieved 2026-11-02
- [Raspberry Pi OS's brcmfmac options](https://github.com/RPi-Distro/firmware-nonfree/commit/348a96721f) (`debian/rpi-brcmfmac.conf`, 2026-07-10) and the [feature bits](https://github.com/raspberrypi/linux/blob/rpi-6.18.y/drivers/net/wireless/broadcom/brcm80211/brcmfmac/feature.h) they disable, retrieved 2026-11-02
- [snapd's `opengl` interface](https://github.com/canonical/snapd/blob/master/interfaces/builtin/opengl.go) (PCI paths for `platform/{soc,scb}` only), retrieved 2026-11-02
- Raspberry Pi documentation at [743d086](https://github.com/raspberrypi/documentation/tree/743d086def0d86e651ec1db7666ba1e4fdcd0ce1): [`autoboot.txt`](https://www.raspberrypi.com/documentation/computers/config_txt.html#autoboot-txt), [the expression filter and `boot_count`](https://www.raspberrypi.com/documentation/computers/config_txt.html#the-expression-filter), [the bootloader's configuration](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#raspberry-pi-bootloader-configuration) and [the power button](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#power-button), and, retrieved 2026-12-15, [the RTC's wake alarm](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#real-time-clock-rtc) and [the firmware parameters](https://www.raspberrypi.com/documentation/computers/configuration.html#part4) (`power_reset`); the [Pi 5 EEPROM release notes](https://github.com/raspberrypi/rpi-eeprom/blob/master/firmware-2712/release-notes.md) (2025-02-11); [`bcm2835_wdt.c`](https://github.com/torvalds/linux/blob/master/drivers/watchdog/bcm2835_wdt.c); Ubuntu's `linux-raspi` 7.0.0-1022.22 [annotations](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/debian.raspi/config/annotations?h=Ubuntu-raspi-7.0.0-1022.22); retrieved 2026-12-14 unless dated otherwise
- Retrieved 2026-12-16: the [Pi 5 EEPROM release notes](https://github.com/raspberrypi/rpi-eeprom/blob/01cbc9fa3889bcfdd2ec934a283d87c7b2813c54/firmware-2712/release-notes.md) at `01cbc9f` (2026-08-12, `power_reset` on header power; 2026-10-29, `GET_PMIC_ADC`; 2026-11-16, `rsts` with `BOOT_WATCHDOG_TIMEOUT`); Raspberry Pi documentation at `691dd27`: [power supplies](https://github.com/raspberrypi/documentation/blob/691dd2728542b8fe9942d92e195616a04547ee27/documentation/asciidoc/computers/raspberry-pi/power-supplies.adoc), [`vcgencmd pmic_read_adc`](https://github.com/raspberrypi/documentation/blob/691dd2728542b8fe9942d92e195616a04547ee27/documentation/asciidoc/computers/os/graphics-utilities.adoc) and [the firmware parameters](https://github.com/raspberrypi/documentation/blob/691dd2728542b8fe9942d92e195616a04547ee27/documentation/asciidoc/computers/configuration/reference.adoc) (`pm_rsts`)
- Retrieved 2026-12-24, for the power button: Raspberry Pi documentation at `df51d428b9`, [power button](https://github.com/raspberrypi/documentation/blob/df51d428b9/documentation/asciidoc/computers/raspberry-pi/power-button.adoc); Ubuntu 26.04's Raspberry Pi kernel at tag `Ubuntu-raspi-7.0.0-1022.22`, [`bcm2712-rpi-5-b.dts`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/arch/arm64/boot/dts/broadcom/bcm2712-rpi-5-b.dts?h=Ubuntu-raspi-7.0.0-1022.22) and [`gpio_keys.c`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/drivers/input/keyboard/gpio_keys.c?h=Ubuntu-raspi-7.0.0-1022.22); [the forced power-off's hold](https://forums.raspberrypi.com/viewtopic.php?t=365889), Raspberry Pi forums, 2024-02-17 (secondary).
- Retrieved 2026-12-27, for what tells a loss of power: the sources of [ADR-0041](../../docs/decisions/0041-a-boot-after-a-loss-of-power.md#references), and Raspberry Pi documentation at `691dd27`, [the conditional filters](https://github.com/raspberrypi/documentation/blob/691dd2728542b8fe9942d92e195616a04547ee27/documentation/asciidoc/computers/config_txt/conditional.adoc) (`rsts`); and, for the power-up and the hold of the button, the [Compute Module 5's datasheet](https://pip-assets.raspberrypi.com/categories/944-raspberry-pi-compute-module-5/documents/RP-008180-DS-9-cm5-datasheet.pdf), release 5 of 2026-12-17 (section 3.1, tables 3, 9 and 14, pin 99).
