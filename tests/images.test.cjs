const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname,'../custom_components/device_companion/frontend/device-companion-images.js'),'utf8');
function runtime(extra={}) {
  const context=vm.createContext({HTMLElement:class{},customElements:{get:()=>true},FormData,crypto:require('node:crypto').webcrypto,
    AbortController,setTimeout,clearTimeout,TypeError,...extra});
  vm.runInContext(source.replace(/^export /gm,'')+'\nthis.api={DcImageDraft,dcImageRequest,dcImageThumbnail,dcShowImage,DeviceCompanionImageDialog};',context);
  return context.api;
}
const api=runtime();
const file=()=>new Blob(['a synthetic PNG payload'],{type:'image/png'});
test('thumbnail URLs only derive from the new paired format, legacy images stay untouched',()=>{
  const stem='/local/device_companion/dc_img_'+'a'.repeat(32);
  assert.equal(api.dcImageThumbnail(stem+'_display.webp?v=2'),stem+'_thumb.webp?v=2');
  assert.equal(api.dcImageThumbnail(stem+'.webp'),stem+'.webp');
  assert.equal(api.dcImageThumbnail('https://example.com/picture_display.webp'),'https://example.com/picture_display.webp');
  assert.equal(api.dcImageThumbnail('javascript:alert(1)'),'');
});
test('choosing an image is only a draft; target and entity are frozen before any await',async()=>{
  const calls=[]; let finish;
  const draft=new api.DcImageDraft('sensor.a',body=>{calls.push(body);return new Promise(resolve=>finish=resolve);});
  draft.stage('accessory:case','upload',file());
  assert.equal(calls.length,0);
  const pending=draft.pending; const saving=draft.save();
  draft.entityId='sensor.b';
  assert.equal(draft.stage('accessory:wrong','upload',file()),false);
  draft.cancel(); assert.equal(draft.pending,pending); assert.equal(await draft.save(),null);
  assert.equal(calls[0].get('entity_id'),'sensor.a'); assert.equal(calls[0].get('target'),'accessory:case');
  finish({success:true,url:'/local/new.webp'}); await saving;
  assert.equal(draft.pending,null); assert.equal(draft.busy,false);
});
test('a rejected binding never clears the draft and retry keeps the same request ID and bytes',async()=>{
  const calls=[]; let reject=true;
  const draft=new api.DcImageDraft('sensor.a',async body=>{calls.push(body);if(reject)throw Error('binding failed');return {success:true};});
  draft.stage('main','upload',file()); const pending=draft.pending;
  await assert.rejects(draft.save(),/binding failed/);
  assert.equal(draft.pending,pending); assert.equal(draft.busy,false);
  reject=false; await draft.save();
  assert.equal(calls[0].get('request_id'),calls[1].get('request_id'));
  assert.equal(await calls[0].get('file').text(),await calls[1].get('file').text());
});
test('the version precondition is part of the immutable upload and removal intent',async()=>{
  const calls=[];const draft=new api.DcImageDraft('sensor.a',async body=>{calls.push(body);return {success:true};});
  const revision='a'.repeat(64);draft.stage('main','upload',file(),revision);await draft.save();
  assert.equal(calls[0].get('expected_revision'),revision);
  draft.stage('accessory:case','remove',undefined,revision);await draft.save();
  assert.equal(calls[1].expected_revision,revision);
});
test('closing is blocked during saving and an unsaved draft asks for a separate discard action',()=>{
  const dialog=Object.create(api.DeviceCompanionImageDialog.prototype);let closed=0,focused=0;
  dialog.model={busy:true,pending:{}};
  dialog.nodes={status:{textContent:'',classList:{toggle(){}}},dialog:{close(){closed++;}},discard:{hidden:true,focus(){focused++;}}};
  dialog.close();assert.equal(closed,0);assert.match(dialog.nodes.status.textContent,/正在保存/);
  dialog.model.busy=false;dialog.close();assert.equal(closed,0);assert.equal(dialog.nodes.discard.hidden,false);assert.equal(focused,1);
});
test('image drafts and busy actions disable cleanup and restore; cancel/save recomputes controls',()=>{
  const dialog=Object.create(api.DeviceCompanionImageDialog.prototype);
  const candidate={},restore={};
  dialog.model={busy:false,pending:{}};dialog.inventory={can_clean:true};
  dialog.nodes={'cleanup-blocked':{},quarantine:{},confirm:{checked:true},
    candidates:{querySelector:()=>candidate,querySelectorAll:()=>[candidate]},trash:{querySelectorAll:()=>[restore]}};
  dialog.cleanupControls();
  assert.equal(dialog.nodes.quarantine.disabled,true);assert.equal(restore.disabled,true);assert.equal(candidate.disabled,true);
  assert.equal(dialog.nodes['cleanup-blocked'].hidden,false);assert.match(dialog.nodes['cleanup-blocked'].textContent,/先保存或取消图片草稿/);
  dialog.model.pending=null;dialog.cleanupControls();
  assert.equal(dialog.nodes.quarantine.disabled,false);assert.equal(restore.disabled,false);assert.equal(candidate.disabled,false);
  assert.equal(dialog.nodes['cleanup-blocked'].hidden,true);
  dialog.model.busy=true;dialog.cleanupControls();
  assert.equal(dialog.nodes.quarantine.disabled,true);assert.equal(restore.disabled,true);assert.match(dialog.nodes['cleanup-blocked'].textContent,/正在处理/);
});
test('cancel is read-only; replacement generates a new ID; removals require explicit save',async()=>{
  const calls=[]; const draft=new api.DcImageDraft('sensor.a',async body=>{calls.push(body);return {success:true};});
  draft.stage('main','upload',file()); const previous=draft.pending.request_id; draft.cancel();
  assert.equal(calls.length,0);
  draft.stage('main','remove'); assert.notEqual(draft.pending.request_id,previous); assert.equal(calls.length,0);
  await draft.save(); assert.equal(calls[0].operation,'remove'); assert.equal(calls[0].target,'main');
});
test('invalid file selections preserve an existing valid draft',()=>{
  const draft=new api.DcImageDraft('sensor.a',()=>{}); draft.stage('main','upload',file()); const before=draft.pending;
  for(const value of [{size:0,type:'image/png'},{size:5*1024*1024+1,type:'image/png'},{size:20,type:'image/gif'}]) assert.throws(()=>draft.stage('main','upload',value));
  assert.equal(draft.pending,before);
});
test('HTTP success without committed binding is still a retryable failure',async()=>{
  const local=runtime({fetch:async()=>({ok:true,status:200,json:async()=>({success:false,error:'save_failed'})})});
  await assert.rejects(local.dcImageRequest({auth:{accessToken:'fixture'}},'/api/device_companion/images',{body:{operation:'remove'}}),/尚未确认保存结果/);
});
test('auth failure, corrupt JSON and timeout explain recovery without leaking server detail',async()=>{
  await assert.rejects(api.dcImageRequest({},'/test'),/登录已失效/);
  const auth=runtime({fetch:async()=>({ok:false,status:401,json:async()=>({})})});
  await assert.rejects(auth.dcImageRequest({auth:{accessToken:'fixture'}},'/test'),/登录已失效/);
  const bad=runtime({fetch:async()=>({ok:true,status:200,json:async()=>{throw Error('secret internal detail');}})});
  await assert.rejects(bad.dcImageRequest({auth:{accessToken:'fixture'}},'/test'),/未返回有效结果/);
  const timeout=runtime({fetch:async()=>{throw Object.assign(Error('timeout'),{name:'AbortError'});}});
  await assert.rejects(timeout.dcImageRequest({auth:{accessToken:'fixture'}},'/test'),/保持原草稿重试/);
});
test('legacy card overrides are only cleared by an explicit card-config action',()=>{
  assert.ok(source.includes('delete config.image; configChanged(config)'));
  assert.ok(!source.includes('callService('));
  assert.ok(source.includes('移到暂存区，不永久删除'));
  assert.ok(source.includes('this.model.pending') && source.includes('放弃草稿并关闭'));
});

