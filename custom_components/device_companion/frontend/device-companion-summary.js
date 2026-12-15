/**
 * HomeAsset Companion Summary Card v1.5.1b16
 * Uses explicit net-investment, historical-average, and current-running-cost metrics.
 */

const dcsNumber = (value) => {
  if (!["string", "number"].includes(typeof value) || String(value).trim() === "") return null;
  return Number.isFinite(Number(value)) ? Number(value) : null;
};

const dcsNet = (attrs) => {
  if ("net_investment" in attrs) return dcsNumber(attrs.net_investment);
  // Earlier entity versions only exposed the base, accessory and supply amounts.
  const main = dcsNumber(attrs.net_price ?? attrs.total_price);
  const accessory = dcsNumber(attrs.total_accessory_net ?? 0);
  const supplies = dcsNumber(attrs.total_consumable_cost ?? 0);
  return [main, accessory, supplies].includes(null) ? null : main + accessory + supplies;
};

// Local dashboard only. Notification preferences determine pushes, not visibility.
const dcsTodoGroups = {
  all: ["全部"], service: ["订阅", "mdi:calendar-clock-outline"],
  supply: ["耗材", "mdi:filter-outline"], warranty: ["保修", "mdi:shield-check-outline"],
  reading: ["读数", "mdi:pulse"],
};
const dcsEnded = new Set(["archived","sold","scrapped","lost","gifted","canceled","expired"]);
const dcsStopped = a => a.is_terminal || a.is_retired || dcsEnded.has(a.status) || dcsEnded.has(a.stored_status);

function dcsCalendarDay(day) {
  if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return null;
  const date = new Date(day + "T00:00:00Z");
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0,10) === day
    ? date.getTime() / 86400000 : null;
}

// Only the HA calendar day is meaningful here. Expired subscriptions also report zero days.
function dcsDueDays(today, end, phase, remaining, windowDays) {
  const until = dcsCalendarDay(end);
  if (until === null || (phase && !["due_today","expiring"].includes(phase))) return null;
  const start = dcsCalendarDay(today);
  const days = start === null ? dcsNumber(remaining) : until - start;
  if (!Number.isInteger(days) || days < 0 || days > windowDays) return null;
  if (phase && phase !== (days === 0 ? "due_today" : "expiring")) return null;
  return days;
}

function dcsVisibleChildren(items) {
  if (!Array.isArray(items)) return [];
  // The backend rejects ambiguous targets. Count hidden and retired twins too.
  const counts = new Map();
  for (const item of items) {
    if (typeof item?.id === "string" && item.id.trim()) counts.set(item.id, (counts.get(item.id) || 0) + 1);
  }
  return items.filter(item => counts.get(item?.id) === 1 && item.show_on_card !== false && !dcsStopped(item));
}

function dcsTodoItems(states, detected) {
  const rows = [];
  for (const entity of detected) {
    const {attributes:a, state} = states[entity];
    const kind = a.kind || (a.category === "虚拟服务" ? "service" : a.category === "纪念珍藏" ? "memorial" : "asset");
    if (a.is_event || a.is_active === false || !["service","asset"].includes(kind) || dcsStopped(a)) continue;
    const name = String(a.friendly_name || entity);
    const add = (type, priority, status, item, date = "", days = 0) => {
      const child = item?.id || "";
      const key = JSON.stringify([entity,type,child]);
      rows.push({key, entity, name, type, child, title:String(item?.name || name), status, date, priority, days});
    };
    const idle = a.status === "idle" || a.stored_status === "idle";
    if (["unknown","unavailable"].includes(state)) {
      if (!idle) add("reading", 1, "实体不可用");
      continue;
    }
    if (kind === "service") {
      const days = dcsDueDays(a.today, a.expiration_date, a.service_phase, a.service_remain_days, 7);
      if (!idle && days !== null) add("service", days ? 3 : 0, days ? days + " 天后到期" : "今日到期", null, a.expiration_date, days);
      continue;
    }
    const warranty = (policy, item) => {
      if (!policy) return;
      const days = dcsDueDays(a.today, policy.expires_on, policy.status, policy.days_left, 30);
      if (days !== null) add("warranty", days ? 3 : 0, days ? days + " 天后过保" : "今日保修截止", item, policy.expires_on, days);
    };
    warranty(a.warranty);
    for (const item of dcsVisibleChildren(a.accessories_list)) warranty(item.warranty, item);
    if (idle) continue; // Idle assets still have coverage, but consumption is paused.
    for (const item of dcsVisibleChildren(a.consumables_list)) {
      const level = item.low_reminder?.status;
      const percent = dcsNumber(item.percent);
      const invalid = percent === null || percent < 0 || percent > 100;
      if (item.tracking_available === false || level === "unavailable" || (item.is_smart && invalid)) {
        add("reading", 1, item.is_smart === false ? "核对启用日和周期" : "暂无读数", item);
      } else if (level === "waiting") {
        add("reading", 4, "已换新，等待复位", item);
      } else {
        // Compare legacy percentages only when no decision was supplied. A manual cycle
        // can display 10% after rounding while it is still above the configured threshold.
        const due = level ? ["low","empty"].includes(level) :
          item.replacement_due ?? (!invalid && percent <= 10);
        if (due !== true) continue;
        const empty = level === "empty" || (!level && percent === 0);
        let label = invalid ? "待更换" : "剩余 " + percent + "%";
        if (empty) label = item.is_smart === false ? "更换周期已到" : "已耗尽";
        else if (item.is_smart === false && /^\d+ 天$/.test(item.remain)) label = "剩余 " + item.remain;
        add("supply", empty ? 0 : 2, label, item);
      }
    }
  }
  return rows.sort((a,b) => a.priority - b.priority || a.days - b.days ||
    a.name.localeCompare(b.name, "zh-CN") || a.key.localeCompare(b.key));
}

// The two summary entry points share one modal and a single lazy import in flight.
// A result that disappears while loading may no longer be opened.
class DcsDetailSource {
  constructor(owner) {
    this.owner = owner;
    this.rows = [];
    this.pending = null;
  }

  cancelOpen() {
    if (this.owner._opening === this) this.owner._opening = null;
    this.pending = null;
  }

  resetDetail() {
    this.cancelOpen();
    if (this.owner._dialog?.source === this) this.owner._dialog.close(true);
  }

  syncDetail(hass, detected, enabled) {
    const dialog = this.owner._dialog;
    if (dialog?.source !== this) return;
    const entity = dialog.card.config.entity;
    if (!enabled || !detected.has(entity)) return dialog.close(true);
    dialog.card.hass = hass;
    dialog.syncTheme(this.owner);
    dialog.setTitle?.(hass.states[entity].attributes.friendly_name || entity);
  }

  async loadDetail() {
    if (!customElements.get("device-companion-detail-dialog") || !customElements.get("device-companion-card")) {
      await import("./device-companion-compact-card.js?v=1.5.1b16");
    }
  }

  async open(row) {
    const owner = this.owner;
    if (owner._dialog || owner._opening || !this.rows.some(item => item.key === row.key)) return;
    const request = {key:row.key};
    this.pending = request;
    owner._opening = this;
    try {
      await this.loadDetail();
      if (this.pending !== request || !owner.isConnected) return;
      const current = this.rows.find(item => item.key === row.key);
      if (!current) return;
      const card = document.createElement("device-companion-card");
      card.setConfig({type:"custom:device-companion-card", entity:current.entity});
      card.hass = owner._hass;
      owner._dialog = document.createElement("device-companion-detail-dialog");
      owner._dialog.source = this;
      owner._dialog.show(owner, card, current.name, () => this.focusTarget(row.key));
      if (current.type) card.revealTodo?.(current.type, current.child);
    } catch {
      if (this.pending !== request || !owner.isConnected) return;
      owner._dialog?.close?.(true);
      owner._dialog = null;
      owner.dispatchEvent(new CustomEvent("hass-more-info", {
        detail:{entityId:row.entity}, bubbles:true, composed:true,
      }));
    } finally {
      if (this.pending === request) this.cancelOpen();
    }
  }
}

const dcsCategoryColors = new Map([
  ["数码产品","#4A90E2"], ["生活家电","#D35400"], ["交通出行","#50E3C2"],
  ["虚拟服务","#9013FE"], ["纪念珍藏","#E91E63"], ["纪念事件","#E91E63"],
]);
const dcsColor = category => dcsCategoryColors.get(category) || "#C4A484";
const dcsSearchText = text => text.normalize("NFKC").toLowerCase().trim();
const dcsNameOrder = new Intl.Collator("zh-CN", {numeric:true});
const dcsStatusLabels = new Map([
  ["active","正常使用"],
  ["idle","闲置持有"], ["archived","已封存"], ["sold","二手售出"], ["scrapped","已报废"],
  ["lost","已遗失"], ["gifted","已赠出"], ["canceled","已取消"], ["expired","已到期"],
  ["offline","离线"], ["unknown","状态待核对"],
]);

function dcsAssetOrder(order) {
  const [field, direction] = order.split("-");
  const key = field === "net" ? "cents" : field === "days" ? "days" : null;
  return (a,b) => {
    if (key && a[key] !== b[key]) {
      // Missing amounts and days never masquerade as zero, even in ascending order.
      if (a[key] === null) return 1;
      if (b[key] === null) return -1;
      return direction === "asc" ? a[key] - b[key] : b[key] - a[key];
    }
    return dcsNameOrder.compare(a.name,b.name) || a.entity.localeCompare(b.entity);
  };
}

// One main sensor = one row. Only keep display fields, never bills, notes or child names.
function dcsAssetRow(entity, a, state, category, event, cents) {
  const name = typeof a.friendly_name === "string" && a.friendly_name.trim() ? a.friendly_name : entity;
  const offline = ["unknown","unavailable"].includes(state);
  const stored = a.status || a.stored_status;
  const key = dcsStatusLabels.has(stored) && stored !== "offline" ? stored : "unknown";
  const statusKey = offline ? "offline" : key;
  const status = offline ? (cents === null ? "离线" : "离线 · 保留值")
    : (typeof a.status_label === "string" && a.status_label.trim()) || dcsStatusLabels.get(statusKey);
  const rawDays = typeof state === "string" && /^\d+$/.test(state) ? Number(state) : state;
  const days = Number.isSafeInteger(rawDays) && rawDays >= 0 ? rawDays : null;
  const amount = event ? "不计金额" : cents === null ? "金额待核对" : "￥" + (cents / 100).toFixed(2);
  return {key:entity, entity, name, category, statusKey, status, amount, cents, days, positive:cents > 0};
}

