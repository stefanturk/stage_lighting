import io, json, os, sys, tempfile, types, unittest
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

    def start_with(self, answers):
        def opener(url, timeout=None):
            if url not in answers:
                raise OSError("no route")
            return io.BytesIO(json.dumps(answers[url]).encode())
        os.environ["STAGE_LIGHTING_DATA"] = tempfile.mkdtemp()
        self.addCleanup(os.environ.pop, "STAGE_LIGHTING_DATA", None)
        return launcher.make_start(lambda: (True, "http://127.0.0.1:9100/"), opener=opener)

    def test_start_page_finds_the_lights_pi(self):
        s = self.start_with({"http://steezy.local:9000/state": {"audio_kick_level_raw": 3}})
        self.assertEqual(s.look()["found"], "http://steezy.local:9000")

    def test_start_page_ignores_a_pi_running_something_else(self):
        s = self.start_with({"http://steezy.local:9000/state": {"mode": "logo", "angles": [], "bands": [], "audio_x": 1}})
        self.assertIsNone(s.look()["found"])

    def test_run_here_starts_one_server_however_often_it_is_pressed(self):
        started = []

        class Child:
            def poll(self): return None
        local = launcher.Local([], popen=lambda cmd: started.append(cmd) or Child(), wait=lambda c: True, port_busy=lambda p: False)
        self.assertEqual(local(), (True, "http://127.0.0.1:9100/"))
        self.assertEqual(local(), (True, "http://127.0.0.1:9100/"))
        self.assertEqual(len(started), 1)
        self.assertIn("--serve", started[0])

    def test_run_here_refuses_when_something_else_has_the_port(self):
        started = []
        ok, msg = launcher.Local([], popen=lambda cmd: started.append(cmd), wait=lambda c: True, port_busy=lambda p: True)()
        self.assertFalse(ok); self.assertEqual(started, []); self.assertIn("9100", msg)

    def test_port_busy_sees_a_real_listener(self):
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1); self.addCleanup(s.close)
        self.assertTrue(launcher.port_busy(s.getsockname()[1]))
        free = socket.socket(); free.bind(("127.0.0.1", 0)); port = free.getsockname()[1]; free.close()
        self.assertFalse(launcher.port_busy(port))

    def test_run_here_that_fails_says_so(self):
        class Dead:
            def poll(self): return 1
        ok, msg = launcher.Local([], popen=lambda cmd: Dead(), wait=lambda c: False, port_busy=lambda p: False)()
        self.assertFalse(ok); self.assertIn("could not start", msg)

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

    def test_no_pi_ever_used_skips_the_start_page(self):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "launcher.py")).read()
        self.assertIn('not _shared().should_ask(data_dir())', src)

    def test_port_is_not_the_pis(self):
        self.assertNotEqual(launcher.PORT, 9000)


if __name__ == "__main__":
    unittest.main()
