# SPDX-License-Identifier: MIT
"""A register map as data: takes the table that rdlread.py made, checks it, and answers for addresses, fields, access,
presence in an image, the map hash and LiteX's csr.csv. Standard library only, nothing about a particular device.

    m = Map(rdlread.read("map.rdl", "map"))
    r = m.reg("window", "REGISTER"); r.address(); r.fields["name"].get(word); r.decode(word)
    m.present({"CAPS": word})        # the registers an image with this capability word has
    m.hash({"CAPS": word})           # 32 bits that name the map as built (Map.canonical: what is hashed)
"""
import hashlib

HASH_FORMAT = 1                     # first line of the canonical text: the rule itself can change
KINDS = ("none", "normal", "loss", "fault")


class MapError(ValueError): pass


class Field:
    def __init__(self, reg, d):
        self.reg, self.name, self.hi, self.lo, self.sw = reg, d["name"], d["hi"], d["lo"], d["sw"]
        self.reset = d.get("reset"); self.count = d.get("count"); self.kind = d.get("kind", "none"); self.bad_if = d.get("bad_if")
        self.why, self.also, self.desc = d.get("why", ""), d.get("also"), d.get("desc", "")
        self.signed = bool(d.get("is_signed")); self.enum = d.get("enum"); self.option = d.get("option")
        self.wire_version = d.get("wire_version"); self.onwrite = d.get("onwrite"); self.key = d.get("key", self.name)
        self.width = self.hi - self.lo + 1; self.mask = (1 << self.width) - 1

    def get(self, word):
        """The field's value in a register word."""
        v = (int(word) >> self.lo) & self.mask
        return v - (1 << self.width) if self.signed and v >> (self.width - 1) else v

    @property
    def bits(self): return self.mask << self.lo             # the mask in place

    def put(self, value): return (int(value) & self.mask) << self.lo


class Register:
    def __init__(self, window, d):
        self.window, self.name, self.group, self.offset, self.n = window, d["name"], d.get("group"), d.get("offset"), d.get("n", 1)
        self.desc, self.needs, self.optional = d.get("desc", ""), d.get("needs"), bool(d.get("optional"))
        self.proven_by, self.since_protocol = d.get("proven_by"), d.get("since_protocol")
        self.cleared_by, self.mirrors, self.stalls = d.get("cleared_by"), bool(d.get("mirrors")), bool(d.get("stalls"))
        self.pops = bool(d.get("pops"))
        self.key = d.get("key", self.name)
        self.fields = {}
        for f in d["fields"]:
            if f["name"] in self.fields: raise MapError("%s: field %s twice" % (self.path, f["name"]))
            self.fields[f["name"]] = Field(self, f)

    @property
    def path(self): return ".".join(x for x in (self.window and self.window.name, self.group, self.name) if x)
    @property
    def number(self): return self.offset // 4
    def address(self, i=0): return self.window.base + self.offset + 4 * i
    @property
    def readable(self): return any("r" in f.sw for f in self.fields.values())
    @property
    def writable(self): return any("w" in f.sw for f in self.fields.values())
    @property
    def access(self): return ("r" if self.readable else "") + ("w" if self.writable else "") if self.readable and self.writable else "ro" if self.readable else "wo"
    @property
    def reset(self):
        """The power-up value, or None when a field has none (it is the device's own)."""
        v = [f.reset for f in self.fields.values()]
        return None if None in v else sum(f.put(f.reset) for f in self.fields.values())
    def decode(self, word):
        """{field: value} of a word read here. (Of a write-only register or word layout: of the word written.)"""
        return {n: f.get(word) for n, f in self.fields.items() if "r" in f.sw or not self.readable}


class Window:
    def __init__(self, d):
        self.name, self.base, self.size, self.access = d["name"], d["base"], d["size"], d.get("window_access", "")
        self.bus_name, self.desc, self.memory = d.get("bus_name", d["name"]), d.get("desc", ""), d.get("memory")
        self.writable_below, self.bad_write, self.bad_read = d.get("writable_below"), d.get("bad_write"), d.get("bad_read")
        self.groups = d.get("groups", {})                             # {name: {"offset", "bad_write"}}
        self.registers = [Register(self, r) for r in d["registers"]]


