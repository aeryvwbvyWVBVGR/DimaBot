"""Owner-only private inline menu. Callback strings contain no message content."""
import re
from telegram_api import ApiError
from wording import PRIVACY, KINDS, TEMPLATES

def b(text, data):
    if len(data.encode()) > 64:
        raise ValueError("Слишком длинная команда")
    return {"text": text, "callback_data": data}


def nav(page="home"):
    return [[b("‹ Назад", page), b("⌂ В меню", "home")]]


def yn(value):
    return "вкл" if value else "выкл"


class Menu:
    def control(self, m):
        if (m.get("chat", {}).get("type") != "private" or m.get("business_connection_id")
                or m.get("chat", {}).get("id") != m.get("from", {}).get("id")):
            return
        text = m.get("text", "").strip()
        if m["chat"]["id"] != self.owner:
            if text in {"/privacy", "/start", "/forget"}:
                if text == "/forget":
                    self.v.forget(str(m["chat"]["id"]))
                self.api.call("sendMessage", chat_id=m["chat"]["id"],
                              text=("Локальные данные удалены." if text == "/forget" else PRIVACY))
            return
        self.v.save()
        s = self.s
        if text == "/forget":
            return self.show("purge")
        if text == "/stop":
            s["away"] = 0
            return self.show("home", note="Автоответы остановлены. Режим истории управляется отдельно.")
        if text == "/privacy":
            return self.show("privacy")
        if text == "/preview":
            return self.show("preview")
        match = re.fullmatch(r"/start(?:@\w+)? bizChat([1-9]\d{0,15})", text)
        if match and int(match[1]) != self.owner and self.chat(match[1]):
            return self.show("p:"+match[1])
        if text in ("/start", "/menu", "/cancel") or text.startswith("/start "):
            return self.show("home")
        if s["form"] and s["form"]["until"] >= self.now():
            if s["form"]["step"] == "type":
                if not 1 <= len(text) <= 900 or text.startswith("/"):
                    return self.show("type", note="Нужен обычный текст от 1 до 900 знаков.")
                s["form"] = dict(step="review", value=text, until=self.now()+600)
                return self.show("review")
            if s["form"]["step"] == "add":
                if (not re.fullmatch(r"[1-9]\d{0,15}", text) or int(text) >= 2**52
                        or int(text) in (self.owner, self.me) or not self.chat(text)):
                    return self.show("add", note="Нужен числовой ID личного чата.")
                return self.show("p:"+text)
        self.show("home")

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

    def show(self, cmd, mid=None, note=""):
        s = self.s
        now = self.now()
        bits = cmd.split(":")
        page = bits[0]
        if page not in ("type", "review", "save", "add"):
            s["form"] = None
        if page == "closemedia":
            if mid:
                self.api.call("deleteMessage", chat_id=self.owner, message_id=mid)
            return
        if page == "refresh":
            if s["conn"]:
                data = self.api.call("getBusinessConnection", business_connection_id=s["conn"])
                self.connection(data)
            page = "home"
        if page == "away":
            if not s["conn"] or not s["reply"]:
                note = "Сначала подключи профиль и дай боту право отвечать."
            elif s["scope"] == "selected" and not any(p["allow"] and not p["mute"] for p in s["chats"].values()):
                return self.show("chats:0", mid, "Выбери хотя бы один чат или режим «Всем».")
            elif not s["away"]:
                s["away"] = now
            page = "home"
        if page == "back":
            s["away"] = 0
            page = "home"
        if page in {"all", "selected"}:
            if s["scope"] != page:
                s.update(scope=page, away=0)
                note = "Правило сохранено. Для запуска нажми «Я отошёл»."
            page = "audience"
        if page in ("pause", "toggle", "logging"):
            if page == "pause":
                s["pause"] = {900:3600, 3600:14400, 14400:900}[s["pause"]]
            elif page == "toggle":
                s["dialogue"] = not s["dialogue"]
            elif page == "logging":
                s["history"] = True
                note = "Согласие будет предложено при очередном автоответе."
            page = "settings"
        if page == "erase":
            self.v.clear_history()
            s["history"] = False
            note, page = "Локальная история и согласия удалены.", "settings"
        if page == "save":
            if s["form"] and s["form"]["step"] == "review":
                s["text"] = s["form"]["value"]
                note = "Текст сохранён."
            else:
                note = "Черновик истёк. Создай его заново."
            s["form"] = None
            page = "template"
        if page == "preset":
            s["form"] = dict(step="review", value=TEMPLATES[int(bits[1])], until=now+600)
            page = "review"
        if page == "home":
            total = sum(v["allow"] and not v["mute"] for v in s["chats"].values())
            state = ("Профиль подключён" if s["reply"] else
                     ("Нет права отвечать" if s["conn"] else "Ожидаю подключения профиля"))
            target = f"Выбранные · {total}" if s["scope"] == "selected" else "Все доступные, кроме исключений"
            title = ("🟢  Я отошёл   /   отвечаю" if s["away"] else "🌙  Я на месте   /   автоответы выключены")
            text = (f"{title}\n{state}\n\nКому   ·   {target}\n"
                    f"История   ·   {yn(s['history'])}\n\n💬  Твой текст\n{s['text']}")
            rows = [[b("Вернулся  •  выключить", "back") if s["away"] else b("Я отошёл  •  включить", "away")],
                    [b("✎ Текст ответа", "template"), b("Кому отвечать", "audience")],
                    [b("История", "history:0"), b("Настройки", "settings")],
                    [b("Мои чаты", "chats:0"), b("Подключение", "link")]]
        elif page == "link":
            text = ("Подключение профиля\n\n1. В @BotFather включи Secretary Mode.\n"
                    "2. В Telegram открой Настройки → Автоматизация чатов.\n"
                    "3. Подключи этого бота и разреши отвечать в нужных личных чатах.\n\n"
                    "Для точного выбора открой нужный диалог и нажми управление ботом. "
                    "Разрешения на удаление, чтение от твоего имени, подарки и профиль не требуются.")
            rows = [[b("Проверить подключение", "refresh")]] + nav()
        elif page == "audience":
            text = ("Кому отвечать\n\nСейчас — " + ("выбранным" if s["scope"] == "selected" else "всем доступным") +
                    ". Telegram передаёт боту только разрешённые тобой чаты. Исключения действуют в обоих режимах. "
                    "Смена режима останавливает автоответы до нового включения.")
            rows = [[b("Только выбранным", "selected"), b("Всем", "all")],
                    [b("Выбрать собеседников", "chats:0")], [b("Добавить по ID", "add")]] + nav()
        elif page == "add":
            s["form"] = dict(step="add", until=now+600)
            text = ("Отправь числовой Telegram ID собеседника. Открыть его карточку можно и через "
                    "«Управление ботом» в нужном чате. На следующем шаге подтверди выбор.")
            rows = [[b("‹ Предыдущий шаг", "audience")]] + nav("audience")
        elif page == "template":
            text = "Текст автоответа\n\n" + s["text"]
            rows = [[b("Написать свой", "type")], [b("За рулём", "preset:1"), b("На встрече", "preset:2")],
                    [b("Сплю", "preset:3"), b("Обычный", "preset:0")], [b("Пример сообщения", "preview")]] + nav()
        elif page == "preview":
            text = "Так выглядит первый ответ\n\n🤖 Автоответ Димы\n"+s["text"]
            if s["dialogue"]:
                text += "\n\nЕсли важно, напиши «срочно»."
            if s["history"]:
                text += "\n\nДля чатов без согласия добавится предложение включить историю."
            rows = nav("template")
        elif page == "type":
            s["form"] = dict(step="type", until=now+600)
            text = ("Шаг 1 из 2  ·  Новый текст\n\nОтправь до 900 знаков одним сообщением. "
                    "До подтверждения действует прежний ответ.")
            rows = [[b("‹ Предыдущий шаг", "template")]] + nav("template")
        elif page == "review":
            if not s["form"] or s["form"]["step"] != "review":
                return self.show("template", mid)
            text = "Шаг 2 из 2  ·  Проверка\n\n🤖 Автоответ Димы\n"+s["form"]["value"]
            rows = [[b("✓ Сохранить", "save")], [b("‹ Предыдущий шаг", "type")]] + nav("template")
        elif page == "settings":
            text = ("Настройки\n\nПовтор ответа ограничен для каждого чата отдельно. "
                    "После твоего личного ответа бот делает перерыв на час. "
                    "Короткий диалог обрабатывает вопросы о времени, звонке и слово «срочно». "
                    "История при включении работает и когда ты на месте, только с согласия собеседника.")
            duration = {900:"15 мин",3600:"1 ч",14400:"4 ч"}[s["pause"]]
            rows = [[b("Повтор через "+duration+"  ↻", "pause")],
                    [b("Короткий диалог  ·  "+yn(s["dialogue"]), "toggle")],
                    [b("Отключить и стереть историю", "purge") if s["history"] else
                     b("Включить историю", "privacy")], [b("Как хранятся данные", "privacy")]] + nav()
        elif page == "privacy":
            text = (PRIVACY+"\n\nНовые сообщения — до 7 дней, всего до 2500 записей. "
                    "Сохраняются текст, до трёх прежних версий и обычные фото, голосовые, кружки "
                    "до 10 МиБ каждое. При удалении останется отметка без содержимого. "
                    "Команда /forget доступна собеседнику. История зашифрована на сервере.")
            rows = ([[b("Предлагать историю", "logging")]] if not s["history"] else
                    [[b("Отключить и стереть", "purge")]]) + nav("settings")
        elif page == "purge":
            text = "Удалить локальную историю всех диалогов, вложения и согласия? Восстановить их не получится."
            rows = [[b("Да, удалить всё", "erase")]] + nav("settings")
        elif page in ("chats", "history"):
            hist = page == "history"
            index = int(bits[1]) if len(bits)>1 else 0
            have = {e["cid"] for e in s["events"]}
            ids = sorted((k for k in s["chats"] if not hist or k in have),
                         key=lambda k:s["chats"][k]["last"], reverse=True)
            index = min(index, max(0, (len(ids)-1)//7))
            text = ("История  ·  7 дней\nВыбери диалог." if hist else
                    "Мои чаты\n✓ выбран   ·   — не выбран   ·   × исключён")
            if not ids:
                text += ("\n\nПока нет сохранённых сообщений. Проверь настройки и согласие собеседника."
                         if hist else "\n\nЗдесь появятся доступные чаты после новых сообщений. Можно добавить ID вручную.")
            rows = []
            for cid in ids[index*7:index*7+7]:
                p = s["chats"][cid]
                icon = "×" if p["mute"] else ("✓" if s["scope"] == "all" or p["allow"] else "—")
                rows.append([b(icon+"  "+p["name"], ("h:"+cid+":0") if hist else ("p:"+cid))])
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
        elif page in ("p","allow","mute","del","confirm","h","view","old","file","resume"):
            cid = bits[1]
            p = s["chats"].get(cid)
            if not p:
                return self.show("chats:0", mid, "Чат уже очищен.")
            if page == "del":
                self.v.forget(cid)
                return self.show("chats:0", mid, "Данные чата удалены. В режиме «Всем» новые сообщения снова подходят.")
            if page == "confirm":
                text = f"Стереть историю и настройки для {p['name']}? Исключение из автоответов тоже сбросится."
                rows = [[b("Стереть", "del:"+cid)]] + nav("p:"+cid)
            elif page in ("h","view","old","file"):
                text, rows = self.history_page(cid, p, bits, KINDS)
            else:
                if page == "allow":
                    p.update(allow=True, mute=False)
                if page == "mute":
                    p.update(allow=False, mute=True)
                if page == "resume":
                    p["snooze"] = 0
                state = "исключён" if p["mute"] else ("выбран" if p["allow"] or s["scope"]=="all" else "не выбран")
                text = (f"{p['name']}\nID  ·  {cid}\n\nАвтоответ  ·  {state}\nИстория  ·  "
                        + ("согласие есть" if p["consent"] else "выключена"))
                rows = [[b("✓ Выбрать", "allow:"+cid), b("Исключить", "mute:"+cid)]]
                if p["snooze"] > now:
                    text += "\nПауза до "+self.stamp(p["snooze"])
                    rows.append([b("Снять паузу", "resume:"+cid)])
                rows += [[b("История", "h:"+cid+":0")], [b("Очистить чат", "confirm:"+cid)]] + nav("chats:0")
        else:
            return self.show("home", mid)
        if note:
            text = note + "\n\n" + text
        self.v.save()
        payload = dict(chat_id=self.owner, text=text, reply_markup={"inline_keyboard": rows},
                       link_preview_options={"is_disabled":True})
        if mid:
            try:
                self.api.call("editMessageText", message_id=mid, **payload)
                return
            except ApiError as ex:
                if ex.code == 400:
                    return
                raise
        self.api.call("sendMessage", protect_content=True, **payload)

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
