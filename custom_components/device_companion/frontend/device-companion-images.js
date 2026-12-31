/** Shared record-level image management; legacy card overrides remain explicit. */
const escape = value => String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const safeImage = value => /^(\/api\/device_companion\/image\/|\/local\/|https?:\/\/)/.test(String(value || "").trim()) ? String(value).trim() : "";
export const dcImageThumbnail = value => safeImage(value).replace(/((?:\/local\/device_companion|\/api\/device_companion\/image)\/dc_img_[0-9a-f]{32})_display\.webp(?=$|[?#])/, "$1_thumb.webp");
// Sign only our own exact paths. Never put a signature in state or configuration.
// Keep the identity through signing, network load, success and failure. A new
// element (including a page reload) or changed identity requests a fresh URL.
const pendingImages = new WeakMap();
export async function dcShowImage(img, value, hass) {
  const previous = pendingImages.get(img);
  if (previous?.value === value && previous?.session === hass?.connection &&
      previous?.user === hass?.user?.id) return;
  const request = {value, session:hass?.connection, user:hass?.user?.id};
  pendingImages.set(img, request);
  const match = /^(?:\/local\/device_companion|\/api\/device_companion\/image)\/(dc_img_[0-9a-f]{32}(?:_display|_thumb)?\.(?:webp|png|jpg))(?:[?#].*)?$/.exec(value);
  if (!match) {
    if (!value || value.startsWith("/api/")) img.removeAttribute("src");
    else if (img.getAttribute("src") !== value) img.src = value;
    return;
  }
  const path = "/api/device_companion/image/" + match[1];
  img.removeAttribute("src");
  try {
    const result = await hass.callWS({type:"auth/sign_path", path, expires:60});
    if (pendingImages.get(img) !== request) return;
    if (!result.path.startsWith(path + "?authSig=")) throw new Error();
    img.referrerPolicy = "no-referrer";
    img.src = result.path;
  } catch {
    if (pendingImages.get(img) === request) img.dispatchEvent(new Event("error"));
  }
}

let requestSequence = 0;
function imageRequestId() {
  const crypto = globalThis.crypto;
  if (typeof crypto?.randomUUID === "function") return crypto.randomUUID();
  // getRandomValues is available on LAN HTTP even when randomUUID is not.
  if (typeof crypto?.getRandomValues === "function") {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, value => value.toString(16).padStart(2,"0")).join("");
    return `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
  }
  // A deduplication key, never a credential or a server-side filename.
  const randomPart = () => Math.random().toString(36).slice(2).padEnd(13,"0");
  return `image-${Date.now().toString(36)}-${(++requestSequence).toString(36)}-${randomPart()}-${randomPart()}`;
}
const messages = {
  file_too_large:"图片不能超过 5 MB，请换一张较小的图片。", empty_file:"图片是空文件，请重新选择。",
  unsupported_image:"请选择 PNG、JPEG 或 WebP 图片。", invalid_image:"图片无法完整读取，请重新导出后再试。",
  image_too_large:"图片像素过大，请缩小到 3200 万像素以内。", animated_image:"暂不支持动图，请选静态图片。",
  invalid_target:"目标已不可用，请关闭后重新选择物品。", item_not_found:"目标项目已删除或改变，请重新打开。",
  request_conflict:"本次请求已改变，请取消草稿后重新选择。", admin_required:"只有管理员可以核对和暂存闲置图片。",
  image_changed:"图片已被其他操作更新，当前草稿没有覆盖它。请取消草稿、重新加载后再选图。",
  preview_expired:"清理预览已过期，请重新核对。", scan_incomplete:"引用核对不完整，暂不能移动图片。",
  image_in_use_or_changed:"图片已被引用或已改变，没有移动，请重新核对。", confirmation_required:"请先核对外部引用并勾选确认。",
  unsafe_path:"存储路径不符合安全要求，没有移动图片。", scan_failed:"暂时无法核对图片，请稍后重试。",
  save_failed:"尚未确认保存结果，草稿已保留，请重试确认。", cleanup_failed:"暂存操作未完成，请重新核对后重试。",
  invalid_request:"请求无法处理，请重新打开图片管理。",
};
export async function dcImageRequest(hass, path, {body, method = body ? "POST" : "GET"} = {}) {
  const loginError = () => new Error("登录已失效，当前草稿未保存。请重新登录后重试；如需刷新页面，刷新后需重新选择图片。");
  const headers = {};
  if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
  const controller = new AbortController();
  let onAbort;
  const aborted = new Promise((_,reject) => {
    onAbort = () => { const error = new Error("request deadline"); error.name = "AbortError"; reject(error); };
    controller.signal.addEventListener("abort",onAbort,{once:true});
  });
  const timeout = setTimeout(() => controller.abort(), 45000);
  try {
    const sending = (async () => {
      if (typeof hass?.fetchWithAuth === "function") {
        // HA refreshes expired access tokens, including Companion App auth.
        try { return await hass.fetchWithAuth(path, {method, headers, body, signal:controller.signal}); }
        catch (error) {
          if (error?.name === "AbortError" || error instanceof TypeError) throw error;
          throw loginError();
        }
      }
      // Compatibility with older HA hosts and isolated test fixtures.
      const auth = hass?.auth;
      if (auth?.expired) {
        if (typeof auth.refreshAccessToken !== "function") throw loginError();
        try { await auth.refreshAccessToken(); }
        catch (error) {
          if (error?.name === "AbortError" || error instanceof TypeError) throw error;
          throw loginError();
        }
      }
      if (controller.signal.aborted) throw Object.assign(new Error("request deadline"),{name:"AbortError"});
      const token = auth?.accessToken || auth?.data?.access_token;
      if (!token) throw loginError();
      headers.Authorization = `Bearer ${token}`;
      return fetch(path, {method, headers, body, signal:controller.signal});
    })();
    // Token refresh itself may not accept a signal; still release the UI on time.
    const response = await Promise.race([sending,aborted]);
    // HA may return a plain-text 401. Do not hide it behind a JSON error.
    if (response.status === 401) throw loginError();
    let result;
    try { result = await response.json(); } catch (error) {
      if (error?.name === "AbortError") throw error;
      throw new Error("服务器未返回有效结果，草稿已保留，请重试确认。");
    }
    if (!response.ok || (method === "POST" && result?.success !== true)) {
      const error = new Error(messages[result?.error] || "操作未完成，草稿已保留，请重试。"); error.code = result?.error; throw error;
    }
    return result;
  } catch (error) {
    if (error?.name === "AbortError" || error instanceof TypeError) throw new Error("网络中断或超时，结果尚未确认。请保持原草稿重试，不会重复上传绑定。");
    throw error;
  } finally { clearTimeout(timeout); controller.signal.removeEventListener("abort",onAbort); }
}

export class DcImageDraft {
  constructor(entityId, request) { this.entityId = entityId; this.request = request; this.busy = false; }
  stage(target, operation, fileOrUrl, revision) {
    if (this.busy) return false;
    if (operation === "upload") {
      if (!fileOrUrl?.size) throw new Error(messages.empty_file);
      if (fileOrUrl.size > 5 * 1024 * 1024) throw new Error(messages.file_too_large);
      if (fileOrUrl.type && !["image/png","image/jpeg","image/webp"].includes(fileOrUrl.type)) throw new Error(messages.unsupported_image);
    }
    this.pending = Object.freeze({entity_id:this.entityId, target, operation, fileOrUrl, expected_revision:revision, request_id:imageRequestId()});
    return true;
  }
  cancel() { if (!this.busy) this.pending = null; }
  async save() {
    if (this.busy || !this.pending) return null;
    const pending = this.pending;
    let body;
    if (pending.operation === "upload") {
      body = new FormData();
      for (const key of ["entity_id","target","request_id"]) body.append(key, pending[key]);
      if (pending.expected_revision) body.append("expected_revision",pending.expected_revision);
      body.append("file", pending.fileOrUrl);
    } else {
      body = {entity_id:pending.entity_id,target:pending.target,request_id:pending.request_id,operation:pending.operation,expected_revision:pending.expected_revision};
      if (pending.operation === "set_url") body.image_url = pending.fileOrUrl;
    }
    this.busy = true;
    try { const result = await this.request(body); this.pending = null; return result; }
    finally { this.busy = false; }
  }
}

const themeProperties = ["--card-background-color","--primary-background-color","--secondary-background-color","--primary-text-color","--secondary-text-color","--divider-color","--primary-color","--error-color","--ha-font-family","--dc-theme"];
class DeviceCompanionImageDialog extends HTMLElement {
  constructor() { super(); this.attachShadow({mode:"open"}); }
  get busy() { return !!(this.model?.busy || this._cleanupBusy); }
  syncTheme(owner = this.owner) {
    if (!owner?.isConnected) return;
    const theme = getComputedStyle(owner);
    for (const property of themeProperties) { const value = theme.getPropertyValue(property); if (value) this.style.setProperty(property,value); else this.style.removeProperty(property); }
    this.style.colorScheme = theme.colorScheme;
  }
  async open({hass, entityId, target = "main", owner, legacyImage = ""}) {
    this._hass = hass; this.owner = owner; this.legacyImage = safeImage(legacyImage);
    this.model = new DcImageDraft(entityId, body => dcImageRequest(hass, "/api/device_companion/images", {body}));
    this.syncTheme(owner);
    this.shadowRoot.innerHTML = `<style>
      :host{font-family:var(--ha-font-family,'Helvetica Neue',Arial,sans-serif);color:var(--primary-text-color,#4A4A4A)}
      *{box-sizing:border-box} [hidden]{display:none!important}
      dialog{color:inherit;background:var(--card-background-color,#FCFBF9);border:0;border-radius:24px;padding:0;width:min(560px,calc(100vw - 32px));max-height:calc(100dvh - 32px);box-shadow:0 12px 40px rgba(0,0,0,.22)}
      dialog::backdrop{background:rgba(0,0,0,.4)} header{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px 24px;border-bottom:1px solid var(--divider-color,#ddd)}
      header{position:sticky;top:0;background:inherit;z-index:2} h2{font-size:16px;margin:0;font-weight:700} .body{padding:20px 24px;overflow-wrap:anywhere} p{margin:8px 0 16px;line-height:1.6} .muted{color:var(--secondary-text-color,#666);font-size:14px}
      label{display:grid;gap:8px;margin-bottom:16px;font-size:16px} select{width:100%;min-width:0;background:var(--secondary-background-color,#EAE6DF);color:inherit;border:1px solid var(--divider-color,#ccc);border-radius:8px;padding:12px;font:inherit;font-size:16px}
      .preview{display:grid;place-items:center;min-height:176px;border-radius:16px;background:var(--secondary-background-color,#EAE6DF);margin-bottom:16px;overflow:hidden} .preview img{width:100%;height:200px;object-fit:contain} .preview ha-icon{--mdc-icon-size:48px;color:var(--dc-theme,var(--primary-color,#4A90E2))}
      button{font:inherit;font-size:14px;font-weight:600;min-height:44px;padding:10px 14px;background:transparent;color:inherit;border:1px solid var(--divider-color,#bbb);border-radius:8px;cursor:pointer} button:hover:not(:disabled){background:var(--secondary-background-color,#EAE6DF)} button:disabled{opacity:.55;cursor:default}
      button.primary{background:var(--secondary-background-color,#EAE6DF);color:inherit;border-color:var(--primary-color,#426da3);font-weight:700} button.close{padding:8px;border:0;font-size:14px}
      .actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center} .status{min-height:24px;line-height:1.6;margin:12px 0 0;font-size:14px} .error{color:var(--error-color,#b3261e)} .override{font-size:14px;line-height:1.6;margin-bottom:16px}
      details{margin-top:24px;padding-top:20px;border-top:1px solid var(--divider-color,#ddd)} summary{cursor:pointer;min-height:44px;display:list-item;font-size:14px;font-weight:600} .check{display:flex;gap:10px;align-items:flex-start;font-size:14px;line-height:1.6} input[type=checkbox]{width:20px;height:20px;flex-shrink:0;margin:0;accent-color:var(--primary-color,#426da3)}
      .candidate{display:flex;align-items:center;gap:12px;margin:12px 0}.candidate img{width:44px;height:44px;object-fit:contain;border-radius:8px}.candidate span{min-width:0;overflow-wrap:anywhere;font-size:13px} .trash{margin-top:16px;display:grid;gap:8px}
      :focus-visible{outline:3px solid var(--primary-color,#426da3);outline-offset:3px} ::selection{background:var(--primary-color,#426da3);color:var(--text-primary-color,#fff)} .body{scrollbar-color:var(--secondary-text-color,#737373) transparent;caret-color:var(--primary-color,#426da3)}
      @media(max-width:480px){dialog{width:calc(100vw - 16px);max-height:calc(100dvh - 16px);border-radius:20px}header{padding:16px}.body{padding:16px}.preview img{height:168px}}
    </style><dialog aria-labelledby="image-title"><header><h2 id="image-title">管理图片</h2><button type="button" class="close" id="close">关闭</button></header>
      <div class="body"><p id="record" class="muted"></p><label>应用到<select id="target" disabled></select></label>
        <p class="override" id="override" hidden>此卡片使用了旧的专属图片。这里修改物品默认图，不会覆盖专属图；要统一显示，请在卡片编辑器中选择“改用物品默认图”。</p>
        <div class="preview"><img id="preview" alt="当前图片" hidden><ha-icon id="placeholder" icon="mdi:image-outline"></ha-icon></div>
        <div class="actions"><input id="file" type="file" accept="image/png,image/jpeg,image/webp" hidden><button id="choose" type="button" disabled>选择图片</button><button id="remove" type="button" disabled>移除图片</button><button id="adopt" type="button" hidden>使用此卡片旧图</button></div>
        <p class="muted">PNG、JPEG、WebP，最大 5 MB。保存时自动缩图、校正方向并去除图片元数据。托管图片仅供 HA 登录用户或持有效临时链接的人访问，请勿转发。</p>
        <div class="actions"><button id="save" class="primary" type="button" hidden>确认保存</button><button id="cancel" type="button" hidden>取消草稿</button><button id="reload" type="button" hidden>重新加载</button><button id="discard" type="button" hidden>放弃草稿并关闭</button></div>
        <p id="status" class="status" role="status" aria-live="polite"></p>
        <details id="cleanup" hidden><summary>闲置图片与恢复</summary><p class="muted">只核对本插件生成且超过 24 小时的图片。不会自动删除。移到私有暂存区后可以恢复。</p><p id="cleanup-blocked" class="muted" role="status" hidden></p><button id="scan" type="button">核对图片引用</button><p id="cleanup-status" role="status" class="status" aria-live="polite"></p><div id="candidates"></div>
          <label class="check" id="confirmation" hidden><input id="confirm" type="checkbox"><span>我已核对仪表盘、动态模板、其他集成、外部及未保存卡片，没有使用选中的图片。确认移到暂存区，不永久删除。</span></label><button id="quarantine" type="button" hidden disabled>将所选图片移到暂存区</button><div id="trash" class="trash"></div>
        </details>
      </div></dialog>`;
    this.nodes = Object.fromEntries([...this.shadowRoot.querySelectorAll("[id]")].map(node => [node.id,node]));
    const n = this.nodes;
    n.close.onclick = () => this.close();
    n.discard.onclick = () => { if (!this.busy) this.close(true); };
    n.dialog = this.shadowRoot.querySelector("dialog");
    n.dialog.addEventListener("cancel", event => { event.preventDefault(); this.close(); });
    n.dialog.addEventListener("click", event => { if (event.target !== n.dialog) return; const box = n.dialog.getBoundingClientRect(); if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) this.close(); });
    n.dialog.addEventListener("close", () => this._finish());
    n.target.onchange = () => { this.message(""); this.render(); };
    n.choose.onclick = () => n.file.click();
    const stage = (operation,value) => this.model.stage(n.target.value,operation,value,this.targets?.find(item => item.key === n.target.value)?.revision);
    n.file.onchange = () => { const file = n.file.files?.[0]; if (!file) return; try { stage("upload",file); this.clearBlob(); this.blob = URL.createObjectURL(file); this.message("图片尚未保存，请确认预览。"); this.render(); } catch (error) { this.message(error.message,true); } finally { n.file.value = ""; } };
    n.remove.onclick = () => { stage("remove"); this.clearBlob(); this.message("确认移除后，将显示默认图标。原文件保留，不会删除。"); this.render(); };
    n.adopt.onclick = () => { stage("set_url",this.legacyImage); this.message("将旧图设为物品默认图。此卡片专属覆盖仍需在编辑器单独取消。"); this.render(); };
    n.cancel.onclick = () => { this.model.cancel(); this.clearBlob(); n.discard.hidden = true; this.message(""); this.render(); };
    n.save.onclick = () => this.save();
    n.reload.onclick = () => this.loadTargets(n.target.value || target);
    n.scan.onclick = () => this.scan();
    n.confirm.onchange = () => this.cleanupControls();
    n.quarantine.onclick = () => this.quarantine();
    n.cleanup.hidden = !hass.user?.is_admin;
    n.dialog.showModal();
    this.scrollRestore = [document.documentElement,document.body].map(element => ({element,value:element.style.getPropertyValue("overflow"),priority:element.style.getPropertyPriority("overflow")}));
    this.scrollRestore.forEach(({element}) => element.style.setProperty("overflow","hidden"));
    n.close.focus();
    await this.loadTargets(target);
  }
  async loadTargets(target = this.nodes.target.value) {
    if (this.model.pending) return false;
    this.message("正在读取图片…");
    this.nodes.reload.hidden = true;
    try {
      const result = await dcImageRequest(this._hass, `/api/device_companion/images?entity_id=${encodeURIComponent(this.model.entityId)}`);
      if (!Array.isArray(result.targets) || !result.targets.length) throw new Error("没有可用的图片目标，请关闭后重试。");
      this.targets = result.targets;
      this.nodes.record.textContent = `物品：${result.name || this.model.entityId}`;
      this.nodes.target.innerHTML = this.targets.map(item => `<option value="${escape(item.key)}">${escape(item.name)}</option>`).join("");
      this.nodes.target.value = this.targets.some(item => item.key === target) ? target : "main";
      this.message(""); this.render(); return true;
    } catch (error) { this.message(error.message,true); this.nodes.reload.hidden = false; return false; }
  }
  message(text, error = false) { this.nodes.status.textContent = text; this.nodes.status.classList.toggle("error",error); }
  clearBlob() { if (this.blob) URL.revokeObjectURL(this.blob); this.blob = null; }
  render() {
    const n = this.nodes, pending = this.model.pending, current = this.targets?.find(item => item.key === n.target.value);
    const image = pending?.operation === "remove" ? "" : this.blob || (pending?.operation === "set_url" ? this.legacyImage : safeImage(current?.image));
    const previous = pendingImages.get(n.preview);
    if (!previous || previous.value !== image || previous.session !== this._hass?.connection ||
        previous.user !== this._hass?.user?.id) {
      n.preview.hidden = !image; n.placeholder.hidden = !!image;
    }
    dcShowImage(n.preview, image, this._hass);
    if (image) { n.preview.alt = pending ? "尚未保存的图片预览" : "当前图片"; } else n.preview.removeAttribute("src");
    n.preview.onerror = () => { n.preview.hidden = true; n.placeholder.hidden = false; this.message("图片预览无法读取。可重新选图；如已选图，请确认格式后再保存。",true); };
    n.target.disabled = !!pending || this.busy || !current;
    n.choose.disabled = this.busy || !current;
    n.remove.disabled = this.busy || !current?.image || !!pending;
    n.save.hidden = n.cancel.hidden = !pending;
    n.save.disabled = n.cancel.disabled = this.busy;
    n.discard.disabled = this.busy;
    n.reload.disabled = this.busy || !!pending;
    n.save.textContent = this.busy ? "正在保存…" : pending?.operation === "remove" ? "确认移除图片" : "确认保存";
    n.override.hidden = !this.legacyImage || n.target.value !== "main";
    n.adopt.hidden = !this.legacyImage || n.target.value !== "main" || !!pending;
    n.adopt.disabled = this.busy;
    n.scan.disabled = this.busy || !!pending;
    this.cleanupControls();
  }
  async save() {
    if (this.busy || !this.model.pending) return;
    const target = this.model.pending.target;
    const saving = this.model.save(); this.render(); this.message("正在上传并保存到物品，请稍候…");
    try {
      const result = await saving;
      this.clearBlob(); this.nodes.discard.hidden = true;
      if (result.replayed) {
        const loaded = await this.loadTargets(target);
        this.message(loaded ? "这次操作已处理，没有重复绑定。当前图片已重新读取。" : "这次操作已处理，没有重复绑定。当前图片读取失败，请重新加载。",!loaded);
      } else {
        // Refresh the revision too, so the next replacement has a fresh precondition.
        const loaded = await this.loadTargets(target);
        if (!loaded) { const current = this.targets.find(item => item.key === target); if (current) { current.image = result.url; current.revision = result.revision; } }
        this.message(loaded ? "已保存到物品。卡片将在实体更新后显示；未设置专属覆盖的大小卡片使用同一默认图。" : "已保存到物品，但当前图片信息读取失败。再次修改前请重新加载。",!loaded);
      }
    } catch (error) { this.message(error.message,true); if (error.code === "image_changed") this.nodes.reload.hidden = false; }
    finally { this.render(); (this.model.pending ? this.nodes.save : this.nodes.choose).focus(); }
  }
  cleanupMessage(text, error = false) { this.nodes["cleanup-status"].textContent = text; this.nodes["cleanup-status"].classList.toggle("error",error); }
  cleanupControls() {
    const blocked = this.busy || !!this.model.pending;
    const n = this.nodes;
    n["cleanup-blocked"].hidden = !blocked;
    n["cleanup-blocked"].textContent = this.busy ? "正在处理，请等待结果后再暂存或恢复图片。" : "请先保存或取消图片草稿，再暂存或恢复闲置图片。";
    n.quarantine.disabled = blocked || !this.inventory?.can_clean || !n.confirm.checked || !n.candidates.querySelector("input:checked");
    n.confirm.disabled = blocked || !this.inventory?.can_clean;
    for (const input of n.candidates.querySelectorAll("input")) input.disabled = blocked || !this.inventory?.can_clean;
    for (const button of n.trash.querySelectorAll("button")) button.disabled = blocked;
  }
  async scan() {
    if (this.busy || this.model.pending) return;
    this._cleanupBusy = true; this.inventory = null; this.nodes.candidates.replaceChildren(); this.nodes.confirm.checked = false;
    this.nodes.confirmation.hidden = this.nodes.quarantine.hidden = true;
    this.render(); this.cleanupMessage("正在核对引用…");
    try {
      const result = await dcImageRequest(this._hass,"/api/device_companion/images/cleanup"); this.inventory = result;
      this.nodes.candidates.innerHTML = result.candidates.slice(0,100).map(item => `<label class="candidate"><input type="checkbox" value="${escape(item.name)}" ${result.can_clean ? "" : "disabled"}><img data-image="${escape(dcImageThumbnail(item.url))}" alt=""><span>${escape(item.name)} · ${Math.ceil(item.bytes / 1024)} KB</span></label>`).join("");
      for (const img of this.nodes.candidates.querySelectorAll("img")) dcShowImage(img, img.dataset.image, this._hass);
      this.nodes.candidates.onchange = () => this.cleanupControls();
      this.nodes.confirm.checked = false;
      this.nodes.confirmation.hidden = this.nodes.quarantine.hidden = !result.candidates.length || !result.can_clean;
      this.cleanupMessage([result.candidates.length ? `发现 ${result.candidates.length} 组疑似无引用图片。${result.candidates.length > 100 ? "每次最多显示与暂存 100 组。" : ""}` : "没有可暂存的闲置图片。", result.notice, ...(result.issues || [])].join(" "), !result.can_clean);
      this.nodes.trash.replaceChildren();
      for (const item of result.trash) {
        const button = document.createElement("button"); button.type = "button";
        button.textContent = `恢复暂存图片（${item.files.length} 个文件，${new Date(item.created * 1000).toLocaleDateString()}）`;
        button.onclick = () => this.restore(item.id); this.nodes.trash.appendChild(button);
      }
    } catch (error) { this.cleanupMessage(error.message,true); }
    finally { this._cleanupBusy = false; this.render(); this.cleanupControls(); }
  }
  async cleanupAction(body) {
    if (this.busy || this.model.pending) return;
    this._cleanupBusy = true; this.render(); this.cleanupControls();
    try { await dcImageRequest(this._hass,"/api/device_companion/images/cleanup",{body}); this._cleanupBusy = false; await this.scan(); }
    catch (error) { this.cleanupMessage(error.message,true); }
    finally { this._cleanupBusy = false; this.render(); }
  }
  quarantine() { return this.cleanupAction({operation:"quarantine",preview_id:this.inventory?.preview_id,filenames:[...this.nodes.candidates.querySelectorAll("input:checked")].map(input => input.value),confirm_external_references:this.nodes.confirm.checked}); }
  restore(id) { return this.cleanupAction({operation:"restore",quarantine_id:id}); }
  close(force = false) {
    if (!force && this.busy) { this.message("正在保存，请等待结果。",true); return; }
    if (!force && this.model.pending) { this.message("有尚未保存的图片，请保存、取消草稿或确认放弃。",true); this.nodes.discard.hidden = false; this.nodes.discard.focus(); return; }
    this.nodes?.dialog.close(); this._finish();
  }
  _finish() {
    if (this.finished) return; this.finished = true; this.clearBlob();
    this.scrollRestore?.forEach(({element,value,priority}) => value ? element.style.setProperty("overflow",value,priority) : element.style.removeProperty("overflow"));
    this.remove(); if (this.owner?.isConnected) this.owner.focus();
  }
  disconnectedCallback() { if (!this.finished) { this.nodes?.dialog.close(); this._finish(); } }
}
if (!customElements.get("device-companion-image-dialog")) customElements.define("device-companion-image-dialog",DeviceCompanionImageDialog);

export function dcOpenImageManager(options) {
  const dialog = document.createElement("device-companion-image-dialog");
  document.body.appendChild(dialog); dialog.open(options); return dialog;
}

export function dcImageEditorSection(owner, configChanged) {
  const section = document.createElement("section");
  section.innerHTML = `<style>.dc-images{margin-top:20px;font:inherit;color:var(--primary-text-color,#4A4A4A)}.dc-images p{font-size:14px;line-height:1.6}.dc-images button{font:inherit;min-height:44px;padding:10px 14px;border:1px solid var(--divider-color,#bbb);border-radius:8px;background:var(--card-background-color,#FCFBF9);color:inherit;cursor:pointer;margin:0 8px 8px 0}.dc-images button:focus-visible{outline:3px solid var(--primary-color,#426da3);outline-offset:3px}</style>
    <div class="dc-images"><button type="button" id="manage-images">管理物品与配件图片</button><p>图片保存到物品，大小卡片共享。先选择预览，再确认保存；无需保存此卡片即可生效。</p><div id="legacy-image" hidden><p>此卡片保留了旧的专属图片，优先于物品默认图。</p><button type="button" id="use-default-image">改用物品默认图</button><p>取消专属覆盖后，还需保存 HA 卡片配置。不会删除原图片。</p></div></div>`;
  section.querySelector("#manage-images").onclick = event => {
    if (!owner._config?.entity || !owner._hass) return;
    owner._imageDialog?.close();
    if (owner._imageDialog?.isConnected) return;
    owner._imageDialog = dcOpenImageManager({hass:owner._hass,entityId:owner._config.entity,owner:event.currentTarget,legacyImage:owner._config.image});
  };
  section.querySelector("#use-default-image").onclick = () => { const config = {...owner._config}; delete config.image; configChanged(config); };
  section.update = () => { section.querySelector("#manage-images").disabled = !owner._config?.entity; section.querySelector("#legacy-image").hidden = !owner._config?.image; };
  return section;
}
