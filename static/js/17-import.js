"use strict";

  /* =========================================================
     IMPORT - Telegram kanallardagi uy-joy e'lonlari (listings/importer.py)
     Admin panel: kanallar ro'yxati, "hozir tekshirish", admin kutayotgan
     postlar (tuzatib chiqarish yoki rad etish) va oxirgi natijalar.
  ==========================================================*/
  var IMPORT_API = '/api/admin/imports/';
  var importPoll = null;

  function updateAdminImportCount(n){
    var el = document.getElementById('adminImportCount');
    if(!el) return;
    el.textContent = n;
    el.classList.toggle('hidden', !n);
  }
  function loadAdminImportCount(){
    fetch(IMPORT_API, {credentials: 'same-origin'}).then(function(r){ return r.ok ? r.json() : null; })
      .then(function(d){ if(d) updateAdminImportCount(d.queue.length); }).catch(function(){});
  }
  function importPost(path, body){
    return fetch(IMPORT_API + path, {
      method: 'POST', credentials: 'same-origin',
      headers: csrfHeaders({'Content-Type': 'application/json'}),
      body: JSON.stringify(body || {})
    }).then(function(r){ return r.json(); });
  }
  function importWhen(iso){
    if(!iso) return '—';
    var d = new Date(iso);
    if(isNaN(d)) return '—';
    var two = function(n){ return (n < 10 ? '0' : '') + n; };
    return two(d.getDate()) + '.' + two(d.getMonth() + 1) + ' ' + two(d.getHours()) + ':' + two(d.getMinutes());
  }
  var IMPORT_STATUS = {published: "Saytga chiqdi", rejected: "Rad etilgan", duplicate: "Takror", expired: "Muddati o'tdi"};
  var IMPORT_DEAL = {sotuv: "Sotuv", ijara: "Ijara", kunlik: "Kunlik ijara"};
  var IMPORT_TYPE = {kvartira: "Kvartira", hovli: "Hovli", tijorat: "Tijorat", yer: "Yer"};

  function importSourcesHtml(d){
    var rows = d.sources.map(function(s){
      return '<div class="imp-source">' +
        '<div class="imp-source-name"><b>' + escapeHtml(s.title || s.handle) + '</b> <span class="ai-muted">@' + escapeHtml(s.handle) + '</span>' +
          '<div class="ai-muted">Saytga chiqqan: ' + s.published + ' · kutmoqda: ' + s.review + ' · oxirgi tekshiruv: ' + importWhen(s.lastRunAt) +
          (s.lastError ? ' · <span class="imp-err">' + escapeHtml(s.lastError) + '</span>' : '') + '</div></div>' +
        '<div class="pay-actions">' +
          '<button class="qbtn" data-imp-toggle="' + s.id + '" data-active="' + (s.active ? '0' : '1') + '">' + (s.active ? "To'xtatish" : "Yoqish") + '</button>' +
          '<button class="qbtn del" data-imp-remove="' + s.id + '">Olib tashlash</button>' +
        '</div></div>';
    }).join('');
    var last = d.lastRun;
    var lastLine = last ? 'Oxirgi tekshiruv: ' + importWhen(last.at) + ' — yangi post: ' + last.new + ', saytga chiqdi: ' + last.published +
      ', admin kutmoqda: ' + last.review + ', takror: ' + last.duplicate +
      (last.errors && last.errors.length ? ' · <span class="imp-err">' + escapeHtml(last.errors[0]) + '</span>' : '') : "Hali tekshirilmagan.";
    return '<div class="imp-box">' +
      '<div class="imp-head"><b>Telegram kanallar</b>' +
        '<span class="ai-muted">' + (d.auto ? 'Har ' + d.everyHours + ' soatda o\'zi tekshiradi va ' + d.publishPerRun + ' tagacha e\'lon chiqaradi' : 'Avtomatik tekshiruv o\'chirilgan') +
          ' · to\'liq e\'lonlar TOP, har uchinchisi VIP bo\'lib chiqadi · oxirgi ' + d.maxAgeDays + ' kunlik postlar o\'qiladi · chiqqan e\'lon ' + d.keepDays + ' kundan keyin o\'chadi</span></div>' +
      (d.aiConfigured ? '' : '<div class="imp-warn">AI ulanmagan — import AI siz ishlamaydi. Serverga AI_API_KEY qo\'shilishi kerak.</div>') +
      (rows || '<div class="ai-muted" style="padding:8px 0;">Hali kanal qo\'shilmagan.</div>') +
      '<div class="imp-add">' +
        '<input id="impHandle" class="imp-input" placeholder="@kanal_nomi yoki t.me/kanal_nomi" autocomplete="off">' +
        '<button class="qbtn approve" id="impAddBtn">Kanal qo\'shish</button>' +
        '<button class="qbtn" id="impRunBtn"' + (d.running ? ' disabled' : '') + '>' + (d.running ? 'Tekshirilmoqda...' : 'Hozir tekshirish') + '</button>' +
        '<button class="qbtn" id="impAutoBtn" data-auto="' + (d.auto ? '0' : '1') + '">' + (d.auto ? "Avtomatni o'chirish" : "Avtomatni yoqish") + '</button>' +
      '</div>' +
      '<label class="imp-check"><input type="checkbox" id="impLooseMap"' + (d.looseMap ? ' checked' : '') + '> ' +
        'Manzili yozilgan, lekin xaritadan topilmagan e\'lonlar ham o\'zi chiqsin (xaritada taxminiy joy ko\'rsatiladi)</label>' +
      '<div class="ai-muted" style="margin-top:8px;">' + lastLine + '</div>' +
    '</div>';
  }

  function importQueueHtml(d){
    if(!d.queue.length) return '<div class="empty-admin" style="padding:30px 20px;">Admin kutayotgan post yo\'q.</div>';
    return '<div class="imp-title">Admin kutayotgan postlar (' + d.queue.length + ')</div>' +
      '<div class="ai-muted" style="margin-bottom:10px;">Bu postlarda nimadir yetishmaydi yoki shubhali. Kerak bo\'lsa tuzating va chiqaring, yoki rad eting.</div>' +
      d.queue.map(function(q){
        var f = q.fields || {};
        var opts = d.districts.map(function(x){ return '<option' + (x === f.district ? ' selected' : '') + '>' + escapeHtml(x) + '</option>'; }).join('');
        return '<div class="pay-row imp-item" data-imp-item="' + q.id + '">' +
          (q.photo ? '<img class="imp-photo" src="' + q.photo + '" alt="">' : '<div class="imp-photo imp-nophoto">Rasm yo\'q</div>') +
          '<div class="queue-info pay-info imp-info">' +
            '<div class="qseller">' + escapeHtml(q.source) + ' · ' + importWhen(q.postedAt) + ' · ' + (IMPORT_DEAL[f.deal] || '') + ' · ' + (IMPORT_TYPE[f.type_key] || '') +
              (q.photoCount ? ' · ' + q.photoCount + ' ta rasm' : '') +
              (q.url ? ' · <a href="' + escapeHtml(q.url) + '" target="_blank" rel="noopener">Postni ochish</a>' : '') + '</div>' +
            '<div class="ai-reasons">' + (q.reasons || []).map(function(x){ return '<span>' + escapeHtml(x) + '</span>'; }).join('') + '</div>' +
            '<input class="imp-input" data-f="title" maxlength="100" placeholder="Sarlavha" value="' + escapeHtml(f.title || '') + '">' +
            '<textarea class="imp-input" data-f="desc" rows="3" placeholder="Tavsif">' + escapeHtml(f.desc || '') + '</textarea>' +
            '<div class="imp-grid">' +
              '<input class="imp-input" data-f="price" inputmode="numeric" placeholder="Narx" value="' + escapeHtml(f.price == null ? '' : String(f.price)) + '">' +
              '<select class="imp-input" data-f="currency"><option value="ye"' + (f.currency !== 'uzs' ? ' selected' : '') + '>y.e.</option><option value="uzs"' + (f.currency === 'uzs' ? ' selected' : '') + '>so\'m</option></select>' +
              '<input class="imp-input" data-f="phone" inputmode="tel" placeholder="Telefon" value="' + escapeHtml(f.phone ? '+998' + f.phone : '') + '">' +
              '<select class="imp-input" data-f="district"><option value="">Tuman...</option>' + opts + '</select>' +
              '<input class="imp-input" data-f="rooms" inputmode="numeric" placeholder="Xona" value="' + escapeHtml(f.rooms == null ? '' : String(f.rooms)) + '">' +
              '<input class="imp-input" data-f="area" inputmode="numeric" placeholder="Maydon, m²" value="' + escapeHtml(f.area ? String(f.area) : '') + '">' +
              '<select class="imp-input" data-f="tier" title="E\'lon turi"><option value="regular">Oddiy e\'lon</option><option value="top">TOP</option><option value="vip">VIP</option></select>' +
            '</div>' +
            '<details class="imp-orig"><summary>Postning asl matni</summary><div class="qdesc">' + escapeHtml(q.text).replace(/\n/g, '<br>') + '</div></details>' +
          '</div>' +
          '<div class="pay-actions">' +
            '<button class="qbtn approve" data-imp-decide="publish">Saytga chiqarish</button>' +
            '<button class="qbtn del" data-imp-decide="reject">Rad etish</button>' +
          '</div>' +
        '</div>';
      }).join('');
  }

  function importRecentHtml(d){
    if(!d.recent.length) return '';
    return '<div class="imp-title">Oxirgi natijalar</div><div class="imp-box">' + d.recent.map(function(r){
      var f = r.fields || {};
      return '<div class="imp-recent">' +
        '<span class="imp-badge imp-' + r.status + '">' + (IMPORT_STATUS[r.status] || r.status) + '</span> ' +
        (r.listingId ? '<a href="#" data-imp-open="' + r.listingId + '">' + escapeHtml(f.title || '—') + '</a>' : escapeHtml(f.title || '—')) +
        ' <span class="ai-muted">' + escapeHtml(r.source) + ' · ' + importWhen(r.createdAt) + '</span></div>';
    }).join('') + '</div>';
  }

  function renderAdminImports(){
    var wrap = document.getElementById('adminContent');
    if(importPoll){ clearTimeout(importPoll); importPoll = null; }
    if(!wrap.querySelector('.imp-box')) wrap.innerHTML = '<div class="empty-admin">Yuklanmoqda...</div>';
    fetch(IMPORT_API, {credentials: 'same-origin'}).then(function(r){
      if(!r.ok) throw new Error('imports HTTP ' + r.status);
      return r.json();
    }).then(function(d){
      if(adminTab !== 'import') return;
      updateAdminImportCount(d.queue.length);
      wrap.innerHTML = importSourcesHtml(d) + importQueueHtml(d) + importRecentHtml(d);
      importBind(wrap);
      // while a check is running, look again every few seconds so new results show up by themselves
      if(d.running) importPoll = setTimeout(function(){ if(adminTab === 'import' && !importEditing(wrap)) renderAdminImports(); }, 6000);
    }).catch(function(){ wrap.innerHTML = '<div class="empty-admin">Yuklashda xato yuz berdi.</div>'; });
  }
  // Do not redraw the list under the admin's hands while they are typing a correction.
  function importEditing(wrap){
    var el = document.activeElement;
    return !!(el && wrap.contains(el) && el.classList.contains('imp-input') && el.id !== 'impHandle');
  }

  function importBind(wrap){
    var add = wrap.querySelector('#impAddBtn');
    var handle = wrap.querySelector('#impHandle');
    var addNow = function(){
      var value = handle.value.trim();
      if(!value){ handle.focus(); return; }
      add.disabled = true;
      importPost('source/', {handle: value}).then(function(d){
        if(!d.ok){ toast(d.error || "Xato yuz berdi."); add.disabled = false; return; }
        toast("Kanal qo'shildi: " + (d.title || value));
        renderAdminImports();
      }).catch(function(){ toast("Xato yuz berdi."); add.disabled = false; });
    };
    add.addEventListener('click', addNow);
    handle.addEventListener('keydown', function(e){ if(e.key === 'Enter') addNow(); });

    wrap.querySelector('#impRunBtn').addEventListener('click', function(){
      var btn = this;
      btn.disabled = true;
      importPost('run/', {}).then(function(d){
        if(!d.ok){ toast(d.error || "Xato yuz berdi."); btn.disabled = false; return; }
        toast("Tekshiruv boshlandi. Bir-ikki daqiqada natija shu yerda ko'rinadi.");
        btn.textContent = 'Tekshirilmoqda...';
        importPoll = setTimeout(renderAdminImports, 5000);
      }).catch(function(){ toast("Xato yuz berdi."); btn.disabled = false; });
    });
    wrap.querySelector('#impAutoBtn').addEventListener('click', function(){
      importPost('run/', {auto: this.getAttribute('data-auto') === '1'}).then(function(){ renderAdminImports(); });
    });
    wrap.querySelector('#impLooseMap').addEventListener('change', function(){
      importPost('run/', {looseMap: this.checked}).then(function(){ renderAdminImports(); });
    });
    wrap.querySelectorAll('[data-imp-toggle]').forEach(function(b){
      b.addEventListener('click', function(){
        importPost('source/', {id: Number(this.getAttribute('data-imp-toggle')), active: this.getAttribute('data-active') === '1'})
          .then(function(){ renderAdminImports(); });
      });
    });
    wrap.querySelectorAll('[data-imp-remove]').forEach(function(b){
      b.addEventListener('click', function(){
        if(!confirm("Kanal ro'yxatdan olib tashlansinmi? Saytga chiqqan e'lonlari qoladi.")) return;
        importPost('source/', {id: Number(this.getAttribute('data-imp-remove')), 'delete': true}).then(function(){ renderAdminImports(); });
      });
    });
    wrap.querySelectorAll('[data-imp-open]').forEach(function(a){
      a.addEventListener('click', function(e){ e.preventDefault(); openDetail(Number(this.getAttribute('data-imp-open')), false); });
    });
    wrap.querySelectorAll('[data-imp-decide]').forEach(function(b){
      b.addEventListener('click', function(){
        var row = this.closest('[data-imp-item]');
        var decision = this.getAttribute('data-imp-decide');
        if(decision === 'reject' && !confirm("Bu post rad etilsinmi?")) return;
        var fields = {};
        row.querySelectorAll('[data-f]').forEach(function(el){ fields[el.getAttribute('data-f')] = el.value.trim(); });
        var buttons = row.querySelectorAll('button');
        buttons.forEach(function(x){ x.disabled = true; });
        importPost(row.getAttribute('data-imp-item') + '/decide/', {decision: decision, fields: fields}).then(function(d){
          if(!d.ok){ toast(d.error || "Xato yuz berdi."); buttons.forEach(function(x){ x.disabled = false; }); return; }
          toast(decision === 'publish' ? "E'lon saytga chiqdi." : "Post rad etildi.");
          if(decision === 'publish') loadListings(function(){ renderAdmin(); }); else renderAdminImports();
        }).catch(function(){ toast("Xato yuz berdi."); buttons.forEach(function(x){ x.disabled = false; }); });
      });
    });
  }
