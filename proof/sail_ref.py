#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The instruction set model (src/Rv32.antt) against the Sail RISC-V model (the RISC-V organisation's own, release 0.17.1), instruction by
instruction: random programs and directed ones, run by sail_riscv_sim, every step of its trace put to `antt nf`.
    sail_ref.py SAIL_DIR ISA_PROJECT random|arithmetic|compressed [seed] [programs]
"""
import collections, json, os, random, re, struct, subprocess, sys, tempfile
import cosim
CLINT = 0xf0000000


def config(sail):
    t = open(f"{sail}/share/sail-riscv/config/rv32d_v64_e32.json").read(); c = json.loads(re.sub(r"^\s*//.*$", "", t, flags=re.M))
    keep = {"M", "Zca", "Zicsr", "Zifencei"}
    for k, v in c["extensions"].items():
        if isinstance(v, dict) and "supported" in v: v["supported"] = k in keep
    c["extensions"]["V"]["support_level"] = "Disabled"
    c["base"]["hpmevent_width_bits"] = 32
    for k in ("Smstateen", "Ssstateen"): c["extensions"]["Stateen"][k] = {"supported": False}
    c["base"]["mstatus"] = {"fs_legal_states": "ExtContext_Off", "vs_legal_states": "ExtContext_Off"}
    m = c["memory"]; m["physaddr_bits"] = 32; m["misaligned"]["exceptions"]["load_store"] = {"Some": "AlignmentException"}
    r = m["regions"][-1]; r["base"]["value"], r["size"]["value"] = "0x0", "0x100000000"; m["regions"] = [r]
    io = json.loads(json.dumps(r)); io["base"]["value"], io["size"]["value"] = hex(CLINT), "0x10000"; r["size"]["value"] = hex(CLINT); m["regions"].append(io)
    io["attributes"].update(mem_type="IOMemory", cacheable=False, executable=False, read_idempotent=False, write_idempotent=False, atomic_support="AMONone", reservability="RsrvNone",
                            supports_cbo_zero=False, supports_pte_read=False, supports_pte_write=False, misaligned_atomicity_granule_size_exp=0, vector_misaligned_atomicity_granule_size_exp=0); io["attributes"]["misaligned_exceptions"].update(amo="AccessFault", lrsc="AccessFault"); io["include_in_device_tree"] = False
    a = r["attributes"]; a["misaligned_exceptions"]["load_store"] = {"Some": "AlignmentException"}
    m["pmp"].update(count=0, usable_count=0); c["platform"]["clint"]["base"] = CLINT; c["platform"]["simple_interrupt_generator"]["supported"] = False
    c["platform"]["wfi_is_nop"] = True; c["base"]["mtvec"]["vectored"]["supported"] = False
    return c


def elf(segs, entry):
    ph = b""; body = b""; off = 52 + 32 * len(segs)
    for a, d in segs: ph += struct.pack("<8I", 1, off + len(body), a, a, len(d), len(d), 7, 4); body += d
    return struct.pack("<16s2H5I6H", b"\x7fELF\1\1\1" + b"\0" * 9, 2, 243, 1, entry, 52, 0, 0, 52, 32, len(segs), 40, 0, 0) + ph + body


NAMES = {0x300: "mstatus", 0x304: "mie", 0x305: "mtvec", 0x341: "mepc", 0x342: "mcause", 0x340: "mscratch"}


def run(sail, d, segs, entry, limit):
    open(d + "/a.elf", "wb").write(elf(segs, entry))
    r = subprocess.run([f"{sail}/bin/sail_riscv_sim", "--config", d + "/c.json", *("--trace-" + x for x in "instr gpr csr mem exception interrupt step".split()),
                        "--disable-trap-loop-detection", "--inst-limit", str(limit), d + "/a.elf"], capture_output=True, text=True)
    return r.stdout, r.stderr


def cases(text):
    """the trace as cosim's cases"""
    x = [0] * 32; c = {"mstatus": 0x1800, "mie": 0, "mtvec": 0, "mepc": 0, "mcause": 0, "mscratch": 0}; out = []; prev = None
    view = lambda pc: dict(pc=pc, x=list(x), mie=c["mstatus"] >> 3 & 1, mpie=c["mstatus"] >> 7 & 1, msie=c["mie"] >> 3 & 1, mtie=c["mie"] >> 7 & 1, meie=c["mie"] >> 11 & 1,
                           mtvec=c["mtvec"], mepc=c["mepc"], mcause=c["mcause"], mscratch=c["mscratch"])
    for b in text.split("\n\n"):
        irq = re.search(r"[Ii]nterrupt", b) and not re.search(r"^\[\d+\]", b, re.M); m = re.search(r"^\[\d+\] \[M\]: 0x(\w+) \(0x(\w+)\)", b, re.M)
        if not m and not irq:
            if "fetch-access-fault" in b:                     # the last instruction went to an address without memory; the model has no such trap
                val = {q[1]: int(q[2], 16) for q in re.finditer(r"^CSR (\w+) \(0x\w+\) <- 0x(\w+)", b, re.M)}
                if prev: k, a, h, l, ld, bus = prev; out.append((k, a, h, l, ld, dict(view(val["mepc"]), bus=bus)))
                c.update((n, v) for n, v in val.items() if n in c); prev = None
            continue
        val = {q[1]: int(q[2], 16) for q in re.finditer(r"^CSR (\w+) \(0x\w+\) <- 0x(\w+)", b, re.M)}
        if irq:
            pc = val["mepc"]
            if prev: k, a, h, l, ld, bus = prev; out.append((k, a, h, l, ld, dict(view(pc), bus=bus)))
            a = view(pc); c.update((n, v) for n, v in val.items() if n in c); prev = (1, a, val["mcause"] & 15, 0, 0, [0, 0, 0, 0]); continue
        if m:
            pc = int(m[1], 16)
            if prev: k, a, h, l, ld, bus = prev; out.append((k, a, h, l, ld, dict(view(pc), bus=bus)))
            w = int(m[2], 16); a = view(pc); ld, bus = 0, [0, 0, 0, 0]
        for q in re.finditer(r"^mem\[([RW]),0x(\w+)\] (?:->|<-) 0x(\w+)", b, re.M):
            ad, v, n = int(q[2], 16), int(q[3], 16), len(q[3]) // 2; lo = ad & 3
            if q[1] == "R": ld = v << 8 * lo; bus = [1, ad >> 2, 15, 0]
            else: bus = [2, ad >> 2, (1 << n) - 1 << lo, v << 8 * lo]
        for q in re.finditer(r"^x(\d+) <- 0x(\w+)", b, re.M):
            x[int(q[1])] = int(q[2], 16)
            if w & 0x7f == 0x73 and w >> 20 == 0x344: ld = x[int(q[1])]         # what is pending is the platform's; the model is given it
        c.update((n, v) for n, v in val.items() if n in c)
        prev = (0, a, w & 0xffff, w >> 16, ld, bus)
    return out


