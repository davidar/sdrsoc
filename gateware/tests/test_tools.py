# SPDX-License-Identifier: MIT
"""sim/tools.py and sim/hdlc.py"""
import pytest

from sdrsoc.sim import hdlc, tools


@pytest.mark.parametrize("var", tools.FIRMWARE)
def test_a_missing_image_is_an_error_that_says_how(var, tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "REPO", tmp_path); monkeypatch.delenv(var, raising=False)
    with pytest.raises(FileNotFoundError, match=rf"make .*rv32-otrcp.*\${var} "): tools.firmware(var)
    fw = tmp_path / "fw.bin"; monkeypatch.setenv(var, str(fw))
    with pytest.raises(FileNotFoundError, match=rf"fw\.bin does not exist.*\${var} "): tools.firmware(var)
    fw.write_bytes(b"x")
    with pytest.raises(FileNotFoundError, match="its .elf"): tools.firmware(var)
    (tmp_path / "fw.elf").write_bytes(b"x"); assert tools.firmware(var) == fw


def test_spinel_framing():
    p = bytes(range(256)); f = hdlc.frame(p)
    assert hdlc.unframe(f + f) == [p, p] and f[1:-1].count(b"\x7e") == 0
    with pytest.raises(AssertionError, match="checksum"): hdlc.unframe(f[:9] + bytes([f[9] ^ 1]) + f[10:])
    assert hdlc.psdu_fcs(b"123456789") == (0x2189).to_bytes(2, "little")            # CRC-16/KERMIT's check value
