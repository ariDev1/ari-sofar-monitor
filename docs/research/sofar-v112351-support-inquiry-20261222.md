# Draft SOFAR support inquiry — ARI V120005 to V112351 Austria migration (2026-12-22)

Status: draft technical inquiry only; nothing was sent and no migration is authorized.
Private inverter serial is intentionally omitted; supply it separately to SOFAR if required.

Please confirm in writing for the exact unit described (model HYD 10KTL-3PH, hardware register V001, firmware/protocol V120005/01.36, Austria country code 0x2004=[3328], safety 0x2005=[1008]; serial supplied separately/on request):

1. Is archive HYD 5-20KTL-3PH_Firmware_V112351-51-51 (Österreich) (SHA-256 d614acb6...597f) approved for this exact HYD 10KTL-3PH hardware revision V001 and serial range, and for a downgrade from V120005/01.36 to V112351/01.08?
2. The V112351 archive contains ESHV_ARM/DM/DS.bin V112351 plus safety/013-000-1051.txt (13,00,1051) and no ESHV_SAFETY.bin. Our unit currently has V120005 ESHV_SAFETY.bin matching safety 0x2005=[1008]; Labor reference reports V112351 with safety 0x2005=[608]. How do 1008, 608 and 1051 map to Austrian grid-code/safety profiles, is 1051 approved for this unit, and why is ESHV_SAFETY.bin absent from V112351?
3. Our unit reports BMS 0x900B=[10033] and LCD BDU V010011 / PCU V010033. V112351 (2024-04-07) predates the V010033 BMS/PCU (2026-04-15) and V010011 BDU (2024-11-11) release notes, and the V010033 note lists compatibility with HYD V120005 and ESI 3-6K-S1 V050023 only. Is V112351 approved with this installed BDU V010011 / BMS+PCU V010033 BTS 5K stack, or which battery firmware must be changed?
4. Does V112351 preserve our existing 14-character inverter serial unchanged (readback 0x0445/7), and does it support the serial generation/display/storage scheme used by our V120005 unit? Provide the supported serial format/range and any serial binding for this package.
5. What are the exact approved flash order/files (ARM, DM, DS, safety/country), required inverter/battery/grid state, interface/tool, interruption handling, and success readback criteria for this downgrade? Are the locally preserved V120005 packages (SHA-256 0212bf7a...8927 and 366d65fe...bcf8) approved for rollback, including any required BDU/BMS/PCU or safety restoration?
6. Is configured logger LSW3_15_MQTT_270A_1.22 with CHINT DTSU666 and protocol 01.08 supported by V112351, or what logger/meter/protocol changes are required?
7. Please provide V112351/protocol 01.08 release notes and register-semantics changes affecting Unbalanced Support 0x1038, PCC source 0x1060, feed-in limitation 0x1023/0x1024, remote power block 0x1105–0x110B, Passive 0x1110/0x1184/0x1187, EPS/recovery buffer 0x1029/0x1052, BMS alarm 0x9016 bit28 and temperature/sleep behavior.
8. Can you confirm whether the V112351 ESHV_ARM/DM/DS binaries in this archive are the exact builds installed on a HYD 8KTL-3PH reporting V112351/01.08 safely 608, or provide the build/hash matching that configuration?

Please confirm supported/unsupported status explicitly for each item; absent confirmation we will keep the unit unchanged (NO-GO for migration).
