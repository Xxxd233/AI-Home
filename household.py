"""Encrypted household checkpoints. Each manifest independently identifies all its blocks."""
import httpx
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from cryptography.exceptions import InvalidTag

import archive
import snapshots
import store

V1_TABLES = {**archive.V8_TABLES, "room_request": "initiator,request_id"}
V2_TABLES = {**V1_TABLES, "house_budget": "id", "budget_notice": "created,id"}
TABLES = {**V2_TABLES, "peer_log": archive.TABLES["peer_log"]}
BLOCK = 512 * 1024
NAME = r"[0-9]{13}-[0-9a-f]{64}\.home"
PART = r"[0-9a-f]{64}\.part"
LOCK = threading.Lock()
ERROR = None


def root():
    return Path(os.getenv("BACKUP_DIR") or "backups") / "household"


def versions(folder):
    return sorted((p.name for p in folder.glob("*.home")
                   if p.is_file() and not p.is_symlink() and re.fullmatch(NAME,p.name)), reverse=True)


def identifier(key, raw):
    return hmac.digest(bytes.fromhex(key), b"home-block-v1\0"+raw, "sha256").hex()


def seal(key, label, raw):
    nonce=os.urandom(12)
    return nonce+snapshots.cipher(key).encrypt(nonce,raw,label.encode())


def open_data(key, label, data):
    return snapshots.cipher(key).decrypt(data[:12],data[12:],label.encode())


def read_block(key, name, data):
    raw=open_data(key,name,data)
    if identifier(key,raw)+".part"!=name:
        raise ValueError("数据块编号不匹配")
    return raw


def manifest(key, name, data):
    if not re.fullmatch(NAME,name) or archive.digest(data)!=name[14:-5]:
        raise ValueError("家庭清单校验失败")
    meta=json.loads(open_data(key,"household-v1",data))
    expected={1:V1_TABLES,2:V2_TABLES,3:TABLES}.get(meta["version"])
    if (expected is None or name[:13]!=str(meta["created"])
            or set(meta["counts"])!=set(expected)
            or not all(re.fullmatch(PART,n) for n in meta["parts"])):
        raise ValueError("不支持的家庭清单")
    return meta


def blocks(q, counts):
    for table,order in TABLES.items():
        sort=order if table in ("resident","room_request","house_budget","budget_notice") else "resident,"+order
        if table=="attempt":
            sort+=",run_id,stage,provider,model,status,ms,input_tokens,output_tokens,estimated_usd,reserved_microusd,charge_microusd"
        data=bytearray()
        for row in q.stream(f"SELECT * FROM {table} ORDER BY {sort}"):
            line=archive.encode([table,row])+b"\n"
            if data and len(data)+len(line)>BLOCK:
                yield bytes(data)
                data.clear()
            data.extend(line)
            counts[table]+=1
        if data:
            yield bytes(data)


def capture(folder,key):
    snapshots.cipher(key)
    with LOCK:
        parts=[]
        written=0
        counts=dict.fromkeys(TABLES,0)
        with store.db() as q:
            q("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
              if os.getenv("DATABASE_URL") else "BEGIN")
            if not q("SELECT 1 FROM resident LIMIT 1"):
                raise ValueError("没有可备份的居民")
            stamp=store.now()
            for raw in blocks(q,counts):
                name=identifier(key,raw)+".part"
                path=folder/name
                parts.append(name)
                if path.is_file() and not path.is_symlink():
                    try:
                        read_block(key,name,path.read_bytes())
                        continue
                    except (ValueError,InvalidTag):
                        pass
                data=seal(key,name,raw)
                read_block(key,name,data)
                snapshots.atomic_write(path,data)
                written+=1
        meta=dict(version=3,created=stamp,parts=parts,counts=counts)
        data=seal(key,"household-v1",archive.encode(meta))
        name=f"{stamp}-{archive.digest(data)}.home"
        manifest(key,name,data)
        snapshots.atomic_write(folder/name,data)
        return dict(name=name,blocks=len(parts),written=written,counts=counts)


