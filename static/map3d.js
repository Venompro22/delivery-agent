// 3D map (Gaode JS API 2.0 in 3D: tilted, real buildings). One page, three ways to use it:
//   owner   - the whole shop: open orders, waiting orders, every driver and who carries what
//   driver  - navigation view: the camera follows you, the road to the next stop glows, stops are numbered
//   customer- watch your delivery: your home, and the driver on the road only once you are the next stop
// The security code stays on the server (/_AMapService). Every coordinate is GCJ-02, like Gaode.
(function () {
  const box = document.getElementById('map3d');
  const key = box && box.dataset.key;
  if (!key) return;                                         // the page already says a key is missing
  const role = box.dataset.role || 'owner';
  const shop = JSON.parse(box.dataset.shop);                // [lat, lng]
  const REFRESH_MS = role === 'owner' ? 15000 : 8000;
  const STALE_S = 600;                                      // an older driver position is faded
  const esc = t => String(t ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const zh = (() => { try { return (localStorage.getItem('lang') || navigator.language || 'zh').startsWith('zh'); } catch (e) { return true; } })();
  const ll = p => [p[1], p[0]];                             // our [lat, lng] -> Gaode [lng, lat]
  const T = zh ? {
    shop: '店', you: '你', home: '你家', driver: '骑手', next: '下一站', later: '后面的站', open: '进行中订单', waiting: '待接单',
    follow: '跟随', overview: '全览', nav: '导航', rotate: '旋转', center: '回到店铺', fail: '地图加载失败',
    failHint: '请检查网络，或高德 Key 的域名白名单。', noStops: '暂时没有要送的订单 🎉', noOrder: '现在没有在路上的订单',
    accept: '等待商家确认', before: n => `前面还有 ${n} 单，骑手送到你这一单时会在这里显示`, eta: t => `预计 ${t} 送达`,
    arrived: '骑手已到达 🚪', km: k => `${k} 公里`,
    count: (o, w, d) => `进行中 ${o} 单 · 待接单 ${w} 单 · 地图上 ${d} 位骑手`,
  } : {
    shop: 'Shop', you: 'You', home: 'Your home', driver: 'Driver', next: 'Next stop', later: 'Later stops', open: 'Open order',
    waiting: 'Waiting to accept', follow: 'Follow', overview: 'Overview', nav: 'Navigate', rotate: 'Rotate', center: 'Center',
    fail: 'The map could not load', failHint: 'Check the connection, or the domain whitelist of the Gaode key.',
    noStops: 'No deliveries right now 🎉', noOrder: 'No order on the way right now', accept: 'Waiting for the shop to confirm',
    before: n => `${n} stop${n === 1 ? '' : 's'} before yours. The driver shows here once you are next.`,
    eta: t => `Arrives around ${t}`, arrived: 'The driver is at your door 🚪', km: k => `${k} km`,
    count: (o, w, d) => `${o} open · ${w} waiting to accept · ${d} drivers on the map`,
  };

  // ---------- Load Gaode: the first script is a loader, it calls back when the API is ready ----------
  window._AMapSecurityConfig = { serviceHost: location.origin + '/_AMapService' };
  window.__m3ready = start;
  const s = document.createElement('script');
  s.src = 'https://webapi.amap.com/maps?v=2.0&key=' + encodeURIComponent(key) + '&plugin=AMap.ControlBar&callback=__m3ready';
  s.referrerPolicy = 'strict-origin-when-cross-origin';     // Gaode checks the domain whitelist
  s.onerror = fail;
  document.head.appendChild(s);

  function fail() {
    const m = document.createElement('div');
    m.className = 'm3-msg';
    m.innerHTML = `<b>${T.fail}</b><p>${T.failHint}</p>`;
    document.body.appendChild(m);
  }

  const $ = id => document.getElementById(id);
  function legend(items) {
    $('m3-legend').innerHTML = items.map(([cls, text]) => `<span><i class="dot ${cls}"></i>${text}</span>`).join('');
  }
  function card(html) { const c = $('m3-card'); c.innerHTML = html; c.hidden = !html; }

  // Bearing from a to b in degrees (0 = north, clockwise), for "the road goes up the screen"
  function bearing(a, b) {
    const r = Math.PI / 180, y = Math.sin((b[1] - a[1]) * r) * Math.cos(b[0] * r);
    const x = Math.cos(a[0] * r) * Math.sin(b[0] * r) - Math.sin(a[0] * r) * Math.cos(b[0] * r) * Math.cos((b[1] - a[1]) * r);
    return (Math.atan2(y, x) / r + 360) % 360;
  }

  function start() {
    if (!window.AMap) return fail();
    const center = ll(shop);
    const map = new AMap.Map('map3d', {
      viewMode: '3D', pitch: 60, rotation: -20, zoom: 17.2, center,     // 3D buildings show from zoom 17
      mapStyle: 'amap://styles/darkblue', showBuildingBlock: true, buildingAnimation: true, showLabel: true,
    });
    map.addControl(new AMap.ControlBar({ position: { right: '12px', top: '80px' } }));
    const layer = [];                                                  // redrawn on each refresh
    const draw = items => { map.remove(layer.splice(0)); layer.push(...items); map.add(layer); };
    const marker = (pos, html, z = 110, anchor = 'bottom-center') => new AMap.Marker({ position: pos, content: html, zIndex: z, anchor });
    // A glowing road: a wide soft line under a bright thin one
    const glow = (path, color) => [
      new AMap.Polyline({ path, strokeColor: color, strokeOpacity: 0.25, strokeWeight: 14, lineJoin: 'round', lineCap: 'round' }),
      new AMap.Polyline({ path, strokeColor: color, strokeOpacity: 0.95, strokeWeight: 5, lineJoin: 'round', lineCap: 'round',
                          showDir: true }),
    ];

    // ---------- Buttons ----------
    const view = $('m3-view');
    let flat = false;
    view.onclick = () => { flat = !flat; map.setPitch(flat ? 0 : 60, true); view.textContent = flat ? '3D' : '2D'; };
    const spinBtn = $('m3-spin');
    let spin = 0;
    spinBtn.textContent = T.rotate;
    spinBtn.onclick = () => {
      if (spin) { cancelAnimationFrame(spin); spin = 0; spinBtn.classList.remove('on'); return; }
      spinBtn.classList.add('on');
      const turn = () => { map.setRotation((map.getRotation() + 0.15) % 360, true); spin = requestAnimationFrame(turn); };
      spin = requestAnimationFrame(turn);
    };
    const homeBtn = $('m3-home');
    let follow = role === 'driver';                                    // the driver view follows by default
    const modes = { owner, driver, customer };
    (modes[role] || owner)();

    // ---------- Owner: the whole shop ----------
    function owner() {
      legend([['shop', T.shop], ['open', T.open], ['req', T.waiting], ['drv', T.driver]]);
      homeBtn.textContent = T.center;
      homeBtn.onclick = () => map.setZoomAndCenter(17.2, center, false, 600);
      map.add(marker(center, `<div class="m3-shop">${T.shop}</div>`, 120));
      async function refresh() {
        let orders, drivers;
        try {
          const [a, b] = await Promise.all([fetch('/api/orders'), fetch('/api/drivers')]);
          if (a.status === 401 || b.status === 401) { location.href = '/login'; return; }
          [orders, drivers] = [await a.json(), await b.json()];
        } catch (e) { return; }
        const open = orders.filter(o => o.status === 'pending' || o.status === 'requested');
        const items = [], byId = {}, now = Date.now() / 1000;
        for (const o of open) {
          const m = marker([o.lng, o.lat], `<div class="m3-pin ${o.status === 'requested' ? 'req' : 'open'}"></div>`);
          m.on('click', () => new AMap.InfoWindow({ offset: new AMap.Pixel(0, -30),
            content: `<b>${esc(o.name)}</b><br>${esc(o.note)}` }).open(map, [o.lng, o.lat]));
          items.push(m);
        }
        for (const d of drivers) {
          if (d.lat == null || d.lng == null) continue;
          byId[d.id] = d;
          const stale = !d.located_at || now - d.located_at > STALE_S;
          items.push(marker([d.lng, d.lat], `<div class="m3-drv${stale ? ' stale' : ''}">🛵 ${esc(d.name)}</div>`, 130, 'center'));
        }
        for (const o of open) {                                        // each driver to the orders they carry
          const d = o.driver_id && byId[o.driver_id];
          if (d) items.push(new AMap.Polyline({ path: [[d.lng, d.lat], [o.lng, o.lat]], strokeColor: '#a78bfa',
            strokeOpacity: 0.8, strokeWeight: 3, strokeStyle: 'dashed' }));
        }
        draw(items);
        const w = open.filter(o => o.status === 'requested').length;
        $('m3-count').textContent = T.count(open.length - w, w, Object.keys(byId).length);
      }
      refresh();
      setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
    }

    // ---------- Driver: navigation view ----------
    function driver() {
      legend([['you', T.you], ['open', T.next], ['later', T.later], ['shop', T.shop]]);
      map.add(marker(center, `<div class="m3-shop">${T.shop}</div>`, 105));
      homeBtn.textContent = T.overview;                              // following now: the button offers the overview
      homeBtn.onclick = () => { follow = !follow; homeBtn.textContent = follow ? T.overview : T.follow; aim(); };
      let me = null, stops = [], roadPts = null, roadKey = '';
      function aim() {
        if (!me) return;
        if (follow) {
          const target = stops[0] ? [stops[0].lat, stops[0].lng] : null;
          const rot = target ? (360 - bearing(me, target)) % 360 : map.getRotation();
          map.setZoomAndCenter(18, ll(me), false, 700);
          map.setPitch(65, false, 700);
          map.setRotation(rot, false, 700);                                // the road to the next stop goes up the screen
        } else {
          map.setFitView(layer, false, [90, 160, 40, 40], 18);
        }
      }
      async function refresh() {
        let d;
        try {
          const r = await fetch('/api/route');
          if (r.status === 401) { location.href = '/login'; return; }
          d = await r.json();
        } catch (e) { return; }
        me = [d.driver.lat, d.driver.lng];
        stops = d.stops || [];
        const items = [marker(ll(me), `<div class="m3-me"><span></span></div>`, 140, 'center')];
        stops.forEach((st, i) => {
          items.push(marker([st.lng, st.lat], `<div class="m3-num ${i === 0 ? 'first' : ''}">${st.sequence}</div>`, 120 - i));
        });
        if (stops.length > 1) {                                       // the later legs: thin dashed
          items.push(new AMap.Polyline({ path: stops.map(st => [st.lng, st.lat]), strokeColor: '#64748b',
            strokeOpacity: 0.8, strokeWeight: 3, strokeStyle: 'dashed' }));
        }
        if (stops[0]) {                                               // the road to the next stop, along the streets
          const k = `${me[0].toFixed(4)},${me[1].toFixed(4)};${stops[0].lat.toFixed(5)},${stops[0].lng.toFixed(5)}`;
          if (k !== roadKey) {
            try {
              const r = await (await fetch(`/api/road?pts=${me[0]},${me[1]};${stops[0].lat},${stops[0].lng}`)).json();
              roadPts = (r.path || []).map(ll);
              roadKey = k;
            } catch (e) { roadPts = [ll(me), [stops[0].lng, stops[0].lat]]; }
          }
          items.push(...glow(roadPts, '#3b82f6'));
          const n = stops[0];
          card(`<div class="m3-card-l">${T.next} · #${n.sequence}</div><b>${esc(n.name)}</b>
            <div class="m3-card-s">${esc(n.eta || '--')}${n.leg_km != null ? ' · ' + T.km(n.leg_km.toFixed(1)) : ''}</div>
            <a class="btn m3-go" target="_blank" rel="noopener"
               href="https://uri.amap.com/navigation?to=${n.lng},${n.lat},${encodeURIComponent(n.name || '')}&mode=ride&coordinate=gaode&callnative=1">${T.nav}</a>`);
        } else {
          card(`<b>${T.noStops}</b>`);
        }
        draw(items);
        $('m3-count').textContent = stops.length ? `${stops.length} · ${T.km((d.summary.total_km || 0).toFixed(1))}` : '';
        aim();
      }
      refresh();
      setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
    }

    // ---------- Customer: watch your delivery ----------
    function customer() {
      legend([['home', T.home], ['drv', T.driver]]);
      homeBtn.textContent = T.center;
      let framed = false;
      homeBtn.onclick = () => { framed = false; frame(); };
      function frame() { if (layer.length) map.setFitView(layer, false, [100, 190, 50, 50], 18); framed = true; }
      async function refresh() {
        let d;
        try {
          const r = await fetch('/api/me/live');
          if (r.status === 401) { location.href = '/login'; return; }
          d = await r.json();
        } catch (e) { return; }
        const o = (d.orders || [])[0];
        if (!o) { draw([]); card(`<b>${T.noOrder}</b>`); map.setZoomAndCenter(16, center); return; }
        const items = [marker([o.lng, o.lat], '<div class="m3-home">🏠</div>', 120)];
        if (o.driver) {                                               // only when this order is the driver's next stop
          if (o.trail && o.trail.length > 1) items.push(new AMap.Polyline({ path: o.trail.map(ll),
            strokeColor: '#a78bfa', strokeOpacity: 0.6, strokeWeight: 4 }));
          if (o.road && o.road.length > 1) items.push(...glow(o.road.map(ll), '#34d399'));
          items.push(marker(ll(o.driver), '<div class="m3-drv">🛵</div>', 140, 'center'));
        }
        draw(items);
        if (o.status === 'requested') card(`<b>${T.accept}</b>`);
        else if (o.arrived) card(`<b>${T.arrived}</b>`);
        else if (o.driver) card(`<b>${T.eta(esc(o.eta))}</b>`);
        else card(`<b>${T.eta(esc(o.eta))}</b><div class="m3-card-s">${T.before(o.stops_before || 0)}</div>`);
        if (!framed || o.driver) frame();                             // keep the driver and the home in view
      }
      refresh();
      setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
    }
  }
})();
