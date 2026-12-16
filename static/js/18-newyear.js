// New Year background. Draws one decorative layer BEHIND the page (see static/ny.css):
// nothing on the page moves and nothing is covered.
//
// Which of the ten pictures is shown:
//   ?ny=3 in the address  -> picture 3 (for looking at the variants; ?ny=0 switches it off)
//   otherwise NY_THEME    -> the picture every visitor sees; 0 means "off" (set it back to 0 after the holidays)
(function(){
  var NY_THEME = 1;

  var me = document.currentScript;
  var m = /[?&]ny=(\d+)/.exec(location.search);
  var n = m ? parseInt(m[1], 10) : NY_THEME;
  var THEMES = {
    1: ['icepro', 'flakes', 'stars', 'scene'],   // Qorli tun: navy and gold, the richest one
    2: ['ice', 'flakes'],                        // Muzli ko'k
    3: ['garland', 'flakes', 'trees'],           // Qizil bayram
    4: ['flakes', 'drift'],                      // Oq qish
    5: ['garland', 'stars'],                     // Archa chiroqlari
    6: ['stars', 'goldconf'],                    // Oltin tun
    7: ['aurora', 'flakes'],                     // Shimol yog'dusi
    8: ['flakes', 'town'],                       // Qorli mahalla
    9: ['pattern', 'stars'],                     // Milliy naqsh
    10: ['garland', 'conf', 'gifts']             // Bayram sovg'alari
  };
  // night: the theme opens in the site's night colours (the moon button still switches to day)
  // side: the left menu of wide screens gets the tree scene in its empty part
  var OPTIONS = { 1: { night: true, side: true } };
  var parts = THEMES[n], opt = OPTIONS[n] || {};
  if(!parts || !me) return;

  var small = window.innerWidth <= 820;
  var seed = 7 + n * 13;
  function rnd(){ seed = (seed * 9301 + 49297) % 233280; return seed / 233280; }
  function r1(v){ return Math.round(v * 10) / 10; }

  // a strip that repeats sideways at its natural size, whatever the screen width
  function strip(cls, id, w, h, inner, scale){
    var s = scale || 1;
    return '<svg class="' + cls + '" width="100%" height="' + Math.round(h * s) + '" aria-hidden="true"><defs><pattern id="' + id + '" width="' + w + '" height="' + (h + 12) +
      '" patternUnits="userSpaceOnUse"' + (s !== 1 ? ' patternTransform="scale(' + s + ')"' : '') + '>' + inner + '</pattern></defs><rect width="100%" height="100%" fill="url(#' + id + ')"/></svg>';
  }

  function ice(){
    var W = 260, top = 11, x = W, i = 0, p = 'M0 0H' + W + 'V' + top, hi = '';
    var ws = [14,9,18,11,7,16,12,20,8,13,17,10,15,9,19,12,6,14,11,19];
    var hs = [26,14,38,20,10,32,18,42,12,24,34,16,28,13,40,22,9,30,17,36];
    while(x > 0.5){
      var w = ws[i % 20], h = hs[i % 20];
      p += 'Q' + r1(x - w * 0.12) + ' ' + r1(top + h * 0.55) + ' ' + r1(x - w / 2) + ' ' + (top + h) + 'Q' + r1(x - w * 0.88) + ' ' + r1(top + h * 0.55) + ' ' + (x - w) + ' ' + top;
      if(w > 10) hi += 'M' + r1(x - w * 0.62) + ' ' + (top + 2) + 'L' + r1(x - w * 0.54) + ' ' + r1(top + h * 0.5);
      x -= w; i++;
    }
    var cap = 'M0 0H260V8Q247 14 234 9T208 9T182 10T156 8T130 10T104 9T78 10T52 8T26 10T0 8Z';
    return strip('ny-top', 'nyIce', W, 56, '<path class="ic" d="' + p + 'Z"/><path class="ih" d="' + hi + '"/><path class="sn" d="' + cap + '"/>', small ? 0.6 : 0.85);
  }

  function garland(){
    var o = '<path class="w" d="M0 7Q70 50 140 7Q210 50 280 7"/>', k = 0;
    [0, 140].forEach(function(x0){
      [0.1, 0.3, 0.5, 0.7, 0.9].forEach(function(t){
        var x = x0 + 140 * t, y = 7 + 86 * (1 - t) * t;           // point on the hanging wire
        o += '<g transform="translate(' + r1(x) + ',' + r1(y) + ')"><rect class="cap" x="-2.2" y="-1" width="4.4" height="4.5" rx="1"/>' +
          '<ellipse class="b' + (k % 5 + 1) + ' ' + (k % 2 ? 'ba' : 'bb') + '" cx="0" cy="9.5" rx="4.6" ry="6.4"/></g>';
        k++;
      });
    });
    return strip('ny-top', 'nyGar', 280, 50, o, small ? 0.5 : 0.6);
  }

  function pattern(){
    var o = '<rect class="pb" width="72" height="34"/><rect class="pl" y="2" width="72" height="1.4"/><rect class="pl" y="30.6" width="72" height="1.4"/>' +
      '<rect class="pg" x="27" y="8" width="18" height="18"/><rect class="pg" x="27" y="8" width="18" height="18" transform="rotate(45 36 17)"/>' +
      '<circle class="pt" cx="36" cy="17" r="3.4"/><path class="pt" d="M0 12 5 17 0 22ZM72 12 67 17 72 22Z"/><circle class="pl" cx="9.5" cy="17" r="1.6"/><circle class="pl" cx="62.5" cy="17" r="1.6"/>';
    return strip('ny-top', 'nyPat', 72, 34, o, small ? 0.35 : 0.47);
  }

  function tree(cx, by, s){
    var o = '', tiers = 4, th = 58 * s, tw = 30 * s, step = 36 * s, top = by - (th + step * (tiers - 1)) - 6 * s, i;
    o += '<rect class="tr" x="' + r1(cx - 6 * s) + '" y="' + r1(by - 12 * s) + '" width="' + r1(12 * s) + '" height="' + r1(16 * s) + '"/>';
    for(i = tiers - 1; i >= 0; i--){
      var y = top + i * step, w = tw + i * 17 * s;
      o += '<path class="t' + (i % 2 ? 1 : 2) + '" d="M' + cx + ' ' + r1(y) + 'L' + r1(cx + w) + ' ' + r1(y + th) + 'Q' + cx + ' ' + r1(y + th + 12 * s) + ' ' + r1(cx - w) + ' ' + r1(y + th) + 'Z"/>';
      o += '<path class="sn" d="M' + cx + ' ' + r1(y) + 'L' + r1(cx + w * 0.5) + ' ' + r1(y + th * 0.5) + 'Q' + r1(cx + w * 0.3) + ' ' + r1(y + th * 0.42) + ' ' + r1(cx + w * 0.18) + ' ' + r1(y + th * 0.56) +
        'Q' + cx + ' ' + r1(y + th * 0.36) + ' ' + r1(cx - w * 0.18) + ' ' + r1(y + th * 0.56) + 'Q' + r1(cx - w * 0.3) + ' ' + r1(y + th * 0.42) + ' ' + r1(cx - w * 0.5) + ' ' + r1(y + th * 0.5) + 'Z"/>';
    }
    [[-0.25,1.25,0],[0.3,1.05,1],[-0.05,1.9,2],[0.42,2.1,0],[-0.5,2.35,1],[0.1,2.85,2],[-0.6,3.3,0],[0.6,3.2,1],[-0.15,3.6,2]].forEach(function(p){
      o += '<circle class="o' + p[2] + '" cx="' + r1(cx + p[0] * tw * 1.6) + '" cy="' + r1(top + p[1] * step + th * 0.1) + '" r="' + r1(4.2 * s) + '"/>';
    });
    o += '<path class="st" transform="translate(' + cx + ',' + r1(top - 4 * s) + ') scale(' + s + ')" d="M0-13 3.5-4.5 12.5-4 5.5 1.8 7.8 10.5 0 5.6-7.8 10.5-5.5 1.8-12.5-4-3.5-4.5Z"/>';
    return o;
  }
  function gift(x, y, w, h, c){
    return '<rect class="g' + c + '" x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="2"/><rect class="g' + c + '" x="' + (x - 2) + '" y="' + (y - 5) + '" width="' + (w + 4) + '" height="7" rx="2"/>' +
      '<rect class="rb" x="' + r1(x + w / 2 - 2.5) + '" y="' + (y - 5) + '" width="5" height="' + (h + 5) + '"/><circle class="rb" cx="' + r1(x + w / 2 - 4) + '" cy="' + (y - 8) + '" r="4"/><circle class="rb" cx="' + r1(x + w / 2 + 4) + '" cy="' + (y - 8) + '" r="4"/>';
  }
  function corner(side, w, h, inner){
    return '<svg class="ny-corner ' + side + '" viewBox="0 0 ' + w + ' ' + h + '" aria-hidden="true">' + inner + '</svg>';
  }
  function trees(){
    return corner('l', 230, 250, '<ellipse class="sn2" cx="110" cy="252" rx="160" ry="24"/>' + tree(96, 236, 1) + tree(184, 240, 0.55) + '<ellipse class="sn" cx="104" cy="254" rx="150" ry="18"/>' + gift(14, 212, 32, 26, 0) + gift(50, 222, 22, 18, 1)) +
      corner('r', 170, 190, '<ellipse class="sn2" cx="90" cy="192" rx="120" ry="20"/>' + tree(92, 178, 0.72) + '<ellipse class="sn" cx="96" cy="194" rx="110" ry="15"/>' + gift(20, 156, 28, 24, 1) + gift(128, 164, 20, 16, 0));
  }
  function gifts(){
    return corner('l', 230, 150, '<ellipse class="sn2" cx="100" cy="152" rx="150" ry="20"/>' + gift(20, 92, 58, 50, 0) + gift(84, 110, 40, 32, 1) + gift(130, 120, 28, 22, 2) + '<ellipse class="sn" cx="100" cy="154" rx="140" ry="13"/>') +
      corner('r', 170, 130, '<ellipse class="sn2" cx="90" cy="132" rx="120" ry="18"/>' + gift(30, 84, 34, 28, 2) + gift(72, 70, 50, 44, 1) + gift(128, 96, 24, 18, 0) + '<ellipse class="sn" cx="92" cy="134" rx="110" ry="12"/>');
  }

  function drift(){
    return '<svg class="ny-bottom" viewBox="0 0 600 90" preserveAspectRatio="none" height="' + (small ? 64 : 90) + '" aria-hidden="true">' +
      '<path class="sn2" d="M0 90V34Q60 6 130 28T270 22T410 30T540 16T600 26V90Z"/><path class="sn" d="M0 90V52Q80 26 160 46T320 40T470 50T600 38V90Z"/></svg>';
  }

  function town(){
    var o = '', i;
    function roofSnow(x, w, y, rh){ return '<path class="sn" d="M' + (x + w / 2) + ' ' + (y - rh - 3) + 'L' + (x + w + 7) + ' ' + (y + 1) + 'Q' + (x + w * 0.75) + ' ' + (y - rh * 0.35) + ' ' + (x + w / 2) + ' ' + (y - rh * 0.55) + 'Q' + (x + w * 0.25) + ' ' + (y - rh * 0.35) + ' ' + (x - 7) + ' ' + (y + 1) + 'Z"/>'; }
    function house(x, w, h, rh, c){
      var y = 112 - h, s = '<rect class="h' + c + '" x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '"/><path class="rf" d="M' + (x - 6) + ' ' + y + 'L' + (x + w / 2) + ' ' + (y - rh) + 'L' + (x + w + 6) + ' ' + y + 'Z"/>' + roofSnow(x, w, y, rh);
      s += '<rect class="wl" x="' + (x + 8) + '" y="' + (y + 10) + '" width="11" height="12" rx="1"/><rect class="wl" x="' + (x + w - 19) + '" y="' + (y + 10) + '" width="11" height="12" rx="1"/>';
      s += '<rect class="rf" x="' + r1(x + w / 2 - 6) + '" y="' + (112 - 20) + '" width="12" height="20" rx="1"/>';
      return s;
    }
    function block(x, w, h){
      var y = 112 - h, s = '<rect class="h2" x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '"/><rect class="sn" x="' + (x - 3) + '" y="' + (y - 5) + '" width="' + (w + 6) + '" height="7" rx="3.5"/>', r, c;
      for(r = 0; r < Math.floor((h - 14) / 16); r++) for(c = 0; c < Math.floor((w - 8) / 14); c++)
        s += '<rect class="' + ((r * 3 + c * 5) % 4 === 0 ? 'rf' : 'wl') + '" x="' + (x + 7 + c * 14) + '" y="' + (y + 9 + r * 16) + '" width="8" height="9" rx="1"/>';
      return s;
    }
    o += house(12, 62, 44, 26, 1) + block(92, 50, 84) + house(160, 72, 40, 30, 1) + block(252, 64, 66) + house(334, 58, 50, 24, 1) + block(408, 44, 96) + house(468, 66, 42, 28, 1);
    o += '<path class="sn" d="M0 120V108Q40 98 90 106T190 104T290 108T390 103T480 107T540 104V120Z"/>';
    return strip('ny-bottom', 'nyTown', 540, 120, o, small ? 0.6 : 1);
  }

  // snow falls thicker and a little faster than confetti; n sets the number for a narrow place
  var FLAKE = '<svg viewBox="0 0 24 24"><path d="M12 2v20M3.3 7l17.4 10M3.3 17 20.7 7M12 5.4 9.8 3.2M12 5.4l2.2-2.2M12 18.6l-2.2 2.2M12 18.6l2.2 2.2M6.3 8.7l-3 .8M6.3 8.7l-.8-3M17.7 15.3l3-.8M17.7 15.3l.8 3M6.3 15.3l-3-.8M6.3 15.3l-.8 3M17.7 8.7l3 .8M17.7 8.7l.8-3"/></svg>';
  function flakes(kind, n){
    var count = n || (kind ? (small ? 16 : 30) : (small ? 28 : 56)), o = '<div class="ny-flakes">', i;
    var cols = kind === 'goldconf' ? ['#D4AF37', '#F2D680', '#B8891A', '#FFF1B8'] : ['#E24B4A', '#F2C14E', '#1D9E75', '#4F9DFF', '#E86FA6'];
    for(i = 0; i < count; i++){
      var dur = kind ? 13 + rnd() * 16 : 9 + rnd() * 11, st = 'left:' + r1(rnd() * 100) + '%;--t:' + r1(dur) + 's;--dl:-' + r1(rnd() * dur) + 's;--sx:' + Math.round(rnd() * 60 - 30) + 'px;--y:' + Math.round(rnd() * 90) + 'vh;';
      if(kind){
        o += '<i class="c" style="' + st + 'width:' + (5 + Math.round(rnd() * 3)) + 'px;height:' + (9 + Math.round(rnd() * 5)) + 'px;background:' + cols[i % cols.length] + '"></i>';
      } else if(i % 3 === 0){
        var big = Math.round((small ? 12 : 15) + rnd() * 11);
        o += '<i class="f" style="' + st + 'width:' + big + 'px;height:' + big + 'px;--o:' + r1(0.6 + rnd() * 0.35) + '">' + FLAKE + '</i>';
      } else {
        var dot = Math.round(3 + rnd() * 5);
        o += '<i style="' + st + 'width:' + dot + 'px;height:' + dot + 'px;--o:' + r1(0.45 + rnd() * 0.45) + '"></i>';
      }
    }
    return o + '</div>';
  }

  function stars(){
    var count = small ? 8 : 20, o = '<div class="ny-stars">', i;
    for(i = 0; i < count; i++)
      o += '<i style="left:' + r1(rnd() * 98) + '%;top:' + r1(rnd() * rnd() * 96) + '%;--s:' + Math.round(8 + rnd() * 9) + 'px;--t:' + r1(2.2 + rnd() * 3) + 's;--dl:-' + r1(rnd() * 4) + 's"></i>';
    return o + '</div>';
  }

  /* ---- the rich pieces of theme 1: shaded icicles, a lit tree, a lantern, gifts ---- */

  // gradients and glows shared by one drawing; P keeps the ids of two drawings apart
  function defs(P){
    return '<defs>' +
      '<linearGradient id="' + P + 'ta" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3FA06A"/><stop offset="1" stop-color="#12482E"/></linearGradient>' +
      '<linearGradient id="' + P + 'tb" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2F8857"/><stop offset="1" stop-color="#0C3521"/></linearGradient>' +
      '<linearGradient id="' + P + 'sn" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFFFFF"/><stop offset="1" stop-color="#CFE0EE"/></linearGradient>' +
      '<radialGradient id="' + P + 'or" cx=".35" cy=".3" r=".8"><stop offset="0" stop-color="#FF9A8F"/><stop offset=".45" stop-color="#D32F2F"/><stop offset="1" stop-color="#7A1212"/></radialGradient>' +
      '<radialGradient id="' + P + 'og" cx=".35" cy=".3" r=".8"><stop offset="0" stop-color="#FFF6CF"/><stop offset=".45" stop-color="#E3B93C"/><stop offset="1" stop-color="#8A6410"/></radialGradient>' +
      '<linearGradient id="' + P + 'gl" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#8C6B12"/><stop offset=".38" stop-color="#F7DE85"/><stop offset=".7" stop-color="#D4AF37"/><stop offset="1" stop-color="#7A5A0E"/></linearGradient>' +
      '<radialGradient id="' + P + 'gs" cx=".5" cy=".55" r=".6"><stop offset="0" stop-color="#FFF6D2"/><stop offset=".5" stop-color="#F6B545"/><stop offset="1" stop-color="#A45A0E"/></radialGradient>' +
      '<radialGradient id="' + P + 'ha"><stop offset="0" stop-color="#FFC154" stop-opacity=".6"/><stop offset="1" stop-color="#FFC154" stop-opacity="0"/></radialGradient>' +
      '<linearGradient id="' + P + 'gr" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#5E0E18"/><stop offset="1" stop-color="#A31F2C"/></linearGradient>' +
      '<linearGradient id="' + P + 'gg" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#0B3F2B"/><stop offset="1" stop-color="#1A6E4D"/></linearGradient>' +
      '<filter id="' + P + 'bl" x="-80%" y="-80%" width="260%" height="260%"><feGaussianBlur stdDeviation="1.7" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>' +
      '</defs>';
  }

  function icePro(scale, id){
    var W = 300, top = 12, x = W, i = 0, p = 'M0 0H' + W + 'V' + top, hi = '';
    var ws = [16,10,22,12,8,18,14,24,9,15,20,11,17,10,22,13,7,16,12,24];
    var hs = [34,16,52,24,12,40,22,58,14,30,46,18,36,15,54,26,11,38,20,50];
    while(x > 0.5){
      var w = ws[i % 20], h = hs[i % 20];
      p += 'C' + r1(x - w * 0.1) + ' ' + r1(top + h * 0.5) + ' ' + r1(x - w * 0.42) + ' ' + r1(top + h * 0.8) + ' ' + r1(x - w / 2) + ' ' + (top + h) +
        'C' + r1(x - w * 0.58) + ' ' + r1(top + h * 0.8) + ' ' + r1(x - w * 0.9) + ' ' + r1(top + h * 0.5) + ' ' + (x - w) + ' ' + top;
      if(w > 11) hi += 'M' + r1(x - w * 0.66) + ' ' + (top + 3) + 'L' + r1(x - w * 0.55) + ' ' + r1(top + h * 0.55);
      x -= w; i++;
    }
    var inner = '<linearGradient id="' + id + 'g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#F6FBFF"/><stop offset=".4" stop-color="#A5CFF1"/><stop offset=".8" stop-color="#7FB5E4"/><stop offset="1" stop-color="#E8F5FF"/></linearGradient>';
    var body = '<path d="' + p + 'Z" fill="url(#' + id + 'g)" fill-opacity=".92" stroke="#FFFFFF" stroke-opacity=".55" stroke-width=".7"/>' +
      '<path d="' + hi + '" fill="none" stroke="#FFFFFF" stroke-opacity=".9" stroke-width="1.5" stroke-linecap="round"/>' +
      '<path d="M0 0H300V11Q286 18 270 12T240 12T208 13T178 11T150 13T120 12T90 13T60 11T30 13T0 11Z" fill="#D5E6F4"/>' +
      '<path d="M0 0H300V8Q286 15 270 9T240 9T208 10T178 8T150 10T120 9T90 10T60 8T30 10T0 8Z" fill="#FFFFFF"/>';
    return '<svg class="ny-top" width="100%" height="' + Math.round(72 * scale) + '" aria-hidden="true"><defs>' + inner + '<pattern id="' + id + '" width="300" height="90" patternUnits="userSpaceOnUse" patternTransform="scale(' + scale + ')">' +
      body + '</pattern></defs><rect width="100%" height="100%" fill="url(#' + id + ')"/></svg>';
  }

  // A fir drawn branch by branch: every bough is a line of short needle strokes in four greens,
  // with snow lying on the upper side, small warm lights and glass balls. s is its size (1 = about 210px tall).
  function treePro(P, cx, by, s){
    var H = 214 * s, W = 96 * s, top = by - H, levels = 17, i, j, k, side;
    var nd = ['', '', '', ''], snow = '', tips = [], o = '';
    function half(t){ return W * (0.05 + 0.95 * Math.pow(t, 0.9)); }
    // dark body under the needles, so no background shows through
    var right = '', left = '';
    for(i = 1; i <= levels; i++){
      var t0 = i / levels, y0 = top + H * 0.95 * t0, h0 = half(t0);
      right += 'L' + r1(cx + h0 * 0.9) + ' ' + r1(y0 + h0 * 0.14) + 'L' + r1(cx + h0 * 0.55) + ' ' + r1(y0 + h0 * 0.03);
      left = 'L' + r1(cx - h0 * 0.55) + ' ' + r1(y0 + h0 * 0.03) + 'L' + r1(cx - h0 * 0.9) + ' ' + r1(y0 + h0 * 0.14) + left;
    }
    o += '<rect x="' + r1(cx - 5 * s) + '" y="' + r1(by - 16 * s) + '" width="' + r1(10 * s) + '" height="' + r1(18 * s) + '" fill="#3B2616"/>';
    o += '<path d="M' + cx + ' ' + r1(top + 4 * s) + right + 'L' + cx + ' ' + r1(by - 6 * s) + left + 'Z" fill="#082617"/>';
    for(i = 1; i <= levels; i++){
      var t = i / levels, y = top + H * 0.95 * t, hw = half(t), boughs = 2 + Math.round(t * 5);
      for(side = -1; side <= 1; side += 2){
        for(j = 0; j < boughs; j++){
          var reach = hw * (0.3 + 0.7 * (j + rnd()) / boughs), sx = cx + side * reach * 0.12, sy = y - hw * 0.12;
          var ex = cx + side * reach, ey = y + reach * 0.17 + rnd() * 3 * s, steps = Math.max(3, Math.round(reach / (5.5 * s)));
          for(k = 0; k <= steps; k++){
            var f = k / steps, px = sx + (ex - sx) * f, py = sy + (ey - sy) * f - Math.sin(f * 3.14) * 2.4 * s;
            var len = (5 + rnd() * 5.5) * s, a = 0.5 + rnd() * 0.6, pick = rnd();
            nd[pick < 0.34 ? 0 : pick < 0.72 ? 1 : 2] += 'M' + r1(px) + ' ' + r1(py) + 'l' + r1(side * Math.cos(a) * len) + ' ' + r1(Math.sin(a) * len);
            var a2 = 0.1 + rnd() * 0.5, len2 = len * 0.72;
            nd[rnd() < 0.5 ? 2 : 3] += 'M' + r1(px) + ' ' + r1(py) + 'l' + r1(side * Math.cos(a2) * len2) + ' ' + r1(-Math.sin(a2) * len2);
          }
          if(rnd() < 0.46) snow += 'M' + r1(sx + (ex - sx) * 0.46) + ' ' + r1(sy + (ey - sy) * 0.38 - 3.4 * s) + 'Q' + r1(sx + (ex - sx) * 0.72) + ' ' + r1(sy + (ey - sy) * 0.6 - 5 * s) + ' ' + r1(ex) + ' ' + r1(ey - 2.2 * s);
          if(j === boughs - 1 && i > 3) tips.push([ex - side * 5 * s, ey + 7 * s]);
        }
      }
    }
    var cols = ['#0D3B25', '#15583A', '#237A51', '#4E9E74'], sw = r1(1.75 * s);
    for(i = 0; i < 3; i++) o += '<path d="' + nd[i] + '" fill="none" stroke="' + cols[i] + '" stroke-width="' + sw + '" stroke-linecap="round"/>';
    o += '<path d="' + snow + '" fill="none" stroke="#B9CFE0" stroke-width="' + r1(3.7 * s) + '" stroke-linecap="round" transform="translate(0,' + r1(1.3 * s) + ')"/>' +
      '<path d="' + snow + '" fill="none" stroke="#FFFFFF" stroke-width="' + r1(2.9 * s) + '" stroke-linecap="round"/>' +
      '<path d="' + nd[3] + '" fill="none" stroke="' + cols[3] + '" stroke-width="' + r1(1.3 * s) + '" stroke-linecap="round"/>';
    // small warm lights
    var lights = '<g filter="url(#' + P + 'bl)">';
    for(i = 0; i < 24; i++){
      var lt = 0.12 + 0.84 * rnd();
      lights += '<circle cx="' + r1(cx + (rnd() * 2 - 1) * half(lt) * 0.78) + '" cy="' + r1(top + H * 0.95 * lt + half(lt) * 0.06) + '" r="' + r1(1.7 * s) + '" fill="#FFE7A3"/>';
    }
    o += lights + '</g>';
    // glass balls hang from the ends of some boughs
    for(i = 0; i < tips.length; i += 3){
      var b = tips[i], rr = (3.9 + rnd() * 1.4) * s;
      o += '<circle cx="' + r1(b[0]) + '" cy="' + r1(b[1]) + '" r="' + r1(rr) + '" fill="url(#' + P + (i % 2 ? 'or' : 'og') + ')"/><circle cx="' + r1(b[0] - rr * 0.34) + '" cy="' + r1(b[1] - rr * 0.36) + '" r="' + r1(rr * 0.24) + '" fill="#FFFFFF" fill-opacity=".8"/>';
    }
    o += '<circle cx="' + cx + '" cy="' + r1(top + 2 * s) + '" r="' + r1(17 * s) + '" fill="url(#' + P + 'ha)"/>' +
      '<path fill="url(#' + P + 'og)" transform="translate(' + cx + ',' + r1(top + 2 * s) + ') scale(' + r1(0.95 * s) + ')" d="M0-14 3.2-4.4 13.3-4.3 5.2 1.7 8.2 11.3 0 5.5-8.2 11.3-5.2 1.7-13.3-4.3-3.2-4.4Z"/>';
    return o;
  }
  function giftPro(P, x, y, w, h, c){
    return '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="2" fill="url(#' + P + c + ')"/><rect x="' + (x - 3) + '" y="' + (y - 7) + '" width="' + (w + 6) + '" height="9" rx="2" fill="url(#' + P + c + ')"/>' +
      '<rect x="' + r1(x + w / 2 - 3) + '" y="' + (y - 7) + '" width="6" height="' + (h + 7) + '" fill="url(#' + P + 'gl)"/><rect x="' + x + '" y="' + r1(y + h * 0.42) + '" width="' + w + '" height="5" fill="url(#' + P + 'gl)" fill-opacity=".85"/>' +
      '<ellipse cx="' + r1(x + w / 2 - 6) + '" cy="' + (y - 11) + '" rx="6.5" ry="4.5" fill="url(#' + P + 'og)"/><ellipse cx="' + r1(x + w / 2 + 6) + '" cy="' + (y - 11) + '" rx="6.5" ry="4.5" fill="url(#' + P + 'og)"/>';
  }
  function ball(P, x, y, r, c){
    return '<circle cx="' + x + '" cy="' + y + '" r="' + r + '" fill="url(#' + P + c + ')"/><circle cx="' + r1(x - r * 0.35) + '" cy="' + r1(y - r * 0.38) + '" r="' + r1(r * 0.24) + '" fill="#FFFFFF" fill-opacity=".75"/>';
  }
  function lantern(P, x, by, s){
    var k = '#15110D';
    return '<circle cx="' + x + '" cy="' + r1(by - 50 * s) + '" r="' + r1(62 * s) + '" fill="url(#' + P + 'ha)"/>' +
      '<rect x="' + r1(x - 21 * s) + '" y="' + r1(by - 12 * s) + '" width="' + r1(42 * s) + '" height="' + r1(12 * s) + '" rx="2" fill="' + k + '"/>' +
      '<rect x="' + r1(x - 16 * s) + '" y="' + r1(by - 80 * s) + '" width="' + r1(32 * s) + '" height="' + r1(68 * s) + '" fill="url(#' + P + 'gs)"/>' +
      '<ellipse cx="' + x + '" cy="' + r1(by - 38 * s) + '" rx="' + r1(4 * s) + '" ry="' + r1(9 * s) + '" fill="#FFFBE8"/>' +
      [-17.2, -1.3, 14.6].map(function(dx){ return '<rect x="' + r1(x + dx * s) + '" y="' + r1(by - 80 * s) + '" width="' + r1(2.6 * s) + '" height="' + r1(68 * s) + '" fill="' + k + '"/>'; }).join('') +
      '<rect x="' + r1(x - 17 * s) + '" y="' + r1(by - 48 * s) + '" width="' + r1(34 * s) + '" height="' + r1(2.2 * s) + '" fill="' + k + '"/>' +
      '<path d="M' + r1(x - 25 * s) + ' ' + r1(by - 79 * s) + 'L' + x + ' ' + r1(by - 106 * s) + 'L' + r1(x + 25 * s) + ' ' + r1(by - 79 * s) + 'Z" fill="' + k + '"/>' +
      '<path d="M' + r1(x - 27 * s) + ' ' + r1(by - 81 * s) + 'Q' + r1(x - 12 * s) + ' ' + r1(by - 102 * s) + ' ' + x + ' ' + r1(by - 110 * s) + 'Q' + r1(x + 12 * s) + ' ' + r1(by - 102 * s) + ' ' + r1(x + 27 * s) + ' ' + r1(by - 81 * s) +
        'Q' + r1(x + 12 * s) + ' ' + r1(by - 89 * s) + ' ' + x + ' ' + r1(by - 93 * s) + 'Q' + r1(x - 12 * s) + ' ' + r1(by - 89 * s) + ' ' + r1(x - 27 * s) + ' ' + r1(by - 81 * s) + 'Z" fill="url(#' + P + 'sn)"/>' +
      '<circle cx="' + x + '" cy="' + r1(by - 115 * s) + '" r="' + r1(5 * s) + '" fill="none" stroke="' + k + '" stroke-width="' + r1(2.4 * s) + '"/>';
  }
  function sceneLeft(P, cls){
    return '<svg class="' + cls + '" viewBox="0 0 300 340" aria-hidden="true">' + defs(P) +
      '<ellipse cx="150" cy="318" rx="200" ry="20" fill="#B9CFE0"/>' + treePro(P, 196, 304, 0.74) + treePro(P, 112, 310, 1.28) +
      '<ellipse cx="150" cy="328" rx="200" ry="11" fill="url(#' + P + 'sn)"/>' + giftPro(P, 20, 284, 40, 32, 'gr') + giftPro(P, 66, 298, 26, 20, 'gg') + ball(P, 232, 318, 8, 'or') + ball(P, 256, 322, 6, 'og') + '</svg>';
  }
  function sceneRight(P, cls){
    return '<svg class="' + cls + '" viewBox="0 0 250 320" aria-hidden="true">' + defs(P) +
      '<ellipse cx="170" cy="298" rx="160" ry="20" fill="#B9CFE0"/>' + treePro(P, 196, 290, 1.12) + lantern(P, 76, 300, 0.95) +
      '<ellipse cx="170" cy="308" rx="160" ry="11" fill="url(#' + P + 'sn)"/>' + giftPro(P, 118, 270, 34, 28, 'gg') + giftPro(P, 20, 288, 26, 18, 'gr') + ball(P, 160, 300, 7, 'og') + '</svg>';
  }
  function scene(){ return sceneLeft('nyL', 'ny-corner l pro') + sceneRight('nyR', 'ny-corner r pro'); }

  // the left menu has a tall empty part on wide screens: the tree scene goes there, behind its buttons
  function sideScene(){
    var side = document.querySelector('.side-in');
    if(!side || small) return;
    var box = document.createElement('div');
    box.className = 'ny-side';
    box.setAttribute('aria-hidden', 'true');
    box.innerHTML = icePro(0.4, 'nySi') + sceneLeft('nyS', 'ny-side-scene') + flakes('', 12);
    side.appendChild(box);
  }

  var draw = {
    icepro: function(){ return icePro(small ? 0.36 : 0.9, 'nyIp'); }, scene: scene,
    ice: ice, garland: garland, pattern: pattern, trees: trees, gifts: gifts, drift: drift, town: town, stars: stars,
    flakes: function(){ return flakes(''); }, conf: function(){ return flakes('conf'); }, goldconf: function(){ return flakes('goldconf'); },
    aurora: function(){ return '<div class="ny-aurora"><i></i><i></i><i></i></div>'; }
  };
  // what hangs from the top is drawn last, so it stays in front of snow and trees
  var order = ['aurora', 'stars', 'drift', 'town', 'trees', 'gifts', 'scene', 'flakes', 'conf', 'goldconf', 'pattern', 'garland', 'ice', 'icepro'];

  var layer = null, css = null, cssReady = false, wanted = false;
  function build(){
    if(layer || !wanted) return;
    seed = 7 + n * 13;
    layer = document.createElement('div');
    layer.className = 'ny-bg';
    layer.setAttribute('aria-hidden', 'true');
    layer.innerHTML = order.filter(function(k){ return parts.indexOf(k) > -1; }).map(function(k){ return draw[k](); }).join('');
    document.body.setAttribute('data-ny', String(n));
    document.body.insertBefore(layer, document.body.firstChild);
    if(opt.side) sideScene();
  }
  function on(){
    wanted = true;
    if(opt.night && !document.body.classList.contains('dark')){
      document.body.classList.add('dark');
      var moon = document.getElementById('darkToggle');
      if(moon) moon.classList.add('mode-active');
    }
    if(cssReady){ build(); return; }
    if(css) return;
    // the picture is built only once its styles are there, so nothing flashes on the page
    css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = me.getAttribute('data-css');
    css.onload = function(){ cssReady = true; build(); };
    document.head.appendChild(css);
  }
  function off(){
    wanted = false;
    if(layer){ layer.parentNode.removeChild(layer); layer = null; }
    var side = document.querySelector('.ny-side');
    if(side) side.parentNode.removeChild(side);
    document.body.removeAttribute('data-ny');
  }
  // the design picker (19-theme.js) offers this look as one of its choices
  window.nyTheme = {on: on, off: off};

  // a visitor who picked another look in the design picker keeps it
  var picked = null;
  try { picked = localStorage.getItem('jj_theme'); } catch(e){}
  if(m || !picked || picked === 'ny') on();
})();
