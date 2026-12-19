// CR002 built React + actual browser; strict synthetic API.
import assert from 'node:assert/strict'
import {writeFileSync} from 'node:fs'
import {dirname,resolve} from 'node:path'
import {fileURLToPath} from 'node:url'
import {fixture,tid,uuid,delay,result as fixtureResult} from './wp05-fixtures.mjs'
const root=resolve(dirname(fileURLToPath(import.meta.url)),'..'),f=await fixture(root),{state,calls,run,wait,click,input}=f,passed=[]
const owned="document.querySelector('[aria-labelledby=tasks-title]')",mark=s=>passed.push(s)
async function screenshot(name) {
 if (!process.env.UI_TEST_EVIDENCE) return
 const {data}=await f.command('Page.captureScreenshot',{format:'png'})
 writeFileSync(resolve(process.env.UI_TEST_EVIDENCE,name+'.png'),Buffer.from(data,'base64'))
}
try{
 await f.navigate()
 assert.equal(await run('Boolean(document.querySelector(".feedback-footer"))'),false)
 assert.equal(await run('Boolean(document.querySelector("[aria-label=设置]"))'),false)
 assert.equal(await run('document.documentElement.lang'),'zh-CN')
 assert(await run('document.querySelector("#import-title")?.textContent.includes("导入视频")'))
 assert.equal(await run('document.querySelector("#note-language").value'),'zh')
 assert.equal(await run('document.querySelector(".guest-lang-button")?.textContent.trim()'),'EN')
 await run('document.querySelector(".guest-lang-button").click()')
 await wait("document.documentElement.lang==='en'")
 assert.equal(await run('localStorage.getItem("vsa_language_preference")'),'en')
 assert.equal(await run('document.querySelector("#import-title")?.textContent.trim()'),'Import Video')
 assert.equal(await run('document.querySelector("#note-language").value'),'en')
 assert.equal(await run('document.querySelector(".guest-lang-button")?.textContent.trim()'),'中')
 await run('document.querySelector(".guest-lang-button").click()')
 await wait("document.documentElement.lang==='zh-CN'")
 assert.equal(await run('localStorage.getItem("vsa_language_preference")'),'zh')
 assert.equal(await run('document.querySelector("#note-language").value'),'zh')
 mark('guest lands on import page without settings button, hidden footer, and guest language toggle syncs UI and note language')

 // Guest can fill import form; submitting or clicking My Tasks opens AuthModal without losing form state
 await input('#extra-prompt','保留公式推导')
 await click('导入并校验')
 await wait("Boolean(document.querySelector('.auth-modal'))")
 await run("document.querySelector('.auth-modal .modal-close').click()")
 await wait("!document.querySelector('.auth-modal')")
 assert.equal(await run('document.querySelector("#extra-prompt").value'),'保留公式推导')

 // Register with custom username (and verify no email-prefix hint text is displayed)
 await click('我的任务',"document.querySelector('.side-nav')")
 await wait("Boolean(document.querySelector('.auth-modal'))")
 await click('注册账户',"document.querySelector('.auth-modal .mode-switch')")
 await wait("Boolean(document.querySelector('#auth-username'))")
 assert.equal(await run("document.querySelector('.auth-modal').textContent.includes('留空则默认使用邮箱')"),false)
 assert.equal(await run("document.querySelector('#auth-username').getAttribute('placeholder')"),null)
 await input('#auth-email','custom@example.invalid')
 await input('#auth-username','林小华')
 await input('#auth-password','synthetic-only-password')
 await click('创建个人账户',"document.querySelector('.auth-modal form')")
 await wait("Boolean(document.querySelector('.account-trigger')) && Boolean(document.querySelector('[aria-labelledby=tasks-title]'))")
 assert.equal(await run('document.querySelector(".account-details strong").textContent'),'林小华')
 assert.equal(await run('document.querySelector("#extra-prompt").value'),'保留公式推导')
 mark('guest form state preserved; custom username registration auto-logs in and routes to pending Tasks tab')

 // Account popover shows signed-out account; adding another account without username defaults to email prefix
 await f.logout()
 await click('登录 / 注册')
 await wait("Boolean(document.querySelector('.account-popover'))")
 assert(await run("document.querySelector('.account-popover').textContent.includes('林小华')"))
 assert(await run("document.querySelector('.account-popover').textContent.includes('已退出')"))
 await click('添加其他账户',"document.querySelector('.account-popover')")
 await wait("Boolean(document.querySelector('.auth-modal'))")
 await click('注册账户',"document.querySelector('.auth-modal .mode-switch')")
 await wait("Boolean(document.querySelector('#auth-username'))")
 await input('#auth-email','defaultprefix@example.invalid')
 await input('#auth-password','synthetic-only-password')
 await click('创建个人账户',"document.querySelector('.auth-modal form')")
 await wait("Boolean(document.querySelector('.account-trigger'))")
 assert.equal(await run('document.querySelector(".account-details strong").textContent'),'defaultprefix')
 mark('blank username registration defaults to email prefix')

 // Settings Master-Detail modal: Account (4 ops) + Experience (Appearance + Language)
 await run("document.querySelector('[aria-label=设置]').click()")
 await wait("Boolean(document.querySelector('.settings-modal'))")
 assert.deepEqual(await run("Array.from(document.querySelectorAll('.settings-nav-item')).map(b=>b.textContent.trim())"),['账户','外观','语言'])
 assert.equal(await run("document.querySelector('.settings-nav-group-label')?.textContent.trim()"),'体验')
 assert.equal(await run("document.querySelector('.settings-modal').textContent.includes('退出登录')"),false)

 // 1) Edit username
 await run("document.querySelector('[aria-label=编辑用户名]').click()")
 await wait("Boolean(document.querySelector('#settings-username'))")
 await input('#settings-username','新昵称')
 await click('保存',"document.querySelector('.settings-inline-form')")
 await wait("document.querySelector('.account-details strong').textContent==='新昵称'")

 // 2) Reveal & edit email
 assert(await run("document.querySelector('.settings-modal').textContent.includes('de****@example.invalid')"))
 await click('显示',"document.querySelector('.settings-modal')")
 assert(await run("document.querySelector('.settings-modal').textContent.includes('defaultprefix@example.invalid')"))
 await run("document.querySelector('[aria-label=编辑邮箱]').click()")
 await wait("Boolean(document.querySelector('#settings-email'))")
 await input('#settings-email','changed@example.invalid')
 await input('#settings-email-password','synthetic-only-password')
 await click('保存',"document.querySelector('.settings-inline-form')")
 await wait("document.querySelector('.settings-modal').textContent.includes('changed@example.invalid')")
 await click('隐藏',"document.querySelector('.settings-modal')")
 await wait("document.querySelector('.settings-modal').textContent.includes('ch****@example.invalid')")

 // 3) Change password
 await click('修改密码',"document.querySelector('.settings-modal')")
 await wait("Boolean(document.querySelector('#settings-current-password'))")
 await input('#settings-current-password','synthetic-only-password')
 await input('#settings-new-password','Updated-Password-99!')
 await input('#settings-confirm-password','Updated-Password-99!')
 await click('保存新密码',"document.querySelector('.settings-inline-form')")
 await wait("document.querySelector('.settings-modal .notice')?.textContent.includes('密码已修改')")

 // 4) Appearance theme switcher (gray / black / light / system)
 await click('外观',"document.querySelector('.settings-nav')")
 await wait("Boolean(document.querySelector('.theme-swatches'))")
 await run("document.querySelector('[aria-label=灰色]').click()")
 await wait("document.documentElement.dataset.theme==='gray'")
 assert.equal(await run("localStorage.getItem('vsa_theme_preference')"),'gray')
 await run("document.querySelector('[aria-label=\"深色（黑）\"]').click()")
 await wait("document.documentElement.dataset.theme==='black'")
 assert.equal(await run("localStorage.getItem('vsa_theme_preference')"),'black')
 await run("document.querySelector('[aria-label=\"浅色（白）\"]').click()")
 await wait("document.documentElement.dataset.theme==='light'")
 assert.equal(await run("localStorage.getItem('vsa_theme_preference')"),'light')
 await run("document.querySelector('[aria-label=跟随系统]').click()")
 await wait("localStorage.getItem('vsa_theme_preference')==='system'")

 // 4B) Experience -> Language switcher (简体中文 / English, no flag icons)
 await click('语言',"document.querySelector('.settings-nav')")
 await wait("Boolean(document.querySelector('#settings-language'))")
 assert.deepEqual(await run("Array.from(document.querySelector('#settings-language').options, o => ({v: o.value, t: o.textContent.trim()}))"),[
  {v:'zh',t:'简体中文'},
  {v:'en',t:'English'},
 ])
 assert.equal(await run("Boolean(document.querySelector('#settings-language-time-format'))"),false)
 await input('#settings-language','en')
 await wait("document.documentElement.lang==='en'")
 assert.equal(await run("localStorage.getItem('vsa_language_preference')"),'en')
 assert.equal(await run("document.querySelector('#settings-modal-title').textContent.trim()"),'Language')
 assert.equal(await run("document.querySelector('.settings-nav-group-label')?.textContent.trim()"),'Experience')
 assert.equal(await run("document.querySelector('#note-language').value"),'en')
 assert(calls.some(c=>c.path==='/api/account/preferences'&&c.body.language_preference==='en'))
 await input('#settings-language','zh')
 await wait("document.documentElement.lang==='zh-CN'")
 assert.equal(await run("localStorage.getItem('vsa_language_preference')"),'zh')
 assert.equal(await run("document.querySelector('#note-language').value"),'zh')

 // 5) Delete account permanently with password confirmation
 await click('账户',"document.querySelector('.settings-nav')")
 await click('删除账户',"document.querySelector('.settings-modal')")
 await wait("Boolean(document.querySelector('#settings-delete-password'))")
 await input('#settings-delete-password','Updated-Password-99!')
 await click('确认永久删除',"document.querySelector('.danger-confirm-box')")
 await wait("Boolean(document.querySelector('.account-guest-button')) && !document.querySelector('.settings-modal')")
 assert(await run("document.querySelector('.notice')?.textContent.includes('账户已永久删除')"))
 mark('settings Master-Detail account CRUD, theme switching, and hard delete work end-to-end')

 // Multi-account switcher: sign in known signed-out account, max 3 limit, collapse/expand, switch, quick logout, remove
 await click('登录 / 注册')
 await wait("Boolean(document.querySelector('.account-popover'))")
 await click('登录',"document.querySelector('.account-signedout-card')")
 await wait("Boolean(document.querySelector('.auth-modal'))")
 assert.equal(await run("document.querySelector('#auth-email').value"),'custom@example.invalid')
 await input('#auth-password','synthetic-only-password')
 await click('登录',"document.querySelector('.auth-modal form')")
 await wait("document.querySelector('.account-details strong')?.textContent==='林小华'")

 // Add 2nd account (with black theme and English language) and 3rd account
 await run("document.querySelector('.account-trigger').click()")
 await wait("Boolean(document.querySelector('.account-popover'))")
 await click('添加其他账户',"document.querySelector('.account-popover')")
 await wait("Boolean(document.querySelector('.auth-modal'))")
 await click('注册账户',"document.querySelector('.auth-modal .mode-switch')")
 await wait("Boolean(document.querySelector('#auth-username'))")
 await input('#auth-email','m2@example.invalid')
 await input('#auth-username','账号二')
 await input('#auth-password','synthetic-only-password')
 await click('创建个人账户',"document.querySelector('.auth-modal form')")
 await wait("document.querySelector('.account-details strong')?.textContent==='账号二'")
 await run("document.querySelector('[aria-label=设置]').click()")
 await wait("Boolean(document.querySelector('.settings-modal'))")
 await click('外观',"document.querySelector('.settings-nav')")
 await run("document.querySelector('[aria-label=\"深色（黑）\"]').click()")
 await wait("document.documentElement.dataset.theme==='black'")
 await click('语言',"document.querySelector('.settings-nav')")
 await wait("Boolean(document.querySelector('#settings-language'))")
 await input('#settings-language','en')
 await wait("document.documentElement.lang==='en'")
 await run("document.querySelector('.settings-modal .modal-close').click()")
 await wait("!document.querySelector('.settings-modal')")

 // Switch back to 林小华 (zh) before adding 3rd account, then verify guest-en registration inheritance separately
 await run("document.querySelector('.account-trigger').click()")
 await wait("Boolean(document.querySelector('.account-popover'))")
 await run("Array.from(document.querySelectorAll('.account-switch-btn')).find(b=>b.textContent.includes('林小华')).click()")
 await wait("document.querySelector('.account-details strong')?.textContent==='林小华'")
 await wait("document.documentElement.lang==='zh-CN'")

 await run("document.querySelector('.account-trigger').click()")
 await wait("Boolean(document.querySelector('.account-popover'))")
 await click('添加其他账户',"document.querySelector('.account-popover')")
 await wait("Boolean(document.querySelector('.auth-modal'))")
 await click('注册账户',"document.querySelector('.auth-modal .mode-switch')")
 await wait("Boolean(document.querySelector('#auth-username'))")
 await input('#auth-email','m3@example.invalid')
 await input('#auth-username','账号三')
 await input('#auth-password','synthetic-only-password')
 await click('创建个人账户',"document.querySelector('.auth-modal form')")
 await wait("document.querySelector('.account-details strong')?.textContent==='账号三'")

 // List defaults to expanded, collapses/re-expands, and blocks 4th account with inline notice
 await click('我的任务',"document.querySelector('.side-nav')")
 await wait("Boolean(document.querySelector('[aria-labelledby=tasks-title]'))")
 await run("document.querySelector('.account-trigger').click()")
 await wait("Boolean(document.querySelector('.account-popover-list'))")
 assert.equal(await run("document.querySelector('.account-collapse-btn').getAttribute('aria-expanded')"),'true')
 await run("document.querySelector('.account-collapse-btn').click()")
 await wait("!document.querySelector('.account-popover-list')")
 assert.equal(await run("document.querySelector('.account-collapse-btn').getAttribute('aria-expanded')"),'false')
 await run("document.querySelector('.account-collapse-btn').click()")
 await wait("Boolean(document.querySelector('.account-popover-list'))")
 await click('添加其他账户',"document.querySelector('.account-popover')")
 await wait("document.querySelector('.account-popover-notice')?.textContent.includes('最多同时登录 3 个账户')")
 assert.equal(await run("Boolean(document.querySelector('.auth-modal'))"),false)

 // One-click switch to 账号二: returns to 导入视频, resets form, and applies black theme + English language
 await input('#extra-prompt','切换后应被清空')
 await run("Array.from(document.querySelectorAll('.account-switch-btn')).find(b=>b.textContent.includes('账号二')).click()")
 await wait("document.querySelector('.account-details strong')?.textContent==='账号二'")
 await wait("document.documentElement.dataset.theme==='black'")
 await wait("document.documentElement.lang==='en'")
 assert.equal(await run("Boolean(document.querySelector('.import-section'))"),true)
 assert.equal(await run("document.querySelector('#extra-prompt').value"),'')
 assert.equal(await run("document.querySelector('#note-language').value"),'en')

 // Quick logout 账号三 from list -> becomes Signed out, then remove it; logout current -> guest keeps English language
 await run("document.querySelector('.account-trigger').click()")
 await wait("Boolean(document.querySelector('.account-popover'))")
 await run("document.querySelector('[aria-label=\"Sign out 账号三\"]').click()")
 await wait("Array.from(document.querySelectorAll('.account-signedout-card')).some(c=>c.textContent.includes('账号三'))")
 await click('Remove',"document.querySelector('.account-signedout-card')")
 await wait("!Array.from(document.querySelectorAll('.account-signedout-card')).some(c=>c.textContent.includes('账号三'))")
 await run("document.querySelector('.account-popover .account-footer-logout').click()")
 await wait("Boolean(document.querySelector('.account-guest-button'))")
 assert.equal(await run("document.documentElement.lang"),'en')
 assert.equal(await run("localStorage.getItem('vsa_language_preference')"),'en')

 // From guest state (currently English), open popover and switch back to 林小华 (zh) without password, then log out
 await click('Sign in / Register')
 await wait("Boolean(document.querySelector('.account-popover'))")
 await run("Array.from(document.querySelectorAll('.account-switch-btn')).find(b=>b.textContent.includes('林小华')).click()")
 await wait("document.querySelector('.account-details strong')?.textContent==='林小华'")
 await wait("document.documentElement.lang==='zh-CN'")
 await run("document.querySelector('.account-trigger').click()")
 await wait("Boolean(document.querySelector('.account-popover'))")
 assert.equal(await run("Boolean(document.querySelector('.account-switch-btn'))"),false)
 assert(await run("Array.from(document.querySelectorAll('.account-signedout-card')).some(c=>c.textContent.includes('账号二'))"))
 await run("document.querySelector('.account-trigger').click()")
 await wait("!document.querySelector('.account-popover')")
 await f.logout()
 await run("localStorage.removeItem('vsa_signed_out_accounts')")
 await f.navigate()

 // Guest switches to English and registers a new account -> new account inherits English preference
 await run("document.querySelector('.guest-lang-button').click()")
 await wait("document.documentElement.lang==='en'")
 await click('Sign in / Register')
 await wait("Boolean(document.querySelector('.auth-modal'))")
 await click('Register',"document.querySelector('.auth-modal .mode-switch')")
 await wait("Boolean(document.querySelector('#auth-username'))")
 await input('#auth-email','guest-en@example.invalid')
 await input('#auth-password','synthetic-only-password')
 await click('Create Account',"document.querySelector('.auth-modal form')")
 await wait("document.querySelector('.account-details strong')?.textContent==='guest-en'")
 assert.equal(await run("document.documentElement.lang"),'en')
 assert.equal(await run("document.querySelector('#note-language').value"),'en')
 await f.logout()
 await run("localStorage.removeItem('vsa_signed_out_accounts'); localStorage.setItem('vsa_language_preference','zh')")
 await f.navigate()
 await wait("document.documentElement.lang==='zh-CN'")
 mark('multi-account switcher & language: Experience group, guest inheritance, per-account sync, and logout retention')

 // Continue standard task & admin smoke checks
 await f.login()

 await wait('document.querySelector(".quota-card")?.textContent.includes("1 / 1")')
 assert(await run('document.querySelector(".quota-card").textContent.includes("同一任务重试不额外扣机会")'))
 assert(!await run('/当前为离线流程验证模式|继续重试可能产生模型 API 费用/.test(document.body.textContent)'))
 await run('document.querySelector(".quota-card").scrollIntoView({block:"center"})')
 await screenshot('user-tasks')
 mark('USER one credit and concise retry notice')
 assert.deepEqual([...new Set(await run('Array.from('+owned+'.querySelectorAll(".task-state")).map(e=>e.textContent)'))].sort(),['排队中','处理中','已完成','失败','已取消'].sort())
 const ids=await run('Array.from('+owned+'.querySelectorAll(".task-identifier code")).map(e=>e.textContent)');assert.deepEqual(ids,state.tasks.map(t=>t.id))
 for(const task of state.tasks){await run('document.querySelector('+JSON.stringify('[aria-label="复制任务 ID '+task.id+'"]')+').click()');await delay(25);assert.equal(await run('window.__clipboard.at(-1)'),task.id)};mark('five states show authoritative IDs; clipboard contains only ID')
 assert(!await run('/排障授权|待处理排障请求|删除记录|人工清理/.test(document.body.textContent)'));mark('retired UI absent')
 await click('查看结果',owned);await wait("document.querySelector('.markdown-note')?.textContent.includes('合成中文笔记')")
 assert.equal(await run('document.querySelector(".result-panel").closest(".task-card").querySelectorAll(".task-identifier").length'),1)
 assert(!await run('Boolean(document.querySelector(".result-panel .task-identifier"))'))
 assert(!await run('Boolean(document.querySelector(".result-panel video, .result-panel .timeline, .result-toolbar select"))'))
 assert(await run('document.querySelector(".markdown-note ul ul li .md-inline-code")?.textContent.trim()==="console.log"'))
 assert(await run('document.querySelector(".result-meta")?.textContent.includes("MARKDOWN · 中文 · 详细解析")'))
 assert.equal(await run('document.querySelector(".subtitle-empty")?.textContent.trim()'),'无')
 assert(!await run('Boolean(document.querySelector(".subtitle-toggle"))'))
 await click('复制全文');await delay(25)
 assert.equal(await run('window.__clipboard.at(-1)'), fixtureResult('zh').markdown)
 await click('导出 .md');await wait('window.__downloads===1')
 mark('Markdown note render, copy full note, export .md, empty subtitles, and no video/chapters')
 await run("window.__nativeFetch=window.fetch;window.fetch=async(...a)=>{const r=await window.__nativeFetch(...a);if(String(a[0]).includes('/export')){const read=r.blob.bind(r);r.blob=async()=>{const v=await read();window.__waiting=true;await new Promise(resolve=>window.__release=resolve);return v}}return r}")
 await click('导出 .md');await wait('window.__waiting');await f.logout();await run('window.__release()');await delay(100);assert.equal(await run('window.__downloads'),1);assert(!await run("document.body.textContent.includes('合成中文笔记')"));mark('late download after logout cannot escape cleanup')
 state.tasks.push(...Array.from({length:25},(_,i)=>({...state.tasks[1],id:uuid(100+i)})));await f.login('admin@example.invalid');assert(!await run('Boolean(document.querySelector("#admin-task"))'));await wait('document.querySelector(".quota-card")?.textContent.includes("管理员 · 处理次数不限")');assert(!await run('/当前为离线流程验证模式|继续重试可能产生模型 API 费用/.test(document.body.textContent)'));await run('document.querySelector(".quota-card").scrollIntoView({block:"center"})');await screenshot('admin-tasks');mark('ADMIN unlimited without obsolete notices');await click('任务元数据');await wait('document.querySelector("#admin-task")');assert(!await run('Boolean(document.querySelector("video,.result-panel,.import-section,[aria-labelledby=tasks-title]"))'))
 assert(!await run('Boolean(document.querySelector(".admin-group video,.admin-group .result-panel"))'));assert(!await run('Array.from(document.querySelectorAll(".admin-group button")).some(b=>/摘要|视频|导出 .md|复制全文/.test(b.textContent))'));mark('metadata has no own/other content controls')
 await input('#admin-task',tid.toUpperCase());await delay(400);assert(calls.some(c=>c.path==='/api/admin/tasks'&&new URLSearchParams(c.query).get('task_id')===tid.toUpperCase()));mark('search reaches backend including exact uppercase ID')
 for(const query of ['1','g','中文','%','_',"'",'a'.repeat(120)]){
  const before=calls.length;await input('#admin-task',query);await run("document.querySelector('#admin-task').form.requestSubmit()");await delay(100)
  assert(calls.slice(before).some(c=>c.path==='/api/admin/tasks'&&new URLSearchParams(c.query).get('task_id')===query));assert(!await run('Boolean(document.querySelector("[role=alert]"))'))
 }
 mark('arbitrary short/unicode/literal metacharacter/long search reaches backend')
 await input('#admin-task','');await wait('document.querySelectorAll(".admin-group .task-card").length===20');assert.equal(new URLSearchParams(calls.filter(c=>c.path==='/api/admin/tasks').at(-1).query).get('offset'),'0')
 await click('下一页','document.querySelector("[aria-labelledby=admin-title]")');await wait('document.querySelector("[aria-labelledby=admin-title] .task-pagination").textContent.includes("第 2 页")')
 await input('#admin-task','0');await run("document.querySelector('#admin-task').form.requestSubmit()");await wait('document.querySelectorAll(".admin-group .task-card").length===20');await click('下一页','document.querySelector("[aria-labelledby=admin-title]")');await wait('document.querySelector("[aria-labelledby=admin-title] .task-pagination").textContent.includes("第 2 页")');await input('#admin-task','');await wait('document.querySelector("[aria-labelledby=admin-title] .task-pagination").textContent.includes("第 1 页")&&document.querySelectorAll(".admin-group .task-card").length===20')
 assert.equal(new URLSearchParams(calls.filter(c=>c.path==='/api/admin/tasks').at(-1).query).get('offset'),'0');assert(!new URLSearchParams(calls.filter(c=>c.path==='/api/admin/tasks').at(-1).query).has('task_id'));mark('clearing input automatically restores default list and page one')
 await run("window.__metaFetch=window.fetch;window.fetch=async(...a)=>{const r=await window.__metaFetch(...a);if(String(a[0]).includes('task_id=late')){const read=r.json.bind(r);r.json=async()=>{const v=await read();window.__metaWaiting=true;await new Promise(resolve=>window.__metaRelease=resolve);return v}}return r}")
 await input('#admin-task','late');await wait('window.__metaWaiting');await input('#admin-task','');await wait('document.querySelectorAll(".admin-group .task-card").length===20');await run('window.__metaRelease()');await delay(100);assert.equal(await run('document.querySelectorAll(".admin-group .task-card").length'),20);await run('window.fetch=window.__metaFetch');mark('late search response cannot overwrite cleared default list')
 await click('我的任务');await wait(owned);await click('查看结果',owned);await wait("document.querySelector('.markdown-note')?.textContent.includes('合成中文笔记')");assert.equal(await run('document.querySelector(".result-panel").closest(".task-card").querySelectorAll(".task-identifier").length'),1);assert(!await run('Boolean(document.querySelector(".result-panel .task-identifier"))'));assert(await run('Array.from(document.querySelectorAll(".result-panel button")).some(b=>b.textContent.trim()==="导出 .md")'));mark('ADMIN own result has one card ID/copy group and Markdown export')
 await f.logout();state.supportEmail='feedback@example.invalid';await f.navigate();await wait("Array.from(document.querySelectorAll('a')).some(a=>a.getAttribute('href')==='mailto:feedback@example.invalid')");mark('public runtime feedback config before login')
 await f.command('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});assert(await run('document.documentElement.scrollWidth<=innerWidth'));mark('mobile footer no horizontal overflow')
 await f.command('Emulation.clearDeviceMetricsOverride')
 const biliTid=uuid(50), legacyTid=uuid(51)
 const cues=[
  {start_seconds:0.5,end_seconds:2.5,text:'第一句字幕'},
  {start_seconds:3.0,end_seconds:6.0,text:'第二句字幕'},
  {start_seconds:65.0,end_seconds:70.0,text:'第三句讲解核心公式'},
 ]
 state.tasks=[
  {...state.tasks[0],id:tid,input_kind:'LOCAL',filename:'local-sub.mp4'},
  {...state.tasks[0],id:biliTid,input_kind:'BILIBILI',filename:'BV1iW4113786-p1.mp4'},
  {...state.tasks[0],id:legacyTid,input_kind:'LOCAL',filename:'legacy-task.mp4'},
 ]
 state.hook=async(call,{json})=>{
  if(call.path.includes(legacyTid)&&call.path.endsWith('/result')){
   json({format:'legacy_plain',language:'zh',summary:'旧版纯文本摘要内容',subtitles:cues})
   return true
  }
  if(call.path.endsWith('/result')){
   json({
    format:'markdown',
    language:'zh',
    note_style:'detailed',
    markdown:'# 笔记标题\n\n- **要点**：带字幕的笔记\n\n## 总结与启示\n\n- 结论。',
    subtitles:cues,
   })
   return true
  }
  return false
 }
 await f.login()
 const localCard="document.querySelectorAll('.task-card')[0]"
 await click('查看结果',localCard)
 await wait(localCard+".querySelector('.subtitle-toggle')")
 assert(!await run('Boolean('+localCard+".querySelector('video'))"))
 assert.equal(await run(localCard+".querySelector('.subtitle-toggle').getAttribute('aria-expanded')"),'false')
 assert(!await run('Boolean('+localCard+".querySelector('.subtitle-list'))"))
 await run(localCard+".querySelector('.subtitle-toggle').click()")
 await wait(localCard+".querySelector('.subtitle-list')")
 assert.equal(await run(localCard+".querySelectorAll('.subtitle-item').length"),3)
 assert(!await run('Boolean('+localCard+".querySelector('.subtitle-list button'))"))
 mark('local pure note view with collapsible subtitles and no video player')

 const biliCard="document.querySelectorAll('.task-card')[1]"
 await click('查看结果',biliCard)
 await wait(biliCard+".querySelector('.subtitle-toggle')")
 assert(!await run('Boolean('+biliCard+".querySelector('video'))"))
 await run(biliCard+".querySelector('.subtitle-toggle').click()")
 await wait(biliCard+".querySelector('.subtitle-list')")
 assert(!await run('Boolean('+biliCard+".querySelector('.subtitle-list button'))"))
 assert.equal(calls.filter(c=>c.path.endsWith('/video')).length,0)
 mark('bilibili collapsible subtitles without video playback')

 const legacyCard="document.querySelectorAll('.task-card')[2]"
 await click('查看结果',legacyCard)
 await wait(legacyCard+".querySelector('.summary-text')")
 assert(await run(legacyCard+".querySelector('.result-meta').textContent.includes('旧版只读摘要')"))
 assert.equal(await run(legacyCard+".querySelector('.summary-text').textContent"),'旧版纯文本摘要内容')
 assert(!await run('Boolean('+legacyCard+".querySelector('.markdown-note'))"))
 mark('legacy 1.0 task renders as read-only plain text fallback')

 // Multiple results stay expanded simultaneously, persist across reload while signed in, collapse all, and reset on re-login
 assert.equal(await run("document.querySelectorAll('.task-card .result-panel').length"),3)
 assert.equal(await run("document.querySelectorAll('.task-card .task-row-expanded').length"),3)
 assert.equal(await run("document.querySelector('.task-collapse-all-btn')?.textContent.trim()"),'全部收起 (3)')
 await f.navigate()
 await wait("Boolean(document.querySelector('.account-trigger'))")
 await click('我的任务',"document.querySelector('.side-nav')")
 await wait("document.querySelectorAll('.task-card .result-panel').length===3")
 assert.equal(await run("document.querySelectorAll('.task-card .task-row-expanded').length"),3)
 assert.equal(await run("document.querySelector('.task-collapse-all-btn')?.textContent.trim()"),'全部收起 (3)')
 mark('multiple expanded task results persist across page reload during active session')

 await run("document.querySelector('.task-collapse-all-btn').click()")
 await wait("document.querySelectorAll('.task-card .result-panel').length===0")
 assert.equal(await run("Boolean(document.querySelector('.task-collapse-all-btn'))"),false)
 assert.equal(await run("document.querySelectorAll('.task-card .task-row-expanded').length"),0)
 mark('collapse all button collapses every expanded result')

 await click('查看结果',localCard)
 await wait(localCard+".querySelector('.result-panel')")
 assert.equal(await run("document.querySelectorAll('.task-card .result-panel').length"),1)
 await f.logout()
 await f.login()
 await wait("document.querySelectorAll('.task-card').length===3")
 assert.equal(await run("document.querySelectorAll('.task-card .result-panel').length"),0)
 assert.equal(await run("Boolean(document.querySelector('.task-collapse-all-btn'))"),false)
 mark('logging out and signing back in collapses all task results')

 // My Tasks filename debounced search, immediate clear, late-response guard & terminal zero-polling
 state.quota={credits:0,unlimited:false,recovery_seconds:180}
 const beforeSearch=calls.length
 await input('#task-search','LEGACY')
 await delay(100)
 assert(!calls.slice(beforeSearch).some(c=>c.path==='/api/tasks'&&c.query.includes('filename=LEGACY')),'search should debounce 300ms')
 await wait("document.querySelectorAll('[aria-labelledby=tasks-title] .task-card').length===1")
 assert(calls.slice(beforeSearch).some(c=>c.path==='/api/tasks'&&new URLSearchParams(c.query).get('filename')==='LEGACY'))
 await input('#task-search','no-such-video-xyz')
 await wait("document.querySelector('[aria-labelledby=tasks-title] .empty-tasks')?.textContent.includes('未找到匹配的视频任务')")
 await run("window.__taskFetch=window.fetch;window.fetch=async(...a)=>{const r=await window.__taskFetch(...a);if(String(a[0]).includes('filename=slow-late')){const read=r.json.bind(r);r.json=async()=>{const v=await read();window.__taskWaiting=true;await new Promise(resolve=>window.__taskRelease=resolve);return v}}return r}")
 await input('#task-search','slow-late')
 await wait('window.__taskWaiting')
 await input('#task-search','')
 await wait("document.querySelectorAll('[aria-labelledby=tasks-title] .task-card').length===3")
 await run('window.__taskRelease()');await delay(100)
 assert.equal(await run("document.querySelectorAll('[aria-labelledby=tasks-title] .task-card').length"),3)
 await run('window.fetch=window.__taskFetch')
 mark('my tasks debounced filename search, clear reset, and late response guard')

 // All 3 tasks are SUCCEEDED (terminal) with quota countdown active: focus event must not trigger polling
 const afterClear=calls.length
 await run("window.dispatchEvent(new Event('focus'))")
 await delay(250)
 assert.equal(calls.slice(afterClear).filter(c=>c.path==='/api/tasks').length,0)
 mark('terminal tasks with quota countdown do not auto-poll on focus')

 assert(!calls.some(c=>/support-request|consents|purpose/.test(c.path)));mark('no retired API traffic')
 assert(!f.events.some(e=>e.method==='Runtime.exceptionThrown'||(e.method==='Runtime.consoleAPICalled'&&e.params.type==='error')))
 console.log(JSON.stringify({status:'passed',checks:passed,browser:f.browser,limits:['Mock API','No backend or model claim']}))
}finally{await f.close();console.log(JSON.stringify({resources:f.resources}))}
