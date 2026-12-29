# SPDX-License-Identifier: MIT
"""Does every option of the Soc elaborate, with a radio that nothing else knows? No simulation, and no core is needed: only its name."""
from amaranth.back import rtlil

from sdrsoc import cores
from sdrsoc.example_radio import EXAMPLE_RADIO
from sdrsoc.soc import Soc

FULL = dict(net=True, eb=True, otrcp=True, zthread=True, aes="aesccm", wdt_feed=True)
SETS = [{}, dict(net=True), dict(eb=True), dict(otrcp=True), dict(aes="aesccm"), dict(wdt_feed=True), dict(trng="model"),
        dict(trng_module="my_trng"), *(dict(FULL, core=c) for c in cores.CORES)]

for k in SETS:
    s = Soc([1, 2, 3], ram_words=256, radio=EXAMPLE_RADIO, **k)
    text = rtlil.convert(s, name="soc", ports=s.ports())
    assert f"cell \\{s.core} " in text, k
    print("ok ", " ".join(f"{a}={b}" for a, b in k.items()) or "the defaults")
