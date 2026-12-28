"""Owner activity and an optional iPhone signal. Only the polling thread touches the vault."""
import asyncio
from contextlib import contextmanager
import hmac
import os
import re
from threading import Lock, Thread

PAUSES = {60: "1 мин", 300: "5 мин", 600: "10 мин", 900: "15 мин", 0: "Выкл"}


class Phone:
    """An open/close pair between two polls must also invalidate pending replies."""
    def __init__(self, clock):
        self.clock = clock
        self.lock = Lock()
        self.enabled = False
        self.event = (0, False, 0)

    def signal(self, opened):
        with self.lock:
            self.event = (self.event[0]+1, opened, int(self.clock()))

    def read(self):
        with self.lock:
            return self.event


class Activity:
    def sync_phone(self):
        seq, opened, at = self.phone.read()
        if seq == self.phone_seq:
            return
        self.phone_seq = seq
        self.reset_context()
        self.s.update(phone_open=opened, phone_at=at, activity_until=0)
        if not opened:
            self.s["resume_at"] = at

    def active_note(self):
        s = self.s
        if s["online_hold"]:
            return "⏸ Ты на связи · снять паузу /offline"
        # HTTP can change the signal while the poller is generating or waiting.
        seq, opened, _ = self.phone.read()
        if seq != self.phone_seq or (self.phone.enabled and (opened or s["phone_open"])):
            return "📱 Telegram открыт на iPhone · ответы на паузе"
        if s["standby_until"] > self.now():
            return "🟡 Жду твоих сообщений · пауза до " + self.stamp(s["standby_until"])
        if s["activity_until"] > self.now():
            return "✋ Ты недавно писал · пауза до " + self.stamp(s["activity_until"])
        return ""

    def mark_activity(self, when):
        s, now = self.s, self.now()
        if not -20 <= now-when <= 180 or when < s["resume_at"]:
            return
        if s["standby_until"] > now:
            until = min(when, now) + (s["activity_pause"] or 300)
            s["standby_until"] = max(s["standby_until"], until)
        if not s["activity_pause"] or s["online_hold"] or (self.phone.enabled and s["phone_open"]):
            return
        until = min(when, now) + s["activity_pause"]
        if until > now:
            s["activity_until"] = max(s["activity_until"], until)
            self.reset_context()

    def hold_answers(self, online):
        self.reset_context()
        self.s.update(online_hold=online, activity_until=0)
        if not online:
            self.s["standby_until"] = 0
            self.s["resume_at"] = self.now()
            if self.phone.enabled:
                self.phone.signal(False)
                self.sync_phone()


def phone_app(phone, key):
    from aiohttp import web

    async def set_presence(request):
        provided = request.headers.get("X-Presence-Key", "").encode()
        if not hmac.compare_digest(provided, key.encode()):
            raise web.HTTPUnauthorized()
        phone.signal(request.path == "/online")
        return web.Response(status=204, headers={"Cache-Control": "no-store"})

    async def health(request):
        return web.Response(text="OK")

    app = web.Application(client_max_size=1024)
    app.router.add_get("/health", health)
    app.router.add_post("/online", set_presence)
    app.router.add_post("/offline", set_presence)
    return app


@contextmanager
def phone_service(phone, host="0.0.0.0"):
    """Opt in with a separate, narrowly scoped key. No Telegram webhook or credentials."""
    key = os.getenv("DIMA_PRESENCE_KEY", "").strip()
    if not key:
        yield None
        return
    if (not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", key)
            or key in {os.getenv("BOT_TOKEN", "").strip(), os.getenv("DIMA_DATA_KEY", "").strip()}):
        raise SystemExit("Для DIMA_PRESENCE_KEY нужен отдельный случайный ключ из 32–128 символов A–Z, a–z, 0–9, _ или -.")
    from aiohttp import web
    port = int(os.getenv("PORT", "8080"))
    loop = asyncio.new_event_loop()
    runner = web.AppRunner(phone_app(phone, key), access_log=None, shutdown_timeout=2)

    async def start():
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        return runner.addresses[0][1]

    thread = Thread(target=loop.run_forever, name="presence", daemon=True)
    thread.start()
    try:
        actual = asyncio.run_coroutine_threadsafe(start(), loop).result(10)
        phone.enabled = True
        yield actual
    finally:
        phone.enabled = False
        try:
            asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result(5)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join()
            loop.close()
