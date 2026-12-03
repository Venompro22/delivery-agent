// Landing hero: a small 3D city. Scooters leave the shop, follow the streets to new orders, deliver
// them and come back. three.js is loaded only when it can run well (landing.js checks WebGL,
// reduced motion and data saver); with reduced motion this draws one still frame.
import * as THREE from './vendor/three/three.module.min.js?v=0.169.0';

const BG = 0x0f1115;
const BLOCK = 2.4;                        // street to street
const R = 4;                              // streets from -R to R blocks around the shop
const SPEED = 2.6;                        // scooter speed, world units per second
const SCOOTERS = [0x60a5fa, 0x34d399, 0xa78bfa];
const TRAIL = 48;                         // points in a scooter's light trail
const MAX_WAITING = 4;                    // orders on the map at once

// Same city on every visit: the layout uses a seeded random, the traffic uses Math.random
function seeded(seed) {
  let s = seed;
  return () => (s = (s * 16807) % 2147483647) / 2147483647;
}
const street = v => Math.round(v / BLOCK) * BLOCK;                  // nearest street line
const onStreet = v => Math.abs(v - street(v)) < 1e-6;
const easeOutBack = p => 1 + 2.7 * Math.pow(p - 1, 3) + 1.7 * Math.pow(p - 1, 2);

