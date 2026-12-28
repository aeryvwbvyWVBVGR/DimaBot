"""Public regression scenarios. All identities and conversations are synthetic."""
from concurrent.futures import Future
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch, MagicMock

from ai_client import AIError, Ollama
from assistant_bot import is_urgent
from local_ai import compose, MODEL, normalize, SAMPLES
from telegram_api import ApiError
from test_bot import Scenario, OWNER, PEER, conn


class Free(Scenario):
    def alerts(self):
        return [v for k,v in self.api.calls if k=="sendMessage"
                and v["chat_id"]==OWNER and v["text"].startswith("🚨 Срочное сообщение")]

    def test_screenshot(self):
        self.cb("mode:script")
        self.cb("interval:300")
        self.go()
        start = self.api.t
        steps = [(0,"а"),(3,"срочно"),(10,"есть номер?"),(60,"привет"),
                 (240,"а"),(300,"п"),(302,"как дела?"),(305,"срочно"),(605,"привет")]
        for n,(delay,text) in enumerate(steps,1):
            self.api.t = start+delay
            self.msg(text,mid=n)
            self.assertEqual(len(self.api.auto()),n)
        replies = [m["text"] for m in self.api.auto()]
        for i in [0,8]:
            self.assertIn("напиши «срочно»",replies[i])
        self.assertIn("AI Assistant", replies[5])  # Still talking after 5 min, no repeated greeting.
        for i in [1,7]:
            self.assertIn("Отправил Диме уведомление",replies[i])
        self.assertIn("Telegram",replies[2])
        self.assertIn("AI Assistant",replies[6])
        self.assertEqual(len(self.alerts()),2)
        self.restart()
        self.assertFalse(self.bot.process(self.last))
        self.assertEqual(len(self.alerts()),2)

    def test_all_modes_urgent(self):
        self.go()
        self.bot.ai = MagicMock(ready=True)
        for k,mode in enumerate(("fixed","script","local","ai")):
            self.cb("mode:"+mode)
            self.msg("Привет",mid=k*10+1)
            self.msg("СРОЧНО!!!",mid=k*10+2)
            self.msg("Есть вопрос",mid=k*10+3)
            self.msg("Очень срочно, перезвони",mid=k*10+4)
            self.assertIn("уведомление",self.api.auto()[-1]["text"])
            self.assertEqual(len(self.alerts()),2*k+2)
        self.bot.ai.reply.assert_not_called()

    def test_negative_and_forwarded_urgent(self):
        self.go()
        for text in ["не срочно", "это не очень срочно", "несрочное", "НЕ СРОЧНО!", "досрочно"]:
            self.msg(text)
        self.msg("срочно",forward_origin={"type":"user"})
        self.msg("срочно",edit=True)
        self.msg("срочно",has_protected_content=True)
        self.assertFalse(self.alerts())
        self.assertTrue(is_urgent("Сначала не срочно, а теперь срочно!"))
        self.assertTrue(is_urgent("Срочнооо❗️"))

    def test_urgent_respects_audience_and_off(self):
        self.msg("срочно")
        self.go()
        self.cb(f"mute:{PEER}")
        self.msg("срочно")
        self.msg("/quiet",cid=PEER+1)
        self.msg("срочно",cid=PEER+1)
        self.update(business_connection=conn(reply=False))
        self.msg("срочно",cid=PEER+2)
        self.assertFalse(self.alerts())

    def test_failed_alert_is_honest(self):
        self.go()
        original=self.api.call
        def fail(method,**kw):
            if method=="sendMessage" and kw["chat_id"]==OWNER:
                raise ApiError(403)
            return original(method,**kw)
        self.api.call=fail
        self.msg("срочно")
        self.assertIn("Не смог",self.api.auto()[-1]["text"])
        self.assertFalse(self.s["alerts"])

    def test_free_has_no_cloud_cost_or_day_quota(self):
        self.go()
        self.bot.ai=MagicMock(ready=True)
        self.bot.ollama=MagicMock(ready=True)
        self.s["used"]=self.s["daily"]
        with patch("urllib.request.build_opener",side_effect=AssertionError):
            for i in range(120):
                self.msg(f"{i}+7",mid=i+1)
                self.assertIn(f"= {i+7}",self.api.auto()[-1]["text"])
        self.assertEqual(len(self.api.auto()),120)
        self.bot.ai.reply.assert_not_called()
        self.bot.ollama.reply.assert_not_called()
        self.assertEqual(self.s["used"],self.s["daily"])

    def test_consent_to_cloud_does_not_transfer(self):
        self.go()
        self.msg("меня зовут Виталий")
        self.bot.ai=MagicMock(ready=True)
        self.cb("mode:ai")
        self.msg("Как меня зовут?")
        self.msg("и ещё вопрос")
        self.assertIn("/ai",self.api.auto()[1]["text"])
        self.assertNotIn("Виталий",self.api.auto()[-1]["text"])
        self.bot.ai.reply.assert_not_called()
        self.assertFalse(self.bot.memory)

    def test_context_isolated_and_revocable(self):
        self.cb("route:both")
        self.go()
        self.msg("Меня зовут Никита")
        self.cmd("Как меня зовут?",PEER)
        self.assertNotIn("Никита",self.api.last()["text"])
        self.msg("Как меня зовут?")
        self.assertIn("Никита",self.api.auto()[-1]["text"])
        self.msg("/noai")
        self.msg("Что делаешь?")
        self.assertIn(self.s["text"],self.api.auto()[-1]["text"])
        self.msg("/ai Привет")
        self.assertIn("AI Assistant",self.api.auto()[-1]["text"])
        self.assertNotIn("Никита",str(self.bot.memory))
        self.assertNotIn("Никита",str(self.s))

    def test_first_message_opt_out(self):
        self.go()
        self.msg("/noai")
        self.msg("привет")
        self.assertIn(self.s["text"],self.api.auto()[-1]["text"])
        self.assertFalse(self.bot.memory)

    def test_demo_works_offline_without_mutating_owner_settings(self):
        self.cmd("/test")
        self.cmd("Давай созвонимся")
        self.cmd("Завтра в 15:10")
        self.assertIn("звонка",self.api.last()["text"])
        self.assertIn("15:10",self.api.last()["text"])
        self.cmd("срочно")
        self.assertIn("не отправляется",self.api.last()["text"])
        self.assertFalse(self.s["alerts"])
        self.assertFalse(self.s["away"])
        self.assertFalse(self.s["chats"])
        self.assertNotIn("15:10",str(self.s))
        self.cmd("/start")
        self.assertFalse(self.bot.sandbox)

    def test_migrate_cloud_to_no_charge(self):
        self.go()
        self.msg("привет")
        self.s["chats"][str(PEER)]["ai_ok"]=self.api.t
        self.s.update(mode="ai")
        del self.s["version"]
        self.v.save()
        self.restart()
        self.assertEqual(self.s["mode"],"local")
        self.assertFalse(self.s["chats"][str(PEER)]["ai_ok"])
        self.msg("Привет")
        self.assertIn("AI Assistant",self.api.auto()[-1]["text"])

    def test_no_pauses_keeps_recipients(self):
        self.go()
        self.cmd(f"/start bizChat{PEER+1}")
        self.cb(f"mute:{PEER+1}")
        self.msg(sender=OWNER)
        self.s.update(timer=3600,until=self.api.t+3600,schedule="00:00-01:00")
        self.cb("continuous")
        self.assertTrue(self.s["manual"])
        self.cb("continuous_ok")
        self.msg()
        self.msg(cid=PEER+1)
        self.assertEqual(len(self.api.auto()),1)
        self.assertFalse(self.s["schedule"] or self.s["until"] or self.s["manual"])

    def test_route_status_and_free_command(self):
        self.update(business_connection=conn(enabled=False))
        self.cb("route:both")
        self.cb("all")
        self.cmd("/free")
        self.assertIn("только в чате с ботом",self.api.last()["text"])
        self.cmd("/status")
        self.assertIn("только в чате с ботом",self.api.last()["text"])
        self.cmd("срочно",PEER)
        self.cmd("как дела?",PEER)
        self.cmd("Срочно!",PEER)
        self.assertEqual(len(self.alerts()),2)
        self.assertEqual(self.s["delivered"],3)

    def test_model_failure_still_replies(self):
        self.go()
        with patch("assistant_bot.compose",side_effect=RuntimeError()):
            self.msg()
        self.assertIn(self.s["text"],self.api.auto()[-1]["text"])

    def test_topics_and_slots(self):
        self.assertIn("встречи",compose("Завтра в 16:00",[("Хочу назначить встречу","")]))
        self.assertIn("= 56",compose("сколько будет 7 × 8?",[]))
        self.assertIn("ноль",compose("3/0",[]))
        self.assertEqual(MODEL.classify(normalize("Как делла?")),"how")
        for topic,samples in SAMPLES.items():
            for question in samples.split("|"):
                answer=compose(question,[])
                self.assertTrue(answer.strip(),topic)
                self.assertLess(len(answer),500)


