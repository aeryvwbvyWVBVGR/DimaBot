"""Recorded patterns, opening frames, pacing and business targets."""
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch, Mock

from animations import Animator, FRAMES
import heart
from telegram_api import ApiError, Telegram
from test_bot import Scenario, Fake, OWNER, PEER


class Sequence(TestCase):
    def test_colors_mosaic_fill_and_shrink(self):
        sequence = FRAMES["gogo"]
        self.assertEqual(len(sequence), 89)
        self.assertEqual(sequence[:9], tuple(reversed(sequence[-9:])))
        frames = sequence[11:]
        self.assertEqual(len(frames), 78)
        self.assertEqual(len(set(frames[8:23])), 15)
        self.assertEqual(len(heart.MOSAICS), 15)
        for i, color in enumerate(heart.PALETTE[1:]):
            self.assertEqual(frames[i].count(color), 34)
            self.assertEqual(frames[i].count("🤍"), 47)
        self.assertEqual(frames[9].splitlines(), [
            "🤍🤍🤍🤍🤍🤍🤍🤍🤍", "🤍🤍💜💚🤍❤️💚🤍🤍",
            "🤍💚🖤💙❤️💙💜💙🤍", "🤍❤️💜💚🧡💚🧡💙🤍",
            "🤍💙💛💚💚❤️💛💚🤍", "🤍🤍💙🖤💚❤️💜🤍🤍",
            "🤍🤍🤍❤️❤️💚🤍🤍🤍", "🤍🤍🤍🤍💛🤍🤍🤍🤍",
            "🤍🤍🤍🤍🤍🤍🤍🤍🤍"])
        self.assertEqual(frames[23], frames[0])
        base = frames[0]
        for j in range(24, 70):
            base = base.replace("🤍", "❤️", 2 if heart.TICKS[j+11] == 375 else 1)
            self.assertEqual(frames[j], base)
        for frame, n in zip(frames[-9:], range(9, 0, -1)):
            self.assertEqual(frame, "\n".join(["❤️"*n]*n))
        self.assertTrue(all(d > 0 for d in heart.DELAYS))
        self.assertAlmostEqual(sum(heart.DELAYS), (602-52)/30)

    def test_latency_counts_towards_pacing(self):
        api = Fake()
        fx = Animator(api)
        self.addCleanup(fx.close)
        clock = [0.0]
        seen = []

        def send(*args, **kwargs):
            seen.append(clock[0])
            clock[0] += 0.06
            return True

        def wait(dt):
            clock[0] += dt
            return False

        api.call = send
        stop = Mock()
        stop.wait.side_effect = wait
        with patch("animations.monotonic", lambda: clock[0]), patch("animations.Event", return_value=stop):
            fx.start("gogo", PEER, "abc", 17).result(timeout=3)
        self.assertEqual(len(seen), 89)
        for when, tick in zip(seen, heart.TICKS):
            self.assertAlmostEqual(when, (tick-52)/30)

    def test_edits_reuse_https_and_respect_telegram_delay(self):
        def response(status, **extra):
            data = BytesIO(json.dumps(dict(ok=status==200, **extra)).encode())
            data.status = status
            return data

        api = Telegram("1:" + "x"*24)
        with (patch("telegram_api.request.getproxies", return_value={}),
              patch("telegram_api.HTTPSConnection") as https):
            conn = https.return_value
            conn.getresponse.side_effect = [
                response(200), response(429, parameters=dict(retry_after=3)),
                response(400, description="Bad Request: message is not modified")]
            with api.edit_stream(chat_id=PEER, business_connection_id="abc", message_id=15) as edit:
                edit("one")
                with self.assertRaises(ApiError) as err:
                    edit("two")
                self.assertEqual((err.exception.code, err.exception.retry_after), (429, 3))
                with self.assertRaises(ApiError) as err:
                    edit("two")
                self.assertTrue(err.exception.unchanged)
            https.assert_called_once_with("api.telegram.org", timeout=8)
            conn.close.assert_called_once()
            self.assertEqual(conn.request.call_count, 3)
            for call in conn.request.call_args_list:
                self.assertEqual(call.args[0], "POST")
                self.assertTrue(call.args[1].endswith("/editMessageText"))
                self.assertEqual(json.loads(call.args[2])["message_id"], 15)

    def test_disconnected_worker_retries_same_frame(self):
        fx = Animator(Fake())
        self.addCleanup(fx.close)
        edit = Mock(side_effect=[ApiError(0), ApiError(400, unchanged=True)] + [None]*len(FRAMES["pulse"]))
        stop = Mock()
        stop.wait.return_value = False
        fx._run_frames(stop, "pulse", 0, edit)
        self.assertEqual([x.args[0] for x in edit.call_args_list],
                         [FRAMES["pulse"][1]] + list(FRAMES["pulse"][1:]))
        self.assertIn(((0.35,), {}), stop.wait.call_args_list)


