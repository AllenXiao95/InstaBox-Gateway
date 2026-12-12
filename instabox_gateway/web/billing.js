"use strict";
const billing = (() => {
  const picker=$("billing-account"), bill=$("bill"), refresh=$("refresh-billing");
  let version=0, preferred="";
  const number=v=>typeof v==="number" || typeof v==="string" && v.trim() ? Number(v) : NaN;
  const fmt=(v,usd=true)=>Number.isFinite(number(v)) ? new Intl.NumberFormat("en-US", {
    style:usd?"currency":"decimal",currency:"USD",maximumFractionDigits:usd?5:2
  }).format(number(v)) : "—";
  const read=(accountId,options)=>api("/api/admin/usage"+(options?"/machines":"")+"?"+new URLSearchParams({accountId,...options}));

  // Public list prices, 2026-12-12. https://instabox.sh/docs/account/pricing
  // Each card has a unit rate and a default CPU + RAM footprint. Never use these to populate a ledger.
  const cards={l4:[.64,11,36],h100:[3,44,224],pro6000:[2.69,44,144],a100:[2.09,11,70],
    rtx5090:[.99,14,24],rtx4090:[.59,12,24],t4:[.49,7,24]};
  function quote(machine,options={},tier,template=machine.template || {}) {
    if (machine.free===true || tier==="free" && !(options.gpu || template.gpu || template.id==="macos" || machine.spec?.gpus))
      return translate("免费套餐 · 无运行费");
    if (template.id==="macos") {
      const lease=template.minimumLease || {}, rate=number(lease.hourUSD ?? machine.lease?.hourUSD ?? .5);
      return translate("Mac 租用 {rate}/小时 · 新租约至少 {hours} 小时，最低 {min}",{
        rate:fmt(rate),hours:lease.hours || 24,min:fmt(lease.minimumUSD ?? rate*(lease.hours || 24))});
    }
    const s=machine.spec || template.defaultSpec || {};
    let cpu=options.vcpus ?? s.vcpus, ram=(options.memMiB ?? s.memMiB)/1024, gpu=0;
    if (options.gpu || s.gpus || s.gpuType || template.gpu) {
      const [model,count]=options.gpu ? options.gpu.split(":") : [s.gpuType,s.gpus];
      const n=Number(count ?? 1), card=cards[model];
      if (!Array.isArray(card) || !Number.isInteger(n) || n<1) return translate("规格待确认，暂无估价");
      gpu=card[0]*n;
      if (options.gpu || !cpu || !ram) { cpu=card[1]*n; ram=card[2]*n; }
    }
    if (!(cpu>0 && ram>0)) return translate("规格待确认，暂无估价");
    const rate=cpu*.004+ram*.00225+gpu;
    const estimate=translate("运行目录价约 {rate}/小时",{rate:fmt(rate)});
    const minutes=options.maxRunMinutes ?? machine.maxRunMinutes;
    return minutes>0 ? join(estimate," · ",translate("运行 {min} 分钟约 {total}",{min:minutes,total:fmt(rate*minutes/60)})) : estimate;
  }

  function preview(parent,accountId,action,machine,getTemplate,tier,getOptions) {
    const box=el("div",undefined,"quote"), estimate=el("strong"), remaining=el("small");
    box.append(estimate,remaining,el("small",translate("按公开单价估算，未扣套餐额度，不含磁盘、出站流量和额外启动费。")));
    parent.append(box);
    let usage;
    const update=()=>{
      setText(estimate,quote(machine,getOptions(),usage?.org?.tier || tier,getTemplate()));
      const c=usage?.cost;
      if (!c) return;
      const start=["create","fork"].includes(action) && number(c.starts?.nextStartUSD)>0;
      setText(remaining,join(translate("套餐剩余 {amount}",{amount:fmt(c.creditRemainingUSD)}),
        c.remainingUSD!=null ? join(" · ",translate("距消费上限 {amount}",{amount:fmt(c.remainingUSD)})) : "",
        start ? join(" · ",translate("本次额外启动费 {amount}",{amount:fmt(c.starts.nextStartUSD)})) : ""));
      remaining.classList.toggle("warning",number(c.remainingUSD)===0 || start);
    };
    parent.oninput=parent.onchange=update;
    update();
    read(accountId).then(data=>{ if (box.isConnected) { usage=data; update(); } })
      .catch(()=>setText(remaining,translate("无法读取账户额度，请在官方账单页核对。")));
    return ()=>{ update(); return box.innerText; };
  }

  function panel(title,rows) {
    const section=el("section",undefined,"panel"), details=el("dl",undefined,"bill-details");
    section.append(el("h2",translate(title)),details);
    for (const [label,value,part] of rows) {
      const detail=pair(translate(label),value);
      if (part) detail.classList.add("subcost");
      details.append(detail);
    }
    return section;
  }
  async function machines(target,accountId,id,params) {
    const data=await read(accountId,params);
    if (id!==version) return;
    const list=el("div"), offset=params.offset+data.machines.length;
    for (const m of data.machines) {
      const line=el("div",undefined,"resource-row");
      line.append(nameBlock(m.name || m.id,m.id),el("span",translate("运行 {hours} 小时",{hours:fmt(number(m.runningSeconds)/3600,false)})),
        el("span",translate("计算 {compute} · 磁盘 {disk} · 出站 {egress}",{compute:fmt(m.computeUSD),disk:fmt(m.diskUSD),egress:fmt(m.egressUSD)})));
      list.append(line);
    }
    if (!data.machines.length) list.append(el("p",translate("暂无记录"),"hint"));
    const nav=actions();
    for (const [label,next] of [["上一页",params.offset-params.limit],["下一页",offset]])
      if (next>=0 && next<data.total && next!==params.offset)
        nav.append(button(translate(label),()=>machines(target,accountId,id,{...params,offset:next})));
    target.replaceChildren(list,nav);
  }
  async function load() {
    const id=++version, accountId=picker.value;
    bill.replaceChildren();
    refresh.disabled=!accountId;
    if (!accountId) {
      feedback("billing-status","");
      bill.append(empty(translate("暂无可用账号"),translate("请先添加或启用一个账号。"),button(translate("账号"),()=>go("accounts"))));
      return;
    }
    feedback("billing-status",translate("读取中…"),"info");
    try {
      const {cost:c,org}=await read(accountId);
      if (version!==id) return;
      feedback("billing-status","");
      const totals=el("dl",undefined,"bill-totals"), panels=el("div",undefined,"task-grid");
      for (const [label,value] of [["本月用量金额",c.costUSD],["套餐剩余额度",c.creditRemainingUSD],["账户余额",c.creditsUSD],["距消费上限",c.remainingUSD]]) {
        const cell=el("div"); cell.append(el("dt",translate(label)),el("dd",fmt(value))); totals.append(cell);
      }
      const usage=[["运行费",fmt(c.runtimeUSD)],["vCPU",fmt(c.vcpuUSD),true],["内存",fmt(c.memUSD),true],["GPU",fmt(c.gpuUSD)],
        ...((c.gpu || []).map(g=>[g.model || g.type,fmt(g.gpuHours,false)+" h · "+fmt(g.usd),true])),
        ["macOS",fmt(c.macosUSD)],...(c.macos || []).map(m=>[m.pool || "Mac",fmt(m.macHours,false)+" h · "+fmt(m.usd),true]),
        ["磁盘",fmt(c.storageUSD)],["出站流量",fmt(c.egressUSD)],["额外启动费",fmt(c.extraStartsUSD)]];
      panels.append(panel("用量明细",usage),panel("额度与结算",[
        ["套餐月额度",fmt(c.allowanceUSD)],["超额用量金额",fmt(c.overageUSD)],["已扣超额费用",fmt(c.chargedUSD)],
        ["本月已用余额",fmt(c.creditsUsedUSD)],["其中抵扣超额",fmt(c.usageCreditsUSD)],["余额最早到期",c.creditsExpireAt ? date(c.creditsExpireAt) : "—"],
        ["下次额外启动费",fmt(c.starts?.nextStartUSD)]]));
      const head=el("div",undefined,"section-heading"), list=el("div");
      head.append(el("h2",translate("本月单机目录价")),button(translate("查看明细"),()=> {
        const now=new Date(), from=new Date(Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),1));
        return machines(list,accountId,id,{from:from.toISOString(),to:now.toISOString(),limit:20,offset:0});
      }));
      bill.append(el("p",join((org?.tier || "").toUpperCase(),org?.tier?" · ":"",translate("计费截至"),
        " ",c.ratedUntil ? date(c.ratedUntil) : "—"),"hint"),totals,panels,head,
        el("p",translate("单机数据未扣套餐和抵扣额度，合计可能与本月用量金额不同。"),"hint"),list);
    } catch(error) { if (id===version) feedback("billing-status",message(error)); }
  }
  function sync() {
    if ($("page-billing").hidden) return;
    const aid=preferred || picker.value || $("account-filter").value;
    preferred="";
    const active=state.accounts.filter(a=>a.enabled);
    picker.replaceChildren(...active.map(a=>new Option(a.alias+" · "+a.id.slice(-6),a.id)));
    if (active.some(a=>a.id===aid)) picker.value=aid;
    load();
  }
  picker.onchange=refresh.onclick=load;
  window.addEventListener("igw:logout",()=>{ version++; preferred=""; bill.replaceChildren(); picker.replaceChildren(); });
  return {sync,select(id){preferred=id; go("billing");},preview,quote};
})();
