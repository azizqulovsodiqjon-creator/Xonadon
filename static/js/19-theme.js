// Design picker: the visitor chooses how the site is coloured.
// A choice only swaps colour variables (see "Design picker" in style.css), so nothing
// on the page moves; it is applied at once and kept in this browser (localStorage).
// Each choice is shown as a small picture of the site drawn in its own colours.
(function(){
  var KEY = 'jj_theme';
  // 'ny' exists only while the New Year look is switched on (18-newyear.js)
  var THEMES = [
    {id: 'ny', name: 'Yangi yil'},
    {id: 'blue', name: "Klassik ko'k"},
    {id: 'night', name: 'Tungi'},
    {id: 'emerald', name: 'Zumrad'},
    {id: 'violet', name: 'Binafsha'},
    {id: 'sand', name: 'Issiq qum'}
  ].filter(function(t){ return t.id !== 'ny' || !!window.nyTheme; });

  function known(id){ return THEMES.some(function(t){ return t.id === id; }); }
  function saved(){
    var v = null;
    try { v = localStorage.getItem(KEY); } catch(e){}
    return known(v) ? v : null;
  }
  // with nothing chosen yet the site looks as it always did: New Year while it is on, else classic
  function current(){ return saved() || (window.nyTheme ? 'ny' : fallback()); }
  function fallback(){ return document.body.classList.contains('dark') ? 'night' : 'blue'; }

  function apply(id, keep){
    var body = document.body, moon = document.getElementById('darkToggle');
    if(id === 'ny' && window.nyTheme){
      body.removeAttribute('data-theme');
      window.nyTheme.on();
    } else {
      if(window.nyTheme) window.nyTheme.off();
      var night = id === 'night';
      body.classList.toggle('dark', night);
      if(moon) moon.classList.toggle('mode-active', night);
      if(id === 'blue' || night) body.removeAttribute('data-theme'); else body.setAttribute('data-theme', id);
    }
    if(keep){ try { localStorage.setItem(KEY, id); } catch(e){} }
    mark(id);
  }

  var modal = null;
  function preview(id){
    return '<span class="theme-prev" data-theme="' + id + '" aria-hidden="true">' +
      '<i class="tp-side"><i class="tp-logo"></i><i class="tp-nav on"></i><i class="tp-nav"></i><i class="tp-nav"></i><i class="tp-post"></i></i>' +
      '<i class="tp-main"><i class="tp-top"><i class="tp-search"></i><i class="tp-cta"></i></i>' +
      '<i class="tp-tiles"><i></i><i></i><i></i><i></i></i><i class="tp-h"></i>' +
      '<i class="tp-cards">' + [0, 1, 2].map(function(){ return '<i class="tp-card"><i class="tp-img"></i><i class="tp-l1"></i><i class="tp-l2"></i></i>'; }).join('') + '</i></i>' +
      '<i class="tp-extra tp-snow"></i><i class="tp-extra tp-fir"></i><i class="tp-extra tp-ice"></i></span>';
  }
  function mark(id){
    if(!modal) return;
    modal.querySelectorAll('.theme-card').forEach(function(c){
      var on = c.getAttribute('data-pick') === id;
      c.classList.toggle('sel', on);
      c.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  function build(){
    modal = document.createElement('div');
    modal.className = 'theme-modal hidden';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-label', "Sayt ko'rinishi");
    modal.innerHTML = '<div class="theme-sheet">' +
      '<div class="theme-head"><div><div class="theme-title">Sayt ko\'rinishini tanlang</div>' +
      '<div class="theme-sub">Tanlaganingiz shu zahoti qo\'llanadi va shu qurilmada saqlanadi.</div></div>' +
      '<button type="button" class="theme-close" aria-label="Yopish">&times;</button></div>' +
      '<div class="theme-grid">' + THEMES.map(function(t){
        return '<button type="button" class="theme-card" data-pick="' + t.id + '">' + preview(t.id) +
          '<span class="theme-name"><span>' + t.name + '</span><span class="theme-tick">&#10003; <span>Tanlangan</span></span></span></button>';
      }).join('') + '</div></div>';
    document.body.appendChild(modal);
    modal.addEventListener('click', function(e){
      var card = e.target.closest ? e.target.closest('.theme-card') : null;
      if(card){ apply(card.getAttribute('data-pick'), true); return; }
      if(e.target === modal || (e.target.closest && e.target.closest('.theme-close'))) close();
    });
    document.addEventListener('keydown', function(e){ if(e.key === 'Escape') close(); });
  }
  function open(){
    if(!modal) build();
    modal.classList.remove('hidden');
    mark(current());
    if(typeof applyLang === 'function' && typeof currentLang === 'string'){ try { applyLang(currentLang); } catch(e){} }
  }
  function close(){ if(modal) modal.classList.add('hidden'); }

  // a look chosen earlier comes back on every visit
  var first = saved();
  if(first && first !== 'ny') apply(first, false);

  var btn = document.getElementById('themeBtn');
  if(btn) btn.addEventListener('click', open);
  // the same picker from the profile menu
  var navBtn = document.getElementById('themeNavBtn');
  if(navBtn) navBtn.addEventListener('click', open);
  window.siteTheme = {open: open, apply: function(id){ if(known(id)) apply(id, true); }, current: current};
})();
