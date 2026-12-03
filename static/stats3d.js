// Stats in 3D: busy times as a 7 x 24 field of bars, and where orders go as columns around the shop.
// Drag to turn, hover or tap a bar for its number. three.js loads only when a 3D box scrolls into view
// and WebGL works; otherwise the boxes say so and the rest of the page is untouched.
const lang = (() => {
  try { return localStorage.getItem('lang') || ((navigator.language || '').startsWith('zh') ? 'zh' : 'en'); }
  catch (e) { return 'en'; }
})();
const zh = lang === 'zh';
const T = {
  days: zh ? ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] : ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'],
  orders: n => (zh ? `${n} 单` : `${n} deliver${n === 1 ? 'y' : 'ies'}`),
  empty: zh ? '最近 4 周还没有送达的订单' : 'No deliveries in the last 4 weeks yet',
  noGL: zh ? '这台设备不支持 3D' : '3D is not available on this device',
  shop: zh ? '店' : 'Shop',
  km: n => `${n} km`,
  drag: zh ? '拖动旋转' : 'Drag to turn',
  noShop: zh ? '还没设置店铺位置，以默认起点为中心' : 'Shop location not set: centred on the default start',
};
const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const demoQ = (() => { try { return localStorage.getItem('showDemo') === '1' ? '?demo=1' : ''; } catch (e) { return ''; } })();

function note(host, text) {
  let el = host.querySelector('.s3d-note');
  if (!el) { el = document.createElement('div'); el.className = 's3d-note'; host.appendChild(el); }
  el.textContent = text;
}

function hasGL() {
  try { const c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); }
  catch (e) { return false; }
}

// ---------- One 3D box: renderer, orbit by drag, hover tooltip, pause when off screen ----------
function view(THREE, host, { radius, height, target, pick }) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  renderer.domElement.className = 's3d-canvas';
  host.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  scene.add(new THREE.HemisphereLight(0xbfdbfe, 0x0b0e14, 1.0));
  const sun = new THREE.DirectionalLight(0xffffff, 1.3);
  sun.position.set(6, 14, 8);
  scene.add(sun);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 200);
  const tip = document.createElement('div');
  tip.className = 's3d-tip';
  tip.hidden = true;
  host.appendChild(tip);

  let theta = 0.9, phi = Math.atan2(height, radius), idle = 0, drag = null;
  const place = () => {
    const r = Math.hypot(radius, height);
    camera.position.set(target.x + Math.cos(theta) * Math.cos(phi) * r, target.y + Math.sin(phi) * r,
                        target.z + Math.sin(theta) * Math.cos(phi) * r);
    camera.lookAt(target);
  };
  const cv = renderer.domElement;
  cv.addEventListener('pointerdown', e => { drag = { x: e.clientX, y: e.clientY, t: theta, p: phi }; idle = 0; });
  window.addEventListener('pointerup', () => { drag = null; });
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  cv.addEventListener('pointermove', e => {
    if (drag) {
      theta = drag.t + (e.clientX - drag.x) * 0.01;
      phi = Math.min(1.35, Math.max(0.2, drag.p + (e.clientY - drag.y) * 0.006));
      idle = 0;
    }
    const r = cv.getBoundingClientRect();
    ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    const text = pick(ray);
    tip.hidden = !text;
    if (text) {
      tip.textContent = text;
      tip.style.left = Math.min(r.width - 10, e.clientX - r.left + 12) + 'px';
      tip.style.top = Math.max(4, e.clientY - r.top - 30) + 'px';
    }
  });
  cv.addEventListener('pointerleave', () => { tip.hidden = true; });

  const resize = () => {
    const w = host.clientWidth, h = host.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  };
  resize();
  new ResizeObserver(resize).observe(host);

  let running = false, visible = true, last = 0, raf = 0;
  const frame = now => {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    idle += dt;
    if (!reduce && !drag && idle > 3) theta += dt * 0.12;          // turns slowly when nobody is dragging
    place();
    renderer.render(scene, camera);
    raf = running ? requestAnimationFrame(frame) : 0;
  };
  const setRunning = on => {
    if (on === running) return;
    running = on;
    if (on) { last = performance.now(); raf = requestAnimationFrame(frame); }
    else if (raf) { cancelAnimationFrame(raf); raf = 0; }
  };
  new IntersectionObserver(es => { visible = es[0].isIntersecting; setRunning(visible && !document.hidden); }).observe(host);
  document.addEventListener('visibilitychange', () => setRunning(visible && !document.hidden));
  place();
  renderer.render(scene, camera);
  setRunning(true);
  return scene;
}

