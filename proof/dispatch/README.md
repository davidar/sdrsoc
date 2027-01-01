# From a scheduled event to a Spinel read

Run from sdrsoc with the [local tools](../NEXT.md). The binary needs its
sibling ELF. The optional recording selects the actual SoC used in that
[digital radio run](../observe/PHY.md). Without it receive.py elaborates
the joint development SoC.

```sh
python3 -m unittest discover -s proof/dispatch
RATTLE=~/git/rattle sh proof/dispatch/check.sh "$SDRSOC_OTRCP_FW"
PYTHONPATH=gateware .venv/bin/python proof/bus/receive.py --recording proof/build/air-baseline
```

Pass --batch with the printed proof directory to receive.py to verify
the firmware hash against the recording. The local image starts the callback at 0xf328, calls
otSysProcessDrivers at 0xf0a8 and enters uart_process at 0xeedc.
The extractor verifies linked halfwords against the binary. The Python
adapter expects this compiler layout and register allocation. The kernel
checks control flow and register facts from the bytes, including both calls.

## What the checker establishes

Let g bound the clocks between instruction observations. From the first
instruction of ot_run, Dispatch.first reaches a four-byte load from
0x80009200 at instruction index 22, by offset 22g. Dispatch.service exits
the receive loop by 470g. No assumption about when the FIFO empties is
needed. For a final count n, the following facts hold.

* n is at most 64. If n is smaller, the next sample has VALID clear and
  execution reaches 0xeef8. With 64 bytes it reaches 0xef16.
* Each k below n corresponds to a VALID read at index 22 + 7k.
  Four instructions later a byte store addresses the stack buffer at
  offset k and carries the low byte of that read. These are ISA actions.
  The result stops before the parser or interrupt rearm.

Batch.run handles any bounded rank that increases on every continuation.
The generator proves each instruction window with RV32.step and carries
only proved register equalities between windows. The three functions use
the same trace with offsets 0, 9 and 15. See proj/src in the printed
directory for generated statements and kernel.txt for independent replay.

The trace starts with x0 zero and a word-aligned stack. It follows Flow
for each window, with unchanged code, normal instructions, no intervening
trap actions and bounded gaps. Memory answers are arbitrary. The stack
address calculation wraps at 32 bits. No RAM separation or contents after
a write are established. The clock bound depends on g. Instruction count
alone cannot bound wall time if the CPU or bus can stall indefinitely.

## From a bus read to the FIFO

receive.py checks adjacent clocks with Yosys SAT. Reset stays low. CPU
and FIFO pins are open inputs, unrelated memories and black-box outputs
are unconstrained. An issued read outside ACK at the mailbox offset pops
exactly when ready. On the next clock ACK is high, no second pop occurs
and the reply contains the old head byte, VALID and end marker. A ready
FIFO with interrupt bit 18 enabled raises the external interrupt signal
the next clock. Cover checks require possible pop, valid return and wake.

The ISA load to bus transaction link remains a separate obligation. So
do FIFO ordering, timely interrupt handling, queue insertion and a bound
on earlier callbacks. A permanently masked interrupt or a previous event
that never returns could prevent this theorem's entry condition forever.

## From an earlier dispatch

Schedule.scheduled starts at the first return from eventq_get in a
sequence, with the selected event still counted as slot zero. If the
OpenThread event is k slots back, its first mailbox read is due within
k × span + 26g. Queue.select proves the ordering part for any event and
any finite k. The four extra instructions check the non-null result, call
ble_npl_event_run, load the callback pointer from ot_ev + 4 and jump to it.

The premises matter. Ordered requires the event to remain queued and move
forward at least one place per preceding dispatch. Later arrivals can fill
the tail, duplicate puts may coalesce, and cancellation of an earlier event
can shorten the wait. Span bounds time until the next dispatch while the
target waits, including return of the current callback. Entry connects
the chosen address to x10, supplies the initialized callback pointer as
the load answer, and assumes the same execution conditions as above.
There is no assumption about the target callback returning after the read.

Enqueue.append checks the linked instructions for marking ot_ev queued,
reading the tail link, clearing the next pointer, linking the old tail
and advancing the tail pointer. Enqueue.duplicate checks the two-instruction
path that skips those writes. Dequeue.singleton and Dequeue.multiple
check the head read, movement to the successor, tail repair on empty,
clearing the flag and selection in x9. These small proofs start inside the
critical sections. They check ISA actions for this event and queue under
the observed register layout, with a word-aligned 32-bit tail address.
They do not prove mutual exclusion, a well-formed list in RAM, preservation
by other operations, or transfer from x9 through the epilogue to x10.
Ordered and the first dispatch after an interrupt remain open premises.

## Replay the scheduling assumptions

Use a new [PHY recording](../observe/PHY.md) and set batch to the path
printed by check.sh. These commands run locally from sdrsoc.

```sh
python3 proof/observe/scheduler.py proof/build/air-cpu "$batch"
python3 -m unittest discover -s proof/dispatch
python3 -m unittest discover -s proof/observe
```

The adapter reconstructs registers from retired writebacks. At the linked
membership and head loads it models the operations as atomic. It compares
membership flags, popped addresses, dispatch arguments and callback targets.
Each insertion starts a wait deadline. Dispatch starts a separate return
deadline. Duplicate requests retain their original wait. A selected event
can be requeued while active. Cancellation is reported separately and
fails the default service check. The 120000-clock deadlines are test choices.

The adapter checks the exact dispatch-to-read path and receive iterations,
each valid word against a FIFO pop one clock earlier, and each store's
source byte and stack address. This assumes the linked layout, one boot,
no other reads of that mailbox, and no interruptions inside those windows.
An unexpected path or truncated instruction segment makes replay inconclusive
with an error. Wait and return deadlines distinguish truncation from timeout.

