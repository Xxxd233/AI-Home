"""Run built-in fictional scenarios in a disposable Python subprocess."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def simulate(days=30):
    if type(days) is not int or not 7 <= days <= 365:
        raise ValueError("模拟天数必须为 7 到 365")
    with tempfile.TemporaryDirectory(prefix="home-lab-") as folder:
        env={k:os.environ[k] for k in ("SYSTEMROOT","WINDIR") if k in os.environ}
        result=subprocess.run(
            [sys.executable,"-I","-B","-X","utf8",str(Path(__file__).resolve()),"--worker",str(days)],
            cwd=folder,env=env,stdout=subprocess.PIPE,encoding="utf-8",timeout=120,check=True)
        return json.loads(result.stdout)


def worker(days):
    if not sys.flags.isolated or not Path.cwd().name.startswith("home-lab-") or any(Path.cwd().iterdir()):
        raise RuntimeError("模拟只能从独立空目录启动")
    target=Path.cwd()/"lab.sqlite"

    def guard(event,args):
        if event in ("socket.connect","socket.getaddrinfo","socket.sendto","socket.bind"):
            raise RuntimeError("模拟禁止联网")
        if event=="sqlite3.connect" and args[0]!=str(target):
            raise RuntimeError("禁止连接其他数据库")

    sys.addaudithook(guard)
    for key in list(os.environ):
        if key.upper() not in ("SYSTEMROOT","WINDIR"):
            del os.environ[key]
    os.environ.update(HOME_DB=str(target),HOME_TIMEZONE="Asia/Shanghai",LAB_KEY="fixture",
                      AUTO_MEMORY="1",PROVIDERS=json.dumps([
        dict(id=name,base="https://"+name+".invalid",model="mock",key_env="LAB_KEY")
        for name in ("primary","backup")]))
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from datetime import datetime,timezone
    from types import SimpleNamespace
    import httpx
    import app
    import spending
    import archive
    import io
    from zipfile import ZipFile
    import initiative
    import social
    import rooms
    import homecoming
    import life
    import growth
    import gateway
    import retrieval
    import store
    # Only this isolated, disposable worker may skip durability syncs.
    import sqlite3
    connect = sqlite3.connect
    def lab_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA journal_mode=MEMORY")
        return conn
    sqlite3.connect = lab_connect

    start=int(datetime(2030,1,1,1,tzinfo=timezone.utc).timestamp()*1000)
    stamp=start

    class VirtualDate(datetime):
        @classmethod
        def now(cls,tz=None):
            return cls.fromtimestamp(stamp/1000,tz)

    app.now=gateway.now=store.now=lambda:stamp
    retrieval.datetime=VirtualDate
    retrieval.clock=SimpleNamespace(time_ns=lambda:stamp*1000000)
    gateway.time=SimpleNamespace(monotonic=lambda:(stamp-start)/1000)
    rooms.monotonic=gateway.time.monotonic
    mode="normal"
    calls=0

    def mock(url,**kwargs):
        nonlocal calls
        calls+=1
        if mode=="offline":
            raise httpx.ConnectError("simulated")
        if mode=="failover" and url.startswith("https://primary.invalid/"):
            return httpx.Response(502)
        if mode=="note_skip":
            return httpx.Response(200,json={"choices":[{"message":{"content":"SKIP"}}],
                                            "usage":{"prompt_tokens":100,"completion_tokens":10}})
        if mode=="note_unknown":
            return httpx.Response(200,json={"choices":[{"message":{"content":"我想换种颜色试试。"}}]})
        msg="我会按时提醒你。" if mode=="promise" else "收到。"
        return httpx.Response(200,json={"choices":[{"message":{"content":msg}}]})

    gateway.httpx.post=mock
    checks=[]
    def check(condition,name):
        if not condition:
            raise RuntimeError("模拟未通过："+name)
        checks.append(name)

    app.init()
    for name in ("lab_a","lab_b"):
        app.create(app.Resident(id=name,persona="虚构测试样本"))
    a,b="lab_a","lab_b"
    def say(key,text,who=a,**kw):
        return app.chat(who,app.Chat(request_id=key,text=text,**kw))

    def recall(who,query):
        return app.search_memory(who,app.Lookup(text=query))

    say("tea","我最喜欢喝红茶")
    say("tea","我最喜欢喝绿茶",b)
    check([r["fact"] for r in recall(b,"最喜欢的饮料")]==["我记得对方最喜欢喝绿茶。"],
          "同一请求编号下两位居民记忆隔离")
    for i in range(10):
        say("repeat"+str(i),"我最喜欢喝红茶")
    check(app.relationship_state(a)["familiarity"]==1 and
          recall(a,"最喜欢的饮料")[0]["revision"]==1,"重复十次不刷关系或记忆版本")
    mode="promise"
    item=say("timer","5分钟后提醒我喝水",allow_reminder=True)["reminder"]
    check(item and item["due"]==start+300000,"明确约定按虚拟时钟登记")
    stamp+=600000
    app.init()
    app.tick()
    app.tick()
    check(len(app.list_reminders(a))==1 and not app.list_reminders(b),"模拟停机后只补发一次")
    app.manage_reminder(a,item["id"],"ack")
    check(app.relationship_state(a)["reminder_stats"]["delayed"]==1,"延误与确认分别入账")
    mode="offline"
    before=app.relationship_state(a)
    try:
        say("down","我最喜欢喝咖啡")
    except app.HTTPException as exc:
        check(exc.status_code==503 and before==app.relationship_state(a)
              and recall(a,"最喜欢的饮料")[0]["revision"]==1,"断网不修改关系和记忆")
    else:
        raise RuntimeError("断网模拟未生效")
    mode="failover"
    check(say("switch","聊聊花园")["model"]=="backup/mock","主线路故障时切到备用")
    mode="normal"
    check(say("cool","看看花园")["model"]=="backup/mock","故障冷却期跳过主线路")
    stages=[[1,before["stage"]]]
    import mood
    trajectory=[]
    for day in range(1,days):
        stamp=start+day*86400000
        if day==1:
            say("change","我现在最喜欢喝乌龙茶")
            check(recall(a,"昨天最喜欢的饮料")[0]["source"]=="tea","跨天按原时间召回")
        if day==days//2:
            idle=app.relationship_state(b)
            check(idle["inactive_days"]==day and idle["trust"]==0,"离线不扣信任")
        event={1:dict(id="one",kind="kept",importance=2),
               2:dict(id="two",kind="kept"),
               3:dict(id="garden",kind="cooperate",importance=2),
               4:dict(id="talk",kind="disagree"),
               5:dict(id="fix",kind="repair",resolves="talk")}.get(day)
        turn=say("day"+str(day),f"第{day+1}天观察花园",relationship_event=event)
        with store.db() as q:
            sample=dict(life.initial(stamp),enabled=True,mood_enabled=True,dreams=False)
            trajectory.append(mood.profile(q,a,sample,stamp))
        if day==1:
            check(turn["model"]=="primary/mock","冷却结束恢复主线路")
        state=app.relationship_state(a)
        if stages[-1][1]!=state["stage"]:
            stages.append([day+1,state["stage"]])
    check(trajectory[0]["long"]==trajectory[1]["long"]==0 and trajectory[2]["long"]>0
          and trajectory[3]["short"]<0 and trajectory[4]["short"]==0
          and all(abs(x["long"])<=2 and abs(x["short"])<=4 for x in trajectory)
          and all(x["long"]==0 for x in trajectory[17:]),
          "心境需多日积累，分歧修复后解除影响，长期无新事件回到平稳")
    check(state["stage"]=="默契逐渐形成" and not state["open"] and state["version"]==4,
          "关系逐步变化，分歧修复后不反复总结")
    check(recall(a,"第一次最喜欢的饮料")[0]["source"]=="tea" and
          recall(a,"最喜欢的饮料")[0]["source"]=="change","旧版本仍可追溯")
    check(not app.list_reminders(a) and len(app.list_reminders(a,"read"))==1,"已确认提醒不重发")
    feelings=dict(life.initial(start),enabled=True,mood_enabled=True,auto_mood=True)
    accepted=0
    for hour in range(days*24):
        at=start+hour*60*life.MINUTE
        change=mood.observe(feelings,dict(created=at,request_id=str(hour),
                               question="看看窗外",answer="我现在有点失落。"))
        accepted+=bool(change)
        feelings.update(change)
        if hour%24>=2 and mood.recent(feelings,at):
            raise RuntimeError("重复自述延长情绪")
    check(accepted==days and not mood.recent(feelings,start+days*86400000),
          "每小时重复同一感受也不叠加，短期影响按时消退")
    # Advance the same minute-scale engine separately from the sparse chat fixtures.
    routine=life.initial(start)
    life.configure(routine,life.Settings(enabled=True,hunger=True,homecoming=True),start)
    routine["share_daily"]=True
    deliveries=[]
    baseline=calls
    minutes={}
    with store.db() as q:
        for minute in range(1,days*1440+1):
            # Separate synthetic media/dialogue inputs, never actual device or chat data.
            if minute%1440==600:
                day_index=minute//1440
                routine["interactions"]=(0,2,6,0,1,3,0)[day_index%7]
                routine["viewed_minutes"]=(0,20,90,0,0,40,0)[day_index%7]
            life.advance(routine,start+minute*life.MINUTE)
            if routine["share_candidate"]:
                initiative.run(q,b,routine,routine["last"])
                message=routine.get("share")
                if message and not message["read"]:
                    deliveries.append(message)
                    message["read"]=True
            name=routine["activity"]
            minutes[name]=minutes.get(name,0)+1
    check({"睡眠","进食","阅读","散步"}<=minutes.keys() and routine["autonomous_cost"]==0,
          "逐分钟模拟生活，活动不调用模型")
    episodes=routine.get("_awakenings",[])
    check(len(episodes)<=days and all(d["episode"]["minutes"]>=30 for _,d in episodes),
          "短睡眠不生成梦境，醒来后按次统计")
    import dreams
    def fades(woke,detail):
        row=dict(woke=woke,detail=json.dumps(detail),written=None)
        views=[dreams.view(row,woke+h*dreams.HOUR) for h in (0,6,24,168,720)]
        return ([v["phase"] for v in views]==["fresh","fragment","day","distant","distant"]
                and all(v["text"].startswith("我") for v in views)
                and views[-1]["text"]==detail["distant"] and detail["mood"] in views[-1]["text"]
                and views[-1]["inspiration"] is None)
    check(all(fades(woke,d) for woke,d in episodes),"逐梦检查四阶段回忆，一个月后只剩主题和当时的心情")
    habits=growth.habit_view(routine,life.local(routine["last"]).date())
    check(len(routine["completed_days"])<=180 and (days<180 or bool(habits)),
          "生活习惯按日期统计，保留不超过 180 个活动日")
    last={}
    for msg in deliveries:
        if msg["activity"] in last and msg["queued"]-last[msg["activity"]]<7*1440*life.MINUTE:
            raise RuntimeError("同一活动重复联系")
        last[msg["activity"]]=msg["queued"]
    check(bool(deliveries) and calls==baseline and len({m["day"] for m in deliveries})==len(deliveries)
          and all(7<=life.local(m["queued"]).hour<23 for m in deliveries),
          "主动分享遵守静默期、每日限额和七天冷却，不增加模型请求")
    end=routine["last"]
    check(len(routine["away"]["completed"])<=5 and routine["away"]["simulated_ms"]==end-start,
          "长期未聊天仍按分钟生活，近况只保留五类活动计数")
    routine.update(homecoming.arrival(routine,end))
    recap=routine["recap"]
    check(0<len(recap["highlights"])<=2 and recap["text"].startswith("我") and
          not recap["gap_ms"] and calls==baseline,"回家近况来自完成的模拟活动，没有额外模型调用")
    resumed=end+2*1440*life.MINUTE
    life.advance(routine,resumed,restart=True)
    routine.update(homecoming.arrival(routine,resumed))
    gap=routine["recap"]
    check(gap["gap_ms"]==resumed-end and not gap["simulated_ms"] and not gap["text"]
          and not gap["highlights"],"停机两天只记录中断时间，不补写活动")
    # Exercise only the isolated gateway mock. Never inherit credentials from the host.
    os.environ.update(INITIATIVE_KEY="fixture",INITIATIVE_PROVIDERS=json.dumps([
        dict(id="notes",base="https://notes.invalid/v1",model="mock",key_env="INITIATIVE_KEY",
             usd_in=1,usd_out=2)]))
    app.life_config(b,life.Settings(enabled=True,share_daily=True,share_model=True,
                                   daily_share_calls=2,daily_share_microusd=3000))
    def complete_activity():
        with store.db() as q:
            sample=life.load(q,b,stamp)
            sample.update(last=stamp,share_candidate=dict(at=stamp,activity="绘画"))
            life.save(q,b,sample)
        job,=app.life_tick(resident=b)
        app.process_share(*job)
        app.process_share(*job)

    mode="note_skip"
    complete_activity()
    check(not app.inbox(b) and calls==baseline+1 and
          app.resident_budget(b)["initiative"]["spent_microusd"]==120,
          "居民决定不发也记录一次开销，重复执行不重复计费")
    stamp+=3*60*life.MINUTE
    mode="note_unknown"
    complete_activity()
    check(len(app.inbox(b))==1 and calls==baseline+2 and
          app.resident_budget(b)["initiative"]["held_microusd"]==2304,
          "费用未知时保留预留额，无额外重试")
    app.life_tick(restart=True,resident=b)
    check(not app.resident_budget(b)["initiative"]["can_reserve"] and
          app.resident_budget(a)["initiative"]["calls_used"]==0 and len(app.inbox(b))==1,
          "重启保留预算和未读状态，两位居民独立记账")
    # At the end of the same fictional day, pause every billable action.
    app.set_house_budget(spending.Policy(expected_revision=0,daily_microusd=0))
    for i in range(2):
        try:
            say("blocked"+str(i),"还有额度吗")
        except app.HTTPException as exc:
            if exc.status_code!=409:
                raise
        else:
            raise RuntimeError("全屋预算未拦截请求")
    alerts=[x for x in app.budget_alerts() if x["scope"]=="household"]
    check(calls==baseline+2 and len(alerts)==1 and alerts[0]["kind"]=="exhausted",
          "全屋预算为零，模型停用，屋主只收到一条同级提醒")
    app.read_budget_alert(alerts[0]["id"])
    app.init()
    check(not any(x["scope"]=="household" for x in app.budget_alerts())
          and app.house_budget()["daily_microusd"]==0,
          "重启后全屋限额依然生效，已读提醒不会重复出现")
    app.plan_reminder(a,app.promises.Plan(id="free",body="模拟提醒",due=stamp+life.MINUTE))
    stamp+=life.MINUTE
    app.tick()
    with ZipFile(io.BytesIO(archive.export(a))) as backup:
        check(backup.testzip() is None and app.inbox(a)[0]["id"]=="free" and calls==baseline+2,
              "预算耗尽后仍可投递提醒并导出备份")
    # Two short door scenarios follow the separate year-long activity simulation.
    # Use new local days to exercise the persistent cooldown without real waiting.
    def knock_day(activity, door):
        nonlocal stamp
        app.life_config(a,life.Settings(enabled=True,visit_peers=[b],peer_memory=True,interests=[activity],explore=False))
        app.life_config(b,life.Settings(enabled=True,visit_peers=[a],daily_minutes=0,
                                       peer_memory=True,interests=["绘画"],
                                       share_daily=False,share_model=False,visit_door=door))
        for _ in range(6):
            stamp+=5*life.MINUTE
            app.life_tick()
        return rooms.outing

    stamp=start+days*86400000
    first=knock_day("阅读","ask")
    check(bool(first) and first.state=="waiting" and rooms.location(a)==a and not rooms.memories(a),
          "敲门在门外等待，未获得同意前没有共同发言")
    rooms.decide(b,first.ticket,"deny")
    social.process(first,app.lock,app.now)
    check(rooms.outing is None and rooms.location(a)==a and not rooms.memories(b),
          "一次拒绝即结束拜访，不留下未说过的话")
    check(not app.peer_history(a,b) and not app.peer_history(b,a),
          "婉拒不改变任何一方的关系")
    owner_view=app.relationship_state(a)
    stamp+=86400000
    second=knock_day("散步","auto")
    check(bool(second) and second.guest==a and second.host==b,"次日从新活动发起拜访")
    stamp+=5000
    social.process(second,app.lock,app.now)
    social.process(second,app.lock,app.now)
    heard=rooms.memories(b)
    check(len(heard)==2 and [x["speaker"] for x in heard]==[b,a] and
          {x["event_id"] for x in heard}=={x["event_id"] for x in rooms.memories(a)} and
          rooms.location(a)==a and rooms.location(b)==b and calls==baseline+2,
          "零预算本地串门仅各说一句，双方各自记下共同经历，结束即回房")
    visitor,host=app.peer_state(a,b),app.peer_state(b,a)
    check(visitor["familiarity"]==host["familiarity"]==1 and visitor["rapport"]==1
          and host["rapport"]==0 and visitor["trust"]==host["trust"]==0
          and visitor["impression"]!=host["impression"]
          and owner_view["version"]==app.relationship_state(a)["version"] and calls==baseline+2,
          "相同的散步话题留下两份独立感受，不改变对屋主的看法或增加模型请求")
    return {"双方印象":[visitor["impression"],host["impression"]],
            "串门实录":[row["recollection"] for row in reversed(heard)],"回家近况":recap["text"],"主动分享次数":len(deliveries),"近期习惯":[x["text"] for x in habits],"梦境数量":len(episodes),"梦境日记数量":sum(d["journal"] for _,d in episodes),"活动分钟":minutes,"模拟天数":days,"虚构居民":2,"模拟模型请求":calls,"通过":checks,
            "关系阶段记录":stages,"摘要更新次数":state["version"]}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="AI 小屋隔离模拟")
    parser.add_argument("--days",type=int,default=30)
    parser.add_argument("--json",action="store_true")
    parser.add_argument("--worker",type=int,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.worker is not None:
        print(json.dumps(worker(args.worker)))
    else:
        report=simulate(args.days)
        if args.json:
            print(json.dumps(report,ensure_ascii=False,indent=2))
        else:
            print(f"AI 小屋模拟报告 · {args.days} 天 · 2 名虚构居民")
            for line in report["通过"]:
                print("通过  "+line)
            for day,stage in report["关系阶段记录"]:
                print(f"第 {day} 天  {stage}")
            print("近期习惯",report["近期习惯"])
            print("梦境数量",report["梦境数量"],"梦境日记数量",report["梦境日记数量"])
            print("活动分钟",report["活动分钟"])
            print("回家近况",report["回家近况"])
            print("串门实录",*report["串门实录"],"双方印象",*report["双方印象"],sep="\n")
            print("本地活动分享次数",report["主动分享次数"])
            print("摘要更新次数",report["摘要更新次数"],"模拟模型请求",report["模拟模型请求"])
