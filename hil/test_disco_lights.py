"""Lights dedicated to a spot (Pointing > Stationary): Disco Ball lights are dark until called; lights
dedicated to Audience/Stage/Background are ordinary until their scene is called; called = bright white."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl

FAILED = []
def check(name, ok, detail=""):
    print("  %s %s %s" % ("ok  " if ok else "FAIL", name, "" if ok else detail))
    if not ok:
        FAILED.append(name)

class _Heads:
    disco = False
    held = None
    _rollout = None
    point_preview = None
    point_stat = False
    def _disco_wanted(self, name):
        return sl.HeadMotion._disco_wanted(self, name)
    def _pointing(self):
        return self.point_preview is not None

class _Eng:
    HOLD_SCENES = sl.SceneEngine.HOLD_SCENES
    SPOT_LIGHT_SPOTS = sl.SceneEngine.SPOT_LIGHT_SPOTS
    _spot_called = sl.SceneEngine._spot_called
    _full_warm_white = sl.SceneEngine._full_warm_white
    _pointing_white = sl.SceneEngine._pointing_white
    _disco_light_override = sl.SceneEngine._disco_light_override
    disco_ball_rgb = lambda self: None      # (the cycling colour is only in the Disco Ball scene; see test_disco_ball_cycle.py)
    def _warm_white(self): return (200, 180, 120)
    def __init__(self):
        self.light_map = ["a0", "a1", "a2", "a3"]
        self.spot_lights = {"disco": {"a1"}, "stage": {"a2"}, "audience": {"a2", "a3"}}
        self._spot_flash = {}
        self.heads = _Heads()
        self.current = "rainbow"

e = _Eng()
O = lambda i: e._disco_light_override(i, 9, 8, 7, True)
W = e._full_warm_white() + (True,)
assert max(W[:3]) == 255 and W[0] > W[2], W      # full brightness, still warm (not flat white)
print("Dedicated lights")
check("an undedicated light is untouched", O(0) == (9, 8, 7, True))
check("a Disco Ball light is completely dark in an ordinary scene", O(1) == (0, 0, 0, False))
check("a Stage light is an ORDINARY light in an ordinary scene", O(2) == (9, 8, 7, True))
e.heads.disco = True
check("Disco Ball switch: the Disco Ball light is bright white (top channel 255)", O(1) == W, O(1))
check("...the Stage light is still ordinary", O(2) == (9, 8, 7, True))
e.heads.disco = False
e.current = "discoball"
check("Disco Ball scene calls it, switch or not", O(1) == W)
e.current = "stage"
check("Stage scene: the Stage light goes bright white", O(2) == W)
check("...a Disco Ball light stays dark", O(1) == (0, 0, 0, False))
e.current = "audience"
check("a light dedicated to two spots comes on for either", O(2) == W and O(3) == W)
e.current = "off"
e.heads.disco = True
check("Disco Ball switch is ignored on Off (same as the swivels)", O(1) == (0, 0, 0, False))
e.heads.disco = False
e.current = "rainbow"
print("Pointing preview")
e.heads.point_preview, e.heads.point_stat = "stage", True
check("Pointing > Stationary on Stage: the Stage light shows bright white", O(2) == W)
check("...other lights are left alone", O(3) == (9, 8, 7, True) and O(1) == (0, 0, 0, False))
e.heads.point_stat = False
check("on a swivel tab the preview does not light stationary lights", O(2) == (9, 8, 7, True))
e.heads.point_preview = None
e._spot_flash["a3"] = time.monotonic() + 1.0
check("a just-ticked light flashes white", O(3) == W)
e._spot_flash["a3"] = time.monotonic() - 1.0
check("...and the flash ends", O(3) == (9, 8, 7, True))
check("Disco Ball scene and spots are known", "discoball" in sl.SceneEngine.FRONT_WHITE_SCENES
      and sl.SceneEngine.SPOT_LIGHT_SPOTS == ("disco", "audience", "stage", "background"))
print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
sys.exit(0 if not FAILED else 1)
