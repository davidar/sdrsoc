# SPDX-License-Identifier: MIT
"""Register maps from SystemRDL: one description, from which gateware, host tools and C headers take their numbers.

    from sdrsoc import regmap
    m = regmap.load("map.rdl", "map")          # a model.Map; the parsed file is cached (source.py)
    m.reg("window", "REGISTER").address()

props.rdl has the properties added to the language; a description says `include "props.rdl"`. Nothing here knows a particular
device, and nothing needs Amaranth. ../iface.rdl is the SoC's own map; a design around the SoC can describe its registers the same way.
"""
from .model import Map, MapError
from . import source


def load(path, top, words=None): return Map(source.load(str(path), top, words))
