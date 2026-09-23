#!/usr/bin/env python3
"""Plugging the Ui24 desk in must not need a restart.

Reported from the rig 2026-09-19: "It needs a restart for USB to work, and seems to be the same
for Aux... plugging in USB after aux is working does not stop aux from working, and does not start
using USB. There is no automatic switchover."

The cause is structural, not a bug in the detection. _AudioCaptureWorker._run() calls _find_device() ONCE
and then blocks in _capture_loop() for as long as audio keeps arriving. _find_device() is the only
place that prefers the desk over the aux dongle, and _ui24_source() -- which holds both the desk
open-retry and (via ui24_audio._find_device) the PortAudio rescan that makes a late-plugged device
visible at all -- is only reached from there. A loop that is hearing audio never ends, so the
question is never asked again.

The fix is a periodic probe inside both capture loops. What this file pins:

  * the probe is ONE-DIRECTIONAL -- the desk preempts a working dongle, a dongle never preempts
    the desk (that would flap between two live sources forever);
  * the expensive open is gated behind a cheap /proc/asound/cards read, because the probe runs
    inside the realtime capture loop and a PortAudio _terminate()/_initialize() there splices the
    audio timeline;
  * a desk hint that matches no card SAYS SO, once -- otherwise hot-plug switching is silently
    dead and the symptom is identical to the bug this exists to fix;
  * both loops carry the probe, and the kick loop's break is flagged benign so the switch does not
    cost heard_sound_ever (which would stop Auto Dim arming -- see _run's comment block).

Nothing here needs lights, a desk, or the router.

    python3 hil/test_audio_source_switch.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# A real Pi card list, with the board's own devices ahead of anything USB -- which is the whole
# reason the hardcoded /dev/dsp0-1 assumption broke there.
CARDS_PI_NO_DESK = """\
 0 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones
                      bcm2835 Headphones
 1 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0
                      vc4-hdmi-0
 4 [Device         ]: USB-Audio - USB PnP Sound Device
                      C-Media USB PnP Sound Device at usb-0000:01:00.0-1.1, full speed
 5 [Device_1       ]: USB-Audio - USB PnP Sound Device
                      C-Media USB PnP Sound Device at usb-0000:01:00.0-1.2, full speed
"""
CARDS_PI_WITH_DESK = CARDS_PI_NO_DESK + """\
 6 [Ui24           ]: USB-Audio - Ui24
                      mixer Ui24 at usb-0000:01:00.0-1.3, high speed