def recover(source,key,target=None):
    """Verify via a full offline rebuild. Publish only after commit and integrity checks."""
    source=Path(source)
    meta=manifest(key,source.name,source.read_bytes())
    if target is not None:
        target=Path(target)
        if target.suffix!=".sqlite" or target.exists():
            raise ValueError("请选择尚不存在的 .sqlite 文件")
    with tempfile.TemporaryDirectory(dir=target.parent if target else None) as tmp:
        path=Path(tmp)/"rebuild.sqlite"
        path.touch(mode=0o600)
        store.init(sqlite_path=path)
        counts=dict.fromkeys(meta["counts"],0)
        with store.db(sqlite_path=path) as q:
            columns={t:[c["name"] for c in q(f"PRAGMA table_info({t})")] for t in counts}
            for name in meta["parts"]:
                raw=read_block(key,name,(source.parent/name).read_bytes())
                for line in raw.splitlines():
                    table,row=json.loads(line)
                    if table=="attempt" and meta["version"]==1:
                        row.setdefault("reserved_microusd",None)
                        row.setdefault("charge_microusd",None)
                    if table not in columns or set(row)!=set(columns[table]):
                        raise ValueError("数据结构不匹配")
                    fields=columns[table]
                    marks=",".join("?" for _ in fields)
                    q(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({marks})",*(row[f] for f in fields))
                    counts[table]+=1
            if (not counts["resident"] or counts!=meta["counts"] or q("PRAGMA foreign_key_check")
                    or q("PRAGMA integrity_check")!=[{"integrity_check":"ok"}]):
                raise ValueError("家庭恢复校验失败")
            report=dict(created=meta["created"],counts=counts,
                        pending_calls=q("SELECT COUNT(*) AS n FROM attempt WHERE status='pending'")[0]["n"],
                        pending_rooms=q("SELECT COUNT(*) AS n FROM room_request WHERE result IS NULL")[0]["n"])
        if target:
            os.link(path,target)
        return report


def pull(client,folder,key):
    """Publish manifests only after all referenced local blocks authenticate."""
    url="/household/backups"
    names=client.get(url).raise_for_status().json()
    if not names:
        raise ValueError("暂无家庭备份，请核对开关、密钥与每日备份时间")
    checked=set()
    written=0
    errors=[]
    for name in names:
        if not re.fullmatch(NAME,name):
            raise ValueError("版本名异常")
        try:
            path=folder/name
            if path.is_file() and not path.is_symlink() and archive.digest(path.read_bytes())==name[14:-5]:
                data=path.read_bytes()
            else:
                data=client.get(url+"/"+name).raise_for_status().content
            meta=manifest(key,name,data)
            for part in meta["parts"]:
                if part in checked:
                    continue
                dest=folder/part
                try:
                    if dest.is_symlink():
                        raise ValueError
                    read_block(key,part,dest.read_bytes())
                except (FileNotFoundError,InvalidTag,ValueError):
                    incoming=client.get(url+"/"+part).raise_for_status().content
                    read_block(key,part,incoming)
                    snapshots.atomic_write(dest,incoming)
                    written+=1
                checked.add(part)
            snapshots.atomic_write(path,data)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401,403):
                raise
            errors.append((name,exc.response.status_code))
        except (OSError,InvalidTag,ValueError,httpx.RequestError) as exc:
            errors.append((name,type(exc).__name__))
    if errors:
        raise ValueError(f"部分版本同步失败 {errors}")
    return written


def verify_parts(folder, key, name, verified):
    meta=manifest(key,name,(folder/name).read_bytes())
    for part in meta["parts"]:
        if part in verified:
            continue
        path=folder/part
        if path.is_symlink() or not path.is_file():
            raise ValueError("家庭备份缺少数据块")
        read_block(key,part,path.read_bytes())
        verified.add(part)


def scheduled(day,zone,key):
    from datetime import datetime
    global ERROR
    try:
        folder=root()
        today=[name for name in versions(folder)
               if datetime.fromtimestamp(int(name[:13])/1000,zone).date()==day]
        verified=set()
        invalid=[]
        for name in today:
            try:
                verify_parts(folder,key,name,verified)
            except (InvalidTag,ValueError,FileNotFoundError):
                invalid.append(name)
        if not today or today[0] in invalid:
            # Rebuild from live data. A newer revision may no longer contain
            # the bytes required by an older, damaged snapshot.
            fresh=capture(folder,key)
            verified.clear()
            verify_parts(folder,key,fresh["name"],verified)
            for name in invalid.copy():
                try:
                    verify_parts(folder,key,name,verified)
                    invalid.remove(name)
                except (InvalidTag,ValueError,FileNotFoundError):
                    pass
        ERROR=("旧快照仍有损坏，请核对 "+invalid[0]) if invalid else None
    except Exception:
        ERROR="家庭备份失败，请检查服务日志"
        raise
