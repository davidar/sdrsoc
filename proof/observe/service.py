# SPDX-License-Identifier: MIT
"""Drive independent host requests and check every request through the joint bench."""
import argparse
import json
from collections import deque
from pathlib import Path

from joint import capture, load_trace, decode
from monitor import Event, check


def schedule(b, radio, requests):
    from sdrsoc.otrcp_regs import rx2_words
    from sdrsoc.sim.hdlc import frame

    probes = []
    for item in requests:
        at = b.cyc + item["at"]
        if "hci" in item:
            lane, src, key, prop = 1, radio.src_mailbox, item["hci"], None
            words = [radio.op_mailbox << 24 | x for x in (1, key & 255, key >> 8, 256)]
        else:
            lane, src, key = 2, radio.src_rcp_mailbox, item["tid"]
            setting = "set" in item
            prop = item["set" if setting else "get"]
            if not 0 < key < 16 or not 0 < prop < 128:
                raise ValueError("expected unique Spinel TID and single-byte property")
            value = bytes.fromhex(item["value"]) if setting else b""
            words = rx2_words(radio, frame(bytes([0x80 | key, 3 if setting else 2, prop]) + value))
        last = b.host(words, at, gap=8)
        probes.append(dict(item, lane=lane, src=src, key=key, prop=prop,
                           start=at, last=last, words=words, gap=8))
    return probes


def response(lane, packet):
    """Return identity and outcome. Ignore only identifiable unsolicited events."""
    if lane == 1:
        if len(packet) < 3 or packet[0] != 4 or len(packet) != 3 + packet[2]:
            raise ValueError("invalid HCI event")
        if packet[1] != 14:
            return None
        op = int.from_bytes(packet[4:6], "little")
        if op == 0 and len(packet) == 6:  # initial command credits
            return None
        if len(packet) < 7:
            raise ValueError("short command complete")
        return op, "error" if packet[6] else "ok", None, bytes(packet)
    from sdrsoc.sim.hdlc import unframe
    frames = unframe(packet)
    if len(frames) != 1 or len(frames[0]) < 4:
        raise ValueError("invalid Spinel response")
    raw = frames[0]
    if raw[0] == 0x80:
        return None
    if raw[0] >> 4 != 8 or raw[1] != 6:
        raise ValueError("unexpected Spinel response")
    return raw[0] & 15, "error" if raw[2] == 0 else "ok", raw[2], raw[3:]


def observe(probes, rows, end, limit):
    # The schedule is independent of replies. Every planned host beat must
    # appear exactly once, even if the CPU never makes another bus access.
    beats, by_key, sources = {}, {}, {}
    for p in probes:
        lane = p["lane"]
        identity = lane, p["key"]
        if identity in by_key:
            raise ValueError("ambiguous response identity")
        by_key[identity] = p
        sources[p["src"]] = lane
        for i, word in enumerate(p["words"]):
            tick = p["start"] + i * p["gap"]
            if tick in beats or (tick == p["last"]) != bool(word & 256):
                raise ValueError("invalid probe schedule")
            beats[tick] = lane, word, identity
    if not beats:
        raise ValueError("no scheduled probes")
    first = min(beats)
    queues = {1: deque(), 2: deque()}
    packets = {1: bytearray(), 2: bytearray()}
    packet_start = {}
    sent, consumed, replied, dropped = set(), {}, {}, set()
    events = {1: [], 2: []}
    for row in rows:
        t = row.clock
        if t >= first and (row.reset or not row.run):
            raise ValueError(f"reset during service window at {t}")
        if t in beats:
            lane, word, identity = beats.pop(t)
            if not row.host or row.host_cmd != word or row.accept not in (0, lane):
                raise ValueError(f"unexpected host beat at {t}")
            if row.accept:
                queues[lane].append((word & 511, identity))
            else:
                dropped.add(identity)
            if word & 256:
                sent.add(identity)
                events[lane].append(Event(t, 0, "accept", identity[1], by_key[identity].get("limit", limit)))
        elif row.accept:
            raise ValueError(f"unscheduled mailbox input at {t}")
        for lane in (1, 2):
            if row.read & lane:
                q = queues[lane]
                data = row.hci if lane == 1 else row.spinel
                if not q or q[0][0] != data:
                    raise ValueError(f"unexpected mailbox dequeue at {t}")
                _, identity = q.popleft()
                if data & 256:
                    consumed[identity] = t
        if not row.valid or row.word >> 26 not in sources:
            continue
        lane = sources[row.word >> 26]
        kind = row.word >> 24 & 3
        packet = packets[lane]
        if kind == 1:
            if not packet:
                # Timestamp the first byte to reject replies already underway.
                packet_start[lane] = t
            packet.append(row.word & 255)
        elif kind == 2:
            if not packet or len(packet) != row.word & 65535:
                raise ValueError(f"bad mailbox packet length at {t}")
            result = response(lane, packet)
            packet.clear()
            if result is None:
                continue
            key, outcome, prop, value = result
            identity = lane, key
            if identity not in consumed or packet_start[lane] <= consumed[identity] or identity in replied:
                raise ValueError(f"stale or duplicate reply at {t}")
            probe = by_key[identity]
            if probe.get("status_reply"):
                # Spinel STREAM_RAW completes with LAST_STATUS, not a property echo.
                outcome = "ok" if prop == 0 and value[:1] == b"\x00" else "error"
            elif outcome == "ok":
                if prop != probe["prop"]:
                    outcome = "wrong_property"
                elif "value" in probe and bytes.fromhex(probe["value"]) != value:
                    outcome = "wrong_value"
                elif "reply_length" in probe and len(value) != probe["reply_length"]:
                    outcome = "wrong_length"
            replied[identity] = t
            events[lane].append(Event(t, 0, "reply", key, outcome=outcome))
    if beats or sent != by_key.keys():
        raise ValueError("missing scheduled host beats")
    report = {name: check(events[lane], end) for lane, name in [(1, "hci"), (2, "spinel")] if events[lane]}
    measurements = {}
    expected = [p for p in probes if "effect" in p]
    if expected:
        report["effects"] = effects(expected, consumed, rows, end, limit, measurements)
    report["requests"] = []
    for identity, p in by_key.items():
        stage = ("dropped" if identity in dropped else "unread" if identity not in consumed
                 else "unanswered" if identity not in replied else "replied")
        info = dict(request=f'HCI {p["key"]:#06x}' if p["lane"] == 1 else f'Spinel {p["key"]}',
                    stage=stage, clock=p["last"])
        if identity in consumed:
            info["read"] = consumed[identity] - p["last"]
        if identity in replied:
            info["reply"] = replied[identity] - p["last"]
        if "effect" in p:
            info["expected"] = p["effect"]
            info.update(measurements.get(p["last"], {}))
        report["requests"].append(info)
    return report


