# SPDX-License-Identifier: MIT
"""cores.py without sbt: python3 cores/test_cores.py"""
import contextlib, io, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cores

HEAD = "// Generator : SpinalHDL v1.9.4    git head : " + "0123456789" * 4 + "\n// Component : VexRiscv\n"
TEXT = HEAD + "\n`timescale 1ns/1ps\n\nmodule VexRiscv (\n  input clk);\n  reg [31:0] a; // DataCache.scala:L1084\n  wire b = c / d / e; /* verilator public */\nendmodule\n"


def text_with(line, header=False): return HEAD + line + TEXT[len(HEAD):] if header else TEXT.replace("endmodule", line + "endmodule")


class Circumstances(unittest.TestCase):
    def of(self, t): return cores.circumstances(t, "1.9.4", ("buildhost", "someone"))
    def test_a_good_text_has_none(self): self.assertEqual(self.of(TEXT), [])
    def test_header(self):
        for l in "// Git hash  : " + "ab" * 20, "// Date      : 28/12/2026", "// anything at all": self.assertEqual(len(self.of(text_with(l + "\n", True))), 1, l)
        self.assertTrue(self.of(TEXT.replace("1.9.4", "1.10.0"))); self.assertTrue(self.of(TEXT[len(HEAD):]))
    def test_comments(self):
        for l in "// 2026-12-28", "// at 13:48:17", "// /srv/x/Cpu.scala:L3", "// from ~/x/y", "/* built on buildhost */", "// by someone": self.assertEqual(len(self.of(text_with(l + "\n"))), 1, l)


class Cache(unittest.TestCase):
    """a manifest of one core, and a generator that says TEXT"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.says = TEXT; self.runs = 0
        core = dict(module="VexRiscv_x", form="wrap", vexriscv="0" * 40, options={}); core.update(generated_sha256=cores.sha(TEXT), sha256=cores.sha(cores.final(TEXT, core)))
        self.core = core; m = dict(vexriscv="", tools=dict(cores.asked_for(), spinalhdl="1.9.4"), cores=dict(x=core))
        def run(m, commit, names, fresh): self.runs += 1; return {n: self.says for n in names}, {"sbt": "0.1"}, Path("out")
        for k, v in dict(CACHE=Path(self.tmp.name), manifest=lambda: m, run_generator=run).items():
            p = mock.patch.object(cores, k, v); p.start(); self.addCleanup(p.stop)
    def quiet(self, f, *a):
        self.err = io.StringIO()
        with contextlib.redirect_stderr(self.err), contextlib.redirect_stdout(io.StringIO()):
            try: return f(*a)
            except SystemExit as e: return e.code
    def test_not_built_built_and_damaged_are_told_apart(self):
        self.assertEqual(self.quiet(cores.check), cores.NOT_BUILT); self.assertEqual(self.quiet(cores.one, "x", True), cores.NOT_BUILT)
        self.quiet(cores.build, []); self.assertEqual(self.quiet(cores.check), 0)
        for p in cores.raw_path(self.core), cores.file_path(self.core):
            p.write_text("module\n"); self.assertEqual(self.quiet(cores.check), cores.DIFFERENT)
            self.quiet(cores.build, []); self.assertEqual(self.quiet(cores.check), 0)
    def test_the_generator_runs_only_when_it_must(self):
        self.quiet(cores.build, []); self.quiet(cores.build, []); self.quiet(cores.one, "x", False); self.assertEqual(self.runs, 1)
        cores.file_path(self.core).unlink(); self.quiet(cores.build, []); self.assertEqual(self.runs, 1)
        self.quiet(cores.build, [], True); self.assertEqual(self.runs, 2)
    def test_another_text_is_refused_and_the_tools_are_named(self):
        self.says = TEXT.replace("reg", "logic"); self.assertEqual(self.quiet(cores.build, []), cores.DIFFERENT)
        self.assertIn("found 0.1", self.err.getvalue()); self.assertFalse(cores.raw_path(self.core).exists())
    def test_update_does_not_bless_a_dated_text(self):
        self.says = text_with("// 2026-12-28\n"); self.assertEqual(self.quiet(cores.build, ["x"], False, True), cores.DIFFERENT)


if __name__ == "__main__": unittest.main()
