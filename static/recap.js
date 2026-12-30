(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  function node(tag, text, cls) {
    const el = document.createElement(tag);
    el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  const states = {reviewed:"已采集",scored:"已读成绩",submitted:"已提交",error:"异常",timeout:"超时",
    running:"进行中",stopped:"已停止",unavailable:"不可用",unknown:"未知"};
  const stages = {read:"读题",solve:"解题",write:"填写与校验",sheet:"题卡复核",submit:"交卷",result:"读取成绩",review:"解析"};
  const labels = {reminder:"答题提醒",none:"无弹窗",question:"答题",submitted:"已提交",verification:"人工验证",
    loading:"加载",blocked:"遮挡",ambiguous:"待确认",sheet:"题卡",notice:"进入",choice:"选择",return:"返回",
    existing_review:"已有结果",closed:"已关闭",advancing:"播放推进",play:"播放",pause:"暂停",stalled:"播放停滞",
    ...stages,start:"开始",stop:"停止",change:"状态改变",click:"点击",engine:"程序指令",
    playing:"播放中",paused:"暂停",waiting:"等待",ended:"结束",absent:"无视频"};
  const kinds = {shared_candidate:"共享课",learning_candidate:"学习页",shared_review:"共享课解析",
    shared_result:"共享课成绩",mastery_overview_candidate:"掌握度总览",mastery_practice_candidate:"掌握度练习",
    task_review_candidate:"作答结果",homework_list_candidate:"作业列表",homework_detail_candidate:"作业详情",
    home_candidate:"课程主页",video_detail:"视频详情",video_candidate:"视频页",unknown:"未识别"};
  const label = (map,key) => Object.hasOwn(map,key) ? map[key] : "其他";
  const num = n => Number.isSafeInteger(n) && n >= 0 ? n : 0;
  const empty = s => node("p",s,"empty-tip");
  const failed = r => ["timeout","error"].includes(r.state);
  let report, offline=false, version=0;
  function show() {
    const rows = report.runs;
    const bad = rows.filter(failed).length;
    const finished = rows.filter(r=>["submitted","scored","reviewed","timeout","error"].includes(r.state)).length;
    const metrics = $("runMetrics");
    metrics.replaceChildren();
    for (const [name,value] of [["已结束",finished],["采集完成",rows.filter(r=>r.state==="reviewed").length],
      ["运行异常",bad],["异常占比",finished ? (100*bad/finished).toFixed(1)+"%" : "—"]]) {
      const box = node("div",name);
      box.append(node("strong",value));
      metrics.append(box);
    }
    $("runsLive").hidden = !offline;
    $("runsExport").disabled = offline || !rows.length;
    $("runsRefresh").disabled = offline;
    const list = $("runList");
    list.replaceChildren();
    for (const r of rows.filter(row => !$("errorsOnly").checked || failed(row))) {
      const m=r.metrics || {};
      const detail=node("details","","run-row");
      const summary=node("summary","");
      const stamp=String(r.time || "").slice(5,19);
      summary.append(node("b","#"+num(r.id)),node("span",stamp),node("span",r.mode==="mastery"?"批量":"单卷"),
        node("span",num(r.total)+" 题 · 入库 "+num(r.saved)),
        node("strong",(r.stage ? label(stages,r.stage)+" · " : "")+label(states,r.state),failed(r)?"bad":""));
      detail.append(summary);
      const timing=node("div","","timings");
      for (const [key,title] of Object.entries(stages)) {
        if (Object.hasOwn(m,key)) timing.append(node("span",title+" "+(num(m[key])/1000).toFixed(2)+" s"));
      }
      if (!timing.childElementCount) timing.append(node("span","本次没有分段记录"));
      detail.append(timing);
      if (Object.hasOwn(m,"sent")) detail.append(node("p",
        "提交期间页面 POST "+num(m.sent)+" 次 · 请求失败 "+num(m.failed)+" · HTTP 异常 "+num(m.errors)+
        " · 未收到响应头 "+num(m.waiting)+" · 点击确认 "+num(m.confirm)+" 次","run-note"));
      if (failed(r)) detail.append(node("p",r.stage==="submit" ?
        "请先查看平台作答记录，确认是否已交卷。页面请求计数不能单独证明代理故障。" :
        r.stage==="review" || r.stage==="result" ? "先查看成绩或解析页，必要时使用「仅采集解析页」。" :
        "按时间对照实时日志，查看当时的页面和请求状态。","run-note"));
      list.append(detail);
    }
    if (!list.childElementCount) list.append(empty(rows.length?"没有匹配的异常记录":"完成练习后，这里会显示运行记录。"));
  }
  async function refresh() {
    const current=++version;
    try {
      const res=await fetch("/api/diagnostics/runs",{cache:"no-store"});
      if (!res.ok) throw Error();
      const data=await res.json();
      if (current!==version) return;
      if (data.schema!=="zhs-runs-1" || !Array.isArray(data.runs)) throw Error();
      offline=false;
      report=data;
      show();
    } catch {
      if (current!==version) return;
      $("runMetrics").replaceChildren();
      $("runList").replaceChildren(empty("读取失败，请检查服务版本并重试。"));
      $("runsExport").disabled=true;
      $("runsRefresh").disabled=false;
    }
  }
  $("runsRefresh").onclick=refresh;
  $("runsLive").onclick=refresh;
  $("errorsOnly").onchange=()=>{if(report) show();};
  $("runsExport").onclick=()=>{
    if (!report || offline) return;
    const a=node("a","");
    a.href=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:"application/json"}));
    a.download="zhs_runs_"+Date.now()+".json";
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  };
  const key="zhs.layout.v2";
  function historyRows() {
    try {
      const rows=JSON.parse(localStorage.getItem(key)||"[]");
      return Array.isArray(rows) ? rows.filter(x=>x && typeof x.id==="string").slice(0,20) : [];
    } catch {return [];}
  }
  const layoutRows = data => data.pages.flatMap(p=>[p,...(p.frames||[])]).filter(p=>/^[\da-f]{16}$/.test(p.fingerprint));
  function renderLayouts() {
    const list=$("layoutHistory");
    list.replaceChildren();
    for (const row of historyRows()) list.append(node("p",label(kinds,row.kind)+" · "+row.id+" · "+num(row.count)+" 次 · "+row.date,"layout-line"));
    if (!list.childElementCount) list.append(empty("尚未记录页面结构"));
  }
  function remember(data) {
    try {
      const rows=historyRows();
      for (const p of layoutRows(data)) {
        const i=rows.findIndex(row=>row.id===p.fingerprint && row.kind===p.kind);
        const count=i<0 ? 0 : num(rows.splice(i,1)[0].count);
        rows.unshift({id:p.fingerprint,kind:p.kind,count:count+1,date:new Date().toLocaleDateString()});
      }
      localStorage.setItem(key,JSON.stringify(rows.slice(0,20)));
      renderLayouts();
    } catch { $("layoutHistory").replaceChildren(empty("浏览器不允许保存本机历史")); }
  }
  $("clearLayouts").onclick=()=>{localStorage.removeItem(key);renderLayouts();};
  $("chooseReplay").onclick=()=>$("replayFile").click();
  $("replayFile").onchange=async event=>{
    const file=event.target.files[0];
    if (!file) return;
    event.target.value="";
    const out=$("replayOutput");
    out.replaceChildren();
    try {
      if(file.size>8*1024*1024) throw Error();
      const data=JSON.parse(await file.text());
      if (data.schema==="zhs-runs-1" && Array.isArray(data.runs) && data.runs.length<=20 &&
          data.runs.every(r=>r && Object.hasOwn(states,r.state))) {
        version++;
        report=data; offline=true; show();
        out.append(node("p","正在查看导入的复盘，点击「返回本机记录」退出。"));
        document.querySelector(".main-content").scrollTop=0;
      } else if (data.schema==="zhs-interaction-1" && Array.isArray(data.events) && data.events.length<=5000) {
        const lines=data.events.map(e=>{
          const action=e.event==="engine"?label(labels,e.decision):label(labels,e.event);
          return node("p",(num(e.ms)/1000).toFixed(2)+" s  ·  "+action+"  /  "+label(labels,e.stage)+"  /  "+label(labels,e.media)+"  ·  已选 "+num(e.selected),"layout-line");
        });
        out.append(node("strong",lines.length+" 条事件 · "+(num(data.duration_ms)/1000).toFixed(1)+" 秒"),...lines);
      } else if (data.schema===1 && Array.isArray(data.pages)) {
        const rows=layoutRows(data);
        const saved=historyRows();
        out.append(node("strong","共 "+rows.length+" 个页面与子框架"));
        for(const p of rows) {
          const seen=saved.some(r=>r.id===p.fingerprint && r.kind===p.kind);
          out.append(node("p",label(kinds,p.kind)+" · "+p.fingerprint+" · "+(seen?"本机已见":"本机未见")+" · 缺项 "+(p.missing?.length || 0),"layout-line"));
        }
      } else throw Error();
    } catch {out.replaceChildren(empty("文件无效。请选择助手导出的 JSON，大小不超过 8 MB。"));}
  };
  window.recap={remember,open(){renderLayouts();if (!offline) refresh();}};
})();
