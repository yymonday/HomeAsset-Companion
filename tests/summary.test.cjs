const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname,'../custom_components/device_companion/frontend/device-companion-summary.js'),'utf8');
function runtime() {
  const registry = new Map();
  class Element {
    constructor() { this.style={}; this.children=[]; this.listeners={}; }
    setAttribute(name,value) { (this.attributes ??= {})[name]=String(value); }
    focus() { this.focused=true; }
    append(...nodes) { this.children.push(...nodes); }
    appendChild(node) { this.append(node); }
    replaceChildren(...nodes) { this.children=nodes; }
    addEventListener(name,fn) { this.listeners[name]=fn; }
    attachShadow() { return this.shadowRoot=new Element(); }
    querySelector() { return null; }
    dispatchEvent(event) { this.lastEvent=event; }
  }
  const context=vm.createContext({HTMLElement:Element,document:{createElement:()=>new Element()},
    customElements:{get:key=>registry.get(key),define:(key,value)=>registry.set(key,value)},window:{},
    CustomEvent:class {constructor(type,options){this.type=type;Object.assign(this,options);}}});
  const evaluate=()=>vm.runInContext(`(()=>{${source}\n})()`,context);
  evaluate();return {registry,context,evaluate,Element};
}
test('independent narrow card registers once and shares incumbent aggregation and editor',async()=>{
  const {registry,context,evaluate}=runtime();
  const Original=registry.get('device-companion-summary-card'),Narrow=registry.get('device-companion-summary-narrow-card');
  assert.ok(Original && Narrow && Original!==Narrow);
  assert.equal(Narrow.prototype.updateData,Original.prototype.updateData);
  assert.equal(Narrow.prototype.setConfig,Original.prototype.setConfig);
  assert.deepEqual(Narrow.getStubConfig(),Original.getStubConfig());
  assert.ok(await Narrow.getConfigElement());
  evaluate();
  assert.equal(context.window.customCards.length,2);
});
test('original and narrow cards agree on precision, exclusion, empty and event handling without mutating input',()=>{
  const {registry,Element}=runtime();
  const states={
    'sensor.a':{attributes:{integration_domain:'device_companion',kind:'asset',category:'数码产品',net_investment:105494.66,total_recovery:0,total_consumable_cost:1536,historical_monthly_cost:23624.56,current_monthly_cost:1046.8,total_saved_value:216}},
    'sensor.exclude':{attributes:{integration_domain:'device_companion',net_investment:999}},
    'sensor.event':{attributes:{integration_domain:'device_companion',kind:'event',net_investment:500}},
  };
  const before=JSON.stringify(states);
  for(const type of ['device-companion-summary-card','device-companion-summary-narrow-card']){
    const Card=registry.get(type),card=new Card(),nodes=new Map();
    card.content={getElementById:id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);}};
    card.setConfig({include_entities:['sensor.a','sensor.exclude','sensor.event'],exclude_entities:['sensor.exclude']});
    card.hass={states};
    assert.equal(nodes.get('total-net').textContent,'￥105494.66');
    assert.equal(nodes.get('sub-main').textContent,'￥103958.66');
    assert.equal(nodes.get('historical-monthly').textContent,'￥23624.56');
    assert.equal(nodes.get('total-saved').textContent,'￥216.00');
    assert.equal(nodes.get('sub-recovery').textContent,'￥0.00');
    assert.equal(nodes.get('scan-info').textContent,'共统计 2 个记录');
    assert.equal(nodes.get('category-container').children.length,1);
    card.hass={states:{}};
    assert.equal(nodes.get('total-net').textContent,'暂无法计算');
    assert.equal(nodes.get('category-container').children[0].textContent,'暂无可统计的金额数据');
  }
  assert.equal(JSON.stringify(states),before);
});
test('partial editor change retains narrow type and existing filters',()=>{
  const {registry}=runtime(),Editor=registry.get('device-companion-summary-editor'),editor=new Editor();
  editor.setConfig({type:'custom:device-companion-summary-narrow-card',include_entities:['sensor.a'],exclude_entities:['sensor.b']});
  editor.hass={states:{}};
  const form=editor.shadowRoot.children[1];
  form.listeners['value-changed']({detail:{value:{title:'新标题'}}});
  const config=editor.lastEvent.detail.config;
  assert.equal(config.type,'custom:device-companion-summary-narrow-card');
  assert.equal(config.title,'新标题');
  assert.deepEqual(config.include_entities,['sensor.a']);
  assert.deepEqual(config.exclude_entities,['sensor.b']);
});

test('sale proceeds reconcile once, negative positions and events stay out of positive shares', () => {
  const {registry,Element}=runtime();
  const asset=(net,recovery,supplies)=>({state:'20',attributes:{integration_domain:'device_companion',
    net_investment:net,total_recovery:recovery,total_consumable_cost:supplies,category:'数码产品',
    total_saved_value:0,historical_monthly_cost:10,current_monthly_cost:5}});
  for (const type of ['device-companion-summary-card','device-companion-summary-narrow-card']) {
    const card=new (registry.get(type))(), nodes=new Map();
    card.content={getElementById:id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);}};
    const read=id=>nodes.get(id).textContent;
    const sold=asset(900,400,300);
    const event=asset(999,1,20);event.attributes.kind='event';
    card.setConfig({});
    card.hass={states:{'sensor.sale':sold,'sensor.event':event}};
    assert.deepEqual(['total-net','sub-main','sub-cons','sub-recovery','current-monthly'].map(read),
      ['￥900.00','￥1000.00','￥300.00','-￥400.00','￥5.00']);
    const negative=asset(-1000,1200,0);
    card.hass={states:{'sensor.sale':sold,'sensor.negative':negative,'sensor.event':event}};
    assert.equal(read('total-net'),'￥-100.00');
    const [category]=nodes.get('category-container').children;
    assert.equal(category.children[0].children[1].textContent,'￥900.00');
    assert.equal(category.children[1].children[0].style.width,'100%');
    assert.equal(nodes.get('summary-notice').hidden,true);
    card.setConfig({include_entities:['sensor.sale']});
    sold.state='unavailable';sold.last_updated='2026-12-13T00:00:00Z';
    card.hass={states:{'sensor.sale':sold}};
    assert.match(read('summary-notice'),/离线.*2026/);
    assert.equal(read('total-net'),'￥900.00');
    delete sold.attributes.total_consumable_cost;
    card.hass={states:{'sensor.sale':sold}};
    assert.equal(read('sub-main'),'—');assert.match(read('summary-notice'),/明细/);
    assert.equal(read('total-net'),'￥900.00');
    for(const bad of ['',false,null,NaN,Infinity]){
      sold.attributes.net_investment=bad;card.hass={states:{'sensor.sale':sold}};
      assert.equal(read('total-net'),'暂无法计算');
    }
    card.setConfig({});
    card.hass={states:{'sensor.sale':asset(0,0,0)}};
    assert.equal(read('total-net'),'￥0.00');
    card.hass={states:{'sensor.sale':{state:'unavailable',attributes:{}}}};
    assert.match(read('scan-info'),/1 项缺失/);assert.equal(read('total-net'),'暂无法计算');
  }
});
test("both summaries split out repair cash without adding it to net a second time",()=>{
  const {registry,Element}=runtime();
  for (const name of ["device-companion-summary-card","device-companion-summary-narrow-card"]) {
    const Card=registry.get(name),card=new Card(),nodes=new Map();
    card.content={getElementById:id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);}};
    card.setConfig({});
    const a = {integration_domain:"device_companion",kind:"asset",category:"数码产品",net_investment:165.3,
      total_consumable_cost:30, total_recovery:50, repair_cost:25.30, historical_monthly_cost:12,current_monthly_cost:1,total_saved_value:0};
    card.hass={states:{"sensor.pc":{state:"10",attributes:a}}};
    assert.equal(nodes.get("total-net").textContent,"￥165.30");
    assert.equal(nodes.get("sub-main").textContent,"￥160.00");
    assert.equal(nodes.get("sub-cons").textContent,"￥30.00");
    assert.equal(nodes.get("sub-repair").textContent,"￥25.30");
    assert.equal(nodes.get("sub-recovery").textContent,"-￥50.00");
    assert.equal(nodes.get("repair-line").hidden,false);
    card.hass={states:{"sensor.pc":{state:"10",attributes:{...a,repair_cost:0}}}};
    assert.equal(nodes.get("repair-line").hidden,true);
  }
});

