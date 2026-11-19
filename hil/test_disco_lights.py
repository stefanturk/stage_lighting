"""Disco Ball lights: stationary lights dark unless the Disco Ball (switch or scene) calls them."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl

FAILED = []
def check(name, ok, detail=""):
    print("  %s %s %s" % ("ok  " if ok else "FAIL", name, "" if ok else detail))
    if not ok:
        FAILED.append(name)

class _Heads:
    disco = False
    def _disco_wanted(self, name):
        return sl.HeadMotion._disco_wanted(self, name)
    held = None
    _rollout = None

class _Eng:
    HOLD_SCENES = sl.SceneEngine.HOLD_SCENES
    _disco_called = sl.SceneEngine._disco_called
    _disco_light_override = sl.SceneEngine._disco_light_override
    def _warm_white(self): return (255, 240, 200)
    def __init__(self):
        self.light_map = ["192.168.0.1", "192.168.0.2"]
        self.disco_lights = {"192.168.0.2"}
        self.heads = _Heads()
        self.current = "rainbow"

e = _Eng()
sl.SceneEngine.HOLD_SCENES  # noqa
print("Disco Ball lights")
check("an ordinary light is untouched", e._disco_light_override(0, 9, 8, 7, True) == (9, 8, 7, True))
check("a Disco Ball light is dark in an ordinary scene", e._disco_light_override(1, 9, 8, 7, True) == (0, 0, 0, False))
e.heads.disco = True
check("...white when the switch is on", e._disco_light_override(1, 0, 0, 0, False) == (255, 240, 200, True))
e.current = "off"
check("...but not on Off (same rule as the swivels)", e._disco_light_override(1, 9, 8, 7, True) == (0, 0, 0, False))
e.heads.disco = False
e.current = "discoball"
check("...white in the Disco Ball scene, switch or not", e._disco_light_override(1, 0, 0, 0, False) == (255, 240, 200, True))
check("Front White applies in the Disco Ball scene", "discoball" in sl.SceneEngine.FRONT_WHITE_SCENES)
print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
sys.exit(0 if not FAILED else 1)
