# The core implements the instruction set

A proof that one core of `../cores`, `min_strict`, runs RISC-V programs as the instruction set says: RV32IMC with machine mode, for every
program, every clock and every timing of the buses and interrupt lines. It is about the netlist that Yosys reads from the Verilog, and it is
checked by AnTT, the proof assistant of [Rattle](https://github.com/anthropics/rattle). There are no axioms.

- What is proved, exactly: "The theorem"
- What it takes for granted: "Assumed" and "Trusted"
- What it leaves out: "Left out" and "Not said"
- Running it: "Running it"

Marks used below: **proved** (AnTT's kernel), **tested** (simulation), **read** (against the manuals). U is Volume I
(unprivileged) and P Volume II (privileged) of the RISC-V manuals of 8 May 2025; the numbers are their sections.

## The theorem

In plain words. Read the program counter, the 32 registers and the machine-mode CSRs off the core's registers before and after any clock.
Then the clock has done to them

- nothing, or
- exactly what the instruction set says for the instruction at the program counter, or for its trap, or
- has taken an interrupt in front of that instruction,

and the core's own signals say which. This holds for every program, any register contents at power-up, any bus delays and any interrupts, on
every clock after the first. Multiplication, division, compressed instructions and every trap are included. Two kinds of instruction are not:
see "Left out".

"What the instruction set says" is `src/Rv32.antt`: `step`, a total function written by hand, with the manuals' section numbers
beside it. In AnTT the theorem is the following (`src/Implements.antt`, `src/Theorem.antt`; `E n` gives the value of every wire of the
core on clock n, `look` reads the state off the core, `m` is the code memory by halfwords):

    data Ev = still | one ℕ | taken ℕ
    does m still c = c;  does m (one ld) c = step m c ld;  does m (taken k) c = interrupt c k

    Implements S I view ev Ok In = (s : ℕ → S) (i : ℕ → I) (m : ℕ → ℕ) → Ok s i m → (n : ℕ) → In m (view (s (suc n)))
        → view (s (suc (suc n))) ≡ does m (ev (s (suc n)) (i (suc n))) (view (s (suc n)))

    implements : Implements (ℕ → ℕ) ℕ look (λ E _. event E) (λ E _ m. Runs E m) (λ m c. defined m c ≡ true)

There is no flushing and no shadow state: an instruction changes the registers, the CSRs and the program order on the one clock on which it
leaves the execute stage, and nothing younger has changed anything by then. `pc` is the address of the oldest instruction that has not
retired.

Ten statements stand beside it:

| name | says |
|---|---|
| `runs` | `implements` with a smaller exclusion: only the compressed encodings `reserved` (below), so it says more |
| `other-clocks` | a clock on which nothing retires or traps changes nothing, or takes an interrupt; for any program, nothing left out |
| `starts` | after the clock with reset up the program is at the reset address, with interrupts off |
| `interrupts-first` | an interrupt that is taken is enabled and pending on that very clock, and is the first in the manual's order (P 3.1.9) |
| `one-more-at-most` | once there is an interrupt to take, at most one more instruction retires before it |
| `requests` | the requests on the data bus are those of the program's loads and stores, each once and in order, and at most one load still waiting; up to the first `reserved` encoding the program reaches |
| `own-answer` | a load retires on the clock on which the memory answers its own request; not claimed where a `reserved` encoding stands |
| `stands`, `ends`, `idle-at-first` | a request stays as it is until it is answered, ends with the answer, and none is there after reset |

### Assumed

`Around` in `src/Theorem.antt`, five lines, says what the core's surroundings must do:

1. reset is up on the first clock and never again;
2. the reset address is even;
3. code memory, whenever it answers a read, answers with the word at that address, and its contents never change: no self-modifying code, no
   loading of a program while the core runs;
4. code memory holds 16 bits at each halfword address.

(Reset takes two of the lines.) Everything else is free on every clock: when either bus answers, what the data bus answers, both bus error
lines, the interrupt lines, every value the Verilog leaves undefined, and the registers before the first clock.

### Trusted

- **`Rv32.antt` is RISC-V.** It was **read** against the manuals, and **tested** against the official Sail model (below).
- **The names are the wires one takes them for.** `look` (in `src/Core.antt`), `event` and `Around` (`src/Theorem.antt`), `seen`, `asks` and
  `owed` (`src/Bus.antt`), `fire`, `exc`, `intr`, `pc` (`src/Alu.antt`) name nodes of the netlist. They are part of the statement: read them.
- **Yosys**, which turns the Verilog into a circuit (`mknet.sh`, `wrap.v`).
- **The way from the circuit to an AnTT term**: `btor2.py`, `Core` in `cnet.py`, and the lines of `prove.py` that write `Net.antt` (the nodes, the
  registers, their names) and, in `Regs.antt`, the 32 registers as one table; about 300 lines of Python in all. `btor2.py NET.btor` tests the first against a direct interpreter.
- **AnTT's kernel**, with its built-in arithmetic on numerals (the extension `nat`). `prove.sh` has everything rechecked from a fresh cache by
  the second kernel, `antt-core --kernel proved`. AnTT is a research preview, and its README lists known holes.
- **What comes after**: that an FPGA tool builds what the Verilog says. `../cores/wrapper.v` is outside the theorem too.

Not trusted: the SAT solver, its certificates, the invariants (`spec_nodes.py`), and the rest of `prove.py`. The kernel checks what comes of them, and a
mistake there can only make a proof fail.

### Left out

`implements` says nothing about the clock on which one of these retires (`defined`, in `src/Rv32.antt`):

- **Compressed encodings to which the manual gives no meaning** on RV32IMC: 20,328 halfwords. On most of them the core traps, as the model
  does, and `runs` covers those; the 1,896 on which it does not are `reserved`:

  | encoding | the manual |
  |---|---|
  | `c.addi4spn` with immediate 0, except the halfword 0, which is illegal and traps | reserved, U 27.5.2 |
  | `c.lui`, `c.addi16sp` with immediate 0 | reserved, U 27.5.1, 27.5.2 |
  | `c.slli`, `c.srli`, `c.srai` with bit 12 set | for custom extensions on RV32, U 27.5.2 |
  | `c.subw`, `c.addw` and the two encodings beside them | not on RV32, U 27.5.3 |
  | `c.lwsp` to x0, `c.jr` of x0 | reserved, U 27.3.1, 27.4 |

  HINTs (U 27.7) are not among them: they must do nothing, and the theorem covers them.
- **CSR instructions on `mcycle`, `minstret` and their upper halves.** The core has these counters (P 3.1.10) and the model does not count, so
  this is a gap of the proof, not of the manual. That they count as they should is **tested** (`cosim.py`).

### Not said

- **That the core ever gets on.** A core that did nothing for ever would satisfy the theorem. That it runs is **tested**.
- **That a load returns what was stored.** No memory is in the theorem. A store retires when its request goes out, not when it is answered;
  no later request can pass it.
- **That a pending interrupt is taken** within some time.
- Anything about the other cores, or about this configuration generated from another VexRiscv.

## Departures

Where the core differs from the manuals, or from what one might expect of them. The first one is a real departure.

| the core | the instruction set |
|---|---|
| After a CSR instruction that lets a pending interrupt through (it sets `mstatus.MIE` or a bit of `mie`), one more instruction may retire before the interrupt is taken. After `mret` none retires, but if the instruction returned to traps, its trap goes first. | The interrupt conditions are to be looked at again at once after such a write or an `mret` (P 3.1.9), so nothing should come between. **Proved** that it is never two (`one-more-at-most`). `implements` allows it: when an interrupt comes is the machine's choice there. |
| The 1,896 encodings `reserved` run as a neighbouring instruction. | Any behaviour is allowed (U 2.2). |
| A bus error is not seen: VexRiscv's bridge to Wishbone drops both error lines. | The model has no access faults either; the theorem holds whatever the error lines do. |
| Every load reads all four byte lanes. | Not the instruction set's business. It matters for device registers that change when read. |

Five more were in VexRiscv, and are repaired in this core by the fixes on the branch `csr-machine-mode-warl`: the low bits of `mepc` (P 3.1.14),
`mstatus.MPP` after `mret` (P 3.1.6.1), `sret` without supervisor mode (P 3.3.2), a write to `mip.MSIP` (P 3.1.9), and a write to a read-only
CSR by an instruction that also reads it (P 2.1). The other cores of `../cores` do not have these fixes.

Four more are options that `min_traps` does without and `min_strict` has: a writable `mcause` (P 3.1.15), causes for `ecall` and `ebreak` (P 3.3.1), a trap on a CSR that does not exist (a choice: P 2.1 leaves it open), and no interrupt
right after the instruction that turned interrupts off (P 3.1.9).

## Running it

You need, on x86-64 Linux:

- **Yosys** (0.72 was used) and **CaDiCaL** (2.1.3; it must write LRAT), from `PATH` or named by `YOSYS` and `CADICAL`; Python 3.
- **AnTT**, from a fork of Rattle that adds the proof library `sat` (a proved checker for SAT certificates, a proved bit-blaster, k-induction
  over registers):

  ```
  git init rattle && cd rattle
  git fetch --depth 1 https://github.com/davidar/rattle $(cat /path/to/sdrsoc/proof/rattle.commit)
  git checkout FETCH_HEAD
  cd antt && cargo build --release --locked -p antt -p antt-core
  ```

  This needs [rustup](https://rustup.rs) and a C compiler; expect 15 to 25 minutes and 9 GB of memory. The
  commit is the one `rattle.commit` names, which CI reads too. It is on the branch `antt-tern`; use the commit, the branch may move on.
- What `../cores/cores.py` needs to generate the core: git, a JDK and sbt (`../cores/README.md`). It does so by itself, once.

Then

```
RATTLE=path/to/rattle make proof             # in the repository's root; or: sh prove.sh OUT
RATTLE=path/to/rattle make proof-controls    # or: sh controls.sh OUT CONTROLS
```

`BIN` names the directory of `antt` and `antt-core` if they are not in `$RATTLE/antt/target/release`. `prove.sh` takes the core's generated
text from `../cores/cores.py`, and refuses any file whose sha256 is not in `../cores/manifest.json`: that hash is what the proof is about. When all is done it writes `OUT/proved.txt`: the
core, its hash and the names of the theorems.

One run, on a machine of 16 threads:

| step | what | wall | memory |
|---|---|---|---|
| `netlist` | the Verilog to a circuit | 0.6 s | 42 MB |
| `certificates` | finding and trimming 287 refutations | 58 s | 220 MB |
| `goals` | AnTT checks them, 4 at a time | 48 s | 3.0 GB each at most |
| `clauses`, `theorem` | AnTT, everything else | 7 s | 1.0 GB |
| `kernel` | the second kernel, over all of it | 241 s | 5.9 GB |

It reports `axioms: none` for all eleven theorems.

The step `goals` runs `JOBS` (4) processes at a time. With `JOBS=2` on four threads the whole took 6 minutes and never more than 6.4 GB.

### In CI

`.github/workflows/proof.yml` runs this on a hosted runner (4 threads, 16 GB) when something in `proof/` or `cores/` changes, every Monday,
and by hand. It generates the core, builds the tools at the versions above and is green only if there is a `proved.txt`, which it keeps with
`times.txt` and `kernel.txt` as the artifact `proof`. Measured on four threads of a PC limited to 15 GB:

| | |
|---|---|
| the core, nothing cached | 2 minutes |
| CaDiCaL | 1 minute |
| AnTT | 18 minutes, 7.1 GB |
| the proof | 6 minutes, 6.4 GB |

So about 30 minutes cold and 8 warm, on a machine like that. The caches go after a week without use, so the Monday run is often a cold one.
On the first of the month, or by hand with `controls` ticked, six more jobs share the negative controls.

### Negative controls

`controls.sh` breaks one thing at a time and looks whether the proof notices (`ONLY=` and `SHARD=` choose some of them): 46 changes to the core's Verilog, 36 to the model and to the
statement about the bus, and 2 to the circuit under certificates of the good one. 82 must be refused and 2 must pass: a cycle counter that
counts double, about which nothing is claimed, and a redundant guard whose loss changes nothing. All 84 came out as they should. Two
things to know when reading its output:

- A broken Verilog is refused by the solver's counterexample, a broken model or circuit by AnTT.
- `spec-count`, `spec-defined` and `spec-reserved` are refused because two definitions no longer agree, not because something false was
  derived. They show that the exclusions are tied down, no more.

### Tests

None of the theorems rests on these.

| | what | result |
|---|---|---|
| `check.sh OUT` | type-checks the model alone; makes `OUT/isa` for the next two | |
| `cosim.py NET.btor OUT/isa [clocks] [seed] [csrs]` | the model against the netlist, on random programs with random bus delays and interrupts; `csrs`: each of the 4096 CSR numbers once. Also how the counters count | six seeds of 60,000 clocks, 88,818 instructions, traps and interrupts: no difference |
| `sail_ref.py SAIL OUT/isa random\|arithmetic\|compressed` | the model against the [Sail model](https://github.com/riscv/sail-riscv), release 0.17.1 | 238,314 random steps, 3,169 of arithmetic on special values, all 49,152 compressed halfwords: no difference |
| `late_irq/run.sh` | an interrupt raised on every clock of a program: is one ever taken after the instruction that turned interrupts off? (needs Verilator) | `min_strict` never in 110,991, `stock` never in 2.8 million, `min_traps` 5,012 times in 110,695, always one instruction late |

`NET.btor` is `OUT/net/net.btor` of `prove.sh`. The two comparisons set some differences aside by name and print them: the encodings
`reserved`, the value read from a counter, and for Sail also memory that faults, CSRs that only Sail's machine has, and fields where the
manual allows both answers.

## How the proof goes

1. **Invariants.** 70 clauses about the core's registers, each a small circuit of its own (`spec_nodes.py`). 37 say that a control register is
   what decode makes of the instruction in execute; a loop writes those from the netlist. The rest are by hand: hazards and operands, the
   shifter, exceptions on their way, the pcs, fetch down to the bus, and the load that waits.
2. **A certificate for each.** Each clause is shown twice, after reset and kept by a clock, and there are 117 facts about a single clock.
   CaDiCaL refutes the negation over a circuit cut down to what it needs, and AnTT checks the refutation: 287 goals, 5.7 million hints.
   `Cut.antt` proves that a refutation of the small circuit holds for the whole one.
3. **Over clocks.** `Shift.antt`: a clause about next values is the clause about the next clock's registers. `Steps.antt`, generated, puts the
   certificates together. Seven more inductions over clocks are by hand, among them what the multiplier's and divider's registers hold after
   each place.
4. **Into the model's words.** `prove.py` writes each fact out as a lemma about named quantities (`Say.antt`), and `Mean.antt` proves that a circuit
   means what its lemma says. `Classes`, `Expand` and `Exec` equate the circuits' view of an instruction with the model's. `Core` (arithmetic,
   jumps, traps, interrupts), `Sys` (CSRs), `Mem`, `Long` (multiply, divide) and `Bus` do one class each, and `Theorem` puts them together.

The code memory is one address and its word, two constants that no node of the core uses; what holds for them holds for every address.

| files | |
|---|---|
| `src/Rv32.antt`, `Implements.antt`, `Base.antt` | the model and the form of the statement |
| `src/Cut.antt`, `Sim.antt`, `Shift.antt`, `Mean.antt`, `Cond.antt` | generic: for any netlist |
| `src/Divide.antt`, `Multiply.antt`, `Signs.antt` | the arithmetic of one place a clock, without the core |
| the other files in `src/` | this core |
| `mknet.sh`, `wrap.v`, `btor2.py`, `cnet.py` | from the Verilog to the circuit |
| `spec_nodes.py`, `prove.py` | the invariants and facts; certificates and generated modules |

A new version of the core with the same structure often needs new certificates only, which `prove.sh` finds by itself. If an invariant no
longer holds, `prove.py NET.btor OUT --only NAME --search` prints a counterexample.

## Transmit-buffer ownership

Two local checks cover the handoff between RfCat and OpenThread. They can run independently of the ISA proof.

- Run `make -C firmware rfcat-owner-test` with the native firmware build dependencies. The test links the endpoint with
  OpenThread's real claim and release functions. It simulates the registers and timer events. When the LO is away
  after a successful claim, the endpoint must release the hardware and software owners, including after a retry.
  The next claim must consult the hardware even if the previous hardware lease would have expired.
- Run `python3 proof/ownership.py` with the gateware environment and Yosys. It checks the generated SoC RTLIL
  with arbitrary initial registers and resets inactive. A write of zero to TX_OWN clears ownership on the next clock.
  A fresh claim fails if buf_idle is low. A claim with buf_idle high succeeds after eight clocks without a merged
  command and no merged command on the claim clock. The expected SAT counterexample (printed as FAIL by Yosys)
  shows why seven prior clocks are insufficient for arbitrary history.

The SAT checks trust Yosys and its solver. They start at accepted data-bus accesses and take the merged commands
and radio status as inputs. Whether a firmware store reaches that boundary and whether MegaPhy returns to idle
remain open. The checks do not establish a bound on recovery of the whole station.

## How long can channel assessment take?

Run `python3 proof/mac/check.py` with Amaranth, `amaranth_zigbee` and Yosys.
For a sibling amaranth-sdr checkout, add `../amaranth-sdr/packages/amaranth-zigbee/src`
to PYTHONPATH. The generated circuit and SAT logs stay under `proof/build/mac`.

From the first clock after an idle MacTx accepts a CSMA GO, it reaches a transmit
request or reports channel access failure within **4,492,825 clocks** (37.441 ms
rounded up at 120 MHz). With carrier sensing enabled and continuously busy it
reports failure. This assumes no reset and fixed settings of four backoffs and
exponents 3 through 5. Firmware can select other retry counts.

The five attempts allow 7, 15, 31, 31 and 31 random slots respectively.
Each slot costs 38,400 clocks. Each attempt also costs 15,360 clocks of
channel assessment and five state transitions. The proof assigns a remaining
clock budget to each phase. Yosys checks that GO establishes the bound and
that every subsequent clock either decreases the budget or finishes the
decision. It considers arbitrary register values across two consecutive
clocks. The induction argument is manual. Holding the timer register fixed
must make the check fail.

The request persists until granted. Grant takes MacTx into TX. These checks
give no deadline for a grant, sending the frame, receiving an acknowledgement
or delivering a result to firmware. The 50 ms timer in firmware/otrcp/src/radio.c
covers more than channel assessment.

## Progress across interfaces

[Progress](progress/README.md) gives conditional bounds for the Thread
command loop and service of a selected FIFO entry. The [trace checker](observe/README.md)
runs the full firmware in the joint simulator and checks command and RAM
deadlines with the same monitor. The radio status inputs are simulated.

[Linked polling proofs](loops/README.md) generate RV32 proofs for short
status waits directly from a firmware binary and its ELF. Two use the
command merge bound. Two expose the device readiness deadline as a premise.

[Bus progress](bus/README.md) covers held CPU writes to the command and
two mailbox FIFOs. The generated send goals follow a word from cmd entry
to acknowledgement and merge input under explicit service assumptions.

[Digital radio recovery](observe/PHY.md) compares repeated service
attempts on a reduced MegaPhy simulation with the compiled firmware.
It includes a separate SAT check of the receiver enable registers.

[Event dispatch](dispatch/README.md) follows the linked OpenThread callback
to its first Spinel read and bounds the receive batch. A separate SoC
check covers the FIFO read and the external interrupt signal.

[Wake and continued service](dispatch/README.md#wake-and-continued-service)
covers CPU interrupt timing, the idle return path, and two linked paths
that request a new OpenThread event.

[Callback return bounds](flow/README.md) checks linked instruction
budgets against RV32 execution and identifies which unresolved loops
and indirect calls ran while service requests waited.

[Published ring records](ring/README.md) connects a writer and a reader
through a chain of segment boundaries. Linked arithmetic checks and
CPU replay test the assumptions behind a conditional read bound.
