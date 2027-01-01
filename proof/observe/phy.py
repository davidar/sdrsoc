# SPDX-License-Identifier: MIT
"""Run a local digital radio simulation and replay its recorded observations."""
import argparse
import json
from pathlib import Path
import subprocess

import numpy as np
from joint import digest, load_trace
from monitor import Event, check
from service import schedule, observe, passed
from sdrsoc.sim import hdlc


class Stimuli:
    cyc = 10

    def __init__(self, ctl):
        self.words = {9: ctl << 24 | 1}

    def host(self, words, at, gap):
        for index, word in enumerate(words):
            t = at + index * gap
            if t in self.words or t < self.cyc:
                raise ValueError(f"conflicting command at {t}")
            self.words[t] = word
        return t


def plan(channels, payload=b"example"):
    if len(payload) > 116:
        raise ValueError("payload exceeds 127 byte PSDU")
    if not 1 <= len(channels) <= 4 or set(channels) - {11, 12, 13, 16}:
        raise ValueError("specify one to four channels from 11, 12, 13, 16")
    reqs = json.loads(Path(__file__).with_name("requests.json").read_text())[:4]
    for tid, (prop, value) in enumerate([(32, "01"), (54, "3412"), (53, "efbe")], 3):
        reqs.append(dict(at=640000 + 80000*(tid-3), tid=tid, set=prop, value=value))
    air = []
    at = 880000
    for i, ch in enumerate(channels):
        change = not i or channels[i-1] != ch
        if change:
            reqs.append(dict(at=at, tid=6+i, set=33, value=f"{ch:02x}"))
        if not i:
            at += 80000
            reqs.append(dict(at=at, tid=15, set=55, value="01"))
        if change:
            reqs[-1]["effect"] = hex(0x11000100 | (ch-11))
        air.append(dict(at=at + 50000, channel=ch, seq=65+i, configure=change))
        # A fresh request, independent of the automatic ACK in the RX path.
        body = bytes.fromhex("4188") + bytes([87+i]) + bytes.fromhex("3412ffffefbe") + payload
        tx = (len(body)+2).to_bytes(2, "little") + body + bytes([0, 0, ch])
        reqs.append(dict(at=at+240000, tid=10+i, set=113, value=tx.hex(),
                         status_reply=True, limit=800000))
        at += 1120000
    return reqs, air


