"""Recorded patterns, pacing, business targets and the optional silent MP4."""
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch, Mock

from animations import Animator, FRAMES, MOVIE
import magic
from telegram_api import ApiError, Telegram
from test_bot import Scenario, Fake, OWNER, PEER


class Sequence(TestCase):
    def test_colors_mosaic_fill_and_shrink(self):
        frames = FRAMES["gogo"]
        self.assertEqual(len(frames), 78)
        self.assertEqual(len(set(frames[8:23])), 15)
        self.assertEqual(len(magic.MOSAICS), 15)
        for i, color in enumerate(magic.PALETTE[1:]):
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
            base = base.replace("🤍", "❤️", 2 if magic.TICKS[j] == 375 else 1)
            self.assertEqual(frames[j], base)
        for frame, n in zip(frames[-9:], range(9, 0, -1)):
            self.assertEqual(frame, "\n".join(["❤️"*n]*n))
        self.assertTrue(all(d > 0 for d in magic.DELAYS))
        self.assertAlmostEqual(sum(magic.DELAYS), (602-126)/30)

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
        self.assertEqual(len(seen), 78)
        for when, tick in zip(seen, magic.TICKS):
            self.assertAlmostEqual(when, (tick-126)/30)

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
        edit = Mock(side_effect=[ApiError(0), ApiError(400, unchanged=True)] + [None]*9)
        stop = Mock()
        stop.wait.return_value = False
        fx._run_frames(stop, "pulse", 0, edit)
        self.assertEqual([x.args[0] for x in edit.call_args_list],
                         [FRAMES["pulse"][1]] + list(FRAMES["pulse"][1:]))
        self.assertIn(((0.35,), {}), stop.wait.call_args_list)

    def test_video_edit_and_preview_are_valid_multipart(self):
        api = Telegram("1:" + "x"*24)
        data = MOVIE.read_bytes()
        self.assertEqual(data[4:8], b"ftyp")
        self.assertIn(b"avc1", data)
        self.assertNotIn(b"soun", data)
        for target in (dict(chat_id=OWNER), dict(chat_id=PEER, business_connection_id="abc", message_id=23)):
            with patch.object(api, "_send") as send:
                api.send_effect(data, **target)
            method, body, mime, _ = send.call_args.args
            parts = BytesParser(policy=default).parsebytes(
                b"Content-Type: "+mime.encode()+b"\r\n\r\n"+body)
            fields = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                      for p in parts.iter_parts()}
            self.assertEqual(fields.pop("animation"), data)
            if "message_id" in target:
                self.assertEqual(method, "editMessageMedia")
                self.assertEqual(json.loads(fields.pop("media")),
                                 {"type": "animation", "media": "attach://animation"})
            else:
                self.assertEqual(method, "sendAnimation")
            self.assertEqual(fields, {k:str(v).encode() for k,v in target.items()})


class Routing(Scenario):
    def setUp(self):
        super().setUp()
        self.bot.fx.interval = 0

    def test_typed_aliases(self):
        for i, alias in enumerate(("❤️ magic", "❤ magic", "/magic"), 12):
            with patch.object(self.bot.fx, "start") as play:
                self.msg(alias, sender=OWNER, mid=i)
                play.assert_called_once_with("gogo", PEER, "abc", i)
        with patch.object(self.bot.fx, "start") as play:
            self.cmd("❤️ magic")
            play.assert_called_once_with("gogo", OWNER, "", None)

    def test_smooth_is_one_edit_and_owner_preview_is_new(self):
        self.api.send_effect = Mock()
        self.msg("/smooth", mid=77, sender=OWNER)
        self.api.send_effect.assert_called_once_with(MOVIE.read_bytes(), chat_id=PEER,
                                                     business_connection_id="abc", message_id=77)
        self.assertFalse(self.bot.fx.active)
        self.cb("fx:smooth")
        self.api.send_effect.assert_called_with(MOVIE.read_bytes(), chat_id=OWNER)
        self.assertFalse(self.api.auto())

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
