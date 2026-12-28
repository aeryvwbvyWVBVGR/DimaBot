"""Run main() with a local HTTP server standing in for both external services."""
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler

import main
from telegram_api import Telegram
from test_bot import OWNER, PEER, BOT, private, user, conn


class Integration(unittest.TestCase):
    def test_from_startup_to_two_turns(self):
        calls, pending, stop = [], [], {}
        now = int(time.time())

        def incoming(uid, text, business=False):
            m = {"chat":private(uid),"from":user(uid),"text":text,"date":now,"message_id":len(pending)+1}
            if business:
                m["business_connection_id"]="abc"
            return {"business_message" if business else "message":m}

        def cb(data):
            return {"callback_query":{"data":data,"id":"x","from":user(OWNER),
                                      "message":{"chat":private(OWNER),"message_id":2}}}

        pending.extend([incoming(OWNER,"/start"), {"business_connection":conn()}, cb("all"),
                        cb("mode:ai"), cb("away"), incoming(PEER,"Есть вопрос",True),
                        incoming(PEER,"/ai Что взять в поход?", True)])
        turns = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = self.path.rsplit("/", 1)[-1]
                calls.append((method, payload))
                answer = True
                if method == "getMe":
                    answer = {"id":BOT,"can_connect_to_business":True}
                elif method == "getWebhookInfo":
                    answer = {"url":""}
                elif method == "getUpdates":
                    time.sleep(0.005)
                    answer = [dict(update_id=payload["offset"] + i, **u) for i,u in enumerate(pending)]
                    pending.clear()
                    if len(calls)>80:
                        stop["fn"]()
                elif method == "sendMessage":
                    answer = {"text":payload["text"],"date":now,"message_id":100+len(calls)}
                    if "✨ AI Assistant" in payload["text"]:
                        if len(turns)==1:
                            pending.append(incoming(PEER,"А если дождь?",True))
                        else:
                            stop["fn"]()
                elif method == "completions":
                    turns.append(payload["messages"])
                    answer = {"choices":[{"finish_reason":"stop",
                               "message":{"content":"Палатку" if len(turns)==1 else "Ещё и дождевик"}}]}
                wire = answer if method=="completions" else {"ok":True,"result":answer}
                data=json.dumps(wire).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=server.serve_forever,args=(0.02,),daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url="http://127.0.0.1:"+str(server.server_port)
        env={"DIMA_OWNER":str(OWNER),"BOT_TOKEN":"1:"+"T"*24,
             "YANDEX_API_KEY":"synthetic","YANDEX_FOLDER_ID":"folder"}

        def telegram(token):
            client=Telegram(token)
            client._url=url+"/telegram/"
            return client

        def register(sig,func):
            stop["fn"]=func

        opener=build_opener(ProxyHandler({}))
        with (tempfile.TemporaryDirectory() as root,
              patch.dict(os.environ,env,clear=True),
              patch.object(main, "Path",return_value=Path(root)),
              patch.object(main,"Telegram",side_effect=telegram),
              patch.object(main.signal,"signal",side_effect=register),
              patch("ai_client.ENDPOINT",url+"/v1/chat/completions"),
              patch("urllib.request.build_opener",return_value=opener),
              redirect_stdout(StringIO()) as output):
            self.assertEqual(main.main(),0)
            self.assertNotIn("поход",output.getvalue())
            self.assertTrue((Path(root)/"dimabot"/"state.enc").is_file())
        self.assertEqual(len(turns),2)
        self.assertEqual([x["content"] for x in turns[-1][1:]],
                         ["Что взять в поход?","Палатку","А если дождь?"])
        replies=[v for method,v in calls if method=="sendMessage" and v["chat_id"]==PEER]
        self.assertEqual(len(replies),3)
        self.assertTrue(all(x["business_connection_id"]=="abc" for x in replies))
        self.assertIn("дождевик",replies[-1]["text"])
        self.assertNotIn("Есть вопрос",str(turns))

    def test_free_application_with_telegram_backoff(self):
        # Run the real polling loop + local model. Only Telegram is simulated.
        stop, questions, peers, alerts, refused = {}, [], [], [], []
        now=int(time.time())
        def incoming(i, text):
            return {"update_id":i,"business_message":{"chat":private(PEER),"from":user(PEER),
                    "date":now, "message_id":i,"text":text,"business_connection_id":"abc"}}
        def button(i,value):
            return {"update_id":i,"callback_query":{"data":value,"id":str(i),"from":user(OWNER),
                                                  "message":{"chat":private(OWNER),"message_id":1}}}
        questions.extend([{"update_id":1,"business_connection":conn()}, button(2,"all"),button(3,"free"),
                          incoming(4,"Привет"),incoming(5,"срочно"),incoming(6,"как дела?"),
                          incoming(7,"СРОЧНО!"),incoming(8,"есть номер?")])
        start=time.monotonic()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_POST(self):
                method=self.path.rsplit("/",1)[-1]
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                result=True
                code=200
                if method=="getMe":
                    result={"id":BOT,"can_connect_to_business":True}
                elif method=="getWebhookInfo":
                    result={"url":""}
                elif method=="getUpdates":
                    result=list(questions)
                    questions.clear()
                    if not result:
                        time.sleep(0.03)
                    if time.monotonic()-start>14:
                        stop["fn"]()
                elif method=="sendMessage":
                    if data["chat_id"]==OWNER:
                        alerts.append(data)
                    elif not refused:
                        refused.append(data)
                        code=429
                    else:
                        peers.append(data)
                        if len(peers)==5:
                            stop["fn"]()
                    result={"date":now, "message_id":100+len(peers), "text":data["text"]}
                obj=({"ok":True,"result":result} if code==200 else
                     {"ok":False,"error_code":429,"parameters":{"retry_after":1}})
                body=json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        threading.Thread(target=server.serve_forever,args=(0.02,),daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def telegram(token):
            client=Telegram(token)
            client._url=f"http://127.0.0.1:{server.server_port}/telegram/"
            return client

        env={"DIMA_OWNER":str(OWNER),"BOT_TOKEN":"1:"+"T"*24}
        with (tempfile.TemporaryDirectory() as root,
              patch.dict(os.environ,env,clear=True),
              patch.object(main, "Path",return_value=Path(root)),
              patch.object(main,"Telegram",side_effect=telegram),
              patch.object(main.signal,"signal",side_effect=lambda sig,fn:stop.update(fn=fn)),
              redirect_stdout(StringIO())):
            self.assertEqual(main.main(),0)
        self.assertEqual(len(alerts),2)
        self.assertEqual(len(peers),5)
        self.assertEqual(peers.count(refused[0]),1)
        self.assertTrue(all(v.get("business_connection_id")=="abc" for v in peers))
        self.assertEqual(sum("уведомление" in p["text"] for p in peers),2)
        self.assertIn("Telegram",peers[-1]["text"])
