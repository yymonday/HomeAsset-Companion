const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../custom_components/device_companion/frontend/device-companion-card.js'), 'utf8');
function runtime(extra = {}) {
  const context = vm.createContext({ HTMLElement: class {}, customElements: { get: () => true }, window: {}, dcImageThumbnail:value=>value, ...extra });
  vm.runInContext(source.replace(/^import .*;\n/gm,'') + '\nthis.api = { dcDailyCostNodes, dcDailyCostRows, dcNodeDate, dcBills, dcCsvCell, dcBillCsv, dcPaymentDate, dcBillNote, dcPerkCanRenew, dcPerkPayload, DeviceCompanionCard };', context);
  return context.api;
}
const api = runtime();
test('daily nodes preserve signed and zero snapshots, never invent missing amounts', () => {
  const values = [null,undefined,'',false,true,[],{},Infinity,'bad',0,-1.25,'12.30'];
  const attrs = {lifecycle_cost_history:values.map(value=>({changed_at:'2026-10-21',to_status:'idle',historical_daily_cost:value}))};
  const before = JSON.stringify(attrs);
  const nodes = api.dcDailyCostNodes(attrs);
  assert.equal(nodes.length,values.length);
  assert.deepEqual(Array.from(nodes,node=>node.amount),[null,null,null,null,null,null,null,null,null,0,-1.25,12.3]);
  assert.equal(JSON.stringify(attrs),before);
  const rows = api.dcDailyCostRows(attrs);
  assert.ok(rows.includes('￥0.00') && rows.includes('￥-1.25'));
  assert.ok(rows.includes('当时日均未记录'));
});
test('legacy idle dates are explicit and never use the current daily cost as a past amount', () => {
  const attrs = {status:'idle',status_changed_at:'2026-10-01',historical_daily_cost:999};
  const node = api.dcDailyCostNodes(attrs)[0];
  assert.equal(node.date,'2026-10-01');
  assert.equal(node.amount,null);
  const rows = api.dcDailyCostRows({...attrs,status_changed_at:'bad'});
  assert.ok(rows.includes('日期未记录') && !rows.includes('999'));
  assert.equal(api.dcDailyCostNodes({...attrs,lifecycle_cost_history:[{changed_at:'2026-10-01',to_status:'idle',historical_daily_cost:25}]}).length,1);
});
test('daily detail rejects corrupt entries and injection, validates leap dates', () => {
  assert.equal(api.dcNodeDate('2024-02-29'),'2024-02-29');
  for(const invalid of ['2026-02-29','2026-02-30','0000-01-01','2026-13-01','<img src=x onerror=1>'])assert.equal(api.dcNodeDate(invalid),'');
  const rows = api.dcDailyCostRows({status:'active',lifecycle_cost_history:[null,[],{},'bad',
    {to_status:'<img src=x>',from_status:'idle',historical_daily_cost:5},
    {to_status:'active',from_status:'idle',changed_at:'<img src=x>',historical_daily_cost:'<script>'}]});
  assert.ok(rows.includes('恢复使用') && rows.includes('日期未记录'));
  assert.ok(!rows.includes('<img') && !rows.includes('<script>'));
  assert.ok(api.dcDailyCostRows({lifecycle_cost_history:'bad'}).includes('尚无闲置节点'));
});
test('daily details survive HA refresh while current daily cost continues, and stay off other kinds', () => {
  const nodes = new Map();
  const card = new api.DeviceCompanionCard();
  card.content = {getElementById:id=>{
    if(!nodes.has(id))nodes.set(id,{style:{setProperty(){}},classList:{add(){},remove(){}},setAttribute(){},querySelector:()=>null,querySelectorAll:()=>[]});
    return nodes.get(id);
  }};
  card.config = {entity:'sensor.phone'};
  const attrs = {kind:'asset',status:'idle',status_changed_at:'2026-10-21',historical_daily_cost:100,
    lifecycle_cost_history:[{id:'fixed',to_status:'idle',changed_at:'2026-10-21',historical_daily_cost:100}]};
  card._hass = {states:{'sensor.phone':{state:'100',attributes:attrs}}};
  card.updateData();
  const details = nodes.get('daily-cost-details');
  assert.equal(details.style.display,'block');
  details.open = true;
  const markup = nodes.get('daily-cost-nodes').innerHTML;
  attrs.historical_daily_cost = 50;
  card.updateData();
  assert.equal(details.open,true);
  assert.equal(nodes.get('daily-cost-nodes').innerHTML,markup);
  assert.ok(nodes.get('financial-grid').innerHTML.includes('￥50.00'));
  assert.ok(markup.includes('￥100.00'));
  for(const kind of ['service','memorial','event']) {
    attrs.kind = kind; card.updateData(); assert.equal(details.style.display,'none');
  }
  assert.ok(source.includes('<summary>日均详情</summary>'));
  assert.ok(source.includes('#daily-cost-details summary:focus-visible'));
});
test('hidden rows stay out of the detail view and do not mutate underlying records', () => {
  const nodes = new Map();
  const card = new api.DeviceCompanionCard();
  card.content = {getElementById: id => {
    if (!nodes.has(id)) nodes.set(id, {style:{setProperty(){}},classList:{add(){},remove(){}},setAttribute(){},querySelector:()=>null,querySelectorAll:()=>[],appendChild(){throw new Error('hidden row rendered');}});
    return nodes.get(id);
  }};
  card.config = {entity:'sensor.test'};
  const attrs = {kind:'asset',category:'数码产品',consumables_list:[{id:'filter',show_on_card:false,accumulated_cost:300}],accessories_list:[{id:'case',show_on_card:false,price:220}],net_investment:520};
  const before = JSON.stringify(attrs);
  card._hass = {states:{'sensor.test':{state:'19',attributes:attrs}}};
  card.updateData();
  assert.equal(nodes.get('accessories-container').innerHTML,'');
  assert.equal(nodes.get('consumables-container').innerHTML,'');
  assert.equal(JSON.stringify(attrs),before);
});
test('new billing surfaces inherit existing card palette instead of new accents', () => {
  const css = source.split('<style>')[1].split('</style>')[0];
  const panel = css.match(/\.payment-panel \{([^}]+)\}/)[1];
  const bills = css.match(/#bill-history \{([^}]+)\}/)[1];
  for (const rule of [panel, bills]) {
    assert.ok(rule.includes('background:var(--card-background-color,#ffffff)'));
    assert.ok(rule.includes('color:var(--dc-text-main)'));
    assert.ok(rule.includes('border-radius:14px'));
  }
  assert.ok(css.includes('.payment-panel button[type=submit] { background:var(--dc-theme)'));
  assert.ok(css.includes('#bill-history summary:focus-visible'));
  assert.ok(css.includes('color:var(--dc-text-sub); line-height:1.65'));
});
test('CSV uses recorded payments only and never invents legacy history', () => {
  const csv = api.dcBillCsv({ total_price: 800, service_payments: null, service_charges: [null, [], 'bad'] }, 'sensor.legacy');
  assert.ok(csv.startsWith('\ufeff'));
  assert.equal(csv.split('\r\n').length, 2);
  assert.ok(!csv.includes('800'));
});
test('CSV merges bills in descending date order without changing records', () => {
  const attrs = { friendly_name: '中文订阅', service_payments: [{id:'a', payment_type:'initial', amount:280, paid_at:'2026-09-12', period_start:'2026-09-12', period_end:'2026-11-12', months_covered:2}], service_charges: [{id:'b', charge_type:'upgrade', cost:25.5, paid_at:'2026-09-30', description:'套餐, "升级"\n备注'}] };
  const before = JSON.stringify(attrs);
  const csv = api.dcBillCsv(attrs, 'sensor.test');
  assert.ok(csv.indexOf('"b"') < csv.indexOf('"a"'));
  assert.ok(csv.includes('"280.00","2026-09-12","2026-11-12","2"'));
  assert.ok(csv.includes('"25.50","","","","套餐, ""升级""\n备注"'));
  assert.equal(JSON.stringify(attrs), before);
});
test('CSV neutralizes formula injection including leading whitespace', () => {
  for (const value of ['=1+1', '+SUM(A1)', '-cmd', '@SUM(A1)', '\t=1', '\r\n@x', '   =2']) assert.ok(api.dcCsvCell(value).startsWith('"\''));
  assert.equal(api.dcCsvCell(-2), '"-2"');
  assert.equal(api.dcCsvCell('正常中文'), '"正常中文"');
});
test('CSV leaves missing and corrupt amounts blank, preserves explicit zero', () => {
  const amounts = [null, '', undefined, 'NaN', Infinity, false, [], {}, 0];
  const attrs = {service_charges: amounts.map((cost, i) => ({id: String(i), cost}))};
  const csv = api.dcBillCsv(attrs, 'sensor.test');
  assert.equal((csv.match(/"0\.00"/g) || []).length, 1);
  assert.ok(!csv.includes('NaN') && !csv.includes('Infinity'));
});
test('active missing/permanent expiry retains charge entry; stopped services hide it', () => {
  const nodes = new Map();
  const content = {getElementById: id => {
    if (!nodes.has(id)) nodes.set(id, {style: {setProperty() {}}, classList: {add() {}, remove() {}}, setAttribute() {}, querySelector: () => null, querySelectorAll: () => [], appendChild() {}});
    return nodes.get(id);
  }};
  const card = new api.DeviceCompanionCard();
  card.content = content;
  card.config = {entity: 'sensor.test'};
  for (const expiration of ['', '永久', '2026-12-01']) {
    for (const status of ['active', 'canceled', 'expired']) {
      card._hass = {states: {'sensor.test': {state: '10', attributes: {kind: 'service', expiration_date: expiration, status, stored_status: status}}}};
      card.updateData();
      assert.equal(nodes.get('btn-record-service-charge').style.display, status === 'active' ? 'inline-flex' : 'none');
      assert.equal(nodes.get('bill-export').disabled, true);
    }
  }
});
test('legacy prepaid subscriptions do not show missing-history warning or invent bills', () => {
  const nodes = new Map();
  const card = new api.DeviceCompanionCard();
  card.content = {getElementById: id => {
    if (!nodes.has(id)) nodes.set(id, {style: {setProperty() {}}, classList: {add() {}, remove() {}}, setAttribute() {}, querySelector: () => null, querySelectorAll: () => [], appendChild() {}});
    return nodes.get(id);
  }};
  card.config = {entity: 'sensor.legacy'};
  const attrs = {kind:'service', status:'active', stored_status:'active', purchase_date:'2026-02-20', expiration_date:'2034-02-20', total_price:800, payment_coverage_status:'untracked'};
  const before = JSON.stringify(attrs);
  card._hass = {states: {'sensor.legacy': {state:'222', attributes:attrs}}};
  card.updateData();
  assert.ok(!nodes.get('cost-breakdown').innerHTML.includes('付款覆盖未追踪'));
  assert.equal(JSON.stringify(attrs), before);
  attrs.payment_coverage_status = 'mismatch';
  attrs.payment_coverage_end = '2033-02-20';
  card.updateData();
  assert.ok(nodes.get('cost-breakdown').innerHTML.includes('付款覆盖需核对'));
});
test('subscription actions center content and wrap apart from expiry information', () => {
  assert.ok(source.includes('class="progress-header service-progress-header"'));
  assert.ok(source.includes('class="service-progress-info"'));
  assert.ok(source.includes('class="service-progress-actions"'));
  assert.match(source, /\.service-progress-header \{[^}]*align-items:center;[^}]*flex-wrap:wrap/);
  assert.match(source, /#service-progress-container \.action-btn-outline \{[^}]*height:32px;[^}]*align-items:center;[^}]*line-height:1/);
  assert.match(source, /@media \(pointer:coarse\)[^\n]*height:44px/);
});
test('export downloads locally, releases URL, and never calls HA', () => {
  const events = [];
  const link = {click: () => events.push('click'), remove: () => events.push('remove')};
  const local = runtime({Blob, URL: {createObjectURL: blob => {assert.ok(blob.size > 0); return 'blob:test';}, revokeObjectURL: url => events.push(url)}, document: {createElement: () => link, body: {append: () => events.push('append')}}, setTimeout: callback => callback()});
  const card = new local.DeviceCompanionCard();
  card.config = {entity:'sensor.test'};
  card._lastAttrs = {service_charges:[{cost:5}]};
  card._hass = {callService: () => assert.fail('export must not mutate HA')};
  card._exportBills();
  assert.equal(link.download, 'HomeAsset-sensor.test-bills.csv');
  assert.deepEqual(events, ['append','click','remove','blob:test']);
  events.length = 0;
  card._busy = true;
  card._exportBills();
  card._busy = false;
  card._lastAttrs = {};
  card._exportBills();
  assert.equal(events.length, 0);
});
test('CSV includes linked signed adjustments as numbers, not formula text', () => {
  const csv = api.dcBillCsv({service_adjustments: [{id: 'refund-1', bill_id: 'bill-1', operation: 'refund', amount: -20, description: '=1+1', paid_at: '2026-09-30'}]}, 'sensor.test');
  assert.ok(csv.includes('"退款","-20.00"'));
  assert.ok(csv.includes('"\'=1+1","bill-1"'));
  assert.ok(csv.includes('"关联原账单ID"'));
});
test('refund/correction form requires bill and reason with distinct amount semantics', () => {
  const nodes = new Map();
  const fields = Object.fromEntries(['charge_type', 'bill_id', 'description', 'cost', 'months', 'new_monthly_price', 'paid_at'].map(name => [name, {}]));
  const card = new api.DeviceCompanionCard();
  card.content = {getElementById: id => {
    if (id === 'payment-form') return {elements: fields};
    if (!nodes.has(id)) nodes.set(id, {});
    return nodes.get(id);
  }};
  fields.charge_type.value = 'refund';
  card._paymentTypeChanged();
  assert.equal(fields.bill_id.required, true);
  assert.equal(fields.description.required, true);
  assert.equal(nodes.get('payment-description-label').textContent, '退款原因（必填）');
  assert.equal(new RegExp(fields.description.pattern).test('  '), false);
  assert.equal(new RegExp(fields.description.pattern).test('提前退订'), true);
  assert.equal(fields.cost.min, '0.01');
  assert.ok(nodes.get('payment-amount-label').textContent.includes('已收到退款'));
  fields.charge_type.value = 'correction';
  card._paymentTypeChanged();
  assert.ok(nodes.get('payment-amount-label').textContent.includes('原付款总金额'));
  assert.equal(nodes.get('payment-date-label').textContent, '更正后的实际付款日期');
  assert.equal(nodes.get('payment-description-label').textContent, '更正原因（必填）');
  assert.ok(nodes.get('payment-help').textContent.includes('原错误账期将被替换'));
  fields.charge_type.value = 'extra_quota';
  card._paymentTypeChanged();
  assert.equal(fields.bill_id.required, false);
  assert.equal(fields.bill_id.disabled, true);
  assert.equal(fields.description.required, false);
  assert.equal(nodes.get('payment-description-label').textContent, '说明（选填）');
  assert.equal(new RegExp(fields.description.pattern).test(''), true);
  fields.charge_type.value = 'renewal';
  card._paymentTypeChanged();
  assert.equal(nodes.get('payment-description').hidden, true);
  assert.equal(fields.description.required, false);
});
test('date correction uses actual-payment revision, never adjustment timestamp', () => {
  assert.deepEqual({...api.dcPaymentDate('correction', '2026-10-09')}, {corrected_paid_at: '2026-10-09'});
  for (const type of ['refund', 'renewal', 'extra_quota']) {
    assert.deepEqual({...api.dcPaymentDate(type, '2026-10-09')}, {paid_at: '2026-10-09'});
  }
});
test('correction prefills effective date and corrected total, not original wrong fields', () => {
  const fields = {charge_type: {value:'correction'}, bill_id: {value:'current'}, cost: {}, paid_at: {}};
  const card = new api.DeviceCompanionCard();
  card.content = {getElementById: () => ({elements:fields})};
  card._lastAttrs = {
    service_payments:[{id:'current', amount:280, paid_at:'2026-10-09'}],
    service_adjustments:[{bill_id:'current', amount:-30}, {bill_id:'other', amount:100}]
  };
  card._prefillBillCorrection();
  assert.equal(fields.cost.value, '250.00');
  assert.equal(fields.paid_at.value, '2026-10-09');
  fields.charge_type.value = 'refund';
  fields.cost.value = '10';
  card._prefillBillCorrection();
  assert.equal(fields.cost.value, '10');
});
test('CSV keeps date revision audit while exporting only effective paid coverage', () => {
  const revision = {id:'fix', bill_id:'current', operation:'correction', amount:0, paid_at:'2026-10-11', description:'纠正付款日期', date_correction:{before:{paid_at:'2026-09-30', period_start:'2026-09-30', period_end:'2026-10-30'}, after:{paid_at:'2026-10-09', period_start:'2026-10-09', period_end:'2026-11-09'}}};
  const csv = api.dcBillCsv({service_payments:[{id:'current', payment_type:'renewal', amount:670, paid_at:'2026-10-09', period_start:'2026-10-09', period_end:'2026-11-09', months_covered:1}], service_adjustments:[revision]}, 'sensor.test');
  assert.ok(csv.includes('"670.00","2026-10-09","2026-11-09","1"'));
  assert.ok(csv.includes('原错误账期已替换'));
  assert.ok(csv.includes('2026-09-30 更正为 2026-10-09'));
  assert.ok(!csv.includes('"670.00","2026-09-30","2026-10-30"'));
});

