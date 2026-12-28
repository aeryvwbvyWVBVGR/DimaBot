"""Small Telegram Bot API client. Never log URLs, tokens or response bodies."""
import json
from contextlib import contextmanager
from http.client import HTTPException, HTTPSConnection
import re
import secrets
import time
from urllib import error, request
from urllib.parse import urlsplit

MB = 1024 * 1024
MAX_FILE = 10 * MB
UPDATES = ["message", "edited_message", "callback_query", "business_connection", "business_message",
           "edited_business_message", "deleted_business_messages"]


class ApiError(Exception):
    def __init__(self, code=0, retry_after=0, unchanged=False, uneditable=False):
        self.uneditable = uneditable
        self.unchanged = unchanged
        self.code = code
        self.retry_after = retry_after
        super().__init__(f"Telegram API ({code})")

    @classmethod
    def from_response(cls, code, body):
        description = str(body.get("description", "")).lower()
        same = "message is not modified" in description
        uneditable = "message can't be edited" in description or "message cannot be edited" in description
        try:
            delay = int(body.get("parameters", {}).get("retry_after", 0))
        except (ValueError, TypeError, AttributeError):
            delay = 0
        return cls(code, delay, same, uneditable)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
            raise ValueError("Неверный формат токена BotFather")
        self._url = "https://api.telegram.org/bot" + token + "/"
        self._files = "https://api.telegram.org/file/bot" + token + "/"
        self._opener = request.build_opener(NoRedirect)
        self._last_send = {}

    def _send(self, method, data, content_type, timeout=22):
        req = request.Request(self._url + method, data=data,
                              headers={"Content-Type": content_type})
        try:
            with self._opener.open(req, timeout=timeout) as response:
                obj = json.load(response)
        except error.HTTPError as ex:
            try:
                body = json.loads(ex.read(65536))
            except (ValueError, OSError, HTTPException):
                body = {}
            finally:
                ex.close()
            raise ApiError.from_response(ex.code, body if isinstance(body, dict) else {}) from None
        except (HTTPException, OSError, ValueError, TimeoutError, EOFError):
            raise ApiError() from None
        if not obj.get("ok"):
            raise ApiError.from_response(obj.get("error_code", 0), obj)
        return obj["result"]

    @contextmanager
    def edit_stream(self, **target):
        """One private HTTPS connection per worker. Leave configured proxies intact."""
        endpoint = urlsplit(self._url + "editMessageText")
        if (endpoint.scheme != "https" or endpoint.netloc != "api.telegram.org"
                or request.getproxies().get("https")):
            yield lambda text: self.call("editMessageText", text=text, **target)
            return
        conn = HTTPSConnection(endpoint.netloc, timeout=8)

        def edit(text):
            data = json.dumps(dict(target, text=text), ensure_ascii=False).encode()
            try:
                conn.request("POST", endpoint.path, data, {"Content-Type": "application/json"})
                with conn.getresponse() as response:
                    status = response.status
                    body = json.load(response)
            except (HTTPException, OSError, ValueError, EOFError):
                conn.close()
                raise ApiError() from None
            if not isinstance(body, dict):
                raise ApiError(status)
            if status != 200 or not body.get("ok"):
                raise ApiError.from_response(body.get("error_code", status), body)

        try:
            yield edit
        finally:
            conn.close()

    def call(self, method, **params):
        # Space bursts to a single destination instead of dropping messages.
        if method == "sendMessage":
            dest = (params.get("business_connection_id"), params["chat_id"])
            now = time.monotonic()
            delay = 1.02 - (now-self._last_send.get(dest, -2))
            if delay > 0:
                time.sleep(delay)
            self._last_send = {k:v for k,v in self._last_send.items() if now-v < 2}
            self._last_send[dest] = time.monotonic()
        return self._send(method, json.dumps(params, ensure_ascii=False).encode(),
                          "application/json", params.get("timeout", 0) + 22)

    def download(self, file_id):
        f = self.call("getFile", file_id=file_id)
        path = f.get("file_path", "")
        if (f.get("file_size", 0) > MAX_FILE or not re.fullmatch(r"[a-zA-Z0-9._/-]+", path)
                or ".." in path or path.startswith("/")):
            raise ApiError(413)
        try:
            with self._opener.open(self._files + path, timeout=20) as res:
                data = res.read(MAX_FILE + 1)
        except (HTTPException, OSError, ValueError):
            raise ApiError() from None
        if not data or len(data) > MAX_FILE or f.get("file_size", len(data)) != len(data):
            raise ApiError(413)
        return data

    def send_media(self, owner_id, kind, data):
        method, mime, ext = {
            "photo": ("sendPhoto", "image/jpeg", "jpg"),
            "voice": ("sendVoice", "audio/ogg", "ogg"),
            "video_note": ("sendVideoNote", "video/mp4", "mp4"),
        }[kind]
        params = dict(chat_id=owner_id, protect_content="true", disable_notification="true",
                      reply_markup=json.dumps({"inline_keyboard": [[
                          {"text": "Закрыть вложение", "callback_data": "closemedia"}]]}))
        return self._upload(method, params, kind, mime, ext, data)

    def send_effect(self, data, **target):
        if "message_id" in target:
            target["media"] = json.dumps({"type": "animation", "media": "attach://animation"})
            method = "editMessageMedia"
        else:
            method = "sendAnimation"
        return self._upload(method, target, "animation", "video/mp4", "mp4", data)

    def _upload(self, method, params, kind, mime, ext, data):
        boundary = secrets.token_hex(24)
        parts = []
        for key, value in params.items():
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"'
                          f'\r\n\r\n{value}\r\n').encode())
        parts += [(f'--{boundary}\r\nContent-Disposition: form-data; name="{kind}"; '
                   f'filename="media.{ext}"\r\nContent-Type: {mime}\r\n\r\n').encode(),
                  data, f'\r\n--{boundary}--\r\n'.encode()]
        return self._send(method, b"".join(parts), "multipart/form-data; boundary=" + boundary, 45)
