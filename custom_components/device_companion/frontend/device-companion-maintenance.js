/** Repair and warranty section for physical assets. Drafts survive unrelated hass updates. */
const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
const yuan = amount => Number.isFinite(amount) ? `￥${amount.toFixed(2)}` : "金额待核对";
const labels = {set_warranty:"保修设置",record_repair:"登记维修",correct_repair:"更正维修",void_repair:"撤销维修"};

function warrantyLabel(policy) {
  switch (policy?.status) {
    case "covered": return `保内 · 剩 ${policy.days_left} 天`;
    case "expiring": return `即将过保 · 剩 ${policy.days_left} 天`;
    case "due_today": return "今天到期 · 仍在保内";
    case "expired": return `已过保 ${Math.abs(policy.days_left)} 天`;
    case "invalid": return "截止日待核对";
    default: return "未设置保修";
  }
}

function plusYear(day) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return "";
  const current = new Date(`${day}T00:00:00Z`);
  if (!Number.isFinite(current.getTime()) || current.toISOString().slice(0,10) !== day ||
      current.getUTCFullYear() >= 9999) return "";
  const month = current.getUTCMonth();
  current.setUTCFullYear(current.getUTCFullYear() + 1);
  if (current.getUTCMonth() !== month) current.setUTCDate(0);
  return current.toISOString().slice(0,10);
}

function repairGroups(history, hidden) {
  const groups = new Map();
  for (const row of Array.isArray(history) ? history : []) {
    if (!row?.repair_id || hidden.has(row.accessory_id)) continue;
    if (!groups.has(row.repair_id)) groups.set(row.repair_id, []);
    groups.get(row.repair_id).push(row);
  }
  return Array.from(groups.values()).reverse().sort((a,b) =>
    String(b.at(-1).repaired_on).localeCompare(String(a.at(-1).repaired_on)));
}

function repairLine(rows, index, disabled) {
  const item = rows.at(-1);
  const voided = item.operation === "void";
  const notes = rows.slice(0,-1).reverse().map(row =>
    `<p>${esc(row.recorded_at)} ${row.operation === "record" ? "登记" : "更正"} · ${esc(row.repaired_on)} · ${row.covered ? "保内免费" : yuan(row.cost)}
     <br>${esc(row.fault)} → ${esc(row.work)} ${row.reason ? `<br>更正原因　${esc(row.reason)}` : ""}</p>`).join("");
  return `<article>
    <div class="row"><strong>${esc(item.target_name)} · ${esc(item.repaired_on)}</strong>
      <b>${voided ? "已撤销" : item.covered ? "保内免费" : yuan(item.cost)}</b></div>
    <p>故障　${esc(item.fault)}<br>维修　${esc(item.work)}</p>
    ${item.reason ? `<p>${esc(item.recorded_at)} ${voided ? "撤销" : "更正"}原因　${esc(item.reason)}</p>` : ""}
    ${notes ? `<details><summary>查看之前的记录（${rows.length - 1}）</summary>${notes}</details>` : ""}
    ${voided || disabled ? "" : `<div class="actions"><button data-action="correct_repair" data-index="${index}">更正</button>
      <button data-action="void_repair" data-index="${index}">撤销</button></div>`}
  </article>`;
}

function repairFields(draft, fields) {
  const {action, target, row, revision} = draft;
  const values = {expected_revision: revision};
  if (target?.id) values.accessory_id = target.id;
  if (action === "set_warranty") {
    if (fields.clear?.checked) return {...values, clear:true};
    if (!fields.expires_on.value) throw new Error("请选择保修截止日。");
    return {...values, expires_on:fields.expires_on.value, reminders:fields.reminders.checked};
  }
  if (row) {
    values.repair_id = row.repair_id;
    values.reason = fields.reason.value.trim();
    if (!values.reason) throw new Error("请填写原因。");
  }
  if (action === "void_repair") return values;
  values.repaired_on = fields.repaired_on.value;
  values.fault = fields.fault.value.trim();
  values.work = fields.work.value.trim();
  if (!values.repaired_on || !values.fault || !values.work) throw new Error("请填写维修日期、故障原因和维修内容。");
  values.covered = fields.covered.checked;
  const fee = values.covered ? "0" : fields.cost.value.trim();
  if (!/^\d+(?:\.\d{1,2})?$/.test(fee) || !Number.isFinite(Number(fee))) {
    throw new Error("请输入非负实付金额，最多两位小数。");
  }
  values.cost = fee;
  return values;
}