test('expired gifts retain a renewal entry, canceled gifts and parents do not', () => {
  for (const status of ['active', 'expired']) {
    assert.equal(api.dcPerkCanRenew({id:'music', status, is_retired:status === 'expired'}, {stored_status:'active'}), true);
  }
  for (const status of ['canceled', 'archived', 'lost', 'gifted', 'sold', 'scrapped']) {
    assert.equal(api.dcPerkCanRenew({id:'music', status}, {stored_status:'active'}), false);
    assert.equal(api.dcPerkCanRenew({id:'music', status:'expired'}, {stored_status:status}), false);
  }
  assert.equal(api.dcPerkCanRenew({id:'music', is_retired:true}, {stored_status:'active'}), false);
  assert.equal(api.dcPerkCanRenew({status:'active'}, {stored_status:'active'}), false);
});

test('gift synchronization excludes independent dates and cash amounts', () => {
  const sync = {...api.dcPerkPayload('music', true, 'old', 'old')};
  assert.deepEqual(sync, {perk_id:'music', follow_main_renewal:true});
  const manual = {...api.dcPerkPayload('music', false, '2026-10-10', '2027-10-10')};
  assert.deepEqual(manual, {perk_id:'music', follow_main_renewal:false, start_date:'2026-10-10', expiration_date:'2027-10-10'});
  assert.ok(!('cost' in sync) && !('cost' in manual));
});

