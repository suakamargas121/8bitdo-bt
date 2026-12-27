# 8BitDo Ultimate 2C Wireless: Native Windows XInput over Bluetooth

This project makes the **8BitDo Ultimate 2C Wireless** (Bluetooth mode, model `0x301B`, Telink B80 SoC) bind directly to Windows `xinputhid.sys` as an **Xbox Wireless Controller (`045E:0B13`)** over Bluetooth on **Windows 11 / 10** — no background wrapper software (Steam Input, DS4Windows, etc.) required.

Designed for **wireless gaming** without needing the original 2.4GHz USB dongle. *(Note: Windows Bluetooth LE still enforces a **7.5 ms minimum connection interval**, so BLE cannot match a 1000 Hz / 1 ms USB cable or 2.4G dongle.)*

---

## What the Firmware Patch Accomplishes

A custom Telink TC32 firmware patch transforms the controller's Bluetooth presentation:

1. **Native Windows 11 XInput (`xinputhid.sys`)**:
   - Presents as a genuine **Microsoft Xbox Wireless Controller (`045E:0B13`)**.
   - Serves an exact **116-byte HID Report Descriptor** crafted to satisfy Windows `xinputhid.sys` with **Code 0** (no Code 10 / "cannot start" errors).
   - Eliminates the need for Steam Input, DS4Windows, or third-party wrappers.

2. **Full Wireless Force-Feedback Rumble (Vibration)**:
   - Repairs 8BitDo's dead Bluetooth output characteristic (which was shipped with an unpopulated RAM pointer and 1-byte length).
   - Implements full Xbox Output Report 3 containing all 5 PID force-feedback usages required by Windows: `0x97` (enable mask), `0x70` (magnitudes), `0x50` (duration), `0xA7` (delay), `0x7C` (loop count).
   - **$2.5\times$ Clamped Power Scaling (2.4G Matched)**: Clamps incoming Windows magnitude to `0..100` and scales to 8BitDo hardware PWM levels (`0..250`), restoring full 2.4G-matched rumble force without `uint8` wraparound.
   - **True Infinite Continuous Rumble (`r2 = 0`)**: Matches stock 2.4G/USB XInput (`0x9768`) by gating the BLE main-loop motor wipe (`0x456C`) to disconnect-only and hooking the 10 ms tick (`0x9B7C` → `0x2500`) so timed buzzes (like the 200 ms connect buzz) still auto-stop while game rumble holds indefinitely until `(0, 0)` or disconnect.

3. **Wire-Format Report Rewriting (True 16-bit Sticks)**:
   - Injected TC32 code builds standard 19-byte Xbox input reports on every frame directly from native 16-bit Hall-effect stick RAM (`LX=0x8433F4`, `LY=0x8433FE`, `RX=0x8433EC`, `RY=0x8433EE`, inverting `LX`/`RX` to match stock BLE polarity) and clears `wire[16]` to `0`.
   - Fixes swapped LT/RT triggers (10-bit shifted from 8-bit trigger values) and sets BLE `slave_latency = 0` (`0x4100`) so the controller checks in on every 7.5 ms radio event.

---

## Disclaimer

**This project was developed with AI assistance**, including the firmware reverse engineering, opcode disassembly, patch tooling, and flashing scripts.

Flashing modified firmware is done entirely at your own risk. The author is not responsible for a bricked controller, damaged hardware, or lost data. The flasher saves and SHA-256-verifies a pre-flash backup before erasing, and refuses unknown firmware hashes unless `--allow-unknown` is passed. If a bad flash leaves the battery-powered controller frozen (e.g. Windows Code 43), hold **Home** for **10–15 seconds** to force a hard reset, then hold **LB + RB** while plugging in USB to re-enter the hardware-protected bootloader (`2DC8:3208`).

This mod presents Microsoft's Xbox Wireless Controller VID/PID (`045E:0B13`) for driver compatibility; it is an unofficial hobby project and is not affiliated with 8BitDo or Microsoft.

**License:** No license is granted (all rights reserved).

---

## Requirements

- **8BitDo Ultimate 2C Wireless controller** (Model `0x301B`)
- The official **v1.06 beta firmware** as input (`8bitdo-ultimate-2c-wireless_v1.06-beta_model-0x301B.dat`)
- **Windows 11 / 10** with Python 3.10+ (examples use `py -3.12` for multi-Python Windows installs)
- `pip install -r requirements.txt` (pins `hidapi==0.15.0`)
- USB-C cable (for the one-time flash in bootloader mode)

---

## Quick Start

### 1. Build the Patched Firmware
Place `8bitdo-ultimate-2c-wireless_v1.06-beta_model-0x301B.dat` in the repo root and build `ultimate2c-xbox-windows-rumble.dat`:
```powershell
py -3.12 build_fixed_firmware.py
```
Constants, address conversion, stock validation, and Telink CRC32 helpers live in [`firmware_patch_common.py`](firmware_patch_common.py).

