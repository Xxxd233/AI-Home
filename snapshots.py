"""Encrypted daily versions, kept outside the application database."""
import asyncio
import uuid
from datetime import datetime
import logging
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
import archive
import store

MAGIC=b"AIHOME1\n"
LOG=logging.getLogger(__name__)


def cipher(key):
    if not re.fullmatch("[0-9a-fA-F]{64}",key):
        raise ValueError("HOME_ARCHIVE_KEY 需要 64 位十六进制字符")
    return AESGCM(bytes.fromhex(key))


def unlock(data,key):
    if not data.startswith(MAGIC):
        raise ValueError("备份格式异常")
    return cipher(key).decrypt(data[8:20],data[20:],MAGIC)


def directory(r):
    if not re.fullmatch("[a-z0-9_-]{1,40}",r):
        raise ValueError("居民编号异常")
    return Path(os.getenv("BACKUP_DIR") or "backups")/("resident-"+r)


def versions(r):
    folder=directory(r)
    return sorted((p for p in folder.glob("*.aih") if not p.is_symlink() and
                   re.fullmatch(r"[0-9]{8}-[a-f0-9]{64}\.aih",p.name)),reverse=True)


def atomic_write(path,data):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            if archive.digest(tmp.read_bytes())!=archive.digest(data):
                raise IOError("写入校验失败")
            os.replace(tmp,path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def readable(path,key):
    data=path.read_bytes()
    if archive.digest(data)!=path.stem[9:]:
        path.rename(path.with_suffix("."+uuid.uuid4().hex+".damaged"))
        return False
    try:
        unlock(data,key)
    except (InvalidTag,ValueError):
        return False  # Preserve versions from other keys.
    return True


def capture(r,day,key):
    current=False
    for path in versions(r):
        if path.name.startswith(day+"-") and readable(path,key):
            current=True
    if current:
        return
    nonce=os.urandom(12)
    raw=archive.export(r)
    data=MAGIC+nonce+cipher(key).encrypt(nonce,raw,MAGIC)
    if unlock(data,key)!=raw:
        raise ValueError("加密自检失败")
    path=directory(r)/f"{day}-{archive.digest(data)}.aih"
    atomic_write(path,data)
    if unlock(path.read_bytes(),key)!=raw:
        raise ValueError("备份落盘验证失败")
    dates=set()
    for old in versions(r):
        if readable(old,key):
            dates.add(old.name[:8])
            if len(dates)>30 and old!=path:
                old.unlink()


failures={}


def daily():
    zone=ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai"))
    local=datetime.fromtimestamp(store.now()/1000,zone)
    if local.hour<3:
        return
    key=os.environ["HOME_ARCHIVE_KEY"]
    if os.getenv("HOME_FAMILY_BACKUP")=="1":
        import household
        try:
            household.scheduled(local.date(),zone,key)
        except Exception:
            LOG.exception("家庭备份失败")
    cipher(key)
    with store.db() as q:
        residents=q("SELECT id FROM resident")
    for row in residents:
        try:
            capture(row["id"],local.strftime("%Y%m%d"),key)
            failures.pop(row["id"],None)
        except Exception as exc:
            failures[row["id"]]="容量超限" if isinstance(exc,OverflowError) else "备份失败，请检查服务日志"
            LOG.exception("自动备份失败 %s",row["id"])


async def loop(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(daily)
        except Exception:
            LOG.exception("自动备份检查失败")
        try:
            await asyncio.wait_for(stop.wait(),timeout=900)
        except TimeoutError:
            pass