function perkFormCard() {
  const nodes = new Map();
  const fields = {follow_main:{value:'true', focus() {}}, start_date:{value:'2026-10-10'}, expiration_date:{value:'2027-10-10'}};
  const form = {elements:fields, hidden:false, reset() {}, reportValidity:() => true};
  const card = new api.DeviceCompanionCard();
  card.content = {getElementById: id => {
    if (id === 'perk-form') return form;
    if (!nodes.has(id)) nodes.set(id, {});
    return nodes.get(id);
  }};
  card._lastAttrs = {stored_status:'active', purchase_date:'2025-10-08', today:'2026-10-11', renewal_period_start:'2026-10-10', current_period_start:'2025-10-08', expiration_date:'2027-10-10', accessories_list:[{id:'music', name:'音乐VIP', status:'expired', is_retired:true, purchase_date:'2025-10-08'}]};
  card._perkId = 'music';
  return {card, fields, form, nodes};
}

test('gift form opens without writes and uses the registered renewal rather than old active period', () => {
  const {card, fields, form, nodes} = perkFormCard();
  card._callAction = () => assert.fail('opening must not save');
  card._openPerk('music');
  assert.equal(form.hidden, false);
  assert.equal(nodes.get('payment-form').hidden, true);
  assert.equal(nodes.get('perk-title').textContent, '续订权益 · 音乐VIP');
  assert.equal(nodes.get('perk-period').textContent, '同步为 2026-10-10 至 2027-10-10');
  assert.equal(fields.start_date.disabled, true);
  assert.equal(fields.expiration_date.required, false);
  fields.follow_main.value = 'false';
  card._perkModeChanged();
  assert.equal(fields.start_date.disabled, false);
  assert.equal(fields.expiration_date.required, true);
  assert.equal(nodes.get('perk-dates').hidden, false);
  assert.equal(nodes.get('perk-submit').textContent, '确认登记');
});

test('gift retry preserves inputs and request ID, success closes form, busy blocks submit', async () => {
  const {card, fields, form} = perkFormCard();
  const calls = [];
  card._callAction = async (action, payload) => {calls.push({action, payload}); return calls.length > 1;};
  await card._submitPerk({preventDefault() {}});
  assert.equal(form.hidden, false);
  await card._submitPerk({preventDefault() {}});
  assert.equal(calls.length, 2);
  assert.equal(calls[0].action, 'renew_service_perk');
  assert.equal(calls[0].payload.request_id, calls[1].payload.request_id);
  assert.ok(!('start_date' in calls[0].payload));
  assert.ok(!('cost' in calls[0].payload));
  assert.equal(form.hidden, true);
  fields.follow_main.value = 'false';
  await card._submitPerk({preventDefault() {}});
  assert.ok(calls[2].payload.request_id !== calls[1].payload.request_id);
  assert.equal(calls[2].payload.expiration_date, '2027-10-10');
  card._busy = true;
  await card._submitPerk({preventDefault() {}});
  assert.equal(calls.length, 3);
});

test('gift entry preserves incumbent neutral buttons, responsive height and focus', () => {
  assert.match(source, /\.perk-actions \.action-btn-outline \{[^}]*background:rgba\(128,128,128,\.05\)[^}]*min-height:32px/);
  assert.match(source, /@media \(pointer:coarse\)[^\n]*\.perk-actions[^\n]*min-height:44px/);
  assert.ok(source.includes('#accessories-container button:focus-visible'));
  assert.ok(source.includes('isService && dcPerkCanRenew(acc, attrs)'));
});

function replacementCard(storage, item, callService, entity='sensor.purifier', user='a') {
  const { DeviceCompanionCard } = runtime({sessionStorage:storage});
  const card = new DeviceCompanionCard();
  const cost = {value:'', focus() {}};
  const form = {elements:{cost}, hidden:true, reportValidity:()=>true};
  const nodes = new Map([['replacement-form', form]]);
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, {});
    return nodes.get(id);
  };
  card.content = {getElementById:node, querySelectorAll:()=>[]};
  card.config = {entity};
  card._lastAttrs = {kind:'asset', consumables_list:[item]};
  card._hass = {user:{id:user}, states:{[entity]:{attributes:card._lastAttrs}}, callService};
  card._openReplacement(item.id);
  return {card, cost, form, node, submit:()=>card._submitReplacement({preventDefault(){}})};
}

function tabStorage() {
  const data = new Map();
  return {getItem:k=>data.get(k), setItem:(k,v)=>data.set(k,v), removeItem:k=>data.delete(k), data};
}

test('replacement persists before dispatch, prevents blank, retries unchanged across reload and isolates targets', async () => {
  const storage = tabStorage(), calls = [];
  const item = {id:'filter', name:'滤芯', price:100, replacement_revision:'0'};
  const service = async (domain, action, payload) => {
    assert.equal(storage.data.size, 1);
    assert.equal(domain, 'device_companion');
    assert.equal(action, 'replace_consumable');
    calls.push({...payload});
    if (calls.length === 1) throw new Error('连接已中断');
  };
  const first = replacementCard(storage, item, service);
  assert.equal(first.form.hidden, false);
  for (const invalid of ['', ' ', '-1', '1.234', 'NaN', 'Infinity']) {
    first.cost.value = invalid;
    await first.submit();
  }
  assert.equal(calls.length, 0);
  first.cost.value = '99.50';
  await first.submit();
  assert.equal(first.form.hidden, false);
  assert.equal(first.cost.readOnly, true);
  assert.match(first.node('replacement-status').textContent,/连接已中断/);
  assert.ok(calls[0].request_id);
  assert.equal(calls[0].expected_revision,'0');
  assert.equal(calls[0].cost,99.5);
  for (const [id, entity, user] of [['other'],['filter','sensor.other'],['filter','sensor.purifier','b']]) {
    const other = replacementCard(storage, {...item,id}, service, entity, user);
    assert.equal(other.cost.readOnly, false);
  }
  const retry = replacementCard(storage, {...item,price:130,replacement_revision:'changed'}, service);
  assert.equal(retry.cost.value,'99.50');
  assert.equal(retry.cost.readOnly,true);
  await retry.submit();
  assert.deepEqual(calls[1], calls[0]);
  assert.equal(retry.form.hidden,true);
  assert.equal(storage.data.size,0);
  retry.card._openReplacement('filter');
  retry.cost.value = '0';
  await retry.submit();
  assert.equal(calls[2].cost,0);
  assert.equal(calls[2].expected_revision,'changed');
  assert.notEqual(calls[2].request_id,calls[0].request_id);
});

