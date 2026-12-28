"""Emoji edits on an explicit owner command or a private bot preview."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from time import monotonic
from threading import Event, Lock

import heart
from patterns import FRAMES, LABELS
from telegram_api import ApiError

COMMANDS = {"/"+name: name for name in (*LABELS, "stopfx")}
STEP = 0.21
# Delay between successful edits after a short Telegram rate limit, in seconds.
RECOVERY = (1.05, 0.90, 0.75, 0.60, 0.45, 0.35, 0.29, 0.25, 0.22)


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
        key = (connection, chat_id)
        target = dict(chat_id=chat_id)
        first = FRAMES[name][0]
        with ExitStack() as resources:
            edit = None
            if connection:
                if not source_id:
                    raise ApiError(400)
                target["business_connection_id"] = connection
                edit = resources.enter_context(self.api.edit_stream(message_id=source_id, **target))
                started = monotonic()
                try:
                    edit(first)
                except ApiError as ex:
                    # Only a definitive edit refusal permits a separate message.
                    if ex.code != 400 or not ex.uneditable:
                        raise
                    resources.close()
                    edit = None
            if edit is None:
                started = monotonic()
                result = self.api.call("sendMessage", text=first, **target)
                if not isinstance(result, dict) or not result.get("message_id"):
                    raise ApiError(400)
                source_id = result["message_id"]
                edit = resources.enter_context(self.api.edit_stream(message_id=source_id, **target))
            if connection:
                self.recent.append((*key, source_id, name))

            stop = Event()
            with self.lock:
                self.active[key] = (source_id, stop)
            resources.callback(self._done, key, stop)
            # Transfer the already open stream to the worker. Its completion
            # callback also releases the stream if cancelled before it starts.
            future = self.pool.submit(self._run_frames, stop, name, started, edit)
            cleanup = resources.pop_all()
            future.add_done_callback(lambda _: cleanup.close())
            return future

    def _done(self, key, stop):
        with self.lock:
            if self.active.get(key, (0, None))[1] is stop:
                self.active.pop(key)

    def _run_frames(self, stop, name, started, edit):
        deadline = started
        recovery = iter(())
        for i, text in enumerate(FRAMES[name][1:]):
            delay = self.interval
            if delay is None:
                delay = heart.DELAYS[i] if name == "gogo" else STEP

            # Follow one timeline, including round trips. Correct minor drift
            # gradually and never fire a burst to make up for a slow response.
            floor = next(recovery, 0)
            deadline = max(deadline + delay, started + max(delay*.5, floor))
            due = max(deadline, started + delay*.85)
            if stop.wait(max(0, due - monotonic())):
                return
            for attempt in range(2):
                started = monotonic()
                if attempt:
                    deadline = started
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
                    if stop.wait(max(1, ex.retry_after)):
                        return
                    recovery = iter(RECOVERY)
