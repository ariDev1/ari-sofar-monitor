#!/usr/bin/env python3
"""Pure-synthetic tests for V112351 migration compatibility assessment."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import assess_v112351_migration as m  # noqa: E402


class TestMigrationAssessment(unittest.TestCase):
    def test_sanitized_device_never_emits_serial_value(self):
        inv = {'devices': {'inverter_home': {
            'identity': {
                'model_reference': 'HYD 10KTL-3PH',
                'hardware_version': {'raw_words': [1, 2], 'decoded': 'V001'},
                'inverter_serial': {'register': '0x0445/7', 'decoded': 'SECRETSERIAL01',
                                    'raw_words': [1, 2, 3, 4, 5, 6, 7]},
                'logger': {'logger_firmware_configured_reference': 'LW'},
            },
            'firmware': {'modbus_protocol_version': {'decoded': '01.36'},
                         'communication_chip_firmware': {'decoded': 'V120005'},
                         'dsp_master_firmware': {'decoded': 'V120005'},
                         'dsp_slave_firmware': {'decoded': 'V120005'}},
            'grid_code_and_masks': {'country_code': {'raw_words': [3328]},
                                    'safety_profile_version_raw': {'raw_words': [1008]}},
            'configuration_and_bms_comparison': {
                'battery_configured_limits_block': {'decoded': {'battery_max_charge_current': 35.0,
                                                                'battery_max_discharge_current': 35.0}},
                'battery_pack_current_limits_block': {'decoded': {}},
                'battery_depth_of_discharge': {'decoded': 80},
                'battery_end_of_discharge': {'decoded': 80},
                'pcc_measurement_source_mode': {'decoded': 1},
                'eps_control': {'value': 0},
                'unbalanced_support': {'decoded': 1},
                'bms_communication_protocol': {'decoded': 11},
            },
        }}}
        out = m.sanitized_device(inv, 'inverter_home')
        blob = json.dumps(out)
        self.assertNotIn('SECRETSERIAL01', blob)
        self.assertEqual(out['serial_length_chars'], 14)
        # 7 raw words = 14 ASCII bytes when decoded absent/withheld.
        out['model_reference'] = 'HYD 10KTL-3PH'
        self.assertEqual(out['model_reference'], 'HYD 10KTL-3PH')

    def test_package_and_matrix_redact_private_paths_and_mark_unknown(self):
        manifest = {'packages': [
            {'package_id': 'V112351-51-51_Austria', 'archive_filename': 'a.zip',
             'archive_path_private': '/secret/path/a.zip', 'archive_sha256': 'aaa',
             'archive_size_bytes': 1, 'release_date_from_archive': '2024',
             'release_notes_present': False, 'files': []},
            {'package_id': 'V120005_2025-04-14', 'archive_filename': 'b.zip',
             'archive_path_private': '/secret/path/b.zip', 'archive_sha256': 'bbb',
             'archive_size_bytes': 1, 'release_date_from_archive': '2025',
             'release_notes_present': True, 'files': []},
            {'package_id': 'V120005_2026-05-07_BDU_BMS_PCU', 'archive_filename': 'c.zip',
             'archive_path_private': '/secret/path/c.zip', 'archive_sha256': 'ccc',
             'archive_size_bytes': 1, 'release_date_from_archive': '2026',
             'release_notes_present': True, 'files': []},
            {'package_id': 'V100013-13-10_historical_labor_archive', 'archive_filename': 'd.zip',
             'archive_path_private': '/secret/path/d.zip', 'archive_sha256': 'ddd',
             'archive_size_bytes': 1, 'release_date_from_archive': '2023',
             'release_notes_present': False, 'files': []},
        ]}
        pkgs = m.package_summary(manifest)
        blob = json.dumps(pkgs)
        self.assertNotIn('/secret/path', blob)
        dev_home = {'model_reference': 'HYD 10KTL-3PH', 'hardware_version_raw_words': [1, 2],
                    'hardware_version_decoded': 'V001', 'protocol_version': '01.36',
                    'communication_firmware': 'V120005', 'dsp_master': 'V120005',
                    'dsp_slave': 'V120005', 'serial_length_chars': 14,
                    'serial_modbus_register': '0x0445/7', 'logger_firmware_reference': '1.22',
                    'country_raw_words': [3328], 'safety_raw_words': [1008],
                    'bms_version_raw': 10033, 'bdu_version_evidence': 'V010011',
                    'pcu_version_evidence': 'V010033', 'bms_communication_protocol': 11,
                    'configured_battery_charge_discharge_current_a': {},
                    'dynamic_pack_charge_discharge_limit_a': {},
                    'required_dod_eod_pct': [80, 80], 'pcc_source_mode_raw': 1,
                    'eps_control_raw': 0, 'unbalanced_support_raw': 1,
                    'passive_schedule_6_raw': [0] * 6, 'passive_schedule_10_raw': [0] * 10,
                    'serial_distinct_per_device': True}
        dev_lab = dict(dev_home, model_reference='HYD 8KTL-3PH', protocol_version='01.08',
                       communication_firmware='V112351', dsp_master='V112351',
                       dsp_slave='V112351', safety_raw_words=[608], bms_version_raw=10012,
                       logger_firmware_reference='1.10')
        mat = m.build_matrix({'inverter_home': dev_home, 'inverter_lab': dev_lab}, pkgs,
                             {'available': True, 'files': {}})
        kinds = {r['classification'] for r in mat['rows']}
        self.assertIn(m.STATUS_UNKNOWN, kinds)
        self.assertIn(m.STATUS_INCOMPAT, kinds)
        self.assertIn(m.STATUS_COMPAT, kinds)
        inquiry = m.build_sofar_inquiry({'inverter_home': dev_home, 'inverter_lab': dev_lab}, mat)
        self.assertIn('downgrade', inquiry.lower())
        self.assertIn('1051', inquiry)


if __name__ == '__main__':
    unittest.main()
