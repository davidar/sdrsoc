# SPDX-License-Identifier: MIT
"""Export the transitive closure of selected linked entries for kernel checking."""
import argparse
import hashlib
import json
from pathlib import Path

from bounds import decode, verify

DEFAULTS = ["ble_npl_eventq_put", "otrcp_kick", "otrcp_irq_enable",
            "_ZN2ot4Hdlc7Encoder6EncodeEh"]


def lookup(items):
    if len(items) == 1:
        k, v = items[0]
        return f"(cond (eqb i {k}) {v} 0)"
    mid = len(items)//2
    return f"(cond (ltb i {items[mid][0]}) {lookup(items[:mid])} {lookup(items[mid:])})"


def emit(image, report, names):
    if report["sha256"] != hashlib.sha256(image).hexdigest():
        raise ValueError("different firmware image")
    cost = {int(k, 16): v for k, v in report["cost"].items()}
    if "charges" in report:
        from charges import fees
        charges = fees(image, cost)
    else:
        verify(image, cost)
        charges = {}
    roots = []
    for name in names:
        matches = [int(k, 16) for k, entry in report["entries"].items() if entry["name"] == name]
        if len(matches) != 1 or matches[0] not in cost:
            raise ValueError(f"need a unique bounded text symbol for {name}")
        roots.extend(matches)
    pending = roots.copy()
    seen = set()
    words = {}
    while pending:
        pc = pending.pop()
        if pc in seen:
            continue
        seen.add(pc)
        for off in range(pc, pc+(4 if image[pc] & 3 == 3 else 2), 2):
            words[off//2] = int.from_bytes(image[off:off+2], "little")
        for path in decode(image, pc):
            pending.extend(path)
    pcs = sorted(seen)
    print(f"Exporting {len(pcs)} instructions", dict(zip(names, map(cost.get, roots))))
    extra = [(p, x, n) for (p, x), n in charges.items() if p in seen]
    toll = "0"
    for pc, x, n in sorted(extra):
        print(f"  {pc:#x} -> {x:#x} adds {n}")
        toll = f"cond (eqb pc {pc} && eqb dst {x}) {n} ({toll})"
    definition = ("unfoldable pub toll : ℕ → List ℕ → ℕ\ntoll pc [] = 0\ntoll pc (dst ∷ rest) = "+toll
                  if extra else "unfoldable pub toll : ℕ → List ℕ → ℕ\ntoll pc front = 0")
    src = f"""-- Linked image SHA256 {report['sha256']}
from Prim.Native.Nat use ℕ, ◌+◌{", suc, ◌≤◌" if extra else ""}
from native.Bool use ltb, eqb
from std.Bool use true, cond{", ◌&&◌" if extra else ""}
from std.List use List, [], ◌∷◌
from std.Path use refl, ◌≡◌
from core.Cert use good
from core.Rv32 use Cpu
from core.Isa use Follows, Run, Return, Sites, resume

unfoldable pub code : ℕ → ℕ
code i = {lookup(sorted(words.items()))}

unfoldable pub cost : ℕ → ℕ
cost i = {lookup([(pc, cost[pc]) for pc in pcs])}

unfoldable pub pcs : List ℕ
pcs = {' ∷ '.join(map(str, pcs))} ∷ []

{definition}

pub checked : good code cost toll pcs pcs ≡ true
unfolding toll good pcs core.Rv32.legal core.Rv32.is_alu core.Rv32.fetch code core.Rv32.expand core.Rv32.r_type core.Cert.closed cost core.Rank.sum core.Base.elem core.Rv32.imm_j core.Rv32.i_type core.Rv32.sw_type core.Rv32.b_type core.Rv32.imm_b core.Rv32.j_type core.Rv32.reads_0 core.Rv32.is_base core.Rv32.counter
checked = refl

"""
    for pc in pcs:
        src += f"""
pub follows{pc} : Follows code {pc}
unfolding code core.Isa.target core.Rv32.step core.Rv32.fetch core.Rv32.expand
  core.Rv32.r_type core.Rv32.i_type core.Rv32.sw_type core.Rv32.j_type core.Rv32.b_type
  core.Rv32.legal core.Rv32.exec core.Rv32.is_alu core.Rv32.is_base core.Rv32.reads_0
  core.Rv32.imm_b core.Rv32.imm_j core.Rv32.set core.Base.elem core.Rv32.counter
follows{pc} c ld at aligned = grind only (at, aligned) steps 12500000
"""
    bundle = "refl"
    for pc in reversed(pcs):
        bundle = f"(follows{pc}, {bundle})"
    src += f"""
pub sites : Sites code pcs
unfolding Sites pcs
sites = {bundle}

pub returns : (s : ℕ → Cpu) (t : ℕ → ℕ) (stack : ℕ → List ℕ) (ra gap root : ℕ)
    → core.Base.elem root pcs ≡ true → stack 0 ≡ root ∷ [] → (s 0).pc ≡ root
    → ((j pc : ℕ) (tail : List ℕ) → stack j ≡ pc ∷ tail → (s j).pc ≡ pc
       → Run code s t stack ra gap j pc tail)
"""
    if extra:
        src += """    → (left : ℕ → ℕ) → ((j pc : ℕ) (tail : List ℕ) → stack j ≡ pc ∷ tail → (s j).pc ≡ pc
        → left (suc j) + toll pc (core.Isa.path code (s j) pc) ≤ left j)
    → Return s t ra (cost root + left 0) gap
returns = resume code cost toll pcs checked sites
"""
    else:
        src += """    → Return s t ra (cost root + 0) gap
unfolding toll
returns s t stack ra gap root inside start entry run =
    resume code cost toll pcs checked sites s t stack ra gap root inside start entry run (λ j. 0)
      (λ j pc tail at here. omega)
"""
    return src


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("symbols", nargs="*")
    args = parser.parse_args()
    args.output.write_text(emit(args.image.read_bytes(), json.loads(args.report.read_text()),
                                args.symbols or DEFAULTS))
