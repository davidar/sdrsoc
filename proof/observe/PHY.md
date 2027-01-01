# Repeating a service after activity

Run from sdrsoc with the sibling private megagw checkout, simulation venv,
cached min_strict core, Yosys, Verilator and a full linked firmware image.
See [the local build notes](../NEXT.md) for paths. Keep recordings local.

```sh
export PYTHONPATH=$PWD/..:$PWD/gateware
export CCACHE_DISABLE=1
export SDRSOC_OTRCP_FW=$PWD/proof/build/joint-fw/rv32-ot/nimble-otrcp.bin
p=.venv/bin/python
$p proof/observe/phy_tests.py
$p proof/observe/phy.py proof/build/air-baseline --record --channels 13 13 16 13
$p proof/observe/enable.py proof/build/air-baseline
$p proof/observe/phy.py proof/build/air-disrupted --record --channels 13 13 16 13 --activity proof/observe/disable.json
$p proof/observe/recovery.py proof/build/air-baseline proof/build/air-disrupted
```

The last two commands should exit 1 for this deliberate interruption.
Omit --record to replay one directory. Replay needs the Python models and
NumPy. It checks file hashes, host commands and trace length, then decodes
recorded events and samples. The plan and sidecar are trusted. Recording
again runs the RTL. Use a new directory to retain previous evidence.

## What counts

A repeated channel issues a fresh inbound frame and outbound request.
Consecutive visits leave the receiver configuration alone. Changing
channels uses Spinel. A host command disables each slot before its first
visit because reset enables all slots. On return the driver leaves that
slot alone. Each frame has its own sequence number. Use one to four visits
to channels 11, 12, 13 or 16. The limit keeps Spinel transaction IDs unique.

* The run checks mailbox reads, replies and expected CPU commands at the gate.
* After the final incoming I/Q sample, check the receiver event including
  its CRC flag, the Spinel STREAM_RAW notification and an automatic ACK
  decoded from outgoing I/Q. Check channel, complete frame and checksum.
* An independent Spinel STREAM_RAW set asks firmware to transmit a broadcast.
  Check LAST_STATUS and the outgoing waveform separately. End of burst is
  the completion time. Carrier identification requires over half of the
  burst energy within 1.5 MHz of one configured center before decoding.
  This avoids aliases in the decimated decoder. It assumes isolated frames.
* The default budget is 120000 sync clocks. --limit changes this on replay.
  The transmit request records its own 800000-clock budget for both reply
  and transmission. These are experimental deadlines.

Activity is a JSON array of extra host writes. Each has an absolute clock
`at`, a string `word`, and optional positive `count` and clock `gap`.
Avoid collisions and unrelated mailbox or frame traffic. The example
directly disables one receiver. It is an intentional interruption.

The comparison requires a passing control with identical input I/Q,
simulator, firmware, RTLIL, options and requests. Only listed additional
writes may differ. For each path and channel, look for success before the
first write and a new successful attempt starting after the last write
and all missed deadlines. The summary keeps the trial failure even when
service resumes. Missing a fresh success provides finite evidence only.
The comparison allows reconfiguration between attempts.

## Boundary

The Verilated MegaPhy uses the linked firmware, min_strict, AESCCM,
four Zigbee DDC channels and BLE 38. The stimulus supplies continuous
60 MS/s synthetic I/Q, one sample pair per two clocks, a running clock,
zero otr_flags2 and a ready host interface. Reset lasts eight clocks.
The packet sink drains continuously. There is no RF frontend, board
transport, independent clock crossing, Wi-Fi or LoRa in this test.

enable.py checks the generated RTLIL alongside the recorded simulator.
It cuts at the gate, removes initial values and uses Yosys SAT with
arbitrary gate inputs. With reset low, at clock n+2 each Zigbee enable
equals bit 8 of an addressed, passed 0x11 command at n, otherwise its
value at n+1. Reset enables all slots. A one-clock claim fails as a
negative control. This proves a register update. Packet delivery and
firmware progress in this run remain simulation observations.

## Longer observations

New recordings include cpu.bin with five little-endian 32-bit values per
retiring instruction. These are the pre-edge clock, PC, expanded instruction,
destination register and value. A zero destination means no visible write.
This uses the public last-stage signals of min_strict. See
[dispatch replay](../dispatch/README.md#replay-the-scheduling-assumptions).

The following local test exercises a request spanning two receive batches.
Both radio checks exit 1 on the development image. The second run keeps
the original deadline and verifies the prefix before judging the reply.

```sh
payload=$(python3 -c 'print(bytes(range(100)).hex())')
$p proof/observe/phy.py proof/build/air-long --record --channels 13 16 --payload "$payload"
$p proof/observe/phy.py proof/build/air-long-tail --record --channels 13 16 --payload "$payload" --tail 240000 --extends proof/build/air-long
```

The second transmit burst ended at offset 774871. The successful status
arrived at offset 808791. The extra observation time resolves an apparent
timeout to a late reply. The original recording ended during a callback.
All callbacks returned in the extended run. These timings depend on the
image and stimulus. They establish no universal latency guarantee.

## Interrupt observations

The current driver also records irq.trace and the hash of the core source.
The extra probes read Verilator's generated min_strict hierarchy and may
need updating for a different core or Verilator version. See
[wake and continued service](../dispatch/README.md#wake-and-continued-service).

```sh
$p proof/observe/phy.py proof/build/air-irq --record --channels 13 13 16 13
$p proof/observe/phy.py proof/build/air-irq-long --record --channels 13 16 --tail 240000 --payload "$(python3 -c 'print(bytes(range(100)).hex())')"
```

On the local development image the longer run still exits 1 for the
late status. Interrupt and scheduling checks pass separately. Of 310
readable heads, 300 began waiting with the mailbox source masked. The
longest such wait was 10202 clocks. All 12 nonempty batches led to
a request for another visit. Interrupt counts alone would miss work
done during these masked intervals.

### Varying received bytes

Use --rx-payload to vary the data carried by the synthetic received
frames. The default remains the two bytes 7278. The independent transmit
request still uses --payload. With the recording environment above,
this run exercises escaped bytes on the path back to the host.

```sh
$p proof/observe/phy.py proof/build/air-escape --record --channels 13 16 --rx-payload 7d7e1113f87d7e1113f8 --tail 240000
```

See [counter replay](../flow/README.md#loops-that-consume-a-counter)
for the CPU-side checks on this recording.
