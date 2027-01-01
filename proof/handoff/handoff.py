# SPDX-License-Identifier: MIT
"""Replay native RfCat writes at the SoC/MegaPhy boundary, then probe Thread's claim."""
from pathlib import Path
import os
import subprocess
import sys

WORK = Path(__file__).resolve().parents[1] / 'build' / 'handoff'
RADIO = Path(sys.argv[1]).resolve()
OWN, CMD = 0x90c0, 0x3000


def trace(version, case):
    lines = (WORK / version / (case + '.txt')).read_text().splitlines()
    assert lines[-1] in ('owner 0', 'owner 1')
    writes = []
    for line in lines[:-1]:
        op, reg, value = line.split()
        assert op == 'write' and int(reg) in (OWN, CMD)
        writes.append((int(reg), int(value)))
    assert writes[0] == (OWN, 1)
    return writes, int(lines[-1][-1])


def check(version, case, radio):
    writes, ext = trace(version, case)
    name = f'{version}-{case}-{radio}'
    # Decision.retained: no claim is sent and even a positive read goes to retry.
    if ext:
        print(name, 'retry (software owner retained)', flush=True)
        return False
    # Decision.released: write one, read TX_OWN, and branch on bit zero.
    # The schedule preserves order, not CPU or timer latencies. The final
    # claim follows eight quiet clocks. No host traffic during this test.
    probe = 2 * len(writes) + 9
    at = dict(zip(range(2, probe, 2), writes))
    at[probe] = OWN, 1
    args = [f'sat -seq {probe+1}', '-set rst 0 -set-at 1 rst 1',
            '-set soc.soc_rst 0 -set-at 1 soc.soc_rst 1 -set soc.core_rst 0 -set-at 1 soc.core_rst 1',
            '-set cmd_stb 0 -set soc.out_cpu 1 -set soc.out_stb 0 -set soc.d_go 0',
            '-set-at 3 soc.owned 1', f'-set-at {probe} buf_active 0']
    for t, (reg, val) in at.items():
        if reg == OWN:
            args.extend([f'-set-at {t} soc.d_go 1 -set-at {t} soc.dbus_we 1',
                         f'-set-at {t} soc.dbus_adr {(0x80000000+reg)//4} -set-at {t} soc.dbus_dat_w {val}'])
        else:
            args.append(f'-set-at {t} soc.out_stb 1 -set-at {t} cmd_out {val}')
    observe = '-show soc.owned -show soc.refused -show fill -show buf_idle -show buf_active'
    query = ' '.join(args + [observe])
    script = (RADIO / 'cut.ys').read_text().replace('joint.il', str(RADIO / (radio + '.il')))
    # No stale hardware ownership immediately before Thread writes.
    fresh = query.replace(f'-seq {probe+1}', f'-seq {probe}')
    script += f'\n{query}\n{fresh} -prove-skip {probe-1} -prove soc.owned 0 -verify\n'
    script += f'{query} -prove-skip {probe} -prove soc.owned 1 -dump_json {name}.json\n'
    (WORK / (name+'.ys')).write_text(script)
    (WORK / (name+'.json')).unlink(missing_ok=True)
    log = WORK / (name+'.log')
    with log.open('w') as f:
        subprocess.run([os.getenv('YOSYS','yosys'), '-s', name+'.ys'], cwd=WORK,
                       stdout=f, stderr=subprocess.STDOUT, check=True)
    result = log.read_text()
    if 'SAT solving finished - model found:' not in result:
        raise RuntimeError('No feasible run for '+name)
    if result.count('SAT proof finished') != 2:
        raise RuntimeError('Missing SAT verdict for '+name)
    result = result[result.rindex('SAT proof finished'):]
    if 'SAT proof finished - model found: FAIL!' in result:
        print(name, 'retry possible (hardware owner bit clear)', flush=True)
        return False
    if 'SAT proof finished - no model found: SUCCESS!' not in result:
        raise RuntimeError('Missing SAT verdict for '+name)
    print(name, 'success branch', flush=True)
    return True


# The success and timeout callbacks currently have identical bus effects.
# Refuse to silently treat them alike if either path changes.
for version in ('before','after'):
    assert trace(version, 'timeout') == trace(version, 'done')
assert trace('before','timeout') == trace('after','timeout')
results = [check(v, case, radio) for v, case, radio in [
    ('before','away','current'), ('after','away','current'),
    ('after','timeout','old'), ('after','timeout','current')]]
if results != [False, True, False, True]:
    sys.exit('Unexpected handoff results: '+str(results))