function backupFixture(fetchWithAuth, narrow=false) {
  const {context,registry,Element}=runtime();
  const downloads=[], revoked=[], created=[], timers=new Map(), nodes=new Map();
  const get=id=>{
    if(!nodes.has(id)) nodes.set(id,new Element());
    return nodes.get(id);
  };
  Object.assign(context,{
    AbortController,
    URL:{createObjectURL:blob=>{created.push(blob);return "blob:snapshot";},revokeObjectURL:url=>revoked.push(url)},
    setTimeout:(fn,delay)=>{timers.set(delay,fn);return delay;},clearTimeout:id=>timers.delete(id),
  });
  context.document.createElement=name=>{
    const el=new Element();
    if(name==="a") el.click=()=>downloads.push([el.href,el.download]);
    return el;
  };
  const Type=registry.get(narrow?"device-companion-summary-narrow-card":"device-companion-summary-card");
  const card=new Type();
  card.attachShadow=()=>({
    getElementById:get,appendChild(){},querySelectorAll:()=>[],querySelector:()=>({insertBefore(){}}),
  });
  card.setConfig({exclude_entities:["sensor.hide"]});
  const hass={user:{id:"owner",is_admin:true},states:{},fetchWithAuth};
  card.hass=hass;
  const file=get("backup-file"),status=get("backup-status"),panel=get("backup-panel");
  const select=(size=2000)=>{file.files=[{size,name:"my-file.zip"}];file.listeners.change();};
  return {card,hass,get,context,registry,downloads,created,revoked,timers,panel,status,select,file,
    download:get("backup-download"), check:get("backup-check"),summary:get("backup-summary"),issues:get("backup-issues")};
}

function zipReply() {
  return {ok:true,headers:{get:key=>({
    "Content-Type":"application/zip","Content-Disposition":'attachment; filename="HomeAsset-20261213-100000.zip"',
    "X-HomeAsset-Records":"4","X-HomeAsset-Images":"12",
  })[key]},blob:async()=>({size:4000})};
}

function resultReply(patch={}) {
  return {ok:true,json:async()=>({
    read_only:true,status:"ok",created_at:"2026-12-13T10:00:00+08:00",
    counts:{records:4,accessories:2,consumables:1,payments:500,charges:2,adjustments:1,repairs:3,images:10,trash_images:2},
    same:4,new:0,changed:0,current_only:0,new_images:0,missing_images:0,image_conflicts:0,links_only:0,
    errors:0,warnings:0,issues:[],...patch,
  })};
}

for (const narrow of [false,true]) {
  test("administrator download uses HA authentication and no card filters, narrow="+narrow,async()=>{
    const calls=[];
    const app=backupFixture(async(url,options)=>{calls.push({url,options});return zipReply();},narrow);
    assert.equal(calls.length,0);
    assert.equal(app.panel.hidden,false);
    assert.equal(app.check.disabled,true);
    assert.match(app.card.content.innerHTML,/不受本卡片筛选影响/);
    assert.match(app.card.content.innerHTML,/ZIP 未加密/);
    const task=app.download.listeners.click();
    await app.download.listeners.click();
    assert.equal(app.download.disabled,true);
    await task;
    assert.equal(calls.length,1);
    assert.equal(calls[0].url,"/api/device_companion/backup");
    assert.equal(calls[0].options.method,"GET");
    assert.equal(calls[0].options.cache,"no-store");
    assert.deepEqual(app.downloads,[["blob:snapshot","HomeAsset-20261213-100000.zip"]]);
    assert.match(app.summary.textContent,/4 条记录.*12 个图片文件/);
    app.timers.get(30000)();
    assert.deepEqual(app.revoked,["blob:snapshot"]);
    app.card.hass={...app.hass,user:{id:"reader",is_admin:false}};
    assert.equal(app.panel.hidden,true);
    assert.equal(app.status.textContent,"");
    await app.download.listeners.click();
    assert.equal(calls.length,1);
  });
}

test("preflight sends only the selected file after a click and renders issues as plain text",async()=>{
  const calls=[];
  const app=backupFixture(async(url,options)=>{
    calls.push({url,options});
    return resultReply({status:"blocked",errors:1,issues:[{record:2,level:"error",message:"<img onerror=bad>"}]});
  });
  app.select();
  assert.equal(calls.length,0);
  assert.equal(app.check.disabled,false);
  await app.check.listeners.click();
  assert.equal(calls.length,1);
  const {url,options}=calls[0];
  assert.equal(url,"/api/device_companion/backup");
  assert.equal(options.method,"POST");
  assert.equal(options.body,app.file.files[0]);
  assert.equal(options.headers["Content-Type"],"application/zip");
  assert.match(app.status.textContent,/阻断问题.*未写入/);
  assert.match(app.summary.textContent,/账单 502 笔/);
  assert.match(app.issues.children[0].textContent,/记录 2.*<img/);
  assert.equal(app.issues.children[0].innerHTML,undefined);
  app.card.hass=app.hass;
  assert.equal(app.issues.children.length,1);
  app.select(65*1024*1024);
  assert.equal(app.issues.children.length,0);
  await app.check.listeners.click();
  assert.match(app.status.textContent,/64 MiB/);
  assert.equal(calls.length,1);
  assert.equal(app.downloads.length,0);
});

test("rejected ZIP and bad response allow a retry without rendering server details",async()=>{
  const responses=[
    {ok:false,status:400,json:async()=>({error:"checksum_mismatch",message:"private"})},
    {ok:false,status:500,json:async()=>({error:"private"})},resultReply({read_only:false}),resultReply(),
  ];
  const app=backupFixture(async()=>responses.shift());
  app.select();
  for(const expected of [/校验值/,/重试/,/重试/,/预检通过/]){
    await app.check.listeners.click();
    assert.match(app.status.textContent,expected);
    assert.doesNotMatch(app.status.textContent,/private/);
    assert.equal(app.check.disabled,false);
  }
});

test("a delayed response cannot download under another account or after detaching the card",async()=>{
  for(const change of ["account","disconnect","timeout"]){
    let finish,signal;
    const app=backupFixture((url,options)=>{signal=options.signal;return new Promise(resolve=>{finish=resolve;});});
    const task=app.download.listeners.click();
    if(change==="disconnect") app.card.disconnectedCallback();
    if(change==="account"){app.hass.user.id="second";app.card.hass=app.hass;}
    if(change==="timeout") app.timers.get(120000)();
    assert.equal(signal.aborted,true);
    await task;
    finish(zipReply());await Promise.resolve();
    assert.equal(app.created.length,0);
    if(change==="timeout") assert.match(app.status.textContent,/已超时/);
    else assert.equal(app.status.textContent,"");
  }
});

for (const narrow of [false,true]) {
  test("preflight separates device numbers from conflicts without adding an import action, narrow="+narrow,async()=>{
    const app=backupFixture(async()=>resultReply({status:"blocked",same:1,changed:3,device_id_only:2,
      warnings:2,errors:1,identity_conflicts:1,same_images:9,new_images:2,image_conflicts:1}),narrow);
    app.select();
    await app.check.listeners.click();
    assert.match(app.summary.textContent,/内容变化 3.*\n变化中有 2 条仅 HA 内部设备编号不同/);
    assert.match(app.summary.textContent,/编号或归属冲突 1 条/);
    assert.match(app.summary.textContent,/暂存 2 · 相同 9 · 待补 2/);
    assert.match(app.status.textContent,/阻断问题.*未写入/);
    assert.doesNotMatch(app.card.content.innerHTML,/执行恢复<|开始恢复</);
  });
}

test("preflight rejects inconsistent device or image totals and accepts b9 replies",async()=>{
  const replies=[
    {device_id_only:1,warnings:1,status:"review"}, {device_id_only:-1}, {identity_conflicts:1},
    {same_images:11}, {same_images:12,identity_conflicts:0},
  ];
  const app=backupFixture(async()=>resultReply(replies.shift()));
  app.select();
  for(let i=0;i<4;i++){
    await app.check.listeners.click();
    assert.match(app.status.textContent,/请求未完成/);
    assert.equal(app.summary.textContent,"");
  }
  await app.check.listeners.click();
  assert.match(app.status.textContent,/预检通过/);
  assert.match(app.summary.textContent,/暂存 2 · 相同 12/);
  assert.doesNotMatch(app.summary.textContent,/内部设备编号|归属冲突/);
});

