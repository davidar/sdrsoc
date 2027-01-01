# Checking progress on one run

Run from the repository root. Replay and the tests need only Python 3.10+.
Recording uses the joint bench prerequisites, a cached core, and the firmware
image and ELF from `make -C firmware otrcp-libs rv32-otrcp`. Set
`SDRSOC_OTRCP_FW` to use a different binary.

```sh
python3 -m unittest discover -s proof/observe
mkdir -p proof/build
export PYTHONPATH=$PWD/gateware
.venv/bin/python proof/observe/joint.py proof/build/boot.trace --record
.venv/bin/python proof/observe/joint.py proof/build/busy.trace --record --burst 113000 500
python3 proof/observe/joint.py proof/build/busy.trace
```

The optional burst sends one host control word per clock with run unchanged
and no report requested. Its offset is relative to the end of Bench.load.
The offset above overlapped boot on the local min_strict image. Check
`peak` before drawing conclusions about queueing on another build.

The trace is a sparse pre-edge log from bench.cpp. Field order is Sample in
joint.py. A row records every reset/run transition, bus request or response,
and every running clock with host activity, a CPU FIFO write, a queued word
or a CPU take. The end marker is the first unobserved clock. Keep the .json
sidecar with the samples for replay. It includes build and trace hashes and
the planned first quiet clock.

## What is checked

monitor.py consumes accept/reply events with unique keys per reset epoch.
The deadline includes both endpoints, like Progress.Within. An unfinished
request at the last observed clock is a timeout if its deadline was observed
and a truncation otherwise. The monitor reports missed assumptions, resets
and missing coverage separately. Adapters must establish identity and signal
coverage before emitting events. The joint adapter rejects ambiguous input.

* RAM reads use the request clock as an ID. The adapter requires a held core
  at issue, read-only RAM access and one outstanding request. The two-clock
  budget describes the loader schedule with no competing port use. Bench.load
  separately compares data at every 97th word.
* CPU commands start at an accepted FIFO write. At each sampled clock the
  adapter checks occupancy, ready and head data against a software queue.
  A dequeue, CPU take and CPU-tagged output must coincide. A simultaneous
  write follows the pop. IDs are enqueue clocks, so equal words have distinct
  obligations. The identification relies on FIFO order. Swapping two identical
  payloads cannot be observed on these wires.
* For the word in position p after enqueue at t, start at the later of t+1
  and the planned first quiet clock. Allow 68p clocks including that first
  clock. Earlier takes only improve position. A host pulse from the quiet
  clock onward invalidates the run. See [word-service](../progress/README.md).
  The adapter implements this bound by hand.

A gate refusal or RAM error finishes a wait. The CLI still exits unsuccessfully
for those outcomes, incomplete checks or zero coverage. Passing the gate says
nothing about radio completion. The bench drives idle high and active and
LO-away low. A boot that issues one command then stalls can still pass these
checks. An independent service request and an observable response are needed
to check ongoing availability.

## Independent host requests

```sh
export PYTHONPATH=$PWD/gateware
.venv/bin/python proof/observe/service.py proof/build/probes.trace --record --burst 113000 500
python3 proof/observe/service.py proof/build/probes.trace
python3 proof/observe/joint.py proof/build/probes.trace
```

Schema 2 appends host command, two mailbox acceptance and dequeue masks,
both mailbox head words, packet valid and packet word to each row. A row
also records any mailbox transfer or packet output. Old schema 1 recordings
remain usable with joint.py. Service replay needs the local HDLC decoder
from gateware on PYTHONPATH. The .json sidecar records the compiled plan.

[requests.json](requests.json) schedules HCI queries and Spinel gets and
sets relative to the clock after loading the image. The host issues each
request independently of firmware progress. Use --plan with another JSON
file at record time. The simple adapter supports HCI commands without
parameters and Spinel properties below 128. Use distinct opcodes, nonzero
unique transaction IDs per run. Repeated gate words require unambiguous ordering. Each word in a request
is sent eight clocks apart. Leave enough time between requests for the
protocol's command credits. A collision that changes the host schedule
invalidates the run.

Every planned final input byte starts a deadline even if the FIFO drops it.
The adapter checks the actual host words and matches the accepted bytes
to FIFO reads in order. Each entry in requests gives the absolute last
input clock and relative offsets to consumption and reply. A dropped,
unread or unanswered request fails. HCI command complete must have the
expected opcode, success and specified length. Spinel property replies
must match the TID and property and echo the supplied set value.

An optional effect adds a separate obligation to see the specified CPU
command at the gate, using the same deadline from the final request byte.
Only a word enqueued after consumption of the whole request can count.
An earlier duplicate cannot discharge this obligation. The match assumes
no other producer generates that same word in the window. The test checks
observable ordering, not causality or physical receiver state.

The default 120000-clock budget is a test choice. Change --limit on replay.
This pressure control should report one late gate event on the local build
and exit unsuccessfully. All replies should still arrive.

```sh
.venv/bin/python proof/observe/service.py proof/build/pressure.trace --record --burst 1120072 125000
python3 proof/observe/service.py proof/build/pressure.trace --limit 130000
```

The burst drives a benign host control word every clock in the simulator.
It deliberately denies the CPU a merge slot. It is independent of physical
host throughput. With this schedule Spinel 6 reached the gate 125016 clocks
after request, immediately after the burst. Spinel 7 reached it after 3603
clocks. This distinguishes a deadline miss from failure to resume service.

See [digital radio recovery](PHY.md) for repeated requests with actual
receiver and transmitter RTL and a separate simulation environment.
