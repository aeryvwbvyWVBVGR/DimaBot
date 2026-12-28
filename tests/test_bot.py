"""Offline flow tests with fake incoming Bot API updates. No credentials or requests."""
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, nullcontext
from io import StringIO
from pathlib import Path
from unittest.mock import patch, MagicMock

from cryptography.fernet import Fernet, InvalidToken
from assistant_bot import Bot
from telegram_api import ApiError, Telegram, MAX_FILE
from vault import Vault, DAY
from main import poll, validate

OWNER, BOT, PEER = 9876543210, 90000001, 1234567000


def user(uid):
    return {"id":uid, "is_bot":False, "first_name":"Тестовый пользователь"}


def private(uid):
    return {"type":"private", **user(uid)}


def conn(uid=OWNER, enabled=True, reply=True, name="abc"):
    return {"id":name, "user":user(uid), "user_chat_id":uid,
            "is_enabled":enabled, "rights":{"can_reply":reply}}


class Fake:
    def __init__(self):
        self.calls = []
        self.downloads, self.uploads = [], []
        self.connection = conn()
        self.fail = None
        self.t = 1900000000
        self.file = b"private file sample"
        self.q = []

    def call(self, method, **kw):
        self.calls.append((method,kw))
        if self.fail == method:
            raise ApiError(400)
        if method=="getBusinessConnection":
            return self.connection
        if method=="getUpdates":
            return self.q.pop(0)
        if method=="sendMessage":
            return dict(text=kw["text"], message_id=90000+len(self.calls), date=self.t)
        if method=="getMe":
            return dict(id=BOT,can_connect_to_business=True)
        if method=="getWebhookInfo":
            return {"url":""}
        return True

    def edit_stream(self, **target):
        return nullcontext(lambda text: self.call("editMessageText", text=text, **target))

    def download(self,file_id):
        self.downloads.append(file_id)
        return self.file

    def send_media(self,uid,kind,data):
        self.uploads.append((uid,kind,data))

    def auto(self):
        return [v for k,v in self.calls if k=="sendMessage" and "business_connection_id" in v]

    def last(self):
        return [v for k,v in self.calls if k in ("sendMessage","editMessageText")][-1]


