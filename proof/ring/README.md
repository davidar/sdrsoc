# Reading a published ring

A circular pointer can run forever even in a small buffer. What bounds
a reader is a chain of published boundaries ending at a stop it checks
before every repeat. This directory checks different parts of that
argument separately. The code linking them is still trusted.

## Run locally

Use the tool setup in [NEXT](../NEXT.md) and [flow](../flow/README.md),
including RATTLE, Z3, the RV32 toolchain, a binary with a matching ELF
and [digital radio recordings](../observe/PHY.md). Only the last step
uses recordings.

```sh
python3 -m unittest discover -s proof/ring
sh proof/ring/check.sh
out=proof/build/ring-codec
python3 proof/ring/codec.py "$SDRSOC_OTRCP_FW" "$out"
python3 proof/ring/geometry.py "$SDRSOC_OTRCP_FW" "$out"
python3 proof/ring/compose.py "$SDRSOC_OTRCP_FW" "$out/compose.json"
for run in air-irq air-irq-long air-escape; do
    python3 proof/ring/replay.py "$SDRSOC_OTRCP_FW" "proof/build/$run" "proof/build/ring-$run.json"
done
```

## Kernel argument

Chain.antt indexes boundaries by publication order. Their physical
addresses need no ordering. A history starts empty. A writer may publish
a segment if the size includes at least two header bytes, the new header
decodes to that size, the new endpoint is the corresponding advance, the
occupied size stays below capacity, and earlier headers keep their sizes.
A multi-segment publication can apply this rule privately several times
before exposing the final endpoint.

The reader can start at any surviving boundary. A repeat requires that
the cursor differ from the stop and that the next cursor follow the
decoded size. Induction over the suffix gives at most one visit per
remaining segment and one final visit. Use the visit counter as the
time function with span one for that interpretation. For elapsed time
each visit needs a separate time bound. The theorem allows early exits.
It assumes a fixed chain during the scan. Retiring a prefix preserves
the invariant, and extend permits new choices beyond the retained end.
AnTT checks empty, publish, retire, extend and scan without axioms.

## Linked checks

* **codec.py** propagates known register expressions from routine entry,
  dropping disagreements at control flow joins. Direct call summaries
  assume normal returns and the RISC-V calling convention. Z3 checks the
  length written by InFrameEndSegment, the flags argument from InFrameEnd
  and offsets used by OutFramePrepareSegment and OutFrameRemove. The
  header carries a 14-bit length excluding its two bytes. Segment size
  must be 2 through 16385 and the old header and flags must have clear
  length bits. The decoder check covers all 65536 input headers. The
  calculation assumes each named call result has the meaning assigned
  to it and that the header read matches what was written.
* **geometry.py** checks every return path through the linked distance
  and pointer routines against circular arithmetic in both directions.
  A path exceeding the exploration limit must be infeasible. It checks
  both possible second wraps this way. Loads must return the correct
  base, end and size. Pointers must be in range, direction 0 or 1,
  size 3 through 65535, displacement at most one capacity, base at least
  one capacity, and base plus twice capacity below 2³². The addition
  and subtraction query uses exact 32-bit residues over integers. The
  distance query uses bit vectors. Both require SAT for the premises and
  UNSAT for disagreement. The longest path allowed by each summary is
  13 instructions.
* **compose.py** counts instructions and calls through the linked
  continuation graph. Substituting the 13-instruction pointer summary
  leaves a single charge for the branch back to the segment header.
  One OutFrameReadByte invokes at most one segment scan. With S retries
  it takes at most **149 + 85S instructions** and makes at most **4 + 3S**
  pointer calls. This agrees with the separate [conditional ISA
  bound](../flow/README.md#instruction-costs-across-nested-loops).
  For a chain occupying less than 2048 bytes there are at most 1023
  segments. Under the scan premises, that gives a conservative 87104
  instructions for one read.

These are conditional bounds. The instruction translator, call summaries,
ELF mapping, solver and event accounting are outside the kernel. In
particular the compiled writer's preservation of older headers, stable
geometry, the scan entry and branch contract, and the connection from RAM
to the abstract chain still need general proofs. CPU stalls, preemption,
outer frame scheduling and radio response time remain separate.

## Recorded evidence

records.py implements the two-byte record format on a directed arc.
replay.py binds it to the RV32 Spinel object layout and resolves methods
from the sibling ELF. It reconstructs staged bytes from CPU stores,
checks both priority directions at publication, rejects writes to live
bytes, compares header reads and pointer results, and checks retirement
at frame boundaries. It assumes one construction per object, complete
CPU observations, no physical aliases or independent writers and
non-reentrant calls. It rejects unsupported mid-run clears and truncated
operations. The trace cannot establish these conditions on the board.

The three recordings contained 44 single-segment publications, 44
removals, 88 reader header calls, 2400 pointer calls and 284 distance
calculations. There were 84 pointer wraps and no segment retries.
The synthetic tests cover split headers, multiple empty and nonempty
segments, concurrent endpoint changes and space reuse. They also check
that a reader with a changed length bias fails the solver comparison.