const planRevision="a".repeat(64);
function selectionReply(patch={}) {
  const rows=Array.from({length:12},(_,i)=>({
    record:i+1,title:i===0?"<img onerror=alert(1)>":"演练"+(i+1),kind:"设备",disabled:i===11,
    images:2,sources:"耗材 1",warnings:0,reasons:i===1?["图片涉及暂存批次"]:[],
  }));
  return resultReply({
    counts:{records:14,accessories:0,consumables:0,payments:0,charges:0,adjustments:0,repairs:0,images:6,trash_images:2},
    same:1,changed:1,new:12,current_only:1,status:"blocked",errors:1,
    new_images:4,same_images:4,selection:{revision:planRevision,rows,selected:[],limit:100,new_images:0,same_images:0,...patch},
  });
}

function toggleRow(app,index,on=true){
  const box=app.get("backup-rows").children[index].children[0];
  box.checked=on;
  box.listeners.change();
  return box;
}

for(const narrow of [false,true]){
  test("missing records keep selections across pages and recheck the same file, narrow="+narrow,async()=>{
    const calls=[];
    const app=backupFixture(async(url,options)=>{
      calls.push({url,...options});
      return calls.length===1 ? selectionReply() : selectionReply({selected:[1,12],new_images:1,same_images:1});
    },narrow);
    const get=app.get,run=get("backup-recheck"),rows=get("backup-rows"),state=get("backup-chosen");
    app.select();
    await app.check.listeners.click();
    assert.equal(calls[0].headers["X-HomeAsset-Select"],"list");
    assert.equal(calls[0].headers["X-HomeAsset-Revision"],undefined);
    assert.match(get("backup-available").textContent,/12 条，可选 11 条.*3 条记录全部保留/);
    assert.equal(rows.children.length,10);
    assert.equal(run.disabled,true);
    const label=rows.children[0].children[1].children[0];
    assert.match(label.textContent,/<img onerror=alert\(1\)>/);
    assert.equal(label.innerHTML,undefined);
    assert.match(rows.children[0].children[1].children[1].textContent,/耗材 1 · 依赖 2 个图片文件/);
    assert.equal(rows.children[1].children[0].disabled,true);
    assert.match(rows.children[1].children[1].children[1].textContent,/图片涉及暂存批次/);
    get("backup-more").listeners.click();
    assert.equal(rows.children.length,12);
    assert.equal(get("backup-more").hidden,true);
    assert.match(rows.children[11].children[1].children[0].textContent,/已停用/);
    toggleRow(app,11);
    toggleRow(app,0);
    assert.match(state.textContent,/已选 2 条/);
    assert.equal(run.disabled,false);
    app.card.hass=app.hass;
    assert.equal(calls.length,1);
    const pending=run.listeners.click();
    assert.equal(run.disabled,true);
    await run.listeners.click();
    await pending;
    assert.equal(calls.length,2);
    const check=calls[1];
    assert.equal(check.url,"/api/device_companion/backup");
    assert.equal(check.method,"POST");
    assert.equal(check.body,app.file.files[0]);
    assert.equal(check.headers["X-HomeAsset-Select"],"1,12");
    assert.equal(check.headers["X-HomeAsset-Revision"],planRevision);
    assert.equal(rows.children[11].children[0].checked,true);
    assert.match(state.textContent,/已复核所选 2 条.*待补 1 个.*可复用 1 个.*未执行恢复/);
    toggleRow(app,0,false);
    assert.match(state.textContent,/已选 1 条/);
    assert.doesNotMatch(state.textContent,/已复核/);
    app.select();
    assert.equal(get("backup-pick").hidden,true);
    assert.equal(rows.children.length,0);
    assert.equal(run.disabled,true);
    assert.equal(app.downloads.length,0);
  });
}

test("failed, stale, mismatched and legacy rechecks cannot confirm a selection",async()=>{
  for(const response of [
    {ok:false,status:409,json:async()=>({error:"selection_changed",detail:"private"})},
    {ok:false,status:409,json:async()=>({error:"selection_blocked"})},
    selectionReply({selected:[2]}),selectionReply({selected:[1],revision:"b".repeat(64)}),
    selectionReply({selected:[1],new_images:8}),resultReply(),
  ]){
    let pending=selectionReply();
    const app=backupFixture(async()=>pending);
    app.select();
    await app.check.listeners.click();
    toggleRow(app,0);
    pending=response;
    await app.get("backup-recheck").listeners.click();
    assert.equal(app.get("backup-pick").hidden,true);
    assert.equal(app.get("backup-rows").children.length,0);
    assert.doesNotMatch(app.status.textContent,/private|通过|已复核/);
    assert.match(app.status.textContent,/重新预检|请求未完成/);
  }
});

test("file, account and disconnect abort a pending selection without showing stale names",async()=>{
  for(const change of ["file","user","disconnect"]){
    let done,signal,first=true;
    const app=backupFixture(async(url,options)=>{
      if(first){first=false;return selectionReply();}
      signal=options.signal;
      return new Promise(resolve=>{done=resolve;});
    });
    app.select();
    await app.check.listeners.click();
    toggleRow(app,0);
    const task=app.get("backup-recheck").listeners.click();
    if(change==="file") app.select();
    if(change==="user") app.card.hass={...app.hass,user:{id:"other",is_admin:true}};
    if(change==="disconnect") app.card.disconnectedCallback();
    assert.equal(signal.aborted,true);
    done(selectionReply({selected:[1]}));
    await task;
    assert.equal(app.get("backup-pick").hidden,true);
    assert.equal(app.get("backup-rows").children.length,0);
    assert.equal(app.get("backup-chosen").textContent,"");
  }
});

test("selection honors the server limit and rejects inconsistent rows",async()=>{
  let reply=selectionReply({limit:1});
  const app=backupFixture(async()=>reply);
  app.select();
  await app.check.listeners.click();
  toggleRow(app,0);
  assert.equal(toggleRow(app,2).checked,false);
  assert.match(app.get("backup-chosen").textContent,/最多复核 1 条/);
  const data=await selectionReply().json();
  data.selection.rows[1].record=1;
  reply={ok:true,json:async()=>data};
  await app.check.listeners.click();
  assert.match(app.status.textContent,/请求未完成/);
  assert.equal(app.get("backup-pick").hidden,true);
});

const samples = require("./fixtures/restore-scenarios.json");
const reply = (body,status=200) => ({status,ok:status===200,json:async()=>structuredClone(body)});
async function toggleBackup(app,open=true) {
  app.panel.open=open;
  await app.panel.listeners.toggle();
}

for(const narrow of [false,true]) {
  test(`read-only HA task reports render in the ${narrow?"narrow":"original"} summary`, async()=>{
    const calls=[];
    let response;
    const app=backupFixture(async(url,opt)=>{calls.push([url,opt]);return reply(response);},narrow);
    const get=id=>app.get("tasks-"+id);
    const cases={
      applying:"正在补回",applied:"补回已核对",interrupted:"补回中断",
      rollback_interrupted:"撤回中断",reverting:"正在撤回",reverted:"撤回已完成",
      review:"需要人工核对",absent:"撤回已完成",unconfirmed:"补回中断",
      second:"补回已核对",shared:"需要人工核对",reappeared:"需要人工核对",
    };
    assert.equal(calls.length,0);
    for (const [key,report] of Object.entries(samples)) {
      response=report;
      app.panel.open=true;
      await app.card._backup.tasks.load(report.task.number);
      assert.equal(get("box").hidden,false,key);
      assert.equal(get("title").textContent,cases[key],key);
      assert.equal(get("rows").children.length,report.task.total);
      assert.equal(get("bar").children.reduce((sum,s)=>sum+s.style.flexGrow,0),report.task.total);
      const [url,opt]=calls.at(-1);
      assert.equal(url,"/api/device_companion/restore_tasks?number="+report.task.number);
      assert.equal(opt.method,"GET");
      assert.equal(opt.cache,"no-store");
      assert.equal(opt.body,undefined);
      if(key==="review") {
        assert.match(get("rows").children[0].children[2].textContent,/整组/);
        assert.match(get("rows").children[2].children[2].textContent,/后续编辑/);
        assert.match(get("rows").children[3].children[2].textContent,/不能确认已删除/);
      }
      if(key==="unconfirmed") assert.match(get("rows").children[0].children[2].textContent,/回执/);
      if(key==="absent") assert.deepEqual(get("counts").children.map(n=>n.textContent),["已撤回 3","未找到 1"]);
      if(key==="applying") assert.equal(get("counts").children[0].textContent,"已保存待核对 3");
      if(key==="reverting") assert.equal(get("counts").children[0].textContent,"待撤回 2");
    }
    assert.equal(calls.length,Object.keys(cases).length);
    assert.equal(app.status.textContent,"");
    assert.equal(app.downloads.length,0);
  });
}

