(function(){
  const OPEN_KEY = 'pm_assistant_widget_open_v1';
  let serverState = { history: [], pending_action: null, intents: [], show_assistant_debug: false, writes_enabled: false };
  let syncing = false;

  function $(sel, root){ return (root||document).querySelector(sel); }
  function $all(sel, root){ return Array.prototype.slice.call((root||document).querySelectorAll(sel)); }
  function getCsrf(){ var el = document.getElementById('csrf-global'); return el ? el.value : (serverState.csrf_token || ''); }
  function loadOpen(){ try { return sessionStorage.getItem(OPEN_KEY) === '1'; } catch(e){ return false; } }
  function saveOpen(v){ try { sessionStorage.setItem(OPEN_KEY, v ? '1' : '0'); } catch(e){} }
  function isOpen(){ return loadOpen(); }

  function currentUiContext(){
    var path = location.pathname || '/';
    var params = new URLSearchParams(location.search || '');
    var tab = params.get('tab') || '';
    var title = document.title || '';
    var fields = [];
    $all('form').slice(0,6).forEach(function(form){
      $all('label, input, select, textarea', form).slice(0,40).forEach(function(el){
        var tag = (el.tagName||'').toLowerCase();
        if(tag==='label'){
          var txt=(el.innerText||el.textContent||'').trim().replace(/\s+/g,' ').slice(0,120);
          if(txt) fields.push({kind:'label', text: txt});
        } else {
          var name=el.getAttribute('name')||'';
          if(!name || name==='csrf') return;
          var type=el.getAttribute('type')||tag;
          var ph=el.getAttribute('placeholder')||'';
          var labelTxt='';
          try{ var lab = el.closest('label'); if(lab) labelTxt=(lab.innerText||lab.textContent||'').trim().replace(/\s+/g,' ').slice(0,120); }catch(e){}
          fields.push({kind:'field', name:name, type:type, placeholder:ph.slice(0,80), label:labelTxt});
        }
      });
    });
    var seen={}; var out=[];
    fields.forEach(function(f){ var k=JSON.stringify(f); if(seen[k]) return; seen[k]=1; out.push(f); });
    out = out.slice(0,60);
    var acts = [];
    try { acts = JSON.parse(sessionStorage.getItem('pm_ui_actions_v1')||'[]')||[]; } catch(e){ acts=[]; }
    return { path:path, tab:tab, title:title, url: location.pathname + (location.search||''), fields: out, recent_actions: acts.slice(-10) };
  }

  function trackAction(a){
    try{
      var arr = JSON.parse(sessionStorage.getItem('pm_ui_actions_v1')||'[]')||[];
      arr.push(Object.assign({at: Date.now(), path: location.pathname, tab: (new URLSearchParams(location.search||'')).get('tab')||''}, a||{}));
      if(arr.length>20) arr = arr.slice(-20);
      sessionStorage.setItem('pm_ui_actions_v1', JSON.stringify(arr));
    }catch(e){}
  }

  function esc(s){ return (s==null?'':String(s)).replace(/[&<>"']/g,function(c){return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c];}); }
  function nl2brSafe(s){ return esc(s).replace(/\n/g,'<br>'); }
  function jsonPre(obj){ try{ return esc(JSON.stringify(obj, null, 2)); }catch(e){ return esc(String(obj)); } }

  function pendingActionHtml(pa){
    if(!pa || !(pa.id || pa.action_id)) return '';
    var paid = pa.id || pa.action_id;
    var pol = (pa.policy && typeof pa.policy === 'object') ? pa.policy : {};
    var effect = String(pol.effect || 'ask').toLowerCase();
    var denied = effect === 'deny';
    var ask = effect === 'ask';
    var confRequired = denied ? true : (pol.requires_confirmation !== false);
    var summary = esc(pa.summary || pa.title || pa.type || pa.action_type || 'Proposed action');
    var desc = pa.description ? '<div class="pm-aw-meta" style="margin-top:4px;">'+esc(pa.description)+'</div>' : '';
    var warnings = '';
    if(pa.warnings){
      var ws = Array.isArray(pa.warnings) ? pa.warnings : [pa.warnings];
      if(ws.length){ warnings = '<div style="margin-top:6px;color:#b45309;font-size:12px;"><strong>Warnings:</strong><ul style="margin:4px 0 0 16px;padding:0;">'+ws.map(function(w){return '<li>'+esc(w)+'</li>';}).join('')+'</ul></div>'; }
    }
    var border = denied ? '#fecaca' : (ask ? '#fde68a' : '#bbf7d0');
    var bg = denied ? '#fef2f2' : (ask ? '#fffbeb' : '#f0fdf4');
    var fg = denied ? '#b91c1c' : (ask ? '#92400e' : '#166534');
    var polHtml = '<div style="margin-top:8px;padding:8px;border-radius:6px;font-size:12px;border:1px solid '+border+';background:'+bg+';">'
      + '<div><strong>Policy decision:</strong> <span style="text-transform:uppercase;font-weight:700;color:'+fg+';">'+esc(effect)+'</span></div>'
      + (pol.matched_rule_id ? '<div><strong>Matched rule:</strong> '+esc(pol.matched_rule_id)+'</div>' : '')
      + '<div><strong>Reason:</strong> '+esc(pol.reason || (denied ? 'Action denied by policy.' : 'Explicit confirmation required before execution.'))+'</div>'
      + '<div><strong>Confirmation required:</strong> '+(confRequired ? 'Yes' : 'No')+'</div>'
      + '</div>';
    if(denied){ polHtml += '<div style="margin-top:8px;color:#b91c1c;font-size:12px;"><strong>This action is blocked by policy and cannot be executed.</strong> Cancel it and adjust your request or policy settings.</div>'; }
    else if(ask){ polHtml += '<div style="margin-top:8px;color:#92400e;font-size:12px;"><strong>Confirmation required.</strong> Review resolved details before confirming.</div>'; }
    var details = '';
    if(pa.resolved){ details += '<details style="margin-top:6px;" open><summary>Resolved details</summary><pre style="white-space:pre-wrap;font-size:11px;margin:4px 0 0;">'+jsonPre(pa.resolved)+'</pre></details>'; }
    if(pa.prechecks){ details += '<details style="margin-top:6px;"><summary>Prechecks</summary><pre style="white-space:pre-wrap;font-size:11px;margin:4px 0 0;">'+jsonPre(pa.prechecks)+'</pre></details>'; }
    if(pa.preview){ details += '<details style="margin-top:6px;"><summary>Preview</summary><pre style="white-space:pre-wrap;font-size:11px;margin:4px 0 0;">'+jsonPre(pa.preview)+'</pre></details>'; }
    var expiry = pa.expires_at ? '<div class="pm-aw-meta" style="margin-top:6px;">Expires: '+esc(pa.expires_at)+'</div>' : '';
    var pw = (!denied && pa.requires_password) ? '<div style="margin-top:6px;"><input type="password" class="pm-aw-pw" placeholder="Password/Proof (if required)" style="width:100%;box-sizing:border-box;"/></div>' : '';
    var confirmBtn = denied ? '' : '<button type="button" class="pm-aw-btn pm-aw-confirm" data-action-id="'+esc(paid)+'">Allow</button>';
    return ''
      + '<div class="pm-aw-modal-backdrop" role="dialog" aria-modal="true" aria-label="Confirm assistant action">'
      + '<div class="pm-aw-pending" data-action-id="'+esc(paid)+'" style="margin:8px 0;padding:8px;border:1px solid #d9d9d9;border-radius:8px;background:var(--surface,#fff);color:var(--text,#111);">'
      +   '<div style="font-weight:600;">Proposed action</div>'
      +   '<div style="margin-top:4px;">'+summary+(pa.type||pa.action_type?' <span class="pm-aw-meta">('+esc(pa.type||pa.action_type)+')</span>':'')+'</div>'
      +   desc + polHtml + warnings + details + expiry + pw
      +   '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;">'
      +     confirmBtn
      +     '<button type="button" class="pm-aw-btn pm-aw-cancel" data-action-id="'+esc(paid)+'">Disallow</button>'
      +   '</div>'
      +   '<div class="pm-aw-meta" style="margin-top:6px;">'+(denied ? 'Action blocked by policy.' : 'No mutation runs until you explicitly Allow it.')+'</div>'
      + '</div></div>';
  }

  function feedbackHtml(m){
    if(m.role !== 'assistant') return '';
    var idx = m.msg_index;
    if(idx === undefined || idx === null) return '';
    var fb = m.feedback || {};
    var rated = fb.rating ? ' <span class="pm-aw-meta" style="color:#166534;">Feedback saved</span>' : '';
    return '<div class="pm-aw-feedback" style="margin-top:6px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;">'
      + '<span class="pm-aw-meta">Rate:</span>'
      + '<button type="button" class="pm-aw-btn pm-aw-fb" data-idx="'+esc(idx)+'" data-rating="1" title="Helpful">👍</button>'
      + '<button type="button" class="pm-aw-btn pm-aw-fb" data-idx="'+esc(idx)+'" data-rating="-1" title="Not helpful">👎</button>'
      + rated
      + '</div>';
  }

  function render(){
    var root = document.getElementById('pm-assistant-widget');
    if(!root) return;
    root.classList.toggle('open', !!isOpen());
    var list = $('#pm-aw-messages', root);
    if(!list) return;
    var msgs = Array.isArray(serverState.history) ? serverState.history : [];
    var pending = serverState.pending_action;
    var msgsHtml = '';
    if(!msgs.length){
      msgsHtml = '<div class="pm-aw-empty">Ask me anything. I can answer from real app data, explain fields, and take you to the right page/tab.</div>';
    } else {
      msgsHtml = msgs.map(function(m){
        var cls = m.role==='user' ? 'user' : 'assistant';
        var meta = (serverState.show_assistant_debug && m.meta) ? '<div class="pm-aw-meta">'+esc(m.meta)+'</div>' : '';
        var pendingInline = '';
        var pa = m.proposed_action;
        var paId = pa ? (pa.id || pa.action_id) : null;
        var pendingId = pending ? (pending.id || pending.action_id) : null;
        if(m.role==='assistant' && paId && pendingId && paId === pendingId){
          pendingInline = pendingActionHtml(pending);
        }
        var fb = (m.role==='assistant') ? feedbackHtml(m) : '';
        return '<div class="pm-aw-msg '+cls+'"><div class="pm-aw-bubble">'+meta+'<div class="pm-aw-text">'+nl2brSafe(m.content||'')+'</div>'+pendingInline+fb+'</div></div>';
      }).join('');
    }
    if(pending){
      var pendingId2 = pending.id || pending.action_id;
      var attached = msgs.some(function(m){ var pa=m.proposed_action; var pid=pa?(pa.id||pa.action_id):null; return pid && pendingId2 && pid===pendingId2; });
      if(!attached){ msgsHtml += '<div class="pm-aw-msg assistant"><div class="pm-aw-bubble">'+pendingActionHtml(pending)+'</div></div>'; }
    }
    list.innerHTML = msgsHtml;
    list.scrollTop = list.scrollHeight;
    var ctx = currentUiContext();
    var badge = $('#pm-aw-context', root);
    if(badge){ badge.textContent = (ctx.path + (ctx.tab?('?tab='+ctx.tab):'')); }
    var wt = $('#pm-aw-writes-toggle', root);
    if(wt){ wt.checked = !!serverState.writes_enabled; }

    $all('.pm-aw-confirm', root).forEach(function(btn){ btn.onclick = function(){ confirmPending(btn.getAttribute('data-action-id'), btn); }; btn.addEventListener('keydown', function(e){ if(e.key==='Enter' || e.key===' '){ e.preventDefault(); confirmPending(btn.getAttribute('data-action-id'), btn); } }); });
    $all('.pm-aw-cancel', root).forEach(function(btn){ btn.onclick = function(){ cancelPending(btn.getAttribute('data-action-id')); }; });
    $all('.pm-aw-fb', root).forEach(function(btn){ btn.onclick = function(){ sendFeedback(btn.getAttribute('data-idx'), btn.getAttribute('data-rating')); }; });
  }

  async function syncState(){
    if(syncing) return;
    syncing = true;
    try{
      var res = await fetch('/assistant/state', {headers:{'Accept':'application/json','X-Requested-With':'assistant-widget'}});
      var ct = res.headers.get('content-type')||'';
      if(ct.indexOf('application/json')>=0){
        var data = await res.json();
        if(data && data.ok){
          serverState.history = Array.isArray(data.history) ? data.history : [];
          serverState.pending_action = data.pending_action || null;
          serverState.intents = data.intents || [];
          serverState.show_assistant_debug = !!data.show_assistant_debug;
          serverState.writes_enabled = !!data.writes_enabled;
          if(data.csrf_token) serverState.csrf_token = data.csrf_token;
          try { sessionStorage.setItem('pm_assistant_widget_v1', JSON.stringify({open:isOpen(), messages: serverState.history, pendingAction: serverState.pending_action})); } catch(e){}
        }
      }
    }catch(e){}
    syncing = false;
    render();
  }

  function executeActions(actions){
    if(!Array.isArray(actions)) return;
    actions.forEach(function(a){
      if(!a || !a.type) return;
      if(a.type==='navigate' && a.url){
        trackAction({type:'assistant_navigate', url:a.url});
        saveOpen(true);
        window.location.href = a.url;
      } else if(a.type==='focus' && a.selector){
        try{ var el=document.querySelector(a.selector); if(el){ el.focus(); el.scrollIntoView({block:'center',behavior:'smooth'}); } }catch(e){}
      } else if(a.type==='highlight' && a.selector){
        try{ var el=document.querySelector(a.selector); if(el){ el.classList.add('pm-aw-highlight'); setTimeout(function(){ el.classList.remove('pm-aw-highlight'); }, 4000); el.scrollIntoView({block:'center',behavior:'smooth'}); } }catch(e){}
      }
    });
  }

  async function sendMessage(text){
    text = (text||'').trim(); if(!text) return;
    var root = document.getElementById('pm-assistant-widget');
    var status = $('#pm-aw-status', root); if(status) status.textContent='Thinking…';
    // optimistic user message
    serverState.history = (serverState.history||[]).concat([{role:'user', content:text}]);
    render();
    try{
      var fd = new FormData();
      fd.append('csrf', getCsrf());
      fd.append('message', text);
      fd.append('ui_context', JSON.stringify(currentUiContext()));
      fd.append('widget', '1');
      var res = await fetch('/assistant/ask', {method:'POST', body: fd, headers: {'X-Requested-With':'assistant-widget','Accept':'application/json'}});
      var data = null; var ct = res.headers.get('content-type')||'';
      if(ct.indexOf('application/json')>=0){ data = await res.json(); }
      await syncState();
      if(data) executeActions(data.ui_actions||[]);
    }catch(e){
      serverState.history = (serverState.history||[]).concat([{role:'assistant', content:'Network/error while contacting assistant.', meta:'error'}]);
      render();
    } finally {
      if(status) status.textContent='';
      render();
    }
  }

  async function confirmPending(actionId, btn){
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;
    var root = document.getElementById('pm-assistant-widget');
    var attempts = 0;
    var status = $('#pm-aw-status', root); if(status) status.textContent='Confirming action…';
    try{
      var card = btn ? btn.closest('.pm-aw-pending') : null;
      var pwEl = card ? card.querySelector('.pm-aw-pw') : null;
      var fd = new FormData();
      fd.append('csrf', getCsrf());
      fd.append('action_id', actionId || '');
      fd.append('widget', '1');
      if(pwEl && pwEl.value) fd.append('password', pwEl.value);
      var res = await fetch('/assistant/action/confirm', {method:'POST', body: fd, headers: {'X-Requested-With':'assistant-widget','Accept':'application/json'}});
      var data = null; var ct = res.headers.get('content-type')||'';
      if(ct.indexOf('application/json')>=0){ data = await res.json(); }
      await syncState();
      if(data) executeActions(data.ui_actions||[]);
    }catch(e){
      await syncState();
      if (btn) btn.disabled = false;
    } finally { if(status) status.textContent=''; }
  }

  async function cancelPending(actionId){
    var root = document.getElementById('pm-assistant-widget');
    var status = $('#pm-aw-status', root); if(status) status.textContent='Cancelling…';
    try{
      var fd = new FormData();
      fd.append('csrf', getCsrf());
      fd.append('action_id', actionId || '');
      fd.append('widget', '1');
      var res = await fetch('/assistant/action/cancel', {method:'POST', body: fd, headers: {'X-Requested-With':'assistant-widget','Accept':'application/json'}});
      var data = null; var ct = res.headers.get('content-type')||'';
      if(ct.indexOf('application/json')>=0){ data = await res.json(); }
      await syncState();
      if(data) executeActions(data.ui_actions||[]);
    }catch(e){
      await syncState();
    } finally { if(status) status.textContent=''; }
  }

  async function sendFeedback(msgIndex, rating){
    var root = document.getElementById('pm-assistant-widget');
    var status = $('#pm-aw-status', root); if(status) status.textContent='Saving feedback…';
    try{
      var fd = new FormData();
      fd.append('csrf', getCsrf());
      fd.append('msg_index', String(msgIndex));
      fd.append('rating', String(rating));
      fd.append('widget', '1');
      var res = await fetch('/assistant/feedback', {method:'POST', body: fd, headers: {'X-Requested-With':'assistant-widget','Accept':'application/json'}});
      var ct = res.headers.get('content-type')||'';
      if(ct.indexOf('application/json')>=0){ await res.json(); }
      await syncState();
    }catch(e){
      if(status) status.textContent='Feedback failed.';
      setTimeout(function(){ if(status) status.textContent=''; }, 1500);
      return;
    }
    if(status) status.textContent='';
  }

  async function clearChat(){
    var root = document.getElementById('pm-assistant-widget');
    var status = $('#pm-aw-status', root); if(status) status.textContent='Clearing…';
    try{
      var fd = new FormData();
      fd.append('csrf', getCsrf());
      fd.append('widget', '1');
      await fetch('/assistant/clear', {method:'POST', body: fd, headers: {'X-Requested-With':'assistant-widget','Accept':'application/json'}});
      await syncState();
    }catch(e){
      serverState.history = []; serverState.pending_action = null; render();
    } finally { if(status) status.textContent=''; }
  }

  function init(){
    if(document.getElementById('pm-assistant-widget')) return;
    // Avoid duplicating the full assistant page UI
    if(location.pathname === '/assistant') return;

    var root = document.createElement('div');
    root.id = 'pm-assistant-widget';
    root.className = 'pm-aw';
    root.innerHTML = ''
      + '<button type="button" class="pm-aw-fab" id="pm-aw-fab" title="Open assistant">💬 Assistant</button>'
      + '<div class="pm-aw-panel" role="dialog" aria-label="Assistant">'
      + '  <div class="pm-aw-header"><div><strong>Assistant</strong><div class="pm-aw-ctx" id="pm-aw-context"></div></div>'
      + '    <div class="pm-aw-actions"><label class="pm-aw-writes" title="Allow assistant to propose writes (you still Allow/Disallow each one)"><input type="checkbox" id="pm-aw-writes-toggle"/> Writes</label><a href="/assistant" class="pm-aw-btn" id="pm-aw-open-full" title="Open full assistant page" style="text-decoration:none;">Full</a><button type="button" class="pm-aw-btn" id="pm-aw-clear" title="Clear chat">Clear</button><button type="button" class="pm-aw-btn" id="pm-aw-close" title="Close">✕</button></div>'
      + '  </div>'
      + '  <div class="pm-aw-messages" id="pm-aw-messages"></div>'
      + '  <div class="pm-aw-status" id="pm-aw-status"></div>'
      + '  <form class="pm-aw-form" id="pm-aw-form"><textarea id="pm-aw-input" rows="2" placeholder="Ask anything… I can guide you, explain fields, or open the right page/tab."></textarea><button type="submit">Send</button></form>'
      + '</div>';
    document.body.appendChild(root);

    $('#pm-aw-fab', root).addEventListener('click', function(){ var open=!isOpen(); saveOpen(open); render(); if(open){ syncState(); var i=$('#pm-aw-input',root); if(i) i.focus(); } });
    $('#pm-aw-close', root).addEventListener('click', function(){ saveOpen(false); render(); });
    $('#pm-aw-clear', root).addEventListener('click', function(){ clearChat(); trackAction({type:'clear_chat'}); });
    $('#pm-aw-writes-toggle', root).addEventListener('change', async function(e){
      var on = e.target.checked;
      try{
        var fd = new FormData();
        fd.append('csrf', getCsrf());
        fd.append('widget', '1');
        fd.append('enabled', on ? '1' : '0');
        await fetch('/assistant/writes-toggle', {method:'POST', body: fd, headers: {'X-Requested-With':'assistant-widget','Accept':'application/json'}});
      }catch(err){}
      syncState();
    });
    $('#pm-aw-form', root).addEventListener('submit', function(e){ e.preventDefault(); var i=$('#pm-aw-input',root); var v=i?i.value:''; if(i) i.value=''; sendMessage(v); });
    $('#pm-aw-input', root).addEventListener('keydown', function(e){ if(e.key==='Enter' && !e.shiftKey){ e.preventDefault(); $('#pm-aw-form',root).dispatchEvent(new Event('submit', {cancelable:true,bubbles:true})); } });

    document.addEventListener('click', function(e){
      var t=e.target; if(!t) return;
      var a = t.closest ? t.closest('a,button,[role="tab"]') : null;
      if(a){ var txt=(a.innerText||a.textContent||'').trim().replace(/\s+/g,' ').slice(0,80); trackAction({type:'click', text: txt, href: a.getAttribute && a.getAttribute('href') || ''}); }
    }, true);
    document.addEventListener('submit', function(e){
      var f=e.target; if(!f) return;
      var act=(f.getAttribute && f.getAttribute('action')) || '';
      trackAction({type:'submit', action: act});
    }, true);

    // Global Enter/Space activation for modal confirm buttons (robust under CI).
    document.addEventListener('keydown', function(e){
      var ae = document.activeElement;
      if (ae && ae.classList && ae.classList.contains('pm-aw-confirm') && (e.key==='Enter' || e.key===' ')) {
        e.preventDefault(); e.stopPropagation();
        confirmPending(ae.getAttribute('data-action-id'), ae);
      }
    });

    // Initial state sync (for shared session) and render
    syncState();
    render();

    // Keep in sync when returning to tab
    document.addEventListener('visibilitychange', function(){ if(!document.hidden && isOpen()) syncState(); });
  }

  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
