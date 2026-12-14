import os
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

    def test_failed_start_shows_this_runs_output_not_an_old_tail(self):
        import tempfile
        log = os.path.join(tempfile.mkdtemp(), "x.log")
        open(log, "w").write("old run: boom from yesterday\n")
        self.addCleanup(setattr, launcher, "LOG", launcher.LOG); launcher.LOG = log
        since = launcher.log_size()
        open(log, "a").write("OSError: [Errno 48] Address already in use\n"
                             "resource_tracker: There appear to be 1 leaked semaphore objects\n")
        class Dead:
            def poll(self): return 1
        why = launcher.why_not_started(Dead(), since, lambda p: False)
        self.assertIn("Address already in use", why)
        self.assertNotIn("yesterday", why); self.assertNotIn("leaked", why)
        self.assertIn("exit code 1", launcher.why_not_started(Dead(), launcher.log_size(), lambda p: False))
        self.assertIn("already used", launcher.why_not_started(Dead(), launcher.log_size(), lambda p: True))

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

    def _run_main(self, option=False, saved_pi="", pi_up=False, argv=(), mem_extra=None):
        """main() with a fake webview, a fake pi_or_mac and a fake server: returns (windows made, saved memory, rc)."""
        d = tempfile.mkdtemp()
        mem = ({"pi": saved_pi} if saved_pi else {})
        mem.update(mem_extra or {})
        os.environ["STAGE_LIGHTING_DATA"] = d
        self.addCleanup(os.environ.pop, "STAGE_LIGHTING_DATA", None)
        made, saved = [], {}
        self.exposed = []
        class Win:
            def expose(s, *fns): self.exposed.extend(fns)
            def load_url(s, url): self.loaded = url
        wv = types.ModuleType("webview")
        wv.create_window = lambda *a, **k: (made.append((a, k)), Win())[1]
        wv.start = lambda *a, **k: None
        shared = types.SimpleNamespace(
            option_held=lambda: option, page=lambda n: "<html>start</html>",
            Start=lambda *a: types.SimpleNamespace(attach=lambda w: w),
            load_memory=lambda dd: dict(mem), save_memory=lambda dd, **c: saved.update(c),
            looks_like=lambda *a, **k: True, lights_state=None,
            find_pi=lambda cands, probe, deadline=3.0: ("http://pi.lan" if pi_up else None))
        local = lambda: (started.append(1), (True, "http://127.0.0.1:9100/"))[1]
        local.stop = lambda: None
        self.started = started = []
        old = (launcher._shared, launcher.Local)
        launcher._shared, launcher.Local = (lambda: shared), (lambda argv=None: local)
        sys.modules["webview"] = wv
        try:
            rc = launcher.main(list(argv))
        finally:
            launcher._shared, launcher.Local = old
            sys.modules.pop("webview", None)
        return made, saved, rc

    def test_the_watcher_never_keeps_the_app_alive_after_its_window_closes(self):
        # webview.start(fn) runs fn in a non-daemon thread; a forever-loop there made closing the window hang the app.
        import threading
        stop = threading.Event(); ran = threading.Event()
        watch = types.SimpleNamespace(run=lambda: (ran.set(), stop.wait()))
        before = set(threading.enumerate())
        launcher.in_background(watch)()                      # returns at once
        self.assertTrue(ran.wait(2))
        new = [t for t in threading.enumerate() if t not in before]
        self.assertTrue(new and all(t.daemon for t in new))
        stop.set()

    def test_no_saved_pi_goes_straight_to_this_macs_lights(self):
        made, saved, rc = self._run_main()
        self.assertEqual(0, rc); self.assertEqual("http://127.0.0.1:9100/", made[0][0][1]); self.assertNotIn("html", made[0][1])

    def test_a_pi_that_answers_is_used_even_the_first_time_and_nothing_starts_here(self):
        # No saved Pi at all, but one answers: open it, and the local engine (DMX/Govee sender) must never be started.
        made, saved, rc = self._run_main(pi_up=True)
        self.assertEqual("http://pi.lan/", made[0][0][1]); self.assertEqual({"last": "pi"}, saved)
        self.assertNotIn("127.0.0.1", made[0][0][1])
        # and the real Local class is never even constructed into a running child
        self.assertIsNone(launcher.Local("x").child)

    def test_pi_answering_means_no_local_sender_process(self):
        calls = []
        d = tempfile.mkdtemp(); os.environ["STAGE_LIGHTING_DATA"] = d
        self.addCleanup(os.environ.pop, "STAGE_LIGHTING_DATA", None)
        wv = types.ModuleType("webview"); wv.create_window = lambda *a, **k: types.SimpleNamespace(expose=lambda *f: None)
        wv.start = lambda *a, **k: None
        shared = types.SimpleNamespace(option_held=lambda: False, load_memory=lambda dd: {}, save_memory=lambda dd, **c: None,
                                       looks_like=lambda *a, **k: True, lights_state=None, find_pi=lambda c, p, deadline=3.0: "http://pi.lan")
        old = (launcher._shared, launcher.Local.__call__)
        launcher._shared = lambda: shared
        launcher.Local.__call__ = lambda self: calls.append("started") or (True, "http://127.0.0.1:9100/")
        sys.modules["webview"] = wv
        try:
            launcher.main([])
        finally:
            launcher._shared, launcher.Local.__call__ = old
            sys.modules.pop("webview", None)
        self.assertEqual([], calls)          # the local server was never asked to start

    def test_the_default_pi_addresses_include_stagepi(self):
        self.assertIn("192.168.8.161:9000", launcher.PI_ADDRESSES)

    def test_a_saved_pi_that_answers_opens_without_any_page(self):
        made, saved, rc = self._run_main(saved_pi="http://pi.lan", pi_up=True)
        self.assertEqual("http://pi.lan/", made[0][0][1]); self.assertNotIn("html", made[0][1]); self.assertEqual({"last": "pi"}, saved)
        self.assertEqual([], self.started)

    def test_a_known_pi_that_does_not_answer_never_starts_the_local_lights(self):
        for mem in ({"pi": "http://pi.lan"}, {"last": "pi"}):       # an address, or only "the last choice was the Pi"
            made, saved, rc = self._run_main(pi_up=False, mem_extra=mem)
            self.assertEqual(0, rc)
            self.assertEqual([], self.started)                       # nothing started on this Mac
            self.assertIn("Looking for your Pi", made[0][1]["html"])  # the waiting page, not the Mac's server
            self.assertNotIn("127.0.0.1", repr(made))

    def test_run_on_this_mac_button_starts_it_on_purpose(self):
        made, saved, rc = self._run_main(pi_up=False, mem_extra={"last": "pi"})
        run_here = next(f for f in self.exposed if f.__name__ == "run_here")
        self.assertEqual([], self.started)
        self.assertEqual({"ok": True}, run_here())
        self.assertEqual([1], self.started)
        self.assertEqual("http://127.0.0.1:9100/", self.loaded)

    def test_first_ever_launch_with_no_pi_history_opens_on_the_mac_without_a_page(self):
        made, saved, rc = self._run_main(pi_up=False)
        self.assertEqual("http://127.0.0.1:9100/", made[0][0][1]); self.assertNotIn("html", made[0][1]); self.assertEqual([1], self.started)

    def test_the_guard_refuses_a_second_sender_while_a_pi_answers(self):
        P = types.SimpleNamespace(looks_like=lambda *a, **k: True, lights_state=None,
                                  find_pi=lambda cands, probe, deadline=3.0: "http://192.168.8.161:9000")
        started = []
        local = launcher.Local([], popen=lambda cmd: started.append(cmd), wait=lambda c: True, port_busy=lambda p: False)
        local.guard = launcher.PiGuard(P, tempfile.mkdtemp())
        ok, msg = local()
        self.assertFalse(ok); self.assertEqual([], started); self.assertIn("flicker", msg)
        P.find_pi = lambda cands, probe, deadline=3.0: None                         # nothing answers: it may start
        class Child:
            def poll(self): return None
        local = launcher.Local([], popen=lambda cmd: started.append(cmd) or Child(), wait=lambda c: True, port_busy=lambda p: False)
        local.guard = launcher.PiGuard(P, tempfile.mkdtemp())
        self.assertTrue(local()[0]); self.assertEqual(1, len(started))

    def test_the_guard_is_skipped_right_after_a_search_that_found_nothing(self):
        asked = []
        P = types.SimpleNamespace(looks_like=lambda *a, **k: True, lights_state=None,
                                  find_pi=lambda cands, probe, deadline=3.0: asked.append(1))
        g = launcher.PiGuard(P, tempfile.mkdtemp())
        g.nothing_found_just_now(); self.assertEqual("", g()); self.assertEqual([], asked)
        g.none_at = -1e9; self.assertEqual("", g()); self.assertEqual([1], asked)

    def test_option_held_still_shows_the_pi_or_mac_page(self):
        made, saved, rc = self._run_main(option=True, saved_pi="http://pi.lan", pi_up=True)
        self.assertEqual("<html>start</html>", made[0][1]["html"]); self.assertIn("js_api", made[0][1])

    def test_sim_never_looks_for_a_pi(self):
        made, saved, rc = self._run_main(saved_pi="http://pi.lan", pi_up=True, argv=["--sim", "4x15"])
        self.assertEqual("http://127.0.0.1:9100/", made[0][0][1])

    def test_port_is_not_the_pis(self):
        self.assertNotEqual(launcher.PORT, 9000)


if __name__ == "__main__":
    unittest.main()
