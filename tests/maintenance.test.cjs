const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname,
  "../custom_components/device_companion/frontend/device-companion-maintenance.js"), "utf8");

function runtime() {
  const registry = new Map();
  class Element {
    constructor() { this.nodes = new Map(); this.listeners = {}; this.elements = {}; }
    getElementById(id) {
      if (!this.nodes.has(id)) this.nodes.set(id,new Element());
      return this.nodes.get(id);
    }
    addEventListener(name,fn) { this.listeners[name] = fn; }
    attachShadow() { return this.shadowRoot = new Element(); }
    querySelector(key) { return this.getElementById(key); }
    focus() { this.focused = true; }
  }
  let next = 1;
  const context = vm.createContext({HTMLElement:Element, crypto:{randomUUID:()=>`request-${next++}`},
    customElements:{get:key=>registry.get(key),define:(key,value)=>registry.set(key,value)}});
  vm.runInContext(source + "\nthis.api={plusYear,repairGroups,repairLine,warrantyLabel,repairFields,editorFields};", context);
  const Panel = registry.get("device-companion-maintenance");
  return {panel:new Panel(),...context.api};
}

const warranty = {status:"due_today",expires_on:"2026-12-13",days_left:0,revision:"p0",reminders:false};
const row = {repair_id:"original",id:"original",operation:"record",target_name:"主机",accessory_id:"",
  repaired_on:"2026-12-12",recorded_at:"2026-12-13",fault:"松动",work:"紧固",covered:false,cost:12.45};
function fixture(callService) {
  const api = runtime();
  const attrs = {warranty,repair_cost:12.45,repair_count:1,repair_revision:"original",repair_history:[row],
    purchase_date:"2026-11-11",today:"2026-12-13",
    accessories_list:[{id:"plug",name:"插座",warranty:{...warranty,revision:"p1"}},
      {id:"other",name:"隐藏项",show_on_card:false,warranty}]};
  const context = {entityId:"sensor.pc",hass:{callService},attrs,offline:false};
  api.panel.context = context;
  return {...api,attrs,context};
}

const fields = () => ({repaired_on:{value:"2026-12-11"},fault:{value:"  断线  "},work:{value:"重接"},
  covered:{checked:false},cost:{value:"12.30"},reason:{value:"  发票  "}});

test("overview starts folded and includes status, count and actual money without exposing hidden children",()=>{
  const {panel,warrantyLabel} = fixture();
  assert.equal(panel.get("panel").open,false);
  assert.match(panel.get("overview").innerHTML,/今天到期.*仍在保内/);
  assert.match(panel.get("overview").innerHTML,/维修 1 次 · ￥12.45/);
  assert.match(panel.get("targets").innerHTML,/插座/);
  assert.doesNotMatch(panel.get("targets").innerHTML,/隐藏项/);
  assert.match(warrantyLabel({status:"expiring",days_left:30}),/即将过保.*30/);
  assert.match(warrantyLabel({status:"expired",days_left:-2}),/已过保 2 天/);
  assert.match(warrantyLabel({status:"covered",days_left:42}),/保内.*42/);
  assert.match(warrantyLabel(),/未设置/);
});

test("timeline groups revisions in write order, sorts by repair day, and safely renders original notes",()=>{
  const {repairGroups,repairLine,editorFields} = runtime();
  const bad = '</textarea><img src=x onerror=run()>';
  const rows = [{...row,fault:bad}, {...row,id:"corrected",operation:"correct",work:bad,reason:bad,target_name:bad},
    {...row,id:"second",repair_id:"second",repaired_on:"2026-12-13"},
    {...row,repair_id:"third",accessory_id:"secret"}];
  const before = JSON.stringify(rows);
  const groups = repairGroups(rows,new Set(["secret"]));
  assert.equal(groups.length,2);
  assert.equal(groups[0][0].repair_id,"second");
  const line = repairLine(groups[1],1,false);
  assert.match(line,/更正原因/);
  assert.match(line,/查看之前的记录/);
  assert.match(line,/&lt;img/);
  assert.doesNotMatch(line + editorFields("correct_repair",null,rows[1],"2026-12-13"),/<img/);
  assert.equal(JSON.stringify(rows),before);
  const removed = repairLine([...groups[1],{...row,operation:"void",reason:"重复登记"}],1,false);
  assert.match(removed,/已撤销/);
  assert.doesNotMatch(removed,/data-action/);
});