"""


class _Det(object):
    """Enough _AudioCaptureWorker to run the REAL probe methods, and nothing else."""
    _usb_desk_present = sl._AudioCaptureWorker._usb_desk_present
    _better_source_available = sl._AudioCaptureWorker._better_source_available

    def __init__(self, cfg=None, desk=None):
        self.ui24_cfg = {"enabled": True} if cfg is None else cfg
        self._desk_hint_warned = False
        self._desk = desk
        self.opens = 0

    def _ui24_source(self):
        self.opens += 1
        return self._desk


def _with_cards(text, fn):
    real = sl._asound_cards_text
    sl._asound_cards_text = lambda: text
    try:
        return fn()
    finally:
        sl._asound_cards_text = real


def main():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py"), encoding="utf-8").read()

    print("the cheap probe sees the desk appear, and only the desk")
    d = _Det()
    check("no Ui24 card -> the desk is not present",
          _with_cards(CARDS_PI_NO_DESK, d._usb_desk_present) is False)
    d = _Det()
    check("the Ui24 card appears -> the desk IS present",
          _with_cards(CARDS_PI_WITH_DESK, d._usb_desk_present) is True)
    # The two aux dongles are USB-Audio cards too. Matching "any USB card" instead of the hint
    # would make the probe true forever on this rig, and every recheck would pay for a real open.
    check("the two aux dongles alone do not read as a desk",
          _with_cards(CARDS_PI_NO_DESK, _Det()._usb_desk_present) is False,
          "both dongles are USB-Audio cards")
    d = _Det(cfg={"enabled": True, "device": "Scarlett"})
    check("a custom device hint is what gets matched, not a hardcoded name",
          _with_cards(CARDS_PI_WITH_DESK, d._usb_desk_present) is False)
    check("...and no /proc at all falls through to the real open, rather than disabling switching",
          _with_cards(None, _Det()._usb_desk_present) is True,
          "not Linux -- e.g. the Mac sim")

    print("a hint that matches nothing is reported, once, not swallowed")
    said = []
    real_rec = sl._diag_record
    sl._diag_record = lambda tag, msg: said.append((tag, msg))
    try:
        d = _Det(cfg={"enabled": True, "device": "Scarlett"})
        for _ in range(5):
            _with_cards(CARDS_PI_NO_DESK, d._usb_desk_present)
    finally:
        sl._diag_record = real_rec
    check("the mismatch is logged", len(said) == 1 and said[0][0] == "AUDIO-SOURCE-DBG",
          "%s" % (said,))
    check("...as a debugging line that stays off Health",
          "AUDIO-SOURCE-DBG" not in sl._TM_AUDIO_EVENT_KINDS,
          "an unplugged desk trips it too, so on Health it read as an error every replug")
    check("...and names what it actually saw, so the fix is obvious",
          bool(said) and "scarlett" in said[0][1].lower() and "USB PnP" in said[0][1],
          "%s" % (said[0][1] if said else None,))
    check("...and does not repeat every 15s for the rest of the night", len(said) == 1,
          "%d records for 5 probes" % len(said))

    print("the expensive open is gated behind the cheap read")
    d = _Det(desk=object())
    check("no desk on the card list -> the desk is never opened",
          _with_cards(CARDS_PI_NO_DESK, lambda: d._better_source_available("/dev/dsp4")) is False
          and d.opens == 0,
          "%d opens" % d.opens)
    d = _Det(desk=object())
    check("desk on the card list -> opened, and the switch is called for",
          _with_cards(CARDS_PI_WITH_DESK, lambda: d._better_source_available("/dev/dsp4")) is True
          and d.opens == 1,
          "%d opens" % d.opens)
    d = _Det(desk=None)
    check("a desk that is listed but will not open does NOT end the working capture",
          _with_cards(CARDS_PI_WITH_DESK, lambda: d._better_source_available("/dev/dsp4")) is False,
          "open_source failed -- staying on the aux is the right answer")

    print("the desk preempts the aux, never the other way round")
    d = _Det(desk=object())

    class _Consumer(object):     # what a live Ui24 feed hands the capture loop
        pass

    check("a loop already on the desk is never preempted",
          _with_cards(CARDS_PI_WITH_DESK,
                      lambda: d._better_source_available(_Consumer())) is False,
          "a dongle must not outrank the desk, or the two flap forever")
    check("...and does not even pay for the probe", d.opens == 0)
    d = _Det(cfg={"enabled": False}, desk=object())
    check("a desk switched off in settings is not switched to",
          _with_cards(CARDS_PI_WITH_DESK,
                      lambda: d._better_source_available("/dev/dsp4")) is False
          and d.opens == 0)

    print("both capture loops actually carry the probe")
    for name in ("_capture_loop", "_snare_capture_loop"):
        m = re.search(r"\n    def %s\(self, device\):\n(.*?)\n    def " % name, src, re.S)
        body = m.group(1) if m else ""
        check("%s probes for a better source" % name,
              "self._better_source_available(device)" in body)
        check("...%s rate-limits it to AUDIO_SOURCE_RECHECK_S" % name,
              "next_src_check = wall + AUDIO_SOURCE_RECHECK_S" in body
              and "wall >= next_src_check" in body)
    # heard_sound_ever is wiped on any loop exit that was not flagged benign, and wiping it stops
    # Auto Dim from ever arming (live-confirmed 2026-08-24, see _run). A source switch is not an
    # error, so it must set the flag -- exactly as the silence self-heal's reopen does.
    m = re.search(r"\n    def _capture_loop\(self, device\):\n(.*?)\n    def ", src, re.S)
    branch = m.group(1).split("_better_source_available")[1]
    check("switching sources is flagged benign, so Auto Dim can still arm",
          "self._benign_reopen = True" in branch.split("break")[0],
          "an unflagged break re-earns heard_sound_ever")
    check("...and the 'desk available' line stays off Health",
          '_diag_record("AUDIO-SOURCE-DBG"' in branch.split("break")[0]
          and "AUDIO-SOURCE" in sl._TM_AUDIO_EVENT_KINDS,
          "only the 'listening to …' line that follows belongs there")

    print("the aux gain goes to the aux dongle's own mixer node")
    # /dev/mixer is ALSA card 0. That was the kick dongle on the OpenWrt router and is the Pi's
    # own headphone OUTPUT, so the bare call trimmed the wrong device and left the aux capture at
    # the driver's default gain -- the "aux is much louder than it used to be" report.
    check("_mixer_for_dsp maps a dongle to its own node",
          sl._AudioCaptureWorker._mixer_for_dsp("/dev/dsp4") == "/dev/mixer4")
    body = re.search(r"\n    def _capture_loop\(self, device\):\n(.*?)\n    def ",
                     src, re.S).group(1)
    check("the kick loop never trims card 0 by accident",
          "_apply_mixer_gain()" not in body and "_apply_mixer_gain(device)" in body,
          "bare call = /dev/mixer = the Pi's headphone jack")
    check("...and the level log reads back the same node it wrote",
          "_mixer_gain_readback(device)" in body and "_mixer_gain_readback()" not in body)
    snare = re.search(r"\n    def _snare_capture_loop\(self, device\):\n(.*?)\n    def ",
                      src, re.S).group(1)
    check("the snare loop still passes its own device, as it always did",
          "_apply_mixer_gain(device)" in snare and "_apply_mixer_gain()" not in snare)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