test("active progress polls only while open and leaves the selected ZIP and step filter alone",async()=>{
  let calls=0;
  const app=backupFixture(async()=>reply(calls++?samples.applied:samples.applying));
  app.select();
  await toggleBackup(app);
  const filter=app.get("tasks-filter");
  filter.value="created";
  filter.listeners.change();
  assert.equal(app.get("tasks-rows").children.length,3);
  app.card.hass=app.hass;
  assert.equal(calls,1);
  await app.timers.get(3000)();
  assert.equal(filter.value,"");
  assert.equal(app.get("tasks-title").textContent,"补回已核对");
  assert.equal(app.timers.size,0);
  assert.equal(app.file.files[0].name,"my-file.zip");
  assert.equal(app.check.disabled,false);
  await toggleBackup(app,false);
  assert.equal(app.get("tasks-box").hidden,true);
  assert.equal(app.get("tasks-rows").children.length,0);
});

test("task navigation distinguishes previous ownership and caps long lists",async()=>{
  const many=structuredClone(samples.applied);
  many.task.steps=Array.from({length:20},()=>many.task.steps[4]);
  many.task.total=20;
  const calls=[];
  const app=backupFixture(async url=>{
    calls.push(url);
    return reply([samples.second,samples.shared,samples.second,many][calls.length-1]);
  });
  await toggleBackup(app);
  const get=k=>app.get("tasks-"+k);
  assert.equal(get("next").disabled,true);
  await get("prev").listeners.click();
  assert.equal(get("prev").disabled,true);
  assert.match(get("label").textContent,/1 \/ 2/);
  await get("next").listeners.click();
  assert.match(calls[2],/number=2$/);
  await toggleBackup(app,false);
  await toggleBackup(app);
  assert.equal(get("rows").children.length,8);
  get("more").listeners.click();
  assert.equal(get("rows").children.length,16);
  get("more").listeners.click();
  assert.equal(get("rows").children.length,20);
  assert.equal(get("more").hidden,true);
});

test("read-only task panel rejects invalid or stale results and never exposes server text",async()=>{
  const invalid=[
    {read_only:false},{jobs:0},{task:null},
    ...[{direction:"rollback"},{number:0},{phase:"__proto__"},{total:0},{total:999},
        {phase:"review"},{total:1,steps:[{kind:"record",state:"released",reason:null}]},
        {phase:"review",total:1,steps:[{kind:"record",state:"protected",reason:"secret-filename"}]},
        {phase:"interrupted",total:1,steps:[{kind:"record",state:"writing",reason:null}]}]
      .map(changes=>({task:{...samples.applied.task,...changes}})),
  ];
  let response=reply(samples.applied);
  const app=backupFixture(async()=>response);
  const get=k=>app.get("tasks-"+k);
  for(const update of invalid){
    response=reply({...samples.applied,...update});
    await toggleBackup(app);
    assert.match(get("title").textContent,/暂时无法核对/);
    assert.equal(get("rows").children.length,0);
    assert.equal(get("body").hidden,true);
    assert.doesNotMatch(get("hint").textContent,/secret/);
  }
  for(const status of [401,403,404]){
    response=reply({error:"secret"},status);
    await toggleBackup(app);
    assert.equal(get("box").hidden,true);
  }
  response=reply({read_only:true,jobs:0,task:null});
  await toggleBackup(app);
  assert.equal(get("box").hidden,true);
  response=reply(samples.applied);
  await toggleBackup(app);
  assert.equal(get("box").hidden,false);
  assert.equal(get("body").hidden,false);
});

test("late task responses cannot cross admin sessions, detaches, timeout or collapse",async()=>{
  for(const action of ["account","demote","close","detach","timeout"]){
    let resolve,signal;
    const app=backupFixture(async(u,opt)=>{signal=opt.signal;return new Promise(done=>{resolve=done;});});
    const request=toggleBackup(app);
    if(action==="account") app.card.hass={...app.hass,user:{id:"new",is_admin:true}};
    if(action==="demote") app.card.hass={...app.hass,user:{id:"reader",is_admin:false}};
    if(action==="close") await toggleBackup(app,false);
    if(action==="detach") app.card.disconnectedCallback();
    if(action==="timeout") app.timers.get(15000)();
    await request;
    assert.equal(signal.aborted,true);
    resolve(reply(samples.review));
    await Promise.resolve();
    assert.equal(app.get("tasks-rows").children.length,0);
    assert.equal(app.get("tasks-box").hidden,action!=="timeout");
    assert.equal(app.timers.size,0);
  }
});

test("tiny category proportions do not become zero and normal values keep exact cents",()=>{
  const {registry,Element}=runtime();
  const card=new (registry.get("device-companion-summary-card"))(),nodes=new Map();
  card.content={getElementById:key=>{if(!nodes.has(key)) nodes.set(key,new Element());return nodes.get(key);}};
  card.setConfig({});
  const entry=(category,net_investment)=>({attributes:{integration_domain:"device_companion",category,net_investment}});
  card.hass={states:{"sensor.a":entry("数码产品",10000),"sensor.b":entry("constructor",.01)}};
  const [a,b]=nodes.get("category-container").children;
  assert.match(a.children[0].children[0].children[0].textContent,/>99\.9%/);
  assert.match(b.children[0].children[0].children[0].textContent,/<0\.1%/);
  assert.equal(b.children[1].children[0].style.backgroundColor,"#C4A484");
  assert.equal(nodes.get("total-net").textContent,"￥10000.01");
});

const todoState = (attrs={},state="1") => ({state,attributes:{
  integration_domain:"device_companion",kind:"asset",friendly_name:"净水器",today:"2028-02-28",status:"active",...attrs,
}});
const subscription = (date,days,patch={}) => todoState({kind:"service",friendly_name:"家庭云盘",
  expiration_date:date,service_remain_days:days,...patch});
const warranty = (expires_on,days_left,status) => ({expires_on,days_left,status,reminders:false});
function todoFixture(states, narrow=false, config={}) {
  const calls=[];
  const app=backupFixture((...args)=>calls.push(args),narrow);
  app.card.isConnected=true;
  app.card.setConfig(config);
  const update=(next,account="member")=>{
    app.card.hass={...app.hass,states:next,user:{id:account,is_admin:false},callService:(...args)=>calls.push(args)};
  };
  update(states);
  const panel=app.get("todo-panel"), list=app.get("todo-list"), todo=app.card._todos;
  return {...app,calls,update,panel,list,todo,rows:()=>Array.from(todo.rows),
    choose:type=>todo.filters.get(type).listeners.click()};
}

test("subscription calendar uses HA today, including leap day, the seventh day and expiry day, even without amounts",()=>{
  const due=subscription("2028-02-28",0,{service_phase:"due_today"});
  const legacy=subscription("2028-02-29","未知",{kind:undefined,category:"虚拟服务",integration_domain:undefined,daily_base:0});
  const states={
    "sensor.leap":legacy, "sensor.last":subscription("2028-03-06",7,{service_phase:"expiring"}),
    "sensor.today":due, "sensor.later":subscription("2028-03-07",8),
    "sensor.expired":subscription("2028-02-27",0), "sensor.no_date":subscription("",0),
    "sensor.forever":subscription("永久",0), "sensor.wrong":subscription("2028-02-30",2),
    "sensor.off":subscription("2028-02-28",0,{stored_status:"canceled"}),
    "sensor.fixed":subscription("2028-02-28",0,{service_phase:"permanent"}),
    "sensor.expired_phase":subscription("2028-02-28",0,{service_phase:"expired"}),
    "sensor.unknown":subscription("2028-02-28",null,{today:undefined}),
  };
  const before=JSON.stringify(states);
  const app=todoFixture(states);
  assert.deepEqual(app.rows().map(r=>[r.entity,r.status]),[
    ["sensor.today","今日到期"],["sensor.leap","1 天后到期"],["sensor.last","7 天后到期"]]);
  assert.equal(JSON.stringify(states),before);
  for(const days of ["",null,false,true,undefined,-1,8,0.5,"未知"]){
    app.update({"sensor.legacy":subscription("2028-02-29",days,{today:undefined})});
    assert.equal(app.panel.hidden,true);
  }
  app.update({"sensor.legacy":subscription("2028-02-29","1",{today:undefined})});
  assert.equal(app.rows()[0].days,1);
  assert.deepEqual(app.calls,[]);
});

