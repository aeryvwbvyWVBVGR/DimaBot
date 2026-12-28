"""One persistent owner-only alarm. No peer identities or conversations go to CallMeBot."""
from secrets import token_hex
from threading import Event

from callmebot import NETWORK, call_owner
from telegram_api import ApiError


def reminder_delay(age):
    if age < 30:
        return 15
    if age < 60:
        return 30
    return 60 if age < 300 else 300


class Alarms:
    def call_info(self):
        s, a, now = self.s, self.s["alarm"], self.now()
        if not s["call_name"]:
            return "📵 Звонки выключены. Включи их в /alerts."
        info = []
        if a and a["call_at"]:
            info.append(f"📞 Запрос звонка через {max(0, a['call_at']-now)} с, если не нажмёшь «Я тут».")
        elif a and a.get("skip"):
            info.append(a["skip"])
        if self.call_job and not self.call_job[2]:
            info.append("📞 Жду ответ CallMeBot…")
        elif s["call_status"]:
            info.append(s["call_status"])
        if s["call_after"] > now:
            info.append(f"⏱ Пауза между автозвонками · ещё {s['call_after']-now} с.")
        return "\n".join(info)

    def test_block(self):
        s, now = self.s, self.now()
        if not s["call_name"]:
            return "Сначала включи звонки и подтверди передачу @username в CallMeBot."
        if self.call_job:
            return "Уже жду ответ CallMeBot. Повторный вызов не нужен."
        if s["alarm"] and s["alarm"]["call_at"]:
            return "Ожидается автоматический звонок по текущей тревоге."
        if s["test_after"] > now:
            return f"Проверка доступна через {s['test_after']-now} с. Второй вызов не отправлен."
        return ""

    def start_call(self, test=False):
        now, s = self.now(), self.s
        # Reserve the slot before dispatch, including on an abrupt restart.
        if test:
            s.update(test_after=now+60, test_status="Проверка начата.")
        else:
            s.update(call_after=now+600, call_status="📞 Запрашиваю звонок…")
            s["test_after"] = max(s["test_after"], now+60)
        self.v.save()
        cancelled = Event()
        future = self.pool.submit(call_owner, self.api, self.owner, s["call_name"], cancelled, test)
        self.call_job = (future, cancelled, test)

    def finish_call(self):
        if not self.call_job or not self.call_job[0].done():
            return
        future, _, test = self.call_job
        self.call_job = None
        try:
            result = future.result()
        except Exception:
            result = NETWORK
        status = self.stamp(self.now()) + " · " + result.message
        self.s["test_status" if test else "call_status"] = status
        if result.rejected and not test:
            # No call was possible. Do not retain a ten-minute success cooldown.
            self.s["call_after"] = min(self.s["call_after"], self.now()+60)
        self.v.save()
        if test:
            try:
                self.api.call("sendMessage", chat_id=self.owner, protect_content=True,
                              text="🧪 Проверка звонка\n\n"+status,
                              reply_markup={"inline_keyboard":[[
                                  {"text":"📞 Настройки звонков", "callback_data":"calls"}]]})
            except ApiError:
                # The result remains available in /alerts if this message fails.
                pass

    def cancel_call(self):
        if self.call_job:
            future, cancelled, test = self.call_job
            if future.done():
                self.finish_call()
                return
            cancelled.set()
            future.cancel()
            self.call_job = None
            self.s["test_status" if test else "call_status"] = "Проверка остановлена. Дозвон неизвестен."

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
            due = max(now+30, s["test_after"])
            can_call = s["call_name"] and due >= s["call_after"]
            skip = ("⏱ Автозвонок пропущен из-за паузы между вызовами." if s["call_name"]
                    else "📵 На момент тревоги звонки были выключены.")
            a = s["alarm"] = dict(id=token_hex(8), started=now, peers={}, due=now, sent=0,
                                  call_at=due if can_call else 0, wait_until=0, skip="" if can_call else skip)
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
        if self.s["call_name"]:
            text += "\n\n" + self.call_info()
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
        self.finish_call()
        a = s["alarm"]
        if not a:
            return
        if a["call_at"] and now >= a["call_at"]:
            # Never repeat a possibly delivered request or dial long after a restart.
            if self.call_job and now-a["started"] <= 120:
                a["call_at"] = now+1
            else:
                a["call_at"] = 0
                if s["call_name"] and now >= s["call_after"] and now-a["started"] <= 120:
                    self.start_call()
                else:
                    a["skip"] = "⏱ Время для звонка прошло. Напоминания продолжаются."
                    self.v.save()
        if now >= a["due"]:
            self.send_alarm(a)
