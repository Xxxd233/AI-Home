"""Owner corrections, evidence history and consistency with household activities."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

import interests
import test_core
from home_memory import Note, save_note
from store import db


class History(unittest.TestCase):
    chat=test_core.TestCore.chat

    def setUp(self):
        test_core.TestCore.setUp(self)
        self.provider=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok("好")))
        self.url=self.path+"/memory"
        self.topic="最喜欢的饮料"

    def history(self,**kwargs):
        return self.c.get(self.url+"/history",params={"topic":self.topic,**kwargs}).json()

    def edit(self,n,head,**kwargs):
        body=dict(revision=n,expected_head=head,action="correct",topic=self.topic)
        return self.c.post(self.url+"/revise",json={**body,**kwargs})

    def test_history_and_source(self):
        self.chat("old","我最喜欢喝红茶")
        self.chat("new","我最喜欢喝绿茶")
        self.assertEqual(self.edit(1,2,fact="我记得对方当时喜欢红茶。").status_code,200)
        data=self.history()
        self.assertEqual((data["head"],data["current"]),(3,2))
        self.assertEqual([x["status"] for x in data["items"]],["historical","current","corrected"])
        self.assertEqual(data["items"][-1]["replaced_by"],3)
        self.assertEqual(data["items"][0]["excerpt"],"我最喜欢喝红茶")
        self.assertEqual(data["items"][1]["rule_name"],"drink")
        self.assertEqual(self.edit(1,3,fact="我又修改了").status_code,409)
        self.assertEqual(self.edit(3,3,action="retire").status_code,422)
        self.assertEqual(self.edit(2,3,action="retire").status_code,200)
        self.assertIsNone(self.history()["current"])
        self.assertEqual(self.history(before=3)["items"][0]["status"],"withdrawn")
        self.assertEqual(self.edit(2,4,fact="我又想起来了").status_code,409)
        self.assertEqual(self.provider.call_count,2)
        self.assertEqual(self.c.post(self.url+"/search",json={"text":"饮料"}).json(),[])

    def test_race(self):
        self.chat("a","我最喜欢喝红茶")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda word:self.edit(1,1,fact=word).status_code,["我记得红茶","我记得茶"]))
        self.assertEqual(sorted(results),[200,409])
        self.assertEqual(self.history()["head"],2)
        with db() as q:
            self.assertEqual(q("SELECT aliases,importance FROM memory_labels WHERE resident=? AND revision=1",self.f),
                             q("SELECT aliases,importance FROM memory_labels WHERE resident=? AND revision=2",self.f))

    def test_interest_and_dream(self):
        self.topic="音乐"
        for i,value in enumerate(("我喜欢听音乐。","我喜欢阅读。")):
            self.provider.return_value=test_core.ok(value)
            self.chat(str(i),"今天天气如何")
            self.assertEqual(self.c.post(self.url,json=dict(topic=self.topic,source=str(i),kind="spoken",
                speaker="assistant",fact=value,excerpt=value)).status_code,200)
        self.assertEqual(self.edit(1,2,fact="我过去喜欢听音乐。").status_code,200)
        self.assertEqual(self.c.post(self.url,json=dict(topic=self.topic,source="1",kind="dream",
            speaker="assistant",fact="我梦见阅读。",excerpt="阅读")).status_code,200)
        self.assertEqual(self.history()["items"][0]["status"],"dream")
        self.assertEqual(self.history()["current"],2)
        self.assertEqual(self.edit(4,4,fact="我喜欢阅读。").status_code,422)
        with db() as q:
            self.assertEqual(interests.evidence(q,self.f),{"阅读":"1"})
        self.assertEqual(self.edit(2,4,fact="我不确定是否喜欢阅读。").status_code,200)
        with db() as q:
            self.assertEqual(interests.evidence(q,self.f),{})

    def test_isolation_paging(self):
        self.chat("a","你好")
        with db() as q:
            for i in range(52):
                save_note(q,self.f,Note(topic=self.topic,source="a",fact=str(i)),i)
        page=self.history()
        self.assertEqual(len(page["items"]),50)
        self.assertEqual(self.history(before=page["next_before"])["items"][-1]["replaced_by"],52)
        other="/residents/"+self.d+"/memory"
        self.assertEqual(self.c.get(other+"/history",params=dict(topic=self.topic)).json()["items"],[])
        self.c.headers.clear()
        self.assertEqual(self.c.get(self.url+"/history",params=dict(topic=self.topic)).status_code,401)
        self.assertEqual(self.edit(52,52,fact="新").status_code,401)

    def test_relationship_explanation(self):
        for i,evt in enumerate((dict(id="x",kind="broken"),dict(id="y",kind="repair",resolves="x"))):
            self.assertEqual(self.c.post(self.path+"/chat",json=dict(request_id=str(i),
                text="测试",relationship_event=evt)).status_code,200)
        log=self.c.get(self.path+"/relationship/history").json()
        self.assertEqual(log[1]["changes"]["opened"],["x"])
        self.assertEqual(log[0]["changes"]["resolved"],["x"])
        self.assertEqual(log[1]["changes"]["delta"]["trust"],-1)

    def test_restore_replays_evidence_without_rescoring(self):
        from pathlib import Path
        import tempfile
        import household
        import home_memory
        self.chat("a","我最喜欢喝红茶")
        self.chat("b","我最喜欢喝绿茶")
        self.assertEqual(self.edit(1,2,fact="我当时听对方说喜欢红茶。").status_code,200)
        expected=self.history()
        with tempfile.TemporaryDirectory() as folder:
            key="23"*32
            target=Path(folder)/"test.sqlite"
            saved=household.capture(Path(folder),key)
            household.recover(Path(folder)/saved["name"],key,target)
            with db(sqlite_path=target) as q:
                self.assertEqual(home_memory.history(q,self.f,self.topic),expected)
                self.assertEqual(home_memory.recall(q,self.f,self.topic)[0]["source"],"b")
        self.assertEqual(self.provider.call_count,2)
