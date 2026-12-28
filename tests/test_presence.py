"""Owner activity, queues, and locally simulated iOS open/close automations."""
from concurrent.futures import Future
import os
import secrets
from unittest.mock import patch
from urllib import request, error

from presence import phone_service
from telegram_api import Telegram
from test_bot import Scenario, OWNER, PEER, BOT


class Presence(Scenario):
    def setUp(self):
        super().setUp()
        self.cb("route:both")
        self.go()

    def test_owner_pauses_all_channels_without_changing_settings(self):
        self.msg("Я отвечаю сам", sender=OWNER)
        for cid in (PEER, PEER+1):
            self.msg("вопрос", cid=cid)
            self.cmd("вопрос", uid=cid)
        self.assertFalse(any(k=="sendMessage" and p["chat_id"]!=OWNER for k,p in self.api.calls))
        self.assertTrue(self.s["away"])
        self.assertEqual(self.s["scope"], "all")
        self.api.t += 250
        self.msg(None, sender=OWNER, voice={"file_id":"voice"})
        self.api.t += 299
        self.msg(cid=PEER+1)
        self.assertFalse(self.api.auto())
        self.api.t += 1
        self.msg(cid=PEER+1, date=self.api.t-5)
        self.assertFalse(self.api.auto())  # A delayed update during the pause.
        self.msg(cid=PEER+1)
        self.assertEqual(len(self.api.auto()), 1)
        self.msg()
        self.assertEqual(len(self.api.auto()), 1)  # Independent per-chat manual pause.

    def test_owner_commands_are_private_and_sticky(self):
        self.cmd("/online", uid=PEER)
        self.cmd("/online", forward_origin={"type": "user"})
        self.msg("/online", sender=PEER)
        self.assertFalse(self.s["online_hold"])
        self.cmd("/online")
        self.assertTrue(self.s["online_hold"])
        self.restart()
        self.api.t += 7200
        self.cmd("/offline", uid=PEER)
        self.msg("привет")
        self.assertFalse(self.api.auto())
        self.cmd("/offline")
        self.msg()
        self.assertEqual(len(self.api.auto()), 1)
        self.cmd("/stop")
        self.cmd("/online")
        self.cmd("/offline")
        self.assertFalse(self.s["away"])

    def test_scheduled_messages_and_bot_edits_are_not_owner_presence(self):
        for opts in (dict(is_from_offline=True), dict(sender_business_bot={"id":BOT}),
                     dict(via_bot={"id":BOT}), dict(date=self.api.t-360)):
            self.msg("отложено", sender=OWNER, **opts)
        self.assertFalse(self.bot.active_note())
        self.msg("свежая правка", sender=OWNER, edit=True, date=self.api.t-360, edit_date=self.api.t)
        self.assertTrue(self.bot.active_note())
        self.cb("activity:0")
        self.assertFalse(self.bot.active_note())

    def test_online_still_alerts_owner_but_says_nothing_to_peers(self):
        self.cmd("/online")
        self.msg("СРОЧНО!")
        self.assertEqual(len(self.s["alerts"]), 1)
        self.assertFalse(self.api.auto())
        self.assertEqual(self.api.last()["chat_id"], OWNER)
        self.msg("/quiet")
        self.assertTrue(self.s["chats"][str(PEER)]["optout"])
        self.assertFalse(self.api.auto())

    def test_online_clears_cloud_and_postponed_jobs(self):
        cid = str(PEER)
        self.bot.chat(cid)
        future = Future()
        self.bot.tasks[cid] = dict(future=future, next=[], started=self.api.t)
        self.bot.deferred.append(dict(cid=cid, kind="message", due=self.api.t+2))
        self.msg("я здесь", sender=OWNER, cid=PEER+3)
        self.assertTrue(future.cancelled())
        self.assertFalse(self.bot.tasks or self.bot.deferred)
        self.api.t += 600
        self.bot.drain()
        self.assertFalse(self.api.auto())

    def test_phone_roundtrip_rejects_bad_key_and_pauses_while_reading(self):
        key = secrets.token_urlsafe(32)
        with patch.dict(os.environ, {"DIMA_PRESENCE_KEY":key, "PORT":"0"}), \
                phone_service(self.bot.phone, "127.0.0.1") as port:
            opener = request.build_opener(request.ProxyHandler({}))

            def post(path, value=key):
                req = request.Request(f"http://127.0.0.1:{port}/"+path, method="POST",
                                      headers={"X-Presence-Key":value})
                with opener.open(req, timeout=3) as response:
                    self.assertEqual(response.status, 204)

            with self.assertRaises(error.HTTPError) as err:
                post("online", "invalid")
            self.assertEqual(err.exception.code, 401)
            self.assertFalse(self.bot.active_note())
            post("online")
            self.msg("ты тут?")
            self.msg("отвечаю лично", sender=OWNER)
            self.api.t += 7200
            self.msg("ещё вопрос", cid=PEER+1)
            self.assertFalse(self.api.auto())
            self.cmd("/presence")
            self.assertIn("iPhone", self.api.last()["text"])
            self.assertNotIn(key, str(self.api.calls))
            post("offline")
            self.msg()
            self.assertEqual(len(self.api.auto()), 1)
            self.cmd("/online")
            post("offline")
            self.msg()
            self.assertEqual(len(self.api.auto()), 1)
            self.cmd("/offline")
            self.msg()
            self.assertEqual(len(self.api.auto()), 2)

    def test_toggle_while_generating_drops_even_a_completed_answer(self):
        self.bot.phone.enabled = True
        cid = str(PEER)
        self.bot.chat(cid)
        future = Future()
        future.set_result("устарело")
        self.s["mode"] = "ollama"
        self.bot.tasks[cid] = dict(future=future, next=[], started=self.api.t, date=self.api.t, question="?")
        self.bot.phone.signal(True)
        self.bot.phone.signal(False)
        self.bot.drain()
        self.assertFalse(self.api.auto() or self.bot.tasks)

    def test_final_guard_when_phone_opens_during_telegram_spacing(self):
        api = Telegram("1:"+"x"*20)
        self.bot.phone.enabled = True
        with patch.object(api,"_send") as network, patch("telegram_api.time.sleep",
                side_effect=lambda delay: self.bot.phone.signal(True)):
            self.bot.api = api
            api.call("sendMessage", chat_id=PEER, business_connection_id="abc", text="предыдущее")
            self.msg("вопрос")
            network.assert_called_once()
            self.assertFalse(self.s["delivered"])

    def test_endpoint_off_by_default_and_rejects_short_keys(self):
        with patch.dict(os.environ, {}, clear=True), phone_service(self.bot.phone) as port:
            self.assertIsNone(port)
            self.assertFalse(self.bot.phone.enabled)
        with patch.dict(os.environ, {"DIMA_PRESENCE_KEY":"tiny"}), self.assertRaises(SystemExit):
            with phone_service(self.bot.phone):
                self.fail()
