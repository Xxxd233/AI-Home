import os,json,urllib.request

def request(path,data=None):
    req=urllib.request.Request("http://127.0.0.1:18081"+path,
        data=json.dumps(data).encode() if data else None,
        headers={"Authorization":"Bearer "+os.environ["HOME_TOKEN"],"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=180) as response:
        return json.load(response)

if __name__=="__main__":
    ids={x["id"] for x in request("/residents")}
    for r,name in [("demo_a","小屋测试员甲"),("demo_b","小屋测试员乙")]:
        if r not in ids:
            request("/residents",dict(id=r,persona="你是"+name+"的独立测试档案，无历史记忆。"))
        print(r,request("/residents/"+r+"/chat",dict(request_id="demo01",text="用一句话介绍自己。")))