## Wake and continued service

For new PHY recordings, run these with the printed proof directory in
`batch`. The shell needs the same tool paths as above.

```sh
PYTHONPATH=gateware .venv/bin/python proof/bus/wake.py --recording proof/build/air-irq
PYTHONPATH=gateware .venv/bin/python proof/bus/receive.py --recording proof/build/air-irq --batch "$batch"
python3 proof/observe/interrupts.py proof/build/air-irq "$batch"
python3 proof/observe/scheduler.py proof/build/air-irq "$batch"
```

The checks start at different boundaries.

* **SoC and CPU.** A readable, enabled Spinel FIFO asserts the external
  line one clock later. In a separate Yosys check of the wrapped min_strict
  core the line reaches MEIP two clocks later. With MEIE set at that
  sample, an already waiting WFI retires within three clocks of the line,
  even with global MIE clear. An ordinary WFI decode without a preceding
  execute exception establishes the waiting state. Waiting preserves the
  PC until retirement. SAT controls exercise a masked global interrupt,
  a too-short bound and a locally disabled source.
* **Interrupt entry.** Once MEIP, MEIE and global MIE hold, a valid retained
  decode with no execute stall or execute exception gives an external
  interrupt jump on the next clock if those three bits stay set. The
  opportunity for such a decode is still an assumption. The SAT checks
  use arbitrary starting state, reset low and no bus errors. Memories
  outside the control logic have unconstrained outputs.
* **Idle firmware.** Restore.restore follows seven linked instructions
  from WFI through the return and the mstatus update. Given the correct
  link, aligned stack and saved word 8 at SP + 12, global interrupts are
  enabled again and MEIE is unchanged. The bound starts at the WFI
  instruction observation, excluding time asleep before retirement.
* **Interrupt handler.** Notify.notify starts when otrcp_radio_isr has
  returned to otrcp_isr. With mailbox bits in x8 it reads IRQ_EN, masks
  those bits and reaches the queue function with the queue and ot_ev
  addresses in 19 instructions. The earlier trap handler and the radio
  handler's return still need bounds.
* **Continuation.** Requeue.again starts when the Spinel parser returns
  to uart_process. It reaches the same queue call in eight instructions.
  A proof that the parser returns is still needed. These finite routes
  assume the specified number of ordinary RV32 steps with stable code
  and bounded instruction gaps. No intermediate PC sequence is assumed.

The interrupt log is sparse and records pre-edge FIFO readiness, the
source mask, external line, MEIP, MEIE, MIE, WFI, wake and interrupt
jump with its cause. interrupts.py checks level timing, retired idle
paths and the request arguments. Every readable head starts a deadline
even when masked. If readiness stays high after a pop, a fresh deadline
begins the next clock. The first valid load of each batch also starts a
deadline for requesting another visit. scheduler.py follows queue calls
to the next poll. Duplicate calls can share a poll only if the event
has yet to be removed. The replay checks are finite and require the
linked layout. A path mismatch is an unsupported observation.

### Conditional return to service

Resume.afterParser and Resume.afterRadio compose the two request paths
with Schedule.scheduled. Both give a first mailbox poll by the following
offset, with g, span and k as above.

| Starting point | Bound |
| --- | --- |
| Parser return | 8g + delay + k × span + 26g |
| Radio ISR return with mailbox work | 19g + delay + k × span + 26g |

Handoff assumes that after reaching the queue function with the proper
arguments, a first dispatch occurs within delay, with ot_ev k slots back
including the head at zero. This covers insertion or coalescing, the rest
of the current handler and the first dispatch. The ordering and callback
entry premises are unchanged. A blocked prior handler can violate Handoff.
These bounds do not establish service starting from arbitrary firmware
state. The first poll may also find no byte.

### What a queued request is waiting for

Schedule.fromEnqueue starts at an accepted enqueue. Count a popped
event that has yet to start as a predecessor. Charge a handler already
running separately. For a request with at most k predecessors, the
offset to its first mailbox poll is bounded by

    residual + dispatch + k × (handler + dispatch) + 26g

Here residual bounds the time left in the active handler, zero if idle.
Once ready with pending work, the next dispatch starts within dispatch
clocks. Each intervening handler returns within handler clocks.
Queue.ordered derives the previous span premise from these two bounds
and serialization. The target must survive to the first dispatch no
farther back than k, and move forward at each intervening turn. Earlier
events can be cancelled. The existing Entry conditions still apply.
This does not show that every handler returns or that an attempt to
enqueue succeeds.

The scheduler replay's delays field breaks the longest completed wait
and every unfinished wait into these intervals. Enqueue clocks identify
individual invocations, including a handler requeuing itself. Duplicate
puts share the earliest pending enqueue. A cancelled event never counts
as selected. Maxima use completed waits only. The running field shows
a handler still executing at trace end even with no pending work.
The older ahead histogram counts only the pending list. Each wait's
ahead includes a popped predecessor as required here.

The [flow audit](../flow/README.md) attaches retired PC costs, interrupt
time and unresolved control flow edges to each reported interval. On
air-irq, air-irq-long and air-escape the longest completed wait started
at clock 500354 with no predecessors. The previous invocation of the
same event returned at 519893 and the new dispatch started at 520024.
All three recordings share this interval. The 19539 clocks before return
included 6034 in HDLC byte encoding and 3297 in OutFrameReadByte. None
were attributed to interrupt context. These are observations using the
preceding retired PC to charge each gap. They supply no worst-case limit.
