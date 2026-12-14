import unittest,tempfile,os,json,httpx,uuid
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import app

def ok(text,**kw):
    return httpx.Response(200,json={"choices":[{"message":dict(content=text,**kw)}],
        "usage":{"prompt_tokens":100,"completion_tokens":10}})

class TestCore(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env=patch.dict(os.environ,dict(HOME_TOKEN="a"*40,HOME_DB=tmp.name+"/test.db",TEST_KEY="test",
            PROVIDERS=json.dumps([dict(id=k,model="m",base="https://example.invalid",key_env="TEST_KEY",
            usd_in=1,usd_out=2) for k in ["main","backup","last"]])))
        env.start()
        os.environ.pop("DATABASE_URL",None)
        if os.getenv("TEST_DATABASE_URL"):
            os.environ["DATABASE_URL"]=os.environ["TEST_DATABASE_URL"]
        self.addCleanup(env.stop)
        from gateway import circuit
        circuit.state.clear()
        self.c=TestClient(app)
        self.c.__enter__()
        self.addCleanup(self.c.__exit__,None,None,None)
        self.assertEqual(self.c.get("/residents").status_code,401)
        self.c.headers["Authorization"]="Bearer "+"a"*40
        self.f,self.d=[uuid.uuid4().hex for _ in range(2)]
        for r in (self.f,self.d):
            self.assertEqual(self.c.post("/residents",json=dict(id=r,persona=r)).status_code,200)
        self.path="/residents/"+self.f
    def chat(self,n,text="问候",tool=False):
        return self.c.post(self.path+"/chat",json=dict(text=text,request_id=n,allow_memory_tool=tool))
    def test_failover(self):
        call={"type":"function","id":"a","function":{"name":"recall","arguments":'{"topic":"饮料"}'}}
        with patch("gateway.httpx.post",side_effect=[ok(None,tool_calls=[call]),httpx.Response(502),
                   httpx.Response(502),ok("收到")]) as post,patch("app.recall",wraps=__import__('store').recall) as look:
            self.assertEqual(self.chat("q",tool=True).json()["model"],"last/m")
            self.assertEqual(look.call_count,2)
            self.assertEqual(post.call_args_list[1].kwargs["json"],post.call_args_list[3].kwargs["json"])
            self.assertEqual(self.chat("q",tool=True).json()["answer"],"收到")
            self.assertEqual(self.chat("q","变化").status_code,409)
            self.assertEqual(post.call_count,4)
            a=self.c.get(self.path+"/records/attempt").json()
            self.assertEqual(len(a),4)
            self.assertEqual(sum(t["estimated_usd"] or 0 for t in a),0.00024)
    def test_memory(self):
        with patch("gateway.httpx.post",side_effect=[httpx.Response(502),ok("ok"),ok("ok"),ok("ok")]) as post:
            self.assertEqual(self.chat("a").json()["model"],"backup/m")
            for fact in ["乌龙","柠檬茶"]:
                note=dict(topic="饮料",fact=fact,source="a")
                self.assertEqual(self.c.post(self.path+"/memory",json=note).status_code,200)
            self.chat("b","饮料")
            body=str(post.call_args.kwargs)
            self.assertIn("柠檬茶",body)
            self.assertNotIn("乌龙",body)
            self.path="/residents/"+self.d
            self.assertEqual(self.c.post(self.path+"/memory",json=note).status_code,422)
            self.chat("b","饮料")
            self.assertNotIn("柠檬茶",str(post.call_args.kwargs))
            self.assertEqual(len(self.c.get(self.path+"/records/turn").json()),1)
    def test_outage(self):
        with patch("gateway.httpx.post",return_value=httpx.Response(502)):
            self.assertEqual(self.chat("a").status_code,503)
            self.assertEqual(self.c.get(self.path+"/records/turn").json(),[])
    def test_restart(self):
        with patch("gateway.httpx.post",return_value=ok("存档")):
            self.chat("saved")
        with TestClient(app,headers=self.c.headers) as c:
            self.assertEqual(c.get(self.path+"/records/turn").json()[0]["answer"],"存档")

    def test_trace_and_route_affinity(self):
        call={"type":"function","id":"x","function":{"name":"recall","arguments":'{"topic":"书"}'}}
        with patch("gateway.httpx.post",side_effect=[httpx.Response(502),ok(None,tool_calls=[call]),ok("好")]):
            self.assertEqual(self.chat("x",tool=True).status_code,200)
        trace=self.c.get(self.path+"/trace/x").json()
        self.assertEqual(trace["final_model"],"backup/m")
        self.assertEqual([(a["provider"],a["stage"]) for a in trace["attempts"]],
            [("main","chat"),("backup","chat"),("backup","after_tool")])
        self.assertEqual(trace["unpriced"],1)
        self.assertEqual(self.c.get("/residents/"+self.d+"/trace/x").json()["attempts"],[])

    def test_cooldown(self):
        from gateway import circuit
        with patch("gateway.httpx.post",side_effect=[httpx.ReadTimeout("late"),ok("b"),
               httpx.Response(502),ok("b"),ok("b"),ok("m")]) as post:
            for n in "123":
                self.assertEqual(self.chat(n).json()["model"],"backup/m")
            self.assertEqual(post.call_count,5)
            self.assertEqual(self.c.get(self.path+"/trace/3").json()["attempts"][0]["status"],"cooldown")
            self.assertNotIn("TEST_KEY",self.c.get("/routes").text)
            self.assertGreater(circuit.remaining("main"),0)
            with patch("gateway.time.monotonic",return_value=circuit.state["main"][1]+1):
                self.assertEqual(self.chat("4").json()["model"],"main/m")
            self.assertEqual(circuit.remaining("main"),0)

    def test_bad_tool(self):
        with patch("gateway.httpx.post",side_effect=[ok("x",tool_calls=[{}]),ok("fine")]):
            self.assertEqual(self.chat("invalid",tool=True).json()["answer"],"fine")

    def test_config(self):
        from gateway import providers
        for bad in ["{}","invalid",'[{}]',os.environ["PROVIDERS"].replace("backup","main")]:
            with patch.dict(os.environ,PROVIDERS=bad),self.assertRaises(RuntimeError):
                providers()

    def test_legacy_sqlite(self):
        import sqlite3
        from store import init
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,HOME_DB=folder+"/old",DATABASE_URL=""):
            con=sqlite3.connect(os.environ["HOME_DB"])
            con.execute("CREATE TABLE attempt(resident TEXT,request_id TEXT,created BIGINT)")
            con.execute("INSERT INTO attempt VALUES('fish','old',1)")
            con.commit()
            init()
            init()
            self.assertEqual(con.execute("SELECT resident,stage FROM attempt").fetchone(),("fish",None))
            con.close()
