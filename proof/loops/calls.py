# SPDX-License-Identifier: MIT
"""Emit the straight-line return path once, then specialise it at direct calls."""


def discover(insns, entry, exit_pc, contract):
    by_pc = {i.pc: i for i in insns}
    incoming = [i for i in insns if i.op == "jal" and int(i.args[-1], 16) == entry]
    calls = [i for i in incoming if i.args[0] in ("x0", "x1")]
    if not calls:
        raise ValueError(f"no direct calls to {entry:#x}")
    tail = []
    pc = exit_pc
    for op in contract["tail"]:
        ins = by_pc.get(pc)
        if not ins or ins.op != op:
            raise ValueError(f"expected {op} at {pc:#x}")
        tail.append(ins)
        pc += len(ins.raw)
    if not tail or tail[-1].args != ["x1"] or tail[-1].op != "jr":
        raise ValueError("expected a return through x1")
    return calls, tail


def emit(calls, tail, contract, span, unfold, literal):
    cmd = contract.get("provider") == "room"
    size = len(tail)
    delay = "68" if cmd else "delay"
    bound = f"{delay} + {span} * gap + {span} * gap"
    request = ""
    store = ""
    if cmd and int(contract.get("store", "0"), 0) != 0x80003000:
        raise ValueError("command call needs its store contract")
    if "store" in contract:
        address = int(contract["store"], 0)
        if [i.op for i in tail].count("sw") != 1:
            raise ValueError("expected one store")
        ix = next(k for k, i in enumerate(tail) if i.op == "sw")
        at = "(suc " * ix + "j" + ")" * ix
        request = f"  pub request : access tail (s {at}) ≡ store {address} 4 (word % W)\n"
        store = "         ; request = grind only (arg, out.arg, out.pc, " + ", ".join(
            name for k in range(ix) for name in (f"d{k}", f"p{k+1}")) + ")\n"
    last = "(suc " * size + "j" + ")" * size
    lines = [f"""
unfoldable pub tail : ℕ → ℕ
tail i = {literal(tail)}

pub record TailFlow (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub advance : (j : ℕ) → Out s j → (k : ℕ) → j ≤ k → k < j + {size}
      → defined tail (s k) ≡ true → s (suc k) ≡ step tail (s k) (ld k)
  pub pace : (j : ℕ) → Out s j → (k : ℕ) → j ≤ k → k < j + {size}
      → defined tail (s k) ≡ true → (t k < t (suc k)) × (t (suc k) ≤ t k + gap)

pub record Returned (s : ℕ → Cpu) (t : ℕ → ℕ) (word ra bound : ℕ) : Type 0 where
  pub j : ℕ
  pub exit : Out s j
{request}  pub resumed : (s {last}).pc ≡ ra
  pub by : t {last} ≤ bound

finish : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap word ra start bound : ℕ)
    → TailFlow s ld t gap → (s 0).x 1 ≡ ra → (s 0).x 10 ≡ word
    → ra % W / 2 * 2 ≡ ra → t 0 ≤ start + gap
    → (j : ℕ) → Out s j → t j ≤ t 0 + bound
    → Returned s t word ra (start + bound + {size+1} * gap)
{unfold.replace("active code", "tail")}finish s ld t gap word ra start bound f link arg even pace j out bytime ="""]
    ix = "j"
    facts = ["out.pc", "out.link", "link", "even"]
    ticks = ["pace", "bytime"]
    for k in range(size):
        pc = f"p{k}" if k else "out.pc"
        args = f"j out {ix} (omega) (omega) (grind only ({pc}))"
        lines.append(f"  let d{k} = f.advance {args} in")
        lines.append(f"  let t{k} = f.pace {args} in")
        ticks.append(f"t{k}.1")
        facts.append(f"d{k}")
        ix = f"(suc {ix})"
        if k + 1 < size:
            lines.append(f"  let p{k+1} : (s {ix}).pc ≡ {tail[k+1].pc} = grind only ({', '.join(facts)}) in")
            facts.append(f"p{k+1}")
    lines.append(f"""  record {{ j = j; exit = out
{store}         ; resumed = grind only ({', '.join(facts)})
         ; by = grind only ({', '.join(ticks)}) }}
""")
    env = """(σ : ℕ → ℕ) (xs : ℕ → ℕ → ℕ) → ResetThenRun σ xs → (space : ℕ → ℕ)""" if cmd else "(delay : ℕ)"
    address = int(contract["address"], 0)
    premises = f"""Quiet σ xs (t 0)
    → ((j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {address} 4 → Fifo σ xs space (t 0) (t j))
    → ((j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {address} 4 → ld j ≡ space (t j))""" if cmd else "Ready s ld t delay"
    args = "σ xs rr space" if cmd else "delay"
    evidence = "quiet fifo bus" if cmd else "ready"
    apply = "hardware σ xs rr s ld t space gap" if cmd else "progress s ld t gap delay"
    for call in calls:
        pc = call.pc
        inherited = call.args[0] == "x0"
        ra = "(c.x 1)" if inherited else str(pc + len(call.raw))
        requires = "c.x 1 % W / 2 * 2 ≡ c.x 1 → " if inherited else ""
        extra = "aligned " if inherited else ""
        even = "aligned" if inherited else "refl"
        name = f"jal{pc:x}"
        lines.append(f"""
unfoldable pub {name} : ℕ → ℕ
{name} i = {literal([call])}

pub call{pc:x} : {env}
    → (c : Cpu) (start : ℕ) (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ)
    → c.pc ≡ {pc} → c.x 0 ≡ 0 → {requires}s 0 ≡ step {name} c 0 → start < t 0 → t 0 ≤ start + gap
    → Flow code s ld t lo hi gap → TailFlow s ld t gap → {premises}
    → Returned s t (c.x 10) {ra} (start + ({bound}) + {size+1} * gap)
{unfold.replace("active code", name)}call{pc:x} {args} c start s ld t gap pc x {extra}d later pace f tailflow {evidence} =
  let w = {apply} f (grind only (d, pc)) (grind only (d, pc, x)) {evidence} in
  finish s ld t gap (c.x 10) {ra} start ({bound}) tailflow
    (grind only (d, pc)) (grind only (d, pc)) {even} pace w.index w.reached (grind only (w.by))
""")
    return "\n".join(lines)


