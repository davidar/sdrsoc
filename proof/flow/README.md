# What can keep a callback from returning?

Start with the linked image. For each instruction, ask how many instructions
can run from there until a return. Count both a direct callee and the code
after the call. For a branch, take the larger cost of its two possible paths.
Leave a PC open if even one alternative needs an unknown cost.

## Local run

Use the tool paths from [NEXT](../NEXT.md), RATTLE from the
[proof setup](../README.md) and a zero-based binary with a sibling .elf.
The first command runs the whole-image scan and proves a selection. Pass
one or more exact symbol names after the binary to replace the defaults.
Keep selections small since each instruction gets a separate ISA proof.

```sh
sh proof/flow/check.sh "$SDRSOC_OTRCP_FW"
python3 -m unittest discover -s proof/flow
for run in air-irq air-irq-long; do
    python3 proof/flow/audit.py "$SDRSOC_OTRCP_FW" "proof/build/$run" \
        proof/build/dispatch.Jqi9Z36z "proof/build/$run-audit.json"
done
```

The recording arguments are local examples. Use [PHY](../observe/PHY.md)
recordings with cpu.bin and irq.trace and a matching [dispatch](../dispatch/README.md)
proof with notification sites. The scheduler uses 120000 clocks as a sample
poll deadline here. The CLI fails on incomplete calls or a failed poll check.
The report covers the notification to the first poll by a newly selected
callback. It does not check a radio reply.

## Evidence and limits

* **Static scan**. bounds.py checks objdump bytes against the image, uses
  symbol addresses from nm and cross-checks control flow with a second
  decoder. The latter classifies instruction families and assumes valid
  encodings. See bounds.json for costs by PC, entries and open edges.
  An open entry may be perfectly healthy. Even a finite counted loop
  needs evidence about how its data changes.
* **Kernel proof**. emit.py exports the transitive closure of chosen PCs,
  including both arms of each branch. The binary to halfword table and
  symbol mapping are trusted. In the generated Linked.antt, checked
  recomputes legality, successor membership and strict decrease for every
  alternative. Sites checks each PC transition against Rv32.step with
  arbitrary registers and load answers, subject to alignment.
  Rank sums the costs of pending continuations. Isa keeps their top in
  sync with the CPU and proves the caller's PC is reached. See
  core.Linked.returns in kernel.txt and its premises in Isa.Run.
* **Premises**. Fetch sees the exported halfwords throughout the call.
  No ROM is assumed to exist on the board. Each step is aligned and advances
  according to the ISA. The shadow stack is bookkeeping, pushing the next
  PC on direct calls and popping on return. At each return x1 with its low
  bit cleared must equal the saved address, including the outer caller's
  address. Proving that requires register and RAM preservation. A clock
  bound also needs an upper bound on time between steps, including stalls
  and any transparent interruptions. Use instruction indices as time with
  gap one for the count alone. The proof supplies no real clock gap.
* **Replay**. audit.py splits contexts using recorded interrupt entries
  and MRET. At each bounded symbol it checks the observed PC sequence,
  nested returns and final target against the entry link. A truncated
  call or unknown entry link is incomplete. This checks observed control
  flow, leaving instruction bytes at runtime and full state restoration
  unverified. Each gap is charged to the preceding PC's nearest text
  symbol. Interrupt boundaries may shift this attribution by one gap.
  Requests can overlap, so never sum windows as independent elapsed time.
* **Open edges**. A depth-first traversal marks edges to active ancestors
  in the dependency graph. These cuts expose cycles, including recursion.
  Missing targets and unsupported instructions are separate. Replay counts
  which of those choices ran in each window, using the next retired PC in
  the same context when available. A call depends on both its target and
  its continuation. A count is a lead for the next proof, never a limit.

The local development build yielded 400 bounded entries out of 1163 in
the scan. The four default roots and their callees cover 109 instruction
sites in the kernel. These are conditional maxima from the checked table.

| Entry | Instructions | Observed maximum over both runs |
| --- | ---: | ---: |
| ble_npl_eventq_put | 29 | 29 |
| otrcp_kick | 36 | 36 |
| otrcp_irq_enable | 21 | 21 |
| HDLC Encoder::Encode(byte) | 63 | 60 |

The two runs checked 4297 and 3159 returns across 135 bounded entries
each. Both longest waits lasted 19777 clocks and crossed the same HDLC
send loop back edge 61 times. Encoding one byte has a bound. How many
bytes the callback can process before giving the scheduler another turn
remains open.

## Loops that consume a counter

Run with Z3 on PATH, or set Z3 to its executable. The first command
needs no recordings. It writes the exact SMT queries for inspection.

```sh
python3 proof/flow/spend.py "$SDRSOC_OTRCP_FW" proof/build/spend-loop
for query in proof/build/spend-loop/*.smt2; do z3 "$query"; done
for run in air-irq air-irq-long air-escape; do
    python3 proof/flow/counters.py "$SDRSOC_OTRCP_FW" "proof/build/$run" \
        "proof/build/$run-spend.json"
done
```

**Discovery** starts at direct calls followed by a conditional backward
branch. Require a path from the branch target back to the call within
that PC interval, treating direct callees as returning. In a callee
with a finite instruction count, look for a decrement followed by a
store and matching unsigned loads. No PC, function name, observed loop
count or specific counter address enters the search. The current image
has one matching loop. Other loop shapes are outside this scan.

