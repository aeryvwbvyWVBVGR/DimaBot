"""Emoji edits on an explicit owner command or a private bot preview."""
from collections import deque
from pathlib import Path
from time import monotonic
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import magic
from magic import HEART
from telegram_api import ApiError

LABELS = {
    "gogo": "❤️ Сердца", "smooth": "🎞 Плавно",
    "pulse": "💓 Пульс", "bloom": "🌷 Тюльпан",
    "star": "⭐ Звезда", "fire": "🔥 Пламя",
    "wave": "🌊 Волна", "party": "🎆 Салют",
}
BUD = (
    ".........",
    "..#.#.#..",
    "..#####..",
    "..#####..",
    "...###...",
    "....s....",
    "..s.s.s..",
    "...sss...",
    "....s....",
)
STAR = (
    "....#....",
    "....#....",
    "...###...",
    "#########",
    ".#######.",
    "..#####..",
    "..##.##..",
    ".##...##.",
    ".#.....#.",
)


def draw(pixel):
    return "\n".join("".join(pixel(x, y) for x in range(9)) for y in range(9))


def hearts():
    # A pulse, two lobes, then a diagonal highlight and the full silhouette.
    for radius in (0, 1, 2, 1, 2, 3):
        yield draw(lambda x, y: "❤️" if HEART[y][x] == "#" and
                   max(abs(x-4), abs(y-4)) <= radius else "🤍")
    for band in (4, 7, 10, 15):
        yield draw(lambda x, y: "🤍" if HEART[y][x] == "." else
                   ("🩷" if band <= x+y < band+3 else "❤️"))


def bloom():
    for top in range(8, 0, -1):
        def flower(x, y):
            if y < top:
                return "🤍"
            part = BUD[y][x]
            if part == "s" or (x == 4 and top >= 5):
                return "💚"
            if part == "#":
                return "🩷" if x == 4 or y == 1 else "❤️"
            return "🤍"
        yield draw(flower)
    for lights in ({(0, 2), (7, 0)}, {(1, 0), (8, 3), (0, 5), (7, 5)}):
        yield draw(lambda x, y: "✨" if (x, y) in lights else flower(x, y))


def stars():
    for t in range(5):
        yield draw(lambda x, y: "⭐" if (x, y) == (8-t, t) else
                   "✨" if x+y == 8 and t-3 <= y < t else "💙")
    for radius in (1, 2, 3, 4, 3, 4):
        yield draw(lambda x, y: "💛" if STAR[y][x] == "#" and
                   max(abs(x-4), abs(y-4)) <= radius else "💙")


def flames():
    for t in range(10):
        def flame(x, y):
            h = 8-y
            curve = (-1, 0, 1, 0)[(h+t) % 4] if h > 4 else 0
            d = abs(x - 4 - curve)
            if h > 2+t or d > (2, 3, 3, 3, 2, 1, 1, 0, 0)[h]:
                return "🖤"
            heat = h + d*2 + (x+t+h) % 3
            return "💛" if heat <= 3 else ("🧡" if heat <= 7 else "❤️")
        yield draw(flame)


def waves():
    for t in range(10):
        def ocean(x, y):
            level = (4, 3, 3, 4, 5, 6, 6, 5)[(x-t) % 8]
            if (x, y) == (8-min(t, 8), (6, 5, 4, 2, 1, 1, 2, 4, 6, 7)[t]):
                return "🐬"
            if t >= 7 and (x, y) == (15-t, (4, 2, 1)[t-7]):
                return "🐬"
            if (x, y) == (7, 1):
                return "☀️"
            if y < level:
                return "🤍"
            return ("🩵", "💙", "💙", "💜")[min(3, y-level)]
        yield draw(ocean)


def party():
    for height in (8, 6, 4):
        yield draw(lambda x, y: "🚀" if (x, y) == (4, height) else
                   "✨" if x == 4 and height < y <= height+2 else "🖤")
    for radius in (1, 2, 3, 4, 5, 6, 4):
        def spark(x, y):
            a, b = abs(x-4), abs(y-4)
            if a == b == 0:
                return "🎉" if radius > 4 else "💛"
            if not (a == b or a*b == 0):
                return "🖤"
            distance = radius - max(a, b)
            return ("💜", "🩷", "💛", "✨")[distance] if 0 <= distance <= 3 else "🖤"
        yield draw(spark)


FRAMES = {"gogo": magic.FRAMES}
FRAMES.update({name: tuple(fn()) for name, fn in (
    ("pulse", hearts), ("bloom", bloom), ("star", stars),
    ("fire", flames), ("wave", waves), ("party", party))})
