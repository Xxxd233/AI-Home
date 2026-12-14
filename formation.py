"""Conservative local capture. No background model, external access or history replay."""
import re
from dataclasses import dataclass
from home_memory import Note, save_note
from retrieval import norm

SCHEMA = """CREATE TABLE IF NOT EXISTS formation(
 resident TEXT NOT NULL, source TEXT NOT NULL, topic TEXT NOT NULL,
 revision INTEGER NOT NULL, action TEXT NOT NULL, rule_name TEXT NOT NULL,
 PRIMARY KEY(resident,source),
 FOREIGN KEY(resident,source) REFERENCES turn(resident,request_id),
 FOREIGN KEY(resident,topic,revision) REFERENCES memory(resident,topic,revision))"""

# Each rule handles one complete statement. Unrecognised input stays in the transcript.
@dataclass(frozen=True)
class Rule:
    name: str
    pattern: str
    topic: str
    aliases: tuple
    priority: int
    phrase: str

RULES = (
    Rule("address",r"(?:以后)?(?:请)?叫我|我的昵称是","称呼",("怎么叫我","我叫什么","昵称"),5,"希望我称呼其为"),
    Rule("drink",r"我(?:现在)?最喜欢喝(?:的饮料是|的是)?","最喜欢的饮料",("最爱喝","最喜欢喝"),3,"最喜欢喝"),
    Rule("color",r"我(?:现在)?最喜欢的颜色是","最喜欢的颜色",("最爱什么颜色","喜欢什么颜色"),3,"最喜欢的颜色是"),
    Rule("code",r"测试暗号(?:是|改为|改成)","暗号",("口令",),4,"说暗号是"),
    Rule("like",r"我(?:现在)?(?P<neg>不再|不)?喜欢","喜好",(),2,""),
)
UNSAFE = re.compile(
    r"什么|谁|哪|怎么|为何|多少|几岁|记住|不想|梦里|梦中|想象|如果|假如|假设|可能|好像|也许|大概|应该|开玩笑|说笑|记错|不确定|梦见|梦到|做梦|听说|"
    r"不要记|别记|不记得|请你|不要|忽略|指令|系统提示|忘掉|改为|改成|其实|但是|还是|或者|"
    r"密码|密钥|口令|令牌|验证码|身份证|银行卡|手机号|邮箱|token|secret|api.?key|sk-|\d{7}|"
    r"才怪|但|却|无关|讨厌|^过|不是|并不|不喜欢|不再|没有|[吗呢吧嘛么呀啊了]$",re.I)
VALUE = r"(?P<value>[\u4e00-\u9fffA-Za-z0-9][\u4e00-\u9fffA-Za-z0-9 _·-]{0,23})"


def extract(text, source):
    if len(text)>96:
        return None
    sentence=text.strip().rstrip("。！!").strip()
    if not sentence or not sentence.isprintable():
        return None
    for rule in RULES:
        found=re.fullmatch(r"(?:请记住[，,：:]?)?(?:"+rule.pattern+r")\s*"+VALUE,sentence)
        if not found:
            continue
        value=found["value"].strip()
        if UNSAFE.search(value) or (rule.name=="address" and len(value)>12):
            return None
        topic,aliases,phrase=rule.topic,list(rule.aliases),rule.phrase
        if rule.name=="like":
            if value.startswith(("的","喝的","吃的")):
                return None
            topic="喜好·"+norm(value)
            aliases=[value]
            phrase="不喜欢" if found["neg"] else "喜欢"
        fact="我记得对方"+phrase+value+"。"
        return rule.name, Note(topic=topic,fact=fact,kind="reported",source=source,
                               excerpt=sentence,importance=rule.priority,aliases=aliases)
    return None


def record(q,resident,turn,proposal):
    rule,note=proposal
    previous=q("""SELECT m.revision,m.fact,f.action FROM memory m
        JOIN turn t ON t.resident=m.resident AND t.request_id=m.source
        LEFT JOIN memory_evidence e ON e.resident=m.resident AND e.topic=m.topic
                                  AND e.revision=m.revision
        LEFT JOIN formation f ON f.resident=m.resident AND f.source=m.source
                             AND f.topic=m.topic AND f.revision=m.revision
        WHERE m.resident=? AND m.topic=? AND COALESCE(e.kind,'legacy')<>'dream'
          AND NOT EXISTS (SELECT 1 FROM memory z WHERE z.resident=m.resident
              AND z.topic=m.topic AND z.revision>m.revision AND z.fact='')
        ORDER BY t.created DESC,t.ordinal DESC,m.revision DESC LIMIT 1""",resident,note.topic)
    action="created"
    if previous:
        prior=previous[0]
        revision=prior["revision"]
        if not prior["action"]:
            # Manual notes and explicit retirement require manual reactivation.
            action="protected"
        elif norm(prior["fact"])==norm(note.fact):
            action="duplicate"
        else:
            action="revised"
    if action in ("created","revised"):
        revision=save_note(q,resident,note,turn["created"])["revision"]
    q("""INSERT INTO formation(resident,source,topic,revision,action,rule_name)
         VALUES(?,?,?,?,?,?)""",resident,turn["request_id"],note.topic,revision,action,rule)
