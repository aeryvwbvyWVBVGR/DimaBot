"""Entry point for private long polling on a single Linux host."""
import base64
import fcntl
import os
from pathlib import Path
import signal
import sys
import time
from cryptography.fernet import InvalidToken, Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from assistant_bot import Bot
from presence import phone_service
from telegram_api import Telegram, ApiError, UPDATES
from vault import Vault, DAY


def validate(api):
    me = api.call("getMe")
    if not me.get("can_connect_to_business"):
        print("Профиль недоступен без Secretary Mode. Чат с ботом доступен.", flush=True)
    if api.call("getWebhookInfo").get("url"):
        raise ValueError("У бота уже работает webhook. Возьми отдельного бота. Webhook оставлен без изменений.")
    return me


def configure_menu(api, owner):
    public = [("start","Познакомиться с помощником"), ("privacy","Как работают данные"),
              ("noai","Отключить ИИ"), ("quiet","Остановить автоответы"),
              ("resume","Снять отказ от автоответов"), ("forget","Стереть мои данные")]
    api.call("setMyCommands", commands=[dict(command=k,description=v) for k,v in public])
    commands = [("start","Открыть меню"), ("stop","Остановить автоответы"),
                ("test","Попробовать бесплатный ИИ"), ("free","Выбрать и включить бесплатный ИИ"),
                ("status","Проверить подключение и причины пропусков"),
                ("alerts","Срочные сообщения, напоминания и звонки"),
                ("calltest","Проверить звонок CallMeBot с подтверждением"),
                ("animations","Посмотреть анимации"), ("stopfx","Остановить предпросмотр"),
                ("presence","Пауза, когда я онлайн"), ("online","Я на связи · приостановить ответы"),
                ("offline","Снять общую паузу"), ("settings","Открыть настройки"),
                ("preview","Посмотреть пример ответа"), ("privacy","Как работают данные"),
                ("forget","Удалить историю после подтверждения")]
    api.call("setMyCommands", scope={"type":"chat", "chat_id":owner},
             commands=[dict(command=k,description=v) for k,v in commands])


def poll(bot, stopping, sleep=time.sleep):
    wait = 1
    last_cleanup = 0
    while not stopping():
        now = bot.now()
        if now-last_cleanup >= 120:
            bot.cleanup()
            bot.v.save()
            last_cleanup = now
        offset = bot.s["offset"] if now-bot.s["batch_time"] < 7*DAY else 0
        try:
            timeout = bot.alarm_timeout()
            if bot.tasks or bot.deferred or bot.call_job:
                timeout = min(timeout, 1)
            batch = bot.api.call("getUpdates", offset=offset, allowed_updates=UPDATES,
                                 timeout=timeout, limit=25)
        except ApiError as ex:
            if ex.code in (401, 404, 409):
                print("Проверь токен и отсутствие второй копии бота.", ex.code, flush=True)
                return 2
            sleep(max(wait, ex.retry_after))
            wait = min(wait*2, 60)
            continue
        wait = 1
        if bot.phone.read()[0] != bot.phone_seq:
            bot.sync_phone()
            bot.v.save()
        for update in batch:
            if stopping():
                break
            try:
                bot.process(update)
            except ApiError as ex:
                print("Telegram не принял операцию. Код", ex.code, flush=True)
                if ex.retry_after:
                    sleep(ex.retry_after)
            except (ValueError, KeyError, TypeError, IndexError, AttributeError) as ex:
                # A malformed update must not block other chats. No user payload in logs.
                print("Пропущено обновление:", type(ex).__name__, flush=True)
        if not stopping() and (bot.tasks or bot.deferred or bot.call_job or bot.s["alarm"]):
            try:
                bot.drain()
            except ApiError as ex:
                print("Ошибка доставки ответа ИИ. Telegram", ex.code, flush=True)
                if ex.retry_after:
                    sleep(ex.retry_after)
    return 0


def owner_setting(value, bot_id):
    value = value.strip()
    if not value:
        return None
    if not (value.isascii() and value.isdecimal() and len(value) <= 16
            and 0 < int(value) < 2**52 and int(value) != bot_id):
        raise SystemExit("DIMA_OWNER должен содержать личный числовой Telegram ID из /start.")
    return int(value)


