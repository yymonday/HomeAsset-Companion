const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const base = path.join(__dirname, '../custom_components/device_companion/frontend');
const original = fs.readFileSync(path.join(base, 'device-companion-card.js'), 'utf8');
const compact = fs.readFileSync(path.join(base, 'device-companion-compact-card.js'), 'utf8');

// Only the DOM contracts needed by this module; native dialog/focus is also checked in IAB.
function runtime() {
  let focused;
  const registry = new Map();
  const theme = {'--card-background-color':'#202124', '--primary-text-color':'#eee'};
  const style = () => {
    const values = new Map();
    return {setProperty:(key,value,priority='')=>values.set(key,{value,priority}),
      getPropertyValue:key=>values.get(key)?.value || '', getPropertyPriority:key=>values.get(key)?.priority || '',
      removeProperty:key=>values.delete(key)};
  };
  class Element {
    constructor() { this.style=style(); this.listeners={}; this.classList={toggle(){}}; this.isConnected=true; }
    addEventListener(name,callback) { this.listeners[name]=callback; }
    setAttribute(name,value) { this[name]=value; }
    appendChild(child) { this.child=child; child.isConnected=true; return child; }
    replaceChildren(child) { this.child=child; }
    focus() { focused=this; }
    remove() { this.isConnected=false; this.disconnectedCallback?.(); }
    getBoundingClientRect() { return {left:10,right:590,top:10,bottom:810}; }
    showModal() { this.open=true; }
    close() { this.open=false; this.listeners.close?.(); }
    attachShadow() {
      const nodes=new Map();
      const node=key=>{ if(!nodes.has(key))nodes.set(key,new Element()); return nodes.get(key); };
      this.shadowRoot={querySelector:node,getElementById:node};
      return this.shadowRoot;
    }
  }
  const tags=[];
  const document={body:new Element(), documentElement:new Element(), createElement:name=>{
    tags.push(name);
    if(name==='device-companion-card') {
      const detail=new Element(); detail.setConfig=config=>{detail.config=config;}; return detail;
    }
    return registry.has(name)?new (registry.get(name))():new Element();
  }};
  const context=vm.createContext({HTMLElement:Element,document,window:{},customElements:{get:key=>registry.get(key),define:(key,value)=>registry.set(key,value)},
    getComputedStyle:()=>({getPropertyValue:key=>theme[key]||'',colorScheme:'dark'}),CustomEvent:class {},dcImageThumbnail:value=>value});
  vm.runInContext(original.replace(/^import .*;\n/gm,''),context);
  vm.runInContext(compact.replace(/^import .*;\n/gm,''),context);
  vm.runInContext('this.api={dcCompactView,dcCompactEscape,dcCompactMoney,dcCompactImage,DeviceCompanionCompactCard,DeviceCompanionDetailDialog};',context);
  return {...context.api,context,document,registry,tags,theme,focused:()=>focused};
}
const api=runtime();
const state=(attrs={},value='19')=>({state:value,attributes:{integration_domain:'device_companion',category:'数码产品',kind:'asset',friendly_name:'手机',historical_daily_cost:9.05,...attrs}});

test('new card is separately registered, imports incumbent, leaves its size untouched',()=>{
  const version = JSON.parse(fs.readFileSync(path.join(base,'../manifest.json'),'utf8')).version;
  assert.ok(compact.includes(`import "./device-companion-card.js?v=${version}"`));
  assert.ok(!compact.includes('import "./device-companion-card.js"'));
  assert.ok(api.registry.has('device-companion-card') && api.registry.has('device-companion-compact-card'));
  assert.notEqual(api.registry.get('device-companion-card'),api.registry.get('device-companion-compact-card'));
  assert.equal(new api.DeviceCompanionCompactCard().getCardSize(),3);
  assert.equal(new api.DeviceCompanionCompactCard().getGridOptions().rows,'auto');
  assert.ok(!original.includes('compact_mode'));
  assert.ok(api.context.window.customCards.some(card=>card.type==='device-companion-compact-card'));
});

test('glance uses existing sensor metrics and category palette without mutation',()=>{
  const input=state(); const before=JSON.stringify(input); const view=api.dcCompactView(input);
  assert.equal(view.first.value,'19 天'); assert.equal(view.second.value,'￥9.05'); assert.equal(view.theme,'#4A90E2');
  assert.equal(JSON.stringify(input),before);
  assert.equal(api.dcCompactView(state({category:'虚拟服务',kind:'service',service_remain_days:20,current_period_total_cost:280,expiration_date:'2026-11-09'})).theme,'#9013FE');
});