test('replacement with a matching receipt closes without sending a second service call', async () => {
  const storage = tabStorage(), calls = [];
  const item = {id:'filter', price:100, replacement_revision:'0'};
  const service = async (_, __, payload) => { calls.push(payload); throw new Error('未收到回执'); };
  await replacementCard(storage, item, service).submit();
  const second = replacementCard(storage, {...item, replacement_revision:'new',
    last_replacement_request_id:calls[0].request_id, accumulated_cost:200}, service);
  assert.equal(second.form.hidden,true);
  assert.match(second.node('replacement-status').textContent,/已记账/);
  assert.equal(calls.length,1);
  assert.equal(storage.data.size,0);
});

test('replacement keeps request on storage failure, rejects double click and invalidates changed target', async () => {
  const storage = {getItem(){throw Error()},setItem(){throw Error()},removeItem(){throw Error()}};
  const item = {id:'filter', price:100};
  const calls = [];
  const service = async (_, __, payload) => { calls.push(payload); if(calls.length===1) throw Error('断线'); };
  const view = replacementCard(storage, item, service);
  await Promise.all([view.submit(),view.submit()]);
  assert.equal(calls.length,1);
  await view.submit();
  assert.deepEqual(calls[0], calls[1]);
  view.card._openReplacement(item.id);
  view.card.setConfig({entity:'sensor.other'});
  await view.submit();
  assert.equal(calls.length,2);
});

test('initial payment corrections and refunds reconcile with the signed CSV amount column', () => {
  const csv = api.dcBillCsv({service_payments:[{id:'first',payment_type:'initial',amount:100}],
    service_adjustments:[{id:'fix',bill_id:'first',operation:'correction',amount:20},
      {id:'refund',bill_id:'first',operation:'refund',amount:-10}]},'sensor.service');
  const rows = csv.trim().split('\r\n').slice(1).map(line=>line.split('","'));
  assert.deepEqual(rows.map(r=>Number(r[5])),[100,20,-10]);
  assert.equal(rows.reduce((sum,row)=>sum+Number(row[5]),0),110);
  assert.ok(rows.slice(1).every(r=>r.at(-1)==='first"'));
});

test('a new automatic registration invalidates an open manual form and a late receipt needs no retry', async () => {
  const storage = tabStorage(), calls = [];
  const item = {id:'filter', price:100, replacement_revision:'0', accumulated_cost:100};
  const view = replacementCard(storage, item, async (_, __, payload) => {
    calls.push(payload);
    throw new Error('未收到回执');
  });
  view.cost.value = '89';
  item.replacement_revision = 'automatic';
  item.accumulated_cost = 200;
  view.card._syncReplacement(item);
  assert.equal(view.cost.value, '89');
  assert.match(view.node('replacement-help').textContent, /200.00/);
  await view.submit();
  assert.equal(calls.length,0);
  assert.equal(view.form.hidden,true);
  assert.match(view.node('replacement-status').textContent,/核对/);
  view.card._openReplacement(item.id);
  await view.submit();
  assert.equal(calls.length, 1);
  assert.equal(view.form.hidden,false);
  item.last_replacement_request_id = calls[0].request_id;
  item.replacement_revision = 'manual';
  view.card._syncReplacement(item);
  assert.equal(view.form.hidden,true);
  assert.equal(storage.data.size,0);
  assert.match(view.node('replacement-status').textContent,/无需重试/);
});

test('renewal preview is read-only, ignores late responses and requires a fresh confirmation when shorter',async()=>{
  const fields={charge_type:{value:'renewal'},paid_at:{value:'2026-12-12'},months:{value:'2'},confirm_shortening:{}};
  const form={elements:fields}, nodes=new Map([['payment-form',form]]);
  const card=new api.DeviceCompanionCard();
  card.content={getElementById:id=>{if(!nodes.has(id))nodes.set(id,{});return nodes.get(id);}};
  card.config={entity:'sensor.test'};
  const requests=[];
  card._hass={callWS:payload=>new Promise((resolve,reject)=>requests.push({payload,resolve,reject})),
    callService(){throw new Error('preview must not write');}};
  const first=card._previewRenewal();
  assert.equal(requests[0].payload.service,'preview_renewal');
  assert.equal(requests[0].payload.return_response,true);
  assert.deepEqual({...requests[0].payload.service_data},{entity_id:'sensor.test',paid_at:'2026-12-12',months:2});
  fields.months.value='1';
  const second=card._previewRenewal();
  const response={previous_expiration:'2027-03-20',expiration_date:'2027-01-12',overlap_days:31,shortens:true,expected_renewal:'a'.repeat(64)};
  requests[1].resolve({response}); await second;
  requests[0].resolve({response:{...response,expiration_date:'2027-02-12',shortens:false}}); await first;
  assert.match(nodes.get('renewal-preview').textContent,/2027-03-20.*2027-01-12.*重叠 31 天.*缩短/);
  assert.equal(fields.confirm_shortening.required,true);
  assert.equal(card._renewalPayload(form),null);
  fields.confirm_shortening.checked=true;
  assert.deepEqual({...card._renewalPayload(form)},{months:1,expected_renewal:'a'.repeat(64),confirm_shortening:true});
  fields.months.value='3';
  assert.equal(card._renewalPayload(form),null);
  const offline=card._previewRenewal();
  assert.equal(fields.confirm_shortening.checked,false);
  requests[2].reject(new Error('连接断开'));await offline;
  assert.equal(card._renewalPayload(form),null);
  assert.equal(nodes.get('renewal-refresh').hidden,false);
  const refreshed=card._previewRenewal();
  requests[3].resolve({response:{...response,expiration_date:'2027-03-21',shortens:false}});
  await refreshed;
  assert.equal(fields.confirm_shortening.required,false);
  assert.equal(card._renewalPayload(form).months,3);
  card.config.entity='sensor.other';
  assert.equal(card._renewalPayload(form),null);
});

test('a legacy sub-cent bill is visible at its exact value and never silently prefilled with a rounded total',()=>{
  const card=new api.DeviceCompanionCard(), nodes=new Map();
  const fields={charge_type:{value:'correction'},paid_at:{},cost:{},bill_id:{value:'extra'},confirm_legacy:{}};
  nodes.set('payment-form',{elements:fields});
  card.content={getElementById:id=>{if(!nodes.has(id))nodes.set(id,{});return nodes.get(id);}};
  card._lastAttrs={service_charges:[{id:'extra',cost:12.345,paid_at:'2026-12-01',charge_type:'other'}]};
  card._prefillBillCorrection();
  assert.equal(fields.cost.value,'');
  assert.equal(fields.confirm_legacy.required,true);
  assert.match(nodes.get('legacy-amount').textContent,/12\.345/);
  card._lastAttrs.service_adjustments=[{bill_id:'extra',amount:-2.345,operation:'correction',legacy_original:'12.345'}];
  card._prefillBillCorrection();
  assert.equal(fields.confirm_legacy.required,false);
  assert.equal(fields.cost.value,'10.00');
  const csv=api.dcBillCsv(card._lastAttrs,'sensor.test');
  assert.ok(csv.includes('"12.345"') && csv.includes('"-2.345"'));
});

test('unknown filter reading has no monthly estimate and real empty filter stays visible',()=>{
  const sections=[];
  const {DeviceCompanionCard}=runtime({document:{createElement(){return {querySelector(){return null;}};}}});
  const card=new DeviceCompanionCard(),nodes=new Map();
  card.content={getElementById:id=>{
    if(!nodes.has(id)) nodes.set(id,{style:{setProperty(){}},classList:{add(){},remove(){}},setAttribute(){},
      querySelector:()=>null,querySelectorAll:()=>[],appendChild(section){sections.push(section);}});
    return nodes.get(id);
  }};
  const item={id:'filter',is_smart:true,percent:null,tracking_available:false,current_daily_cost:0};
  card.config={entity:'sensor.test'};
  card._hass={states:{'sensor.test':{state:'20',attributes:{kind:'asset',consumables_list:[item]}}}};
  card.updateData();
  assert.match(sections[0].innerHTML,/暂无读数/);
  assert.doesNotMatch(sections[0].innerHTML,/预计 ￥/);
  Object.assign(item,{tracking_available:true,percent:0,current_daily_cost:2});
  card.updateData();
  assert.match(sections[1].innerHTML,/0%.*预计 ￥2\.00/);
});