### 2. Flash the Firmware
1. Turn off the controller (hold Home button until the light turns off).
2. Put the controller in **Bootloader Mode**: hold **`LB` + `RB`**, then plug the USB-C cable into your PC. The LED ring will stay off and the device enumerates as `8BitDo Boot` (`2DC8:3208`).
3. Double-click [`flash-firmware.bat`](flash-firmware.bat) (or run `py -3.12 flash_ultimate2c.py ultimate2c-xbox-windows-rumble.dat`). Mode flags `--info`, `--backup [FILE]`, and `--verify-only` are mutually exclusive; `--confirm` skips the interactive prompt.
4. Wait for flashing and verification to reach 100%. Unplug the USB cable.

### 3. Pair Over Bluetooth
1. In Windows Settings -> **Bluetooth & devices**:
   - If previously paired, click `...` on the controller -> **Remove device** (clears cached descriptors).
2. Hold the pairing button on top of the controller until the indicator blinks rapidly.
3. Click **Add device** -> **Bluetooth** -> select **`8BitDo Ultimate 2C Wireless`** *(the GAP/advertising name is not patched; PnP ID `045E:0B13` binds it to Windows `xinputhid.sys`)*.

### 4. Verify Inputs and Rumble
- **Test vibration**:
  ```powershell
  py -3.12 test_rumble.py
  ```
  Runs a 5-stage sequence (Left heavy motor, Right light motor, 100% both motors, heartbeat buzz, and a 4-step dynamic speed staircase). Supports `-c/--controller`, `--scale`, and `--dry-run`.
- **Test buttons & sticks**:
  ```powershell
  py -3.12 test_inputs.py
  ```
  Streams live XInput state (supports `-c/--controller`, `--duration`, `--interval`, `--once`, and `--dry-run`).
- **Benchmark Latency & Polling Rate**:
  ```powershell
  py -3.12 benchmark_latency.py
  ```
  *(Or double-click [`benchmark-latency.bat`](benchmark-latency.bat))*. Supports **XInput**, **Raw HID**, and **WinMM Joystick** (legacy DirectInput fallback) with side-by-side Bluetooth vs. Cable A/B comparison (`--ab`), live Hz monitor (`--live`), quick non-interactive runs (`--quick --json`), and rumble stress testing (`--rumble-stress`, defaulting to 75% when `--rumble` is omitted; `--rumble 0` is rejected). `--json` is supported only with `--quick` and `--list`.

---

## Feature Support Matrix

| Feature | Windows 11 / 10 (XInput Bluetooth) |
|---|:---:|
| Left / Right Sticks (native 16-bit Hall-effect) | **Yes** |
| LT / RT Triggers (analog, 256 steps) | **Yes** |
| A / B / X / Y | **Yes** |
| LB / RB Bumpers | **Yes** |
| View / Menu (Back / Start) | **Yes** |
| Home (Xbox Guide Button) | **Yes** |
| L3 / R3 (Stick clicks) | **Yes** |
| D-pad (all 8 directions) | **Yes** |
| **Wireless Force-Feedback Rumble** | **Yes (Clamped $2.5\times$, true continuous `r2=0`)** |
| L4 / R4 Extra Bumpers | Ignored by standard XInput (16-button profile) |
| USB Wired Mode | **Mostly stock** *(shares 10 ms tick hook at `0x9B7C`)* |
| 2.4GHz Dongle Radio | **Mostly stock** *(shares 10 ms tick hook at `0x9B7C`)* |

---

## Checksums

| File | SHA-256 |
|---|---|
| Input: Official v1.06 beta (`0x301B`) | `11c8d195d3ca76da24a33ba92ad9d7ae8ad6f455244864bed4c66898e9074bfb` |
| Output: Windows Rumble Build (`ultimate2c-xbox-windows-rumble.dat`) | `184be1a3bcaee2e2b84a1cd52153a1a99644f505cfa0603b6c8c831a9d065a2a` |

---

## Documentation

- **[docs/firmware-patch.md](docs/firmware-patch.md)** - In-depth breakdown of the patch, exact memory offsets, GATT table layout, Report Descriptors, wire formats, and rumble scaling mechanics.
- **[docs/developing-patches.md](docs/developing-patches.md)** - Complete technical guide on reverse engineering the Telink B80 SoC: disassembly with TC32 (`tc32-elf-objdump`), kernel tracing (`xinputhid.sys`), opcode encodings, code cave injection, and safe flashing practices.
- **[docs/24g-protocol.md](docs/24g-protocol.md)** - Reverse-engineered protocol specification for the 2.4GHz USB adapter (`0x301C`).
