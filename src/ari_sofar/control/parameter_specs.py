"""Read-only control parameter and AC-regulation evidence catalogues.

These display/evidence metadata tables define parameter identities, documented
ranges, register addresses, restrictions and proposal-editable flags. They do
not grant execution authority; physical command policy remains in
``command.unbalanced_support`` and ``control.interactive``.
"""
from __future__ import annotations


PARAMETERS = (
    {
        "key": "energy_storage_mode",
        "label": "Energy storage operating mode",
        "register": "0x1110", "address": 0x1110, "width": 1,
        "data_type": "U16", "unit": "mode",
        "sign_convention": "Enum (unsigned): 0 self-use, 1 time-of-use, 2 timed, 3 Passive, 4 Peak Shaving",
        "documented_range": {"min": 0, "max": 4},
        "range_evidence": "SOFAR V1.22/V1.41/V1.43 enum 0..4; manual V13.2 modes; reviewed command scope exposed: 0 self-use, 3 Passive, 4 Peak Shaving (TOU/timed not exposed)",
        "evidence_source": "SOFAR V1.22 row 620; V1.41/V1.43 sections 4.5/5.12; manual V13.2 sections 7.3.1/7.3.4/7.3.5",
        "proposal_editable": True, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Self-use"}, {"value": 3, "label": "3 · Passive"},
                    {"value": 4, "label": "4 · Peak Shaving"}],
        "evidence_key": "energy_storage_mode",
        "restriction": ("Restricted: mode-transition precedence/activation semantics and "
                        "Peak Shaving/Passive behavior are not physically verified for V120005/01.36; "
                        "physical command gateway, authorization and safety prerequisites are not satisfied."),
    },
    {
        "key": "timeout_s",
        "label": "Communication timeout",
        "register": "0x1184", "address": 0x1184, "width": 1,
        "data_type": "U16", "unit": "s",
        "sign_convention": "Unsigned seconds; 0 disables the Passive communication timeout",
        "documented_range": {"min": 0, "max": 65535},
        "range_evidence": "SOFAR V1.22 row 654; V1.41/V1.43 section 5.11 [0,65535] s",
        "evidence_source": "SOFAR V1.22/2021/V1.41/V1.43; 0x1185 must be written with 0x1184",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_timeout",
        "restriction": ("Restricted: reviewed scheduling experiment keeps stored "
                        "watchdog timeout/action 0/0 disabled/inert and does not write "
                        "0x1184/0x1185; no automatic fallback is assumed; supervised "
                        "restoration and independent electrical shutdown remain required."),
    },
    {
        "key": "timeout_action",
        "label": "Timeout fallback action",
        "register": "0x1185", "address": 0x1185, "width": 1,
        "data_type": "U16", "unit": "mode",
        "sign_convention": "0 Standby (common documentation); 1 conflicts: restore previous mode (V1.22/2021) vs Hold last state (V1.41/V1.43)",
        "documented_range": {"min": 0, "max": 1},
        "range_evidence": "V1.22 row 655/2021 row 1185 vs V1.41/V1.43 sections 5.11 conflicting action-1 semantics",
        "evidence_source": "SOFAR V1.22, 2021-10-14 PDF, V1.41/V1.43 section 5.11",
        "proposal_editable": False, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Standby"}, {"value": 1, "label": "1 · Conflicting semantics"}],
        "evidence_key": "passive_timeout_action",
        "restriction": "Read-only: timeout action 1 semantics conflict between protocol revisions; semantics must be established before editing.",
    },
    {
        "key": "gdes_w",
        "label": "Desired grid power — Gdes",
        "register": "0x1187/2", "address": 0x1187, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "+ = grid import, − = grid export (manufacturer documented)",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.22 row 657/2021 row 1187/V1.41/V1.43 section 5.12 I32 W",
        "evidence_source": "SOFAR V1.22/2021/V1.41/V1.43; reviewed physical block is six-word 0x1187/6; ten-word extension read-only preserved",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_manual_gdes",
        "restriction": ("Restricted: reviewed physical scheduling uses six-word FC16 0x1187/6 "
                        "Gdes (+ grid import / − export), Blo (+ charge / − discharge), Bup "
                        "(0..400 W maximum charge) within explicit authorization bounds "
                        "(reviewed Gdes -500..+400 W, Blo -200..+400 W); ten-word 0x118D-0x1190 extension is "
                        "not written; Gdes targets grid exchange but does not guarantee actual "
                        "zero import/export."),
    },
    {
        "key": "blo_w",
        "label": "Lower battery power bound — Blo",
        "register": "0x1189/2", "address": 0x1189, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "+ = battery charging, − = discharging (V1.22/V1.41; 2021 row 1189 text conflict preserved)",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.22 row 659/V1.41/V1.43 section 5.12 I32 W; Blo <= Bup policy",
        "evidence_source": "SOFAR V1.22/V1.41/V1.43; 2021 PDF row 1189 has a text conflict",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_battery_min",
        "restriction": ("Restricted: reviewed six-word FC16 0x1187/6 block writes Gdes/Blo/Bup "
                        "within explicit authorization bounds and preserves Blo <= Bup; Blo "
                        "positive charges / negative discharges (reviewed -200..+400 W); "
                        "watchdog remains 0/0 disabled and restoration preserves original block."),
    },
    {
        "key": "bup_w",
        "label": "Upper battery power bound — Bup",
        "register": "0x118B/2", "address": 0x118B, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "+ = battery charging, − = discharging",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.22 row 661/V1.41/V1.43 section 5.12 I32 W; Blo <= Bup policy",
        "evidence_source": "SOFAR V1.22/V1.41/V1.43; 6-word and 10-word block compatibility unresolved",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_battery_max",
        "restriction": ("Restricted: reviewed six-word FC16 0x1187/6 block writes Gdes/Blo/Bup "
                        "within explicit authorization bounds and preserves Blo <= Bup; Bup "
                        "positive = maximum charging (reviewed 0..400 W); watchdog remains 0/0 "
                        "disabled and restoration preserves original block."),
    },
    {
        "key": "allowed_feed_in_w",
        "label": "Allowed feed-in power",
        "register": "0x118D/2", "address": 0x118D, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "Conflicting: V1.41/V1.43 scope + import / − export vs 2021/community upper-bound usage; sign/order unverified",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.41/V1.43 section 5.12 row 4 I32 W; 2021 row 118D legacy Gdzup conflict",
        "evidence_source": "Actual FC03 physical readback acquired (0 W); semantics conflict unresolved",
        "proposal_editable": False, "proposal_kind": "integer",
        "evidence_key": "passive_allowed_feed_in",
        "restriction": "Read-only: sign/ordering semantics and write compatibility are unverified; actual value is displayed but cannot be edited.",
    },
    {
        "key": "allowed_grid_import_w",
        "label": "Allowed grid import power",
        "register": "0x118F/2", "address": 0x118F, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "Conflicting: V1.41/V1.43 scope + import / − export vs 2021/community lower-bound usage; sign/order unverified",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.41/V1.43 section 5.12 row 5 I32 W; 2021 row 118F legacy Gdzlo conflict",
        "evidence_source": "Actual FC03 physical readback acquired (0 W); semantics conflict unresolved",
        "proposal_editable": False, "proposal_kind": "integer",
        "evidence_key": "passive_allowed_grid_import",
        "restriction": "Read-only: sign/ordering semantics and write compatibility are unverified; actual value is displayed but cannot be edited.",
    },
)

