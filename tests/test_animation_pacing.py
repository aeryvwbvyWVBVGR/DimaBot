"""Simulate slow edits and Telegram waits without network calls or real sleeps."""
from contextlib import contextmanager
from unittest import TestCase
from unittest.mock import patch

from animations import Animator, FRAMES, STEP
from telegram_api import ApiError
from test_bot import Fake, PEER


class Clock:
    def __init__(self):
        self.now = 0.0
        self.stop_during_backoff = False

    def wait(self, delay):
        self.now += delay
        return self.stop_during_backoff and delay >= 1


class Pacing(TestCase):
    def setUp(self):
        self.api = Fake()
        self.fx = Animator(self.api)
        self.addCleanup(self.fx.close)
        self.clock = Clock()

    def playback(self, edit):
        with patch("animations.monotonic", lambda: self.clock.now):
            self.fx._run_frames(self.clock, "wave", 0, edit)

    def test_jitter_does_not_accumulate_or_cause_bursts(self):
        seen = []

        def edit(text):
            seen.append((text, self.clock.now))
            self.clock.now += 0.32 if len(seen)%6 == 0 else 0.06

        self.playback(edit)
        self.assertEqual([s for s, _ in seen], list(FRAMES["wave"][1:]))
        self.assertAlmostEqual(seen[0][1], STEP)
        self.assertLess(abs(seen[-1][1] - len(seen)*STEP), STEP)
        self.assertGreater(min(b[1]-a[1] for a, b in zip(seen, seen[1:])), STEP*.84)

    def test_flood_wait_respected_then_recovers_gradually(self):
        attempts = []
        accepted = []

        def edit(text):
            attempts.append(self.clock.now)
            self.clock.now += .07
            if len(attempts) == 3:
                raise ApiError(429, 2)
            accepted.append(text)

        self.playback(edit)
        self.assertGreaterEqual(attempts[3] - attempts[2], 2.07-1e-8)
        self.assertEqual(accepted, list(FRAMES["wave"][1:]))
        gaps = [b-a for a,b in zip(attempts[3:], attempts[4:])]
        self.assertGreater(gaps[0], STEP)
        self.assertTrue(all(b <= a+1e-8 for a,b in zip(gaps, gaps[1:])))
        self.assertAlmostEqual(gaps[-1], STEP)

    def test_stop_during_backoff_prevents_retry_and_outro(self):
        seen = []

        def edit(text):
            seen.append(text)
            raise ApiError(429, 3)

        self.clock.stop_during_backoff = True
        self.playback(edit)
        self.assertEqual(seen, [FRAMES["wave"][1]])

    def test_one_stream_per_business_animation_including_first_and_last(self):
        events = []

        @contextmanager
        def stream(**target):
            events.append(target)
            try:
                yield events.append
            finally:
                events.append("closed")

        self.fx.interval = 0
        self.api.edit_stream = stream
        self.fx.start("letter", PEER, "abc", 7).result(timeout=3)
        self.fx.pool.shutdown(wait=True)
        self.assertEqual(events[0], dict(chat_id=PEER, business_connection_id="abc", message_id=7))
        self.assertEqual(events[1:-1], list(FRAMES["letter"]))
        self.assertEqual(events[-1], "closed")
        self.assertFalse(self.fx.active or self.api.calls)
