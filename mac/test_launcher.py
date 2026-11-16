import os, sys, tempfile, types, unittest, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher


class T(unittest.TestCase):
    def test_data_dir_honours_env(self):
        old = os.environ.get("STAGE_LIGHTING_DATA")
        os.environ["STAGE_LIGHTING_DATA"] = "/tmp/x"
        try:
            self.assertEqual(launcher.data_dir(), "/tmp/x")
        finally:
            if old is None: del os.environ["STAGE_LIGHTING_DATA"]
            else: os.environ["STAGE_LIGHTING_DATA"] = old

    def test_pi_probe(self):
        def ok(url, timeout): return object()
        def refused(url, timeout): raise OSError("no route")
        def err(url, timeout): raise urllib.error.HTTPError(url, 401, "x", {}, None)
        self.assertTrue(launcher.pi_is_running(opener=ok))
        self.assertTrue(launcher.pi_is_running(opener=err))        # an error page still means it is there
        self.assertFalse(launcher.pi_is_running(opener=refused))

    def fake_sl(self):
        class Base:
            def __init__(self, address, handler): self.address = address
        return types.SimpleNamespace(ThreadingHTTPServerImpl=Base, webbrowser=object())

    def test_overrides_move_paths_and_stay_local(self):
        d = tempfile.mkdtemp()
        sl = self.fake_sl()
        launcher.apply_overrides(sl, d, lan=False)
        for name, f in (("SETTINGS_PATH", "settings.json"), ("SECRETS_PATH", "secrets.local.json"),
                        ("CRASH_LOG", "crash.log"), ("DIAG_LOG", "bulb_diag.log"), ("HIST_DIR", "telemetry")):
            self.assertEqual(str(getattr(sl, name)), os.path.join(d, f))
        self.assertIsNone(sl.webbrowser)
        self.assertEqual(sl.ThreadingHTTPServerImpl(("", 9100), None).address, ("127.0.0.1", 9100))

    def test_lan_access_keeps_all_interfaces(self):
        d = tempfile.mkdtemp()
        sl = self.fake_sl(); base = sl.ThreadingHTTPServerImpl
        launcher.apply_overrides(sl, d, lan=True)
        self.assertIs(sl.ThreadingHTTPServerImpl, base)
        self.assertFalse(launcher.lan_access(d))
        open(os.path.join(d, "lan_access"), "w").close()
        self.assertTrue(launcher.lan_access(d))

    def test_port_is_not_the_pis(self):
        self.assertNotEqual(launcher.PORT, 9000)


if __name__ == "__main__":
    unittest.main()
