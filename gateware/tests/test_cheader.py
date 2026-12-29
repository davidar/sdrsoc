# SPDX-License-Identifier: MIT
"""sdrsoc.cheader: the firmware's message structs as host tools read them."""
import pytest

from sdrsoc import cheader as H


def test_message_structs():
    core, radio, otrcp = H.health_pages(); p = H.panic_record()
    assert core.names[:3] == ("uptime_us", "total_k", "idle_k") and core.names[-1] == "panic_us" and all(w == 4 for s in (core, radio, otrcp) for _n, w, _s in s.fields)
    assert p.names == ("magic", "seen", "boots", "panics", "what", "a", "b", "us") and p.size == 32
    assert p.unpack(bytes(range(9))) == {"magic": 0x03020100, "seen": 0x07060504}
    t = H.struct(H.FIRMWARE / "ble/driver/include/ble/soc_phystat.h", "soc_role_stats")
    assert t.size == 56 and dict((n, s) for n, _w, s in t.fields)["per_err_sum"] is True


def test_a_struct_it_cannot_read_is_refused(tmp_path):
    p = tmp_path / "h"; p.write_text("struct a { uint32_t x[4]; };\nstruct b { uint8_t x, y; };\n")
    assert H.struct(p, "b").names == ("x", "y")
    for n in "ac":
        with pytest.raises(ValueError, match="struct " + n): H.struct(p, n)
