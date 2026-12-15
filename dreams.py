"""Fictional first-person recollections, isolated from evidence and action queues."""
import hashlib
import json

HOUR=3600000
DAY=24*HOUR
SCHEMA="""CREATE TABLE IF NOT EXISTS dream(
 resident TEXT NOT NULL REFERENCES resident(id), woke BIGINT NOT NULL,
 detail TEXT NOT NULL, diary TEXT, written BIGINT, PRIMARY KEY(resident,woke))"""

# Scene, one key image, distant impression, optional inspiration.
SCENES=(
    ("家里漏雨了，我站在屋顶上，一条白鱼在瓦片之间游来游去","家里漏雨了，我爬上了屋顶","家里漏雨","绘画"),
    ("我翻开一本书，纸页全变成小船，沿着楼梯漂进花园","我书里的纸船漂进了花园","纸船","阅读"),
    ("我给窗台上的小树浇水，它一直长到云层里，我伸手摘下了一颗星星","我种的树长到了云里","一棵树","照料植物"),
    ("我沿着海边走，脚印一串串亮起来，像有人把月光藏在沙子里","我在一片发光的沙滩上散步","海边","散步"),
    ("我推开门，屋里下起了小雨，每一滴落在杯沿上都响成了琴声","我听见雨滴在屋里弹琴","一段旋律","听音乐"),
)


def step(s,stamp,old,activity):
    if not s["dreams"]:
        return
    if activity=="睡眠":
        if old!="睡眠":
            inputs=dict(tired=round(100-s["energy"]),sleepy=round(s["sleepiness"]),
                        load=round(s["load"]),activity=s["spent_minutes"],
                        interactions=s["interactions"],viewed=s["viewed_minutes"])
            score=min(100,round(.25*inputs["tired"]+.25*inputs["sleepy"]+.2*inputs["load"]
                +min(15,inputs["activity"]/30)+min(20,inputs["interactions"]*2)
                +min(25,inputs["viewed"]/5)))
            s["sleep_episode"]=dict(start=stamp,minutes=0,score=score,inputs=inputs)
            s.update(interactions=0,viewed_minutes=0)
        if s.get("sleep_episode"):
            s["sleep_episode"]["minutes"]+=1
        return
    episode=s.pop("sleep_episode",None)
    if not episode or old!="睡眠":
        return
    roll=hashlib.sha256(f"{s['seed']}/{episode['start']}".encode()).digest()
    intensity=episode["score"]
    if episode["minutes"]<30 or intensity<25 or roll[0]*100>=intensity*256:
        return
    scene,key,theme,interest=SCENES[roll[1]%len(SCENES)]
    mood="着急" if intensity>=75 else ("好奇" if roll[2]%2 else "安心")
    sensory=("我记得空气里有股淡淡的木头香","我手里还攥着一张折起来的车票",
             "我低头看见鞋带在发光","我听到远处有人拉小提琴","我记得天边挂着两个月亮")[roll[4]%5]
    companion="，我好像还听见你在身后喊我" if episode["inputs"]["interactions"] else ""
    detail=dict(episode=episode,mood=mood,
        fresh=f"我梦见{scene}。{sensory}{companion}。我当时挺{mood}的。",
        day=f"我记得梦里{key}。我当时挺{mood}的。",
        distant=f"我记得做过一个跟{theme}有关的梦，当时挺{mood}的。",
        inspiration=interest if interest in s["interests"] and s["energy"]>=50 else None)
    # Keep a journal only for an occasional vivid dream tied to an existing interest.
    detail["journal"]=bool(s.get("auto_diary",True) and detail["inspiration"]
                           and intensity>=65 and roll[3]<96)
    s.setdefault("_awakenings",[]).append((stamp,detail))


def flush(q,r,s):
    for woke,detail in s.pop("_awakenings",[]):
        diary=detail["fresh"] if detail["journal"] else None
        q("""INSERT INTO dream(resident,woke,detail,diary,written) VALUES(?,?,?,?,?)
            ON CONFLICT(resident,woke) DO NOTHING""",r,woke,json.dumps(detail,ensure_ascii=False),diary,woke if diary else None)


def afterglow(q,r,stamp):
    """Only the latest awakening can affect the present. Reads never refresh it."""
    rows=q("SELECT woke,detail FROM dream WHERE resident=? AND woke<=? ORDER BY woke DESC LIMIT 1",
           r,stamp)
    if not rows or not 0<=stamp-rows[0]["woke"]<HOUR:
        return None
    woke=rows[0]["woke"]
    item=json.loads(rows[0]["detail"])
    mood=item["mood"]
    duration=HOUR if mood=="着急" else HOUR//2
    age=stamp-woke
    if age>=duration:
        return None
    feelings={"着急":("我醒了还有点着急。","我已经慢慢缓过来了。"),
              "好奇":("我还挺想知道后来怎么样了。","我还有一点好奇。"),
              "安心":("我醒来心里还挺踏实的。","我心里还留着一点安宁。")}
    if mood not in feelings:
        return None
    fading=age>=duration//2
    return dict(woke=woke,mood=mood,until=woke+duration,
                strength="fading" if fading else "recent",text=feelings[mood][int(fading)])


def view(row,stamp):
    item=json.loads(row["detail"])
    age=max(0,stamp-row["woke"])
    phase="fresh" if age<DAY else "day" if age<7*DAY else "distant"
    text=item[phase]
    if 6*HOUR<=age<DAY:
        # Existing scenes keep their sensory cue in the second sentence.
        scene,separator,_=item["fresh"].partition("。")
        text=scene+"。我记不清别的细节了，当时挺"+item["mood"]+"的。" if separator else item["day"]
        phase="fragment"
    return dict(kind="dream",intensity=item["episode"]["score"],woke=row["woke"],phase=phase,text=text,
                mood=item["mood"],written=row["written"],
                inspiration=item["inspiration"] if age<DAY else None)


def write(q,r,woke,stamp):
    rows=q("SELECT * FROM dream WHERE resident=? AND woke=?",r,woke)
    if not rows or woke>stamp:
        return None
    text=view(rows[0],stamp)["text"]
    q("""UPDATE dream SET diary=?,written=? WHERE resident=? AND woke=? AND diary IS NULL""",
      text,stamp,r,woke)
    return read(q,r,woke,stamp)


def read(q,r,woke,stamp=None):
    rows=q("SELECT diary,written FROM dream WHERE resident=? AND woke=? AND diary IS NOT NULL",r,woke)
    if rows and (stamp is None or woke<=stamp and rows[0]["written"] is not None and rows[0]["written"]<=stamp):
        return dict(kind="dream_diary",written=rows[0]["written"],
                    text="我翻了自己的梦境日记，读到这样一段话：“"+rows[0]["diary"]+"”")


def tell(q,r,stamp,woke,source):
    """Read exactly one source. A missing journal never falls back to a dream."""
    if woke is None:
        rows=q("SELECT * FROM dream WHERE resident=? AND woke<=? ORDER BY woke DESC LIMIT 1",r,stamp)
    else:
        rows=q("SELECT * FROM dream WHERE resident=? AND woke=? AND woke<=?",r,woke,stamp)
    if not rows:
        return None
    row=rows[0]
    if source=="diary":
        entry=read(q,r,row["woke"],stamp)
        return dict(**entry,woke=row["woke"]) if entry else None
    memory=view(row,stamp)
    return {k:memory[k] for k in ("kind","woke","text","phase","mood")}