class DcsAssetPanel extends DcsDetailSource {
  constructor(owner, shadow) {
    super(owner);
    this.get = id => shadow.getElementById("asset-" + id);
    this.panel = this.get("panel");
    this.toggle = this.get("toggle");
    this.input = this.get("query");
    this.select = this.get("category");
    this.stateSelect = this.get("state");
    this.sortSelect = this.get("sort");
    this.records = [];
    this.toggle.addEventListener("click", () => this.panel.hidden ? this.show() : this.hide(true));
    this.input.addEventListener("input", () => this.filter());
    this.select.addEventListener("change", () => {
      this.category = this.select.value;
      this.filter();
    });
    this.stateSelect.addEventListener("change", () => {
      this.stateFilter = this.stateSelect.value;
      this.filter();
    });
    this.sortSelect.addEventListener("change", () => this.filter());
    this.get("reset").addEventListener("click", () => this.show());
    this.get("more").addEventListener("click", () => {
      const firstNew = this.limit;
      this.limit += 5;
      this.render();
      this.get("list").children[firstNew]?.focus();
    });
    this.panel.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      if (this.input.value) {
        this.input.value = "";
        this.filter();
        this.input.focus();
      } else this.hide(true);
    });
    this.hide();
  }

  setExpanded(open) {
    this.panel.hidden = !open;
    const label = open ? "收起明细" : "查找资产";
    this.toggle.setAttribute("aria-expanded", String(open));
    this.toggle.setAttribute("aria-label", label);
    this.toggle.title = label;
    this.get("action").textContent = label;
    this.get("icon").setAttribute("icon", open ? "mdi:close" : "mdi:magnify");
  }

  show(category = "") {
    if (this.toggle.hidden) return;
    if (this.panel.hidden || category) this.origin = category;
    this.setExpanded(true);
    this.category = category;
    this.input.value = this.stateFilter = "";
    this.sortSelect.value = "name";
    this.filter();
    // Opening a chart row must not summon the phone keyboard.
    (category ? this.select : this.input).focus({preventScroll:true});
    if (category) this.panel.scrollIntoView?.({block:"start"});
  }

  hide(returnFocus = false) {
    this.cancelOpen();
    this.setExpanded(false);
    this.input.value = this.category = this.stateFilter = "";
    this.sortSelect.value = "name";
    this.rows = [];
    this.optionsKey = this.stateOptionsKey = this.resultsKey = this.dataKey = null;
    this.select.replaceChildren();
    this.stateSelect.replaceChildren();
    this.get("list").replaceChildren();
    this.get("status").textContent = "";
    this.get("more").hidden = true;
    this.get("more").textContent = "";
    if (returnFocus) {
      const chart = this.owner.content.getElementById("category-container");
      const origin = Array.from(chart.children).find(button => button.assetCategory === this.origin);
      (origin || this.toggle).focus();
    }
    this.origin = "";
  }

  reset() {
    this.resetDetail();
    this.records = [];
    this.toggle.hidden = true;
    this.hide();
  }

  sync(hass, detected, records, enabled) {
    this.syncDetail(hass, detected, enabled);
    this.toggle.hidden = !enabled;
    if (!enabled) {
      if (!this.panel.hidden) this.hide();
      this.records = [];
      return;
    }
    this.records = records;
    if (this.panel.hidden) return;
    const dataKey = JSON.stringify(records);
    if (dataKey !== this.dataKey) {
      this.dataKey = dataKey;
      this.render();
    }
  }

  filter() {
    this.limit = 5;
    this.cancelOpen();
    this.render();
  }

  updateChoices(select, cacheKey, options, selected) {
    const key = JSON.stringify(options);
    if (this[cacheKey] !== key) {
      this[cacheKey] = key;
      select.replaceChildren(...options.map(([value, label, count]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label + "（" + count + "）";
        return option;
      }));
    }
    if (select.value !== selected) select.value = selected;
  }

  render() {
    const categories = new Map(), names = new Map();
    for (const {category, name} of this.records) {
      categories.set(category, (categories.get(category) || 0) + 1);
      names.set(name, (names.get(name) || 0) + 1);
    }
    // Retain selected zero-count options when a sensor disappears during reload.
    if (this.category && !categories.has(this.category)) categories.set(this.category, 0);
    const groups = Array.from(categories).sort(([a],[b]) => dcsNameOrder.compare(a,b));
    this.updateChoices(this.select, "optionsKey", [
      ["", "全部分类", this.records.length], ...groups.map(([name,n]) => [name,name,n]),
    ], this.category);
    const words = dcsSearchText(this.input.value).split(/\s+/).filter(Boolean);
    const states = new Map();
    const candidates = this.records.filter(row => {
      if (this.category && row.category !== this.category) return false;
      const text = dcsSearchText(row.name);
      if (!words.every(word => text.includes(word))) return false;
      states.set(row.statusKey, (states.get(row.statusKey) || 0) + 1);
      return true;
    });
    const options = [["", "全部状态", candidates.length]];
    for (const [value,label] of dcsStatusLabels) {
      if (states.has(value) || this.stateFilter === value) options.push([value,label,states.get(value) || 0]);
    }
    this.updateChoices(this.stateSelect, "stateOptionsKey", options, this.stateFilter);
    const matches = candidates.filter(row => !this.stateFilter || row.statusKey === this.stateFilter)
      .sort(dcsAssetOrder(this.sortSelect.value));
    const positive = matches.filter(row => row.positive).length;
    this.get("reset").hidden = !this.category && !this.input.value && !this.stateFilter && this.sortSelect.value === "name";
    const count = matches.length;
    const visible = matches.slice(0, this.limit).map(row => ({...row, duplicate:names.get(row.name) > 1}));
    const resultsKey = JSON.stringify([visible, count, positive, this.records.length]);
    if (resultsKey === this.resultsKey) return;
    this.resultsKey = resultsKey;
    this.rows = visible;
    if (this.pending && !this.rows.some(row => row.key === this.pending.key)) this.cancelOpen();
    const focused = this.owner.shadowRoot?.activeElement?.assetKey;
    this.get("status").textContent = count ? count + " 项记录 · " + positive + " 项计入分类占比"
      : this.records.length ? "没有匹配的资产，请调整关键词或筛选条件" : "当前范围内暂无可查看的记录";
    this.get("list").replaceChildren(...this.rows.map(row => this.button(row)));
    const more = this.get("more");
    more.hidden = count <= this.limit;
    more.textContent = more.hidden ? "" : "查看更多（剩余 " + (count - this.limit) + " 项）";
    if (focused) this.focusTarget(focused).focus({preventScroll:true});
  }

  button(row) {
    const button = document.createElement("button");
    button.type = "button";
    button.assetKey = row.key;
    button.setAttribute("aria-haspopup","dialog");
    const dot = document.createElement("span");
    dot.style.backgroundColor = dcsColor(row.category);
    const info = document.createElement("span");
    const title = document.createElement("strong"), note = document.createElement("small");
    title.textContent = row.name;
    const age = row.days === null ? "天数未知" : "陪伴 " + row.days + " 天";
    note.textContent = [row.category, row.status, age, row.duplicate && row.entity].filter(Boolean).join(" · ");
    info.append(title,note);
    const amount = document.createElement("span");
    amount.textContent = row.amount;
    button.append(dot,info,amount);
    button.addEventListener("click", () => this.open(row));
    return button;
  }

  focusTarget(key) {
    if (this.toggle.hidden) return this.owner.content.getElementById("card-title");
    if (this.panel.hidden) return this.toggle;
    return Array.from(this.get("list").children).find(button => button.assetKey === key) || this.get("status");
  }
}

class DcsTodoPanel extends DcsDetailSource {
  constructor(owner, shadow) {
    super(owner);
    this.get = id => shadow.getElementById("todo-" + id);
    this.group = "all";
    this.limit = 5;
    this.filters = new Map();
    for (const type of Object.keys(dcsTodoGroups)) {
      const button = document.createElement("button");
      button.type = "button";
      button.addEventListener("click", () => {
        if (this.group === type) return;
        this.group = type;
        this.limit = 5;
        this.render();
      });
      this.filters.set(type, button);
      this.get("filters").appendChild(button);
    }
    this.get("more").addEventListener("click", () => {
      const firstNew = this.limit;
      this.limit += 5;
      this.render();
      this.get("list").children[firstNew]?.focus();
    });
  }

  reset() {
    this.resetDetail();
    this.get("panel").open = false;
    this.group = "all";
    this.limit = 5;
    this.fingerprint = null;
  }

  sync(hass, detected, enabled) {
    this.syncDetail(hass, detected, enabled);
    const rows = enabled ? dcsTodoItems(hass.states, detected) : [];
    const fingerprint = JSON.stringify(rows);
    if (this.fingerprint === fingerprint) return;
    this.rows = rows;
    this.fingerprint = fingerprint;
    if (this.pending && !rows.some(row => row.key === this.pending.key)) this.cancelOpen();
    if (this.group !== "all" && !rows.some(row => row.type === this.group)) {
      this.group = "all";
      this.limit = 5;
    }
    const panel = this.get("panel");
    panel.hidden = !rows.length;
    if (!rows.length) {
      panel.open = false;
      this.limit = 5;
    }
    this.get("count").textContent = String(rows.length);
    this.get("preview").textContent = rows.length ? rows[0].title + " · " + rows[0].status : "";
    this.render();
  }

  render() {
    const list = this.get("list");
    const focused = this.owner.shadowRoot?.activeElement?.todoKey;
    for (const [type, button] of this.filters) {
      const n = type === "all" ? this.rows.length : this.rows.filter(row => row.type === type).length;
      button.hidden = n === 0;
      button.textContent = dcsTodoGroups[type][0] + " " + n;
      button.setAttribute("aria-pressed", String(this.group === type));
    }
    this.get("filters").hidden = new Set(this.rows.map(row => row.type)).size <= 1;
    const selected = this.rows.filter(row => this.group === "all" || this.group === row.type);
    list.replaceChildren(...selected.slice(0, this.limit).map(row => {
      const button = document.createElement("button");
      button.type = "button";
      button.todoKey = row.key;
      button.className = "todo-row " + row.type + (row.priority === 0 ? " urgent" : "");
      button.setAttribute("aria-haspopup", "dialog");
      const icon = document.createElement("ha-icon");
      icon.setAttribute("icon", dcsTodoGroups[row.type][1]);
      icon.setAttribute("aria-hidden", "true");
      const info = document.createElement("span");
      const title = document.createElement("strong"), note = document.createElement("small");
      title.textContent = row.title;
      note.textContent = [dcsTodoGroups[row.type][0], row.child && row.name, row.date].filter(Boolean).join(" · ");
      info.append(title, note);
      const status = document.createElement("span");
      status.textContent = row.status;
      button.append(icon, info, status);
      button.addEventListener("click", () => this.open(row));
      return button;
    }));
    const more = this.get("more");
    more.hidden = selected.length <= this.limit;
    more.textContent = more.hidden ? "" : "查看更多（剩余 " + (selected.length - this.limit) + " 项）";
    if (focused) this.focusTarget(focused).focus({preventScroll:true});
  }

  focusTarget(key) {
    if (this.get("panel").hidden) return this.owner.content.getElementById("card-title");
    return Array.from(this.get("list").children).find(button => button.todoKey === key) || this.get("summary");
  }
}

