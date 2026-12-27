#!/usr/bin/env python3
"""Stage Lighting ready out of the box on a Mac (2026-12-06).

With the Pi off and the DMX box and the Ui24 plugged into the Mac, the Mac app found no lights, drove no DMX and
heard nothing. Each check below is one of the fixes:
- the network: with no br-lan, the interface the default route leaves by is the stage LAN (it used to be none,
  and every answer from the lights' own wifi was thrown away);
- no house-wifi (192.168.68.) default on a Mac;
- DMX "auto": the USB cable when one is plugged in, else OLA (a Mac has no OLA);
- the mixer input is on unless settings say "enabled": false;
- with no mixer and no picked card, a Mac listens to its built-in mic;
- a fresh rig (no wifi light mapped) takes in the lights it finds; a mapped rig is never changed;
- the Mac app carries audio_map.py.

No hardware, no network: fake command output, fake globs, in-memory settings.

    python3 hil/test_mac_ready.py
"""
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import stage_lighting as sl                                        # noqa: E402
import ui24_audio as u                                             # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


IFCONFIG_EN0 = ("en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
                "\tinet 192.168.8.104 netmask 0xffffff00 broadcast 192.168.8.255\n")
ROUTE_MAC = "   route to: default\ndestination: default\n    gateway: 192.168.8.1\n  interface: en0\n"


def _fake_commands(table):
    """check_output stand-in: the first table key that is a prefix of the command answers; anything else fails."""
    def run(cmd, **kw):
        for key, out in table.items():
            if tuple(cmd[:len(key)]) == key:
                return out
        raise OSError("no such command here: %r" % (cmd,))
    return run


def test_lan_iface():
    print("network")
    saved = (sl.subprocess.check_output, sl.load_settings)
    try:
        sl.subprocess.check_output = _fake_commands({("route", "-n", "get", "default"): ROUTE_MAC,
                                                     ("ifconfig", "en0"): IFCONFIG_EN0})
        sl.load_settings = lambda: {}
        got = sl._lan_iface()
        check("Mac, no br-lan: the default route's interface is the LAN",
              got == ("192.168.8.104", "192.168.8.255", "192.168.8."), repr(got))
        sl.load_settings = lambda: {"lan_iface": "br-lan"}
        got = sl._lan_iface()
        check("an explicit lan_iface is not second-guessed", got is None, repr(got))
        sl.subprocess.check_output = _fake_commands({
            ("ip", "route", "show", "default"): "default via 192.168.8.1 dev wlan0 proto dhcp\n",
            ("ip", "addr", "show", "wlan0"): "3: wlan0: <UP>\n    inet 192.168.8.161/24 brd 192.168.8.255 scope global\n"})
        sl.load_settings = lambda: {}
        got = sl._lan_iface()
        check("fresh Pi, no br-lan: wlan0 from the default route",
              got == ("192.168.8.161", "192.168.8.255", "192.168.8."), repr(got))
        sl.subprocess.check_output = _fake_commands({})
        check("nothing readable: None, as before", sl._lan_iface() is None)
    finally:
        sl.subprocess.check_output, sl.load_settings = saved


def test_bridge_prefixes():
    print("house wifi default")
    saved = (sl.load_settings, sl.sys.platform)
    try:
        sl.load_settings = lambda: {}
        sl.sys.platform = "darwin"
        check("Mac: no bridged subnet by default", sl._bridge_prefixes() == [], repr(sl._bridge_prefixes()))
        sl.sys.platform = "linux"
        check("Pi: 192.168.68. as always", sl._bridge_prefixes() == ["192.168.68."])
        sl.load_settings = lambda: {"bridge_prefixes": ["10.0.0.", ""]}
        sl.sys.platform = "darwin"
        check("an explicit setting wins (blanks dropped)", sl._bridge_prefixes() == ["10.0.0."])
    finally:
        sl.load_settings, sl.sys.platform = saved


def test_dmx_auto():
    print("DMX")
    saved = sl.glob.glob
    try:
        sl.glob.glob = lambda pat: ["/dev/cu.usbserial-BH010F55"] if pat == "/dev/cu.usbserial-*" else []
        d = sl.DmxOutput({})
        check("default with a USB cable: serial", d.backend == "serial", d.backend)
        sl.glob.glob = lambda pat: []
        d = sl.DmxOutput({})
        check("default with no cable: ola", d.backend == "ola", d.backend)
        sl.glob.glob = lambda pat: ["/dev/cu.usbserial-X"] if pat == "/dev/cu.usbserial-*" else []
        d.backend = d._resolve_backend()
        check("a cable plugged in later is picked on the next try", d.backend == "serial", d.backend)
        for b in ("ola", "serial", "null"):
            check("explicit %r is kept" % b, sl.DmxOutput({"backend": b}).backend == b)
    finally:
        sl.glob.glob = saved