function detailCardFixture(runtimeApi=api) {
  const element=()=>({
    value:'',focus(){this.focused=true;},reset(){},reportValidity(){return true;},
    style:{setProperty(){}},classList:{add(){},remove(){}},setAttribute(){},
    querySelector(){return null;},querySelectorAll(){return [];},appendChild(){},
    addEventListener(type,handler){this[type]=handler;},
  });
  const nodes=new Map(), get=id=>{
    if(!nodes.has(id)) nodes.set(id,element());
    return nodes.get(id);
  };
  const card=new runtimeApi.DeviceCompanionCard();
  card.attachShadow=()=>({
    set innerHTML(template){
      for(const id of ['payment-form','perk-form','reversal-form','low-reminder-form']){
        const fields=template.split('<form id="'+id+'"')[1].split('</form>')[0];
        get(id).elements=Object.fromEntries([...fields.matchAll(/name="([^"]+)"/g)].map(([,name])=>[name,element()]));
      }
      for(const [,id] of template.matchAll(/<button[^>]+id="([^"]+)"/g))get(id).button=true;
    },
    getElementById:get,
    querySelectorAll:selector=>selector==='button'?[...nodes.values()].filter(node=>node.button):[],
  });
  card.setConfig({entity:'sensor.service'});
  card.initView();
  return {card,get};
}

test('renew form preserves typed cost and request identity after a refreshed preview',async()=>{
  const {card,get}=detailCardFixture();
  const writes=[];
  card._lastAttrs={renewal_price:10,renewal_months:1,plan_monthly_price:10,today:'2026-12-12',purchase_date:'2026-01-01'};
  card._hass={callWS:async()=>({response:{
    previous_expiration:'2027-03-20',expiration_date:'2027-01-12',overlap_days:31,
    shortens:!writes.length,expected_renewal:(writes.length?'b':'a').repeat(64)}})};
  card._callAction=async(action,payload)=>{writes.push({action,payload});return writes.length===2;};
  get('btn-renew-service').click();
  await Promise.resolve();
  const form=get('payment-form'), fields=form.elements;
  fields.cost.value='13.20';fields.cost.input();fields.months.change();
  assert.equal(fields.cost.value,'13.20');
  const submit=()=>form.submit({preventDefault(){}});
  await submit();assert.equal(writes.length,0);
  fields.confirm_shortening.checked=true;
  await submit();assert.equal(form.hidden,false);
  await get('renewal-refresh').click();
  await submit();
  assert.equal(writes.length,2);
  assert.equal(writes[0].action,'renew_service');
  assert.equal(writes[0].payload.cost,13.2);
  assert.equal(writes[0].payload.confirm_shortening,true);
  assert.notEqual(writes[0].payload.expected_renewal,writes[1].payload.expected_renewal);
  assert.equal(writes[0].payload.request_id,writes[1].payload.request_id);
  assert.equal(form.hidden,true);
});

function largeSubscription(count) {
  const payments=Array.from({length:count},(_,i)=>{
    const stamp=offset=>new Date(Date.UTC(1980,i+offset,1)).toISOString().slice(0,10);
    return {id:'p'+i,payment_type:i?'renewal':'initial',amount:10,paid_at:stamp(0),
      period_start:stamp(0),period_end:stamp(1),months_covered:1};
  });
  return {kind:'service',status:'active',friendly_name:'模拟订阅',today:'2026-12-13',
    service_payments:payments,service_charges:[],service_adjustments:[]};
}
const countBillRows=get=>(get('bill-rows').innerHTML.match(/class="bill-row"/g)||[]).length;

test('500 payments page without losing focus, page, or full signed CSV export',async()=>{
  let download,clicked=false;
  const {card,get}=detailCardFixture(runtime({
    Blob, URL:{createObjectURL(blob){download=blob;return 'blob:test';},revokeObjectURL(){}},
    setTimeout:fn=>fn(),
    document:{body:{append(){}},createElement:()=>({click(){clicked=true;},remove(){}})},
  }));
  const attrs=largeSubscription(500);
  attrs.service_history_mode='summary';
  attrs.service_payments[0].description='<img src=x onerror=1>';
  const state={state:'1840',attributes:attrs};
  const hass={states:{'sensor.service':state}};
  card.hass=hass;
  get('bill-history').open=true;
  assert.equal(get('bill-count').textContent,' · 500 笔');
  assert.match(get('bill-info').textContent,/历史记录只保留账单摘要/);
  assert.equal(get('bill-prev').disabled,true);
  assert.equal(get('bill-next').disabled,false);
  assert.equal(countBillRows(get),20);
  assert.match(get('bill-rows').innerHTML,/data-bill-id="p499"/);
  assert.doesNotMatch(get('bill-rows').innerHTML,/data-bill-id="p0"/);
  get('bill-next').click();
  assert.equal(get('bill-range').textContent,'第 21–40 笔，共 500 笔');
  const rendered=get('bill-rows').innerHTML;
  let writes=0;
  Object.defineProperty(get('bill-rows'),'innerHTML',{
    configurable:true,get(){return rendered;},set(){writes++;},
  });
  card.hass={...hass,states:{...hass.states,'sensor.unrelated':{state:'on'}}};
  assert.equal(writes,0);
  delete get('bill-rows').innerHTML;
  state.attributes={...attrs,service_payments:attrs.service_payments.slice(),expiry_reminders:true};
  card.hass=hass;
  assert.equal(get('bill-page').value,'1');
  assert.equal(get('bill-history').open,true);
  assert.match(get('bill-info').textContent,/7 天/);
  get('bill-page').change({target:{value:'24'}});
  assert.equal(countBillRows(get),20);
  assert.equal(get('bill-next').disabled,true);
  assert.match(get('bill-rows').innerHTML,/data-bill-id="p0"/);
  assert.doesNotMatch(get('bill-rows').innerHTML,/<img/);
  get('bill-next').click();
  assert.equal(get('bill-page').value,'24');
  get('bill-export').click();
  assert.ok(download && clicked);
  let csv=await download.text();
  assert.equal(csv.trim().split('\r\n').length,501);
  assert.match(csv,/"p499"/);
  assert.match(csv,/"p0"/);
  state.attributes.service_adjustments.push({id:'r0',bill_id:'p0',operation:'refund',amount:-2.5,paid_at:'2026-12-13'});
  card.hass=hass;
  assert.equal(get('bill-page').value,'0');
  assert.match(get('bill-rows').innerHTML,/关联原账单：p0/);
  get('bill-page').change({target:{value:'25'}});
  assert.equal(countBillRows(get),1);
  get('bill-export').click();
  csv=await download.text();
  assert.equal(csv.trim().split('\r\n').length,502);
  assert.ok(csv.includes('"-2.50"'));
  get('bill-prev').click();
  assert.equal(get('bill-page').value,'24');
});

test('jump to a sub-cent bill on a later page, select the right original, and keep raw money',()=>{
  const {card,get}=detailCardFixture();
  const attrs=largeSubscription(42);
  attrs.service_payments[1].amount=12.345;
  const before=JSON.stringify(attrs);
  const hass={states:{'sensor.service':{state:'12',attributes:attrs}}};
  card.hass=hass;
  assert.equal(get('bill-review').hidden,false);
  assert.doesNotMatch(get('bill-rows').innerHTML,/12\.345/);
  get('bill-review').click();
  assert.equal(get('bill-page').value,'2');
  assert.equal(countBillRows(get),2);
  assert.match(get('bill-rows').innerHTML,/data-review[\s\S]*12\.345/);
  get('bill-rows').click({target:{closest:()=>({dataset:{billId:'p1'}})}});
  const fields=get('payment-form').elements;
  assert.equal(fields.bill_id.value,'p1');
  assert.match(fields.bill_id.innerHTML,/value="p41"/);
  assert.match(get('payment-status').textContent,/核对原值/);
  fields.charge_type.value='correction';
  fields.charge_type.change();
  assert.equal(fields.bill_id.value,'p1');
  assert.equal(fields.confirm_legacy.required,true);
  assert.match(get('legacy-amount').textContent,/12\.345/);
  assert.equal(JSON.stringify(attrs),before);
  attrs.service_adjustments=[{id:'fix',bill_id:'p1',operation:'correction',legacy_original:'12.345',amount:-2.345}];
  card.hass=hass;
  assert.equal(get('bill-review').hidden,true);
});

test('pager restores boundary actions after saving and clears stale data on an entity switch',async()=>{
  const {card,get}=detailCardFixture();
  const attrs=largeSubscription(21);
  let finish;
  card.hass={states:{'sensor.service':{state:'12',attributes:attrs}},
    callService:()=>new Promise(resolve=>{finish=resolve;})};
  get('btn-record-service-charge').click();
  assert.equal(get('payment-form').elements.bill_id.innerHTML,'');
  get('bill-next').click();
  const saved=card._callAction('record_service_charge',{cost:10});
  assert.equal(get('bill-page').disabled,true);
  get('bill-prev').click();
  assert.equal(get('bill-page').value,'1');
  finish();
  assert.equal(await saved,true);
  assert.equal(get('bill-page').disabled,false);
  assert.equal(get('bill-prev').disabled,false);
  assert.equal(get('bill-next').disabled,true);
  get('bill-history').open=true;
  card.setConfig({entity:'sensor.other'});
  assert.equal(get('bill-history').open,false);
  assert.equal(get('bill-history').hidden,true);
  assert.equal(card._lastAttrs,null);
  card.hass={states:{'sensor.other':{state:'100',attributes:largeSubscription(10)}}};
  assert.equal(countBillRows(get),10);
  assert.equal(get('bill-pager').hidden,true);
  assert.equal(get('bill-range').hidden,true);
  assert.equal(get('bill-export').disabled,false);
  assert.doesNotMatch(get('bill-info').textContent,/只保留账单摘要/);
  card.hass={states:{'sensor.other':{state:'100',attributes:{kind:'service',service_payments:[null,[]]}}}};
  assert.equal(get('bill-export').disabled,true);
  assert.match(get('bill-rows').innerHTML,/尚无付款明细/);
  card.hass={states:{'sensor.other':{state:'12',attributes:{kind:'asset'}}}};
  assert.equal(get('bill-history').hidden,true);
  assert.equal(get('bill-rows').innerHTML,'');
});

test('summary-only restored or partial state blocks a misleading export until live rows return',()=>{
  const {card,get}=detailCardFixture();
  const attrs={kind:'service',service_history_mode:'summary',service_payment_count:2,service_charge_count:0,service_adjustment_count:0};
  const hass={states:{'sensor.service':{state:'1',attributes:attrs}}};
  for(const bills of [undefined,largeSubscription(1).service_payments,[null,{amount:10}]]){
    attrs.service_payments=bills;
    card.hass=hass;
    assert.equal(get('bill-export').disabled,true);
    assert.match(get('bill-rows').innerHTML,/实时账单尚未载入完整/);
    assert.doesNotMatch(get('bill-rows').innerHTML,/尚无付款明细/);
    assert.doesNotThrow(()=>get('bill-export').click());
  }
  attrs.service_payments=largeSubscription(2).service_payments;
  card.hass=hass;
  assert.equal(get('bill-export').disabled,false);
  assert.equal(countBillRows(get),2);
  attrs.service_history_mode='oversized';
  card.hass=hass;
  assert.match(get('bill-info').textContent,/可能无法保存/);
  assert.equal(get('bill-export').disabled,false);
});

function reversalFixture(overrides={}) {
  const {card,get}=detailCardFixture(runtime({console:{error(){}}}));
  const attrs=largeSubscription(1);
  attrs.service_adjustments=[
    {id:'c',operation:'correction',paid_at:'2026-12-12',bill_id:'p0',amount:2,description:'补差额'},
    {id:'r',operation:'refund',paid_at:'2026-12-12',bill_id:'p0',amount:-1,description:'<img onerror=1>'},
  ];
  const requests=[];
  const plan={bill_id:'p0',adjustment_id:'r',operation:'refund',expected_revision:'a'.repeat(64),
    previous_amount:'11',restored_amount:'12',delta:'1',previous_expiration:'2027-01-09',expiration_date:'2027-01-09',
    previous_paid_at:'1980-01-01',restored_paid_at:'1980-01-01',changed_perks:0};
  const hass={
    services:{device_companion:{preview_adjustment_reversal:{},reverse_service_adjustment:{}}},
    states:{'sensor.service':{state:'123',attributes:attrs}},
    callWS:async data=>{requests.push(data);return {response:plan};},
    callService:async(domain,service,data)=>{requests.push({domain,service,data});},
    ...overrides,
  };
  card.hass=hass;
  const button={dataset:{billId:'p0',adjustmentId:'r'},focus(){this.focused=true;}};
  const click=(target=button)=>get('bill-rows').click({target:{closest:()=>target}});
  const form=get('reversal-form');
  return {card,get,button,attrs,hass,plan,click,form,requests,submit:()=>form.submit({preventDefault(){}})};
}

test('reversal preview, explicit reason, retry identity and exact target survive a lost response',async()=>{
  const {card,get,button,click,form,submit,hass,requests}=reversalFixture();
  const rows=get('bill-rows').innerHTML;
  assert.match(rows,/data-adjustment-id="r"/);
  assert.doesNotMatch(rows,/data-adjustment-id="c"|<img/);
  await click();
  assert.equal(requests.length,1);
  assert.equal(requests[0].service,'preview_adjustment_reversal');
  assert.equal(requests[0].return_response,true);
  assert.deepEqual({...requests[0].service_data},{entity_id:'sensor.service',bill_id:'p0',adjustment_id:'r'});
  assert.match(get('reversal-preview').textContent,/11\.00 → ￥12\.00/);
  assert.match(get('reversal-preview').textContent,/到期日不变/);
  form.elements.reason.value=' ';
  await submit();
  assert.equal(requests.length,1);
  form.elements.reason.value='  重复登记  ';
  const calls=[];
  hass.callService=async(domain,service,data)=>{
    calls.push({...data});
    assert.equal(domain,'device_companion');
    assert.equal(service,'reverse_service_adjustment');
    if(calls.length===1) throw new Error('断线');
  };
  const first=submit();
  assert.equal(form.elements.reason.disabled,true);
  await Promise.all([first,submit()]);
  assert.equal(calls.length,1);
  assert.equal(form.hidden,false);
  assert.equal(form.elements.reason.disabled,false);
  assert.match(get('reversal-status').textContent,/断线/);
  await submit();
  assert.equal(calls.length,2);
  assert.deepEqual(calls[0],calls[1]);
  assert.ok(calls[0].request_id);
  assert.deepEqual(calls[1],{request_id:calls[0].request_id,entity_id:'sensor.service',bill_id:'p0',
    adjustment_id:'r',expected_revision:'a'.repeat(64),description:'重复登记'});
  assert.equal(form.hidden,true);
  assert.equal(button.focused,true);
  assert.equal(card._reversal,null);
  assert.match(get('reversal-status').textContent,/已撤销/);
});

test('cancel, config switch and mismatched reversal previews cannot enable stale submission',async()=>{
  const wait=[];
  const {card,get,click,form,plan,submit,requests}=reversalFixture({callWS:()=>new Promise(resolve=>wait.push(resolve))});
  const first=click();
  assert.equal(get('reversal-submit').disabled,true);
  get('reversal-cancel').click();
  wait.shift()({response:plan});
  await first;
  assert.equal(form.hidden,true);
  const second=click();
  wait.shift()({response:{...plan,adjustment_id:'wrong'}});
  await second;
  assert.equal(get('reversal-submit').disabled,true);
  assert.equal(get('reversal-refresh').hidden,false);
  form.elements.reason.value='测试';
  await submit();
  const retry=get('reversal-refresh').click();
  card.setConfig({entity:'sensor.other'});
  wait.shift()({response:plan});
  await retry;
  await submit();
  assert.equal(form.hidden,true);
  assert.equal(card._reversal,null);
  assert.equal(requests.length,0);
});

test('page-independent latest adjustment, restored legacy review, and signed audit CSV',()=>{
  const {card,get,attrs,hass}=reversalFixture();
  const undo={id:'u1',bill_id:'p0',operation:'reversal',reverses_id:'r',amount:1,paid_at:'2026-12-13',
    description:'填错退款'};
  attrs.service_adjustments.push(undo);
  card.hass=hass;
  assert.match(get('bill-rows').innerHTML,/data-adjustment-id="c"/);
  assert.doesNotMatch(get('bill-rows').innerHTML,/data-adjustment-id="r"|data-adjustment-id="u1"/);
  const csv=api.dcBillCsv(attrs,'sensor.service');
  assert.equal(csv.trim().split('\r\n').length,5);
  assert.match(csv,/"撤销调整","1\.00".*撤销调整 r.*填错退款.*"p0"/);
  assert.match(csv,/"退款","-1\.00".*已撤销/);
  const many=largeSubscription(40);
  many.service_payments[0].amount=12.345;
  many.service_adjustments=[
    {id:'old',bill_id:'p0',operation:'correction',amount:-2.345,paid_at:'1979-12-01',legacy_original:'12.345'},
    {id:'rev',bill_id:'p0',operation:'reversal',amount:2.345,reverses_id:'old',paid_at:'2026-12-13'},
  ];
  hass.states['sensor.service'].attributes=many;
  card.hass=hass;
  assert.equal(get('bill-review').hidden,false);
  get('bill-review').click();
  assert.match(get('bill-rows').innerHTML,/12\.345/);
  assert.doesNotMatch(get('bill-rows').innerHTML,/data-adjustment-id/);
  assert.ok(api.dcBillCsv(many,'sensor.service').includes('"2.345"'));
});

test('date reversal reports effective date and perks, and older backends hide the action',async()=>{
  const {card,get,click,attrs,hass,plan}=reversalFixture();
  attrs.service_adjustments.pop();
  Object.assign(plan,{operation:'correction',adjustment_id:'c',delta:'-2',previous_amount:12,restored_amount:10,
    restored_paid_at:'1979-12-30',expiration_date:'2026-12-30',changed_perks:2});
  card.hass=hass;
  await click({dataset:{billId:'p0',adjustmentId:'c'}});
  const result=get('reversal-preview').textContent;
  assert.match(result,/1980-01-01 → 1979-12-30/);
  assert.match(result,/2027-01-09 → 2026-12-30/);
  assert.match(result,/2 项赠送权益/);
  get('reversal-cancel').click();
  hass.services={};
  card.hass=hass;
  assert.doesNotMatch(get('bill-rows').innerHTML,/data-adjustment-id/);
  assert.match(get('bill-rows').innerHTML,/退款 \/ 更正/);
});

test('jump to the original across pages and close a preview made obsolete by another tab',async()=>{
  const {get,card,attrs,hass,click,form}=reversalFixture();
  attrs.service_payments=largeSubscription(43).service_payments;
  card.hass=hass;
  const index=get('bill-rows').innerHTML.match(/data-original-index="(\d+)"/)[1];
  let focused;
  get('bill-rows').querySelector=selector=>({focus(){focused=selector;}});
  await click({dataset:{originalIndex:index}});
  assert.equal(get('bill-page').value,'2');
  assert.equal(focused,'[data-bill-index="44"]');
  assert.match(get('bill-rows').innerHTML,/data-bill-id="p0"/);
  get('bill-page').change({target:{value:'0'}});
  await click();
  assert.equal(form.hidden,false);
  attrs.service_adjustments.push({id:'u',bill_id:'p0',operation:'reversal',reverses_id:'r',amount:1,paid_at:'2026-12-13'});
  card.hass=hass;
  assert.equal(form.hidden,true);
  assert.equal(card._reversal,null);
  assert.match(get('reversal-status').textContent,/已撤销/);
  attrs.service_payments.push({...attrs.service_payments[0]});
  card.hass=hass;
  assert.doesNotMatch(get('bill-rows').innerHTML,/data-original-index/);
});
test("detail card only enables maintenance for compatible physical records, including removed accessory costs",()=>{
  const nodes=new Map(), card=new api.DeviceCompanionCard();
  card.content={getElementById:id=>{
    if (!nodes.has(id)) nodes.set(id,{style:{setProperty(){}},classList:{add(){},remove(){}},setAttribute(){},querySelector:()=>null,querySelectorAll:()=>[]});
    return nodes.get(id);
  }};
  card.config={entity:"sensor.pc"};
  const attrs={kind:"asset",main_net_investment:100,total_accessory_net:12};
  const state={state:"10",attributes:attrs};
  card._hass={states:{"sensor.pc":state}};
  card.updateData();
  const panel=nodes.get("maintenance");
  assert.ok(panel.hidden);
  Object.assign(attrs,{repair_count:1,warranty:{status:"unset"}});
  card.updateData();
  assert.equal(panel.hidden,false);
  assert.equal(panel.context.entityId,"sensor.pc");
  assert.equal(panel.context.attrs,attrs);
  assert.match(nodes.get("financial-grid").innerHTML,/￥112\.00/);
  state.state="unavailable";
  card.updateData();
  assert.equal(panel.context.offline,true);
  for(const kind of ["memorial","event","service"]) {
    attrs.kind=kind;
    card.updateData();
    assert.ok(panel.hidden);
  }
  card.setConfig({entity:"sensor.other"});
  assert.equal(panel.context,null);
});

function reminderFixture(callService) {
  const sections=[];
  const local=runtime({document:{createElement:()=>({
    querySelector(name) {
      if(name!=="[data-low-reminder]") return null;
      return {addEventListener:(type,fn)=>{this[type]=fn;}};
    }
  })}});
  const {card,get}=detailCardFixture(local);
  get("consumables-container").appendChild=section=>sections.push(section);
  const settings={enabled:false,threshold:10,revision:"0",status:"normal"};
  const item={id:"paper",name:"滤纸 <b>",percent:60,remain:"60 天",tracking_available:true,low_reminder:settings};
  const sensor={state:"10", attributes:{kind:"asset",status:"active",consumables_list:[item]}};
  card.hass={user:{id:"u"},states:{"sensor.service":sensor},callService};
  const form=get("low-reminder-form");
  const submit=()=>form.submit({preventDefault(){}});
  return {card,get,sections,item,sensor,settings,form,fields:form.elements,submit};
}

test("detail card uses the per-item level, keeps names safe, and preserves inputs through live updates",async()=>{
  const calls=[];
  const {card,get,sections,item,settings,fields,submit,form}=reminderFixture(async(...args)=>calls.push(args));
  assert.match(sections[0].innerHTML,/设置提醒/);
  assert.doesNotMatch(sections[0].innerHTML,/<b>/);
  sections[0].click();
  assert.equal(form.hidden,false);
  assert.equal(fields.threshold.value,"10");
  assert.equal(fields.enabled.checked,false);
  fields.enabled.checked=true;
  fields.threshold.value="25";
  Object.assign(item,{percent:8,remain:"8 天",replacement_due:true});
  settings.status="low";
  card.updateData();
  assert.match(sections.at(-1).innerHTML,/余量偏低/);
  assert.equal(fields.threshold.value,"25");
  await submit();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[["device_companion","set_consumable_reminder",{
    entity_id:"sensor.service",cons_id:"paper",expected_revision:"0",enabled:true,threshold:25
  }]]);
  assert.equal(form.hidden,true);
  assert.match(get("low-reminder-status").textContent,/已保存/);
});

