import os, io, secrets, tempfile, unittest, zipfile
from pathlib import Path
from unittest.mock import patch, MagicMock
from contextlib import redirect_stdout
from cryptography.fernet import Fernet, InvalidToken
import main
from vault import Vault

class HostTest(unittest.TestCase):
    def setUp(self):
        self.api = MagicMock()
        self.token = "42:" + secrets.token_urlsafe(27)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"BOT_TOKEN": self.token},clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.api.call.side_effect = lambda method,**kw: {
            "getMe":{"id":42,"can_connect_to_business":True},
            "getWebhookInfo":{"url":""},"setMyCommands": True}.get(method)
        self.uid=880088
        self.msg={"message":{"chat":{"type":"private","id":self.uid},
                             "from":{"id":self.uid},"text":"/start"}}

    def launch(self, callback):
        def fake_path(p):
            self.assertEqual(p,"/app/data")
            return Path(self.temp.name)
        with patch.object(main,'Telegram',return_value=self.api),patch.object(main,"Path",side_effect=fake_path),patch.object(main,"poll",side_effect=callback),patch.object(main.signal,"signal"), redirect_stdout(io.StringIO()) as st:
            main.main()
            self.assertNotIn(self.token,st.getvalue())

    def test_owner_is_never_first_caller(self):
        with patch.object(main,"setup_loop",return_value=0) as loop:
            self.launch(lambda *_: self.fail())
            loop.assert_called_once()
            self.assertFalse(list(Path(self.temp.name).glob("*")))
        main.identify(self.api,self.msg)
        kw=self.api.call.call_args.kwargs
        self.assertEqual(kw["chat_id"],self.uid)
        self.assertIn(str(self.uid),kw["text"])
        self.assertNotIn(self.token,kw["text"])

    def test_not_group_or_business(self):
        main.identify(self.api,{"business_message":self.msg["message"]})
        self.msg["message"]["chat"]["type"]="group"
        main.identify(self.api,self.msg)
        self.api.call.assert_not_called()

    def test_reject_invalid(self):
        for v in ("0","-22","42","user","@alex",str(2**52)):
            with self.assertRaises(SystemExit):
                main.owner_setting(v,42)

    def test_host_boot_and_restart(self):
        os.environ["DIMA_OWNER"]=str(self.uid)
        def first(bot,done):
            self.assertEqual(bot.owner,self.uid)
            self.assertFalse(bot.s["away"])
            bot.s["text"]="Пример текста"
            bot.v.save()
        self.launch(first)
        self.launch(lambda bot,done:self.assertEqual(bot.s["text"],"Пример текста"))
        saved=Path(self.temp.name)/"dimabot"/"state.enc"
        content=saved.read_bytes()
        self.assertNotIn(self.token.encode(),content)
        self.assertNotIn("Пример текста".encode(),content)
        os.environ["DIMA_OWNER"]="881234"
        with self.assertRaises(ValueError):
            self.launch(lambda *_:self.fail())
        self.assertEqual(content,saved.read_bytes())

    def test_rotate_key_without_overwriting(self):
        os.environ["DIMA_OWNER"]=str(self.uid)
        self.launch(lambda *_:0)
        saved=Path(self.temp.name)/"dimabot"/"state.enc"
        content=saved.read_bytes()
        os.environ["BOT_TOKEN"]="42:"+secrets.token_urlsafe(27)
        with self.assertRaises(InvalidToken):
            self.launch(lambda *_:self.fail())
        self.assertEqual(content,saved.read_bytes())

    def test_separate_data_key(self):
        os.environ["DIMA_DATA_KEY"]=Fernet.generate_key().decode()
        self.assertEqual(main.data_key(self.token,42),main.data_key("other",42))
