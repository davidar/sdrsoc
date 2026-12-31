# SPDX-License-Identifier: MIT
"""The Soc on Verilator with tb_soc.v around it, which stands in for as much of the radio as a test needs.

    run([(clock, command word), ...], cycles, firmware=...) -> (packet words, merged command words, ends of frames), each with its clock

A network page behind Soc(net=True) is not this package's. To simulate one, pass net_top=CLASS and net=(first, every, until):
CLASS(firmware, ram_words) is an Elaboratable with the Soc and the page on one clock, whose ports() are the Soc's less its xio_ports(), plus
i_data (32) / i_last / i_valid / i_ready / i_len (16) and o_data (32) / o_last / o_valid / o_ready. Its Soc needs trng="model". tb_soc.v
feeds net_frames into the input stream, over and over, one every `every` clocks from `first` to `until`.
"""
import dataclasses, functools, re, subprocess, tempfile
from pathlib import Path

from ..radio import CapturePort
from ..soc import Soc, verilog_files
from . import fwradio as F, programs
from .fwradio import FIRMWARE_RADIO
from .tools import verilate

HERE = Path(__file__).resolve().parent
CAPTURES = (CapturePort(name="aux", positions=2), CapturePort(name="small", positions=1, buf_len=8))    # run(captures=True)


@functools.cache
def build(firmware, cycles, ram_words=65536, trace=False, frames=(0, 0, 1), reply=None, net=None, aes="aes128", net_top=None, captures=False):
    """reply: (length, clocks after "done"[, clocks between replies])"""
    if bool(net) != bool(net_top): raise ValueError("net and net_top go together: this package has no network page of its own")
    radio = dataclasses.replace(FIRMWARE_RADIO, captures=CAPTURES) if captures else FIRMWARE_RADIO
    soc = net_top(firmware, ram_words) if net else Soc(firmware, ram_words=ram_words, radio=radio, aes=aes, trng="model")
    d = [f"-DCYCLES={cycles}", f"-DFRAMES={frames[0]}", f"-DFRAME0={frames[1]}", f"-DFRAME_EVERY={frames[2]}"]
    if trace: d += ["-DTRACE"]
    if captures: d += ["-DCAPS"]
    if reply: d += ["-DREPLY", f"-DREPLY_LEN={reply[0]}", f"-DREPLY_AFTER={reply[1]}", *(f"-DREPLY_GAP={g}" for g in reply[2:]),
                     f"-DSRC_BLE=6'd{FIRMWARE_RADIO.src_ble_result}", *(f"-D{n}={getattr(F, n)}" for n in ("OP_BLE_PUSH3", "OP_BLE_PUSH1", "OP_BLE_SET", "OP_BLE_AT", "BLE_SLOT0"))]
    if net: d += ["-DNET", f"-DNET0={net[0]}", f"-DNET_EVERY={net[1]}", f"-DNET_UNTIL={net[2]}"]
    return verilate("soc", soc, "soc", soc.ports(), [*verilog_files(aes=aes), HERE / "tb_soc.v"], ["--binary", "--top-module", "tb", *d])


def run(cmds, cycles=200000, firmware=None, trace=False, frames=(0, 0, 1), reply=None, net=None, net_frames=(), aes="aes128", net_top=None,
        captures=False):
    """firmware: default programs/hello.c. frames: (count, first clock, clocks apart) of made-up frames on BLE position 12. reply: (bytes, clocks
    after the firmware's first transmission is done[, clocks between replies]): a frame for its receiver. With trace or reply the
    raw output is returned too; with net, last, the blocks that the network page sent, as (clock, bytes). captures: the radio has
    CAPTURES too, each with a frame of 12 bytes 300 clocks after every BLE frame's start."""
    exe = build(firmware or programs.build("hello"), cycles, trace=trace, frames=frames, reply=(len(reply[0]), *reply[1:]) if reply else None,
                net=tuple(net) if net else None, aes=aes, net_top=net_top, captures=captures)
    lines = []
    for fr in net_frames:
        b = b"\0\0" + bytes(fr); b += bytes(-len(b) % 4)
        ws = [int.from_bytes(b[i:i + 4], "little") for i in range(0, len(b), 4)]
        lines += [f"{(len(fr) << 48) | ((k == len(ws) - 1) << 32) | w:016x}\n" for k, w in enumerate(ws)]
    assert len(lines) <= 16384 and len(cmds) <= 4096
    with tempfile.TemporaryDirectory(prefix="soc-") as d:
        d = Path(d)
        (d / "net.hex").write_text("".join(lines) or "0\n")
        (d / "reply.hex").write_text("".join(f"{b:02x}\n" for b in (reply[0] if reply else b"\0")))
        (d / "cmds.hex").write_text("".join(f"{w:08x}\n" for _, w in cmds) or "0\n")
        (d / "at.hex").write_text("".join(f"{c:08x}\n" for c, _ in cmds) + "ffffffff\n")
        out = subprocess.run([str(exe)], cwd=d, check=True, capture_output=True, text=True).stdout
    words = [(int(c), int(v, 16)) for c, v in re.findall(r"^W (\d+) ([0-9a-f]+)", out, re.M)]
    merged = [(int(c), int(v, 16)) for c, v in re.findall(r"^C (\d+) ([0-9a-f]+)", out, re.M)]
    eofs = [int(c) for c in re.findall(r"^E (\d+)", out, re.M)]
    res = (words, merged, eofs, out) if trace or reply else (words, merged, eofs)
    if net:
        blocks, cur = [], []
        for c, v, last in re.findall(r"^N (\d+) ([0-9a-f]+) (\d)", out, re.M):
            cur.append(int(v, 16))
            if last == "1":
                blocks.append((int(c), b"".join(w.to_bytes(4, "little") for w in cur))); cur = []
        res = res + (blocks,)
    return res


def mailbox_words(data):
    """op_mailbox words for a packet to the CPU"""
    return [(FIRMWARE_RADIO.op_mailbox << 24) | b | ((k == len(data) - 1) << 8) for k, b in enumerate(data)]


def packets(words):
    """src_mailbox words -> [(clock of the end mark, bytes, count in the end mark)], [(clock, report type, index, value)]"""
    out, cur = [], bytearray()
    reps = []
    for c, w in words:
        assert w >> 26 == FIRMWARE_RADIO.src_mailbox, hex(w)
        kind = (w >> 24) & 3
        if kind == 1: cur.append(w & 0xFF)
        elif kind == 2: out.append((c, bytes(cur), w & 0xFFFF)); cur = bytearray()
        elif kind == 3: reps.append((c, (w >> 20) & 15, (w >> 16) & 15, w & 0xFFFF))
        else: raise AssertionError("kind 0 from the mailbox")
    return out, reps
