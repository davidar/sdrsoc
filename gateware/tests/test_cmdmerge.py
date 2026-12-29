# SPDX-License-Identifier: MIT
"""CmdMerge: nothing lost and nothing out of order when host and CPU both send as fast as they may, the quiet clocks after a word of
exclusive_ops, and the bits a CPU word may not carry."""
import dataclasses
import random

import pytest

from sdrsoc.sim import fwradio as F, merge
from sdrsoc.sim.fwradio import FIRMWARE_RADIO, word
from sdrsoc.soc import CmdMerge


def run(*a, radio=FIRMWARE_RADIO, **k): return merge.run(*a, radio=radio, **k)


def is_p3(w): return (w >> 24) in FIRMWARE_RADIO.exclusive_ops


def check_quiet(out):
    for (t0, w0), (t1, _) in zip(out, out[1:]):
        if is_p3(w0):
            assert t1 - t0 >= 4, "a word inside a PUSH3's 3 quiet clocks"


@pytest.mark.parametrize("latency", [6, 10])
def test_push3_storm_loses_nothing(latency):
    """Every host word a PUSH3, sent as fast as allowed, CPU PUSH3s mixed in: the FIFO throttles the source through
    host_ready, nothing is lost, order kept, 3 free clocks after every PUSH3."""
    host = [word(F.OP_PUSH3, k) for k in range(400)]
    cpu = [word(F.OP_BLE_PUSH3, 0x8000 + k) for k in range(100)]
    out, st = run(host, cpu, 6000, latency=latency)
    assert st["lost"] == 0 and st["max_level"] <= CmdMerge.HOST_DEPTH
    words = [w for _, w in out]
    assert [w for w in words if w & 0x8000 == 0] == host
    assert [w for w in words if w & 0x8000] == cpu
    check_quiet(out)
    assert st["cpu_while_host_waiting"] == 0                 # host words first


@pytest.mark.parametrize("seed", [2, 3, 4])
def test_mixed_random(seed):
    rnd = random.Random(seed)
    ops = [F.OP_PUSH3, F.OP_BLE_PUSH3, F.OP_GO_RAW, F.OP_CFG, F.OP_EN, FIRMWARE_RADIO.op_mailbox]
    host = [(rnd.choice(ops) << 24) | k for k in range(600)]
    cpu = [(rnd.choice(ops) << 24) | 0x8000 | k for k in range(200)]
    out, st = run(host, cpu, 8000, seed=seed)
    words = [w for _, w in out]
    assert st["lost"] == 0
    assert [w for w in words if not w & 0x8000] == host and [w for w in words if w & 0x8000] == cpu
    check_quiet(out)


def test_idle_bus_adds_no_latency():
    """A host word on a free bus with nothing queued goes out in the same clock."""
    out, st = run([0x10000001, 0x10000002], [], 40, latency=1)
    assert [w for _, w in out] == [0x10000001, 0x10000002] and st["max_level"] == 0


def test_ignoring_ready_is_counted():
    """A source that ignores host_ready during a PUSH3 storm overflows the FIFO: host_lost says so."""
    host = [word(F.OP_PUSH3, k) for k in range(200)]
    out, st = run(host, [], 3000, honour_ready=False)
    assert st["lost"] > 0


def test_the_firmwares_radio_keeps_its_transmit_limit_from_the_cpu():
    ws = [word(F.OP_TX_RESET, 7), word(F.OP_TX_RESET, 0xFFFFFF)]
    assert [w for _t, w in run(ws, [], 40)[0]] == ws
    assert [w for _t, w in run([], ws, 40)[0]] == [word(F.OP_TX_RESET, 3), word(F.OP_TX_RESET, 0xFFFFFB)]


def test_a_cpu_word_loses_the_forbidden_bits_a_host_word_keeps_them():
    """RadioPort.cpu_forbidden_bits, several entries: each clears its own bits of its own opcode's CPU words and nothing else."""
    r = dataclasses.replace(FIRMWARE_RADIO, cpu_forbidden_bits=((0x27, 4), (0x11, 0x800001), (0x23, 0xFF00)))
    ws = [0x27000007, 0x11FFFFFF, 0x23ABCDEF, 0x26000004, 0x10FFFFFF, 0x27FFFFFF]
    assert [w for _t, w in run(ws, [], 80, radio=r)[0]] == ws                # the host's
    assert [w for _t, w in run([], ws, 80, radio=r)[0]] == [0x27000003, 0x117FFFFE, 0x23AB00EF, 0x26000004, 0x10FFFFFF, 0x27FFFFFB]


def test_an_explicitly_empty_mask_changes_nothing():
    r = dataclasses.replace(FIRMWARE_RADIO, cpu_forbidden_bits=())
    out, st = run([], [0x27000007, 0xFFFFFFFF], 40, radio=r)
    assert [w for _t, w in out] == [0x27000007, 0xFFFFFFFF]