w4 = lambda *ws: b"".join(struct.pack("<I", w) for w in ws)
li = lambda r, v: w4((v + 0x800 >> 12 & 0xfffff) << 12 | r << 7 | 0x37, (v & 0xfff) << 20 | r << 15 | r << 7 | 0x13)
AT, VEC = 0x10000, 0x400
HANDLER = lambda step: w4(0x00802f83, step << 20 | 31 << 15 | 31 << 7 | 0x13, 0x01f02423, 0x000f8067)        # lw x31,8(x0); addi x31,x31,step; sw x31,8(x0); jr x31
SET = w4(0x40000f93, 0x305f9073)                                                                             # mtvec = 0x400
fill = lambda rnd: b"".join(li(r, rnd.getrandbits(32)) for r in range(1, 32))


def randomly(sail, d, rnd, irq):
    """a random program, the trap handler going on somewhere else in it; irq: the software and timer interrupts are pending and may be enabled"""
    code = b"".join(struct.pack("<H", h) for h in cosim.program(rnd, 1 << 13)[:1 << 13])
    on = li(10, CLINT) + li(11, 1) + w4(0x00b52023) + li(12, rnd.choice([8, 0x80, 0x88])) + w4(0x30461073, 0x30046073) if irq else b""
    t, err = run(sail, d, [(8, w4(AT + 2 * rnd.randrange(3000))), (VEC, HANDLER(70)), (0x1000, SET + fill(rnd) + li(31, AT) + on + w4(0x000f8067)), (AT, code)], 0x1000, 400)
    k = cases(t)
    if len(k) < 60: raise SystemExit(f"{len(k)} steps: {t[-800:]} {err[-800:]}")
    return k