test("main and accessory warranty include the last covered day and 30-day boundary, excluding hidden and retired rows",()=>{
  const today=warranty("2028-02-28",0,"due_today"), end=warranty("2028-03-29",30,"expiring");
  const data={status:"idle",warranty:end,consumables_list:[{id:"empty",percent:0}],
    accessories_list:[null,{}, {id:"",warranty:today},{id:"a",name:"配件",warranty:today},
      {id:"dup",name:"重复",warranty:today},{id:"dup",name:"重复",warranty:end},{id:"b",name:"配件",warranty:end},
      {id:"c",is_retired:true,warranty:today},{id:"d",status:"lost",warranty:end},
      {id:"private",warranty:today},{id:"private",show_on_card:false},
      {id:"past",warranty:warranty("2028-02-27",-1,"expired")},
      {id:"far",warranty:warranty("2028-03-30",31,"covered")}]};
  const app=todoFixture({"sensor.main":todoState(data)});
  assert.deepEqual(app.rows().map(r=>[r.child,r.days]),[["a",0],["",30],["b",30]]);
  for (const patch of [{is_terminal:true},{is_retired:true},{is_active:false},{kind:"event"},{is_event:true},{kind:"memorial"},
      ...["sold","archived","scrapped","lost","gifted","expired","canceled"].map(status=>({status}))]){
    app.update({"sensor.main":todoState({...data,...patch})});
    assert.equal(app.panel.hidden,true);
  }
});

test("readings, waiting reset, manual cycles and low thresholds produce mutually exclusive actions",()=>{
  const supplies=[
    {id:"zero",percent:0,low_reminder:{status:"empty"}},
    {id:"normal",percent:10,low_reminder:{status:"normal"}},
    {id:"emptyOnly",percent:1,low_reminder:{status:"normal",threshold:0}},
    {id:"low",percent:25,low_reminder:{status:"low",threshold:25}},
    {id:"offline",percent:0,tracking_available:false,is_smart:true,source_state:"PRIVATE",replacement_due:true},
    {id:"cycle",percent:null,tracking_available:false,is_smart:false},
    {id:"invalid",percent:101,is_smart:true},
    {id:"waiting",percent:0,is_smart:true,low_reminder:{status:"waiting"}},
    {id:"legacy",percent:"10"},{id:"ok",percent:10.01},
    {id:"hidden",show_on_card:false,percent:0},{id:"hidden",percent:0},
    {id:"twins",percent:3},{id:"twins",percent:0},
    {id:"paused",percent:0,replacement_due:false},
    ...[null,undefined,"",false,true,{},-1].map((percent,i)=>({id:"bad"+i,percent})),null,"",{}
  ];
  const states={"sensor.r":todoState({consumables_list:supplies})},before=JSON.stringify(states);
  const app=todoFixture(states);
  const rows=app.rows();
  assert.deepEqual(rows.filter(r=>r.type==="supply").map(r=>r.child),["zero","legacy","low"]);
  assert.deepEqual(rows.filter(r=>r.type==="reading").map(r=>r.child),["cycle","invalid","offline","waiting"]);
  assert.equal(rows[0].status,"已耗尽");
  assert.equal(rows[1].status,"核对启用日和周期");
  assert.equal(rows.at(-1).status,"已换新，等待复位");
  assert.equal(JSON.stringify(states),before);
  assert.doesNotMatch(JSON.stringify(rows),/PRIVATE/);
  for(const state of ["unknown","unavailable"]){
    app.update({"sensor.r":todoState({consumables_list:supplies,warranty:warranty("2028-02-28",0,"due_today")},state)});
    assert.deepEqual(app.rows().map(r=>r.status),["实体不可用"]);
  }
  app.update({"sensor.r":todoState({consumables_list:"bad",accessories_list:{}})});
  assert.equal(app.list.children.length,0);
});

for(const narrow of [false,true]){
  test("todo inclusion, filtering, focus, pagination and automatic clearing, narrow="+narrow,()=>{
    const name="<img src=x onerror=bad()>";
    const low=todoState({consumables_list:Array.from({length:7},(_,i)=>({id:"id"+i,percent:1,name}))});
    const states={"sensor.a":low,"sensor.hidden":low,"sensor.b":low,"sensor.cloud":subscription("2028-02-29",1),
      "light.non":low,"sensor.foreign":{attributes:{consumables_list:low.attributes.consumables_list}}};
    const config={include_entities:["sensor.a","sensor.hidden","sensor.cloud","light.non","sensor.foreign","sensor.missing"],
      exclude_entities:["sensor.hidden"]};
    const app=todoFixture(states,narrow,config);
    assert.equal(app.panel.hidden,false);
    assert.equal(app.panel.open,false);
    assert.equal(app.get("backup-panel").hidden,true);
    assert.equal(app.get("todo-count").textContent,"8");
    assert.equal(app.get("todo-filters").hidden,false);
    assert.equal(app.todo.filters.get("supply").textContent,"耗材 7");
    const [first]=app.list.children;
    assert.equal(app.list.children.length,5);
    assert.equal(first.children[1].children[0].textContent,name);
    assert.equal(first.children[1].children[0].innerHTML,undefined);
    assert.equal(first.attributes["aria-haspopup"],"dialog");
    app.panel.open=true;
    app.update({...states,"sensor.other":{}});
    assert.equal(app.list.children[0],first);
    app.get("todo-more").listeners.click();
    assert.equal(app.list.children.length,8);
    assert.equal(app.get("todo-more").hidden,true);
    assert.equal(app.list.children[5].focused,true);
    app.choose("service");
    assert.equal(app.todo.filters.get("service").attributes["aria-pressed"],"true");
    assert.equal(app.list.children.length,1);
    app.update({"sensor.a":low});
    assert.equal(app.todo.group,"all");
    assert.equal(app.get("todo-filters").hidden,true);
    assert.equal(app.panel.open,true);
    app.update({});
    assert.equal(app.panel.hidden,true);
    assert.equal(app.panel.open,false);
    assert.equal(app.list.children.length,0);
    assert.equal(app.get("todo-preview").textContent,"");
    app.card.setConfig({...config,show_todos:false});
    app.update(states);
    assert.equal(app.panel.hidden,true);
    app.card.setConfig(config);
    assert.equal(app.panel.hidden,false);
    assert.deepEqual(app.calls,[]);
  });
}

const pendingTodo={"sensor.a":todoState({consumables_list:[{id:"c",name:"前置滤芯",percent:3}]})};
function mockDetails(app) {
  const original=app.context.document.createElement;
  const created=[];
  for (const tag of ["device-companion-detail-dialog","device-companion-card"]) app.registry.set(tag,class {});
  app.context.document.createElement=tag=>{
    if (tag==="device-companion-card") {
      const card={setConfig(config){this.config=config},revealTodo(...args){this.target=args}};
      created.push(card);
      return card;
    }
    if (tag==="device-companion-detail-dialog") return {
      show(owner,card,name,focus){Object.assign(this,{owner,card,name,focus})},
      close(force){this.force=force;this.owner._dialog=null},syncTheme(owner){this.theme=owner},setTitle(name){this.name=name},
    };
    return original(tag);
  };
  return created;
}

test("summary alone lazy loads the versioned dialog, falls back to HA on failure and never submits a service",async()=>{
  const version=JSON.parse(fs.readFileSync(path.join(__dirname,"../custom_components/device_companion/manifest.json"))).version;
  assert.ok(source.includes('await import("./device-companion-compact-card.js?v='+version+'")'));
  const app=todoFixture(pendingTodo);
  app.todo.loadDetail=async()=>{throw Error("missing module")};
  await app.list.children[0].listeners.click();
  assert.equal(app.card.lastEvent.type,"hass-more-info");
  assert.equal(app.card.lastEvent.detail.entityId,"sensor.a");
  assert.equal(app.card.lastEvent.composed,true);
  assert.deepEqual(app.calls,[]);
});

