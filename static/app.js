'use strict';
const $ = id => document.getElementById(id);
const fields = ['title','category','amount_minor','currency','due_day','local_time','timezone','days_before','active'];
const categories = {cook:'Cook',cleaner:'Cleaner',driver:'Driver',dog_walker:'Dog-walker',rent:'Rent',electricity:'Electricity'};
let signedIn=false, reminders=[], paid=new Set(), editing=null, paying=null, refreshing=false;
$('view-month').value = `${new Date().getFullYear()}-${String(new Date().getMonth()+1).padStart(2,'0')}`;
let toastTimer, createRequest = null;
const esc = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const money = amount => amount === null ? 'Amount varies' : new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR',maximumFractionDigits:2}).format(amount/100);
const date = value => new Date(value).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
function toast(text) { clearTimeout(toastTimer); $('message').textContent=text; $('message').hidden=false; toastTimer=setTimeout(()=>{$('message').hidden=true;},6000); }
async function api(path, options={}) {
  const response = await fetch(path,{...options,headers:{'Content-Type':'application/json',...options.headers}});
  const data = response.status === 204 ? null : await response.json();
  if(!response.ok) {
    let detail = data?.detail || 'Request failed. Please try again.';
    if(Array.isArray(detail)) detail=detail.map(e=>`${e.loc?.slice(1).join('.') || 'Input'}: ${e.msg}`).join('; ');
    if(response.status===401 && signedIn){signedIn=false;$('dashboard').hidden=true;$('login').hidden=false;}
    if(response.status===401) detail='Sign in with a valid email and password.';
    throw new Error(detail);
  }
  return data;
}
function payload(row) { return Object.fromEntries(fields.map(key=>[key,row[key]])); }
function render() {
  const active=reminders.filter(r=>r.active), upcoming=active.filter(r=>r.next_reminder_at).sort((a,b)=>a.next_reminder_at.localeCompare(b.next_reminder_at));
  $('active-count').textContent=active.length;
  $('total').textContent=money(active.reduce((sum,r)=>sum+(r.amount_minor || 0),0));
  $('next-date').textContent=upcoming.length ? date(upcoming[0].next_reminder_at) : '—';
  $('next-title').textContent=upcoming.length ? upcoming[0].title : 'No active reminders';
  $('reminders').innerHTML=reminders.length ? reminders.map(r=>`<article class="card reminder"><div class="reminder-top"><div><span class="pill ${r.active?'':'paused'}">${esc(categories[r.category])} · ${r.active?'Active':'Paused'}</span><h3>${esc(r.title)}</h3></div><span class="amount">${esc(money(r.amount_minor))}</span></div><p>Due on day ${r.due_day} · ${esc(r.local_time)} · ${esc(r.timezone)}${r.days_before ? ` · ${r.days_before} day(s) early` : ''}</p><p>${r.next_reminder_at ? `Next reminder: ${esc(date(r.next_reminder_at))} (your browser time)` : 'Paused until you resume'}</p><div class="actions"><button data-action="paid" data-id="${esc(r.id)}" ${paid.has(r.id)?'disabled':''}>${paid.has(r.id)?'Paid · '+esc($('view-month').value):'Mark paid'}</button><button data-action="edit" data-id="${esc(r.id)}">Edit</button><button data-action="pause" data-id="${esc(r.id)}">${r.active?'Pause':'Resume'}</button><button class="danger" data-action="delete" data-id="${esc(r.id)}">Delete</button></div></article>`).join('') : '<div class="card empty"><h3>A fresh start for your month</h3><p>Add a salary, rent or bill reminder to get started.</p></div>';
}
async function refresh() {
  if(refreshing || !signedIn) return;
  refreshing=true;
  try {
    const all=[]; let cursor='';
    do {const page=await api(`/v1/reminders?limit=100&after=${encodeURIComponent(cursor)}`);all.push(...page.items);cursor=page.next_cursor;} while(cursor);
    const inbox=await api('/v1/notifications?limit=50');
    const status=await api('/v1/status');
    $('worker-status').textContent=status.worker==='healthy'?'Worker active':'Worker delayed';
    const payments=await api(`/v1/payments?period=${encodeURIComponent($('view-month').value)}`);
    const deliveries=await api('/v1/deliveries');
    paid=new Set(payments.items.map(p=>p.reminder_id));
    $('deliveries').innerHTML=deliveries.items.length ? deliveries.items.map(d=>`<p class="muted">${esc(d.period)} · ${esc(d.status)} · ${d.attempts} attempt(s)</p>`).join('') : '<p class="muted">No deliveries yet.</p>';
    reminders=all;render();
    $('notifications').innerHTML=inbox.items.length ? inbox.items.map(n=>`<article class="notification"><p>${esc(n.message)}</p><time>${esc(date(n.created_at))}</time></article>`).join('') : '<div class="empty">All quiet for now.<br>Your next reminder will appear here.</div>';
  } finally {refreshing=false;}
}
async function signIn() {
  await api('/v1/auth/me');signedIn=true;
  await refresh();$('login').hidden=true;$('dashboard').hidden=false;$('password').value='';
}
$('login-form').addEventListener('submit',async e=>{
  e.preventDefault();const b=e.submitter;b.disabled=true;
  try{await api(`/v1/auth/${b.value}`,{method:'POST',body:JSON.stringify({email:$('email').value.trim(),password:$('password').value})});await signIn();}
  catch(error){toast(error.message);}finally{b.disabled=false;}
});
$('logout').onclick=async()=>{
  try{await api('/v1/auth/logout',{method:'POST'});signedIn=false;reminders=[];$('dashboard').hidden=true;$('login').hidden=false;$('reminders').replaceChildren();$('notifications').replaceChildren();}
  catch(error){toast(error.message);}
};
$('view-month').onchange=()=>{if($('view-month').validity.valid)refresh().catch(e=>toast(e.message));};
$('refresh').onclick=()=>refresh().catch(e=>toast(e.message));
function openEditor(row=null) {
  editing=row;createRequest=null;$('reminder-form').reset();$('form-error').textContent='';$('editor-title').textContent=row?'Edit reminder':'Add reminder';
  if(row){for(const key of ['title','category','due_day','local_time','timezone','days_before'])$(key).value=row[key];$('amount').value=row.amount_minor===null?'':(row.amount_minor/100).toFixed(2);$('active').checked=row.active;}
  $('editor').showModal();
}
$('new').onclick=()=>openEditor();$('close-editor').onclick=()=>$('editor').close();
$('reminder-form').addEventListener('submit',async event=>{
  event.preventDefault();$('form-error').textContent='';$('save').disabled=true;
  const amount=$('amount').value;
  const body={title:$('title').value.trim(),category:$('category').value,amount_minor:amount===''?null:Math.round(Number(amount)*100),currency:'INR',due_day:Number($('due_day').value),local_time:$('local_time').value,timezone:$('timezone').value.trim(),days_before:Number($('days_before').value),active:$('active').checked};
  try {
    if(editing) await api(`/v1/reminders/${editing.id}`,{method:'PUT',headers:{'If-Match':String(editing.version)},body:JSON.stringify(body)});
    else {const serialized=JSON.stringify(body);if(!createRequest || createRequest.body!==serialized)createRequest={body:serialized,key:crypto.randomUUID()};await api('/v1/reminders',{method:'POST',headers:{'Idempotency-Key':createRequest.key},body:serialized});}
    $('editor').close();toast(editing?'Reminder updated':'Reminder added');await refresh();
  } catch(error){$('form-error').textContent=error.message;toast(error.message);} finally {$('save').disabled=false;}
});
$('reminders').addEventListener('click',async event=>{
  const button=event.target.closest('button[data-action]');if(!button)return;
  const row=reminders.find(r=>r.id===button.dataset.id);if(!row)return;
  if(button.dataset.action==='edit'){openEditor(row);return;}
  if(button.dataset.action==='paid'){
    paying=row;$('payment-title').textContent=row.title;$('payment-error').textContent='';
    const parts=new Intl.DateTimeFormat('en-US',{timeZone:row.timezone,year:'numeric',month:'2-digit'}).formatToParts(new Date());
    $('payment-month').value=$('view-month').value;$('payment-dialog').showModal();return;
  }
  if(button.dataset.action==='delete' && !confirm(`Delete “${row.title}”? Future reminders will stop.`))return;
  button.disabled=true;
  try {
    if(button.dataset.action==='delete')await api(`/v1/reminders/${row.id}`,{method:'DELETE',headers:{'If-Match':String(row.version)}});
    else await api(`/v1/reminders/${row.id}`,{method:'PUT',headers:{'If-Match':String(row.version)},body:JSON.stringify({...payload(row),active:!row.active})});
    toast(button.dataset.action==='delete'?'Reminder deleted':row.active?'Reminder paused':'Reminder resumed');await refresh();
  }catch(error){toast(error.message);button.disabled=false;}
});
$('cancel-payment').onclick=()=>$('payment-dialog').close();
$('payment-form').addEventListener('submit',async event=>{
  event.preventDefault();const button=event.submitter;button.disabled=true;
  try{await api(`/v1/reminders/${paying.id}/payments/${$('payment-month').value}`,{method:'PUT'});$('payment-dialog').close();toast(`Marked paid for ${$('payment-month').value}`);await refresh();}
  catch(error){$('payment-error').textContent=error.message;}finally{button.disabled=false;}
});
signIn().catch(()=>{});
setInterval(()=>{if(signedIn && !document.hidden && !$('editor').open && !$('payment-dialog').open)refresh().catch(error=>toast(error.message));},10000);