test('HTTP image drafts work without randomUUID and keep a stable id across retries',async()=>{
  const local=runtime({crypto:{getRandomValues:require('node:crypto').webcrypto.getRandomValues.bind(require('node:crypto').webcrypto)}});
  const calls=[];
  const draft=new local.DcImageDraft('sensor.http',async body=>{calls.push(body);if(calls.length===1)throw Error('retry');return {success:true};});
  draft.stage('main','upload',file());
  const first=draft.pending.request_id;
  assert.match(first,/^[a-zA-Z0-9-]{16,100}$/);
  await assert.rejects(draft.save(),/retry/);await draft.save();
  assert.equal(calls[0].get('request_id'),calls[1].get('request_id'));
  draft.stage('main','remove');assert.notEqual(draft.pending.request_id,first);
});

test('older WebViews without crypto still create distinct non-authentication request ids',()=>{
  const local=runtime({crypto:undefined,Date:{now:()=>1000},Math:{random:()=>0.5}});
  const ids=new Set();
  const draft=new local.DcImageDraft('sensor.http',()=>{});
  for(let n=0;n<50;n++){draft.stage('main','remove');ids.add(draft.pending.request_id);}
  assert.equal(ids.size,50);
  for(const id of ids)assert.match(id,/^[a-zA-Z0-9-]{16,100}$/);
});

test('image requests use HA authenticated fetch for expired-token refresh and multipart',async()=>{
  let received;let refreshed=0;
  const local=runtime({fetch:async()=>{throw Error('must not bypass HA fetch');}});
  const hass={auth:{expired:true},async fetchWithAuth(path,options){
    assert.equal(this,hass);refreshed++;received={path,options};
    return {ok:true,status:200,json:async()=>({success:true})};
  }};
  const body=new FormData();body.append('file',file());
  await local.dcImageRequest(hass,'/api/device_companion/images',{body});
  assert.equal(refreshed,1);assert.equal(received.options.body,body);
  assert.equal(received.options.headers['Content-Type'],undefined);
  assert.ok(received.options.signal instanceof AbortSignal);
});

