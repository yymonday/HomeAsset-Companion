/** HomeAsset Companion: independent glance card, with the original detail card. */
import "./device-companion-card.js?v=1.5.4";
import { dcShowImage, dcImageThumbnail, dcImageEditorSection } from "./device-companion-images.js";

const dcCompactEscape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const dcCompactNumber = (value) => value == null || String(value).trim() === "" || typeof value === "boolean" || !["number", "string"].includes(typeof value) || !Number.isFinite(Number(value)) ? null : Number(value);
const dcCompactMoney = (value) => dcCompactNumber(value) === null ? "—" : `￥${Number(value).toLocaleString("zh-CN", {minimumFractionDigits:2, maximumFractionDigits:2})}`;
const dcCompactImage = (value) => /^(?:https?:\/\/|\/api\/device_companion\/image\/|\/local\/)/i.test(String(value || "")) ? encodeURI(String(value)) : "";
const dcCompactIcon = (value, fallback) => /^mdi:[a-z0-9-]+$/i.test(String(value || "")) ? value : fallback;
const dcCompactModalLocks = new Set();
let dcCompactScrollRestore = [];

function dcCompactView(state, config = {}) {
  const attrs = state?.attributes || {};
  const valid = !!state && (attrs.integration_domain === "device_companion" || (attrs.category && attrs.daily_base !== undefined));
  const unavailable = !valid || ["unknown", "unavailable"].includes(String(state.state));
  const kind = attrs.kind || (attrs.is_event ? "event" : attrs.category === "虚拟服务" ? "service" : attrs.category === "纪念珍藏" ? "memorial" : "asset");
  const themes = {"数码产品":"#4A90E2","生活家电":"#D35400","交通出行":"#50E3C2","虚拟服务":"#9013FE","纪念珍藏":"#E91E63","纪念事件":"#E91E63"};
  const icons = {asset:"mdi:devices", service:"mdi:calendar-check", memorial:"mdi:ring", event:"mdi:heart-outline"};
  const days = unavailable ? null : dcCompactNumber(state.state);
  const left = unavailable ? null : dcCompactNumber(attrs.service_remain_days);
  const stopped = attrs.is_terminal === true || ["archived","sold","scrapped","lost","gifted","canceled","expired"].includes(attrs.status);
  const records = (value) => Array.isArray(value) ? value.filter((item) => item && typeof item === "object" && !Array.isArray(item) && item.show_on_card !== false) : [];
  const consumables = records(attrs.consumables_list);
  const accessories = records(attrs.accessories_list);
  const due = consumables.filter(item => {
    if (item.tracking_available === false) return false;
    if (item.low_reminder) return ["low","empty"].includes(item.low_reminder.status);
    return item.replacement_due === true || (dcCompactNumber(item.percent) !== null && Number(item.percent) <= 10);
  });
  const waiting = consumables.filter(item => item.low_reminder?.status === "waiting");
  const unavailableConsumables = consumables.filter((item) => item.tracking_available === false);
  let first = {label: "陪伴时长", value: days === null ? "—" : `${Math.max(0, days)} 天`};
  let second = {label: "历史日均", value: unavailable ? "—" : dcCompactMoney("historical_daily_cost" in attrs ? attrs.historical_daily_cost : attrs.daily_cost)};
  let note = [accessories.length ? `${accessories.length} 项${kind === "service" ? "权益" : "配件"}` : "", consumables.length ? `${consumables.length} 项耗材` : ""].filter(Boolean).join(" · ") || "查看完整详情";
  let warning = false;
  if (kind === "service") {
    const dueToday = attrs.service_phase === "due_today" || (!attrs.service_phase && left === 0 && !!attrs.expiration_date);
    let validity = left === null ? (attrs.expiration_date ? "待核对" : "未设到期日") : `${Math.max(0, left)} 天`;
    if (stopped) validity = attrs.status_label || "已停止";
    else if (attrs.expiration_date === "永久" || attrs.service_phase === "permanent") validity = "永久有效";
    else if (dueToday) validity = "今日到期";
    first = {label: "剩余有效期", value: validity};
    second = {label: "本期合计", value: unavailable ? "—" : dcCompactMoney("current_period_total_cost" in attrs ? attrs.current_period_total_cost : attrs.current_period_cost)};
    note = validity === "永久有效" ? "未设到期限制" : attrs.expiration_date ? `到期 ${attrs.expiration_date}` : "到期日未设置";
    warning = !stopped && (attrs.service_phase ? ["expiring","due_today"].includes(attrs.service_phase) : left !== null && left <= 7);
  } else if (kind === "event") {
    first.label = "已走过";
    second = {label: "纪念日期", value: attrs.purchase_date || "—"};
    note = attrs.anniversary_name || "查看纪念详情";
  } else if (kind === "memorial") {
    first.label = "相伴时长";
    second = {label: "净投入", value: unavailable ? "—" : dcCompactMoney(attrs.net_investment)};
  }
  if (!stopped && attrs.status !== "idle") {
    const lines = [];
    if (due.length) lines.push(`${due.length} 项耗材待更换`);
    if (unavailableConsumables.length) {
      lines.push(unavailableConsumables.some(item => item.low_reminder)
        ? `${unavailableConsumables.length} 项耗材暂无读数` : `${unavailableConsumables.length} 项耗材实体不可用`);
    }
    if (waiting.length) lines.push(`${waiting.length} 项已换新待同步`);
    if (lines.length) {
      note = lines.join(" · ");
      warning = Boolean(due.length || unavailableConsumables.length);
    }
  }
  if (unavailable) {
    first.value = second.value = "—";
    note = valid ? "实体暂不可用，详情中可查看已有记录" : config.entity ? "未找到陪伴主传感器，请检查配置" : "请选择陪伴主传感器";
    warning = false;
  }
  const name = config.name || attrs.friendly_name || "HomeAsset Companion";
  return {valid, unavailable, kind, name, first, second, note, warning,
    status: unavailable ? "不可用" : attrs.status_label || (stopped ? "已停止" : kind === "service" ? "服务中" : "正常"),
    theme: Object.hasOwn(themes,attrs.category) ? themes[attrs.category] : "#C4A484",
    image: dcImageThumbnail(dcCompactImage(config.image || attrs.device_image || attrs.entity_picture)),
    icon: dcCompactIcon(config.icon, icons[kind] || icons.asset)};
}

