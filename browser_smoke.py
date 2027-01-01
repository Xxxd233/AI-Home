import os,tempfile,threading,time,uvicorn,json,httpx
from playwright.sync_api import sync_playwright
from test_core import ok,app
calls=[]
errors=[]
def reply(*a,**k):
 calls.append(1)
 time.sleep(.45)
 return ok("新年快乐！")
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
  t.wait_for_selector('#history');t.select_option('select','fish');t.wait_for_selector('#history');t.fill('.row textarea','你好');t.click('.row button')
  if w>500:
   t.select_option('select','dragon');t.wait_for_selector("#history");t.wait_for_timeout(900);assert '新年快乐' not in t.inner_text('body')
   t.select_option('select','fish')
  t.wait_for_selector("article:not(.mine)");t.wait_for_selector(".row button:enabled")
  base='http://127.0.0.1:18909/residents/fish'
  auth={'Authorization':'Bearer '+'a'*40}
  def timeline():
   return t.request.get(base+'/timeline',headers=auth).json()
  previous=timeline()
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
  t.unroute('**/fish/chat',drop)
  rows=timeline()
  assert len(rows)==len(previous)+1 and rows[0]['question']==message
  assert attempts==[rows[0]['request_id']]*2 and len(calls)==count+1
  note=dict(topic="饮料",fact="柠檬茶"+str(w),source=attempts[0])
  assert t.request.post(base+'/memory',headers=auth,data=note).ok
  t.click('text=记忆');t.fill('section input','饮料');t.click('text=查找')
  t.wait_for_selector('#results article:text("'+note['fact']+'")')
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
  assert '调用 '+str(len(calls))+' 次' in t.inner_text('section')
  assert not errors,errors
  assert t.evaluate('document.documentElement.scrollWidth<=innerWidth')
  t.click('#exit');t.wait_for_selector('#login');print(w,'PASS')
 b.close();s.should_exit=True