test("invalid thresholds, offline target, settings conflicts and removed consumables cannot write",async()=>{
  const {card,get,sections,settings,fields,submit,form,sensor,item}=reminderFixture(()=>assert.fail("unexpected write"));
  sections[0].click();
  const status=get("low-reminder-status");
  for(const bad of ["", "-1", "10.1", "1e2", "99.1", "100"]){
    fields.threshold.value=bad;
    await submit();
    assert.match(status.textContent,/整数/);
  }
  fields.threshold.value="6";
  sensor.state="unavailable";
  await submit();
  assert.match(status.textContent,/暂不可用/);
  sensor.state="15";
  Object.assign(settings,{enabled:true,threshold:30,revision:"next"});
  card.updateData();
  await submit();
  assert.match(status.textContent,/重新打开/);
  assert.equal(form.hidden,false);
  item.show_on_card=false;
  card.updateData();
  assert.ok(form.hidden);
  assert.equal(card._lowReminder,null);
});

test("a lost acknowledgement can be checked without reapplying preferences or disturbing a payment",async()=>{
  let calls=0;
  const {card,get,sections,settings,fields,submit,form}=reminderFixture(async()=>{calls++;throw new Error("断线");});
  sections[0].click();
  fields.threshold.value="0";
  fields.enabled.checked=true;
  get("replacement-status").textContent="另一笔换新待确认";
  await submit();
  assert.equal(get("low-reminder-status").textContent,"断线");
  assert.equal(get("low-reminder-fields").disabled,false);
  assert.equal(fields.threshold.value,"0");
  Object.assign(settings,{enabled:true,threshold:0,revision:"updated"});
  card.updateData();
  assert.match(sections.at(-1).innerHTML,/仅耗尽提醒/);
  await submit();
  assert.equal(calls,1);
  assert.equal(form.hidden,true);
  assert.match(get("low-reminder-status").textContent,/已生效/);
  assert.equal(get("replacement-status").textContent,"另一笔换新待确认");
});