test("detail entry is single, focuses the chosen target and stays current after the issue clears",async()=>{
  const app=todoFixture(pendingTodo,true);
  const created=mockDetails(app);
  const row=app.list.children[0];
  await Promise.all([row.listeners.click(),row.listeners.click()]);
  const dialog=app.card._dialog;
  assert.equal(created.length,1);
  assert.equal(dialog.name,"净水器");
  assert.equal(dialog.card.config.entity,"sensor.a");
  assert.deepEqual(dialog.card.target,["supply","c"]);
  assert.equal(dialog.focus(),row);
  const more={"sensor.a":pendingTodo["sensor.a"],"sensor.cloud":subscription("2028-02-28",0)};
  app.update(more);
  assert.notEqual(dialog.focus(),row);
  assert.equal(dialog.focus().todoKey,row.todoKey);
  app.update({"sensor.cloud":more["sensor.cloud"],"sensor.a":todoState()});
  assert.equal(dialog.focus(),app.get("todo-summary"));
  const resolved={"sensor.a":todoState()};
  app.update(resolved);
  assert.equal(dialog.focus(),app.get("card-title"));
  assert.equal(dialog.card.hass.states,resolved);
  assert.equal(dialog.theme,app.card);
  assert.equal(app.card._dialog,dialog);
  app.update({});
  assert.equal(app.card._dialog,null);
  assert.equal(dialog.force,true);
  assert.deepEqual(app.calls,[]);
});

for (const stage of ["loading","open"]) {
  test("no stale todo details after removal, filtering, account switch or detach while "+stage,async()=>{
    for (const revoke of [a=>a.update({}), a=>a.card.setConfig({exclude_entities:["sensor.a"]}),
      a=>a.card.setConfig({include_entities:["sensor.b"]}), a=>a.card.setConfig({show_todos:false}),
      a=>a.update(pendingTodo,"new-user"), a=>{a.card.hass=null}, a=>a.card.disconnectedCallback()]) {
      const app=todoFixture(pendingTodo);
      const created=mockDetails(app);
      let resolve;
      if (stage==="loading") app.todo.loadDetail=()=>new Promise(done=>{resolve=done});
      const opening=app.list.children[0].listeners.click();
      if(stage==="open") await opening;
      revoke(app);
      resolve?.();
      await opening;
      assert.equal(created.length,stage==="loading"?0:1);
      assert.ok(!app.card._dialog);
      assert.equal(app.todo.pending,null);
      assert.ok(!app.card.lastEvent);
      assert.deepEqual(app.calls,[]);
    }
  });
}

test("todo editor defaults to enabled without rewriting existing card filters",()=>{
  const {registry}=runtime();
  const editor=new (registry.get("device-companion-summary-editor"))();
  const config={title:"家庭",exclude_entities:["sensor.private"]};
  editor.setConfig(config);
  editor.hass={states:{}};
  const form=editor.shadowRoot.children[1];
  assert.equal(form.data.show_todos,true);
  assert.ok(form.schema.some(x=>x.name==="show_todos" && x.selector.boolean));
  form.listeners["value-changed"]({detail:{value:{show_todos:false}}});
  assert.equal(editor.lastEvent.detail.config.show_todos,false);
  assert.deepEqual(editor.lastEvent.detail.config.exclude_entities,config.exclude_entities);
  assert.equal(config.show_todos,undefined);
});

test("a manual cycle reports remaining days and distinguishes a due date from measured depletion",()=>{
  const app=todoFixture({"sensor.water":todoState({consumables_list:[
    {id:"a",is_smart:false,remain:"0 天",percent:0,low_reminder:{status:"empty"}},
    {id:"b",is_smart:false,remain:"1 天",percent:0.01,low_reminder:{status:"low"}},
    {id:"c",is_smart:false,remain:"stored private text",percent:7,low_reminder:{status:"low"}},
    {id:"d",is_smart:true,remain:"0 天",percent:0,low_reminder:{status:"empty"}},
  ]})});
  assert.deepEqual(app.rows().map(r=>r.status),["更换周期已到","已耗尽","剩余 1 天","剩余 7%"]);
});

const browserState = (name,category,net_investment,patch={},state="10") => todoState({
  friendly_name:name,category,net_investment,total_recovery:0,total_consumable_cost:0,
  current_monthly_cost:0,historical_monthly_cost:0,total_saved_value:0,...patch,
},state);
function assetSamples() {
  return {
    "sensor.mac":browserState("书房 Mac mini","数码产品",100),
    "sensor.mac_2":browserState("书房 Mac mini","数码产品",0,{status:"idle"}),
    "sensor.sold":browserState("客厅电视","数码产品",-20,{status:"sold"}),
    "sensor.price":browserState("平板","数码产品",null),
    "sensor.water":browserState("饮水机","生活家电",300,{consumables_list:[{id:"ro",name:"隐藏滤芯",show_on_card:false,percent:3}]}),
    "sensor.perk":browserState("云盘","虚拟服务",0,{kind:"service"}),
    "sensor.event":browserState("搬家纪念日","纪念事件",999,{kind:"event"}),
    "sensor.camera":browserState("旧相机","纪念珍藏",20,{kind:"memorial"},"unavailable"),
  };
}
function assetFixture(states=assetSamples(),narrow=false,config={}) {
  const app=todoFixture(states,narrow,config), get=app.get, assets=app.card._assets;
  const query=get("asset-query"),select=get("asset-category");
  return {...app,assets,query,select,results:get("asset-list"),toggle:get("asset-toggle"),
    panel:get("asset-panel"),status:get("asset-status"),
    category:name=>get("category-container").children.find(node=>node.assetCategory===name),
    search:value=>{query.value=value;query.listeners.input()},
    choose:value=>{select.value=value;select.listeners.change()},
    keys:()=>Array.from(assets.rows,r=>r.entity),
    reveal:()=>get("asset-toggle").listeners.click()};
}
for(const narrow of [false,true]){
  test("category drills into all available rows without changing positive shares, totals or notices, narrow="+narrow,()=>{
    const states=assetSamples(), before=JSON.stringify(states),app=assetFixture(states,narrow);
    const get=app.get,chart=get("category-container");
    const totals=()=>["total-net","sub-main","scan-info","summary-notice","historical-monthly","current-monthly"]
      .map(id=>get(id).textContent);
    const original=totals();
    assert.equal(app.panel.hidden,true);
    assert.equal(app.results.children.length,0);
    assert.equal(get("total-net").textContent,"￥400.00");
    assert.equal(chart.children.length,3);
    const digital=app.category("数码产品");
    assert.equal(digital.type,"button");
    assert.equal(digital.children[0].children[1].textContent,"￥100.00");
    assert.match(digital.children[0].children[0].children[0].textContent,/4项.*1 项计入.*23.8%/);
    digital.listeners.click();
    assert.equal(app.select.value,"数码产品");
    assert.equal(app.toggle.attributes["aria-expanded"],"true");
    assert.equal(app.select.focused,true);
    assert.ok(!app.query.focused);
    assert.equal(app.status.textContent,"4 项记录 · 1 项计入分类占比");
    const byId=Object.fromEntries(Array.from(app.assets.rows,r=>[r.entity,r]));
    assert.equal(byId["sensor.mac"].amount,"￥100.00");
    assert.equal(byId["sensor.mac_2"].amount,"￥0.00");
    assert.equal(byId["sensor.mac_2"].status,"闲置持有");
    assert.equal(byId["sensor.sold"].amount,"￥-20.00");
    assert.equal(byId["sensor.price"].amount,"金额待核对");
    app.search("ＭｉＮｉ　书房");
    assert.deepEqual(app.keys(),["sensor.mac","sensor.mac_2"]);
    assert.ok(app.results.children[1].children[1].children[1].textContent.includes("sensor.mac_2"));
    app.search("饮水");assert.match(app.status.textContent,/没有匹配/);
    assert.equal(app.results.children.length,0);
    app.choose("");assert.deepEqual(app.keys(),["sensor.water"]);
    app.search("隐藏滤芯"); assert.equal(app.results.children.length,0);
    app.search("");app.choose("虚拟服务");
    assert.equal(app.status.textContent,"1 项记录 · 0 项计入分类占比");
    app.choose("纪念事件");assert.equal(app.assets.rows[0].amount,"不计金额");
    app.choose("纪念珍藏");assert.equal(app.assets.rows[0].status,"离线 · 保留值");
    get("asset-reset").listeners.click();
    assert.equal(app.select.value,"");assert.equal(app.query.value,"");
    assert.equal(app.status.textContent,"8 项记录 · 3 项计入分类占比");
    assert.deepEqual(totals(),original);
    assert.equal(chart.children.find(node=>node.assetCategory==="数码产品"),digital);
    app.reveal();
    assert.equal(app.panel.hidden,true);
    assert.equal(digital.focused,true);
    assert.equal(app.select.children.length,0);
    assert.deepEqual(app.calls,[]);
    assert.equal(JSON.stringify(states),before);
  });

  test("asset search obeys the same include and exclude scope, excludes hidden child names and absent entities, narrow="+narrow,()=>{
    const states=assetSamples();
    const visible={"sensor.water":states["sensor.water"],"sensor.event":states["sensor.event"]};
    Object.assign(states,{"light.bad":states["sensor.mac"],"sensor.child":{attributes:{category:"数码产品",friendly_name:"子项"}},
      "sensor.other":{state:"1",attributes:{friendly_name:"普通传感器"}}});
    const config={include_entities:[...Object.keys(visible),"sensor.mac","sensor.child","sensor.other","light.bad","sensor.missing"],
      exclude_entities:["sensor.mac"],show_todos:false};
    const app=assetFixture(states,narrow,config);
    app.reveal();assert.equal(app.query.focused,true);
    assert.deepEqual(app.keys().sort(),Object.keys(visible).sort());
    assert.equal(app.select.children.length,3);
    assert.ok(!JSON.stringify(app.assets.records).includes("隐藏滤芯"));
    app.search("书房");assert.deepEqual(app.keys(),[]);
    app.update({});
    assert.deepEqual(app.keys(),[]);
    assert.match(app.status.textContent,/暂无可查看/);
    app.update(states);
    assert.equal(app.query.value,"书房");
    app.card.setConfig({...config,show_asset_search:false});
    assert.equal(app.toggle.hidden,true);
    assert.equal(app.panel.hidden,true);
    assert.equal(app.assets.records.length,0);
    assert.equal(app.query.value,"");
    assert.equal(app.get("category-container").children[0].listeners.click,undefined);
    assert.equal(app.get("total-net").textContent,"￥300.00");
    app.card.setConfig(config);
    assert.equal(app.panel.hidden,true);assert.equal(app.toggle.hidden,false);
    app.reveal();assert.equal(app.keys().length,2);
    assert.deepEqual(app.calls,[]);
  });
}

