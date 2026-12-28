"""Emoji edits on an explicit owner command or a private bot preview."""
from collections import deque
from time import monotonic
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import heart
from patterns import FRAMES, LABELS
from telegram_api import ApiError

COMMANDS = {"/"+name: name for name in (*LABELS, "stopfx")}
STEP = 0.30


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
        def first():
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
                delay = heart.DELAYS[i] if name == "gogo" else STEP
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
