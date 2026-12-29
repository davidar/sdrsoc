# SPDX-License-Identifier: MIT
"""The cores the SoC can be built with (Soc(core=NAME)): the table of cores/manifest.json. No Amaranth here, so that a build's option
parser can read it. The Verilog comes from the cache of cores/cores.py; nothing is generated here, because that takes a JDK and
minutes: path() says what to run."""
import collections, functools, importlib.util
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2] / "cores" / "cores.py"


@functools.cache
def _tool():
    if not TOOL.is_file(): raise FileNotFoundError(f"{TOOL}: this package has to be used from its repository (pip install -e)")
    spec = importlib.util.spec_from_file_location("_sdrsoc_cores_tool", TOOL); m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m); return m


Core = collections.namedtuple("Core", "module debug doc")
# debug: the core has the debug plugin (halt, step, gdb). The cores without it are those that need the wrapper (cores/wrapper.v).
CORES = {n: Core(c["module"], c["form"] != "wrap", c["about"]) for n, c in _tool().manifest()["cores"].items()}


def module(name="stock"): return CORES[name].module


def path(name="stock"):
    """The file with the core's Verilog, compared with the manifest's hash."""
    t = _tool(); core = t.manifest()["cores"][name]; p = t.file_path(core)
    if not t.good(p, core["sha256"]):
        raise FileNotFoundError(f"{p}: not there, or not the core of the manifest. Run: python3 {TOOL} build {name}")
    return p