def data_key(token, bot_id):
    # Use the provider's secret environment, never persist the token in /app/data.
    # An optional independent Fernet key can instead be provisioned before first run.
    provisioned = os.getenv("DIMA_DATA_KEY", "").strip()
    if provisioned:
        Fernet(provisioned.encode("ascii"))
        return provisioned.encode("ascii")
    kdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=f"DimaBot/storage/v1/{bot_id}".encode("ascii"))
    return base64.urlsafe_b64encode(kdf.derive(token.encode("ascii")))


def identify(api, update):
    # No automatic binding, even for the first visitor. Ignore all profile updates.
    m = update.get("message") or {}
    user = m.get("from") or {}
    uid = user.get("id")
    chat = m.get("chat") or {}
    if (not uid or user.get("is_bot") or m.get("business_connection_id")
            or chat.get("type") != "private" or uid != chat.get("id")
            or m.get("text", "").strip().split(" ", 1)[0] not in {"/start", "/id"}):
        return
    api.call("sendMessage", chat_id=uid, protect_content=True,
             text=f"Твой Telegram ID\n{uid}\n\n"
             "Если это твой бот, в панели хостинга добавь переменную DIMA_OWNER "
             "со значением из строки выше. Сохрани, перезапусти и снова отправь /start. "
             "До этого управление и обработка личных чатов выключены.")


def setup_loop(api, stopping):
    offset, delay = 0, 1
    print("Ожидаю DIMA_OWNER. Отправь боту /start для получения своего ID.", flush=True)
    while not stopping():
        try:
            batch = api.call("getUpdates", offset=offset, allowed_updates=["message"],
                             timeout=20, limit=25)
            for u in batch:
                offset = u["update_id"] + 1
                identify(api, u)
            delay = 1
        except ApiError as ex:
            if ex.code in (401,404,409):
                print("Проверь токен и отсутствие второй копии.", ex.code, flush=True)
                return 2
            time.sleep(max(delay, ex.retry_after))
            delay = min(delay*2, 60)
    return 0


def main():
    os.umask(0o077)
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Заполни поле токена бота или переменную BOT_TOKEN в панели.")
    try:
        api = Telegram(token)
    except ValueError:
        raise SystemExit("Неверный формат BOT_TOKEN.") from None
    try:
        me = validate(api)
    except ValueError as ex:
        raise SystemExit(str(ex)) from None
    owner = owner_setting(os.environ.get("DIMA_OWNER", ""), me["id"])
    done = False

    def stop(*args):
        nonlocal done
        done = True

    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    if owner is None:
        return setup_loop(api, lambda: done)
    root = Path("/app/data") / "dimabot"
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (root/"run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        vault = Vault(root, data_key(token, me["id"]), owner, me["id"])
        bot = Bot(api, vault, secretary=bool(me.get("can_connect_to_business")))
        if bot.s["conn"]:
            try:
                conn = api.call("getBusinessConnection", business_connection_id=bot.s["conn"])
            except ApiError as ex:
                if ex.code not in (400,403):
                    raise
                # A temporary lookup error must not erase the archive.
                bot.s.update(conn="", reply=False)
                bot.outcome("🔌 Проверь подключение профиля. Жду новое сообщение.")
            else:
                bot.connection(conn)
            vault.save()
        try:
            configure_menu(api, owner)
        except ApiError as ex:
            print("Меню команд не обновилось. Используй /start. Код", ex.code, flush=True)
        print("DimaBot запущен. Для управления открой /start.", flush=True)
        try:
            with phone_service(bot.phone):
                return poll(bot, lambda: done)
        finally:
            bot.cancel_call()
            bot.sync_phone()
            bot.v.save()
            bot.fx.close()
            bot.reset_context()
            bot.pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ApiError as exc:
        print("Проверь доступ к Telegram Bot API и токен. Код", exc.code, flush=True)
        sys.exit(2 if exc.code in (401,404,409) else 1)
    except InvalidToken:
        print("Хранилище не открывается. Проверь исходный ключ или токен. Данные не перезаписаны.", flush=True)
        sys.exit(2)
    except Exception as exc:
        print("Проверь /app/data, DIMA_OWNER и ключ. Тип ошибки:", type(exc).__name__, flush=True)
        sys.exit(1)