test("double click and late response after switching the card cannot affect a second entity",async()=>{
  let resolve, count=0;
  const {card,get,sections,fields,submit}=reminderFixture(()=>new Promise(done=>{resolve=done;count++;}));
  sections[0].click();
  fields.enabled.checked=true;
  const pending=submit();
  await submit();
  assert.equal(count,1);
  assert.equal(get("low-reminder-fields").disabled,true);
  card.setConfig({entity:"sensor.second"});
  resolve();
  await pending;
  assert.equal(get("low-reminder-status").textContent,"");
  assert.equal(card._lowReminder,null);
});

test("smart empty, unavailable, recovery wait and inactive are visually distinct",()=>{
  const {card,sections,item,settings,sensor}=reminderFixture();
  Object.assign(item,{is_smart:true,tracking_available:false,percent:null});
  Object.assign(settings,{enabled:true,status:"unavailable"});
  card.updateData();
  assert.match(sections.at(-1).innerHTML,/读数无效/);
  assert.doesNotMatch(sections.at(-1).innerHTML,/已耗尽|预计 ￥/);
  Object.assign(item,{tracking_available:true,percent:0,replacement_due:true});
  settings.status="empty";
  card.updateData();
  assert.match(sections.at(-1).innerHTML,/已耗尽/);
  settings.status="waiting";
  card.updateData();
  assert.match(sections.at(-1).innerHTML,/已登记换新，等待读数恢复/);
  sensor.attributes.status="idle";
  card.updateData();
  assert.match(sections.at(-1).innerHTML,/提醒已暂停/);
  delete item.low_reminder;
  card.updateData();
  assert.doesNotMatch(sections.at(-1).innerHTML,/data-low-reminder/);
});

