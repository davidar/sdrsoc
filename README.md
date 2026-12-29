# sdrsoc

A small system-on-chip for a software-defined radio: a soft RISC-V core beside the radio's gateware that runs the
link layers a PC is too far away for. The gateware does the modulation, the exact timing and the turnarounds; the core
runs Bluetooth LE's link layer (Apache NimBLE's controller) and OpenThread's radio co-processor in one firmware, and
the PC runs the host stacks over HCI and Spinel.

| path | what |
|---|---|
| `firmware/` | the firmware, its tests, and a simulated SoC and air to run it on a PC |
| `cores/` | the RISC-V cores it runs on: four configurations of VexRiscv. Their Verilog is generated, not kept here; a manifest has its hashes |
| `gateware/` | the SoC around the core, in Amaranth: memory, peripherals, and the interface to the radio; simulations of it that run the firmware |
| `proof/` | a machine-checked proof that one of the cores, `min_strict`, implements RV32IMC with machine mode |

The radio's own signal processing blocks are in
[amaranth-sdr](https://github.com/davidar/amaranth-sdr).

## Building

```
git clone --recurse-submodules https://github.com/davidar/sdrsoc
cd sdrsoc/firmware
make rv32                        # NimBLE's controller for the core: build/rv32/sdrsoc-ll.bin
make otrcp-libs rv32-otrcp       # with OpenThread's RCP beside it: build/rv32-ot/nimble-otrcp.bin
make native smoke air-test       # the same firmware in a host process, on a simulated SoC and a simulated air
```

On Debian or Ubuntu this needs `gcc-riscv64-unknown-elf`, `picolibc-riscv64-unknown-elf`, `cmake`, `ninja-build`, a
host `gcc` / `g++`, and Python 3.11 or newer with `pyyaml`, `systemrdl-compiler` (register headers are generated from the description in
`gateware/`), `cryptography` and `bumble` (the last two for the tests). `PYTHON=` names the interpreter. No FPGA tools are
needed. `firmware/README.md` has the rest: the hardware contract, build options (board addresses among them: the tree
carries none), tests, and what has run on air.

Neither the cores nor the proof is needed to build the firmware. `make cores` in the root generates the cores' Verilog into
`cores/build` and compares it with `cores/manifest.json`; it needs a JDK and sbt, and takes about two minutes the first time.
`cores/README.md` has the details, `proof/README.md` what is proved and how to check it. The proof is about the text with the
manifest's hash.

## Submodules

| path | what | licence |
|---|---|---|
| `firmware/ext/nimble` | [Apache NimBLE](https://github.com/apache/mynewt-nimble) with three opt-in controller hooks and a fix to channel selection algorithm #1, on the branch `sdrsoc-hooks` of [a fork](https://github.com/davidar/mynewt-nimble) | Apache-2.0 |
| `firmware/ext/openthread` | [OpenThread](https://github.com/openthread/openthread), unmodified | BSD-3-Clause |
| `firmware/ext/lwip` | [lwIP](https://github.com/lwip-tcpip/lwip) 2.2.1, unmodified (only the `LWIP=1` builds use it) | BSD-3-Clause |

## History and licence

The firmware began as a port inside a NimBLE tree, based on Apache NimBLE commit
`aadc1b104ab97fce8cd12dfb9baa2f9553e8ebaa`. This repository starts from its state when it moved out of there.

The files in this repository are MIT licensed (`LICENSE`); the submodules keep their own licences. The cores' Verilog is
generated from [VexRiscv](https://github.com/SpinalHDL/VexRiscv), which is MIT licensed too (`cores/LICENSE.VexRiscv`), and
`gateware/sdrsoc/rtl/aes` is secworks' AES core (BSD-2-Clause, its own `LICENSE`). The
instruction set model in `proof/` was written from the RISC-V manuals and compared with the Sail model; the proof uses a library
in a fork of [Rattle](https://github.com/anthropics/rattle) (Apache-2.0), of which nothing is copied here.