def delivery(tail, contract, span, unfold):
    """Stop ISA advancement at the store. Its ACK must follow from the port."""
    if [i.op for i in tail] != ["lui", "sw", "jr"]:
        raise ValueError("expected command address setup, store and return")
    status = int(contract["address"], 0)
    target = int(contract["store"], 0)
    steps = 2 * span + 1
    return f"""
pub record Sent (σ : ℕ → ℕ) (xs : ℕ → ℕ → ℕ) (p : Port)
    (s : ℕ → Cpu) (t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub j : ℕ
  pub exit : Out s j
  pub request : access tail (s (suc j)) ≡ store {target} 4 ((s 0).x 10 % W)
  pub issued : t (suc j) ≤ t 0 + 68 + {steps} * gap
  pub delivery : Delivery σ xs p (t (suc j)) ((s 0).x 10 % W)
  pub ack-by : suc delivery.receipt.k ≤ t 0 + 137 + {steps} * gap
  pub taken-by : delivery.clock ≤ t 0 + 4488 + {steps} * gap

pub send : (σ : ℕ → ℕ) (xs : ℕ → ℕ → ℕ) → ResetThenRun σ xs → (p : Port)
    → (s : ℕ → Cpu) (ld t space : ℕ → ℕ) (gap : ℕ)
    → Flow code s ld t lo hi gap → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → Quiet σ xs (t 0)
    → ((j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {status} 4 → Fifo σ xs space (t 0) (t j))
    → ((j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {status} 4 → ld j ≡ space (t j))
    → ((j : ℕ) → Out s j → defined tail (s j) ≡ true → s (suc j) ≡ step tail (s j) (ld j))
    → ((j : ℕ) → Out s j → (t j < t (suc j)) × (t (suc j) ≤ t j + gap))
    → ((j w : ℕ) → Out s j → access tail (s (suc j)) ≡ store {target} 4 w
       → Presented σ xs p (t (suc j)) w)
    → Sent σ xs p s t gap
{unfold.replace("active code", "tail")}send σ xs rr p s ld t space gap f pc x quiet fifo bus advance pace present =
  let e = hardware σ xs rr s ld t space gap f pc x quiet fifo bus in
  let d = advance e.index e.reached (grind only (e.reached.pc)) in
  let req : access tail (s (suc e.index)) ≡ store {target} 4 ((s 0).x 10 % W) =
        grind only (d, e.reached.pc, e.reached.arg) in
  let sent = deliver σ xs rr p (t (suc e.index)) ((s 0).x 10 % W)
        (present e.index ((s 0).x 10 % W) e.reached req) in
  let issued : t (suc e.index) ≤ t 0 + 68 + {steps} * gap =
        grind only (e.by, (pace e.index e.reached).1) in
  record {{ j = e.index; exit = e.reached; request = req; issued = issued; delivery = sent
         ; ack-by = grind only (issued, sent.receipt.by); taken-by = grind only (issued, sent.by) }}
"""
