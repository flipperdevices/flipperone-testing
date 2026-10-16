#!/usr/bin/env python3
"""Fault-inject the exact tested MCU getter; emit a reviewable firmware patch.

No hardware or firmware build is involved. A host C harness exercises the
unmodified getter and proposed getter with failed power reads and stack fill.
"""
import argparse
import difflib
from pathlib import Path
import re
import subprocess

REVISION = '93d73772144451b582d0ebbd5af61db41e40145e'
FILE = 'applications/services/power/power_cli.c'
READS = [
    ('charger.status', 'power_bq2579x_get_charger_status(power, &info->debug.charger_status)'),
    ('charger.fault', 'power_bq2579x_get_charger_fault(power, &info->debug.charger_fault)'),
    ('charger.enabled', 'power_bq2579x_charge_is_enabled(power, &info->charge_enabled)'),
    ('BAT.level', 'power_bq28z620_get_relative_state_of_charge(power, &info->charge)'),
    ('BAT.voltage', 'power_bq28z620_get_voltage(power, &info->voltage_battery)'),
    ('BAT.current', 'power_bq28z620_get_current(power, &info->current_battery)'),
    ('BAT.NTC', 'power_bq28z620_get_temperature(power, &info->temperature_battery)'),
    ('USB.voltage', 'power_bq2579x_get_vbus_mv(power, &vsys_mv)'),
    ('USB.current', 'power_bq2579x_get_ibus_ma(power, &ibus_ma)'),
    ('USB.current_limit', 'power_bq2579x_get_ico_current_limit_ma(power, (uint16_t*)&info->charge_ilim_usb)'),
    ('charger.current_limit', 'power_bq2579x_get_charge_current_limit_ma(power, (uint16_t*)&info->charge_ilim_battery)'),
    ('charger.temperature', 'power_bq2579x_get_charger_temperature(power, &info->temperature_charger)'),
]


def proposed(source):
    source = source.replace('static void power_get_info(', 'static const char* power_get_info(', 1)
    for field, call in READS:
        old = '    ' + call + ';'
        assert source.count(old) == 1, call
        source = source.replace(old, f'    if(!{call}) {{\n        return "{field}";\n    }}', 1)
    old = '    if(!power_bq28z620_get_relative_state_of_charge(power, &info->charge)) {\n        return "BAT.level";\n    }'
    source = source.replace(old, old + '\n    if(info->charge > 100) {\n        return "BAT.level (out of range)";\n    }')
    end = source.index('\n}\n\nstatic bool power_cli_info')
    source = source[:end] + '\n    return NULL;' + source[end:]
    old = '    PowerInfo info;\n    power_get_info(power, &info);\n    furi_record_close(RECORD_POWER);'
    assert old in source
    source = source.replace(old, '    PowerInfo info = {0};\n    const char* failed_read = power_get_info(power, &info);\n'
        '    furi_record_close(RECORD_POWER);\n    if(failed_read) {\n'
        '        printf("Power read failed: %s\\r\\n", failed_read);\n        return false;\n    }', 1)
    return source


def getter(source):
    # Locate by signature rather than other static helpers.
    match = re.search(r'static (?:void|const char\*) power_get_info\(', source)
    start = match.start()
    return source[start:source.index('\n}\n', start) + 3]


def harness(original, fixed):
    structure = original[original.index('typedef struct {'):original.index('} PowerInfo;') + len('} PowerInfo;')]
    prefix = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef int Power;
typedef struct { struct { int chg_stat; } stat1; } Bq2579xChargerStatusReg;
typedef int Bq2579xFaultStatusReg;
enum { Bq2579xChargerStatus1ChargeNot = 0, Bq2579xChargerStatus1ChargeTermination = 1 };
#define furi_check assert
static unsigned fail_mask, calls;
static uint8_t soc = 96;
#define STUB(name, type, value) static bool name(Power* power, type* out) { \
    (void)power; unsigned bit = calls++; if(fail_mask & (1u << bit)) return false; *out = (value); return true; }
STUB(power_bq2579x_get_charger_status, Bq2579xChargerStatusReg, ((Bq2579xChargerStatusReg){.stat1.chg_stat=1}))
STUB(power_bq2579x_get_charger_fault, Bq2579xFaultStatusReg, 0)
STUB(power_bq2579x_charge_is_enabled, bool, true)
STUB(power_bq28z620_get_relative_state_of_charge, uint8_t, soc)
STUB(power_bq28z620_get_voltage, float, 8.573f)
STUB(power_bq28z620_get_current, int16_t, -13)
STUB(power_bq28z620_get_temperature, float, 28.4f)
STUB(power_bq2579x_get_vbus_mv, uint16_t, 5011)
STUB(power_bq2579x_get_ibus_ma, int16_t, 478)
STUB(power_bq2579x_get_ico_current_limit_ma, uint16_t, 500)
STUB(power_bq2579x_get_charge_current_limit_ma, uint16_t, 3100)
STUB(power_bq2579x_get_charger_temperature, float, 40.0f)
'''
    names = ','.join('"' + field + '"' for field, _ in READS)
    main = r'''
int main(void) {
    Power power = 0;
    PowerInfo info;
    memset(&info, 0xA5, sizeof(info));
    fail_mask = (1u << 2) | (1u << 3); calls = 0;
    power_get_info(&power, &info);
    unsigned char enabled_representation;
    memcpy(&enabled_representation, &info.charge_enabled, 1);
    assert(info.charge == 165 && enabled_representation == 165);
    printf("Original getter after failed reads: BAT.level=%u%%, charger.enabled object byte=%u (0xA5)\n", info.charge, enabled_representation);
    const char* fields[] = { FIELDS };
    for(unsigned i=0; i<sizeof(fields)/sizeof(fields[0]); ++i) {
        memset(&info, 0, sizeof(info)); fail_mask = 1u << i; calls = 0;
        const char* error = fixed_power_get_info(&power, &info);
        assert(error && strcmp(error, fields[i]) == 0);
    }
    memset(&info, 0, sizeof(info)); fail_mask = 0; calls = 0;
    assert(fixed_power_get_info(&power, &info) == NULL);
    assert(info.charge == 96 && info.charge_enabled == true);
    soc = 165; calls = 0;
    assert(strcmp(fixed_power_get_info(&power, &info), "BAT.level (out of range)") == 0);
    puts("Proposed getter: all 12 injected read failures rejected; valid sample preserved");
}
'''.replace('FIELDS', names)
    return prefix + structure + '\n' + getter(original) + '\n' + getter(fixed).replace('power_get_info(', 'fixed_power_get_info(', 1) + main


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mcu-repo', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    original = subprocess.check_output(['git', '-C', str(args.mcu_repo), 'show', REVISION + ':' + FILE], text=True)
    fixed = proposed(original)
    args.output.mkdir(parents=True, exist_ok=True)
    patch = ''.join(difflib.unified_diff(original.splitlines(True), fixed.splitlines(True), 'a/' + FILE, 'b/' + FILE))
    (args.output / 'mcu-power-info.patch').write_text(patch)
    cfile = args.output / 'power-info-fault-injection.c'
    cfile.write_text(harness(original, fixed))
    executable = args.output / 'power-info-fault-injection'
    subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-O2', str(cfile), '-o', str(executable)], check=True)
    subprocess.run([str(executable.resolve())], check=True)


if __name__ == '__main__':
    main()
