# The Firmware Patch: Windows 11 Native XInput over Bluetooth

This document describes exactly what the firmware patch changes in the 8BitDo Ultimate 2C Wireless (`0x301B`, Telink B80 SoC) firmware, why each change exists, and the technical evidence behind each decision.

The build script [`build_fixed_firmware.py`](../build_fixed_firmware.py) produces `ultimate2c-xbox-windows-rumble.dat` using shared constants, `fw_addr`, stock validation, and Telink CRC32 helpers from [`firmware_patch_common.py`](../firmware_patch_common.py).

---

## 1. Problem Statement & Host Driver

- Windows uses the kernel-mode driver **`xinputhid.sys`** (`C:\Windows\System32\drivers\xinputhid.sys`) to bind BLE gamepads into the standard XInput subsystem (Controllers 0..3).
- **Code 10 ("Device Cannot Start")**: If the Bluetooth HID Report Descriptor does not adhere to Microsoft's precise Xbox layout specifications or is missing mandatory Force Feedback (rumble) Usages in Output Report 3, `xinputhid.sys` fails during driver initialization (`DriverEntry` / `0x140003ed4`) and leaves a yellow exclamation mark in Device Manager.
- **Dead Rumble in Stock Firmware**: The stock 8BitDo firmware ships with a broken 1-byte Output Characteristic (`0x1181C`, pointing to `0x84315C` with a null write callback) and an Output Report Reference (`0x11834`) pointing to unpopulated RAM (`0x842E14`), making wireless rumble impossible out of the box.

---

## 2. The Base Firmware Image

The stock 1.06 beta firmware is a 74,780-byte `.dat` file:

| Region | File Offset | Notes |
|---|---|---|
| Wrapper | `0x00..0x1C` | 28-byte header |
| Payload | `0x1C..0x1241C` | 74,752 bytes (`0x12400`); `KNLT` tag at payload + 8 |
| Covered by CRC | `0x1C..0x1233C` | `hsize` (payload + `0x18`) is `0x12324`; CRC32 stored at `hsize - 4` (file `0x1233C..0x12340`) |
| Trailer | `0x12340..0x1241C` | 220 zero bytes, **not** covered by the CRC |

Firmware memory addresses in disassembly map to file offsets as:
$$\text{file} = \text{fw} - 0x6000 + 0x1C$$

---

## 3. Summary of Firmware Changes (Windows Rumble Build)

| # | Change | File Offset | Stock Firmware | Patched Firmware |
|---|---|---|---|---|
| 1 | Bluetooth PnP ID | `0x11488` | `02 c8 2d 02 60 01 00` (8BitDo) | `02 5e 04 13 0b 01 00` (Xbox Wireless Controller `045E:0B13`) |
| 2 | HID Report Map | `0x11414` | 116-byte stock DInput map | 116-byte Xbox Map (Full Input + 5-Usage Output Report 3) |
| 3 | GATT Map Length | `0x11868` | `0x74` (116) | `0x74` (116, exact in-place fit) |
| 4 | Input Notify Hook | `0x5B38` | `notify(0x40, 0x1D, sp, 10)` call | `tjl 0x12340` + 4 nops |
| 5 | Code Cave (Input Remapper) | `0x12340` | All zeros (padding) | 136 bytes of TC32 (native 16-bit Hall-effect sticks, `~LX`/`~RX`, `wire[16]=0`, literal `0x008433EC`) |
| 6 | Motor Handler (Rumble) | `0x123C8` | All zeros (padding) | 52 bytes of TC32 (clamped `0..100` → $2.5\times$ PWM scaling, clears `0x8434F9`, calls `0x9B30(l, r, 0)`) |
| 7 | BLE Disconnect Stop Stub | `0x123FC` | All zeros (padding) | 28 bytes of TC32 (stops motors at `0x456C` only when `0x8436C4 == 0`) |
| 8 | Static Report Reference | `0x12418` | All zeros (padding) | `03 02` (Report ID 3, Type Output) |
| 9 | BLE Loop Wipe Hook | `0x456C` | Unconditional `0x9B30(0,0,0)` | `tjl 0x123FC` + 3× TC32 `tnop` (`0x06C0`) |
| 10 | 10 ms Tick Auto-Stop Hook | `0x9B7C` / `0x2500` | Always leaves motors on at `1→0` | `tjl 0x2500` + 2× `tnop` (`0x06C0`); 24-byte stub zeroes motors on timed `1→0` only |
| 11 | BLE Slave Latency | `0x4100` | `tmovs r2, #59` (`3b a2`) | `tmovs r2, #0` (`00 a2`, check in on every 7.5 ms anchor) |
| 12 | Output Attr Length | `0x11820` | `1` byte | `8` bytes |
| 13 | Output Write Callback | `0x1182C` | `0` (null / no handler) | `0x183AD` (`fw_addr(0x123C8) \| 1`) |
| 14 | Output Report Reference | `0x11840` | `0x842E14` (unpopulated RAM) | `0x183FC` (points to static `[03 02]`) |
| 15 | Telink CRC32 | `0x1233C` | `0xE3E9A9C9` (stock) | `0xE873412A` (recomputed and verified) |

