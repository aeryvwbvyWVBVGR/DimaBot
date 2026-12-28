"""Single-threaded Telegram state machine. Only AI HTTP calls run in workers."""
from concurrent.futures import ThreadPoolExecutor
from ai_client import Yandex, AIError
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from telegram_api import ApiError, MAX_FILE
from vault import DAY
from wording import KINDS, PRIVACY, INVITE
from menu import Menu

def eligible(m):
    if any(m.get(k) for k in ("has_protected_content", "is_ephemeral", "ephemeral_message_id",
                             "is_paid_post", "paid_media", "ttl_seconds", "ttl_period",
                             "self_destruct_time", "view_once", "is_view_once", "is_spoiler",
                             "has_media_spoiler", "message_auto_delete_timer_changed")):
        return False
    if m.get("chat", {}).get("message_auto_delete_time"):
        return False
    a = m.get("photo") or [m.get("voice") or m.get("video_note") or {}]
    if any(o.get(k) for o in a for k in ("ttl_seconds", "view_once", "is_view_once")):
        return False
    return bool(m.get("message_id")) and any(m.get(k) for k in KINDS)


def label(obj):
    s = " ".join(obj.get(k, "") or "" for k in ("first_name", "last_name")).strip()
    return " ".join((s or obj.get("username") or str(obj["id"])).split())[:45]