test("legacy records, missing values, long names, reserved category names and punctuation are plain searchable text",()=>{
  const name='<svg onload=alert(1)>超长设备'.repeat(12);
  const app=assetFixture({
    "sensor.legacy":{attributes:{category:"__proto__",friendly_name:name,daily_base:2,total_price:"2.01",total_accessory_net:3,total_consumable_cost:4}},
    "sensor.no_name":browserState("",null,false),
    "sensor.unknown":browserState("测试","constructor",0.01,{},"unknown"),
    "sensor.unnamed":browserState(" 未知 ","",null),
  });
  app.category("__proto__").listeners.click();
  assert.equal(app.assets.rows[0].amount,"￥9.01");
  assert.equal(app.results.children[0].children[1].children[0].textContent,name);
  assert.equal(app.results.children[0].children[1].children[0].innerHTML,undefined);
  app.search("  <SVG   (1)>  ");assert.deepEqual(app.keys(),["sensor.legacy"]);
  app.search(".*");assert.deepEqual(app.keys(),[]);
  app.choose("其他类别");app.search("sensor.no_name");
  assert.equal(app.assets.rows[0].amount,"金额待核对");
  app.choose("constructor");app.search("");
  assert.equal(app.assets.rows[0].amount,"￥0.01");
  assert.equal(app.assets.rows[0].status,"离线 · 保留值");
});

test("search pages preserve keyboard position and do not disturb an active Chinese input session",()=>{
  const states=Object.fromEntries(Array.from({length:14},(_,i)=>["sensor.d"+i,browserState("传感器"+i,"设备",i)]));
  const app=assetFixture(states);
  app.reveal();
  assert.equal(app.keys().length,5);
  app.get("asset-more").listeners.click();
  assert.equal(app.keys().length,10);
  assert.equal(app.keys()[9],"sensor.d9");
  assert.equal(app.results.children[5].focused,true);
  const current=app.results.children[0], category=app.category("设备");
  app.update({...states,"sensor.any":{attributes:{}}});
  assert.equal(app.results.children[0],current);assert.equal(app.category("设备"),category);
  app.get("asset-more").listeners.click();
  assert.equal(app.keys().length,14);assert.equal(app.get("asset-more").hidden,true);
  app.search("传感器");
  assert.equal(app.keys().length,5);
  const escape=(isComposing=false)=>app.panel.listeners.keydown({key:"Escape",isComposing,preventDefault(){},stopPropagation(){}});
  escape(true);assert.equal(app.query.value,"传感器");
  escape();assert.equal(app.query.value,"");assert.equal(app.panel.hidden,false);
  escape();assert.equal(app.panel.hidden,true);assert.equal(app.toggle.focused,true);
});

test("same-name assets use entity IDs, live details update in place, and a rename keeps the search intact",async()=>{
  const states=assetSamples(), app=assetFixture(states);
  const created=mockDetails(app);
  app.category("数码产品").listeners.click();app.search("Mac");
  const second=app.results.children[1];
  await Promise.all([second.listeners.click(),app.results.children[0].listeners.click()]);
  const detail=app.card._dialog;
  assert.equal(created.length,1);
  assert.equal(detail.card.config.entity,"sensor.mac_2");
  assert.equal(detail.card.target,undefined);
  assert.equal(detail.focus(),second);
  const next={...states,"sensor.mac_2":browserState("卧室笔记本","数码产品",100)};
  app.update(next);
  assert.equal(app.card._dialog,detail);
  assert.equal(detail.card.hass.states,next);
  assert.equal(detail.name,"卧室笔记本");
  assert.equal(detail.focus(),app.status);
  assert.equal(app.query.value,"Mac");
  assert.deepEqual(app.keys(),["sensor.mac"]);
  app.card.setConfig({show_todos:false});
  assert.equal(app.card._dialog,detail);
  app.card.setConfig({exclude_entities:["sensor.mac_2"]});
  assert.equal(app.card._dialog,null);
  assert.equal(detail.force,true);
  assert.deepEqual(app.calls,[]);
});

test("selected categories temporarily losing all entries stay scoped and restore on reload",()=>{
  const states=assetSamples(), app=assetFixture(states);
  app.category("生活家电").listeners.click();
  app.search("饮水机");
  app.update({...states,"sensor.water":browserState("饮水机","其他类别",150)});
  assert.equal(app.select.value,"生活家电");
  assert.deepEqual(app.keys(),[]);
  assert.equal(app.category("生活家电"),undefined);
  app.update(states);
  assert.deepEqual(app.keys(),["sensor.water"]);
  app.card.disconnectedCallback();
  assert.equal(app.query.value,"");
  assert.equal(app.assets.records.length,0);
  app.card.connectedCallback();
  app.reveal();
  assert.equal(app.status.textContent,"8 项记录 · 3 项计入分类占比");
  app.search("客厅电视");app.update(states,"another-account");
  assert.equal(app.panel.hidden,true);
  assert.equal(app.query.value,"");
  assert.equal(app.results.children.length,0);
});

for(const phase of ["loading","open"]) {
  test("revoking an asset search target cancels "+phase+" details and clears private results",async()=>{
    for (const revoke of [a=>a.update({}), a=>a.card.setConfig({exclude_entities:["sensor.mac"]}),
      a=>a.card.setConfig({show_asset_search:false}), a=>a.update(assetSamples(),"someone-else"),
      a=>{a.card.hass=null}, a=>a.card.disconnectedCallback()]){
      const app=assetFixture();
      const created=mockDetails(app);
      let resolve;
      if(phase==="loading") app.assets.loadDetail=()=>new Promise(done=>{resolve=done});
      app.reveal();app.search("mac");
      const pending=app.results.children[0].listeners.click();
      if(phase==="open") await pending;
      revoke(app);
      resolve?.();await pending;
      assert.equal(created.length,phase==="open"?1:0);
      assert.ok(!app.card._dialog);
      assert.ok(!app.card._opening);
      assert.equal(app.assets.pending,null);
      assert.deepEqual(app.keys().filter(x=>x==="sensor.mac"),[]);
      assert.ok(!app.card.lastEvent);
      assert.deepEqual(app.calls,[]);
    }
  });
}

