"""Synthetic CallMeBot replies. No external requests or calls."""
from unittest import TestCase
from unittest.mock import patch
from threading import Event

from callmebot import classify, call_owner
from main import poll
from test_bot import Scenario, OWNER, PEER, private

QUEUED = b"""Checking Authorization for @sample_owner...<br>
Using bot: <b>@CallMeBot_API2</b><br>Authorization OK<br>
User: @sample_owner<br>Text to speech: This is a test call<br>
Converting mp3 file. Starting Telegram Audio Call. Checking if line is busy...
<br>Result: Line is busy (call queued).<br>The call has been queued.
You will get the call in 10-20 seconds aprox. (id:12345) End.-"""


class Response(TestCase):
    def test_queue_is_not_proof_of_delivery(self):
        r = classify(200, QUEUED)
        self.assertIn("Линия занята", r.message)
        self.assertIn("очередь", r.message)
        self.assertIn("10–20", r.message)
        self.assertIn("@CallMeBot_API2", r.message)
        self.assertNotIn("sample_owner", r.message)
        self.assertNotIn("12345", r.message)
        self.assertFalse(r.rejected)

    def test_200_is_not_automatically_success(self):
        for body, expected in [
            (b"Authorization OK", "не подтвердил"),
            (b"<b>Error:</b> No User specified.", "не нашёл"),
            (b"User not authorized", "доступ"),
            (b"Calls are disabled", "Конфиденциальность"),
            (b"Someone has reported CallMeBot as spamer", "ограничении"),
            (b"Line is busy", "не подтвердил"),
            (b"Call failed. Not queued", "ошибке"),
            (b'{"ok":false}', "ошибке"),
            (b"<script>Call queued</script>Loading...", "не подтвердил"),
            (b"", "не подтвердил"),
            (b"Call started", "принял заявку"),
            (b"Checking if line is busy... Result: Call started", "принял заявку"),
        ]:
            with self.subTest(body=body):
                self.assertIn(expected, classify(200, body).message)
        self.assertIn("частоту", classify(429, QUEUED).message)
        self.assertIn("503", classify(503, QUEUED).message)
        self.assertNotIn("queued", classify(403, QUEUED).message)


class Checks(Scenario):
    def setUp(self):
        super().setUp()
        wrapped = self.api.call

        def api(method, **params):
            if method == "getChat":
                self.assertEqual(params, {"chat_id": OWNER})
                return dict(private(OWNER), username="Sample_Owner")
            return wrapped(method, **params)

        self.api.call = api
        p = patch("callmebot.request.build_opener")
        self.network = p.start()
        self.addCleanup(p.stop)
        self.send = self.network.return_value.open
        response = self.send.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = QUEUED
        self.response = response

    def open_test(self):
        self.cb("callon")
        self.cmd("/calltest")
        button = self.api.last()["reply_markup"]["inline_keyboard"][0][0]
        self.assertIn("Позвонить мне", button["text"])
        return button["callback_data"]

    def finish(self):
        self.bot.call_job[0].result(timeout=2)
        self.bot.drain()

    def test_explicit_self_test_without_live_alarm_uses_poll_loop(self):
        dial = self.open_test()
        self.send.assert_not_called()
        self.cb(dial)
        self.bot.call_job[0].result(timeout=2)
        self.api.q = [[]]
        poll(self.bot, lambda: self.bot.call_job is None)
        self.assertIsNone(self.bot.call_job)
        self.assertFalse(self.s["away"] or self.s["alarm"] or self.s["alerts"])
        self.assertEqual(self.send.call_args.args[0],
                         "https://api.callmebot.com/start.php?user=@Sample_Owner&text=This+is+a+test+call")
        self.assertEqual(self.api.last()["chat_id"], OWNER)
        self.assertIn("в очередь", self.api.last()["text"])
        self.assertNotIn("12345", str(self.s))
        self.cb(dial)
        self.cmd("/calltest")
        self.assertIn("через 60", self.api.last()["text"])
        self.assertEqual(self.s["call_after"], 0)
        self.send.assert_called_once()

    def test_no_dial_from_strangers_old_buttons_or_disabled_calls(self):
        self.cmd("/calltest")
        self.assertIn("Сначала включи", self.api.last()["text"])
        dial = self.open_test()
        self.cmd("/calltest", PEER)
        self.cb(dial, uid=PEER)
        self.api.t += 121
        self.cb(dial)
        dial = self.open_test()
        self.cb("calloff")
        self.cb(dial)
        self.assertIsNone(self.bot.call_job)
        self.send.assert_not_called()

    def test_existing_alarm_has_priority_over_test(self):
        self.cb("callon")
        self.go()
        self.msg("срочно")
        self.cmd("/calltest")
        self.assertIn("Ожидается автоматический звонок", self.api.last()["text"])
        self.api.t += 30
        self.bot.drain()
        self.finish()
        self.cmd("/alerts")
        self.assertIn("Линия занята", self.api.last()["text"])
        self.assertIn("Дозвон не подтверждён", self.api.last()["text"])
        self.assertEqual(self.s["call_after"], self.api.t+600)
        self.api.t += 30
        self.bot.drain()
        self.assertIn("в очередь",self.api.last()["text"])
        self.send.assert_called_once()

    def test_rejection_visible_and_no_automatic_redial(self):
        self.response.read.return_value = b"Error: Calls are disabled in user privacy settings"
        self.cb("callon")
        self.go()
        self.msg("СРОЧНО")
        self.api.t += 30
        self.bot.drain()
        self.finish()
        self.assertIn("Конфиденциальность", self.s["call_status"])
        self.assertEqual(self.s["call_after"], self.api.t+60)
        self.api.t += 80
        self.bot.drain()
        self.send.assert_called_once()

    def test_no_repeat_on_network_timeout_or_restart(self):
        self.send.side_effect = TimeoutError()
        self.cb(self.open_test())
        self.finish()
        self.assertIn("Нет ответа",self.s["test_status"])
        self.restart()
        self.cmd("/alerts")
        self.assertIn("Нет ответа",self.api.last()["text"])
        self.send.assert_called_once()

    def test_unverified_destination_never_reaches_service(self):
        r = call_owner(self.api, OWNER, "different", Event(), True)
        self.assertTrue(r.rejected)
        self.send.assert_not_called()

    def test_old_optimistic_status_is_not_reused(self):
        self.s.update(call_name="sample_owner", call_status="📞 Запрос передан CallMeBot. Ответ на звонок не проверяется.")
        self.v.save()
        self.restart()
        self.cmd("/alerts")
        self.assertIn("Прошлая версия", self.api.last()["text"])
        self.send.assert_not_called()
