# SPDX-License-Identifier: MIT
"""The scenarios on any core: BLE role x encryption x packet length, 802.15.4 both ways, one run after another.

    python -m sdrsoc.sim.joint.matrix CORE nimble-otrcp.bin --json OUT [--seeds 1 2] [--against EARLIER_OUT --base min_traps]

CORE as for run.py. OUT gets one line per run. --against compares every run with the stored one of --base (same firmware bytes,
scenario and seed; the newest if there are several) and exits 1 on any difference in time or outcome: two cores with the same
timing give the same clocks throughout, because the bench is deterministic. About 30 s per run."""
import argparse, json, sys
from pathlib import Path

from ... import cores

SCENARIOS = [(ble, enc, big) for big in (True, False) for enc in (True, False) for ble in ("central", "peripheral")]
KEY = ("fw_sha", "ble", "enc", "big", "seed", "ms", "slow", "thread", "loss")
SAME = ("connected", "encrypted", "disconnected", "ifs", "sched_lead", "late", "events_ok", "fwd", "tx", "rx_lost", "ts_err", "idle",
        "masked_thread", "masked_trap", "peer_rx", "acl_sent", "to_host")


def trim(res):
    r = json.loads(json.dumps(res))                       # tuples -> lists, as read back from a file
    for k in ("masked_thread", "masked_trap"): r[k] = r[k][:2]
    for k in ("wall_s", "ctrl"): r.pop(k, None)
    return r


def differences(a, b):
    """fields of two runs that differ; the masked stretches by length only (a core may report another pc)"""
    f = lambda r, k: [x[0] for x in r[k]] if k.startswith("masked") else r.get(k)
    return [k for k in SAME if f(a, k) != f(b, k)]


def baseline(path, core):
    out = {}; name = cores.module(core)
    for line in Path(path).read_text().splitlines():
        r = json.loads(line)
        if r["core"] == name: out[tuple(r[k] for k in KEY)] = r
    return out


def main(argv=None):
    from . import run
    ap = argparse.ArgumentParser(); ap.add_argument("core"); ap.add_argument("fw"); ap.add_argument("--json", required=True)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2]); ap.add_argument("--ms", type=int, default=400)
    ap.add_argument("--against"); ap.add_argument("--base", default="min_traps", help="core name whose stored runs to compare with")
    ap.add_argument("--stats", action="store_true", help="CORESTAT=1 firmware: its own counters too")
    ap.add_argument("--decoder", type=run.load_decoder, default=run.raw_stats, metavar="MODULE:FUNCTION", help="decodes them (run.py; default: hex)")
    ap.add_argument("--loss", type=float, default=0.0, help="share of the frames lost, each way")
    ap.add_argument("--only", choices=("long", "short")); ap.add_argument("--link", choices=("encrypted", "plain"))
    a = ap.parse_args(argv); bad = 0
    base = baseline(a.against, a.base) if a.against else None
    for seed in a.seeds:
        for ble, enc, big in SCENARIOS:
            if a.only and big != (a.only == "long") or a.link and enc != (a.link == "encrypted"): continue
            res, o = run.scenario(a.core, a.fw, ble, enc, True, a.ms, 0, seed, big=big, loss=a.loss,
                                  stats=40 if a.stats else None, decode=a.decoder); o["b"].close(); r = trim(res)
            with open(a.json, "a") as f: f.write(json.dumps(r, separators=(",", ":")) + "\n")
            note = ""
            if base is not None:
                b = base.get(tuple(r[k] for k in KEY)); d = ["no stored run"] if b is None else differences(r, b)
                bad += bool(d); note = "  DIFFERS: " + ", ".join(d) if d else "  same clocks"
            print(f"{r['core']} {ble} enc={enc} long={big} seed {seed}: late {r['late']}, worst reply "
                  f"{max((x[0] for x in r['ifs']), default=0) / 120:.1f} us, peer got {r['peer_rx']} of {r['acl_sent']}, counter reused {len(r['ctr_reused'])}{note}", flush=True)
    if base is not None: print(f"{bad} runs differ from {a.base}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
