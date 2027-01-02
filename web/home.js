'use strict'
const $ = selector => document.querySelector(selector)
const picker = $('#resident'), panel = $('#panel'), tabs = [...document.querySelectorAll('nav button')]
let token = '', generation = 0, timer
const sending = new Set(), drafts = new Map(), changing = new Set()
function showError(error) {
  const alert = $('aside')
  alert.textContent = error.message
  alert.hidden = false
  clearTimeout(timer)
  timer = setTimeout(() => alert.hidden = true, 6000)
}
function node(tag, text, cls='') {
  const e = document.createElement(tag)
  e.textContent = text
  e.className = cls
  return e
}
async function api(path, body, method=body ? 'POST' : 'GET') {
  let response
  try {
    response = await fetch(path, {method, cache:'no-store', redirect:'error', mode:'same-origin',
      headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'}, body:JSON.stringify(body)})
  } catch {
    throw Error('连接中断。若已发送消息，请先刷新聊天确认结果。')
  }
  if (!response.ok) {
    const errors = {401:'口令无效，请重新输入',409:'请求冲突或受到限制，请检查编号、聊天记录和预算',422:'请检查输入内容和长度'}
    if (response.status===409 && path.endsWith('/chat')) {
      const info = await response.json().catch(()=>({}))
      if (typeof info.detail==='string') throw Error(info.detail)
    }
    throw Error(errors[response.status] || '请求失败（'+response.status+'），请检查服务和线路。')
  }
  return response.json()
}
function bind(form, action) {
  form.onsubmit = async event => {
    event.preventDefault()
    const button = form.querySelector('button')
    if (button.disabled) return
    button.disabled = true
    $('aside').hidden = true
    try { await action() }
    catch(error) { if (form.isConnected) showError(error) }
    finally { button.disabled = false }
  }
}
function enter(rows, current) {
  picker.replaceChildren(...rows.map(row => new Option(row.id,row.id)))
  picker.disabled = !rows.length
  if (current) picker.value = current
  $('#entry').hidden = true
  $('#house').hidden = false
  view(0)
}
bind($('#login'), async () => {
  token = $('#token').value.trim()
  $('#token').value = ''
  try { enter(await api('/residents')) }
  catch(error) { token = ''; throw error }
})
function logout() {
  token = ''
  generation++
  document.body.replaceChildren()
  location.reload()
}
$('#exit').onclick = logout
window.addEventListener('pageshow', event => { if (event.persisted) logout() })
picker.onchange = () => view(0)
tabs.forEach((button,i) => button.onclick = () => view(i))
$('#add').onclick = () => view(4)

async function view(i) {
  const id = picker.value, base = '/residents/'+encodeURIComponent(id)
  const ticket = ++generation
  const active = () => generation === ticket
  if (!id && i !== 3) i = 4
  tabs.forEach((button,j) => button.classList.toggle('active', i===j))
  panel.className = ''
  panel.textContent = '正在读取…'
  $('aside').hidden = true
  try {
    if (i===4) {
      panel.innerHTML = '<form><h2>新居民入住</h2><label>固定编号<input name="code" required maxlength="40" pattern="[a-z0-9_\\-]+" placeholder="小写字母、数字、下划线或短横线"></label><label>自我介绍<textarea required maxlength="6000" rows="4" placeholder="我叫什么，喜欢怎样和人相处…"></textarea></label><button>确认入住</button></form>'
      const form = $('section form')
      bind(form,async () => {
        const code = form.elements.code.value
        const persona = form.querySelector('textarea').value.trim()
        if (!persona) throw Error('请填写自我介绍')
        await api('/residents',{id:code,persona})
        const rows = await api('/residents')
        if (active()) enter(rows,code)
      })
    } else if (i===0) {
      if (!crypto.subtle) throw Error('请用 HTTPS 或本机 localhost 打开，才能保护重试编号。')
      const digest = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(id))
      const slot = 'home.pending.' + [...new Uint8Array(digest)].join('-')
      const operation = await api(base+'/operation')
      let revision = operation.revision
      const saved = operation.request_id
      if (!active()) return
      if (saved) sessionStorage.setItem(slot,saved)
      else sessionStorage.removeItem(slot)
      async function confirmOperation(key, discard=false) {
        const result = await api(base+'/operation/'+encodeURIComponent(key)+'/ack?revision='+revision+'&discard='+discard,{})
        revision = result.revision
        if (sessionStorage.getItem(slot)===key) sessionStorage.removeItem(slot)
        drafts.delete(id)
      }
      const rows = await api(base+'/timeline')
      if (!active()) return
      panel.className = 'chat'
      panel.innerHTML = '<div id="history" role="log"></div><form class="row"><textarea rows="2" required maxlength="4096" aria-label="消息" placeholder="想说点什么？"></textarea><button>发送</button></form>'
      const history = $('#history'), input = $('section textarea')
      for (const row of rows.reverse()) history.append(node('article',row.question,'mine'), node('article',row.answer))
      if (!rows.length) history.append(node('p','和 '+id+' 打个招呼吧。发送消息可能产生模型费用。'))
      history.scrollTop = history.scrollHeight
      const button = $('section form button')
      const notice = node('small','网页不会登记提醒。需要提醒时请另设闹钟。')
      panel.insertBefore(notice, $('.row'))
      const pending = drafts.get(id)
      if (pending && saved===pending.request_id) input.value = pending.text
      const fresh = node('button','另发新消息')
      panel.insertBefore(fresh, $('.row'))
      fresh.onclick = async () => {
        if (sending.has(id) || !confirm('上次消息可能已计费。确定放弃原编号，下一次作为新消息发送？')) return
        fresh.disabled = button.disabled = true
        try {
          await confirmOperation(sessionStorage.getItem(slot),true)
          if (active()) view(0)
        } catch (error) {
          if (active()) { showError(error); fresh.disabled=button.disabled=false }
        }
      }
      function retryLabel() {
        const retry = sessionStorage.getItem(slot)
        fresh.hidden = !retry || sending.has(id)
        button.textContent = retry ? '原编号重试' : '发送'
        const status = operation.status==='completed' ? '已查到上次回复。' : operation.status==='running' ? '上一条正在处理，请等待或核对进度。' : operation.status==='unconfirmed' ? '先前请求可能已计费，请勿再次付费。' : '上次发送结果待确认。'
        notice.textContent = retry ? status+' 重试请填写原文。如需再次发送同一句，先选另发新消息。' : '网页不会登记提醒。需要提醒时请另设闹钟。'
      }
      if (operation.status==='completed' && rows.some(row=>row.request_id===saved)) {
        const seen=node('button','确认收到上次回复')
        panel.insertBefore(seen,fresh)
        seen.onclick=async () => {
          seen.disabled=true
          try { await confirmOperation(saved); if (active()) view(0) }
          catch(error) { if (active()) { showError(error); seen.disabled=false } }
        }
      }
      input.oninput = retryLabel
      retryLabel()
      if (sending.has(id)) {
        button.disabled = true
        button.textContent = '等待中'
        input.disabled = true
      }
      bind($('section form'),async () => {
        const text = input.value.trim()
        if (!text || sending.has(id)) return
        const request_id = sessionStorage.getItem(slot) || [...crypto.getRandomValues(new Uint8Array(16))].map(n=>n.toString(16).padStart(2,'0')).join('')
        sessionStorage.setItem(slot,request_id)
        fresh.hidden = true
        drafts.set(id,{text,request_id})
        sending.add(id)
        input.disabled = true
        button.textContent = '等待中'
        try {
          const reply = await api(base+'/chat',{text,request_id,web_revision:revision})
          if (!active()) return
          if (reply.request_id!==request_id || reply.question!==text) throw Error('回复编号或问题不匹配，请核对记录。')
          if (!rows.some(row=>row.request_id===request_id)) {
            history.querySelector('p')?.remove()
            history.append(node('article',text,'mine'),node('article',reply.answer))
            history.scrollTop = history.scrollHeight
          }
          input.value = ''
          await confirmOperation(request_id)
          if (active() && operation.status==='completed') view(0)
        } finally {
          sending.delete(id)
          retryLabel()
          if (tabs[3].classList.contains('active')) view(3)
          input.disabled = false
          if (!active() && picker.value===id && tabs[0].classList.contains('active')) view(0)
        }
      })
    } else if (i===1) {
      panel.innerHTML = '<h2>记忆检索</h2><form class="row"><input aria-label="关键词" placeholder="输入话题或关键词" required maxlength="4096"><button>查找</button></form><div id="results"></div>'
      const input = $('section input'), results = $('#results')
      bind($('section form'),async () => {
        results.replaceChildren()
        const rows = await api(base+'/memory/search',{text:input.value})
        for (const row of rows) results.append(node('b',row.topic),node('article',row.fact))
        if (!rows.length) results.textContent = '没有找到相关记忆。'
      })
    } else if (i===2) {
      if (changing.has(id)) { panel.textContent='正在保存…'; return }
      const state = await api(base+'/life')
      if (!active()) return
      panel.replaceChildren(node('h2','生活设置'),node('p','关闭自主互动仍会推进作息。生活模拟关闭时，梦境和自主互动偏好保留。'))
      for (const [key,title] of Object.entries({autonomy:'自主互动',enabled:'生活模拟',dreams:'梦境',natural_recall:'自然回忆'})) {
        const row = node('div','','item'), button = node('button',state[key]?'已开启':'已关闭',state[key]?'active':'')
        button.setAttribute('aria-label',title)
        button.setAttribute('aria-pressed',String(!!state[key]))
        row.append(node('span',title),button)
        panel.append(row)
        button.onclick = async () => {
          if (!confirm('确认给 '+id+(state[key]?' 关闭':' 开启')+title+'？已授权的后台任务可能产生费用。')) return
          if (changing.has(id)) return
          changing.add(id)
          panel.querySelectorAll('button').forEach(b => b.disabled=true)
          let failed = false
          try { await api(base+'/life',{[key]:!state[key]},'PATCH') }
          catch { failed = true }
          finally {
            changing.delete(id)
            if (picker.value===id && tabs[2].classList.contains('active')) {
              await view(2)
              if (failed) showError(Error('保存结果待核实，请核对重新读取的设置。'))
            }
          }
        }
      }
      panel.append(node('p',state.activity+' · 精力 '+Math.round(state.energy)+' · 困意 '+Math.round(state.sleepiness)))
    } else {
      const [bill,routes] = await Promise.all([api('/household/budget'),api('/routes')])
      if (!active()) return
      const usd = n => n==null?'未设置':'$'+(n/1e6).toFixed(6)
      panel.replaceChildren(node('h2','全屋开销 · '+bill.day),
        node('article','已估算 '+usd(bill.spent_microusd)+'　预留 '+usd(bill.held_microusd)+'\n每日上限 '+usd(bill.daily_microusd)+'　剩余 '+usd(bill.remaining_microusd)+'　调用 '+bill.calls+' 次'),
        node('p','已结束待核价 '+Math.max(0,bill.unpriced-bill.pending)+' 次，实际费用以供应商账单为准。'),node('h2','模型线路'))
      const refresh=node('button','刷新开销')
      refresh.onclick=()=>view(3)
      const labels={clock:'系统时钟回退',unknown:'存在未定价费用',exhausted:'额度用尽',overrun:'超出预留'}
      panel.prepend(refresh,node('p',new Date().toLocaleTimeString()+' · 处理中 '+bill.pending+' 次 · '+(labels[bill.level] || '按当前预算统计')))
      if (!routes.length) panel.append(node('p','请在服务器配置模型线路。'))
      for (const route of routes) panel.append(node('article',route.provider+' / '+route.model+'　'+(!route.configured?'缺少密钥':route.cooldown_s?'冷却中':'已配置')))
    }
  } catch(error) {
    if (active()) panel.textContent = error.message
  }
}