class DeviceCompanionDetailDialog extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode:"open"});
    this.shadowRoot.innerHTML = `<style>
      :host { color:var(--primary-text-color,#4A4A4A); }
      dialog { box-sizing:border-box; width:min(580px,calc(100vw - 32px)); max-height:calc(100dvh - 32px); margin:auto; padding:0; border:0; border-radius:24px; background:var(--card-background-color,#FCFBF9); color:inherit; box-shadow:8px 12px 32px rgba(0,0,0,.18); overflow:auto; overscroll-behavior:contain; }
      dialog::backdrop { background:rgba(0,0,0,.4); touch-action:none; }
      header { position:sticky; top:0; z-index:10; display:flex; align-items:center; gap:12px; padding:12px 16px; background:var(--card-background-color,#FCFBF9); }
      h2 { flex:1; min-width:0; margin:0; font:600 16px/1.4 var(--ha-font-family,Arial,sans-serif); overflow-wrap:anywhere; }
      button { width:44px; height:44px; display:grid; place-items:center; padding:0; border:0; border-radius:12px; background:var(--secondary-background-color,#EAE6DF); color:inherit; cursor:pointer; }
      button:focus-visible { outline:2px solid var(--primary-color,#9013FE); outline-offset:2px; }
      #body { padding:0 12px 12px; } #message { margin:0; padding:0 16px; font-size:14px; line-height:1.6; }
      @media(max-width:480px) { dialog { width:calc(100vw - 16px); max-height:calc(100dvh - 16px); border-radius:20px; } #body { padding-inline:8px; } }
    </style><dialog aria-labelledby="heading"><header><h2 id="heading">完整详情</h2><button type="button" aria-label="关闭详情"><ha-icon icon="mdi:close"></ha-icon></button></header><p id="message" role="status" aria-live="polite"></p><div id="body"></div></dialog>`;
    this._dialog = this.shadowRoot.querySelector("dialog");
    this.shadowRoot.querySelector("button").addEventListener("click", () => this.close());
    this._dialog.addEventListener("cancel", (event) => { event.preventDefault(); this.close(); });
    this._dialog.addEventListener("click", (event) => {
      const box = this._dialog.getBoundingClientRect();
      if (event.target === this._dialog && (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)) this.close();
    });
    this._dialog.addEventListener("close", () => this._finishClose());
  }

  show(owner, card, name, returnFocus) {
    this.returnFocus = returnFocus;
    this.owner = owner;
    this.card = card;
    this.setTitle(name);
    this.shadowRoot.getElementById("body").replaceChildren(card);
    this.shadowRoot.getElementById("message").textContent = "";
    this.syncTheme(owner);
    if (!this.isConnected) document.body.appendChild(this);
    this._dialog.showModal();
    if (!dcCompactModalLocks.size) {
      dcCompactScrollRestore = [document.documentElement, document.body].map((element) => ({element, value:element.style.getPropertyValue("overflow"), priority:element.style.getPropertyPriority("overflow")}));
      dcCompactScrollRestore.forEach(({element}) => element.style.setProperty("overflow", "hidden"));
    }
    dcCompactModalLocks.add(this);
    this.shadowRoot.querySelector("button").focus();
  }

  setTitle(name) {
    const heading = this.shadowRoot.getElementById("heading");
    if (heading.textContent !== name) heading.textContent = name;
  }

  syncTheme(owner) {
    const computed = getComputedStyle(owner);
    for (const name of ["--primary-color","--primary-text-color","--secondary-text-color","--card-background-color","--secondary-background-color","--error-color","--ha-font-family"]) {
      const value = computed.getPropertyValue(name);
      if (value) this.style.setProperty(name, value); else this.style.removeProperty(name);
    }
    this.style.colorScheme = computed.colorScheme;
  }

  disconnectedCallback() { if (!this._finished) this.close(true); }

  close(force = false) {
    if ((this.card?._busy || this.card?._imageDialog?.isConnected) && !force) {
      this.shadowRoot.getElementById("message").textContent = "正在保存，请稍候再关闭。";
      return;
    }
    this._dialog.close();
    this._finishClose();
  }

  _finishClose() {
    if (this._finished) return;
    this._finished = true;
    const owner = this.owner;
    if (owner) owner._dialog = null;
    dcCompactModalLocks.delete(this);
    if (!dcCompactModalLocks.size) {
      dcCompactScrollRestore.forEach(({element, value, priority}) => value ? element.style.setProperty("overflow", value, priority) : element.style.removeProperty("overflow"));
      dcCompactScrollRestore = [];
    }
    this.remove();
    if (owner?.isConnected) (this.returnFocus?.() || owner.shadowRoot?.querySelector("button"))?.focus({preventScroll:true});
  }
}

