// New Year background. Draws one decorative layer BEHIND the page (see static/ny.css):
// nothing on the page moves and nothing is covered.
//
// Which of the ten pictures is shown:
//   ?ny=3 in the address  -> picture 3 (for looking at the variants; ?ny=0 switches it off)
//   otherwise NY_THEME    -> 0 means "off" for every visitor
(function(){
  var NY_THEME = 0;

  var me = document.currentScript;
  var m = /[?&]ny=(\d+)/.exec(location.search);
  var n = m ? parseInt(m[1], 10) : NY_THEME;
  var THEMES = {
    1: ['ice', 'flakes', 'stars', 'trees'],      // Qorli tun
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
  var parts = THEMES[n];
  if(!parts || !me) return;

  var small = window.innerWidth <= 820;
  var seed = 7 + n * 13;
  function rnd(){ seed = (seed * 9301 + 49297) % 233280; return seed / 233280; }
  function r1(v){ return Math.round(v * 10) / 10; }

  // a strip that repeats sideways at its natural size, whatever the screen width
  function strip(cls, id, w, h, inner, scale){
    var s = scale || 1;
    return '<svg class="' + cls + '" width="100%" height="' + Math.round(h * s) + '" aria-hidden="true"><defs><pattern id="' + id + '" width="' + w + '" height="' + h +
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

  function flakes(kind){
    var count = small ? 16 : 30, o = '<div class="ny-flakes">', i;
    var cols = kind === 'goldconf' ? ['#D4AF37', '#F2D680', '#B8891A', '#FFF1B8'] : ['#E24B4A', '#F2C14E', '#1D9E75', '#4F9DFF', '#E86FA6'];
    for(i = 0; i < count; i++){
      var dur = 13 + rnd() * 16, st = 'left:' + r1(rnd() * 100) + '%;--t:' + r1(dur) + 's;--dl:-' + r1(rnd() * dur) + 's;--sx:' + Math.round(rnd() * 60 - 30) + 'px;--y:' + Math.round(rnd() * 90) + 'vh;';
      if(kind){
        o += '<i class="c" style="' + st + 'width:' + (5 + Math.round(rnd() * 3)) + 'px;height:' + (9 + Math.round(rnd() * 5)) + 'px;background:' + cols[i % cols.length] + '"></i>';
      } else if(i % 3 === 0){
        var big = Math.round((small ? 12 : 15) + rnd() * 11);
        o += '<i class="f" style="' + st + 'width:' + big + 'px;height:' + big + 'px;--o:' + r1(0.6 + rnd() * 0.35) + '"></i>';
      } else {
        var dot = Math.round(3 + rnd() * 5);
        o += '<i style="' + st + 'width:' + dot + 'px;height:' + dot + 'px;--o:' + r1(0.45 + rnd() * 0.45) + '"></i>';
      }
    }
    return o + '</div>';
  }

  function stars(){
    var count = small ? 12 : 22, o = '<div class="ny-stars">', i;
    for(i = 0; i < count; i++)
      o += '<i style="left:' + r1(rnd() * 98) + '%;top:' + r1(rnd() * rnd() * 96) + '%;--s:' + Math.round(9 + rnd() * 13) + 'px;--t:' + r1(2.2 + rnd() * 3) + 's;--dl:-' + r1(rnd() * 4) + 's"></i>';
    return o + '</div>';
  }

  var draw = {
    ice: ice, garland: garland, pattern: pattern, trees: trees, gifts: gifts, drift: drift, town: town, stars: stars,
    flakes: function(){ return flakes(''); }, conf: function(){ return flakes('conf'); }, goldconf: function(){ return flakes('goldconf'); },
    aurora: function(){ return '<div class="ny-aurora"><i></i><i></i><i></i></div>'; }
  };
  // what hangs from the top is drawn last, so it stays in front of snow and trees
  var order = ['aurora', 'stars', 'drift', 'town', 'trees', 'gifts', 'flakes', 'conf', 'goldconf', 'pattern', 'garland', 'ice'];

  function build(){
    var layer = document.createElement('div');
    layer.className = 'ny-bg';
    layer.setAttribute('aria-hidden', 'true');
    layer.innerHTML = order.filter(function(k){ return parts.indexOf(k) > -1; }).map(function(k){ return draw[k](); }).join('');
    document.body.setAttribute('data-ny', String(n));
    document.body.insertBefore(layer, document.body.firstChild);
  }

  // the picture is built only once its styles are there, so nothing flashes on the page
  var css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = me.getAttribute('data-css');
  css.onload = build;
  document.head.appendChild(css);
})();
