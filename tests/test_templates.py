"""One template per conversation, including retries, upgrades and owner pauses."""
from unittest.mock import patch

from telegram_api import ApiError
from test_bot import Scenario, OWNER, PEER


class Templates(Scenario):
    def setUp(self):
        super().setUp()
        self.cb("mode:fixed")
        self.cb("route:both")
        self.go()

    def test_followups_and_urgent_across_restart(self):
        self.msg("Привет")
        self.api.t += 35
        self.msg("Ты где?", mid=2)
        self.restart()
        self.msg("Спишь или нет?", mid=3)
        self.msg(None, mid=4, photo=[{"file_id": "photo"}])
        self.assertEqual(len(self.api.auto()), 1)
        self.assertIn(self.s["text"], self.api.auto()[0]["text"])
        self.msg("СРОЧНО!", mid=5)
        self.msg("Перезвони", mid=6)
        self.msg("ещё срочно", mid=7)
        self.assertEqual(len(self.api.auto()), 3)
        self.assertEqual(len(self.s["alerts"]), 2)
        self.assertTrue(all("уведомление" in v["text"] for v in self.api.auto()[1:]))
        self.assertFalse(self.s["events"])

    def test_gap_is_measured_from_last_incoming_message_per_chat(self):
        self.cb("interval:300")
        self.msg("Привет")
        self.msg("Привет", cid=PEER+1)
        self.cmd("Привет", PEER)
        self.cmd("Ты где?", PEER)
        self.api.t += 299
        self.msg("Ты где?", mid=2)
        self.api.t += 1
        self.msg("Ты тут?", mid=3)
        self.msg("Ты тут?", cid=PEER+1, mid=2)
        self.assertEqual([x["chat_id"] for x in self.api.auto()], [PEER, PEER+1, PEER+1])
        self.assertEqual(self.s["delivered"], 4)
        self.api.t += 300
        self.msg("Новый вопрос", mid=4)
        self.assertEqual(self.s["delivered"], 5)

    def test_migrate_old_every_time_and_keep_last_template(self):
        self.s.update(version=3, pause=0)
        peer = self.bot.chat(str(PEER))
        peer.pop("template_at")
        peer["sent"] = self.api.t
        self.v.save()
        self.restart()
        self.cb("continuous_ok")
        self.assertEqual(self.s["pause"], 3600)
        self.msg("Ещё вопрос")
        self.assertFalse(self.api.auto())
        self.api.t += 3600
        self.msg("А сейчас?", mid=2)
        self.msg("Ещё раз", mid=3)
        self.assertEqual(len(self.api.auto()), 1)

    def test_one_shot_survives_restart_and_can_be_reset(self):
        self.cb("interval:0")
        self.msg()
        self.api.t += 86401
        self.restart()
        self.msg("Напоминаю")
        self.assertEqual(len(self.api.auto()), 1)
        self.cb("back")
        self.cb("away")
        self.msg("Новая сессия")
        self.assertEqual(len(self.api.auto()), 2)

    def test_fallback_after_noai_obeys_same_rule(self):
        self.cb("mode:local")
        self.msg("/noai")
        self.msg("Привет", mid=2)
        self.msg("Ещё вопрос", mid=3)
        self.assertEqual(len(self.api.auto()), 2)
        self.assertIn(self.s["text"], self.api.auto()[-1]["text"])

    def test_no_second_template_while_telegram_delays_the_first(self):
        with patch.object(self.api, "call", side_effect=ApiError(429, 5)) as send:
            self.msg("Привет")
            self.msg("Ты где?", mid=2)
            send.assert_called_once()
        self.assertEqual(len(self.bot.deferred), 1)
        self.api.t += 5
        self.bot.drain()
        self.msg("Ты тут?", mid=3)
        self.assertEqual(len(self.api.auto()), 1)
        self.assertFalse(self.bot.deferred)

    def test_owner_presence_drops_deferred_template_without_starting_gap(self):
        with patch.object(self.api, "call", side_effect=ApiError(429, 5)):
            self.msg("Первый вопрос")
        self.msg("Я в сети", cid=PEER+1, sender=OWNER)
        self.api.t += 5
        self.bot.drain()
        self.msg("Срочно", mid=2)
        self.assertEqual(len(self.s["alerts"]), 1)
        self.assertFalse(self.api.auto() or self.bot.deferred)
        self.api.t += 295
        self.msg("Новый вопрос", mid=3)
        self.msg("И ещё", mid=4)
        self.assertEqual(len(self.api.auto()), 1)
