"""Portable single-resident snapshot and offline restore to a NEW SQLite file."""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import tempfile
import json
import os
from pathlib import Path
import re
from zipfile import ZipFile, ZIP_DEFLATED

import store

TABLES = dict(resident="id", turn="ordinal", memory="topic,revision",
              memory_evidence="topic,revision", memory_labels="topic,revision",
              formation="source", relationship_log="ordinal", promise="created,id",
              attempt="created,request_id,seq", life="resident", contact="source", dream="woke", reflection="source", shared_scene="created,event_id")
TABLES.update(boundary="resident",chat_options="request_id")
V8_TABLES=TABLES.copy()
TABLES["peer_log"]="peer,ordinal"
LIMIT = 512*1024*1024


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def readable(table, row):
    if table=="resident":
        return f"AI 小屋 · {row['id']}\n档案含私人内容，请妥善保存。时间采用 UTC。\n\n【对话】"
    if table=="turn":
        date=datetime.fromtimestamp(row["created"]/1000,timezone.utc)
        return f"\n{date:%Y-%m-%d %H:%M:%S} UTC · {row['request_id']}\n屋主：{row['question']}\n居民：{row['answer']}"
    if table=="memory":
        return f"\n【记忆历史】{row['topic']} · 版本 {row['revision']} · 来源 {row['source']}\n{row['fact'] or '已撤回'}"
    if table=="memory_evidence":
        return f"【来源类型】{row['topic']} · 版本 {row['revision']} · {row['kind']}"
    if table=="relationship_log":
        detail=json.loads(row["detail"])
        new=detail["after"]
        if new["version"]!=detail["before"]["version"]:
            return f"\n【关系摘要】{row['source']}\n{new['summary']}"
    if table=="peer_log":
        detail=json.loads(row["detail"])
        new=detail["after"]
        origin={"room":"房间对话","model":"模型串门","local":"本地模拟"}[detail["origin"]]
        if detail["event"]:
            origin+=" · 屋主标注"
        line=f"\n【我与{row['peer']}】{origin} · {row['reply_id']}\n{new['impression']}"
        if new["version"]!=detail["before"]["version"]:
            line+="\n"+new["summary"]
        return line
    if table=="shared_scene":
        return f"\n【共同经历】{row['room']} · {row['recollection']}"
    if table=="promise":
        return f"\n【约定】{row['state']} · {row['body']}"
    return ""


def export(r):
    if not re.fullmatch("[a-z0-9_-]{1,40}",r):
        raise KeyError(r)
    with tempfile.TemporaryFile() as data, tempfile.TemporaryFile() as txt:
        txt.write(b"\xef\xbb\xbf")
        return _pack(r,data,txt)


def ledger_signature(rows):
    # Independent of row order, retaining multiplicity even for identical retries.
    hashes=sorted(hashlib.sha256(encode(row)).digest() for row in rows)
    return hashlib.sha256(b"".join(hashes)).hexdigest()


def _pack(r,data,txt):
    counts={}
    with store.db() as q:
        q("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
          if os.getenv("DATABASE_URL") else "BEGIN")
        for table,order in TABLES.items():
            field="id" if table=="resident" else "resident"
            counts[table]=0
            for row in q.stream(f"SELECT * FROM {table} WHERE {field}=? ORDER BY {order}",r):
                data.write(encode([table,row])+b"\n")
                line=readable(table,row)
                if line:
                    txt.write(("\r\n".join(line.splitlines())+"\r\n").encode())
                if data.tell()+txt.tell()>LIMIT:
                    raise OverflowError("Archive too large")
                counts[table]+=1
            if not counts["resident"]:
                raise KeyError(r)
        ledger=ledger_signature(q.stream("SELECT * FROM attempt WHERE resident=?",r))
    hashes={}
    buf=io.BytesIO()
    with ZipFile(buf,"w",ZIP_DEFLATED) as z:
        for name,stream in (("memory.txt",txt),("restore.jsonl",data)):
            stream.seek(0)
            checksum=hashlib.sha256()
            with z.open(name,"w") as dest:
                while block:=stream.read(1024*1024):
                    checksum.update(block)
                    dest.write(block)
            hashes[name]=checksum.hexdigest()
        meta=dict(version=9,resident=r,counts=counts,created=store.now(),sha256=hashes,ledger=ledger)
        z.writestr("manifest.json",encode(meta))
    return buf.getvalue()


