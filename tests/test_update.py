"""Regression tests for the mobile menu, two Telegram delivery channels and AI."""
import json
import os
import unittest
from datetime import datetime
from io import BytesIO
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError

from ai_client import Yandex, AIError
from main import validate, poll
from telegram_api import ApiError
from test_bot import Scenario, OWNER, BOT, PEER, conn, private, user
from wording import PRESETS, TEMPLATES, CATEGORIES


class Controls(Scenario):
    def tap(self, label):
        rows = self.api.last()["reply_markup"]["inline_keyboard"]
        button = next(b for row in rows for b in row if label in b["text"])
        self.cb(button["callback_data"])

    def test_mobile_setup_direct_and_replies(self):
        self.update(business_connection=conn(enabled=False))
        self.bot.secretary = False
        self.cmd("/start")
        self.tap("Кому отвечать")
        self.tap("Где отвечать")
        self.tap("Чат с ботом")
        self.tap("Всем")
        self.tap("Включить")
        self.assertTrue(self.s["away"])
        self.cmd("Добрый день", PEER)
        sent = self.api.last()
        self.assertEqual(sent["chat_id"], PEER)
        self.assertNotIn("business_connection_id",sent)
        self.assertNotIn("reply_markup",sent)
        self.assertIn("AI Assistant",sent["text"])
        self.assertEqual(self.s["delivered"],1)
        self.cmd("/stop")
        self.assertFalse(self.s["away"])

    def test_direct_and_profile_isolated(self):
        self.cb("route:both")
        self.go()
        self.cmd("входящее",PEER)
        self.msg()
        self.assertEqual(len(self.api.auto()),1)
        self.assertEqual(self.s["delivered"],2)
        self.assertEqual(set(self.s["chats"]),{str(PEER),"d"+str(PEER)})
        self.cb(f"mute:d{PEER}")
        self.cb("interval:0")
        self.msg()
        self.cmd("другое",PEER)
        self.assertEqual(self.s["delivered"],3)
        self.assertEqual(len(self.api.auto()),2)

    def test_diagnostics_when_writing_to_wrong_channel(self):
        self.go()
        self.cmd("Тест",PEER)
        self.cmd("/status")
        self.assertIn("прямо боту",self.api.last()["text"])
        self.assertFalse(self.s["chats"])

    def test_profile_connects_on_first_message(self):
        self.update(business_connection=conn(enabled=False))
        self.go()
        self.msg()
        self.assertEqual(self.s["conn"],"abc")
        self.assertEqual(len(self.api.auto()),1)
        self.assertEqual(self.api.auto()[0]["business_connection_id"],"abc")

    def test_selected_only_direct_forwarded_id(self):
        self.cb("route:direct")
        self.cb("add")
        self.cmd("тест",forward_origin={"type":"user","sender_user":user(PEER)})
        self.tap("Выбрать")
        self.cb("away")
        self.cmd("всем",PEER+1)
        self.assertFalse(self.s["delivered"])
        self.cmd("выбран",PEER)
        self.assertEqual(self.s["delivered"],1)
        self.cb(f"unselect:d{PEER}")
        self.api.t += 3700
        self.cmd("отменён",PEER)
        self.assertEqual(self.s["delivered"],1)

    def test_active_audience_confirmation(self):
        self.go()
        self.cb("selected")
        self.assertTrue(self.s["away"])
        self.msg()
        self.assertFalse(self.api.auto())
        self.cb("all")
        self.assertEqual(self.s["scope"],"selected")
        self.tap("Применить")
        self.msg()
        self.assertEqual(len(self.api.auto()),1)

    def test_failed_send_does_not_consume_interval(self):
        self.go()
        self.api.fail="sendMessage"
        with self.assertRaises(ApiError):
            self.msg()
        self.restart()
        self.api.fail=None
        self.cmd("/status")
        self.assertIn("Telegram 400",self.api.last()["text"])
        self.msg(mid=2)
        self.assertEqual(self.s["delivered"],1)

    def test_direct_bot_does_not_require_business(self):
        api=MagicMock()
        api.call.side_effect=[{"id":BOT},{"url":""}]
        self.assertEqual(validate(api)["id"],BOT)

    def test_do_not_silently_drop_uneditable_menu(self):
        self.api.fail="editMessageText"
        self.cb("settings")
        self.assertEqual(self.api.calls[-1][0],"sendMessage")
        self.assertIn("Настройки",self.api.last()["text"])

    def test_forwarded_consent_command_is_not_valid(self):
        self.bot.ai = MagicMock(ready=True)
        self.cb("mode:ai")
        self.go()
        self.msg()
        self.msg("/ai check",forward_origin={"type":"user"})
        self.msg("test")
        self.assertFalse(self.bot.tasks)
        self.assertFalse(self.s["chats"][str(PEER)].get("ai_ok"))

    def test_expired_draft_and_wrong_button(self):
        self.cb("type")
        self.cmd("Новая фраза")
        stale = self.api.last()["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.cb("preset:1")
        self.cb(stale)
        self.assertEqual(self.s["text"],TEMPLATES[0])
        self.cb("preset:2")
        self.api.t += 601
        self.tap("Сохранить")
        self.assertEqual(self.s["text"],TEMPLATES[0])

    def test_all_presets_through_keyboard(self):
        self.assertEqual(len(PRESETS),36)
        self.assertEqual(len(set(TEMPLATES)),36)
        for cat,title in enumerate(CATEGORIES):
            for group, name, value in PRESETS:
                if group == cat:
                    self.cb("template")
                    self.tap(title)
                    self.tap(name)
                    self.tap("Сохранить")
                    self.assertEqual(self.s["text"],value)

    def test_template_literal_text_no_extra_dialogue(self):
        self.cb("type")
        value = "🦊 Привет <тег> & <b>текст</b>\n\nДо завтра!"
        self.cmd(value)
        self.assertIn("&lt;тег&gt; &amp;",self.api.last()["text"])
        self.tap("Сохранить")
        self.tap("Только заготовка")
        self.go()
        self.msg("Сообщение без особой пометки")
        self.assertEqual(self.api.auto()[0]["text"],"🤖 Auto-Responder\n\n"+value+
                         "\n\n🚨 Если ответ нужен прямо сейчас, напиши «срочно». Я сразу позову Диму.")
        self.assertFalse(self.s["alerts"])

    def test_all_owner_pages_and_keyboard_limits(self):
        self.msg()
        pages = ("home link refresh status routes audience template add type preview settings limits "
                 "manuals schedule hours modes ai tones sizes budgets privacy purge history:0 chats:0 cloud demo continuous").split()
        for page in pages+[f"cat:{i}" for i in range(len(CATEGORIES))]+[f"p:{PEER}"]:
            with self.subTest(page=page):
                self.cb(page)
                last = self.api.last()
                self.assertIn("<b>",last["text"])
                self.assertLessEqual(len(last["text"].encode("utf-16-le"))//2,4096)
                rows = last["reply_markup"]["inline_keyboard"]
                self.assertTrue(rows)
                for row in rows:
                    self.assertTrue(1<=len(row)<=2)
                    for button in row:
                        self.assertTrue(0<len(button["callback_data"].encode())<=64)

    def test_repeat_and_pause_settings(self):
        self.cb("activity:0")  # Isolate per-chat rules from the global activity pause.
        self.cb("mode:fixed")
        self.cb("manual:300")
        self.cb("interval:60")
        self.go()
        self.msg(sender=OWNER)
        self.msg()
        self.assertFalse(self.api.auto())
        self.api.t += 300
        self.msg()
        self.msg()
        self.assertEqual(len(self.api.auto()),1)
        self.api.t += 60
        self.msg()
        self.assertEqual(len(self.api.auto()),2)
        self.msg(sender=OWNER)
        self.cb("manual:0")
        self.cb("interval:0")
        self.msg()
        self.assertEqual(len(self.api.auto()),2)  # No repeat until an explicit reset.
        self.cb(f"resume:{PEER}")
        self.msg()
        self.assertEqual(len(self.api.auto()),3)

    def test_overnight_window_and_timer(self):
        self.api.t = int(datetime(2031,5,1,21,59,tzinfo=self.bot.zone).timestamp())
        self.cb("hours")
        self.cmd("29:00-03:00")
        self.assertFalse(self.s["schedule"])
        self.cmd("22:00 – 08:00")
        self.go()
        self.msg()
        self.assertFalse(self.api.auto())
        self.api.t+=60
        self.msg()
        self.api.t+=3*3600
        self.msg()
        self.api.t+=7*3600
        self.msg()
        self.assertEqual(len(self.api.auto()),2)
        self.cb("always")
        self.cb("timer:1800")
        self.restart()
        self.api.t += 1800
        self.msg()
        self.assertFalse(self.s["away"])
        self.assertEqual(len(self.api.auto()),2)

    def test_old_state_migrates(self):
        self.go()
        self.msg()
        self.s.update(dialogue=True,text="Моя старая заготовка")
        for key in ("mode","manual","route","budget_day","used","schedule","timer","until","ai_status"):
            del self.s[key]
        self.v.save()
        self.restart()
        self.cmd("/start")
        self.assertEqual(self.s["mode"],"script")
        self.assertIn("Моя старая",self.api.last()["text"])
        self.assertEqual(self.s["route"],"profile")
        self.assertIn(str(PEER),self.s["chats"])
        self.assertTrue(self.s["away"])

    def test_opt_out_and_resume(self):
        self.go()
        self.msg("/quiet")
        self.msg()
        self.assertFalse(self.s["delivered"])
        self.msg("/resume")
        self.msg()
        self.assertEqual(self.s["delivered"],1)

    def test_direct_no_admin_access(self):
        self.cb("route:direct")
        self.go()
        self.cmd("/settings",PEER)
        self.cmd("/stop",PEER)
        self.cb("back",uid=PEER)
        self.assertTrue(self.s["away"])
        self.assertNotIn("reply_markup",self.api.last())
        self.assertNotIn("business_connection_id",self.api.last())

    def test_same_id_both_channel_selection(self):
        self.cb("route:both")
        self.cb("add")
        self.cmd(str(PEER))
        self.tap("🤖 Бот")
        self.tap("Выбрать")
        self.cb("away")
        self.msg()
        self.cmd("привет",PEER)
        self.assertFalse(self.api.auto())
        self.assertEqual(self.s["delivered"],1)


class Conversation(Scenario):
    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai = MagicMock(ready=True)
        self.ai.reply.side_effect=lambda text,history,style,length: f"Учитываю {len(history)}. Ответ на {text}"
        self.cb("mode:ai")
        self.go()

    def finish(self):
        for task in list(self.bot.tasks.values()):
            task["future"].exception(timeout=2)
        self.bot.drain()

    def test_real_generation_path_and_separation(self):
        self.cb("tone:formal")
        self.cb("size:short")
        self.msg("не отправлять")
        self.assertIn("/ai",self.api.auto()[-1]["text"])
        self.ai.reply.assert_not_called()
        self.msg("/ai зелёный чемодан")
        self.finish()
        self.ai.reply.assert_called_once_with("зелёный чемодан",[], "formal","short")
        self.assertIn("Ответ на зелёный",self.api.auto()[-1]["text"])
        self.msg("Какого цвета?",mid=4)
        self.finish()
        self.assertIn("Учитываю 1",self.api.auto()[-1]["text"])
        self.msg(cid=PEER+1)
        self.msg("/ai другой чат",cid=PEER+1)
        self.finish()
        self.assertEqual(self.ai.reply.call_args.args[1],[])
        self.assertNotIn("чемодан",str(self.s))
        self.assertEqual(self.s["used"],3)

    def test_removal_of_context_and_no_forwarding(self):
        self.msg()
        self.msg("/ai")
        self.msg("пересланное",forward_origin={"type":"user"})
        self.msg("скрытое",has_protected_content=True)
        self.ai.reply.assert_not_called()
        self.msg("Закрытая реплика")
        self.finish()
        self.assertTrue(self.bot.memory)
        self.msg("/noai")
        self.assertFalse(self.bot.memory)
        self.msg("новая реплика")
        self.assertEqual(self.ai.reply.call_count,1)
        self.msg("/forget")
        self.assertFalse(self.s["chats"])

    def test_old_and_uninvited_consent(self):
        self.msg("/ai не передавай")
        self.ai.reply.assert_not_called()
        self.msg("/ai старый текст",date=self.api.t-181)
        self.ai.reply.assert_not_called()
        self.msg("/ai нормальный текст")
        self.finish()
        self.assertEqual(self.ai.reply.call_count,1)

    def test_missing_api_config(self):
        self.cb("mode:fixed")
        self.ai.ready=False
        self.cb("mode:ai")
        self.assertEqual(self.s["mode"],"fixed")
        self.assertIn("YANDEX_API_KEY",self.api.last()["text"])
        self.cb("probe")
        self.ai.reply.assert_not_called()

    def test_probe_synthetic_request(self):
        self.msg("частный вопрос")
        self.cb("probe")
        self.assertNotIn("частный",str(self.ai.reply.call_args))
        self.assertIn("поздравления",self.api.last()["text"])
        self.assertEqual(self.s["used"],1)

    def test_limited_context_and_expiry(self):
        self.msg()
        self.msg("/ai")
        for n in range(5):
            self.msg("сообщение "+str(n))
            self.finish()
        self.assertEqual(len(self.ai.reply.call_args.args[1]),3)
        self.api.t+=1200
        self.msg("забудь")
        self.finish()
        self.assertFalse(self.ai.reply.call_args.args[1])

    def test_quota_and_reset(self):
        self.cb("budget:10")
        self.s["used"]=10
        self.msg()
        self.msg("/ai вопрос")
        self.assertIn("недоступен",self.api.auto()[-1]["text"])
        self.ai.reply.assert_not_called()
        self.api.t+=86400
        self.msg("проверка")
        self.finish()
        self.assertEqual(self.s["used"],1)

    def test_error_fallback(self):
        self.ai.reply.side_effect=AIError("Сбой")
        self.msg()
        self.msg("/ai проверь")
        self.finish()
        self.assertIn("недоступен",self.api.auto()[-1]["text"])
        self.assertIn("AI Assistant",self.api.auto()[-1]["text"])
        self.assertIn("Сбой",self.s["ai_status"])

    def test_do_not_reply_after_owner_intervenes(self):
        self.msg()
        self.msg("/ai вопрос")
        self.msg(sender=OWNER)
        self.finish()
        self.assertEqual(len(self.api.auto()),1)
        self.assertFalse(self.bot.memory)

    def test_stop_during_generation(self):
        self.msg()
        self.msg("/ai вопрос")
        self.cmd("/stop")
        self.finish()
        self.assertEqual(len(self.api.auto()),1)

    def test_new_question_while_reply_in_progress(self):
        self.msg()
        self.msg("/ai первое")
        self.msg("второе")
        self.msg("третье")
        self.finish()
        self.finish()
        self.finish()
        self.assertEqual(self.ai.reply.call_count,3)
        self.assertIn("второе",self.api.auto()[-2]["text"])
        self.assertIn("третье",self.api.auto()[-1]["text"])
        self.assertEqual([q for q,a in self.ai.reply.call_args.args[1]],["первое","второе"])

    def test_poll_delivers_ai_after_empty_update(self):
        self.msg()
        self.msg("/ai пример")
        next(iter(self.bot.tasks.values()))["future"].result(timeout=2)
        self.api.q=[[]]
        self.assertEqual(poll(self.bot,lambda: len(self.api.auto())>=2),0)
        self.assertIn("Ответ на пример",self.api.auto()[-1]["text"])

    def test_direct_ai(self):
        self.cb("route:direct:ok")
        self.cmd("привет",PEER)
        self.cmd("/ai привет",PEER)
        self.finish()
        self.assertIn("Ответ на привет",self.api.last()["text"])
        self.assertNotIn("business_connection_id",self.api.last())
        self.assertEqual(self.api.last()["chat_id"],PEER)


class Adapter(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"YANDEX_API_KEY":"test-only","YANDEX_FOLDER_ID":"folder"},clear=True):
            self.ai=Yandex()
        patcher=patch("ai_client.request.build_opener")
        self.send=patcher.start().return_value.open
        self.addCleanup(patcher.stop)

    def test_request_body_and_response(self):
        answer = {"choices":[{"message":{"content":"Привет!"},"finish_reason":"stop"}]}
        self.send.return_value=BytesIO(json.dumps(answer).encode())
        self.assertEqual(self.ai.reply("Ты тут?",[("Да","Ок")],"friendly","short"),"Привет!")
        req=self.send.call_args.args[0]
        self.assertEqual(req.full_url,"https://ai.api.cloud.yandex.net/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"),"Api-Key test-only")
        self.assertEqual(req.get_header("Openai-project"),"folder")
        data=json.loads(req.data)
        self.assertEqual(data["model"],"gpt://folder/yandexgpt-5.1")
        self.assertEqual([x["role"] for x in data["messages"]],["system","user","assistant","user"])
        self.assertNotIn("test-only",str(data))

    def test_errors_are_redacted(self):
        for ex in [HTTPError("hidden",403,"test-only",{},None),TimeoutError("test-only")]:
            self.send.side_effect=ex
            with self.assertRaises(AIError) as err:
                self.ai.reply("секрет",[], "formal","normal")
            self.assertNotIn("test-only",str(err.exception))
            self.assertNotIn("секрет",str(err.exception))

    def test_invalid_or_partial_answer_is_not_forwarded(self):
        for body in (b"{}",b"broken",b'{"choices":[{"message":{"content":"..."}, "finish_reason":"length"}]}'):
            self.send.return_value=BytesIO(body)
            with self.assertRaises(AIError):
                self.ai.reply("пример",[], "formal","long")