class Map:
    def __init__(self, table):
        if table.get("table_format") != 1: raise MapError("table format %r, this reader knows 1" % table.get("table_format"))
        self.name = table["name"]; self.interface_version = table.get("interface_version")
        self.windows = {w["name"]: Window(w) for w in table["windows"]}
        self.words = {r["name"]: Register(None, r) for r in table.get("words", [])}
        self.enums = {n: {k: v["value"] for k, v in e.items()} for n, e in table["enums"].items()}
        self._by = {}
        for w in self.windows.values():
            for r in w.registers:
                k = (w.name, r.group, r.name)
                if k in self._by: raise MapError("%s: twice" % r.path)
                self._by[k] = r
        self._check()

    # ---- looking things up
    def reg(self, window, name, group=None): return self._by[window, group, name]

    def registers(self, window=None, group="*"):
        return [r for w in self.windows.values() if window in (None, w.name) for r in w.registers if group in ("*", r.group)]

    def window_of(self, address):
        return next((w for w in self.windows.values() if w.base <= address < w.base + w.size), None)

    def errs(self, window, offset, write, protocol=1):
        """Whether a 32-bit access at this byte offset of a window is answered with an error, in an image that has every
        block; of a register that is there, whether its access allows it. A group's rule reaches up to the next group."""
        w = self.windows[window]
        r = next((r for r in w.registers if r.offset <= offset < r.offset + 4 * r.n and (r.since_protocol or 1) <= protocol), None)
        if not write: return not r.readable if r else w.bad_read == "error"
        if r and r.writable: return False
        if w.writable_below is not None: return offset // 4 >= w.writable_below
        g = max((g for g in w.groups.values() if g["offset"] <= offset), key=lambda g: g["offset"], default={})
        return g.get("bad_write", w.bad_write) == "error"

    # ---- rules the description language does not know
    def _capability(self, ref):
        """The field a `needs` names: REGISTER.field, of a register that carries `option`s or is named so in any window."""
        reg, _, field = ref.partition(".")
        for r in self.registers():
            if r.name == reg and field in r.fields and r.fields[field].width == 1: return r.fields[field]
        raise MapError("needs %r: no such one-bit field" % ref)

    def _check(self):
        for w in self.windows.values():
            end = -1
            for r in sorted((r for r in w.registers), key=lambda r: r.offset):
                if r.offset % 4 or r.offset < end or r.offset + 4 * r.n > w.size: raise MapError("%s: offset 0x%x" % (r.path, r.offset))
                end = r.offset + 4 * r.n
        for r in self.registers():
            if r.needs: self._capability(r.needs)
            if r.proven_by and not any(x.name == r.proven_by for x in r.window.registers): raise MapError("%s: proven_by" % r.path)
            if sum(map(bool, (r.needs, r.proven_by, r.optional, r.since_protocol))) > 1: raise MapError("%s: one way of being present" % r.path)
            if r.window.writable_below is not None and r.writable and r.number >= r.window.writable_below:
                raise MapError("%s: writable, but the window refuses writes from 0x%x on" % (r.path, r.window.writable_below))
            for f in r.fields.values():
                n = "%s.%s" % (r.path, f.name)
                if f.kind != "none" and len(f.why) < 4: raise MapError("%s: kind %s without a reason" % (n, f.kind))
                if f.kind != "none" and not f.count and not f.bad_if: raise MapError("%s: kind %s, but neither a counter nor a level" % (n, f.kind))
                if f.count and f.bad_if: raise MapError("%s: a counter and a level" % n)
                if f.bad_if and f.width != 1: raise MapError("%s: a level is one bit" % n)
                if f.reset is not None and f.reset > f.mask: raise MapError("%s: reset" % n)

    # ---- what one image has
    def has(self, r, caps, protocol=1):
        """caps: {capability register name: its word}. optional / proven_by registers count as there: absent, they read 0."""
        if r.since_protocol: return protocol >= r.since_protocol
        if not r.needs: return True
        reg, _, _f = r.needs.partition(".")
        if reg not in caps: raise MapError("%s needs %s: the image's %s was not given" % (r.path, r.needs, reg))
        return bool(self._capability(r.needs).get(caps[reg]))

    def present(self, caps, protocol=1, window=None): return [r for r in self.registers(window) if self.has(r, caps, protocol)]

    def canonical(self, caps, protocol=1):
        """{path: line}: the map as built, one line per window and per register, in address order. In: everything a host
        relies on to read a register right. Out: texts, kinds, wire versions, names of options, order in the file."""
        out = {}
        for w in sorted(self.windows.values(), key=lambda w: w.base):
            out[w.name] = "window %s %08x %x %s %s" % (w.name, w.base, w.size, w.memory or "map",
                                                        "-" if w.writable_below is None else "%x" % w.writable_below)
            for r in sorted(w.registers, key=lambda r: r.offset):
                if not self.has(r, caps, protocol): continue
                fs = ["%s:%d:%d:%s:%s:%s%s" % (f.key, f.hi, f.lo, f.sw, "-" if f.reset is None else "%x" % f.reset, f.count or "-",
                                               (":signed" if f.signed else "") + (":" + f.onwrite if f.onwrite else "")) for f in sorted(r.fields.values(), key=lambda f: f.lo)]
                path = ".".join(x for x in (w.name, r.group, r.key) if x)
                out[path] = "register %s %08x %d %s %s" % (path, r.address(), r.n, "mirror" if r.mirrors else (r.cleared_by or "-").replace(" ", "_"),
                                                            " ".join(fs)) + (" pops" if r.pops else "")
        return out

    def hash(self, caps, protocol=1):
        """32 bits: the first eight hex digits of the SHA-256 of the canonical lines."""
        return canonical_hash(self.canonical(caps, protocol))

    # ---- exports
    def csr_rows(self, caps=None, protocol=1, skip=(), flat_groups=()):
        """LiteX csr.csv rows [(kind, name, address or value, size, mode)] for litex_cli and wishbone-tool. An array becomes one
        row per word (both tools take a size above 1 as one wide register, most significant word first). caps None = every
        register but those of a later protocol. skip: windows without rows. flat_groups: groups whose
        name stays out of the row's name."""
        rows = [("constant", "config_csr_data_width", 32, "", ""), ("constant", "config_bus_address_width", 32, "", "")]
        ws = [w for w in self.windows.values() if w.name not in skip]
        rows += [("csr_base", w.name, w.base, "", "") for w in ws]
        for w in ws:
            for r in w.registers:
                if w.memory or (r.since_protocol or 1) > protocol or (caps is not None and not self.has(r, caps, protocol)): continue
                g = "" if r.group is None or r.group in flat_groups else r.group + "_"
                for i in range(r.n):
                    rows.append(("csr_register", "%s_%s%s%s" % (w.name, g, r.name.lower(), "_%d" % i if r.n > 1 else ""), r.address(i), 1, r.access))
        return rows


def canonical_text(lines): return "regmap %d\n%s\n" % (HASH_FORMAT, "\n".join(lines.values()))
def canonical_hash(lines): return int(hashlib.sha256(canonical_text(lines).encode()).hexdigest()[:8], 16)
