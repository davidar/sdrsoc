# Next step for station availability

Read [observe](observe/README.md) and [progress](progress/README.md).
Keep runs local. The two boot traces are under proof/build with .json sidecars.
On this machine use the cached min_strict core and the following environment.

```sh
export PATH=$HOME/tools/oss-cad-suite/bin:$HOME/tools/xpack-riscv-none-elf-gcc-14.2.0-3/bin:$PATH
export CCACHE_DISABLE=1 PYTHONPATH=$PWD/gateware
export SDRSOC_OTRCP_FW=$PWD/proof/build/joint-fw/rv32-ot/nimble-otrcp.bin
```

The ignored proof/build/local.sh builds this machine's image using xPack and
a local copy of Debian picolibc 1.8.10. The image is a development build.
Boot issued six commands. The 500-clock burst queued four at once.

The [linked firmware proofs](loops/README.md) now include direct calls,
returns and two conditional send goals. [Bus progress](bus/README.md)
documents the checks of the actual FIFO and bus equations. The link from
the ISA store action to the first held bus beat and the preceding execution
gap are open. The Yosys induction is separate from the AnTT check.

Independent requests now run via [service.py](observe/README.md#independent-host-requests).
Local schema 2 recordings are proof/build/probes.trace and pressure.trace.
The latter is a deliberate contention control. All replies arrived, one
gate effect missed the chosen deadline, and the next request succeeded.


[Digital radio recovery](observe/PHY.md) now compares air-baseline and
air-disrupted with the same frame schedule. Revisit the same channel
after activity to check for renewed service. These are finite tests.

[Event dispatch](dispatch/README.md) now reaches the Spinel read from
ot_run and bounds the receive batch. The first recorded build matches
the proof image.

The latest [dispatch proof](dispatch/README.md) adds queue operations and
a conditional first-read bound from an earlier dispatch. Replay air-cpu,
air-cpu-trial, air-long and air-long-tail with scheduler.py and the proof
directory proof/build/dispatch.Jqi9Z36z. The long pair confirms one late
status response. Next connect interrupt readiness to first dispatch and
derive the queue ordering premise from the RAM updates. Earlier callback
return is still a timing assumption. Keep December incidents held out.

The same proof directory now has 16 independently replayed goals.
[Wake and continued service](dispatch/README.md#wake-and-continued-service)
adds the CPU pending and wake checks plus the two conditional paths into
Schedule. Recordings air-irq and air-irq-long include interrupt levels.
The longer run exercises two full 64-byte batches and keeps the earlier
late status. The scheduler and interrupts adapters can be run separately.

Next reduce Handoff. Trace the remainder of the callback after a queue
request, including interrupt returns and reentry, so a trace can identify
which intervening calls used the time. Check the parser's progress and
the no-data rearm path separately. The CPU proof needs an opportunity
for a retained decode after restoring interrupts. The RAM queue ordering
and earlier callbacks still need proofs.

[Return bounds](flow/README.md) now cover straight-line code, branches
and nested direct calls. Local kernel replay proof/build/flow.ycmkiEQR
checks 109 sites. The two air-irq recordings reproduce the longest
notification wait in proof/build/{air-irq,air-irq-long}-audit.json.
The frequent open edge is 0x12930 to 0x128bc in this build. Next derive
a reusable loop ranking rule from linked updates to a finite buffer
cursor or count, including what intervening calls preserve. Keep the
observed counts out of the premises. Other unresolved edges include
indirect tasklet dispatch. Handoff still needs a scheduler and a clock
bound, and fixed code and saved return addresses remain assumptions.

The [counter scan](flow/README.md#loops-that-consume-a-counter) now
checks a conditional decrease for the encoding loop. See proof/build/
spend-loop, air-escape and flow.fIRmeyI0. The latter adds the symbol
_ZN2ot6Spinel6Buffer16OutFrameHasEndedEv to the four default roots.
The per-trip budget is 85 plus OutFrameReadByte. Its dependencies
include GetUpdatedBufPtr and OutFramePrepareSegment. Look for general
unsigned register loops with a loaded stride and check nonzero and
no-wrap premises. The counter's memory separation and the outer loop
that can start a new frame are also still open.

[Instruction costs across nested loops](flow/README.md#instruction-costs-across-nested-loops)
now cover the byte read. Local results are stride.iS2r1zkv (six ISA
exit proofs), flow.7EDxXN1H (charged read return) and the three
*-repeat.json reports. The open term S is traversals of 0x18a7e to
0x18a30. All three traces have zero, which says little about that path.
The segment reader skips empty segments. To bound a scan around a ring,
prove the unread distance to the writer decreases on each skip. That
needs a valid chain of headers and consistent endpoints. Check where
the writer establishes those conditions. The stride proof addresses
one normalization at a time. It still needs buffer geometry and entry
counts before it can bound all adjustments in a call.

[Ring publication and reading](ring/README.md) now has a generic kernel
argument in ring.qguZX3xi, plus solver results in ring-codec and three
ring-air-*.json replays. Accounting gives 149 + 85S instructions for a
byte read under the documented contracts. The next gap is proving
preservation and reachability of those contracts from the actual RAM
updates. The reader can also be applied to other queue formats by
providing the width and advance rules. Keep clock-level progress and
host-service recovery separate from instruction counts.

The writer checks in [ring](ring/README.md) now cover linked store and
call effects and separation of live and staged data. Bytes.append
derives stability of prior lengths from individual RAM edits. Local
results are in ring-writer and ring.lNAoaQcm. The three parts still
need a checked connection. At the service level the missing step is
return from a handler to dispatch. Track what each queued request is
waiting for, including work already running when the request arrives.
A bounded byte read alone cannot discharge that obligation.

[Schedule.fromEnqueue](dispatch/README.md#what-a-queued-request-is-waiting-for)
splits that wait into residual handler time, predecessors and dispatch
gaps. See proof/build/air-irq-waits.json under delays.worst.parts for
per-interval instruction evidence. The same event was already running.
To bound its return, start with the EncodeAndSend loop and its callees,
then check the enclosing tasklet drain can yield to dispatch even if
more work arrives while running.
