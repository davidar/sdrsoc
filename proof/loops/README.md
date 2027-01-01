# Polling loops in linked firmware

Run from the repository root with the [progress proof](../progress/README.md)
tools, the zero-based firmware binary and its sibling ELF. The default
contracts describe the local NimBLE and OpenThread build. The optional second
argument selects another JSON file. RV sets the tool prefix for objdump.

```sh
python3 -m unittest discover -s proof/loops
RATTLE=~/git/rattle PYTHON="$PWD/.venv/bin/python" \
  sh proof/loops/prove.sh proof/build/joint-fw/rv32-ot/nimble-otrcp.bin
```

The printed directory contains loops.json with the image hash, matching
sites, entry and exit PCs, instruction bytes, contracts and selected goals.
Generated AnTT modules are under merge/proj/src. Check kernel.txt for the
independent replay of each goal. A candidate without a matching contract
has no goal. The script fails if a configured symbol has fewer matches than
its minimum (default one). The two local functions named cmd are distinct.

## What runs automatically

generate.py recognises a word load, optional immediate AND and a conditional
equality or inequality branch back to the load. It looks back up to eight
instructions for the LUI that sets up the address register. It emits proofs
for the actual setup and loop at their linked PCs. verify_bytes.py checks
the emitted halfwords against the binary separately from objdump. Extraction
and identification of the slices are outside the kernel.

Each contracts.json entry supplies an expected register address and a
condition for leaving the loop. The generator uses those values to state
the goal. The RV32 semantics have to establish the address, branch decision,
preservation of the pointer and x0, and the elapsed time per visit.
Wait.antt supplies the induction shared by all sites. The number of retries
is unrestricted by the generator. A retry must start before the hardware
deadline, and every retry advances time.

The result gives a first exit at the fall-through PC by the following
inclusive offsets from the first setup instruction. Here g bounds clocks
between successive instruction observations. D bounds the time by which
every subsequent status read must satisfy the stated condition.

| Linked site | Setup through exit | Condition | Bound |
| --- | --- | --- | --- |
| cmd | 0xadda to 0xade4 | FIFO space nonzero | 68 + 4g |
| cmd | 0xf3f0 to 0xf3fa | FIFO space nonzero | 68 + 4g |
| hw_wait | 0xcf38 to 0xcf46 | VALID set | D + 6g |
| soc_ccm_pdu | 0xd586 to 0xd59c | BUSY clear | D + 8g |

For cmd the hardware goal uses Drain.room. It needs reset followed by run,
68 clocks of host silence from setup, the FIFO contract and faithful bus
reads. The other two deadlines remain explicit hardware assumptions. A
one-clock pulse between polls would be insufficient.

## Limits

Flow assumes execution of the extracted instructions from the setup PC
with x0 zero, unchanged instruction bytes, strictly increasing observation
clocks and bounded gaps. Loads are timed at the register sample. The trace
must follow the model through the slice, including any setup store. This
does not establish bus response times, interrupt behaviour or reachability
from reset. The first instruction at the exit PC is outside the proof.

The local image had 643 backward conditional branches. Four matched this
shape. The branch count includes ordinary control flow and misses indirect
jumps and unconditional loops. There is no whole-image termination claim.
A missing proof can also reflect unsupported code or a tactic limit.

To exercise the proof boundary, change the hw_wait mask to 4 or the
soc_ccm_pdu address to 0x80007058 in a copy of contracts.json and pass it
as the second argument. The former should fail at visit and the latter at
enter. These are negative controls on the specification.

## Direct calls and returns

A contract with a `tail` lists the straight-line instructions from the first
loop exit through the return. The generator finds direct JAL instructions
targeting the beginning of setup. It reads back the jump, setup, loop and
return bytes from the generated maps. Each jump gets its own kernel goal.
The caller PC, return destination and goal are in loops.json under calls.

For example the instruction at 0xb2d6 calls cmd at 0xadda. Starting at
0xb2d6 with x0 zero, the proof follows the jump, carries x1 and x10 through
any number of retries, witnesses a four-byte store of the original x10
to 0x80003000 and reaches 0xb2da. The offset from the call is at most
68 + 8g clocks. The 68 quiet clocks start at callee entry. The clock gap g
also covers the jump, the store and the return. A stalling bus could violate
this assumption. The store is an ISA action, with FIFO acceptance still to
be established separately.

In the local build 36 ordinary cmd calls return to the instruction after
the jump. Four JAL x0 transfers to cmd preserve the incoming x1 and return
there, assuming an even 32-bit address. Its validity as a caller continuation
is outside those proofs. Seven ordinary calls to hw_wait reach the next
caller instruction by D + 8g under the VALID contract. The inline BUSY
loop has no return contract. Together with the four loop exits this gives
51 checked goals. They share three callee bodies and the same wait rule.

The trace starts at the jump. The ISA step for that jump yields s 0.
Flow covers setup and polling. TailFlow covers just the declared number
of subsequent steps from the witnessed exit on that same trace. Each step
must have the specified instruction semantics and timing. These summaries
leave indirect calls, interrupt handling, and progress before the jump and
after the return open.

## From the ISA store to a CPU take

The run also checks two send goals, bringing the total to 53 for this image.
These start at cmd entry and use the same hardware polling proof. They
require one further step to set up the store address. They require no ISA
step through the store and no return. At the store observation clock the
CPU must present the corresponding request and satisfy the [bus and FIFO
conditions](../bus/README.md), including host silence through offset 4420
from the first beat. Under those conditions the command is acknowledged by
offset 137 + 5g from cmd entry and the original argument reaches the merge
input at a CPU take by offset 4488 + 5g. The time to present that first beat
is still part of g.