class Bot(Menu):
    def __init__(self, api, vault, clock=time.time, ai=None, secretary=True):
        self.api = api
        self.v = vault
        self.s = vault.s
        self.owner, self.me = vault.who
        self.clock = clock
        self.secretary = secretary
        self.ai = ai if ai is not None else Yandex()
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="generation")
        self.tasks = {}
        self.memory = {}
        self.cooldown = 0
        self.zone = ZoneInfo("Asia/Yekaterinburg")

    def now(self):
        return int(self.clock())

    def stamp(self, ts):
        return datetime.fromtimestamp(ts, self.zone).strftime("%d.%m %H:%M")

    def chat(self, cid, name=None):
        d = self.s["chats"]
        if cid not in d:
            if len(d) >= 1000:
                return None
            d[cid] = dict(name=name or cid, allow=False, mute=False, consent=0, asked=0,
                          last=self.now(), snooze=0, sent=0, intent="", urgent=0)
        if name:
            d[cid]["name"] = name
        d[cid]["last"] = self.now()
        return d[cid]

    def process(self, u):
        s, now = self.s, self.now()
        if u["update_id"] < s["offset"] and now - s["batch_time"] < 7 * DAY:
            return False
        s["offset"] = u["update_id"] + 1
        s["batch_time"] = now
        self.cleanup()
        try:
            if "business_connection" in u:
                self.connection(u["business_connection"])
            elif "deleted_business_messages" in u:
                d = u["deleted_business_messages"]
                if s["conn"] and d["business_connection_id"] == s["conn"]:
                    cid = str(d["chat"]["id"])
                    self.reset_context(cid)
                    self.deleted(cid, set(d["message_ids"]))
            elif "business_message" in u or "edited_business_message" in u:
                self.business(u.get("business_message") or u["edited_business_message"],
                              "edited_business_message" in u)
            elif "callback_query" in u:
                self.callback(u["callback_query"])
            elif "edited_message" in u:
                self.inbox(u["edited_message"], True)
            elif "message" in u:
                self.inbox(u["message"], False)
        finally:
            self.v.prune(now)
            self.v.save()
        return True

    def connection(self, b):
        if b.get("user", {}).get("id") != self.owner:
            return
        s = self.s
        if not b.get("is_enabled"):
            if s["conn"] == b["id"]:
                self.disconnect()
            return
        if s["conn"] and s["conn"] != b["id"]:
            self.disconnect()
        s["conn"] = b["id"]
        s["reply"] = bool((b.get("rights") or {}).get("can_reply", b.get("can_reply", False)))
        if not s["reply"]:
            if s["route"] == "profile":
                self.stop()
            self.outcome("🔒 Telegram не дал право отвечать. Проверь доступ к профилю.")

    def disconnect(self):
        for cid in list(self.s["chats"]):
            if not cid.startswith("d"):
                self.forget(cid)
        self.s.update(conn="", reply=False)
        if self.s["route"] != "direct":
            self.stop()
            self.s.update(history=False, scope="selected")
        self.outcome("🔌 Профиль отключён. Подключи его заново в Telegram.")

    def stop(self):
        self.s.update(away=0, until=0)
        self.reset_context()

    def forget(self, cid):
        self.reset_context(cid)
        self.v.forget(cid)

    def reset_context(self, cid=None):
        keys = set(self.tasks) | set(self.memory) if cid is None else {cid}
        for key in keys:
            self.memory.pop(key, None)
            job = self.tasks.pop(key, None)
            if job:
                job["future"].cancel()

    def cleanup(self):
        now = self.now()
        self.v.prune(now)
        if not self.s["away"]:
            self.reset_context()
        for cid in set(self.memory) | set(self.tasks):
            if cid not in self.s["chats"]:
                self.reset_context(cid)
            elif cid in self.memory and now-self.memory[cid][0] >= 1200:
                self.memory.pop(cid)
        day = datetime.fromtimestamp(now, self.zone).date().isoformat()
        if self.s["budget_day"] != day:
            self.s.update(budget_day=day, used=0)

    def outcome(self, reason, p=None):
        self.s.update(outcome=reason, at=self.now())
        if p is not None:
            p.update(outcome=reason, at=self.now())

    def route_matches(self, cid):
        return self.s["route"] in ("both", "direct" if cid.startswith("d") else "profile")

    def scheduled(self):
        hours = self.s["schedule"]
        if not hours:
            return True
        start, end = hours.split("-")
        now = datetime.fromtimestamp(self.now(), self.zone).strftime("%H:%M")
        return start <= now < end if start < end else now >= start or now < end

    def blocked(self, cid, p, date):
        s, now = self.s, self.now()
        if not self.route_matches(cid):
            return "📍 Этот канал выключен. Открой «Где отвечать»."
        if not cid.startswith("d") and not (s["conn"] and s["reply"]):
            return "🔒 Нет права отвечать. Проверь подключение профиля."
        if p.get("optout"):
            return "🔕 Собеседник отказался от автоответов."
        if p["mute"] or (s["scope"] != "all" and not p["allow"]):
            return "🚫 Чат исключён." if p["mute"] else "👥 Чат не выбран."
        if not s["away"]:
            return "⏸ Автоответы выключены. Нажми «Включить»."
        if not -20 <= now - date <= 180 or date < s["away"]:
            return "🕓 Старое сообщение. Жду новое."
        if not self.scheduled():
            return "🗓 Сейчас вне расписания."
        if p["snooze"] > now:
            return "✋ Ты ответил сам. Пауза до " + self.stamp(p["snooze"])
        if len(s["rates"]) >= 12:
            return "⏳ Лимит 12 отправок за минуту. Подожди минуту."
        return ""

    def deleted(self, cid, ids, mark=True):
        for e in self.s["events"]:
            if e["cid"] == cid and e["id"] in ids:
                keep = {k: e[k] for k in ("cid", "id", "date", "side")}
                e.clear()
                e.update(keep, deleted=True)
                self.v.gc = True
        if not mark:
            self.s["events"] = [e for e in self.s["events"]
                                if not (e["cid"] == cid and e["id"] in ids)]

    def record(self, cid, m, side, edit=False):
        p = self.s["chats"].get(cid)
        if not p or not self.s["history"] or not p["consent"] or m["date"] < p["consent"]:
            return
        found = next((e for e in reversed(self.s["events"])
                      if e["cid"] == cid and e["id"] == m["message_id"]), None)
        if found and (not edit or found.get("deleted")):
            return
        if edit and not found:
            return
        kind = next(k for k in KINDS if m.get(k))
        text = (m.get("text") or m.get("caption") or "")[:4096]
        e = dict(cid=cid, id=m["message_id"], date=m["date"], side=side,
                 kind=kind, text=text, changes=[])
        if found:
            e["changes"] = (found["changes"] + [[m.get("edit_date", self.now()),
                                                   found["text"], found["kind"]]])[-3:]
        if kind != "text":
            file = m[kind][-1] if kind == "photo" else m[kind]
            uid = file.get("file_unique_id")
            e["uid"] = uid
            if found and uid and found.get("uid") == uid and found.get("blob"):
                e["blob"] = found["blob"]
            elif file.get("file_size", 0) <= MAX_FILE:
                try:
                    e["blob"] = self.v.store(self.api.download(file["file_id"]))
                except ApiError:
                    e["blob"] = None
        if found:
            found.clear()
            found.update(e)
            self.v.gc = True
        else:
            self.s["events"].append(e)

    def inbox(self, m, edit):
        chat, who = m.get("chat", {}), m.get("from", {})
        uid = who.get("id")
        if (not uid or uid != chat.get("id") or chat.get("type") != "private"
                or m.get("business_connection_id") or who.get("is_bot") or uid == self.me):
            return
        if uid == self.owner:
            if not edit:
                self.control(m)
            return
        cid = "d" + str(uid)
        cmd = (m.get("text") or "").strip().split(" ", 1)[0].split("@")[0].lower()
        if not edit and cmd in ("/forget", "/privacy", "/start", "/help"):
            if cmd == "/forget":
                self.forget(cid)
                self.forget(str(uid))
                body = "🧹 Твои локальные данные удалены."
            else:
                body = PRIVACY
                if cmd == "/start":
                    body = "👋 Привет! Отправь вопрос обычным сообщением. Автоответ зависит от настроек Димы.\n\n" + body
            self.api.call("sendMessage", chat_id=uid, text=body)
            return
        if not self.route_matches(cid) and cid not in self.s["chats"]:
            if not edit:
                self.outcome("📍 Написали прямо боту. Включи «Где отвечать» → «Чат с ботом» или «Оба».")
            return
        self.handle(m, edit, cid, False)

    def business(self, m, edit):
        s = self.s
        b_id = m.get("business_connection_id")
        if not b_id or m.get("chat", {}).get("type") != "private":
            return
        if not s["conn"]:
            try:
                self.connection(self.api.call("getBusinessConnection", business_connection_id=b_id))
            except ApiError as ex:
                self.outcome(f"🔌 Не удалось проверить профиль · Telegram {ex.code}.")
                return
        if not s["conn"] or s["conn"] != b_id:
            return
        who = m.get("from", {})
        cid = str(m["chat"]["id"])
        outgoing = who.get("id") == self.owner
        if cid == str(self.owner) or not cid.isdecimal() or who.get("is_bot"):
            return
        if not outgoing and str(who.get("id")) != cid:
            return
        self.handle(m, edit, cid, outgoing)

    def handle(self, m, edit, cid, outgoing):
        if any(m.get(k) for k in ("sender_business_bot", "is_from_offline", "via_bot", "is_automatic_forward")):
            return
        now, s = self.now(), self.s
        fresh = -20 <= now - m.get("date", 0) <= 180 and (cid.startswith("d") or s["reply"])
        raw = (m.get("text") or "").strip()
        fields = raw.split(maxsplit=1)
        cmd = fields[0].split("@")[0].lower() if raw.startswith("/") else ""
        tail = fields[1] if len(fields) == 2 else ""
        # A forwarded command cannot authorize processing or change preferences.
        if cmd and (m.get("forward_origin") or m.get("external_reply")):
            return
        if not outgoing and not edit and cmd == "/forget":
            self.forget(cid)
            if fresh:
                self.say(cid, "Локальные данные этого чата удалены.", False)
            return
        if not outgoing and not edit and cmd in {"/quiet", "/noai", "/stop"}:
            self.reset_context(cid)
            p = s["chats"].get(cid)
            if p is None and cmd != "/noai":
                p = self.chat(cid)
            if p:
                p.update(ai_ok=0, ai_asked=0, ai_declined=True)
                if cmd != "/noai":
                    p["optout"] = True
            if fresh:
                self.say(cid, ("ИИ отключён. Снова включить — /ai." if cmd == "/noai" else
                               "Автоответы остановлены. Вернуть их можно через /resume."), False)
            return
        if edit or outgoing:
            self.reset_context(cid)
        if not eligible(m):
            if outgoing and not edit and cid in s["chats"]:
                s["chats"][cid]["snooze"] = m["date"] + s["manual"]
            if edit and m.get("message_id"):
                self.deleted(cid, {m["message_id"]}, mark=False)
            if not outgoing and not edit:
                self.outcome("🛡 Пропущен защищённый или неподдерживаемый тип сообщения.")
            return
        if edit:
            self.record(cid, m, "Я" if outgoing else "Собеседник", True)
            return
        if not self.route_matches(cid) and cmd not in {"/privacy", "/resume"}:
            self.outcome("📍 Этот канал выключен. Проверь «Где отвечать».")
            return
        p = self.chat(cid, label(m["chat"] if outgoing else m["from"]))
        if not p:
            self.outcome("📚 Лимит 1000 чатов. Очисти старые карточки.")
            return
        if outgoing:
            self.record(cid, m, "Я")
            p["snooze"] = m["date"] + s["manual"] if s["manual"] else 0
            return
        if cmd == "/resume" and fresh:
            p.update(optout=False)
            self.say(cid, "Отказ снят. Ответы зависят от настроек Димы.", False)
            return
        if cmd in {"/agree", "/privacy"}:
            if not fresh or p["mute"] or len(s["rates"]) >= 12:
                return
            if cmd == "/agree" and s["history"] and p["asked"] and 0 <= now-p["asked"] < DAY:
                p["consent"], p["asked"] = now, 0
                self.say(cid, "История включена для новых сообщений. Для очистки отправь /forget.", False)
            elif cmd == "/privacy":
                self.say(cid, PRIVACY, False)
            return
        if not cmd:
            self.record(cid, m, "Собеседник")
        s["received"] += 1
        reason = self.blocked(cid, p, m["date"])
        if reason:
            self.outcome(reason, p)
            return
        ai = s["mode"] == "ai"
        if cmd == "/ai" and ai:
            if not p.get("ai_ok") and (not p.get("ai_asked") or now-p["ai_asked"] >= DAY):
                if self.say(cid, INVITE, False):
                    p["ai_asked"] = now
                return
            p.update(ai_ok=now, ai_declined=False)
            raw = tail.strip()
            if not raw:
                self.say(cid, "🧠 ИИ включён. Задай вопрос. Отключить — /noai.", False)
                return
        elif cmd:
            self.outcome("🔹 Команда пропущена. Жду обычное сообщение.", p)
            return
        if ai and p.get("ai_ok") and raw:
            if m.get("forward_origin") or m.get("external_reply"):
                self.outcome("🛡 Пересылка не отправлена в ИИ.", p)
                return
            self.generate(cid, p, m["date"], raw)
            return
        recent = p["sent"] >= s["away"] and now-p["sent"] < s["pause"]
        if s["mode"] == "script":
            answer = self.script(cid, p, raw.lower(), recent)
            if answer is not None:
                self.deliver(cid, p, answer)
                return
        if recent:
            self.outcome("⏳ Повтор возможен с " + self.stamp(p["sent"]+s["pause"]), p)
            return
        invite = ai and not p.get("ai_ok") and not p.get("ai_declined")
        answer = s["text"] + ("\n\n" + INVITE if invite else "")
        if self.deliver(cid, p, answer) and invite:
            p["ai_asked"] = now

    def script(self, cid, p, text, recent):
        now, s = self.now(), self.s
        urgent = bool(re.search(r"\b(срочно|срочная|срочный|срочное|срочняк)\b", text))
        if urgent and not re.search(r"\bне\s+сроч", text) and now-p["urgent"] >= 3600:
            p["urgent"] = now
            self.v.save()
            notified = False
            if len(s["alerts"]) < 6:
                s["alerts"].append(now)
                try:
                    self.api.call("sendMessage", chat_id=self.owner,
                                  text=f"🔔 {p['name']} • отметка «срочно». Загляни в личный чат.",
                                  protect_content=True, reply_markup={"inline_keyboard": [[
                                      {"text": "Открыть в меню", "callback_data": "p:"+cid}]]})
                    notified = True
                except ApiError:
                    pass
            ans = ("Отправил Диме уведомление. " if notified else "") + "Если дело не терпит, лучше позвони ему напрямую."
            if not recent:
                ans = s["text"] + "\n\n" + ans
            p["intent"] = "important"
        elif not recent:
            p["intent"] = "first"
            ans = s["text"]
            if s["dialogue"]:
                ans += "\n\nЕсли важно, напиши «срочно»."
        elif (p["intent"] == "first" and now-p["sent"] >= 10
              and re.search(r"\b(когда|позвони|перезвони|набери|во сколько)\b", text)):
            p["intent"] = "follow"
            ans = ("В какое время удобно созвониться? Оставь время в этом чате для Димы."
                   if re.search(r"позвони|перезвони|набери", text)
                   else "Пока не знаю, когда Дима освободится. Напиши, пожалуйста, к какому времени нужен ответ.")
        elif (p["intent"] == "follow" and now-p["sent"] >= 5
              and re.search(r"\b(сегодня|завтра|вечером|утром|после обеда|через час|(?:[01]?\d|2[0-3])(?:[:.]\d\d)?)\b", text)):
            p["intent"] = "done"
            ans = "Спасибо, время есть в чате. Дима сам подтвердит, когда сможет."
        else:
            return
        return ans

    def generate(self, cid, p, date, question):
        s = self.s
        if cid in self.tasks:
            job = self.tasks[cid]
            job["next"] = (job.get("next", "") + "\n" + question).strip()[-4096:]
            job["newest"] = date
            return
        if not self.ai.ready:
            return self.fallback(cid, p, "Нужны YANDEX_API_KEY и YANDEX_FOLDER_ID.")
        if s["used"] >= s["daily"]:
            return self.fallback(cid, p, "Достигнут дневной лимит ИИ.")
        if len(self.tasks) >= 3 or self.now() < self.cooldown:
            return self.fallback(cid, p, "Сервис ИИ занят. Попробуй позже.")
        s["used"] += 1
        self.outcome("🧠 ИИ готовит ответ.", p)
        self.v.save()
        history = self.memory.get(cid, (0, []))[1]
        future = self.pool.submit(self.ai.reply, question, history, s["style"], s["length"])
        self.tasks[cid] = dict(future=future, date=date, question=question)

    def fallback(self, cid, p, reason):
        self.s["ai_status"] = "⚠️ " + reason
        if not p.get("fallback") or self.now()-p["fallback"] >= 60:
            if self.deliver(cid, p, "ИИ сейчас недоступен.\n\n" + self.s["text"]):
                p["fallback"] = self.now()
                self.outcome("⚠️ Отправил запасной текст. " + reason, p)
        else:
            self.outcome("⚠️ " + reason + " Запасной текст уже отправлен.", p)

    def drain(self):
        """Only the polling thread may commit results or send them to Telegram."""
        self.cleanup()
        for cid, job in list(self.tasks.items()):
            if not job["future"].done():
                continue
            self.tasks.pop(cid)
            s = self.s
            p = s["chats"].get(cid)
            if not p or not p.get("ai_ok") or s["mode"] != "ai":
                continue
            reason = self.blocked(cid, p, job["date"])
            if reason:
                self.outcome(reason, p)
                continue
            try:
                ans = job["future"].result()
            except AIError as ex:
                self.cooldown = self.now() + 30
                self.fallback(cid, p, str(ex))
            except Exception:
                self.cooldown = self.now() + 30
                self.fallback(cid, p, "Сбой ИИ. Проверь подключение.")
            else:
                s["ai_status"] = "✅ ИИ ответил · " + self.stamp(self.now())
                if self.deliver(cid, p, ans, generated=True):
                    old = self.memory.get(cid, (0, []))[1]
                    self.memory[cid] = self.now(), (old + [(job["question"], ans)])[-3:]
                    if job.get("next") and len(s["rates"]) < 12:
                        self.generate(cid, p, job["newest"], job["next"])
            finally:
                self.v.save()

    def deliver(self, cid, p, ans, generated=False):
        s, now = self.s, self.now()
        ask = (s["history"] and not p["consent"] and (not p["asked"] or now-p["asked"] >= DAY))
        if ask:
            ans += (f"\n\nСогласен на историю у Димы на срок до {s['days']} дн.? "
                    "Текст, правки, отметки удаления, фото, голосовые и кружки. "
                    "Если да, отправь /agree. Без согласия история выключена. "
                    "/forget — удалить данные, /privacy — условия.")
        if not self.say(cid, ans, True, generated):
            return False
        p["sent"] = now
        if ask:
            p["asked"] = now
        s["delivered"] += 1
        self.outcome("✅ Ответ отправлен" + (" · ИИ" if generated else " · заготовка"), p)
        return True

    def say(self, cid, text, keep, generated=False):
        s = self.s
        if len(s["rates"]) >= 12:
            self.outcome("⏳ Лимит 12 отправок за минуту.", s["chats"].get(cid))
            return False
        s["rates"].append(self.now())
        params = {} if cid.startswith("d") else {"business_connection_id": s["conn"]}
        self.v.save()  # Checkpoint the update ID before the non-idempotent send.
        prefix = "🧠 ИИ-помощник Димы" if generated else "🤖 Автоответ Димы"
        try:
            result = self.api.call("sendMessage", chat_id=int(cid.removeprefix("d")),
                                   text=prefix + "\n\n" + text,
                                   link_preview_options={"is_disabled": True}, **params)
        except ApiError as ex:
            hint = {400:"проверь подключение и доступ к чату", 403:"боту запрещено писать",
                    429:"слишком частые отправки", 401:"проверь токен"}.get(ex.code, "проверь сеть")
            s["error"] = f"⚠️ Telegram {ex.code} · {hint} · {self.stamp(self.now())}"
            self.outcome(s["error"], s["chats"].get(cid))
            raise
        if keep and isinstance(result, dict) and eligible(result):
            self.record(cid, result, "Бот")
        return True