---

## 4. Deep-Dive: Windows 11 `xinputhid.sys` & The 116-Byte Report Map

### Why the Original Draft Failed with Code 10
Reverse engineering `C:\Windows\System32\drivers\xinputhid.sys` revealed that when an Xbox BLE controller enumerates, the driver inspects the parsed HID collections:
1. It validates the 19-byte Input Report 1 (X, Y, Z/Rx, Rz/Ry, Hat, Buttons).
2. At `0x140003ed4`, it calls `HidP_GetSpecificValueCaps` on Output Report 3, checking for **five mandatory PID Force Feedback Usages**:
   - `0x97`: Actuator Enable Mask (4-bit)
   - `0x70`: Actuator Magnitudes (4x 8-bit array for 4 rumble motors)
   - `0x50`: Pulse Duration (8-bit)
   - `0xA7`: Pulse Start Delay (8-bit)
   - `0x7C`: Loop Count (8-bit)
3. If any of these usages are absent, the driver aborts with `STATUS_UNSUCCESSFUL`, causing **Code 10**.

### The 116-Byte Compact Descriptor
The stock firmware reserves an exact 116-byte slot at `0x11414` for the descriptor. Extending beyond 116 bytes would push into GATT attribute tables and corrupt Bluetooth functionality.

We crafted an exact 116-byte descriptor combining the full 19-byte input report and all 5 rumble usages:
```
05 01        Usage Page (Generic Desktop)
09 05        Usage (Gamepad)
A1 01        Collection (Application)
85 01          Report ID (1)
15 00          Logical Minimum (0)
26 FF FF       Logical Maximum (65535)
75 10          Report Size (16)
19 30 29 32    Usage Minimum (X), Usage Maximum (Z/Rx)
09 35          Usage (Rz/Ry)
95 04          Report Count (4)
81 02          Input (Data, Var, Abs) - Sticks LX, LY, RX, RY (4x 16-bit)
05 02          Usage Page (Simulation Controls)
09 C5 09 C4    Usage (Brake / LT), Usage (Accelerator / RT)
95 02          Report Count (2)
81 02          Input (Data, Var, Abs) - Triggers LT, RT (2x 16-bit)
05 01          Usage Page (Generic Desktop)
09 39          Usage (Hat switch)
15 01          Logical Minimum (1)
25 08          Logical Maximum (8)
75 04 95 01    Report Size (4), Report Count (1)
81 42          Input (Data, Var, Abs, Null) - D-Pad (4-bit)
75 04 81 03    Report Size (4), Input (Const) - Padding (4-bit)
05 09          Usage Page (Button)
19 01 29 10    Usage Minimum (Button 1), Usage Maximum (Button 16)
15 00 25 01    Logical Min (0), Logical Max (1)
75 01 95 10    Report Size (1), Report Count (16)
81 02          Input (Data, Var, Abs) - 16 Buttons
75 20 95 01    Report Size (32), Report Count (1)
81 03          Input (Const) - Elite tail padding (32-bit)
05 0F          Usage Page (Physical Interface Device)
09 21          Usage (Set Effect Report)
85 03          Report ID (3)
A1 02          Collection (Logical)
09 97            Usage (DC Enable Actuators)
75 04 91 02      Output (Data, Var, Abs) - Enable mask (4-bit)
91 03            Output (Const) - Padding (4-bit)
09 70            Usage (Magnitude)
25 64            Logical Maximum (100)
75 08 95 04      Report Size (8), Report Count (4)
91 02            Output (Data, Var, Abs) - 4 Motor Magnitudes (LeftTrigger, RightTrigger, LeftHeavy, RightLight)
09 50            Usage (Duration)
09 A7            Usage (Start Delay)
09 7C            Usage (Loop Count)
26 FF 00         Logical Maximum (255)
95 03 91 02      Report Count (3), Output (Data, Var, Abs)
C0             End Collection
C0           End Collection
```
*(Exact size: 116 bytes. Eliminates Code 10 completely).*

---

## 5. Input Report Rewriting (Code Cave)

