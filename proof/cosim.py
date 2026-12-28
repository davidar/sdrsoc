#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The instruction set model (src/Rv32.antt, run by `antt nf`) against the core's netlist, instruction by instruction, on random programs.
A test of the model and of the refinement's statement; no theorem rests on it.
    cosim.py NET.btor ISA_PROJECT [clocks] [seed] [csrs]       (ISA_PROJECT: check.sh's OUT/isa)
"""
import collections, json, os, random, shutil, subprocess, sys
from cnet import Core
ANTT = os.environ.get("ANTT", "antt")


def compiled(c, roots):
    """the circuit as one Python function: inputs -> values of the roots"""
    need = set()
    todo = list(roots)
    from cnet import ARGS
    while todo:
        i = todo.pop()
        if i in need: continue
        need.add(i); nd = c.nodes[i]; todo += [nd[1 + j] for j in ARGS[nd[0]]]
    L = ["def f(x):"]
    for i in sorted(need):
        op, *a = c.nodes[i]; v = lambda j: f"v{a[j]}"; m = lambda: hex((1 << a[0]) - 1)
        e = {"input": lambda: f"x[{a[1]}]", "const": lambda: str(a[1]), "bnot": lambda: f"{m()}^{v(1)}", "band": lambda: f"{v(1)}&{v(2)}",
             "bor": lambda: f"{v(1)}|{v(2)}", "bxor": lambda: f"{v(1)}^{v(2)}", "ite": lambda: f"{v(2)} if {v(1)} else {v(3)}",
             "slice": lambda: f"{v(0)}>>{a[2]}&{hex((1 << (a[1] + 1 - a[2])) - 1)}", "concat": lambda: f"{v(1)}<<{a[0]}|{v(2)}",
             "eq": lambda: f"int({v(1)}=={v(2)})", "ult": lambda: f"int({v(1)}<{v(2)})", "add": lambda: f"({v(1)}+{v(2)})&{m()}", "sub": lambda: f"({v(1)}-{v(2)})&{m()}"}[op]()
        L.append(f" v{i}={e}")
    L.append(" return (" + ",".join(f"v{i}" for i in roots) + ",)"); g = {}; exec("\n".join(L), g); return g["f"]


EDGE = [0x3a0, 0x3a3, 0x3a4, 0x3af, 0x3b0, 0x3bf, 0x3c0, 0x320, 0x322, 0x323, 0x33f, 0x340, 0xb00, 0xb02, 0xb80, 0xb82, 0xb03, 0xb1f, 0xb83, 0xb9f, 0xba3, 0xc00, 0xc03, 0xc1f, 0xc83, 0xc9f, 0xca3, 0xcc3, 0x723, 0x103, 0x003, 0xf11, 0xf12, 0xf13, 0xf14, 0xf15, 0x310, 0x343]           # not misa: Sail's machine loses M and C by a write to it
COUNT = {0xb00: (0, 0), 0xb80: (0, 32), 0xb02: (1, 0), 0xb82: (1, 32)}                       # mcycle, mcycleh, minstret, minstreth: which counter, which half
READS_0 = lambda k: k in (0x310, 0x343, 0xf11, 0xf12, 0xf13, 0xf14, 0xf15) or k >> 2 == 232 or k >> 4 == 59 or k % 32 > 2 and k >> 5 in (25, 88, 92, 96, 100)


def program(rnd, half, irq=0):
    """halfwords of random instructions, most of them legal; the addresses wrap"""
    m = []; R = lambda *a: rnd.choice(a); reg = lambda: rnd.choice([0, 1, 2, 8, 9, 10, 15, rnd.randrange(32)])
    while len(m) < half:
        k = .95 if rnd.random() < irq else rnd.random(); rd, r1, r2, f3 = reg(), reg(), reg(), rnd.randrange(8); im = rnd.choice([rnd.randrange(4096), rnd.randrange(16), 4095])
        if k < .35: m.append(rnd.randrange(1 << 16) & ~3 | rnd.randrange(3)); continue
        if k < .5: w = R(0, 0x20 if f3 in (0, 5) else 0, 1) << 25 | r2 << 20 | r1 << 15 | f3 << 12 | rd << 7 | 0x33
        elif k < .7: w = (im if f3 & 3 != 1 else im & 31 | (R(0, 0x400) if f3 == 5 else 0)) << 20 | r1 << 15 | f3 << 12 | rd << 7 | 0x13
        elif k < .75: w = rnd.randrange(1 << 20) << 12 | rd << 7 | R(0x37, 0x17)
        elif k < .8: w = im << 20 | r1 << 15 | R(0, 1, 2, 4, 5) << 12 | rd << 7 | 3
        elif k < .84: w = rnd.randrange(128) << 25 | r2 << 20 | r1 << 15 | R(0, 1, 2) << 12 | rd << 7 | 0x23
        elif k < .9: w = rnd.randrange(128) << 25 | r2 << 20 | r1 << 15 | R(0, 1, 4, 5, 6, 7) << 12 | rd << 7 | 0x63
        elif k < .92: w = rnd.randrange(1 << 20) << 12 | rd << 7 | 0x6f
        elif k < .93: w = im << 20 | r1 << 15 | rd << 7 | 0x67
        elif k < .97: w = (R(0x300, 0x304) if irq and rnd.random() < .8 else R(*COUNT) if rnd.random() < .3 else R(0x300, 0x304, 0x305, 0x341, 0x342, 0x344, 0x300, 0x304, 0x341, 0x340, 0x340, *EDGE)) << 20 | r1 << 15 | R(1, 2, 3, 5, 6, 7) << 12 | rd << 7 | 0x73
        elif k < .98: w = R(0x30200073, 0x30200073, 0x10500073, 0x0000000f, 0x73, 0x00100073, 0x10200073)
        else: w = rnd.randrange(1 << 32) | 3
        m += [w & 0xffff, w >> 16]
    return m


def simulate(path, clocks, seed, csrs=False):
    k = Core(path); rnd = random.Random(seed); names = list(k.R); O = ["execute_arbitration_isFiring", "CsrPlugin_interruptJump", "icyc", "iadr", "dcyc", "dwe", "dadr", "ddatw", "dsel"]
    f = compiled(k.c, [k.N[n] for n in names] + [k.O[n] for n in O]); g = compiled(k.c, [k.O[n] for n in O])
    pos = {n: k.c.nodes[k.R[n]][2] for n in names}; ip = {n: k.c.nodes[i][2] for n, i in k.I.items()}; iw = {n: k.c.width[i] for n, i in k.I.items()}
    xs = [0] * k.c.n_inputs; st = {n: rnd.getrandbits(k.nwidth[n]) for n in names}; st["started"] = 0
    # even seeds: many writes to mstatus and mie, interrupts pending
    busy = seed % 2 == 0; mem = program(rnd, 1 << 15, .2 if busy else 0); half = lambda a: mem[(a >> 1) & 0x7fff]; word = lambda a: half(a) | half(a + 2) << 16
    period = 250
    if csrs:                                          # one CSR instruction for each of the 4096 numbers, each the first after a reset
        period = 16; clocks = 4096 * period; every = [k << 20 | rnd.randrange(32) * rnd.randrange(2) << 15 | rnd.choice([1, 2, 3, 5, 6, 7]) << 12 | rnd.randrange(32) << 7 | 0x73 for k in range(4096)]
        mem = [h for w in every for h in (w & 0xffff, w >> 16)] * 4
    cases = []; late = [0]; taken = [0]; tally = collections.Counter(); ld = 0; irq = 0; acc = [0, 0, 0, 0]
    lanes = lambda s, d: sum((d >> 8 * i & 255) << 8 * i for i in range(4) if s >> i & 1)
    def view(s): return dict(pc=s["decode_to_execute_PC"] if s["execute_arbitration_isValid"] or s["CsrPlugin_hadException"] else s["IBusSimplePlugin_decodePc_pcReg"],
                             x=[s[f"rf{i}"] for i in range(32)], mie=s["CsrPlugin_mstatus_MIE"], mpie=s["CsrPlugin_mstatus_MPIE"], msie=s["CsrPlugin_mie_MSIE"], mtie=s["CsrPlugin_mie_MTIE"],
                             meie=s["CsrPlugin_mie_MEIE"], mtvec=s["CsrPlugin_mtvec_base"] * 4, mepc=s["CsrPlugin_mepc"] if "CsrPlugin_mepc" in s else s["CsrPlugin_mepc_base"] * 2, mcause=s["CsrPlugin_mcause_interrupt"] << 31 | s["CsrPlugin_mcause_exceptionCode"], mscratch=s["CsrPlugin_mscratch"])
    h16 = lambda a: half(a["pc"])
    for tt in range(clocks):
        t = tt % period                                  # every `period` clocks from reset again, at another address and with other registers
        if t == 0: st = {n: rnd.getrandbits(k.nwidth[n]) for n in names}; st["started"] = 0; vec = tt // period * 4 if csrs else rnd.getrandbits(31) * 2
        if busy and t == 3: st.update({n: rnd.getrandbits(1) for n in ("CsrPlugin_mstatus_MIE", "CsrPlugin_mstatus_MPIE", "CsrPlugin_mie_MSIE", "CsrPlugin_mie_MTIE", "CsrPlugin_mie_MEIE")})
        if rnd.random() < .05: st.update({n: st[n] | 0xffffffff for n in ("CsrPlugin_mcycle", "CsrPlugin_minstret")})          # a carry is due
        for n, p in pos.items(): xs[p] = st[n]
        for n, p in ip.items(): xs[p] = rnd.getrandbits(iw[n])
        xs[ip["reset"]] = int(t < 2); xs[ip["resetvec"]] = vec
        if rnd.random() < (.02 if busy else .002): irq = rnd.choice([1, 2, 4, 7, 0] if busy else [0, 0, 1, 2, 4])
        xs[ip["tirq"]], xs[ip["eirq"]], xs[ip["sirq"]] = irq & 1, irq >> 1 & 1, irq >> 2 & 1
        o = dict(zip(O, g(xs)))
        xs[ip["iack"]] = int(o["icyc"] and rnd.random() < .8); xs[ip["dack"]] = int(o["dcyc"] and rnd.random() < .6)
        if xs[ip["iack"]]: xs[ip["idat"]] = word(o["iadr"] * 4)
        if xs[ip["dack"]] and not o["dwe"]: ld = xs[ip["ddat"]]
        r = f(xs); new = dict(zip(names, r)); o = dict(zip(O, r[len(names):]))
        if new["dcyc"] and not st["dcyc"]:                   # the request the instruction in execute hands to the bus; a store retires on this clock
            assert acc == [0, 0, 0, 0] or t < 4
            for n, p in pos.items(): xs[p] = new[n]
            q = dict(zip(O, g(xs))); acc = [2 if q["dwe"] else 1, q["dadr"], q["dsel"], lanes(q["dsel"], q["ddatw"]) if q["dwe"] else 0]
        if t <= 3: acc = [0, 0, 0, 0]
        else:
            a, b = view(st), view(new); fire = o["execute_arbitration_isFiring"]; exc = st["CsrPlugin_hadException"]; intr = o["CsrPlugin_interruptJump"]
            assert fire + exc + intr <= 1
            # the counters, which the model leaves out: both go up, then the half that is written is written; the instruction reads what was there before
            w = h16(a) | half(a["pc"] + 2) << 16; was = [st["CsrPlugin_mcycle"], st["CsrPlugin_minstret"]]; want = [(was[0] + 1) % 2 ** 64, (was[1] + fire) % 2 ** 64]
            tally["clocks"] += 1; tally["retired"] += fire; tally["trapped, not counted"] += exc
            if fire and w & 0x7f == 0x73 and w >> 12 & 3 and w >> 20 in COUNT:
                c, at = COUNT[w >> 20]; old = was[c] >> at & 0xffffffff; src = w >> 15 & 31 if w >> 14 & 1 else a["x"][w >> 15 & 31]; f3 = w >> 12 & 3; tally["counter instructions"] += 1
                if f3 == 1 or w >> 15 & 31: want[c] = want[c] & ~(0xffffffff << at) | [0, src, old | src, old & ~src][f3] << at; tally["writes"] += 1; tally["writes of a low half that was full"] += at == 0 and old == 0xffffffff
                if w >> 7 & 31: assert b["x"][w >> 7 & 31] == old, ("a counter reads wrong", t, hex(w))
            assert want == [new["CsrPlugin_mcycle"], new["CsrPlugin_minstret"]], ("a counter counts wrong", t, hex(w), want, new["CsrPlugin_mcycle"], new["CsrPlugin_minstret"])
            if st["execute_arbitration_isValid"] and h16(a) & 0x7f == 0x73 and half(a["pc"] + 2) >> 4 == 0x344: ld = st["CsrPlugin_mip_MEIP"] << 11 | st["CsrPlugin_mip_MTIP"] << 7 | st["CsrPlugin_mip_MSIP"] << 3
            if fire or exc: cases.append((0, a, half(a["pc"]), half(a["pc"] + 2), ld, dict(b, bus=acc))); acc = [0, 0, 0, 0]
            elif intr:
                if not (a["mie"] and a[{3: "msie", 7: "mtie", 11: "meie"}[b["mcause"] & 15]]): late[0] += 1
                taken[0] += 1; cases.append((1, a, b["mcause"] & 15, 0, 0, dict(b, bus=acc))); acc = [0, 0, 0, 0]
            else: assert a == b, (t, a, b)
        st = new
    print(f"interrupts taken: {taken[0]}, of them {late[0]} when mstatus.MIE or their bit of mie was off"); print("counters as expected:", dict(tally)); return cases


HEAD = """from Prim.Native.Nat use suc, zero, ℕ, ◌+◌, ◌-◌, ◌*◌, ◌^◌, ◌/◌, ◌%◌
from native.Bool use eqb
from std.Bool use Bool, cond, false, true, ◌&&◌, not
from std.List use List, [], ◌∷◌, ◌++◌
from core.Rv32 use Act, Cpu, act, interrupt, load, none, store, step, fetch, legal, misaligned
from core.Base use b2n
unfoldable pub nth : List ℕ → ℕ → ℕ
nth [] i = 0
nth (a ∷ l) zero = a
nth (a ∷ l) (suc i) = nth l i
pub b : ℕ → Bool
b n = eqb n 1
pub cpu : ℕ → List ℕ → List ℕ → Cpu
cpu pc x c = record { pc = pc; x = nth x; mie = b (nth c 0); mpie = b (nth c 1); msie = b (nth c 2); mtie = b (nth c 3); meie = b (nth c 4); mtvec = nth c 5; mepc = nth c 6; mcause = nth c 7; mscratch = nth c 8 }
unfoldable pub regs : ℕ → ℕ → (ℕ → ℕ) → List ℕ
regs zero i x = []
regs (suc n) i x = x i ∷ regs n (suc i) x
abbrev pub l0 : List ℕ
l0 = 99 ∷ []
unfoldable pub diff : ℕ → List ℕ → List ℕ → List ℕ
diff i (a ∷ l) (b ∷ m) = cond (eqb a b) (diff (suc i) l m) (i ∷ a ∷ b ∷ diff (suc i) l m)
diff i l m = l0
-- the data bus: 1 load 2 store, word address, byte lanes, the lanes' data
pub bus : Act → List ℕ
bus none = 0 ∷ 0 ∷ 0 ∷ 0 ∷ []
bus (load a n) = 1 ∷ a / 4 ∷ 15 ∷ 0 ∷ []                         -- the core reads the whole word for every load
bus (store a n v) = 2 ∷ a / 4 ∷ (2 ^ n - 1) * 2 ^ (a % 4) ∷ v * 2 ^ (8 * (a % 4)) ∷ []
pub asked : (ℕ → ℕ) → Cpu → List ℕ
asked m c = let i : ℕ × ℕ = fetch m c.pc in cond (legal i.0 && not (misaligned c i.0)) (bus (act c i.0)) (bus none)
pub flat : List ℕ → Cpu → List ℕ
flat q c = c.pc ∷ b2n c.mie ∷ b2n c.mpie ∷ b2n c.msie ∷ b2n c.mtie ∷ b2n c.meie ∷ c.mtvec ∷ c.mepc ∷ c.mcause ∷ c.mscratch ∷ (regs 32 0 c.x ++ q)
-- what the model makes of the case, where it differs: position, model, netlist
pub one : ℕ → Cpu → ℕ → ℕ → ℕ → Cpu → List ℕ → List ℕ
one kind c h l ld d q = let m : ℕ → ℕ = λ i. cond (eqb i (c.pc / 2)) h l in
    diff 0 (flat (cond (eqb kind 1) (bus none) (asked m c)) (cond (eqb kind 1) (interrupt c h) (step m c ld))) (flat q d)
"""


def known(w, h, a, row, b):
    """the core's departures from the ISA that the netlist's text shows; anything else is a finding"""
    k, s = h % 4 * 8 + (h >> 13), h >> 12 & 1                                      # the model's `reserved`
    if (k == 0 and not h >> 5 & 255 and h or k == 11 and not s and not h >> 2 & 31 or k == 12 and s and h >> 10 & 3 != 2 or k == 16 and s or k == 18 and not h >> 7 & 31
        or h == 0x8002): return "a reserved compressed encoding is executed"
    if w & 0x7f == 0x73 and w >> 12 & 3 and w >> 20 in COUNT and row[::3] == [10 + (w >> 7 & 31)]: return "the value read from a counter (the model has none)"
    return None


def compare(cs, proj, known):
    """every case put to the model; prints what differs. A case: (kind, state before, two halfwords or the cause, load answer, state after with the bus)"""
    src = os.path.join(proj, f"../cosim{os.getpid()}/src"); os.makedirs(src, exist_ok=True)
    p = json.load(open(os.path.join(proj, "antt-project.json"))); p["name"] = "cosim"; p["mounts"]["core"] = os.path.abspath(proj)
    json.dump(p, open(os.path.join(src, "../antt-project.json"), "w")); open(os.path.join(src, "Lib.antt"), "w").write("pub mod Cosim\n")
    os.environ["ANTT_CACHE_DIR"] = os.path.join(proj, "../cache")
    L = lambda xs: "(" + "".join(f"{x} ∷ " for x in xs) + "[])"
    C = lambda v: f"(cpu {v['pc']} {L(v['x'])} {L([v[n] for n in ('mie', 'mpie', 'msie', 'mtie', 'meie', 'mtvec', 'mepc', 'mcause', 'mscratch')])})"
    bad = collections.Counter(); dev = collections.Counter(); ex = {}; dex = {}; seen = collections.Counter()
    for at in range(0, len(cs), 500):
        part = cs[at:at + 500]
        with open(os.path.join(src, "Cosim.antt"), "w") as fh:
            fh.write(HEAD + "pub out : List ℕ\nout = " + " ++ ".join(f"one {k} {C(a)} {h} {l} {ld} {C(b)} {L(b['bus'])}" for k, a, h, l, ld, b in part) + "\n")
        r = subprocess.run([ANTT, "nf", os.path.join(src, "Cosim.antt"), "out"], capture_output=True, text=True)
        if r.returncode: raise SystemExit(r.stderr[-1500:])
        txt = r.stdout; rows = split(txt)
        assert len(rows) == len(part), (len(rows), len(part), txt[:500])
        for (k, a, h, l, ld, b), row in zip(part, rows):
            w = h | l << 16 if h & 3 == 3 else h; kind = "interrupt" if k else f"c{h & 3}.{h >> 13}" if h & 3 != 3 else f"op{w & 127:#x}.{w >> 12 & 7}" + (f" csr{w >> 20:#x}" if w & 127 == 0x73 else f" f7={w >> 25}" if w & 127 == 0x33 else "")
            seen[kind] += 1
            why = row and known(w, h, a, row, b)
            if why: dev[why] += 1; dex.setdefault(why, (hex(w), hex(a["pc"]), [(row[i], hex(row[i + 1]), hex(row[i + 2])) for i in range(0, len(row), 3)])); continue
            if row:
                key = (kind, tuple(sorted({"pc" if p == 0 else ("mie mpie msie mtie meie mtvec mepc mcause mscratch".split() + ["x"] * 32 + ["bus"] * 4)[p - 1] for p in row[::3]}))); bad[key] += 1
                ex.setdefault(key, (hex(w), hex(a["pc"]), [(row[i], hex(row[i + 1]), hex(row[i + 2])) for i in range(0, len(row), 3)]))
    print("set aside by name (README.md):")
    for k, n in dev.most_common(): print(f"  {n:5d} {k}  e.g. {dex[k]}")
    print("classes seen:", len(seen), dict(sorted(seen.items())))
    for k, n in bad.most_common(): print(f"  {n:5d} {k}  e.g. {ex[k]}")
    shutil.rmtree(os.path.dirname(src)); return sum(bad.values()), len(cs)


def main():
    net, proj = sys.argv[1:3]; clocks, seed = int((sys.argv[3:] or [20000])[0]), int((sys.argv[4:] or [1])[0])
    print("seed %d, %d clocks: %d differ from the model, of %d instructions, traps and interrupts" % (seed, clocks, *compare(simulate(net, clocks, seed, 'csrs' in sys.argv), proj, known)))


def split(txt):
    """each case's list of (position, model, netlist), ended by 99"""
    v = [int(x) for x in txt.replace("∷", " ").replace("[]", " ").split()]; out = []; row = []; i = 0
    while i < len(v):
        if v[i] == 99: out.append(row); row = []; i += 1
        else: row += v[i:i + 3]; i += 3
    return out


if __name__ == "__main__": main()
