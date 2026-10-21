import { dcImageThumbnail, dcOpenImageManager, dcImageEditorSection } from "./device-companion-images.js";

/**
 * HomeAsset Companion Detail Card v1.4.1b2
 * Compatible with legacy V153 entities and the V2 lifecycle schema.
 */

const dcEscape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const dcNumber = (value, fallback = 0) => { const parsed = Number(value); return Number.isFinite(parsed) ? parsed : fallback; };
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
const dcSafeImageUrl = (value) => { const raw = String(value || "").trim(); return raw.startsWith("/local/") || raw.startsWith("http://") || raw.startsWith("https://") ? encodeURI(raw) : ""; };
const dcBillLabels = { initial: "首次付款", renewal: "续订付款", upgrade: "升级差价", extra_quota: "额外额度", other: "其他支出", refund: "退款", correction: "账单更正" };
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
  if (!correction?.before || !correction?.after) return bill.description || "";
  return `${bill.description || "账单更正"}；实际付款日期 ${correction.before.paid_at} 更正为 ${correction.after.paid_at}；更正后账期 ${correction.after.period_start} 至 ${correction.after.period_end}（原错误账期已替换）`;
};
const dcBills = (attrs) => [
  ...(Array.isArray(attrs.service_payments) ? attrs.service_payments : []).filter((bill) => bill && typeof bill === "object" && !Array.isArray(bill)).map((bill) => ({ ...bill, type: bill.payment_type, amount: bill.amount, coverage: true })),
  ...(Array.isArray(attrs.service_charges) ? attrs.service_charges : []).filter((bill) => bill && typeof bill === "object" && !Array.isArray(bill)).map((bill) => ({ ...bill, type: bill.charge_type, amount: bill.cost, coverage: false })),
  ...(Array.isArray(attrs.service_adjustments) ? attrs.service_adjustments : []).filter((bill) => bill && typeof bill === "object" && !Array.isArray(bill)).map((bill) => ({ ...bill, type: bill.operation, amount: bill.amount, coverage: false, adjustment: true })),
].sort((a, b) => String(b.paid_at || "").localeCompare(String(a.paid_at || "")));
// Quote every field and neutralize spreadsheet formulas in user-entered text.
const dcCsvCell = (value) => {
  let text = String(value ?? "");
  if (typeof value !== "number" && /^[\s\u0000-\u001f]*[=+@-]/u.test(text)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
};
const dcBillCsv = (attrs, entityId) => {
  const money = (value) => ["number", "string"].includes(typeof value) && String(value).trim() !== "" && Number.isFinite(Number(value)) ? Number(value).toFixed(2) : "";
  const rows = [["实体ID", "名称", "账单ID", "付款日期", "付款类型", "金额（元）", "覆盖起始日", "覆盖结束日", "覆盖月数", "说明", "关联原账单ID"]];
  for (const bill of dcBills(attrs)) rows.push([
    entityId, attrs.friendly_name || "", bill.id, bill.paid_at,
    dcBillLabels[bill.type] || bill.type || "付款", money(bill.amount),
    bill.coverage ? bill.period_start : "", bill.coverage ? bill.period_end : "",
    bill.coverage ? bill.months_covered : "", dcBillNote(bill), bill.bill_id,
  ]);
  // Amounts have already been validated/formatted above. Keep signed numeric
  // cells numeric for spreadsheet sums; only text needs formula protection.
  return "\ufeff" + rows.map((row, index) => row.map((value, column) => index > 0 && column === 5 && value !== "" ? `"${value}"` : dcCsvCell(value)).join(",")).join("\r\n") + "\r\n";
};

class DeviceCompanionCard extends HTMLElement {
  static getStubConfig() { return { entity: "", name: "", icon: "mdi:calendar-heart" }; }
  static async getConfigElement() { return document.createElement("device-companion-editor-v2"); }

  set hass(hass) {
    this._hass = hass;
    this._imageDialog?.syncTheme();
    if (!this.content) this.initView();
    this.updateData();
  }
  setConfig(config) { this.config = config; }
  disconnectedCallback() { this._imageDialog?.close(true); }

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
        :host { --dc-theme: #C4A484; --dc-bg-color: var(--card-background-color, #FCFBF9); --dc-text-main: var(--primary-text-color, #4A4A4A); --dc-text-sub: var(--secondary-text-color, #8C8C8C); --dc-progress-bg: var(--secondary-background-color, #EAE6DF); --dc-shadow: 8px 8px 24px rgba(0,0,0,0.06), -8px -8px 24px rgba(255,255,255,0.7); }
        ha-card { position: relative; background-color: var(--dc-bg-color); border-radius: 24px; border: none; box-shadow: var(--dc-shadow); padding: 24px; font-family: 'Helvetica Neue', Arial, sans-serif; display: flex; flex-direction: column; gap: 16px; transition: all 0.5s ease; overflow: hidden; }
        #content-area { transition: all 0.5s ease; }
        ha-card.is-retired #content-area { filter: grayscale(85%) opacity(0.85) sepia(15%); }
        
        .category-tag { position: absolute; top: 0; left: 0; z-index: 5; background: var(--dc-theme); color: white; padding: 5px 14px; border-radius: 24px 0 16px 0; font-size: 0.75rem; font-weight: bold; letter-spacing: 1px; box-shadow: 2px 2px 8px rgba(0,0,0,0.1); }
        
        .wearing-badge { position: absolute; top: 14px; right: 14px; color: #FFD700; filter: drop-shadow(0 0 4px rgba(255,215,0,0.6)); animation: pulse 2s infinite; }
        @keyframes pulse { 0% { transform: scale(1); opacity: 0.8; } 50% { transform: scale(1.2); opacity: 1; } 100% { transform: scale(1); opacity: 0.8; } }

        .retire-stamp { position: absolute; top: 25px; right: 30px; z-index: 10; pointer-events: none; color: #E53935; border: 3px solid #E53935; border-radius: 5px 8px 4px 6px / 7px 3px 6px 4px; padding: 6px 14px; transform: rotate(-15deg); display: flex; flex-direction: column; align-items: center; justify-content: center; line-height: 1.1; mix-blend-mode: multiply; opacity: 0.9; animation: stampDown 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275) forwards; }
        .stamp-main { font-size: 1.2rem; font-weight: 900; letter-spacing: 2px; margin-right: -2px; }
        .stamp-sub { font-size: 0.75rem; font-weight: 700; border-top: 2px dashed rgba(229,57,53, 0.85); margin-top: 4px; padding-top: 4px; }
        @keyframes stampDown { 0% { transform: scale(1.3) rotate(0deg); opacity: 0; } 100% { transform: scale(1) rotate(-15deg); opacity: 0.9; } }

        .header { display: flex; align-items: center; gap: 14px; margin-top: 8px; }
        .icon-wrapper { width: 56px; height: 56px; border-radius: 16px; position: relative; overflow: hidden; background: var(--dc-bg-color); box-shadow: 4px 4px 10px rgba(0,0,0,0.06), inset 2px 2px 4px rgba(255,255,255,0.5); display: flex; align-items: center; justify-content: center; color: var(--dc-theme); border: 1px solid rgba(128,128,128,0.05); }
        .device-photo { width: 100%; height: 100%; object-fit: cover; position: absolute; top: 0; left: 0; }
        button.icon-wrapper { flex-shrink:0; padding:0; cursor:pointer; }
        button.icon-wrapper:focus-visible { outline:3px solid var(--primary-color,#4A90E2); outline-offset:3px; }
        .device-name { font-size: 1.3rem; font-weight: 700; color: var(--dc-text-main); max-width: 65%; line-height:1.2;}
        
        .main-stats { display: flex; align-items: baseline; margin: 12px 0; }
        .days-value { font-size: 3.8rem; font-weight: 800; line-height: 1; color: var(--dc-text-main); letter-spacing: -1px; }
        .days-unit { font-size: 1rem; color: var(--dc-text-sub); margin-left: 8px; font-weight: 600; }
        
        .tags-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px; }
        .soft-tag { font-size: 0.7rem; font-weight: 600; padding: 4px 10px; border-radius: 8px; background: var(--dc-progress-bg); color: var(--dc-text-main); display: inline-flex; align-items: center; gap: 4px; box-shadow: inset 1px 1px 3px rgba(0,0,0,0.02); }
        .soft-tag ha-icon { --mdc-icon-size: 12px; color: var(--dc-theme); }

        .financial-grid { display: grid; gap: 14px; margin-top: 12px; padding-top: 18px; border-top: 1px dashed rgba(128,128,128,0.2); }
        .stat-item { background: var(--card-background-color, #ffffff); padding: 12px 14px; border-radius: 14px; display: flex; flex-direction: column; gap: 4px; box-shadow: 0 4px 12px rgba(0,0,0,0.03); border: 1px solid rgba(128,128,128,0.06); }
        .stat-label { font-size: 0.75rem; color: var(--dc-text-sub); font-weight: 500; }
        .stat-value { font-size: 1.15rem; font-weight: 800; color: var(--dc-text-main); }
        
        .cost-tags-wrapper { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
        .cost-tag { font-size: 0.7rem; padding: 4px 12px; border-radius: 8px; background: rgba(128,128,128,0.05); color: var(--dc-text-sub); display: inline-flex; align-items: baseline; gap: 4px; font-weight: 500; border: 1px solid rgba(128,128,128,0.08); }
        .cost-tag .hl { color: var(--dc-theme); font-weight: 800; }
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
        .cost-tag.warning { color: #E65100; background: rgba(255,152,0,0.1); border-color: rgba(255,152,0,0.3); }
        .cost-tag.warning .hl { color: #E65100; }
        .saved-value-tag { font-size: 0.75rem; padding: 4px 12px; border-radius: 8px; background: linear-gradient(90deg, #FFD700, #FFA500); color: #fff; display: inline-flex; align-items: center; gap: 4px; font-weight: 700; box-shadow: 0 2px 6px rgba(255,165,0,0.3); }
        
        .memorial-diary { margin-top: 16px; padding: 18px; border-radius: 16px; background: linear-gradient(135deg, rgba(var(--dc-theme-rgb), 0.08) 0%, rgba(var(--dc-theme-rgb), 0.02) 100%); border: 1px solid rgba(var(--dc-theme-rgb), 0.2); box-shadow: inset 2px 2px 10px rgba(0,0,0,0.02); }
        .diary-story { font-size: 0.9rem; color: var(--dc-text-main); line-height: 1.6; font-style: italic; white-space: pre-wrap; font-weight: 500; }
        .diary-location { font-size: 0.75rem; color: var(--dc-theme); margin-top: 14px; display: flex; align-items: center; gap: 6px; font-weight: 700; background: rgba(255,255,255,0.5); padding: 4px 8px; border-radius: 6px; width: fit-content; }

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
        .grid-2 { grid-template-columns: repeat(2, 1fr); }
        @media (max-width: 380px) { .grid-2 { grid-template-columns: 1fr; } }
        
        .accessory-item { background: var(--card-background-color, #ffffff); border-radius: 16px; padding: 16px; box-shadow: 0 4px 15px rgba(0,0,0,0.04); border: 1px solid rgba(128,128,128,0.08); position: relative; display: flex; flex-direction: column; gap: 12px; transition: transform 0.2s ease; overflow: hidden; }
        .accessory-item:hover { transform: translateY(-2px); box-shadow: 0 6px 20px rgba(0,0,0,0.06); }
        
        /* 🔥 全局化退役样式：无论是封存、遗失还是失效，全部变灰 */
        .acc-lost { filter: grayscale(1) opacity(0.7); background: #f9f9f9; }
        
        .acc-top { display: flex; flex-direction: row; align-items: center; gap: 16px; z-index: 5; position: relative; }
        
        .acc-img-box { width: 56px; height: 56px; border-radius: 12px; background: var(--dc-progress-bg); display: flex; align-items: center; justify-content: center; overflow: hidden; flex-shrink: 0; box-shadow: inset 0 2px 4px rgba(0,0,0,0.05); border: 1px solid rgba(128,128,128,0.1); position: relative; }
        .acc-img-box img.acc-actual-img { width: 100%; height: 100%; object-fit: cover; position: absolute; inset: 0; z-index: 2; }
        .acc-img-box ha-icon.acc-fallback-icon { color: var(--dc-text-sub); --mdc-icon-size: 28px; position: relative; z-index: 1; }
        
        .consumable-icon-box { width: 28px; height: 28px; border-radius: 8px; background: var(--dc-progress-bg); display: flex; align-items: center; justify-content: center; overflow: hidden; position: relative; box-shadow: 1px 1px 4px rgba(0,0,0,0.08); }
        .consumable-icon-box img { width: 100%; height: 100%; object-fit: cover; position: absolute; inset: 0; z-index: 2; }
        .consumable-icon-box ha-icon { --mdc-icon-size: 18px; color: var(--dc-theme); position: relative; z-index: 1; }

        .acc-info { display: flex; flex-direction: column; gap: 4px; justify-content: center; flex-grow: 1; overflow: hidden; align-items: flex-start; }
        .acc-name { font-size: 1.0rem; font-weight: 800; color: var(--dc-text-main); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; width: 100%; }
        .acc-price { font-size: 1.15rem; font-weight: 800; color: var(--dc-theme); line-height: 1; margin-top: 2px; }
        .acc-value { font-size: 1.05rem; font-weight: 800; color: #FF9800; line-height: 1; margin-top: 2px; }
        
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

        .lost-overlay { position: absolute; inset: 0; background: rgba(255,255,255,0.4); z-index: 1; pointer-events: none; }
        .lost-stamp-mini { position: absolute; top: 12px; right: 12px; z-index: 2; color: #E53935; border: 2px solid #E53935; border-radius: 6px; padding: 2px 8px; font-size: 0.75rem; font-weight: 900; transform: rotate(-15deg); opacity: 0.85; background: rgba(255,255,255,0.9); box-shadow: 2px 2px 6px rgba(0,0,0,0.1); }

        .badges-container { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; padding-top: 16px; border-top: 1px dashed rgba(128,128,128,0.2); }
        .badge-item { display: flex; align-items: center; gap: 4px; padding: 5px 12px; border-radius: 12px; font-size: 0.75rem; font-weight: 700; background: var(--card-background-color, #ffffff); box-shadow: 0 2px 6px rgba(0,0,0,0.05); border: 1px solid rgba(128,128,128,0.08); }
        .empty-state { text-align: center; color: var(--dc-theme); font-size: 1rem; padding: 20px 0; font-weight: 600; }
        .action-btn { background: var(--dc-theme); color: white; border: none; padding: 4px 10px; border-radius: 6px; cursor: pointer; font-size: 0.75rem; font-weight: bold; }
        .action-btn-outline { background: transparent; color: var(--dc-theme); border: 1px solid var(--dc-theme); padding: 4px 10px; border-radius: 6px; cursor: pointer; font-size: 0.75rem; font-weight: bold; transition: all 0.2s; box-shadow: 0 2px 5px rgba(0,0,0,0.05); }
        .action-btn-outline:hover { background: var(--dc-theme); color: white; }
        .inline-input-wrap { display: none; gap: 4px; align-items: center; }
        .inline-input-wrap input { width: 45px; padding: 2px 4px; border: 1px solid var(--dc-theme); border-radius: 4px; background: transparent; color: var(--dc-text-main); font-size: 0.75rem; text-align: center; outline: none; }
        .payment-panel { margin-top:16px; padding:16px; border:1px solid rgba(128,128,128,.08); border-radius:14px; background:var(--card-background-color,#ffffff); color:var(--dc-text-main); box-shadow:0 4px 12px rgba(0,0,0,.03); }
        [hidden] { display:none !important; }
        .payment-panel label { display:flex; flex-direction:column; gap:8px; margin-bottom:14px; font-size:.75rem; font-weight:600; color:var(--dc-text-sub); }
        .payment-panel input,.payment-panel select { box-sizing:border-box; width:100%; min-height:44px; padding:10px 12px; background:var(--dc-progress-bg); color:var(--dc-text-main); border:1px solid rgba(128,128,128,.08); border-radius:8px; font:inherit; font-size:.85rem; font-weight:500; box-shadow:inset 1px 1px 3px rgba(0,0,0,.02); }
        .payment-panel input::placeholder { color:var(--dc-text-sub); opacity:1; }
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
        #payment-status { font-size:.75rem; color:var(--dc-text-sub); line-height:1.65; margin-top:10px; overflow-wrap:anywhere; }
        #bill-history { margin-top:16px; padding:14px 16px; border:1px solid rgba(128,128,128,.08); border-radius:14px; background:var(--card-background-color,#ffffff); box-shadow:0 4px 12px rgba(0,0,0,.03); color:var(--dc-text-main); font-size:.8rem; }
        #bill-history summary { cursor:pointer; padding:4px 0; font-weight:700; }
        #bill-history[open] summary { margin-bottom:12px; }
        #bill-history p { color:var(--dc-text-sub); font-size:.75rem; line-height:1.65; margin:12px 0; }
        .bill-row { padding:14px 0; border-top:1px dashed rgba(128,128,128,.2); line-height:1.65; overflow-wrap:anywhere; font-weight:600; }
        .bill-row small { display:block; color:var(--dc-text-sub); font-size:.7rem; font-weight:500; margin-top:4px; }
        .bill-row button { margin-top:10px; }
      </style>

      <ha-card id="main-card">
        <div id="category-tag" class="category-tag"></div>
        <div id="wearing-badge" class="wearing-badge" style="display:none;"><ha-icon icon="mdi:sparkles"></ha-icon></div>
        <div id="retire-stamp" class="retire-stamp" style="display:none;"></div>
        
        <div id="content-area">
          <div class="header">
            <button type="button" class="icon-wrapper" id="icon-box" aria-label="管理物品与配件图片" title="管理图片"><ha-icon id="device-icon" icon="mdi:calendar-heart"></ha-icon></button>
            <div class="device-name" id="device-name">...</div>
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
            <label id="payment-description">说明<input name="description" maxlength="200" placeholder="套餐、额度或账单备注"></label>
            <p id="payment-help">此操作只登记已经支付的款项，不会向订阅平台付款。</p>
            <div class="payment-actions"><button type="submit" class="action-btn-outline">确认记账</button><button type="button" id="payment-cancel" class="action-btn-outline">取消</button></div>
          </form>
          <div id="payment-status" role="status" aria-live="polite"></div>
          <details id="bill-history" hidden><summary>账单明细</summary><button type="button" id="bill-export" class="action-btn-outline">导出账单 CSV</button><p>仅导出已记录付款，在本机生成文件，不包含未追踪的历史费用。</p><div id="bill-rows"></div></details>

          <div id="consumables-container"></div>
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
        </div>
        <div id="empty-area" class="empty-state" style="display:none;">配置加载中或未选择设备 ⚙️</div>
      </ha-card>
    `;
    this.content = shadow;

    const shadowRoot = this.content;
    shadowRoot.getElementById("icon-box").addEventListener("click", event => this._openImages(event.currentTarget));
    shadowRoot.getElementById("btn-renew-service").addEventListener("click", () => {
      this._openPayment("renewal");
    });
    shadowRoot.getElementById("btn-record-service-charge").addEventListener("click", () => {
      this._openPayment("extra_quota");
    });
    shadowRoot.getElementById("bill-export").addEventListener("click", () => this._exportBills());
    shadowRoot.getElementById("bill-rows").addEventListener("click", (event) => {
      const button = event.target.closest?.("button[data-bill-id]");
      if (!button || this._busy) return;
      this._openPayment("refund");
      shadowRoot.getElementById("payment-form").elements.bill_id.value = button.dataset.billId;
    });
    const form = shadowRoot.getElementById("payment-form");
    form.elements.charge_type.addEventListener("change", () => {
      // Switching between refund and corrected total changes amount semantics.
      form.elements.cost.value = "";
      this._paymentTypeChanged();
    });
    form.elements.bill_id.addEventListener("change", () => this._prefillBillCorrection());
    form.elements.months.addEventListener("change", () => {
      if (form.elements.charge_type.value === "renewal") form.elements.cost.value = (dcNumber(this._lastAttrs?.plan_monthly_price) * Number(form.elements.months.value)).toFixed(2);
    });
    shadowRoot.getElementById("payment-cancel").addEventListener("click", () => { if (!this._busy) form.hidden = true; });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (this._busy || !form.reportValidity()) return;
      const type = form.elements.charge_type.value;
      const payload = { cost: Number(form.elements.cost.value), ...dcPaymentDate(type, form.elements.paid_at.value) };
      const adjustment = ["refund", "correction"].includes(type);
      const action = adjustment ? "adjust_service_bill" : type === "renewal" ? "renew_service" : "record_service_charge";
      if (type === "renewal") payload.months = Number(form.elements.months.value);
      else if (adjustment) {
        payload.operation = type;
        payload.bill_id = form.elements.bill_id.value;
        payload.description = form.elements.description.value.trim();
      }
      else {
        payload.charge_type = type;
        payload.description = form.elements.description.value.trim();
        if (type === "upgrade" && form.elements.new_monthly_price.value.trim()) payload.new_monthly_price = Number(form.elements.new_monthly_price.value);
      }
      const signature = JSON.stringify({ action, payload });
      if (signature !== this._paymentSignature) {
        this._paymentSignature = signature;
        this._paymentRequest = globalThis.crypto?.randomUUID?.() || `payment-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      }
      payload.request_id = this._paymentRequest;
      if (await this._callAction(action, payload)) { form.hidden = true; this._paymentSignature = null; }
    });
    const perkForm = shadowRoot.getElementById("perk-form");
    perkForm.elements.follow_main.addEventListener("change", () => this._perkModeChanged());
    shadowRoot.getElementById("perk-cancel").addEventListener("click", () => { if (!this._busy) perkForm.hidden = true; });
    perkForm.addEventListener("submit", (event) => this._submitPerk(event));
  }

  _openPerk(perkId) {
    if (this._busy) return;
    const perk = (this._lastAttrs?.accessories_list || []).find((item) => item.id === perkId);
    if (!perk || !dcPerkCanRenew(perk, this._lastAttrs || {})) return;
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

  _openPayment(type) {
    if (this._busy) return;
    const form = this.content.getElementById("payment-form");
    form.reset();
    this.content.getElementById("perk-form").hidden = true;
    form.elements.bill_id.innerHTML = dcBills(this._lastAttrs || {}).filter((bill) => !bill.adjustment && bill.id).map((bill) => `<option value="${dcEscape(bill.id)}">${dcEscape(bill.paid_at || "日期缺失")} · ${dcEscape(dcBillLabels[bill.type] || "付款")} · ￥${dcNumber(bill.amount).toFixed(2)} · ${dcEscape(bill.id)}</option>`).join("");
    form.elements.charge_type.value = type;
    form.elements.cost.value = type === "renewal" ? dcNumber(this._lastAttrs?.renewal_price).toFixed(2) : "";
    form.elements.months.value = this._lastAttrs?.renewal_months || 1;
    form.elements.paid_at.value = this._lastAttrs?.today || new Date().toLocaleDateString("en-CA");
    form.elements.paid_at.max = form.elements.paid_at.value;
    form.elements.paid_at.min = this._lastAttrs?.purchase_date || "";
    form.hidden = false;
    this._paymentTypeChanged();
    this.content.getElementById("payment-status").textContent = "";
    form.elements.cost.focus();
  }

  _exportBills() {
    if (this._busy || !this._lastAttrs || !dcBills(this._lastAttrs).length) return;
    const blob = new Blob([dcBillCsv(this._lastAttrs, this.config.entity)], { type: "text/csv;charset=utf-8" });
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
    const correction = form.elements.charge_type.value === "correction";
    const adjustment = ["refund", "correction"].includes(form.elements.charge_type.value);
    this.content.getElementById("payment-bill").hidden = !adjustment;
    form.elements.bill_id.disabled = !adjustment;
    form.elements.bill_id.required = adjustment;
    form.elements.description.required = adjustment;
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
    if (correction) this._prefillBillCorrection();
  }

  _prefillBillCorrection() {
    const form = this.content.getElementById("payment-form");
    if (form.elements.charge_type.value !== "correction") return;
    const attrs = this._lastAttrs || {};
    const bill = dcBills(attrs).find((item) => !item.adjustment && item.id === form.elements.bill_id.value);
    if (!bill) return;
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
      replace_consumable: "replace_consumable",
      set_lifecycle: "set_lifecycle",
    };
    const service = services[action];
    if (!service || !this.config?.entity || this._busy) return false;
    this._busy = true;
    const isPerk = action === "renew_service_perk";
    const status = this.content.getElementById(isPerk ? "perk-status" : "payment-status");
    status.textContent = "正在保存…";
    this.content.querySelectorAll("button").forEach((button) => { button.disabled = true; });
    try {
      await this._hass.callService("device_companion", service, {
      entity_id: this.config.entity,
      ...data,
      });
      status.textContent = isPerk ? "权益已更新，未新增付款。" : "已保存。账单将在实体更新后显示。";
      return true;
    } catch (error) {
      console.error("HomeAsset Companion service call failed", error);
      status.textContent = `保存未确认：${error?.message || "请检查连接后重试"}。原表单已保留，${isPerk ? "可重试，不会新增付款" : "重试同一笔不会重复记账"}。`;
      return false;
    } finally {
      this._busy = false;
      this.content.querySelectorAll("button").forEach((button) => { button.disabled = false; });
      this.content.getElementById("bill-export").disabled = !dcBills(this._lastAttrs || {}).length;
    }
  }

  updateData() {
    const shadow = this.content;
    const entityId = this.config?.entity;
    const stateObj = entityId ? this._hass.states[entityId] : undefined;
    if (!stateObj) {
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
    shadow.getElementById("bill-history").hidden = !isService;
    shadow.getElementById("bill-export").disabled = this._busy || !dcBills(attrs).length;
    if (isService) {
      const labels = dcBillLabels;
      const bills = dcBills(attrs);
      shadow.getElementById("bill-rows").innerHTML = `<p>到期提醒：${attrs.expiry_reminders ? "已开启（7 天、3 天、当天）" : "未开启，可在集成设置中开启"}</p>` + (bills.length ? bills.map((bill) => `<div class="bill-row">${dcEscape(bill.paid_at || "日期未记录")} · ${dcEscape(labels[bill.type] || "付款")} · ￥${dcNumber(bill.amount).toFixed(2)}${bill.coverage ? `<small>覆盖 ${dcEscape(bill.period_start)} 至 ${dcEscape(bill.period_end)} · ${dcNumber(bill.months_covered)} 个月</small>` : ""}${dcBillNote(bill) ? `<small>${dcEscape(dcBillNote(bill))}</small>` : ""}${bill.adjustment ? `<small>关联原账单：${dcEscape(bill.bill_id)}</small>` : bill.id ? `<button type="button" class="action-btn-outline" data-bill-id="${dcEscape(bill.id)}" ${this._busy ? "disabled" : ""}>退款 / 更正</button>` : ""}</div>`).join("") : "<p>尚无付款明细。旧记录的累计投入保留，不会自动补造历史账单。</p>");
    }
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
    const themeColor = themeColors[attrs.category] || "#C4A484";
    mainCard.style.setProperty("--dc-theme", themeColor);
    const hex = themeColor.replace("#", "");
    const r = parseInt(hex.slice(0, 2), 16);
    const g = parseInt(hex.slice(2, 4), 16);
    const b = parseInt(hex.slice(4, 6), 16);
    mainCard.style.setProperty("--dc-theme-rgb", `${r}, ${g}, ${b}`);

    shadow.getElementById("category-tag").textContent = attrs.category || "陪伴";
    shadow.getElementById("device-name").textContent = this.config.name || attrs.friendly_name || "设备";
    shadow.getElementById("days-value").textContent = state;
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

    const endTag = shadow.getElementById("end-tag");
    if (isService && attrs.expiration_date) {
      endTag.style.display = "inline-flex";
      shadow.getElementById("end-date-val").textContent = attrs.expiration_date;
    } else {
      endTag.style.display = "none";
    }

    const iconBox = shadow.getElementById("icon-box");
    const imageUrl = dcImageThumbnail(dcSafeImageUrl(this.config.image || attrs.entity_picture || ""));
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
      if (image.src !== new URL(imageUrl, window.location.origin).href) image.src = imageUrl;
      image.style.display = "block";
      fallbackIcon.style.display = "none";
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
      const historicalDaily = dcNumber(attrs.historical_daily_cost ?? attrs.daily_cost);
      const historicalMonthly = dcNumber(attrs.historical_monthly_cost, historicalDaily * 30.4375);
      const currentMonthly = dcNumber(attrs.current_monthly_cost);
      const mainNet = dcNumber(attrs.main_net_investment ?? attrs.net_price ?? attrs.total_price);
      const totalCons = dcNumber(attrs.total_consumable_cost);
      const totalAcc = dcNumber(attrs.total_accessory_net);
      const accessories = attrs.accessories_list || [];
      const hasAccessories = accessories.length > 0;
      const hasConsumables = totalCons > 0;

      const gridItems = [
        `<div class="stat-item"><span class="stat-label">历史日均成本</span><span class="stat-value">￥${historicalDaily.toFixed(2)}</span></div>`,
        `<div class="stat-item"><span class="stat-label">${isService ? "服务累计净投入" : "主体净投入"}</span><span class="stat-value">￥${mainNet.toFixed(2)}</span></div>`,
      ];
      if (isService) {
        gridItems.push(
          `<div class="stat-item"><span class="stat-label">套餐月费（参考）</span><span class="stat-value">￥${dcNumber(attrs.plan_monthly_price).toFixed(2)}</span></div>`,
          `<div class="stat-item"><span class="stat-label">本期基础（${Math.max(1, dcNumber(attrs.service_period_months, 1))}个月）</span><span class="stat-value">￥${dcNumber(attrs.current_period_cost).toFixed(2)}</span></div>`,
          `<div class="stat-item"><span class="stat-label">本期追加</span><span class="stat-value" style="color:var(--dc-theme)">￥${dcNumber(attrs.current_period_extra_cost).toFixed(2)}</span></div>`,
          `<div class="stat-item"><span class="stat-label">本期合计</span><span class="stat-value" style="color:var(--dc-theme)">￥${dcNumber(attrs.current_period_total_cost).toFixed(2)}</span></div>`,
        );
      }
      if (hasAccessories && !isService) {
        gridItems.push(`<div class="stat-item"><span class="stat-label">主体与配件净投入</span><span class="stat-value" style="color:var(--dc-theme)">￥${(mainNet + totalAcc).toFixed(2)}</span></div>`);
      }
      if (hasConsumables) {
        gridItems.push(`<div class="stat-item"><span class="stat-label">历史耗材投入</span><span class="stat-value" style="color:var(--dc-theme)">￥${totalCons.toFixed(2)}</span></div>`);
      }
      const finGrid = shadow.getElementById("financial-grid");
      finGrid.style.gridTemplateColumns = gridItems.length > 2 ? "repeat(2, 1fr)" : `repeat(${gridItems.length}, 1fr)`;
      finGrid.innerHTML = gridItems.join("");

      const breakdown = shadow.getElementById("cost-breakdown");
      const breakdownItems = [
        `<div class="cost-tag">历史月均 <span class="hl">￥${historicalMonthly.toFixed(2)}</span></div>`,
        `<div class="cost-tag">当前月度运行 <span class="hl">￥${currentMonthly.toFixed(2)}</span></div>`,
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
        breakdownItems.unshift(`<div class="saved-value-tag"><ha-icon icon="mdi:gift-open" style="--mdc-icon-size:14px;color:white;"></ha-icon>附加权益价值 ￥${dcNumber(attrs.total_saved_value).toFixed(2)}</div>`);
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
      if (expiration === "永久") {
        header.textContent = "永久有效";
        remain.textContent = "∞";
        fill.style.width = "100%";
        fill.style.backgroundColor = "#4CAF50";
        renew.style.display = "none";
      } else if (expiration) {
        header.textContent = `订阅至 ${expiration}`;
        remain.textContent = attrs.status === "expired" ? "已到期" : `剩 ${dcNumber(attrs.service_remain_days)} 天`;
        const percent = Math.max(0, Math.min(100, dcNumber(attrs.service_percent)));
        const days = dcNumber(attrs.service_remain_days);
        fill.style.width = `${percent}%`;
        fill.style.backgroundColor = attrs.status === "expired" || days <= 15 ? "#E53935" : days <= 60 ? "#FF9800" : days <= 180 ? "#FFC107" : "#4CAF50";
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
    const consumables = (attrs.consumables_list || []).filter((item) => item.show_on_card !== false);
    const consumableFingerprint = JSON.stringify({ consumables, isTerminal });
    if (this._lastConsFingerprint !== consumableFingerprint) {
      this._lastConsFingerprint = consumableFingerprint;
      consumablesContainer.innerHTML = "";
      consumables.forEach((cons) => {
        const section = document.createElement("div");
        section.className = "progress-section";
        const percent = Number.isFinite(Number(cons.percent)) ? Math.max(0, Math.min(100, Number(cons.percent))) : null;
        const image = dcImageThumbnail(dcSafeImageUrl(cons.image || ""));
        const iconHtml = image
          ? `<div class="consumable-icon-box"><img src="${dcEscape(image)}"/><ha-icon icon="mdi:filter-outline" style="display:none;"></ha-icon></div>`
          : `<div class="consumable-icon-box"><ha-icon icon="mdi:filter-outline"></ha-icon></div>`;
        const remainText = cons.tracking_available === false ? "实体不可用" : (cons.is_smart ? `${percent ?? "-"}%` : `剩 ${dcEscape(cons.remain || "-")}`);
        const dailyText = `预计 ￥${dcNumber(cons.current_daily_cost ?? cons.daily_cost).toFixed(2)}/天`;
        const barColor = percent === null ? "#9E9E9E" : percent <= 25 ? "#E53935" : percent <= 50 ? "#FFC107" : "#8BC34A";
        const buttonHtml = isTerminal ? "" : `<button class="action-btn-outline" id="btn-show-rep-${dcEscape(cons.id)}">确认换新</button><div class="inline-input-wrap" id="wrap-rep-${dcEscape(cons.id)}"><input type="number" id="inp-rep-${dcEscape(cons.id)}" value="${dcNumber(cons.price).toFixed(2)}" step="0.01" min="0"><button class="action-btn" id="btn-cfm-${dcEscape(cons.id)}">✓</button></div>`;
        section.innerHTML = `<div class="progress-header"><span style="display:flex;align-items:center;gap:8px;">${iconHtml}<span>${dcEscape(cons.name || "耗材")}</span></span><span style="display:flex;gap:8px;align-items:center;"><span>${remainText} <span style="opacity:.6;font-weight:normal;">${dailyText}</span></span>${buttonHtml}</span></div><div class="progress-bar-bg"><div class="progress-bar-fill" style="width:${percent ?? 0}%;background-color:${barColor}!important;"></div></div>`;
        consumablesContainer.appendChild(section);
        const imageElement = section.querySelector(".consumable-icon-box img");
        if (imageElement) imageElement.addEventListener("error", () => {
          imageElement.style.display = "none";
          imageElement.nextElementSibling.style.display = "block";
        });
        if (!isTerminal) {
          const showButton = section.querySelector(`#btn-show-rep-${CSS.escape(cons.id)}`);
          const confirmButton = section.querySelector(`#btn-cfm-${CSS.escape(cons.id)}`);
          showButton?.addEventListener("click", () => {
            showButton.style.display = "none";
            section.querySelector(`#wrap-rep-${CSS.escape(cons.id)}`).style.display = "flex";
          });
          confirmButton?.addEventListener("click", () => {
            const cost = dcNumber(section.querySelector(`#inp-rep-${CSS.escape(cons.id)}`).value);
            this._callAction("replace_consumable", { cons_id: cons.id, cost });
          });
        }
      });
    }

    const accessoriesContainer = shadow.getElementById("accessories-container");
    const accessories = (attrs.accessories_list || []).filter((item) => item.show_on_card !== false);
    const accessoryFingerprint = JSON.stringify({ accessories, kind, isTerminal });
    if (this._lastAccFingerprint !== accessoryFingerprint) {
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
          ? `<img class="acc-actual-img" src="${dcEscape(image)}"><ha-icon class="acc-fallback-icon" icon="${defaultIcon}" style="display:none;"></ha-icon>`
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
    description: "v1.4.1b2：赠送权益随主服务续订，支持单独同步与独立期限。"
  });
}
