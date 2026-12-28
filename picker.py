"""Owner-only private chat. A shared user is a suggestion, never a message target."""
from secrets import randbelow, token_hex

from telegram_api import ApiError
from wording import ROUTES

CANCEL = "❌ Отмена"


def valid_id(uid, owner, bot):
    return (uid.isascii() and uid.isdecimal() and len(uid) <= 16 and not uid.startswith("0")
            and int(uid) < 2**52 and int(uid) not in (owner, bot))


class Picker:
    def open_picker(self, mid):
        rid = 1 + randbelow(2**31-1)
        self.s["form"] = dict(step="pick", until=self.now()+600, request_id=rid,
                              route=self.s["route"])
        request = dict(request_id=rid, user_is_bot=False, max_quantity=10,
                       request_name=True, request_username=True)
        keyboard = [[dict(text="👥 Выбрать людей", request_users=request)], [dict(text=CANCEL)]]
        self.s["picker_open"] = True
        self.v.save()
        try:
            self.api.call("sendMessage", chat_id=self.owner, protect_content=True,
                          text="👥 Нажми «Выбрать людей» под полем ввода. Отметь до 10 человек. "
                               "Потом я покажу список для подтверждения.\n\n"
                               "Если кнопки нет, отправь /add и перешли сообщение человека.",
                          reply_markup=dict(keyboard=keyboard, resize_keyboard=True,
                                            one_time_keyboard=True,
                                            input_field_placeholder="Выбери людей или нажми «Отмена»"))
        except ApiError as ex:
            if ex.code != 400:
                raise
            self.s["picker_open"] = False
            self.show("add", mid, "Telegram не принял кнопку выбора. Используй пересылку.")

    def hide_picker(self):
        if self.s.get("picker_open"):
            result = self.api.call("sendMessage", chat_id=self.owner, protect_content=True,
                                   text="👥 Получатели", reply_markup={"remove_keyboard": True})
            self.s["picker_open"] = False
            return result.get("message_id")

    def shared_users(self, m):
        form, data = self.s["form"], m.get("users_shared") or {}
        if m.get("forward_origin") or m.get("external_reply") or m.get("via_bot"):
            return
        if not form:
            return self.show("audience", note="⌛ Выбор истёк. Нажми «Выбрать людей» ещё раз.")
        if (form["step"] != "pick" or data.get("request_id") != form["request_id"]
                or self.s["route"] != form["route"] or form["until"] <= self.now()):
            return  # An older keyboard cannot replace a fresh draft.
        users = data.get("users") or []
        chosen = {}
        if isinstance(users, list) and len(users) <= 10:
            for person in users:
                if not isinstance(person, dict) or person.get("is_bot"):
                    continue
                uid = str(person.get("user_id"))
                if not valid_id(uid, self.owner, self.me):
                    continue
                name = " ".join((person.get(k) or "") for k in ("first_name", "last_name"))
                name = " ".join(name.split())[:45]
                if person.get("username"):
                    name = (name+" @"+person["username"]).strip()[:80]
                chosen[uid] = name or self.s["chats"].get(uid, {}).get("name") or uid
        if not chosen:
            return self.show("audience", note="Выбери другого человека. Себя и ботов добавить нельзя.")
        mid = self.hide_picker()
        self.s["form"] = dict(step="picked", until=self.now()+600, people=chosen,
                              route=form["route"], nonce=token_hex(6))
        self.show("picked", mid)

    def apply_picker(self, bits, mid):
        form = self.s["form"]
        if (not form or form["step"] != "picked" or form["until"] <= self.now()
                or len(bits) != 3 or bits[1] != form["nonce"] or form["route"] != self.s["route"]
                or bits[2] not in ROUTES or form["route"] not in (bits[2], "both")):
            if not form:
                self.show("audience", mid, "⌛ Этот выбор уже закрыт.")
            return
        routes = {"profile": ("",), "direct": ("d",), "both": ("", "d")}
        targets = {prefix+uid: name for uid, name in form["people"].items()
                   for prefix in routes[bits[2]]}
        chats = self.s["chats"]
        # A picker never undoes an exclusion or overrides the other person's opt-out.
        allowed = {cid: name for cid, name in targets.items()
                   if not (chats.get(cid, {}).get("optout") or chats.get(cid, {}).get("mute"))}
        if not allowed:
            return self.show("audience", mid, "🔕 Все отмеченные чаты исключены или отказались от ответов. Список не изменён.")
        if len(chats.keys() | allowed.keys()) > 1000:
            return self.show("audience", mid, "Лимит 1000 чатов. Освободи место в «Моих чатах». Список не изменён.")
        for cid, name in allowed.items():
            self.chat(cid, name)["allow"] = True
        if self.s["scope"] != "selected":
            self.s["scope"] = "selected"
            for cid, peer in chats.items():
                if not peer["allow"]:
                    self.reset_context(cid)
        note = f"✅ Сохранено чатов из списка · {len(allowed)}. Режим «Выбранным»."
        if len(allowed) < len(targets):
            note += f"\n🔕 Исключения и отказы · {len(targets)-len(allowed)}."
        return self.show("audience", mid, note)