test('service overview separates remaining term from total companionship and follows latest state',()=>{
  const input=state({category:'虚拟服务',kind:'service',service_remain_days:20,current_period_total_cost:280,expiration_date:'2026-11-09'},'368');
  let view=api.dcCompactView(input); assert.equal(view.first.value,'20 天'); assert.equal(view.second.value,'￥280.00');
  input.attributes.service_remain_days=5; input.attributes.expiration_date='2026-10-25'; view=api.dcCompactView(input);
  assert.equal(view.first.value,'5 天'); assert.equal(view.note,'到期 2026-10-25'); assert.ok(view.warning);
  input.attributes.status='canceled'; input.attributes.status_label='已取消'; view=api.dcCompactView(input);
  assert.equal(view.first.value,'已取消'); assert.equal(view.warning,false);
});

test('memorial and event use relevant costs or dates, never fabricated zero',()=>{
  assert.equal(api.dcCompactView(state({kind:'memorial',net_investment:999})).second.value,'￥999.00');
  const view=api.dcCompactView(state({kind:'event',purchase_date:'2020-02-29'}));
  assert.equal(view.second.label,'纪念日期'); assert.equal(view.second.value,'2020-02-29');
});

test('missing, unknown and unavailable sensors render actionable empty states',()=>{
  assert.equal(api.dcCompactView(undefined,{entity:'sensor.missing'}).valid,false);
  assert.match(api.dcCompactView(undefined,{}).note,/请选择/);
  for(const value of ['unknown','unavailable']) {
    const view=api.dcCompactView(state({},value)); assert.equal(view.first.value,'—'); assert.equal(view.second.value,'—'); assert.ok(view.valid);
  }
  for(const value of [null,undefined,'',NaN,Infinity,true,[],{}]) assert.equal(api.dcCompactMoney(value),'—');
  assert.equal(api.dcCompactMoney(0),'￥0.00');
});

test('malformed child rows are ignored and unavailable is not reported as zero life',()=>{
  let view=api.dcCompactView(state({consumables_list:[null,[],false,{tracking_available:false,percent:null}]}));
  assert.equal(view.note,'1 项耗材实体不可用');
  view=api.dcCompactView(state({consumables_list:[{percent:0},{percent:5}]}));
  assert.equal(view.note,'2 项耗材待更换'); assert.ok(view.warning);
});

test('text and image inputs cannot inject markup or unsafe URL schemes',()=>{
  assert.equal(api.dcCompactEscape('<img onerror="x">'), '&lt;img onerror=&quot;x&quot;&gt;');
  for(const value of ['javascript:alert(1)','data:text/html,x','//evil.test/pic','/config/secrets.yaml']) assert.equal(api.dcCompactImage(value),'');
  assert.equal(api.dcCompactView(state(),{icon:'x" onload="x'}).icon,'mdi:devices');
});

test('small card repeatedly opens the original detail element and retains its draft',()=>{
  const env=runtime(), card=new env.DeviceCompanionCompactCard();
  card.setConfig({entity:'sensor.phone'}); card.hass={states:{'sensor.phone':state()}};
  card._openDetails();
  const detail=card._detailCard, dialog=card._dialog;
  detail.draft='not submitted';
  assert.equal(detail.config.type,'custom:device-companion-card');
  assert.ok(env.tags.includes('device-companion-card'));
  assert.equal(env.document.body.style.getPropertyValue('overflow'),'hidden');
  assert.equal(dialog.style.getPropertyValue('--card-background-color'),'#202124');
  dialog.close(); assert.equal(card._dialog,null); assert.equal(env.focused(),card.shadowRoot.querySelector('button'));
  assert.equal(env.document.body.style.getPropertyValue('overflow'),'');
  card._openDetails(); assert.equal(card._detailCard,detail); assert.equal(detail.draft,'not submitted');
  assert.notEqual(card._dialog,dialog); card._dialog.close();
});

test('Escape, close button and outside-backdrop share guarded close and focus return',()=>{
  for(const action of ['escape','button','backdrop']) {
    const env=runtime(),card=new env.DeviceCompanionCompactCard(); card.setConfig({entity:'sensor.phone'}); card.hass={states:{'sensor.phone':state()}}; card._openDetails();
    const modal=card._dialog;
    if(action==='escape')modal._dialog.listeners.cancel({preventDefault(){}});
    if(action==='button')modal.shadowRoot.querySelector('button').listeners.click();
    if(action==='backdrop')modal._dialog.listeners.click({target:modal._dialog,clientX:0,clientY:0});
    assert.equal(card._dialog,null); assert.equal(env.focused(),card.shadowRoot.querySelector('button'));
  }
});

test('saving guard prevents accidental close and restores exact page scroll styles',()=>{
  const env=runtime(),card=new env.DeviceCompanionCompactCard();
  env.document.body.style.setProperty('overflow','auto','important');
  card.setConfig({entity:'sensor.phone'}); card.hass={states:{'sensor.phone':state()}}; card._openDetails();
  card._detailCard._busy=true; const dialog=card._dialog; dialog.close();
  assert.equal(card._dialog,dialog); assert.match(dialog.shadowRoot.getElementById('message').textContent,/正在保存/);
  card._detailCard._busy=false; dialog.close();
  assert.equal(env.document.body.style.getPropertyValue('overflow'),'auto');
  assert.equal(env.document.body.style.getPropertyPriority('overflow'),'important');
});

