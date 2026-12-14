import os
import unittest
from unittest.mock import patch

import app
import contact
import test_core
from test_life import instant


class Contact(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai"))
        self.clock=self.enterContext(patch("app.now",return_value=instant("10:00")))
        self.http=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok(
            "[LATER 10]\n我先看完这一段。\n现在方便聊吗？")))
        self.c.patch(self.path+"/life",json={"enabled":True})
        self.url=self.path+"/contacts"

    def send(self,key="a",text="聊聊电影",**kw):
        result=self.c.post(self.path+"/chat",json=dict(request_id=key,text=text,**kw))
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def tick(self,minutes,restart=False):
        self.clock.return_value+=minutes*60000
        app.life_tick(restart=restart,resident=self.f)
        return self.c.get(self.url).json()

    def test_once(self):
        result=self.send()
        self.assertEqual(result["answer"],"我先看完这一段。")
        self.assertEqual(result["contact"]["decision"],"later")
        self.assertEqual(self.send(),result)
        self.assertIsNone(self.tick(9)[0]["body"])
        self.assertEqual(self.tick(1,True)[0]["body"],"现在方便聊吗？")
        self.assertEqual(len(self.tick(1,True)),1)
        self.assertEqual(self.c.get("/residents/"+self.d+"/contacts").json(),[])
        for _ in range(2):
            self.assertEqual(self.c.post(self.url+"/a/ack").status_code,200)
        self.assertEqual(self.tick(1),[])
        self.assertEqual(self.http.call_count,1)
        self.assertEqual(self.c.get(self.path+"/relationship").json()["reminder_stats"]["queued_count"],0)

    def test_urgent(self):
        self.send()
        self.http.return_value=test_core.ok("我在。")
        self.assertEqual(self.send("b",urgent=True)["contact"]["decision"],"reply")
        self.assertIn("紧急",self.http.call_args.kwargs["json"]["messages"][0]["content"])
        self.assertEqual(self.tick(15),[])

    def test_expire(self):
        self.send()
        self.assertEqual(self.tick(131,True),[])
        self.assertEqual(self.send()["contact"]["state"],"expired")

    def test_stop(self):
        self.send()
        self.assertEqual(self.c.post(self.url+"/a/cancel").status_code,200)
        self.assertEqual(self.tick(12),[])
        self.send("b")
        self.c.patch(self.path+"/life",json={"autonomy":False})
        self.assertEqual(self.tick(15),[])

    def test_pause(self):
        self.send()
        self.send("b","别再提了")
        self.assertEqual(self.tick(15),[])
        self.assertIsNone(contact.parse("[LATER 999]\n你好\n再见",True)[2])

    def test_pass(self):
        def slow(*args,**kw):
            self.clock.return_value+=60000
            return test_core.ok("[PASS]\n我想自己待一会儿。")
        self.http.side_effect=slow
        self.assertEqual(self.send()["contact"]["decision"],"pass")
        self.assertEqual(self.c.get(self.path+"/life").json()["remaining"],29)
        self.assertEqual(self.tick(1),[])

    def test_quiet_hours(self):
        self.clock.return_value=instant("22:55")
        self.send()
        self.assertIsNone(self.tick(10)[0]["body"])
        self.assertEqual(self.tick(8*60),[])

    def test_reminder_independent(self):
        self.c.post(self.path+"/promises",json=dict(id="timer",body="喝水",due=self.clock.return_value+60000))
        self.send()
        self.tick(1)
        app.tick()
        self.assertEqual(self.c.get(self.path+"/promises").json()[0]["body"],"喝水")
