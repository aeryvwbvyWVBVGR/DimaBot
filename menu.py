"""Private, owner-only controls. Only short action codes enter callback_data."""
import re
from html import escape
from unicodedata import east_asian_width
from secrets import token_hex

from ai_client import AIError
from animations import COMMANDS, LABELS
from picker import Picker, CANCEL, valid_id
from presence import PAUSES
from callmebot import owner_name
from wording import AI_LABEL, AUTO_LABEL, with_hint
from local_ai import compose
from telegram_api import ApiError
from wording import (BREAKS, CATEGORIES, INTERVALS, KINDS, LENGTHS, MODES, PRESETS,
                     INVITE, PRIVACY, ROUTES, STYLES, TEMPLATES, TIMERS)


def b(text, data):
    if len(data.encode()) > 64:
        raise ValueError("Слишком длинная команда")
    return {"text": text, "callback_data": data}


def nav(page="home"):
    return [[b("🏠 В меню", "home")]] if page == "home" else [
        [b("‹ Назад", page), b("🏠 В меню", "home")]]


def grid(items, width=2):
    return [items[i:i+width] for i in range(0, len(items), width)]


def options(values, value, action, width=2):
    return grid([b(("✓ " if k == value else "") + v, f"{action}:{k}")
                 for k, v in values.items()], width)


def yn(value):
    return "вкл" if value else "выкл"


def channel(cid):
    return "🤖 Бот" if cid.startswith("d") else "👤 Профиль"


def width(text):
    return sum(2 if east_asian_width(c) in "WF" or c in "MWЖШЩЮЫФшщжю—" else 1
               for c in text if c not in "\ufe0f\u200d")


def compact(rows):
    # Telegram gives buttons sharing a row equal widths, even for long names.
    result = []
    for row in rows:
        for button in row:
            text = button["text"]
            if width(text) > 31:
                while width(text) > 30:
                    text = text[:-1]
                button["text"] = text.rstrip()+"…"
        if len(row) == 2 and any(width(b["text"]) > 16 for b in row):
            result.extend([[b] for b in row])
        else:
            result.append(row)
    return result