**Solver check** enumerates both branch directions through the callee
and its nested calls. It models one memory cell of the selected width.
Selected loads see its current value and the selected store updates it.
Every other store must leave the cell alone. Other loads and unmodelled
register results are arbitrary. Direct calls set the link, and returns
are assumed to respect the continuation stack. Arithmetic wraps at 32
bits and stores truncate to their width. The solver first asks whether
the backward branch can be taken in this abstraction. It then asks if
it can be taken without a strict decrease. Only SAT followed by UNSAT
earns a decrease. A SAT witness may be spurious. The search drops read
premises if the same result holds without them. A path limit or unknown
solver result leaves the site open.

**Composition**. Each repeated trip must stay in the reported route,
return normally from direct calls, and keep the cell from increasing
before the final call. Under these conditions, a trip taking the edge
spends at least one unit. Starting with F units allows at most F repeats
and one final trip to exit. For an acyclic prefix, round_cost counts each
route instruction at most once, plus the branch and the callee budgets.
Unknown direct callees remain explicit terms. A null cost leaves timing
open. Leaving this region can lead to another loop or a later reentry.
The bound stops at that exit.

Spend.leave checks the generic induction with AnTT, given per-trip
progress, counter and timing premises. Linked.returns checks separate
ISA budgets. The Python path translation, Z3 result, route calculation
and application to firmware remain outside that kernel proof. Neither
a return time for an open callee nor a hardware clock bound follows.

**Replay** uses expanded instruction words, recorded register writebacks
and context switches. For every taken branch it checks the matching call,
the address and read values, and the actual strict decrease. Between
consecutive trips it checks that the address and value agree. It rejects
overlapping CPU writes, including writes in interrupt contexts, throughout
those intervals. This checks CPU-visible addresses, assuming no physical
aliases or independent memory writers. It cannot establish stability
for unrecorded traffic. Run counts include the first observed spending
call. Timing samples for full trips begin at the next header, and exclude
instructions in intervening interrupts.

For the development image, the solver explored 23 return paths at the
call before 0x12930. It needs the halfword loads at 0x1952e, 0x19540
and 0x19592 to track the cell written at 0x19546. Replay found address
0x26920 on 412, 252 and 268 traversals respectively. The last recording
exercised 21 two-byte decreases. The longest observed sequence started
at 1023 and ended at 962. None of these observations sets the bound.
The static conditional cost per trip is 85 instructions plus one
OutFrameReadByte call. The last recording reached the 85-instruction
part. The maximum observed read cost of 68 remains a measurement.

## Instruction costs across nested loops

```sh
sh proof/flow/stride.sh "$SDRSOC_OTRCP_FW"
sh proof/flow/check.sh "$SDRSOC_OTRCP_FW" --loops _ZN2ot6Spinel6Buffer16OutFrameReadByteEv
for run in air-irq air-irq-long air-escape; do
    python3 proof/flow/repeat.py "$SDRSOC_OTRCP_FW" "proof/build/$run" \
        "proof/build/$run-repeat.json"
done
```

**Whole-image accounting.** charges.py temporarily cuts cycle edges to
get an initial cost for each PC. It propagates unknown exits back through
the original graph, including the cut edges. It then restores every edge.
For a transition replacing the current PC with a list of pending PCs,
the extra cost is

```
max(0, 1 + sum(base for each new PC) - base of current PC)
```

This handles two pending PCs for a call, and none for a return. With
--loops the generated Linked.returns checks both alternatives at every
instruction, with an extra allowance for the edges that need it.
Rank.paid proves termination by decreasing the sum of pending costs and
remaining allowance. The premise on left requires that allowance to
cover every charged transition as execution proceeds. A finite bound
must hold for all prefixes, including paths that have yet to return.
Counting edges in a completed trace alone cannot give such a bound.

For the development build, 400 entries need no extra allowance and
367 more get a conditional expression. Other entries still have unknown
transfers. For the selected byte read, AnTT checked 120 instruction sites.
The bound in retired instructions is **133 + 4A + 73S**, where A counts
the two pointer adjustment edges together (including nested calls) and
S counts retries of segment preparation. This leaves the encoder trip
at **218 + 4A + 73S** using the separate 85-instruction calculation
above. The 85-instruction part is Python accounting. The kernel checks
the read expression separately. There is no fixed service deadline here.

**Stride proofs.** stride.py matches an unsigned branch followed on the
repeating path by a load, an add or subtract and a jump to the branch.
It exports the four linked instructions and proves the exit PC via
Rv32.step. Each entry reaches the fallthrough in at most 1 + 4n steps if
loads are aligned, the CPU advances normally and all strides lie between
positive lo and hi inclusive. For cursor x and fixed boundary b, use
the following conditions.

| Repetition | No wrap | Enough steps |
| --- | --- | --- |
| Add while x < b | b + hi ≤ 2³² | b ≤ x + n × lo |
| Subtract while x ≥ b | hi ≤ b | x < b + n × lo |

These six proofs cover Clear, GetUpdatedBufPtr and
UpdateReadWriteStartPointers in the development build. A stride proof
bounds one entry. The number of entries and the load range still need
justification in the caller. The generated ISA fragments and the charged
return theorem are checked separately.

**Recorded evidence.** repeat.py checks the cursor, loaded value, update,
limit and exit on each visit. It measures the minimum over that visit
for a retrospective check. The register trace supplies the load result.
This does not establish RAM contents for arbitrary activity. Replay also
checks the conditional entries against observed edges and saved links,
keeping the observed counts separate from the base costs. Across the
three recordings, 9400 such calls finished. All 932 byte reads returned,
with 21 pointer adjustments and no segment retries. Every observed stride
was 2048. The subtracting loop in UpdateReadWriteStartPointers had no
recorded entries.
