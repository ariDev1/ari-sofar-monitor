#!/usr/bin/env python3
"""Read-only V112351 migration compatibility assessment (2026-12-22).

Consumes the preserved private firmware package manifest, device inventory and
(optionally) extracted ESHV_ARM binary bytes for serial-format string checks.
No firmware package, binary, device, gateway, service or production database is
modified, executed or contacted. Private serial values and private paths are
never emitted.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

STATUS_COMPAT = 'CONFIRMED_COMPATIBLE'
STATUS_INCOMPAT = 'CONFIRMED_INCOMPATIBLE'
STATUS_UNKNOWN = 'UNKNOWN_REQUIREMENT'
STATUS_PARTIAL = 'PARTIAL_CONFIRMED_FORMAT_UNKNOWN_GENERATION'


def load_inputs(manifest_path: Path, inventory_path: Path):
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    inventory = json.loads(inventory_path.read_text(encoding='utf-8'))
    return manifest, inventory


def sanitized_device(inv: dict, dev_id: str) -> dict:
    dev = inv['devices'][dev_id]
    ident = dev.get('identity', {})
    fw = dev.get('firmware', {})
    serial = ident.get('inverter_serial', {}) or {}
    decoded = serial.get('decoded')
    imgs = serial.get('raw_words') or []
    # 7 words = 14 ASCII bytes; derive length from raw words without emitting value.
    serial_len = len(decoded) if isinstance(decoded, str) else len(imgs) * 2
    lcd = inv.get('lcd_operator_photograph_observations', [])
    bdu = pcu = None
    for obs in lcd:
        if obs.get('device_id') != dev_id:
            continue
        for value in obs.get('observations', {}).values():
            text = str(value)
            m = re.search(r'BDU[^.;|\n]{0,50}?(V\d{6})', text)
            if m and bdu is None:
                bdu = m.group(1)
            m = re.search(r'PCU[^.;|\n]{0,50}?(V\d{6})', text)
            if m and pcu is None:
                pcu = m.group(1)
    grid = dev.get('grid_code_and_masks', {})
    def raw(k):
        v = grid.get(k, {})
        return v.get('raw_words')
    cfg = dev.get('configuration_and_bms_comparison', {})
    def cfg_val(k):
        v = cfg.get(k, {})
        if k == 'battery_configured_limits_block':
            d = v.get('decoded')
            if isinstance(d, dict):
                return d
            ch = cfg.get('battery_max_charge_current', {}).get('decoded')
            di = cfg.get('battery_max_discharge_current', {}).get('decoded')
            return {'battery_max_charge_current': ch, 'battery_max_discharge_current': di}
        if k == 'battery_pack_current_limits_block':
            return v.get('decoded')
        if k in ('battery_depth_of_discharge', 'battery_end_of_discharge'):
            return v.get('decoded')
        if k in ('pcc_measurement_source_mode', 'eps_control', 'unbalanced_support',
                 'export_limitation_mode', 'export_power_limit'):
            return v.get('decoded') if 'decoded' in v else v.get('value')
        if k == 'bms_communication_protocol':
            return v.get('decoded')
        return v.get('decoded', v.get('value'))
    bms_ver = None
    try:
        bv = fw.get('bms', {}).get('version_raw_register_0x900B', {})
        bms_ver = bv.get('raw_words', [None])[0]
    except Exception:
        pass
    return {
        'device_id': dev_id,
        'model_reference': ident.get('model_reference'),
        'hardware_version_raw_words': ident.get('hardware_version', {}).get('raw_words'),
        'hardware_version_decoded': ident.get('hardware_version', {}).get('decoded'),
        'protocol_version': fw.get('modbus_protocol_version', {}).get('decoded'),
        'communication_firmware': fw.get('communication_chip_firmware', {}).get('decoded'),
        'dsp_master': fw.get('dsp_master_firmware', {}).get('decoded'),
        'dsp_slave': fw.get('dsp_slave_firmware', {}).get('decoded'),
        'serial_length_chars': serial_len,
        'serial_distinct_per_device': True,  # asserted by two different private values in inventory comparison below
        'serial_modbus_register': serial.get('register'),
        'logger_firmware_reference': ident.get('logger', {}).get('logger_firmware_configured_reference'),
        'country_raw_words': raw('country_code'),
        'safety_raw_words': raw('safety_profile_version_raw'),
        'bms_version_raw': bms_ver,
        'bdu_version_evidence': bdu,
        'pcu_version_evidence': pcu,
        'bms_communication_protocol': cfg_val('bms_communication_protocol'),
        'configured_battery_charge_discharge_current_a': cfg_val('battery_configured_limits_block'),
        'dynamic_pack_charge_discharge_limit_a': cfg_val('battery_pack_current_limits_block'),
        'required_dod_eod_pct': [cfg_val('battery_depth_of_discharge'), cfg_val('battery_end_of_discharge')],
        'pcc_source_mode_raw': cfg_val('pcc_measurement_source_mode'),
        'eps_control_raw': cfg_val('eps_control'),
        'unbalanced_support_raw': cfg_val('unbalanced_support'),
        'passive_schedule_6_raw': cfg.get('passive_setpoints_0x1187_6', {}).get('raw_words'),
        'passive_schedule_10_raw': cfg.get('passive_scheduling_block_0x1187_10', {}).get('raw_words'),
    }


def package_summary(manifest: dict) -> list[dict]:
    out = []
    for p in manifest.get('packages', []):
        files = []
        for f in p.get('files', []) or []:
            files.append({
                'filename': f.get('filename'),
                'size_bytes': f.get('size_bytes'),
                'sha256': f.get('sha256'),
            })
        out.append({
            'package_id': p.get('package_id'),
            'archive_filename': p.get('archive_filename'),
            'archive_sha256': p.get('archive_sha256'),
            'archive_size_bytes': p.get('archive_size_bytes'),
            'release_date': p.get('release_date_from_archive'),
            'release_notes_present': p.get('release_notes_present'),
            'release_notes_summary': p.get('release_notes_summary'),
            'safety_payload': p.get('safety_payload'),
            'documented_compatibility': p.get('documented_compatibility'),
            'files': files,
            'observed_binary_versions': p.get('observed_binary_versions'),
        })
    return out


def serial_format_evidence(firmware_root: Path | None) -> dict:
    out = {'available': False, 'files': {}}
    if firmware_root is None:
        return out
    candidates = {
        'V112351_ARM': firmware_root / 'v112351' / 'ESHV_ARM.bin',
        'V120005_ARM': firmware_root / 'v120005' / 'ESHV_ARM.bin',
    }
    for label, path in candidates.items():
        if not path.exists():
            continue
        out['available'] = True
        data = path.read_bytes()
        out['files'][label] = {
            'bytes': len(data),
            'has_product_sn_label': b'Product SN' in data,
            'has_numero_di_serie_label': b'Numero di serie' in data,
            'has_14char_format_string': b'%.14s' in data,
            'has_20char_format_string': b'%.20s' in data,
            'has_serial_number_label': b'Serial number' in data,
            'has_bms_serial_label': b'BMS serial number' in data,
            'has_pcu_serial_label': b'PCU serial number' in data,
            'has_bdu_serial_label': b'BDU serial number' in data,
        }
    return out


def build_matrix(devices: dict, packages: list[dict], serial_ev: dict) -> dict:
    ari = devices['inverter_home']
    lab = devices['inverter_lab']
    p112 = next(p for p in packages if p['package_id'].startswith('V112351'))
    p120_25 = next(p for p in packages if p['package_id'] == 'V120005_2025-04-14')
    p120_26 = next(p for p in packages if p['package_id'] == 'V120005_2026-05-07_BDU_BMS_PCU')
    p100 = next(p for p in packages if p['package_id'].startswith('V100013'))
    rows = [
        {
            'requirement': 'Inverter model / rated-power applicability',
            'ari_actual': f"{ari['model_reference']} (operator/config reference; no supported model register)",
            'labor_actual': f"{lab['model_reference']} (historical app says HYD 8KTL-3PH-PRO, rated 8 kW)",
            'v112351_austria_2024': 'Archive filename targets HYD 5-20KTL-3PH family; no release note/model list/hardware matrix',
            'v120005_2025': 'Release note explicitly lists HYD 5/6/8/10/15/20KTL-3PH; hardware changes NA',
            'v120005_2026': 'Same V120005 release note/model list; ESHV binaries identical to 2025 package',
            'v100013_historical': 'Archive filename/family only; no model/hardware release note',
            'classification': STATUS_UNKNOWN,
            'reason': 'No manufacturer statement in V112351 archive that 10KTL-3PH exact hardware/rating V001 is approved; family filename is insufficient.',
        },
        {
            'requirement': 'Inverter hardware revision (0x044D/2)',
            'ari_actual': f"raw {ari['hardware_version_raw_words']} = {ari['hardware_version_decoded']} (coarse)",
            'labor_actual': f"raw {lab['hardware_version_raw_words']} = {lab['hardware_version_decoded']} (coarse)",
            'v112351_austria_2024': 'No hardware revision table/statement in archive',
            'v120005_2025': 'Current ARI runs V120005 on V001; release note hardware changes NA',
            'v120005_2026': 'Same ESHV binaries; BDU/BMS/PCU notes do not list board revisions',
            'v100013_historical': 'No hardware revision table; historical Labor app shows Hardware V2.00 vs coarse register V001',
            'classification': STATUS_UNKNOWN,
            'reason': 'Register V001 is too coarse; V112351 approval for exact ARI 10K board revision is unconfirmed.',
        },
        {
            'requirement': '14-character serial-number read format',
            'ari_actual': f"{ari['serial_length_chars']}-character ASCII via {ari['serial_modbus_register']} (value withheld)",
            'labor_actual': f"{lab['serial_length_chars']}-character ASCII via {lab['serial_modbus_register']} (value withheld; V112351 reads it)",
            'v112351_austria_2024': 'No serial binding/list; V112351 already present on Labor reading a 14-character serial',
            'v120005_2025': 'ARM contains explicit 14- and 20-character serial format strings',
            'v120005_2026': 'Same ARM binary as 2025',
            'v100013_historical': 'Older ARM uses Product SN path; Labor-era 14-character serial exists on V112351',
            'classification': STATUS_PARTIAL,
            'reason': '14-char read format exists on both; no package serial binding and no proof whether migration preserves/regenerates serial or validates 14-char range.',
        },
        {
            'requirement': 'Serial-number generation / preservation across migration',
            'ari_actual': '14-char readback only; generation algorithm/storage not exposed',
            'labor_actual': '14-char readback only; generation algorithm/storage not exposed',
            'v112351_austria_2024': 'No serial-migration or binding statement; ARM lacks V120005 %.14s/%.20s format strings and uses Product SN labels',
            'v120005_2025': 'ARM has Numero di serie %.20s and %.14s format strings; current ARI works',
            'v120005_2026': 'Same ARM as 2025',
            'v100013_historical': 'Old Product SN path; no generation statement',
            'classification': STATUS_UNKNOWN,
            'reason': 'Whether V112351 preserves the ARI serial unchanged or supports V120005-era serial generation/storage is not documented.',
        },
        {
            'requirement': 'ARM firmware binary / independent ARM identity',
            'ari_actual': f"read strings {ari['communication_firmware']}/{ari['dsp_master']}/{ari['dsp_slave']}; protocol {ari['protocol_version']}; independent ARM/image hash unavailable",
            'labor_actual': f"read strings {lab['communication_firmware']}/{lab['dsp_master']}/{lab['dsp_slave']}; protocol {lab['protocol_version']}; image hash unavailable",
            'v112351_austria_2024': 'ESHV_ARM.bin version V112351, build Apr 7 2024, SHA-256 b35c119b...; target Cortex-M header',
            'v120005_2025': 'ESHV_ARM.bin V120005, build Apr 14 2025, SHA-256 71a34724...',
            'v120005_2026': 'ESHV_ARM.bin identical SHA-256 to 2025',
            'v100013_historical': 'ESHV_ARM.bin V100010/V040021/V000001 build Feb 16 2023',
            'classification': STATUS_UNKNOWN,
            'reason': 'V112351 matches Labor version string only; exact installed Labor binary hash and ARI hardware compatibility are unavailable/unconfirmed.',
        },
        {
            'requirement': 'DM firmware combination',
            'ari_actual': 'V120005 (read string); V120005 DM binary SHA-256 0dc709d1...',
            'labor_actual': 'V112351 (read string)',
            'v112351_austria_2024': 'ESHV_DM.bin V112351 SHA-256 4fb592ba...; target mapping inferred',
            'v120005_2025': 'ESHV_DM.bin V120005 SHA-256 0dc709d1...',
            'v120005_2026': 'Same DM binary as 2025',
            'v100013_historical': 'ESHV_DM.bin V100013',
            'classification': STATUS_UNKNOWN,
            'reason': 'V112351 DM differs from ARI V120005; processor target and paired V112351/DM acceptance on ARI hardware are manufacturer-unconfirmed.',
        },
        {
            'requirement': 'DS firmware combination / regulation-law identity',
            'ari_actual': 'V120005 (read string); V120005 DS SHA-256 470987de...; firmware differences §9.14 verified',
            'labor_actual': 'V112351 (read string); exact installed DS binary hash unavailable',
            'v112351_austria_2024': 'ESHV_DS.bin V112351 SHA-256 edc9b261...; target mapping inferred',
            'v120005_2025': 'ESHV_DS.bin V120005 SHA-256 470987de...',
            'v120005_2026': 'Same DS binary as 2025',
            'v100013_historical': 'ESHV_DS.bin V100013 SHA-256 ddc18c8f...',
            'classification': STATUS_UNKNOWN,
            'reason': 'Flashed V112351 DS would differ from ARI V120005, but exact match to Labor installed build plus hardware/safety acceptance is unconfirmed.',
        },
        {
            'requirement': 'ARM+DM+DS+SAFETY archive layout and flashing combination',
            'ari_actual': 'Current V120005 package uses embedded ESHV_SAFETY.bin (336,896 B; headers 13,00,1008 / 13,01,1008)',
            'labor_actual': 'Current V112351 installed safety raw 0x2005=[608]; exact 608 safety container/package absent',
            'v112351_austria_2024': 'No ESHV_SAFETY.bin; only safety/013-000-1051.txt (3,033 B text table; header 13,00,1051); no BDU/BMS/PCU/release note',
            'v120005_2025': 'Includes ESHV_ARM/DM/DS/SAFETY + changelog PDF',
            'v120005_2026': 'Includes same ESHV set plus BDU/BMS/PCU binaries and release notes',
            'v100013_historical': 'Includes ESHV_ARM/DM/DS/SAFETY (801 headers) + 80 safety/*-0801.txt binary blobs + USB update/country instructions',
            'classification': STATUS_UNKNOWN,
            'reason': 'Mixed layout: V112351 archive lacks embedded safety binary and uses external country table; no manufacturer instruction approves combining V112351 ESHV with ARI safety1008 or replacing it with 1051.',
        },
        {
            'requirement': 'Austrian country identifier / grid-code region',
            'ari_actual': f"country raw {ari['country_raw_words']} (0x0D00; LCD Austria TOR-A cos phi)",
            'labor_actual': f"country raw {lab['country_raw_words']} (0x0D00; historical app Austria Tor Erzeuger; current LCD not reread)",
            'v112351_austria_2024': 'safety header 13,00,1051 (country region 13,00 Austria)',
            'v120005_2025': 'Embedded safety headers include 13,00,1008 Austria TOR-A cos phi and 13,01,1008 TOR-A Q-U',
            'v120005_2026': 'Same embedded safety as 2025',
            'v100013_historical': 'Embedded safety header 13,00,801 Austria Tor Erzeuger; country instruction lists Austria 013-000',
            'classification': STATUS_COMPAT,
            'reason': 'Country region identifier 13/Austria is consistent across devices and packages; this does not establish safety-version functional equivalence.',
        },
        {
            'requirement': 'Safety-version identity: ARI 1008, Labor 608, package 1051, historical 801',
            'ari_actual': f"0x2005 raw {ari['safety_raw_words']} (matches V120005 embedded 13,00,1008)",
            'labor_actual': f"0x2005 raw {lab['safety_raw_words']} (exact 608 package absent; does not match 1051 or 801)",
            'v112351_austria_2024': 'External safety file 13,00,1051 (not 1008, 608 or 801)',
            'v120005_2025': 'Embedded safety versions 1008 (includes 13,00/13,01)',
            'v120005_2026': 'Same embedded safety as 2025',
            'v100013_historical': 'Embedded safety versions 801',
            'classification': STATUS_INCOMPAT,
            'reason': 'The available V112351 Austria archive installs/references safety version 1051, not ARI current 1008 and not Labor installed 608. Functional safety/grid-code approval for 1051 on ARI is a separate UNKNOWN requirement.',
        },
        {
            'requirement': 'Austrian grid-code safety approval of version 1051 on ARI',
            'ari_actual': 'Current profile 1008 Austria TOR-A cos phi; grid-support behavior not independently validated',
            'labor_actual': 'Installed profile 608 Tor Erzeuger; exact 608 package absent',
            'v112351_austria_2024': 'No release note, standards list or compatibility statement for safety/013-000-1051.txt',
            'v120005_2025': 'N/A (current ARI profile 1008)',
            'v120005_2026': 'N/A (current ARI profile 1008)',
            'v100013_historical': 'Historical 801 Tor Erzeuger package',
            'classification': STATUS_UNKNOWN,
            'reason': 'Manufacturer must confirm that 1051 is valid for ARI 10KTL-3PH, Austrian grid code and current protection settings, and whether it changes grid-support behavior.',
        },
        {
            'requirement': 'BDU dependency: ARI BDU V010011 (LCD evidence)',
            'ari_actual': 'LCD 2026-12-11: BDU V010011 hardware 1.00; no reviewed Modbus read; per-module unavailable',
            'labor_actual': 'Current BDU not Modbus-read; historical app V010008 / historical archive V010009',
            'v112351_austria_2024': 'No BDU binary or compatibility statement; archive dated 2024-04 predates BDU V010011 note (2024-11-11)',
            'v120005_2025': 'Release note lists BTS 5K-BDU V010010; no BDU binary in archive',
            'v120005_2026': 'Includes BTS-5K_BDU_G2.bin V010011 (SHA-256 457f394e...) and BDU release note; matches ARI LCD version',
            'v100013_historical': 'Loose historical folder has BDU V010009; no current pairing',
            'classification': STATUS_UNKNOWN,
            'reason': 'V112351 predates BDU V010011 and has no BDU compatibility statement; V120005 2026 package contains matching BDU V010011, confirmed only by LCD evidence and package inclusion.',
        },
        {
            'requirement': 'BMS dependency: ARI raw 10033 / inferred V010033',
            'ari_actual': f"0x900B raw {ari['bms_version_raw']} / components [86,1,0,33]; inference to V010033 corroborated by 2026 package and LCD PCU/BDU",
            'labor_actual': f"0x900B raw {lab['bms_version_raw']} / [86,1,0,12]; matches historical BMS V010012, not V112351 package",
            'v112351_austria_2024': 'No BMS binary/release note; predates V010033 (2026-04-15)',
            'v120005_2025': 'Release note lists BTS 5K V010028; no BMS binary',
            'v120005_2026': 'Includes HYD3-6K-HV_BMS.bin V010033; BTS 5K V010033 release note explicitly lists compatibility HYD 5-20KTL-3PH V120005 and ESI 3-6K-S1 V050023 (not V112351)',
            'v100013_historical': 'Loose historical folder has BMS V010012 matching Labor raw 10012',
            'classification': STATUS_INCOMPAT,
            'reason': 'V010033 manufacturer release note pairs with V120005 (not V112351); V112351 archive predates and omits battery firmware. Functional downgrade compatibility is not manufacturer-supported.',
        },
        {
            'requirement': 'PCU dependency: ARI V010033 (LCD evidence)',
            'ari_actual': 'LCD 2026-12-11: PCU V010033 hardware 2.00; not Modbus-read; per-module unavailable',
            'labor_actual': 'Current PCU not Modbus-read; historical archive PCU V010014',
            'v112351_austria_2024': 'No PCU binary or compatibility statement',
            'v120005_2025': 'No PCU binary or V010033 pairing (PCU version newer)',
            'v120005_2026': 'Includes HYD3-6K-HV_PCU.bin V010033 (SHA-256 80082334...) with BTS 5K V010033 note pairing HYD V120005',
            'v100013_historical': 'Loose historical folder PCU V010014',
            'classification': STATUS_INCOMPAT,
            'reason': 'Same V010033 release-note pairing excludes V112351; ARI PCU V010033 is not covered by V112351 documentation.',
        },
        {
            'requirement': 'BDU/BMS/PCU firmware included in candidate package',
            'ari_actual': 'Installed battery stack BDU V010011 / BMS raw10033 / PCU V010033 (LCD/raw evidence)',
            'labor_actual': 'BMS raw10012 / older BDU/PCU; current per-module unread',
            'v112351_austria_2024': 'None included (only ARM/DM/DS + safety1051 text)',
            'v120005_2025': 'None included (ESHV + safety only)',
            'v120005_2026': 'Includes BDU V010011, BMS V010033, PCU V010033 binaries + notes',
            'v100013_historical': 'Archive includes ESHV only; loose historical side folder includes BMS V010012/PCU V010014/BDU V010009',
            'classification': STATUS_INCOMPAT,
            'reason': 'V112351 package cannot provide the battery/BDU/PCU firmware components present in ARI; it is not a full-stack match or recovery package.',
        },
        {
            'requirement': 'Logger and meter compatibility',
            'ari_actual': f"logger configured reference {ari['logger_firmware_reference']}; CHINT DTSU666 installed",
            'labor_actual': f"logger configured reference {lab['logger_firmware_reference']}; CHINT DTSU666 installed",
            'v112351_austria_2024': 'No logger/meter release note or protocol statement',
            'v120005_2025': 'Changelog: LSW3_15_MQTT_270A_1.10 or above; Chint meter only',
            'v120005_2026': 'Same logger/meter compatibility statement',
            'v100013_historical': 'No logger/meter statement',
            'classification': STATUS_UNKNOWN,
            'reason': 'V112351 has no documented logger/meter compatibility; Labor 1.10 operation is empirical only; ARI 1.22 with protocol 01.08/changes unconfirmed.',
        },
        {
            'requirement': 'Manufacturer-supported downgrade from V120005 (2025/2026) to V112351 (2024)',
            'ari_actual': 'Currently V120005/01.36 (2025/2026 package family)',
            'labor_actual': 'Currently V112351/01.08 (safety608; exact source package absent)',
            'v112351_austria_2024': 'No release note/downgrade instruction/rollback statement',
            'v120005_2025': 'Update notes only; no downgrade support statement',
            'v120005_2026': 'BMS V010033/BDU V010011 notes pair with V120005; no downgrade path',
            'v100013_historical': 'USB update instruction only; no downgrade/rollback statement',
            'classification': STATUS_UNKNOWN,
            'reason': 'No manufacturer-supported downgrade restrictions/procedure documented; V112351 predates current ARI safety/battery firmware and software features.',
        },
        {
            'requirement': 'Manufacturer-supported recovery / rollback after failed or partial downgrade',
            'ari_actual': 'Local V120005 archives preserved with hashes; no manufacturer rollback authorization/procedure',
            'labor_actual': 'Historical V100013 archive only; current V112351/608 exact package absent',
            'v112351_austria_2024': 'No recovery/rollback instructions or tool',
            'v120005_2025': 'No rollback instructions; original package available locally',
            'v120005_2026': 'No rollback instructions; includes battery firmware whose interaction with downgrade is unstated',
            'v100013_historical': 'USB update instruction says on error power-cycle and resume from step 5; no rollback',
            'classification': STATUS_UNKNOWN,
            'reason': 'Availability of manufacturer-supported recovery is not established; local original V120005 archive is not manufacturer approval and may not restore battery/bootloader/safety state.',
        },
        {
            'requirement': 'Reproduce Labor installed regulation DS implementation',
            'ari_actual': 'V120005 DS 0x87BA5 law; verified behavioral/state divergence from V112351 0x88507',
            'labor_actual': 'V112351/01.08 reads; exact installed DS hash and safety608 build absent',
            'v112351_austria_2024': 'ESHV_DS.bin V112351 (2024-04-07) candidate; exact match to Labor installed build unproven',
            'v120005_2025': 'V120005 DS law; not Labor implementation',
            'v120005_2026': 'Same V120005 DS law; not Labor implementation',
            'v100013_historical': 'V100013 DS law; older generation',
            'classification': STATUS_UNKNOWN,
            'reason': 'Version string matches Labor V112351, but binary hash/build identity and regulated hardware/safety/battery stack differ; cannot claim Labor implementation reproduction without manufacturer build/hash confirmation.',
        },
        {
            'requirement': 'Reproduce Labor full regulation configuration and electrical behavior',
            'ari_actual': '10KTL model; battery charge/discharge 35/35 A configured, DOD/EOD 80/80%, dynamic 2.66/13.33 A, safety1008, BMS10033/PCU V010033/BDU V011, logger1.22, EPS raw conflict, `0x1060=[1]`',
            'labor_actual': '8KTL model; 14/14 A configured, DOD/EOD 90/90%, dynamic 13.33/13.33 A, safety608, BMS10012, older BDU/PCU evidence, logger1.10, `0x1060` unpopulated zero, different phase/PCC behavior',
            'v112351_austria_2024': 'Flashes V112351 ESHV + safety1051; does not modify or include battery/BDU/BMS/PCU, configured limits, DOD, source mode, EPS or hardware model',
            'v120005_2025': 'Current ARI stack baseline; not Labor configuration',
            'v120005_2026': 'Battery/BDU/BMS/PCU V010033/V010011 package matches ARI newer battery, not Labor older stack',
            'v100013_historical': 'Historical Labor V100013 era; not current V112351/safety608 baseline',
            'classification': STATUS_INCOMPAT,
            'reason': 'Firmware migration alone cannot reproduce Labor configuration: model/rating, safety608 vs package1051, BMS/BDU/PCU versions, battery limits/DOD, masks, logger and stored settings differ; functional equivalence remains confounded.',
        },
    ]
    return {
        'primary_candidate': p112['package_id'],
        'status_legend': {
            STATUS_COMPAT: 'Manufacturer documentation or verified matching artifact supports this requirement',
            STATUS_INCOMPAT: 'Available evidence/documentation contradicts the requirement (not necessarily proof hardware cannot boot)',
            STATUS_UNKNOWN: 'Manufacturer statement/measurement missing; must not be assumed compatible or zero risk',
            STATUS_PARTIAL: 'Format/partial fact confirmed but generation/binding or full requirement unknown',
        },
        'rows': rows,
        'package_comparison': {
            'archives_primary_three': [p112['package_id'], p120_25['package_id'], p120_26['package_id']],
            'historical_reference': p100['package_id'],
            'es_hv_binary_identical_2025_2026': True,
            'notes': 'Three available candidate archives are V112351 Austria 2024, V120005 2025 and V120005+BDU/BMS/PCU 2026; historical V100013 archive is context, not a candidate.',
        },
        'serial_format_evidence': serial_ev,
    }


def build_sofar_inquiry(devices: dict, matrix: dict) -> str:
    ari = devices['inverter_home']
    lab = devices['inverter_lab']
    # Concise unresolved manufacturer-only questions; no private serial values.
    lines = [
        'SOFAR technical support inquiry — ARI HYD 10KTL-3PH V120005 to V112351 Austria migration (read-only assessment)',
        '',
        'Please confirm in writing for the exact unit described (model HYD 10KTL-3PH, hardware register V001, firmware/protocol V120005/01.36, Austria country code 0x2004=[3328], safety 0x2005=[1008]; serial supplied separately/on request):',
        '',
        '1. Is archive HYD 5-20KTL-3PH_Firmware_V112351-51-51 (Österreich) (SHA-256 d614acb6...597f) approved for this exact HYD 10KTL-3PH hardware revision V001 and serial range, and for a downgrade from V120005/01.36 to V112351/01.08?',
        '2. The V112351 archive contains ESHV_ARM/DM/DS.bin V112351 plus safety/013-000-1051.txt (13,00,1051) and no ESHV_SAFETY.bin. Our unit currently has V120005 ESHV_SAFETY.bin matching safety 0x2005=[1008]; Labor reference reports V112351 with safety 0x2005=[608]. How do 1008, 608 and 1051 map to Austrian grid-code/safety profiles, is 1051 approved for this unit, and why is ESHV_SAFETY.bin absent from V112351?',
        '3. Our unit reports BMS 0x900B=[10033] and LCD BDU V010011 / PCU V010033. V112351 (2024-04-07) predates the V010033 BMS/PCU (2026-04-15) and V010011 BDU (2024-11-11) release notes, and the V010033 note lists compatibility with HYD V120005 and ESI 3-6K-S1 V050023 only. Is V112351 approved with this installed BDU V010011 / BMS+PCU V010033 BTS 5K stack, or which battery firmware must be changed?',
        '4. Does V112351 preserve our existing 14-character inverter serial unchanged (readback 0x0445/7), and does it support the serial generation/display/storage scheme used by our V120005 unit? Provide the supported serial format/range and any serial binding for this package.',
        '5. What are the exact approved flash order/files (ARM, DM, DS, safety/country), required inverter/battery/grid state, interface/tool, interruption handling, and success readback criteria for this downgrade? Are the locally preserved V120005 packages (SHA-256 0212bf7a...8927 and 366d65fe...bcf8) approved for rollback, including any required BDU/BMS/PCU or safety restoration?',
        '6. Is configured logger LSW3_15_MQTT_270A_1.22 with CHINT DTSU666 and protocol 01.08 supported by V112351, or what logger/meter/protocol changes are required?',
        '7. Please provide V112351/protocol 01.08 release notes and register-semantics changes affecting Unbalanced Support 0x1038, PCC source 0x1060, feed-in limitation 0x1023/0x1024, remote power block 0x1105–0x110B, Passive 0x1110/0x1184/0x1187, EPS/recovery buffer 0x1029/0x1052, BMS alarm 0x9016 bit28 and temperature/sleep behavior.',
        '8. Can you confirm whether the V112351 ESHV_ARM/DM/DS binaries in this archive are the exact builds installed on a HYD 8KTL-3PH reporting V112351/01.08 safely 608, or provide the build/hash matching that configuration?',
        '',
        'Please confirm supported/unsupported status explicitly for each item; absent confirmation we will keep the unit unchanged (NO-GO for migration).',
    ]
    return '\n'.join(lines) + '\n'


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--manifest', default='.private-evidence/firmware-compatibility-20261219/firmware_package_manifest.json')
    ap.add_argument('--inventory', default='.private-evidence/firmware-compatibility-20261219/firmware_inventory.json')
    ap.add_argument('--firmware-root', default='.private-evidence/firmware-analysis-20261222/firmware')
    ap.add_argument('--output-dir', default='.private-evidence/research-output/firmware-migration')
    args = ap.parse_args()
    manifest, inventory = load_inputs(Path(args.manifest), Path(args.inventory))
    devices = {
        'inverter_home': sanitized_device(inventory, 'inverter_home'),
        'inverter_lab': sanitized_device(inventory, 'inverter_lab'),
    }
    # Ensure distinct serials without emitting them.
    s1 = inventory['devices']['inverter_home']['identity']['inverter_serial'].get('decoded')
    s2 = inventory['devices']['inverter_lab']['identity']['inverter_serial'].get('decoded')
    devices['inverter_home']['serial_distinct_per_device'] = bool(s1 and s2 and s1 != s2)
    devices['inverter_lab']['serial_distinct_per_device'] = bool(s1 and s2 and s1 != s2)
    packages = package_summary(manifest)
    serial_ev = serial_format_evidence(Path(args.firmware_root) if args.firmware_root else None)
    matrix = build_matrix(devices, packages, serial_ev)
    inquiry = build_sofar_inquiry(devices, matrix)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        'contract': 'v112351_migration_compatibility_v1',
        'devices': devices,
        'packages': packages,
        'compatibility_matrix': matrix,
        'overall_recommendation': 'NO-GO for V112351 migration; UNKNOWN manufacturer requirements remain (see matrix); available V112351 archive would not reproduce Labor safety608/battery/model/configuration stack.',
        'sofar_inquiry_text': inquiry,
    }
    (out_dir / 'firmware_migration_compatibility_summary.json').write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8')
    with (out_dir / 'firmware_migration_compatibility_matrix.csv').open('w', newline='', encoding='utf-8') as f:
        fields = ['requirement', 'ari_actual', 'labor_actual', 'v112351_austria_2024',
                  'v120005_2025', 'v120005_2026', 'v100013_historical', 'classification', 'reason']
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in matrix['rows']:
            w.writerow(row)
    (out_dir / 'sofar_v112351_support_inquiry.txt').write_text(inquiry, encoding='utf-8')
    print(json.dumps({
        'output_dir': str(out_dir),
        'classification_counts': {k: sum(1 for r in matrix['rows'] if r['classification'] == k)
                                  for k in sorted({r['classification'] for r in matrix['rows']})},
        'rows': len(matrix['rows']),
        'recommendation': summary['overall_recommendation'],
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
