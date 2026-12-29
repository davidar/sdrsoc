# SPDX-License-Identifier: MIT
"""sdrsoc.regmap: parsing, the cache, and the rules the loader adds to SystemRDL's."""
import copy, json, shutil, sys
import pytest
from systemrdl import RDLCompileError

from sdrsoc import iface, regmap
from sdrsoc.regmap import model, source

HERE = source.HERE
MAP_RDL = """`include "props.rdl"
addrmap m {
    interface_version = 7;
    addrmap { window_size=64; writable_below=8; default sw = r; default hw = w;
        reg { field {} a[0:0]; field { sw=rw; hw=r; } b[7:4] = 3; } CAPS @0x0;
        reg { %s } X @0x4;
        %s
    } win @0x100;
};
"""
COUNTER = 'needs="CAPS.a"; field { counter; kind=kind_e::fault; why="because"; } n[31:0];'


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache")); return tmp_path / "cache" / "sdrsoc"


@pytest.fixture
def write(tmp_path):
    def w(x=COUNTER, more=""):
        p = tmp_path / "m.rdl"; p.write_text(MAP_RDL % (x, more)); return str(p)
    return w


# ---- the cache
def test_the_cache_serves_what_was_parsed(cache, write, monkeypatch):
    t = source.load(write(), "m"); (f,) = cache.iterdir()
    monkeypatch.setattr(source, "parse", lambda *a: pytest.fail("parsed again"))
    assert source.load(write(), "m") == t == json.loads(f.read_text())["table"]


@pytest.mark.parametrize("damage", ["", "{", "[]", '{"key": "x", "table": {}}'])
def test_a_damaged_cache_is_parsed_over(cache, write, damage):
    t = source.load(write(), "m"); (f,) = cache.iterdir(); f.write_text(damage)
    assert source.load(write(), "m") == t == json.loads(f.read_text())["table"]


def test_no_cache_directory_is_only_slower(tmp_path, write, monkeypatch):
    (tmp_path / "file").write_text(""); monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file"))
    assert source.load(write(), "m")["name"] == "m"


def test_a_changed_input_is_another_key(tmp_path, write):
    p = write(); shutil.copy(HERE + "/props.rdl", tmp_path); k = {source.key(p, "m")}
    (tmp_path / "m.rdl").write_text("// x\n"); k.add(source.key(p, "m"))
    (tmp_path / "props.rdl").write_text("// y\n"); k.add(source.key(p, "m"))
    assert len(k) == 3


def test_a_missing_parser_is_named(write, monkeypatch):
    monkeypatch.setitem(sys.modules, "systemrdl", None); monkeypatch.delitem(sys.modules, "sdrsoc.regmap.rdlread", raising=False)
    monkeypatch.delattr(regmap, "rdlread", raising=False)
    with pytest.raises(ModuleNotFoundError, match="needs the Python package systemrdl-compiler"): source.load(write(), "m")


# ---- reading
def test_a_small_map(write):
    m = regmap.load(write('needs="CAPS.a"; pops; field { is_signed; } s[15:0]; field { counter; incrsaturate; kind=kind_e::\\none; } c[31:16];',
                          "reg { field {} got[0:0]; field { sw=w; hw=r; } ask[0:0]; field { sw=rw; hw=w; onwrite=woclr; } was[1:1] = 0; } Y @0x8;"), "m")
    x, y, c = m.reg("win", "X"), m.reg("win", "Y"), m.reg("win", "CAPS")
    assert m.interface_version == 7 and x.address() == 0x104 and x.access == "ro" and c.access == "rw"
    assert c.fields["b"].reset == 3 and c.fields["b"].bits == 0xF0 and c.reset is None
    assert x.decode(0x0001FFFF) == {"s": -1, "c": 1} and x.fields["c"].count == "saturates" and x.pops
    assert y.decode(3) == {"got": 1, "was": 1} and y.fields["was"].onwrite == "woclr"        # `ask` is in what is written, not in what is read
    assert m.has(x, {"CAPS": 1}) and not m.has(x, {"CAPS": 0x30})
    with pytest.raises(model.MapError): m.has(x, {})


@pytest.mark.parametrize("x,more,says", [
    ('needs="CAPS.zz"; field {} n[31:0];', "", "no such one-bit field"),
    ("field { counter; kind=kind_e::fault; } n[31:0];", "", "without a reason"),
    ('field { kind=kind_e::loss; why="because"; } n[31:0];', "", "neither a counter nor a level"),
    ("field { bad_if=level_e::\\set; } n[1:0];", "", "one bit"),
    ('optional; needs="CAPS.a"; field {} n[31:0];', "", "one way of being present"),
    ("field { onread=rclr; } n[31:0];", "", "onread is not read"),
    ("field { counter; } n[31:0];", "", "decide who hears about it"),
    ("field {} n[31:0];", "reg { field { sw=rw; hw=r; } v[31:0] = 0; } Y @0x20;", "refuses writes"),
])
def test_what_the_loader_refuses(write, x, more, says):
    with pytest.raises(ValueError, match=says): regmap.load(write(x, more), "m")


@pytest.mark.parametrize("x,more", [
    ("field {} n[31:0]; field {} m[4:4];", ""),                              # bits twice
    ("field {} n[31:0];", "reg { field {} v[31:0]; } Y @0x4;"),              # an address twice
    ('field { kind=3; why="because"; counter; } n[31:0];', ""),              # a property of the wrong type
    ("field { knd=kind_e::fault; } n[31:0];", ""),                           # a property nobody declared
])
def test_what_the_language_refuses(write, x, more):
    with pytest.raises(RDLCompileError): regmap.load(write(x, more), "m")


# ---- the hash
def test_canonical_text(write):
    """The exact lines, because hosts compare hashes with those of images built long ago. A change here is a new HASH_FORMAT."""
    m = regmap.load(write(), "m")
    assert m.canonical({"CAPS": 0}) == {"win": "window win 00000100 40 map 8", "win.CAPS": "register win.CAPS 00000100 1 - a:0:0:r:-:- b:7:4:rw:3:-"}
    c = m.canonical({"CAPS": 1}); assert c["win.X"] == "register win.X 00000104 1 - n:31:0:r:-:wraps"
    assert m.hash({"CAPS": 1}) == model.canonical_hash(c) != m.hash({"CAPS": 0})


@pytest.mark.parametrize("same,change", [
    (True, lambda r: r.update(desc="x")), (True, lambda r: r["fields"][0].update(why="another")), (True, lambda r: r.update(name="Z", key="X")),
    (False, lambda r: r.update(name="Z")), (False, lambda r: r.update(offset=8)), (False, lambda r: r["fields"][0].update(hi=30)),
    (False, lambda r: r.update(pops=True)), (False, lambda r: r["fields"][0].update(onwrite="woclr"))])
def test_the_hash_follows_what_a_host_relies_on(write, same, change):
    t = source.load(write(), "m"); u = copy.deepcopy(t); change(u["windows"][0]["registers"][1])
    assert (model.Map(u).hash({"CAPS": 1}) == model.Map(t).hash({"CAPS": 1})) is same


# ---- the SoC's own map
def test_the_socs_map():
    assert iface.VERSION == 1 and iface.REG["TMR_CMP"].address() == 0x8000100C
    rows = iface.text().splitlines(); assert len(rows) == len(iface.REG) and rows[0].startswith("0x0000 ro IRQ_PEND")
    assert [w for w in iface.MAP.windows if iface.page(w) != list(iface.MAP.windows).index(w)] == []