const dcsBackupErrors = {
  admin_required: "仅 HA 管理员可操作。",
  archive_busy: "另一个备份任务正在进行，请稍后重试。",
  archive_too_large: "超过备份容量上限，请检查文件大小和图片数量。",
  invalid_archive: "无法识别这个备份包。请使用本插件导出的原始 ZIP。",
  unsupported_version: "备份或记录版本不兼容，请核对导出时使用的插件版本。",
  checksum_mismatch: "备份的清单、文件或校验值不一致，请找回原始文件。",
  invalid_identity: "记录或实体编号存在重复或归属异常，请先核对原始数据。",
  invalid_selection: "选择的记录无效，请重新预检后再选择。",
  selection_changed: "备份、当前记录或图片已变化，选择已清空。请重新预检。",
  selection_blocked: "所选记录已存在或存在冲突，请重新预检。",
  invalid_journal: "图片暂存清单有异常，请检查暂存记录。",
  unsafe_image: "托管目录存在不支持的链接或文件，请检查图片目录。",
  invalid_image: "托管图片格式异常，请检查原图和缩略图。",
  image_changed: "图片在读取期间发生变化，请重试。",
  snapshot_failed: "无法读取完整记录或图片，请检查配置和目录权限。",
};

// One read-only view for both summary card sizes. Nothing here submits a restore.
const dcsTaskStates = {
  verified:"已核对", created:"已保存待核对", writing:"写入中", waiting:"未执行",
  released:"已撤回", absent:"未找到", protected:"保留待查",
};
const dcsTaskReasons = {
  unconfirmed:"未保存创建回执，无法确认归属。",
  reappeared:"同一编号或文件名再次出现，可能属于新任务。",
  record_changed:"记录或实体登记已有变化，请核对后续编辑。",
  record_busy:"条目正在加载，稍后再核对。",
  image_changed:"文件内容或身份已变化。",
  unsafe_image:"文件类型或链接需要核对。",
  shared_image:"展示图或缩略图仍被引用，已保留整组。",
  references_unclear:"图片引用尚未核对完整。",
  manual:"未能确认可以安全撤回。",
};
const dcsTaskTitles = {
  applying:"正在补回", applied:"补回已核对", reverting:"正在撤回", reverted:"撤回已完成",
  review:"需要人工核对",
};

function dcsTaskView(report, requested) {
  const invalid = () => { throw new Error("invalid_task_report"); };
  if (report?.read_only !== true || !Number.isSafeInteger(report.jobs) || report.jobs < 0) invalid();
  if (!report.jobs && report.task === null && requested == null) return null;
  const task = report.task;
  if (!task || !Number.isSafeInteger(task.number) || task.number < 1 || task.number > report.jobs ||
      (requested != null && task.number !== requested) || !["apply","rollback"].includes(task.direction) ||
      typeof task.phase !== "string" || !(task.phase === "interrupted" || Object.hasOwn(dcsTaskTitles,task.phase)) ||
      !Array.isArray(task.steps) || !task.steps.length || task.steps.length !== task.total) invalid();
  const {phase, direction} = task;
  const undo = direction === "rollback";
  const active = phase === "applying" || phase === "reverting";
  if ((undo && ["applying","applied"].includes(phase)) || (!undo && ["reverting","reverted"].includes(phase))) invalid();
  const counts = new Map(), ordinals = {image:0, record:0};
  const steps = task.steps.map(row => {
    if (!row || !["image","record"].includes(row.kind) || typeof row.state !== "string" || !Object.hasOwn(dcsTaskStates,row.state) ||
        (row.state === "protected" ? typeof row.reason !== "string" || !Object.hasOwn(dcsTaskReasons,row.reason) : row.reason !== null) ||
        (!active && ["created","writing"].includes(row.state)) ||
        (active && row.state === "verified") || (phase === "applied" && row.state !== "verified") ||
        (phase === "reverted" && !["waiting","absent","released"].includes(row.state)) ||
        (!undo && row.state === "released") ||
        (phase === "applying" && !["created","writing","waiting"].includes(row.state))) invalid();
    counts.set(row.state,(counts.get(row.state) || 0) + 1);
    const name = (row.kind === "record" ? "记录 " : "图片 ") + (++ordinals[row.kind]);
    return {name,state:row.state,reason:row.reason};
  });
  if (!ordinals.record || (counts.get("writing") || 0) > 1 ||
      (phase === "review" && !counts.has("protected") && !counts.has("absent"))) invalid();
  const title = phase === "interrupted" ? (undo ? "撤回中断" : "补回中断") : dcsTaskTitles[phase];
  const hint = active ? "显示最近一次保存的进度，完成后再核对实际内容。"
    : phase === "interrupted" ? (undo ? "已停止撤回，请核对剩余内容。重启后不会自动删除。" : "已停止写入，请核对现有内容。重启后不会自动补回。")
    : phase === "review" ? (undo ? "撤回后仍有项目需要核对，请查看保留原因。" : "补回后的内容发生变化，请核对差异。")
    : undo ? "仅撤回本次新增且未变的内容。未找到的项目不计入撤回。"
    : "本次新增的记录和图片均已核对。";
  return {title,hint,phase,active,steps,counts,number:task.number,jobs:report.jobs};
}

class DcsTaskPanel {
  constructor(shadow, panel) {
    this.panel = panel;
    for (const key of ["box","title","label","hint","bar","counts","rows","refresh","prev","next","more","filter","body"]) {
      this[key] = shadow.getElementById("tasks-" + key);
    }
    this.panel.addEventListener("toggle", () => this.panel.open ? this.load() : this.reset());
    this.refresh.addEventListener("click", () => this.load(this.view?.number));
    this.prev.addEventListener("click", () => this.view && this.load(this.view.number - 1));
    this.next.addEventListener("click", () => this.view && this.load(this.view.number + 1));
    this.filter.addEventListener("change", () => { this.limit = 8; this.renderRows(); });
    this.more.addEventListener("click", () => { this.limit += 8; this.renderRows(); });
  }

  reset() {
    clearTimeout(this.poll);
    this.request?.abort();
    this.request = null;
    this.view = this.snapshot = null;
    this.box.hidden = true;
    this.box.className = "";
    this.rows.replaceChildren();
    this.counts.replaceChildren();
    this.bar.replaceChildren();
    this.filter.replaceChildren();
    this.label.textContent = this.hint.textContent = this.title.textContent = "";
  }

  async load(number) {
    if (!this.hass?.user?.is_admin || !this.panel.open || this.request || !this.hass.fetchWithAuth) return;
    clearTimeout(this.poll);
    const request = this.request = new AbortController();
    this.refresh.disabled = this.prev.disabled = this.next.disabled = true;
    const timer = setTimeout(() => request.abort(), 15000);
    const aborted = new Promise((_, reject) => request.signal.addEventListener("abort", () => reject(new Error()), {once:true}));
    try {
      const url = "/api/device_companion/restore_tasks" + (number == null ? "" : "?number=" + number);
      const response = await Promise.race([this.hass.fetchWithAuth(url, {
        method:"GET",cache:"no-store",signal:request.signal,
      }),aborted]);
      if (this.request !== request) return;
      if ([401,403,404].includes(response.status)) { this.reset(); return; }
      if (!response.ok) throw new Error();
      const report = await Promise.race([response.json(),aborted]);
      if (this.request !== request || !this.panel.open) return;
      const view = dcsTaskView(report,number);
      if (!view) { this.reset(); return; }
      const snapshot = JSON.stringify(view);
      if (snapshot !== this.snapshot) {
        const changed = view.number !== this.view?.number;
        this.view = view;
        this.render(changed);
        this.snapshot = snapshot;
      }
      if (view.active) this.poll = setTimeout(() => this.load(view.number), 3000);
    } catch {
      if (this.request !== request) return;
      this.reset();
      this.box.hidden = false;
      this.body.hidden = true;
      this.title.textContent = "暂时无法核对恢复任务";
      this.hint.textContent = "请稍后刷新。备份和预检仍可使用。";
    } finally {
      clearTimeout(timer);
      if (this.request === request) this.request = null;
      if (!this.request) {
        this.refresh.disabled = false;
        this.prev.disabled = !this.view || this.view.number === 1;
        this.next.disabled = !this.view || this.view.number === this.view.jobs;
      }
    }
  }

  render(changed) {
    const {title,hint,phase,steps,counts,number,jobs} = this.view;
    this.box.hidden = this.body.hidden = false;
    this.box.className = phase;
    this.title.textContent = title;
    this.label.textContent = "任务 " + number + " / " + jobs + " · 共 " + steps.length + " 项";
    this.hint.textContent = hint;
    this.prev.hidden = this.next.hidden = jobs === 1;
    const filter = changed ? "" : this.filter.value;
    if (changed) this.limit = 8;
    const option = (value,text) => {
      const node = document.createElement("option");
      node.value = value;
      node.textContent = text;
      return node;
    };
    this.filter.replaceChildren(option("","全部步骤"));
    this.bar.replaceChildren();
    this.counts.replaceChildren();
    for (const state of Object.keys(dcsTaskStates)) {
      const n = counts.get(state);
      if (!n) continue;
      const text = this.stateLabel(state) + " " + n;
      const segment = document.createElement("span");
      segment.style.flexGrow = n;
      segment.className = state;
      this.bar.appendChild(segment);
      const label = document.createElement("span");
      label.textContent = text;
      label.className = state;
      this.counts.appendChild(label);
      this.filter.appendChild(option(state,text));
    }
    this.filter.value = counts.has(filter) ? filter : "";
    this.filter.hidden = counts.size <= 1;
    this.renderRows();
  }

  stateLabel(state) {
    return state === "created" && this.view.phase === "reverting" ? "待撤回" : dcsTaskStates[state];
  }

  renderRows() {
    if (!this.view) return;
    const rows = this.view.steps.filter(row => !this.filter.value || row.state === this.filter.value);
    this.rows.replaceChildren();
    for (const row of rows.slice(0,this.limit)) {
      const item = document.createElement("li");
      const title = document.createElement("span");
      title.textContent = row.name;
      const state = document.createElement("strong");
      state.textContent = this.stateLabel(row.state);
      item.append(title,state);
      if (row.reason || row.state === "absent") {
        const hint = document.createElement("span");
        hint.textContent = row.reason ? dcsTaskReasons[row.reason] : "当前未找到该项，不能确认已删除。";
        item.appendChild(hint);
      }
      this.rows.appendChild(item);
    }
    this.more.hidden = rows.length <= this.limit;
    this.more.textContent = "显示更多步骤（剩 " + Math.max(0,rows.length - this.limit) + " 项）";
  }
}