export function mount(host, { still = false } = {}) {
  const rand = seeded(20261203);
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, window.innerWidth < 820 ? 1.5 : 2));
  renderer.setClearColor(0x000000, 0);
  host.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(BG, 17, 36);
  const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 120);
  scene.add(new THREE.HemisphereLight(0x93c5fd, 0x0b0e14, 0.9));
  const sun = new THREE.DirectionalLight(0xffffff, 1.4);
  sun.position.set(8, 16, 6);
  scene.add(sun);

  // ---------- Ground and streets ----------
  const size = (R * 2 + 6) * BLOCK * 3;                  // far past the fog: no visible edge
  const ground = new THREE.Mesh(new THREE.PlaneGeometry(size, size),
    new THREE.MeshStandardMaterial({ color: 0x0d131f, roughness: 1 }));
  ground.rotation.x = -Math.PI / 2;
  scene.add(ground);
  const roads = [];
  const e = R * BLOCK;
  for (let k = -R; k <= R; k++) {
    const a = k * BLOCK;
    roads.push(a, 0.01, -e, a, 0.01, e, -e, 0.01, a, e, 0.01, a);
  }
  const roadGeo = new THREE.BufferGeometry();
  roadGeo.setAttribute('position', new THREE.Float32BufferAttribute(roads, 3));
  scene.add(new THREE.LineSegments(roadGeo,
    new THREE.LineBasicMaterial({ color: 0x1e3a5f, transparent: true, opacity: 0.6 })));

  // ---------- Buildings: one instanced mesh + all outlines in one geometry ----------
  const boxes = [];
  const inner = BLOCK - 0.7;                                     // a block minus its sidewalks
  for (let i = -R; i < R; i++) {
    for (let j = -R; j < R; j++) {
      if (i === 0 && j === 0) continue;                          // the shop's block
      const cx = (i + 0.5) * BLOCK, cz = (j + 0.5) * BLOCK;
      const far = Math.hypot(cx, cz) / e;                        // 0 in the middle, ~1.4 at the corners
      if (rand() < 0.12) continue;                               // a small square, no building
      const lots = rand() < 0.35 ? 1 : 4;
      for (let n = 0; n < lots; n++) {
        if (lots === 4 && rand() < 0.25) continue;               // an empty lot now and then
        const w = lots === 1 ? inner : inner / 2 - 0.12;
        const ox = lots === 1 ? 0 : (n % 2 ? 1 : -1) * (inner / 4 + 0.03);
        const oz = lots === 1 ? 0 : (n < 2 ? 1 : -1) * (inner / 4 + 0.03);
        const h = (0.3 + Math.pow(rand(), 2.4) * 2.4) * Math.max(0.35, 1.2 - far);
        boxes.push({ x: cx + ox, z: cz + oz, w: w * (0.8 + rand() * 0.2), d: w * (0.8 + rand() * 0.2), h });
      }
    }
  }
  const towers = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1),
    new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.75, metalness: 0.15 }), boxes.length);
  const m4 = new THREE.Matrix4(), q = new THREE.Quaternion();
  const tones = [new THREE.Color(0x1a2540), new THREE.Color(0x1d2b4a), new THREE.Color(0x172036)];
  boxes.forEach((b, k) => {
    m4.compose(new THREE.Vector3(b.x, b.h / 2, b.z), q, new THREE.Vector3(b.w, b.h, b.d));
    towers.setMatrixAt(k, m4);
    towers.setColorAt(k, tones[k % tones.length]);
  });
  scene.add(towers);

  const edge = [], edgeColor = [];
  const roof = [0.28, 0.55, 0.98], foot = [0.04, 0.06, 0.1], top = [0.16, 0.32, 0.6];
  for (const b of boxes) {
    const x0 = b.x - b.w / 2, x1 = b.x + b.w / 2, z0 = b.z - b.d / 2, z1 = b.z + b.d / 2;
    const c = [[x0, z0], [x1, z0], [x1, z1], [x0, z1]];
    for (let k = 0; k < 4; k++) {
      const [ax, az] = c[k], [bx, bz] = c[(k + 1) % 4];
      edge.push(ax, b.h, az, bx, b.h, bz);                       // roof line: bright
      edgeColor.push(...roof, ...roof);
      edge.push(ax, 0, az, ax, b.h, az);                         // corner: fades into the ground
      edgeColor.push(...foot, ...top);
    }
  }
  const edgeGeo = new THREE.BufferGeometry();
  edgeGeo.setAttribute('position', new THREE.Float32BufferAttribute(edge, 3));
  edgeGeo.setAttribute('color', new THREE.Float32BufferAttribute(edgeColor, 3));
  scene.add(new THREE.LineSegments(edgeGeo, new THREE.LineBasicMaterial({ vertexColors: true })));

  // ---------- The shop: green building, pulse on the ground ----------
  const HOME = new THREE.Vector3(0, 0, 0);                       // the street corner scooters leave from
  const shopGeo = new THREE.BoxGeometry(inner, 1.3, inner);
  const shop = new THREE.Mesh(shopGeo, new THREE.MeshStandardMaterial(
    { color: 0x0f5132, emissive: 0x10b981, emissiveIntensity: 0.35, roughness: 0.5 }));
  shop.position.set(BLOCK / 2, 0.65, BLOCK / 2);
  const shopEdges = new THREE.LineSegments(new THREE.EdgesGeometry(shopGeo),
    new THREE.LineBasicMaterial({ color: 0x6ee7b7 }));
  shopEdges.position.copy(shop.position);
  scene.add(shop, shopEdges);
  const pulse = new THREE.Mesh(new THREE.RingGeometry(0.9, 1.0, 64), new THREE.MeshBasicMaterial(
    { color: 0x34d399, transparent: true, side: THREE.DoubleSide, depthWrite: false }));
  pulse.rotation.x = -Math.PI / 2;
  pulse.position.set(BLOCK / 2, 0.03, BLOCK / 2);
  scene.add(pulse);

  // ---------- Small animations (pins popping in and out, delivery bursts) ----------
  const tweens = [];
  const tween = (dur, fn, done) => tweens.push({ t: 0, dur, fn, done });

  // ---------- Orders: a pin on top of a building, delivered from the street next to it ----------
  const pinGeo = [new THREE.SphereGeometry(0.26, 20, 14), new THREE.ConeGeometry(0.26, 0.5, 20)];
  const pinMat = new THREE.MeshStandardMaterial({ color: 0x3b82f6, emissive: 0x2563eb, emissiveIntensity: 0.9 });
  const beamMat = new THREE.LineBasicMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.35 });
  const orders = [];
  const busy = new Set();

  function spawnOrder(instant) {
    if (orders.filter(o => !o.done).length >= MAX_WAITING) return;
    let b = null;
    for (let t = 0; t < 30 && !b; t++) {
      const c = boxes[Math.floor(Math.random() * boxes.length)];
      if (!busy.has(c) && Math.hypot(c.x, c.z) < e * 0.85) b = c;
    }
    if (!b) return;
    busy.add(b);
    const pin = new THREE.Group();
    const head = new THREE.Mesh(pinGeo[0], pinMat);
    head.position.y = 0.52;
    const tip = new THREE.Mesh(pinGeo[1], pinMat);
    tip.rotation.x = Math.PI;
    tip.position.y = 0.25;
    pin.add(head, tip);
    pin.position.set(b.x, b.h + 0.12, b.z);
    const beamGeo = new THREE.BufferGeometry().setFromPoints(
      [new THREE.Vector3(b.x, 0, b.z), new THREE.Vector3(b.x, b.h + 0.1, b.z)]);
    const beam = new THREE.Line(beamGeo, beamMat);
    scene.add(pin, beam);
    // Delivered from the closer of the two streets beside the building
    const dx = Math.abs(b.x - street(b.x)), dz = Math.abs(b.z - street(b.z));
    const at = dx < dz ? new THREE.Vector3(street(b.x), 0, b.z) : new THREE.Vector3(b.x, 0, street(b.z));
    const o = { b, pin, beam, beamGeo, at, base: b.h + 0.12, phase: Math.random() * 6, taken: false, done: false };
    orders.push(o);
    if (instant) pin.scale.setScalar(1);
    else { pin.scale.setScalar(0.001); tween(0.6, p => pin.scale.setScalar(Math.max(0.001, easeOutBack(p)))); }
  }

  function burst(at) {
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.15, 0.22, 48), new THREE.MeshBasicMaterial(
      { color: 0x4ade80, transparent: true, side: THREE.DoubleSide, depthWrite: false }));
    ring.rotation.x = -Math.PI / 2;
    ring.position.set(at.x, 0.04, at.z);
    scene.add(ring);
    tween(0.9, p => { ring.scale.setScalar(1 + p * 5); ring.material.opacity = 1 - p; },
      () => { scene.remove(ring); ring.geometry.dispose(); ring.material.dispose(); });
  }

  function deliver(o) {
    o.done = true;
    burst(o.at);
    tween(0.35, p => o.pin.scale.setScalar(Math.max(0.001, 1 - p)), () => {
      scene.remove(o.pin, o.beam);
      o.beamGeo.dispose();
      busy.delete(o.b);
      orders.splice(orders.indexOf(o), 1);
    });
  }

  // Street route from p to t: along p's street to a corner, across the grid, along t's street
  function route(p, t) {
    const corner = v => (onStreet(v.x) ? new THREE.Vector3(v.x, 0, street(v.z)) : new THREE.Vector3(street(v.x), 0, v.z));
    const a = corner(p), b = corner(t);
    const turn = Math.random() < 0.5 ? new THREE.Vector3(b.x, 0, a.z) : new THREE.Vector3(a.x, 0, b.z);
    const pts = [p.clone(), a, turn, b, t.clone()];
    return pts.filter((v, k) => k === 0 || v.distanceTo(pts[k - 1]) > 1e-6);
  }

  // ---------- Scooters with light trails and the planned route as a dashed line ----------
  const scooters = SCOOTERS.map((color, k) => {
    const g = new THREE.Group();
    const body = new THREE.Mesh(new THREE.BoxGeometry(0.46, 0.2, 0.28),
      new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.7 }));
    body.position.y = 0.16;
    const glow = new THREE.Mesh(new THREE.SphereGeometry(0.5, 16, 12), new THREE.MeshBasicMaterial(
      { color, transparent: true, opacity: 0.22, blending: THREE.AdditiveBlending, depthWrite: false }));
    glow.position.y = 0.16;
    g.add(body, glow);
    g.position.copy(HOME);
    scene.add(g);
    const pos = new Float32Array(TRAIL * 3), col = new Float32Array(TRAIL * 3);
    const c = new THREE.Color(color), bg = new THREE.Color(BG);
    for (let n = 0; n < TRAIL; n++) {
      const tc = c.clone().lerp(bg, n / (TRAIL - 1));
      col.set([tc.r, tc.g, tc.b], n * 3);
      pos.set([HOME.x, 0.1, HOME.z], n * 3);
    }
    const trailGeo = new THREE.BufferGeometry();
    trailGeo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    trailGeo.setAttribute('color', new THREE.BufferAttribute(col, 3));
    scene.add(new THREE.Line(trailGeo, new THREE.LineBasicMaterial(
      { vertexColors: true, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false })));
    return { g, color, path: [], order: null, plan: null, trailGeo, wait: k * 0.9 };
  });

  function setPath(s, path) {
    s.path = path;
    if (s.plan) { scene.remove(s.plan); s.plan.geometry.dispose(); s.plan.material.dispose(); s.plan = null; }
    if (path.length < 2) return;
    s.plan = new THREE.Line(new THREE.BufferGeometry().setFromPoints(path.map(v => new THREE.Vector3(v.x, 0.05, v.z))),
      new THREE.LineDashedMaterial({ color: s.color, dashSize: 0.25, gapSize: 0.18, transparent: true, opacity: 0.55 }));
    s.plan.computeLineDistances();
    scene.add(s.plan);
  }
  function takeNext(s) {
    const o = orders.find(x => !x.taken && !x.done);
    if (o) { o.taken = true; s.order = o; setPath(s, route(s.g.position, o.at)); return true; }
    return false;
  }

  function moveScooter(s, dt) {
    if (!s.path.length) {                                       // waiting at the shop
      if ((s.wait -= dt) <= 0) takeNext(s);
      return;
    }
    let left = SPEED * dt;
    while (left > 0 && s.path.length) {
      const target = s.path[0], p = s.g.position;
      const d = p.distanceTo(target);
      if (d > 1e-6) s.g.rotation.y = Math.atan2(-(target.z - p.z), target.x - p.x);
      if (d <= left) { p.copy(target); left -= d; s.path.shift(); } else { p.lerp(target, left / d); left = 0; }
    }
    if (!s.path.length) {
      if (s.order) {                                            // arrived: deliver, then next order or home
        deliver(s.order);
        s.order = null;
        if (!takeNext(s)) setPath(s, route(s.g.position, HOME));
      } else {                                                  // back at the shop
        setPath(s, []);
        s.wait = 0.4 + Math.random() * 0.6;
      }
    }
    const pos = s.trailGeo.attributes.position;
    pos.array.copyWithin(3, 0, (TRAIL - 1) * 3);
    pos.array.set([s.g.position.x, 0.1, s.g.position.z], 0);
    pos.needsUpdate = true;
  }

  // ---------- Camera: slow orbit, leans with the pointer ----------
  let theta = 0.75, px = 0, py = 0, tx = 0, ty = 0, time = 0, nextOrder = 0.4;
  window.addEventListener('pointermove', ev => {
    tx = ev.clientX / window.innerWidth - 0.5;
    ty = ev.clientY / window.innerHeight - 0.5;
  }, { passive: true });

  function step(dt) {
    time += dt;
    if ((nextOrder -= dt) <= 0) { spawnOrder(false); nextOrder = 1.4 + Math.random() * 1.6; }
    scooters.forEach(s => moveScooter(s, dt));
    for (const o of orders) if (!o.done) o.pin.position.y = o.base + Math.sin(time * 2.6 + o.phase) * 0.08;
    for (let k = tweens.length - 1; k >= 0; k--) {
      const tw = tweens[k];
      tw.t += dt;
      const p = Math.min(1, tw.t / tw.dur);
      tw.fn(p);
      if (p >= 1) { tweens.splice(k, 1); if (tw.done) tw.done(); }
    }
    const pp = (time % 2.2) / 2.2;                              // shop pulse
    pulse.scale.setScalar(1 + pp * 1.6);
    pulse.material.opacity = 0.7 * (1 - pp);
    theta += dt * 0.05;
    px += (tx - px) * Math.min(1, dt * 3);
    py += (ty - py) * Math.min(1, dt * 3);
    const r = host.clientWidth < 820 ? 22 : 17, a = theta + px * 0.35;
    camera.position.set(Math.cos(a) * r, (host.clientWidth < 820 ? 21 : 16) + py * 3, Math.sin(a) * r);
    camera.lookAt(0.6, 0.4, 0.6);
  }

  function resize() {
    const w = host.clientWidth, h = host.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    if (w >= 820) camera.setViewOffset(w, h, -w * 0.05, 0, w, h);   // wide screens: the shop shows between the text and the phone
    else camera.clearViewOffset();
    camera.updateProjectionMatrix();
  }
  resize();
  new ResizeObserver(resize).observe(host);

  // A busy city from the first frame: run a few seconds ahead before showing anything
  for (let k = 0; k < 3; k++) spawnOrder(true);
  for (let k = 0; k < 120; k++) step(1 / 30);
  renderer.render(scene, camera);
  host.classList.add('on');
  if (still) return;

  // ---------- Run only while the hero is on screen and the tab is visible ----------
  let running = false, visible = true, last = 0, raf = 0;
  function frame(now) {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    step(dt);
    renderer.render(scene, camera);
    raf = running ? requestAnimationFrame(frame) : 0;
  }
  function setRunning(on) {
    if (on === running) return;
    running = on;
    if (on) { last = performance.now(); raf = requestAnimationFrame(frame); }
    else if (raf) { cancelAnimationFrame(raf); raf = 0; }
  }
  new IntersectionObserver(es => { visible = es[0].isIntersecting; setRunning(visible && !document.hidden); }).observe(host);
  document.addEventListener('visibilitychange', () => setRunning(visible && !document.hidden));
  setRunning(true);
}
