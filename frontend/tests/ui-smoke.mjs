// CR002 built React + actual browser; strict synthetic API.
import assert from 'node:assert/strict'
import {writeFileSync} from 'node:fs'
import {dirname,resolve} from 'node:path'
import {fileURLToPath} from 'node:url'
import {fixture,tid,uuid,delay} from './wp05-fixtures.mjs'
const root=resolve(dirname(fileURLToPath(import.meta.url)),'..'),f=await fixture(root),{state,calls,run,wait,click,input}=f,passed=[]
const owned="document.querySelector('[aria-labelledby=tasks-title]')",mark=s=>passed.push(s)
async function screenshot(name) {
 if (!process.env.UI_TEST_EVIDENCE) return
 const {data}=await f.command('Page.captureScreenshot',{format:'png'})
 writeFileSync(resolve(process.env.UI_TEST_EVIDENCE,name+'.png'),Buffer.from(data,'base64'))
}
try{
 await f.navigate();assert.equal(await run('Boolean(document.querySelector(".feedback-footer"))'),false);mark('unconfigured footer hidden before login')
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
 await click('查看结果',owned);await wait("document.body.textContent.includes('合成中文摘要')");assert.equal(await run('document.querySelector(".result-panel").closest(".task-card").querySelectorAll(".task-identifier").length'),1);assert(!await run('Boolean(document.querySelector(".result-panel .task-identifier"))'));assert.equal(await run('document.querySelector(".subtitle-empty")?.textContent.trim()'),'无');assert(!await run('Boolean(document.querySelector(".subtitle-toggle"))'))
 await input('.result-toolbar select','en');await wait("document.body.textContent.includes('Synthetic English summary')");await click('下载 Markdown');await wait('window.__downloads===1');mark('owner bilingual Markdown, empty subtitles, and result ID')
 await run("window.__nativeFetch=window.fetch;window.fetch=async(...a)=>{const r=await window.__nativeFetch(...a);if(String(a[0]).includes('/export')){const read=r.blob.bind(r);r.blob=async()=>{const v=await read();window.__waiting=true;await new Promise(resolve=>window.__release=resolve);return v}}return r}")
 await click('下载 Markdown');await wait('window.__waiting');await click('退出登录');await wait('document.querySelector("#email")');await run('window.__release()');await delay(100);assert.equal(await run('window.__downloads'),1);assert(!await run("document.body.textContent.includes('Synthetic English summary')"));mark('late download after logout cannot escape cleanup')
 state.tasks.push(...Array.from({length:25},(_,i)=>({...state.tasks[1],id:uuid(100+i)})));await f.login('admin@example.invalid');assert(!await run('Boolean(document.querySelector("#admin-task"))'));await wait('document.querySelector(".quota-card")?.textContent.includes("管理员 · 处理次数不限")');assert(!await run('/当前为离线流程验证模式|继续重试可能产生模型 API 费用/.test(document.body.textContent)'));await run('document.querySelector(".quota-card").scrollIntoView({block:"center"})');await screenshot('admin-tasks');mark('ADMIN unlimited without obsolete notices');await click('任务元数据');await wait('document.querySelector("#admin-task")');assert(!await run('Boolean(document.querySelector("video,.result-panel,.import-section,[aria-labelledby=tasks-title]"))'))
 assert(!await run('Boolean(document.querySelector(".admin-group video,.admin-group .result-panel"))'));assert(!await run('Array.from(document.querySelectorAll(".admin-group button")).some(b=>/摘要|视频|下载 Markdown/.test(b.textContent))'));mark('metadata has no own/other content controls')
 await input('#admin-task',tid.toUpperCase());await click('搜索');await delay(150);assert(calls.some(c=>c.path==='/api/admin/tasks'&&new URLSearchParams(c.query).get('task_id')===tid.toUpperCase()));mark('search reaches backend including exact uppercase ID')
 for(const query of ['1','g','中文','%','_',"'",'a'.repeat(120)]){
  const before=calls.length;await input('#admin-task',query);await click('搜索');await delay(100)
  assert(calls.slice(before).some(c=>c.path==='/api/admin/tasks'&&new URLSearchParams(c.query).get('task_id')===query));assert(!await run('Boolean(document.querySelector("[role=alert]"))'))
 }
 mark('arbitrary short/unicode/literal metacharacter/long search reaches backend')
 await input('#admin-task','');await wait('document.querySelectorAll(".admin-group .task-card").length===20');assert.equal(new URLSearchParams(calls.filter(c=>c.path==='/api/admin/tasks').at(-1).query).get('offset'),'0')
 await click('下一页','document.querySelector("[aria-labelledby=admin-title]")');await wait('document.querySelector("[aria-labelledby=admin-title] .task-pagination").textContent.includes("第 2 页")')
 await input('#admin-task','0');await click('搜索');await wait('document.querySelectorAll(".admin-group .task-card").length===20');await click('下一页','document.querySelector("[aria-labelledby=admin-title]")');await wait('document.querySelector("[aria-labelledby=admin-title] .task-pagination").textContent.includes("第 2 页")');await input('#admin-task','');await wait('document.querySelector("[aria-labelledby=admin-title] .task-pagination").textContent.includes("第 1 页")&&document.querySelectorAll(".admin-group .task-card").length===20')
 assert.equal(new URLSearchParams(calls.filter(c=>c.path==='/api/admin/tasks').at(-1).query).get('offset'),'0');assert(!new URLSearchParams(calls.filter(c=>c.path==='/api/admin/tasks').at(-1).query).has('task_id'));mark('clearing input automatically restores default list and page one')
 await run("window.__metaFetch=window.fetch;window.fetch=async(...a)=>{const r=await window.__metaFetch(...a);if(String(a[0]).includes('task_id=late')){const read=r.json.bind(r);r.json=async()=>{const v=await read();window.__metaWaiting=true;await new Promise(resolve=>window.__metaRelease=resolve);return v}}return r}")
 await input('#admin-task','late');await click('搜索');await wait('window.__metaWaiting');await input('#admin-task','');await wait('document.querySelectorAll(".admin-group .task-card").length===20');await run('window.__metaRelease()');await delay(100);assert.equal(await run('document.querySelectorAll(".admin-group .task-card").length'),20);await run('window.fetch=window.__metaFetch');mark('late search response cannot overwrite cleared default list')
 await click('我的任务');await wait(owned);await click('查看结果',owned);await wait("document.body.textContent.includes('合成中文摘要')");assert.equal(await run('document.querySelector(".result-panel").closest(".task-card").querySelectorAll(".task-identifier").length'),1);assert(!await run('Boolean(document.querySelector(".result-panel .task-identifier"))'));assert(await run('Array.from(document.querySelectorAll(".result-panel button")).some(b=>b.textContent.trim()==="下载 Markdown")'));mark('ADMIN own result has one card ID/copy group and Markdown download')
 await click('退出登录');await wait('document.querySelector("#email")');state.supportEmail='feedback@example.invalid';await f.navigate();await wait("Array.from(document.querySelectorAll('a')).some(a=>a.getAttribute('href')==='mailto:feedback@example.invalid')");mark('public runtime feedback config before login')
 await f.command('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});assert(await run('document.documentElement.scrollWidth<=innerWidth'));mark('mobile footer no horizontal overflow')
 await f.command('Emulation.clearDeviceMetricsOverride')
 const biliTid=uuid(50)
 const cues=[
  {start_seconds:0.5,end_seconds:2.5,text:'第一句字幕'},
  {start_seconds:3.0,end_seconds:6.0,text:'第二句字幕'},
  {start_seconds:65.0,end_seconds:70.0,text:'第三句讲解核心公式'},
 ]
 state.tasks=[
  {...state.tasks[0],id:tid,input_kind:'LOCAL',filename:'local-sub.mp4'},
  {...state.tasks[0],id:biliTid,input_kind:'BILIBILI',filename:'BV1iW4113786-p1.mp4'},
 ]
 const pendingVideos=[]
 state.hook=async(call,{res,json})=>{
  if(call.path.endsWith('/video')){res.writeHead(200,{'content-type':'video/mp4','accept-ranges':'bytes'});pendingVideos.push(res);return true}
  if(call.path.endsWith('/result')){
   const language=new URLSearchParams(call.query).get('language')||'zh'
   json({
    language,offline_test:true,
    export:{schema_version:'1.0',video:{filename:'sub.mp4',duration_seconds:120},language,summary:language==='zh'?'[00:00-01:10] 核心讲解\n详细展开内容':'[00:00-01:10] Core explanation\nDetailed steps',key_events:[{timestamp_seconds:1,title:'E',description:'D'}]},
    presentation:{overview:'O',points:['1','2','3'],chapters:[{timestamp_seconds:0,title:'开篇'},{timestamp_seconds:65,title:'重点推导'}],limitations:['L']},
    subtitles:cues,
   })
   return true
  }
  return false
 }
 await f.login()
 await run(`(()=>{window.__seeks=[];const desc=Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype,'currentTime');Object.defineProperty(HTMLMediaElement.prototype,'currentTime',{configurable:true,get(){return desc.get.call(this)},set(v){window.__seeks.push(v);try{desc.set.call(this,v)}catch{}}})})()`)
 const localCard="document.querySelectorAll('.task-card')[0]"
 await click('查看结果',localCard)
 await wait(localCard+".querySelector('.subtitle-toggle')")
 assert.equal(await run(localCard+".querySelector('.subtitle-toggle').getAttribute('aria-expanded')"),'false')
 assert(!await run('Boolean('+localCard+".querySelector('.subtitle-list'))"))
 await run(localCard+".querySelectorAll('.timeline .timestamp')[1].click()")
 await wait(localCard+".querySelector('.subtitle-list')")
 assert.equal(await run(localCard+".querySelector('.subtitle-toggle').getAttribute('aria-expanded')"),'true')
 assert.equal(await run(localCard+".querySelector('.subtitle-item.active .subtitle-text').textContent"),'第三句讲解核心公式')
 assert.equal(await run('window.__seeks.at(-1)'),65)
 await run(localCard+".querySelector('.subtitle-list .timestamp').click()")
 assert.equal(await run('window.__seeks.at(-1)'),0.5)
 assert.equal(await run(localCard+".querySelector('.subtitle-item.active .subtitle-text').textContent"),'第一句字幕')
 await input('.result-toolbar select','en');await wait("document.body.textContent.includes('Core explanation')")
 assert.equal(await run(localCard+".querySelector('.subtitle-item .subtitle-text').textContent"),'第一句字幕')
 mark('local collapsible subtitles, chapter sync, and bidirectional seek')
 const biliCard="document.querySelectorAll('.task-card')[1]"
 const seeksBeforeBili=await run('window.__seeks.length')
 const videoCallsBeforeBili=calls.filter(c=>c.path.endsWith('/video')).length
 await click('查看结果',biliCard)
 await wait(biliCard+".querySelector('.subtitle-toggle')")
 assert(!await run('Boolean('+biliCard+".querySelector('video'))"))
 assert(!await run('Boolean('+biliCard+".querySelector('.subtitle-list'))"))
 await run(biliCard+".querySelectorAll('.timeline .timestamp')[1].click()")
 await wait(biliCard+".querySelector('.subtitle-list')")
 assert.equal(await run(biliCard+".querySelector('.subtitle-item.active .subtitle-text').textContent"),'第三句讲解核心公式')
 assert(!await run('Boolean('+biliCard+".querySelector('.subtitle-list button'))"))
 assert.equal(await run('window.__seeks.length'),seeksBeforeBili)
 assert.equal(calls.filter(c=>c.path.endsWith('/video')).length,videoCallsBeforeBili)
 for(const res of pendingVideos)res.destroy()
 mark('bilibili chapter syncs subtitles without video playback or seek')
 assert(!calls.some(c=>/support-request|consents|purpose/.test(c.path)));mark('no retired API traffic')
 assert(!f.events.some(e=>e.method==='Runtime.exceptionThrown'||(e.method==='Runtime.consoleAPICalled'&&e.params.type==='error')))
 console.log(JSON.stringify({status:'passed',checks:passed,browser:f.browser,limits:['Mock API','No backend or model claim']}))
}finally{await f.close();console.log(JSON.stringify({resources:f.resources}))}
