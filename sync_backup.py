"""Desktop pull client. No permanent owner credentials or decryption key required on disk."""
import argparse
from getpass import getpass
import io
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit

import httpx
import household
import archive
import snapshots


def sync(client,r,folder):
    if not re.fullmatch("[a-z0-9_-]{1,40}",r):
        raise ValueError("居民编号异常")
    url=f"/residents/{r}/snapshots"
    names=client.get(url).raise_for_status().json()
    count=0
    failure=None
    for name in names:
        if not re.fullmatch(r"[0-9]{8}-[a-f0-9]{64}\.aih",name):
            raise ValueError("版本名异常")
        expected=name[9:-4]
        path=Path(folder)/("resident-"+r)/name
        if path.exists() and archive.digest(path.read_bytes())==expected:
            continue
        try:
            data=client.get(url+"/"+name).raise_for_status().content
            if archive.digest(data)!=expected:
                raise ValueError("下载校验失败")
        except (httpx.HTTPError,ValueError) as exc:
            if isinstance(exc,httpx.HTTPStatusError) and exc.response.status_code in (401,403):
                raise
            print("版本下载失败，继续同步其余版本",name,type(exc).__name__,flush=True)
            failure=exc
            continue
        if path.exists():
            path.rename(path.with_suffix("."+secrets.token_hex(6)+".damaged"))
        snapshots.atomic_write(path,data)
        count+=1
    if failure is not None:
        raise failure
    return count


def validate(url):
    u=urlsplit(url)
    if (not u.hostname or u.username is not None or u.query or u.fragment
            or u.path not in ("","/") or
            not (u.scheme=="https" or (u.scheme=="http" and u.hostname in ("127.0.0.1","localhost","::1")))):
        raise ValueError("请使用小屋 HTTPS 地址或本机回环地址")


def main():
    parser=argparse.ArgumentParser(description="AI 小屋版本同步与离线恢复")
    commands=parser.add_subparsers(dest="command",required=True)
    commands.add_parser("key")
    pull=commands.add_parser("sync")
    pull.add_argument("url")
    pull.add_argument("resident")
    pull.add_argument("folder",type=Path)
    pull.add_argument("--watch",action="store_true")
    family=commands.add_parser("family-sync")
    family.add_argument("url")
    family.add_argument("folder",type=Path)
    family.add_argument("--watch",action="store_true")
    for name in ("family-check","family-restore"):
        job=commands.add_parser(name)
        job.add_argument("source",type=Path)
        if name=="family-restore":
            job.add_argument("target",type=Path)
    for name in ("restore","unpack"):
        job=commands.add_parser(name)
        job.add_argument("source",type=Path)
        job.add_argument("target",type=Path)
    args=parser.parse_args()
    if args.command=="key":
        print(secrets.token_hex(32))
        return
    if args.command in ("family-check","family-restore"):
        report=household.recover(args.source,getpass("备份密钥：").strip(),getattr(args,"target",None))
        print("已恢复" if args.command=="family-restore" else "恢复演练通过",report)
        return
    if args.command not in ("sync","family-sync"):
        raw=snapshots.unlock(args.source.read_bytes(),getpass("备份密钥：").strip())
        if args.command=="restore":
            print("已恢复",archive.restore(io.BytesIO(raw),args.target))
        else:
            with args.target.open("xb") as f:
                f.write(raw)
            print("已生成明文 ZIP，请妥善保管")
        return
    validate(args.url)
    token=getpass("主人令牌：").strip()
    if args.command=="family-sync":
        key=getpass("备份密钥（仅本机校验）：").strip()
        snapshots.cipher(key)
    with httpx.Client(base_url=args.url,headers={"Authorization":"Bearer "+token},
                      follow_redirects=False,trust_env=False,timeout=90) as client:
        while True:
            try:
                if args.command=="family-sync":
                    print("新增或修复数据块",household.pull(client,args.folder,key),flush=True)
                else:
                    print("本次新增或修复",sync(client,args.resident,args.folder),"份",flush=True)
            except (httpx.HTTPError,OSError,ValueError) as exc:
                if not args.watch or (isinstance(exc,httpx.HTTPStatusError) and exc.response.status_code in (401,403)):
                    raise
                print("同步失败，15 分钟后重试",type(exc).__name__,flush=True)
            if not args.watch:
                return
            time.sleep(900)


if __name__=="__main__":
    main()
