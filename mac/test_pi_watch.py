import io, json, os, sys, tempfile, threading, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher, pi_watch


class FakeWindow:
    def __init__(self, url="http://192.168.8.161:9000/#/login"):
        self.url, self.events = url, []
    def load_html(self, html): self.events.append(("lost", html)); self.url = "about:blank"
    def load_url(self, url): self.events.append(("page", url)); self.url = url
    def get_current_url(self): return self.url


class FakePi:
    """Answers /state at the addresses in `up`, like a Pi that goes away and comes back."""
    def __init__(self, up): self.up, self.asked = set(up), []
    def opener(self, url, timeout=None):
        self.asked.append(url)
        base = url[:-len("/state")]
        if base not in self.up:
            raise OSError("no route")
        return io.BytesIO(json.dumps({"audio_kick_level_raw": 1}).encode())


class T(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.P = launcher._shared()
        self._rn = pi_watch.resolve_name
        pi_watch.resolve_name = lambda h, p: None        # no real mDNS lookups in tests
        self.addCleanup(lambda: setattr(pi_watch, "resolve_name", self._rn))

    def watch(self, pi, win, base="http://192.168.8.161:9000"):
        sleeps = []
        w = launcher.make_watch(self.P, win, base, self.data, opener=pi.opener)
        w.sleep = sleeps.append
        w.sleeps = sleeps
        return w

    def test_goes_away_and_returns_reopens_the_same_view(self):
        pi, win = FakePi({"http://192.168.8.161:9000"}), FakeWindow()
        w = self.watch(pi, win)
        m = 0
        m = w.step(m); self.assertEqual((m, win.events), (0, []))
        pi.up.clear()
        for _ in range(pi_watch.MISSES - 1):
            m = w.step(m)
        self.assertEqual(win.events, [])                 # a couple of misses is not a loss
        m = w.step(m)
        self.assertEqual([e[0] for e in win.events], ["lost"])
        self.assertIn("Looking for your Pi", win.events[0][1])
        self.assertFalse(w.reconnect())                  # still away: asks again, shows nothing new
        self.assertEqual(len(win.events), 1)
        pi.up.add("http://192.168.8.161:9000")
        self.assertTrue(w.reconnect())
        self.assertEqual(win.events[-1], ("page", "http://192.168.8.161:9000/#/login"))

    def test_only_the_second_address_answers(self):
        pi = FakePi({"http://192.168.68.77:9000"})
        win = FakeWindow()
        pi_watch.remember_seen(self.data, "http://192.168.68.77:9000")   # seen on the other network earlier
        pi_watch.remember_seen(self.data, "http://192.168.8.161:9000")
        w = self.watch(pi, win)
        self.assertEqual(w.candidates()[:2], ["http://192.168.8.161:9000", "http://192.168.68.77:9000"])
        w.lost = True
        self.assertTrue(w.reconnect())
        self.assertEqual(w.base, "http://192.168.68.77:9000")
        self.assertEqual(win.events[-1][0], "page")
        self.assertEqual(pi_watch.load_seen(self.data)[0], "http://192.168.68.77:9000")

    def test_changed_network_is_found_by_name(self):
        with open(os.path.join(self.data, pi_watch.NAMES_FILE), "w") as f:
            f.write("# my names\nrouter-name.lan\n")
        pi_watch.resolve_name = lambda h, p: "192.168.68.9" if h == "router-name.lan" else None
        pi = FakePi({"http://192.168.68.9"})
        w = self.watch(pi, FakeWindow())
        self.assertTrue(w.reconnect())
        self.assertEqual(w.base, "http://192.168.68.9")           # opened by the IP the name turned out to be
        self.assertEqual(pi_watch.load_seen(self.data)[0], "http://192.168.68.9")

    def test_never_gives_up_never_runs_here_and_backs_off(self):
        pi, win = FakePi(set()), FakeWindow()
        w = self.watch(pi, win)
        n = {"loops": 0}
        orig = w.sleep
        def sleeper(s):
            orig(s); n["loops"] += 1
            if n["loops"] >= 14: w.stop.set()
        w.sleep = sleeper
        w.run()
        waits = [s for s in w.sleeps if s != pi_watch.POLL_S]
        self.assertGreater(len(waits), 5)
        self.assertEqual(waits[0], pi_watch.BACKOFF_FIRST_S)
        self.assertEqual(max(waits), pi_watch.BACKOFF_MAX_S)
        self.assertTrue(all(b >= a for a, b in zip(waits, waits[1:])))
        self.assertEqual([e[0] for e in win.events], ["lost"])          # one lost page, nothing else, ever

    def test_the_watcher_cannot_start_a_local_server(self):
        src = open(pi_watch.__file__).read()
        src = src.replace("Local Network", "")       # the name of the macOS setting, in BLOCKED_TEXT
        for word in ("Local", "popen", "subprocess", "--serve"):
            self.assertNotIn(word, src)
        import inspect
        self.assertNotIn("local", inspect.getsource(launcher.make_watch))

    def test_recovers_when_the_pi_returns_during_the_run_loop(self):
        pi, win = FakePi({"http://192.168.8.161:9000"}), FakeWindow()
        w = self.watch(pi, win)
        calls = {"n": 0}
        def sleeper(s):
            calls["n"] += 1
            if calls["n"] == 1: pi.up.clear()                   # goes away after the first poll
            if calls["n"] == 12: pi.up.add("http://192.168.8.161:9000")   # and returns
            if win.events and win.events[-1][0] == "page": w.stop.set()
        w.sleep = sleeper
        w.run()
        self.assertEqual([e[0] for e in win.events], ["lost", "page"])

    def test_a_blocked_network_is_told_from_a_pi_that_is_off(self):
        import errno
        now = [0.0]

        def conn(err, secs):
            def go(addr, timeout):
                now[0] += secs
                raise OSError(err, "x")
            return go
        ask = lambda err, secs, at="192.168.8.161:9000": pi_watch.network_blocked(["steezy.local:9000", at], conn(err, secs), lambda: now[0])
        self.assertTrue(ask(errno.EHOSTUNREACH, 0.001))
        self.assertFalse(ask(errno.EHOSTUNREACH, 3.0))          # nobody at that address
        self.assertFalse(ask(errno.ECONNREFUSED, 0.001))
        self.assertFalse(ask(errno.EHOSTUNREACH, 0.001, "8.8.8.8:9000"))
        notes = []
        w = pi_watch.PiWatch("", tempfile.mkdtemp(), [], lambda b: False, lambda c: None, None, None, lambda: "",
                      blocked=lambda b: True, show_note=notes.append)
        self.assertFalse(w.reconnect())
        self.assertEqual(notes, [pi_watch.BLOCKED_TEXT])

    def test_running_here_takes_one_tap(self):
        self.assertNotIn("Sure?", pi_watch.LOST_HTML)
        self.assertNotIn("armed", pi_watch.LOST_HTML)

    def test_route_and_seen_list_helpers(self):
        self.assertEqual(pi_watch.route_of("http://x:9000/#/login"), "#/login")
        self.assertEqual(pi_watch.route_of("about:blank"), "")
        for i in range(12):
            pi_watch.remember_seen(self.data, "http://h%d" % i)
        self.assertEqual(len(pi_watch.load_seen(self.data)), pi_watch.SEEN_MAX)
        self.assertEqual(pi_watch.load_seen(self.data)[0], "http://h11")


    def test_a_name_that_takes_five_seconds_to_resolve_is_still_found_and_its_ip_saved(self):
        import time
        def slow(host, port):
            time.sleep(5.0) if host == "pi-name.local" else None
            return "192.168.68.53" if host == "pi-name.local" else None
        pi_watch.resolve_name = slow
        pi = FakePi({"http://192.168.68.53:9000"})
        open(os.path.join(self.data, "pi_names.txt"), "w").write("pi-name.local:9000\n")
        t0 = time.monotonic()
        found = pi_watch.find(self.P.find_pi, pi_watch.candidates(self.data, launcher.PI_ADDRESSES),
                              pi_watch.Prober(lambda u: self.P.looks_like(u, self.P.lights_state, timeout=3.0, opener=pi.opener)),
                              self.data)
        took = time.monotonic() - t0
        self.assertEqual(found, "http://192.168.68.53:9000")
        self.assertGreater(took, 4.5)                    # it really waited out the slow lookup
        self.assertLess(took, 9.0)                       # and a dead address beside it didn't add its own wait
        self.assertEqual(pi_watch.load_seen(self.data)[0], "http://192.168.68.53:9000")


if __name__ == "__main__":
    unittest.main()