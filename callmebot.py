"""Call only the verified owner's Telegram account. Never retain the provider's raw reply."""
from html import unescape
from http.client import HTTPException
import re
from typing import NamedTuple
from urllib import error, request
from urllib.parse import urlencode

from telegram_api import ApiError, NoRedirect


class Result(NamedTuple):
    message: str
    # True only for definite failures. Delivery after a timeout is unknown.
    rejected: bool = False


UNKNOWN = Result("❔ CallMeBot не подтвердил приём заявки. Проверь пример звонка в @CallMeBot_txtbot.")
NETWORK = Result("⚠️ Нет ответа от CallMeBot. Звонок мог начаться. Проверь входящие в Telegram.")
CANCELLED = Result("Звонок отменён до отправки.", True)


def owner_name(api, owner):
    chat = api.call("getChat", chat_id=owner)
    if isinstance(chat, dict) and chat.get("id") == owner and chat.get("type") == "private":
        name = chat.get("username") or ""
        if re.fullmatch(r"[a-zA-Z0-9_]{1,32}", name):
            return name
    return ""


def classify(status, raw):
    """CallMeBot can return ordinary HTML error pages with HTTP 200."""
    if status == 429:
        return Result("⏳ CallMeBot ограничил частоту запросов. Попробуй позже.")
    if not 200 <= status < 300:
        return Result(f"⚠️ CallMeBot вернул HTTP {status}. Проверь пример звонка у сервиса.",
                      400 <= status < 500 and status != 408)
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", text)
    text = unescape(re.sub(r"<[^>]*>", " ", text))
    text = " ".join(text.casefold().split())
    # This progress line is present even when the subsequent result is successful.
    text = re.sub(r"checking if (?:the )?line is busy[. …]*", " ", text)
    # Match refusals before positive words in examples, page titles or links.
    if re.search(r"privacy (?:settings|restrictions)|calls? (?:is |are )?(?:not allowed|disabled|blocked)|user_privacy_restricted|call_forbidden", text):
        return Result("🔒 CallMeBot сообщает об ограничении звонков. Проверь Telegram → Конфиденциальность → Звонки.", True)
    if re.search(r"report.{0,60}spam|peer_flood|too many|rate limit|quota exceeded|flood.wait|limit reached", text):
        return Result("⏳ Сервис сообщил об ограничении. Проверь статус CallMeBot и попробуй позже.")
    if re.search(r"not (?:yet )?(?:auth|registered|activated)|unauthori[sz]ed|need to auth|must auth|not allowed to contact", text):
        return Result("🔑 CallMeBot не подтвердил доступ. Открой @CallMeBot_txtbot и отправь /start.", True)
    if re.search(r"no user specified|user(?:name)? .{0,80}(?:not found|does not exist|not registered)|invalid user|cannot find (?:the )?user", text):
        return Result("👤 CallMeBot не нашёл аккаунт. Сверь @username в /alerts и в ответе @CallMeBot_txtbot.", True)
    if re.search(r"\b(error|failed|failure|denied|invalid|unsuccessful|unavailable|forbidden|disabled)\b|not (?:successful|queued|sent|accepted)|cannot (?:make|call)|could not|\b(?:success|ok)[\"']?\s*[:=]\s*false", text):
        return Result("⚠️ CallMeBot сообщил об ошибке. Проверь ссылку для звонка из его сообщения /start.")
    if re.search(r"\bcall (?:has been |is |was )?queued\b", text):
        detail = "⏳ Линия занята. " if "line is busy" in text else "⏳ "
        detail += "CallMeBot поставил звонок в очередь."
        eta = re.search(r"\bin (\d{1,3})\s*[-–]\s*(\d{1,3}) seconds", text)
        if eta:
            detail += f" Оценка сервиса · {eta[1]}–{eta[2]} с."
        caller = re.search(r"\busing bot:\s*@callmebot_api(\d{1,3})\b", text)
        if caller:
            detail += f" Вызов от @CallMeBot_API{caller[1]}."
        return Result(detail + " Дозвон не подтверждён.")
    if "line is busy" in text:
        return Result("⏳ Линия CallMeBot занята. Сервис не подтвердил постановку в очередь.")
    if (text in ("ok", "success") or
            re.search(r"\b(?:call|request|message)\b.{0,80}\b(?:queued|accepted|initiated|started|scheduled|in (?:the )?queue)\b|\bcalling (?:user|@)|\b(?:success|ok)[\"']?\s*[:=]\s*true", text)):
        return Result("📞 CallMeBot принял заявку. Дозвон проверь в журнале Telegram.")
    return UNKNOWN


def call_owner(api, owner, expected, cancelled, test=False):
    """Check identity immediately before dispatch. No destination from incoming text."""
    if cancelled.is_set():
        return CANCELLED
    try:
        current = owner_name(api, owner)
    except ApiError as ex:
        return Result(f"⚠️ Telegram {ex.code}. Не удалось проверить твой @username. Запрос не отправлен.", True)
    if not current or not expected or current.casefold() != expected.casefold():
        return Result("⚠️ Имя пользователя изменилось. Подключи звонки заново в /alerts.", True)
    # The test reproduces the minimal browser example from the provider.
    params = dict(user="@"+current, text="This is a test call")
    if not test:
        params.update(text="Срочное сообщение. Открой бота в Телеграме и нажми Я тут.",
                      lang="ru-RU-Standard-A", rpt=1, cc="no")
    url = "https://api.callmebot.com/start.php?" + urlencode(params, safe="@")
    opener = request.build_opener(NoRedirect)
    if cancelled.is_set():
        return CANCELLED
    try:
        with opener.open(url, timeout=15) as response:
            return classify(response.status, response.read(32768))
    except error.HTTPError as ex:
        ex.close()
        return classify(ex.code, b"")
    except (HTTPException, OSError, ValueError):
        return NETWORK