def restore(source,target):
    with ZipFile(source) as z:
        if (sorted(z.namelist())!=["manifest.json","memory.txt","restore.jsonl"]
                or z.getinfo("manifest.json").file_size>8192
                or sum(item.file_size for item in z.infolist())>LIMIT+8192):
            raise ValueError("文件清单或体积异常")
        meta=json.loads(z.read("manifest.json"))
        r=meta["resident"]
        if meta["version"] not in (1,2,3,4,5,6,7,8,9) or not re.fullmatch("[a-z0-9_-]{1,40}",r):
            raise ValueError("备份版本或居民编号异常")
        hashes={}
        for name in ("memory.txt","restore.jsonl"):
            with z.open(name) as stream:
                hashes[name]=hashlib.file_digest(stream,"sha256").hexdigest()
        if meta["sha256"]!=hashes:
            raise ValueError("校验失败")
        with z.open("restore.jsonl") as rows:
            return _restore(rows,target,r,meta)


def _restore(rows,target,r,meta):
    target=Path(target)
    if target.suffix!=".sqlite":
        raise ValueError("目标必须为新 .sqlite 文件")
    os.close(os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
    try:
        store.init(sqlite_path=target)
        counts=dict.fromkeys(TABLES,0)
        if meta["version"]<9:
            meta["counts"].setdefault("peer_log",0)
        if meta["version"]<7:
            meta["counts"].update(boundary=0,chat_options=0)
        if meta["version"]<6:
            meta["counts"].setdefault("shared_scene",0)
        if meta["version"]<5:
            meta["counts"].setdefault("reflection",0)
        if meta["version"]<4:
            meta["counts"].setdefault("dream",0)
        if meta["version"]<3:
            meta["counts"].setdefault("contact",0)
        if meta["version"]==1:
            meta["counts"]["life"]=0
        with store.db(sqlite_path=target) as q:
            columns={t:[c["name"] for c in q(f"PRAGMA table_info({t})")] for t in TABLES}
            for line in rows:
                table,row=json.loads(line)
                if table=="attempt" and meta["version"]<8:
                    row.setdefault("reserved_microusd",None)
                    row.setdefault("charge_microusd",None)
                if table not in columns or set(row)!=set(columns[table]):
                    raise ValueError("字段不匹配")
                if row["id" if table=="resident" else "resident"]!=r:
                    raise ValueError("居民编号不一致")
                names=columns[table]
                marks=",".join("?" for _ in names)
                q(f"INSERT INTO {table} ({','.join(names)}) VALUES ({marks})",*(row[k] for k in names))
                counts[table]+=1
            if counts!=meta["counts"] or counts["resident"]!=1 or q("PRAGMA foreign_key_check"):
                raise ValueError("数据校验失败")
            if "ledger" in meta and ledger_signature(q.stream("SELECT * FROM attempt"))!=meta["ledger"]:
                raise ValueError("恢复账目与原库不一致")
            if q("PRAGMA integrity_check")!=[{"integrity_check":"ok"}]:
                raise ValueError("数据库校验失败")
        return counts
    except BaseException:
        target.unlink(missing_ok=True)
        raise


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="恢复可信的 AI 小屋 ZIP 到全新 SQLite 文件")
    parser.add_argument("source")
    parser.add_argument("target")
    args=parser.parse_args()
    print("恢复完成",restore(args.source,args.target))