const template = `
  <style>
    :host { display:block; color:var(--dc-text-main); font-size:.83rem; line-height:1.55; overflow-wrap:anywhere; }
    :host([hidden]), [hidden] { display:none!important; }
    * { box-sizing:border-box; }
    #targets section:focus { outline:2px solid var(--primary-color,#397ed0); outline-offset:3px; border-radius:10px; }
    #panel { border:1px solid rgba(128,128,128,.16); border-radius:16px; padding:0 14px;
      background:rgba(var(--dc-theme-rgb),.035); }
    summary { cursor:pointer; min-height:44px; padding:12px 0; font-weight:600; }
    summary::marker { color:var(--dc-theme); }
    #overview { display:flex; flex-wrap:wrap; gap:4px 12px; justify-content:space-between; margin-top:6px; font-size:.78rem; }
    #overview span:first-child { color:var(--dc-text-sub); }
    #overview span.soon { color:var(--warning-color,#bf701a); }
    .row, .actions { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:6px 10px; }
    .actions { justify-content:flex-start; }
    section, article, h4 { padding:12px 0; border-top:1px solid rgba(128,128,128,.14); }
    article { position:relative; padding-left:16px; }
    article::before { content:""; position:absolute; left:0; top:18px; width:7px; height:7px; background:var(--dc-theme); border-radius:50%; }
    h4 { margin:0; font-size:.87rem; }
    p, #feedback, #warning { margin:5px 0 9px; color:var(--dc-text-sub); white-space:pre-wrap; }
    #feedback:empty, #warning:empty { display:none; }
    #feedback.error, #warning { color:var(--error-color,#b7423a); }
    form { background:var(--dc-bg-color); padding:12px; margin:0 0 12px; border-radius:12px; }
    fieldset { padding:0; margin:0; border:none; min-width:0; }
    label { display:block; margin:10px 0; }
    button, input, textarea { font:inherit; background:var(--dc-bg-color); color:inherit; min-height:44px;
      padding:8px 12px; border:1px solid rgba(128,128,128,.26); border-radius:10px; min-width:0; max-width:100%; }
    button { cursor:pointer; font-weight:600; }
    button.primary { border-color:var(--dc-theme); background:rgba(var(--dc-theme-rgb),.12); }
    button:hover { border-color:var(--dc-theme); }
    input:not([type=checkbox]), textarea { display:block; width:100%; margin-top:4px; font-size:1rem; }
    label.check { display:flex; gap:8px; align-items:center; min-height:44px; }
    input[type=checkbox] { width:20px; height:20px; min-height:0; accent-color:var(--dc-theme); flex:none; }
    :disabled { opacity:.6; cursor:default; }
    :focus-visible { outline:2px solid var(--dc-theme); outline-offset:2px; }
    #more { margin-bottom:12px; }
  </style>
  <details id="panel">
    <summary>维修与保修<span id="overview"></span></summary>
    <div id="warning" role="alert"></div>
    <div id="targets"></div>
    <form id="editor" hidden></form>
    <div id="feedback" role="status" aria-live="polite"></div>
    <h4>维修时间线</h4>
    <div id="history"></div>
    <button id="more" data-action="more" hidden>显示更多记录</button>
  </details>`;

function editorFields(action, target, row, today) {
  if (action === "set_warranty") {
    const policy = target.warranty;
    return `<label>保修截止日（含当天）<input type="date" name="expires_on" required min="${esc(target.purchase_date)}" value="${esc(policy.expires_on)}"></label>
      <button type="button" data-action="extend">截止日加一年</button>
      <label class="check"><input type="checkbox" name="reminders" ${policy.reminders ? "checked" : ""}>开启 HA 站内提醒</label>
      <p>可直接选日期。未填日期时，加一年从购入日算起。开启后在剩余 30 天、7 天、1 天和到期当天上午 9 点提醒。停用后不提醒。</p>
      ${policy.status === "unset" ? "" : '<label class="check"><input type="checkbox" name="clear">清除保修日期和提醒</label>'}`;
  }
  const reason = row ? `<label>${action === "void_repair" ? "撤销" : "更正"}原因<textarea name="reason" required rows="2" maxlength="200"></textarea></label>` : "";
  if (action === "void_repair") {
    return `<p>${esc(row.repaired_on)} · ${esc(row.fault)} · ${yuan(row.cost)}<br>确认后扣除这笔实付和次数，保留原记录。</p>${reason}`;
  }
  return `<label>维修日期<input type="date" name="repaired_on" required min="${esc(target?.purchase_date)}" max="${esc(today)}" value="${esc(row?.repaired_on || today)}"></label>
    <label>故障原因<textarea name="fault" required rows="2" maxlength="200">${esc(row?.fault)}</textarea></label>
    <label>维修内容<textarea name="work" required rows="2" maxlength="200">${esc(row?.work)}</textarea></label>
    <label class="check"><input type="checkbox" name="covered" ${row?.covered ? "checked" : ""}>保内免费维修（实付为零）</label>
    <label>实付金额（元）<input type="text" name="cost" required inputmode="decimal" placeholder="0.00" value="${esc(row?.cost)}"></label>
    <p>仅填本次实付，请扣除已在配件或耗材中记过的金额。</p>${reason}`;
}