class DeviceCompanionCompactCard extends HTMLElement {
  static getStubConfig() { return {entity:""}; }
  static async getConfigElement() { return document.createElement("device-companion-compact-editor"); }
  setConfig(config) {
    if (config.entity && (typeof config.entity !== "string" || !/^sensor\.[a-z0-9_]+$/.test(config.entity))) throw new Error("请选择陪伴主传感器");
    if (this.config?.entity !== config.entity) { this._dialog?.close(true); this._detailCard = null; }
    this.config = {...config};
    this._render();
  }
  set hass(value) {
    this._hass = value;
    if (this._detailCard) this._detailCard.hass = value;
    this._dialog?.syncTheme(this);
    this._render();
  }
  disconnectedCallback() { this._dialog?.close(true); }
  getCardSize() { return 3; }
  getGridOptions() { return {columns:6, rows:"auto", min_columns:6, min_rows:3}; }

  _render() {
    if (!this.config || !this._hass) return;
    if (!this.shadowRoot) {
      this.attachShadow({mode:"open"});
      this.shadowRoot.innerHTML = `<style>
        :host { display:block; min-width:0; container-type:inline-size; --dc-small-theme:#C4A484; color:var(--primary-text-color,#4A4A4A); font-family:var(--ha-font-family,'Helvetica Neue',Arial,sans-serif); }
        ha-card { display:block; height:100%; box-sizing:border-box; overflow:hidden; border:1px solid rgba(128,128,128,.14); border-radius:20px; background:var(--card-background-color,#FCFBF9); box-shadow:0 3px 12px rgba(0,0,0,.06); }
        button { box-sizing:border-box; display:flex; flex-direction:column; gap:14px; width:100%; min-height:146px; height:100%; padding:16px; border:0; border-radius:inherit; background:none; color:inherit; font:inherit; text-align:start; cursor:pointer; }
        button:focus-visible { outline:2px solid var(--dc-small-theme); outline-offset:-3px; }
        button:disabled { cursor:default; } button:hover:not(:disabled) { background:rgba(128,128,128,.035); }
        .head { display:flex; align-items:center; gap:10px; width:100%; min-width:0; }
        .icon { flex:0 0 38px; width:38px; height:38px; border-radius:12px; background:var(--secondary-background-color,#EAE6DF); background:color-mix(in srgb,var(--dc-small-theme) 10%,var(--card-background-color,#FCFBF9)); color:var(--dc-small-theme); color:color-mix(in srgb,var(--dc-small-theme) 60%,var(--primary-text-color,#333)); display:grid; place-items:center; overflow:hidden; }
        .icon img { width:100%; height:100%; object-fit:cover; } .icon ha-icon { --mdc-icon-size:22px; }
        .name { flex:1; min-width:0; margin:0; font-size:15px; line-height:1.4; font-weight:700; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
        .status { flex-shrink:0; max-width:42%; overflow-wrap:anywhere; font-size:12px; line-height:1.4; color:var(--secondary-text-color,#737373); }
        .metrics { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:8px; width:100%; }
        .metric { min-width:0; display:flex; flex-direction:column; gap:4px; }
        .metric small { color:var(--secondary-text-color,#737373); font-size:12px; line-height:1.4; }
        .metric strong { font-size:17px; font-weight:750; line-height:1.3; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
        .foot { display:flex; gap:8px; width:100%; margin-top:auto; align-items:center; color:var(--secondary-text-color,#737373); font-size:12px; line-height:1.5; }
        .note { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
        .foot.warning .note { white-space:normal; overflow-wrap:anywhere; }
        .foot ha-icon { --mdc-icon-size:16px; color:var(--dc-small-theme); }
        .warning { color:var(--error-color,#b3261e); color:color-mix(in srgb,var(--error-color,#b3261e) 54%,var(--primary-text-color,#383b40)); font-weight:600; } .warning ha-icon { color:inherit; }
        @container(max-width:270px) {
          .metrics { grid-template-columns:minmax(0,1fr); gap:6px; }
          .metric { flex-direction:row; align-items:baseline; justify-content:space-between; flex-wrap:wrap; gap:2px 4px; }
          .metric strong { font-size:16px; text-align:end; margin-inline-start:auto; max-width:100%; }
        }
        @container(max-width:220px) { button { padding:12px; gap:12px; } .head { display:grid; grid-template-columns:30px minmax(0,1fr); gap:0 8px; min-height:38px; } .icon { grid-row:1 / span 2; width:30px; height:30px; } .name { align-self:end; white-space:normal; overflow-wrap:anywhere; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; } .status { grid-column:2; align-self:start; max-width:100%; } }
        @media(prefers-reduced-motion:no-preference) { button { transition:background-color .15s ease; } }
      </style><ha-card><button type="button" aria-haspopup="dialog"><span class="head"><span class="icon"></span><span class="name"></span><span class="status"></span></span><span class="metrics"></span><span class="foot"><span class="note"></span><ha-icon icon="mdi:chevron-right"></ha-icon></span></button></ha-card>`;
      this.shadowRoot.querySelector("button").addEventListener("click", () => this._openDetails());
    }
    const view = dcCompactView(this._hass.states?.[this.config.entity], this.config);
    const fingerprint = JSON.stringify(view);
    const sessionChanged = this._photoConnection !== this._hass.connection ||
      this._photoUser !== this._hass.user?.id;
    if (fingerprint === this._fingerprint && !sessionChanged) return;
    this._photoConnection = this._hass.connection;
    this._photoUser = this._hass.user?.id;
    this._fingerprint = fingerprint;
    this.style.setProperty("--dc-small-theme", view.theme);
    const root = this.shadowRoot;
    const button = root.querySelector("button");
    button.disabled = !view.valid;
    button.setAttribute("aria-label", `${view.name}，${view.status}，${view.first.label} ${view.first.value}，${view.second.label} ${view.second.value}，${view.note}${view.valid ? "，查看完整详情" : ""}`);
    root.querySelector(".name").textContent = view.name;
    root.querySelector(".name").title = view.name;
    root.querySelector(".status").textContent = view.status;
    const icon = root.querySelector(".icon");
    if (!this._iconNode) {
      this._iconNode = document.createElement("ha-icon");
      icon.appendChild(this._iconNode);
    }
    this._iconNode.setAttribute("icon", view.icon);
    if (sessionChanged || this._photoSource !== view.image) {
      this._photoSource = view.image;
      this._photo?.remove();
      this._photo = null;
      if (view.image) {
        const img = this._photo = document.createElement("img");
        img.alt = "";
        img.addEventListener("error", () => img.remove());
        img.style.position = "absolute"; icon.style.position = "relative";
        icon.appendChild(img);
        dcShowImage(img, view.image, this._hass);
      }
    }
    root.querySelector(".metrics").innerHTML = [view.first,view.second].map((item) => `<span class="metric"><small>${dcCompactEscape(item.label)}</small><strong>${dcCompactEscape(item.value)}</strong></span>`).join("");
    root.querySelector(".note").textContent = view.note;
    root.querySelector(".foot").classList.toggle("warning", view.warning);
    root.querySelector(".foot ha-icon").setAttribute("icon", view.warning ? "mdi:alert-circle-outline" : "mdi:chevron-right");
  }