class Routing(Scenario):
    def setUp(self):
        super().setUp()
        self.bot.fx.interval = 0

    def test_old_triggers_no_longer_animate(self):
        with patch.object(self.bot.fx, "start") as play:
            for alias in ("❤️ magic", "❤ magic", "/magic", "/smooth"):
                self.msg(alias, sender=OWNER)
                self.cmd(alias)
            self.cb("fx:smooth")
            self.assertIn("Анимации", self.api.last()["text"])
            play.assert_not_called()
        self.assertFalse(any(k in ("sendAnimation","editMessageMedia") for k,_ in self.api.calls))

    def test_menu_pages_cover_all_effects(self):
        commands = []
        for page in ("animations","animations:2"):
            self.cb(page)
            screen = self.api.last()
            for row in screen["reply_markup"]["inline_keyboard"]:
                for button in row:
                    action = button["callback_data"]
                    if action.startswith("fx:") and action != "fx:stopfx":
                        commands.append(action[3:])
                        self.assertIn("/"+action[3:], screen["text"])
        self.assertEqual(commands, list(FRAMES))
        self.assertEqual(len(set(commands)), 14)

    def test_only_explicit_edit_refusal_falls_back_to_one_new_post(self):
        call = self.api.call

        def first_denied(method, **params):
            if method == "editMessageText" and params.get("message_id") == 23:
                raise ApiError(400, uneditable=True)
            return call(method, **params)

        self.api.call = first_denied
        self.msg("/gogo", sender=OWNER, mid=23)
        self.bot.fx.pool.shutdown(wait=True)
        self.assertEqual(len(self.api.auto()), 1)
        edits = [x for t,x in self.api.calls if t == "editMessageText"]
        self.assertEqual({e["message_id"] for e in edits}, {90001})
        self.assertEqual([self.api.auto()[0]["text"]] + [e["text"] for e in edits],
                         list(FRAMES["gogo"]))

    def test_never_repost_missing_deleted_forbidden_or_ambiguous(self):
        call = self.api.call
        for code in (0, 400, 403, 429, 500):
            def deny(method, **params):
                if method == "editMessageText":
                    raise ApiError(code)
                return call(method, **params)
            self.api.call = deny
            self.msg("/gogo", sender=OWNER, mid=23)
            self.assertFalse(self.api.auto())
            self.assertFalse(self.bot.fx.active)
            self.assertEqual(self.api.last()["chat_id"], OWNER)

    def test_echo_keeps_context_but_manual_overwrite_stops(self):
        self.bot.fx.interval = 60
        self.msg("/gogo", sender=OWNER, mid=28)
        with patch.object(self.bot, "reset_context") as reset:
            self.msg(FRAMES["gogo"][0], sender=OWNER, mid=28, edit=True)
            self.assertIn(("abc", PEER), self.bot.fx.active)
            self.assertNotIn(((str(PEER),), {}), reset.call_args_list)
        self.msg("Уже иду!", sender=OWNER, mid=28, edit=True)
        self.assertFalse(self.bot.fx.active)
