# A held write and its word

Run locally from the repository root. The first command needs the gateware
environment and Yosys. The second uses the [progress](../progress/README.md)
proof tools. The [linked firmware run](../loops/README.md) checks send for
each compiled command loop.

```sh
PYTHONPATH=gateware .venv/bin/python proof/bus/check.py
RATTLE=~/git/rattle PYTHON="$PWD/.venv/bin/python" sh proof/progress/prove.sh
```

## Three interfaces, one transaction rule

Choose a target port and expected payload w. Offer means an active CPU
write beat with that address and payload. The master must keep offering it
if the reply is low. A beat starts outside the acknowledgement phase.
[Bus.write](../progress/Bus.antt) returns a clock k with no prior enqueue or
acknowledgement since the first beat, one enqueue of w at k, ACK at k+1
and no duplicate enqueue on that ACK. A new transaction can start later.

This requires a service condition. The FIFO cannot remain unavailable for
the entire window with no consumer request before its last clock. A consumer
request during a blocked write opens a slot for the next cycle. A continuously
full queue with no consumer has no finite bound. For the mailbox and Spinel
mailbox this condition remains open.

For commands Bus.command derives service from CmdMerge under host silence
for the first 68 clocks. A full queue presents a ready word. CmdMerge cannot
miss 68 such clocks. The new word is accepted within offset 68, with ACK
by offset 69. Bus.dispatch uses a longer quiet interval through offset 4420.
It tracks the new word from the clock after acceptance, at most 64 places
from the head, with 68 clocks budgeted per place. At the witnessed CPU take,
the original word is on the merge input. The output can be masked or refused.
The bound is conservative and says nothing about on-air completion.

## What the tools checked

* check.py elaborates the joint SoC and checks connections at the core,
  command FIFO and merge. It cuts the CPU and consumers, keeps all three
  FIFO control paths and the bus decoder, and disables resets during a beat.
  The clock and reset base case for command occupancy is checked separately.
* rules.v checks the local response and enqueue equations for arbitrary
  adjacent clocks, including all addresses, data, consumer requests and
  current ACK states. Mailbox payloads are bytes or 0x100 for end-of-packet.
  Command payloads are wired directly. Three negative controls allow a full
  queue without service and require the solver to find a four-clock stall.
  Their starting states need not be reachable from reset.
* position.v checks the actual 64-word FIFO with a passive read of one
  arbitrary physical slot. Legal count and pointer distance hold after reset
  and are preserved. On enqueue the selected new word is last. A live word
  survives with unchanged data and advances one place exactly on a pop,
  until it leaves at the head. The argument includes simultaneous pop/push
  and wraparound. The logical identity ends at retirement.
* The induction from these Yosys checks to the Rules and Tracked premises
  is manual. The AnTT kernel checks the bounds and composition conditional
  on those premises. It does not import the SAT results. Holding the bus
  request, running clocks, stable reset, and the link from ISA action to
  first beat remain external assumptions.
