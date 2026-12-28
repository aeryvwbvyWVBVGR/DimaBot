"""Private alarms with a fake clock and intercepted Telegram and CallMeBot calls."""
from concurrent.futures import Future
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from callmebot import call_owner
from main import poll
from telegram_api import ApiError
from test_bot import Scenario, OWNER, PEER, private, user
from wording import URGENT_HINT, TEMPLATES, with_hint


class Alarms(Scenario):
    def setUp(self):
        super().setUp()
        self.cb("mode:fixed")
        self.go()

    def notices(self):
        return [v for k,v in self.api.calls if k == "sendMessage" and v["chat_id"] == OWNER
                and v["text"].startswith(("🚨 Срочное сообщение", "🔔 Дим, тебя ждут"))]

    def button(self):
        item = self.notices()[-1]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(item["text"], "✅ Я тут")
        return item["callback_data"]

    def tick(self, elapsed):
        self.api.t += elapsed
        self.bot.drain()

    def test_hint_preview_templates_history_and_followups(self):
        for text in TEMPLATES:
            self.assertTrue(with_hint(text).endswith(URGENT_HINT))
        self.cb("preview")
        self.assertIn(URGENT_HINT, self.api.last()["text"])
        self.cb("logging")
        self.msg("Привет")
        self.msg("Ты где?", mid=2)
        self.assertEqual(len(self.api.auto()), 1)
        message = self.api.auto()[0]["text"]
        self.assertEqual(message.count(URGENT_HINT), 1)
        self.assertTrue(message.endswith(URGENT_HINT))
        self.assertIn("/agree", message)
        self.msg("СРОЧНО!", mid=3)
        self.assertNotIn(URGENT_HINT, self.api.auto()[-1]["text"])
        self.assertNotIn(URGENT_HINT, self.s["text"])

    def test_custom_instruction_and_script_are_not_duplicated(self):
        value = "Если важно, напиши «срочно»."
        self.assertEqual(with_hint(value), value)
        self.assertEqual(with_hint("Отправь слово СРОЧНО"), "Отправь слово СРОЧНО")
        self.cb("mode:script")
        self.msg()
        self.msg("Как дела?", mid=2)
        self.assertEqual(self.api.auto()[0]["text"].count("срочно"), 1)
        self.assertNotIn(URGENT_HINT, self.api.auto()[1]["text"])

    def test_ai_hint_once_per_dialogue_kept_out_of_memory(self):
        self.cb("mode:local")
        self.msg()
        self.msg("Как дела?", mid=2)
        self.assertIn(URGENT_HINT, self.api.auto()[0]["text"])
        self.assertNotIn(URGENT_HINT, self.api.auto()[1]["text"])
        self.assertNotIn(URGENT_HINT, str(self.bot.memory))
        self.api.t += 3600
        self.msg("Привет", mid=3)
        self.assertIn(URGENT_HINT, self.api.auto()[-1]["text"])

    def test_cadence_with_no_new_messages_and_real_poll_loop(self):
        self.msg("срочно, секретная реплика")
        start = self.api.t
        times = []
        original = self.api.call

        def run(method, **params):
            if method == "getUpdates":
                self.assertGreater(params["timeout"], 0)
                self.api.t += params["timeout"]
                return []
            if method == "sendMessage":
                times.append(self.api.t-start)
            return original(method, **params)

        self.api.call = run
        poll(self.bot, lambda: self.api.t-start >= 601)
        self.assertEqual(times, [15,30,60,120,180,240,300,600])
        self.assertEqual(len(self.s["alerts"]), 1)
        self.assertEqual(len(self.api.auto()), 1)
        self.assertEqual(len(self.notices()), 9)
        for msg in self.notices():
            self.assertTrue(msg["protect_content"])
            self.assertFalse(msg["disable_notification"])
            self.assertNotIn("секретная реплика", msg["text"])
            self.assertNotIn("business_connection_id", msg)
        self.assertNotIn("секретная реплика", str(self.s["alarm"]))

    def test_only_owner_can_stop_and_old_button_cannot_stop_new_alarm(self):
        self.msg("срочно")
        old = self.button()
        self.cb(old, uid=PEER)
        self.msg("Я тут")
        self.msg("Я отвечу лично", sender=OWNER)
        self.bot.phone.enabled = True
        self.bot.phone.signal(True)
        self.tick(15)
        self.assertEqual(len(self.notices()), 2)
        self.cb(old)
        self.assertIsNone(self.s["alarm"])
        self.tick(601)
        self.assertEqual(len(self.notices()), 2)
        self.msg("срочно", mid=3)
        current = self.button()
        self.assertNotEqual(current, old)
        self.cb(old)
        self.assertTrue(self.s["alarm"])
        self.cb(current)
        self.assertIsNone(self.s["alarm"])

    def test_standby_extends_on_owner_activity_and_drops_old_answers(self):
        self.msg("срочно")
        job = Future()
        self.bot.tasks[str(PEER)] = dict(future=job, next=[])
        self.cb(self.button())
        self.assertTrue(job.cancelled())
        self.assertTrue(self.s["away"])
        self.assertEqual(self.s["standby_until"], self.api.t+300)
        self.api.t += 250
        self.msg("Я здесь", sender=OWNER)
        self.restart()
        self.api.t += 299
        self.msg("вопрос", cid=PEER+1)
        self.api.t += 1
        self.msg("опоздавшее", cid=PEER+1, date=self.api.t-3)
        self.assertEqual(len(self.api.auto()), 1)
        self.msg("новое", cid=PEER+1)
        self.assertEqual(len(self.api.auto()), 2)
        self.assertIsNone(self.s["alarm"])

    def test_restart_combines_peers_without_catch_up_burst(self):
        self.msg("срочно")
        self.msg("срочно", cid=PEER+1)
        current = self.button()
        self.restart()
        self.tick(500)
        self.tick(0)
        self.assertEqual(len(self.notices()), 3)
        self.assertEqual(len(self.s["alarm"]["peers"]), 2)
        self.assertEqual(current, self.button())
        self.msg("/forget", cid=PEER+1)
        self.assertEqual(list(self.s["alarm"]["peers"]), [str(PEER)])
        self.msg("/quiet")
        self.assertIsNone(self.s["alarm"])
        self.tick(600)
        self.assertEqual(len(self.notices()), 3)

    def test_ack_wins_if_callback_arrives_on_deadline(self):
        self.msg("срочно")
        q = {"id":"q", "from":user(OWNER), "data":self.button(),
             "message":{"chat":private(OWNER), "message_id":55}}
        self.api.q = [[{"update_id":100, "callback_query":q}]]
        self.api.t += 15
        poll(self.bot, lambda: self.s["alarm"] is None)
        self.assertEqual(len(self.notices()), 1)
        self.assertTrue(self.bot.active_note())

    def test_telegram_wait_survives_restart_and_presence(self):
        original = self.api.call
        def fail(method, **params):
            if method == "sendMessage" and params["chat_id"] == OWNER:
                raise ApiError(429, 41)
            return original(method, **params)
        with patch.object(self.api, "call", side_effect=fail):
            self.msg("срочно")
            self.msg("СРОЧНО", mid=2)
        self.assertEqual(len(self.api.auto()), 2)
        self.assertIn("в очереди", self.api.auto()[0]["text"])
        self.restart()
        self.cmd("/online")
        self.tick(40)
        self.assertFalse(self.notices())
        self.tick(1)
        self.assertEqual(len(self.notices()), 1)
        self.cmd("/stop")
        self.tick(300)
        self.assertEqual(len(self.notices()), 1)

    def test_denied_ignored_or_demo_never_rings(self):
        self.cmd("/test")
        self.cmd("срочно")
        self.msg("не срочно")
        self.msg("срочно", forward_origin={"type":"user"})
        self.msg("срочно", edit=True)
        self.cb(f"mute:{PEER}")
        self.msg("срочно")
        self.tick(60)
        self.assertFalse(self.notices() or self.s["alarm"])

    def test_expiring_timer_does_not_ack_for_owner(self):
        self.s["until"] = self.api.t + 5
        self.msg("срочно")
        self.tick(15)
        self.assertFalse(self.s["away"])
        self.assertEqual(len(self.notices()), 2)
        self.cb(self.button())
        self.assertFalse(self.s["alarm"] or self.s["away"])

    def test_manual_presence_forwards_ai_urgency_privately(self):
        self.cmd("/online")
        self.msg("/ai срочно")
        self.assertEqual(len(self.notices()), 1)
        self.assertFalse(self.api.auto())
        self.cb(self.button())
        self.tick(600)
        self.assertTrue(self.s["online_hold"])
        self.assertFalse(self.s["alarm"])

    def test_callback_failure_cannot_restore_an_acknowledged_alarm(self):
        self.msg("срочно")
        self.api.fail = "answerCallbackQuery"
        self.cb(self.button())
        self.restart()
        self.tick(60)
        self.assertFalse(self.s["alarm"])
        self.assertEqual(len(self.notices()), 1)

    def test_calls_are_off_by_default(self):
        self.msg("срочно")
        with patch("callmebot.request.build_opener") as network:
            self.tick(30)
            network.assert_not_called()
            self.assertIsNone(self.bot.call_job)
        self.cb("callon")  # getChat did not return a valid owner profile.
        self.assertFalse(self.s["call_name"])

    def enable_calls(self):
        normal = self.api.call
        def custom(method, **params):
            if method == "getChat":
                self.assertEqual(params, {"chat_id": OWNER})
                return dict(private(OWNER), username="Owner_Test")
            return normal(method, **params)
        self.api.call = custom
        self.cb("callon")
        self.assertEqual(self.s["call_name"], "owner_test")

    def test_call_request_is_private_opt_in_and_once_across_restart(self):
        self.enable_calls()
        with patch("callmebot.request.build_opener") as mock:
            send = mock.return_value.open
            send.return_value.__enter__.return_value.status = 200
            send.return_value.__enter__.return_value.read.return_value = b"Call queued"
            self.msg("срочно, закрытый вопрос")
            self.tick(29)
            send.assert_not_called()
            self.tick(1)
            self.bot.call_job[0].result(timeout=2)
            self.tick(1)
            self.assertIn("CallMeBot", self.s["call_status"])
            self.restart()
            self.tick(75)
            self.cb(self.button())
            self.msg("срочно", mid=2)
            self.tick(30)
            send.assert_called_once()
            target = urlsplit(send.call_args.args[0])
            self.assertEqual((target.scheme, target.netloc), ("https", "api.callmebot.com"))
            params = parse_qs(target.query)
            self.assertEqual(params["user"], ["@Owner_Test"])  # Same spelling as the verified account.
            self.assertNotIn("закрытый", str(params))
            self.assertNotIn(str(PEER), str(params))
            self.assertNotIn("Тестовый пользователь", str(params))

    def test_changed_name_cancelled_job_and_early_ack_never_call(self):
        self.enable_calls()
        with patch("callmebot.request.build_opener") as network:
            self.msg("срочно")
            self.cb(self.button())
            self.tick(31)
            stopped = Event()
            stopped.set()
            call_owner(self.api, OWNER, "owner_test", stopped)
            result = call_owner(self.api, OWNER, "anotherperson", Event())
            self.assertIn("изменилось", result.message)
            self.msg("срочно", mid=2)
            self.cb("calloff")
            self.tick(40)
            self.assertFalse(self.s["call_name"] or self.bot.call_job)
            network.assert_not_called()
