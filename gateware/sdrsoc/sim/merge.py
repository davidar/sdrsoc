# SPDX-License-Identifier: MIT
"""CmdMerge alone in Amaranth's simulator. A design whose RadioPort forbids the CPU some bits can check here that they do not get through:

    out, _ = run([], [word_with_the_bits], 40, radio=MY_RADIO)
"""
import random
from collections import deque

from amaranth.sim import Simulator

from ..soc import CmdMerge


def run(host_words, cpu_words, clocks, *, radio, latency=6, host_every=2, honour_ready=True, seed=1):
    """Both lists offered from the first clock on, the host's at most one every `host_every` clocks and as long as host_ready, seen
    `latency` clocks late, allows it. Returns ([(clock, word)] on the radio's command bus, what was counted)."""
    dut = CmdMerge(radio)
    sim = Simulator(dut)
    sim.add_clock(1e-8)
    out = []
    st = {"lost": 0, "max_level": 0, "cpu_while_host_waiting": 0}

    async def bench(ctx):
        rnd = random.Random(seed)
        hq, cq = deque(host_words), deque(cpu_words)
        ready_hist = deque([1] * latency, maxlen=latency)     # what the source saw `latency` clocks ago
        gap = 0
        for t in range(clocks):
            ready_seen = ready_hist[0]
            send = bool(hq) and gap == 0 and (ready_seen or not honour_ready) and rnd.random() < 0.9
            ctx.set(dut.host_stb, send)
            if send:
                ctx.set(dut.host_cmd, hq.popleft()); gap = host_every - 1
            elif gap:
                gap -= 1
            ctx.set(dut.cpu_rdy, bool(cq)); ctx.set(dut.cpu_cmd, cq[0] if cq else 0)
            lvl = ctx.get(dut.level); st["max_level"] = max(st["max_level"], lvl)
            if ctx.get(dut.out_stb):
                out.append((t, ctx.get(dut.out)))
            if ctx.get(dut.cpu_take):
                if lvl or send: st["cpu_while_host_waiting"] += 1
                cq.popleft()
            ready_hist.append(ctx.get(dut.host_ready))
            await ctx.tick()
        st["lost"] = ctx.get(dut.host_lost)

    sim.add_testbench(bench)
    sim.run()
    return out, st
