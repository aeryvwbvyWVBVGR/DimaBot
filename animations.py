"""Small emoji mosaics. Workers may only edit the message we just sent."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

from telegram_api import ApiError

LABELS = {
    "gogo": "❤️ Сердце", "bloom": "🌷 Тюльпан",
    "star": "⭐ Звезда", "fire": "🔥 Пламя",
    "wave": "🌊 Волна", "party": "🎆 Салют",
}
HEART = (
    ".........",
    "..##.##..",
    ".#######.",
    ".#######.",
    ".#######.",
    "..#####..",
    "...###...",
    "....#....",
    ".........",
)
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


FRAMES = {name: tuple(fn()) for name, fn in (
    ("gogo", hearts), ("bloom", bloom), ("star", stars),
    ("fire", flames), ("wave", waves), ("party", party))}
COMMANDS = {"/"+name for name in FRAMES} | {"/stopfx"}


class Animator:
    """One current animation per destination. No references to the bot or its vault."""

    def __init__(self, api, interval=1.1):
        self.api = api
        self.interval = interval
        self.pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="emoji")
        self.active = {}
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

    def start(self, name, chat_id, connection=""):
        self.cancel(connection, chat_id)
        if name == "stopfx":
            return
        with self.lock:
            if len(self.active) >= 6:
                raise ApiError(429)
        target = dict(chat_id=chat_id)
        if connection:
            target["business_connection_id"] = connection
        frames = FRAMES[name]
        result = self.api.call("sendMessage", text=frames[0], **target)
        mid = result.get("message_id")
        if not mid:
            raise ApiError(400)
        stop = Event()
        key = (connection, chat_id)
        with self.lock:
            self.active[key] = (mid, stop)
        return self.pool.submit(self._play, key, stop, dict(target, message_id=mid), frames[1:])

    def _play(self, key, stop, target, frames):
        try:
            for text in frames:
                if stop.wait(self.interval):
                    return
                for attempt in range(2):
                    try:
                        self.api.call("editMessageText", text=text, **target)
                        break
                    except ApiError as ex:
                        if ex.unchanged:
                            break
                        if ex.code != 429 or attempt or ex.retry_after > 15:
                            print("Анимация остановлена. Telegram", ex.code, flush=True)
                            return
                        if stop.wait(max(1, ex.retry_after)):
                            return
        finally:
            with self.lock:
                if self.active.get(key, (0, None))[1] is stop:
                    self.active.pop(key)
