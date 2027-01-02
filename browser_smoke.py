import os,tempfile,threading,time,uvicorn,json,httpx
from playwright.sync_api import sync_playwright
from test_core import ok,app
calls=[]
errors=[]
started=threading.Event()
release=threading.Event()
release.set()
def reply(*a,**k):
 calls.append(1)
 started.set()
 assert release.wait(15)
 time.sleep(.45)
 return ok("新年快乐！"+str(len(calls)))
httpx.post=reply
os.environ.pop("DATABASE_URL",None)
os.environ["HOME_ARCHIVE_KEY"]=""
with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
 os.environ.update(HOME_TOKEN='a'*40,HOME_DB=tmp+'/tmp.db',BACKUP_DIR=tmp,TEST_KEY="mock",PROVIDERS=json.dumps([dict(id="mock",base="https://example.invalid",model="mock",key_env="TEST_KEY",usd_in=1,usd_out=2)]))
 s=uvicorn.Server(uvicorn.Config(app,port=18909,log_level='warning'))
 threading.Thread(target=s.run,daemon=True).start()
 b=p.chromium.launch(channel='chrome')
 for w in (1366,375):
  t=b.new_page(viewport=dict(width=w,height=800))
  t.set_default_timeout(4000)
  t.on('pageerror',lambda e:errors.append(str(e)))
  t.on('response',lambda r:print(r.status,r.url) if r.status>=400 else None)
  t.goto('http://127.0.0.1:18909/home/')
  t.fill('#token','a'*40);t.click('#login button')
  if w>500:
   for id in ('fish','dragon'):
    t.click('#add');t.fill('[name=code]',id);t.fill('textarea','我爱吃鱼');t.click('section button');t.wait_for_selector('#history')
  t.wait_for_selector('#history');t.select_option('select','fish');t.wait_for_selector('#history');first='你好'+str(w)
  t.fill('.row textarea',first)
  with t.expect_request('**/fish/chat') as sent:
   t.click('.row button')
  first_id=sent.value.post_data_json['request_id']
  if w>500:
   t.select_option('select','dragon');t.wait_for_selector("#history");t.wait_for_timeout(900);assert '新年快乐' not in t.inner_text('body')
   t.select_option('select','fish')
  t.wait_for_selector("article:not(.mine)");t.wait_for_selector(".row button:enabled")
  base='http://127.0.0.1:18909/residents/fish'
  auth={'Authorization':'Bearer '+'a'*40}
  def timeline():
   return t.request.get(base+'/timeline',headers=auth).json()
  previous=timeline()
  assert previous[0]['request_id']==first_id and previous[0]['question']==first
  assert first in t.inner_text('#history')
  assert t.locator('#history article').last.inner_text()==previous[0]['answer']=='新年快乐！'+str(len(calls))
  if w>500:
   t.click('text=确认收到上次回复')
   t.wait_for_selector('.row button:text("发送")')
  attempts=[]
  def drop(route):
   attempts.append(route.request.post_data_json['request_id'])
   response=route.fetch()
   assert response.ok
   if len(attempts)==1:
    route.abort()
   else:
    route.fulfill(response=response)
  t.route('**/fish/chat',drop)
  count=len(calls)
  message='断线测试'+str(w)
  t.fill('.row textarea',message)
  t.click('.row button')
  t.wait_for_selector('button:text("原编号重试")')
  t.click('.row button')
  t.wait_for_selector('article:text("'+message+'")')
  t.wait_for_selector('.row button:enabled')
  t.unroute('**/fish/chat',drop)
  rows=timeline()
  assert len(rows)==len(previous)+1 and rows[0]['question']==message
  assert t.locator('#history article').last.inner_text()==rows[0]['answer']=='新年快乐！'+str(len(calls))
  assert attempts==[rows[0]['request_id']]*2 and len(calls)==count+1
  note=dict(topic="饮料",fact="柠檬茶"+str(w),source=attempts[0])
  assert t.request.post(base+'/memory',headers=auth,data=note).ok
  t.click('text=记忆');t.fill('section input','饮料');t.click('text=查找')
  t.wait_for_selector('#results article:text("'+note['fact']+'")')
  t.click('nav button:text("聊天")')
  t.wait_for_selector('#history')
  for mode in ('处理中刷新','关闭换设备'):
   message=mode+str(w)
   n=len(calls)
   started.clear()
   release.clear()
   t.fill('.row textarea',message)
   with t.expect_request('**/fish/chat') as in_flight:
    t.click('.row button')
   rid=in_flight.value.post_data_json['request_id']
   assert started.wait(3)
   try:
    t.reload()
    saved=t.evaluate("JSON.stringify(sessionStorage)")
    assert rid in saved and message not in saved and auth['Authorization'][7:] not in saved
    if mode=='关闭换设备':
     t.close()
     t=b.new_page(viewport=dict(width=w,height=800))
     t.set_default_timeout(5000)
     t.on('pageerror',lambda e:errors.append(str(e)))
     t.goto('http://127.0.0.1:18909/home/')
     assert rid not in t.evaluate("JSON.stringify(sessionStorage)")
    t.fill('#token','a'*40);t.click('#login button')
    t.wait_for_selector('#history');t.select_option('select','fish')
    t.wait_for_selector('button:text("原编号重试")')
    assert not t.input_value('.row textarea')
    t.fill('.row textarea',message)
    with t.expect_request('**/fish/chat') as retried:
     t.click('.row button')
    assert retried.value.post_data_json['request_id']==rid
   finally:
    release.set()
   t.wait_for_selector('article:text("'+message+'")')
   t.wait_for_selector('.row button:enabled')
   assert len(calls)==n+1 and timeline()[0]['request_id']==rid
   assert len([r for r in timeline() if r['request_id']==rid])==1
   t.fill('.row textarea',message)
   with t.expect_response('**/fish/chat') as again:
    t.click('.row button')
   assert again.value.ok and timeline()[0]['request_id']!=rid and len(calls)==n+2
   t.wait_for_selector('.row button:enabled')
  t.click('text=生活');t.on('dialog',lambda d:d.accept())
  def enabled():
   return t.request.get(base+'/life',headers=auth).json()['enabled']
  initial=enabled()
  control=t.locator('[aria-label=生活模拟]')
  assert control.get_attribute('aria-pressed')==str(initial).lower()
  with t.expect_response(lambda r:r.url==base+'/life' and r.request.method=='PATCH') as change:
   control.click()
  assert change.value.ok
  t.wait_for_selector('[aria-label=生活模拟][aria-pressed='+str(not initial).lower()+']')
  assert enabled() is not initial
  t.click('text=全屋开销');t.wait_for_selector('article')
  bill=t.request.get('http://127.0.0.1:18909/household/budget',headers=auth).json()
  screen=t.inner_text('section')
  assert bill['calls']==len(calls) and '调用 '+str(len(calls))+' 次' in screen
  for label,key in [('已估算','spent'),('预留','held'),('剩余','remaining'),('每日上限','daily')]:
   amount=bill[key+'_microusd']
   assert label+' '+('未设置' if amount is None else f'${amount/1e6:.6f}') in screen, screen
  assert f"处理中 {bill['pending']} 次" in screen
  assert f"已结束待核价 {bill['unpriced']-bill['pending']} 次" in screen
  assert not errors,errors
  assert t.evaluate('document.documentElement.scrollWidth<=innerWidth')
  t.click('#exit');t.wait_for_selector('#login');print(w,'PASS')
 b.close();s.should_exit=True
