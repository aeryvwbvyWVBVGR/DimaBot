"""Private Telegram secretary. There is no user session or third-party chat service."""
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from telegram_api import ApiError, MAX_FILE
from vault import DAY
from wording import KINDS, PRIVACY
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
    def __init__(self, api, vault, clock=time.time):
        self.api = api
        self.v = vault
        self.s = vault.s
        self.owner, self.me = vault.who
        self.clock = clock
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
        self.v.prune(now)
        try:
            if "business_connection" in u:
                self.connection(u["business_connection"])
            elif "deleted_business_messages" in u:
                d = u["deleted_business_messages"]
                if s["conn"] and d["business_connection_id"] == s["conn"]:
                    self.deleted(str(d["chat"]["id"]), set(d["message_ids"]))
            elif "business_message" in u or "edited_business_message" in u:
                self.business(u.get("business_message") or u["edited_business_message"],
                              "edited_business_message" in u)
            elif "callback_query" in u:
                self.callback(u["callback_query"])
            elif "message" in u:
                self.control(u["message"])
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
                self.v.forget()
                s.update(conn="", reply=False, away=0, history=False, scope="selected")
            return
        if s["conn"] != b["id"]:
            if s["conn"]:
                self.v.forget()
            s.update(conn=b["id"], away=0, history=False, scope="selected")
        s["reply"] = bool((b.get("rights") or {}).get("can_reply", b.get("can_reply", False)))
        if not s["reply"]:
            s["away"] = 0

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

    def business(self, m, edit):
        s, now = self.s, self.now()
        b_id = m.get("business_connection_id")
        if not b_id or m.get("chat", {}).get("type") != "private":
            return
        if not s["conn"]:
            self.connection(self.api.call("getBusinessConnection", business_connection_id=b_id))
        if not s["conn"] or s["conn"] != b_id:
            return
        who = m.get("from", {})
        cid = str(m["chat"]["id"])
        outgoing = who.get("id") == self.owner
        if cid == str(self.owner) or not cid.isdecimal() or who.get("is_bot"):
            return
        if not outgoing and str(who.get("id")) != cid:
            return
        if m.get("sender_business_bot") or m.get("is_from_offline") or m.get("via_bot") or m.get("is_automatic_forward"):
            return
        if not outgoing and m.get("text", "").strip().lower() == "/forget" and not edit:
            self.v.forget(cid)
            if s["reply"] and 0 <= now - m["date"] < 180:
                self.say(cid, "Локальная история и настройки этого чата удалены.", False)
            return
        if not eligible(m):
            if outgoing and not edit and cid in s["chats"]:
                s["chats"][cid]["snooze"] = max(s["chats"][cid]["snooze"], m["date"] + 3600)
            if edit and m.get("message_id"):
                self.deleted(cid, {m["message_id"]}, mark=False)
            return
        if edit:
            self.record(cid, m, "Я" if outgoing else "Собеседник", True)
            return
        p = self.chat(cid, label(m["chat"] if outgoing else who))
        if not p:
            return
        if outgoing:
            self.record(cid, m, "Я")
            p["snooze"] = max(p["snooze"], m["date"] + 3600)
            return
        text = (m.get("text") or "").strip().lower()
        fresh = -20 <= now - m["date"] <= 180 and s["reply"]
        if text in {"/agree", "/privacy", "/forget"}:
            if not fresh or p["mute"] or len(s["rates"]) >= 12:
                return
            if text == "/agree" and s["history"] and p["asked"] and 0 <= now-p["asked"] < DAY:
                p["consent"], p["asked"] = now, 0
                self.say(cid, "История включена для новых сообщений. Для очистки отправь /forget.", False)
            elif text == "/privacy":
                self.say(cid, PRIVACY, False)
            return
        self.record(cid, m, "Собеседник")
        if (not fresh or not s["away"] or m["date"] < s["away"] or p["snooze"] > now
                or p["mute"] or (s["scope"] != "all" and not p["allow"])):
            return
        if text.startswith("/") or len(s["rates"]) >= 12:
            return
        recent = p["sent"] >= s["away"] and now - p["sent"] < s["pause"]
        urgent = s["dialogue"] and bool(re.search(r"\b(срочно|срочная|срочный|срочное|срочняк)\b", text))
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
        elif (s["dialogue"] and p["intent"] == "first" and now-p["sent"] >= 10
              and re.search(r"\b(когда|позвони|перезвони|набери|во сколько)\b", text)):
            p["intent"] = "follow"
            ans = ("В какое время удобно созвониться? Оставь время в этом чате для Димы."
                   if re.search(r"позвони|перезвони|набери", text)
                   else "Пока не знаю, когда Дима освободится. Напиши, пожалуйста, к какому времени нужен ответ.")
        elif (s["dialogue"] and p["intent"] == "follow" and now-p["sent"] >= 5
              and re.search(r"\b(сегодня|завтра|вечером|утром|после обеда|через час|(?:[01]?\d|2[0-3])(?:[:.]\d\d)?)\b", text)):
            p["intent"] = "done"
            ans = "Спасибо, время есть в чате. Дима сам подтвердит, когда сможет."
        else:
            return
        if s["history"] and not p["consent"] and (not p["asked"] or now-p["asked"] >= DAY):
            p["asked"] = now
            ans += (f"\n\nСогласен на историю у Димы на срок до {s['days']} дн.? "
                    "Текст, правки, отметки удаления, фото, голосовые и кружки. "
                    "Если да, отправь /agree. Без согласия история выключена. "
                    "/forget — удалить данные, /privacy — условия.")
        p["sent"] = now
        self.say(cid, ans, True)

    def say(self, cid, text, keep):
        if len(self.s["rates"]) >= 12:
            return
        self.s["rates"].append(self.now())
        # Commit before the network side effect. Never retry an ambiguous send.
        self.v.save()
        result = self.api.call("sendMessage", business_connection_id=self.s["conn"],
                               chat_id=int(cid), text="🤖 Автоответ Димы\n" + text,
                               link_preview_options={"is_disabled": True})
        if keep and isinstance(result, dict) and eligible(result):
            self.record(cid, result, "Бот")
