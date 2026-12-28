"""One owner, one polling process. Encrypted snapshots and encrypted, bounded media."""
import json
import os
import secrets

from pathlib import Path
from cryptography.fernet import Fernet
from telegram_api import MB, MAX_FILE

DAY = 86400
LIMIT = 256 * MB
DEFAULT = "Я сейчас отошёл. Напиши, пожалуйста, что нужно. Отвечу, когда вернусь."


def initial():
    return dict(away=0, scope="selected", text=DEFAULT, pause=3600, dialogue=False,
                activity_pause=300, activity_until=0, online_hold=False, resume_at=0,
                phone_open=False, phone_at=0,
                alarm=None, standby_until=0, call_name="", call_after=0, call_status="",
                test_after=0, test_status="",
                version=4, mode="local", route="profile", manual=3600, schedule="", timer=0,
                until=0, style="friendly", length="normal", daily=50, used=0, budget_day="",
                outcome="", at=0, received=0, delivered=0, error="", ai_status="",
                history=False, conn="", reply=False, chats={}, events=[], offset=0,
                batch_time=0, form=None, rates=[], alerts=[], days=7)


def atomic(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as file:
        file.write(value)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)


class Vault:
    def __init__(self, root, key, owner, bot):
        self.cipher = Fernet(key)
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.media = self.root / "media"
        self.media.mkdir(mode=0o700, exist_ok=True)
        self.file = self.root / "state.enc"
        self.who = [int(owner), int(bot)]
        if self.file.exists():
            obj = json.loads(self.cipher.decrypt(self.file.read_bytes()))
            if obj["who"] != self.who:
                raise ValueError("База принадлежит другому владельцу или боту")
            state = obj["state"]
            # Older builds used "dialogue" for the two local modes.
            self.s = {**initial(), **state}
            if state.get("version", 2) < 3:
                # A paid provider must be selected explicitly after upgrading.
                self.s["version"] = 3
                if state.get("mode") == "ai":
                    self.s.update(mode="local", ai_status="")
                    for peer in self.s["chats"].values():
                        peer.update(ai_ok=0, ai_asked=0)
            if "mode" not in state:
                self.s["mode"] = "script" if state.get("dialogue") else "fixed"
                self.s["form"] = None
            if state.get("version", 2) < 4:
                # "Every time" used to be enabled even by the general 24/7 switch.
                # In script mode zero already meant a single greeting.
                mode = self.s["mode"]
                if mode != "script" and not self.s["pause"]:
                    self.s["pause"] = 3600
                for peer in self.s["chats"].values():
                    if mode == "fixed" or peer.get("ai_declined"):
                        peer["template_at"] = peer.get("sent", 0)
                    elif mode == "script":
                        peer["template_at"] = peer.get("greeted", 0)
                self.s["version"] = 4
        else:
            self.s = initial()
        self.gc = True
        self.save()

    def save(self):
        blob = json.dumps(dict(who=self.who, state=self.s), ensure_ascii=False).encode()
        atomic(self.file, self.cipher.encrypt(blob))
        if self.gc:
            keep = {e.get("blob") for e in self.s["events"]}
            for path in self.media.glob("*.enc"):
                if path.name not in keep:
                    path.unlink(missing_ok=True)
            self.gc = False

    def store(self, data):
        if not data or len(data) > MAX_FILE:
            return None
        encrypted = self.cipher.encrypt(data)
        if sum(p.stat().st_size for p in self.media.glob("*.enc")) + len(encrypted) > LIMIT:
            return None
        name = secrets.token_hex(16) + ".enc"
        atomic(self.media / name, encrypted)
        self.gc = True
        return name

    def read(self, name):
        return self.cipher.decrypt((self.media / name).read_bytes())

    def prune(self, now):
        s = self.s
        if s["until"] and now >= s["until"]:
            s.update(away=0, until=0, outcome="⏲ Автоответы выключил таймер.", at=now)
        old = len(s["events"])
        s["events"] = [e for e in s["events"] if e["date"] > now - s["days"] * DAY][-2500:]
        if old != len(s["events"]):
            self.gc = True
        for cid, p in list(s["chats"].items()):
            if now - p["last"] > 30 * DAY:
                self.forget(cid)
        if s["form"] and s["form"]["until"] <= now:
            s["form"] = None
        s["rates"] = [v for v in s["rates"] if now-60 < v]
        s["alerts"] = [v for v in s["alerts"] if now-3600 < v]

    def forget(self, cid=None):
        s = self.s
        s["events"] = [e for e in s["events"] if cid is not None and e["cid"] != cid]
        if cid is None:
            s["chats"].clear()
            s["form"] = None
        else:
            s["chats"].pop(cid, None)
        self.gc = True

    def clear_history(self):
        self.s["events"].clear()
        for p in self.s["chats"].values():
            p["consent"] = p["asked"] = 0
        self.gc = True