class Menu(Picker):
    def control(self, m):
        if (m.get("chat", {}).get("type") != "private" or m.get("business_connection_id")
                or m.get("chat", {}).get("id") != self.owner
                or m.get("from", {}).get("id") != self.owner):
            return
        if "users_shared" in m:
            return self.shared_users(m)
        text = m.get("text", "").strip()
        if text.lower() in {"/online", "/offline", "/presence"}:
            if (not any(m.get(k) for k in ("forward_origin", "external_reply", "via_bot", "edit_date"))
                    and -20 <= self.now()-m.get("date", 0) <= 180):
                return self.show(text.lower()[1:])
            return
        if text == CANCEL and self.s.get("picker_open"):
            return self.show("audience", note="Изменений нет.")
        if text.lower() in COMMANDS:
            if (not any(m.get(k) for k in ("forward_origin","external_reply","via_bot","edit_date"))
                    and -20 <= self.now()-m.get("date", 0) <= 60):
                return self.animate(COMMANDS[text.lower()], self.owner)
            return
        match = re.fullmatch(r"/start(?:@\w+)? bizChat([1-9]\d{0,15})", text)
        if match and valid_id(match[1], self.owner, self.me) and self.chat(match[1]):
            return self.show("p:"+match[1])
        cmd = text.split(" ", 1)[0].split("@")[0]
        if (m.get("forward_origin") or m.get("external_reply")) and cmd.startswith("/"):
            if not self.s["form"] or self.s["form"]["step"] != "add":
                return
            cmd = ""
        if cmd == "/stop":
            self.stop()
            return self.show("home", note="⏸ Ответы выключены. История управляется отдельно.")
        pages = {"/animations":"animations", "/mute":"chats:0", "/unmute":"chats:0", "/add":"add", "/people":"pick",
                 "/forget":"purge", "/privacy":"privacy", "/preview":"preview",
                 "/menu":"home", "/start":"home", "/cancel":"home", "/status":"refresh",
                 "/settings":"settings", "/alerts":"alerts", "/calltest":"calltest",
                 "/help":"link", "/test":"demo", "/free":"free"}
        if cmd in pages:
            return self.show(pages[cmd])
        form = self.s["form"]
        if not form or form["until"] <= self.now():
            return self.show("home")
        step = form["step"]
        if step == "pick":
            return self.show("add", note="Для ручного выбора перешли сообщение или введи ID.")
        if step == "demo":
            if not text:
                return self.show("demo",note="Для теста напиши текстовое сообщение.")
            return self.try_local(text)
        if step == "type":
            if not 1 <= len(text) <= 900 or text.startswith("/"):
                return self.show("type", note="⚠️ Нужен обычный текст от 1 до 900 знаков.")
            self.draft(text)
            return self.show("review")
        if step == "add":
            origin = m.get("forward_origin") or {}
            person = origin.get("sender_user") if origin.get("type") == "user" else None
            if origin and (not person or person.get("is_bot")):
                return self.show("add", note="🔒 Автор скрыт или это бот. Введи числовой ID.")
            uid = str(person["id"]) if person else text
            if not valid_id(uid, self.owner, self.me):
                return self.show("add", note="⚠️ Введи Telegram ID другого человека.")
            if self.s["route"] == "both":
                return self.show("which:"+uid)
            return self.show("new:"+("d" if self.s["route"] == "direct" else "")+uid)
        if step == "hours":
            value = re.sub(r"\s", "", text.replace("–","-").replace("—","-"))
            hhmm = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
            if not re.fullmatch(hhmm+"-"+hhmm, value) or value[:5] == value[-5:]:
                return self.show("hours", note="⚠️ Укажи разное время начала и конца, например 22:00–08:00.")
            self.s["schedule"] = value
            return self.show("schedule", note="✅ Часы сохранены.")
        return self.show("home")

    def try_local(self, text):
        s = self.s
        if self.urgent_text(text):
            answer = "🔔 В обычном диалоге я бы уведомил Диму. В тесте уведомление не отправляется."
        else:
            answer = compose(text,self.sandbox,s["style"],s["length"])
            self.sandbox = (self.sandbox + [(text,answer)])[-3:]
        self.demo_until = self.now()+600
        s["form"] = dict(step="demo",until=self.demo_until)
        return self.render(None, "🧪 Тест ИИ\n"+(AUTO_LABEL if self.urgent_text(text) else AI_LABEL)+"\n\n"+answer+"\n\nМожно продолжать разговор.",
                           [[b("🔄 Начать заново","demo"), b("🏠 Завершить","home")]])

    def callback(self, q):
        m, cmd = q.get("message", {}), q.get("data", "")
        if (q.get("from", {}).get("id") != self.owner or m.get("chat", {}).get("id") != self.owner
                or m["chat"].get("type") != "private" or m.get("business_connection_id")
                or not m.get("message_id")):
            return
        ack = cmd.startswith("here:")
        if ack:
            summary = self.acknowledge(cmd[5:])
        try:
            toast = ({"text":"Напоминания остановлены" if summary else "Эта тревога уже закрыта."}
                     if ack else {})
            self.api.call("answerCallbackQuery", callback_query_id=q["id"], **toast)
        except ApiError:
            pass
        if ack:
            if summary:
                until = self.stamp(self.s["standby_until"])
                self.render(m["message_id"], "✅ Ты на связи\n" + summary +
                            "\n\nНапоминания остановлены. Жду твоих сообщений до " + until +
                            ". Каждая твоя реплика в подключённой личке продлевает паузу. "
                            "Остальные настройки сохраняются.",
                            [[b("👥 Мои чаты","chats:0"), b("🟢 Пауза","presence")]] + nav())
            return
        self.show(cmd, m["message_id"])

    def render(self, mid, text, rows, note=""):
        self.v.save()
        title, _, rest = text.partition("\n")
        html = "<b>" + escape(title) + "</b>"
        if note:
            html += "\n\n" + escape(note)
        if rest:
            html += "\n\n" + escape(rest.lstrip("\n"))
        payload = dict(chat_id=self.owner, text=html, parse_mode="HTML",
                       reply_markup={"inline_keyboard": compact(rows)}, link_preview_options={"is_disabled":True})
        if mid:
            try:
                self.api.call("editMessageText", message_id=mid, **payload)
                return
            except ApiError as ex:
                if ex.unchanged:
                    return
                if ex.code != 400:
                    raise
        self.api.call("sendMessage", protect_content=True, **payload)

    def draft(self, value):
        self.s["form"] = dict(step="review", value=value, until=self.now()+600, nonce=token_hex(4))

    def audience_count(self, direct_only=False):
        return sum(1 for cid,p in self.s["chats"].items() if self.route_matches(cid)
                   and (not direct_only or cid.startswith("d")) and p["allow"] and not p["mute"] and not p.get("filter_since") and not p.get("optout"))

    def connection_label(self):
        if self.s["reply"] and self.s["conn"]:
            return "🟢 Профиль подключён"
        if not self.secretary:
            return "⚠️ Включи Secretary Mode в @BotFather"
        if not self.s["conn"]:
            return "🟡 Жду подключения профиля"
        return "🔒 Нет права отвечать"

    def refresh(self):
        try:
            self.secretary = bool(self.api.call("getMe").get("can_connect_to_business"))
            if self.s["conn"]:
                self.connection(self.api.call("getBusinessConnection", business_connection_id=self.s["conn"]))
        except ApiError as ex:
            return f"⚠️ Telegram {ex.code}. Не удалось обновить права, показаны последние данные."
        return "🔄 Проверено " + self.stamp(self.now())

    def start_answers(self, mid):
        s, now = self.s, self.now()
        if s["route"] == "profile" and not s["reply"] and (s["conn"] or not self.secretary):
            return self.show("link", mid, "🔒 Сначала дай боту право отвечать или выбери чат с ботом.")
        if s["scope"] == "selected" and not self.audience_count():
            return self.show("audience", mid, "👥 Выбери хотя бы один чат или нажми «Всем».")
        if not s["away"]:
            s["away"] = now
            s["until"] = now+s["timer"] if s["timer"] else 0
            for p in s["chats"].values():
                p.update(template_at=0, hint_at=0)
        return self.show("home", mid, "✅ Жду новые сообщения.")

    def switch(self, arg):
        s = self.s
        if arg != s["mode"]:
            self.reset_context()
            self.cooldown = 0
            s["ai_status"] = ""
            for p in s["chats"].values():
                p.update(template_at=0,hint_at=0,ai_ok=0,ai_asked=0)
        s.update(mode=arg,dialogue=arg=="script")

    def show(self, cmd, mid=None, note=""):
        s, now = self.s, self.now()
        bits = cmd.split(":")
        page, arg = bits[0], bits[1] if len(bits)>1 else ""
        if page == "fx":
            if arg in {*LABELS, "stopfx"}:
                return self.animate(arg, self.owner)
            return self.show("animations", mid, "Обновил список эффектов.")
        if page == "closemedia":
            if mid:
                self.api.call("deleteMessage", chat_id=self.owner, message_id=mid)
            return
        if page == "applypick":
            return self.apply_picker(bits, mid)
        if page == "save" and s["form"] and arg != s["form"].get("nonce"):
            return
        if page == "dial":
            form = s["form"] or {}
            if (not mid or form.get("step") != "calltest" or form["until"] <= now
                    or form["nonce"] != arg or form["owner_name"] != s["call_name"]):
                return self.show("alerts", mid, "⌛ Проверка уже завершена или устарела. Для новой открой /calltest.")
            s["form"] = None
            if reason := self.test_block():
                return self.show("alerts", mid, reason)
            self.start_call(test=True)
            return self.show("alerts", mid, "🧪 Проверяю звонок. Пришлю результат отдельным сообщением.")
        if s.get("picker_open"):
            mid = self.hide_picker() or mid
        self.sandbox.clear()
        if page == "filteron":
            form = s["form"] or {}
            if (form.get("step") == "filter" and form["until"] > now and form["cid"] == arg
                    and form["conn"] == s["conn"] and len(bits) == 3 and form["nonce"] == bits[2]):
                s["form"] = None
                return self.show("p:"+arg, mid, self.set_filter(arg, True))
            return self.show("chats:0", mid, "⌛ Подтверждение устарело. Открой карточку заново.")
        if page not in ("review", "save", "picked"):
            s["form"] = None
        if page == "pick":
            return self.open_picker(mid)
        if page == "callon":
            try:
                name = owner_name(self.api, self.owner)
            except ApiError:
                name = ""
            if not name:
                return self.show("calls", mid, "Не удалось проверить твой @username. Укажи его в профиле Telegram и повтори.")
            s.update(call_name=name.casefold(), call_status="")
            page, note = "alerts", "📞 Звонки включены со следующего срочного обращения."
        if page == "calloff":
            self.cancel_call()
            s.update(call_name="", call_status="", test_status="")
            if s["alarm"]:
                s["alarm"]["call_at"] = 0
            page, note = "alerts", "🔕 Звонки выключены. Напоминания останутся."
        if page in {"online", "offline"}:
            self.hold_answers(page == "online")
            note = ("⏸ Бот молчит во всех чатах до /offline." if page == "online" else
                    "✅ Общая пауза снята. Выключатель, расписание и личные паузы сохранены.")
            page = "presence"
        if page == "activity" and arg.isdecimal() and int(arg) in PAUSES:
            s["activity_pause"] = int(arg)
            s["activity_until"] = min(s["activity_until"], now+int(arg)) if int(arg) else 0
            page, note = "presence", "✅ Интервал после твоих сообщений сохранён."
        if page == "refresh":
            note, page = self.refresh(), "status"
        if page == "away":
            return self.start_answers(mid)
        if page == "back":
            self.stop()
            note, page = "⏸ Автоответы остановлены.", "home"
        if page in {"all", "selected", "route"}:
            key, choice = ("route", arg) if page == "route" else ("scope", page)
            if key == "route" and choice not in ROUTES:
                return self.show("routes", mid)
            if s[key] != choice and s["away"] and (key == "route" or choice == "all") and bits[-1] != "ok":
                return self.render(mid, "👥 Подтвердить изменение?\n\nАвтоответы уже включены. "
                                   "Новое правило сразу начнёт действовать для доступных чатов.",
                                   [[b("✅ Применить", cmd+":ok")]]+nav("audience"))
            if s[key] != choice:
                self.reset_context()
                s[key] = choice
                note = "✅ Правило сохранено."
            page = "audience"
        if page == "toggle":  # Keyboards from the previous release
            page, arg = "mode", "fixed" if s["dialogue"] else "script"
        if page == "free":
            self.switch("local")
            return self.start_answers(mid)
        if page == "mode" and arg in MODES:
            if arg == "ai" and not self.ai.ready:
                return self.show("cloud",mid,"🔑 Сначала укажи ключ и каталог. Режим не изменён.")
            if arg=="ollama" and not self.ollama.ready:
                return self.show("ai",mid,"Модель Ollama не установлена.")
            self.switch(arg)
            note, page = "✅ Выбрано · " + MODES[arg], "home"
        choices = {"interval":("pause", INTERVALS, "limits"), "manual":("manual", BREAKS, "manuals"),
                   "timer":("timer", TIMERS, "schedule"), "tone":("style", STYLES, "ai"),
                   "size":("length", LENGTHS, "ai"), "budget":("daily", {10,25,50,100,200}, "cloud")}
        if page in choices:
            key, values, page = choices[page]
            v = int(arg) if arg.isdecimal() else arg
            if v in values:
                s[key] = v
                if key == "manual":
                    for p in s["chats"].values():
                        p["snooze"] = min(p["snooze"], now+v) if v else 0
                if key == "timer":
                    s["until"] = now+v if s["away"] and v else 0
                note = "✅ Сохранено."
        if page == "pause":
            page = "limits"
        if page == "continuous":
            return self.render(mid,"🟢 Без пауз и расписания?\nВыключу таймер, расписание и паузы после твоих сообщений. "
                               "Защита от повторов, ручная пауза /online и сигнал iPhone сохранятся.",
                               [[b("Да, снять паузы","continuous_ok")]]+nav("settings"))
        if page == "continuous_ok":
            s.update(manual=0,timer=0,until=0,schedule="",activity_pause=0,activity_until=0)
            for peer in s["chats"].values():
                peer.update(snooze=0)
            return self.show("home",mid,"✅ Паузы сняты. Настройки получателей сохранены.")
        if page == "always":
            s["schedule"] = ""
            page = "schedule"
        if page == "logging":
            s["history"] = True
            note, page = "✅ Согласие предложу в следующем ответе.", "privacy"
        if page == "erase":
            self.v.clear_history()
            s["history"] = False
            note, page = "🧹 Локальная история и согласия на неё удалены.", "settings"
        if page == "save":
            form = s["form"]
            if (form and form["step"] == "review" and form["until"] > now
                    and arg == form["nonce"]):
                if s["text"] != form["value"]:
                    s["text"] = form["value"]
                    for p in s["chats"].values():
                        p["template_at"] = 0
                    for job in self.deferred:
                        if job.get("marker") == "template_at":
                            job["text"] = s["text"]
                note = "✅ Текст сохранён." + (" Сейчас отвечает ИИ. Чтобы отправлять только этот текст, выбери «Только заготовка»." if s["mode"] in ("local","ai","ollama") else "")
            else:
                note = "⌛ Черновик устарел. Выбери ответ ещё раз."
            s["form"] = None
            page = "template"
        if page == "preset" and arg.isdecimal() and int(arg)<len(TEMPLATES):
            self.draft(TEMPLATES[int(arg)])
            page = "review"
        if page == "probe":
            if not self.ai.ready:
                note = "🔑 Ключ или ID каталога не заданы."
            elif s["used"] >= s["daily"]:
                note = "⏳ Лимит ИИ исчерпан."
            else:
                s["used"] += 1
                self.v.save()
                try:
                    demo = self.ai.reply("Предложи два варианта короткого поздравления другу.", [],
                                         s["style"], s["length"])
                    note = "✅ Ответ ИИ на тестовый вопрос\n" + demo[:550]
                    s["ai_status"] = "✅ Тест прошёл · " + self.stamp(now)
                    self.cooldown = 0
                except AIError as ex:
                    note = s["ai_status"] = "⚠️ " + str(ex)
            page = "cloud"
        if page == "new":
            if valid_id(arg.removeprefix("d"), self.owner, self.me) and self.chat(arg):
                return self.show("p:"+arg, mid, "Нажми «Выбрать», чтобы добавить этот чат.")
            return self.show("add", mid, "⚠️ Проверь ID и лимит 1000 чатов.")
        if page in ("chats","history","p","allow","mute","del","confirm","h","view","old","file","resume","unselect","filterask","filteroff"):
            return self.people(page, bits, mid, note)
        text, rows = self.screen(page, arg)
        self.render(mid, text, rows, note)

    def answer_status(self):
        s = self.s
        if not s["away"]:
            return "⏸ Автоответы выключены"
        if note := self.active_note():
            return note
        if not self.scheduled():
            return "🕓 Жду начала расписания"
        if s["scope"]=="selected" and not self.audience_count():
            return "🟡 Выбери хотя бы один чат"
        if s["route"]!="direct" and not (s["conn"] and s["reply"]):
            if s["route"]=="both" and (s["scope"]=="all" or self.audience_count(True)):
                return "🟡 Отвечаю только в чате с ботом"
            return "🟡 Жду доступа к профилю"
        return "🟢 Автоответы включены" + (" до "+self.stamp(s["until"]) if s["until"] else "")

    def screen(self, page, arg):
        s, now = self.s, self.now()
        count = self.audience_count()
        scope = f"Выбранные · {count}" if s["scope"]=="selected" else "Все, кроме исключений"
        route, mode = ROUTES[s["route"]], MODES[s["mode"]]
        run = b("⏸ Выключить", "back") if s["away"] else b("▶️ Включить", "away")
        schedule = s["schedule"].replace("-", "–") or "Круглосуточно"
        status = self.answer_status()
        if page == "home":
            info = "" if s["route"]=="direct" or s["reply"] else "\n"+self.connection_label()
            if s["mode"]=="local":
                summary = "Без ключа · без дневного лимита"
            elif s["mode"]=="ollama":
                summary = "Локальная модель на сервере"
            elif s["mode"]=="ai":
                summary = f"Запросы Яндекса · {s['used']}/{s['daily']}"
            else:
                summary = "✉️ "+s["text"][:110]+("…" if len(s["text"])>110 else "")
                if s["mode"]=="fixed":
                    summary += ("\n🔁 После тишины · "+INTERVALS[s["pause"]] if s["pause"]
                                else "\n🔁 Один раз в каждом чате")
            rows = [[run], [b("💬 Ответы","modes"), b("👥 Кому отвечать","audience")],
                    [b("🎬 Анимации","animations"), b("⚙️ Настройки","settings")]]
            if s["alarm"]:
                rows = self.alarm_buttons(s["alarm"]) + rows
                status = "🚨 Ждут ответа · /alerts\n" + status
            return (f"⚡ DimaBot 4.4.1\n{status}{info}\n\n{mode}\n{summary}\n\n"
                    f"👥 {scope}\n📍 {route}" +
                    (f"\n🕓 {schedule} · Уфа" if s["schedule"] else ""), rows)
        if page == "animations":
            second = arg == "2"
            items = list(LABELS.items())[7:] if second else list(LABELS.items())[:7]
            choices = grid([b(title, "fx:"+code) for code, title in items])
            guide = "\n".join(f"{title}   /{code}" for code, title in items)
            turn = b("‹ Первые 7", "animations") if second else b("Ещё 7 ›", "animations:2")
            return (f"🎬 Анимации · {2 if second else 1}/2\n"
                    "Нажми для просмотра здесь. Для друга отправь команду в его личный чат.\n\n"
                    +guide+"\n\nТолько /gogo начинается с одного сердца. Остальные сразу открываются на 9×9 и сворачиваются в один эмодзи. "
                    "Остановить в этом чате — /stopfx.",
                    choices+[[b("⏹ Стоп","fx:stopfx"), turn]]+nav())
        if page == "picked" and s["form"] and s["form"]["step"] == "picked":
            form = s["form"]
            names = "\n".join("• "+name for name in form["people"].values())
            action = "applypick:"+form["nonce"]+":"
            if form["route"] == "both":
                buttons = [[b("👤 Профиль",action+"profile"),b("🤖 Бот",action+"direct")],
                           [b("🔀 Добавить в оба",action+"both")]]
            else:
                buttons = [[b("✅ Добавить в выбранные",action+form["route"])]]
            return ("👥 Подтвердить выбор?\n"+names+"\n\n📍 "+route+
                    "\n\nВключу режим «Выбранным». Сохраню прежний список, исключения и отказы. "
                    "Никому не напишу. Доступ к чатам профиля задаётся в Telegram.",
                    buttons+[[b("❌ Отмена","audience")]])
        if page == "status":
            last = (self.stamp(s["at"])+" · "+s["outcome"]) if s["at"] else "Пока нет входящих событий."
            info = ("Попроси друга написать обычное сообщение прямо боту." if s["route"]=="direct" else
                    "Попроси друга написать в разрешённую личку профиля. При первом входящем сообщении "
                    "бот сможет найти подключение, даже если его пропустил.")
            return (f"🩺 Диагностика\n{self.connection_label() if s['route']!='direct' else '🤖 Прямой чат доступен'}\n📍 {route} · {scope}\n"
                    f"{status}\n{mode}\n🗓 {schedule} · Уфа\n\n"
                    f"🔇 Удалять входящие · {yn(s.get('can_delete'))} · чатов {sum(bool(p.get('filter_since')) for p in s['chats'].values())}\n"
                    f"📥 Входящих · {s['received']}   📤 Ответов · {s['delivered']}\n\n"
                    f"⏳ В очереди · {sum(1+len(j['next']) for j in [*self.deferred,*self.tasks.values()])}\n"
                    f"🚨 Уведомления за час · {len(s['alerts'])}\n{s['ai_status']}\n\nПоследнее событие\n{last}\n\n" + (f"Последняя ошибка\n{s['error']}\n\n" if s["error"] else "")
                    + info + " Для конкретного диалога открой «Мои чаты».",
                    [[b("🔄 Обновить","refresh"),b("🔌 Подключение","link")],
                     [b("📍 Где отвечать","routes"),b("💬 Мои чаты","chats:0")],[run]]+nav())
        if page == "link":
            return ("🔌 Личный профиль\n" + self.connection_label() +
                    "\n\n1️⃣ В @BotFather включи Secretary Mode.\n\n"
                    "2️⃣ В Telegram открой Настройки → Автоматизация чатов. Подключи бота и разреши отвечать "
                    "в нужных диалогах.\n\n3️⃣ Нажми «Проверить». Если подключение ещё не видно, попроси "
                    "знакомого написать тебе.\n\n💡 Для чата прямо с ботом достаточно выбрать его в «Где отвечать».",
                    [[b("🔄 Проверить","refresh")],[b("📍 Где отвечать","routes")]]+nav())
        if page == "routes":
            return ("📍 Где отвечать\nСейчас · " + route +
                    "\n\n👤 Профиль — когда пишут тебе лично. Нужна автоматизация чатов Telegram."
                    "\n\n🤖 Чат с ботом — когда пишут на @имя_бота. Владелец видит только меню."
                    "\n\n🔀 Оба — отдельные карточки, история и паузы для каждого канала.",
                    options({"profile":"👤 Профиль", "direct":"🤖 Чат с ботом","both":"🔀 Оба"},
                            s["route"],"route",1)+[[b("🔌 Подключение","link")]]+nav("audience"))
        if page == "audience":
            return (f"👥 Кому отвечать\n📍 {route}\nСейчас · {scope}\n\n"
                    "🌍 Всем — даже новым собеседникам.\n"
                    "⭐ Выбранным — только людям из списка.\n\n"
                    "Исключения и отказы действуют всегда. В профиле нужен доступ к чату в Telegram.",
                    [[b(("✓ " if s["scope"]=="all" else "")+"🌍 Всем","all"),
                      b(("✓ " if s["scope"]=="selected" else "")+"⭐ Выбранным","selected")],
                     [b("➕ Выбрать людей","pick")],
                     [b("💬 Мои чаты","chats:0"), b("📍 Где отвечать","routes")],
                     [run]]+nav())
        if page in {"add","type","hours"}:
            s["form"] = dict(step=page, until=now+600)
            if page == "add":
                return ("➕ Добавить человека\nПерешли его обычное сообщение сюда или введи числовой Telegram ID."
                        "\n\nЕсли автор скрыт, открой «Мои чаты» после его нового сообщения. "
                        "В личном профиле можно также нажать «Управление ботом» в диалоге.", nav("audience"))
            if page == "hours":
                return ("🕓 Часы автоответов\nПришли интервал одним сообщением по времени Уфы."
                        "\n\n🌙 22:00–08:00 — всю ночь\n💼 09:00–18:00 — в рабочие часы\n\n"
                        "Каждый день, до минуты окончания. Вне интервала сообщения пропускаются.",nav("schedule"))
            return ("✍️ Свой текст  ·  1 из 2\nНапиши сообщение до 900 знаков. Можно добавить эмодзи и переносы строк."
                    "\n\nПокажу, как оно выглядит, и попрошу подтвердить. Черновик живёт 10 минут.",nav("template"))
        if page == "which":
            return ("📍 Выбор канала\nДля какого чата добавить ID " + arg + "?",
                    [[b("👤 Профиль","new:"+arg),b("🤖 Бот","new:d"+arg)]]+nav("add"))
        if page == "template":
            return (f"⚡ Короткие ответы\n{mode}\n\n💬 Текущий текст\n{s['text']}\n\n"
                    f"Выбери один из {len(TEMPLATES)} вариантов или напиши свой. До сохранения текст не поменяется.",
                    grid([b(name,f"cat:{i}") for i,name in enumerate(CATEGORIES)])+
                    [[b("✍️ Свой текст","type"),b("👁 Пример","preview")],[b("💬 Только заготовка","mode:fixed")]]+nav("modes"))
        if page == "cat" and arg.isdecimal() and int(arg)<len(CATEGORIES):
            items = [(i, name, value) for i,(category,name,value) in enumerate(PRESETS) if category==int(arg)]
            return (CATEGORIES[int(arg)] + "\n" + "\n\n".join(name+"\n"+value for i,name,value in items),
                    grid([b(name, f"preset:{i}") for i,name,_ in items])+nav("template"))
        if page == "review" and s["form"] and s["form"]["step"]=="review":
            form = s["form"]
            return ("👁 Проверка  ·  2 из 2\n" + AUTO_LABEL + "\n\n"+with_hint(form["value"])+
                    ("\n\nМожно включить заготовку после сохранения." if s["mode"] not in ("fixed","script") else ""),
                    [[b("✅ Сохранить","save:"+form["nonce"]),b("✍️ Изменить","type")]]+nav("template"))
        if page == "preview":
            extra = ""
            if s["mode"]=="ai":
                extra = "\n\n" + INVITE
            if s["history"]:
                extra += "\n\nℹ️ Без согласия на историю добавится приглашение /agree."
            return ("👁 Пример заготовки\n" + AUTO_LABEL + "\n\n"+with_hint(s["text"]+extra),nav("template"))
        if page == "modes":
            rows = options({k:MODES[k] for k in ("local","script","fixed")},s["mode"],"mode",1)
            rows.extend([[b("⚡ Короткие ответы","template")],
                         [b("✍️ Свой текст","type"), b("🧠 Настройки ИИ","ai")]])
            return ("💬 Как отвечать\nСейчас · "+mode+"\n\n"
                    "🧠 Бесплатный ИИ — общается с первого сообщения. Без ключа и команд.\n\n"
                    "🔔 Текст, затем ИИ — сначала твоя фраза, дальше беседа.\n\n"
                    "✉️ Только заготовка — одна фраза на весь разговор. Повтор после тишины.\n\n"
                    "🚨 «Срочно» работает в каждом режиме. Выбор сохраняется сразу.",rows+nav())
        if page == "demo":
            self.demo_until = now+600
            s["form"] = dict(step="demo",until=self.demo_until)
            return ("🧪 Тест бесплатного ИИ\nНапиши мне как собеседнику. Например, «Как дела?» или «Позвони завтра в 12». "
                    "Затем попробуй «срочно».\n\nТест видишь только ты. Твои настройки и настоящие чаты не изменятся.",
                    [[b("🏠 Завершить тест","home")]])
        if page == "ai":
            rows = [[b("🧪 Тест ИИ","demo")],
                    [b("🎭 "+STYLES[s["style"]],"tones"),b("📏 "+LENGTHS[s["length"]],"sizes")]]
            if self.ollama.ready:
                rows.append([b("🖥 Локальная Ollama","mode:ollama")])
            rows.append([b("☁️ Яндекс · платно","cloud")])
            return ("🧠 Настройки ИИ\nСейчас · "+mode+"\n\n"
                    "💬 Бесплатный ИИ работает на сервере бота. Поддержит короткий разговор, "
                    "уточнит время звонка или встречи. В сложных вопросах может ошибаться.\n\n"
                    "🔒 Без внешнего API и дневной квоты. В памяти — три пары реплик до 20 минут бездействия. "
                    "Команда /noai оставляет только обычный текст.",rows+nav("modes"))
        if page == "cloud":
            status = "🔑 Ключ и каталог заданы" if self.ai.ready else "🔑 В BotHost добавь YANDEX_API_KEY и YANDEX_FOLDER_ID."
            return (f"☁️ Яндекс AI Studio · платно\n{status}\nСегодня · {s['used']} из {s['daily']} запросов\n"
                    f"{s['ai_status']}\n\nЯндекс AI Studio получает текст после согласия собеседника через /ai. "
                    "До согласия — приглашение и локальные ответы. Отказ — /noai. "
                    "В памяти только три пары реплик на чат, до 20 минут бездействия.\n\n"
                    "💳 Запросы могут быть платными. Проверка отправит один выдуманный вопрос. "
                    "При сбое подключится бесплатный ИИ.",
                    [[b("✅ ИИ выбран" if s["mode"]=="ai" else "☁️ Выбрать Яндекс","mode:ai")],
                     [b("🧪 Тест Яндекса · платно","probe")],
                     [b("🧮 Лимит в день","budgets")]]+nav("ai"))
        if page == "tones":
            return ("🎭 Тон ИИ\nДружелюбно — на ты и с эмодзи. По делу — на вы и без эмодзи. "
                    "По-свойски — легко и с юмором.", options(STYLES,s["style"],"tone",1)+nav("ai"))
        if page == "sizes":
            return ("📏 Длина ответа ИИ\nЖелаемый объём ответа. Короткие ответы обычно расходуют меньше токенов.",
                    options(LENGTHS,s["length"],"size",1)+nav("ai"))
        if page == "budgets":
            return ("🧮 Лимит Яндекса\nОбщий для всех чатов. Считаются попытки, включая проверку. "
                    "После лимита работает локальный ИИ. Сброс в полночь по Уфе.",
                    options({n:str(n) for n in (10,25,50,100,200)},s["daily"],"budget")+nav("cloud"))
        if page == "alerts":
            a = s["alarm"]
            state = ("🔴 Ждут ответа\n" + self.alarm_summary(a)) if a else "🟢 Сейчас срочных обращений нет."
            rows = self.alarm_buttons(a) if a else []
            call = "Включён для @"+s["call_name"] if s["call_name"] else "Выключен"
            if s["call_name"]:
                call += "\n"+self.call_info()
                if s["test_status"]:
                    call += "\n🧪 Последняя проверка · "+s["test_status"]
                rows.append([b("🧪 Проверить звонок","calltest")])
            return ("🚨 Срочные сообщения\n" + state + "\n\n📞 Звонок · "+call.rstrip() +
                    "\n\n🔔 Если собеседник напишет «срочно», сразу пришлю тебе уведомление. "
                    "Повторю через 15, 30 и 60 секунд от начала, затем каждую минуту. "
                    "С пятой минуты — раз в 5 минут.\n\n"
                    "✅ Я тут — остановлю напоминания по всем текущим чатам. "
                    f"Дальше жду твоих сообщений {int((s['activity_pause'] or 300)/60)} мин. "
                    "Твои реплики продлевают паузу.",
                    rows + [[b("📞 Настроить звонок","calls")], [b("🔄 Обновить статус","alerts")]] + nav("settings"))
        if page == "calltest":
            if reason := self.test_block():
                return ("🧪 Проверка звонка\n"+reason,
                        [[b("📞 Настроить звонок","calls")]] + nav("alerts"))
            nonce = token_hex(8)
            s["form"] = dict(step="calltest", nonce=nonce, until=now+120, owner_name=s["call_name"])
            return ("🧪 Проверка звонка\nПо нажатию CallMeBot получит твой @username и фразу «This is a test call». "
                    "Это один настоящий вызов в Telegram на @"+s["call_name"]+".\n\n"
                    "Проверка не запускает тревогу. Результат пришлю сюда. "
                    "Если линия занята, дождись звонка из очереди.",
                    [[b("📲 Позвонить мне сейчас","dial:"+nonce)]]+nav("alerts"))
        if page == "calls":
            action = b("🔕 Выключить звонки","calloff") if s["call_name"] else b("📞 Разрешить звонки мне","callon")
            return ("📞 Звонок через CallMeBot\nЕсли за 30 секунд ты не нажмёшь «Я тут», "
                    "попрошу сервис позвонить тебе в Telegram. Один звонок на серию, максимум один за 10 минут.\n\n"
                    "1. Задай @username в Telegram.\n"
                    "2. Открой @CallMeBot_txtbot и отправь /start. Отдельный API-ключ не нужен.\n"
                    "3. Включи звонки ниже. Проверить можно командой /calltest.\n\n"
                    "Если звонка нет, проверь «Конфиденциальность → Звонки». "
                    "Для исключения используй аккаунт из строки Using bot на странице проверки.\n\n"
                    "Сторонний сервис получит твой @username и общую фразу о срочном сообщении. "
                    "Текст переписки и имя собеседника остаются здесь. На iPhone голос может не проиграться. "
                    "Уже запрошенный звонок отменить нельзя.",
                    [[action]] + nav("alerts"))
        if page == "presence":
            state = self.active_note() or "Общей паузы нет"
            phone = "Готов к подключению" if self.phone.enabled else "Не настроен"
            if self.phone.enabled and s["phone_at"]:
                phone = ("Открыт" if s["phone_open"] else "Закрыт") + " · " + self.stamp(s["phone_at"])
            action = b("▶️ Снять общую паузу", "offline") if self.active_note() else b("⏸ Я на связи", "online")
            return (f"🟢 Когда я онлайн\n{state}\n{status if status != state else ''}\n\n"
                    f"✋ После твоего сообщения · {PAUSES[s['activity_pause']]}\n"
                    "Когда ты пишешь в подключённой личке, бот молчит во всех чатах. "
                    "Старые ответы из очереди отменяются. «Срочно» передам только тебе.\n\n"
                    f"📱 iPhone · {phone}\nTelegram не передаёт боту статус «В сети». "
                    "Чтобы поставить паузу при открытии приложения, подключи «Команды».\n\n"
                    "Вручную · /online до команды /offline.",
                    [[action]] + options(PAUSES, s["activity_pause"], "activity") +
                    [[b("📱 Подключить iPhone", "iphone")]] + nav("settings"))
        if page == "iphone":
            return ("📱 Сигнал с iPhone\n"
                    "1. В BotHost включи домен. Задай DIMA_PRESENCE_KEY — отдельный случайный ключ "
                    "из 32–128 латинских букв и цифр. Обнови бота. Не используй токен бота.\n\n"
                    "2. На iPhone открой «Команды» → «Автоматизация» → «Приложение» → Telegram. "
                    "Выбери «Открыто» и «Запускать немедленно».\n\n"
                    "3. Добавь «Получить содержимое URL». Адрес https://твой-домен/online, метод POST. "
                    "В заголовках добавь X-Presence-Key со значением из BotHost.\n\n"
                    "4. Повтори для «Закрыто» с путём /offline. Открой /presence для проверки. "
                    "Если телефон не передал закрытие, отправь боту /offline.",
                    nav("presence"))
        if page == "settings":
            return (f"⚙️ Настройки\n{mode}\n📍 {route}\n\n"
                    f"🔁 Заготовка · {INTERVALS[s['pause']]}\n✋ После твоего ответа · {BREAKS[s['manual']]}\n"
                    f"🗓 {schedule} · Уфа\n⏲ Таймер · {TIMERS[s['timer']]}\n📚 История · {yn(s['history'])}"
                    "\n\nНажми на настройку, чтобы увидеть, как она работает.",
                    [[b("🚨 Срочно","alerts"), b("🟢 Когда я онлайн","presence")],
                     [b("🔁 Повторы","limits"), b("✋ Пауза","manuals")],
                     [b("🗓 Расписание","schedule"), b("🟢 Без пауз","continuous")],
                     [b("📚 История","history:0"), b("🔐 Данные","privacy")],
                     [b("🔌 Профиль","link"), b("🩺 Диагностика","refresh")]]+nav())
        if page == "limits":
            return ("🔁 Когда снова отправить заготовку?\n\n"
                    "На «Привет» отвечу один раз. На «Ты где?» следом промолчу. "
                    "Выбери, сколько тишины нужно после последней реплики. У каждого чата свой отсчёт.\n\n"
                    "☝️ Один раз — до нового включения или смены текста.\n"
                    "🔔 В режиме «Текст, затем ИИ» правило действует на приветствие. "
                    "Дальше отвечает ИИ. «Срочно» проходит сразу.",
                    options(INTERVALS,s["pause"],"interval")+nav("settings"))
        if page == "manuals":
            return ("✋ Когда ты ответил сам\nБот отступит в этом диалоге, чтобы не перебивать. "
                    "Действует в этом чате отдельно от общей паузы «Когда я онлайн». «Срочно» обходит только личную паузу.",
                    options(BREAKS,s["manual"],"manual")+nav("settings"))
        if page == "schedule":
            return (f"🗓 Расписание и таймер\nКаждый день · {schedule} · Уфа\n"
                    f"Таймер · {TIMERS[s['timer']]}\n\n"
                    "🕓 Часы ограничивают уже включённые ответы. Ночной интервал может переходить через полночь."
                    "\n\n⏲ Таймер выключит ответы через выбранное время после запуска. Если бот включён, отсчёт начнётся сейчас.",
                    [[b("🕓 Задать часы","hours"),b("🌐 Весь день","always")]]+
                    options(TIMERS,s["timer"],"timer")+nav("settings"))
        if page == "privacy":
            return ("🔐 История и данные\n"+PRIVACY+"\n\n📚 История · "+yn(s["history"])+
                    "\nС согласия — до 7 дней, 2500 записей. Сохраняются тексты, до трёх правок, фото, "
                    "голосовые и кружки до 10 МиБ. История зашифрована. Работает и при остановке ответов. "
                    "Для прямого чата Telegram может не сообщить об удалении.",
                    ([[b("🧹 Выключить и стереть","purge")]] if s["history"] else
                     [[b("📚 Предлагать историю","logging")]])+nav("settings"))
        if page == "purge":
            return ("🧹 Удалить историю?\nИстория всех чатов, вложения и согласия на историю будут удалены без восстановления.",
                    [[b("Да, удалить всё","erase")]]+nav("privacy"))
        return self.screen("home", "")

    def people(self, page, bits, mid, note):
        s, now = self.s, self.now()
        if page in ("chats", "history"):
            hist = page == "history"
            index = int(bits[1]) if len(bits)>1 else 0
            have = {e["cid"] for e in s["events"]}
            ids = sorted((k for k in s["chats"] if not hist or k in have),
                         key=lambda k:s["chats"][k]["last"], reverse=True)
            index = min(index, max(0, (len(ids)-1)//7))
            text = ("📚 История  ·  7 дней\nВыбери диалог." if hist else
                    "💬 Мои чаты\n✓ выбран   ·   — не выбран   ·   × исключён\n🔇 автоудаление  ·  /mute и /unmute\n👤 профиль   ·   🤖 чат с ботом")
            if not ids:
                text += ("\n\nПока нет сохранённых сообщений. Проверь настройки и согласие собеседника."
                         if hist else "\n\nЗдесь появятся новые диалоги. Можно выбрать людей заранее.")
            rows = []
            for cid in ids[index*7:index*7+7]:
                p = s["chats"][cid]
                icon = "×" if p["mute"] or p.get("optout") else ("✓" if s["scope"] == "all" or p["allow"] else "—")
                if p.get("filter_since"):
                    icon = "🔇"
                rows.append([b(icon+(" 🤖 " if cid.startswith("d") else " 👤 ")+p["name"][:27], ("h:"+cid+":0") if hist else ("p:"+cid))])
            turn = []
            if index:
                turn.append(b("‹ Новее", f"{page}:{index-1}"))
            if (index+1)*7 < len(ids):
                turn.append(b("Старее ›", f"{page}:{index+1}"))
            if turn:
                rows.append(turn)
            if not hist:
                rows.append([b("➕ Выбрать","pick"), b("ID / пересылка","add")])
            rows += nav("settings" if hist else "audience")
        else:
            cid = bits[1]
            p = s["chats"].get(cid)
            if not p:
                return self.show("chats:0", mid, "Чат уже очищен.")
            if page in ("filterask", "filteroff"):
                if not cid.isdecimal() or not s["conn"]:
                    return self.show("chats:0", mid, "🔒 Нужен подключённый личный чат профиля.")
                if page == "filteroff":
                    return self.show("p:"+cid, mid, self.set_filter(cid, False))
                nonce = token_hex(4)
                s["form"] = dict(step="filter", nonce=nonce, until=now+120, cid=cid, conn=s["conn"])
                return self.render(mid, f"🔇 Удалять входящие?\n👤 {p['name']} · ID {cid}\n\n"
                                   "Бот будет запрашивать удаление новых сообщений собеседника. "
                                   "Отменить удаление нельзя. Старые сообщения останутся.\n\n"
                                   "Для выключения отправь /unmute в этот диалог.",
                                   [[b("🔇 Включить удаление", "filteron:"+cid+":"+nonce)]]+nav("p:"+cid))
            if page == "del":
                self.forget(cid)
                return self.show("chats:0", mid, "Данные чата удалены. В режиме «Всем» новые сообщения снова подходят.")
            if page == "confirm":
                text = f"Стереть историю и настройки для {p['name']}? Исключение из автоответов тоже сбросится."
                rows = [[b("Стереть", "del:"+cid)]] + nav("p:"+cid)
            elif page in ("h","view","old","file"):
                text, rows = self.history_page(cid, p, bits, KINDS)
            else:
                if page == "allow" and not p.get("optout"):
                    p.update(allow=True, mute=False)
                if page == "unselect":
                    self.reset_context(cid)
                    p.update(allow=False, mute=False)
                if page == "mute":
                    self.reset_context(cid)
                    p.update(allow=False, mute=True)
                if page == "resume":
                    p.update(snooze=0, template_at=0)
                    note = "✅ Пауза снята."
                allowed = p["allow"] or s["scope"]=="all"
                state = ("🔕 Отказ собеседника" if p.get("optout") else
                         "🚫 Исключён" if p["mute"] else ("✅ Выбран" if allowed else "◻️ Не выбран"))
                last = ("\n\n" + self.stamp(p["at"]) + " · " + p["outcome"]) if p.get("at") else ""
                text = (f"💬 {p['name']}\n{channel(cid)} · ID {cid.removeprefix('d')}\n\n{state}"
                        + ("\n📍 Канал выключен" if not self.route_matches(cid) else "")
                        + ("\n📚 История разрешена" if p["consent"] else "\n📚 История выключена")
                        + ("\n🧠 ИИ разрешён" if p.get("ai_ok") else "") + last)
                rows = []
                if not p.get("optout"):
                    if p["mute"]:
                        rows.append([b("⭐ Вернуть в список", "allow:"+cid)])
                    elif p["allow"] and s["scope"]=="selected":
                        rows.extend([[b("Убрать из выбранных", "unselect:"+cid)],
                                     [b("🚫 Исключить везде", "mute:"+cid)]])
                    elif s["scope"]=="selected":
                        rows.append([b("⭐ Выбрать", "allow:"+cid), b("🚫 Исключить", "mute:"+cid)])
                    else:
                        rows.append([b("🚫 Исключить", "mute:"+cid)])
                if cid.isdecimal() and s["conn"]:
                    if p.get("filter_since"):
                        text += "\n🔇 Автоудаление входящих включено"
                        rows.append([b("🔔 Отключить /mute", "filteroff:"+cid)])
                    else:
                        rows.append([b("🔇 Автоудаление · /mute", "filterask:"+cid)])
                if p["snooze"] > now:
                    text += "\n✋ Пауза до " + self.stamp(p["snooze"])
                if p["snooze"] > now or self.template_active(p):
                    rows.append([b("▶️ Снять паузу", "resume:"+cid)])
                rows += [[b("📚 История", "h:"+cid+":0"), b("🧹 Очистить", "confirm:"+cid)],
                         [b("👥 Кому отвечать","audience")]] + nav("chats:0")
        self.render(mid, text, rows, note)

    def history_page(self, cid, p, bits, kinds):
        page, n = bits[0], int(bits[2])
        events = [e for e in reversed(self.s["events"]) if e["cid"] == cid]
        if page == "h":
            n = min(n, max(0, (len(events)-1)//6))
            text = f"{p['name']}  ·  {len(events)} сообщений\nВремя Уфы. Выбери сообщение."
            if not events:
                text += "\n\nИстория пуста. Запись начинается после согласия собеседника."
            rows = []
            for e in events[n*6:n*6+6]:
                desc = ("Удалено" if e.get("deleted") else
                        ("✎ " if e.get("changes") else "")+
                        (" ".join(e["text"].split())[:25] or kinds[e["kind"]]))
                side = {"Собеседник":"📥", "Я":"📤", "Бот":"🤖"}.get(e["side"], "💬")
                rows.append([b(f"{side} {self.stamp(e['date'])} · {desc}", f"view:{cid}:{e['id']}:0")])
            switch = []
            if n:
                switch.append(b("‹ Новее", f"h:{cid}:{n-1}"))
            if (n+1)*6 < len(events):
                switch.append(b("Старее ›", f"h:{cid}:{n+1}"))
            if switch:
                rows.append(switch)
            return text, rows+[[b("Карточка чата", "p:"+cid)]]+nav("history:0")
        e = next((e for e in events if e["id"] == n), None)
        if not e:
            return "Запись очищена.", nav("history:0")
        back = nav(f"h:{cid}:{events.index(e)//6}")
        title = f"{p['name']}  ·  {self.stamp(e['date'])}\n{e['side']}\n\n"
        if e.get("deleted"):
            return title+"Сообщение удалено. Содержимое очищено.", back
        base = f"{cid}:{n}"
        if page == "old":
            old = "\n\n".join(f"До {self.stamp(t)} · {kinds[k]}\n{x[:450]}" for t,x,k in e["changes"])
            return title+"Прошлые версии (фрагменты)\n\n"+old, nav("view:"+base+":0")
        rows = []
        if page == "file" and e.get("blob"):
            try:
                self.api.send_media(self.owner, e["kind"], self.v.read(e["blob"]))
                title += "Вложение отправлено в этот чат.\n"
            except (OSError, ApiError):
                title += "Не удалось показать файл.\n"
        if e.get("blob"):
            rows.append([b("Открыть вложение", "file:"+base)])
        elif e["kind"] != "text":
            title += "Файл недоступен или превышен лимит.\n"
        if e["changes"]:
            rows.append([b("Правки · "+str(len(e["changes"])), "old:"+base)])
        offset = int(bits[3]) if page == "view" and len(bits)>3 else 0
        body = e["text"]
        turn = []
        if offset:
            turn.append(b("‹ Начало", f"view:{base}:{offset-1}"))
        if len(body)>1700*(offset+1):
            turn.append(b("Далее ›", f"view:{base}:{offset+1}"))
        if turn:
            rows.append(turn)
        return title+kinds[e["kind"]]+"\n"+body[offset*1700:(offset+1)*1700], rows+back