class DcsBackupPanel {
  constructor(shadow) {
    const get = key => shadow.getElementById("backup-" + key);
    this.panel = get("panel");
    this.tasks = new DcsTaskPanel(shadow,this.panel);
    this.status = get("status");
    this.summary = get("summary");
    this.issues = get("issues");
    this.export = get("download");
    this.file = get("file");
    this.check = get("check");
    this.pick = get("pick");
    this.available = get("available");
    this.rows = get("rows");
    this.more = get("more");
    this.recheck = get("recheck");
    this.selectionStatus = get("chosen");
    this.more.addEventListener("click", () => this.showRows(10));
    this.recheck.addEventListener("click", () => {
      if (!this.plan || !this.chosen.size) return;
      return this.run(true, {revision:this.plan.revision, positions:[...this.chosen].sort((a,b)=>a-b), shown:this.shown});
    });
    this.export.addEventListener("click", () => this.run(false));
    this.check.addEventListener("click", () => this.run(true));
    this.file.addEventListener("change", () => {
      this.pending?.abort();
      this.pending = null;
      this.clear();
      this.controls();
    });
  }

  sync(hass) {
    const next = hass?.user?.is_admin ? hass : null;
    if ((!next && this.hass) || (next && (!this.hass || next.user.id !== this.owner))) {
      this.pending?.abort();
      this.pending = null;
      this.tasks.reset();
      this.panel.open = false;
      this.file.value = "";
      this.clear();
    }
    this.tasks.hass = next;
    this.owner = next?.user.id;
    this.hass = next;
    this.panel.hidden = !next;
    this.controls();
  }

  clear() {
    this.status.textContent = "";
    this.status.className = "";
    this.summary.textContent = "";
    this.issues.replaceChildren();
    this.pick.hidden = true;
    this.plan = null;
    this.chosen = new Set();
    this.shown = 0;
    this.available.textContent = this.selectionStatus.textContent = "";
    this.rows.replaceChildren();
  }

  controls() {
    const busy = !!this.pending || !this.hass;
    this.export.disabled = this.file.disabled = busy;
    this.check.disabled = busy || !this.file.files?.length;
    this.recheck.disabled = busy || !this.chosen?.size;
  }

  async run(preflight, expected = null) {
    if (!this.hass?.user?.is_admin || this.pending) return;
    this.clear();
    const file = this.file.files?.[0];
    if (preflight && (!file?.size || file.size > 64 * 1024 * 1024)) {
      this.status.textContent = "请选择非空且不超过 64 MiB 的备份包。";
      return;
    }
    if (typeof this.hass.fetchWithAuth !== "function") {
      this.status.textContent = "当前页面不支持 HA 认证下载，请更新 HA 前端。";
      return;
    }
    const request = this.pending = new AbortController();
    this.controls();
    this.status.textContent = preflight ? "正在核对文件、记录和图片，当前数据不会改变…" : "正在生成备份…";
    // HA may be refreshing its credentials before fetch sees the abort signal.
    const canceled = new Promise((_,reject) => {
      request.signal.addEventListener("abort", () => reject(new Error("aborted")), {once:true});
    });
    const bounded = task => Promise.race([task,canceled]);
    const timer = setTimeout(() => request.abort(), 120000);
    try {
      const response = await bounded(this.hass.fetchWithAuth("/api/device_companion/backup", {
        method:preflight ? "POST" : "GET", signal:request.signal, cache:"no-store",
        ...(preflight ? {headers:{
          "Content-Type":"application/zip",
          "X-HomeAsset-Select":expected ? expected.positions.join(",") : "list",
          ...(expected ? {"X-HomeAsset-Revision":expected.revision} : {}),
        }, body:file} : {}),
      }));
      if (request !== this.pending) return;
      if (!response.ok) {
        const result = await bounded(response.json().catch(() => ({})));
        if (request !== this.pending) return;
        const defaults = {401:"登录已过期，请重新登录。",403:dcsBackupErrors.admin_required,
          404:"当前后台尚未提供备份功能，请核对插件版本。",413:dcsBackupErrors.archive_too_large};
        this.status.textContent = Object.hasOwn(dcsBackupErrors,result?.error) ? dcsBackupErrors[result.error]
          : defaults[response.status] || "请求未完成，请检查连接后重试。";
      } else if (preflight) {
        const report = await bounded(response.json());
        if (request === this.pending && !request.signal.aborted) this.render(report,expected);
      } else {
        if (response.headers.get("Content-Type")?.split(";")[0] !== "application/zip") throw new Error();
        const blob = await bounded(response.blob());
        if (request !== this.pending || request.signal.aborted) return;
        if (!blob.size) throw new Error();
        const url = URL.createObjectURL(blob);
        try {
          const link = document.createElement("a");
          link.href = url;
          link.download = response.headers.get("Content-Disposition")?.match(/HomeAsset-\d{8}-\d{6}\.zip/)?.[0] || "HomeAsset.zip";
          link.click();
        } finally {
          setTimeout(() => URL.revokeObjectURL(url), 30000);
        }
        this.status.textContent = "已请求下载，请确认文件已保存。可选择刚下载的 ZIP 核对内容。";
        this.summary.textContent = `${response.headers.get("X-HomeAsset-Records")} 条记录 · ${response.headers.get("X-HomeAsset-Images")} 个图片文件 · ${(blob.size / 1048576).toFixed(2)} MiB`;
      }
    } catch {
      if (request === this.pending) {
        this.clear();
        this.status.textContent = "请求未完成，请检查网络连接与插件版本后重试。";
      }
    } finally {
      clearTimeout(timer);
      if (request === this.pending) {
        if (request.signal.aborted) this.status.textContent = "请求已超时，请稍后重试。";
        this.pending = null;
        this.controls();
      }
    }
  }

  renderSelection(report, expected) {
    const plan = report.selection;
    if (!plan && !expected) return; // Older HA integrations only return the summary.
    const count = value => Number.isSafeInteger(value) && value >= 0;
    const positions = new Set();
    if (!plan || typeof plan.revision !== "string" || !/^[a-f0-9]{64}$/.test(plan.revision) ||
        !count(plan.limit) || !plan.limit || !Array.isArray(plan.rows) || plan.rows.length !== report.new ||
        !count(plan.new_images) || !count(plan.same_images) || plan.new_images + plan.same_images > report.counts.images ||
        !Array.isArray(plan.selected) || plan.selected.length > plan.limit ||
        JSON.stringify(plan.selected) !== JSON.stringify(expected?.positions ?? []) ||
        (expected && expected.revision !== plan.revision)) throw new Error();
    for (const row of plan.rows) {
      if (!count(row?.record) || !row.record || row.record > report.counts.records || positions.has(row.record) ||
          typeof row.title !== "string" || typeof row.kind !== "string" || typeof row.disabled !== "boolean" ||
          typeof row.sources !== "string" || !count(row.images) || !count(row.warnings) || !Array.isArray(row.reasons) ||
          row.reasons.some(reason => typeof reason !== "string")) throw new Error();
      positions.add(row.record);
    }
    if (!plan.rows.length && !expected) return;
    this.chosen = new Set(plan.selected);
    if (plan.selected.some(id => !positions.has(id)) ||
        plan.rows.some(row => row.reasons.length && this.chosen.has(row.record))) throw new Error();
    this.plan = plan;
    this.pick.hidden = false;
    this.available.textContent = `仅备份有 ${plan.rows.length} 条，可选 ${plan.rows.filter(r => !r.reasons.length).length} 条。当前已有的 ${report.same + report.changed + report.current_only} 条记录全部保留。`;
    this.showRows(expected?.shown || 10);
    this.choiceSummary(!!expected);
  }

  showRows(size) {
    const plan = this.plan;
    if (!plan) return;
    for (const row of plan.rows.slice(this.shown, this.shown + size)) {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.disabled = !!row.reasons.length;
      box.checked = this.chosen.has(row.record);
      const detail = document.createElement("span");
      const title = document.createElement("strong");
      title.textContent = `${row.record}. ${row.title} · ${row.kind}${row.disabled ? "（已停用）" : ""}`;
      const note = document.createElement("span");
      note.textContent = [
        row.images ? `${row.sources} · 依赖 ${row.images} 个图片文件` : "无托管图片",
        row.warnings ? `${row.warnings} 项提示` : "",
        ...row.reasons,
      ].filter(Boolean).join(" · ");
      detail.append(title, note);
      label.append(box, detail);
      box.addEventListener("change", () => {
        if (this.plan !== plan || box.disabled || this.pending) return;
        if (box.checked && this.chosen.size >= plan.limit) {
          box.checked = false;
          this.selectionStatus.textContent = `每次最多复核 ${plan.limit} 条记录。`;
          return;
        }
        if (box.checked) this.chosen.add(row.record);
        else this.chosen.delete(row.record);
        this.choiceSummary(false);
      });
      this.rows.appendChild(label);
      this.shown++;
    }
    this.more.hidden = this.shown >= plan.rows.length;
    this.more.textContent = `显示更多（还剩 ${plan.rows.length - this.shown} 条）`;
  }

  choiceSummary(checked) {
    const n = this.chosen.size;
    this.selectionStatus.textContent = checked
      ? `已复核所选 ${n} 条 · 图片待补 ${this.plan.new_images} 个 · 可复用 ${this.plan.same_images} 个。共用图片只计一次。未执行恢复。`
      : n ? `已选 ${n} 条，复核时会重新核对当前数据并合并共用图片。` : "勾选缺失记录，单独核对所需图片。";
    this.controls();
  }

  render(report, expected) {
    const titles = {ok:"预检通过",review:"预检完成，有差异需核对",blocked:"发现阻断问题，暂不可恢复"};
    const c = report?.counts;
    const valid = n => Number.isSafeInteger(n) && n >= 0;
    // b9 reports do not break out instance-local device numbers.
    const {device_id_only: deviceOnly = 0, identity_conflicts: conflicts = 0, same_images: sameImages} = report || {};
    if (report?.read_only !== true || !Object.hasOwn(titles,report.status) || !Array.isArray(report.issues) ||
        !c || ![c.records,c.accessories,c.consumables,c.payments,c.charges,c.adjustments,c.repairs,c.images,c.trash_images,
          report.new,report.same,report.changed,report.current_only,report.errors,report.warnings,report.new_images,
          report.missing_images,report.image_conflicts,report.links_only,deviceOnly,conflicts].every(valid) ||
        deviceOnly > report.changed || deviceOnly > report.warnings || conflicts > report.errors ||
        (sameImages !== undefined && (!valid(sameImages) ||
          sameImages + report.new_images + report.image_conflicts !== c.images + c.trash_images)) ||
        report.new + report.same + report.changed !== c.records || (report.errors > 0 && report.status !== "blocked") ||
        report.issues.some(item => typeof item?.message !== "string")) throw new Error();
    this.renderSelection(report, expected);
    this.status.textContent = `${report.selection ? "整包" : ""}${titles[report.status]}。未写入任何记录或图片。`;
    this.status.className = report.status;
    this.summary.textContent = [
      `备份时间 ${report.created_at || "未记录"}`,
      `${c.records} 条记录 · ${c.accessories} 个附属项目 · ${c.consumables} 件耗材`,
      `账单 ${c.payments + c.charges} 笔 · 调整 ${c.adjustments} 笔 · 维修流水 ${c.repairs} 条`,
      `记录相同 ${report.same} · 内容变化 ${report.changed} · 仅备份有 ${report.new} · 仅当前有 ${report.current_only}`,
      ...(deviceOnly ? [`变化中有 ${deviceOnly} 条仅 HA 内部设备编号不同，请核对设备自动化。`] : []),
      ...(conflicts ? [`编号或归属冲突 ${conflicts} 条，请先核对原始登记。`] : []),
      `图片文件 ${c.images} · 暂存 ${c.trash_images}` + (sameImages === undefined ? "" : ` · 相同 ${sameImages}`) +
        ` · 待补 ${report.new_images} · 缺失引用 ${report.missing_images} · 同名冲突 ${report.image_conflicts} · 仅链接 ${report.links_only}`,
      `异常 ${report.errors} 项 · 提示 ${report.warnings} 项` +
        (report.errors+report.warnings > report.issues.length ? `（显示前 ${report.issues.length} 项）` : ""),
    ].join("\n");
    for (const item of report.issues) {
      const row = document.createElement("li");
      const position = item.record ? ` · 记录 ${item.record}` : "";
      row.textContent = `${item.level === "error" ? "异常" : "提示"}${position}　${item.message}`;
      this.issues.appendChild(row);
    }
  }
}

