"""Owner-controlled incoming-message moderation in managed private dialogs."""
from telegram_api import ApiError

# Ordinary user content only. Skip service events, payments and unknown payloads.
CONTENT = ("text", "photo", "voice", "video_note", "sticker", "animation", "video",
           "audio", "document", "contact", "location", "venue", "poll", "story",
           "dice", "game", "checklist", "rich_message")
COMMANDS = {"/mute", "/unmute"}


class Moderation:
    def update_delete_right(self, granted):
        self.s["can_delete"] = bool(granted)
        if not granted:
            for peer in self.s["chats"].values():
                peer.pop("filter_since", None)

    def set_filter(self, cid, enable, trigger=None):
        """Called only for a verified owner command or a confirmed private menu action."""
        s = self.s
        peer = s["chats"].get(cid)
        if not cid.isdecimal() or not peer or not s["conn"]:
            return "🔒 Нужен подключённый личный чат профиля."
        if not enable:
            peer.pop("filter_since", None)
            return "🔔 Автоудаление выключено. Новые сообщения остаются в чате."
        if not s.get("can_delete"):
            # Existing installations may have connected before this right was tracked.
            try:
                current = self.api.call("getBusinessConnection", business_connection_id=s["conn"])
            except ApiError as ex:
                return f"⚠️ Telegram {ex.code}. Не удалось проверить права. Режим выключен."
            if (current.get("id") != s["conn"] or not current.get("is_enabled")
                    or current.get("user", {}).get("id") != self.owner):
                return "🔒 Не удалось подтвердить подключение профиля."
            self.update_delete_right((current.get("rights") or {}).get("can_delete_all_messages"))
        if not s["can_delete"]:
            return ("🔒 Режим выключен. В Telegram дай подключённому боту право удалять "
                    "все сообщения в этом чате и повтори /mute.")
        if trigger is not None:
            peer["filter_since"] = [trigger["date"], trigger["message_id"]]
        else:
            peer["filter_since"] = [self.now(), 0]
        self.fx.cancel(s["conn"], int(cid))
        self.reset_context(cid)
        return ("🔇 Автоудаление включено. Буду удалять новые входящие в этом чате. "
                "Вернуть обычный режим — /unmute. Удалённое вернуть нельзя.")

    def filter_command(self, cid, message, enabled, name):
        peer = self.chat(cid, name)
        if not peer:
            note = "⚠️ Нет места для карточки чата."
        else:
            note = self.set_filter(cid, enabled, message)
        self.outcome(note, peer)
        self.v.save()
        self.api.call("sendMessage", chat_id=self.owner, protect_content=True,
                      text=f"👤 {name} · {cid}\n\n{note}")

    def filter_incoming(self, cid, message, edited):
        """Process new inbound content before logging, downloading, or queueing AI work."""
        peer = self.s["chats"].get(cid)
        if not peer or not peer.get("filter_since"):
            return False
        date = message.get("date", 0)
        mid = message.get("message_id", 0)
        now = self.now()
        if (edited or message.get("edit_date") or not mid or [date, mid] <= peer["filter_since"]
                or not -20 <= now-date <= 180 or message.get("sender_business_bot")
                or not any(message.get(field) for field in CONTENT)):
            return True

        # Respect the correspondent's privacy commands without sending a reply.
        cmd = (message.get("text") or "").strip().split(" ", 1)[0].split("@")[0].lower()
        if not message.get("forward_origin") and not message.get("external_reply"):
            if cmd == "/forget":
                self.forget(cid)
            elif cmd in ("/stop", "/quiet", "/noai"):
                peer.update(ai_ok=0, ai_asked=0, ai_declined=True)
                if cmd != "/noai":
                    peer["optout"] = True

        peer["last"] = now
        if not self.s.get("can_delete"):
            peer.pop("filter_since", None)
            return True
        if now < self.s.get("delete_wait", 0):
            return True
        try:
            ok = self.api.call("deleteBusinessMessages",
                               business_connection_id=self.s["conn"], message_ids=[mid])
            if ok is not True:
                raise ApiError()
        except ApiError as ex:
            if ex.code == 403:
                peer.pop("filter_since", None)
            elif ex.code == 429:
                self.s["delete_wait"] = now + max(1, ex.retry_after)
            note = f"⚠️ Telegram {ex.code}. Не удалось подтвердить удаление в чате {cid}."
            if ex.code == 403:
                note += " Режим выключен. Проверь права бота."
            if ex.code == 429:
                note += " Ограничение Telegram. Во время паузы новые сообщения могут остаться."
            self.s["error"] = note
            self.outcome(note, peer)
            if now >= peer.get("filter_notice", 0) or ex.code == 403:
                peer["filter_notice"] = now+60
                self.api.call("sendMessage", chat_id=self.owner, text=note, protect_content=True)
        return True