The stock firmware constructs a 10-byte input report at `sp` inside `0x59CC`:
```
[0] Hat (0..7 clockwise, 15 = center)
[1] Left Stick X    [2] Left Stick Y
[3] Right Stick X   [4] Right Stick Y
[5] RT (Right Trigger) [6] LT (Left Trigger)
[7] Buttons low:  bit0: A, bit1: B, bit2: L4, bit3: X, bit4: Y, bit5: R4, bit6: LB, bit7: RB
[8] Buttons high: bit2: Minus, bit3: Plus, bit4: Home, bit5: L3, bit6: R3
[9] Battery level
```

The hook at `0x5B38` intercepts the notification call and branches to the code cave at `0x12340`. The cave constructs the 19-byte Xbox payload:
- **Stick Axes [0..7]**: Reads native 16-bit Hall-effect stick RAM directly (`0x008433EC` base: `LX=+8`, `LY=+18`, `RX=+0`, `RY=+2`) as little-endian 16-bit words, bitwise-inverting `LX` and `RX` (`~val & 0xFFFF`) to match stock BLE polarity (`0x05AF6`/`0x05B0E`).
- **Triggers [8..11]**: Maps `stock[6]` to LT (`wire[8..9]`) and `stock[5]` to RT (`wire[10..11]`) shifted left by 2 (10-bit value in 16-bit field), correcting swapped triggers.
- **Hat [12]**: Maps stock 0..7 (center 15) to Xbox 1..8 (center 0).
- **Buttons [13..14]**: Masks buttons low (`& 0xDB`) and buttons high (`& 0x7C`), aligning them with the Xbox button bitmask.
- **Tail [15..18]**: Writes `stock[7..8]` paddle-derived byte to `wire[15]` and zeros `wire[16..18]` (previously duplicated the paddle byte into `wire[16]`).

> **Note on trailer budget & callback contract:** All trailer routines total **218 / 220 bytes** (`0x12340..0x1241A`). The GATT output entry (`0x1181C`) declares `attr_len = 8`, and live host-side byte sweeps confirmed value byte `0` arrives at `r0 + 9` (so `value[3..4]` = `r0 + 12..13`). Because only 2 bytes remain in the trailer, the handler does not add an explicit length check or parse the PID enable mask, duration, start delay, or loop count. Like stock 2.4G/USB XInput (`0x9768`), continuous rumble has no host-crash watchdog — it stops on `(0, 0)` or BLE disconnect.
>
> **Note on HID descriptor `0x97` & GAP name:**
> - Inside the exact 116-byte report map slot (0 bytes free), Usage `0x97` (4-bit actuator enable mask) inherits `Logical Minimum (0), Logical Maximum (1)` from the preceding Button item. Adding `25 0F` would exceed the 116-byte slot; Windows `xinputhid.sys` accepts the descriptor as written.
> - Only the PnP ID (`0x2A50` @ `0x11654`, value `0x11488`) is patched to `045E:0B13`. The GAP Device Name (`0x2A00` @ `0x1154C`, value `0x113A4`) and advertising name (`0x1131E`) remain `"8BitDo Ultimate 2C Wireless"`.
>
> **Note on input GATT characteristics:**
> - Primary input (handle `0x1D`, entry `0x117BC`, ref `0x117EC` → RAM `0x842E0C` init `[01, 01]` = Report ID `1`, Input): `alen = 8` applies only to GATT Read; ATT Notify (`0x0E654`) transmits our full 19-byte payload directly from the cave stack buffer.
> - Secondary stock input (handle `0x19`, entry `0x1175C`, ref `0x1178C` → RAM `0x842E10` init `[02, 01]` = Report ID `2`, Input, `alen = 2`): unused by our report map (no Report ID `2`).
>
> **Proof — no double-decrement at `0x9B7C` (stock disassembly):**
> ```asm
> 0x09B7A: tloadr   r2, [pc, #52]   ; r2 = 0x008434F9 (timer)
> 0x09B7C: tloadrb  r1, [r2, #0]    ; \
> 0x09B7E: tcmp     r1, #0          ;  | 8 bytes replaced by:
> 0x09B80: tjne     0x09BA0         ;  |   tjl 0x02500; tnop; tnop
> 0x09B82: tstorerb r1, [r2, #0]    ; /
> ...
> 0x09BA0: tsubs    r1, #1          ; <-- UNREACHABLE after hook!
> 0x09BA2: tj       0x09B82
> ```
> Our hook completely bypasses `0x09BA0` and decrements `0x8434F9` exactly **once** per 10 ms tick (a 1-tick buzz transitions `1 → 0` and zeroes `0x8434F7`/`0x8434F8` on the first tick).
>
> **Mode-gating proof for `0x456C` vs `0x9B7C`:**
> - `0x456C` (`stop_if_disconnected`) is reached only via `0x04510` (`0x0788C() == 0`, wireless) → `0x04552` (`0x06448() == 0`, BLE) → `0x04568` (BLE loop). It never runs in 2.4G or USB wired mode.
> - `0x9B68` (containing `0x9B7C`) runs in the shared main loop (`0x04500`). All three 2.4G/USB game-rumble callers (`0x07D9A`, `0x08BA8`, `0x09768`) pass `r2 = 0`, which hits `tjeq done` inside `0x02500` and leaves motors untouched. Timed buzzes (`r2 > 0`) auto-stop cleanly when their counter hits `0`. Live USB wired and 2.4G rumble behavior remain marked `needs-hardware-test`.