class Delivery(Scenario):
    def setUp(self):
        super().setUp()
        self.go()
        self.original=self.api.call
        self.answers=[]

    def reject(self,*errors):
        errors=list(errors)
        def send(method,**kw):
            if method=="sendMessage" and "business_connection_id" in kw:
                self.answers.append(kw["text"])
                if errors:
                    raise errors.pop(0)
            return self.original(method,**kw)
        self.api.call=send

    def cloud(self):
        self.bot.ai=MagicMock(ready=True)
        self.bot.ai.reply.side_effect=lambda t,*rest:"Ответ на "+t
        self.cb("mode:ai")
        self.msg()
        self.msg("/ai")

    def finish(self):
        for job in list(self.bot.tasks.values()):
            job["future"].exception(timeout=2)
        self.bot.drain()

    def test_local_fifo_and_context(self):
        self.reject(ApiError(429,4))
        self.msg("Меня зовут Алиса")
        self.msg("Как меня зовут?")
        self.assertEqual(len(self.answers),1)
        self.api.t+=3
        self.finish()
        self.assertFalse(self.api.auto())
        self.api.t+=1
        self.finish()
        self.assertEqual(len(self.api.auto()),2)
        self.assertEqual(self.answers[0],self.answers[1])
        self.assertIn("Алиса",self.answers[2])

    def test_cloud_fifo_and_context(self):
        self.cloud()
        self.reject(ApiError(429,7))
        self.msg("первое")
        self.msg("второе")
        self.finish()
        self.api.t+=6
        self.finish()
        self.assertEqual(len(self.answers),1)
        self.assertEqual(self.bot.ai.reply.call_count,1)
        self.api.t+=1
        self.finish()
        self.finish()
        self.assertEqual(len(self.answers),3)
        self.assertEqual(self.answers[0],self.answers[1])
        self.assertIn("второе",self.answers[2])
        self.assertEqual(self.bot.ai.reply.call_args.args[1],[("первое","Ответ на первое")])

    def test_ambiguous_send_not_replayed(self):
        self.cloud()
        self.reject(ApiError())
        self.msg("первое")
        self.msg("второе")
        self.finish()
        self.finish()
        self.assertEqual(len(self.answers),2)
        self.assertEqual(self.bot.ai.reply.call_args.args[1],[])
        self.assertIn("второе",self.answers[-1])

    def test_opt_out_cancels_waiting_retry(self):
        self.reject(ApiError(429,7))
        self.msg("первое")
        self.msg("второе")
        self.msg("/noai")
        self.api.t+=10
        self.finish()
        self.assertEqual(len(self.answers),2)
        self.assertFalse(self.bot.deferred)
        self.assertFalse(self.bot.tasks)

    def test_retries_bounded(self):
        self.reject(*[ApiError(429,1) for _ in range(5)])
        self.msg()
        for _ in range(5):
            self.api.t+=1
            self.finish()
        self.assertEqual(len(self.answers),3)
        self.assertFalse(self.bot.deferred)

    def test_retry_respects_freshness(self):
        self.reject(ApiError(429,7))
        self.msg()
        self.api.t+=181
        self.finish()
        self.assertEqual(len(self.answers),1)

    def test_no_silent_timeout(self):
        self.cloud()
        future=Future()
        with patch.object(self.bot.pool,"submit",return_value=future):
            self.msg("Есть номер?")
            self.msg("Как дела?")
            self.api.t+=17
            self.bot.drain()
        self.assertTrue(future.cancelled())
        self.assertIn("Telegram",self.api.auto()[-2]["text"])
        self.assertIn("AI Assistant",self.api.auto()[-1]["text"])
        self.assertFalse(self.bot.tasks)

    def test_urgent_before_pending_generation(self):
        self.cloud()
        self.msg("ранее")
        self.msg("срочно")
        self.assertIn("уведомление",self.api.auto()[-1]["text"])
        self.finish()
        self.assertIn("ранее",self.api.auto()[-1]["text"])

    def test_optional_ollama_transport(self):
        with patch.dict(os.environ,{"DIMA_OLLAMA_MODEL":"small:1b"}):
            provider=Ollama()
        with patch("ai_client.request.build_opener") as build:
            build.return_value.open.return_value=BytesIO(json.dumps(
                {"message":{"content":"Привет"},"done":True}).encode())
            self.assertEqual(provider.reply("Здравствуйте",[],"formal","short"),"Привет")
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,"http://127.0.0.1:11434/api/chat")
            self.assertNotIn("Authorization",req.headers)
            build.return_value.open.side_effect=TimeoutError()
            with self.assertRaises(AIError):
                provider.reply("Здравствуйте",[],"formal","short")
