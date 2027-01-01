# How long can Thread's cmd() spin?

Run from the repository root with the core proof tools, the gateware Python
environment, the firmware dependencies and a local copy of commit 85b5941
from proof/ble-and-cmdmerge. The RV prefix below is for xPack GCC 14.2.

```sh
RATTLE=~/git/rattle PYTHON="$PWD/.venv/bin/python" RV=riscv-none-elf- sh proof/progress/prove.sh
```

The script builds radio.c, links cmd alone at zero and checks the 18 bytes
against Poll.code. It rebuilds the CmdMerge proof on the current gateware.
The independent kernel checks the nine results together. Logs, disassembly
and hashes go in the printed directory. The firmware build uses the system
Python for syscfg and PYTHON for the generated register headers.

* Drain.hw-wait-bound uses the CmdMerge refinement. With no new host words,
  a CPU word held ready can miss at most 67 clocks, even after arbitrary
  earlier traffic. Each queued host word costs at most four clocks, plus up
  to three clocks already owed. Each miss reduces that budget.
* Drain.room assumes the FIFO presents a word when full, and that without
  writes a full FIFO must also have been full and undrained one clock earlier.
  After 68 quiet clocks there is space until another write.
* Poll.cmd-progress follows the RV32 operations from cmd entry to its first
  store. It issues the argument to 0x80003000 by clock 68 + 5 × gap relative
  to entry. A failed poll must precede clock 68. The next poll is two
  instructions away and the store is three more. Host silence is needed
  only for the first 68 clocks.

The CPU here is the ISA model. Execution assumes uninterrupted instruction
steps with strictly increasing observation clocks at most gap apart through
the store. Loads observe the space register at their assigned clock. The FIFO
conditions apply up to each instruction with a store-free prefix. These are
hypotheses, not yet proved for the SoC. No claim about scheduling, the deployed
image, store acknowledgement, downstream acceptance or transmission.

## Reusable rules

[Progress.antt](Progress.antt) has no radio, firmware or bus definitions.
`Within P n d` gives a witness clock k in [n, n+d] and evidence of P at k.
`chain` starts the next obligation at k. It adds the two bounds without
assuming the first event persists. `countdown` lifts a one-clock decrease
into an interval bound. `respond` turns a limit on consecutive misses into
an actual witness. The witness need not be the earliest one.

Drain.misses now uses countdown. Drain.hw-service uses respond to guarantee
a CPU take in [n,n+67] for 68 quiet clocks with CPU ready throughout.
This says *a* word was taken. It does not identify a caller's word.

## Following a selected command

Drain.word-service tracks a particular entry from one-based position p.
Under ResetThenRun and host silence for 68p clocks, it witnesses a CPU take
while that entry is first, within offset 68p − 1. The proof uses a budget of
68 times the position plus the outstanding host work. On a miss the host
work drops. Taking an older entry drops the position by one, enough to cover
even the maximum 67 clocks of new work.

Position is an explicit contract. While the entry remains queued, the FIFO
presents a ready word, each take advances its position by one and other
clocks preserve it. This is still an assumption about the FIFO. The joint
[trace checker](../observe/README.md) checks ordering on concrete executions.
The theorem ends at the merge take and does not prove the gate accepts it.