---

## 6. Force-Feedback Rumble: Scaling & Scheduling (2.4G Matched)

### The Scale Mismatch Problem
- Windows `xinputhid.sys!0x1400064b5` processes XInput rumble packets (`0..65535`). It passes each motor speed byte through a 256-entry lookup table at `0x140001020` that divides the value down to percent: **`0..100` (`0x00..0x64`)**.
- 8BitDo's internal hardware motor scheduler (`0x9B30`) and PWM controller (`0x9A04`) expect **`0..255`**.
- In the initial unscaled handler, passing raw `0..100` resulted in:
  - 100% in-game vibration $\rightarrow 100 / 255 =$ **only 39% power**.
  - 50% in-game vibration $\rightarrow 50 / 255 =$ **only 19% power**.
  - Speeds below 30% stalled below the motor deadzones (+13 and +20).

### The $2.5\times$ PWM Scaling Solution
In stock 2.4G mode, the USB dongle directly receives `0..255` from XInput over USB. Windows over Bluetooth Low Energy normalizes values down to `0..100`.
To match the exact 2.4G physical power curve, the handler scales Windows `0..100` by **$2.5\times$** via high-speed TC32 bit shifts, mapping $100 \rightarrow 250$ (matching the 255 peak of 2.4G mode), $50 \rightarrow 125$ (matching 128), and $25 \rightarrow 62$ (matching 64):

$$\text{speed} = (\text{val} \ll 1) + (\text{val} \gg 1) = 2.5 \times \text{val} \quad (\max 250 \approx 98\% \text{ PWM})$$

```asm
; Clamped 2.4G-Matched Continuous Motor Handler (52 bytes at 0x123C8)
; Clamps left/right to 0..100, scales 2.5x (0..250), clears 0x8434F9, calls 0x9B30(l, r, 0).
tpush   {r4, lr}
tadds   r4, r0, #0
tloadrb r0, [r4, #12]   ; Left magnitude
tcmp    r0, #100
tjls    left_ok
tmovs   r0, #100
left_ok:
tshftr  r3, r0, #1
tshftl  r0, r0, #1
tadds   r0, r0, r3      ; 2.5x (0..250)
tloadrb r1, [r4, #13]   ; Right magnitude
tcmp    r1, #100
tjls    right_ok
tmovs   r1, #100
right_ok:
tshftr  r3, r1, #1
tshftl  r1, r1, #1
tadds   r1, r1, r3      ; 2.5x (0..250)
tloadr  r3, =0x008434F9 ; Timed-buzz counter
tmovs   r2, #0
tstorerb r2, [r3, #0]   ; Override any active timed buzz
tjl     0x9B30          ; Infinite continuous hold (matches 2.4G/USB at 0x9768)
tmovs   r0, #0
tpop    {r4, pc}
```

### True Continuous Vibration (`r2 = 0`, matching stock 2.4G/USB)
Stock 2.4G/USB XInput (`0x9768`) passes `r2 = 0` to `0x9B30` for infinite continuous rumble until the host sends `(0, 0)`. In BLE mode, stock firmware defeated `r2 = 0` by calling `0x9B30(0, 0, 0)` unconditionally after the BLE loop (`0x456C`) every main-loop iteration.

- **BLE Loop Gate (`0x456C` → `0x123FC`)**: Replaces the unconditional wipe with a check against `*(uint8_t *)0x008436C4` (BLE connected flag) so motors are zeroed immediately on disconnect while staying active during continuous game rumble.
- **Timed-Buzz Auto-Stop (`0x9B7C` → `0x2500`)**: Inside the 10 ms tick (`0x9B68`), when `0x8434F9` transitions `1 → 0`, the hook zeroes `0x8434F7`/`0x8434F8` so timed buzzes (such as the 200 ms connect buzz at `0x40E8`) still stop on schedule. When `0x8434F9` is already `0` (continuous game rumble), motors run indefinitely until `(0, 0)` or disconnect.
- **TC32 `tnop` note**: TC32's executed `tnop` is **`0x06C0` (`c0 06`)**, not ARM Thumb's `0x46C0` (`c0 46` is `tstorerb r0, [r0, #27]` and only appears in unreachable stock alignment padding).