COMMANDS = {"/"+name: name for name in (*LABELS, "stopfx")}
COMMANDS.update({"/magic": "gogo", "❤️ magic": "gogo", "❤ magic": "gogo"})
MOVIE = Path(__file__).parent / "assets" / "magic.mp4"


class Animator:
    """One current animation per destination. No references to the bot or its vault."""

    def __init__(self, api, interval=None):
        self.api = api
        self.interval = interval
        self.pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="emoji")
        self.active = {}
        # The poll thread may still get a final edit after the worker finishes.
        self.recent = deque(maxlen=32)
        self.lock = Lock()

    def cancel(self, connection=None, chat_id=None, deleted=None):
        with self.lock:
            for (conn, chat), (mid, stop) in list(self.active.items()):
                if connection is not None and conn != connection:
                    continue
                if chat_id is not None and chat != chat_id:
                    continue
                if deleted is None or mid in deleted:
                    stop.set()
                    self.active.pop((conn, chat))

    def close(self):
        self.cancel()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def observe_edit(self, connection, chat_id, message):
        """Ignore echoes of our frames. Stop if the owner types over the animation."""
        mid = message.get("message_id")
        for conn, chat, source, name in reversed(self.recent):
            if (conn, chat, source) != (connection, chat_id, mid):
                continue
            if name == "smooth":
                return bool(message.get("animation"))
            if message.get("text") in FRAMES[name]:
                return True
            self.cancel(connection, chat_id, {mid})
            break
        return False

    def start(self, name, chat_id, connection="", source_id=None):
        self.cancel(connection, chat_id)
        if name == "stopfx":
            return
        with self.lock:
            if len(self.active) >= 6:
                raise ApiError(429)
        target = dict(chat_id=chat_id)
        if connection:
            target.update(business_connection_id=connection, message_id=source_id)
            if not source_id:
                raise ApiError(400)
        key = (connection, chat_id)
        film = name == "smooth"
        if film:
            try:
                data = MOVIE.read_bytes()
            except OSError:
                raise ApiError(500) from None

        def first():
            if film:
                return self.api.send_effect(data, **target)
            method = "editMessageText" if "message_id" in target else "sendMessage"
            return self.api.call(method, text=FRAMES[name][0], **target)

        started = monotonic()
        try:
            result = first()
        except ApiError as ex:
            # Only a definitive edit refusal permits a separate message. Never
            # recreate a deleted command or duplicate an ambiguous network send.
            if not connection or ex.code != 400 or not ex.uneditable:
                raise
            target.pop("message_id")
            started = monotonic()
            result = first()
        if connection and "message_id" in target:
            self.recent.append((*key, source_id, name))
        if film:
            return
        if "message_id" not in target:
            if not isinstance(result, dict) or not result.get("message_id"):
                raise ApiError(400)
            target["message_id"] = result["message_id"]
            if connection:
                self.recent.append((*key, target["message_id"], name))
        stop = Event()
        with self.lock:
            self.active[key] = (target["message_id"], stop)
        return self.pool.submit(self._play, key, stop, target, name, started)

    def _play(self, key, stop, target, name, started):
        try:
            with self.api.edit_stream(**target) as edit:
                self._run_frames(stop, name, started, edit)
        finally:
            with self.lock:
                if self.active.get(key, (0, None))[1] is stop:
                    self.active.pop(key)

    def _run_frames(self, stop, name, started, edit):
        floor = 0
        for i, text in enumerate(FRAMES[name][1:]):
            delay = self.interval
            if delay is None:
                delay = magic.DELAYS[i] if name == "gogo" else 0.26
            # Count the time spent waiting for Telegram as part of this frame.
            # If a request ran late, never accumulate debt or skip a pattern.
            if stop.wait(max(0, started + max(delay, floor) - monotonic())):
                return
            for attempt in range(2):
                started = monotonic()
                try:
                    edit(text)
                    break
                except ApiError as ex:
                    if ex.unchanged:
                        break
                    if ex.code in (0, 502, 503, 504) and not attempt:
                        # Repeating this same edit is safe, including after a lost response.
                        if stop.wait(0.35):
                            return
                        continue
                    if ex.code != 429 or attempt or ex.retry_after > 15:
                        print("Анимация остановлена. Telegram", ex.code, flush=True)
                        return
                    floor = 1.05
                    if stop.wait(max(1, ex.retry_after)):
                        return