def effects(probes, consumed, rows, end, limit, measurements):
    """One obligation per host request, independent of the firmware reply."""
    # Check ordering and word identity with the joint adapter. The service
    # check uses its own wall deadline and imposes no host silence here.
    commands, _, _ = decode(rows, end, end)
    puts = {e.clock: e.key for e in commands if e.kind == "reply"}
    events = []
    pending = {}
    for p in sorted(probes, key=lambda item: item["last"]):
        word = int(p["effect"], 0)
        pending.setdefault(word, deque()).append(p)
        events.append(Event(p["last"], 0, "accept", p["last"], limit))
    for row in rows:
        if not row.cpu or row.out not in pending:
            continue
        candidates = pending[row.out]
        if not candidates:
            continue
        p = candidates[0]
        # Only a fresh enqueue after consumption counts. Once a second
        # matching request has been read, attribution is ambiguous.
        if len(candidates) > 1:
            other = candidates[1]
            second = consumed.get((other["lane"], other["key"]))
            if second is not None and puts[row.clock] > second:
                raise ValueError("ambiguous untagged effect")
        read = consumed.get((p["lane"], p["key"]))
        if read is None or puts[row.clock] <= read:
            continue
        measurements[p["last"]] = dict(enqueue=puts[row.clock] - p["last"],
                                       gate=row.clock - p["last"], passed=bool(row.passed))
        candidates.popleft()
        events.append(Event(row.clock, 0, "reply", p["last"], outcome="ok" if row.passed else "refused"))
    return check(sorted(events, key=lambda e: e.clock), end)


def passed(report):
    return (all(item["stage"] == "replied" for item in report["requests"])
            and all(report[name]["status"] == "ok" and set(report[name]["outcomes"]) == {"ok"}
                    for name in report if name != "requests"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--limit", type=int, default=120000)
    parser.add_argument("--burst", nargs=2, type=int, metavar=("START", "LENGTH"))
    parser.add_argument("--plan", type=Path, default=Path(__file__).with_name("requests.json"))
    args = parser.parse_args()
    if args.record:
        requests = json.loads(args.plan.read_text())
        clocks = max(p["at"] for p in requests) + args.limit + 4096
        capture(args.path, "min_strict", clocks, args.burst, lambda b, p: schedule(b, p, requests))
    meta, rows, end = load_trace(args.path)
    report = observe(meta["probes"], rows, end, args.limit)
    print(json.dumps(report, indent=2))
    raise SystemExit(not passed(report))