class DeviceCompanionSummaryCard extends HTMLElement {
  static getStubConfig() {
    return { title: "我的家庭资产", include_entities: [], exclude_entities: [] };
  }

  static async getConfigElement() {
    return document.createElement("device-companion-summary-editor");
  }

  set hass(hass) {
    if (!hass || this._hass?.user?.id !== hass.user?.id) {
      this._knownEntities = new Set();
      this._todos?.reset();
      this._assets?.reset();
    }
    this._hass = hass;
    if (!hass) {
      this._backup?.sync(null);
      this._todos?.sync(null, new Set(), false);
      return;
    }
    if (!this.content) this.initView();
    this.updateData();
  }

  setConfig(config) {
    // A changed dashboard scope starts a new search. Normal HA refreshes keep the current filters.
    if (this._assets && ["include_entities","exclude_entities"].some(key =>
        JSON.stringify(this.config?.[key] || []) !== JSON.stringify(config?.[key] || []))) {
      this._assets.hide();
    }
    this.config = config;
    this._knownEntities = new Set();
    this.updateData();
  }

  connectedCallback() {
    if (this._detached) {
      this._detached = false;
      this.updateData();
    }
  }

  disconnectedCallback() {
    this._detached = true;
    this._backup?.sync(null);
    this._todos?.reset();
    this._assets?.reset();
  }