  _openDetails() {
    if (this._dialog || !dcCompactView(this._hass?.states?.[this.config.entity], this.config).valid) return;
    if (!this._detailCard) this._detailCard = document.createElement("device-companion-card");
    this._detailCard.setConfig({...this.config, type:"custom:device-companion-card"});
    this._detailCard.hass = this._hass;
    this._dialog = document.createElement("device-companion-detail-dialog");
    this._dialog.show(this, this._detailCard, dcCompactView(this._hass.states[this.config.entity], this.config).name);
  }
}

class DeviceCompanionCompactEditor extends HTMLElement {
  constructor() { super(); this.attachShadow({mode:"open"}); }
  setConfig(config) { this._config = config; this._update(); }
  set hass(hass) { this._hass = hass; this._imageDialog?.syncTheme(); this._update(); }
  disconnectedCallback() { this._imageDialog?.close(true); }
  _update() {
    if (!this._hass || !this._config) return;
    let form = this.shadowRoot.querySelector("ha-form");
    if (!form) {
      form = document.createElement("ha-form");
      form.schema = [{name:"entity",required:true,selector:{entity:{domain:"sensor"}}},{name:"name",selector:{text:{}}},{name:"icon",selector:{icon:{}}}];
      form.computeLabel = (field) => ({entity:"关联陪伴主传感器",name:"覆盖显示名称",icon:"覆盖默认图标"}[field.name] || field.name);
      const changed = config => { this._config = config; this._update(); this.dispatchEvent(new CustomEvent("config-changed",{detail:{config},bubbles:true,composed:true})); };
      form.addEventListener("value-changed", event => changed({...this._config,...event.detail.value,type:"custom:device-companion-compact-card"}));
      this.shadowRoot.appendChild(form);
      this._imageSection = dcImageEditorSection(this,changed); this.shadowRoot.appendChild(this._imageSection);
    }
    form.hass = this._hass; form.data = this._config; this._imageSection.update();
  }
}

if (!customElements.get("device-companion-detail-dialog")) customElements.define("device-companion-detail-dialog", DeviceCompanionDetailDialog);
if (!customElements.get("device-companion-compact-editor")) customElements.define("device-companion-compact-editor", DeviceCompanionCompactEditor);
if (!customElements.get("device-companion-compact-card")) customElements.define("device-companion-compact-card", DeviceCompanionCompactCard);
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "device-companion-compact-card")) window.customCards.push({type:"device-companion-compact-card",name:"HomeAsset Companion 小卡片",preview:true,description:"独立的小卡片，点击弹出完整详情；不改变原详情卡。"});
