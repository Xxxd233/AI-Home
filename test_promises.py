"""Synthetic clock and inbox only."""
import unittest
from unittest.mock import patch
import app
import promises
import test_core
from store import init


class Reminders(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.start=1800000000000
        self.clock=self.enterContext(patch("app.now",return_value=self.start))
        self.url=self.path+"/promises"

    def add(self,key,slack=0):
        return self.c.post(self.url,json=dict(id=key,body="休息",due=self.start+60000,slack=slack))

    def inbox(self):
        return self.c.get(self.url).json()

    def test_recovery(self):
        self.assertEqual(self.add("test").json()["planned"],self.start+60000)
        self.clock.return_value+=59999
        app.tick()
        self.assertEqual(self.inbox(),[])
        self.clock.return_value+=90000
        init()
        app.tick()
        app.tick()
        self.assertEqual(len(self.inbox()),1)
        self.assertEqual(self.c.get("/residents/"+self.d+"/promises").json(),[])
        self.assertEqual(self.c.post(self.url+"/test/cancel").status_code,409)
        for _ in range(2):
            self.assertEqual(self.c.post(self.url+"/test/ack").status_code,200)
        self.assertEqual(self.inbox(),[])
        rel=self.c.get(self.path+"/relationship").json()
        self.assertEqual(rel["trust"],0)
        self.assertEqual(rel["reminder_stats"],dict(queued_count=1,delayed=1,read_count=1))

    def test_window(self):
        with patch("promises.secrets.randbelow",return_value=0) as sample:
            self.add("strict")
            plan=self.add("loose",30).json()
            self.assertEqual(plan["planned"],self.start+61000)
            self.assertEqual(self.add("loose",30).json(),plan)
            self.assertEqual(self.add("loose",20).status_code,409)
            self.assertEqual(sample.call_count,1)
        self.clock.return_value+=62000
        app.tick()
        self.assertEqual([x["id"] for x in self.inbox()],["strict","loose"])

    def test_cancel(self):
        self.add("c")
        self.assertEqual(self.c.post(self.url+"/c/ack").status_code,409)
        self.assertEqual(self.c.post(self.url+"/c/cancel").status_code,200)
        self.clock.return_value+=70000
        app.tick()
        self.assertEqual(self.inbox(),[])

    def test_chat(self):
        def chat(key,allow=True):
            return self.c.post(self.path+"/chat",json=dict(request_id=key,text="5分钟后提醒我喝水",
                              allow_reminder=allow)).json()["reminder"]
        with patch("gateway.httpx.post",return_value=test_core.ok("我会按时提醒你。")) as post:
            self.assertIsNone(chat("off",False))
            item=chat("yes")
            self.assertEqual(item["due"],self.start+300000)
            self.assertEqual(item,chat("yes"))
            self.assertEqual(post.call_count,2)
            post.return_value=test_core.ok("我不确定")
            self.assertIsNone(chat("no"))
        self.assertEqual(len(self.c.get(self.url+"?state=pending").json()),1)

    def test_input(self):
        with patch.dict("os.environ",HOME_TIMEZONE="Asia/Shanghai"):
            due,body=promises.requested("明天15:00提醒我看书。",self.start)
            self.assertEqual(due%86400000,7*3600000)
            self.assertEqual(body,"看书")
        for text in ["梦见明天15:00提醒我看书","今天25:00提醒我看书","5分钟后提醒我好吗？"]:
            self.assertIsNone(promises.requested(text,self.start))


class LiveTimer(unittest.TestCase):
    setUp=test_core.TestCore.setUp

    def test_independent(self):
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        url=self.path+"/promises"
        due=app.now()+800
        response=self.c.post(url,json=dict(id="timer",body="模拟提醒",due=due))
        self.assertEqual(response.status_code,200)
        entered,release=threading.Event(),threading.Event()

        def slow(*args,**kwargs):
            entered.set()
            release.wait(10)
            return test_core.ok("完成")

        with patch("gateway.httpx.post",side_effect=slow), ThreadPoolExecutor(1) as pool:
            job=pool.submit(self.c.post,self.path+"/chat",json=dict(request_id="slow",text="测试"))
            try:
                self.assertTrue(entered.wait(3))
                end=time.monotonic()+5
                while time.monotonic()<end:
                    rows=self.c.get(url).json()
                    if rows:
                        break
                    time.sleep(.1)
                self.assertEqual(len(rows),1)
                self.assertGreaterEqual(rows[0]["queued"],due)
                self.assertFalse(job.done())
            finally:
                release.set()
            self.assertEqual(job.result().status_code,200)
