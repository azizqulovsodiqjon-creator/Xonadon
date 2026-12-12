"use strict";

  /* =========================================================
     HOME: VIP + oddiy grid
  ==========================================================*/
  // Same markup as the placeholders in templates/index.html (#regularGrid).
  function skeletonCards(n){
    var one = '<div class="listing skel" aria-hidden="true"><div class="thumb"></div><div class="body">' +
      '<div class="skel-line w40"></div><div class="skel-line w90"></div><div class="skel-line w60"></div></div></div>';
    return new Array(n + 1).join(one);
  }

  var CARD_HEART_SVG = '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20.5s-7.5-4.6-10-9.3C.5 7.8 2.3 4.5 5.6 4c2-.3 3.9.6 5 2.2C11.7 4.6 13.6 3.7 15.6 4c3.3.5 5.1 3.8 3.6 7.2-2.5 4.7-10 9.3-10 9.3z"/></svg>';
  var CARD_PIN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.5"/></svg>';

  // One card for every listing, VIP or not: photo, then the price, the title and one line of facts.
  function listingCard(l){
    var facts = [];
    if(l.rooms) facts.push('<span>' + l.rooms + ' xona</span>');
    if(l.area) facts.push('<span>' + l.area + (/^\d+([.,]\d+)?$/.test(String(l.area)) ? ' m²' : '') + '</span>');
    facts.push('<span>' + trValue(l.district) + '</span>');
    var tier = l.vip ? '<div class="vip-badge">VIP</div>' : (l.top ? '<div class="top-badge">TOP</div>' : '');
    var liked = myLikedIds.indexOf(l.id) !== -1;
    return '<button class="listing" data-id="' + l.id + '">' +
      '<div class="thumb"><img src="' + l.img + '" alt="" loading="lazy" decoding="async">' +
        (l.sold ? '<div class="sold-sticker">SOTILDI</div>' : '') +
        tier +
        // Shown only while the "Egasi" filter is on, so buyers can see at a glance whose listing
        // each card is - below the VIP/TOP badge when both apply, so they never overlap.
        (filterState.owner ? '<div class="owner-badge" style="top:' + (tier ? '42px' : '10px') + ';">' + displayName(l.seller) + '</div>' : '') +
        // a span, not a button: a button inside the card's own button would end the card early
        '<span class="card-like' + (liked ? ' liked' : '') + '" role="button" title="Yoqdi" data-like="' + l.id + '">' + CARD_HEART_SVG + '</span>' +
        '<div class="type-badge">' + trValue(l.type) + '</div>' +
      '</div>' +
      '<div class="body"><div class="price">' + formatPrice(l) + '</div>' +
      '<div class="desc">' + lt(l,'title') + '</div>' +
      '<div class="meta">' + CARD_PIN_SVG + '<span class="m-place">' + facts.join(' · ') + '</span></div></div>' +
    '</button>';
  }

  // The five kinds under the search field: how many listings each has, and which one is switched on.
  function syncCategoryTiles(){
    document.querySelectorAll('#catTiles .cat-tile').forEach(function(tile){
      var type = tile.getAttribute('data-cat-type'), deal = tile.getAttribute('data-cat-deal');
      tile.classList.toggle('active', deal ? filterState.deal === deal : filterState.type === type);
      var n = tile.querySelector('[data-cat-count]');
      if(n && listingsLoaded){
        n.textContent = listings.filter(function(l){ return deal ? l.deal === deal : l.typeKey === type; }).length;
      }
    });
    var total = document.getElementById('sideCount');
    if(total && listingsLoaded) total.textContent = listings.filter(function(l){ return !l.sold; }).length;
  }

  /* The VIP listings sit in one row that slides sideways. The arrows show only where there is
     more to see on that side, and the marks under the row say which screenful is on show. */
  function syncVipRow(){
    var row = document.getElementById('vipScroll');
    var prev = document.getElementById('vipPrev'), next = document.getElementById('vipNext'), dots = document.getElementById('vipDots');
    if(!row || !prev || !next || !dots) return;
    var width = row.clientWidth, most = row.scrollWidth - width;
    prev.classList.toggle('hidden', row.scrollLeft < 4);
    next.classList.toggle('hidden', row.scrollLeft > most - 4);
    var pages = width ? Math.min(8, Math.ceil(row.scrollWidth / width - 0.05)) : 0;
    if(pages < 2){ dots.innerHTML = ''; return; }
    var at = most > 0 ? Math.round(row.scrollLeft / most * (pages - 1)) : 0;
    if(dots.children.length !== pages) dots.innerHTML = new Array(pages + 1).join('<span></span>');
    for(var i = 0; i < pages; i++) dots.children[i].classList.toggle('on', i === at);
  }
  var vipRowBound = false;
  function bindVipRow(){
    var row = document.getElementById('vipScroll');
    if(vipRowBound || !row) return;
    vipRowBound = true;
    function slide(dir){ row.scrollBy({left: dir * row.clientWidth, behavior: 'smooth'}); }
    document.getElementById('vipPrev').addEventListener('click', function(){ slide(-1); });
    document.getElementById('vipNext').addEventListener('click', function(){ slide(1); });
    row.addEventListener('scroll', syncVipRow, {passive: true});
    window.addEventListener('resize', syncVipRow);
  }

  function renderPublic(){
    var vipWrap = document.getElementById('vipScroll');
    var regWrap = document.getElementById('regularGrid');
    syncCategoryTiles();
    if(!listingsLoaded){
      // The listings are still on their way (photos make the first answer heavy): keep the grey
      // placeholder cards the page came with, rather than saying there are no listings.
      if(!regWrap.querySelector('.skel')) regWrap.innerHTML = skeletonCards(8);
      document.getElementById('regularCount').textContent = '…';
      return;
    }
    var filtered = listings.filter(function(l){ return matchesFilters(l, filterState); });
    var vip = filtered.filter(function(l){ return l.vip; });
    var regular = filtered.filter(function(l){ return !l.vip; });
    // TOP listings always show ahead of plain ones in the grid, even if
    // they were posted more recently than a TOP one (recency within each
    // group is preserved since sort() is stable).
    regular.sort(function(a,b){ return (b.top?1:0) - (a.top?1:0); });

    vipWrap.innerHTML = vip.map(listingCard).join('');
    // no VIP listings right now -> no empty "VIP e'lonlar" block at all
    var vipSection = document.querySelector('.vip-section');
    if(vipSection) vipSection.classList.toggle('hidden', !vip.length);
    var vipCount = document.getElementById('vipCount');
    if(vipCount) vipCount.textContent = vip.length;
    vipWrap.scrollLeft = 0;
    bindVipRow();
    syncVipRow();

    if(!regular.length){
      regWrap.innerHTML = '<div class="empty-note empty-big"><span class="empty-ic"><svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/><path d="M8.5 11h5"/></svg></span>Bu tanlov bo\'yicha e\'lon yo\'q. Boshqa tuman, tur yoki narxni tanlab ko\'ring.</div>';
    } else {
      regWrap.innerHTML = regular.map(listingCard).join('');
    }

    document.getElementById('regularCount').textContent = regular.length;

    var cards = [];
    vipWrap.querySelectorAll('[data-id]').forEach(function(el){ cards.push(el); });
    regWrap.querySelectorAll('[data-id]').forEach(function(el){ cards.push(el); });
    cards.forEach(function(el){
      el.addEventListener('click', function(e){
        var heart = e.target.closest ? e.target.closest('.card-like') : null;
        if(heart){ likeFromCard(heart); return; }
        openDetail(Number(this.getAttribute('data-id')), false);
      });
    });
  }

  // The heart on a card: the same "Yoqdi" as on the listing's own page (once per person, sign-in needed).
  function likeFromCard(heart){
    if(heart.classList.contains('liked')) return;
    var id = Number(heart.getAttribute('data-like'));
    requireAuth(function(){
      heart.classList.add('liked');
      likeListing(id, function(newCount){
        var l = listings.filter(function(x){ return x.id === id; })[0];
        if(l && newCount != null) l.likesCount = newCount;
      });
    });
  }