  initView() {
    const shadow = this.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        :host {
          display:block; min-width:0; container-type:inline-size;
          --dc-bg-color:var(--card-background-color,#FCFBF9);
          --dc-text-main:var(--primary-text-color,#333);
          --dc-text-sub:var(--secondary-text-color,#656668);
          --dc-progress-bg:var(--secondary-background-color,#EAE6DF);
          --dc-divider:var(--divider-color,rgba(128,128,128,.2));
          --dc-shadow:0 4px 16px rgba(0,0,0,.06);
          font-family:var(--ha-font-family,inherit);
        }
        ha-card {
          background:var(--dc-bg-color); color:var(--dc-text-main);
          border-radius:24px; border:1px solid rgba(128,128,128,.12);
          box-shadow:var(--dc-shadow); box-sizing:border-box;
          padding:clamp(14px,4cqi,24px); display:flex; flex-direction:column;
          gap:18px; min-width:0; overflow-wrap:anywhere;
        }
        .header { display:flex; align-items:center; gap:12px; }
        .header-icon {
          width:42px; height:42px; flex:none; border-radius:12px;
          background:linear-gradient(135deg,#4A90E2,#7E57C2);
          color:white; display:grid; place-items:center;
        }
        .header-text { min-width:0; flex:1; overflow-wrap:anywhere; }
        #asset-toggle,#asset-panel button,button.cat-item {
          box-sizing:border-box; min-height:44px; font:inherit; border:0; color:inherit;
          background:transparent; cursor:pointer; padding:0; overflow-wrap:anywhere;
        }
        #asset-toggle { flex:none; display:flex; align-items:center; justify-content:center; gap:5px; min-width:44px; padding:0 12px; font-size:.82rem; font-weight:650; border-radius:12px; background:color-mix(in srgb,var(--primary-color,#4A90E2) 10%,var(--dc-bg-color)); }
        #asset-toggle ha-icon { --mdc-icon-size:20px; color:var(--primary-color,#397ed0); }
        #asset-toggle[hidden], #asset-panel[hidden], #asset-panel [hidden] { display:none; }
        #asset-toggle:focus-visible,#asset-panel :focus-visible,button.cat-item:focus-visible { outline:2px solid var(--primary-color,#397ed0); outline-offset:-2px; }
        #asset-panel { scroll-margin-top:140px; border:1px solid var(--dc-divider); border-radius:16px; font-size:.86rem; line-height:1.45; }
        .asset-controls { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; padding:12px 12px 0; }
        .asset-controls :is(input,select) { box-sizing:border-box; min-width:0; width:100%; min-height:44px; padding:8px 10px; border-radius:10px; border:1px solid var(--dc-divider); color:var(--dc-text-main); background:var(--dc-bg-color); font:inherit; font-size:16px; }
        #asset-query { grid-column:1/-1; }
        #asset-query::placeholder { color:var(--dc-text-sub); opacity:1; }
        .asset-summary { min-height:44px; padding:0 12px; display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:2px 6px; font-size:.79rem; color:var(--dc-text-sub); }
        #asset-status { padding:8px 0; }
        #asset-panel #asset-reset { min-width:44px; font-weight:650; color:var(--dc-text-main); }
        #asset-list button {
          width:100%; text-align:start; display:grid; align-items:center; gap:10px; border-top:1px solid var(--dc-divider);
          grid-template-columns:8px minmax(0,1fr) minmax(0,auto) 8px; padding:12px 14px;
        }
        #asset-list button > span:first-child { width:8px; height:8px; border-radius:50%; }
        #asset-list strong, #asset-list small { display:block; }
        #asset-list small { margin-top:3px; font-size:.77rem; color:var(--dc-text-sub); }
        #asset-list button > span:last-child { font-weight:650; font-variant-numeric:tabular-nums; text-align:end; max-width:14em; }
        #asset-panel #asset-more { width:100%; border-top:1px solid var(--dc-divider); font-size:.81rem; }
        #asset-list button::after,button.cat-item .cat-info > span:last-child::after {
          content:""; display:inline-block; width:6px; height:6px; border:solid var(--dc-text-sub);
          border-width:0 1.5px 1.5px 0; transform:rotate(-45deg);
        }
        button.cat-item { width:100%; text-align:start; justify-content:center; border-radius:8px; padding:5px 3px; margin-bottom:4px; }
        button.cat-item .cat-info > span:last-child::after { margin:0 2px 1px 8px; }
        @media (hover:hover) {
          #asset-toggle:hover,#asset-panel button:hover,button.cat-item:hover { background:color-mix(in srgb,var(--primary-color,#4A90E2) 8%,var(--dc-bg-color)); }
        }
        @container (max-width:520px) {
          .asset-controls { grid-template-columns:repeat(2,minmax(0,1fr)); }
          #asset-category { grid-column:1/-1; }
        }
        @container (max-width:355px) {
          .asset-controls { grid-template-columns:minmax(0,1fr); }
        }
        @container (max-width:440px) {
          #asset-toggle { padding:0; }
          #asset-action { display:none; }
          #asset-list button { grid-template-columns:8px minmax(0,1fr) 8px; gap:4px 9px; padding:10px 12px; }
          #asset-list button > span:first-child { align-self:start; margin-top:6px; }
          #asset-list button > span:last-child { grid-column:2; text-align:start; max-width:none; }
          #asset-list button::after { grid-column:3; grid-row:1/3; }
        }
        .header-title { font-size:1.27rem; line-height:1.35; font-weight:740; }
        .header-sub { font-size:.81rem; color:var(--dc-text-sub); margin-top:3px; }
        #summary-notice { border-radius:10px; padding:10px 12px; font-size:.82rem; text-align:start; background:rgba(224,148,24,.1); color:var(--dc-text-main); line-height:1.65; }
        /* The card's own column determines its layout, including in wide HA dashboards. */
        .dashboard-grid { display:grid; grid-template-columns:minmax(0,1fr); gap:12px; }
        @container (min-width:400px) { .dashboard-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
        @container (min-width:924px) { .dashboard-grid { grid-template-columns:repeat(4,minmax(0,1fr)); } }
        .dash-card {
          min-width:0; position:relative; padding:16px; overflow:hidden;
          border:1px solid rgba(128,128,128,.15); border-radius:16px;
          background:color-mix(in srgb,var(--accent) 4%,var(--dc-bg-color));
        }
        .dash-card::before { content:""; position:absolute; top:0; left:0; right:0; height:3px; background:var(--accent); }
        .dash-net { --accent:#4A90E2; }
        .dash-history { --accent:#7E57C2; }
        .dash-current { --accent:#E53935; }
        .dash-saved { --accent:#ed9c13; }
        .dash-saved::before { background:linear-gradient(90deg,#FFD700,#FFA500); }
        .dash-title { font-size:.82rem; line-height:1.45; font-weight:620; display:flex; align-items:center; gap:6px; min-width:0; }
        .dash-title ha-icon { color:var(--accent); flex:none; }
        .dash-value { font-size:clamp(1.17rem,3.6cqi,1.42rem); font-weight:780; line-height:1.3; margin-top:8px; letter-spacing:-.35px; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }
        .dash-breakdown { display:grid; grid-template-columns:minmax(0,1fr); gap:6px 18px; line-height:1.55; font-size:.8rem; color:var(--dc-text-sub); }
        .dash-breakdown div { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:2px 8px; }
        .dash-breakdown [hidden] { display:none; }
        .dash-breakdown span:last-child { min-width:0; max-width:100%; margin-left:auto; text-align:right; color:var(--dc-text-main); font-weight:600; font-variant-numeric:tabular-nums; }
        @container (min-width:580px) { ha-card > .dash-breakdown { grid-template-columns:repeat(2,minmax(0,1fr)); } }
        .dash-sub { font-size:.77rem; line-height:1.55; color:var(--dc-text-sub); margin-top:6px; }
        @container (max-width:399px) {
          ha-card { gap:14px; }
          .dashboard-grid { gap:8px; }
          .dash-card { display:flex; flex-wrap:wrap; align-items:baseline; gap:4px 8px; padding:12px; }
          .dash-value { margin:0 0 0 auto; text-align:right; min-width:0; }
          .dash-sub { flex-basis:100%; margin:0; }
        }
        .category-section { padding-top:16px; border-top:1px solid var(--dc-divider); }
        .category-header { font-size:.92rem; font-weight:700; margin-bottom:16px; display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
        .category-header small { font-size:.76rem; color:var(--dc-text-sub); font-weight:500; }
        .cat-item { display:flex; flex-direction:column; gap:6px; margin-bottom:14px; }
        .cat-item:last-child { margin-bottom:0; }
        .cat-info { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:4px 12px; font-size:.85rem; font-weight:650; font-variant-numeric:tabular-nums; }
        .cat-info > span { min-width:0; max-width:100%; }
        .cat-info > span:last-child { margin-left:auto; text-align:right; }
        .cat-count { color:var(--dc-text-sub); font-size:.77rem; font-weight:500; }
        .cat-bar-bg { height:7px; background:var(--dc-progress-bg); border-radius:4px; overflow:hidden; }
        .cat-bar-fill { display:block; height:100%; border-radius:4px; }
        .empty { text-align:center; color:var(--dc-text-sub); font-size:.8rem; padding:12px; }
        #todo-panel { --todo-accent:var(--primary-color,#397ed0); border:1px solid var(--dc-divider); border-radius:16px; font-size:.86rem; line-height:1.45; font-variant-numeric:tabular-nums; }
        #todo-panel[hidden], #todo-panel [hidden] { display:none; }
        #todo-panel button { box-sizing:border-box; min-height:44px; border:none; padding:0; font:inherit; color:inherit; background:none; cursor:pointer; overflow-wrap:anywhere; }
        #todo-panel :is(button,summary):focus-visible, #card-title:focus-visible { outline:2px solid var(--todo-accent,var(--primary-color,#397ed0)); outline-offset:-2px; border-radius:10px; }
        #todo-summary { display:grid; grid-template-columns:auto auto auto 1fr auto; gap:8px; align-items:center; min-height:44px; padding:5px 14px; border-radius:inherit; background:color-mix(in srgb,var(--todo-accent) 5%,var(--dc-bg-color)); cursor:pointer; }
        #todo-summary::-webkit-details-marker { display:none; }
        #todo-summary ha-icon { color:var(--todo-accent); --mdc-icon-size:20px; }
        #todo-count { padding:1px 7px; border-radius:20px; font-weight:700; color:var(--dc-text-main); background:color-mix(in srgb,var(--todo-accent) 15%,var(--dc-bg-color)); }
        #todo-preview { min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; color:var(--dc-text-sub); font-size:.79rem; text-align:end; }
        #todo-summary::after, .todo-row::after { content:""; width:6px; height:6px; border:solid var(--dc-text-sub); border-width:0 1.5px 1.5px 0; transform:rotate(-45deg); margin-inline:2px; }
        #todo-summary::after { grid-column:5; grid-row:1; transform:rotate(45deg); }
        #todo-panel[open] #todo-summary { border-radius:15px 15px 0 0; }
        #todo-panel[open] #todo-summary::after { transform:rotate(225deg); }
        #todo-panel[open] #todo-preview { display:none; }
        #todo-filters { display:flex; flex-wrap:wrap; gap:2px; padding:6px 8px; }
        #todo-filters button { border-radius:11px; padding:0 10px; font-size:.81rem; }
        #todo-filters button[aria-pressed=true] { color:var(--dc-text-main); background:color-mix(in srgb,var(--todo-accent) 13%,var(--dc-bg-color)); font-weight:700; }
        #todo-list .todo-row { display:grid; grid-template-columns:auto minmax(0,1fr) minmax(0,auto) auto; align-items:center; gap:10px; text-align:start; padding:11px 14px; border-top:1px solid var(--dc-divider); width:100%; }
        .todo-row ha-icon { --mdc-icon-size:18px; display:grid; place-items:center; width:32px; height:32px; border-radius:10px; color:var(--tone,var(--todo-accent)); background:color-mix(in srgb,currentColor 10%,var(--dc-bg-color)); }
        .todo-row.service { --tone:#7E57C2; }
        .todo-row.warranty { --tone:#4A90E2; }
        .todo-row.supply { --tone:#d88619; }
        .todo-row.reading { --tone:var(--dc-text-sub); }
        .todo-row.urgent { --tone:var(--error-color,#E53935); }
        .todo-row strong,.todo-row small { display:block; }
        .todo-row small { margin-top:2px; font-size:.77rem; color:var(--dc-text-sub); }
        .todo-row span:last-child { text-align:end; font-size:.82rem; font-weight:600; max-width:11em; }
        .todo-row.urgent span:last-child { color:color-mix(in srgb,var(--tone) 70%,var(--dc-text-main)); }
        #todo-panel #todo-more { width:100%; border-top:1px solid var(--dc-divider); font-size:.81rem; }
        @media (hover:hover) { #todo-list button:hover, #todo-filters button:hover, #todo-panel #todo-more:hover { background:color-mix(in srgb,var(--todo-accent) 7%,var(--dc-bg-color)); } }
        @container (max-width:460px) {
          #todo-summary { padding:8px 11px; row-gap:3px; }
          #todo-preview { grid-column:1/-1; text-align:start; }
          #todo-filters button { flex:auto; padding:0 8px; }
          #todo-list .todo-row { padding:10px; grid-template-columns:auto minmax(0,1fr) auto; gap:3px 9px; }
          .todo-row ha-icon, .todo-row::after { grid-row:1/3; }
          .todo-row::after { grid-column:3; }
          .todo-row span:last-child { grid-column:2; text-align:start; max-width:none; }
        }
        #tasks-box { --task-accent:var(--primary-color,#397ed0); margin:4px 0 16px; padding:14px; border:1px solid var(--dc-divider); border-radius:16px; background:color-mix(in srgb,var(--task-accent) 4%,var(--dc-bg-color)); }
        #tasks-box [hidden] { display:none; }
        #tasks-box.interrupted,#tasks-box.review { --task-accent:#d88619; }
        #tasks-box.applied { --task-accent:#22895e; }
        #tasks-box.reverted { --task-accent:#7E57C2; }
        .task-head,.task-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
        .task-head { justify-content:space-between; }
        #tasks-heading { display:flex; gap:4px 10px; flex-wrap:wrap; font-weight:650; }
        #tasks-label { color:var(--dc-text-sub); font-size:.78rem; font-weight:500; }
        #tasks-title { font-size:1.05rem; display:flex; align-items:center; gap:8px; margin-top:4px; }
        #tasks-title::before { content:""; flex:none; width:8px; height:8px; border-radius:50%; background:var(--task-accent); }
        #tasks-box #tasks-hint { margin:6px 0 10px; }
        #tasks-box,#tasks-filter { font-variant-numeric:tabular-nums; }
        #tasks-box button,#tasks-box select { background:var(--dc-bg-color); color:var(--dc-text-main); min-height:44px; padding:6px 12px; max-width:100%; }
        #tasks-filter { font:inherit; border:1px solid var(--dc-divider); border-radius:10px; margin-right:auto; }
        #tasks-bar { display:flex; height:7px; gap:2px; border-radius:8px; overflow:hidden; }
        #tasks-box .verified { --segment:#22895e; }
        #tasks-box .created { --segment:#4A90E2; }
        #tasks-box .writing { --segment:#2b64a8; }
        #tasks-box .protected { --segment:#d88619; }
        #tasks-box .released { --segment:#7E57C2; }
        #tasks-box .waiting { --segment:#b5bdc8; }
        #tasks-box .absent { --segment:#737b88; }
        #tasks-bar span,#tasks-counts span::before { background:var(--segment); }
        #tasks-counts { display:flex; flex-wrap:wrap; gap:4px 14px; margin:10px 0; font-size:.8rem; }
        #tasks-counts span::before { content:""; display:inline-block; height:8px; width:8px; margin-right:6px; border-radius:2px; }
        #tasks-rows { padding:0; margin:8px 0 0; list-style:none; max-height:min(40vh,360px); overflow:auto; }
        #tasks-rows li { display:grid; grid-template-columns:1fr auto; gap:2px 8px; padding:9px 0; border-top:1px solid var(--dc-divider); }
        #tasks-rows li span:last-child { grid-column:1/-1; color:var(--dc-text-sub); font-size:.78rem; }
        #tasks-rows strong { font-weight:650; }
        #tasks-more { margin-top:8px; }
        #backup-panel { border-top:1px solid var(--divider-color,rgba(128,128,128,.2)); font-size:.83rem; color:var(--dc-text-main); line-height:1.6; overflow-wrap:anywhere; }
        #backup-panel[hidden] { display:none; }
        #backup-panel summary { display:flex; gap:8px; align-items:center; cursor:pointer; min-height:44px; font-weight:700; }
        #backup-panel summary::-webkit-details-marker { display:none; }
        #backup-panel summary::after { content:""; margin-inline-start:auto; margin-inline-end:4px; width:6px; height:6px; transform:rotate(45deg); border-right:1.5px solid; border-bottom:1.5px solid; }
        #backup-panel[open] summary::after { transform:rotate(225deg); }
        #backup-panel p { color:var(--dc-text-sub); margin:0 0 10px; }
        #backup-panel button { font:inherit; font-weight:600; min-height:44px; padding:8px 14px; border:1px solid var(--divider-color,rgba(128,128,128,.3)); border-radius:10px; color:var(--dc-text-main); background:var(--secondary-background-color,#eee); cursor:pointer; }
        #backup-panel #backup-download { background:var(--primary-color,#246caf); color:var(--text-primary-color,#fff); border:0; }
        #backup-panel [hidden] { display:none; }
        #backup-panel button:disabled { cursor:default; opacity:.55; }
        #backup-panel label { display:block; margin:14px 0 6px; font-weight:600; }
        #backup-panel input[type=file] { min-height:44px; padding:3px 0; }
        #backup-file::file-selector-button { color:var(--dc-text-main); background:transparent; border-radius:8px; border:1px solid var(--dc-divider); padding:9px 12px; margin-inline-end:10px; font:inherit; cursor:pointer; }
        #backup-panel input { display:block; width:100%; min-height:36px; box-sizing:border-box; margin-bottom:6px; font:inherit; }
        #backup-panel :focus-visible { outline:3px solid var(--primary-color,#4A90E2); outline-offset:2px; border-radius:6px; }
        #backup-status:not(:empty) { margin-top:12px; font-weight:700; padding:10px 12px; border-inline-start:3px solid var(--primary-color,#4A90E2); border-radius:6px; background:rgba(128,128,128,.07); }
        #backup-status.blocked { border-color:var(--error-color,#c33d34); }
        #backup-status.review { border-color:#d88619; }
        #backup-status.ok { border-color:var(--success-color,#22895e); }
        #backup-summary { white-space:pre-line; line-height:1.8; font-variant-numeric:tabular-nums; }
        #backup-issues { max-height:45vh; overflow:auto; padding-inline-start:20px; margin:0; }
        #backup-issues li { margin:6px 0; }
        #backup-pick { border-top:1px solid var(--divider-color,rgba(128,128,128,.2)); padding-top:12px; margin-block:12px; }
        #backup-pick h4 { margin:0 0 4px; font-size:1.05em; }
        #backup-rows { max-height:38vh; overflow:auto; }
        #backup-rows label { display:flex; align-items:center; gap:10px; min-height:44px; margin:0; padding:8px 4px; cursor:pointer; border-bottom:1px solid var(--divider-color,rgba(128,128,128,.15)); }
        #backup-rows input { margin:0; width:20px; height:20px; min-height:20px; flex:none; accent-color:var(--primary-color,#246caf); }
        #backup-rows strong { display:block; font-weight:600; }
        #backup-rows span span { font-weight:400; color:var(--dc-text-sub); }
        #backup-rows input:disabled + span span { color:var(--dc-text-main); border-left:3px solid var(--error-color,#c33d34); padding-left:6px; display:block; }
        #backup-chosen { margin-block:10px; font-variant-numeric:tabular-nums; }
        #backup-pick #backup-more { margin-top:8px; }
        @container (max-width:399px) {
          #tasks-box { padding:12px; }
          #backup-check,#backup-download,#backup-recheck { width:100%; }
          #tasks-filter { flex-basis:100%; }
          #tasks-prev,#tasks-next { flex:1; }
        }
        .footer-note { overflow-wrap:anywhere; line-height:1.6; font-size:.75rem; text-align:center; color:var(--dc-text-sub); font-weight:500; }
      </style>
      <ha-card>
        <div class="header">
          <div class="header-icon"><ha-icon icon="mdi:finance" style="--mdc-icon-size:24px;"></ha-icon></div>
          <div class="header-text">
            <div class="header-title" id="card-title" tabindex="-1">家庭资产</div>
            <div class="header-sub" id="scan-info">正在扫描实体…</div>
          </div>
          <button type="button" id="asset-toggle" aria-controls="asset-panel" aria-expanded="false">
            <ha-icon id="asset-icon" icon="mdi:magnify" aria-hidden="true"></ha-icon><span id="asset-action">查找资产</span>
          </button>
        </div>
        <section id="asset-panel" aria-label="资产明细" hidden>
          <div class="asset-controls">
            <input type="search" id="asset-query" aria-label="按资产名称搜索" placeholder="搜索资产名称" autocomplete="off" spellcheck="false">
            <select id="asset-category" aria-label="筛选资产分类"></select>
            <select id="asset-state" aria-label="筛选资产状态"></select>
            <select id="asset-sort" aria-label="资产排序">
              <option value="name">按名称排序</option>
              <option value="net-desc">净投入从高到低</option>
              <option value="net-asc">净投入从低到高</option>
              <option value="days-desc">陪伴从长到短</option>
              <option value="days-asc">陪伴从短到长</option>
            </select>
          </div>
          <div class="asset-summary">
            <span id="asset-status" role="status" aria-live="polite" tabindex="-1"></span>
            <button type="button" id="asset-reset" hidden>重置</button>
          </div>
          <div id="asset-list"></div>
          <button type="button" id="asset-more" hidden></button>
        </section>

        <div id="summary-notice" role="status" class="footer-note" hidden></div>
        <details id="todo-panel" hidden>
          <summary id="todo-summary"><ha-icon icon="mdi:clipboard-check-outline" aria-hidden="true"></ha-icon><strong>资产待办</strong><span id="todo-count"></span><span id="todo-preview"></span></summary>
          <div id="todo-filters" role="group" aria-label="筛选资产待办"></div>
          <div id="todo-list"></div>
          <button type="button" id="todo-more" hidden></button>
        </details>
        <div class="dashboard-grid">
          <div class="dash-card dash-net">
            <div class="dash-title"><ha-icon icon="mdi:cash-multiple" style="--mdc-icon-size:14px;"></ha-icon> 累计净投入</div>
            <div class="dash-value" id="total-net">￥0.00</div>
            <div class="dash-sub">主体、配件、耗材及维修，扣除回收</div>
          </div>

          <div class="dash-card dash-history">
            <div class="dash-title"><ha-icon icon="mdi:chart-timeline-variant" style="--mdc-icon-size:14px;"></ha-icon> 历史月均成本</div>
            <div class="dash-value" id="historical-monthly">￥0.00</div>
            <div class="dash-sub">由历史日均折算，与当月实付有别</div>
          </div>

          <div class="dash-card dash-current">
            <div class="dash-title"><ha-icon icon="mdi:calendar-month" style="--mdc-icon-size:14px;"></ha-icon> 当前月度运行</div>
            <div class="dash-value" id="current-monthly">￥0.00</div>
            <div class="dash-sub">有效订阅与耗材的预计月成本</div>
          </div>

          <div class="dash-card dash-saved">
            <div class="dash-title"><ha-icon icon="mdi:gift-open-outline" style="--mdc-icon-size:14px;color:#FFA500;"></ha-icon> 附加权益价值</div>
            <div class="dash-value" id="total-saved">￥0.00</div>
            <div class="dash-sub">赠送会员及附加服务的标称价值</div>
          </div>
        </div>

        <div class="dash-breakdown">
          <div><span>回收前主体与配件</span><span id="sub-main">￥0.00</span></div>
          <div id="repair-line" hidden><span>维修实付</span><span id="sub-repair">￥0.00</span></div>
          <div><span>历史耗材</span><span id="sub-cons">￥0.00</span></div>
          <div><span>累计回收</span><span id="sub-recovery">-￥0.00</span></div>
        </div>
        <div class="category-section">
          <div class="category-header"><ha-icon icon="mdi:chart-donut" style="--mdc-icon-size:16px;"></ha-icon> 分类占比 <small>仅计正净投入</small></div>
          <div id="category-container"></div>
        </div>
        <div class="footer-note" id="footer-note">全量自动扫描</div>
        <details id="backup-panel" hidden>
          <summary><ha-icon icon="mdi:archive-outline"></ha-icon>备份与恢复预检</summary>
          <section id="tasks-box" aria-labelledby="tasks-heading" hidden>
            <div class="task-head">
              <div>
                <div id="tasks-heading">恢复任务 <span id="tasks-label"></span></div>
                <strong id="tasks-title" role="status" aria-live="polite"></strong>
              </div>
              <button type="button" id="tasks-refresh" aria-label="刷新恢复任务">刷新</button>
            </div>
            <p id="tasks-hint"></p>
            <div id="tasks-body">
              <div id="tasks-bar" aria-hidden="true"></div>
              <div id="tasks-counts"></div>
              <div class="task-actions">
                <select id="tasks-filter" aria-label="按步骤状态筛选"></select>
                <button type="button" id="tasks-prev">上一任务</button>
                <button type="button" id="tasks-next">下一任务</button>
              </div>
              <ul id="tasks-rows" aria-label="本次任务内的记录和图片"></ul>
              <button type="button" id="tasks-more" hidden></button>
            </div>
          </section>
          <p>备份包含本集成的全部记录、账单、托管图片和暂存图片，不受本卡片筛选影响。ZIP 未加密，请妥善保管。</p>
          <button type="button" id="backup-download">下载全部备份</button>
          <label for="backup-file">核对已有备份</label>
          <p id="backup-note">选择原始 ZIP，发送到当前 HA 只读核对。最多 64 MiB，不会执行恢复。</p>
          <input id="backup-file" type="file" accept=".zip,application/zip" aria-describedby="backup-note">
          <button type="button" id="backup-check" disabled>开始预检</button>
          <div id="backup-status" role="status" aria-live="polite"></div>
          <div id="backup-summary"></div>
          <section id="backup-pick" aria-labelledby="backup-pick-title" hidden>
            <h4 id="backup-pick-title">按记录核对缺失项</h4>
            <p id="backup-available"></p>
            <div id="backup-rows"></div>
            <button type="button" id="backup-more" hidden>显示更多</button>
            <div id="backup-chosen" role="status" aria-live="polite"></div>
            <button type="button" id="backup-recheck" disabled>复核所选记录</button>
            <p>复核时会再次发送所选 ZIP，仅检查记录和图片。不会写入数据或恢复暂存图片。</p>
          </section>
          <ul id="backup-issues" aria-label="预检结果"></ul>
        </details>
      </ha-card>
    `;
    this.content = shadow;
    this._assets = new DcsAssetPanel(this, shadow);
    this._todos = new DcsTodoPanel(this, shadow);
    this._backup = new DcsBackupPanel(shadow);
  }

  updateData() {
    if (!this._hass || !this.content) return;
    this._backup?.sync(this._hass);
    const states = this._hass.states || {};
    const include = new Set(this.config?.include_entities || []);
    const exclude = new Set(this.config?.exclude_entities || []);
    const known = this._knownEntities ??= new Set();
    const detected = new Set();
    for (const [id, state] of Object.entries(states)) {
      if (!id.startsWith("sensor.") || exclude.has(id) || (include.size && !include.has(id))) continue;
      const a = state?.attributes || {};
      if (a.integration_domain === "device_companion" || (a.category && a.friendly_name && a.daily_base !== undefined)) {
        detected.add(id);
        known.add(id);
      }
    }

    this._todos?.sync(this._hass, detected, this.config?.show_todos !== false);

    let missing = 0, count = 0, monetary = 0, incomplete = 0, offline = 0;
    let oldest = null;
    const totals = {net: 0, supplies: 0, repairs: 0, recovery: 0, history: 0, current: 0, saved: 0};
    const unknown = new Set();
    const categories = new Map(), counts = new Map(), records = [];
    const searchable = this.config?.show_asset_search !== false;
    for (const id of include.size ? include : known) {
      if (exclude.has(id)) continue;
      if (!detected.has(id)) { missing++; continue; }
      const state = states[id], a = state.attributes;
      const event = a.kind === "event" || a.is_event === true;
      const category = typeof a.category === "string" && a.category.trim() ? a.category : "其他类别";
      const net = event ? null : dcsNet(a);
      // Use the same rounded cents in rows, totals and positive shares.
      const cents = net === null ? null : Math.round(net * 100);
      if (searchable) {
        counts.set(category, (counts.get(category) || 0) + 1);
        records.push(dcsAssetRow(id, a, state.state, category, event, cents));
      }
      if (event) { count++; continue; }
      if (cents === null) { missing++; continue; }
      count++;
      monetary++;
      if (["unknown", "unavailable"].includes(state.state)) {
        offline++;
        const stamp = Date.parse(state.last_updated);
        if (Number.isFinite(stamp) && (oldest === null || stamp < oldest)) oldest = stamp;
      }

      totals.net += cents;
      const supplies = dcsNumber(a.total_consumable_cost);
      const recovery = dcsNumber(a.total_recovery ?? a.recovery_amount);
      const repairs = dcsNumber(a.repair_cost ?? 0);
      if (supplies === null || recovery === null || repairs === null || a.repair_history_invalid) incomplete++;
      else {
        totals.supplies += Math.round(supplies * 100);
        totals.repairs += Math.round(repairs * 100);
        totals.recovery += Math.round(recovery * 100);
      }
      const daily = dcsNumber(a.daily_cost);
      const history = "historical_monthly_cost" in a ? dcsNumber(a.historical_monthly_cost)
        : daily === null ? null : daily * 30.4375;
      const metrics = {history, current: dcsNumber(a.current_monthly_cost), saved: dcsNumber(a.total_saved_value)};
      for (const [name, value] of Object.entries(metrics)) {
        if (value === null) unknown.add(name);
        else totals[name] += value;
      }
      if (cents > 0) {
        const current = categories.get(category) || { value: 0, count: 0 };
        current.value += cents;
        current.count++;
        categories.set(category, current);
      }
    }

    this._assets?.sync(this._hass, detected, records, searchable);
    const set = (id, value) => { this.content.getElementById(id).textContent = value; };
    set("card-title", this.config?.title || "家庭资产");
    set("scan-info", missing ? `已统计 ${count} 项 · ${missing} 项缺失` : `共统计 ${count} 个记录`);
    const footer = include.size ? `白名单 ${include.size} 项` : "全局自动扫描";
    set("footer-note", exclude.size ? `${footer} · 排除 ${exclude.size} 项` : footer);
    const notices = [];
    if (missing) notices.push(monetary ? "仅合计有数据的记录" : "未获取到可用数据");
    if (offline) {
      const stamp = oldest === null ? "更新时间未知" : `状态更新于 ${new Date(oldest).toLocaleString("zh-CN", {timeZone:this._hass.config?.time_zone})}`;
      notices.push(`含 ${offline} 项离线记录的保留值（${stamp}）`);
    }
    if (incomplete) notices.push(`${incomplete} 项缺少收支明细，仅显示净投入合计`);
    if (unknown.size) notices.push("部分指标数据不全");
    const notice = this.content.getElementById("summary-notice");
    notice.hidden = !notices.length;
    notice.textContent = notices.join(" · ");

    const money = (value) => `￥${value.toFixed(2)}`;
    const empty = !monetary && missing > 0;
    const detail = (cents) => incomplete || empty ? "—" : money(cents / 100);
    set("total-net", empty ? "暂无法计算" : money(totals.net / 100));
    set("sub-main", detail(totals.net + totals.recovery - totals.supplies - totals.repairs));
    this.content.getElementById("repair-line").hidden = !totals.repairs;
    set("sub-repair", detail(totals.repairs));
    set("sub-cons", detail(totals.supplies));
    set("sub-recovery", detail(-totals.recovery).replace("￥-", "-￥"));
    for (const [name, id] of [["history","historical-monthly"], ["current","current-monthly"], ["saved","total-saved"]]) {
      set(id, empty || unknown.has(name) ? "暂无法计算" : money(totals[name]));
    }

    const container = this.content.getElementById("category-container");
    const sorted = [...categories.entries()]
      .map(([name, data]) => ({ name, ...data }))
      .sort((a, b) => b.value - a.value);
    const emptyText = monetary ? "当前没有正净投入" : "暂无可统计的金额数据";
    const chartKey = JSON.stringify([searchable, emptyText, sorted.map(group => [group, counts.get(group.name)])]);
    if (this._chartKey === chartKey) return;
    this._chartKey = chartKey;
    const focused = this.shadowRoot?.activeElement?.assetCategory;
    container.replaceChildren();
    if (!sorted.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = emptyText;
      container.appendChild(empty);
      if (focused) this.content.getElementById("card-title").focus({preventScroll:true});
      return;
    }

    const totalCategoryValue = sorted.reduce((sum, item) => sum + item.value, 0) || 1;
    sorted.forEach((category) => {
      const row = document.createElement(searchable ? "button" : "div");
      row.className = "cat-item";
      const info = document.createElement("span");
      info.className = "cat-info";
      const left = document.createElement("span");
      left.textContent = category.name;
      const count = document.createElement("span");
      count.className = "cat-count";
      const share = category.value / totalCategoryValue * 100;
      const percentage = share < .1 ? "<0.1" : share > 99.9 && share < 100 ? ">99.9" : share.toFixed(1).replace(/\.0$/, "");
      const all = counts.get(category.name) ?? category.count;
      const contribution = all > category.count ? " · " + category.count + " 项计入" : "";
      count.textContent = "（" + all + "项）" + contribution + " · " + percentage + "%";
      if (searchable) {
        row.type = "button";
        row.assetCategory = category.name;
        row.setAttribute("aria-controls", "asset-panel");
        row.title = "查看" + category.name + "的全部 " + all + " 项记录";
        row.addEventListener("click", () => this._assets?.show(category.name));
      }
      left.appendChild(count);
      const amount = document.createElement("span");
      amount.textContent = money(category.value / 100);
      info.append(left, amount);

      const background = document.createElement("span");
      background.className = "cat-bar-bg";
      const fill = document.createElement("span");
      fill.className = "cat-bar-fill";
      fill.style.width = `${share}%`;
      fill.style.backgroundColor = dcsColor(category.name);
      background.appendChild(fill);
      row.append(info, background);
      container.appendChild(row);
    });
    if (focused) {
      const target = Array.from(container.children).find(row => row.assetCategory === focused);
      (target || this.content.getElementById("card-title")).focus({preventScroll:true});
    }
  }

  getCardSize() {
    return 4;
  }
}

// Shares all aggregation and filtering with the original card. Move the original
// detail nodes, rather than copying values, so HA updates keep both views current.
class DeviceCompanionSummaryNarrowCard extends DeviceCompanionSummaryCard {
  initView() {
    super.initView();
    const style = document.createElement("style");
    style.textContent = `
      :host { display:block; min-width:0; }
      ha-card { padding:16px; gap:16px; }
      .header { gap:10px; }
      .header-icon { width:36px; height:36px; flex-shrink:0; }
      .header-title { font-size:1.15rem; }
      .dashboard-grid { grid-template-columns:minmax(0,1fr); gap:8px; }
      .dash-card { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:5px 10px; padding:12px; }
      .dash-title { font-size:.78rem; }
      .dash-card::before { height:3px; }
      .dash-title ha-icon { flex-shrink:0; }
      .dash-value { font-size:1.13rem; margin:0 0 0 auto; text-align:right; min-width:0; }
      .category-section { padding-top:12px; }
      .category-header { margin-bottom:12px; }
      .cat-item { gap:4px; margin-bottom:8px; }
      .cat-bar-bg { height:6px; }
      .cat-info { font-size:.75rem; }
      .summary-details { color:var(--dc-text-main); font-size:.75rem; }
      .summary-details summary { cursor:pointer; min-height:44px; display:flex; align-items:center; gap:8px; font-weight:700; border-top:1px dashed rgba(128,128,128,.15); }
      .summary-details summary::before { content:""; width:6px; height:6px; border-right:1.5px solid currentColor; border-bottom:1.5px solid currentColor; transform:rotate(-45deg); flex-shrink:0; }
      .summary-details[open] summary::before { transform:rotate(45deg); }
      .summary-details summary:focus-visible { outline:2px solid var(--primary-color,#9013FE); outline-offset:2px; border-radius:8px; }
      .summary-details h3 { font-size:.75rem; margin:12px 0 4px; }
      .summary-details .dash-breakdown { margin:0; padding:0; border:0; }
      .summary-details .dash-sub { margin:0; line-height:1.6; }
    `;
    this.content.appendChild(style);
    const details = document.createElement("details");
    details.className = "summary-details";
    const summary = document.createElement("summary");
    summary.textContent = "投入明细与统计说明";
    details.appendChild(summary);
    const breakdown = this.content.querySelector(".dash-breakdown");
    if (breakdown) details.appendChild(breakdown);
    for (const tile of this.content.querySelectorAll(".dash-card")) {
      const explanation = tile.querySelector(".dash-sub");
      if (!explanation) continue;
      const heading = document.createElement("h3");
      heading.textContent = tile.querySelector(".dash-title").textContent.trim();
      details.append(heading, explanation);
    }
    const card = this.content.querySelector("ha-card");
    card.insertBefore(details, this.content.getElementById("footer-note"));
  }

  getCardSize() {
    return 8;
  }
}

class DeviceCompanionSummaryEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }

  setConfig(config) {
    this._config = config;
    this.updateForm();
  }

  set hass(hass) {
    this._hass = hass;
    this.updateForm();
  }

  updateForm() {
    if (!this._hass || !this._config) return;
    let form = this.shadowRoot.querySelector("ha-form");
    if (!form) {
      const note = document.createElement("div");
      note.style.cssText = "margin-bottom:12px;font-size:.85rem;color:var(--secondary-text-color);";
      note.textContent = "留空白名单时自动统计全部 HomeAsset Companion 主传感器；纪念事件不参与金额统计。";
      form = document.createElement("ha-form");
      form.schema = [
        { name: "title", selector: { text: {} } },
        { name: "show_todos", selector: { boolean: {} } },
        { name: "show_asset_search", selector: { boolean: {} } },
        { name: "include_entities", selector: { entity: { multiple: true, domain: "sensor" } } },
        { name: "exclude_entities", selector: { entity: { multiple: true, domain: "sensor" } } },
      ];
      form.computeLabel = (schema) => ({
        title: "大盘标题",
        show_todos: "显示资产待办（无待办时自动隐藏）",
        show_asset_search: "允许查找资产和查看分类明细",
        include_entities: "统计白名单（留空自动扫描）",
        exclude_entities: "排除实体",
      }[schema.name] || schema.name);
      form.addEventListener("value-changed", (event) => {
        this.dispatchEvent(new CustomEvent("config-changed", {
          detail: { config: { ...this._config, ...event.detail.value } },
          bubbles: true,
          composed: true,
        }));
      });
      this.shadowRoot.append(note, form);
    }
    form.hass = this._hass;
    form.data = { show_todos:true, show_asset_search:true, ...this._config };
  }
}

if (!customElements.get("device-companion-summary-editor")) {
  customElements.define("device-companion-summary-editor", DeviceCompanionSummaryEditor);
}
if (!customElements.get("device-companion-summary-card")) {
  customElements.define("device-companion-summary-card", DeviceCompanionSummaryCard);
}
if (!customElements.get("device-companion-summary-narrow-card")) {
  customElements.define("device-companion-summary-narrow-card", DeviceCompanionSummaryNarrowCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "device-companion-summary-card")) {
  window.customCards.push({
    type: "device-companion-summary-card",
    name: "HomeAsset Companion 资产大盘",
    preview: true,
    description: "v1.5.1b16 支持资产搜索、状态筛选、净投入和陪伴天数排序、待办、管理员备份和只读恢复预检。",
  });
}
if (!window.customCards.some((card) => card.type === "device-companion-summary-narrow-card")) {
  window.customCards.push({
    type: "device-companion-summary-narrow-card",
    name: "HomeAsset Companion 窄版资产汇总",
    preview: true,
    description: "窄版支持资产搜索、分类明细、待办、逐行金额和可展开的投入明细。",
  });
}
