"""One persistent owner-only alarm. No peer identities or conversations go to CallMeBot."""
from http.client import HTTPException
import re
from secrets import token_hex
from threading import Event
from urllib import request
from urllib.parse import urlencode

from telegram_api import ApiError, NoRedirect


def reminder_delay(age):
    if age < 30:
        return 15
    if age < 60:
        return 30
    return 60 if age < 300 else 300


def owner_name(api, owner):
    # Do not accept a username or a phone number from messages or configuration.
    chat = api.call("getChat", chat_id=owner)
    if isinstance(chat, dict) and chat.get("id") == owner and chat.get("type") == "private":
        name = chat.get("username") or ""
        if re.fullmatch(r"[a-zA-Z0-9_]{1,32}", name):
            return name.casefold()
    return ""


def call_owner(api, owner, expected, cancelled):
    """Run off the poll thread. Check ownership again immediately before dispatch."""
    try:
        if cancelled.is_set():
            return ""
        if not expected or owner_name(api, owner) != expected:
            return "⚠️ Имя пользователя изменилось. Подключи звонки заново."
        query = urlencode(dict(user="@"+expected, lang="ru-RU-Standard-A", rpt=1, cc="no",
                               text="Срочное сообщение. Открой бота в Телеграме и нажми Я тут."))
        opener = request.build_opener(NoRedirect)
        if cancelled.is_set():
            return ""
        with opener.open("https://api.callmebot.com/start.php?"+query, timeout=8) as response:
            if response.status == 200:
                return "📞 Запрос передан CallMeBot. Ответ на звонок не проверяется."
    except (ApiError, HTTPException, OSError, ValueError):
        pass
    return "⚠️ Не удалось подтвердить запрос звонка. Напоминания в Telegram работают отдельно."


class Alarms:
    def cancel_call(self):
        if self.call_job:
            future, cancelled = self.call_job
            cancelled.set()
            future.cancel()
            self.call_job = None
            self.s["call_status"] = ""

    def clear_alarm(self):
        self.cancel_call()
        self.s["alarm"] = None

    def prune_alarm(self):
        """Remove excluded or erased contacts, including when another chat is still pending."""
        s, a = self.s, self.s["alarm"]
        if not a:
            return
        for cid in list(a["peers"]):
            p = s["chats"].get(cid)
            if (not p or p["mute"] or p.get("optout") or p.get("filter_since")
                    or not self.route_matches(cid) or (s["scope"] != "all" and not p["allow"])):
                del a["peers"][cid]
        # A timer expiry stops new replies, not an already raised alarm.
        # An explicit /stop always calls clear_alarm.
        if not a["peers"]:
            self.clear_alarm()

    def alarm_summary(self, alarm):
        people = list(reversed(alarm["peers"]))
        result = []
        for cid in people[:5]:
            name = self.s["chats"][cid]["name"]
            channel = "личка бота" if cid.startswith("d") else "твой профиль"
            result.append(f'👤 {name} · {channel} · {self.stamp(alarm["peers"][cid])}')
        if len(people) > 5:
            result.append(f"Ещё чатов · {len(people)-5}")
        return "\n".join(result)

    def alarm_buttons(self, alarm):
        return [[{"text": "✅ Я тут", "callback_data": "here:"+alarm["id"]}]]

    def acknowledge(self, ident):
        a = self.s["alarm"]
        if not a or a["id"] != ident:
            return None
        summary = self.alarm_summary(a)
        self.clear_alarm()
        self.reset_context()
        self.s["standby_until"] = self.now() + (self.s["activity_pause"] or 300)
        self.v.save()  # Even a failed edit of the notification cannot reactivate it.
        return summary

    def raise_alarm(self, cid, date):
        s, now = self.s, self.now()
        a = s["alarm"]
        if not a:
            can_call = s["call_name"] and now >= s["call_after"]
            a = s["alarm"] = dict(id=token_hex(8), started=now, peers={}, due=now, sent=0,
                                  call_at=now+30 if can_call else 0, wait_until=0)
        # One timer for the entire incident. More messages cannot postpone the call.
        a["peers"].pop(cid, None)
        a["peers"][cid] = date
        if a["wait_until"] > now:
            self.v.save()
            return "waiting"
        return self.send_alarm(a, cid)

    def send_alarm(self, a, fresh=None):
        now = self.now()
        recent = next(reversed(a["peers"]))
        title = "🚨 Срочное сообщение" if fresh or not a["sent"] else "🔔 Дим, тебя ждут"
        text = (title + "\n\n" + self.alarm_summary(a) +
                "\n\nНажми «Я тут», чтобы остановить напоминания и ответить самому.")
        rows = self.alarm_buttons(a) + [[{"text":"💬 Карточка чата", "callback_data":"p:"+recent}]]
        # Persist the next deadline and update offset before this non-idempotent send.
        a["due"] = now + reminder_delay(now-a["started"])
        self.v.save()
        try:
            self.api.call("sendMessage", chat_id=self.owner, text=text, protect_content=True,
                          disable_notification=False, link_preview_options={"is_disabled":True},
                          reply_markup={"inline_keyboard": rows})
        except ApiError as ex:
            if ex.code == 429:
                a["due"] = a["wait_until"] = now + max(1, ex.retry_after or 5)
                self.v.save()
                return "waiting"
            self.s["error"] = f"🚨 Уведомление владельцу · Telegram {ex.code} · {self.stamp(now)}"
            if ex.code in (400, 401, 403):
                self.clear_alarm()
            self.v.save()
            return "failed"
        if fresh or not a["sent"]:
            self.s["chats"][recent]["urgent"] = now
            self.s["alerts"].append(now)
        a["sent"] += 1
        self.v.save()
        return "sent"

    def alarm_timeout(self):
        a = self.s["alarm"]
        if not a:
            return 22
        due = min(a["due"], a["call_at"] or a["due"])
        return min(22, max(0, due-self.now()))

    def alarm_tick(self):
        """Run only after processing all updates, so an acknowledgement wins a tie."""
        s, now = self.s, self.now()
        a = s["alarm"]
        if not a:
            return
        if self.call_job and self.call_job[0].done():
            future, _ = self.call_job
            self.call_job = None
            try:
                status = future.result()
            except Exception:
                status = "⚠️ Ошибка запроса звонка."
            s["call_status"] = status + " · " + self.stamp(now)
            self.v.save()
        if a["call_at"] and now >= a["call_at"]:
            # A late restart must not place a surprise call for an old incident.
            a["call_at"] = 0
            if s["call_name"] and now >= s["call_after"] and now-a["started"] <= 120:
                s.update(call_after=now+600, call_status="📞 Запрашиваю звонок…")
                self.v.save()  # Never redial on restart or after a network timeout.
                cancelled = Event()
                self.call_job = (self.pool.submit(call_owner, self.api, self.owner,
                                                  s["call_name"], cancelled), cancelled)
            else:
                self.v.save()
        if now >= a["due"]:
            self.send_alarm(a)
