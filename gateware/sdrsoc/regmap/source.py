# SPDX-License-Identifier: MIT
"""The parsed table of an .rdl file: from the cache when nothing it was made from has changed, else parsed (about a second)."""
import hashlib, json, os, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LOADER = ("rdlread.py", "props.rdl")              # what turns an .rdl file into a table, besides the parser


def cache_dir(): return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "sdrsoc")


def key(path, top, words=None):
    """Names the content of everything the table is made from: every .rdl file beside `path`, and the reader."""
    d = os.path.dirname(os.path.abspath(path)); h = hashlib.sha256(repr((os.path.basename(path), top, words)).encode())
    for p in sorted({os.path.join(d, f) for f in os.listdir(d) if f.endswith(".rdl")} | {os.path.join(HERE, f) for f in LOADER}):
        with open(p, "rb") as f: b = f.read()
        h.update(b"%s %d\n" % (os.path.basename(p).encode(), len(b)) + b)
    return h.hexdigest()


def parse(path, top, words=None):
    try: from . import rdlread
    except ModuleNotFoundError as e:
        if (e.name or "").split(".")[0] not in ("systemrdl", "antlr4"): raise
        raise ModuleNotFoundError("reading %s needs the Python package systemrdl-compiler (pip install systemrdl-compiler)" % path, name=e.name) from None
    return rdlread.read(path, top, words)


def load(path, top, words=None):
    k = key(path, top, words); p = os.path.join(cache_dir(), "regmap-%s.json" % k[:32])
    try:
        with open(p) as f: d = json.load(f)
        if d["key"] == k: return d["table"]
    except (OSError, ValueError, KeyError, TypeError): pass         # none, or damaged: parse
    t = parse(path, top, words); tmp = None
    try:                                                            # whole or not at all; without a cache it is only slower
        os.makedirs(cache_dir(), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache_dir(), prefix=".regmap-")
        with os.fdopen(fd, "w") as f: json.dump({"key": k, "table": t}, f)
        os.replace(tmp, p)
    except OSError:
        if tmp and os.path.exists(tmp): os.unlink(tmp)
    return t
