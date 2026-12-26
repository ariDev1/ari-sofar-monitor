# ARI BTS 5K PCU selector memory and repeated-selection review (2026-12-26)

Scope: static, read-only inspection of the official V120005
`ESHV_ARM.bin` image (SHA-256
`71a34724dd18dc0f6175c824ac4dd7a92b3d550404abec79e0d3a77eaf9f2bc9`,
467,968 bytes). Both downloaded V120005 packages (2025-04-14 and 2026-05-07
BDU/BMS+PCU) contain the identical ARM image. No firmware executable was
run, no inverter/logger/PCU request was sent and no binary or disassembly dump
is stored in Git.

## 1. Selector memory location `0x04001A18`

All static references to the selector location are through the struct base
literal `0x04001A10` plus offset `+8`. A full literal scan found exactly five
references to that base and no other literal or direct interior pointer to
`0x04001A18`:

| Code offset | Access | Purpose |
|---|---|---|
| `0x23738` | `strh [base+8]` | Exact `0x6044/1` write handler (`0x236e8`), called from the Modbus dispatch path at `0x363f6` |
| `0x27252` | `strh [base+8]` | Initialization routine writes default `1` (`r5=1` set at `0x271b0`) after clearing/initializing RAM structures |
| `0x29d72` | `ldrb [base+8]` | Selector-dependent telemetry preparation; subtracts 1 and calls `0x39174` to populate the selected-module response buffer |
| `0x29f36` | `ldrh [base+8]` | Copies the halfword selector mirror into the `0x6044` readback response |
| `0x507d0`, `0x507e6`, `0x507e8` | `ldrh`/`strh`/`ldrb [base+8]` | Runtime validation/reset path `0x50768`: compares selector with a runtime limit byte; writes `1` when zero or above the limit, then calls `0x39174` before assembling its response |

### Write handler acceptance rules

`0x236e8` accepts only exact register `0x6044`, requires a single-word FC16
request, parses one U16 word, rejects zero, compares it with the runtime limit
byte at `0x3ec1c() + 0x5000 + 0xE19`, and stores the validated U16 value at
`[0x04001A10 + 8]`. It returns `0` for success (or returns `2`/`3` for
address/width/value rejection). It performs no independent serial or module
identity check, no rate limiting and no persistence call.

### RAM versus persistent storage and side effects

`0x04000000` is volatile data RAM, not flash/EEPROM: the image code occupies
file/runtime addresses below `0x00072400`, the same initialization routine
clears other locations in this region (for example `0x04001B40` at
`0x27212`), and the region is written directly with `strb`/`strh`/`str` at
runtime. The selector initialization path stores `1` in RAM rather than loading
a saved setting. None of the five selector-reference functions calls any
flash/EEPROM save routine, and no pointer to the selector location escapes to
another subsystem.

Therefore repeated selector writes change only a runtime shared RAM mirror:

* **No EEPROM/flash write or wear side effect** is present on selector write
  paths in this firmware image.
* **No durable selector persistence** is present: after restart/initialization
  the mirror is set to `1` unless firmware later changes it again.
* Persistence of unrelated controller settings (mode/schedule/etc.) is not
  affected by the selector write handler.

This static conclusion is limited to the documented exact `0x6044` write path;
it does not make repeated writes operationally risk-free because of the shared
reader side effects below.

## 2. Effect on BMS/PCU control and internal communication

The selector mirror is used only to select which cached module-table slot is
served in the Modbus response and what `0x6044` reads back. `0x39174` maps the
zero-based selector to an online module slot using the module table/bitmap and
copies that slot's identity/state/temperature/electrical words into the
response buffer. The selector is not referenced by any BMS write, PCU control
or internal bus transmit routine in the full literal scan.

Consequences:

* Changing the selector does **not** reconfigure BMS/PCU control or switch the
  physical module inside the acquisition loop; it changes the module whose
  cached telemetry is reported to Modbus readers.
* It is global shared state across all readers. A logger, LCD path or another
  Modbus client reading the PCU block while the selector is `2` can receive
  PCU 2 telemetry without a per-client selector context. The reviewed firmware
  has no per-client selector isolation.
* Invalid selection in `0x39174` (selector beyond online count or slot `>= 8`)
  returns without clearing the response buffer, so stale telemetry/identity
  words can be served. One response path (`0x50768`) clamps zero/out-of-limit
  values back to `1`, but it is a runtime side effect, not a restoration
  contract or audit record.
* `0x29F36` readback is a RAM mirror read, not independent PCU hardware
  confirmation. Acquisition must therefore bracket each selector operation with
  selector reads and serial-word identity verification.

## 3. Manufacturer restrictions on repeated selection

The reviewed V1.39/V1.22 manufacturer definitions describe `0x6044` only as
`PCU query control word`/`PCU_Inquire`, `U16`, RW, range `[1, 32]` selecting
the global PCU module. The inspected material contains no documented minimum
interval, maximum write count/rate or EEPROM-endurance warning for `0x6044`.
Static firmware confirms no rate limiter or endurance counter in the write
handler. Absence of a documented limit is not authorization for aggressive
polling: the global-reader effect, stale-buffer failure path and shared
acquisition ownership still require a conservative bounded cadence with
restoration verification.

## 4. Documented selector-free alternatives

No documented selector-free path exists for full per-module state,
temperatures, electrical values or serial of both installed PCUs in the
reviewed protocol tables. `0x6004/1` gives only the online population count;
`0x6010–0x602F` is the single selected-module bank controlled by `0x6044`.
V1.39/V1.36+ lists battery-cluster PCU software-version blocks
(`0x9420–0x9423` through `0x9500–0x9503` and `0x9620–0x9623` through
`0x9700–0x9703`) without mentioning selector writes, but these are software
version strings only and their support on ARI V120005/01.36 is not verified.
They are not a documented substitute for dual-module telemetry.

## 5. Engineering implications for optional automatic acquisition

The offline scheduler therefore must:

* use one exclusive acquisition owner and one gateway serial channel; no second
  poller/client;
* use a dedicated narrow selector authority (`0x6044/1`, FC16, values `[1,2]`)
  that cannot alter EMS mode/schedule and does not require an EMS manual-control
  handover;
* bound selector writes, verify selector/readback plus PCU serial identity, and
  restore selector `1` after every PCU 2 capture;
* persist a durable restoration obligation before selector transmission and
  fail closed if restoration cannot be verified;
* keep protection/essential reads ahead of selector steps and keep the
  historical sequential capture separate from live PCU 1 scheduled telemetry.
