"use strict";
const byId = id => document.getElementById(id);
const el = (tag, value, cl) => {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (cl) node.className = cl;
  return node;
};
const label = (value, cl) => el('span', value, cl);
const fmt = n => n.toLocaleString('en-US');
const time = ms => ms >= 1000 ? (ms / 1000).toFixed(2) + ' s' : (ms < 0.01 ? '<0.01' : ms.toFixed(ms < 10 ? 2 : 0)) + ' ms';
const policies = {legacy:'Logs first', bound:'Gate logs only', grounded:'UID first'};
const cases = {
  reuse: ['Reused name', 'An old CPU warning and a current taint share the name worker-0. Only E2 belongs to the current pod.'],
  init: ['Stalled init', 'An assignment event is good news. The log from a started init container contains the actual blocker.'],
  expired: ['Expired evidence', 'An old volume warning is the only record. The defensible answer for this instance is unknown.'],
  cpu: ['CPU pressure', 'The scheduler cannot find enough CPU. No node has accepted this pod.'],
  pvc: ['Unbound claim', 'The scheduler reports an unbound volume claim before any container has started.'],
  image: ['Failed image pull', 'An assigned node does not imply a running container. The image never arrived.'],
  capacity: ['CPU after preemption', 'Preemption would not free enough capacity. A CPU constraint still explains the failure.'],
  registry: ['Registry denial', 'The container image could not be pulled. A registry denial is visible in the current pod event.'],
  bootstrap: ['Empty event stream', 'There are no events. An active init container has emitted a useful log.'],
  replaced: ['Reordered events', 'The stale registry error is listed last. Picking the final row would select the wrong object.'],
  affinity: ['Outside the vocabulary', 'The event describes node affinity. This small classifier must abstain because it has no affinity label.'],
  quiet: ['No observations', 'The pod has a node, no started container, and no events. Guessing a cause would be ungrounded.']
};
const captures = [
  ['old-events','Two pod UIDs','Sentry shows E1 from pod-c2 and E2 from pod-c3, both returned by a lookup for worker-0.'],
  ['old-answer','Wrong citation','The model names CPU and cites E1 in the final chat span. A common safety check rejects that citation.'],
  ['failed-log-probe','Impossible log read','Sentry marks read_logs as a tool error. The target has no assigned node.'],
  ['before','Before waterfall','The six spans include three model calls, two tools and the root agent.'],
  ['evidence','Filtered input','Filtering events by pod-c3 leaves only the current taint warning in the model input.'],
  ['after-answer','Corrected answer','The model classifies that one warning as a taint. The runtime attaches E2.'],
  ['after','After waterfall','The first tool is unambiguous. A single model call follows the lookup.'],
  ['counts','Batch totals','Across the 108 traces, Sentry recorded 199 model calls, 45,822 tokens and 132 tool calls.'],
  ['same-uid','Follow-up · UID','In the separate follow-up, two model calls classify two warnings for the same UID. The diagnoses conflict.'],
  ['same-node','Follow-up · node','Once the node assignment retires the earlier scheduling warning, a single call classifies E3.']
];
let data, selected, rep = 3, rows, timer, current;
const choose = (group, btn) => {
  for (const item of byId(group).querySelectorAll('button')) {
    item.setAttribute('aria-pressed', String(btn === item));
  }
};
const ready = note => { byId('announce').textContent = note; };
function stepTitle(s) {
  if (s.kind === 'tool') return s.name;
  if (s.field === 'cause') return 'Classify';
  return s.decision.action === 'report' ? 'Report' : 'Choose tool';
}
function stepText(s) {
  if (s.kind === 'chat') {
    if (s.field === 'cause') return s.decision.cause;
    if (s.decision.action === 'report') {
      return s.decision.cause + (s.decision.cite !== 'none' ? ' · '+s.decision.cite : '');
    }
    return s.decision.action;
  }
  if (s.result.error) return s.result.error.startsWith('No node') ? 'No node' : 'Not started';
  return s.result.records.map(r => r.id).join(' + ') || 'No records';
}
const citations = row => row.steps.flatMap(s => s.result?.records || []);
function describe(row,s) {
  if (s.kind === 'tool') {
    if (s.result.error) return s.result.error + ' The failed call still becomes part of the next prompt.';
    const records = s.result.records;
    if (s.result.excluded) return 'The lookup removed ' + s.result.excluded + ' event from another UID. ' +
      (records.length ? 'The surviving record can be classified directly.' : 'Without a current record, the agent should abstain.');
    if (!records.length) return 'The lookup returned nothing. No diagnosis can be inferred from an empty result.';
    if (records.some(r => r.uid !== row.pod.uid)) return 'A name-only lookup mixes lifetimes. A row for another UID cannot explain this version of the pod.';
    if (records.every(r => r.reason === 'Scheduled')) return 'Scheduling succeeded. This record does not explain why the pod is still Pending.';
    return s.name === 'read_logs' ? 'A started container provides a real log in this fixture. Gating every log call would hide it.' : 'This event matches the current pod UID. The agent still needs to interpret the observation.';
  }
  const d = s.decision;
  if (d.action && d.action !== 'report') {
    const extra=Object.hasOwn(d,'cite') ? ' The combined schema also asks for a cause and citation before the lookup. The router ignores those fields on tool turns.' : ' Routing asks for just the action.';
    return 'The model chose ' + d.action + '.' + extra;
  }
  if (s.field === 'cause') {
    return d.cause === 'unknown' ?
      'No supported cause fits this observation. The runtime can return unknown without attaching a citation.' :
      'The model classifies one current record. The runtime binds its original ID to the result.' +
      (d.cause === 'volume' ? ' The runtime maps volume to the shared claim category.' : '');
  }
  const record = citations(row).find(r => r.id === d.cite);
  if (record && record.uid !== row.pod.uid) return 'The model cites ' + d.cite + ' from ' + record.uid + '. The current object is ' + row.pod.uid + '. The shared check rejects that answer and returns unknown.';
  if (!row.valid) return 'The answer and citation do not agree. The shared check returns unknown and drops the citation.';
  if (row.metrics.correct) return 'The final report matches the fixture, including the required observation or a justified abstention.';
  if (d.cause === 'unknown') return 'Abstaining avoids a guess. This case still fails because the agent missed available evidence or stopped before checking events.';
  return 'A record can belong to the right pod yet support a different cause. This report misses the fixture label.';
}
function inspect(row, s, button, index) {
  byId('announce').className='sr';
  for(const b of byId('lanes').querySelectorAll('.step')) b.setAttribute('aria-pressed',String(b===button));
  current={row,s,button,index};
  byId('detailTitle').textContent=policies[row.policy]+'   /   Step '+(index+1)+'   /   '+stepTitle(s);
  byId('duration').textContent=(s.kind === 'chat' ? s.in+' in + '+s.out+' out   ·   ' : '') +time(s.ms);
  byId('detailBody').replaceChildren(el('p',describe(row,s)));
  const content=s.kind==='chat' ? [JSON.stringify(s.decision)] : s.result.error ? [s.result.error] :
    s.result.records.map(r=>r.id+'  '+r.uid+'  '+r.text);
  byId('stepData').replaceChildren(...(content.length?content:['No records returned']).map(c=>el('code',c)));
  byId('rawData').textContent=JSON.stringify({
    trace:row.trace,root:row.root,run:row.run,utc:row.utc,step:s,report:row.report,
    acceptedByCitationCheck:row.valid,expected:data.expected[row.case],matched:row.metrics.correct
  },null,2);
  ready(policies[row.policy]+' step '+(index+1)+'. '+describe(row,s));
}
function context() {
  const pod=rows[0].pod;
  byId('casegroup').textContent=(rows[0].split==='dev'?'Initial':'Extra')+' case  /  '+pod.phase;
  byId('caseTitle').textContent=pod.namespace+'/'+pod.name;
  byId('uid').replaceChildren(el('b',pod.uid),label(pod.assigned_node || 'No assigned node'));
  byId('explain').textContent=cases[selected][1];
  const seen=new Map();
  for(const row of rows) for(const r of citations(row))if(!seen.has(r.id))seen.set(r.id,r);
  const observations=[];
  for(const rec of seen.values()) {
    const stale=pod.uid!==rec.uid;
    const line=el('div',undefined,'datum'+(stale?' old':''));
    line.append(el('b',rec.id+' · '+rec.uid+(stale?' · old':'')),label(rec.text));
    observations.push(line);
  }
  byId('records').replaceChildren(...observations);
}
function buildLane(row) {
  const lane=el('section',undefined,'lane');
  const head=el('div',undefined,'lane-top'), stats=el('div',undefined,'stats');
  head.append(el('h3',policies[row.policy]),label(row.metrics.correct?'Match':'Miss','badge'+(row.metrics.correct?' good':'')));
  const count=row.metrics.calls;
  stats.append(label(fmt(row.metrics.input+row.metrics.output)+' tokens'),label(time(row.metrics.ms)),label(count+' model call'+(count===1?'':'s')));
  const list=el('div',undefined,'steps');
  row.steps.forEach((step,i)=>{
    const b=el('button',undefined,'step');
    b.dataset.kind=step.result?.error?'error':step.kind;
    b.setAttribute('aria-label',policies[row.policy]+', step '+(i+1)+', '+stepTitle(step)+', '+stepText(step));
    b.setAttribute('aria-controls','inspect');
    b.append(label('','tick'),label(stepTitle(step),'op'),label(stepText(step),'desc'));
    b.addEventListener('click',()=>{
      stop();
      inspect(row,step,b,i);
      if(window.innerWidth<861) byId('inspect').scrollIntoView({block:'nearest'});
    });
    list.append(b);
  });
  const report=el('div',undefined,'verdict '+(row.metrics.correct?'good':'bad'));
  const name=row.report.cause;
  let info=row.report.evidence?.id;
  if(!row.valid) info='Citation rejected';
  else if(!info) info=row.metrics.correct?'Abstained correctly':'No supported answer';
  else info='Evidence '+info+' · '+row.report.evidence.uid;
  report.append(el('strong',name[0].toUpperCase()+name.slice(1)),label(info));
  lane.append(head,stats,list,report);
  return lane;
}
function stop(){
  clearInterval(timer);timer=null;
  byId('play').querySelector('span').textContent='Replay steps';
  byId('lanes').querySelectorAll('.wait').forEach(n=>n.classList.remove('wait'));
}
function render(push=true) {
  stop();
  rows=Object.keys(policies).map(policy=>data.runs.find(r=>r.case===selected&&r.policy===policy&&r.repeat===rep));
  byId('scene').value=selected;
  choose('reps',byId('reps').children[rep-1]);
  context();
  byId('lanes').replaceChildren(...rows.map(buildLane));
  const i=rows[0].steps.length-1;
  inspect(rows[0],rows[0].steps[i],byId('lanes').querySelector('.steps').children[i],i);
  if(push) {
    const url=new URL(location.href);
    url.searchParams.set('case',selected);
    url.searchParams.set('repeat',rep);
    history.replaceState(null,'',url);
  }
}
function play() {
  if(timer) { stop();return; }
  const steps=[];
  rows.forEach((row,n)=>{
    const lane=byId('lanes').children[n];
    row.steps.forEach((s,i)=>{
      const b=lane.querySelector('.steps').children[i];
      b.classList.add('wait');
      steps.push([row,s,b,i]);
    });
  });
  byId('play').querySelector('span').textContent='Show all';
  byId('raw').open=false;
  let k=0;
  const next=()=>{
    const a=steps[k++];
    a[2].classList.remove('wait');
    inspect(...a);
    if(k===steps.length)stop();
  };
  timer=setInterval(next,1450);
  next();
}
function scores(key) {
  const labels=[...document.querySelectorAll('thead th')].map(x=>x.textContent);
  byId('metrics').replaceChildren(...Object.keys(policies).map(p=>{
    const summary=data.scores[key][p];
    const unknown=data.runs.filter(r=>r.policy===p&&(key==='all'||r.split===key)&&r.report.cause==='unknown').length;
    const tr=el('tr'), th=el('th',policies[p]);th.scope='row';tr.append(th);
    [summary.correct+' / '+summary.n,unknown,summary.errors,summary.calls,fmt(summary.tokens),fmt(Math.round(summary.p50ms))+' ms'].forEach((val,i)=>{
      const td=el('td',val);td.dataset.label=labels[i+1];tr.append(td);
    });
    return tr;
  }));
  byId('caption').textContent='Scores for '+(key==='all'?'all cases':key==='dev'?'the first six cases':'the extra six cases');
}
function initProof(){
  for(const [i,[path,name,description]] of captures.entries()) {
    const b=el('button',String(i+1).padStart(2,'0')+'   '+name);
    b.setAttribute('aria-pressed',String(i===0));
    b.onclick=()=>{
      choose('proofList',b);
      byId('fullShot').href='./sentry/'+path+'.jpg';
      byId('shot').src=byId('fullShot').href;
      byId('shot').alt=description;
      byId('shotNote').textContent=description;
    };
    byId('proofList').append(b);
  }
}
async function load() {
  const resp=await fetch('./runs.json',{credentials:'omit'});
  if(!resp.ok)throw Error('Capture unavailable');
  data=await resp.json();
  if(data.runs.length!==108||new Set(data.runs.map(r=>r.trace)).size!==108) throw Error('Incomplete capture');
  const params=new URL(location.href).searchParams;
  selected=Object.hasOwn(cases,params.get('case'))?params.get('case'):'reuse';
  rep=[1,2,3].includes(+params.get('repeat'))?+params.get('repeat'):3;
  const picker=byId('scene');
  for(const [key,[name]] of Object.entries(cases))picker.add(new Option(name,key));
  picker.onchange=()=>{selected=picker.value;render();};
  for(const b of byId('reps').children)b.onclick=()=>{rep=Number(b.textContent);render();};
  for(const b of byId('split').children)b.onclick=()=>{choose('split',b);scores(b.dataset.k);ready(byId('caption').textContent);};
  byId('share').onclick=async()=>{
    const u=new URL(location.href);
    u.search='';u.searchParams.set('case',selected);u.searchParams.set('repeat',rep);u.hash='workbench';
    try{await navigator.clipboard.writeText(u.href);ready('Case link copied');byId('share').title='Link copied';byId('announce').className='notice';}
    catch{ready(u.href);byId('announce').className='notice';}
    setTimeout(()=>{byId('announce').className='sr';byId('share').title='Copy link to this case and repeat';},3500);
  };
  byId('play').onclick=play;
  render(false);scores('all');
  byId('status').hidden=true;byId('workbench').hidden=false;
  if(['#workbench','#study','#proof'].includes(location.hash))byId(location.hash.slice(1)).scrollIntoView();
}
const modal=byId('movie');
if(modal.showModal) {
  byId('watch').onclick=ev=>{
    ev.preventDefault();stop();modal.showModal();
    byId('film').play().catch(()=>{ /* Native controls remain available. */ });
  };
  byId('close').onclick=()=>modal.close();
  modal.addEventListener('close',()=>byId('film').pause());
}
initProof();
load().catch(()=>{
  byId('status').textContent='Could not load the run data. Use the hosted page over HTTPS, or start the local HTTP server in the README.';
});
