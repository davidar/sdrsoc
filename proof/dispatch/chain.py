# SPDX-License-Identifier: MIT
"""Compose direct call prefixes with a receive batch on one instruction trace."""
from generate import HEADER, UNFOLD, literal, steps
from verify_bytes import verify


def prefix(insns, symbol, target):
    body = [i for i in insns if i.symbol == symbol]
    for n, ins in enumerate(body):
        if n and body[n-1].pc + len(body[n-1].raw) != ins.pc:
            raise ValueError(f"gap before {ins.pc:#x}")
        if ins.op == "jal":
            if ins.args != ["x1", f"{target:x}"]:
                raise ValueError(f"unexpected call at {ins.pc:#x}")
            return body[:n+1]
    raise ValueError(f"no call from {symbol}")


def emit(body, target, cuts):
    lo = body[0].pc
    hi = body[-1].pc + len(body[-1].raw)
    lines = [HEADER.replace("from core.Wait use Visit, Exit, wait", ""), f"""
unfoldable pub code : ℕ → ℕ
code i = {literal(body)}
abbrev pub lo : ℕ
lo = {lo}
abbrev pub hi : ℕ
hi = {hi}

pub advance : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → (s 0).x 2 % 4 ≡ 0
    → ((s {len(body)}).pc ≡ {target}) × (((s {len(body)}).x 0 ≡ 0) ×
        (((s {len(body)}).x 2 % 4 ≡ 0) × (t {len(body)} ≤ t 0 + {len(body)} * gap)))
{UNFOLD}advance s ld t gap f pc x aligned =
  let init : active s lo hi 0 ≡ true = refl in"""]
    _, why, pace = steps(lines, body, "0", ["pc", "x", "aligned"], "init", cuts, ("aligned",))
    lines.append(f"""  (grind only ({why}), (grind only ({why}), (grind only ({why}), grind only ({pace}))))""")
    return "\n".join(lines) + "\n"


def chain(insns, image, out, target):
    stack = {0: 0, 2: "((s 0).x 2 + 4294967280) % W"}
    drivers = prefix(insns, "otSysProcessDrivers", target)
    event = prefix(insns, "ot_run", drivers[0].pc)
    if (len(event), len(drivers)) != (9, 6):
        raise ValueError("changed callback layout")
    sites = []
    for name, body, cuts in [("Driver", drivers, {3: stack}),
                             ("Callback", event, {4: stack, 7: {**stack, 15: 0x80009000}})]:
        source = emit(body, target, cuts)
        target = body[0].pc
        end = body[-1].pc + len(body[-1].raw)
        verify(source, image, target, end)
        (out / (name + ".antt")).write_text(source)
        sites.append(dict(symbol=body[0].symbol, entry=hex(target), end=hex(end)))
    return sites


def dispatcher(insns, image, out, target, event):
    """Follow the non-null return from eventq_get and the indirect callback."""
    task = [i for i in insns if i.symbol == "ble_ll_task"]
    get = next(i.pc for i in insns if i.symbol == "ble_npl_eventq_get")
    pos, = [i+1 for i, op in enumerate(task) if op.op == "jal" and int(op.args[-1], 16) == get]
    invoke = [i for i in insns if i.symbol == "ble_npl_event_run"]
    call, = [i for i in task[pos:] if i.op == "jal" and int(i.args[-1], 16) == invoke[0].pc]
    picked = task[pos:task.index(call)+1]
    if len(invoke) != 2 or not picked or picked[0].op != "bnez":
        raise ValueError("changed dispatch layout")
    sites = []
    for name, body, path, to, extra, result in [
            ("Pick", picked, [picked[0], call], invoke[0].pc, "", f"(s 2).x 10 ≡ {event}"),
            ("Invoke", invoke, invoke, target, f" → ld 0 ≡ {target}", f"access code (s 0) ≡ load {event+4} 4")]:
        lo, hi = body[0].pc, body[-1].pc + len(body[-1].raw)
        lines = [HEADER.replace("from core.Wait use Visit, Exit, wait", ""), f"""
unfoldable pub code : ℕ → ℕ
code i = {literal(body)}
abbrev pub lo : ℕ
lo = {lo}
abbrev pub hi : ℕ
hi = {hi}
abbrev pub event : ℕ
event = {event}

pub advance : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → (s 0).x 2 % 4 ≡ 0 → (s 0).x 10 ≡ event{extra}
    → ((s 2).pc ≡ {to}) × (((s 2).x 0 ≡ 0) ×
        (((s 2).x 2 % 4 ≡ 0) × ((t 2 ≤ t 0 + 2 * gap) × ({result}))))
{UNFOLD}advance s ld t gap f pc x aligned arg{' fn' if extra else ''} =
  let init : active s lo hi 0 ≡ true = refl in"""]
        facts = ["pc", "x", "aligned", "arg"] + (["fn"] if extra else [])
        _, why, pace = steps(lines, path, "0", facts, "init")
        lines.append(f"""  (grind only ({why}), (grind only ({why}), (grind only ({why}),
      (grind only ({pace}), grind only ({why})))))""")
        source = "\n".join(lines) + "\n"
        verify(source, image, lo, hi)
        (out / (name + ".antt")).write_text(source)
        sites.append(dict(symbol=body[0].symbol, entry=hex(lo), end=hex(hi)))
    return sites


def observations(insns, sites, queue):
    """Record the PCs the replay adapter needs, checked against this compiler layout."""
    def body(name):
        return [i for i in insns if i.symbol == name]

    def site(name, offset, op, args):
        code = body(name)
        ins, = [i for i in code if i.pc == code[0].pc + offset]
        if (ins.op, ins.args) != (op, args):
            raise ValueError(f"unexpected queue observation at {ins.pc:#x}")
        return ins.pc

    regions = {s["symbol"]: [i.pc for i in body(s["symbol"])
                            if int(s["entry"], 16) <= i.pc < int(s["end"], 16)] for s in sites}
    pick = regions["ble_ll_task"]
    rx = body("uart_process")
    path = [pick[0], pick[-1]] + regions["ble_npl_event_run"] + regions["ot_run"] + regions["otSysProcessDrivers"]
    path += [i.pc for i in rx[:8]]
    if len(path) != 27:
        raise ValueError("unexpected event path")
    return dict(queue=queue, path=path, resume=body("ble_ll_task")[-1].pc,
                put=site("ble_npl_eventq_put", 16, "lbu", ["x15", "0(x8)"]),
                remove=site("ble_npl_eventq_remove", 16, "lbu", ["x15", "0(x8)"]),
                pop=site("ble_npl_eventq_get", 32, "lw", ["x9", "0(x8)"]),
                copy=[i.pc for i in rx[7:10] + rx[16:20]])
