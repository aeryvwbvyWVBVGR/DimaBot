"""Single-threaded Telegram state machine. AI calls and emoji edits run in workers."""
from concurrent.futures import ThreadPoolExecutor
from ai_client import Yandex, AIError, Ollama
from local_ai import compose
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from telegram_api import ApiError, MAX_FILE
from vault import DAY
from animations import Animator, COMMANDS
from wording import KINDS, PRIVACY, INVITE, AUTO_LABEL, AI_LABEL
from menu import Menu
from presence import Activity, Phone
from moderation import Moderation, COMMANDS as FILTER_COMMANDS

_URGENT = re.compile(r"\b(?:срочно+|срочн(?:ая|ый|ое|ые)|срочняк)\b", re.I)


def is_urgent(text):
    text = text.casefold().replace("ё","е").replace("\u200b","")
    return any(not re.search(r"\bне(?:\s+(?:очень|так|слишком|особо|прямо?))?\s*$", text[:m.start()])
               for m in _URGENT.finditer(text))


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


class Bot(Menu, Moderation, Activity):
    urgent_text = staticmethod(is_urgent)

    def __init__(self, api, vault, clock=time.time, ai=None, secretary=True):
        self.api = api
        self.v = vault
        self.s = vault.s
        self.owner, self.me = vault.who
        self.clock = clock
        self.phone = Phone(clock)
        self.phone_seq = 0
        self.secretary = secretary
        self.ai = ai if ai is not None else Yandex()
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="generation")
        self.ollama = Ollama()
        self.fx = Animator(api)
        self.deferred = []
        self.sandbox = []
        self.demo_until = 0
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
                          last=self.now(), snooze=0, template_at=0, urgent=0)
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
                    self.fx.cancel(s["conn"], int(cid), set(d["message_ids"]))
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
        self.update_delete_right((b.get("rights") or {}).get("can_delete_all_messages"))
        s["reply"] = bool((b.get("rights") or {}).get("can_reply", b.get("can_reply", False)))
        if not s["reply"]:
            self.fx.cancel(b["id"])
            if s["route"] == "profile":
                self.stop()
            self.outcome("🔒 Telegram не дал право отвечать. Проверь доступ к профилю.")

    def disconnect(self):
        self.fx.cancel(self.s["conn"])
        for cid in list(self.s["chats"]):
            if not cid.startswith("d"):
                self.forget(cid)
        self.s.update(conn="", reply=False, can_delete=False, delete_wait=0)
        if self.s["route"] != "direct":
            self.stop()
            self.s.update(history=False, scope="selected")
        self.outcome("🔌 Профиль отключён. Подключи его заново в Telegram.")

    def stop(self):
        self.s.update(away=0, until=0)
        self.reset_context()

    def forget(self, cid):
        if not cid.startswith("d"):
            self.fx.cancel(self.s["conn"], int(cid))
        self.reset_context(cid)
        self.v.forget(cid)

    def reset_context(self, cid=None):
        self.deferred = [job for job in self.deferred if cid is not None and job["cid"] != cid]
        keys = set(self.tasks) | set(self.memory) if cid is None else {cid}
        for key in keys:
            self.memory.pop(key, None)
            job = self.tasks.pop(key, None)
            if job:
                job["future"].cancel()

    def cleanup(self):
        self.sync_phone()
        now = self.now()
        self.v.prune(now)
        if self.demo_until <= now:
            self.sandbox.clear()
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

    def blocked(self, cid, p, date, urgent=False):
        s, now = self.s, self.now()
        if not self.route_matches(cid):
            return "📍 Этот канал выключен. Открой «Где отвечать»."
        if not cid.startswith("d") and not (s["conn"] and s["reply"]):
            return "🔒 Нет права отвечать. Проверь подключение профиля."
        if p.get("filter_since"):
            return "🔇 Включено автоудаление входящих."
        if p.get("optout"):
            return "🔕 Собеседник отказался от автоответов."
        if p["mute"] or (s["scope"] != "all" and not p["allow"]):
            return "🚫 Чат исключён." if p["mute"] else "👥 Чат не выбран."
        if not s["away"]:
            return "⏸ Автоответы выключены. Нажми «Включить»."
        if not -20 <= now - date <= 180 or date < s["away"]:
            return "🕓 Старое сообщение. Жду новое."
        if date < s["resume_at"] or (date < s["activity_until"] <= now):
            return "⏸ Сообщение получено во время общей паузы."
        if not urgent and (note := self.active_note()):
            return note
        if not self.scheduled():
            return "🗓 Сейчас вне расписания."
        if p["snooze"] > now and not urgent:
            return "✋ Ты ответил сам. Пауза до " + self.stamp(p["snooze"])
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
        if "users_shared" in m:
            return
        cid = "d" + str(uid)
        cmd = (m.get("text") or "").strip().split(" ", 1)[0].split("@")[0].lower()
        if not edit and cmd.startswith("/") and (m.get("forward_origin") or m.get("external_reply")):
            return
        if not edit and cmd in ("/forget", "/privacy", "/start", "/help"):
            if cmd == "/forget":
                self.forget(cid)
                self.forget(str(uid))
                body = "🧹 Твои локальные данные удалены."
            else:
                body = PRIVACY
                if cmd == "/start":
                    body = "👋 Привет! Отправь вопрос обычным сообщением. Автоответ зависит от настроек Димы.\n\n" + body
            if not self.active_note():
                self.api.call("sendMessage", chat_id=uid, text=body, _allow=lambda: not self.active_note())
            return
        if not self.route_matches(cid) and cid not in self.s["chats"] and cmd not in {"/quiet","/noai","/stop"}:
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
        if not outgoing and self.filter_incoming(cid, m, edit):
            return
        self.handle(m, edit, cid, outgoing)

    def animate(self, name, chat_id, connection="", source_id=None):
        self.v.save()  # Never replay a command after restarting mid-animation.
        try:
            self.fx.start(name, chat_id, connection, source_id)
        except ApiError as ex:
            note = f"🎬 Telegram {ex.code}. Не удалось запустить анимацию."
            if connection:
                note += " Проверь доступ к чату и входящие за последние 24 часа."
            self.s["error"] = note
            self.outcome(note)
            if connection:
                self.api.call("sendMessage", chat_id=self.owner, text=note, protect_content=True)
            else:
                self.show("animations", note=note)

    def handle(self, m, edit, cid, outgoing):
        if any(m.get(k) for k in ("sender_business_bot", "is_from_offline", "via_bot", "is_automatic_forward")):
            return
        if outgoing and edit and self.fx.observe_edit(self.s["conn"], int(cid), m):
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
        if cmd in FILTER_COMMANDS:
            if (outgoing and not edit and raw.lower() == cmd and eligible(m)
                    and -20 <= now-m.get("date", 0) <= 60 and not m.get("edit_date")):
                self.filter_command(cid, m, cmd == "/mute", label(m["chat"]))
            return
        # Only a command typed by the owner can start an effect. It neither
        # snoozes the auto-responder nor enters chat history or the AI context.
        effect = COMMANDS.get(raw.lower())
        if effect or cmd in COMMANDS:
            if (effect and outgoing and not edit and fresh and eligible(m)
                    and now - m["date"] <= 60 and not m.get("edit_date")
                    and not m.get("forward_origin") and not m.get("external_reply")):
                self.animate(effect, int(cid), s["conn"], m["message_id"])
            return
        if outgoing:
            self.mark_activity(m.get("edit_date" if edit else "date", 0))
        manual = 0 if s["online_hold"] or (self.phone.enabled and s["phone_open"]) else s["manual"]
        if not outgoing and not edit and cmd == "/forget":
            self.forget(cid)
            if fresh:
                self.say(cid, "Локальные данные этого чата удалены.", False)
            return
        if not outgoing and not edit and cmd in {"/quiet", "/noai", "/stop"}:
            self.reset_context(cid)
            p = s["chats"].get(cid)
            if p is None:
                p = self.chat(cid)
            if p:
                p.update(ai_ok=0, ai_asked=0, ai_declined=True)
                if cmd != "/noai":
                    p["optout"] = True
                    if not cid.startswith("d"):
                        self.fx.cancel(s["conn"], int(cid))
            if fresh:
                self.say(cid, ("ИИ отключён. Снова включить — /ai." if cmd == "/noai" else
                               "Автоответы остановлены. Вернуть их можно через /resume."), False)
            return
        if edit or outgoing:
            self.reset_context(cid)
        if not eligible(m):
            if outgoing and not edit and cid in s["chats"] and manual:
                s["chats"][cid]["snooze"] = m["date"] + manual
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
            if manual:
                p["snooze"] = m["date"] + manual
            return
        if cmd == "/resume" and fresh:
            p.update(optout=False)
            self.say(cid, "Отказ снят. Ответы зависят от настроек Димы.", False)
            return
        if cmd in {"/agree", "/privacy"}:
            if not fresh or p["mute"]:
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
        urgent = (not cmd and not m.get("forward_origin") and not m.get("external_reply")
                  and is_urgent(raw or m.get("caption", "")))
        reason = self.blocked(cid, p, m["date"], urgent)
        if reason:
            self.outcome(reason, p)
            return
        # A series lasts until the *last* incoming message is followed by silence.
        # Menu views, owner messages and edits must not move this timestamp.
        if (not cmd or cmd == "/ai") and self.template_active(p):
            p["template_at"] = now
        # Escalation is independent of the last template, AI jobs and cooldowns.
        if urgent:
            self.urgent(cid, p, m["date"])
            return
        mode = s["mode"]
        if cmd == "/ai" and is_urgent(tail):
            self.urgent(cid,p,m["date"])
            return
        if cmd == "/ai" and mode in {"local","script","ollama"}:
            p.update(ai_declined=False)
            raw = tail.strip()
            if not raw:
                self.say(cid, "🧠 Можно писать обычным текстом. Отключить ИИ — /noai.", False)
                return
        elif cmd == "/ai" and mode == "ai":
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
        if mode == "fixed" or p.get("ai_declined"):
            self.send_template(cid, p)
            return
        if mode == "script" and not cmd and not self.waiting(cid) and not self.template_active(p):
            self.send_template(cid, p, "\n\nЕсли важно, напиши «срочно».")
            return
        if not raw or m.get("forward_origin") or m.get("external_reply"):
            self.deliver(cid, p, "Могу ответить на текст. Напиши свой вопрос сообщением.")
            return
        if mode == "ai" and not p.get("ai_ok"):
            if not p.get("ai_asked") or now-p["ai_asked"] >= DAY:
                self.deliver(cid,p,s["text"]+"\n\n"+INVITE,marker="ai_asked")
            else:
                # No cloud access or saved conversational memory before consent.
                self.local_answer(cid, p, raw, remember=False)
            return
        self.turn(cid, p, m["date"], raw)

    def template_active(self, p):
        at, gap = p.get("template_at", 0), self.s["pause"]
        return bool(at and at >= self.s["away"] and (not gap or self.now()-at < gap))

    def send_template(self, cid, p, extra=""):
        if self.template_active(p):
            gap = self.s["pause"]
            detail = ("Следующий ответ возможен после " + self.stamp(p["template_at"] + gap)
                      + ", если в чате будет тихо." if gap else "Включён режим «Один раз».")
            self.outcome("💬 Уже ответил в этом чате. " + detail, p)
            return False
        if (self.waiting(cid) or {}).get("marker") == "template_at":
            self.outcome("⏳ Заготовка уже в очереди. Жду разрешения Telegram.", p)
            return False
        return self.deliver(cid, p, self.s["text"] + extra, marker="template_at")

    def waiting(self, cid):
        return next((j for j in self.deferred if j["cid"]==cid
                     and j["kind"]=="message" and not j["urgent"]), None)

    def turn(self, cid, p, date, question):
        waiting = self.waiting(cid) or self.tasks.get(cid)
        if waiting:
            waiting["next"].append((date, question))
        elif self.s["mode"] in {"ai","ollama"}:
            self.generate(cid,p,date,question)
        else:
            self.local_answer(cid,p,question)

    def advance(self, cid, p, pending):
        """Keep per-chat order even when delivery of a previous reply was deferred."""
        for n,(date,question) in enumerate(pending):
            waiting = self.waiting(cid) or self.tasks.get(cid)
            if waiting:
                waiting["next"].extend(pending[n:])
                break
            if not self.blocked(cid,p,date) and not p.get("ai_declined"):
                try:
                    self.turn(cid,p,date,question)
                except ApiError:
                    # A failed send is already recorded and must not discard later turns.
                    continue

    def notify(self, cid, p):
        self.api.call("sendMessage", chat_id=self.owner,
                      text=f"🚨 Срочное сообщение\n\n{p['name']} · " +
                           ("личка бота" if cid.startswith("d") else "твой профиль") +
                           "\n" + self.stamp(self.now()),
                      protect_content=True, reply_markup={"inline_keyboard":[[
                          {"text":"💬 Карточка чата", "callback_data":"p:"+cid}]]})
        p["urgent"] = self.now()
        self.s["alerts"].append(p["urgent"])

    def urgent(self, cid, p, date):
        self.v.save()
        try:
            self.notify(cid,p)
        except ApiError as ex:
            if self.retry_later(ex, cid, "alert", date):
                answer = "Telegram просит подождать. Повторю попытку уведомить Диму."
            else:
                answer = "Не смог подтвердить доставку уведомления Диме. Лучше позвони ему напрямую."
                self.s["error"] = f"🚨 Уведомление владельцу · Telegram {ex.code} · {self.stamp(self.now())}"
        else:
            answer = "🔔 Отправил Диме уведомление. Если дело не терпит, лучше позвони ему напрямую."
        if note := self.active_note():
            self.outcome(note, p)
            return
        self.deliver(cid,p,answer,urgent=True)

    def remember(self, cid, question, answer):
        old = self.memory.get(cid, (0, []))[1]
        self.memory[cid] = self.now(), (old + [(question[:4096],answer)])[-3:]

    def local_answer(self, cid, p, question, reason="", remember=True):
        s = self.s
        history = self.memory.get(cid,(0,[]))[1] if remember else []
        try:
            answer = compose(question,history,s["style"],s["length"])
            if not answer.strip():
                raise ValueError()
        except Exception:
            s["ai_status"] = "⚠️ Ошибка простого ИИ. Использован запасной текст."
            return self.send_template(cid, p)
        if reason:
            s["ai_status"] = "⚠️ " + reason + " Ответил простой ИИ."
            answer = "Облачный ИИ недоступен. " + answer if s["mode"]=="ai" else answer
        else:
            s["ai_status"] = "✅ Простой ИИ · " + self.stamp(self.now())
        self.deliver(cid,p,answer,generated=True,question=question if remember else None)

    def generate(self, cid, p, date, question):
        s = self.s
        cloud = s["mode"] == "ai"
        provider = self.ai if cloud else self.ollama
        if not provider.ready:
            return self.local_answer(cid,p,question,"Проверь настройки модели.")
        if cloud and s["used"] >= s["daily"]:
            return self.local_answer(cid,p,question,"Достигнут дневной лимит Яндекса.")
        if len(self.tasks) >= 3 or self.now() < self.cooldown:
            return self.local_answer(cid,p,question,"Модель временно занята.")
        if cloud:
            s["used"] += 1
        self.outcome("🧠 ИИ готовит ответ.", p)
        self.v.save()
        history = self.memory.get(cid,(0,[]))[1]
        future = self.pool.submit(provider.reply,question,history,s["style"],s["length"])
        self.tasks[cid] = dict(future=future, date=date, question=question, next=[], started=self.now())

    def drain(self):
        """Apply generation results and Telegram retries only on the polling thread."""
        self.cleanup()
        self.retry_due()
        for cid, job in list(self.tasks.items()):
            if not job["future"].done() and self.now()-job["started"] < 16:
                continue
            self.tasks.pop(cid)
            s = self.s
            p = s["chats"].get(cid)
            if (not p or p.get("ai_declined") or s["mode"] not in {"ai","ollama"}
                    or (s["mode"]=="ai" and not p.get("ai_ok"))):
                continue
            reason = self.blocked(cid,p,job["date"])
            if reason:
                self.outcome(reason,p)
                continue
            try:
                self.finish_generation(cid,p,job)
            except ApiError:
                # A timeout may already have delivered. Do not retry it.
                pass
            finally:
                self.advance(cid,p,job["next"])
                self.v.save()

    def finish_generation(self, cid, p, job):
        s = self.s
        try:
            ans = job["future"].result(timeout=0)
            if not isinstance(ans,str) or not ans.strip():
                raise AIError("Пустой ответ модели.")
        except Exception as ex:
            job["future"].cancel()
            self.cooldown = self.now()+30
            reason = str(ex) if isinstance(ex,AIError) else "Сбой или тайм-аут модели."
            self.local_answer(cid,p,job["question"],reason)
        else:
            s["ai_status"] = "✅ ИИ ответил · " + self.stamp(self.now())
            self.deliver(cid,p,ans,generated=True,date=job["date"],question=job["question"])

    def retry_later(self, ex, cid, kind, date, attempt=0, **payload):
        """Only retry an explicit rejection. A lost response might mean delivery."""
        if ex.code != 429 or attempt >= 2:
            return False
        due = self.now() + max(1,ex.retry_after or 2**attempt)
        if due-date > 180:
            return False
        self.deferred.append(dict(cid=cid, kind=kind, date=date, attempt=attempt+1, due=due, next=[], **payload))
        self.outcome("⏳ Telegram попросил паузу. Ответ в очереди.",self.s["chats"].get(cid))
        return True

    def retry_due(self):
        for job in list(self.deferred):
            if job["due"] > self.now():
                continue
            self.deferred.remove(job)
            cid = job["cid"]
            p = self.s["chats"].get(cid)
            if not p:
                continue
            urgent = job["kind"]=="alert" or job.get("urgent",False)
            reason = self.blocked(cid,p,job["date"],urgent)
            if reason:
                self.outcome(reason,p)
                continue
            try:
                if job["kind"]=="alert":
                    self.notify(cid,p)
                    self.outcome("✅ Срочное уведомление отправлено.",p)
                else:
                    self.deliver(cid,p,job["text"],job["generated"],urgent,
                                 job["date"],job["attempt"],job.get("question"),job.get("marker"))
            except ApiError as ex:
                if job["kind"]!="alert" or not self.retry_later(ex,cid,"alert",job["date"],job["attempt"]):
                    self.outcome(f"⚠️ Повторная отправка · Telegram {ex.code}",p)
            finally:
                self.advance(cid,p,job["next"])
                self.v.save()

    def deliver(self, cid, p, ans, generated=False, urgent=False, date=None, attempt=0,
                question=None, marker=None):
        s, now = self.s, self.now()
        ask = (not urgent and s["history"] and not p["consent"] and (not p["asked"] or now-p["asked"]>=DAY))
        body = ans
        if ask:
            body += (f"\n\nСогласен на историю у Димы на срок до {s['days']} дн.? "
                     "Текст, правки, отметки удаления, фото, голосовые и кружки. "
                     "Если да, отправь /agree. Без согласия история выключена. "
                     "/forget — удалить данные, /privacy — условия.")
        try:
            if not self.say(cid,body,True,generated):
                return False
        except ApiError as ex:
            if self.retry_later(ex,cid,"message",date or now,attempt,
                                text=ans,generated=generated,urgent=urgent,question=question,marker=marker):
                return False
            raise
        if question is not None:
            self.remember(cid,question,ans)
        if marker:
            p[marker] = now
        if ask:
            p["asked"] = now
        s["delivered"] += 1
        what = "срочно" if urgent else ("ИИ" if generated else "заготовка")
        self.outcome("✅ Ответ отправлен · "+what,p)
        return True

    def say(self, cid, text, keep, generated=False):
        s = self.s
        if note := self.active_note():
            self.outcome(note, s["chats"].get(cid))
            return False
        params = {} if cid.startswith("d") else {"business_connection_id": s["conn"]}
        if self.phone.enabled:
            params["_allow"] = lambda: not self.active_note()
        self.v.save()  # Checkpoint the update ID before the non-idempotent send.
        prefix = AI_LABEL if generated else AUTO_LABEL
        try:
            result = self.api.call("sendMessage", chat_id=int(cid.removeprefix("d")),
                                   text=prefix + "\n\n" + text,
                                   entities=[dict(type="bold", offset=0,
                                                  length=len(prefix.encode("utf-16-le"))//2)],
                                   link_preview_options={"is_disabled": True}, **params)
        except ApiError as ex:
            hint = {400:"проверь подключение и доступ к чату", 403:"боту запрещено писать",
                    429:"слишком частые отправки", 401:"проверь токен"}.get(ex.code, "проверь сеть")
            s["error"] = f"⚠️ Telegram {ex.code} · {hint} · {self.stamp(self.now())}"
            self.outcome(s["error"], s["chats"].get(cid))
            raise
        if result is False:
            self.outcome("📱 Ответ отменён по сигналу телефона.", s["chats"].get(cid))
            return False
        if keep and isinstance(result, dict) and eligible(result):
            self.record(cid, result, "Бот")
        return True