test("repair form distinguishes free and self-paid, rejects blank notes and malformed cents",()=>{
  const {repairFields} = runtime();
  const f = fields(), draft = {action:"record_repair",target:{id:"plug"},revision:"start"};
  for (const invalid of ["","-1","1e2","0.001","NaN","Infinity"]) {
    f.cost.value = invalid;
    assert.throws(()=>repairFields(draft,f),/实付/);
  }
  f.covered.checked = true;
  const payload = repairFields(draft,f);
  assert.equal(payload.cost,"0");
  assert.equal(payload.covered,true);
  assert.equal(payload.accessory_id,"plug");
  assert.equal(payload.fault,"断线");
  assert.equal(payload.expected_revision,"start");
  f.work.value=" ";
  assert.throws(()=>repairFields(draft,f),/维修内容/);
});

test("accessory extension and explicit clear are pinned to the policy version when the form opened",async()=>{
  const requests = [];
  const {panel,context,attrs} = fixture(async (...args)=>requests.push(args));
  panel.form.elements = {expires_on:{value:"2027-12-17"},reminders:{checked:true},clear:{checked:false}};
  panel.openAction("set_warranty",1);
  const html = panel.form.innerHTML;
  panel.context = {...context,attrs:{...attrs,accessories_list:[{id:"new",name:"另一配件",warranty}]}};
  assert.equal(panel.form.innerHTML,html);
  await panel.save();
  assert.equal(requests[0][1],"set_warranty");
  const patch = requests[0][2];
  assert.equal(patch.accessory_id,"plug");
  assert.equal(patch.expected_revision,"p1");
  assert.equal(patch.expires_on,"2027-12-17");
  assert.equal(patch.reminders,true);
  panel.openAction("set_warranty",0);
  panel.form.elements.clear.checked = true;
  panel.syncForm();
  assert.ok(panel.form.elements.expires_on.disabled && panel.form.elements.reminders.disabled);
  await panel.save();
  assert.equal(requests[1][2].clear,true);
  for (const key of ["reminders","expires_on","accessory_id"]) assert.ok(!(key in requests[1][2]));
});

test("failed writes keep edits, block double-clicks, reuse the request on retry and change it with amounts",async()=>{
  let reject;
  const requests = [];
  const {panel,context,attrs} = fixture((d,s,data)=>{
    requests.push(data);
    if (requests.length===1) return new Promise((_,fail)=>{reject=fail;});
    if (requests.length===2) throw new Error("未连接");
  });
  panel.form.elements = fields();
  panel.openAction("record_repair",1);
  const saving = panel.save();
  await panel.save();
  assert.equal(requests.length,1);
  reject(new Error("可能已登记"));
  await saving;
  assert.equal(panel.get("feedback").textContent,"可能已登记");
  assert.equal(panel.form.hidden,false);
  panel.context = {...context,offline:true};
  await panel.save();
  assert.equal(requests.length,1);
  panel.context = {...context,attrs:{...attrs,repair_revision:"changed"}};
  await panel.save();
  assert.deepEqual(requests[1],requests[0]);
  assert.equal(requests[1].expected_revision,"original");
  panel.form.elements.cost.value = "19.50";
  await panel.save();
  assert.notEqual(requests[2].request_id,requests[1].request_id);
  assert.equal(panel.form.hidden,true);
});

test("correct and void require a reason and send the latest version of one original repair",async()=>{
  const calls = [];
  const {panel,attrs,context} = fixture(async (...args)=>calls.push(args));
  panel.context = {...context,attrs:{...attrs,repair_history:[row,{...row,operation:"correct",id:"edit"}]}};
  panel.form.elements = fields();
  panel.openAction("correct_repair",0);
  await panel.save();
  assert.equal(calls[0][1],"correct_repair");
  assert.equal(calls[0][2].cost,"12.30");
  panel.openAction("void_repair",0);
  panel.form.elements.reason.value = "  ";
  await panel.save();
  assert.equal(calls.length,1);
  panel.form.elements.reason.value = "录重了";
  await panel.save();
  assert.equal(calls[1][1],"void_repair");
  for (const [domain,,data] of calls) {
    assert.equal(domain,"device_companion");
    assert.equal(data.entity_id,"sensor.pc");
    assert.equal(data.repair_id,"original");
    assert.equal(data.expected_revision,"edit");
  }
  assert.ok(!("cost" in calls[1][2]));
});

