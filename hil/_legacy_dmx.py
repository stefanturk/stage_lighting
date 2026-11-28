"""Pin DmxOutput to DMX layout 3 (pars 100.., swivels 10.., Background 85, Hex 260.., Scorpions
400..) for tests that are about BEHAVIOUR and were written against those addresses. The newest
layout's addresses are tested in test_dmx_layout4.py. Call pin(sl) right after importing."""


def pin(sl):
    D = sl.DmxOutput
    D.DEFAULTS = dict(D.DEFAULTS, start=100)
    D.HEAD_DEFAULTS = dict(D.HEAD_DEFAULTS, start=10)
    D.AMKI_DEFAULTS = dict(D.AMKI_DEFAULTS, start=85)
    D.HEX_DEFAULTS = dict(D.HEX_DEFAULTS, start=260)
    D.SCORP_DEFAULTS = dict(D.SCORP_DEFAULTS, start=400)
    D.HEX_MAX = 8
