import { dcShowImage, dcImageThumbnail, dcOpenImageManager, dcImageEditorSection } from "./device-companion-images.js";
import "./device-companion-maintenance.js?v=1.5.4";

/**
 * HomeAsset Companion Detail Card v1.5.4
 * Compatible with legacy V153 entities and the V2 lifecycle schema.
 */

const dcEscape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
function dcCardItems(items) {
  if (!Array.isArray(items)) return [];
  const hidden = new Set(items.filter(item => item?.id && item.show_on_card === false).map(item => item.id));
  return items.filter(item => item && typeof item === "object" && item.show_on_card !== false && !hidden.has(item.id));
}

function dcConsumableStatus(item, inactive) {
  const settings = item.low_reminder;
  if (!settings) return "";
  const label = settings.enabled ? (settings.threshold === 0 ? "仅耗尽提醒" : `提醒 ≤ ${settings.threshold}%`) : "设置提醒";
  let hint = "";
  if (inactive && settings.enabled) hint = "提醒已暂停";
  else if (settings.status === "waiting") hint = "已登记换新，等待读数恢复";
  else if (settings.status === "unavailable") hint = item.is_smart ? "读数无效，暂停判断" : "请核对启用日和周期";
  else if (settings.status === "empty") hint = item.is_smart ? "已耗尽" : "更换周期已到";
  else if (settings.status === "low") hint = "余量偏低";
  return `<div class="consumable-notice"><span>${hint}</span>
    <button type="button" class="action-btn-outline" data-low-reminder aria-label="${dcEscape(item.name || "耗材")}，${dcEscape(label)}">
      <ha-icon icon="${settings.enabled ? "mdi:bell-outline" : "mdi:bell-plus-outline"}"></ha-icon>${dcEscape(label)}
    </button></div>`;
}

const dcNumber = (value, fallback = 0) => { const parsed = Number(value); return Number.isFinite(parsed) ? parsed : fallback; };
// Presentation only. Never coerce an unavailable value, boolean or blank to a paid zero.
const dcMetric = value => ["string","number"].includes(typeof value) && String(value).trim()
  && Number.isFinite(Number(value)) ? Number(value) : null;
const dcMetricMoney = value => {
  const amount = dcMetric(value);
  return amount === null ? "—" : `￥${amount.toFixed(2)}`;
};
const dcNodeDate = (value) => {
  if (typeof value !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value) || value.startsWith("0000")) return "";
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value ? value : "";
};
const dcDailyCostNodes = (attrs) => {
  const labels = {active:"恢复使用",idle:"转为闲置",archived:"结束闲置 · 已封存",sold:"结束闲置 · 已售出",scrapped:"结束闲置 · 已报废",lost:"结束闲置 · 已遗失",gifted:"结束闲置 · 已赠出"};
  const nodes = (Array.isArray(attrs.lifecycle_cost_history) ? attrs.lifecycle_cost_history : [])
    .filter(node => node && typeof node === "object" && !Array.isArray(node)
      && Object.hasOwn(labels, node.to_status) && (node.to_status === "idle" || node.from_status === "idle"))
    .map(node => ({
      date:dcNodeDate(node.changed_at), status:node.to_status, label:labels[node.to_status],
      // Null/missing/booleans must not be rendered as a recorded zero. Signed
      // values preserve the existing calculation when recovery exceeds cost.
      amount:["number","string"].includes(typeof node.historical_daily_cost)
        && String(node.historical_daily_cost).trim() !== "" && Number.isFinite(Number(node.historical_daily_cost))
        ? Number(node.historical_daily_cost) : null,
    }));
  const currentDate = dcNodeDate(attrs.status_changed_at);
  if (attrs.status === "idle" && !nodes.some(node => node.status === "idle" && node.date === currentDate)) {
    nodes.push({date:currentDate, status:"idle", label:labels.idle, amount:null});
  }
  return nodes;
};
const dcDailyCostRows = (attrs) => {
  const nodes = dcDailyCostNodes(attrs);
  if (!nodes.length) return '<p class="daily-cost-note">尚无闲置节点。变更为「闲置持有」时，会记录日期和当时日均。</p>';
  return `<ol class="daily-cost-nodes">${nodes.map(node => `<li>
    <div class="daily-cost-node-label"><span>${dcEscape(node.label)}</span>${node.date ? `<time datetime="${dcEscape(node.date)}">${dcEscape(node.date)}</time>` : '<span class="daily-cost-node-date">日期未记录</span>'}</div>
    <span class="daily-cost-node-amount">${node.amount === null ? '当时日均未记录' : `当时日均 <strong>￥${node.amount.toFixed(2)}</strong>`}</span>
  </li>`).join("")}</ol>`;
};
const dcSafeIcon = (value) => /^mdi:[a-z0-9-]+$/i.test(String(value || "")) ? String(value) : "mdi:information-outline";
const dcSafeImageUrl = (value) => { const raw = String(value || "").trim(); return raw.startsWith("/api/device_companion/image/") || raw.startsWith("/local/") || raw.startsWith("http://") || raw.startsWith("https://") ? encodeURI(raw) : ""; };
const dcBillLabels = { initial: "首次付款", renewal: "续订付款", upgrade: "升级差价", extra_quota: "额外额度", other: "其他支出", refund: "退款", correction: "账单更正", reversal: "撤销调整" };
const dcPaymentDate = (type, value) => type === "correction" ? { corrected_paid_at: value } : { paid_at: value };
const dcPerkCanRenew = (perk, attrs) => {
  const stopped = new Set(["archived", "sold", "scrapped", "lost", "gifted", "canceled"]);
  return typeof perk.id === "string" && !!perk.id && !stopped.has(perk.status)
    && !(perk.is_retired && perk.status !== "expired")
    && !stopped.has(attrs.stored_status || attrs.status);
};
const dcPerkPayload = (perkId, follow, start, end) => ({
  perk_id: perkId, follow_main_renewal: follow,
  ...(follow ? {} : { start_date: start, expiration_date: end }),
});
const dcBillNote = (bill) => {
  const correction = bill.date_correction;
  const note = bill.undone ? `已撤销 · ${bill.description || "原调整"}` : bill.description || "";
  if (bill.type === "reversal") {
    const dates = correction?.after ? `，恢复付款日期 ${correction.after.paid_at}，账期 ${correction.after.period_start} 至 ${correction.after.period_end}` : "";
    return `撤销调整 ${bill.reverses_id}${dates}。原因为${note}`;
  }
  if (!correction?.before || !correction?.after) return note;
  if (bill.undone) return `${note}。当时的付款日期更正为 ${correction.after.paid_at}。`;
  return `${note || "账单更正"}；实际付款日期 ${correction.before.paid_at} 更正为 ${correction.after.paid_at}；更正后账期 ${correction.after.period_start} 至 ${correction.after.period_end}（原错误账期已替换）`;
};
const dcBillPageSize = 20;
const dcBillCounts = attrs => [attrs.service_payment_count, attrs.service_charge_count, attrs.service_adjustment_count];
const dcIncompleteBills = (counts, bills) => {
  if (!counts.some(Number.isInteger)) return false;
  const actual = [0, 0, 0];
  for (const bill of bills) actual[bill.adjustment ? 2 : bill.coverage ? 0 : 1]++;
  return counts.some((n, i) => Number.isInteger(n) && n !== actual[i]);
};
// The newest effective edit is determined by append order, before sorting or paging.
const dcAdjustmentRows = (attrs) => {
  const edits = (Array.isArray(attrs.service_adjustments) ? attrs.service_adjustments : [])
    .filter(item => item && typeof item === "object" && !Array.isArray(item));
  const undone = new Set(edits.filter(row => row.operation === "reversal" && row.reverses_id).map(row => row.reverses_id));
  const latest = new Map();
  for (const row of edits) {
    if (!undone.has(row.id) && ["refund", "correction"].includes(row.operation)) latest.set(row.bill_id, row);
  }
  return edits.map(row => ({
    ...row, type:row.operation, coverage:false, adjustment:true, undone:undone.has(row.id),
    canReverse:!!row.id && !!row.bill_id && latest.get(row.bill_id) === row,
  }));
};
const dcBills = (attrs) => [
  ...(Array.isArray(attrs.service_payments) ? attrs.service_payments : []).filter((bill) => bill && typeof bill === "object" && !Array.isArray(bill)).map((bill) => ({ ...bill, type: bill.payment_type, amount: bill.amount, coverage: true })),
  ...(Array.isArray(attrs.service_charges) ? attrs.service_charges : []).filter((bill) => bill && typeof bill === "object" && !Array.isArray(bill)).map((bill) => ({ ...bill, type: bill.charge_type, amount: bill.cost, coverage: false })),
  ...dcAdjustmentRows(attrs),
].sort((a, b) => String(b.paid_at || "").localeCompare(String(a.paid_at || "")));
// Quote every field and neutralize spreadsheet formulas in user-entered text.
const dcCsvCell = (value) => {
  let text = String(value ?? "");
  if (typeof value !== "number" && /^[\s\u0000-\u001f]*[=+@-]/u.test(text)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
};
const dcBillAmount = (value) => {
  if (!["number", "string"].includes(typeof value) || String(value).trim() === "" || !Number.isFinite(Number(value))) return "";
  const amount = Number(value);
  return Number(amount.toFixed(2)) === amount ? amount.toFixed(2) : String(amount);
};
const dcSubcent = (value) => dcBillAmount(value) !== "" && Number(Number(value).toFixed(2)) !== Number(value);
const dcBillCsv = (attrs, entityId, bills = dcBills(attrs)) => {
  const money = dcBillAmount;
  const rows = [["实体ID", "名称", "账单ID", "付款日期", "付款类型", "金额（元）", "覆盖起始日", "覆盖结束日", "覆盖月数", "说明", "关联原账单ID"]];
  for (const bill of bills) rows.push([
    entityId, attrs.friendly_name || "", bill.id, bill.paid_at,
    dcBillLabels[bill.type] || bill.type || "付款", money(bill.amount),
    bill.coverage ? bill.period_start : "", bill.coverage ? bill.period_end : "",
    bill.coverage ? bill.months_covered : "", dcBillNote(bill), bill.bill_id,
  ]);
  // Amounts have already been validated/formatted above. Keep signed numeric
  // cells numeric for spreadsheet sums; only text needs formula protection.
  return "\ufeff" + rows.map((row, index) => row.map((value, column) => index > 0 && column === 5 && value !== "" ? `"${value}"` : dcCsvCell(value)).join(",")).join("\r\n") + "\r\n";
};

// Keep the original submission through a lost response and same-tab reload.
// Never read an entity or consumable target from browser storage.
const dcPendingReplacements = new Map();
function dcReadReplacement(key) {
  if (dcPendingReplacements.has(key)) return dcPendingReplacements.get(key);
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (typeof saved?.request_id === "string" && saved.request_id.length > 0 && saved.request_id.length <= 100
        && typeof saved.expected_revision === "string" && saved.expected_revision.length > 0
        && Number.isFinite(saved.cost) && saved.cost >= 0) {
      return { request_id:saved.request_id, expected_revision:saved.expected_revision, cost:saved.cost };
    }
  } catch { /* Storage may be disabled in a webview. */ }
  return null;
}

function dcSaveReplacement(key, pending) {
  if (pending) dcPendingReplacements.set(key, pending);
  else dcPendingReplacements.delete(key);
  try {
    if (pending) sessionStorage.setItem(key, JSON.stringify(pending));
    else sessionStorage.removeItem(key);
    return true;
  } catch { return false; }
}

class DeviceCompanionCard extends HTMLElement {
  static getStubConfig() { return { entity: "", name: "", icon: "mdi:calendar-heart" }; }
  static async getConfigElement() { return document.createElement("device-companion-editor-v2"); }

  set hass(hass) {
    this._hass = hass;
    this._imageDialog?.syncTheme();
    if (!this.content) this.initView();
    this.updateData();
  }
  setConfig(config) {
    if (this.config?.entity !== config.entity) {
      if (this.content) this._syncDataCheck(null);
      this._replacement = null;
      this._lowReminder = null;
      this._lastConsFingerprint = null;
      this._lastAttrs = null;
      this._billData = null;
      this._billPage = 0;
      this._reversal = null;
      this._renewal = null;
      this._paymentSignature = null;
      if (this.content) {
        const maintenance = this.content.getElementById("maintenance");
        if (maintenance) { maintenance.context = null; maintenance.hidden = true; }
        this._closeLowReminder();
        this.content.getElementById("replacement-form").hidden = true;
        this.content.getElementById("payment-form").hidden = true;
        this.content.getElementById("bill-history").open = false;
        this.content.getElementById("bill-history").hidden = true;
        this.content.getElementById("reversal-form").hidden = true;
        this.content.getElementById("reversal-status").textContent = "";
        this.content.getElementById("replacement-status").textContent = "";
      }
    }
    this.config = config;
  }
  disconnectedCallback() { this._imageDialog?.close(true); }

  // Jump only on entry from a todo. Later hass updates must not move a reader or open a form.
  revealTodo(type, child) {
    let target;
    if (type === "warranty") target = this.content.getElementById("maintenance")?.warrantyTarget?.(child);
    else if (type === "service") target = this.content.getElementById("service-progress-container");
    else if (child) target = this._consumableSections?.get(child);
    if (!target) return;
    target.tabIndex = -1;
    target.focus({preventScroll:true});
    target.scrollIntoView?.({block:"center"});
  }

  _openImages(owner, target = "main") {
    if (this._busy || !this.config?.entity) return;
    this._imageDialog?.close();
    if (this._imageDialog?.isConnected) return;
    this._imageDialog = dcOpenImageManager({hass:this._hass,entityId:this.config.entity,target,owner,legacyImage:this.config.image});
  }