test("switching entity discards a pending reply and does not overwrite the new form",async()=>{
  let finish;
  const {panel,context} = fixture(()=>new Promise(resolve=>{finish=resolve;}));
  panel.form.elements = fields();
  panel.openAction("record_repair",0);
  const old = panel.save();
  panel.context = {...context,entityId:"sensor.another"};
  panel.openAction("record_repair",1);
  finish();
  await old;
  assert.equal(panel.draft.target.id,"plug");
  assert.equal(panel.form.hidden,false);
  assert.equal(panel.get("feedback").textContent,"");
});

test("initial history is bounded and a corrupt history disables repair actions",()=>{
  const {panel,context,attrs} = fixture();
  const large = {...attrs,repair_history:Array.from({length:15},(_,i)=>({...row,repair_id:`r${i}`}))};
  panel.context = {...context,attrs:large};
  assert.equal(panel.get("history").innerHTML.match(/<article>/g).length,10);
  panel.openAction("more");
  assert.equal(panel.get("history").innerHTML.match(/<article>/g).length,15);
  assert.ok(panel.get("more").hidden);
  panel.context = {...context,attrs:{...large,repair_history_invalid:true}};
  assert.match(panel.get("warning").textContent,/不完整/);
  assert.doesNotMatch(panel.get("history").innerHTML,/correct_repair/);
});
test("extension previews one calendar year, clamps leap days and leaves saving explicit",()=>{
  const {panel,plusYear}=fixture(()=>assert.fail("extending the draft must not submit it"));
  assert.equal(plusYear("2028-02-29"),"2029-02-28");
  assert.equal(plusYear("2027-02-29"),"");
  assert.equal(plusYear("9999-01-01"),"");
  panel.form.elements={expires_on:{value:""},reminders:{checked:false},clear:{checked:false}};
  panel.openAction("set_warranty",0);
  panel.openAction("extend");
  assert.equal(panel.form.elements.expires_on.value,"2027-11-11");
  panel.openAction("extend");
  assert.equal(panel.form.elements.expires_on.value,"2028-11-11");
  panel.form.elements.clear.checked=true;
  panel.syncForm();
  panel.openAction("extend");
  assert.equal(panel.form.elements.expires_on.value,"2028-11-11");
});

test("switching to free previews zero and switching back restores the paid draft",()=>{
  const {panel}=fixture();
  panel.form.elements=fields();
  panel.openAction("record_repair",0);
  panel.form.elements.covered.checked=true;
  panel.syncForm();
  assert.equal(panel.form.elements.cost.disabled,true);
  assert.equal(panel.form.elements.cost.value,"0.00");
  panel.form.elements.covered.checked=false;
  panel.syncForm();
  assert.equal(panel.form.elements.cost.disabled,false);
  assert.equal(panel.form.elements.cost.value,"12.30");
});

test("todo warranty navigation expands only the matching visible target without creating a draft",()=>{
  const {panel,context,attrs}=fixture(()=>assert.fail("navigation wrote to HA"));
  const targets=panel.get("targets").children=[{id:"main"},{id:"plug"}];
  assert.equal(panel.warrantyTarget("other"),null);
  assert.equal(panel.get("panel").open,false);
  assert.equal(panel.warrantyTarget("plug"),targets[1]);
  assert.equal(panel.get("panel").open,true);
  assert.equal(panel.warrantyTarget(""),targets[0]);
  assert.equal(panel.draft,null);
  panel.context={...context,attrs:{...attrs,accessories_list:[...attrs.accessories_list,{id:"plug",show_on_card:false}]}};
  assert.equal(panel.warrantyTarget("plug"),null);
  panel.context=null;
  assert.equal(panel.warrantyTarget(""),null);
});
