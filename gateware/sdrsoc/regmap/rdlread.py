# SPDX-License-Identifier: MIT
"""SystemRDL -> the plain table that model.py loads. The only module that needs the parser (systemrdl-compiler, MIT).

Read from the file: names, offsets, arrays, field bits, sw access, reset, desc, encode, and of the standard behaviour
properties `counter`, `incrsaturate`, `stickybit` and `onwrite`; the properties of props.rdl. Every other standard property
(onread, intr, ...) is refused by name, so that a rule somebody wrote down cannot be dropped in silence.

The map's shape: a top address map whose children are windows, each an `external mem` or an address map; inside the latter,
registers, or register files one level deep ("groups").
"""
import os

from systemrdl import RDLCompiler
from systemrdl.node import AddrmapNode, FieldNode, MemNode, RegfileNode, RegNode

HERE = os.path.dirname(os.path.abspath(__file__))
REG_PROPS = ("desc", "needs", "optional", "proven_by", "since_protocol", "cleared_by", "mirrors", "key", "stalls", "pops")
FIELD_PROPS = ("desc", "why", "also", "is_signed", "key", "option", "wire_version")
WINDOW_PROPS = ("desc", "bus_name", "window_size", "window_access", "writable_below", "bad_write", "bad_read")
KNOWN = {"sw", "hw", "reset", "encode", "counter", "incrsaturate", "saturate", "stickybit", "onwrite", "kind", "bad_if", "name", "regwidth", "accesswidth",
         "mementries", "memwidth", "addressing", "interface_version"} | set(REG_PROPS) | set(FIELD_PROPS) | set(WINDOW_PROPS)


class MapError(ValueError): pass


def _props(node, names):
    d = {}
    for n in names:
        v = node.get_property(n, default=None) if n not in ("desc",) else node.get_property("desc")
        if v is not None and v is not False: d[n] = v
    return d


def _known(node):
    odd = set(node.list_properties()) - KNOWN
    if odd: raise MapError("%s: property %s is not read by rdlread.py" % (node.get_path(), ", ".join(sorted(odd))))


def _enum(e): return {m.name: dict({"value": m.value}, **({"desc": m.rdl_desc} if m.rdl_desc else {})) for m in e}


def _field(f, enums):
    _known(f)
    d = {"name": f.inst_name, "hi": f.high, "lo": f.low, "sw": f.get_property("sw").name}
    r = f.get_property("reset")
    if r is not None: d["reset"] = int(r)
    if f.get_property("counter"): d["count"] = "saturates" if f.get_property("incrsaturate") else "wraps"
    if f.get_property("stickybit"): d["count"] = "sticky"
    if f.get_property("onwrite") is not None: d["onwrite"] = f.get_property("onwrite").name
    k = f.get_property("kind", default=None)
    if k is None and "count" in d: raise MapError("%s: a counter without a kind: decide who hears about it (kind_e)" % f.get_path())
    if k is not None and k.name != "none": d["kind"] = k.name
    b = f.get_property("bad_if", default=None)
    if b is not None: d["bad_if"] = b.name
    e = f.get_property("encode")
    if e is not None:
        n = e.type_name[:-2] if e.type_name.endswith("_e") else e.type_name
        enums[n] = _enum(e); d["enum"] = n
    d.update(_props(f, FIELD_PROPS))
    return d


def _reg(r, offset, group, enums):
    _known(r)
    d = {"name": r.inst_name, "offset": offset}
    if group: d["group"] = group
    if r.is_array:
        if len(r.array_dimensions) != 1 or r.array_stride != 4: raise MapError("%s: only plain arrays of words" % r.get_path())
        d["n"] = r.array_dimensions[0]
    if r.get_property("regwidth") != 32: raise MapError("%s: registers are 32 bits" % r.get_path())
    d.update(_props(r, REG_PROPS))
    d["fields"] = [_field(f, enums) for f in r.fields()]
    return d


def _window(w, enums):
    _known(w)
    d = {"name": w.inst_name, "base": w.raw_absolute_address, "size": w.get_property("window_size", default=None) or w.size}
    d.update({k: v for k, v in _props(w, WINDOW_PROPS).items() if k != "window_size"})
    if isinstance(w, MemNode):
        d["memory"] = w.get_property("sw").name
        d["registers"] = [_reg(r, r.raw_address_offset, None, enums) for r in w.children(unroll=False)]
        return d
    regs = []
    for c in w.children(unroll=False):
        if isinstance(c, RegNode): regs.append(_reg(c, c.raw_address_offset, None, enums))
        elif isinstance(c, RegfileNode):
            _known(c)
            bad = c.get_property("bad_write", default=None)
            d.setdefault("groups", {})[c.inst_name] = dict({"offset": c.address_offset}, **({"bad_write": bad} if bad else {}))
            regs += [_reg(r, c.raw_address_offset + r.raw_address_offset, c.inst_name, enums) for r in c.children(unroll=False)]
        else: raise MapError("%s: unexpected %s" % (c.get_path(), type(c).__name__))
    d["registers"] = regs
    return d


def read(path, top, words=None):
    """The table of address map `top` in the file at `path`; `words`: an address map of word layouts that are at no address."""
    c = RDLCompiler()
    c.compile_file(path, incl_search_paths=[HERE])
    enums = {}
    t = c.elaborate(top).top
    _known(t)
    d = {"table_format": 1, "name": t.inst_name, "windows": [_window(w, enums) for w in t.children(unroll=False)]}
    v = t.get_property("interface_version", default=None)
    if v is not None: d["interface_version"] = v
    if words:
        d["words"] = [_reg(r, 0, None, enums) for r in c.elaborate(words).top.children(unroll=False)]
        for r in d["words"]: del r["offset"]
    d["enums"] = enums
    return d
