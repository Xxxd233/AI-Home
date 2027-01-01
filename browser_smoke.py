import os,tempfile,threading,time,uvicorn,json,httpx
from playwright.sync_api import sync_playwright
from test_core import ok,app
def reply(*a,**k):
 time.sleep(.45)
 return ok("新年快乐！")
httpx.post=reply
os.environ.pop("DATABASE_URL",None)
os.environ["HOME_ARCHIVE_KEY"]=""
with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
 os.environ.update(HOME_TOKEN='a'*40,HOME_DB=tmp+'/tmp.db',BACKUP_DIR=tmp,TEST_KEY="mock",PROVIDERS=json.dumps([dict(id="mock",base="https://example.invalid",model="mock",key_env="TEST_KEY")]))
 s=uvicorn.Server(uvicorn.Config(app,port=18909,log_level='warning'))
 threading.Thread(target=s.run,daemon=True).start()
 b=p.chromium.launch(channel='chrome')
 for w in (1366,375):
  t=b.new_page(viewport=dict(width=w,height=800))
  t.set_default_timeout(4000)
  t.on('pageerror',lambda e:print(e))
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
  t.click('text=记忆');t.fill('section input','苹果');t.click('text=查找');t.wait_for_selector('#results:not(:empty)')
  t.click('text=生活');t.on('dialog',lambda d:d.accept());t.click('[aria-label=生活模拟]');t.wait_for_selector('[aria-label=生活模拟][aria-pressed=true]')
  t.click('text=全屋开销');t.wait_for_selector('article')
  assert t.evaluate('document.documentElement.scrollWidth<=innerWidth')
  t.click('#exit');t.wait_for_selector('#login');print(w,'PASS')
 b.close();s.should_exit=True
