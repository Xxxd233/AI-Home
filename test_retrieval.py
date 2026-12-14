"""Synthetic fixtures only. No live accounts, provider calls, or real conversations."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json
from unittest.mock import patch
import test_core
from home_memory import Note, save_note, recall
from store import db
from retrieval import window
import unittest

class Retrieval(unittest.TestCase):
    setUp = test_core.TestCore.setUp

    def seed(self, resident, topic, fact, day, **labels):
        with db() as q:
            n=q("SELECT count(*) AS n FROM turn WHERE resident=?",resident)[0]["n"]+1
            source=f"turn{n}"
            stamp=int(datetime.fromisoformat(day+"+08:00").timestamp()*1000)
            q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)",resident,source,n,
              "样本","收到","mock","[]",stamp)
            save_note(q,resident,Note(topic=topic,fact=fact,source=source,**labels),stamp+90000000)
        return source

    def lookup(self,text,**kw):
        response=self.c.post(self.path+"/memory/search",json=dict(text=text,**kw))
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def test_timeline_and_retirement(self):
        a=self.seed(self.f,"饮料","红茶","2026-03-31T23:59")
        self.seed(self.f,"饮料","乌龙","2026-04-01T00:00")
        self.assertEqual(self.lookup("我喝的是什么")[0]["fact"],"乌龙")
        self.assertEqual(self.lookup("第一次喝了什么")[0]["fact"],"红茶")
        self.assertEqual(self.lookup("2026-03-31 饮品")[0]["fact"],"红茶")
        self.assertEqual(self.lookup("2026-02-30 饮品"),[])
        self.assertEqual(self.lookup("2026-04-02 饮品"),[])
        with db() as q:
            save_note(q,self.f,Note(topic="饮料",fact="绿茶",source=a),1234)
        self.assertEqual(self.lookup("第一次喝了什么")[0]["fact"],"绿茶")
        self.assertEqual(self.lookup("饮料")[0]["fact"],"乌龙")
        self.seed(self.f,"饮料","","2026-04-02T00:00")
        self.assertEqual(self.lookup("2026-03-31 饮料"),[])

    def test_calendar(self):
        zone=ZoneInfo("Asia/Shanghai")
        today=datetime(2026,4,1,12,tzinfo=zone)
        self.seed(self.f,"饮料","红茶","2026-03-31T23:59")
        self.seed(self.f,"饮料","乌龙","2026-04-01T00:00")
        with patch.dict("os.environ",HOME_TIMEZONE="Asia/Shanghai"),db() as q:
            for token,value in [("今天","乌龙"),("昨天","红茶"),("上个月","红茶")]:
                self.assertEqual(recall(q,self.f,"饮料",bounds=window(token,today))[0]["fact"],value)

    def test_people_alias_and_event(self):
        day="2026-04-01T12:00"
        self.seed(self.f,"一号暗号","风铃",day,people=["小甲"],aliases=["接头暗语"],event_key="e")
        self.seed(self.f,"会合地点","广场",day,event_key="e")
        self.seed(self.f,"二号暗号","雨声",day,people=["小乙"])
        self.seed(self.d,"秘密","不可见",day,event_key="e")
        self.assertEqual(self.lookup("小甲的生日"),[])
        self.assertEqual(self.lookup("小甲说的口令")[0]["fact"],"风铃")
        self.assertEqual(self.lookup("口令",person="无名"),[])
        self.assertEqual([x["fact"] for x in self.lookup("接头暗语",related=True)],["风铃","广场"])
        self.assertEqual(self.lookup("今天星期几"),[])
        self.assertEqual(self.lookup("你还记得吗"),[])

    def test_importance_and_limits(self):
        for n in range(10):
            self.seed(self.f,f"影片{n}","作品"+"星"*100,"2026-04-01T10:00",importance=5 if n==7 else 0)
        rows=self.lookup("电影",budget=800)
        self.assertEqual(rows[0]["topic"],"影片7")
        self.assertLessEqual(len(json.dumps(rows,ensure_ascii=False)),800)
        self.assertEqual(len(self.lookup("电影",limit=1)),1)
        self.assertEqual(self.lookup("明天吃什么"),[])

    def test_chat_tool_respects_original_time(self):
        self.seed(self.f,"暗号","白塔","2026-01-01T21:00")
        self.seed(self.f,"暗号","蓝鲸","2026-01-02T06:00")
        call={"type":"function","id":"r","function":{"name":"recall","arguments":'{"topic":"暗号"}'}}
        with patch("gateway.httpx.post",side_effect=[test_core.ok(None,tool_calls=[call]),test_core.ok("收到")]) as post:
            self.assertEqual(test_core.TestCore.chat(self,"verify","2026-01-01 的口令",True).status_code,200)
            result=json.loads(post.call_args.kwargs["json"]["messages"][-1]["content"])
            self.assertEqual([x["fact"] for x in result],["白塔"])

    def test_exact_and_synthetic_benchmark(self):
        day="2026-01-10T12:00"
        for topic,fact in [("出门暗号","COVE-731"),("饮料","红茶"),("天气","下着雨"),
                           ("观影","星海"),("生日","九月"),("衣服","白衬衣")]:
            self.seed(self.f,topic,fact,day)
        cases=[("出门暗号","出门暗号"),("昨天的口令",None),("喜欢的饮品","饮料"),
               ("COVE-731","出门暗号"),("电影","观影"),("生辰","生日"),
               ("穿搭","衣服"),("午饭吃什么",None),("密码箱",None),("口令","出门暗号")]
        for text,expected in cases:
            with self.subTest(text=text):
                rows=self.lookup(text.replace("昨天","2025-01-01"))
                self.assertEqual(rows[0]["topic"] if rows else None,expected)
