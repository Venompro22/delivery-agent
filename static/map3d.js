// 3D map page: Gaode JS API 2.0 in 3D (tilted, real buildings), with the shop, open orders and drivers.
// The security code stays on the server: Gaode calls go through /_AMapService (routes/map3d.py).
// Every coordinate here is GCJ-02, like Gaode and the stored orders.
(function () {
  const box = document.getElementById('map3d');
  const key = box && box.dataset.key;
  if (!key) return;                                         // the page already says a key is missing
  const shop = JSON.parse(box.dataset.shop);                // [lat, lng]
  const REFRESH_MS = 15000;
  const STALE_S = 600;                                      // a driver position older than this is faded
  const esc = t => String(t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const zh = (() => { try { return (localStorage.getItem('lang') || navigator.language || '').startsWith('zh'); } catch (e) { return false; } })();

  window._AMapSecurityConfig = { serviceHost: location.origin + '/_AMapService' };
  const s = document.createElement('script');
  // Gaode calls back when the whole API is ready (the first script is only a loader)
  window.__m3ready = start;
  s.src = 'https://webapi.amap.com/maps?v=2.0&key=' + encodeURIComponent(key) +
          '&plugin=AMap.ControlBar&callback=__m3ready';
  s.referrerPolicy = 'strict-origin-when-cross-origin';   // Gaode checks the domain whitelist
  s.onerror = () => fail();
  document.head.appendChild(s);

  function fail() {
    const m = document.createElement('div');
    m.className = 'm3-msg';
    m.innerHTML = '<b>' + (zh ? '地图加载失败' : 'The map could not load') + '</b><p>' +
      (zh ? '请检查网络，或高德 Key 的域名白名单。' : 'Check the connection, or the domain whitelist of the Gaode key.') + '</p>';
    document.body.appendChild(m);
  }

  function start() {
    if (!window.AMap) return fail();
    const center = [shop[1], shop[0]];                      // Gaode wants [lng, lat]
    const map = new AMap.Map('map3d', {
      viewMode: '3D', pitch: 60, rotation: -20, zoom: 17.2, center,     // 3D buildings show from zoom 17
      mapStyle: 'amap://styles/darkblue', showBuildingBlock: true, buildingAnimation: true,
      terrain: false, showLabel: true,
    });
    map.addControl(new AMap.ControlBar({ position: { right: '12px', top: '80px' } }));

    new AMap.Marker({ map, position: center, anchor: 'bottom-center', zIndex: 120,
                      content: `<div class="m3-shop">${zh ? '店' : 'Shop'}</div>` });

    const layer = [];                                       // markers and lines redrawn on each refresh
    async function refresh() {
      let orders = [], drivers = [];
      try {
        const [a, b] = await Promise.all([fetch('/api/orders'), fetch('/api/drivers')]);
        if (a.status === 401 || b.status === 401) { location.href = '/login'; return; }
        orders = await a.json();
        drivers = await b.json();
      } catch (e) { return; }
      map.remove(layer.splice(0));
      const open = orders.filter(o => o.status === 'pending' || o.status === 'requested');
      for (const o of open) {
        const m = new AMap.Marker({ position: [o.lng, o.lat], anchor: 'bottom-center', zIndex: 110,
          content: `<div class="m3-pin ${o.status === 'requested' ? 'req' : 'open'}"></div>`,
          title: o.name });
        m.on('click', () => new AMap.InfoWindow({ offset: new AMap.Pixel(0, -30),
          content: `<b>${esc(o.name)}</b><br>${esc(o.note || '')}` }).open(map, [o.lng, o.lat]));
        layer.push(m);
      }
      const now = Date.now() / 1000;
      const byId = {};
      for (const d of drivers) {
        if (d.lat == null || d.lng == null) continue;
        byId[d.id] = d;
        const stale = !d.located_at || now - d.located_at > STALE_S;
        layer.push(new AMap.Marker({ position: [d.lng, d.lat], anchor: 'center', zIndex: 130,
          content: `<div class="m3-drv${stale ? ' stale' : ''}">🛵 ${esc(d.name || '')}</div>` }));
      }
      // A line from each driver to the open orders they carry (their route at a glance)
      for (const o of open) {
        const d = o.driver_id && byId[o.driver_id];
        if (!d) continue;
        layer.push(new AMap.Polyline({ path: [[d.lng, d.lat], [o.lng, o.lat]], strokeColor: '#a78bfa',
          strokeOpacity: 0.8, strokeWeight: 3, strokeStyle: 'dashed', lineJoin: 'round' }));
      }
      map.add(layer);
      const req = open.filter(o => o.status === 'requested').length;
      document.getElementById('m3-count').textContent = zh
        ? `进行中 ${open.length - req} 单 · 待接单 ${req} 单 · 司机 ${Object.keys(byId).length} 位`
        : `${open.length - req} open · ${req} waiting to accept · ${Object.keys(byId).length} drivers on the map`;
    }
    refresh();
    setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);

    // Buttons: 2D / 3D, slow rotation, back to the shop
    const view = document.getElementById('m3-view');
    let flat = false;
    view.onclick = () => {
      flat = !flat;
      map.setPitch(flat ? 0 : 60, true);
      view.textContent = flat ? '3D' : '2D';
    };
    const spinBtn = document.getElementById('m3-spin');
    let spin = 0;
    spinBtn.onclick = () => {
      if (spin) { cancelAnimationFrame(spin); spin = 0; spinBtn.classList.remove('on'); return; }
      spinBtn.classList.add('on');
      const turn = () => { map.setRotation((map.getRotation() + 0.15) % 360, true); spin = requestAnimationFrame(turn); };
      spin = requestAnimationFrame(turn);
    };
    document.getElementById('m3-home').onclick = () => map.setZoomAndCenter(17.2, center, false, 600);
  }
})();