// Text that always faces the camera (axis labels)
function label(THREE, text, color = '#94a3b8', size = 0.8) {
  const c = document.createElement('canvas');
  const ctx = c.getContext('2d');
  ctx.font = '600 40px Inter, system-ui, sans-serif';
  c.width = Math.ceil(ctx.measureText(text).width) + 16;
  c.height = 56;
  ctx.font = '600 40px Inter, system-ui, sans-serif';
  ctx.fillStyle = color;
  ctx.textBaseline = 'middle';
  ctx.fillText(text, 8, 28);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
  s.scale.set(size * c.width / c.height, size, 1);
  return s;
}

// Low = deep blue, busy = bright green
function heat(THREE, t) {
  return new THREE.Color().setHSL(0.62 - 0.27 * t, 0.85, 0.32 + 0.28 * t);
}

// Bars that grow out of the ground when they first appear
function grow(mesh, matrices, dur = 0.9) {
  if (reduce) return;
  const THREE = grow.THREE, m = new THREE.Matrix4(), p = new THREE.Vector3(), q = new THREE.Quaternion(), s = new THREE.Vector3();
  const start = performance.now();
  const step = now => {
    const k = Math.min(1, (now - start) / 1000 / dur), e = 1 - Math.pow(1 - k, 3);
    matrices.forEach((mm, i) => { mm.decompose(p, q, s); s.y = Math.max(0.001, s.y * e); m.compose(p, q, s); mesh.setMatrixAt(i, m); });
    mesh.instanceMatrix.needsUpdate = true;
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// ---------- Busy times: 7 days x 24 hours ----------
function weekBars(THREE, host, data) {
  const max = Math.max(1, ...data.grid.flat());
  const GAP_Z = 1.4;
  const target = new THREE.Vector3(0, 0.6, 0);
  const geo = new THREE.BoxGeometry(0.78, 1, 0.9);
  geo.translate(0, 0.5, 0);
  const mesh = new THREE.InstancedMesh(geo, new THREE.MeshStandardMaterial({ roughness: 0.45, metalness: 0.1 }), 7 * 24);
  const info = [], matrices = [];
  let k = 0;
  for (let d = 0; d < 7; d++) {
    for (let h = 0; h < 24; h++) {
      const n = data.grid[d][h], t = n / max;
      const m = new THREE.Matrix4().compose(new THREE.Vector3(h - 11.5, 0, (d - 3) * GAP_Z), new THREE.Quaternion(),
        new THREE.Vector3(1, n ? 0.12 + t * 4 : 0.04, 1));
      mesh.setMatrixAt(k, m);
      mesh.setColorAt(k, n ? heat(THREE, t) : new THREE.Color(0x1e293b));
      matrices.push(m);
      info.push(n ? `${T.days[d]} ${String(h).padStart(2, '0')}:00 · ${T.orders(n)}` : '');
      k++;
    }
  }
  const pick = ray => {
    const hit = ray.intersectObject(mesh)[0];
    return hit ? info[hit.instanceId] : '';
  };
  const scene = view(THREE, host, { radius: 25, height: 15, target, pick });
  scene.add(mesh);
  grow(mesh, matrices);
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(26, 7 * GAP_Z + 1.2),
    new THREE.MeshStandardMaterial({ color: 0x0d1424, roughness: 1 }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = -0.01;
  scene.add(floor);
  T.days.forEach((name, d) => { const s = label(THREE, name); s.position.set(-13.4, 0.3, (d - 3) * GAP_Z); scene.add(s); });
  [0, 6, 12, 18, 23].forEach(h => { const s = label(THREE, `${h}:00`); s.position.set(h - 11.5, 0.3, 3 * GAP_Z + 1.3); scene.add(s); });
  if (!data.total) note(host, T.empty); else note(host, T.drag);
}

// ---------- Where orders go: columns around the shop, rings every km ----------
function mapColumns(THREE, host, data) {
  const SCALE = 3;                                                  // world units per km
  const far = Math.max(1, ...data.cells.map(c => Math.max(Math.abs(c[0]), Math.abs(c[1]))));
  const rings = Math.min(8, Math.max(1, Math.ceil(far)));
  const max = Math.max(1, ...data.cells.map(c => c[2]));
  const side = data.cell_km * SCALE * 0.82;
  const geo = new THREE.BoxGeometry(side, 1, side);
  geo.translate(0, 0.5, 0);
  const mesh = new THREE.InstancedMesh(geo, new THREE.MeshStandardMaterial({ roughness: 0.4, metalness: 0.1 }),
    Math.max(1, data.cells.length));
  mesh.count = data.cells.length;
  const matrices = [], info = [];
  data.cells.forEach(([x, z, n], i) => {
    const t = n / max;
    const m = new THREE.Matrix4().compose(new THREE.Vector3(x * SCALE, 0, z * SCALE), new THREE.Quaternion(),
      new THREE.Vector3(1, 0.25 + t * 3.2, 1));
    mesh.setMatrixAt(i, m);
    mesh.setColorAt(i, heat(THREE, t));
    matrices.push(m);
    const dist = Math.hypot(x, z);
    info.push(`${T.orders(n)} · ${dist < 0.1 ? '<0.1' : dist.toFixed(1)} km`);
  });
  const pick = ray => {
    const hit = ray.intersectObject(mesh)[0];
    return hit ? info[hit.instanceId] : '';
  };
  const size = rings * SCALE;
  const scene = view(THREE, host, { radius: size * 1.9 + 4, height: size * 1.4 + 4, target: new THREE.Vector3(0, 0, 0), pick });
  const floor = new THREE.Mesh(new THREE.CircleGeometry(size + 1.5, 64), new THREE.MeshStandardMaterial({ color: 0x0d1424, roughness: 1 }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = -0.01;
  scene.add(floor, mesh);
  grow(mesh, matrices);
  for (let r = 1; r <= rings; r++) {
    const pts = [];
    for (let a = 0; a <= 96; a++) pts.push(new THREE.Vector3(Math.cos(a / 96 * Math.PI * 2) * r * SCALE, 0.02, Math.sin(a / 96 * Math.PI * 2) * r * SCALE));
    scene.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),
      new THREE.LineBasicMaterial({ color: 0x1e3a5f, transparent: true, opacity: 0.8 })));
    const s = label(THREE, T.km(r), '#64748b', 0.75);
    s.position.set(r * SCALE + 0.2, 0.3, 0);
    scene.add(s);
  }
  const n = label(THREE, 'N', '#93c5fd', 0.9);                       // north is up the screen at the start
  n.position.set(0, 0.3, -(size + 1));
  scene.add(n);
  const shop = new THREE.Mesh(new THREE.CylinderGeometry(0.35, 0.35, 1.6, 32),
    new THREE.MeshStandardMaterial({ color: 0x0f5132, emissive: 0x10b981, emissiveIntensity: 0.6 }));
  shop.position.y = 0.8;
  const tag = label(THREE, T.shop, '#6ee7b7', 0.85);
  tag.position.set(0, 2.1, 0);
  scene.add(shop, tag);
  if (!data.cells.length) note(host, T.empty);
  else if (!data.shop_set) note(host, T.noShop);
  else note(host, T.drag);
}

// ---------- Start: when a 3D box first scrolls into view ----------
(function () {
  const boxes = [document.getElementById('s3d-week'), document.getElementById('s3d-map')].filter(Boolean);
  if (!boxes.length) return;
  if (!hasGL()) { boxes.forEach(b => note(b, T.noGL)); return; }
  let started = false;
  const start = async () => {
    if (started) return;
    started = true;
    try {
      const [THREE, res] = await Promise.all([import('./vendor/three/three.module.min.js?v=0.169.0'), fetch('/api/stats/3d' + demoQ)]);
      if (!res.ok) throw new Error('stats ' + res.status);
      const data = await res.json();
      grow.THREE = THREE;
      const week = document.getElementById('s3d-week'), map = document.getElementById('s3d-map');
      if (week) weekBars(THREE, week, data);
      if (map) mapColumns(THREE, map, data);
    } catch (e) {
      boxes.forEach(b => note(b, T.noGL));
    }
  };
  const io = new IntersectionObserver(es => { if (es.some(x => x.isIntersecting)) { io.disconnect(); start(); } }, { rootMargin: '200px' });
  boxes.forEach(b => io.observe(b));
})();