PARAMETER_BY_KEY = {item["key"]: item for item in PARAMETERS}

# AC-power-regulation settings identified from manual V13.2 and protocol
# documents.  This table is evidence/display metadata; only the three settings
# with a verified persisted readback and mask-supported addresses are offered
# as preparation-only proposals.  No entry grants physical execution.
AC_REGULATION_SETTINGS = (
    {
        "key": "feed_in_limitation_mode",
        "label": "Feed-in limitation enable / regulation method",
        "register": "0x1023/1", "address": 0x1023, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "mode",
        "documented_range": {"min": 0, "max": 3},
        "documented_meaning": (
            "Single mode register encoding feed-in/anti-backflow enable and "
            "regulation method. 2021: 0 disabled, 1 default anti-backflow, 2 "
            "average-power anti-backflow. V1.22: 0-2 plus 3 phase-power mode. "
            "V1.41/V1.43: 0 disabled, 1 default mode, 2 total-power mode, 3 "
            "phase-power mode. Manual V13.2 names Disable, Three phase limit "
            "and Feed-in Limit (feeding phases only), but does not map the app "
            "labels to enum values."),
        "evidence_source": (
            "SOFAR 2021-10-14 PDF row 1023; V1.22 sheet 3 row 506; V1.41/V1.43 "
            "section 5.5; manual V13.2 section 5.11 and 7.4.3 item 3"),
        "firmware_applicability": (
            "Read-verified on ARI V120005/01.36 (0) and Labor V112351/01.08 (0); "
            "write enum mapping/applicability not manufacturer-confirmed"),
        "mask_name": "config_basic_mask", "mask_address": 0x1000,
        "evidence_key": "export_limitation_mode",
        "proposal_editable": True, "proposal_kind": "select",
        "choices": [
            {"value": 0, "label": "0 · Disabled (all revisions)"},
            {"value": 1, "label": "1 · Default feed-in / anti-backflow (all revisions)"},
        ],
        "restriction": (
            "Restricted preparation only: only modes 0 (disabled) and 1 "
            "(default feed-in/anti-backflow) are common across revisions; modes "
            "2/3 conflict between documents and are not offered. Manual-label "
            "mapping and V120005/01.36 write applicability remain unverified; "
            "0x1023 is grouped with 0x1024; no physical command is executable "
            "outside explicit gateway-verified authorization."),
    },
    {
        "key": "feed_in_power_limit_w",
        "label": "Feed-in power limit",
        "register": "0x1024/1", "address": 0x1024, "width": 1,
        "data_type": "U16/I16 (revision conflict)", "scale": 100, "unit": "W",
        "documented_range": {"min": 0, "max": 6553500},
        "documented_meaning": (
            "Feed-in maximum power. 2021/V1.22 document U16 x100 W (0..65535 "
            "raw); V1.41/V1.43 document I16 x0.1 kW (raw -32768..32767). "
            "Manual V13.2 labels the app value in kW. sofar-modbus says 0x1023 "
            "and 0x1024 must be written together; the manufacturer V1.41 table "
            "lists a 1023/2 MLD block."),
        "evidence_source": (
            "SOFAR 2021-10-14 PDF row 1024; V1.22 sheet 3 row 507; "
            "V1.41/V1.43 section 5.5; manual V13.2 section 7.4.3 item 3"),
        "firmware_applicability": (
            "Read-verified on ARI V120005/01.36 (0) and Labor V112351/01.08 (0); "
            "signed/unsigned type and write grouping applicability unverified"),
        "mask_name": "config_basic_mask", "mask_address": 0x1000,
        "evidence_key": "export_power_limit",
        "proposal_editable": True, "proposal_kind": "integer",
        "proposal_step": 100,
        "restriction": (
            "Restricted preparation only: U16 x100 W vs I16 x0.1 kW conflict, "
            "signed/negative semantics, 0x1023/2 write grouping and V120005/01.36 "
            "applicability are unverified; proposal is bounded to non-negative "
            "multiples of 100 W within EMS research limits; no physical execution."),
    },
    {
        "key": "unbalanced_support",
        "label": "Unbalanced Support",
        "register": "0x1038/1", "address": 0x1038, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "mode",
        "documented_range": {"min": 0, "max": 1},
        "documented_meaning": (
            "0 Disabled, 1 Enabled. Manual V13.2 section 7.4.3 item 11: with the "
            "supplied three-phase smart meter and correct phase correlation, "
            "per-phase output current of the inverter responds independently; "
            "setting only allowed if parallel is disabled. Documented as "
            "per-phase current/local-load/zero-export response, not a signed "
            "per-phase active-power target."),
        "evidence_source": (
            "SOFAR 2021 PDF Basic Configuration 0x1038; V1.22 row 527; "
            "V1.41/V1.43 section 4.1; manual V13.2 sections 3.5.7/7.4.3 item 11"),
        "firmware_applicability": (
            "Read-verified enabled (1) on both ARI V120005/01.36 and Labor "
            "V112351/01.08; effective behavior/firmware prerequisites unverified"),
        "mask_name": "config_basic_mask", "mask_address": 0x1000,
        "evidence_key": "unbalanced_support",
        "proposal_editable": True, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Disabled"},
                    {"value": 1, "label": "1 · Enabled"}],
        "restriction": (
            "Restricted preparation only: effective per-phase current vs active-"
            "power behavior, phase/CT correlation, app FAIL cause and retention "
            "in Passive/Peak Shaving are unverified; no physical execution."),
    },
    {
        "key": "power_control_flags",
        "label": "Remote power-control enable flags",
        "register": "0x1105/1", "address": 0x1105, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "bitmask",
        "documented_range": {"min": 0, "max": 65535},
        "documented_meaning": (
            "Power_Control flags in the Remote Control block. Common 2021/V1.22 "
            "bits: bit0 active-power enable, bit1 reactive enable, bit2 reactive "
            "mode (0 Q setpoint / 1 PF setpoint). V1.22 adds bits 3-4 SVG enable/"
            "mode and bit5 SVG PF compensation, bit8 night operation; V1.41/V1.43 "
            "rename the block Power Scheduling. Older V1.17/V1.22/2023 documents "
            "mark the block volatile for frequent real-time writes; V1.41/V1.43 "
            "do not repeat that wording. Unknown bits are preserved as raw."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 611 Power_Control; 2021 PDF 0x1105; "
            "V1.41/V1.43 [Power Scheduling] Enable; V1.43 0x1105/4 example"),
        "firmware_applicability": (
            "Remote1 mask supports 0x1105 and persisted FC03 reads are present "
            "on ARI V120005/01.36 and Labor V112351/01.08; actual behavior under "
            "nonzero flags, version-dependent bits and write acceptance are "
            "unverified locally"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "power_control_flags",
        "access": ("RW/RWV documented in manufacturer protocol; FC03 read-only "
                   "research evidence in this viewer; no write enabled"),
        "proposal_editable": False, "proposal_kind": "readonly",
        "restriction": (
            "Read-only research inventory: highest-priority candidate for a "
            "separately authorized future commissioning test. Firmware-dependent "
            "bits 3-5/8, grouping with setpoints, interaction with Self-use/"
            "Passive/feed-in/PCC purchase controls and restoration ordering are "
            "unverified. No physical write is enabled by this viewer."),
    },
    {
        "key": "active_export_limit",
        "label": "Active power output (export) limit",
        "register": "0x1106/1", "address": 0x1106, "width": 1,
        "data_type": "U16", "scale": 0.1, "unit": "%",
        "documented_range": {"min": 0, "max": 1000},
        "documented_meaning": (
            "Percentage of maximum active power output under remote power "
            "control (0..1000 = 0.0..100.0 % in 2021/V1.22/V1.41; V1.43 extends "
            "the documented range to 0..1100 = 0.0..110.0 %). It is an aggregate "
            "inverter output percentage, not a direct PCC-W target or battery "
            "charge command; effective only under 0x1105 active-control flags "
            "according to manufacturer/V1.17 semantics."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 612 Active_Power_Export_Limit; 2021 PDF "
            "0x1106; V1.41/V1.43 [Power Scheduling] Output active power percentage"),
        "firmware_applicability": (
            "Mask-supported and persisted FC03 reads exist on both devices; "
            "nonzero-flag behavior, interaction with Self-use/Passive/feed-in "
            "limits and V120005 write acceptance unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "active_export_limit",
        "access": ("RW/RWV documented; FC03 read-only research evidence in this "
                   "viewer; no write enabled"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only research inventory: aggregate percentage output limit, "
            "not an independent per-phase or battery-charge target. Paired "
            "0x1105/0x1106 block-write examples exist, but V1.43 range differs "
            "and exact grouping/priority/restoration must be established before "
            "any separately authorized physical write."),
    },
    {
        "key": "active_import_limit",
        "label": "Active power input (import) limit",
        "register": "0x1107/1", "address": 0x1107, "width": 1,
        "data_type": "U16", "scale": 0.1, "unit": "%",
        "documented_range": {"min": 0, "max": 1000},
        "documented_meaning": (
            "Percentage of maximum active power input under remote power control "
            "(0..1000 = 0.0..100.0 %). Aggregate input percentage, not direct W "
            "PCC purchase control or battery target; effective only under 0x1105 "
            "active-control flags according to manufacturer semantics."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 613 Active_Power_Import_Limit; 2021 PDF "
            "0x1107; V1.41/V1.43 [Power Scheduling] Input active power percentage"),
        "firmware_applicability": (
            "Mask-supported and persisted FC03 reads exist on both devices; "
            "nonzero-flag behavior and V120005 write applicability unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "active_import_limit",
        "access": ("RW/RWV documented; FC03 read-only research evidence in this "
                   "viewer; no write enabled"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only research inventory: aggregate percentage input limit, not "
            "per-phase or battery authority. Write grouping, priority versus "
            "Self-use/Passive/PCC purchase control and exact original-word "
            "restoration remain unverified; no physical write enabled."),
    },
    {
        "key": "reactive_power_setpoint",
        "label": "Reactive power target",
        "register": "0x1108/1", "address": 0x1108, "width": 1,
        "data_type": "I16", "scale": 0.1, "unit": "%",
        "documented_range": {"min": -1000, "max": 1000},
        "documented_meaning": (
            "Reactive power percentage target -1000..1000 (-100.0..100.0 %); "
            "2021 PDF/V1.22 define positive at the inverter end as leading and "
            "negative as lagging; model-dependent limit unresolved. Requires "
            "0x1105 bit1 reactive enable with bit2 clear for Q setpoint mode "
            "(bit2 set selects PF target 0x1109 instead)."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 614 Reactive_Power_Setting; 2021 PDF "
            "0x1108 (sign convention); V1.41/V1.43 [Power Scheduling] Reactive "
            "power percentage"),
        "firmware_applicability": (
            "Mask-supported and persisted FC03 reads exist on both devices; "
            "signed semantics, model limits, nonzero-flag electrical effect and "
            "V120005 write applicability unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "reactive_power_setpoint",
        "access": ("RW/RWV documented; FC03 read-only research evidence in this "
                   "viewer; no write enabled"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only research inventory; highest-priority candidate for a "
            "future separately authorized reactive-control test. Aggregate "
            "inverter reactive target, not per-phase active power or battery "
            "charge; sign/effect on delta-capacitor LOAD and grid import must be "
            "measured, and exact original words/flags restored. No physical write "
            "enabled."),
    },
    {
        "key": "power_factor_setpoint",
        "label": "Power factor target",
        "register": "0x1109/1", "address": 0x1109, "width": 1,
        "data_type": "I16", "scale": 0.01, "unit": "p.u.",
        "documented_range": {"min": -100, "max": 100},
        "documented_meaning": (
            "Power factor target -100..100 (-1.00..1.00 p.u.); 2021 PDF/V1.22 "
            "positive leading / negative lagging at inverter end; model-dependent "
            "minimum unresolved. Requires 0x1105 bit1 and bit2 set; mutually "
            "exclusive with the 0x1108 reactive-Q target."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 615 Power_Factor_Setting; 2021 PDF "
            "0x1109; V1.41/V1.43 [Power Scheduling] Power factor target"),
        "firmware_applicability": (
            "Mask-supported and persisted FC03 reads exist on both devices; "
            "nonzero-flag behavior, model limits, sign and write applicability "
            "unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "power_factor_setpoint",
        "access": ("RW/RWV documented; FC03 read-only research evidence in this "
                   "viewer; no write enabled"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only research inventory: aggregate PF target mutually exclusive "
            "with Q target; requires bit1+bit2 flag grouping and exact "
            "original PF/flags restoration. No physical write enabled."),
    },
    {
        "key": "active_power_limit_speed",
        "label": "Active power limit change rate",
        "register": "0x110A/1", "address": 0x110A, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "%",
        "documented_range": {"min": 1, "max": 65535},
        "documented_meaning": (
            "Active power limit change rate. 2021/V1.22: U16 x1 % [1..65535] "
            "tied to remote active-power control. V1.43 documents [Power "
            "Scheduling] Active power ramp rate with raw range [0..65535] and "
            "unit 1Pn/min; the revision unit conflict is preserved and no "
            "editable setpoint is exposed."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 616 Active_Power_Limit_Speed; 2021 PDF "
            "0x110A; V1.41/V1.43 [Power Scheduling] Active power ramp rate"),
        "firmware_applicability": (
            "Mask-supported on both devices; earlier readback verified [100], "
            "but current production evidence lacks the row and V120005 scale/unit "
            "and write applicability are unresolved"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "active_power_limit_speed",
        "access": ("RW/RWV documented; read-only/unavailable in this viewer; no "
                   "write enabled"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only research inventory: V1.22 percent-rate versus V1.43 Pn/min "
            "unit conflict and missing current persisted readback prevent an "
            "editable proposal. Preserve/restore exact original words if later "
            "commissioned."),
    },
    {
        "key": "reactive_power_response_time",
        "label": "Reactive power response time",
        "register": "0x110B/1", "address": 0x110B, "width": 1,
        "data_type": "U16", "scale": 0.1, "unit": "s",
        "documented_range": {"min": 0, "max": 65535},
        "documented_meaning": (
            "Reactive power response time U16 x0.1 s [0..6553.5 s], tied to "
            "remote reactive/PF control flags."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 617 Reactive_Power_Response_Time; 2021 PDF "
            "0x110B; V1.41/V1.43 [Power Scheduling] Reactive power response time"),
        "firmware_applicability": (
            "Mask-supported on both devices; earlier readback verified [1] "
            "(0.1 s), but current production evidence lacks the row and V120005 "
            "write applicability is unresolved"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "reactive_power_response_time",
        "access": ("RW/RWV documented; read-only/unavailable in this viewer; no "
                   "write enabled"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only research inventory: requires fresh readback and separate "
            "explicit commissioning; preserve/restore exact original words and "
            "verify interaction with reactive/PF flags before any write."),
    },
    {
        "key": "pcc_purchase_control_enable",
        "label": "PCC Purchase Control enable",
        "register": "0x106A/1", "address": 0x106A, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "mode",
        "documented_range": {"min": 0, "max": 1},
        "documented_meaning": (
            "0 Disabled, 1 Enabled. V1.22: PCCInputPowerControl (total purchase-"
            "power limit enable). V1.41/V1.43: Grid import enable. Manual V13.2 "
            "item 12 describes PCC Buy Control; total-power scope only."),
        "evidence_source": (
            "SOFAR V1.22 sheet 3 row 570; V1.41/V1.43 section 5.7; manual V13.2 "
            "section 7.4.3 item 12"),
        "firmware_applicability": (
            "Research FC03 read on both devices returned 0, but config-battery "
            "capability mask declares 0x106A unsupported; write applicability "
            "on V120005/01.36 and V112351/01.08 unverified"),
        "mask_name": "config_battery_mask", "mask_address": 0x1040,
        "evidence_key": "pcc_input_power_control",
        "proposal_editable": False, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Disabled"},
                    {"value": 1, "label": "1 · Enabled"}],
        "restriction": (
            "Read-only: capability mask declares 0x106A unsupported despite a "
            "successful bounded research read returning 0; write availability, "
            "firmware applicability and interaction with export limits are "
            "unverified. No control is exposed."),
    },
    {
        "key": "pcc_purchase_power_limit_w",
        "label": "PCC Purchase Power / grid import limit",
        "register": "0x106B/1", "address": 0x106B, "width": 1,
        "data_type": "U16", "scale": 100, "unit": "W",
        "documented_range": {"min": 0, "max": 6553500},
        "documented_meaning": (
            "Maximum total power purchased from the PCC (manual V13.2 item 12); "
            "V1.22 PCCInputLimitPower x100 W; V1.41/V1.43 Grid import power "
            "limit U16 x0.1 kW [0..65535]. Total-power scope; not per-phase."),
        "evidence_source": (
            "SOFAR V1.22 sheet 3 row 571; V1.41/V1.43 section 5.7; manual V13.2 "
            "section 7.4.3 item 12"),
        "firmware_applicability": (
            "Research FC03 read returned 0 on both devices, but config-battery "
            "capability mask declares 0x106B unsupported; write applicability "
            "and behavior when enable is 0 are unverified"),
        "mask_name": "config_battery_mask", "mask_address": 0x1040,
        "evidence_key": "pcc_input_limit_power",
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only: capability mask declares 0x106B unsupported despite a "
            "successful bounded research read returning 0; write availability "
            "and firmware applicability are unverified. No control is exposed."),
    },
    {
        "key": "pcc_power_bias_w",
        "label": "PCC Power Bias (calibration)",
        "register": "0x1069/1", "address": 0x1069, "width": 1,
        "data_type": "I16", "scale": 1, "unit": "W",
        "documented_range": {"min": -300, "max": 300},
        "documented_meaning": (
            "V1.22 PCCPowerDeviation: PCC acquisition total-power deviation "
            "calibration, -300..300 W (manual item 13 example: -100 W bias to "
            "make a 100 W export read as 0 W). This is a calibration value, "
            "not an operating mode or export-limit bypass."),
        "evidence_source": (
            "SOFAR V1.22 sheet 3 row 569; manual V13.2 section 7.4.3 item 13; "
            "absent from V1.41/V1.43 section 5 interface tables"),
        "firmware_applicability": (
            "Bounded research FC03 read returned 0 on both devices, but config-"
            "battery capability mask declares 0x1069 unsupported and V1.41/"
            "V1.43 do not document it; V120005/01.36 write applicability "
            "unverified"),
        "mask_name": "config_battery_mask", "mask_address": 0x1040,
        "evidence_key": "pcc_power_deviation",
        "access": ("RW in V1.22 only; absent from V1.41/V1.43; strictly read-only "
                   "in this viewer (no physical write)"),
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only: kept non-editable until PCC measurement and regulation "
            "effects are established. Do not use calibration to falsify PCC "
            "measurements or bypass export restrictions; mask declares 0x1069 "
            "unsupported."),
    },
    {
        "key": "timed_control_enable",
        "label": "Timed charge/discharge enable",
        "register": "0x1112/1", "address": 0x1112, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "bitmask",
        "documented_range": {"min": 0, "max": 3},
        "documented_meaning": (
            "Timing_On_Off_Control bitmask: 0 disabled, bit0 charge enable (1), "
            "bit1 discharge enable (2), both (3). Manual V13.2 section 7.3.3 "
            "documents Timed mode with up to four daily charge/discharge rules; "
            "the enable bit alone does not define the active schedule."),
        "evidence_source": (
            "SOFAR G3 V1.22 sheet 3 row 622; 2021-10-14 PDF row 1112; "
            "manual V13.2 section 7.3.3"),
        "firmware_applicability": (
            "Read-verified raw [0] disabled on both ARI V120005/01.36 and Labor "
            "V112351/01.08; selector 0x1111 and rule blocks 0x1113-0x112F were "
            "intentionally not acquired; write/selector semantics unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "timed_control_enable",
        "access": ("RW documented in manufacturer protocol; FC03 read-only "
                   "research evidence in this viewer; no write enabled"),
        "proposal_editable": False, "proposal_kind": "readonly",
        "restriction": (
            "Read-only status: enable bitmask only. The schedule selector "
            "0x1111 and TOU/timed rule blocks 0x1113-0x112F are unacquired and "
            "Mode 1 Time-of-use / Mode 2 Timed remain withheld from control. "
            "No control is exposed; V120005/01.36 marker applicability and "
            "selector/write-trigger semantics remain unverified."),
    },
    {
        "key": "peak_shaving_max_import_power_w",
        "label": "Peak Shaving max grid import power",
        "register": "0x1130/2", "address": 0x1130, "width": 2,
        "data_type": "U32", "scale": 1, "unit": "W",
        "documented_range": {"min": 100, "max": 65535},
        "documented_meaning": (
            "V1.41/V1.43: Max grid import power, U32 [100,65535] W. 2021 PDF "
            "names 0x1130 Peak_Shaving_Discharge_Threshold but describes the "
            "upper limit of power allowed to buy from the grid; name/direction "
            "conflict preserved."),
        "evidence_source": (
            "SOFAR V1.41/V1.43 section 5.10; 2021-10-14 PDF rows 1130-1131; "
            "manual V13.2 section 7.3.5"),
        "firmware_applicability": (
            "Remote1 mask supports 0x1130/2 on both devices; no persisted "
            "physical readback acquired (not in current gateway allowlist); "
            "V120005/01.36 writing/applicability unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "peak_shaving_max_import_power",
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only/unavailable actual readback: no persisted 0x1130/2 "
            "physical acquisition exists; 2021 name/direction conflict and "
            "V120005/01.36 applicability unverified. No control is exposed."),
    },
    {
        "key": "peak_shaving_max_export_power_w",
        "label": "Peak Shaving max grid export power",
        "register": "0x1132/2", "address": 0x1132, "width": 2,
        "data_type": "U32", "scale": 1, "unit": "W",
        "documented_range": {"min": 100, "max": 65535},
        "documented_meaning": (
            "V1.41/V1.43: Max grid export power, U32 [100,65535] W. 2021 PDF "
            "names 0x1132 Peak_Shaving_Charge_Threshold but describes the upper "
            "limit of power allowed to sell to the grid; name/direction "
            "conflict preserved."),
        "evidence_source": (
            "SOFAR V1.41/V1.43 section 5.10; 2021-10-14 PDF rows 1132-1133; "
            "manual V13.2 section 7.3.5"),
        "firmware_applicability": (
            "Remote1 mask supports 0x1132/2 on both devices; no persisted "
            "physical readback acquired; V120005/01.36 writing/applicability "
            "unverified"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "peak_shaving_max_export_power",
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only/unavailable actual readback: no persisted 0x1132/2 "
            "physical acquisition exists; 2021 name/direction conflict and "
            "V120005/01.36 applicability unverified. No control is exposed."),
    },
    {
        "key": "peak_shaving_grid_charge_enable",
        "label": "Peak Shaving grid charge control enable",
        "register": "0x1134/1", "address": 0x1134, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "mode",
        "documented_range": {"min": 0, "max": 1},
        "documented_meaning": (
            "V1.41/V1.43: 0 Disabled, 1 Enabled; permits grid charging in Peak "
            "Shaving. Not present in 2021 PDF; exact priority/interaction with "
            "self-use feed-in rules unverified."),
        "evidence_source": (
            "SOFAR V1.41/V1.43 section 5.10; absent in 2021-10-14 PDF"),
        "firmware_applicability": (
            "Remote1 capability mask declares 0x1134 unsupported on both "
            "physical devices; never requested; no actual readback"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "peak_shaving_grid_charge_enable",
        "proposal_editable": False, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Disabled"},
                    {"value": 1, "label": "1 · Enabled"}],
        "restriction": (
            "Read-only: capability mask declares 0x1134 unsupported on both "
            "devices and no actual readback exists; grid-charge behavior and "
            "firmware applicability unverified. No control is exposed."),
    },
    {
        "key": "peak_shaving_backup_soc_limit_pct",
        "label": "Peak Shaving backup SOC limit",
        "register": "0x1135/1", "address": 0x1135, "width": 1,
        "data_type": "U16", "scale": 1, "unit": "%",
        "documented_range": {"min": 20, "max": 100},
        "documented_meaning": (
            "V1.41/V1.43: Backup SOC limit [20,100] % for Peak Shaving. Not "
            "present in 2021 PDF; exact reserve behavior unverified."),
        "evidence_source": (
            "SOFAR V1.41/V1.43 section 5.10; absent in 2021-10-14 PDF"),
        "firmware_applicability": (
            "Remote1 capability mask declares 0x1135 unsupported on both "
            "physical devices; never requested; no actual readback"),
        "mask_name": "remote1_mask", "mask_address": 0x1100,
        "evidence_key": "peak_shaving_backup_soc_limit",
        "proposal_editable": False, "proposal_kind": "integer",
        "restriction": (
            "Read-only: capability mask declares 0x1135 unsupported on both "
            "devices and no actual readback exists; firmware applicability "
            "unverified. No control is exposed."),
    },
    {
        "key": "self_use_deadband_w",
        "label": "Self-use power-difference deadband",
        "register": "not documented", "address": None, "width": None,
        "data_type": "firmware behavior", "scale": 1, "unit": "W",
        "documented_range": {"min": None, "max": 100},
        "documented_meaning": (
            "Manual V13.2 section 7.3.1: if PV generation equals load "
            "consumption (delta P < 100 W), self-use mode will not charge or "
            "discharge the battery. This is a firmware control deadband, not an "
            "export-control deadband; no Modbus register for configuring it was "
            "found in 2021/V1.22/V1.41/V1.43."),
        "evidence_source": "Manual V13.2 section 7.3.1; no register definition found",
        "firmware_applicability": (
            "Manual behavior for HYD 5-20KTL-3PH; V120005/01.36 actual "
            "threshold/filtering not independently verified externally"),
        "mask_name": None, "mask_address": None,
        "evidence_key": None,
        "word_order": None,
        "access": "no documented Modbus register; firmware behavior only (not readable or configurable)",
        "proposal_editable": False, "proposal_kind": "readonly",
        "restriction": (
            "Read-only informational: no documented Modbus register, no "
            "persisted readback and no external configurability. Not exposed as "
            "a control."),
    },
)
AC_REGULATION_BY_KEY = {item["key"]: item for item in AC_REGULATION_SETTINGS}
AC_PROPOSAL_BY_KEY = {item["key"]: item for item in AC_REGULATION_SETTINGS
                      if item["proposal_editable"]}
AC_PROPOSAL_KEYS = tuple(AC_PROPOSAL_BY_KEY)
LIVE_NORMALIZED_NAMES = (
    "pcc_active_power_total_w", "pcc_l1_active_power_w",
    "pcc_l2_active_power_w", "pcc_l3_active_power_w",
    "inverter_active_power_total_w", "l1_active_power_w",
    "l2_active_power_w", "l3_active_power_w",
    "battery_voltage_v", "battery_current_a", "battery_power_w",
    "battery_soc_pct", "battery_temperature_c",
    "pv_power_w", "pv1_power_w", "pv2_power_w",
    "dc_bus_voltage_v", "inverter_operating_state", "energy_management_mode",
    "load_power_w", "load_active_power_total_w",
    "load_l1_active_power_w", "load_l2_active_power_w",
    "load_l3_active_power_w", "external_generation_power_w",
    "inverter_reactive_power_total_var",
    "l1_reactive_power_var", "l2_reactive_power_var",
    "l3_reactive_power_var",
    "pcc_reactive_power_total_var",
    "pcc_l1_reactive_power_var", "pcc_l2_reactive_power_var",
    "pcc_l3_reactive_power_var",
)
LIVE_METRIC_NAMES = (
    "pcc_l1_active_power_w", "pcc_l2_active_power_w",
    "pcc_l3_active_power_w", "pcc_total_w",
    "pcc_positive_phase_power_w", "pcc_negative_phase_power_w",
    "pcc_opposing_power_w", "pcc_phase_spread_w", "phase_cancellation",
    "phase_cancellation_status", "simultaneous_import_export",
    "inverter_l1_active_power_w", "inverter_l2_active_power_w",
    "inverter_l3_active_power_w", "inverter_active_power_total_w",
    "battery_power_w", "battery_charge_power_w", "battery_discharge_power_w",
    "pv_power_w", "dc_bus_voltage_v", "battery_soc_pct",
    "battery_temperature_c", "inverter_operating_state",
    "energy_management_mode", "load_power_w",
    "load_active_power_total_w", "load_l1_active_power_w",
    "load_l2_active_power_w", "load_l3_active_power_w",
)

CATEGORY_LABELS = {
    "confirmed_electrical_restriction": "Confirmed electrical restriction",
    "missing_firmware_documentation": "Missing firmware/protocol documentation",
    "missing_diagnostic_documentation": "Missing diagnostic documentation",
    "missing_implementation": "Missing implementation",
    "missing_operator_authorization": "Missing operator authorization",
    "unverified_battery_permission": "Unverified battery permission",
    "unverified_command_semantics": "Unverified command semantics",
    "measurement_not_control_usable": "Measurement not control-usable",
    "missing_independent_validation": "Missing independent validation",
}

