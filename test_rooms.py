import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import archive
import rooms
import store
import test_core


class Rooms(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.http=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok("你好！")))
        self.clock=self.enterContext(patch("rooms.monotonic",return_value=1000))

    def post(self,path,code=200,**data):
        response=self.c.post("/rooms/"+path,json=data)
        self.assertEqual(response.status_code,code,response.text)
        return response.json()

    def scenes(self,r):
        return self.c.get("/residents/"+r+"/scenes").json()

    def hall(self,*names):
        for name in names:
            self.post(name+"/move/hall")

    def test_door(self):
        route="@owner/knock/"+self.f
        self.post(route,409)
        self.post("@owner/present")
        ticket=self.post(route)["ticket"]
        self.post(self.d+"/tickets/"+ticket+"/allow",404)
        self.post("@owner/tickets/"+ticket+"/deny")
        self.post(route,429)
        self.clock.return_value+=121
        ticket=self.post(route)["ticket"]
        self.clock.return_value+=60
        self.post("@owner/tickets/"+ticket+"/allow",409)
        self.clock.return_value+=61
        ticket=self.post(route)["ticket"]
        self.post("@owner/tickets/"+ticket+"/allow")
        self.post("@owner/tickets/"+ticket+"/allow",404)
        self.post("say",text="在房间内谈话")
        self.assertEqual(len(self.scenes(self.f)),1)
        self.assertEqual(self.scenes(self.d),[])
        self.hall("@owner")
        self.assertEqual(self.c.get("/rooms").json()["locations"][self.f],self.f)

    def test_visibility(self):
        self.hall("@owner",self.f)
        self.post("say",text="旧话题")
        self.hall(self.d)
        with store.db() as q:
            q("UPDATE resident SET persona=? WHERE id=?","绝密人格",self.f)
            q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)",self.f,"private",1,"私聊暗号","秘密","mock","[]",1)
        result=self.post("say",text="新话题",address=self.d,replies=2)
        self.assertEqual([m["speaker"] for m in result["messages"]],["@owner",self.d,self.f])
        for phrase in ("旧话题","私聊暗号","绝密人格"):
            self.assertNotIn(phrase,str(self.http.call_args_list))
        a,b=self.scenes(self.f),self.scenes(self.d)
        self.assertEqual((len(a),len(b)),(4,3))
        self.assertIn("我说",str(b))
        self.assertNotIn("旧话题",str(b))
        self.assertTrue({m["event_id"] for m in b}<{m["event_id"] for m in a})
        with tempfile.TemporaryDirectory() as root:
            counts=archive.restore(io.BytesIO(archive.export(self.d)),Path(root)/"copy.sqlite")
            self.assertEqual(counts["shared_scene"],3)

    def test_interrupt(self):
        self.hall("@owner",self.f,self.d)
        def delayed(*args,**kwargs):
            self.post(self.d+"/move/home")
            return test_core.ok("迟到的回答")
        self.http.side_effect=delayed
        result=self.post("say",text="新话题",replies=2)
        self.assertEqual(result["status"],"interrupted")
        self.assertEqual(self.http.call_count,1)
        self.assertNotIn("迟到",str(self.scenes(self.f)))
        self.post("say",text="新话题",address=self.d,code=409)

    def test_peer(self):
        self.hall(self.f,self.d)
        self.http.return_value=test_core.ok("SKIP")
        self.assertEqual(self.post(self.f+"/initiate")["status"],"skipped")
        self.assertEqual(self.scenes(self.f),[])
        self.http.return_value=test_core.ok("一起画画吗？")
        reply=self.post(self.f+"/initiate")
        self.assertEqual([m["speaker"] for m in reply["messages"]],[self.f,self.d])
        self.post("say",text="文字",code=409)
        self.assertEqual(self.http.call_count,3)

    def test_stop(self):
        self.hall("@owner",self.f)
        def interrupt(*args,**kwargs):
            self.post("say",text="停")
            return test_core.ok("迟到的回答")
        self.http.side_effect=interrupt
        self.assertEqual(self.post("say",text="你好",replies=1)["status"],"interrupted")
        self.assertEqual(len(self.scenes(self.f)),1)
        self.c.headers.clear()
        self.assertEqual(self.c.get("/rooms").status_code,401)

    def test_deadline(self):
        self.hall("@owner",self.f)
        def late(*args,**kw):
            self.clock.return_value+=61
            return test_core.ok("过期回复")
        self.http.side_effect=late
        self.assertEqual(self.post("say",text="你好",replies=1)["status"],"interrupted")
        self.assertNotIn("过期",str(self.scenes(self.f)))

    def test_reset(self):
        self.hall(self.f,self.d)
        self.post("@owner/present")
        ticket=self.post("@owner/knock/"+self.f)["ticket"]
        rooms.reset()
        self.post("@owner/tickets/"+ticket+"/allow",404)
        self.assertEqual(self.c.get("/rooms").json()["locations"][self.f],self.f)

    def test_duplicate_during_and_after(self):
        self.hall("@owner",self.f)
        data=dict(text="你好",replies=1,request_id=self.f)
        def overlap(*args,**kw):
            self.post("say",409,**data)
            self.post("say",409,text="你好",replies=1)
            return test_core.ok("你好")
        self.http.side_effect=overlap
        first=self.post("say",**data)
        self.assertEqual(self.post("say",**data),first)
        self.post("say",409,**dict(data,text="变化"))
        self.assertEqual(self.http.call_count,1)
        self.assertEqual(len(self.scenes(self.f)),2)

    def test_stop_after_admission(self):
        self.hall("@owner",self.f,self.d)
        original=rooms.gateway.generate
        def delayed(*args,**kwargs):
            check=kwargs["before_send"]
            def stop():
                rooms.stop()
                return check()
            return original(*args,**dict(kwargs,before_send=stop))
        with patch("gateway.generate",side_effect=delayed):
            self.assertEqual(self.post("say",text="暂停",replies=1)["status"],"interrupted")
        self.http.assert_not_called()

    def test_midnight_before_dispatch(self):
        self.hall("@owner",self.f,self.d)
        stamp=store.now()
        with patch("gateway.now",side_effect=[stamp,stamp+86400000]):
            self.assertEqual(self.post("say",text="午夜",replies=1)["status"],"interrupted")
        self.http.assert_not_called()
        with store.db() as q:
            self.assertEqual(q("SELECT status FROM attempt WHERE resident IN (?,?)",self.f,self.d),
                             [{"status":"cancelled"}])