class Scenario(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.key = Fernet.generate_key()
        self.api = Fake()
        self.i = 0
        self.restart()
        self.update(business_connection=conn())

    def restart(self):
        self.v = Vault(self.dir.name,self.key,OWNER,BOT)
        self.s = self.v.s
        self.bot = Bot(self.api,self.v,lambda:self.api.t)
        self.addCleanup(self.bot.pool.shutdown)
        self.addCleanup(self.bot.fx.close)

    def update(self,**kw):
        self.i += 1
        self.last = dict(update_id=self.i, **kw)
        return self.bot.process(self.last)

    def cmd(self, text, uid=OWNER, **kwargs):
        m = {"chat":private(uid),"from":user(uid),"text":text,"date":self.api.t,"message_id":1}
        self.update(message={**m,**kwargs})

    def cb(self, data, uid=OWNER):
        m = {"chat":private(OWNER),"message_id":55}
        self.update(callback_query={"from":user(uid),"message":m,"id":"001","data":data})

    def msg(self, text="Привет", cid=PEER, mid=1, sender=None, edit=False, **extra):
        m = {"from":user(sender or cid),"business_connection_id":"abc","chat":private(cid),
             "date":self.api.t,"message_id":mid,**extra}
        if text is not None:
            m["text"] = text
        self.update(**{("edited_business_message" if edit else "business_message"):m})

    def go(self):
        self.cb("all")
        self.cb("away")

    def agree(self):
        self.cb("mode:fixed")
        self.go()
        self.cb("logging")
        self.msg("до согласия",mid=1)
        self.assertIn("/agree",self.api.auto()[-1]["text"])
        self.assertEqual(self.s["events"],[])
        self.msg("/agree",mid=2)
        self.api.t += 1

    def delete(self,*ids):
        self.update(deleted_business_messages=dict(business_connection_id="abc",chat=private(PEER),
                                                   message_ids=list(ids)))


class Flows(Scenario):
    def test_owner_only(self):
        self.cmd("/start",uid=PEER)
        self.assertNotIn("reply_markup",self.api.last())
        self.cb("all",PEER)
        self.cb("away",PEER)
        self.assertFalse(self.s["away"])
        self.assertEqual(self.s["scope"],"selected")
        self.cmd("/start",chat={"id":-5,"type":"group"})
        self.assertEqual(len(self.api.calls),1)

    def test_connection_permissions(self):
        self.update(business_connection=conn(uid=PEER,name="other"))
        self.assertEqual(self.s["conn"],"abc")
        self.go()
        self.msg(business_connection_id="other")
        self.update(business_connection=conn(reply=False))
        self.cb("away")
        self.msg()
        self.assertFalse(self.api.auto())
        self.assertFalse(self.s["away"])

    def test_unknown_connection_owner_checked(self):
        self.update(business_connection=conn(enabled=False))
        self.api.connection=conn(uid=PEER,name="other")
        self.msg(business_connection_id="other")
        self.assertFalse(self.s["conn"])
        self.assertFalse(self.s["chats"])

    def test_selected(self):
        self.msg()
        self.cb("away")
        self.assertFalse(self.s["away"])
        self.cmd(f"/start bizChat{PEER}")
        self.cb(f"allow:{PEER}")
        self.cb("away")
        self.msg(cid=PEER+1)
        self.assertEqual(self.api.auto(),[])
        self.msg()
        self.assertEqual(self.api.auto()[0]["chat_id"],PEER)
        self.assertEqual(self.api.auto()[0]["business_connection_id"],"abc")
        self.cb("back")
        self.api.t += 4000
        self.msg()
        self.assertEqual(len(self.api.auto()),1)

    def test_all_exceptions(self):
        self.go()
        self.cmd(f"/start bizChat{PEER}")
        self.cb(f"mute:{PEER}")
        self.msg()
        self.msg(cid=PEER+1)
        self.assertEqual([x["chat_id"] for x in self.api.auto()],[PEER+1])

    def test_menu_template(self):
        self.cb("mode:fixed")
        self.cmd("/start")
        self.cb("template")
        self.cb("type")
        self.cmd("Отвечу вечером 🌇")
        self.assertNotEqual(self.s["text"],"Отвечу вечером 🌇")
        self.cb(self.api.last()["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
        self.restart()
        self.go()
        self.msg()
        self.assertIn("Отвечу вечером",self.api.auto()[0]["text"])
        self.cb("preset:1")
        self.cb("type")
        self.cb("template")
        self.assertEqual(self.s["text"],"Отвечу вечером 🌇")
        self.cmd("/stop")
        self.assertFalse(self.s["away"])

    def test_no_spam_or_loop(self):
        self.cb("mode:fixed")
        self.go()
        self.msg(sender_business_bot={"id":BOT})
        self.msg(is_from_offline=True)
        self.msg(**{"from":dict(user(PEER),is_bot=True)})
        self.msg(date=self.api.t-400)
        self.msg(edit=True)
        self.msg(chat={"id":PEER,"type":"supergroup"})
        self.assertFalse(self.api.auto())
        self.msg()
        self.msg()
        self.msg()
        self.assertEqual(len(self.api.auto()),1)
        self.api.t += 3601
        self.msg()
        self.assertEqual(len(self.api.auto()),2)

    def test_manual_pause(self):
        self.cb("activity:0")  # Isolate per-chat rules from the global activity pause.
        self.go()
        self.msg(sender=OWNER)
        self.msg()
        self.assertFalse(self.api.auto())
        self.cb("resume:"+str(PEER))
        self.msg()
        self.assertEqual(len(self.api.auto()),1)

    def test_dialogue(self):
        self.cb("mode:script")
        self.go()
        self.msg()
        self.api.t += 15
        self.msg("Перезвони")
        self.assertIn("созвониться", self.api.auto()[-1]["text"])
        self.msg("Когда?")
        self.assertEqual(len(self.api.auto()),3)
        self.msg("не срочно")
        self.assertEqual(len(self.api.auto()),4)
        self.assertFalse(self.s["alerts"])
        self.msg("СРОЧНО!",mid=8)
        self.msg("Срочно!",mid=9)
        self.assertEqual(len(self.api.auto()),6)
        self.assertIn("уведомление", self.api.auto()[-1]["text"])
        self.assertEqual(len(self.s["alerts"]),2)

    def test_no_history_without_consent(self):
        self.cb("logging")
        self.msg("/agree")
        self.msg(None,photo=[{"file_id":"unseen"}])
        self.assertFalse(self.api.downloads)
        self.assertFalse(self.s["events"])

    def test_files_edits_deletes(self):
        self.agree()
        self.msg("Старое",mid=3)
        self.msg("Новое",mid=3,edit=True)
        self.assertEqual(self.s["events"][0]["changes"][0][1],"Старое")
        self.cb(f"old:{PEER}:3")
        self.assertIn("Старое",self.api.last()["text"])
        for n,k in enumerate(("photo","voice","video_note"),4):
            part = {"file_id":k,"file_unique_id":"xx","file_size":len(self.api.file)}
            self.msg(None,mid=n,**{k:[part] if k=="photo" else part})
            self.cb(f"file:{PEER}:{n}")
            self.assertEqual(self.api.uploads[-1],(OWNER,k,self.api.file))
        self.assertEqual(len(list(self.v.media.iterdir())),3)
        self.delete(3,4,5,6)
        self.assertFalse(list(self.v.media.iterdir()))
        self.assertNotIn("Старое",str(self.s))
        self.assertNotIn("Новое",str(self.s))
        self.assertTrue(all(e["deleted"] for e in self.s["events"]))
        self.cb(f"view:{PEER}:3:0")
        self.assertIn("удалено",self.api.last()["text"])

    def test_protected(self):
        self.agree()
        for attr in ("has_protected_content","is_ephemeral","is_view_once","ttl_seconds","has_media_spoiler"):
            self.msg(None,mid=20,voice={"file_id":"x"},**{attr:True})
        self.msg(None,mid=30,photo=[{"file_id":"y","ttl_seconds":2}])
        self.msg("test",mid=31,chat=dict(private(PEER),message_auto_delete_time=60))
        self.assertFalse(self.api.downloads)
        self.assertFalse(self.s["events"])

    def test_media_over_limit(self):
        self.agree()
        self.msg(None,mid=42,voice={"file_id":"x","file_size":MAX_FILE+1})
        self.assertFalse(self.api.downloads)
        self.assertFalse(self.s["events"][-1].get("blob"))

    def test_encrypted_state(self):
        self.agree()
        self.msg("конфиденциально",mid=45)
        self.msg(None,mid=46,voice={"file_id":"x"})
        for path in Path(self.dir.name).rglob("*.enc"):
            body = path.read_bytes()
            for item in (b"private file sample","конфиденциально".encode(),str(PEER).encode()):
                self.assertNotIn(item,body)
        self.restart()
        self.assertEqual(self.s["events"][0]["text"],"конфиденциально")
        with self.assertRaises(InvalidToken):
            Vault(self.dir.name,Fernet.generate_key(),OWNER,BOT)
        with self.assertRaises(ValueError):
            Vault(self.dir.name,self.key,OWNER+1,BOT)

    def test_expiry(self):
        self.agree()
        self.msg("secret",mid=3)
        self.api.t += 8*DAY
        self.cmd("/start")
        self.assertFalse(self.s["events"])
        self.api.t += 24*DAY
        self.cmd("/start")
        self.assertFalse(self.s["chats"])

    def test_forget(self):
        self.agree()
        self.msg("notice",mid=5)
        self.msg("/forget",mid=6)
        self.assertNotIn(str(PEER),self.s["chats"])
        self.assertFalse(self.s["events"])

    def test_disconnect(self):
        self.agree()
        self.msg("abc",mid=4)
        self.update(business_connection=conn(enabled=False))
        self.assertFalse(self.s["away"] or self.s["chats"] or self.s["events"] or self.s["conn"])

    def test_checkpoint_on_send_failure(self):
        self.go()
        self.api.fail="sendMessage"
        with self.assertRaises(ApiError):
            self.msg()
        self.restart()
        self.assertFalse(self.bot.process(self.last))
        self.assertEqual(len(self.api.auto()),1)

    def test_menu_history_paging(self):
        self.agree()
        for i in range(10,18):
            self.msg("текст"+str(i),mid=i)
        self.cb(f"h:{PEER}:1")
        self.assertIn("текст10",str(self.api.last()))
        self.cb("erase")
        self.assertFalse(self.s["history"] or self.s["events"])

    def test_loop_and_webhook(self):
        self.go()
        self.api.q = [[{"update_id":123,"business_message":{"chat":private(PEER),"from":user(PEER),
                      "date":self.api.t,"business_connection_id":"abc","message_id":123,"text":"Hi"}}]]
        self.assertEqual(poll(self.bot,lambda: bool(self.api.auto())),0)
        self.assertEqual(self.s["offset"],124)
        fake = MagicMock()
        fake.call.side_effect=[{"can_connect_to_business":True},{"url":"existing"}]
        with self.assertRaises(ValueError):
            validate(fake)

    def test_network_redaction_and_multipart(self):
        token="12345:"+"A"*30
        api=Telegram(token)
        api._opener=MagicMock()
        api._opener.open.side_effect=OSError(token)
        with self.assertRaises(ApiError) as err:
            api.call("getMe")
        self.assertNotIn(token,str(err.exception))
        with patch.object(api,"_send") as f:
            api.send_media(OWNER,"video_note",b"EXAMPLE")
            method,body,ctype,_=f.call_args.args
            self.assertEqual(method,"sendVideoNote")
            self.assertIn(b'name="video_note"',body)
            self.assertIn(b'EXAMPLE',body)
            self.assertIn("multipart/form-data",ctype)

    def test_scheduling_followup_and_stop(self):
        self.cb("mode:script")
        self.go()
        self.msg()
        self.api.t += 15
        self.msg("Когда?")
        self.api.t += 12
        self.msg("В 14:30")
        self.assertIn("подтвердит",self.api.auto()[-1]["text"])
        self.api.t += 15
        self.msg("Сегодня")
        self.assertEqual(len(self.api.auto()),4)

    def test_reply_rate(self):
        self.go()
        for i in range(20):
            self.msg(cid=PEER+i)
        self.assertEqual(len(self.api.auto()),20)
        self.api.t+=61
        self.msg(cid=PEER+19)
        self.assertEqual(len(self.api.auto()),21)

    def test_protected_edit_retracts(self):
        self.agree()
        self.msg("old",mid=12)
        self.msg("hidden",mid=12,edit=True,has_protected_content=True)
        self.assertEqual(self.s["events"],[])

    def test_choice_and_pause(self):
        self.cb("mode:script")
        self.cb("add")
        self.cmd(str(PEER))
        self.assertIn(str(PEER),self.api.last()["text"])
        self.cb("allow:"+str(PEER))
        self.cb("away")
        self.cb("pause")
        self.cb("toggle")
        self.msg("Срочно!")
        self.assertEqual(len(self.s["alerts"]),1)
        self.assertIn("уведомление", self.api.auto()[-1]["text"])
        self.cmd("/stop")
        self.assertFalse(self.s["away"])

    def test_callbacks_have_limit(self):
        self.agree()
        for k in ("home", "audience", "settings", "link", "history:0","chats:0","template",
                  "preview", "p:"+str(PEER), "type", "privacy","purge","confirm:"+str(PEER)):
            self.cb(k)
            payload=self.api.last()
            self.assertTrue(payload["text"])
            for row in payload["reply_markup"]["inline_keyboard"]:
                self.assertTrue(row)
                for btn in row:
                    self.assertLessEqual(len(btn["callback_data"].encode()),64)

    def test_same_id_other_dialog(self):
        self.agree()
        self.msg("one",mid=77)
        self.msg(cid=PEER+1)
        self.msg("/agree",cid=PEER+1,mid=2)
        self.msg("two",cid=PEER+1,mid=77)
        self.delete(77)
        self.assertTrue(self.s["events"][0]["deleted"])
        self.assertEqual(self.s["events"][1]["text"],"two")

    def test_peer_forget_private(self):
        self.agree()
        self.msg("text",mid=3)
        self.cmd("/forget",uid=PEER)
        self.assertFalse(self.s["events"])
        self.assertNotIn(str(PEER),self.s["chats"])

    def test_simulated_restart_and_urgent(self):
        self.cb("mode:script")
        self.go()
        self.msg()
        self.api.t+=15
        self.restart()
        self.msg()
        self.assertEqual(len(self.api.auto()),2)
        self.msg("срочно")
        self.assertEqual(len(self.api.auto()),3)

if __name__=="__main__":
    unittest.main()