test('live data and theme reach open details; entity change or disconnect releases modal',()=>{
  const env=runtime(),card=new env.DeviceCompanionCompactCard(); card.setConfig({entity:'sensor.phone'}); card.hass={states:{'sensor.phone':state()}}; card._openDetails();
  const next={states:{'sensor.phone':state({},'20')}}; env.theme['--card-background-color']='#ffffff'; card.hass=next;
  assert.equal(card._detailCard.hass,next); assert.equal(card._dialog.style.getPropertyValue('--card-background-color'),'#ffffff');
  card.setConfig({entity:'sensor.other'}); assert.equal(card._dialog,null); assert.equal(card._detailCard,null);
  card.setConfig({entity:'sensor.phone'}); card._openDetails(); card.disconnectedCallback();
  assert.equal(card._dialog,null); assert.equal(env.document.body.style.getPropertyValue('overflow'),'');
});

test('invalid entity is disabled and never creates or calls a detail service',()=>{
  const env=runtime(),card=new env.DeviceCompanionCompactCard();
  assert.throws(()=>card.setConfig({entity:'light.bad'}),/陪伴主传感器/);
  card.setConfig({entity:'sensor.missing'}); card.hass={states:{}}; card._openDetails();
  assert.equal(card.shadowRoot.querySelector('button').disabled,true); assert.equal(card._detailCard,null);
});

test('compact respects hidden rows and prioritizes unreadable sensors over stale zero values', () => {
  const view = api.dcCompactView(state({consumables_list:[
    {show_on_card:false,percent:5,replacement_due:true},
    {tracking_available:false,percent:0,replacement_due:true}
  ],accessories_list:[{show_on_card:false}]}));
  assert.equal(view.note,'1 项耗材实体不可用');
  assert.equal(api.dcCompactView(state({accessories_list:[{show_on_card:false}],consumables_list:[
    {show_on_card:false,percent:5,replacement_due:true}
  ]})).note, '查看完整详情');
  assert.equal(api.dcCompactView(state({kind:'service',service_phase:'due_today',
    service_remain_days:0,expiration_date:'2026-12-13'})).first.value, '今日到期');
});

test("per-item thresholds override the old ten percent fallback and wait for sensor recovery",()=>{
  const view=(items,status="active")=>api.dcCompactView(state({status,consumables_list:items}));
  const ok={percent:5,low_reminder:{enabled:true,status:"normal",threshold:0}};
  const wait={percent:0,low_reminder:{status:"waiting"}};
  const low={percent:25,low_reminder:{enabled:true,status:"low",threshold:25}};
  const missing={percent:null,tracking_available:false,low_reminder:{status:"unavailable"}};
  assert.equal(view([ok]).warning,false);
  assert.equal(view([wait]).warning,false);
  assert.match(view([wait]).note,/已换新待同步/);
  const mixed=view([low,missing,wait,ok,{...low,show_on_card:false}]);
  assert.ok(mixed.warning);
  assert.match(mixed.note,/1 项耗材待更换/);
  assert.match(mixed.note,/1 项耗材暂无读数/);
  assert.match(mixed.note,/1 项已换新待同步/);
  for(const status of ["idle","sold","archived"]) assert.equal(view([low,missing],status).warning,false);
});

test("missing totals stay distinct from older daily and base-price fallbacks",()=>{
  assert.equal(api.dcCompactView(state({historical_daily_cost:null,daily_cost:9})).second.value,"—");
  const service={kind:"service",category:"虚拟服务",current_period_cost:19};
  assert.equal(api.dcCompactView(state(service)).second.value,"￥19.00");
  assert.equal(api.dcCompactView(state({...service,current_period_total_cost:null})).second.value,"—");
  assert.equal(api.dcCompactView(state({...service,current_period_total_cost:0})).second.value,"￥0.00");
  assert.equal(api.dcCompactView(state({category:"constructor"})).theme,"#C4A484");
});

test("a summary dialog returns focus to the current matching row instead of an unrelated button",()=>{
  const env=runtime();
  const dialog=new env.DeviceCompanionDetailDialog();
  const owner=env.document.createElement("div");
  owner.attachShadow();
  let target=env.document.createElement("button");
  dialog.show(owner,env.document.createElement("device-companion-card"),"净水器",()=>target);
  target=env.document.createElement("button");
  dialog.close();
  assert.equal(env.focused(),target);
});

test('compact prefers configured override then managed path then native image',()=>{
  const attrs={device_image:'/api/device_companion/image/dc_img_'+'d'.repeat(32)+'.png',entity_picture:'/local/user.png'};
  assert.equal(api.dcCompactView(state(attrs),{}).image,attrs.device_image);
  assert.equal(api.dcCompactView(state(attrs),{image:'/local/card.png'}).image,'/local/card.png');
  assert.equal(api.dcCompactView(state({entity_picture:attrs.entity_picture}),{}).image,attrs.entity_picture);
});