  initView() {
    const shadow = this.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        :host {
          display:block; min-width:0; container-type:inline-size;
          --dc-theme:#C4A484; --dc-bg-color:var(--card-background-color,#FCFBF9);
          --dc-text-main:var(--primary-text-color,#383b40); --dc-text-sub:var(--secondary-text-color,#656668);
          --dc-progress-bg:var(--secondary-background-color,#EAE6DF);
          --dc-shadow:0 6px 18px rgba(0,0,0,.065);
        }
        ha-card {
          --dc-ink:color-mix(in srgb,var(--dc-theme) 30%,var(--dc-text-main));
          position:relative; background-color:var(--dc-bg-color); color:var(--dc-text-main);
          border-radius:24px; border:1px solid rgba(128,128,128,.12); box-shadow:var(--dc-shadow);
          padding:24px; font-family:var(--ha-font-family,'Helvetica Neue',Arial,sans-serif);
          display:flex; flex-direction:column; gap:16px; overflow:hidden; overflow-wrap:anywhere;
          box-sizing:border-box; font-variant-numeric:tabular-nums;
        }
        #content-area { min-width:0; }
        ha-card.is-retired #content-area { filter:grayscale(65%); }
        .category-tag {
          position:absolute; top:0; left:0; z-index:5; max-width:calc(100% - 80px);
          background:var(--dc-theme); background:color-mix(in srgb,var(--dc-theme) 70%,#181b27);
          color:white; padding:5px 14px; border-radius:24px 0 16px 0; font-size:.75rem; font-weight:650;
          white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
        }
        .wearing-badge { position:absolute; top:12px; right:16px; color:#ed9c13; }
        .retire-stamp {
          margin-inline-start:auto; padding:5px 10px; border-radius:8px; font-size:.87rem;
          border:1px solid currentColor; color:var(--dc-text-main); line-height:1.5;
          flex-direction:column; align-items:flex-end; max-width:100%; box-sizing:border-box;
        }
        .stamp-main { font-weight:700; }
        .stamp-sub { font-size:.77rem; }
        .header { display:flex; align-items:center; flex-wrap:wrap; gap:10px 14px; margin-top:12px; }
        .icon-wrapper { width:54px; height:54px; border-radius:16px; position:relative; overflow:hidden; background:rgba(var(--dc-theme-rgb),.09); display:grid; place-items:center; color:var(--dc-ink,var(--dc-text-main)); border:1px solid rgba(var(--dc-theme-rgb),.12); --mdc-icon-size:28px; }
        .device-photo { width: 100%; height: 100%; object-fit: cover; position: absolute; top: 0; left: 0; }
        button.icon-wrapper { flex-shrink:0; padding:0; cursor:pointer; }
        button.icon-wrapper:focus-visible { outline:3px solid var(--primary-color,#4A90E2); outline-offset:3px; }
        .device-name { font-size: 1.3rem; font-weight: 700; color: var(--dc-text-main); min-width:0; flex:1 1 145px; line-height:1.35;}
        
        .main-stats { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 8px; margin:16px 0; }
        .days-value { max-width:100%; font-size: 3.8rem; font-weight: 800; line-height: 1; color: var(--dc-text-main); letter-spacing: -1px; }
        .days-unit { font-size: 1rem; color: var(--dc-text-sub); font-weight: 600; }
        
        .tags-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px; }
        .soft-tag { font-size:.76rem; font-weight:600; padding:5px 10px; border-radius: 8px; background: var(--dc-progress-bg); color: var(--dc-text-main); display: inline-flex; align-items: center; gap: 4px; box-shadow: inset 1px 1px 3px rgba(0,0,0,0.02); }
        .soft-tag ha-icon { --mdc-icon-size: 12px; color: var(--dc-theme); }

        .financial-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin-top: 12px; padding-top: 18px; border-top: 1px dashed rgba(128,128,128,0.2); }
        .stat-item { background: var(--card-background-color, #ffffff); padding: 12px 14px; border-radius: 14px; display: flex; flex-direction: column; gap: 4px; box-shadow: 0 4px 12px rgba(0,0,0,0.03); border: 1px solid rgba(128,128,128,0.06); }
        .stat-label { font-size: 0.75rem; color: var(--dc-text-sub); font-weight: 500; }
        .stat-value { font-size: 1.15rem; font-weight: 800; color: var(--dc-text-main); }
        
        .cost-tags-wrapper { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
        .cost-tag { font-size:.78rem; padding:5px 10px; flex-wrap:wrap; border-radius: 8px; background: rgba(128,128,128,0.05); color: var(--dc-text-sub); display: inline-flex; align-items: baseline; gap: 4px; font-weight: 500; border: 1px solid rgba(128,128,128,0.08); }
        .cost-tag .hl { color:var(--dc-ink,var(--dc-text-main)); font-weight:750; }
        #data-check { margin-top:12px; border-top:1px dashed rgba(128,128,128,.25); color:var(--dc-text-main); font-size:.83rem; line-height:1.55; }
        #data-check summary { cursor:pointer; min-height:44px; box-sizing:border-box; padding:12px 2px; font-weight:700; }
        #data-check summary span { color:var(--dc-text-sub); margin-inline-start:8px; font-weight:400; }
        #data-check :focus-visible { outline:3px solid var(--primary-color,#4A90E2); outline-offset:2px; border-radius:6px; }
        #check-issues { padding:0; list-style:none; margin:0; max-height:48vh; overflow:auto; overflow-wrap:anywhere; }
        #check-issues li { padding:8px 10px; margin:6px 0; background:var(--secondary-background-color,rgba(128,128,128,.07)); border-radius:8px; }
        #data-check #check-again { min-height:44px; margin-top:8px; color:var(--dc-text-main); background:transparent; border:1px solid var(--divider-color,rgba(128,128,128,.4)); }
        #daily-cost-details { margin-top:12px; color:var(--dc-text-main); border-top:1px dashed rgba(128,128,128,0.2); }
        #daily-cost-details summary { cursor:pointer; min-height:44px; padding:12px 2px; box-sizing:border-box; font-size:0.8rem; font-weight:700; }
        #daily-cost-details summary:focus-visible { outline:3px solid var(--primary-color,#4A90E2); outline-offset:2px; border-radius:8px; }
        .daily-cost-note { margin:0 0 12px; font-size:0.78rem; color:var(--dc-text-sub); line-height:1.65; }
        .daily-cost-nodes { list-style:none; margin:0; padding:0; }
        .daily-cost-nodes li { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px 16px; padding:12px 0; border-top:1px solid rgba(128,128,128,0.12); font-size:0.8rem; }
        .daily-cost-node-label { display:flex; flex-direction:column; gap:4px; }
        .daily-cost-node-label time, .daily-cost-node-date { color:var(--dc-text-sub); font-size:0.75rem; }
        .daily-cost-node-amount { font-size:0.78rem; font-variant-numeric:tabular-nums; }
        .daily-cost-node-amount strong { font-size:0.9rem; }
        .cost-tag.warning { color:var(--dc-text-main); background: rgba(255,152,0,0.1); border-color: rgba(255,152,0,0.3); }
        .cost-tag.warning .hl { color:var(--dc-text-main); }
        .saved-value-tag { font-size: 0.75rem; padding: 4px 12px; border-radius: 8px; background: linear-gradient(90deg, #FFD700, #FFA500); color:#392500; display: inline-flex; align-items: center; gap: 4px; font-weight: 700; box-shadow: 0 2px 6px rgba(255,165,0,0.3); }
        
        .memorial-diary { margin-top: 16px; padding: 18px; border-radius: 16px; background: linear-gradient(135deg, rgba(var(--dc-theme-rgb), 0.08) 0%, rgba(var(--dc-theme-rgb), 0.02) 100%); border: 1px solid rgba(var(--dc-theme-rgb), 0.2); box-shadow: inset 2px 2px 10px rgba(0,0,0,0.02); }
        .diary-story { font-size: 0.9rem; color: var(--dc-text-main); line-height: 1.6; font-style: italic; white-space: pre-wrap; font-weight: 500; }
        .diary-location { font-size: 0.75rem; margin-top: 14px; display: flex; align-items: center; gap: 6px; font-weight: 700; background:var(--dc-bg-color); color:var(--dc-ink,var(--dc-text-main)); padding:4px 8px; border-radius: 6px; width:fit-content; max-width:100%; box-sizing:border-box; }

        .progress-section { padding: 14px 16px; border-radius: 14px; border: 1px solid rgba(128,128,128,0.1); background: var(--card-background-color, #ffffff); box-shadow: 0 4px 12px rgba(0,0,0,0.03); margin-top: 14px; }
        .progress-header { display: flex; justify-content: space-between; font-size: 0.8rem; color: var(--dc-text-main); font-weight: 700; margin-bottom: 10px; }
        .service-progress-header { align-items:center; flex-wrap:wrap; gap:8px 12px; }
        .service-progress-info { flex:1 1 180px; display:flex; align-items:center; justify-content:space-between; gap:12px; min-width:0; }
        .service-progress-info span { white-space:nowrap; }
        .service-progress-actions { display:flex; align-items:center; gap:8px; margin-left:auto; }
        .progress-bar-bg { height: 8px; background-color: var(--dc-progress-bg); border-radius: 4px; overflow: hidden; box-shadow: inset 1px 1px 3px rgba(0,0,0,0.05); }
        .progress-bar-fill { height: 100%; border-radius: 4px; transition: width 1s ease, background-color 0.5s ease; }

        .accessories-grid { display: grid; gap: 14px; margin-top: 16px; }
        .grid-1 { grid-template-columns: 1fr; }
        .grid-2 { grid-template-columns:repeat(2,minmax(0,1fr)); }
        
        .accessory-item { background: var(--card-background-color, #ffffff); border-radius: 16px; padding: 16px; box-shadow: 0 4px 15px rgba(0,0,0,0.04); border: 1px solid rgba(128,128,128,0.08); position: relative; display: flex; flex-direction: column; gap: 12px; transition: transform 0.2s ease; overflow: hidden; }
        .accessory-item:hover { transform: translateY(-2px); box-shadow: 0 6px 20px rgba(0,0,0,0.06); }
        
        /* 🔥 全局化退役样式：无论是封存、遗失还是失效，全部变灰 */
        .acc-lost { filter:grayscale(1); background:var(--dc-bg-color); }
        
        .acc-top { display: flex; flex-direction: row; align-items: center; gap: 16px; z-index: 5; position: relative; }
        
        .acc-img-box { width: 56px; height: 56px; border-radius: 12px; background: var(--dc-progress-bg); display: flex; align-items: center; justify-content: center; overflow: hidden; flex-shrink: 0; box-shadow: inset 0 2px 4px rgba(0,0,0,0.05); border: 1px solid rgba(128,128,128,0.1); position: relative; }
        .acc-img-box img.acc-actual-img { width: 100%; height: 100%; object-fit: cover; position: absolute; inset: 0; z-index: 2; }
        .acc-img-box ha-icon.acc-fallback-icon { color: var(--dc-text-sub); --mdc-icon-size: 28px; position: relative; z-index: 1; }
        
        .consumable-icon-box { width: 28px; height: 28px; border-radius: 8px; background: var(--dc-progress-bg); display: flex; align-items: center; justify-content: center; overflow: hidden; position: relative; box-shadow: 1px 1px 4px rgba(0,0,0,0.08); }
        .consumable-icon-box img { width: 100%; height: 100%; object-fit: cover; position: absolute; inset: 0; z-index: 2; }
        .consumable-icon-box ha-icon { --mdc-icon-size: 18px; color: var(--dc-theme); position: relative; z-index: 1; }

        .acc-info { display: flex; flex-direction: column; gap: 4px; justify-content: center; flex-grow: 1; overflow: hidden; align-items: flex-start; }
        .acc-name { font-size: 1.0rem; font-weight: 800; color: var(--dc-text-main); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; width: 100%; }
        .acc-price { font-size: 1.15rem; font-weight: 800; color:var(--dc-ink,var(--dc-text-main)); line-height:1.3; margin-top:2px; }
        .acc-value { font-size: 1.05rem; font-weight: 800; color:var(--dc-text-main); line-height:1.3; margin-top:2px; }
        
        .acc-meta { display: flex; flex-wrap: wrap; gap: 8px; font-size: 0.75rem; color: var(--dc-text-sub); margin-top: 4px; }
        .acc-meta span { background: rgba(128,128,128,0.06); padding: 4px 8px; border-radius: 6px; font-weight: 600; border: 1px solid rgba(128,128,128,0.05); }
        .perk-actions { display:flex; justify-content:flex-end; margin-top:auto; position:relative; z-index:5; }
        .perk-actions .action-btn-outline { background:rgba(128,128,128,.05); color:var(--dc-text-main); border:1px solid rgba(128,128,128,.08); border-radius:8px; box-sizing:border-box; min-height:32px; padding:6px 10px; display:inline-flex; align-items:center; justify-content:center; gap:4px; line-height:1.2; }
        .perk-actions .action-btn-outline:hover { background:rgba(var(--dc-theme-rgb),.06); border-color:rgba(var(--dc-theme-rgb),.2); }
        @media (pointer:coarse) { .perk-actions .action-btn-outline { min-height:44px; } #perk-form input,#perk-form select { font-size:16px; } }
        #accessories-container button:focus-visible { outline:2px solid var(--dc-theme); outline-offset:3px; }
        #perk-form h3 { font-size:.95rem; margin:0 0 16px; color:var(--dc-text-main); overflow-wrap:anywhere; }
        #perk-status { font-size:.75rem; line-height:1.65; color:var(--dc-text-sub); overflow-wrap:anywhere; }
        
        .acc-inst-bar { height: 6px; background-color: var(--dc-progress-bg); border-radius: 3px; overflow: hidden; margin-top: 4px; box-shadow: inset 1px 1px 2px rgba(0,0,0,0.05); }
        .acc-inst-fill { height: 100%; border-radius: 3px; transition: width 1s ease; }

        .lost-overlay { position:absolute; inset:0; background:rgba(128,128,128,.055); z-index: 1; pointer-events: none; }
        .lost-stamp-mini { position: absolute; top: 12px; right: 12px; z-index: 2; color: #E53935; border: 2px solid #E53935; border-radius: 6px; padding: 2px 8px; font-size: 0.75rem; font-weight: 900; transform: rotate(-15deg); opacity: 0.85; background: rgba(255,255,255,0.9); box-shadow: 2px 2px 6px rgba(0,0,0,0.1); }

        .badges-container { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; padding-top: 16px; border-top: 1px dashed rgba(128,128,128,0.2); }
        .badge-item { display: flex; align-items: center; gap: 4px; padding: 5px 12px; border-radius: 12px; font-size: 0.75rem; font-weight: 700; background: var(--card-background-color, #ffffff); box-shadow: 0 2px 6px rgba(0,0,0,0.05); border: 1px solid rgba(128,128,128,0.08); }
        .empty-state { text-align: center; color: var(--dc-theme); font-size: 1rem; padding: 20px 0; font-weight: 600; }
        .action-btn-outline { background: transparent; color: var(--dc-theme); border: 1px solid var(--dc-theme); padding: 4px 10px; border-radius: 6px; cursor: pointer; font-size: 0.75rem; font-weight: bold; transition: all 0.2s; box-shadow: 0 2px 5px rgba(0,0,0,0.05); }
        .action-btn-outline:hover { background: var(--dc-theme); color: white; }
        .consumable-notice { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:4px 8px; margin-top:4px; font-size:.76rem; color:var(--dc-text-sub); }
        .consumable-notice button { display:inline-flex; align-items:center; gap:5px; min-height:44px; border:none; box-shadow:none; color:var(--dc-text-main); }
        .consumable-notice ha-icon { --mdc-icon-size:16px; color:var(--dc-theme); }
        .consumable-notice button:focus-visible { outline:2px solid var(--dc-theme); outline-offset:2px; }
        #low-reminder-fields { border:0; min-width:0; margin:0; padding:0; }
        #low-reminder-title { font-size:.92rem; font-weight:700; margin-bottom:10px; overflow-wrap:anywhere; }
        #low-reminder-help, #low-reminder-status { color:var(--dc-text-sub); line-height:1.6; font-size:.78rem; overflow-wrap:anywhere; }
        .progress-section[tabindex="-1"]:focus { outline:2px solid var(--primary-color,#397ed0); outline-offset:4px; border-radius:10px; }
        #consumables-container .progress-header, #consumables-container .progress-header > span { flex-wrap:wrap; gap:8px; overflow-wrap:anywhere; }
        [data-replace] { min-height:32px; }
        [data-replace]:focus-visible { outline:2px solid var(--dc-theme); outline-offset:3px; }
        @media (pointer:coarse) { [data-replace] { min-height:44px; } }
        #replacement-title { overflow-wrap:anywhere; }
        .payment-panel { margin-top:16px; padding:16px; border:1px solid rgba(128,128,128,.08); border-radius:14px; background:var(--card-background-color,#ffffff); color:var(--dc-text-main); box-shadow:0 4px 12px rgba(0,0,0,.03); }
        [hidden] { display:none !important; }
        .payment-panel label { display:flex; flex-direction:column; gap:8px; margin-bottom:14px; font-size:.75rem; font-weight:600; color:var(--dc-text-sub); }
        .payment-panel input,.payment-panel select { box-sizing:border-box; width:100%; min-height:44px; padding:10px 12px; background:var(--dc-progress-bg); color:var(--dc-text-main); border:1px solid rgba(128,128,128,.08); border-radius:8px; font:inherit; font-size:.85rem; font-weight:500; box-shadow:inset 1px 1px 3px rgba(0,0,0,.02); }
        .payment-panel input::placeholder { color:var(--dc-text-sub); opacity:1; }
        .payment-panel .confirm-row { flex-direction:row; gap:10px; align-items:center; color:var(--dc-text-main); line-height:1.6; min-height:44px; }
        .payment-panel .confirm-row input { flex:none; width:20px; min-height:20px; height:20px; padding:0; accent-color:var(--dc-theme); }
        #reversal-preview { white-space:pre-line; line-height:1.7; }
        #reversal-source { overflow-wrap:anywhere; }
        .bill-row:focus { outline:2px solid var(--dc-theme); outline-offset:2px; border-radius:6px; }
        .bill-row button + button { margin-inline-start:6px; }
        #reversal-status:not(:empty) { margin:10px 0; overflow-wrap:anywhere; line-height:1.6; }
        #bill-history #reversal-submit { background:var(--dc-theme); color:white; }
        #bill-history .payment-actions button { min-height:44px; }
        #renewal-preview, #reversal-preview { padding:10px 12px; border-radius:8px; background:var(--dc-progress-bg); color:var(--dc-text-main); overflow-wrap:anywhere; }
        .payment-actions { display:flex; gap:10px; flex-wrap:wrap; margin-top:14px; }
        .payment-actions button { flex:1; min-height:44px; padding:10px 14px; }
        .payment-panel p { color:var(--dc-text-sub); font-size:.75rem; line-height:1.65; }
        /* Extend the existing soft tags/tiles, reserving category color for focus
           and the single primary action rather than every new button border. */
        .payment-panel .action-btn-outline,#bill-history .action-btn-outline,#service-progress-container .action-btn-outline { background:rgba(128,128,128,.05); color:var(--dc-text-main); border:1px solid rgba(128,128,128,.08); border-radius:8px; box-shadow:0 2px 5px rgba(0,0,0,.03); padding:8px 12px; min-height:40px; }
        #service-progress-container .action-btn-outline { box-sizing:border-box; height:32px; min-height:32px; padding:0 10px; display:inline-flex; align-items:center; justify-content:center; gap:4px; line-height:1; white-space:nowrap; }
        @media (pointer:coarse) { #service-progress-container .action-btn-outline { height:44px; min-height:44px; } }
        .payment-panel .action-btn-outline:hover,#bill-history .action-btn-outline:hover,#service-progress-container .action-btn-outline:hover { background:rgba(var(--dc-theme-rgb),.06); color:var(--dc-text-main); border-color:rgba(var(--dc-theme-rgb),.2); }
        .payment-panel button[type=submit] { background:var(--dc-theme); color:white; border-color:var(--dc-theme); }
        .payment-panel button[type=submit]:hover { background:var(--dc-theme); color:white; border-color:var(--dc-theme); }
        .payment-panel input:focus-visible,.payment-panel select:focus-visible,.payment-panel button:focus-visible,#bill-history button:focus-visible,#bill-history summary:focus-visible,#service-progress-container button:focus-visible { outline:2px solid var(--dc-theme); outline-offset:3px; }
        button:disabled { opacity:.55; cursor:wait; }
        .action-btn-outline { white-space:nowrap; }
        #service-progress-container .progress-header { flex-wrap:wrap; gap:8px; }
        #service-progress-container .progress-header > div { flex-wrap:wrap; }
        #service-remain-text { white-space:nowrap; }
        #payment-status,#replacement-status:not(:empty) { font-size:.75rem; color:var(--dc-text-sub); line-height:1.65; margin-top:10px; overflow-wrap:anywhere; }
        #bill-history { margin-top:16px; padding:14px 16px; border:1px solid rgba(128,128,128,.08); border-radius:14px; background:var(--card-background-color,#ffffff); box-shadow:0 4px 12px rgba(0,0,0,.03); color:var(--dc-text-main); font-size:.8rem; }
        #bill-history summary { cursor:pointer; padding:4px 0; font-weight:700; }
        #bill-history[open] summary { margin-bottom:12px; }
        #bill-history p { color:var(--dc-text-sub); font-size:.75rem; line-height:1.65; margin:12px 0; }
        .bill-row { padding:14px 0; border-top:1px dashed rgba(128,128,128,.2); line-height:1.65; overflow-wrap:anywhere; font-weight:600; }
        .bill-row small { display:block; color:var(--dc-text-sub); font-size:.78rem; font-weight:500; margin-top:4px; }
        .bill-row button { margin-top:10px; }
        #bill-count { color:var(--dc-text-sub); font-weight:500; }
        #bill-history [hidden] { display:none; }
        #bill-pager:not([hidden]) { display:flex; gap:6px; align-items:center; flex-wrap:wrap; margin-top:12px; }
        #bill-history #bill-pager button { min-height:44px; padding:8px; flex:1 0 auto; }
        #bill-pager button:disabled { cursor:default; }
        #bill-page { flex:2 1 76px; min-width:76px; max-width:100%; min-height:44px; padding:6px; border-radius:8px; border:1px solid rgba(128,128,128,.25); font:inherit; background:var(--card-background-color,#fff); color:var(--dc-text-main); }
        #bill-page:focus-visible { outline:2px solid var(--dc-theme); outline-offset:3px; }
        @media (pointer:coarse) { #bill-history .action-btn-outline { min-height:44px; } #bill-page { font-size:16px; } }
        #bill-history #bill-review { max-width:100%; white-space:normal; overflow-wrap:anywhere; }
        .bill-row strong { display:block; margin-top:4px; }
        .stat-item.emphasis { background:rgba(var(--dc-theme-rgb),.055); border-color:rgba(var(--dc-theme-rgb),.2); }
        .stat-item.emphasis .stat-value { color:var(--dc-ink,var(--dc-text-main)); }
        .stat-item:last-child:nth-child(odd) { grid-column:1/-1; }
        .stat-item,.soft-tag,.cost-tag,.saved-value-tag,.acc-info,.acc-meta span { min-width:0; max-width:100%; box-sizing:border-box; }
        .service-progress-info,.service-progress-actions { flex-wrap:wrap; }
        .progress-header { flex-wrap:wrap; gap:6px; }
        @container (min-width:620px) {
          .financial-grid:has(> :nth-child(6):last-child) { grid-template-columns:repeat(3,minmax(0,1fr)); }
        }
        @container (max-width:479px) {
          ha-card { padding:16px; }
          .header { margin-top:20px; gap:10px; }
          .icon-wrapper { width:46px; height:46px; }
          .device-name { font-size:1.1rem; }
          .days-value { font-size:clamp(2.25rem,12cqi,3.2rem); }
          .days-unit { font-size:.9rem; }
          .financial-grid { gap:8px; padding-top:14px; }
          .stat-item { padding:11px; }
          .stat-value { font-size:1.06rem; }
          .accessories-grid.grid-2 { grid-template-columns:minmax(0,1fr); }
          .progress-section,.accessory-item,.payment-panel,#bill-history { padding:12px; }
          .payment-panel input,.payment-panel select { font-size:16px; min-width:0; }
          .payment-actions button { flex:1 1 90px; max-width:100%; white-space:normal; }
          #bill-history summary { display:flex; align-items:center; gap:6px; min-height:44px; padding:0; }
          #bill-history summary::after { content:"⌄"; margin-left:auto; }
          #bill-history[open] summary::after { transform:rotate(180deg); }
        }
        @container (max-width:339px) {
          .financial-grid { grid-template-columns:minmax(0,1fr); gap:6px; }
          .stat-item { flex-direction:row; align-items:baseline; justify-content:space-between; flex-wrap:wrap; gap:3px 8px; }
          .stat-value { margin-inline-start:auto; text-align:end; }
          .service-progress-info { gap:4px 8px; }
          #service-progress-container .action-btn-outline { white-space:normal; height:auto; padding-block:8px; }
          .acc-top { gap:10px; }
          .acc-img-box { width:44px; height:44px; }
        }
        @media (prefers-reduced-motion:reduce) {
          .progress-bar-fill,.acc-inst-fill,.accessory-item,.action-btn-outline { transition:none; }
          .accessory-item:hover { transform:none; }
        }
      </style>

      <ha-card id="main-card">
        <div id="category-tag" class="category-tag"></div>
        <div id="wearing-badge" class="wearing-badge" style="display:none;"><ha-icon icon="mdi:sparkles"></ha-icon></div>
        
        <div id="content-area">
          <div class="header">
            <button type="button" class="icon-wrapper" id="icon-box" aria-label="管理物品与配件图片" title="管理图片"><ha-icon id="device-icon" icon="mdi:calendar-heart"></ha-icon></button>
            <div class="device-name" id="device-name">...</div>
            <div id="retire-stamp" class="retire-stamp" style="display:none;"></div>
          </div>
          <div class="main-stats">
            <div class="days-value" id="days-value">-</div>
            <div class="days-unit" id="days-unit">天的陪伴</div>
          </div>
          
          <div class="tags-row" id="tags-row">
             <div class="soft-tag"><ha-icon icon="mdi:calendar-import"></ha-icon>起始: <span id="start-date-val">...</span></div>
             <div id="end-tag" class="soft-tag" style="display:none;"><ha-icon icon="mdi:calendar-export"></ha-icon>到期: <span id="end-date-val">...</span></div>
          </div>

          <div id="financial-zone">
            <div id="financial-grid" class="financial-grid"></div>
            <div id="cost-breakdown" class="cost-tags-wrapper" style="display:none;"></div>
            <details id="daily-cost-details" style="display:none;">
              <summary>日均详情</summary>
              <p class="daily-cost-note">闲置持有期间，历史日均仍按原口径继续计算。以下记录为变更状态时的日均，不随后续费用或天数更新。</p>
              <div id="daily-cost-nodes"></div>
            </details>
          </div>

          <div id="memorial-diary" class="memorial-diary" style="display:none;">
             <div class="diary-story" id="diary-story"></div>
             <div class="diary-location" id="diary-location"></div>
          </div>

          <div id="installment-section" class="progress-section" style="display:none;">
            <div class="progress-header" style="margin-bottom:8px;"><span id="installment-text">分期进度</span><span id="outstanding-balance">待还: ￥0.00</span></div>
            <div class="progress-bar-bg"><div class="progress-bar-fill" id="progress-fill"></div></div>
          </div>

          <div id="service-progress-container" class="progress-section" style="display:none;">
            <div class="progress-header service-progress-header">
                <div class="service-progress-info">
                    <span id="service-header-text">服务有效期</span>
                    <span id="service-remain-text">...</span>
                </div>
                <div class="service-progress-actions">
                    <button class="action-btn-outline" id="btn-record-service-charge" style="display:none;"><ha-icon icon="mdi:cash-plus" style="--mdc-icon-size:12px; margin-right:2px;"></ha-icon>记一笔</button>
                    <button class="action-btn-outline" id="btn-renew-service" style="display:none;"><ha-icon icon="mdi:refresh" style="--mdc-icon-size:12px; margin-right:2px;"></ha-icon>登记续订</button>
                </div>
            </div>
            <div class="progress-bar-bg"><div class="progress-bar-fill" id="service-fill"></div></div>
          </div>

          <form id="payment-form" class="payment-panel" hidden>
            <label>付款类型<select name="charge_type"><option value="renewal">续订付款</option><option value="extra_quota">额外额度</option><option value="upgrade">升级差价</option><option value="other">其他附加支出</option><option value="refund">退款</option><option value="correction">更正金额 / 付款日期</option></select></label>
            <label id="payment-bill" hidden>关联原账单<select name="bill_id"></select></label>
            <label><span id="payment-amount-label">实际已支付金额（元）</span><input name="cost" type="number" min="0" step="0.01" required inputmode="decimal"></label>
            <label><span id="payment-date-label">实际付款日期</span><input name="paid_at" type="date" required></label>
            <label id="payment-months">本次覆盖月数<input name="months" type="number" min="1" max="120" step="1" value="1"></label>
            <label id="payment-monthly" hidden>升级后套餐月费（可选，仅影响后续续订）<input name="new_monthly_price" type="number" min="0" step="0.01" inputmode="decimal"></label>
            <label id="payment-description"><span id="payment-description-label">说明（选填）</span><input name="description" maxlength="200" placeholder="套餐、额度或账单备注"></label>
            <label id="legacy-confirm" class="confirm-row" hidden><input type="checkbox" name="confirm_legacy" disabled><span id="legacy-amount"></span></label>
            <p id="renewal-preview" role="status" aria-live="polite" hidden></p>
            <button type="button" id="renewal-refresh" class="action-btn-outline" hidden>重新预览</button>
            <label id="renewal-confirm" class="confirm-row" hidden><input type="checkbox" name="confirm_shortening" disabled>我确认用较早的到期日替换原到期日</label>
            <p id="payment-help">此操作只登记已经支付的款项，不会向订阅平台付款。</p>
            <div class="payment-actions"><button type="submit" class="action-btn-outline">确认记账</button><button type="button" id="payment-cancel" class="action-btn-outline">取消</button></div>
          </form>
          <div id="payment-status" role="status" aria-live="polite"></div>
          <details id="bill-history" hidden>
            <summary>账单明细<span id="bill-count"></span></summary>
            <button type="button" id="bill-export" class="action-btn-outline">导出全部账单 CSV</button>
            <p id="bill-info"></p>
            <button type="button" id="bill-review" class="action-btn-outline" hidden></button>
            <nav id="bill-pager" aria-label="账单分页" hidden>
              <button type="button" id="bill-prev" class="action-btn-outline" aria-controls="bill-rows">上一页</button>
              <select id="bill-page" aria-label="跳到账单页" aria-controls="bill-rows"></select>
              <button type="button" id="bill-next" class="action-btn-outline" aria-controls="bill-rows">下一页</button>
            </nav>
            <p id="bill-range" role="status" aria-live="polite" hidden></p>
            <form id="reversal-form" class="payment-panel" hidden>
              <strong id="reversal-title" tabindex="-1"></strong>
              <p id="reversal-source"></p>
              <div id="reversal-preview" role="status" aria-live="polite"></div>
              <label>撤销原因<input name="reason" type="text" required maxlength="200" placeholder="例如，重复登记了退款"></label>
              <p>只修改本地账目。原流水会保留，并新增一笔反向记录。</p>
              <div class="payment-actions">
                <button type="submit" id="reversal-submit" class="action-btn-outline" disabled>确认撤销</button>
                <button type="button" id="reversal-refresh" class="action-btn-outline" hidden>重新预览</button>
                <button type="button" id="reversal-cancel" class="action-btn-outline">取消</button>
              </div>
            </form>
            <div id="reversal-status" role="status" aria-live="polite"></div>
            <div id="bill-rows"></div>
          </details>

          <device-companion-maintenance id="maintenance" hidden></device-companion-maintenance>
          <div id="consumables-container"></div>
          <form id="low-reminder-form" class="payment-panel" hidden>
            <fieldset id="low-reminder-fields">
              <legend id="low-reminder-title"></legend>
              <label class="confirm-row"><input type="checkbox" name="enabled">开启 HA 站内提醒</label>
              <label>余量阈值（%）<input name="threshold" type="number" min="0" max="99" step="1" required inputmode="numeric" aria-describedby="low-reminder-help"></label>
              <p id="low-reminder-help">达到或低于阈值时提醒一次，耗尽时再提醒一次。填 0 只提醒耗尽。周期耗材每天上午 9 点检查，智能耗材按有效读数检查。闲置或停用时暂停提醒。</p>
              <div class="payment-actions"><button type="submit" class="action-btn-outline">保存提醒</button><button type="button" id="low-reminder-cancel" class="action-btn-outline">取消</button></div>
            </fieldset>
          </form>
          <div id="low-reminder-status" role="status" aria-live="polite"></div>
          <form id="replacement-form" class="payment-panel" hidden>
            <label><span id="replacement-title"></span><input name="cost" type="number" min="0" step="0.01" required inputmode="decimal" aria-describedby="replacement-help"></label>
            <p id="replacement-help"></p>
            <div class="payment-actions">
              <button type="submit" id="replacement-submit" class="action-btn-outline">确认换新</button>
              <button type="button" id="replacement-cancel" class="action-btn-outline">关闭</button>
              <button type="button" id="replacement-clear" class="action-btn-outline" hidden>已核对，清除待确认</button>
            </div>
          </form>
          <div id="replacement-status" role="status" aria-live="polite"></div>
          <div id="accessories-container" class="accessories-grid"></div>
          <form id="perk-form" class="payment-panel" hidden>
            <h3 id="perk-title">续订赠送权益</h3>
            <label>续订方式<select name="follow_main"><option value="true">跟随主服务续订</option><option value="false">独立期限，手动登记</option></select></label>
            <p id="perk-period"></p>
            <div id="perk-dates" hidden>
              <label>本次权益生效日期<input name="start_date" type="date" required></label>
              <label>新的到期日<input name="expiration_date" type="date" required></label>
            </div>
            <p id="perk-help">同步主服务当前登记的账期，以后主服务续订会自动更新此权益。仅记录赠送权益，不新增付款，也不会向平台续费。</p>
            <div class="payment-actions"><button type="submit" class="action-btn-outline" id="perk-submit">确认同步</button><button type="button" id="perk-cancel" class="action-btn-outline">取消</button></div>
          </form>
          <div id="perk-status" role="status" aria-live="polite"></div>
          <div class="badges-container" id="badges-container" style="display:none;"></div>
          <details id="data-check" hidden>
            <summary>数据检查<span>只读 · 展开检查</span></summary>
            <div id="check-status" role="status" aria-live="polite"></div>
            <ul id="check-issues" aria-label="数据检查结果"></ul>
            <button id="check-again" class="action-btn-outline" type="button">重新检查</button>
          </details>
        </div>
        <div id="empty-area" class="empty-state" style="display:none;">配置加载中或未选择设备 ⚙️</div>
      </ha-card>
    `;
    this.content = shadow;

    const shadowRoot = this.content;
    const checks = shadowRoot.getElementById("data-check");
    checks.addEventListener("toggle", () => { if (checks.open) return this._checkRecord(); });
    shadowRoot.getElementById("check-again").addEventListener("click", () => this._checkRecord());
    shadowRoot.getElementById("icon-box").addEventListener("click", event => this._openImages(event.currentTarget));
    shadowRoot.getElementById("btn-renew-service").addEventListener("click", () => {
      this._openPayment("renewal");
    });
    shadowRoot.getElementById("btn-record-service-charge").addEventListener("click", () => {
      this._openPayment("extra_quota");
    });
    shadowRoot.getElementById("bill-export").addEventListener("click", () => this._exportBills());
    shadowRoot.getElementById("bill-prev").addEventListener("click", () => this._showBillPage(this._billPage - 1));
    shadowRoot.getElementById("bill-next").addEventListener("click", () => this._showBillPage(this._billPage + 1));
    shadowRoot.getElementById("bill-page").addEventListener("change", (event) => this._showBillPage(Number(event.target.value)));
    shadowRoot.getElementById("bill-review").addEventListener("click", () => {
      const first = this._billData?.review.keys().next().value;
      if (first === undefined || this._busy) return;
      this._showBillPage(Math.floor(first / dcBillPageSize));
      shadowRoot.getElementById("bill-rows").querySelector("[data-review] button")?.focus();
    });
    shadowRoot.getElementById("reversal-cancel").addEventListener("click", () => this._closeReversal());
    shadowRoot.getElementById("reversal-refresh").addEventListener("click", () => this._previewReversal());
    shadowRoot.getElementById("reversal-form").addEventListener("submit", event => this._submitReversal(event));
    shadowRoot.getElementById("bill-rows").addEventListener("click", (event) => {
      const button = event.target.closest?.("button[data-bill-id], button[data-original-index]");
      if (!button || this._busy) return;
      if (button.dataset.originalIndex !== undefined) {
        const index = Number(button.dataset.originalIndex);
        const row = this._billData?.bills[index];
        if (!Number.isInteger(index) || !row || row.adjustment) return;
        this._showBillPage(Math.floor(index / dcBillPageSize));
        shadowRoot.getElementById("bill-rows").querySelector(`[data-bill-index="${index}"]`)?.focus();
        return;
      }
      if (button.dataset.adjustmentId) return this._openReversal(button);
      this._openPayment("refund");
      shadowRoot.getElementById("payment-form").elements.bill_id.value = button.dataset.billId;
      this._prefillBillCorrection();
    });
    const form = shadowRoot.getElementById("payment-form");
    form.elements.charge_type.addEventListener("change", () => {
      // Switching between refund and corrected total changes amount semantics.
      form.elements.cost.value = "";
      this._paymentTypeChanged();
    });
    form.elements.bill_id.addEventListener("change", () => this._prefillBillCorrection());
    for (const field of [form.elements.paid_at, form.elements.months]) {
      field.addEventListener("input", () => {
        if (form.elements.charge_type.value === "renewal") this._previewRenewal();
      });
    }
    shadowRoot.getElementById("renewal-refresh").addEventListener("click", () => this._previewRenewal());
    form.elements.cost.addEventListener("input", () => { this._paymentCostEdited = true; });
    form.elements.months.addEventListener("change", () => {
      if (form.elements.charge_type.value === "renewal" && !this._paymentCostEdited) {
        form.elements.cost.value = (dcNumber(this._lastAttrs?.plan_monthly_price) * Number(form.elements.months.value)).toFixed(2);
      }
    });
    shadowRoot.getElementById("payment-cancel").addEventListener("click", () => { if (!this._busy) form.hidden = true; });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (this._busy || !form.reportValidity()) return;
      const type = form.elements.charge_type.value;
      const payload = { cost: Number(form.elements.cost.value), ...dcPaymentDate(type, form.elements.paid_at.value) };
      const adjustment = ["refund", "correction"].includes(type);
      const action = adjustment ? "adjust_service_bill" : type === "renewal" ? "renew_service" : "record_service_charge";
      if (type === "renewal") {
        const renewal = this._renewalPayload(form);
        if (!renewal) return;
        Object.assign(payload, renewal);
      } else if (adjustment) {
        if (this._legacyOriginal) {
          if (type !== "correction" || !form.elements.confirm_legacy.checked) return;
          payload.confirmed_original_amount = this._legacyOriginal;
        }
        payload.operation = type;
        payload.bill_id = form.elements.bill_id.value;
        payload.description = form.elements.description.value.trim();
      }
      else {
        payload.charge_type = type;
        payload.description = form.elements.description.value.trim();
        if (type === "upgrade" && form.elements.new_monthly_price.value.trim()) payload.new_monthly_price = Number(form.elements.new_monthly_price.value);
      }
      // A refreshed preview after an uncertain response is still the same payment.
      const identity = {...payload};
      delete identity.expected_renewal;
      delete identity.confirm_shortening;
      const signature = JSON.stringify({ entity:this.config.entity, action, payload:identity });
      if (signature !== this._paymentSignature) {
        this._paymentSignature = signature;
        this._paymentRequest = globalThis.crypto?.randomUUID?.() || `payment-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      }
      payload.request_id = this._paymentRequest;
      if (await this._callAction(action, payload)) {
        form.hidden = true;
        this._paymentSignature = null;
      } else if (type === "renewal") {
        // A lost response can be retried using the very same preview and request.
        shadowRoot.getElementById("renewal-refresh").hidden = false;
      }
    });
    shadowRoot.getElementById("low-reminder-form").addEventListener("submit", event => this._submitLowReminder(event));
    shadowRoot.getElementById("low-reminder-cancel").addEventListener("click", () => {
      if (!this._lowReminder?.saving) this._closeLowReminder();
    });
    shadowRoot.getElementById("replacement-form").addEventListener("submit", event => this._submitReplacement(event));
    shadowRoot.getElementById("replacement-cancel").addEventListener("click", () => this._closeReplacement());
    shadowRoot.getElementById("replacement-clear").addEventListener("click", () => {
      if (!this._busy && this._replacement?.pending && window.confirm("已核对换新日期和累计费用？清除后将无法用原编号重试。已入账的费用不会撤销。")) {
        dcSaveReplacement(this._replacement.key, null);
        this._closeReplacement("已清除本页待确认记录，账目未改变。");
      }
    });
    const perkForm = shadowRoot.getElementById("perk-form");
    perkForm.elements.follow_main.addEventListener("change", () => this._perkModeChanged());
    shadowRoot.getElementById("perk-cancel").addEventListener("click", () => { if (!this._busy) perkForm.hidden = true; });
    perkForm.addEventListener("submit", (event) => this._submitPerk(event));
  }

  _closeLowReminder(message = "") {
    this._lowReminder = null;
    this.content.getElementById("low-reminder-form").hidden = true;
    this.content.getElementById("low-reminder-status").textContent = message;
  }

  _openLowReminder(id) {
    if (this._busy || this._lowReminder?.saving || !id || !this.config?.entity) return;
    const item = this._lastAttrs?.consumables_list?.find(it => it.id === id && it.show_on_card !== false);
    if (!item?.low_reminder) return;
    const settings = item.low_reminder;
    this._lowReminder = {id,entity:this.config.entity,user:this._hass.user?.id,revision:settings.revision};
    const form = this.content.getElementById("low-reminder-form");
    this.content.getElementById("low-reminder-title").textContent = `${item.name || "耗材"} · 低余量提醒`;
    this.content.getElementById("low-reminder-status").textContent = "";
    this.content.getElementById("low-reminder-fields").disabled = false;
    form.elements.enabled.checked = settings.enabled;
    form.elements.threshold.value = String(settings.threshold);
    form.hidden = false;
    form.elements.enabled.focus();
  }

  async _submitLowReminder(event) {
    event.preventDefault();
    const draft = this._lowReminder;
    const form = this.content.getElementById("low-reminder-form");
    if (!draft || draft.saving || this._busy || form.hidden || draft.entity !== this.config?.entity ||
        draft.user !== this._hass.user?.id) return;
    const status = this.content.getElementById("low-reminder-status");
    const state = this._hass.states[draft.entity];
    if (!state || ["unknown","unavailable"].includes(state.state)) {
      status.textContent = "设备记录暂不可用，恢复后可保存。";
      return;
    }
    const item = state.attributes?.consumables_list?.find(it => it.id === draft.id && it.show_on_card !== false);
    if (!item?.low_reminder) {
      this._closeLowReminder("耗材已变化，请重新打开。");
      return;
    }
    const raw = form.elements.threshold.value.trim();
    if (!/^\d{1,2}$/.test(raw)) {
      status.textContent = "请填写 0 至 99 的整数。";
      form.elements.threshold.focus();
      return;
    }
    const enabled = form.elements.enabled.checked, threshold = Number(raw);
    const current = item.low_reminder;
    if (current.revision !== draft.revision) {
      if (current.enabled === enabled && current.threshold === threshold) this._closeLowReminder("提醒设置已生效。");
      else status.textContent = "提醒设置已被修改，请取消后重新打开核对。";
      return;
    }
    draft.saving = true;
    this.content.getElementById("low-reminder-fields").disabled = true;
    status.textContent = "正在保存…";
    try {
      await this._hass.callService("device_companion","set_consumable_reminder",{
        entity_id:draft.entity, cons_id:draft.id, expected_revision:draft.revision, enabled, threshold,
      });
      if (this._lowReminder === draft) this._closeLowReminder("提醒设置已保存。");
    } catch (error) {
      if (this._lowReminder !== draft) return;
      draft.saving = false;
      this.content.getElementById("low-reminder-fields").disabled = false;
      status.textContent = error?.message || "保存结果未确认，请核对后重试。";
    }
  }

  _replacementKey(id) {
    return "device_companion:replace:" + JSON.stringify([this._hass.user?.id, this.config.entity, id]);
  }

  _closeReplacement(message = "") {
    if (this._busy) return;
    const draft = this._replacement;
    const button = this._replacementButtons?.get(draft?.id);
    if (button) button.textContent = dcReadReplacement(draft.key) ? "核对换新" : "登记换新";
    this._replacement = null;
    this.content.getElementById("replacement-form").hidden = true;
    this.content.getElementById("replacement-status").textContent = message;
    this._lastConsFingerprint = null;
  }

  _openReplacement(id) {
    if (this._busy || !id || !this.config?.entity) return;
    const item = this._lastAttrs?.consumables_list?.find(cons => cons.id === id && cons.show_on_card !== false);
    if (!item || this._replacementStopped) return;
    const key = this._replacementKey(id);
    const pending = dcReadReplacement(key);
    this._replacement = { id, key, revision:item.replacement_revision || "0", pending };
    if (this._syncReplacement(item)) return;
    const form = this.content.getElementById("replacement-form");
    this.content.getElementById("replacement-status").textContent = "";
    form.elements.cost.value = (pending?.cost ?? dcNumber(item.price)).toFixed(2);
    form.elements.cost.readOnly = !!pending;
    form.hidden = false;
    form.elements.cost.focus();
  }

  _syncReplacement(item) {
    // Refresh the recorded values without replacing an in-progress amount.
    const { key, pending } = this._replacement;
    if (!this._busy && pending && pending.request_id === item.last_replacement_request_id) {
      dcSaveReplacement(key, null);
      this._closeReplacement(`${item.name || "耗材"} 已记账，本次 ￥${pending.cost.toFixed(2)}，无需重试。`);
      return true;
    }
    this.content.getElementById("replacement-title").textContent = `${item.name || "耗材"} · 本次换新费用（元）`;
    const summary = `上次换新 ${item.last_replace || "未记录"}，累计 ￥${dcNumber(item.accumulated_cost).toFixed(2)}。`;
    this.content.getElementById("replacement-help").textContent = summary + (pending
      ? "上次提交尚未确认。请核对后原样重试，关闭会保留待确认记录。"
      : "按本次实际支付金额登记，免费换新请填 0。");
    this.content.getElementById("replacement-clear").hidden = !pending;
    this.content.getElementById("replacement-submit").textContent = pending ? "重试同一笔" : "确认换新";
    return false;
  }

  async _submitReplacement(event) {
    event.preventDefault();
    const form = this.content.getElementById("replacement-form");
    const draft = this._replacement;
    if (this._busy || !draft || form.hidden || this._replacementStopped || draft.key !== this._replacementKey(draft.id)) return;
    const item = this._lastAttrs?.consumables_list?.find(cons => cons.id === draft.id && cons.show_on_card !== false);
    if (!item) return this._closeReplacement("耗材已变更，请重新核对。");
    if (draft.pending && this._syncReplacement(item)) return;
    const status = this.content.getElementById("replacement-status");
    if (!draft.pending) {
      if (dcReadReplacement(draft.key)) return this._openReplacement(draft.id);
      if (draft.revision !== (item.replacement_revision || "0")) {
        return this._closeReplacement("该耗材已有新的换新记录，请核对后再登记。");
      }
      const raw = form.elements.cost.value.trim();
      if (!form.reportValidity() || !/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(raw) || !Number.isFinite(Number(raw))) {
        status.textContent = "请填写非负金额，最多两位小数。免费换新请填 0。";
        return;
      }
      draft.pending = {
        cost:Number(raw), expected_revision:draft.revision,
        request_id:globalThis.crypto?.randomUUID?.() || `replacement-${Date.now()}-${Math.random().toString(36).slice(2)}`,
      };
    }
    const persisted = dcSaveReplacement(draft.key, draft.pending);
    form.elements.cost.readOnly = true;
    this._lastConsFingerprint = null;
    const saved = await this._callAction("replace_consumable", { cons_id:draft.id, ...draft.pending });
    if (saved) dcSaveReplacement(draft.key, null);
    if (draft !== this._replacement) return;
    if (saved) return this._closeReplacement(`换新已记账，本次 ￥${draft.pending.cost.toFixed(2)}。`);
    const latest = this._lastAttrs?.consumables_list?.find(cons => cons.id === draft.id);
    if (latest && this._syncReplacement(latest)) return;
    const button = this._replacementButtons?.get(draft.id);
    if (button) button.textContent = "核对换新";
    if (!persisted) status.textContent += " 浏览器禁用了存储，请在刷新前完成核对。";
  }

  _openPerk(perkId) {
    if (this._busy) return;
    const perk = (this._lastAttrs?.accessories_list || []).find((item) => item.id === perkId);
    if (!perk || !dcPerkCanRenew(perk, this._lastAttrs || {})) return;
    if (this._reversal) this._closeReversal(false);
    this._perkId = perkId;
    const form = this.content.getElementById("perk-form");
    form.reset();
    this.content.getElementById("payment-form").hidden = true;
    this.content.getElementById("perk-title").textContent = `续订权益 · ${perk.name || "赠送权益"}`;
    form.elements.follow_main.value = perk.follow_main_renewal === false ? "false" : "true";
    form.elements.start_date.value = this._lastAttrs.today || new Date().toLocaleDateString("en-CA");
    form.elements.start_date.min = perk.purchase_date || "";
    form.elements.expiration_date.value = this._lastAttrs.expiration_date || "";
    form.hidden = false;
    this._perkModeChanged();
    this.content.getElementById("perk-status").textContent = "";
    form.elements.follow_main.focus();
  }

  _perkModeChanged() {
    const form = this.content.getElementById("perk-form");
    const follow = form.elements.follow_main.value === "true";
    this.content.getElementById("perk-dates").hidden = follow;
    for (const field of [form.elements.start_date, form.elements.expiration_date]) {
      field.disabled = follow;
      field.required = !follow;
    }
    const attrs = this._lastAttrs || {};
    const perk = (attrs.accessories_list || []).find((item) => item.id === this._perkId);
    const start = [attrs.renewal_period_start || attrs.current_period_start || attrs.purchase_date, perk?.purchase_date].filter(Boolean).sort().at(-1) || "";
    this.content.getElementById("perk-period").hidden = !follow;
    this.content.getElementById("perk-period").textContent = attrs.expiration_date ? `同步为 ${start} 至 ${attrs.expiration_date}` : "主服务未登记到期日，请先续订主服务，或选择独立期限。";
    this.content.getElementById("perk-submit").textContent = follow ? "确认同步" : "确认登记";
    this.content.getElementById("perk-help").textContent = follow ? "同步主服务当前登记的账期，以后主服务续订会自动更新此权益。仅记录赠送权益，不新增付款，也不会向平台续费。" : "按实际赠送期限登记，之后不随主服务自动续订。首次生效日期和旧账期会保留，权益价值不计入新增付款。";
  }

  async _submitPerk(event) {
    event.preventDefault();
    const form = this.content.getElementById("perk-form");
    if (this._busy || !this._perkId || !form.reportValidity()) return;
    const payload = dcPerkPayload(this._perkId, form.elements.follow_main.value === "true", form.elements.start_date.value, form.elements.expiration_date.value);
    const signature = JSON.stringify(payload);
    if (signature !== this._perkSignature) {
      this._perkSignature = signature;
      this._perkRequest = globalThis.crypto?.randomUUID?.() || `perk-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    }
    payload.request_id = this._perkRequest;
    if (await this._callAction("renew_service_perk", payload)) {
      form.hidden = true;
      this._perkSignature = null;
    }
  }

  _renewalKey(form) {
    return JSON.stringify([this.config.entity, form.elements.paid_at.value, Number(form.elements.months.value)]);
  }

  async _previewRenewal() {
    const get = (id) => this.content.getElementById(id);
    const form = get("payment-form");
    const fields = form.elements;
    const preview = get("renewal-preview");
    const confirm = get("renewal-confirm");
    const retry = get("renewal-refresh");
    const active = fields.charge_type.value === "renewal";
    if (active) get("payment-status").textContent = "";
    this._renewal = null;
    preview.hidden = !active;
    confirm.hidden = retry.hidden = true;
    if (fields.confirm_shortening) {
      fields.confirm_shortening.checked = fields.confirm_shortening.required = false;
      fields.confirm_shortening.disabled = true;
    }
    if (!active) return;
    const paid = dcNodeDate(fields.paid_at.value);
    const months = Number(fields.months.value);
    if (!paid || !Number.isInteger(months) || months < 1 || months > 120) {
      preview.textContent = "请填写有效付款日期和 1 至 120 的整数月数。";
      return;
    }
    const pending = {key:this._renewalKey(form)};
    this._renewal = pending;
    preview.textContent = "正在核对到期日…";
    try {
      const {response} = await this._hass.callWS({
        type:"call_service", domain:"device_companion", service:"preview_renewal", return_response:true,
        service_data:{entity_id:this.config.entity, paid_at:paid, months},
      });
      if (this._renewal !== pending || form.hidden) return;
      if (!dcNodeDate(response?.expiration_date) || typeof response.shortens !== "boolean" ||
          !/^[a-f0-9]{64}$/.test(response.expected_renewal)) throw new Error("请检查集成版本");
      const previous = dcNodeDate(response.previous_expiration) || "未设到期日";
      const overlap = response.overlap_days ? `，与原账期重叠 ${response.overlap_days} 天` : "";
      preview.textContent = `原到期 ${previous} → 新到期 ${response.expiration_date}${overlap}。` +
        (response.shortens ? "有效期将缩短，跟随续订的权益也会同步。" : "");
      confirm.hidden = !response.shortens;
      fields.confirm_shortening.disabled = !response.shortens;
      fields.confirm_shortening.required = response.shortens;
      pending.result = response;
    } catch (error) {
      if (this._renewal !== pending || form.hidden) return;
      preview.textContent = `暂时无法核对到期日，${error?.message || "请检查连接后重新预览"}。`;
      retry.hidden = false;
    }
  }

  _renewalPayload(form) {
    const result = this._renewal?.result;
    if (!result || this._renewal.key !== this._renewalKey(form)) {
      this.content.getElementById("payment-status").textContent = "请等到期日预览完成后再确认，尚未记账。";
      this.content.getElementById("renewal-refresh").hidden = false;
      return null;
    }
    if (result.shortens && !form.elements.confirm_shortening.checked) return null;
    return {
      months:Number(form.elements.months.value), expected_renewal:result.expected_renewal,
      ...(result.shortens ? {confirm_shortening:true} : {}),
    };
  }

  _openPayment(type) {
    if (this._busy) return;
    if (this._reversal) this._closeReversal(false);
    const form = this.content.getElementById("payment-form");
    form.reset();
    this.content.getElementById("perk-form").hidden = true;
    form.elements.bill_id.innerHTML = "";
    this._billChoicesLoaded = false;
    form.elements.charge_type.value = type;
    form.elements.cost.value = type === "renewal" ? dcNumber(this._lastAttrs?.renewal_price).toFixed(2) : "";
    form.elements.months.value = this._lastAttrs?.renewal_months || 1;
    form.elements.paid_at.value = this._lastAttrs?.today || new Date().toLocaleDateString("en-CA");
    form.elements.paid_at.max = form.elements.paid_at.value;
    form.elements.paid_at.min = this._lastAttrs?.purchase_date || "";
    form.hidden = false;
    this.content.getElementById("payment-status").textContent = "";
    this._paymentTypeChanged();
    form.elements.cost.focus();
  }

  _openReversal(button) {
    const {billId, adjustmentId} = button.dataset;
    const row = this._billData?.bills.find(item => item.adjustment && item.canReverse
      && item.id === adjustmentId && item.bill_id === billId);
    if (this._busy || !this._billData?.canReverse || !row) return;
    const get = id => this.content.getElementById(id);
    this._reversal = {entity:this.config.entity, row, button};
    get("payment-form").hidden = get("perk-form").hidden = true;
    get("reversal-form").hidden = false;
    get("reversal-form").elements.reason.value = "";
    get("reversal-form").elements.reason.disabled = false;
    get("reversal-title").textContent = row.type === "refund" ? "撤销退款记录" : "撤销账单更正";
    get("reversal-source").textContent = `${row.paid_at || ""} · ${dcBillLabels[row.type]} ￥${dcBillAmount(row.amount)} · ${row.description || row.id}（原账单 ${row.bill_id}）`;
    get("reversal-title").focus();
    return this._previewReversal();
  }

  _closeReversal(restoreFocus = true, saved = false) {
    const draft = this._reversal;
    this._reversal = null;
    this.content.getElementById("reversal-form").hidden = true;
    if (!saved) this.content.getElementById("reversal-status").textContent = "";
    if (restoreFocus) draft?.button?.focus?.();
  }

  async _previewReversal() {
    const previous = this._reversal;
    if (!previous || this._busy) return;
    const draft = this._reversal = {...previous, preview:null};
    const get = id => this.content.getElementById(id);
    const output = get("reversal-preview");
    const ids = {entity_id:draft.entity, bill_id:draft.row.bill_id, adjustment_id:draft.row.id};
    get("reversal-submit").disabled = true;
    get("reversal-refresh").hidden = true;
    get("reversal-status").textContent = "";
    output.textContent = "正在核对原账单和调整记录…";
    try {
      const {response:p} = await this._hass.callWS({
        type:"call_service", domain:"device_companion", service:"preview_adjustment_reversal",
        return_response:true, service_data:ids,
      });
      if (this._reversal !== draft) return;
      if (p?.adjustment_id !== ids.adjustment_id || p.bill_id !== ids.bill_id || p.operation !== draft.row.type
          || !/^[a-f0-9]{64}$/.test(p.expected_revision) || !dcBillAmount(p.previous_amount)
          || !dcBillAmount(p.restored_amount) || !dcBillAmount(p.delta) || Number(p.delta) !== -Number(draft.row.amount)) {
        throw new Error("当前明细与预览不一致，请刷新账单。");
      }
      const lines = [`原账单净额  ￥${dcBillAmount(p.previous_amount)} → ￥${dcBillAmount(p.restored_amount)}`];
      if (p.previous_paid_at !== p.restored_paid_at) lines.push(`付款日期  ${p.previous_paid_at} → ${p.restored_paid_at}`);
      lines.push(p.previous_expiration === p.expiration_date ? "主服务到期日不变"
        : `主服务到期日  ${p.previous_expiration || "未设置"} → ${p.expiration_date || "未设置"}`);
      if (dcNodeDate(p.expiration_date) && dcNodeDate(p.previous_expiration) && p.expiration_date < p.previous_expiration) {
        lines.push("撤销后主服务的有效期会缩短。");
      }
      if (p.changed_perks) lines.push(`同步恢复 ${p.changed_perks} 项赠送权益的账期`);
      output.textContent = lines.join("\n");
      draft.preview = p;
      this._syncBillControls();
    } catch (error) {
      if (this._reversal !== draft) return;
      output.textContent = `暂时无法撤销。${error?.message || "请检查连接后重新预览。"}`;
      get("reversal-refresh").hidden = false;
    }
  }

  async _submitReversal(event) {
    event.preventDefault();
    const draft = this._reversal;
    if (this._busy || !draft?.preview || this.config.entity !== draft.entity || this._billData?.incomplete) return;
    const get = id => this.content.getElementById(id);
    const form = get("reversal-form");
    if (form.hidden || !form.reportValidity()) return;
    const description = form.elements.reason.value.trim();
    if (!description) {
      get("reversal-status").textContent = "请填写撤销原因。";
      form.elements.reason.focus();
      return;
    }
    const payload = {bill_id:draft.row.bill_id, adjustment_id:draft.row.id,
      expected_revision:draft.preview.expected_revision, description};
    const signature = JSON.stringify(payload);
    if (draft.signature !== signature) {
      draft.signature = signature;
      draft.requestId = globalThis.crypto?.randomUUID?.() || `undo-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    }
    const saved = await this._callAction("reverse_service_adjustment", {...payload, request_id:draft.requestId});
    if (this._reversal !== draft) return;
    if (saved) this._closeReversal(true, true);
    else get("reversal-refresh").hidden = false;
  }

  _updateBillHistory(attrs) {
    const get = id => this.content.getElementById(id);
    get("bill-history").hidden = !attrs;
    if (!attrs) {
      if (this._reversal) this._closeReversal(false);
      if (this._billData) {
        get("bill-history").open = false;
        get("bill-rows").innerHTML = "";
      }
      this._billData = null;
      this._billPage = 0;
      get("bill-export").disabled = true;
      return;
    }

    // HA reuses the same arrays when unrelated entities update. Don't rebuild
    // the row buttons on those updates: a focused action must keep its target.
    const sources = [attrs.service_payments, attrs.service_charges, attrs.service_adjustments];
    const counts = dcBillCounts(attrs);
    const services = this._hass?.services?.device_companion;
    const canReverse = !!(services?.preview_adjustment_reversal && services?.reverse_service_adjustment);
    const inputs = [...sources, ...sources.map(list => list?.length), ...counts, attrs.expiry_reminders, attrs.service_history_mode, canReverse];
    if (this._billData && inputs.every((v, i) => v === this._billData.inputs[i])) return;

    // A restored HA state can have counts but no live rows yet.
    const rows = dcBills(attrs);
    const incomplete = dcIncompleteBills(counts, rows);
    const bills = incomplete ? [] : rows;
    const pages = Math.max(1, Math.ceil(bills.length / dcBillPageSize));
    const corrected = new Set(bills.filter(row => row.adjustment && !row.undone && row.legacy_original).map(row => row.bill_id));
    const review = new Set();
    const originals = new Map();
    bills.forEach((bill, index) => {
      if (!bill.adjustment && bill.id) originals.set(bill.id, originals.has(bill.id) ? null : index);
      if (!bill.adjustment && dcSubcent(bill.amount) && !corrected.has(bill.id)) review.add(index);
    });
    if (this._billData?.bills.length !== bills.length) this._billPage = 0;
    this._billData = { inputs, bills, pages, review, originals, incomplete, canReverse };
    if (this._reversal && !this._busy && !incomplete) {
      const {id, bill_id} = this._reversal.row;
      const current = bills.find(item => item.adjustment && item.id === id && item.bill_id === bill_id);
      if (!canReverse || !current?.canReverse) {
        this._closeReversal(false);
        get("reversal-status").textContent = current?.undone ? "这笔调整已撤销。" : "账单已更新，请重新选择要撤销的调整。";
      }
    }
    get("bill-count").textContent = bills.length ? ` · ${bills.length} 笔` : "";
    let history = "";
    if (attrs.service_history_mode === "summary") history = "HA 历史记录只保留账单摘要。";
    if (attrs.service_history_mode === "oversized") history = "其他属性过大，HA 可能无法保存这条历史摘要。";
    const reminder = attrs.expiry_reminders ? "到期前 7 天、3 天和当天提醒。" : "可在集成设置中开启到期提醒。";
    get("bill-info").textContent = history + (incomplete ? "" : "CSV 在本机生成，包含所有已登记的付款和调整。") + reminder;
    get("bill-review").hidden = !review.size;
    get("bill-review").textContent = review.size ? `${review.size} 笔历史金额超过两位小数，查看首笔` : "";
    get("bill-pager").hidden = get("bill-range").hidden = pages <= 1;
    get("bill-page").innerHTML = Array.from({length:pages}, (_, i) => `<option value="${i}">${i + 1} / ${pages}</option>`).join("");
    this._renderBillRows();
  }

  _syncBillControls() {
    const get = id => this.content.getElementById(id);
    get("bill-export").disabled = !!this._busy || !this._billData?.bills.length;
    if (this._reversal) {
      get("reversal-submit").disabled = !!this._busy || !this._reversal.preview || !!this._billData?.incomplete;
      get("reversal-form").elements.reason.disabled = !!this._busy;
    }
    if (!this._billData) return;
    get("bill-prev").disabled = !!this._busy || this._billPage === 0;
    get("bill-next").disabled = !!this._busy || this._billPage >= this._billData.pages - 1;
    get("bill-page").disabled = !!this._busy;
    get("bill-page").value = String(this._billPage);
  }

  _showBillPage(page) {
    if (this._busy || !this._billData || !Number.isInteger(page)
        || page < 0 || page >= this._billData.pages || page === this._billPage) return;
    this._billPage = page;
    this._renderBillRows();
  }

  _renderBillRows() {
    const { bills, review, incomplete } = this._billData;
    const start = this._billPage * dcBillPageSize;
    const slice = bills.slice(start, start + dcBillPageSize);
    this._syncBillControls();
    this.content.getElementById("bill-range").textContent = bills.length
      ? `第 ${start + 1}–${start + slice.length} 笔，共 ${bills.length} 笔` : "";
    this.content.getElementById("bill-rows").innerHTML = slice.length ? slice.map((bill, index) => {
      const note = dcBillNote(bill);
      const check = review.has(start + index);
      const original = bill.adjustment ? this._billData.originals.get(bill.bill_id) : null;
      return `<div class="bill-row" tabindex="-1" data-bill-index="${start + index}"${check ? " data-review" : ""}>
        ${dcEscape(bill.paid_at || "日期未记录")} · ${dcEscape(dcBillLabels[bill.type] || "付款")} · ￥${dcBillAmount(bill.amount) || "—"}
        ${bill.coverage ? `<small>覆盖 ${dcEscape(bill.period_start)} 至 ${dcEscape(bill.period_end)} · ${dcNumber(bill.months_covered)} 个月</small>` : ""}
        ${note ? `<small>${dcEscape(note)}</small>` : ""}
        ${check ? "<strong>请核对原金额后更正</strong>" : ""}
        ${bill.adjustment ? `<small>关联原账单：${dcEscape(bill.bill_id)}</small>` : bill.id ? `<button type="button" class="action-btn-outline" data-bill-id="${dcEscape(bill.id)}" ${this._busy ? "disabled" : ""}>退款 / 更正</button>` : ""}
        ${Number.isInteger(original) ? `<button type="button" class="action-btn-outline" data-original-index="${original}" ${this._busy ? "disabled" : ""}>查看原账单</button>` : ""}
        ${bill.adjustment && bill.canReverse && this._billData.canReverse
          ? `<button type="button" class="action-btn-outline" data-bill-id="${dcEscape(bill.bill_id)}" data-adjustment-id="${dcEscape(bill.id)}" ${this._busy ? "disabled" : ""}>撤销${dcEscape(bill.type === "refund" ? "退款记录" : "更正")}</button>` : ""}
      </div>`;
    }).join("") : incomplete
      ? "<p>实时账单尚未载入完整，暂时无法导出。请等实体更新后再试。</p>"
      : "<p>尚无付款明细。旧记录的累计投入保留，不会自动补造历史账单。</p>";
  }

  _exportBills() {
    if (this._busy || !this._lastAttrs) return;
    const bills = dcBills(this._lastAttrs);
    if (!bills.length || dcIncompleteBills(dcBillCounts(this._lastAttrs), bills)) return;
    const blob = new Blob([dcBillCsv(this._lastAttrs, this.config.entity, bills)], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `HomeAsset-${String(this.config.entity).replace(/[^a-zA-Z0-9_.-]/g, "_")}-bills.csv`;
    document.body.append(link);
    link.click();
    link.remove();
    // Keep the URL alive while the browser starts the download, then release it.
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  _paymentTypeChanged() {
    const form = this.content.getElementById("payment-form");
    const renewal = form.elements.charge_type.value === "renewal";
    this._paymentCostEdited = false;
    const correction = form.elements.charge_type.value === "correction";
    const adjustment = ["refund", "correction"].includes(form.elements.charge_type.value);
    if (adjustment && !this._billChoicesLoaded) {
      form.elements.bill_id.innerHTML = dcBills(this._lastAttrs || {}).filter((bill) => !bill.adjustment && bill.id).map((bill) => `<option value="${dcEscape(bill.id)}">${dcEscape(bill.paid_at || "日期缺失")} · ${dcEscape(dcBillLabels[bill.type] || "付款")} · ￥${dcBillAmount(bill.amount) || "—"} · ${dcEscape(bill.id)}</option>`).join("");
      this._billChoicesLoaded = true;
    }
    this.content.getElementById("payment-bill").hidden = !adjustment;
    form.elements.bill_id.disabled = !adjustment;
    form.elements.bill_id.required = adjustment;
    form.elements.description.required = adjustment;
    form.elements.description.pattern = adjustment ? ".*\\S.*" : ".*";
    form.elements.description.placeholder = correction ? "例如，原付款日期记错" : adjustment ? "例如，提前退订" : "套餐、额度或账单备注";
    this.content.getElementById("payment-description-label").textContent = correction
      ? "更正原因（必填）" : adjustment ? "退款原因（必填）" : "说明（选填）";
    form.elements.cost.min = form.elements.charge_type.value === "refund" ? "0.01" : "0";
    this.content.getElementById("payment-amount-label").textContent = form.elements.charge_type.value === "correction" ? "更正后的原付款总金额（元）" : form.elements.charge_type.value === "refund" ? "实际已收到退款（元）" : "实际已支付金额（元）";
    this.content.getElementById("payment-help").textContent = correction ? "可只更正日期，不必修改金额。订阅账期从更正后的实际付款日期开始，按原覆盖月数重算到期日；原错误账期将被替换，记录保留供追溯。已有退款的账单不能再更正，套餐月费不变。" : adjustment ? "保留原账单并记录实际收到的退款，净费用随之调整；付款日期、到期日和套餐月费不变。这里只记账，不向平台申请退款。" : renewal ? "实际付款日期就是本账期起点，到期日按覆盖月数计算。此操作只登记已付款，不会向订阅平台付款。" : "此操作只登记已经支付的款项，不会向订阅平台付款。";
    this.content.getElementById("payment-date-label").textContent = correction ? "更正后的实际付款日期" : adjustment ? "实际收到退款的日期" : "实际付款日期";
    this.content.getElementById("payment-months").hidden = !renewal;
    this.content.getElementById("payment-monthly").hidden = form.elements.charge_type.value !== "upgrade";
    this.content.getElementById("payment-description").hidden = renewal;
    form.elements.months.disabled = !renewal;
    form.elements.months.required = renewal;
    form.elements.new_monthly_price.disabled = form.elements.charge_type.value !== "upgrade";
    form.elements.paid_at.value = this._lastAttrs?.today || new Date().toLocaleDateString("en-CA");
    this._prefillBillCorrection();
    this._previewRenewal();
  }

  _prefillBillCorrection() {
    const form = this.content.getElementById("payment-form");
    this._legacyOriginal = null;
    const confirm = form.elements.confirm_legacy;
    if (confirm) {
      confirm.required = confirm.checked = false;
      confirm.disabled = this.content.getElementById("legacy-confirm").hidden = true;
    }
    const type = form.elements.charge_type.value;
    if (!["correction", "refund"].includes(type)) return;
    const attrs = this._lastAttrs || {};
    const bills = dcBills(attrs);
    const bill = bills.find((item) => !item.adjustment && item.id === form.elements.bill_id.value);
    if (!bill) return;
    const legacy = dcSubcent(bill.amount) && !bills.some(row => row.adjustment && !row.undone && row.bill_id === bill.id && row.legacy_original);
    this.content.getElementById("payment-status").textContent = "";
    if (legacy) {
      this._legacyOriginal = dcBillAmount(bill.amount);
      form.elements.cost.value = "";
      if (type === "refund") {
        this.content.getElementById("payment-status").textContent = "这笔历史金额超过两位小数，请先选择更正并核对原值。";
        return;
      }
      this.content.getElementById("legacy-amount").textContent = `我已核对原金额 ￥${this._legacyOriginal}，保留原账单并按新金额更正`;
      this.content.getElementById("legacy-confirm").hidden = confirm.disabled = false;
      confirm.required = true;
      form.elements.paid_at.value = bill.paid_at || "";
      return;
    }
    if (type !== "correction") return;
    const delta = (Array.isArray(attrs.service_adjustments) ? attrs.service_adjustments : []).filter((item) => item?.bill_id === bill.id).reduce((sum, item) => sum + dcNumber(item.amount), 0);
    form.elements.cost.value = (dcNumber(bill.amount) + delta).toFixed(2);
    form.elements.paid_at.value = bill.paid_at || "";
  }

  async _callAction(action, data = {}) {
    const services = {
      renew_service: "renew_service",
      renew_service_perk: "renew_service_perk",
      record_service_charge: "record_service_charge",
      adjust_service_bill: "adjust_service_bill",
      reverse_service_adjustment: "reverse_service_adjustment",
      replace_consumable: "replace_consumable",
      set_lifecycle: "set_lifecycle",
    };
    const service = services[action];
    if (!service || !this.config?.entity || this._busy) return false;
    this._busy = true;
    this._syncBillControls();
    const isPerk = action === "renew_service_perk";
    const replacing = action === "replace_consumable";
    const reversing = action === "reverse_service_adjustment";
    const status = this.content.getElementById(reversing ? "reversal-status" : replacing ? "replacement-status" : isPerk ? "perk-status" : "payment-status");
    status.textContent = "正在保存…";
    this.content.querySelectorAll("button").forEach((button) => { button.disabled = true; });
    try {
      await this._hass.callService("device_companion", service, {
        entity_id: this.config.entity,
        ...data,
      });
      if (reversing) {
        if (this._reversal?.requestId === data.request_id) status.textContent = "已撤销。原调整和反向流水均已保留。";
        return true;
      }
      if (!replacing) status.textContent = isPerk ? "权益已更新，未新增付款。" : "已保存。账单将在实体更新后显示。";
      return true;
    } catch (error) {
      console.error("HomeAsset Companion service call failed", error);
      if (reversing) {
        if (this._reversal?.requestId !== data.request_id) return false;
        status.textContent = `撤销未确认。${error?.message || "请检查连接。"} 原样重试会沿用同一编号，账单发生变化后请重新预览。`;
        return false;
      }
      if (replacing) {
        if (this._replacement?.pending?.request_id !== data.request_id) return false;
        status.textContent = `换新未确认，${error?.message || "请检查连接"}。请先核对累计费用，重试将沿用原编号和金额。`;
        return false;
      }
      status.textContent = `保存未确认：${error?.message || "请检查连接后重试"}。原表单已保留，${isPerk ? "可重试，不会新增付款" : "重试同一笔不会重复记账"}。`;
      return false;
    } finally {
      this._busy = false;
      this.content.querySelectorAll("button").forEach((button) => { button.disabled = false; });
      this._syncBillControls();
    }
  }

  _syncDataCheck(stateObj) {
    const panel = this.content.getElementById("data-check");
    if (!panel) return;
    const entity = this.config?.entity, user = this._hass?.user?.id;
    const available = entity && stateObj && this._hass.services?.device_companion?.diagnose_record
      && typeof this._hass.callWS === "function";
    panel.hidden = !available;
    const current = this._checkContext;
    if (!available || current?.entity !== entity || current?.user !== user) {
      this._checkContext = available ? {entity, user} : null;
      panel.open = false;
      this.content.getElementById("check-status").textContent = "";
      this.content.getElementById("check-issues").innerHTML = "";
      this.content.getElementById("check-again").disabled = false;
      return;
    }
    if (current.done && current.version !== stateObj.last_updated) {
      current.done = false;
      this.content.getElementById("check-issues").innerHTML = "";
      this.content.getElementById("check-status").textContent = "记录已更新，请重新检查。";
    }
  }

  async _checkRecord() {
    const context = this._checkContext;
    if (!context || context.busy || context.entity !== this.config?.entity || context.user !== this._hass.user?.id) return;
    const status = this.content.getElementById("check-status");
    const issues = this.content.getElementById("check-issues");
    const retry = this.content.getElementById("check-again");
    context.busy = retry.disabled = true;
    context.done = false;
    context.version = this._hass.states[context.entity]?.last_updated;
    status.textContent = "正在检查记录和关联读数…";
    issues.innerHTML = "";
    try {
      const {response} = await this._hass.callWS({
        type:"call_service", domain:"device_companion", service:"diagnose_record", return_response:true,
        service_data:{entity_id:context.entity},
      });
      if (context !== this._checkContext) return;
      if (context.version !== this._hass.states[context.entity]?.last_updated) {
        status.textContent = "检查期间记录已更新，请重新检查。";
        return;
      }
      if (!Array.isArray(response?.issues) || !Number.isInteger(response.errors) ||
          !Number.isInteger(response.warnings) || response.errors + response.warnings !== response.issues.length ||
          response.issues.some(item => !item?.label || !item.message)) throw new Error("invalid report");
      issues.innerHTML = response.issues.map(item => `<li>
        <strong>${item.level === "error" ? "异常" : "提示"} · ${dcEscape(item.label)}</strong>
        <div>${dcEscape(item.message)}</div></li>`).join("");
      status.textContent = response.issues.length
        ? `${response.errors} 项异常，${response.warnings} 项提示。序号按保存顺序，含隐藏项目。`
        : "本次检查未发现异常。";
      context.done = true;
    } catch {
      if (context === this._checkContext) status.textContent = "暂时无法检查，请核对连接和主体传感器后重试。";
    } finally {
      if (context === this._checkContext) {
        context.busy = false;
        retry.disabled = !!this._busy;
      }
    }
  }

  updateData() {
    const shadow = this.content;
    const entityId = this.config?.entity;
    const stateObj = entityId ? this._hass.states[entityId] : undefined;
    this._syncDataCheck(stateObj);
    if (!stateObj) {
      const maintenance = shadow.getElementById("maintenance");
      if (maintenance && !maintenance.hidden && this._lastAttrs?.warranty) {
        maintenance.context = {hass:this._hass,entityId,attrs:this._lastAttrs,offline:true};
      }
      this._replacementStopped = true;
      shadow.getElementById("category-tag").textContent = "陪伴";
      shadow.getElementById("wearing-badge").style.display = "none";
      shadow.getElementById("content-area").style.display = "none";
      shadow.getElementById("empty-area").style.display = "block";
      return;
    }

    shadow.getElementById("content-area").style.display = "block";
    shadow.getElementById("empty-area").style.display = "none";

    const attrs = stateObj.attributes || {};
    this._lastAttrs = attrs;
    const state = stateObj.state;
    const kind = attrs.kind || (attrs.category === "虚拟服务" ? "service" : attrs.category === "纪念珍藏" ? "memorial" : "asset");
    const isService = kind === "service";
    const maintenance = shadow.getElementById("maintenance");
    if (maintenance) {
      maintenance.hidden = !(kind === "asset" && attrs.warranty && Number.isInteger(attrs.repair_count));
      if (!maintenance.hidden) {
        maintenance.context = {hass:this._hass,entityId,attrs,offline:["unknown","unavailable"].includes(state)};
      } else if (!["unknown","unavailable"].includes(state)) {
        maintenance.context = null;
      }
    }
    this._updateBillHistory(isService ? attrs : null);
    const isMemorial = kind === "memorial";
    const isEvent = kind === "event" || attrs.is_event === true;
    const terminalStatuses = new Set(["archived", "sold", "scrapped", "lost", "gifted", "canceled", "expired"]);
    const isTerminal = attrs.is_terminal === true || terminalStatuses.has(attrs.status);

    const themeColors = {
      "数码产品": "#4A90E2",
      "生活家电": "#D35400",
      "交通出行": "#50E3C2",
      "虚拟服务": "#9013FE",
      "纪念珍藏": "#E91E63",
      "纪念事件": "#E91E63",
      "其他类别": "#C4A484",
    };
    const mainCard = shadow.getElementById("main-card");
    const themeColor = Object.hasOwn(themeColors,attrs.category) ? themeColors[attrs.category] : "#C4A484";
    mainCard.style.setProperty("--dc-theme", themeColor);
    const hex = themeColor.replace("#", "");
    const r = parseInt(hex.slice(0, 2), 16);
    const g = parseInt(hex.slice(2, 4), 16);
    const b = parseInt(hex.slice(4, 6), 16);
    mainCard.style.setProperty("--dc-theme-rgb", `${r}, ${g}, ${b}`);

    shadow.getElementById("category-tag").textContent = attrs.category || "陪伴";
    shadow.getElementById("device-name").textContent = this.config.name || attrs.friendly_name || "设备";
    const availableDays = dcMetric(state);
    shadow.getElementById("days-value").textContent = availableDays === null ? "—" : state;
    shadow.getElementById("start-date-val").textContent = attrs.purchase_date || "...";
    shadow.getElementById("wearing-badge").style.display = attrs.is_wearing ? "block" : "none";

    const fallbackIcon = shadow.getElementById("device-icon");
    fallbackIcon.setAttribute("icon", dcSafeIcon(this.config.icon || "mdi:calendar-heart"));

    const unitEl = shadow.getElementById("days-unit");
    const stampEl = shadow.getElementById("retire-stamp");
    if (isTerminal) {
      mainCard.classList.add("is-retired");
      stampEl.style.display = "flex";
      const label = attrs.status_label || attrs.retire_reason || "已停止";
      let stampHtml = `<span class="stamp-main">${dcEscape(label)}</span>`;
      if (attrs.stored_status === "sold" && dcNumber(attrs.recovery_amount) > 0) {
        stampHtml += `<span class="stamp-sub">回收 ￥${dcNumber(attrs.recovery_amount).toFixed(2)}</span>`;
      }
      stampEl.innerHTML = stampHtml;
      unitEl.textContent = attrs.status === "expired" ? "天（服务已到期）" : "天（已定格）";
    } else {
      mainCard.classList.remove("is-retired");
      stampEl.style.display = "none";
      if (attrs.status === "idle") unitEl.textContent = "天（闲置持有）";
      else if (isService) unitEl.textContent = "天（服务中）";
      else if (isMemorial || isEvent) unitEl.textContent = "天（已记录）";
      else unitEl.textContent = "天的陪伴";
    }

    if (availableDays === null) unitEl.textContent = state === "unavailable" ? "实体离线" : "天数暂不可用";

    const endTag = shadow.getElementById("end-tag");
    if (isService && attrs.expiration_date) {
      endTag.style.display = "inline-flex";
      shadow.getElementById("end-date-val").textContent = attrs.expiration_date;
    } else {
      endTag.style.display = "none";
    }

    const iconBox = shadow.getElementById("icon-box");
    const imageUrl = dcImageThumbnail(dcSafeImageUrl(this.config.image || attrs.device_image || attrs.entity_picture || ""));
    const sessionChanged = this._photoConnection !== this._hass.connection ||
      this._photoUser !== this._hass.user?.id;
    this._photoConnection = this._hass.connection;
    this._photoUser = this._hass.user?.id;
    let image = iconBox.querySelector("img.device-photo");
    if (imageUrl) {
      if (!image) {
        image = document.createElement("img");
        image.className = "device-photo";
        image.addEventListener("error", () => {
          image.style.display = "none";
          fallbackIcon.style.display = "block";
        });
        iconBox.appendChild(image);
      }
      if (sessionChanged || image.dataset.source !== imageUrl) {
        image.dataset.source = imageUrl;
        image.style.display = "block";
        fallbackIcon.style.display = "none";
        dcShowImage(image, imageUrl, this._hass);
      }
    } else {
      if (image) image.remove();
      fallbackIcon.style.display = "block";
    }

    const financialZone = shadow.getElementById("financial-zone");
    const dailyDetails = shadow.getElementById("daily-cost-details");
    dailyDetails.style.display = !isService && !isMemorial && !isEvent ? "block" : "none";
    if (!isService && !isMemorial && !isEvent) {
      const rows = dcDailyCostRows(attrs);
      // Keep the native details element (and its open/focus state) alive across
      // HA updates. Only changed observations need new row content.
      if (rows !== this._dailyCostRows) {
        shadow.getElementById("daily-cost-nodes").innerHTML = rows;
        this._dailyCostRows = rows;
      }
    }
    const memorialDiary = shadow.getElementById("memorial-diary");
    if (isEvent) {
      financialZone.style.display = "none";
      memorialDiary.style.display = "none";
    } else if (isMemorial) {
      financialZone.style.display = "none";
      memorialDiary.style.display = "block";
      shadow.getElementById("diary-story").textContent = attrs.story || "这里还没有写下这件物品的故事。";
      const location = shadow.getElementById("diary-location");
      if (attrs.location || attrs.is_wearing) {
        location.style.display = "flex";
        location.replaceChildren();
        const icon = document.createElement("ha-icon");
        icon.setAttribute("icon", "mdi:map-marker-radius");
        const text = document.createElement("span");
        text.textContent = attrs.is_wearing ? "随身佩戴中" : `存放在：${attrs.location}`;
        location.append(icon, text);
      } else {
        location.style.display = "none";
      }
    } else {
      financialZone.style.display = "block";
      memorialDiary.style.display = "none";
      const historicalDaily = dcMetric("historical_daily_cost" in attrs ? attrs.historical_daily_cost : attrs.daily_cost);
      const historicalMonthly = "historical_monthly_cost" in attrs ? dcMetric(attrs.historical_monthly_cost)
        : historicalDaily === null ? null : historicalDaily * 30.4375;
      const mainNet = dcMetric("main_net_investment" in attrs ? attrs.main_net_investment : attrs.net_price ?? attrs.total_price);
      const totalCons = dcMetric(attrs.total_consumable_cost);
      const totalAcc = dcMetric(attrs.total_accessory_net);
      const hasAccessories = attrs.accessories_list?.length > 0 || (totalAcc !== null && totalAcc !== 0);
      const tile = (label,value,accent=false) => `<div class="stat-item${accent ? " emphasis" : ""}"><span class="stat-label">${label}</span><span class="stat-value">${dcMetricMoney(value)}</span></div>`;
      const gridItems = [
        tile("历史日均成本",historicalDaily),
        tile(isService ? "服务累计净投入" : "主体净投入",mainNet),
      ];
      if (isService) {
        const months = Math.max(1, dcNumber(attrs.service_period_months, 1));
        gridItems.push(
          tile("套餐月费（参考）",attrs.plan_monthly_price),
          tile(`本期基础（${months}个月）`,attrs.current_period_cost),
          tile("本期追加",attrs.current_period_extra_cost),
          tile("本期合计",attrs.current_period_total_cost,true),
        );
      }
      if (hasAccessories && !isService) {
        const combined = mainNet === null || totalAcc === null ? null : mainNet + totalAcc;
        gridItems.push(tile("主体与配件净投入",combined,true));
      }
      if (totalCons > 0) gridItems.push(tile("历史耗材投入",totalCons,true));
      shadow.getElementById("financial-grid").innerHTML = gridItems.join("");

      const breakdown = shadow.getElementById("cost-breakdown");
      const breakdownItems = [
        `<div class="cost-tag">历史月均 <span class="hl">${dcMetricMoney(historicalMonthly)}</span></div>`,
        `<div class="cost-tag">当前月度运行 <span class="hl">${dcMetricMoney(attrs.current_monthly_cost)}</span></div>`,
      ];
      if (isService && attrs.payment_coverage_end) {
        const mismatch = attrs.payment_coverage_status === "mismatch";
        breakdownItems.push(
          `<div class="cost-tag${mismatch ? " warning" : ""}">${mismatch ? "付款覆盖需核对" : "已付款覆盖至"} <span class="hl">${dcEscape(attrs.payment_coverage_end)}</span></div>`,
        );
      }
      if (isService && dcNumber(attrs.current_month_extra_cost) > 0) {
        breakdownItems.push(
          `<div class="cost-tag">本月额外支出 <span class="hl">￥${dcNumber(attrs.current_month_extra_cost).toFixed(2)}</span></div>`,
        );
      }
      if (isService && dcNumber(attrs.total_saved_value) > 0) {
        breakdownItems.unshift(`<div class="saved-value-tag"><ha-icon icon="mdi:gift-open" style="--mdc-icon-size:14px;color:inherit;"></ha-icon>附加权益价值 ￥${dcNumber(attrs.total_saved_value).toFixed(2)}</div>`);
      }
      breakdown.style.display = "flex";
      breakdown.innerHTML = breakdownItems.join("");
    }

    const installment = shadow.getElementById("installment-section");
    if (attrs.installment_months > 0 && !attrs.is_paid_off && !attrs.early_payoff) {
      installment.style.display = "block";
      const paid = dcNumber(attrs.months_paid);
      const total = Math.max(1, dcNumber(attrs.installment_months, 1));
      const ratio = Math.max(0, Math.min(1, paid / total));
      shadow.getElementById("installment-text").textContent = `${dcNumber(attrs.installment_interest) <= 0 ? "免息分期" : "分期进度"} (${paid}/${total})`;
      shadow.getElementById("outstanding-balance").textContent = `待还：￥${dcNumber(attrs.outstanding_balance).toFixed(2)}`;
      const fill = shadow.getElementById("progress-fill");
      fill.style.width = `${ratio * 100}%`;
      fill.style.backgroundColor = ratio >= 0.33 ? "#2196F3" : "#FFC107";
    } else {
      installment.style.display = "none";
    }

    const serviceContainer = shadow.getElementById("service-progress-container");
    if (isService) {
      serviceContainer.style.display = "block";
      const header = shadow.getElementById("service-header-text");
      const remain = shadow.getElementById("service-remain-text");
      const fill = shadow.getElementById("service-fill");
      const renew = shadow.getElementById("btn-renew-service");
      const recordCharge = shadow.getElementById("btn-record-service-charge");
      const expiration = attrs.expiration_date;
      recordCharge.style.display = ["canceled", "expired"].includes(attrs.status) || attrs.stored_status === "canceled" ? "none" : "inline-flex";
      if (attrs.status === "canceled" || attrs.stored_status === "canceled") {
        header.textContent = "订阅已取消";
        remain.textContent = "";
        fill.style.width = "0%";
        fill.style.backgroundColor = "#9E9E9E";
        renew.style.display = "none";
      } else if (expiration === "永久" || attrs.service_phase === "permanent") {
        header.textContent = "永久有效";
        remain.textContent = "∞";
        fill.style.width = "100%";
        fill.style.backgroundColor = "#4CAF50";
        renew.style.display = "none";
      } else if (expiration) {
        header.textContent = `订阅至 ${expiration}`;
        const today = attrs.service_phase === "due_today" || (!attrs.service_phase && [0, "0"].includes(attrs.service_remain_days));
        remain.textContent = attrs.status === "expired" ? "已到期" : today ? "今日到期" : `剩 ${dcNumber(attrs.service_remain_days)} 天`;
        const percent = Math.max(0, Math.min(100, dcNumber(attrs.service_percent)));
        const days = dcNumber(attrs.service_remain_days);
        fill.style.width = `${percent}%`;
        fill.style.backgroundColor = attrs.status === "expired" || today ? "#E53935" : days <= 7 ? "#FF9800" : "#4CAF50";
        renew.style.display = attrs.stored_status === "canceled" ? "none" : "inline-flex";
      } else {
        header.textContent = "尚未配置到期日";
        remain.textContent = "-";
        fill.style.width = "0%";
        fill.style.backgroundColor = "#E53935";
        renew.style.display = "none";
      }
    } else {
      serviceContainer.style.display = "none";
      shadow.getElementById("btn-record-service-charge").style.display = "none";
    }

    const consumablesContainer = shadow.getElementById("consumables-container");
    const consumables = dcCardItems(attrs.consumables_list);
    const paused = isTerminal || attrs.status === "idle";
    if (this._lowReminder && (this._lowReminder.user !== this._hass.user?.id ||
        (!["unavailable","unknown"].includes(state) && !consumables.some(it => it.id === this._lowReminder.id && it.low_reminder)))) {
      this._closeLowReminder();
    }
    this._replacementStopped = isTerminal;
    if (this._replacement) {
      const item = consumables.find(cons => cons.id === this._replacement.id);
      if (isTerminal || !item || this._replacement.key !== this._replacementKey(item.id)) {
        this._replacement = null;
        shadow.getElementById("replacement-form").hidden = true;
        shadow.getElementById("replacement-status").textContent = "";
      } else {
        this._syncReplacement(item);
      }
    }
    const consumableFingerprint = JSON.stringify({ entityId, user:this._hass.user?.id, consumables, isTerminal, paused });
    if (sessionChanged || this._lastConsFingerprint !== consumableFingerprint) {
      this._lastConsFingerprint = consumableFingerprint;
      this._replacementButtons = new Map();
      this._consumableSections = new Map();
      consumablesContainer.innerHTML = "";
      consumables.forEach((cons) => {
        const section = document.createElement("div");
        section.className = "progress-section";
        if (cons.id && !this._consumableSections.has(cons.id)) this._consumableSections.set(cons.id, section);
        const readable = cons.tracking_available !== false && ["number", "string"].includes(typeof cons.percent)
          && String(cons.percent).trim() !== "" && Number.isFinite(Number(cons.percent));
        const percent = readable ? Math.max(0, Math.min(100, Number(cons.percent))) : null;
        const image = dcImageThumbnail(dcSafeImageUrl(cons.image || ""));
        const iconHtml = image
          ? `<div class="consumable-icon-box"><img/><ha-icon icon="mdi:filter-outline" style="display:none;"></ha-icon></div>`
          : `<div class="consumable-icon-box"><ha-icon icon="mdi:filter-outline"></ha-icon></div>`;
        const missing = !readable && (cons.is_smart || cons.tracking_available === false);
        const remainText = missing ? "暂无读数" : (cons.is_smart ? `${percent ?? "-"}%` : `剩 ${dcEscape(cons.remain || "-")}`);
        const dailyText = missing ? "" : `预计 ￥${dcNumber(cons.current_daily_cost ?? cons.daily_cost).toFixed(2)}/天`;
        const warning = cons.low_reminder ? cons.replacement_due : percent <= 25;
        const barColor = percent === null || cons.low_reminder?.status === "waiting" ? "#9E9E9E" : warning ? "#E53935" : percent <= 50 ? "#FFC107" : "#8BC34A";
        const pending = dcReadReplacement(this._replacementKey(cons.id));
        const buttonHtml = isTerminal || !cons.id ? "" : `<button type="button" class="action-btn-outline" data-replace ${this._busy ? "disabled" : ""}>${pending ? "核对换新" : "登记换新"}</button>`;
        const notice = kind === "asset" && cons.id ? dcConsumableStatus(cons, paused) : "";
        section.innerHTML = `<div class="progress-header"><span style="display:flex;align-items:center;gap:8px;">${iconHtml}<span>${dcEscape(cons.name || "耗材")}</span></span><span style="display:flex;gap:8px;align-items:center;"><span>${remainText} <span style="opacity:.6;font-weight:normal;">${dailyText}</span></span>${buttonHtml}</span></div><div class="progress-bar-bg"><div class="progress-bar-fill" style="width:${percent ?? 0}%;background-color:${barColor}!important;"></div></div>${notice}`;
        if (notice) {
          const reminder = section.querySelector("[data-low-reminder]");
          if (reminder) reminder.addEventListener("click", () => this._openLowReminder(cons.id));
        }
        consumablesContainer.appendChild(section);
        const imageElement = section.querySelector(".consumable-icon-box img");
        if (imageElement) dcShowImage(imageElement, image, this._hass);
        if (imageElement) imageElement.addEventListener("error", () => {
          imageElement.style.display = "none";
          imageElement.nextElementSibling.style.display = "block";
        });
        const button = section.querySelector("[data-replace]");
        if (button) {
          this._replacementButtons.set(cons.id, button);
          button.addEventListener("click", () => this._openReplacement(cons.id));
        }
      });
    }

    const accessoriesContainer = shadow.getElementById("accessories-container");
    const accessories = dcCardItems(attrs.accessories_list);
    const accessoryFingerprint = JSON.stringify({ accessories, kind, isTerminal });
    if (sessionChanged || this._lastAccFingerprint !== accessoryFingerprint) {
      this._lastAccFingerprint = accessoryFingerprint;
      accessoriesContainer.className = `accessories-grid ${((isMemorial || isService) && accessories.length > 1) ? "grid-2" : "grid-1"}`;
      accessoriesContainer.innerHTML = "";
      accessories.forEach((acc) => {
        const div = document.createElement("div");
        const accTerminal = acc.is_retired === true || terminalStatuses.has(acc.status);
        div.className = `accessory-item ${accTerminal ? "acc-lost" : ""}`;
        const statusLabel = acc.status_label || acc.reason || "已停止";
        const stamp = accTerminal ? `<div class="lost-overlay"></div><div class="lost-stamp-mini">${dcEscape(statusLabel)}</div>` : "";
        const defaultIcon = isService ? "mdi:gift" : isMemorial ? "mdi:ring" : "mdi:puzzle-outline";
        const image = dcImageThumbnail(dcSafeImageUrl(acc.image || ""));
        const iconHtml = image
          ? `<img class="acc-actual-img"><ha-icon class="acc-fallback-icon" icon="${defaultIcon}" style="display:none;"></ha-icon>`
          : `<ha-icon class="acc-fallback-icon" icon="${defaultIcon}"></ha-icon>`;
        let priceHtml;
        let metaHtml;
        if (isService) {
          priceHtml = `<div class="acc-value">权益价值 ￥${dcNumber(acc.price).toFixed(2)}</div>`;
          metaHtml = `<span>${dcEscape(acc.service_period_start || acc.purchase_date || "")}</span><span>${acc.expiration_date ? `至 ${dcEscape(acc.expiration_date)}` : "未登记到期日"}</span><span>${acc.follow_main_renewal === false ? "独立期限" : "随主服务续订"}</span>`;
        } else {
          priceHtml = `<div class="acc-price">净投入 ￥${dcNumber(acc.net_investment ?? acc.price).toFixed(2)}</div>`;
          metaHtml = `<span>${dcEscape(acc.purchase_date || "")}</span><span>${isMemorial ? "相伴" : "记录"} ${dcNumber(acc.days)} 天</span>`;
        }
        if (accTerminal) metaHtml += `<span style="background:rgba(229,57,53,.1);color:#E53935;border:none;">${dcEscape(statusLabel)}</span>`;

        let installmentHtml = "";
        if (!isMemorial && !isService && acc.is_installment && acc.installment_months > 0 && !acc.is_paid_off && !acc.early_payoff) {
          const ratio = Math.max(0, Math.min(1, dcNumber(acc.months_paid) / Math.max(1, dcNumber(acc.installment_months, 1))));
          installmentHtml = `<div style="display:flex;justify-content:space-between;font-size:.7rem;margin-top:8px;color:var(--dc-text-sub);width:100%;"><span>${dcNumber(acc.installment_interest) <= 0 ? "免息" : "分期"} (${dcNumber(acc.months_paid)}/${dcNumber(acc.installment_months)})</span><span>待还￥${dcNumber(acc.outstanding_balance).toFixed(2)}</span></div><div class="acc-inst-bar" style="width:100%;"><div class="acc-inst-fill" style="width:${ratio * 100}%;background-color:${ratio >= .33 ? "#2196F3" : "#FFC107"}!important;"></div></div>`;
        }
        const perkAction = isService && dcPerkCanRenew(acc, attrs) ? `<div class="perk-actions"><button type="button" class="action-btn-outline" data-perk-renew ${this._busy ? "disabled" : ""}>${acc.follow_main_renewal === false ? "登记续订" : "同步主服务"}</button></div>` : "";
        div.innerHTML = `${stamp}<div class="acc-top"><div class="acc-img-box">${iconHtml}</div><div class="acc-info"><div class="acc-name">${acc.is_wearing ? "✨ " : ""}${dcEscape(acc.name || "附属项目")}</div>${priceHtml}</div></div><div class="acc-meta">${metaHtml}</div>${installmentHtml}${perkAction}`;
        accessoriesContainer.appendChild(div);
        div.querySelector("[data-perk-renew]")?.addEventListener("click", () => this._openPerk(acc.id));
        const imageElement = div.querySelector("img.acc-actual-img");
        if (imageElement) dcShowImage(imageElement, image, this._hass);
        if (imageElement) imageElement.addEventListener("error", () => {
          imageElement.style.display = "none";
          imageElement.nextElementSibling.style.display = "block";
        });
      });
    }

    const badgeContainer = shadow.getElementById("badges-container");
    const badges = attrs.badges || [];
    const badgeFingerprint = JSON.stringify(badges);
    if (this._lastBadgeFP !== badgeFingerprint) {
      this._lastBadgeFP = badgeFingerprint;
      badgeContainer.innerHTML = "";
      badgeContainer.style.display = badges.length ? "flex" : "none";
      badges.forEach((badge) => {
        const item = document.createElement("div");
        item.className = "badge-item";
        if (/^#[0-9a-f]{6}$/i.test(badge.color || "")) item.style.color = badge.color;
        const icon = document.createElement("ha-icon");
        icon.setAttribute("icon", dcSafeIcon(badge.icon || "mdi:information-outline"));
        icon.style.setProperty("--mdc-icon-size", "14px");
        const label = document.createElement("span");
        label.textContent = badge.label || "";
        item.append(icon, label);
        badgeContainer.appendChild(item);
      });
    }
  }

  getCardSize() { return 4; }
}

class DeviceCompanionCardEditor extends HTMLElement {
  constructor() { super(); this.attachShadow({mode:"open"}); }
  setConfig(config) { this._config = {...config}; this.updateForm(); }
  set hass(hass) { this._hass = hass; this._imageDialog?.syncTheme(); this.updateForm(); }
  disconnectedCallback() { this._imageDialog?.close(true); }
  updateForm() {
    if (!this._hass || !this._config) return;
    let form = this.shadowRoot.querySelector("ha-form");
    const changed = config => {
      this._config = config; this.updateForm();
      this.dispatchEvent(new CustomEvent("config-changed", {detail:{config},bubbles:true,composed:true}));
    };
    if (!form) {
      form = document.createElement("ha-form");
      form.schema = [{name:"entity",selector:{entity:{domain:"sensor"}}},{name:"name",selector:{text:{}}},{name:"icon",selector:{icon:{}}}];
      form.computeLabel = field => ({entity:"关联陪伴传感器",name:"覆盖显示名称",icon:"覆盖默认图标"}[field.name] || field.name);
      form.addEventListener("value-changed", event => changed({...this._config,...event.detail.value}));
      this._imageSection = dcImageEditorSection(this,changed);
      this.shadowRoot.appendChild(form); this.shadowRoot.appendChild(this._imageSection);
    }
    form.hass = this._hass; form.data = this._config; this._imageSection.update();
  }
}

if (!customElements.get("device-companion-editor-v2")) customElements.define("device-companion-editor-v2", DeviceCompanionCardEditor);
if (!customElements.get("device-companion-card")) customElements.define("device-companion-card", DeviceCompanionCard);

// 彻底闭环注册器
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "device-companion-card")) {
  window.customCards.push({
    type: "device-companion-card",
    name: "HomeAsset Companion 详情卡",
    preview: true,
    description: "v1.5.4 支持只读数据检查、耗材提醒、维修与保修、订阅账单核对。"
  });
}
