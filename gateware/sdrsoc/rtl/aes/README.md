# Vendored: secworks AES core (encrypt path only)

Origin: https://github.com/secworks/aes, commit `953247a75a0cc63de0c77fd3c51d85b0fe81e924`
("Merge pull request #32 from GoodVi0/fix/gate-result-until-valid", 14 Dec 2026). Author Joachim
Strömbergson. Licence: BSD 2-clause, `LICENSE` in this directory (copied unchanged). Used by
`aes.py` (`Aes128`).

| file | lines | upstream path | changed |
|---|---|---|---|
| `aes_core.v` | 343 | `src/rtl/aes_core.v` | line added at the end |
| `aes_encipher_block.v` | 489 | `src/rtl/aes_encipher_block.v` | line added at the end |
| `aes_key_mem.v` | 436 | `src/rtl/aes_key_mem.v` | line added at the end |
| `aes_sbox.v` | 86 | `src/rtl/aes_sbox.v` | line added at the end |
| total | 1,354 | | |

Left out:
- `aes_decipher_block.v` (530 lines) and `aes_inv_sbox.v` (83): the core has no encrypt-only parameter, but
  `aes_core` selects the decipher only when `encdec = 0`, and the wrapper ties `encdec = 1`. A port-compatible
  stub, `../aes_decipher_stub.v` (MIT, as the rest of this repository), satisfies the instantiation. Yosys xc7: full core
  3,668 LUT / 2,469 FF; upstream decipher present but `encdec` tied 1: 2,157 / 2,204; with the stub: 2,121 /
  2,204. Put the two upstream files back (and drop the stub) if decryption is ever wanted.
- `aes.v` (the upstream bus wrapper, 275 lines): replaced by our Amaranth wrapper, which has a different
  register map and byte order.
- Testbenches, Python model, FuseSoC/toolchain files, docs.

To update: copy the four files from a newer commit, make the change below again, and update the commit above.

The change: each file ends with `` `default_nettype wire ``. The secworks files open with
`` `default_nettype none `` and never restore it, so in a Vivado project whose compile order puts a vendor file
after them, that vendor file fails with "net type must be explicitly specified".
