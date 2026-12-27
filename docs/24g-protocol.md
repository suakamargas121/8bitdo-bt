# 8BitDo Ultimate 2C 2.4GHz Adapter Protocol Spec

> **UNVERIFIED / DO NOT BUILD FROM YET:** Reverse-engineered statically from `8bitdo_ultimate_2c_adapter_v1.03.dat` only. Earlier RE notes conflict on radio rate/channel (`2 Mbps / 2450 MHz` vs `1 Mbps / 2425 MHz`), and the `0x0404 = 0xFA` CRC-16 polynomial/init and whitening settings remain open. Do not treat this spec as build-ready for an nRF52840 dongle until confirmed over the air.

Reverse-engineered from `8bitdo_ultimate_2c_adapter_v1.03.dat` (Telink TC32 binary, `0x1C`-byte wrapper + `0xA000`-byte image loaded at `0x006000`, model ID `0x301C`).

---

## 1. Radio PHY & Framing (Telink Private 2M / TPLL / ESB-style)

Initialized at `fw+0x6FC0` (`0x00CFC0`) via `rf_drv_init(0x100)` (`fw+0x836C`):

| Parameter | Observed Value / Call | Notes for nRF52840 `NRF_RADIO` |
|---|---|---|
| **Modulation / Data Rate** | `rf_drv_init(0x100)` (`0x00FB6C` table, 19 entries) | **2 Mbps GFSK** (`MODE = MODE_Nrf_2Mbit` or `MODE_Ble_2Mbit` depending on deviation/BT) |
| **Preamble** | `0x0402 = 0x44`, then `fw+0x1FC4(1)` clears `[4:0]` and sets `1` (`0x41`) | **1-byte preamble** (standard 2M/1M ESB uses 1-byte `0x55`/`0xAA`; check `PCNF0` `PLEN = 8bit`) |
| **Baseband Control** | `0x0400 = 0x1F`, `0x0404 = 0xFA`, `0x0421 = 0xA1`, `0x0430 = 0x3C` | Telink Private 2M / ShockBurst-compatible framing (`TX_DS`, `RETRY_HIT`, `INVALID_PID` IRQs) |
| **Access Address Length** | `fw+0x1FE8(5)` (`fw+0x6FE8`) | **5-byte** RF address (`BALEN = 4` + 1-byte prefix in `nRF52840`) |
| **RX Buffer** | `fw+0x78FC(rx_buf, 0x40)` (`0x00842F4C`, 64 bytes) | DMA header + payload; payload begins at `rx_buf + 5` (`fw+0x0C1C`) |
| **RF Power** | `fw+0x1F54(0x21)` (`fw+0x700A`) | Index `0x21` (33) |

> **Open verification item for over-the-air bring-up:** Confirm the exact `0x0404 = 0xFA` CRC-16 polynomial / initial value and whether whitening is disabled or enabled when testing against the live controller on the nRF52840.

---

## 2. RF Addresses & Channel Hopping

### Default / Pairing Address (`0x00EC1C` / `fw+0x8C1C`)
```text
31 A7 A3 EA 1B
```
* Stored/used during pairing when `ch_idx == 1` and not paired (`fw+0x0F8A`).
* Paired 5-byte RF address is stored in RAM at `0x008430DC` (updated via `set_rf_address` at `fw+0x0A10`).

### Channel Table (`0x008430EC`, 2 bytes)
* **`ch[0]`** (`RFCH_WithAddre` at `fw+0x08E8`):
  ```c
  uint8_t sum = addr[0] + addr[1] + addr[2] + addr[3] + addr[4];
  uint8_t ch0 = (sum % 156) + 2; // fw+0x01B8(sum, 156) + 2
  ```
* **`ch[1]`** (`fw+0x097C` / `fw+0x6FD6`):
  ```c
  uint8_t ch1 = 50; // 0x32 (2450 MHz)
  ```
* Note: On `0x8D`/`0x8E`/`0x8F`/`0x90` input packets, `fw+0x0CA8` copies 2 bytes from `pkt[1..2]` into `ch_table` (`0x008430EC`).

