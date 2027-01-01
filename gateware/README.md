# The SoC's gateware

`Soc` (`sdrsoc/soc.py`, [Amaranth](https://amaranth-lang.org)) is a VexRiscv core with 256 KB of block RAM and the peripherals that the firmware in
`../firmware` drives. It sits inside a radio's gateware, in the radio's clock domain, and shares the radio's command bus with the host.

```
 host's command words --> CmdMerge --> the radio's command bus        host words first; the core's fill the gaps
                             ^
   VexRiscv --+-- instruction bus --> RAM port A
              +-- data bus ---------> RAM port B    (loaded by the host while the core is held, or at power-up)
              +-- data bus, bit 31 -> interrupts, timer, mailboxes, command port, receive capture, transmit results,
                                      random numbers, AES; as options a network page and the page for OpenThread's RCP
 the radio's receivers, sample stamp, transmit results --> Soc --> packet words to the host
```

| file | what |
|---|---|
| `sdrsoc/iface.rdl` | the registers, in SystemRDL: addresses, fields, access, reset values |
| `sdrsoc/iface.py` | reads it, for the gateware, host tools and C headers |
| `sdrsoc/regmap/` | the reader; it knows nothing about this SoC |
| `sdrsoc/cheader.py` | reads the firmware's C headers: numbers, and the messages that are structs |
| `sdrsoc/soc.py` | `Soc`, `CmdMerge`, the host's words (its docstring) |
| `sdrsoc/radio.py` | `RadioPort`: what the SoC has to be told about the radio |
| `sdrsoc/example_radio.py` | a made-up one |
| `sdrsoc/otrcp_regs.py` | IO page 9, for OpenThread's RCP |
| `sdrsoc/fwheaders.py` | makes the firmware's generated headers; `../firmware/Makefile` runs it |
| `sdrsoc/aes.py`, `sdrsoc/rtl/` | the AES-128 block, around a vendored core (BSD-2-Clause, `sdrsoc/rtl/aes/LICENSE`) |
| `sdrsoc/cores.py` | which cores there are, from `../cores/manifest.json` |
| `sdrsoc/fwpatch.py`, `sdrsoc/fwpatch_cells.tcl` | another firmware into a finished Xilinx 7-series bitstream without synthesis: a memory map for the RAM from the placed design, then Vivado's `updatemem` (below) |
| `sdrsoc/fwreadback.py` | reads the RAM back out of a bitstream with Project X-Ray and compares it with a firmware: a check of the above that does not trust `updatemem` |
| `sdrsoc/sim/` | the simulations (below) |
| `tests/` | the tests |

## A new firmware without a new bitstream

The RAM's initial contents are the firmware, so by default a firmware change means generating and implementing the design
again. On Xilinx 7-series parts `sdrsoc.fwpatch` avoids that:

```
python -m sdrsoc.fwpatch cells routed.dcp --out soc_ram_cells.txt       # once per implementation run (Vivado)
python -m sdrsoc.fwpatch patch top.bit nimble-otrcp.bin --cells soc_ram_cells.txt --out top-new.bit
python -m sdrsoc.fwreadback top-new.bin soc_ram_cells.txt nimble-otrcp.bin --xray ~/prjxray    # optional check
```

A build script can instead `source fwpatch_cells.tcl` after `route_design` and call `socram_cells soc_ram_cells.txt`.
The module's docstring has the method and the prior art. It has been used on one board, a Kintex-7 325T with Vivado
2026.1, where the RAM is 64 RAMB36 primitives; other sizes and parts go through the same checks (every address and bit
covered exactly once, or it refuses) but have not been run.

The readback check is weaker than it looks: on that design the Project X-Ray route misreads a few bits (3 to 7 of the
RAM's two million, in correct bitstreams too; the cause was not found, and `fwreadback.py` says how the bitstreams were
shown to be right). It tells a wrong firmware from the right one; it does not prove every bit. `--max-differ N` accepts
a residue of that size.

## The registers

`sdrsoc/iface.rdl` is the one place where a register's address, fields and reset value are written; `soc.py` and `otrcp_regs.py` take them from
there. `python -m sdrsoc.iface` prints the map. The parsed file is cached in `$XDG_CACHE_HOME/sdrsoc` (`~/.cache/sdrsoc`) by its content, so only
the first import after a change takes a second.

The firmware's build generates its headers `regs_map.h` and `otrcp_regs.h` from the description, and `rfcat_limits.h` from
`../firmware/src/rfcat.toml`; none is kept here. `include/sdrsoc/regs.h`,
written by hand, includes the first and says more about what the registers do: a new register needs a line there, or `tests/test_headers.py`
fails.

`sdrsoc.iface`, `sdrsoc.regmap`, `sdrsoc.fwheaders` and `sdrsoc.cheader` need no Amaranth. Another design can use `sdrsoc.regmap` for registers of its own:
`regmap/props.rdl` has the properties it adds to SystemRDL.

## Using it

```
pip install -e gateware                 # from the repository's root: the package reads ../cores
python3 cores/cores.py build stock      # the core's Verilog (cores/README.md: a JDK and sbt, the first time)
```

```python
from sdrsoc.soc import Soc, verilog_files

m.submodules.soc = soc = Soc("nimble-otrcp.bin", radio=MY_RADIO, otrcp=True)
sources = verilog_files()               # for the synthesis tool, beside the design's own netlist
```

`pip` also installs [systemrdl-compiler](https://github.com/SystemRDL/systemrdl-compiler), and three packages of
[amaranth-sdr](https://github.com/davidar/amaranth-sdr) at the commit that `pyproject.toml` names. With those installed already, add `--no-deps`.

`python3 gateware/check_elaborate.py`, or `make gateware` in the root, elaborates the SoC with each of its options.

| option | default | what it adds |
|---|---|---|
| `core=` | `"stock"` | another core of `../cores` |
| `aes="aesccm"` | `"aes128"` | whole BLE packets encrypted in hardware (`amaranth_ble.ccm`), in place of single AES blocks |
| `otrcp=True` | off | IO page 9 |
| `zthread=True` | off | tells the firmware that the radio has timed 802.15.4 transmission |
| `net=True` | off | IO page 8, brought out for a block that carries network frames |
| `eb=True` | off | a bus port into the RAM and the debug bus, for example for an Etherbone slave |
| `wdt_feed=True` | off | a register with which the firmware feeds a watchdog outside |
| `trng=`, `trng_module=` | `"xilinx"` | where random bits come from. `"model"` is for simulation and is **not random** |

## The radio

The radio is any block with timed transmit and tagged receive: it takes 32-bit command words and hands out 32-bit packet words. `RadioPort` holds
its sample rate, the number of its receivers, and its opcodes and source ids. There is no default.

One field is about safety. The core shares the command bus, so whatever a command word can do to the transmitter, the firmware could do.
`cpu_forbidden_bits` lists the bits that `CmdMerge` clears in every word from the core, such as one that lifts a transmit limit. A
`RadioPort` without the field is refused; a radio with nothing to protect says so with an empty tuple.

A receiver that is not a BLE position needs no change here. The radio lists it: `RadioPort(captures=(CapturePort(name="aux", positions=2), ...))`,
and `Soc` builds a capture for each, with the BLE capture's registers and a buffer of its own (`buf_len`, 264 bytes unless said, 508 at most).
`Soc.captures["aux"]` holds its inputs (`sof`, `stb`, `data`, `eof`, `crc`, `rssi`, as `rx_*`). The firmware reads `X_SYS_CAPTURES` for how
many there are, finds capture k (1 up, in the order listed) at `SOC_X_CAP(k, ...)`, and may wait on `X_IRQ_CAP`. Eight at most. Without
`captures` the netlist is the one it was. A capture holds one frame at a time (`kind="frame"`, the only kind so far).

The firmware has its radio's numbers compiled in (`../firmware/include/sdrsoc/regs.h`, `../firmware/otrcp/radio.toml`, `../firmware/src/rfcat.toml`): 60 MS/s, 29 BLE channels, 11 of 802.15.4. For another radio
they have to change there too.

`sdrsoc/sim/fwradio.py` is that radio as a `RadioPort`, for the simulations. A design that runs the firmware should have a test that its own
port is equal to it, and one that its forbidden bits do not get through (`sdrsoc/sim/merge.py` simulates `CmdMerge` alone).

## Tests

```
pip install -e 'gateware[test]'
make gateware-test               # half a minute: needs iverilog
make gateware-sim                # needs Verilator 5, Yosys, gcc-riscv64-unknown-elf with picolibc, the cores (make cores), and two firmware images
```

| simulation | the core runs | around it |
|---|---|---|
| `sim/soc_vsim.py`, `tb_soc.v` | small C programs (`sim/programs/`) | host words and made-up frames at given clocks |
| `sim/nimble_ifs.py` (a script) | NimBLE's controller | one scan request: how long until the reply is armed |
| `sim/otrcp_bench.py` | a program that serves page 9, then the firmware with OpenThread's RCP | a list of events on the ports of page 9 |
| `sim/joint/` | the firmware with both stacks, on any of the cores | a BLE peer in either role with encryption and lost frames, an 802.15.4 neighbour, an HCI host and a Spinel host, all of which react |

`python -m sdrsoc.sim.joint.run CORE IMAGE` runs one scenario of the last and prints the reply times; `sdrsoc.sim.joint.matrix` runs all of
them, and can compare one core with another. These are the worst cases of short runs, not bounds.

The images are built once by hand. `sdrsoc/sim/tools.py` has the two commands, and a test that misses an image fails with the
one it needs. From the environment:

| variable | what |
|---|---|
| `SDRSOC_OTRCP_FW`, `SDRSOC_JOINT_FW` | the images, if they are not in `firmware/build` |
| `SDRSOC_HDL_BIN` | a directory with the HDL tools, searched before `PATH` |
| `SDRSOC_CORES_CACHE` | where the cores are (`../cores/README.md`) |

`AMARANTH_USE_YOSYS=system` makes Amaranth use the Yosys on `PATH` too. Everything that is built goes to `gateware/build`; delete it at will.
The tests may run in parallel (`pytest -n`, from pytest-xdist).
