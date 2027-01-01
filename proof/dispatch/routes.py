# SPDX-License-Identifier: MIT
"""Finite instruction routes crossing function boundaries."""
from generate import HEADER, UNFOLD, literal, steps
from verify_bytes import verify


def route(parts, image):
    lines = [HEADER.replace("from core.Wait use Visit, Exit, wait", "from core.Window use Window")]
    body = []
    code = "0"
    spans = []
    for n, block in enumerate(parts):
        name = f"piece{n}"
        start, end = block[0].pc, block[-1].pc+len(block[-1].raw)
        if any(a < end and b > start for a, b in spans):
            raise ValueError("overlapping code pieces")
        spans.append((start, end))
        source = f"unfoldable pub {name} : ℕ → ℕ\n{name} i = {literal(block)}\n"
        verify("\n"+source, image, start, end, name)
        lines.append(source)
        body.extend(block)
    for n, (_, end) in sorted(enumerate(spans), key=lambda item: item[1], reverse=True):
        code = f"cond (ltb i {end//2}) (piece{n} i) ({code})"
    lines.append(f"unfoldable pub code : ℕ → ℕ\ncode i = {code}\n")
    unfold = UNFOLD.replace("active code", "code " + " ".join(f"piece{i}" for i in range(len(parts))))
    return lines, body, unfold


def restore(insns, image, out):
    def body(symbol):
        return [i for i in insns if i.symbol == symbol]

    sleep = body("soc_wfi")
    get = body("ble_npl_eventq_get")
    index, = [k+1 for k, i in enumerate(get) if i.op == "jal" and i.args == ["x1", f"{sleep[0].pc:x}"]]
    resume = get[index:index+2]
    csr = body("soc_irq_restore")
    lines, path, unfold = route([sleep, resume, csr[:3]], image)
    if len(path) != 7 or path[0].raw.hex() != "73005010":
        raise ValueError("changed WFI path")
    lines.append(f"""
pub record Restored (s : ℕ → Cpu) (t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub slot : access code (s 2) ≡ load (((s 0).x 2 + 12) % W) 4
  pub pc : (s 7).pc ≡ {csr[3].pc}
  pub enabled : (s 7).mie ≡ true
  pub external : (s 7).meie ≡ (s 0).meie
  pub by : t 7 ≤ t 0 + 7 * gap

pub restore : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Window code s ld t 7 gap
    → (s 0).pc ≡ {sleep[0].pc} → (s 0).x 0 ≡ 0 → (s 0).x 1 ≡ {resume[0].pc}
    → (s 0).x 2 % 4 ≡ 0 → ld 2 ≡ 8 → Restored s t gap
{unfold.rstrip()} Rv32.csr_read Rv32.csr_write
restore s ld t gap f pc x link aligned saved =""")
    _, why, pace = steps(lines, path, "0", ["pc", "x", "link", "aligned", "saved"], None,
                         {4: {0: 0, 10: 8}})
    lines.append(f"""  let kept : (s 4).meie ≡ (s 0).meie = grind only (pc, link, aligned, d0, p1, d1, p2, d2, p3, d3) in
  record {{ slot = grind only (pc, link, d0, p1, d1, p2)
         ; pc = grind only ({why})
         ; enabled = grind only ({why})
         ; external = grind only (kept, {why})
         ; by = grind only ({pace}) }}""")
    (out / "Restore.antt").write_text("\n".join(lines)+"\n")
    return [i.pc for i in path]


def notify(insns, image, out, event, queue):
    def body(name):
        return [i for i in insns if i.symbol == name]

    isr = body("otrcp_isr")
    radio = body("otrcp_radio_isr")[0].pc
    pos, = [k+1 for k, i in enumerate(isr) if i.op == "jal" and i.args == ["x1", f"{radio:x}"]]
    put = body("ble_npl_eventq_put")[0].pc
    segments = [isr[pos:pos+12], body("otrcp_kick"), body("ble_ll_event_add")]
    lines, path, unfold = route(segments, image)
    lines.insert(1, "from Prim.Native.Nat use bit_xor")
    if list(map(len, segments)) != [12, 3, 4]:
        raise ValueError("changed mailbox ISR")
    lines.append(f"""
abbrev pub mask : (ℕ → Cpu) → ℕ
mask s = bit_and 786432 ((s 0).x 8)

pub record Request (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub enable : access code (s 4) ≡ load 2147483652 4
  pub disable : access code (s 7) ≡ store 2147483652 4
        (bit_and (bit_xor (mask s) 4294967295) (ld 4) % W)
  pub pc : (s 19).pc ≡ {put}
  pub queue : (s 19).x 10 ≡ {queue}
  pub event : (s 19).x 11 ≡ {event}
  pub by : t 19 ≤ t 0 + 19 * gap

pub notify : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Window code s ld t 19 gap
    → (s 0).pc ≡ {path[0].pc} → (s 0).x 0 ≡ 0 → (s 0).x 2 % 4 ≡ 0
    → eqb (mask s) 0 ≡ false → Request s ld t gap
{unfold}notify s ld t gap f pc x aligned work =""")
    sp = "(s 0).x 2"
    _, why, pace = steps(lines, path, "0", ["pc", "x", "aligned", "work"], None,
                         {4: {0: 0, 2: sp, 14: 2147483648, 15: "mask s"},
                          8: {0: 0, 2: sp}, 12: {0: 0}, 15: {0: 0, 10: event}}, ("aligned",))
    lines.append(f"""  record {{ enable = grind only (p4, at4x14)
         ; disable = grind only (p4, at4x14, at4x15, d4, p5, d5, p6, d6, p7)
         ; pc = grind only ({why}); queue = grind only ({why}); event = grind only ({why})
         ; by = grind only ({pace}) }}""")
    (out / "Notify.antt").write_text("\n".join(lines)+"\n")
    return [i.pc for i in path] + [put]


def requeue(insns, image, out, event, queue):
    def body(name):
        return [i for i in insns if i.symbol == name]

    uart = body("uart_process")
    parser = body("otNcpHdlcReceive")[0].pc
    pos, = [k+1 for k, i in enumerate(uart) if i.op == "jal" and i.args == ["x1", f"{parser:x}"]]
    put = body("ble_npl_eventq_put")[0].pc
    lines, path, unfold = route([uart[pos:pos+1], body("otrcp_kick"), body("ble_ll_event_add")], image)
    if len(path) != 8:
        raise ValueError("changed parser continuation")
    lines.append(f"""
pub record Request (s : ℕ → Cpu) (t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub pc : (s 8).pc ≡ {put}
  pub queue : (s 8).x 10 ≡ {queue}
  pub event : (s 8).x 11 ≡ {event}
  pub by : t 8 ≤ t 0 + 8 * gap

pub again : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Window code s ld t 8 gap
    → (s 0).pc ≡ {path[0].pc} → (s 0).x 0 ≡ 0 → Request s t gap
{unfold}again s ld t gap f pc x =""")
    _, why, pace = steps(lines, path, "0", ["pc", "x"], None, {4: {0: 0, 10: event}})
    lines.append(f"""  record {{ pc = grind only ({why}); queue = grind only ({why})
         ; event = grind only ({why}); by = grind only ({pace}) }}""")
    (out / "Requeue.antt").write_text("\n".join(lines)+"\n")
    return dict(call=uart[pos-1].pc, parser=parser, route=[i.pc for i in path]+[put])