def arithmetic(sail, d, rnd):
    """every register-register operation on every pair of special values"""
    V = [0, 1, 2, 31, 32, 0x7fffffff, 0x80000000, 0x80000001, 0xffffffff, 0xfffffffe, 0xffff, 0x12345678]; o = SET
    for a in V:
        for b in V:
            o += li(1, a) + li(2, b) + w4(*(f7 << 25 | 2 << 20 | 1 << 15 | f3 << 12 | 3 << 7 | 0x33 for f7, f3 in [(0, i) for i in range(8)] + [(32, 0), (32, 5)] + [(1, i) for i in range(8)]))
    return cases(run(sail, d, [(VEC, HANDLER(0)), (0x1000, o)], 0x1000, len(o) // 4)[0])


def compressed(sail, d, rnd):
    """each of the 49,152 compressed halfwords once, in a slot of 4 bytes that ends with an illegal one; the handler goes to the next slot"""
    out = []; every = todo = [h for h in range(1 << 16) if h & 3 != 3]; got = set()
    for size in (512, 32, 1):                                # a jump to itself or a store over the pointer ends a batch early: once more in small ones
        for i in range(0, len(todo), size):
            part = todo[i:i + size]; code = b"".join(struct.pack("<HH", h, 0) for h in part)
            t, _ = run(sail, d, [(8, w4(AT - 4)), (VEC, HANDLER(4)), (0x1000, SET + fill(rnd) + w4(0)), (AT, code)], 0x1000, 100 + 17 * size)
            for k in cases(t):
                pc = k[1]["pc"]
                if AT <= pc < AT + len(code) and not pc & 3 and k[2] == part[(pc - AT) // 4] and k[2] not in got: got.add(k[2]); out.append(k)
        todo = [h for h in todo if h not in got]
    print("compressed halfwords run:", len(got), "of", len(every)); return out


def main():
    sail, proj = sys.argv[1:3]; what = (sys.argv[3:] or ["random"])[0]; seed, n = int((sys.argv[4:] or [1])[0]), int((sys.argv[5:] or [40])[0]); rnd = random.Random(seed)
    d = tempfile.mkdtemp(); json.dump(config(sail), open(d + "/c.json", "w"))
    cs = {"random": lambda: sum((randomly(sail, d, rnd, i % 3 == 0) for i in range(n)), []), "arithmetic": lambda: arithmetic(sail, d, rnd), "compressed": lambda: compressed(sail, d, rnd)}[what]()
    print("%s, seed %d: %d differ from the model, of %d instructions, traps and interrupts" % (what, seed, *cosim.compare(cs, proj, known)))


def known(w, h, a, row, b):
    at = set(row[::3]); op, f3, csr = w & 127, w >> 12 & 7, w >> 20
    if op == 0x73 and f3 & 3 and csr == 0x342 and at == {8}: return "mcause (WLRL) refuses a code that is no cause"
    if op == 0x73 and f3 & 3 and csr in cosim.COUNT and at == {10 + (w >> 7 & 31)}: return "the value read from a counter (the model has none)"
    if op == 0x73 and f3 & 3 and csr not in (0x300, 0x304, 0x305, 0x341, 0x342, 0x344, 0x340) and not cosim.READS_0(csr): return "a CSR that Sail has and the model does not"
    if op == 0x73 and f3 & 3 and csr == 0x343: return "mtval holds an address in Sail's machine, 0 in the model (P 3.1.16 allows both)"
    if op == 0x73 and f3 & 3 and cosim.READS_0(csr) and csr not in (0x310, 0xf11, 0xf12, 0xf13, 0xf14, 0xf15): return "PMP and event counter registers: absent or in use in this Sail machine, read 0 in the model"
    if b["mcause"] in (1, 5, 7) and 0 in at and b["pc"] == b["mtvec"]: return "a memory that faults (the timer's region)"
    return None


if __name__ == "__main__": main()