def test_one_dmx_output():
    print("one DMX sender")
    import threading
    made = []
    real = sl.DmxOutput

    class _Slow(real):
        def __init__(self, cfg=None):
            made.append(self)
            sl.time.sleep(0.05)              # widen the window two first users used to both fall into
            real.__init__(self, {"backend": "null"})

    saved = (sl.DmxOutput, sl._DMX[0])
    try:
        sl.DmxOutput, sl._DMX[0] = _Slow, None
        go = threading.Barrier(8)
        got = []

        def ask():
            go.wait()
            got.append(sl.dmx_output())
        ts = [threading.Thread(target=ask) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        check("8 threads asking at once get ONE sender", len(made) == 1 and len({id(g) for g in got}) == 1,
              "%d made" % len(made))
        made[:] = []
        ts = [threading.Thread(target=sl.dmx_configure, args=({"backend": "null"},)) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        alive = [d for d in made if d._thread is not None]     # (each reads its settings from a scratch one)
        check("4 reconfigures at once keep the one sender", sl._DMX[0] is got[0] and not got[0]._stop.is_set()
              and not alive, "%d others running" % len(alive))
    finally:
        for d in made:
            d.stop()
        sl.DmxOutput, sl._DMX[0] = saved
    d = sl.DmxOutput({"backend": "serial", "port": "/dev/nonexistent-dmx"})
    d.stop()
    try:
        d._send_serial(bytes(512))
        reopened = True
    except IOError as e:
        reopened = "stopped" not in str(e)
    check("a stopped sender never opens the cable again", not reopened and d._serial is None)
    check("the cable is opened exclusive", "exclusive=True" in open(os.path.join(ROOT, "parts", "04_dmx_driver.py")).read())


def test_builtin_mic():
    print("built-in mic")
    check("the MacBook mic is the built-in mic", u.is_builtin_mic("MacBook Pro Microphone"))
    check("a USB interface is not", not u.is_builtin_mic("Ui24") and not u.is_builtin_mic("Blue Yeti Microphone"))
    mic = u.Ui24Source({"enabled": True, "device": "MacBook Pro Microphone", "beat_channels": [1]})
    desk = u.Ui24Source({"enabled": True, "device": "Ui24"})
    check("the mic gets none of the desk's boost (20 dB+ lower)", desk.input_gain_db - mic.input_gain_db >= 20,
          "desk %+.0f dB, mic %+.0f dB" % (desk.input_gain_db, mic.input_gain_db))
    calls = []

    class _R(object):
        stdout = "27\n"

    def run(cmd, **kw):
        calls.append(cmd[-1])
        return _R()
    check("the Mac's input level is read", u._mac_input_volume(run=run) == 27)
    u._mac_input_volume(20, run=run)
    check("...and set", "set volume input volume 20" in calls, repr(calls))


def test_desk_on():
    print("desk input")
    check("no ui24 block: listening", u.desk_on(None) and u.desk_on({}))
    check("enabled: false: not listening", not u.desk_on({"enabled": False}))
    check("enabled: true: listening", u.desk_on({"enabled": True}))
    src, why = u.open_source({"enabled": False})
    check("open_source still refuses a mixer turned off", src is None and why == "not enabled", why)


MIC = {"name": "MacBook Pro Microphone", "channels": 1, "default": True, "kind": "builtin"}
ZOOM = {"name": "ZoomAudioDevice", "channels": 2}
SCARLETT = {"name": "Scarlett 2i2 USB", "channels": 2, "kind": "usb"}
AIRPODS = {"name": "the owner's AirPods", "channels": 1, "kind": "bluetooth", "default": True}
UI24 = {"name": "Ui24", "channels": 32}


def test_choose_card():
    print("sound card")
    if not sl._cards_ok():
        check("audio_map.py is importable here", False)
        return
    c = sl.choose_card([MIC, ZOOM], "", "", platform="darwin")
    check("Mac, nothing plugged in: the built-in mic", c is MIC, repr(c))
    c = sl.choose_card([MIC, ZOOM, UI24], "", "", platform="darwin")
    check("Mac with the Ui24: the Ui24", c is UI24, repr(c))
    c = sl.choose_card([MIC, ZOOM, UI24], "ZoomAudioDevice", "", platform="darwin")
    check("a picked card still wins", c is ZOOM, repr(c))
    c = sl.choose_card([MIC, SCARLETT], "", "", platform="darwin")
    check("Mac: another USB interface before the mic", c is SCARLETT, repr(c))
    c = sl.choose_card([AIRPODS, MIC], "", "", platform="darwin")
    check("Mac: a Bluetooth headset mic is never picked by itself", c is MIC, repr(c))
    c = sl.choose_card([AIRPODS], "", "", platform="darwin")
    check("...not even when it is the only input", c is None, repr(c))
    c = sl.choose_card([MIC], "", "", platform="linux")
    check("Pi with only a mic: no change, as before", c is None, repr(c))
    kinds = sl.parse_mac_kinds('{"SPAudioDataType": [{"_items": [{"_name": "MacBook Pro Microphone", '
                               '"coreaudio_device_transport": "coreaudio_device_type_builtin"}, {"_name": "Odd Thing", '
                               '"coreaudio_device_transport": "coreaudio_device_type_virtual"}]}]}')
    check("system_profiler tells how each device is connected",
          kinds == {"MacBook Pro Microphone": "builtin", "Odd Thing": "virtual"}, repr(kinds))
    parsed = sl.parse_mac_cards('[{"name": "MacBook Pro Microphone", "max_input_channels": 1, "default": true},'
                                ' {"name": "Odd Thing", "max_input_channels": 2},'
                                ' {"name": "VX2252", "max_input_channels": 0, "default": false}]', kinds)
    check("the Mac lister marks the default input", parsed == [MIC], repr(parsed))
    parsed = sl.parse_mac_cards('[{"name": "ZoomAudioDevice", "max_input_channels": 2},'
                                ' {"name": "BlackHole 2ch", "max_input_channels": 2},'
                                ' {"name": "Ui24", "max_input_channels": 32}]')
    check("virtual inputs (Zoom, loopbacks) are not cards", parsed == [UI24], repr(parsed))


class _Driver(object):
    def __init__(self, ips):
        self.ips = list(ips)


def _fake_engine(light_map):
    e = types.SimpleNamespace(light_map=list(light_map), _mapping_active=False, _mapping_scanning=False,
                              _remap_active=False, _simulated=False, _sim_devices=False, offline_indices={1},
                              requires_remap=True, resized=[], built=[])
    e.virtual = types.SimpleNamespace(resize=lambda n: e.resized.append(n))
    e._resolve_seg_counts = lambda: None
    e._build_slots = lambda: e.built.append(True)
    return e


def test_auto_add():
    print("new lights")
    saves = {}
    saved = (sl.GoveeDriver, sl.save_settings, sl.save_settings_keys, sl.load_settings, sl._diag_record,
             sl._tm_event, dict(sl._last_scan_ids))
    try:
        sl.GoveeDriver = _Driver
        sl.save_settings = lambda m: saves.__setitem__("map", list(m))
        sl.save_settings_keys = lambda **k: saves.update(k)
        sl.load_settings = lambda: {"device_id_map": {}}
        sl._diag_record = lambda *a, **k: None
        sl._tm_event = lambda *a, **k: None
        sl._last_scan_ids.update({"192.168.8.146": "AA:01", "192.168.8.232": "AA:02"})
        adopt = sl.SceneEngine._adopt_new_lights

        e = _fake_engine(["dmx:100", "dmx:110", "dmx:120"])
        n = adopt(e, ["192.168.8.146", "192.168.8.232", "192.168.8.146"])
        check("fresh rig (only DMX): found lights added after the pars", n == 2 and e.light_map ==
              ["dmx:100", "dmx:110", "dmx:120", "192.168.8.146", "192.168.8.232"], repr(e.light_map))
        check("...the driver, the stage and settings follow", e.real.ips == e.light_map and e.resized == [5]
              and saves.get("map") == e.light_map and e.built)
        check("...their serials are saved for reconnects",
              saves.get("device_id_map") == {"3": "AA:01", "4": "AA:02"}, repr(saves.get("device_id_map")))

        saves.clear()
        e = _fake_engine(["192.168.8.201", "dmx:100"])
        check("a rig with a wifi light mapped is left alone",
              adopt(e, ["192.168.8.146"]) == 0 and e.light_map == ["192.168.8.201", "dmx:100"] and not saves)
        e = _fake_engine([])
        e._mapping_active = True
        check("nothing changes while Map is running", adopt(e, ["192.168.8.146"]) == 0 and e.light_map == [])
        e = _fake_engine([])
        check("nothing found: nothing changes", adopt(e, []) == 0 and e.light_map == [])
    finally:
        (sl.GoveeDriver, sl.save_settings, sl.save_settings_keys, sl.load_settings, sl._diag_record,
         sl._tm_event, ids) = saved
        sl._last_scan_ids.clear()
        sl._last_scan_ids.update(ids)


def test_app_carries_audio_map():
    print("Mac app")
    text = open(os.path.join(ROOT, "make_app.sh")).read()
    check("make_app.sh copies audio_map.py into the app", '"$REPO/audio_map.py"' in text)


def main():
    test_lan_iface()
    test_bridge_prefixes()
    test_dmx_auto()
    test_one_dmx_output()
    test_desk_on()
    test_builtin_mic()
    test_choose_card()
    test_auto_add()
    test_app_carries_audio_map()
    print("\n%s" % ("ALL OK" if not FAILED else "FAILED: %s" % FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