function diagnosticCard(callWS) {
  const fixture=detailCardFixture();
  const hass={
    user:{id:"first"}, services:{device_companion:{diagnose_record:{}}},
    states:{"sensor.service":{state:"15", attributes:{kind:"event"},last_updated:"start"}},
    callWS,
  };
  fixture.card.hass=hass;
  const panel=fixture.get("data-check");
  return {...fixture,hass,panel,status:fixture.get("check-status"),rows:fixture.get("check-issues")};
}

test("record checks are on demand, read only, escaped and invalidated on a new state",async()=>{
  const requests=[];
  const {card,hass,panel,get,rows,status}=diagnosticCard(async msg=>{
    requests.push(msg);
    return {response:{errors:1,warnings:0,issues:[{level:"error",label:"耗材 <img>",message:"核对 <script>"}]}};
  });
  assert.equal(panel.hidden,false);
  assert.equal(requests.length,0);
  panel.open=true;
  await panel.toggle();
  assert.deepEqual(JSON.parse(JSON.stringify(requests[0])),{
    type:"call_service",domain:"device_companion",service:"diagnose_record",
    service_data:{entity_id:"sensor.service"},return_response:true,
  });
  assert.match(status.textContent,/1 项异常/);
  assert.match(rows.innerHTML,/耗材 &lt;img&gt;/);
  assert.doesNotMatch(rows.innerHTML,/<script>/);
  card.hass=hass;
  assert.equal(requests.length,1);
  hass.states["sensor.service"].last_updated="later";
  card.hass=hass;
  assert.match(status.textContent,/已更新/);
  assert.equal(rows.innerHTML,"");
  await get("check-again").click();
  assert.equal(requests.length,2);
  hass.services.device_companion={};
  card.hass=hass;
  assert.equal(panel.hidden,true);
  assert.equal(rows.innerHTML,"");
  assert.equal(panel.open,false);
});

test("record checks handle unavailable action, malformed response and retry without exposing errors",async()=>{
  let attempt=0;
  const {panel,get,status}=diagnosticCard(async()=>{
    attempt++;
    if(attempt===1) throw new Error("private error");
    if(attempt===2) return {response:{issues:[]}};
    return {response:{errors:0,warnings:0,issues:[]}};
  });
  panel.open=true;
  await panel.toggle();
  assert.match(status.textContent,/重试/);
  assert.doesNotMatch(status.textContent,/private/);
  const retry=get("check-again");
  assert.equal(retry.disabled,false);
  await retry.click();
  assert.match(status.textContent,/重试/);
  await retry.click();
  assert.match(status.textContent,/未发现异常/);
});

test("in-flight record checks cannot cross entities, users or state changes",async()=>{
  for(const change of ["user","entity","updated","missing"]) {
    let finish,requests=0;
    const {card,hass,panel,get,rows,status}=diagnosticCard(()=>{
      requests++;
      return new Promise(resolve=>{finish=resolve;});
    });
    panel.open=true;
    const pending=panel.toggle();
    assert.equal(get("check-again").disabled,true);
    await get("check-again").click();
    assert.equal(requests,1);
    if(change==="user") hass.user.id="second";
    if(change==="entity") card.setConfig({entity:"sensor.other"});
    if(change==="updated") hass.states["sensor.service"].last_updated="newer";
    if(change==="missing") delete hass.states["sensor.service"];
    card.hass=hass;
    finish({response:{errors:0,warnings:1,issues:[{level:"warning",label:"旧记录",message:"另一用户"}]}});
    await pending;
    assert.equal(rows.innerHTML,"");
    assert.equal(get("check-again").disabled,false);
    if(change==="updated") assert.match(status.textContent,/已更新/);
    else assert.equal(status.textContent,"");
  }
});

test("detail card separates unavailable data, paid zero and negative costs in narrow or wide views",()=>{
  const nodes=new Map(),card=new api.DeviceCompanionCard();
  card.content={getElementById:key=>{
    if(!nodes.has(key))nodes.set(key,{style:{setProperty(){}},classList:{add(){},remove(){}},
      setAttribute(){},querySelector:()=>null,querySelectorAll:()=>[]});
    return nodes.get(key);
  }};
  const attrs={kind:"asset",category:"constructor",status:"active",daily_cost:9,main_net_investment:-12.5,
    accessories_list:[],total_accessory_net:20,total_consumable_cost:0,current_monthly_cost:0};
  const entity={state:"unavailable",attributes:attrs};
  card.config={entity:"sensor.t"};
  card._hass={states:{"sensor.t":entity}};
  for(const value of [null,undefined,"",false,Infinity,{},"invalid"]){
    attrs.historical_daily_cost=value;
    card.updateData();
    const rendered=nodes.get("financial-grid").innerHTML;
    assert.match(rendered,/历史日均成本<\/span><span class="stat-value">—/);
    assert.match(rendered,/￥-12.50/);
    assert.match(rendered,/￥7.50/);
    assert.doesNotMatch(rendered,/￥0.00/);
    assert.match(nodes.get("cost-breakdown").innerHTML,/历史月均.*—.*当前月度运行.*￥0.00/);
    assert.equal(nodes.get("days-value").textContent,"—");
    assert.equal(nodes.get("days-unit").textContent,"实体离线");
  }
  entity.state="0";
  attrs.historical_daily_cost=0;
  card.updateData();
  assert.equal(nodes.get("days-value").textContent,"0");
  assert.match(nodes.get("financial-grid").innerHTML,/￥0.00/);
  delete attrs.historical_daily_cost;
  card.updateData();
  assert.match(nodes.get("financial-grid").innerHTML,/￥9.00/);
  assert.match(nodes.get("cost-breakdown").innerHTML,/￥273.94/);
  card._hass.states={};
  card.updateData();
  assert.equal(nodes.get("category-tag").textContent,"陪伴");
  assert.equal(nodes.get("wearing-badge").style.display,"none");
});
