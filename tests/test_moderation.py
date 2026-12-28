"""Private moderation through authorized owner commands. No real Telegram traffic."""
from unittest.mock import patch

from telegram_api import ApiError
from test_bot import Scenario, OWNER, BOT, PEER, conn, private


class ModerationTests(Scenario):
    def setUp(self):
        super().setUp()
        self.api.connection["rights"]["can_delete_all_messages"] = True
        self.update(business_connection=self.api.connection)

    def removed(self):
        return [v for k, v in self.api.calls if k == "deleteBusinessMessages"]

    def enable(self):
        self.msg("/mute", sender=OWNER, mid=10)
        self.assertIn("включено", self.api.last()["text"])
        self.assertEqual(self.api.last()["chat_id"], OWNER)
        self.assertFalse(self.api.last().get("business_connection_id"))

    def test_only_new_incoming_in_selected_dialog(self):
        self.cb("activity:0")  # Isolate per-chat rules from the global activity pause.
        self.go()
        self.enable()
        self.msg("до команды", mid=9)
        self.msg("изменено", mid=11, edit=True)
        self.msg("мой текст", mid=12, sender=OWNER)
        self.msg("другой чат", mid=13, cid=PEER+1)
        self.msg("чужой профиль", mid=14, business_connection_id="else")
        self.msg("не тот отправитель", mid=15, sender=PEER+1)
        self.msg("сообщение группы", mid=16, chat={"id": -4, "type":"group"})
        self.msg(None, mid=17, message_auto_delete_timer_changed={"message_auto_delete_time":1})
        self.msg("старое", mid=18, date=self.api.t-181)
        self.msg("срочно", mid=19)
        self.assertFalse(self.bot.process(self.last))
        self.assertEqual(self.removed(), [dict(business_connection_id="abc", message_ids=[19])])
        self.assertEqual([x["chat_id"] for x in self.api.auto()], [PEER+1])
        self.assertFalse(self.s["alerts"])
        self.msg("/unmute", sender=OWNER, mid=20)
        self.msg("новое", mid=21)
        self.assertEqual(len(self.removed()), 1)
        self.assertNotIn("filter_since", self.s["chats"][str(PEER)])

    def test_no_history_download_or_ai_for_muted_peer(self):
        self.go()
        self.enable()
        self.s["history"] = True
        peer = self.s["chats"][str(PEER)]
        peer["consent"] = self.api.t-10
        with patch.object(self.bot, "record") as record, patch.object(self.bot, "say") as say:
            self.msg(None, mid=11, photo=[dict(file_id="test")])
            self.msg(None, mid=12, sticker=dict(file_id="test"))
            self.msg("новый текст", mid=13, forward_origin={"type":"user"})
            self.msg(None, mid=14, voice=dict(file_id="test"))
            self.assertFalse(self.api.downloads or self.s["events"] or self.bot.tasks)
            record.assert_not_called()
            say.assert_not_called()
        self.assertEqual([q["message_ids"] for q in self.removed()], [[11],[12],[13],[14]])

    def test_reject_unauthorized_forwarded_edited_and_stale_commands(self):
        for extra in (dict(forward_origin={"type":"user"}), dict(via_bot={"id":BOT}),
                      dict(edit=True), dict(is_from_offline=True), dict(edit_date=self.api.t),
                      dict(date=self.api.t-100), dict(sender_business_bot={"id":BOT}),
                      dict(chat=private(OWNER)), dict(external_reply={"origin":"abc"})):
            self.msg("/mute", sender=OWNER, **extra)
        self.msg("/mute ещё", sender=OWNER)
        self.msg("/mute", mid=4)
        self.msg("привет", mid=5)
        self.assertFalse(self.removed())
        self.enable()
        self.msg("/unmute", mid=11)
        self.msg("входящее", mid=12)
        self.assertEqual(len(self.removed()), 2)

    def test_independent_of_reply_right_and_excluded_list(self):
        no_reply = conn(reply=False)
        no_reply["rights"]["can_delete_all_messages"] = True
        self.update(business_connection=no_reply)
        self.bot.chat(str(PEER))
        self.cb("mute:"+str(PEER))
        self.msg("старое исключение", mid=2)
        self.assertFalse(self.removed())
        self.enable()
        self.msg("новое", mid=12)
        self.assertEqual(len(self.removed()), 1)
        self.msg("/unmute", mid=13, sender=OWNER)
        self.assertTrue(self.s["chats"][str(PEER)]["mute"])

    def test_only_own_sent_right_is_insufficient(self):
        self.api.connection = conn()
        self.api.connection["rights"]["can_delete_sent_messages"] = True
        self.update(business_connection=self.api.connection)
        self.msg("/mute", sender=OWNER, mid=10)
        self.assertIn("право удалять", self.api.last()["text"])
        self.msg("дальше", mid=11)
        self.assertFalse(self.removed())

    def test_rights_removed_and_reconnect_never_reenable(self):
        self.enable()
        self.restart()
        self.msg("после перезапуска", mid=11)
        self.update(business_connection=conn())
        self.update(business_connection=self.api.connection)
        self.msg("после снятия прав", mid=12)
        self.assertEqual(len(self.removed()), 1)
        self.enable()
        self.update(business_connection=conn(enabled=False))
        self.update(business_connection=self.api.connection)
        self.msg("переподключение", mid=13)
        self.assertEqual(len(self.removed()), 1)

    def test_menu_confirmation_is_private_single_use_and_scoped(self):
        self.bot.chat(str(PEER))
        self.bot.chat("d"+str(PEER))
        self.cb("filterask:"+str(PEER))
        action = self.api.last()["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(action.startswith("filteron:"))
        self.cb(action, uid=PEER)
        self.assertFalse(self.s["chats"][str(PEER)].get("filter_since"))
        self.cb(action)
        self.assertIn("Отключить /mute", str(self.api.last()["reply_markup"]))
        self.msg("входящее", mid=11)
        self.cb("filteroff:"+str(PEER))
        self.cb(action)
        self.assertIn("устарело", self.api.last()["text"])
        self.msg("входящее", mid=12)
        self.assertEqual(len(self.removed()), 1)
        self.cb("p:d"+str(PEER))
        self.assertNotIn("filterask", str(self.api.last()["reply_markup"]))

    def test_flood_wait_and_denied_notice_go_only_to_owner(self):
        self.enable()
        call = self.api.call
        results = [ApiError(429, 13), ApiError(403)]

        def unavailable(method, **params):
            if method == "deleteBusinessMessages":
                raise results.pop(0)
            return call(method, **params)

        self.api.call = unavailable
        self.msg("один", mid=12)
        self.msg("два", mid=13)
        self.assertIn("429", self.api.last()["text"])
        self.assertEqual(len(results), 1)
        self.api.t += 13
        self.msg("три", mid=14)
        self.assertIn("403", self.api.last()["text"])
        self.assertNotIn("filter_since", self.s["chats"][str(PEER)])
        self.assertFalse(self.api.auto())
        self.assertEqual(self.api.last()["chat_id"], OWNER)
