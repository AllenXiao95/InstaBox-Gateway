"use strict";
// Mutations are reviewed separately from selection and always use the captured account.
const computePath = "/api/admin/compute/";
const computeNames = {create:"创建实例", configure:"调整配置", start:"启动", suspend:"暂停", stop:"停止",
  cancel:"退出队列", fork:"创建副本", snapshot:"保存快照", catalog:"队列与快照"};
const readCompute = (action, accountId, params={}) => api(computePath + action + "?" + new URLSearchParams({accountId,...params}));
const form = $("compute-form"), area = $("compute-fields"), accountSelect = $("compute-account");
let intent, revision = 0;
function describeMachine(list,m) {
  const spec = m.spec || {};
  const rows = [
    ["配置", [deviceName(m),sizeLabel(spec)].filter(Boolean).join(" · ")],
    ["模板", [m.template?.id,m.template?.version].filter(Boolean).join(" @ ")],
    ["系统盘", spec.rootDiskGiB && spec.rootDiskGiB+" GiB"], ["/data",spec.persistentDiskGiB && spec.persistentDiskGiB+" GiB"],
    ["空闲暂停", m.autoSuspendAfterSeconds ? m.autoSuspendAfterSeconds/60+" min" : m.autoSuspendAfterSeconds !== undefined && translate("关闭")],
    ["运行上限",m.maxRunMinutes === -1 ? translate("无限制") : m.maxRunMinutes != null && m.maxRunMinutes+" min"],
    ["队列", m.queue && [m.queue.id,m.queue.state,m.queue.expiresAt && date(m.queue.expiresAt)].filter(Boolean).join(" · ")],
    ["冷却结束",m.cooldownUntil && date(m.cooldownUntil)], ["租期至",m.lease?.chargeUntil && date(m.lease.chargeUntil)],
    ["出站网络",m.networkPolicy?.outbound], ["内存不足终止次数",m.oomKills]
  ];
  for (const [label,value] of rows) if (value) list.append(pair(translate(label), value));
}
function machineActions(item,block,why) {
  const m = item.machine, kind = hardware(m), aid = item.row.accountId;
  const add = action => block.append(button(translate(computeNames[action]), () => openCompute(action, item), action==="stop" ? "danger" : "secondary"));
  if (m.operationId) block.append(button(translate("查询原操作"), () => {
    $("machine-dialog").close();
    return checkOperation(aid,m.operationId);
  }));
  if (why) return;
  if (m.queue?.id) {
    if (kind==="macOS" && m.queue.state==="offered") add("start");
    add("cancel"); return;
  }
  add("configure");
  if (m.state === "running") {
    if (m.suspendable !== false && kind !== "macOS" && !["rtx4090","rtx5090","h100"].includes(m.spec?.gpuType)) add("suspend");
    add("stop");
  }
  if (m.state === "stopped") add("start");
  if (["running","stopped"].includes(m.state)) {
    if (kind !== "GPU" || m.state === "stopped") add("snapshot");
    if (kind !== "GPU") add("fork");
  }
}
function showResult(r) {
  const failed = r.state === "failed";
  const done = ["succeeded","ready","cancelled"].includes(r.state);
  notice(join(translate(failed ? "操作失败" : done ? "操作完成" : "请求已受理"), " · ",
    [r.id,r.machineId,r.state,r.error?.code].filter(Boolean).join(" · ")), failed ? "" : done ? "success" : "info");
}
async function checkOperation(accountId,operationId) {
  showResult(await readCompute("operation",accountId,{operationId}));
  await Promise.all([loadInventory(accountId),loadRequests()]);
}
function openCompute(action, item=null, snapshot=null) {
  const active = state.accounts.filter(a => a.enabled);
  if (!active.length) { go("accounts"); return; }
  $("machine-dialog").close();
  const aid = item?.row.accountId || (snapshot && accountSelect.value) || $("account-filter").value;
  intent = {action, machine:item?.machine, snapshot};
  accountSelect.replaceChildren(...active.map(a => new Option(a.alias+" · "+a.id.slice(-6),a.id)));
  if (active.some(a=>a.id===aid)) accountSelect.value=aid;
  else if (item || snapshot) { notice(translate("原账号未启用或已移除")); return; }
  accountSelect.disabled = !!(item || snapshot);
  setText($("compute-title"), translate(computeNames[action]));
  openDialog("compute-dialog");
  loadCompute();
}
function field(parent,label,key,attrs={},choices) {
  const box=el("label"), input=Object.assign(el(choices ? "select" : "input"),{name:key},attrs);
  if (choices) for (const [value,caption] of choices) input.add(new Option(String(caption),value));
  if (attrs.type==="checkbox") { box.className="check"; box.append(input,el("span",translate(label))); }
  else box.append(el("span",translate(label)),input);
  parent.append(box);
  return input;
}
const hint=(node,text)=>node.append(el("p",translate(text),"hint"));
async function catalog(action,aid,page,version) {
  const result = await readCompute(action,aid,{...(page ? {cursor:page} : {}), ...(action==="queue" ? {state:"all"} : {})});
  if (revision !== version) return;
  const list=el("div",undefined,"stack");
  if (!result[action].length) hint(list,"暂无记录");
  for (const row of result[action]) {
    const line=el("div",undefined,"resource-row");
    line.append(nameBlock(row.name || row.machineId || row.id,[row.id,row.state,row.position && "#"+row.position,row.gpuType].filter(Boolean).join(" · ")));
    if (action==="snapshots" && ["ready","available","succeeded"].includes(row.state))
      line.append(button(translate("从快照创建"),()=>openCompute("create",null,row)));
    list.append(line);
  }
  if (result.nextCursor) list.append(button(translate("下一页"),()=>catalog(action,aid,result.nextCursor,version)));
  area.lastChild.replaceWith(list);
}
async function loadCompute() {
  const version=++revision, accountId=accountSelect.value;
  const {action,machine:m,snapshot}=intent;
  const submit=$("compute-submit");
  area.oninput=area.onchange=intent.quote=null;
  submit.hidden=true;
  area.replaceChildren();
  feedback("compute-feedback",translate("读取中…"),"info");
  try {
    if (action==="catalog") {
      const view=async key=>{
        const n=++revision;
        try { await catalog(key,accountId,null,n); if (n===revision) feedback("compute-feedback",""); }
        catch (e) { if(n===revision)feedback("compute-feedback",message(e)); }
      };
      area.append(actions(button(translate("GPU 队列"),()=>view("queue")),button(translate("快照"),()=>view("snapshots"))),el("div"));
      return view("queue");
    }
    if (m) area.append(nameBlock(m.name || m.id, m.id+" · "+deviceName(m)+" · "+sizeLabel(m.spec)));
    if (snapshot) area.append(nameBlock(snapshot.name,snapshot.id+" · "+sizeLabel(snapshot.spec)));
    if (["create","configure","fork","snapshot"].includes(action))
      field(area,"名称","name",{placeholder:m && action==="configure" ? m.name || m.id : "dev-box", required:action==="snapshot", pattern:"[A-Za-z0-9][A-Za-z0-9\\-]{0,62}",maxLength:63});
    if (action==="snapshot" && hardware(m)!=="GPU") field(area,"仅快照系统盘","rootOnly",{type:"checkbox"});
    const [plans,library] = await Promise.all([
      ["create","configure"].includes(action) ? api("/api/v1/specs?accountId="+encodeURIComponent(accountId)) : {},
      action==="create" ? readCompute("templates",accountId) : {templates:[]}
    ]);
    if (version!==revision) return;
    const templates=library.templates.filter(t=>t.latest!==false && t.creatable!==false && !t.hidden);
    const model = action==="create" && !snapshot ? field(area,"模板","templateId",{},[
      ["",translate("平台默认")],...templates.map(t=>[t.id,t.name && t.name!==t.id ? t.name+" · "+t.id : t.id])
    ]) : null;
    const options=el("div",undefined,"stack");
    area.append(options);
    const source=m || snapshot || {};
    const templateForSelection=()=>templates.find(t=>t.id===(model?.value || source.template?.id)) || source.template || {};
    const render=()=>{
      options.replaceChildren();
      const template=templateForSelection();
      const mac=template.id==="macos", gpu=hardware(source)==="GPU" || template.gpu || template.id?.startsWith("gpu") || template.gpuTypes?.length;
      if (action==="create" && gpu) {
        const choices=new Map();
        for (const card of template.gpuTypes?.length ? template.gpuTypes : library.gpuTypes || []) {
          if (snapshot && card.type!==source.spec?.gpuType) continue;
          const counts=card.counts?.length ? card.counts : [1,2,4].filter(n=>n<=(card.maxPerMachine||1));
          for (const n of counts) choices.set(card.type+(n===1?"":":"+n),
            n+" × "+(card.model || card.type.toUpperCase())+(card.memGiB ? " · "+card.memGiB+" GiB" : ""));
        }
        if (choices.size) field(options,"GPU","gpu",{required:true},[...choices]);
        else field(options,"GPU","gpu",{placeholder:"l4:2",required:!snapshot});
      }
      if (action==="create" || action==="configure") {
        if (!mac && !gpu && !snapshot?.sizeLocked) {
          const sizes=template.sizes?.length ? template.sizes : plans.allowedSpecs;
          const cpu=sizes.filter(s=>s.vcpus && s.memMiB && !s.gpus &&
            (template.ownSize || !plans.allowedSpecs.length || plans.allowedSpecs.some(a=>a.vcpus===s.vcpus && a.memMiB===s.memMiB)));
          if (cpu.length) {
            const size=field(options,"CPU / RAM","size",{},[["",translate(m?"保持当前配置":"平台默认")],...cpu.map(s=>[s.vcpus+"/"+s.memMiB,sizeLabel(s)])]);
            if (m?.state==="running") {
              const apply=field(options,"调整方式","apply",{},[["",translate("平台默认")],["live",translate("在线调整")],["move",translate("迁移")],["restart",translate("重启")]]);
              size.onchange=()=>apply.disabled=!size.value;
              size.onchange();
            }
          }
        }
        if (action==="configure") for (const [name,label] of [["persistentDiskGiB","/data (GiB)"],["rootDiskGiB","系统盘 (GiB)"]]) {
          const current=m.spec?.[name];
          field(options,label,name,{type:"number",min:current||1,max:1024,placeholder:String(current||"")});
        }
        const choices=new Set(plans.idleChoicesSeconds || []);
        if (plans.alwaysOnAllowed || plans.org?.alwaysOnAllowed) choices.add(0);
        if (choices.size && !mac && !plans.fixedAutoSuspendSeconds) field(options,"空闲暂停","autoSuspendAfterSeconds",{},[
          ["",translate(m?"保持当前配置":"平台默认")],...[...choices].map(n=>[n,n ? n/60+" min" : translate("关闭")])
        ]);
        field(options,"运行上限（分钟，-1 为无限制）","maxRunMinutes",{type:"number",min:-1,max:2147483647,placeholder:String(m?.maxRunMinutes??"")});
        if (plans.networkPolicy && !gpu && !mac && !template.id?.startsWith("windows")) {
          const mode=field(options,"出站网络","outbound",{},[["",translate(m?"保持当前配置":"平台默认")],["restricted",translate("仅允许指定目标")],["open",translate("不限制")]]);
          const rules=el("div",undefined,"stack");
          field(rules,"域名","allowDomains",{value:(m?.networkPolicy?.allowDomains||[]).join(", ")});
          field(rules,"CIDR","allowCidrs",{value:(m?.networkPolicy?.allowCidrs||[]).join(", ")});
          hint(rules,"用逗号分隔。两项均留空将禁止所有出站连接。");
          options.append(rules);
          mode.onchange=()=>rules.hidden=mode.value!=="restricted";
          mode.onchange();
        }
      }
      if (["create","start"].includes(action) && (mac || gpu) && m?.queue?.state!=="offered") {
        field(options,"无容量时排队（分钟，留空不排队）","wait",{type:"number",min:1,max:mac?10080:1440,placeholder:"60"});
      }
      if (mac && ["create","start","fork"].includes(action)) {
        field(options,"我同意 macOS 至少计费 24 小时","acceptMinimumLease",{type:"checkbox",required:true});
      }
    };
    if (model) model.onchange=render;
    render();
    if (action==="configure") hint(area,"只填写需要更改的项。调整磁盘或规格可能重启机器。");
    if (["create","configure","fork","start"].includes(action))
      intent.quote=billing.preview(area,accountId,action,source,templateForSelection,plans.org?.tier,()=>selectedOptions(action,m,snapshot));
    submit.hidden=false;
    feedback("compute-feedback","");
  } catch (error) { if(version===revision) feedback("compute-feedback",message(error)); }
}
function selectedOptions(action,m,snapshot) {
  const options={}, values=Object.fromEntries(new FormData(form));
  for (const [name,value] of Object.entries(values)) {
    if (!value) continue;
    if (["allowDomains","allowCidrs"].includes(name)) continue;
    if (name==="size") [options.vcpus,options.memMiB]=value.split("/").map(Number);
    else if (name==="wait") options.queue={maxWaitSeconds:Number(value)*60};
    else if (name==="outbound") {
      options.networkPolicy={outbound:value};
      if (value==="restricted") for(const k of ["allowDomains","allowCidrs"])
        options.networkPolicy[k]=values[k].split(/[,\s]+/).filter(Boolean);
    } else {
      const type=form.elements.namedItem(name).type;
      options[name]=type==="checkbox" ? true : type==="number" || name==="autoSuspendAfterSeconds" ? Number(value) : value;
    }
  }
  if (snapshot) options.snapshotId=snapshot.id;
  if (action==="cancel") options.queueId=m.queue.id;
  return options;
}
form.onsubmit=event=>{
  event.preventDefault();
  if (!intent || $("compute-submit").hidden) return;
  const {action,machine,snapshot}=intent, accountId=accountSelect.value;
  const options=selectedOptions(action,machine,snapshot);
  if (action==="configure" && !Object.keys(options).length) { feedback("compute-feedback",translate("请先更改配置。")); return; }
  const body={accountId,confirm:true,options,...(machine ? {machineId:machine.id} : {})};
  const fingerprint=JSON.stringify(body);
  if (intent.fingerprint!==fingerprint) { intent.fingerprint=fingerprint; intent.key=crypto.randomUUID(); }
  const key=intent.key, title=translate(computeNames[action]);
  const warning={fork:"副本可能继承源机配置及磁盘上的敏感数据，并产生费用。",stop:"停止后运行中的进程将结束。",suspend:"暂停会中断当前连接。",cancel:"取消创建排队可能移除尚未启动的实例。",snapshot:"快照可能包含磁盘上的敏感数据。"};
  confirmAction(title,[alias(accountId)+" / "+(machine?.id || accountId),
    translate(warning[action] || "此操作可能产生费用或中断运行中的进程。"),
    ...(intent.quote ? [intent.quote()] : []),
    ...(Object.keys(options).length ? [JSON.stringify(options,null,2)] : [])], async()=>{
      const result=await api(computePath+action,"POST",body,{"Idempotency-Key":key});
      $("compute-dialog").close();
      showResult(result);
      await Promise.all([loadInventory(accountId),loadRequests()]);
    },title,["stop","cancel"].includes(action));
};
$("compute-dialog").addEventListener("close",()=>{ revision++; intent=null; area.replaceChildren(); accountSelect.replaceChildren(); });
accountSelect.onchange=loadCompute;
$("catalog").onclick=()=>openCompute("catalog");
$("new-machine").onclick=()=>openCompute("create");