test('401 without JSON is an auth error and does not discard an upload draft',async()=>{
  const local=runtime({fetch:async()=>({ok:false,status:401,json:async()=>{throw Error('private server response');}})});
  const draft=new local.DcImageDraft('sensor.http',body=>local.dcImageRequest({auth:{accessToken:'fixture'}},'/test',{body}));
  draft.stage('main','upload',file());const pending=draft.pending;
  await assert.rejects(draft.save(),error=>/登录已失效/.test(error.message)&&!error.message.includes('服务器未返回'));
  assert.equal(draft.pending,pending);
});

test('fallback auth refreshes before sending and refresh failures never expose credentials',async()=>{
  const calls=[];
  const local=runtime({fetch:async(path,options)=>{calls.push(options);return {ok:true,status:200,json:async()=>({})};}});
  const auth={expired:true,accessToken:'expired fixture',async refreshAccessToken(){this.accessToken='fresh fixture';this.expired=false;}};
  await local.dcImageRequest({auth},'/test');
  assert.equal(calls[0].headers.Authorization,'Bearer fresh fixture');
  const broken={expired:true,accessToken:'secret token',refreshAccessToken:async()=>{throw Error('secret token');}};
  await assert.rejects(local.dcImageRequest({auth:broken},'/test'),error=>/登录已失效/.test(error.message)&&!error.message.includes('secret'));
  assert.equal(calls.length,1);
});

test('HA authentication errors are sanitized without bypassing authenticated fetch',async()=>{
  let rawCalls=0;
  const local=runtime({fetch:async()=>{rawCalls++;}});
  const hass={fetchWithAuth:async()=>{throw Error('private authentication detail');}};
  await assert.rejects(local.dcImageRequest(hass,'/test'),error=>/登录已失效/.test(error.message)&&!error.message.includes('private'));
  assert.equal(rawCalls,0);
});

test('the existing deadline also bounds an authenticated helper stuck refreshing tokens',async()=>{
  let abort;let cleared=0;
  const local=runtime({setTimeout:fn=>{abort=fn;return 7;},clearTimeout:id=>{assert.equal(id,7);cleared++;}});
  const result=local.dcImageRequest({fetchWithAuth:()=>new Promise(()=>{})},'/test').then(()=> 'success',error=>error.message);
  abort();
  let deadline;
  try {
    const message=await Promise.race([result,new Promise(resolve=>{deadline=setTimeout(()=>resolve('still waiting'),100);})]);
    assert.match(message,/网络中断或超时/);
    assert.equal(cleared,1);
  } finally {clearTimeout(deadline);}
});

test('only exact managed paths are signed and a late reply cannot replace a newer image', async()=>{
  const {dcShowImage}=runtime({Event});
  const calls=[];
  const hass={callWS:message=>new Promise(resolve=>calls.push({message,resolve}))};
  const img={removeAttribute(){this.src='';},getAttribute(){return this.src;},dispatchEvent(){throw Error('unexpected error');}};
  const name='dc_img_'+'b'.repeat(32)+'_thumb.webp';
  const first=dcShowImage(img,'/local/device_companion/'+name+'?v=1',hass);
  const path='/api/device_companion/image/'+name;
  assert.equal(calls[0].message.path,path);
  assert.equal(calls[0].message.expires,60);
  await dcShowImage(img,'/api/device_companion/image/../other',hass);
  calls[0].resolve({path:path+'?authSig=synthetic'});
  await first;
  assert.equal(img.src,'');
  assert.equal(calls.length,1);
  await dcShowImage(img,'https://example.invalid/manual.png',hass);
  assert.equal(img.src,'https://example.invalid/manual.png');
  assert.equal(calls.length,1);
});

test('one image request per path, connection and user, including failure and in-flight updates', async () => {
  const local = runtime({Event});
  let count = 0, errors = 0, clears = 0;
  const img = {removeAttribute(){ clears++; }, dispatchEvent(){ errors++; }};
  const path = '/api/device_companion/image/dc_img_' + 'c'.repeat(32) + '.png';
  const other = path.replace('ccc','ddd');
  let done;
  const hass = {connection:{}, user:{id:'a'}, callWS:({path}) => {
    count++;
    return new Promise(resolve => { done = () => resolve({path:path+'?authSig=fixture'}); });
  }};
  const run = (value=path, ctx=hass) => local.dcShowImage(img, value, ctx);
  const first = run();
  for (let n=0;n<20;n++) await run(path,{...hass});
  assert.deepEqual([count,clears],[1,1]);
  done(); await first;
  for (let n=0;n<20;n++) await run();
  assert.deepEqual([count,clears],[1,1]);
  img.dispatchEvent(new Event('error'));
  await run();
  assert.equal(count,1);
  const next=run(other); done(); await next;
  assert.equal(img.src,other+'?authSig=fixture');
  const reconnect={...hass,connection:{}};
  const third=run(other,reconnect); done(); await third;
  const changed={...reconnect,user:{id:'b'},callWS:async()=>{count++;throw Error('fixture');}};
  for(let n=0;n<20;n++) await run(other,changed);
  assert.deepEqual([count,clears,errors],[4,4,2]);
});
