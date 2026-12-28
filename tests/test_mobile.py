"""Simulate the private picker and outgoing messages from a connected profile."""
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from animations import FRAMES, LABELS, STEP
from menu import width
from picker import CANCEL
from telegram_api import ApiError
from test_bot import Scenario, OWNER, BOT, PEER, conn, private
from wording import AUTO_LABEL, AI_LABEL


class Mobile(Scenario):
    def buttons(self):
        return [b for row in self.api.last()["reply_markup"]["inline_keyboard"] for b in row]

    def tap(self, label):
        matches = [b["callback_data"] for b in self.buttons() if label in b["text"]]
        self.assertEqual(len(matches), 1, (label, matches))
        self.cb(matches[0])

    def pick(self):
        self.cmd("/start")
        self.tap("Кому отвечать")
        self.tap("Выбрать людей")
        payload = self.api.last()
        self.assertEqual(payload["chat_id"], OWNER)
        key = payload["reply_markup"]["keyboard"][0][0]["request_users"]
        self.assertEqual(key["max_quantity"], 10)
        self.assertTrue(key["request_name"])
        self.assertFalse(key["user_is_bot"])
        self.assertTrue(0 < key["request_id"] < 2**31)
        return key["request_id"]

    def share(self, rid, *uids, sender=OWNER, **kwargs):
        users = [dict(user_id=uid, first_name="<Аня>", username="anya") for uid in uids]
        self.cmd("", sender, users_shared=dict(users=users, request_id=rid), **kwargs)

    def test_mobile_picker_to_first_reply(self):
        self.go()
        self.share(self.pick(), PEER, PEER+1, PEER)
        self.assertTrue(self.api.calls[-2][1]["reply_markup"]["remove_keyboard"])
        self.assertIn("&lt;Аня&gt;", self.api.last()["text"])
        self.assertNotIn(str(PEER), str(self.buttons()))
        self.assertFalse(self.s["chats"])
        self.assertEqual(self.s["scope"], "all")
        self.tap("Добавить в выбранные")
        self.assertEqual(self.s["scope"], "selected")
        self.assertEqual(self.bot.audience_count(), 2)
        self.assertFalse(self.api.auto())
        self.msg(cid=PEER+3)
        self.msg()
        self.assertEqual([x["chat_id"] for x in self.api.auto()], [PEER])

    def test_both_channels_and_restart(self):
        self.cb("route:both")
        rid = self.pick()
        self.restart()
        self.share(rid, PEER)
        self.tap("Добавить в оба")
        self.assertEqual(set(self.s["chats"]), {str(PEER), "d"+str(PEER)})
        self.cb("away")
        self.msg()
        self.cmd("Привет", PEER)
        self.assertEqual(self.s["delivered"], 2)

    def test_picker_does_not_change_exclusions(self):
        self.cb("route:direct")
        for i in range(3):
            p = self.bot.chat("d"+str(PEER+i))
            p.update(mute=i==0, optout=i==1, allow=i==2)
        self.share(self.pick(), PEER, PEER+1, PEER+3, OWNER, BOT, -1, 0, 2**52)
        self.tap("Добавить в выбранные")
        self.assertEqual(len(self.s["chats"]), 4)
        self.assertEqual(self.bot.audience_count(), 2)
        self.assertTrue(self.s["chats"]["d"+str(PEER)]["mute"])
        self.assertTrue(self.s["chats"]["d"+str(PEER+1)]["optout"])

    def test_only_owner_and_current_request(self):
        rid = self.pick()
        self.share(rid, PEER, sender=PEER)
        self.share(rid, PEER, forward_origin={"type":"user"})
        self.share(-1, PEER)
        self.assertEqual(self.s["form"]["step"], "pick")
        self.share(rid, PEER)
        confirm = self.buttons()[0]["callback_data"]
        self.cb(confirm, uid=PEER)
        self.cb("applypick:badnonce:profile")
        self.cb(confirm.replace("profile", "both"))
        self.assertFalse(self.s["chats"])
        self.tap("Отмена")
        self.cb(confirm)
        self.assertFalse(self.s["chats"])
        self.cb("type")
        self.share(rid, PEER)
        self.cb(confirm)
        self.assertEqual(self.s["form"]["step"], "type")

    def test_expired_cancel_navigation(self):
        for command in [CANCEL, "/menu", "/cancel"]:
            self.pick()
            self.cmd(command)
            self.assertFalse(self.s["form"])
            self.assertFalse(self.s["picker_open"])
        rid = self.pick()
        self.api.t += 601
        self.share(rid, PEER)
        self.assertFalse(self.s["chats"] or self.s["picker_open"])
        self.share(self.pick(), PEER)
        apply = self.buttons()[0]["callback_data"]
        self.api.t += 601
        self.cb(apply)
        self.assertFalse(self.s["chats"])

    def test_picker_full_no_partial_change(self):
        for i in range(999):
            self.bot.chat(str(1000+i))
        self.share(self.pick(), PEER, PEER+1)
        self.tap("Добавить в выбранные")
        self.assertEqual(len(self.s["chats"]), 999)
        self.assertIn("1000", self.api.last()["text"])

    def test_old_client_manual_fallback(self):
        real_call = self.api.call

        def reject(method, **params):
            if "keyboard" in params.get("reply_markup", {}):
                raise ApiError(400)
            return real_call(method, **params)

        with patch.object(self.api, "call", side_effect=reject):
            self.cb("pick")
        self.assertEqual(self.s["form"]["step"], "add")
        self.cmd(str(PEER))
        self.tap("Выбрать")
        self.assertEqual(self.bot.audience_count(), 1)

    def test_home_and_all_sections(self):
        self.cmd("/start")
        self.assertIn("4.4.1", self.api.last()["text"])
        self.assertEqual([b["callback_data"] for b in self.buttons()],
                         ["away", "modes", "audience", "animations", "settings"])
        self.assertEqual(len(self.api.last()["reply_markup"]["inline_keyboard"]), 3)
        self.bot.chat(str(PEER), "💚"*40)
        pages = ("home animations animations:2 presence iphone alerts calls calltest audience routes modes ai demo settings template limits manuals "
                 "schedule status chats:0 history:0 privacy cloud budgets hours type add preview sizes tones "
                 "purge link continuous").split()
        destinations = set()
        for page in pages + [f"cat:{n}" for n in range(6)] + [f"p:{PEER}"]:
            with self.subTest(page=page):
                self.cb(page)
                buttons = self.buttons()
                destinations.update(b["callback_data"] for b in buttons)
                for key in ("callback_data", "text"):
                    self.assertEqual(len({b[key] for b in buttons}), len(buttons))
                for row in self.api.last()["reply_markup"]["inline_keyboard"]:
                    self.assertTrue(1 <= len(row) <= 2)
                    for b in row:
                        self.assertLessEqual(width(b["text"]), 16 if len(row) == 2 else 31)
                        self.assertTrue(1 <= len(b["callback_data"].encode()) <= 64)
        self.assertTrue({"demo","template","type","pick","routes","refresh","modes","ai",
                         "settings","privacy","chats:0","history:0","animations"} <= destinations)

    def test_signatures_and_literal_text(self):
        self.cb("type")
        self.cmd("Проверка <b>текста</b> 🩷")
        self.assertIn(AUTO_LABEL, self.api.last()["text"])
        self.tap("Сохранить")
        self.cb("preview")
        self.assertIn(AUTO_LABEL, self.api.last()["text"])
        self.go()
        for mode, label in [("fixed", "🤖 Auto-Responder"), ("local", "✨ AI Assistant")]:
            self.cb("mode:"+mode)
            self.msg()
            reply = self.api.auto()[-1]
            self.assertTrue(reply["text"].startswith(label+"\n\n"))
            self.assertEqual(reply["entities"], [{"type":"bold", "offset":0,
                                                   "length":len(label.encode("utf-16-le"))//2}])
            self.assertNotIn("parse_mode", reply)
            if mode == "fixed":
                self.assertIn("<b>текста</b>", reply["text"])


class Effects(Scenario):
    def setUp(self):
        super().setUp()
        self.bot.fx.interval = 0

    def finish(self):
        self.bot.fx.pool.shutdown(wait=True)

    def test_pattern_and_every_frame(self):
        self.assertEqual(set(FRAMES), set(LABELS))
        self.assertEqual(len(FRAMES), 14)
        for name, frames in FRAMES.items():
            self.assertGreaterEqual(len(frames), 44)
            if name != "gogo":
                self.assertLessEqual(STEP, 0.22)
                self.assertGreaterEqual((len(frames)-1)*STEP, 12.8)
                self.assertLessEqual((len(frames)-1)*STEP, 16)
                self.assertEqual(frames[-1], LABELS[name].split()[0])
                self.assertGreaterEqual(len(set(frames[0].replace("\n", "").replace("\ufe0f", ""))), 3)
            self.assertGreaterEqual(len(set(frames)), 20)
            self.assertTrue(all(x!=y for x,y in zip(frames, frames[1:])), name)
            for j, frame in enumerate(frames):
                side = min(9, j+1, len(frames)-j) if name == "gogo" else min(9, len(frames)-j)
                self.assertEqual(len(frame.splitlines()), side)
                for line in frame.splitlines():
                    self.assertEqual(len(line.replace("\ufe0f","")), side)
        self.assertEqual(FRAMES["pulse"][-9].replace("❤️","#").replace("🤍",".").splitlines(),
                         [".........","..##.##..",".#######.",".#######.",".#######.",
                          "..#####..","...###...","....#....","........."])

    def test_business_real_time_edits(self):
        self.msg("/gogo", sender=OWNER)
        self.assertFalse(self.bot.process(self.last))
        self.finish()
        self.assertFalse(self.api.auto())
        edits = [v for k,v in self.api.calls if k=="editMessageText"]
        self.assertEqual([e["text"] for e in edits], list(FRAMES["gogo"]))
        for e in edits:
            self.assertEqual((e["chat_id"], e["business_connection_id"], e["message_id"]),
                             (PEER, "abc", self.last["business_message"]["message_id"]))
        self.assertFalse(self.s["away"] or self.s["chats"] or self.bot.fx.active)

    def test_invalid_commands_and_unauthorized_peers(self):
        self.msg("/gogo")
        self.msg("/gogo", sender=OWNER, edit=True)
        for kw in [dict(forward_origin={"type":"user"}), dict(date=self.api.t-65),
                   dict(via_bot={"id":BOT}), dict(sender_business_bot={"id":BOT}),
                   dict(is_from_offline=True), dict(has_protected_content=True),
                   dict(business_connection_id="else"), dict(chat={"type":"group","id":-5})]:
            self.msg("/gogo", sender=OWNER, **kw)
        self.msg("/gogo лишний текст", sender=OWNER)
        self.msg("❤️ magic", sender=OWNER, forward_origin={"type": "user"})
        self.msg("❤️ magic", sender=OWNER, edit=True)
        self.msg("❤️ magic")
        self.msg("/smooth")
        self.msg("/magic", sender=OWNER, mid=0)
        self.cb("fx:gogo", uid=PEER)
        self.update(business_connection=conn(reply=False))
        self.msg("/gogo", sender=OWNER)
        self.finish()
        self.assertFalse(self.api.auto())
        self.assertFalse(any(k.startswith("editMessage") for k, _ in self.api.calls))

    def test_preview_stays_in_owner_chat(self):
        self.cmd("/animations")
        rows = self.api.last()["reply_markup"]["inline_keyboard"]
        self.assertEqual({b["callback_data"] for row in rows for b in row},
                         {"fx:"+key for key in list(LABELS)[:7]} | {"fx:stopfx", "home", "animations:2"})
        self.cb("fx:bloom")
        self.finish()
        payloads = [x for t,x in self.api.calls if t=="editMessageText" or t=="sendMessage"][1:]
        self.assertEqual([x["text"] for x in payloads], list(FRAMES["bloom"]))
        self.assertTrue(all(x["chat_id"]==OWNER and "business_connection_id" not in x for x in payloads))
        self.assertFalse(any(x.get("message_id")==55 for x in payloads))

    def test_stop_replace_delete_disconnect_and_urgency(self):
        self.bot.fx.interval = 60
        self.go()
        self.msg("/gogo", sender=OWNER)
        key = ("abc", PEER)
        first = self.bot.fx.active[key][1]
        self.msg("Как дела?")
        self.assertIn(AI_LABEL, self.api.auto()[-1]["text"])
        self.msg("срочно")
        self.assertIn(AUTO_LABEL, self.api.auto()[-1]["text"])
        self.assertTrue(self.s["alerts"])
        self.msg("/stopfx")
        self.assertFalse(first.is_set())
        self.msg("/fire", sender=OWNER)
        self.assertTrue(first.is_set())
        self.msg("/wave", sender=OWNER, cid=PEER+1)
        self.msg("/stopfx", sender=OWNER)
        self.assertNotIn(key, self.bot.fx.active)
        mid = self.bot.fx.active[("abc", PEER+1)][0]
        self.update(deleted_business_messages=dict(business_connection_id="abc",
                    chat=private(PEER+1), message_ids=[mid]))
        self.assertFalse(self.bot.fx.active)
        self.msg("/party", sender=OWNER)
        self.update(business_connection=conn(enabled=False))
        self.assertFalse(self.bot.fx.active)
        self.finish()

    def test_edit_throttle_then_deleted(self):
        real = self.api.call
        edits = []

        def limited(method, **params):
            if method == "editMessageText":
                edits.append(params["text"])
                if len(edits)==2:
                    raise ApiError(429, 1)
                if len(edits)==4:
                    raise ApiError(400, unchanged=True)
                if len(edits)==5:
                    raise ApiError(403)
            return real(method, **params)

        with patch.object(self.api, "call", side_effect=limited), redirect_stdout(StringIO()):
            self.msg("/star", sender=OWNER)
            self.finish()
        self.assertEqual(edits, [FRAMES["star"][n] for n in (0,1,1,2,3)])
        self.assertFalse(self.api.auto())
        self.assertFalse(self.bot.fx.active)
