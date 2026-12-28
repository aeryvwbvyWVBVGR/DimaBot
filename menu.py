"""Private, owner-only controls. Only short action codes enter callback_data."""
import re
from html import escape
from secrets import token_hex

from ai_client import AIError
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


def valid_id(uid, owner, bot):
    return bool(re.fullmatch(r"[1-9][0-9]{0,15}", uid) and int(uid) < 2**52
                and int(uid) not in (owner, bot))


class Menu:
    def control(self, m):
        if (m.get("chat", {}).get("type") != "private" or m.get("business_connection_id")
                or m.get("chat", {}).get("id") != self.owner
                or m.get("from", {}).get("id") != self.owner):
            return
        text = m.get("text", "").strip()
        match = re.fullmatch(r"/start(?:@\w+)? bizChat([1-9]\d{0,15})", text)
        if match and valid_id(match[1], self.owner, self.me) and self.chat(match[1]):
            return self.show("p:"+match[1])
        cmd = text.split(" ", 1)[0].split("@")[0]
        if cmd == "/stop":
            self.stop()
            return self.show("home", note="⏸ Ответы выключены. История управляется отдельно.")
        pages = {"/forget":"purge", "/privacy":"privacy", "/preview":"preview",
                 "/menu":"home", "/start":"home", "/cancel":"home", "/status":"refresh",
                 "/settings":"settings", "/help":"link"}
        if cmd in pages:
            return self.show(pages[cmd])
        form = self.s["form"]
        if not form or form["until"] <= self.now():
            return self.show("home")
        step = form["step"]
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

    def callback(self, q):
        m, cmd = q.get("message", {}), q.get("data", "")
        if (q.get("from", {}).get("id") != self.owner or m.get("chat", {}).get("id") != self.owner
                or m["chat"].get("type") != "private" or m.get("business_connection_id")
                or not m.get("message_id")):
            return
        try:
            self.api.call("answerCallbackQuery", callback_query_id=q["id"])
        except ApiError:
            pass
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
                       reply_markup={"inline_keyboard": rows}, link_preview_options={"is_disabled":True})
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

    def audience_count(self):
        return sum(1 for cid,p in self.s["chats"].items() if self.route_matches(cid)
                   and p["allow"] and not p["mute"] and not p.get("optout"))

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
        if s["mode"] == "ai" and not self.ai.ready:
            return self.show("ai", mid, "🔑 Нужен ключ ИИ. Пока можно выбрать заготовку.")
        if not s["away"]:
            s["away"] = now
            s["until"] = now+s["timer"] if s["timer"] else 0
            for p in s["chats"].values():
                p.update(sent=0, intent="")
        return self.show("home", mid, "✅ Жду новые сообщения.")

    def show(self, cmd, mid=None, note=""):
        s, now = self.s, self.now()
        bits = cmd.split(":")
        page, arg = bits[0], bits[1] if len(bits)>1 else ""
        if page not in ("review", "save"):
            s["form"] = None
        if page == "closemedia":
            if mid:
                self.api.call("deleteMessage", chat_id=self.owner, message_id=mid)
            return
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
        if page == "mode" and arg in MODES:
            if arg == "ai" and not self.ai.ready:
                return self.show("ai", mid, "🔑 Сначала укажи ключ и каталог. Режим не изменён.")
            if arg != s["mode"]:
                self.reset_context()
                for p in s["chats"].values():
                    p.update(sent=0, intent="")
                    if s["mode"] == "ai":
                        p.update(ai_ok=0, ai_asked=0)
            s.update(mode=arg, dialogue=arg=="script")
            note, page = "✅ Выбрано · " + MODES[arg], "modes"
        choices = {"interval":("pause", INTERVALS, "limits"), "manual":("manual", BREAKS, "manuals"),
                   "timer":("timer", TIMERS, "schedule"), "tone":("style", STYLES, "ai"),
                   "size":("length", LENGTHS, "ai"), "budget":("daily", {10,25,50,100,200}, "ai")}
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
                s["text"] = form["value"]
                note = "✅ Текст сохранён." + (" В режиме ИИ это запасной ответ." if s["mode"]=="ai" else "")
                for p in s["chats"].values():
                    p.update(sent=0, intent="")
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
            page = "ai"
        if page == "new":
            if valid_id(arg.removeprefix("d"), self.owner, self.me) and self.chat(arg):
                return self.show("p:"+arg, mid, "Нажми «Выбрать», чтобы добавить этот чат.")
            return self.show("add", mid, "⚠️ Проверь ID и лимит 1000 чатов.")
        if page in ("chats","history","p","allow","mute","del","confirm","h","view","old","file","resume","unselect"):
            return self.people(page, bits, mid, note)
        text, rows = self.screen(page, arg)
        self.render(mid, text, rows, note)

    def screen(self, page, arg):
        s, now = self.s, self.now()
        count = self.audience_count()
        scope = f"Выбранные · {count}" if s["scope"]=="selected" else "Все, кроме исключений"
        route, mode = ROUTES[s["route"]], MODES[s["mode"]]
        run = b("⏸ Выключить", "back") if s["away"] else b("▶️ Включить", "away")
        schedule = s["schedule"].replace("-", "–") or "Круглосуточно"
        left = ("до " + self.stamp(s["until"])) if s["until"] else "без таймера"
        if page == "home":
            status = "⏸ Выключен"
            if s["away"]:
                status = "🟢 Включён · " + left
                if not self.scheduled():
                    status = "🕓 Жду начала расписания"
                elif s["scope"] == "selected" and not count:
                    status = "🟡 Нет выбранных чатов"
                elif s["route"] == "profile" and not s["reply"]:
                    status = "🟡 Жду доступ к профилю"
            info = "🤖 Личные сообщения боту" if s["route"] == "direct" else self.connection_label()
            sample = s["text"][:150] + ("…" if len(s["text"]) > 150 else "")
            block = ("🧠 " + STYLES[s["style"]] + f" · запросов сегодня {s['used']}/{s['daily']}"
                     if s["mode"] == "ai" else "✉️ Текст ответа\n" + sample)
            if s["mode"] != "ai":
                block += "\n\n🔁 Повтор · " + INTERVALS[s["pause"]]
            return (f"⚡️ DimaBot  ·  Автоответчик\n{status}\n{info}\n\n"
                    f"{mode}\n📍 {route}\n👥 {scope}\n🗓 {schedule} · Уфа\n\n{block}",
                    [[run], [b("🎛 Режим", "modes"), b("👥 Кому отвечать", "audience")],
                     [b("⚡ Короткие ответы", "template")], [b("✍️ Свой текст", "type"), b("🧠 ИИ", "ai")],
                     [b("⚙️ Настройки","settings"), b("🩺 Проверка","refresh")],
                     [b("💬 Мои чаты","chats:0"), b("📚 История","history:0")]])
        if page == "status":
            last = (self.stamp(s["at"])+" · "+s["outcome"]) if s["at"] else "Пока нет входящих событий."
            info = ("Попроси друга написать обычное сообщение прямо боту." if s["route"]=="direct" else
                    "Попроси друга написать в разрешённую личку профиля. При первом входящем сообщении "
                    "бот сможет найти подключение, даже если его пропустил.")
            return (f"🩺 Диагностика\n{self.connection_label()}\n📍 {route} · {scope}\n"
                    f"🎛 {mode} · {'включён' if s['away'] else 'выключен'}\n🗓 {schedule} · Уфа\n\n"
                    f"📥 Входящих · {s['received']}   📤 Ответов · {s['delivered']}\n\n"
                    f"Последнее событие\n{last}\n\n" + (f"Последняя ошибка\n{s['error']}\n\n" if s["error"] else "")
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
                    "🌍 Всем — включая новые личные чаты, кроме исключённых.\n\n"
                    "⭐ Выбранным — только отмеченным в «Моих чатах». Исключения действуют в обоих режимах. "
                    "В профиле доступны только чаты, разрешённые в Telegram.",
                    [[b(("✓ " if s["scope"]=="all" else "")+"🌍 Всем","all"),
                      b(("✓ " if s["scope"]=="selected" else "")+"⭐ Выбранным","selected")],
                     [b("💬 Мои чаты","chats:0"),b("➕ Добавить","add")],
                     [b("📍 Где отвечать","routes")],[run]]+nav())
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
                    [[b("✍️ Свой текст","type"),b("👁 Пример","preview")],[b("🎛 Режим ответа","modes")]]+nav())
        if page == "cat" and arg.isdecimal() and int(arg)<len(CATEGORIES):
            items = [(i, name, value) for i,(category,name,value) in enumerate(PRESETS) if category==int(arg)]
            return (CATEGORIES[int(arg)] + "\n" + "\n\n".join(name+"\n"+value for i,name,value in items),
                    grid([b(name, f"preset:{i}") for i,name,_ in items])+nav("template"))
        if page == "review" and s["form"] and s["form"]["step"]=="review":
            form = s["form"]
            return ("👁 Проверка  ·  2 из 2\n🤖 Автоответ Димы\n\n"+form["value"]+
                    ("\n\nВ режиме ИИ это первое сообщение и запасной текст." if s["mode"]=="ai" else ""),
                    [[b("✅ Сохранить","save:"+form["nonce"]),b("✍️ Изменить","type")]]+nav("template"))
        if page == "preview":
            extra = ""
            if s["mode"]=="script":
                extra = "\n\nЕсли важно, напиши «срочно»."
            if s["mode"]=="ai":
                extra = "\n\n" + INVITE
            if s["history"]:
                extra += "\n\nℹ️ Без согласия на историю добавится приглашение /agree."
            return ("👁 Первый ответ\n🤖 Автоответ Димы\n\n"+s["text"]+extra,nav("template"))
        if page == "modes":
            return ("🎛 Режим ответа\nСейчас · "+mode+"\n\n"
                    "💬 Только заготовка — выбранный текст с подписью бота. Повтор регулируется отдельно."
                    "\n\n🔔 Короткий диалог — заготовка и подсказки про звонок или время. При слове «срочно» "
                    "пришлю тебе уведомление.\n\n🧠 ИИ — генерирует ответы по смыслу беседы после согласия. "
                    "Выбор режима действует сразу.",
                    options(MODES,s["mode"],"mode",1)[:2]+[[b("🧠 Настроить ИИ","ai")],
                      [b("⚡ Короткие ответы","template")],[run]]+nav())
        if page == "ai":
            status = "🔑 Ключ и каталог заданы" if self.ai.ready else "🔑 В BotHost добавь YANDEX_API_KEY и YANDEX_FOLDER_ID."
            return (f"🧠 ИИ-собеседник\n{status}\nСегодня · {s['used']} из {s['daily']} запросов\n"
                    f"{s['ai_status']}\n\nЯндекс AI Studio получает текст после согласия собеседника через /ai. "
                    "До этого отправляю заготовку и приглашение. Отказ — /noai. "
                    "В памяти только три пары реплик на чат, до 20 минут бездействия.\n\n"
                    "💳 Запросы могут быть платными. Проверка отправит один выдуманный вопрос. "
                    "При сбое сработает запасной текст.",
                    [[b("✅ ИИ выбран" if s["mode"]=="ai" else "🧠 Выбрать режим ИИ","mode:ai")],
                     [b("🧪 Проверить ИИ","probe")],
                     [b("🎭 "+STYLES[s["style"]],"tones"),b("📏 "+LENGTHS[s["length"]],"sizes")],
                     [b("🧮 Лимит в день","budgets"),b("💬 Запасной текст","template")]]+nav("modes"))
        if page == "tones":
            return ("🎭 Тон ИИ\nДружелюбно — на ты и с эмодзи. По делу — на вы и без эмодзи. "
                    "По-свойски — легко и с юмором.", options(STYLES,s["style"],"tone",1)+nav("ai"))
        if page == "sizes":
            return ("📏 Длина ответа ИИ\nЖелаемый объём ответа. Короткие ответы обычно расходуют меньше токенов.",
                    options(LENGTHS,s["length"],"size",1)+nav("ai"))
        if page == "budgets":
            return ("🧮 Лимит ИИ\nОбщий для всех чатов. Считаются попытки, включая проверку. "
                    "После лимита работает запасной текст. Сброс в полночь по Уфе.",
                    options({n:str(n) for n in (10,25,50,100,200)},s["daily"],"budget")+nav("ai"))
        if page == "settings":
            return (f"⚙️ Настройки\n{mode}\n📍 {route}\n\n"
                    f"🔁 Повтор · {INTERVALS[s['pause']]}\n✋ После твоего ответа · {BREAKS[s['manual']]}\n"
                    f"🗓 {schedule} · Уфа\n⏲ Таймер · {TIMERS[s['timer']]}\n📚 История · {yn(s['history'])}"
                    "\n\nНажми на настройку, чтобы увидеть, как она работает.",
                    [[b("🔁 Повторы","limits"),b("✋ Пауза","manuals")],
                     [b("🗓 Расписание и таймер","schedule")],
                     [b("📍 Где отвечать","routes"),b("👥 Получатели","audience")],
                     [b("🎛 Режим","modes"),b("🧠 ИИ","ai")],
                     [b("🔐 История и данные","privacy")],[b("🩺 Диагностика","refresh")]]+nav())
        if page == "limits":
            return ("🔁 Повтор заготовки\nКак часто отправлять один и тот же текст в одном чате. "
                    "Вопросы в режиме ИИ и уточнения короткого диалога идут без этой паузы. "
                    "Общий предел — 12 отправок за минуту.",options(INTERVALS,s["pause"],"interval")+nav("settings"))
        if page == "manuals":
            return ("✋ Когда ты ответил сам\nБот отступит в этом диалоге, чтобы не перебивать. "
                    "Пауза только для личного профиля. Снять её можно и в карточке человека.",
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
                    "💬 Мои чаты\n✓ выбран   ·   — не выбран   ·   × исключён\n👤 профиль   ·   🤖 чат с ботом")
            if not ids:
                text += ("\n\nПока нет сохранённых сообщений. Проверь настройки и согласие собеседника."
                         if hist else "\n\nЗдесь появятся доступные чаты после новых сообщений. Можно добавить ID вручную.")
            rows = []
            for cid in ids[index*7:index*7+7]:
                p = s["chats"][cid]
                icon = "×" if p["mute"] or p.get("optout") else ("✓" if s["scope"] == "all" or p["allow"] else "—")
                rows.append([b(icon+(" 🤖 " if cid.startswith("d") else " 👤 ")+p["name"][:27], ("h:"+cid+":0") if hist else ("p:"+cid))])
            turn = []
            if index:
                turn.append(b("‹ Новее", f"{page}:{index-1}"))
            if (index+1)*7 < len(ids):
                turn.append(b("Старее ›", f"{page}:{index+1}"))
            if turn:
                rows.append(turn)
            if not hist:
                rows.append([b("Добавить по ID", "add")])
            rows += nav("home" if hist else "audience")
        else:
            cid = bits[1]
            p = s["chats"].get(cid)
            if not p:
                return self.show("chats:0", mid, "Чат уже очищен.")
            if page == "del":
                self.forget(cid)
                return self.show("chats:0", mid, "Данные чата удалены. В режиме «Всем» новые сообщения снова подходят.")
            if page == "confirm":
                text = f"Стереть историю и настройки для {p['name']}? Исключение из автоответов тоже сбросится."
                rows = [[b("Стереть", "del:"+cid)]] + nav("p:"+cid)
            elif page in ("h","view","old","file"):
                text, rows = self.history_page(cid, p, bits, KINDS)
            else:
                if page == "allow":
                    p.update(allow=True, mute=False)
                if page == "unselect":
                    self.reset_context(cid)
                    p.update(allow=False, mute=False)
                if page == "mute":
                    self.reset_context(cid)
                    p.update(allow=False, mute=True)
                if page == "resume":
                    p.update(snooze=0, sent=0, intent="")
                    note = "✅ Пауза снята."
                allowed = p["allow"] or s["scope"]=="all"
                state = ("🔕 Отказ собеседника" if p.get("optout") else
                         "🚫 Исключён" if p["mute"] else ("✅ Выбран" if allowed else "◻️ Не выбран"))
                last = ("\n\n" + self.stamp(p["at"]) + " · " + p["outcome"]) if p.get("at") else ""
                text = (f"💬 {p['name']}\n{channel(cid)} · ID {cid.removeprefix('d')}\n\n{state}"
                        + ("\n📍 Канал выключен" if not self.route_matches(cid) else "")
                        + ("\n📚 История разрешена" if p["consent"] else "\n📚 История выключена")
                        + ("\n🧠 ИИ разрешён" if p.get("ai_ok") else "") + last)
                rows = [[b("⭐ Выбрать", "allow:"+cid), b("🚫 Исключить", "mute:"+cid)]]
                if p["allow"] and s["scope"]=="selected":
                    rows.append([b("Убрать из выбранных", "unselect:"+cid)])
                if p["snooze"] > now:
                    text += "\n✋ Пауза до " + self.stamp(p["snooze"])
                if p["snooze"] > now or (p["sent"] and p["sent"]+s["pause"] > now):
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
                rows.append([b(f"{self.stamp(e['date'])}  {e['side']} · {desc}", f"view:{cid}:{e['id']}:0")])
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
