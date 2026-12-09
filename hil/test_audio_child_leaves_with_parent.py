#!/usr/bin/env python3
"""The audio capture child must leave when its parent is gone (2026-12-08: a Mac had 15 of them left over from force-quit lights apps,
all still sending the show's sound to the video app: 16 senders at once, 16 times the sound, glitches).

No hardware needed.

    python3 hil/test_audio_child_leaves_with_parent.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


class WatchParentTests(unittest.TestCase):
    def test_it_leaves_as_soon_as_the_parent_id_changes(self):
        ppids = iter([500, 500, 500, 1])                           # the parent dies: the child is handed to process 1
        exits = []
        sl._watch_parent(500, exit_fn=exits.append, getppid=lambda: next(ppids), sleep=lambda s: None)
        self.assertEqual([0], exits)

    def test_it_stays_while_the_parent_lives(self):
        calls = [0]
        def getppid():
            calls[0] += 1
            if calls[0] > 50:
                raise StopIteration                                 # the test ends the loop; the parent never died
            return 500
        exits = []
        with self.assertRaises(StopIteration):
            sl._watch_parent(500, exit_fn=exits.append, getppid=getppid, sleep=lambda s: None)
        self.assertEqual([], exits)

    def test_the_capture_child_starts_the_watch(self):
        import inspect
        src = inspect.getsource(sl._audio_capture_entry)
        self.assertIn("_watch_parent", src)


if __name__ == "__main__":
    unittest.main()
