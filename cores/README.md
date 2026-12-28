# The soft cores

Four configurations of [VexRiscv](https://github.com/SpinalHDL/VexRiscv) (MIT, `LICENSE.VexRiscv`). All run RV32IMC in machine mode, have Wishbone on both buses and the same ports, so the SoC and the firmware take any
of them.

**Their Verilog is not in this repository.** It is generated, and `manifest.json` has the sha256 of every file:

```
python3 cores.py build                    # all four, into build/; or name some. --out DIR: copies of the files
```

The first time takes about two minutes and downloads some 260 MB; after that nothing is done until the manifest changes. The manifest's
hash is also what the proof in `../proof` is about: one text, not a configuration.

| name | file | what | LUT / FF | proved |
|---|---|---|---|---|
| `stock` | `VexRiscv_IMACDebug.v` | LiteX's "IMACDebug": five stages, 4 KiB caches, atomics, debug plugin | 2850 / 1720, 4 DSP | no |
| `s2_slow` | `VexRiscv_s2_slow.v` | two stages after fetch, no caches, no bypass; shifts, products and quotients one place a clock; atomics LR/SC, debug plugin | 2210 / 1090 | no |
| `min_traps` | `VexRiscv_min_traps.v` | `s2_slow` without atomics and debug plugin, and with the fewest CSRs | 1510 / 660 | no |
| `min_strict` | `VexRiscv_min_strict.v` | `min_traps` with the CSRs and traps the privileged manual asks of a machine mode | 1830 / 830 | **yes**, `../proof` |

Sizes are Yosys's (`synth_xilinx`, 7-series), not a vendor tool's; block RAMs left out.

`min_traps` departs from the privileged architecture in several ways, one of which software can trip over: an interrupt may still be taken
right after the instruction that turned interrupts off. `../proof/README.md` lists them, and `../proof/late_irq` counts the late interrupts.
Prefer `min_strict`.

## The manifest

`manifest.json` says for each core which VexRiscv commit it comes from, the options given to the generator, the sha256 of the text the
generator writes (`generated_sha256`) and the sha256 of the file made from it (`sha256`). The file differs from the generated text in one of
two ways (`form`):

- `rename` (`stock`, `s2_slow`): the modules get names of their own, so that several cores fit in one design, and the interrupt array's mask
  register, CSR 0xBC0, resets to all ones instead of zero, so that `mie.MEIE` alone gates the external interrupt.
- `wrap` (`min_traps`, `min_strict`): the module is renamed, and `wrapper.v` is put around it. That gives the core the port list of the full
  one: the 32 external interrupt lines become one, and the debug bus answers 0 and never halts the core.

The cores come from two VexRiscv commits. `min_strict` needs five fixes to the CSR plugin, the branch `csr-machine-mode-warl` of
[a fork](https://github.com/davidar/VexRiscv); the other three are from the upstream commit that branch starts at.

## Generating them

`cores.py build` needs git, a JDK, [sbt](https://www.scala-sbt.org/) and, the first time, the network: it fetches the VexRiscv commit, and
sbt fetches itself, Scala and SpinalHDL. It puts a text into the cache only if its hash is the manifest's. If not, it fails, and names the
versions of the tools it found beside those of the manifest. On four threads of a PC:

| | |
|---|---|
| nothing there yet | 130 s |
| sbt's downloads there, everything else from scratch (`--fresh`) | 115 s |
| VexRiscv compiled before | 18 s |
| in the cache | 0.1 s |

| command | |
|---|---|
| `cores.py build [NAME ...] [--out DIR] [--fresh]` | generate what the cache does not have |
| `cores.py path NAME` | where the file is; builds it if it must (`--no-build`: exit status 3 instead) |
| `cores.py raw NAME` | the generated text on stdout, the one the proof is about; `--no-build` as above |
| `cores.py check` | the cache against the manifest, without generating: 0 all there and right, 1 something differs, 3 not all built yet |
| `cores.py known FILE` | is this file the generated text of a core here? |
| `cores.py update NAME ...` | generate, and write the new hashes into the manifest |

The cache is `build/`, or the directory that `SDRSOC_CORES_CACHE` names. Several checkouts can share one: entries are filed under the hash of
the generated text and appear whole or not at all.

To change a core: edit its entry (the commit, the options) or `gen/`, run `python3 cores.py update NAME`, and for `min_strict` run the proof
again.

## What the text depends on

- the VexRiscv commit and the options, both in the manifest, and `gen/`;
- SpinalHDL, whose version and commit are in the text's header, and Scala, which compiles it. `gen/build.sbt` fixes both, and sbt's version is
  in `gen/project/build.properties`. The manifest repeats the three (`tools`), and `cores.py` refuses to run if they disagree.

It does not depend on

- the JDK, as far as was tried: 11 and 25, the two ends of what was at hand, give the same four texts. CI uses 11;
- the date, the machine, the user or the directory. SpinalHDL writes none of them, with one trap: run inside a git repository, it puts
  that repository's commit into the header ("Git hash"). `cores.py` hides any repository around its cache from it. It also looks at every new
  text and refuses one whose header has more than the two known lines, or that has a date, a time, a path, or the host's or user's name in a
  comment; `test_cores.py` tests that.

CI (`.github/workflows/cores.yml`) generates all four from scratch, compares the hashes and keeps the files as the artifact `cores`.

`stock` is the core that LiteX ships in
[pythondata-cpu-vexriscv](https://github.com/litex-hub/pythondata-cpu-vexriscv): the same options, and the generated text is that repository's
`VexRiscv_IMACDebug.v` (commit 642ecfe) without the header's line "Git hash". `gen/` was written with that repository's `GenCoreDefault.scala`
(MIT) as the model for these options.