class DeviceCompanionMaintenance extends HTMLElement {
  constructor() {
    super();
    const root = this.attachShadow({mode:"open"});
    root.innerHTML = template;
    this.get = id => root.getElementById(id);
    this.form = this.get("editor");
    root.addEventListener("click", event => {
      const button = event.target.closest("button[data-action]");
      if (button) this.openAction(button.dataset.action, Number(button.dataset.index));
    });
    this.form.addEventListener("change", () => this.syncForm());
    this.form.addEventListener("submit", event => {
      event.preventDefault();
      this.save();
    });
  }

  set context(value) {
    if (this.entityId !== value?.entityId) {
      this.entityId = value?.entityId;
      this.draft = this.attrs = null;
      this.limit = 10;
      this.form.hidden = true;
      this.form.innerHTML = "";
      this.get("panel").open = false;
      this.message("");
    }
    this.hass = value?.hass;
    if (!value) return;
    if (this.attrs === value.attrs && this.offline === value.offline) return;
    this.attrs = value.attrs;
    this.offline = value.offline;
    const a = this.attrs, policy = a.warranty;
    const soon = ["due_today","expiring"].includes(policy.status);
    this.get("overview").innerHTML = `<span class="${soon ? "soon" : ""}">主体 ${esc(warrantyLabel(policy))}</span>
      <span>维修 ${esc(a.repair_count)} 次 · ${yuan(a.repair_cost)}</span>`;
    const children = (Array.isArray(a.accessories_list) ? a.accessories_list : [])
      .filter(item => typeof item?.id === "string" && item.id);
    const hidden = new Set(children.filter(item => item.show_on_card === false).map(item => item.id));
    this.targets = [{id:"",name:"主体",warranty:policy,purchase_date:a.purchase_date},
      ...children.filter(item => item.warranty && !hidden.has(item.id))];
    const due = this.targets.slice(1).filter(item => !item.is_retired &&
      ["due_today","expiring"].includes(item.warranty.status));
    if (due.length && !a.is_terminal) {
      this.get("overview").innerHTML += `<span class="soon">${due.length} 件配件即将过保</span>`;
    }
    this.groups = repairGroups(a.repair_history, hidden);
    this.get("warning").textContent = this.offline ? "设备记录暂不可用，恢复后可保存。" :
      a.repair_history_invalid ? "维修历史不完整，请核对原始记录。已暂停维修写入。" : "";
    this.get("targets").innerHTML = this.targets.map((target,i) => {
      const w = target.warranty;
      return `<section>
        <div class="row"><strong>${esc(target.name)}</strong><span>${esc(warrantyLabel(w))}</span></div>
        <p>${w.expires_on ? `${esc(w.expires_on)} 截止 · ${w.reminders ? "已开启提醒" : "未开启提醒"}` : ""}
        ${target.repair_count ? `　维修 ${esc(target.repair_count)} 次 · ${yuan(target.repair_cost)}` : ""}</p>
        <div class="actions">
          <button class="primary" data-action="record_repair" data-index="${i}" ${a.repair_history_invalid ? "disabled" : ""}>登记维修</button>
          <button data-action="set_warranty" data-index="${i}">${w.expires_on ? "修改或延保" : "设置保修"}</button>
        </div></section>`;
    }).join("") + (hidden.size ? "<p>隐藏配件的维修仍计入合计，恢复显示后可查看明细。</p>" : "");
    this.renderHistory();
    this.syncForm();
  }

  warrantyTarget(id) {
    if (this.hidden || !this.attrs) return null;
    const index = this.targets.findIndex(item => item.id === id);
    if (index < 0) return null;
    this.get("panel").open = true;
    return this.get("targets").children[index];
  }