def record(folder, channels, seed, activity=(), payload=b"example", tail=0, rx_payload=b"rx"):
    from phy_build import OPTIONS, build
    from sdrsoc.soc import verilog_files
    from sdrsoc.sim.tools import firmware
    from sdrsoc.sim.fwradio import FIRMWARE_RADIO as radio
    from megagw.top.megaphy_cases import data_frame, shift, iq, zm

    folder.mkdir(parents=True, exist_ok=True)
    exe = build()
    stim = Stimuli(radio.op_control)
    reqs, air = plan(channels, payload)
    probes = schedule(stim, radio, reqs)
    # Disable each slot only on its first visit. Leave later recovery to firmware.
    initialized = set()
    for f in air:
        if f["configure"] and f["channel"] not in initialized:
            initialized.add(f["channel"])
            stim.host([0x11000000 | (f["channel"] - 11)], f["at"]-70000, gap=1)
    for item in activity:
        word = int(item["word"], 0)
        count, gap = item.get("count", 1), item.get("gap", 1)
        if not 0 <= word < 2**32 or count < 1 or gap < 1:
            raise ValueError("invalid activity")
        stim.host([word] * count, item["at"], gap)
    offset = dict(OPTIONS["zigbee"])
    rng = np.random.default_rng(seed)
    length = (probes[-1]["last"] + probes[-1]["limit"] + 4000)//2
    samples = (rng.normal(size=length) + 1j*rng.normal(size=length))*4
    for frame in air:
        mpdu = data_frame(frame["seq"], 0x1234, 0xbeef)[:-7] + rx_payload
        if len(mpdu)+2 > 127:
            raise ValueError("RX payload exceeds 127 byte PSDU")
        psdu = bytes(zm.with_fcs(mpdu))
        i, q = zm.tx_golden(zm.ppdu(psdu))
        signal = np.asarray(i) + 1j*np.asarray(q)
        pos = frame["at"]//2
        samples[pos:pos+len(signal)] += 0.2 * shift(signal, offset[frame["channel"]])
        frame.update(first=8+2*pos, last=8+2*(pos+len(signal)-1), mpdu=mpdu.hex(),
                     offset=offset[frame["channel"]])
    if tail < 0 or tail % 2:
        raise ValueError("tail must be a nonnegative even clock count")
    if tail:
        # Keep every original sample unchanged when extending a recording.
        extra = (rng.normal(size=tail//2) + 1j*rng.normal(size=tail//2))*4
        samples = np.concatenate((samples, extra))
    data = iq(samples)
    if data.min() < -2048 or data.max() > 2047:
        raise ValueError("sample outside signed 12 bits")
    data.astype("<i2").tofile(folder / "input.iq")
    (folder / "commands").write_text("".join(f"{t} {w}\n" for t, w in sorted(stim.words.items())))
    subprocess.run([exe, "input.iq", "commands", "run.trace", "tx.iq", "cpu.bin", "irq.trace"], cwd=folder, check=True)
    core, = verilog_files(OPTIONS["soc_core"], OPTIONS["soc_aes"])
    meta = dict(core_sha256=digest(core), schema=2, clock="sync pre-edge", options=OPTIONS, firmware=digest(firmware("SDRSOC_OTRCP_FW")),
                simulator=digest(exe), rtlil=digest(exe.parent.parent / "dut.il"),
                trace=digest(folder / "run.trace"), quiet=max(stim.words)+1,
                probes=probes, air=air, activity=activity, seed=seed, tail=tail, sources=dict(radio="MegaPhy", outputs="pkt and tx_i/q"),
                files={f: digest(folder / f) for f in ("commands", "input.iq", "tx.iq", "cpu.bin", "irq.trace")})
    (folder / "run.trace.json").write_text(json.dumps(meta, indent=2)+"\n")


def received(rows, spinel_src):
    """Return (clock, path, channel, PSDU) at each complete observation."""
    from megagw.top.megaphy_cases import stream_raw_rx

    packets = {}
    for row in rows:
        if not row.valid:
            continue
        src, kind = row.word >> 26, row.word >> 24 & 3
        if src != spinel_src and src >= 11:
            continue
        if kind == 1:
            packets.setdefault(src, bytearray()).append(row.word & 255)
        elif kind == 2:
            packet = bytes(packets.pop(src, b""))
            if src == spinel_src:
                for rx in stream_raw_rx(hdlc.unframe(packet)):
                    yield row.clock, "forward", rx["channel"], rx["psdu"]
            else:
                if not row.word & 1:
                    raise ValueError(f"receiver rejected CRC at {row.clock}")
                yield row.clock, "receiver", src + 11, packet


def occupied_channel(burst, offsets):
    # Downsampling in the decoder can alias two distinct carrier offsets.
    # Identify the carrier from the original 60 MS/s samples first.
    ticks, values = zip(*burst)
    if not np.all(np.diff(ticks) == 2):
        raise ValueError("nonuniform transmit sample clocks")
    power = abs(np.fft.fft(values)) ** 2
    freq = np.fft.fftfreq(len(values)) * 60
    occupied = [(ch, mhz) for ch, mhz in offsets
                if power[np.abs(freq - mhz) < 1.5].sum() > power.sum() / 2]
    if len(occupied) != 1:
        raise ValueError(f"unclear carrier at {ticks[0]}")
    return occupied[0]


def transmitted(samples, offsets):
    """Decode every active burst on the configured channels, independently of order."""
    from megagw.top.megaphy_cases import tx_bursts, zig_tx_frames

    for burst in tx_bursts([(int(c), complex(i, q)) for c, i, q in samples], gap=8):
        channel, offset = occupied_channel(burst, offsets)
        frames = [body for size, body, ok in zig_tx_frames(burst, offset) if size == len(body) and ok]
        if len(frames) != 1:
            raise ValueError(f"expected one decodable frame at {burst[0][0]}, got {len(frames)}")
        body = frames[0]
        kind = "ack" if body[0] & 7 == 2 else "transmit"
        yield burst[-1][0], kind, channel, body


def air_check(air, observations, end, limit, probes=()):
    """A transmitted frame, its raw receiver output and host copy are distinct obligations."""
    paths = ("receiver", "forward", "ack")
    events = {name: [] for name in paths}
    expected = {}
    for f in air:
        if not 0 <= f["first"] <= f["last"] < end or f["seq"] in expected:
            raise ValueError("incomplete injection or duplicate sequence")
        expected[f["seq"]] = f
        for path in paths:
            events[path].append(Event(f["last"], 0, "accept", f["seq"], limit))
    for p in probes:
        if p.get("set") != 113:
            continue
        tx = bytes.fromhex(p["value"])
        length = int.from_bytes(tx[:2], "little")
        if len(tx) != length + 3 or length < 5 or tx[4] in expected:
            raise ValueError("invalid or ambiguous transmit request")
        expected[tx[4]] = dict(channel=tx[-1], mpdu=tx[2:-3].hex())
        events.setdefault("transmit", []).append(Event(p["last"], 0, "accept", tx[4], p.get("limit", limit)))
    for clock, path, channel, psdu in observations:
        if len(psdu) < 5 or psdu[2] not in expected:
            raise ValueError(f"unrecognised {path} observation at {clock}")
        seq = psdu[2]
        f = expected[seq]
        want = bytes([2, 0, seq]) if path == "ack" else bytes.fromhex(f["mpdu"])
        if channel != f["channel"]:
            outcome = "wrong_channel"
        elif psdu != want + hdlc.psdu_fcs(want):
            outcome = "wrong_frame"
        else:
            outcome = "ok"
        events[path].append(Event(clock, 0, "reply", seq, outcome=outcome))
    report = {}
    for name, stream in events.items():
        ordered = sorted(stream, key=lambda e: e.clock)
        result = check(ordered, end)
        result["frames"] = []
        for req in ordered:
            if req.kind != "accept":
                continue
            single = check((e for e in ordered if e.key == req.key), end)
            result["frames"].append(dict(seq=req.key, channel=expected[req.key]["channel"],
                                         at=req.clock, elapsed=single["worst"],
                                         issue=single["first"], outcomes=single["outcomes"]))
        report[name] = result
    return report


def verify_extension(short, long):
    """Only a longer observation of the same execution can resolve a missing reply."""
    a, old, cutoff = load_trace(short / "run.trace")
    b, new, end = load_trace(long / "run.trace")
    if end <= cutoff or old != [row for row in new if row.clock < cutoff]:
        raise ValueError("not a trace extension")
    for key in ("firmware", "rtlil", "simulator", "options", "probes", "air", "activity"):
        if a[key] != b[key]:
            raise ValueError(f"changed {key}")
    if a["files"].keys() != b["files"].keys():
        raise ValueError("changed recording streams")
    for key in a["files"]:
        f, g = short / key, long / key
        if digest(f) != a["files"][key] or digest(g) != b["files"][key]:
            raise ValueError(f"recording hash mismatch for {key}")
        first, second = f.read_bytes(), g.read_bytes()
        if key == "commands":
            same = first == second
        elif key == "irq.trace":
            same = first.splitlines() == [line for line in second.splitlines() if int(line.split()[0]) < cutoff]
        elif key == "input.iq":
            same = len(first) == 2*(cutoff-8) and second.startswith(first)
        else:
            width = 12 if key == "tx.iq" else 20
            same = (len(first) % width == len(second) % width == 0 and second.startswith(first)
                    and (len(first) == len(second) or
                         int.from_bytes(second[len(first):len(first)+4], "little") >= cutoff))
        if not same:
            raise ValueError(f"divergent prefix in {key}")


def replay(folder, limit):
    meta, rows, end = load_trace(folder / "run.trace")
    for f, sha in meta["files"].items():
        if digest(folder / f) != sha:
            raise ValueError(f"changed recording {f}")
    if (folder / "input.iq").stat().st_size != (end - 8)*2:
        raise ValueError("trace and input sample count disagree")
    commands = [tuple(map(int, line.split())) for line in (folder / "commands").read_text().splitlines()]
    if commands != [(s.clock, s.host_cmd) for s in rows if s.host]:
        raise ValueError("command transcript mismatch")
    report = observe(meta["probes"], rows, end, limit)
    tx = np.fromfile(folder / "tx.iq", dtype="<i4").reshape(-1, 3)
    src, = {p["src"] for p in meta["probes"] if p["lane"] == 2}
    observations = list(received(rows, src)) + list(transmitted(tx, meta["options"]["zigbee"]))
    report.update(air_check(meta["air"], observations, end, limit, meta["probes"]))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--extends", type=Path, help="verify against this shorter run")
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--channels", nargs="+", type=int, default=[13, 16, 12])
    parser.add_argument("--tail", type=int, default=0, help="extra observation clocks after the normal end")
    parser.add_argument("--payload", type=bytes.fromhex, default=b"example", help="TX payload as hex")
    parser.add_argument("--rx-payload", type=bytes.fromhex, default=b"rx", help="RX payload as hex")
    parser.add_argument("--activity", type=Path)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--limit", type=int, default=120000)
    args = parser.parse_args()
    if args.record:
        record(args.folder, args.channels, args.seed, json.loads(args.activity.read_text()) if args.activity else [], args.payload, args.tail, args.rx_payload)
    if args.extends:
        verify_extension(args.extends, args.folder)
    result = replay(args.folder, args.limit)
    print(json.dumps(result, indent=2))
    raise SystemExit(not passed(result))