test("todo and asset search cannot race into two dialogs, including after a canceled cold import",async()=>{
  const app=assetFixture(pendingTodo);
  const created=mockDetails(app);
  let finish;
  app.assets.loadDetail=()=>new Promise(resolve=>{finish=resolve});
  app.reveal();
  const opening=app.results.children[0].listeners.click();
  await app.list.children[0].listeners.click();
  assert.equal(created.length,0);
  app.search("另一个设备");
  await app.list.children[0].listeners.click();
  const active=app.card._dialog;
  assert.equal(active.source,app.todo);
  finish();await opening;
  assert.equal(app.card._dialog,active);
  assert.equal(created.length,1);
  app.card.setConfig({show_asset_search:false});
  assert.equal(app.card._dialog,active);
  assert.deepEqual(app.calls,[]);
});

test("unavailable detail module requests the native information for exactly the selected entity",async()=>{
  const app=assetFixture();
  app.assets.loadDetail=async()=>{throw new Error("old frontend")};
  app.reveal();app.search("饮水机");
  await app.results.children[0].listeners.click();
  assert.equal(app.card.lastEvent.type,"hass-more-info");
  assert.equal(app.card.lastEvent.detail.entityId,"sensor.water");
  assert.equal(app.card.lastEvent.composed,true);
  assert.deepEqual(app.calls,[]);
});

test("visual editor defaults search on and preserves filters and the separate todo preference",()=>{
  const {registry}=runtime();
  const editor=new (registry.get("device-companion-summary-editor"))();
  const config={show_todos:false,include_entities:["sensor.one"],type:"custom:device-companion-summary-narrow-card"};
  editor.setConfig(config);editor.hass={states:{}};
  const form=editor.shadowRoot.children[1];
  assert.equal(form.data.show_asset_search,true);
  assert.ok(form.schema.some(x=>x.name==="show_asset_search" && x.selector.boolean));
  form.listeners["value-changed"]({detail:{value:{show_asset_search:false}}});
  assert.deepEqual({...editor.lastEvent.detail.config},{...config,show_asset_search:false});
  assert.equal(config.show_asset_search,undefined);
});

test("changing dashboard scope clears the old query and dropdown, unrelated configuration keeps both",()=>{
  const app=assetFixture();
  app.category("数码产品").listeners.click();
  app.search("Mac");
  app.card.setConfig({title:"我的资产",exclude_entities:[]});
  assert.equal(app.query.value,"Mac");
  assert.equal(app.select.value,"数码产品");
  app.card.setConfig({include_entities:["sensor.perk","sensor.event"]});
  assert.equal(app.panel.hidden,true);
  assert.equal(app.query.value,"");
  assert.equal(app.select.children.length,0);
  assert.ok(!JSON.stringify(app.assets.records).includes("Mac"));
  app.reveal();
  assert.equal(app.get("category-container").children[0].textContent,"当前没有正净投入");
  assert.deepEqual(app.keys().sort(),["sensor.event","sensor.perk"]);
  assert.equal(app.status.textContent,"2 项记录 · 0 项计入分类占比");
  assert.equal(app.get("total-net").textContent,"￥0.00");
});

function changeAssetControl(app, id, value) {
  const control = app.get("asset-" + id);
  control.value = value;
  control.listeners.change();
}
for (const narrow of [false, true]) {
  test("asset status intersects name and category, preserves empty selection and resets on scope changes, narrow="+narrow,()=>{
    const states = assetSamples(), app = assetFixture(states,narrow);
    const state = app.get("asset-state"), sort = app.get("asset-sort");
    const select = value => changeAssetControl(app, "state", value);
    const labels = () => Object.fromEntries(state.children.map(o => [o.value,o.textContent]));
    app.reveal();
    select("offline");
    assert.deepEqual(app.keys(),["sensor.camera"]);
    assert.equal(app.assets.rows[0].days,null);
    select("sold");
    assert.deepEqual(app.keys(),["sensor.sold"]);
    app.choose("数码产品");
    app.search("mac");
    assert.deepEqual(app.keys(),[]);
    assert.equal(labels().sold,"二手售出（0）");
    assert.equal(labels().idle,"闲置持有（1）");
    assert.equal(labels().active,"正常使用（1）");
    assert.equal(labels().offline,undefined);
    select("idle");
    assert.deepEqual(app.keys(),["sensor.mac_2"]);
    changeAssetControl(app,"sort","net-asc");
    const changed = {...states,"sensor.mac_2":browserState("书房 Mac mini","数码产品",0)};
    app.update(changed);
    assert.deepEqual(app.keys(),[]);
    assert.equal(state.value,"idle");
    assert.equal(labels().idle,"闲置持有（0）");
    app.update(states);
    assert.deepEqual(app.keys(),["sensor.mac_2"]);
    assert.equal(sort.value,"net-asc");
    app.category("生活家电").listeners.click();
    assert.deepEqual(app.keys(),["sensor.water"]);
    assert.equal(state.value,"");
    assert.equal(sort.value,"name");
    assert.equal(app.query.value,"");
    app.get("asset-reset").listeners.click();
    select("idle");
    changeAssetControl(app,"sort","days-asc");
    app.reveal();
    assert.equal(state.children.length,0);
    app.reveal();
    assert.equal(state.value,"");
    assert.equal(sort.value,"name");
    assert.equal(app.get("asset-reset").hidden,true);
    assert.equal(app.keys().length,5);
    assert.deepEqual(app.calls,[]);
  });

  test("sort rounded cents and days numerically in both directions with unknowns last, narrow="+narrow,()=>{
    const states = {
      "sensor.a": browserState("A","设备",0,{},"0"),
      "sensor.b": browserState("B","设备",-2,{status:"sold"},"10"),
      "sensor.c": browserState("C","设备",20.09,{kind:"service",status:"expired"},"2"),
      "sensor.d": browserState("D","设备",20.10,{},"unknown"),
      "sensor.e": browserState("E","纪念事件",500,{kind:"event"},"101"),
      "sensor.f": browserState("F","设备",null,{status:"invalid"},"1.1"),
      "sensor.g": browserState("G","设备",1.2,{status:"canceled"},"-3"),
      "sensor.h": browserState("A","设备",0,{},"0"),
    };
    const app = assetFixture(states,narrow);
    const total = app.get("total-net").textContent;
    const sort = (value,expected) => {
      changeAssetControl(app,"sort",value);
      assert.equal(app.keys().length,5);
      assert.equal(app.get("asset-reset").hidden,false);
      app.get("asset-more").listeners.click();
      assert.deepEqual(app.keys(),Array.from(expected,id=>"sensor."+id));
      assert.equal(app.get("total-net").textContent,total);
    };
    app.reveal();
    sort("net-desc","dcgahbef");
    sort("net-asc","bahgcdef");
    sort("days-desc","ebcahdfg");
    sort("days-asc","ahcbedfg");
    assert.match(app.results.children[0].children[1].children[1].textContent,/陪伴 0 天/);
    assert.match(app.results.children[7].children[1].children[1].textContent,/天数未知/);
    for (const [status,id] of [["expired","c"],["unknown","f"],["canceled","g"],["offline","d"]]) {
      changeAssetControl(app,"state",status);
      assert.deepEqual(app.keys(),["sensor."+id]);
    }
    app.get("asset-reset").listeners.click();
    assert.equal(app.get("asset-sort").value,"name");
    assert.equal(app.get("asset-state").value,"");
    assert.equal(app.get("asset-reset").hidden,true);
    assert.deepEqual(app.calls,[]);
  });

  test("selected status and sort only use the allowed record set and clear on account switch, narrow="+narrow,()=>{
    const states = assetSamples();
    const app = assetFixture(states,narrow,{exclude_entities:["sensor.sold","sensor.camera"]});
    app.reveal();
    assert.ok(!app.get("asset-state").children.some(o=>["offline","sold"].includes(o.value)));
    changeAssetControl(app,"state","idle");
    changeAssetControl(app,"sort","net-desc");
    assert.deepEqual(app.keys(),["sensor.mac_2"]);
    app.update(states,"another-user");
    assert.equal(app.panel.hidden,true);
    assert.equal(app.get("asset-state").children.length,0);
    app.reveal();
    assert.equal(app.get("asset-sort").value,"name");
    assert.equal(app.get("asset-state").value,"");
    assert.equal(app.keys().length,5);
  });
}
