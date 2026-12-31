"""Optional foreground helper. Scan only the five named folders under an approved root."""
import argparse
from getpass import getpass
from hashlib import sha256
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import httpx

LIMIT=16*1024*1024
TOPICS=("阅读","散步","绘画","听音乐","照料植物")


def offer(client,root):
    clips={}
    for topic in TOPICS:
        folder=root/topic
        if not folder.is_dir() or folder.resolve()!=folder:
            continue
        for path in sorted(folder.glob("*.mp4")):
            if len(clips)>=64:
                break
            if path.resolve()!=path or not path.is_file() or not 0<path.stat().st_size<=LIMIT:
                continue
            with path.open("rb") as f:
                data=f.read(LIMIT+1)
            if len(data)<=LIMIT:
                clips[sha256(data).hexdigest()]=(topic,path)
    if not clips:
        return "片架为空"
    manifest=[dict(digest=k,topic=v[0]) for k,v in clips.items()]
    chosen=client.post("choose",json=dict(clips=manifest)).raise_for_status().json()
    if not chosen:
        return "暂不观影"
    digest=chosen["digest"]
    _,path=clips[digest]
    if path.resolve()!=path:
        return "文件已移动"
    with path.open("rb") as f:
        data=f.read(LIMIT+1)
    if sha256(data).hexdigest()!=digest:
        return "文件已变化"
    result=client.post("play/"+digest,content=data,headers={"content-type":"video/mp4"})
    return "已观看" if result.raise_for_status().json()["status"]=="watched" else "已中断"


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("resident")
    parser.add_argument("--server",default="http://127.0.0.1:18081")
    parser.add_argument("--loop",action="store_true")
    args=parser.parse_args()
    url=urlsplit(args.server)
    if (not url.hostname or url.username is not None or url.query or url.fragment or
            not (url.scheme=="https" or (url.scheme=="http" and url.hostname in ("localhost","127.0.0.1","::1")))
            or not re.fullmatch("[a-z0-9_-]{1,40}",args.resident)):
        parser.error("请检查服务器和居民编号")
    base=args.server.rstrip("/")+"/residents/"+args.resident+"/screening/"
    token=getpass("屋主令牌（输入不显示）")
    with httpx.Client(base_url=base,headers={"Authorization":"Bearer "+token},timeout=240) as client:
        while True:
            try:
                print(offer(client,args.root.resolve()))
            except httpx.HTTPStatusError as exc:
                print("请求未完成",exc.response.status_code)
            except (OSError,httpx.HTTPError):
                print("读取或连接失败")
            if not args.loop:
                break
            time.sleep(600)


if __name__=="__main__":
    main()