---

## 3. Over-the-Air Packet Formats

### Controller → Dongle (`rx_buf + 5`)

#### A. Input / Status Packet (`20` bytes, `pkt[0]` in `{0x8D, 0x8E, 0x8F, 0x90}`)
Parsed at `fw+0x0C60` (copied to `0x00843108` / `0x008430F4`) and converted to USB XInput (`0x14` bytes) at `fw+0x12F0`:

| Offset | Size | Field | Notes |
|---|---|---|---|
| `0` | 1 | Packet type | `0x8D` (141), `0x8E` (142), `0x8F` (143), `0x90` (144) |
| `1..2` | 2 | Channel info | Copied to `0x008430EC` (`ch[0..1]`) at `fw+0x0CA8` |
| `3..6` | 4 | Buttons (u32 LE) | Remapped to Xbox 360 buttons at `fw+0x1340` (see bit map below) |
| `7..8` | 2 | Left Stick X (u16 LE) | Converted via `0x7FFF - val` (`fw+0x142E`) |
| `9..10` | 2 | Left Stick Y (u16 LE) | Converted via `0x7FFF - val` (`fw+0x1434`) |
| `11..12` | 2 | Right Stick X (u16 LE) | Converted via `0x7FFF - val` (`fw+0x1450`) |
| `13..14` | 2 | Right Stick Y (u16 LE) | Converted via `0x7FFF - val` (`fw+0x1456`) |
| `15` | 1 | Left Trigger (LT) | Copied to XInput byte `3` (`fw+0x148A`) |
| `16` | 1 | Right Trigger (RT) | Copied to XInput byte `4` (`fw+0x148A`) |
| `17` | 1 | Reserved / status | Excluded from checksum (`sum(pkt[0..16])` sums 17 bytes at indices `0..16`, `fw+0x0c70` loops `r3 < 0x11`) |
| `18..19` | 2 | Checksum (u16 LE) | `sum(pkt[0..16]) == u16_le(pkt[18..19])` (`fw+0x0C70`–`0x0C80`) |

*(Note: when `pkt[0] == 0x8E`, `rx_buf[0x17]` and `rx_buf[0x18]` are also read at `fw+0x0CB8`.)*

**Button Bit Mapping (`pkt[3..6]` u32 LE → Xbox 360 16-bit button word):**
* Bit `0` → `0x0010` (Start / Menu)
* Bit `1` → `0x0040` (L3)
* Bit `2` → `0x0080` (R3)
* Bit `3` → `0x0020` (Back / View)
* Bit `4` → `0x4000` (X)
* Bit `5` → `0x8000` (Y)
* Bit `6` → `0x0008` (D-pad Right)
* Bit `7` → `0x0004` (D-pad Left)
* Bit `8` → `0x0002` (D-pad Down)
* Bit `9` → `0x0001` (D-pad Up)
* Bit `10` → `0x0100` (LB)
* Bit `11` → `0x0200` (RB)
* Bit `12` → `0x2000` (B)
* Bit `13` → `0x1000` (A)
* Bit `17` → Guide / Home trigger (`0x00843063` counter at `fw+0x13EE`)

#### B. Pairing Request (`7` bytes, `pkt[0] == 0x92`)
* At `fw+0x0C3C`, 7 bytes are copied to `0x0084311C` and pairing state flag is set (`fw+0x12C8`).

---

### Dongle → Controller (TX Payloads)

#### A. Rumble / Output Packet (`7` bytes, `fw+0x0A58`)
```text
[0] = 0x91
[1] = rumble_left   (0x00842F15)
[2] = rumble_right  (0x00842F16)
[3] = byte 3
[4] = byte 4
[5] = byte 5
[6] = (sum(bytes[0..5])) & 0xFF
```

#### B. Pairing Response Packet (`7` bytes, `fw+0x0AC8`)
```text
[0] = 0x93
[1..5] = paired 5-byte RF address (from 0x008430DC)
[6] = (sum(bytes[0..5])) & 0xFF
```