  renderHistory() {
    this.get("history").innerHTML = this.groups.slice(0,this.limit)
      .map((rows,index) => repairLine(rows,index,this.attrs.repair_history_invalid)).join("") || "<p>暂无可显示的维修记录</p>";
    this.get("more").hidden = this.groups.length <= this.limit;
  }

  message(text, error=false) {
    this.get("feedback").className = error ? "error" : "";
    this.get("feedback").textContent = text;
  }

  openAction(action, index) {
    if (action === "more") { this.limit += 10; this.renderHistory(); return; }
    if (this.draft?.busy) return;
    this.message("");
    if (action === "extend" && this.draft?.action === "set_warranty") {
      const field = this.form.elements.expires_on;
      if (field.disabled) return;
      const next = plusYear(field.value || this.draft.target.purchase_date);
      if (next) field.value = next;
      else this.message("请直接选择保修截止日。",true);
      return;
    }
    if (action === "cancel") {
      this.draft = null;
      this.form.hidden = true;
      this.form.innerHTML = "";
      this.syncForm();
      return;
    }
    if (this.draft || this.offline || !this.attrs) return;
    if (action !== "set_warranty" && this.attrs.repair_history_invalid) return;
    const editing = action === "correct_repair" || action === "void_repair";
    const row = editing ? this.groups[index].at(-1) : null;
    const target = editing ? null : this.targets[index];
    const revision = row?.id ?? (action === "set_warranty" ? target.warranty.revision : this.attrs.repair_revision);
    this.draft = {action, target, row, revision};
    this.form.innerHTML = `<fieldset><legend><strong>${labels[action]} · ${esc(row?.target_name ?? target?.name)}</strong></legend>
      ${editorFields(action, target, row, this.attrs.today)}
      <div class="actions"><button class="primary" type="submit">${action === "void_repair" ? "确认撤销" : "保存"}</button>
      <button type="button" data-action="cancel">取消</button></div></fieldset>`;
    this.form.hidden = false;
    this.syncForm();
    this.form.querySelector("input,textarea")?.focus();
  }

  syncForm() {
    for (const id of ["targets","history"]) {
      this.get(id).inert = Boolean(this.draft || this.offline);
    }
    if (!this.draft) return;
    const fields = this.form.elements;
    this.form.querySelector("fieldset").disabled = !!this.draft.busy;
    this.form.querySelector("[type=submit]").disabled = this.offline ||
      (this.draft.action !== "set_warranty" && !!this.attrs.repair_history_invalid);
    if (fields.cost) {
      if (fields.covered.checked) {
        this.draft.paidCost ??= fields.cost.value;
        fields.cost.value = "0.00";
      } else if (this.draft.paidCost !== undefined) {
        fields.cost.value = this.draft.paidCost;
        delete this.draft.paidCost;
      }
      fields.cost.disabled = fields.covered.checked;
    }
    if (fields.expires_on) {
      fields.expires_on.disabled = fields.reminders.disabled = !!fields.clear?.checked;
      this.form.querySelector('[data-action="extend"]').disabled = fields.expires_on.disabled;
    }
  }

  async save() {
    const draft = this.draft;
    if (!draft || draft.busy || this.offline || !this.hass) return;
    if (draft.action !== "set_warranty" && this.attrs.repair_history_invalid) return;
    try {
      const data = repairFields(draft, this.form.elements);
      const signature = JSON.stringify(data);
      if (signature !== draft.signature) {
        draft.requestId = globalThis.crypto?.randomUUID?.() || `repair-${Date.now()}-${Math.random().toString(36).slice(2)}`;
        draft.signature = signature;
      }
      draft.busy = true;
      this.syncForm();
      this.message("正在保存…");
      await this.hass.callService("device_companion",draft.action,{
        entity_id:this.entityId, request_id:draft.requestId, ...data
      });
      if (this.draft !== draft) return;
      draft.busy = false;
      this.openAction("cancel");
      this.message(`${labels[draft.action]}已保存。`);
    } catch (error) {
      if (this.draft !== draft) return;
      draft.busy = false;
      this.syncForm();
      this.message(error?.message || "未收到保存结果。请先核对记录，原样重试不会重复入账。",true);
    }
  }
}

if (!customElements.get("device-companion-maintenance")) {
  customElements.define("device-companion-maintenance", DeviceCompanionMaintenance);
}
