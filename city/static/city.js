// Options City: five Python bots day trading options, drawn as a neon city.
// City view: one tower per bot, beams charge green (calls) or red (puts), and fire.
// Inside a tower: the bot at its desk with the Signal Scanner, the 1-minute chart and its earnings.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

// ------------------------------------------------------------------------------------------------
// helpers
// ------------------------------------------------------------------------------------------------
const $ = (id) => document.getElementById(id);
const COL = { green: 0x3dffa8, red: 0xff3d7a, cyan: 0x5ef2ff, yellow: 0xffd83d, violet: 0x8b5cff, white: 0xffffff };
const CSS = { green: '#3dffa8', red: '#ff3d7a', cyan: '#5ef2ff', yellow: '#ffd83d', white: '#ffffff', mut: '#a9a3e6' };
const MINUTES = 390;
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;

function money(v, sign = true) {
  const s = Math.abs(v) >= 1000 ? Math.round(Math.abs(v)).toLocaleString('en-US') : Math.abs(v).toFixed(0);
  if (!sign) return '$' + s;
  return (v < 0 ? '−$' : '+$') + s;
}
function shortMoney(v) {
  const a = Math.abs(v);
  const s = a >= 1000 ? (a / 1000).toFixed(a >= 10000 ? 0 : 1) + 'k' : a.toFixed(0);
  return (v < 0 ? '−$' : '+$') + s;
}
function hhmm(m) {
  const t = 570 + Math.max(0, Math.min(MINUTES - 1, Math.floor(m)));
  const h = Math.floor(t / 60), mm = t % 60;
  return `${((h + 11) % 12) + 1}:${String(mm).padStart(2, '0')}`;
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
function rng(seed) { let s = seed >>> 0; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

// ------------------------------------------------------------------------------------------------
// renderer, scenes, post-processing
// ------------------------------------------------------------------------------------------------
const canvas = $('gl');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
renderer.setPixelRatio(Math.min(devicePixelRatio, 1.75));
renderer.setSize(innerWidth, innerHeight);
renderer.toneMapping = THREE.NoToneMapping;

const city = new THREE.Scene();
city.fog = new THREE.FogExp2(0x1d1290, 0.0052);
const cityCam = new THREE.PerspectiveCamera(46, innerWidth / innerHeight, 0.5, 1200);
const CAMS = {
  front: { pos: new THREE.Vector3(0, 33, 74), target: new THREE.Vector3(0, 19, -8) },
  side: { pos: new THREE.Vector3(52, 19, 30), target: new THREE.Vector3(-2, 13, -8) },
};
cityCam.position.copy(CAMS.front.pos);
const cityCtl = new OrbitControls(cityCam, canvas);
cityCtl.target.copy(CAMS.front.target);
Object.assign(cityCtl, { enableDamping: true, dampingFactor: 0.07, minDistance: 18, maxDistance: 140,
  maxPolarAngle: Math.PI * 0.48, enablePan: true, panSpeed: 0.6, rotateSpeed: 0.55 });

const room = new THREE.Scene();
const roomCam = new THREE.PerspectiveCamera(42, innerWidth / innerHeight, 0.1, 200);
roomCam.position.set(3.4, 6.3, 8.6);
const roomCtl = new OrbitControls(roomCam, canvas);
roomCtl.target.set(0.1, 2.85, -1.0);
Object.assign(roomCtl, { enableDamping: true, minDistance: 3, maxDistance: 13, maxPolarAngle: Math.PI * 0.5,
  minAzimuthAngle: -1.1, maxAzimuthAngle: 1.1, enabled: false });

const composer = new EffectComposer(renderer);
const renderPass = new RenderPass(city, cityCam);
composer.addPass(renderPass);
const bloom = new UnrealBloomPass(new THREE.Vector2(innerWidth / 2, innerHeight / 2), 0.62, 0.45, 0.42);
composer.addPass(bloom);
composer.addPass(new OutputPass());

// ------------------------------------------------------------------------------------------------
// textures drawn on canvases
// ------------------------------------------------------------------------------------------------
function canvasTex(w, h, draw) {
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  draw(c.getContext('2d'), w, h);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}

const WINDOW_COLORS = ['#fff7dc', '#ffe58a', '#9ff6ff', '#ffffff', '#c9b8ff'];
function windowTex(seed, lit = 0.55) {
  const r = rng(seed);
  const t = canvasTex(128, 256, (g, w, h) => {
    g.fillStyle = '#0a0b36'; g.fillRect(0, 0, w, h);
    const cols = 6, rows = 18, cw = w / cols, rh = h / rows;
    for (let y = 0; y < rows; y++) for (let x = 0; x < cols; x++) {
      const on = r() < lit;
      g.fillStyle = on ? WINDOW_COLORS[Math.floor(r() * WINDOW_COLORS.length)] : '#1b1f66';
      g.globalAlpha = on ? 0.75 + r() * 0.25 : 1;
      g.fillRect(x * cw + cw * 0.22, y * rh + rh * 0.2, cw * 0.56, rh * 0.55);
    }
    g.globalAlpha = 1;
  });
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.magFilter = THREE.NearestFilter;
  return t;
}
const WIN = [1, 2, 3, 4, 5, 6].map((s) => windowTex(s * 97));

function neonSign(text, color, w = 512, h = 160) {
  return canvasTex(w, h, (g) => {
    g.fillStyle = 'rgba(6,8,30,0.92)'; g.fillRect(6, 6, w - 12, h - 12);
    g.strokeStyle = color; g.lineWidth = 7; g.shadowColor = color; g.shadowBlur = 22;
    g.strokeRect(10, 10, w - 20, h - 20);
    g.font = `900 ${Math.round(h * 0.44)}px "Segoe UI",system-ui,sans-serif`;
    g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillStyle = color; g.shadowBlur = 26; g.fillText(text, w / 2, h / 2 + 3);
    g.shadowBlur = 0; g.fillStyle = '#ffffff'; g.globalAlpha = 0.55; g.fillText(text, w / 2, h / 2 + 3);
  });
}

// ------------------------------------------------------------------------------------------------
// beam + glow shaders
// ------------------------------------------------------------------------------------------------
function beamMaterial(color) {
  return new THREE.ShaderMaterial({
    uniforms: { color: { value: new THREE.Color(color) }, opacity: { value: 0 }, time: { value: 0 } },
    vertexShader: `varying vec2 vUv; varying vec3 vN; varying vec3 vV;
      void main(){ vUv=uv; vec4 mv=modelViewMatrix*vec4(position,1.0); vN=normalize(normalMatrix*normal); vV=normalize(-mv.xyz);
      gl_Position=projectionMatrix*mv; }`,
    fragmentShader: `uniform vec3 color; uniform float opacity; uniform float time; varying vec2 vUv; varying vec3 vN; varying vec3 vV;
      void main(){ float f=abs(dot(vN,vV)); float core=pow(f,2.2);
        float fade=pow(1.0-vUv.y,1.4); float ripple=0.85+0.15*sin(vUv.y*60.0-time*8.0);
        float a=opacity*core*fade*ripple; gl_FragColor=vec4(mix(color,vec3(1.0),core*0.55)*a,a); }`,
    transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide,
  });
}
function glowMaterial(color) {
  return new THREE.ShaderMaterial({
    uniforms: { color: { value: new THREE.Color(color) }, opacity: { value: 0 } },
    vertexShader: `varying vec3 vN; varying vec3 vV; void main(){ vec4 mv=modelViewMatrix*vec4(position,1.0);
      vN=normalize(normalMatrix*normal); vV=normalize(-mv.xyz); gl_Position=projectionMatrix*mv; }`,
    fragmentShader: `uniform vec3 color; uniform float opacity; varying vec3 vN; varying vec3 vV;
      void main(){ float f=abs(dot(vN,vV)); float a=opacity*(0.35+0.65*pow(f,1.5)); gl_FragColor=vec4(mix(color,vec3(1.0),f*0.6)*a,a); }`,
    transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
  });
}

// ------------------------------------------------------------------------------------------------
// the city
// ------------------------------------------------------------------------------------------------
const root = new THREE.Group();
city.add(root);

// sky dome
{
  const sky = new THREE.Mesh(new THREE.SphereGeometry(600, 32, 16), new THREE.ShaderMaterial({
    side: THREE.BackSide, depthWrite: false, fog: false,
    vertexShader: `varying vec3 vP; void main(){ vP=position; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0);} `,
    fragmentShader: `varying vec3 vP; void main(){ float h=normalize(vP).y;
      vec3 top=vec3(0.02,0.01,0.09); vec3 mid=vec3(0.10,0.04,0.42); vec3 hor=vec3(0.17,0.09,0.68);
      vec3 c=h>0.0? mix(hor,mix(mid,top,smoothstep(0.08,0.55,h)),smoothstep(0.0,0.08,h)) : hor*0.7;
      gl_FragColor=vec4(c,1.0);} `,
  }));
  city.add(sky);
  const n = 1400, pos = new Float32Array(n * 3), r = rng(11);
  for (let i = 0; i < n; i++) {
    const th = r() * Math.PI * 2, ph = Math.acos(0.15 + r() * 0.85), R = 520;
    pos.set([R * Math.sin(ph) * Math.cos(th), R * Math.cos(ph), R * Math.sin(ph) * Math.sin(th)], i * 3);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  city.add(new THREE.Points(g, new THREE.PointsMaterial({ color: 0xdcd6ff, size: 1.6, sizeAttenuation: false, fog: false,
    transparent: true, opacity: 0.8 })));
}

// ground, grid, plaza
{
  const ground = new THREE.Mesh(new THREE.PlaneGeometry(900, 900), new THREE.MeshBasicMaterial({ color: 0x150d7c }));
  ground.rotation.x = -Math.PI / 2;
  root.add(ground);
  const grid = new THREE.GridHelper(900, 150, 0x6c5cff, 0x4b3fe0);
  grid.material.transparent = true; grid.material.opacity = 0.32; grid.position.y = 0.02;
  root.add(grid);

  const plaza = new THREE.Mesh(new THREE.CircleGeometry(40, 96), new THREE.MeshBasicMaterial({ color: 0x1f169f }));
  plaza.rotation.x = -Math.PI / 2; plaza.position.y = 0.05;
  root.add(plaza);
  const pts = [];
  for (let i = 0; i < 16; i++) {           // spokes
    const a = (i / 16) * Math.PI * 2;
    pts.push(new THREE.Vector3(Math.cos(a) * 8, 0.08, Math.sin(a) * 8), new THREE.Vector3(Math.cos(a) * 38, 0.08, Math.sin(a) * 38));
  }
  for (const R of [16, 27]) for (let i = 0; i < 96; i++) {   // inner rings
    const a = (i / 96) * Math.PI * 2, b = ((i + 1) / 96) * Math.PI * 2;
    pts.push(new THREE.Vector3(Math.cos(a) * R, 0.08, Math.sin(a) * R), new THREE.Vector3(Math.cos(b) * R, 0.08, Math.sin(b) * R));
  }
  const lines = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts),
    new THREE.LineBasicMaterial({ color: 0x9b8cff, transparent: true, opacity: 0.38 }));
  root.add(lines);

  const ring = (r1, r2, color, y = 0.1) => {
    const m = new THREE.Mesh(new THREE.RingGeometry(r1, r2, 160), new THREE.MeshBasicMaterial({ color, side: THREE.DoubleSide }));
    m.rotation.x = -Math.PI / 2; m.position.y = y; root.add(m); return m;
  };
  ring(37.6, 38.0, 0x8fe9ff);
  ring(38.0, 41.4, 0x140d6e, 0.07);                // the road
  ring(41.4, 42.2, 0xc8c2ff);                      // glowing curb
  ring(46, 46.5, 0x7a6bff);
}

// traffic: lights driving around the ring road
const traffic = (() => {
  const n = 70, geo = new THREE.BoxGeometry(0.9, 0.28, 0.42);
  const mesh = new THREE.InstancedMesh(geo, new THREE.MeshBasicMaterial({ color: 0xffffff }), n);
  const lane = [], phase = [], speed = [], r = rng(5);
  const col = new THREE.Color();
  for (let i = 0; i < n; i++) {
    lane.push(i % 2 ? 39.0 : 40.4); phase.push(r() * Math.PI * 2); speed.push((i % 2 ? 1 : -1) * (0.05 + r() * 0.05));
    mesh.setColorAt(i, col.set(i % 2 ? 0xfff2c4 : (r() < 0.5 ? 0x9ff6ff : 0xff7aa8)));
  }
  root.add(mesh);
  const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0), p = new THREE.Vector3(), s = new THREE.Vector3(1, 1, 1);
  return (t) => {
    for (let i = 0; i < n; i++) {
      const a = phase[i] + t * speed[i];
      p.set(Math.cos(a) * lane[i], 0.3, Math.sin(a) * lane[i]);
      q.setFromAxisAngle(up, -a);
      mesh.setMatrixAt(i, m4.compose(p, q, s));
    }
    mesh.instanceMatrix.needsUpdate = true;
  };
})();

// railing with lamps
{
  const n = 120, R = 43.4;
  const posts = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.06, 0.06, 1.7, 6), new THREE.MeshBasicMaterial({ color: 0x8a7cff }), n);
  const lamps = new THREE.InstancedMesh(new THREE.SphereGeometry(0.22, 10, 8), new THREE.MeshBasicMaterial({ color: 0xffffff }), n / 4);
  const m4 = new THREE.Matrix4();
  for (let i = 0; i < n; i++) {
    const a = (i / n) * Math.PI * 2;
    posts.setMatrixAt(i, m4.makeTranslation(Math.cos(a) * R, 0.85, Math.sin(a) * R));
    if (i % 4 === 0) lamps.setMatrixAt(i / 4, m4.makeTranslation(Math.cos(a) * R, 1.85, Math.sin(a) * R));
  }
  root.add(posts, lamps);
  const rail = new THREE.Mesh(new THREE.TorusGeometry(R, 0.09, 6, 220), new THREE.MeshBasicMaterial({ color: 0xc9c0ff }));
  rail.rotation.x = Math.PI / 2; rail.position.y = 1.7;
  root.add(rail);
}

// distant skyline
{
  const r = rng(77);
  const box = new THREE.BoxGeometry(1, 1, 1);
  box.translate(0, 0.5, 0);
  const groups = WIN.slice(0, 3).map((tex) => {
    const t = tex.clone(); t.needsUpdate = true; t.repeat.set(2, 3);
    return { mat: new THREE.MeshBasicMaterial({ map: t, color: 0x7a70e0 }), list: [] };
  });
  for (let i = 0; i < 260; i++) {
    const a = r() * Math.PI * 2, d = 75 + r() * 110;
    const x = Math.cos(a) * d, z = Math.sin(a) * d;
    if (z > 30 && Math.abs(x) < 70) continue;        // keep the view toward the camera open
    groups[i % 3].list.push([x, z, 4 + r() * 8, 6 + Math.pow(r(), 1.6) * 46, 4 + r() * 8]);
  }
  const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), p = new THREE.Vector3(), s = new THREE.Vector3();
  for (const g of groups) {
    const mesh = new THREE.InstancedMesh(box, g.mat, g.list.length);
    g.list.forEach(([x, z, w, h, d], i) => mesh.setMatrixAt(i, m4.compose(p.set(x, 0, z), q, s.set(w, h, d))));
    root.add(mesh);
  }
}

// the big price chart behind the skyline
const chartWall = (() => {
  const W = 2048, H = 560;
  const c = document.createElement('canvas'); c.width = W; c.height = H;
  const tex = new THREE.CanvasTexture(c); tex.colorSpace = THREE.SRGBColorSpace;
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(250, 68), new THREE.MeshBasicMaterial({
    map: tex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, fog: false }));
  mesh.position.set(0, 36, -112);
  root.add(mesh);
  const g = c.getContext('2d');
  function draw(closes, n) {
    g.clearRect(0, 0, W, H);
    g.strokeStyle = 'rgba(190,200,255,0.20)'; g.lineWidth = 2;
    for (let x = 30; x < W; x += 64) { g.beginPath(); g.moveTo(x, 20); g.lineTo(x, H); g.stroke(); }
    if (!closes || n < 2) { tex.needsUpdate = true; return; }
    const seg = closes.slice(0, n);
    let lo = Math.min(...closes), hi = Math.max(...closes);
    if (hi - lo < 1e-6) hi = lo + 1;
    const X = (i) => 20 + (i / (MINUTES - 1)) * (W - 40), Y = (v) => H - 40 - ((v - lo) / (hi - lo)) * (H - 110);
    g.fillStyle = 'rgba(120,200,255,0.20)';
    for (let i = 0; i < n; i += 3) { const y = Y(seg[i]); g.fillRect(X(i) - 2, y, 4, H - y); }
    g.beginPath(); seg.forEach((v, i) => (i ? g.lineTo(X(i), Y(v)) : g.moveTo(X(i), Y(v))));
    g.strokeStyle = 'rgba(160,230,255,0.55)'; g.lineWidth = 12; g.stroke();
    g.strokeStyle = '#ffffff'; g.lineWidth = 4; g.stroke();
    tex.needsUpdate = true;
  }
  return { draw };
})();

// neon billboards from the video
const signs = [];
for (const [text, color, x, y, z, w] of [
  ['BUY THE DIP', '#5ef2ff', -21, 35, -34, 14], ['VWAP', '#5ef2ff', 21, 36, -34, 10],
  ['THETA GANG', '#ffd83d', 47, 31, -22, 13], ['0DTE', '#ff3d7a', -47, 31, -22, 9],
]) {
  const tex = neonSign(text, color);
  const sign = new THREE.Mesh(new THREE.PlaneGeometry(w, w * 0.31), new THREE.MeshBasicMaterial({ map: tex, transparent: true, fog: false }));
  sign.position.set(x, y, z);
  sign.lookAt(0, y - 4, 60);
  const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.15, 0.15, y, 6), new THREE.MeshBasicMaterial({ color: 0x3a2f9e }));
  pole.position.set(x, y / 2, z - 0.3);
  root.add(sign, pole);
  signs.push(sign);
}

// cones ("trees") and small buildings
const coneGeo = new THREE.ConeGeometry(0.5, 1.6, 8);
const coneMat = new THREE.MeshBasicMaterial({ color: 0x47e3ff });
function addCones(group, list) {
  const mesh = new THREE.InstancedMesh(coneGeo, coneMat, list.length);
  const m4 = new THREE.Matrix4();
  list.forEach(([x, z, s], i) => mesh.setMatrixAt(i, m4.makeScale(s, s, s).setPosition(x, 0.8 * s, z)));
  group.add(mesh);
}
const edgeMat = new THREE.LineBasicMaterial({ color: 0xa996ff, transparent: true, opacity: 0.55 });
function building(w, h, d, texIdx, repeatX = 1) {
  const t = WIN[texIdx % WIN.length].clone(); t.needsUpdate = true;
  t.repeat.set(Math.max(1, Math.round(w / 2.2 * repeatX)), Math.max(1, Math.round(h / 5)));
  const side = new THREE.MeshBasicMaterial({ map: t });
  const top = new THREE.MeshBasicMaterial({ color: 0x0c0a3c });
  const geo = new THREE.BoxGeometry(w, h, d); geo.translate(0, h / 2, 0);
  const m = new THREE.Mesh(geo, [side, side, top, top, side, side]);
  m.add(new THREE.LineSegments(new THREE.EdgesGeometry(geo), edgeMat));
  return m;
}

// --- towers ----------------------------------------------------------------------------------------
const SLOTS = [
  { x: 0, z: -12, h: 36, fp: 4.4, star: true },
  { x: -15.5, z: -17, h: 26, fp: 3.3 },
  { x: 15.5, z: -17, h: 26, fp: 3.3 },
  { x: -29, z: -6, h: 21, fp: 3.2 },
  { x: 29, z: -6, h: 21, fp: 3.2 },
];
const PREFERRED = { star: 0, qqq_trend: 1, spy: 2, qqq_og: 3, iwm: 4 };
const towers = {};          // worker id -> tower object
const pickables = [];

function makeTower(worker, slot, i) {
  const g = new THREE.Group();
  g.position.set(slot.x, 0, slot.z);
  const r = rng(31 + i * 13);
  const base = new THREE.Mesh(new THREE.BoxGeometry(slot.fp * 3.4, 0.5, slot.fp * 3.4), new THREE.MeshBasicMaterial({ color: 0x0d0a45 }));
  base.position.y = 0.25;
  base.add(new THREE.LineSegments(new THREE.EdgesGeometry(base.geometry), new THREE.LineBasicMaterial({ color: 0x8fe9ff })));
  g.add(base);

  let y = 0.5, w = slot.fp;
  const tiers = slot.star ? [0.42, 0.3, 0.18, 0.1] : [0.5, 0.32, 0.18];
  const body = new THREE.Group();
  tiers.forEach((frac, k) => {
    const h = slot.h * frac;
    const b = building(w, h, w, i + k);
    b.position.y = y;
    body.add(b);
    const halo = new THREE.Mesh(new THREE.TorusGeometry(w * 0.85, 0.07, 6, 48), new THREE.MeshBasicMaterial({ color: k % 2 ? 0xffffff : 0x9ff6ff }));
    halo.rotation.x = Math.PI / 2; halo.position.y = y + h + 0.15;
    body.add(halo);
    y += h; w *= 0.78;
  });
  g.add(body);
  const top = y;
  const spire = new THREE.Mesh(new THREE.CylinderGeometry(0.06, 0.14, 4, 6), new THREE.MeshBasicMaterial({ color: 0xffffff }));
  spire.position.y = top + 2;
  g.add(spire);

  // little buildings around the tower
  for (let k = 0; k < 6; k++) {
    const a = (k / 6) * Math.PI * 2 + r() * 0.5, d = slot.fp * (1.05 + r() * 0.35);
    const bw = 0.9 + r() * 1.2, bh = 2 + r() * slot.h * 0.22;
    const b = building(bw, bh, bw, k + i);
    b.position.set(Math.cos(a) * d, 0.5, Math.sin(a) * d);
    g.add(b);
  }
  addCones(g, Array.from({ length: 7 }, (_, k) => {
    const a = (k / 7) * Math.PI * 2 + 0.3; const d = slot.fp * 1.6;
    return [Math.cos(a) * d, Math.sin(a) * d, 0.6 + r() * 0.4];
  }));

  let crosshair = null;
  if (slot.star) {         // the crosshair halo on the center tower
    crosshair = new THREE.Group();
    const white = new THREE.MeshBasicMaterial({ color: 0xffffff });
    const ringM = new THREE.Mesh(new THREE.TorusGeometry(4.6, 0.14, 8, 64), white);
    const bar1 = new THREE.Mesh(new THREE.BoxGeometry(15, 0.22, 0.22), white);
    const bar2 = new THREE.Mesh(new THREE.BoxGeometry(0.22, 9, 0.22), white);
    crosshair.add(ringM, bar1, bar2);
    crosshair.position.y = top + 6.5;
    g.add(crosshair);
  }

  // beam
  const beamC = beamMaterial(COL.green);
  const beam = new THREE.Mesh(new THREE.CylinderGeometry(1.1, 1.1, 150, 24, 1, true), beamC);
  beam.geometry.translate(0, 75, 0);
  beam.position.y = top + 1;
  const coreM = beamMaterial(COL.green);
  const core = new THREE.Mesh(new THREE.CylinderGeometry(0.3, 0.3, 150, 12, 1, true), coreM);
  core.geometry.translate(0, 75, 0);
  core.position.y = top + 1;
  g.add(beam, core);

  // fire flash
  const flashM = glowMaterial(COL.green);
  const flash = new THREE.Mesh(new THREE.SphereGeometry(1, 24, 16), flashM);
  flash.position.y = top + 3; flash.visible = false;
  g.add(flash);
  const shockM = new THREE.MeshBasicMaterial({ color: COL.green, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide });
  const shock = new THREE.Mesh(new THREE.RingGeometry(0.9, 1, 64), shockM);
  shock.rotation.x = -Math.PI / 2; shock.position.y = 0.6;
  g.add(shock);

  const hit = new THREE.Mesh(new THREE.BoxGeometry(slot.fp * 2.2, top + 6, slot.fp * 2.2), new THREE.MeshBasicMaterial({ visible: false }));
  hit.position.y = (top + 6) / 2; hit.userData.worker = worker.id;
  g.add(hit); pickables.push(hit);
  root.add(g);

  const tag = document.createElement('div');
  tag.className = 'tag';
  tag.innerHTML = `<b>${esc(worker.name)}</b><span class="st">watching</span><br><span class="earn">earned +$0</span>`;
  tag.addEventListener('click', () => enterRoom(worker.id));
  $('labels').appendChild(tag);

  return { worker, g, top, beam, beamC, core, coreM, flash, flashM, shock, shockM, crosshair, tag,
    st: tag.querySelector('.st'), earn: tag.querySelector('.earn'), boost: 0, flashT: 9, color: new THREE.Color(COL.green),
    anchor: new THREE.Vector3(slot.star ? -7.5 : 0, top + (slot.star ? 9 : 7), 0), lastTag: '' };
}

// --- the vault ------------------------------------------------------------------------------------
const vault = (() => {
  const g = new THREE.Group(); g.position.set(0, 0, 11);
  const pad = new THREE.Mesh(new THREE.CylinderGeometry(8.2, 8.6, 0.4, 64), new THREE.MeshBasicMaterial({ color: 0x0e0a48 }));
  pad.position.y = 0.2; g.add(pad);
  const padRing = new THREE.Mesh(new THREE.TorusGeometry(8.4, 0.12, 6, 96), new THREE.MeshBasicMaterial({ color: 0xffffff }));
  padRing.rotation.x = Math.PI / 2; padRing.position.y = 0.45; g.add(padRing);
  const stripes = canvasTex(512, 128, (c, w, h) => {
    for (let i = 0; i < 24; i++) { c.fillStyle = i % 2 ? '#f9e7d2' : '#c86c4a'; c.fillRect((i / 24) * w, 0, w / 24 + 1, h); }
  });
  const drum = new THREE.Mesh(new THREE.CylinderGeometry(3.6, 3.6, 3.4, 48, 1, true), new THREE.MeshBasicMaterial({ map: stripes, side: THREE.DoubleSide }));
  drum.position.y = 2.1; g.add(drum);
  const dome = new THREE.Mesh(new THREE.SphereGeometry(3.65, 48, 24, 0, Math.PI * 2, 0, Math.PI / 2), new THREE.MeshBasicMaterial({ color: 0xffe2c4 }));
  dome.position.y = 3.8; g.add(dome);
  const glow = new THREE.Mesh(new THREE.SphereGeometry(4.4, 32, 16), glowMaterial(0xffe9c8));
  glow.material.uniforms.opacity.value = 0.12; glow.position.y = 4.4; g.add(glow);
  addCones(g, Array.from({ length: 12 }, (_, k) => { const a = (k / 12) * Math.PI * 2; return [Math.cos(a) * 6.5, Math.sin(a) * 6.5, 0.7]; }));
  const hit = new THREE.Mesh(new THREE.CylinderGeometry(5, 5, 9, 12), new THREE.MeshBasicMaterial({ visible: false }));
  hit.position.y = 4; hit.userData.vault = true; g.add(hit); pickables.push(hit);
  root.add(g);
  const tag = document.createElement('div');
  tag.className = 'tag vault';
  tag.innerHTML = `<b>THE VAULT · 0 TRADING DAYS</b><div class="big">+$0</div><small>5 workers on shift · tap for payroll</small>`;
  tag.addEventListener('click', () => openSummary());
  $('labels').appendChild(tag);
  return { g, glow, tag, head: tag.querySelector('b'), big: tag.querySelector('.big'), small: tag.querySelector('small'),
    anchor: new THREE.Vector3(0, 10.5, 0), pulse: 0 };
})();

// the day's result glowing on the center tower
const dayGlow = document.createElement('div');
dayGlow.className = 'dayglow';
dayGlow.innerHTML = `<span class="h">—</span><span class="v">+$0</span>`;
$('labels').appendChild(dayGlow);

// ------------------------------------------------------------------------------------------------
// inside a tower: the room with the bot at its desk
// ------------------------------------------------------------------------------------------------
const desk = (() => {
  room.background = new THREE.Color(0x140a4a);
  room.add(new THREE.AmbientLight(0x8a80ff, 1.2));
  const key = new THREE.DirectionalLight(0xffffff, 2.2); key.position.set(4, 8, 6); room.add(key);
  const rim = new THREE.PointLight(0x5ef2ff, 30, 12); rim.position.set(-3, 4, 1); room.add(rim);

  const floor = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), new THREE.MeshBasicMaterial({ color: 0x07061c }));
  floor.rotation.x = -Math.PI / 2; room.add(floor);
  const grid = new THREE.GridHelper(60, 60, 0x6b4cff, 0x4a34d0); grid.position.y = 0.01;
  grid.material.transparent = true; grid.material.opacity = 0.55; room.add(grid);

  const sky = canvasTex(1024, 512, (g, w, h) => {
    const gr = g.createLinearGradient(0, 0, 0, h); gr.addColorStop(0, '#2a0f8a'); gr.addColorStop(0.6, '#6b33f0'); gr.addColorStop(1, '#8f5cff');
    g.fillStyle = gr; g.fillRect(0, 0, w, h);
    const r = rng(3); g.fillStyle = '#f4eaff';
    for (let i = 0; i < 70; i++) g.fillRect(r() * w, r() * h * 0.55, 3, 3);
  });
  const back = new THREE.Mesh(new THREE.PlaneGeometry(40, 20), new THREE.MeshBasicMaterial({ map: sky }));
  back.position.set(0, 10, -17); back.scale.set(1.6, 1.4, 1); room.add(back);
  const r = rng(8);
  for (let i = 0; i < 14; i++) {
    const w = 2 + r() * 2.4, h = 3 + r() * 5.5;
    const b = building(w, h, 1.2, i);
    b.position.set(-20 + i * 3.1 + r(), 0, -14 + r() * 1.5);
    room.add(b);
  }
  // desk
  const deskTop = new THREE.Mesh(new THREE.BoxGeometry(8.2, 0.16, 2.4), new THREE.MeshStandardMaterial({ color: 0x14163f, roughness: 0.6 }));
  deskTop.position.set(0, 1.7, -0.6); room.add(deskTop);
  deskTop.add(new THREE.LineSegments(new THREE.EdgesGeometry(deskTop.geometry), new THREE.LineBasicMaterial({ color: 0x5ef2ff })));
  const legM = new THREE.MeshBasicMaterial({ color: 0x2f4dff });
  for (const x of [-3.9, 3.9]) for (const z of [-1.6, 0.4]) {
    const leg = new THREE.Mesh(new THREE.BoxGeometry(0.16, 1.7, 0.16), legM); leg.position.set(x, 0.85, z - 0.1); room.add(leg);
  }
  // monitors
  function monitor(w, h, x, y, z, ry) {
    const c = document.createElement('canvas'); c.width = 1024; c.height = Math.round(1024 * h / w);
    const tex = new THREE.CanvasTexture(c); tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = 8;
    const grp = new THREE.Group(); grp.position.set(x, y, z); grp.rotation.y = ry;
    const frame = new THREE.Mesh(new THREE.BoxGeometry(w + 0.12, h + 0.12, 0.08), new THREE.MeshStandardMaterial({ color: 0x0b0b1e }));
    frame.add(new THREE.LineSegments(new THREE.EdgesGeometry(frame.geometry), new THREE.LineBasicMaterial({ color: 0x5b6cff })));
    const screen = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ map: tex, toneMapped: false }));
    screen.position.z = 0.045;
    const stand = new THREE.Mesh(new THREE.CylinderGeometry(0.06, 0.06, y - 1.78 - h / 2, 8), new THREE.MeshStandardMaterial({ color: 0x8c90ff }));
    stand.position.y = -(h / 2) - (y - 1.78 - h / 2) / 2;
    grp.add(frame, screen, stand); room.add(grp);
    return { c, g: c.getContext('2d'), tex };
  }
  const scanner = monitor(2.5, 1.62, -2.75, 2.95, -0.9, 0.32);
  const chart = monitor(2.7, 1.62, 0.15, 3.05, -1.25, 0);
  const earned = monitor(2.5, 1.62, 3.05, 2.95, -0.9, -0.32);

  // big red button, pad, cups
  const button = new THREE.Mesh(new THREE.CylinderGeometry(0.42, 0.46, 0.22, 32), new THREE.MeshStandardMaterial({ color: 0xff2e63, emissive: 0x7a0020, roughness: 0.35 }));
  button.position.set(-1.3, 1.9, 0.05); room.add(button);
  const pad = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.03, 0.35), new THREE.MeshBasicMaterial({ color: 0x3fe0c8 }));
  pad.position.set(-2.2, 1.8, 0.15); pad.rotation.y = 0.4; room.add(pad);
  for (const [x, c] of [[2.4, 0xffe066], [1.9, 0xffffff]]) {
    const cup = new THREE.Mesh(new THREE.CylinderGeometry(0.17, 0.14, 0.42, 20), new THREE.MeshStandardMaterial({ color: c, roughness: 0.4 }));
    cup.position.set(x, 1.99, 0.05); room.add(cup);
  }
  const keyboard = new THREE.Mesh(new THREE.BoxGeometry(1.5, 0.05, 0.5), new THREE.MeshStandardMaterial({ color: 0x4fe3c0, emissive: 0x0e4a40 }));
  keyboard.position.set(0.3, 1.81, 0.15); room.add(keyboard);

  // the bot
  const bot = new THREE.Group(); bot.position.set(1.05, 0, 1.75);
  const bodyM = new THREE.MeshStandardMaterial({ color: 0x07070f, roughness: 0.5 });
  const body = new THREE.Mesh(new THREE.BoxGeometry(1.35, 1.7, 0.9), bodyM); body.position.y = 1.75; bot.add(body);
  const stripe = new THREE.Mesh(new THREE.BoxGeometry(0.16, 1.2, 0.02), new THREE.MeshBasicMaterial({ color: 0xffffff }));
  stripe.position.set(0.1, 1.7, 0.46); bot.add(stripe);
  const legs = new THREE.Mesh(new THREE.BoxGeometry(1.1, 0.9, 0.7), bodyM); legs.position.y = 0.45; bot.add(legs);
  const headG = new THREE.Group(); headG.position.y = 3.15; bot.add(headG);
  const mint = new THREE.MeshStandardMaterial({ color: 0x9ff5df, roughness: 0.18, metalness: 0.1 });
  headG.add(new THREE.Mesh(new THREE.SphereGeometry(0.64, 40, 28), mint));
  const earM = new THREE.MeshStandardMaterial({ color: 0xff3d6e, emissive: 0x5a0020, roughness: 0.3 });
  for (const s of [-1, 1]) {
    const ear = new THREE.Mesh(new THREE.CylinderGeometry(0.26, 0.26, 0.2, 24), earM);
    ear.rotation.z = Math.PI / 2; ear.position.x = s * 0.68; headG.add(ear);
  }
  const band = new THREE.Mesh(new THREE.TorusGeometry(0.7, 0.05, 8, 40, Math.PI), new THREE.MeshStandardMaterial({ color: 0x1b1b2a }));
  headG.add(band);
  const ant = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.025, 0.6, 6), new THREE.MeshStandardMaterial({ color: 0xffffff }));
  ant.position.y = 0.95; headG.add(ant);
  const antBall = new THREE.Mesh(new THREE.SphereGeometry(0.09, 16, 12), new THREE.MeshBasicMaterial({ color: 0xffffff }));
  antBall.position.y = 1.27; headG.add(antBall);
  const arms = [];
  for (const s of [-1, 1]) {
    const pivot = new THREE.Group(); pivot.position.set(s * 0.82, 2.4, 0); bot.add(pivot);
    const upper = new THREE.Mesh(new THREE.CylinderGeometry(0.13, 0.13, 1.1, 12), new THREE.MeshStandardMaterial({ color: 0xf1f3ff, roughness: 0.3 }));
    upper.position.y = -0.55; pivot.add(upper);
    const hand = new THREE.Mesh(new THREE.SphereGeometry(0.2, 16, 12), new THREE.MeshStandardMaterial({ color: 0xdfe3ff, roughness: 0.3 }));
    hand.position.y = -1.15; pivot.add(hand);
    arms.push({ pivot, s });
  }
  room.add(bot);
  return { scanner, chart, earned, button, bot, headG, antBall, arms, cheer: 0, press: 0 };
})();

// ------------------------------------------------------------------------------------------------
// state
// ------------------------------------------------------------------------------------------------
const S = {
  status: null, replay: null, live: null, mode: 'replay', dayIdx: 0, minute: 0, lastMin: -1, playing: true, speed: 60,
  evIdx: 0, base: {}, earned: {}, dayReal: 0, hist: {}, side: {}, lockWhy: {}, view: 'city', sel: null, cam: 'front',
  ended: false, pauseUntil: 0, workers: [], liveTimer: null,
};

function curDay() { return S.mode === 'live' ? S.live?.day : S.replay?.days[S.dayIdx]; }
function nDays() { return S.mode === 'live' ? 1 : (S.replay?.days.length || 0); }

function buildTowers(workers) {
  const used = new Set();
  const order = workers.map((w, i) => {
    let slot = PREFERRED[w.id];
    if (slot === undefined || used.has(slot)) slot = [0, 1, 2, 3, 4].find((k) => !used.has(k)) ?? i;
    used.add(slot);
    return [w, slot];
  });
  order.forEach(([w, slot], i) => { if (slot < SLOTS.length) towers[w.id] = makeTower(w, SLOTS[slot], i); });
}

function resetHistory(upToDay) {
  S.base = {}; S.hist = {}; S.side = {}; S.lockWhy = {};
  for (const w of S.workers) { S.base[w.id] = 0; S.hist[w.id] = []; }
  if (S.mode !== 'replay') return;
  for (let i = 0; i < upToDay; i++) {
    const d = S.replay.days[i];
    for (const w of S.workers) S.base[w.id] += d.workers[w.id] || 0;
    for (const ev of d.events) if (ev.w && (ev.k === 'fire' || ev.k === 'exit' || ev.k === 'skip')) pushHist(ev, d);
  }
}
function pushHist(ev, d) {
  const h = S.hist[ev.w]; if (!h) return;
  h.push({ ...ev, day: d.label });
  if (h.length > 400) h.splice(0, 100);
}

function startDay(idx) {
  S.dayIdx = idx; S.minute = 0; S.lastMin = -1; S.evIdx = 0; S.dayReal = 0; S.ended = false;
  resetHistory(idx);
  S.earned = { ...S.base };
  for (const t of Object.values(towers)) t.boost = 0;
  $('tape').innerHTML = '';
  renderDays();
}

// ------------------------------------------------------------------------------------------------
// events from the recording
// ------------------------------------------------------------------------------------------------
function processEvents(day, upto, quiet = false) {
  const evs = day.events;
  while (S.evIdx < evs.length && evs[S.evIdx].m <= upto) {
    const ev = evs[S.evIdx++];
    const t = ev.w && towers[ev.w];
    const name = ev.w ? (S.workers.find((w) => w.id === ev.w)?.name || ev.w) : 'CITY';
    if (ev.k === 'fire') {
      S.side[ev.w] = ev.side;
      pushHist(ev, day);
      if (t && !quiet) fireFx(t, ev.side);
      if (!quiet) tape(name, `${day.label} ${hhmm(ev.m)} ${ev.side === 'C' ? '▲' : '▼'} bought ${ev.qty} ${ev.side === 'C' ? 'CALL' : 'PUT'} @ ${ev.px.toFixed(2)}`);
      if (S.sel === ev.w && !quiet) { desk.cheer = 1; desk.press = 1; }
    } else if (ev.k === 'exit') {
      S.earned[ev.w] = (S.earned[ev.w] || 0) + ev.pnl;
      S.dayReal += ev.pnl;
      pushHist(ev, day);
      if (t && !quiet) floatText(t, ev.pnl);
      if (!quiet) { tape(name, `${day.label} ${hhmm(ev.m)} sold ${money(ev.pnl)} · ${ev.reason}`); vault.pulse = 1; }
    } else if (ev.k === 'lock') {
      S.lockWhy[ev.w] = ev.why;
      if (!quiet) tape(name, `${day.label} ${hhmm(ev.m)} 🔒 ${ev.why}`);
    } else if (ev.k === 'halt') {
      if (!quiet) tape('CITY', `${day.label} ${hhmm(ev.m)} ■ STOP ALL: everyone out, done for today`);
    } else if (ev.k === 'citylock') {
      if (!quiet) tape('CITY', `${day.label} ${hhmm(ev.m)} 🔒 ${ev.why}, everyone stops for the day`);
    } else if (ev.k === 'skip') {
      pushHist(ev, day);
    }
  }
}

function tape(name, text) {
  const el = document.createElement('span');
  el.innerHTML = `<b>${esc(name)}</b>${esc(text)}`;
  const tp = $('tape');
  tp.prepend(el);
  while (tp.children.length > 24) tp.lastChild.remove();
}

function fireFx(t, side) {
  const c = side === 'C' ? COL.green : COL.red;
  t.flashM.uniforms.color.value.set(c);
  t.shockM.color.set(c);
  t.flashT = 0; t.boost = 1;
}

const _v = new THREE.Vector3();
function floatText(t, pnl) {
  t.g.localToWorld(_v.copy(t.anchor).add(new THREE.Vector3(0, -3, 0)));
  const p = project(_v);
  if (!p || S.view !== 'city') return;
  const el = document.createElement('div');
  el.className = 'float';
  el.textContent = money(pnl);
  el.style.color = pnl >= 0 ? CSS.green : CSS.red;
  el.style.left = p.x + 'px'; el.style.top = p.y + 'px';
  $('labels').appendChild(el);
  setTimeout(() => el.remove(), 2700);
}

function project(v) {
  const p = v.clone().project(cityCam);
  if (p.z > 1 || p.z < -1) return null;
  return { x: (p.x * 0.5 + 0.5) * innerWidth, y: (-p.y * 0.5 + 0.5) * innerHeight };
}

// ------------------------------------------------------------------------------------------------
// HUD
// ------------------------------------------------------------------------------------------------
function renderDays() {
  const box = $('days'); box.innerHTML = '';
  const days = S.mode === 'live' ? (S.live?.day ? [S.live.day] : []) : S.replay.days;
  days.forEach((d, i) => {
    const el = document.createElement('button');
    el.className = 'day';
    el.innerHTML = `${esc(d.label)}<span class="p">—</span>`;
    if (S.mode === 'replay') el.addEventListener('click', () => { startDay(i); S.playing = true; syncPlay(); });
    box.appendChild(el);
  });
  updateDays();
}
function updateDays() {
  const kids = $('days').children;
  const days = S.mode === 'live' ? (S.live?.day ? [S.live.day] : []) : S.replay.days;
  for (let i = 0; i < kids.length; i++) {
    const el = kids[i], d = days[i], p = el.querySelector('.p');
    const now = S.mode === 'live' || i === S.dayIdx, done = S.mode === 'replay' && (i < S.dayIdx || (i === S.dayIdx && S.ended));
    el.classList.toggle('now', now);
    el.classList.toggle('done', done && !now);
    const v = now ? S.dayReal : d.pnl;
    el.classList.toggle('g', done && v > 0); el.classList.toggle('r', done && v < 0);
    p.className = 'p ' + (v >= 0 ? 'up' : 'dn');
    p.textContent = now || done ? money(v) : '';
  }
  const cur = kids[S.mode === 'live' ? 0 : S.dayIdx];
  if (cur && cur.dataset.scrolled !== '1') {
    cur.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
    for (const k of kids) k.dataset.scrolled = '';
    cur.dataset.scrolled = '1';
  }
}

function headline(day, id, m) {
  const h = day.heads?.[id];
  if (!h || !h.length) return '';
  let lo = 0, hi = h.length - 1, best = h[0][1];
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (h[mid][0] <= m) { best = h[mid][1]; lo = mid + 1; } else hi = mid - 1; }
  return best;
}

function workerState(day, id, m) {
  const tr = day.track?.[id];
  if (!tr || !tr.q.length) return { q: 0, s: 0 };
  const i = Math.min(Math.floor(m), tr.q.length - 1);
  return { q: tr.q[i] || 0, s: +tr.s[i] || 0 };
}

function statusText(id, st) {
  const ch = Math.abs(st.q), side = st.q >= 0 ? 'C' : 'P';
  if (st.s === 3) {
    const why = S.lockWhy[id] || '';
    const label = why.startsWith('stopped') ? 'stopped' : why.startsWith('city') ? 'city lock' : why.includes('loss') ? 'loss limit'
      : why.includes('trades') ? 'trade limit' : 'profit lock';
    return { cls: 'L', text: '🔒 ' + label };
  }
  if (st.s === 2) { const s = S.side[id] || side; return { cls: s, text: `holding ${s === 'C' ? '▲ CALL' : '▼ PUT'}` }; }
  if (st.s === 1) return { cls: side, text: `charging ${side === 'C' ? '▲ CALL' : '▼ PUT'} ${ch}%` };
  return { cls: '', text: 'watching' };
}

function updateHud(day, m) {
  $('clock').textContent = day ? `${day.label} · ${hhmm(m)} ET` : (S.live?.status || '—');
  $('nDays').textContent = S.mode === 'live' ? 'live today' : `${nDays()} trading days`;
  $('bar').firstElementChild.style.width = `${Math.min(100, (m / (MINUTES - 1)) * 100)}%`;
  const total = Object.values(S.earned).reduce((a, b) => a + b, 0);
  vault.head.textContent = S.mode === 'live' ? 'THE VAULT · TODAY' : `THE VAULT · ${nDays()} TRADING DAYS`;
  vault.big.textContent = money(total);
  vault.big.classList.toggle('neg', total < 0);
  vault.small.textContent = `${S.workers.length} workers on shift · tap for payroll`;
  dayGlow.querySelector('.h').textContent = day ? `${day.label} · ${m >= MINUTES - 1 ? 'CLOSED' : 'OPEN'}` : '';
  const v = dayGlow.querySelector('.v');
  v.textContent = money(S.dayReal); v.classList.toggle('neg', S.dayReal < 0);

  // which bot to call out next to SIDE
  let focus = S.sel;
  if (!focus && day) {
    let best = -1;
    for (const w of S.workers) {
      const st = workerState(day, w.id, m);
      const score = st.s === 2 ? 200 : st.s === 1 ? 100 + Math.abs(st.q) : Math.abs(st.q);
      if (score > best) { best = score; focus = w.id; }
    }
  }
  if (focus && day) {
    const st = statusText(focus, workerState(day, focus, m));
    const w = S.workers.find((x) => x.id === focus);
    $('watch').textContent = `${w.name} ${st.text}`;
    $('watch').style.color = st.cls === 'P' ? CSS.red : st.cls === 'L' ? CSS.yellow : CSS.green;
  }
  updateDays();
}

function updateTowers(day, m, t, dt) {
  for (const w of S.workers) {
    const tw = towers[w.id]; if (!tw) continue;
    const st = day ? workerState(day, w.id, m) : { q: 0, s: 0 };
    const ch = Math.abs(st.q) / 100;
    const side = st.s === 2 ? (S.side[w.id] || 'C') : (st.q >= 0 ? 'C' : 'P');
    const target = new THREE.Color(side === 'C' ? COL.green : COL.red);
    tw.color.lerp(target, Math.min(1, dt * 6));
    let op = 0, width = 1;
    if (st.s === 2) { op = 0.5 + 0.15 * Math.sin(t * 6); width = 1.2; }
    else if (st.s === 1) { op = 0.12 + 0.75 * Math.pow(Math.max(0, (ch - 0.5) / 0.5), 1.3); }
    else if (st.s === 0) op = 0.06 * ch;
    tw.boost = Math.max(0, tw.boost - dt * 0.45);
    op = Math.min(1.6, op + tw.boost * 1.4);
    width *= 1 + tw.boost * 2.6;
    tw.beamC.uniforms.color.value.copy(tw.color); tw.coreM.uniforms.color.value.copy(tw.color);
    tw.beamC.uniforms.opacity.value = op * 0.8; tw.coreM.uniforms.opacity.value = Math.min(1.5, op * 1.3);
    tw.beamC.uniforms.time.value = t; tw.coreM.uniforms.time.value = t;
    tw.beam.scale.set(width, 1, width); tw.core.scale.set(width, 1, width);

    // fire flash and ground shockwave
    tw.flashT += dt;
    if (tw.flashT < 1.6) {
      const k = tw.flashT / 1.6;
      tw.flash.visible = true;
      tw.flash.scale.setScalar(1 + k * 9);
      tw.flashM.uniforms.opacity.value = (1 - k) * 1.2;
      tw.shock.scale.setScalar(1 + k * 22);
      tw.shockM.opacity = (1 - k) * 0.8;
    } else { tw.flash.visible = false; tw.shockM.opacity = 0; }
    if (tw.crosshair) { tw.crosshair.rotation.y = t * 0.4; tw.crosshair.rotation.z = Math.sin(t * 0.7) * 0.05; }

    // label
    const stx = statusText(w.id, st);
    const earned = S.earned[w.id] || 0;
    const key = stx.text + '|' + Math.round(earned);
    if (key !== tw.lastTag) {
      tw.st.textContent = stx.text; tw.st.className = 'st ' + stx.cls;
      tw.earn.textContent = `earned ${money(earned)}`; tw.earn.classList.toggle('neg', earned < 0);
      tw.tag.classList.toggle('hold', st.s === 2);
      tw.lastTag = key;
    }
  }
}

function placeLabels() {
  const show = S.view === 'city';
  $('labels').style.display = show ? '' : 'none';
  if (!show) return;
  for (const tw of Object.values(towers)) {
    tw.g.localToWorld(_v.copy(tw.anchor));
    const p = project(_v);
    tw.tag.style.display = p ? '' : 'none';
    if (p) { tw.tag.style.left = p.x + 'px'; tw.tag.style.top = p.y + 'px'; }
  }
  vault.g.localToWorld(_v.copy(vault.anchor));
  let p = project(_v);
  vault.tag.style.display = p ? '' : 'none';
  if (p) { vault.tag.style.left = p.x + 'px'; vault.tag.style.top = p.y + 'px'; }
  const star = towers[S.workers[0]?.id];
  const centerTower = Object.values(towers).find((t) => t.crosshair) || star;
  if (centerTower) {
    centerTower.g.localToWorld(_v.set(0, centerTower.top * 0.62, 3.2));
    p = project(_v);
    dayGlow.style.display = p ? '' : 'none';
    if (p) { dayGlow.style.left = p.x + 'px'; dayGlow.style.top = p.y + 'px'; }
  }
}

// ------------------------------------------------------------------------------------------------
// monitors inside the tower
// ------------------------------------------------------------------------------------------------
const FONT = (w, s) => `${w} ${s}px ui-monospace,"SF Mono",Menlo,Consolas,monospace`;
const SANS = (w, s) => `${w} ${s}px "Segoe UI",system-ui,sans-serif`;

function drawScanner(day, id, m) {
  const { g, c, tex } = desk.scanner, W = c.width, H = c.height;
  g.fillStyle = '#05061a'; g.fillRect(0, 0, W, H);
  g.fillStyle = CSS.green; g.font = SANS(900, 50); g.shadowColor = CSS.green; g.shadowBlur = 14;
  g.fillText('SIGNAL SCANNER', 34, 70); g.shadowBlur = 0;
  const st = workerState(day, id, m);
  g.fillStyle = '#ffffff'; g.font = FONT(700, 27);
  fitText(g, headline(day, id, m) || 'warming up', 34, 112, W - 68);
  const ch = Math.abs(st.q), col = st.q >= 0 ? CSS.green : CSS.red;
  g.fillStyle = 'rgba(80,90,200,.35)'; g.fillRect(34, 138, W - 68, 44);
  g.fillStyle = col; g.fillRect(34, 138, (W - 68) * (st.s === 2 ? 1 : ch / 100), 44);
  g.fillStyle = '#ffffff'; g.font = SANS(900, 26);
  const label = st.s === 2 ? 'HOLDING' : st.s === 3 ? '🔒 DONE FOR THE DAY' : `${ch}% CHARGED`;
  g.fillText(label, 46, 170);
  g.fillStyle = '#ffffff'; g.font = SANS(900, 28); g.fillText('THOUGHTS', 34, 232);
  // trades first; the last few skipped signals only fill in when there's room
  const all = (S.hist[id] || []).filter((e) => e.day === day.label || e.k !== 'skip');
  const trades = all.filter((e) => e.k !== 'skip').slice(-9);
  const skips = all.filter((e) => e.k === 'skip' && e.day === day.label).slice(-Math.max(0, Math.min(3, 9 - trades.length)));
  const lines = [...trades, ...skips].sort((a, b) => (a.day === b.day ? a.m - b.m : 0)).slice(-9);
  let y = 274;
  for (const e of lines) {
    g.font = FONT(700, 24); g.fillStyle = CSS.green; g.fillText(hhmm(e.m), 34, y);
    let txt, color = '#ffffff';
    if (e.k === 'fire') txt = `FIRE ${e.side === 'C' ? '▲ CALL' : '▼ PUT'} ×${e.qty} @ ${e.px.toFixed(2)} (${e.contract.split(' ')[0]} ${e.spot.toFixed(2)})`;
    else if (e.k === 'exit') { txt = `${e.pnl >= 0 ? '🚀' : '✖'} ${e.reason} ${money(e.pnl)}`; color = e.pnl >= 0 ? '#c8ffe6' : '#ffc2d4'; }
    else { txt = `· ${e.why.split('· ').pop()}`; color = '#8a85c8'; }
    g.fillStyle = color; fitText(g, txt, 130, y, W - 164);
    y += 36;
  }
  tex.needsUpdate = true;
}

function drawChart(day, sym, id, m) {
  const { g, c, tex } = desk.chart, W = c.width, H = c.height;
  g.fillStyle = '#05061a'; g.fillRect(0, 0, W, H);
  const n = Math.max(2, Math.floor(m) + 1);
  const series = day.sym[sym];
  g.fillStyle = '#ffffff'; g.font = SANS(900, 34); g.fillText(`${sym} · 1-MIN · ${hhmm(m)}`, 30, 56);
  g.font = SANS(900, 26); g.fillStyle = '#ffb347'; g.fillText('VWAP', W - 230, 54); g.fillStyle = '#ff5ad8'; g.fillText('EMA50', W - 140, 54);
  if (!series) { tex.needsUpdate = true; return; }
  const c_ = series.c.slice(0, n), e_ = series.e.slice(0, n), v_ = series.v.slice(0, n);
  let lo = Math.min(...c_, ...e_, ...v_), hi = Math.max(...c_, ...e_, ...v_);
  const pad = (hi - lo) * 0.1 + 0.05; lo -= pad; hi += pad;
  const L = 30, R = W - 110, T = 80, B = H - 30;
  const X = (i) => L + (i / (MINUTES - 1)) * (R - L), Y = (v) => B - ((v - lo) / (hi - lo)) * (B - T);
  g.strokeStyle = 'rgba(120,120,255,.18)'; g.lineWidth = 1;
  for (let k = 0; k < 6; k++) { const y = T + (k * (B - T)) / 5; g.beginPath(); g.moveTo(L, y); g.lineTo(R, y); g.stroke(); }
  const line = (arr, color, w) => { g.beginPath(); arr.forEach((v, i) => (i ? g.lineTo(X(i), Y(v)) : g.moveTo(X(i), Y(v)))); g.strokeStyle = color; g.lineWidth = w; g.stroke(); };
  line(v_, '#ffb347', 3); line(e_, '#ff5ad8', 3); line(c_, '#ffffff', 2.5);
  for (const e of (S.hist[id] || [])) {
    if (e.day !== day.label || (e.k !== 'fire' && e.k !== 'exit') || e.m > m) continue;
    const x = X(e.m), y = Y(series.c[e.m]);
    g.fillStyle = e.k === 'fire' ? (e.side === 'C' ? CSS.green : CSS.red) : '#ffffff';
    g.beginPath();
    if (e.k === 'fire' && e.side === 'C') { g.moveTo(x, y + 6); g.lineTo(x - 10, y + 24); g.lineTo(x + 10, y + 24); }
    else if (e.k === 'fire') { g.moveTo(x, y - 6); g.lineTo(x - 10, y - 24); g.lineTo(x + 10, y - 24); }
    else g.arc(x, y, 7, 0, Math.PI * 2);
    g.fill();
  }
  const last = c_[c_.length - 1];
  g.fillStyle = '#ffffff'; g.fillRect(R + 8, Y(last) - 18, 96, 36);
  g.fillStyle = '#05061a'; g.font = FONT(800, 22); g.fillText(last.toFixed(2), R + 14, Y(last) + 8);
  g.beginPath(); g.arc(X(n - 1), Y(last), 9, 0, Math.PI * 2); g.fillStyle = '#ffffff'; g.fill();
  tex.needsUpdate = true;
}

function drawEarned(id) {
  const { g, c, tex } = desk.earned, W = c.width, H = c.height;
  g.fillStyle = '#05061a'; g.fillRect(0, 0, W, H);
  const days = S.mode === 'live' ? 1 : S.dayIdx + 1;
  g.fillStyle = CSS.yellow; g.font = SANS(900, 30); g.fillText(`EARNED · ${days} TRADING DAY${days === 1 ? '' : 'S'}`, 34, 58);
  const v = S.earned[id] || 0;
  g.fillStyle = v >= 0 ? CSS.green : CSS.red; g.font = SANS(900, 86); g.shadowColor = g.fillStyle; g.shadowBlur = 18;
  g.fillText(money(v), 34, 150); g.shadowBlur = 0;
  const exits = (S.hist[id] || []).filter((e) => e.k === 'exit');
  const wins = exits.filter((e) => e.pnl > 0).length;
  g.fillStyle = '#d8d4ff'; g.font = SANS(700, 26);
  g.fillText(`${exits.length} trades · ${wins} wins · ${exits.length ? Math.round((wins / exits.length) * 100) : 0}% win rate`, 34, 196);
  g.fillStyle = '#ffffff'; g.font = SANS(900, 24); g.fillText('LAST TRADES', 34, 250);
  let y = 290;
  for (const e of exits.slice(-8).reverse()) {
    g.font = FONT(700, 22); g.fillStyle = '#a9a3e6';
    g.fillText(`${hhmm(e.m)} ${e.side === 'C' ? '▲' : '▼'} ${e.qty} ${e.contract.split(' ')[0]}`, 34, y);
    g.fillStyle = '#ffffff'; g.fillText(e.reason, 330, y);
    g.fillStyle = e.pnl >= 0 ? CSS.green : CSS.red; g.textAlign = 'right'; g.fillText(money(e.pnl), W - 34, y); g.textAlign = 'left';
    y += 34;
  }
  tex.needsUpdate = true;
}

function fitText(g, text, x, y, maxW) {
  let t = text;
  while (g.measureText(t).width > maxW && t.length > 4) t = t.slice(0, -2);
  if (t !== text) t = t.slice(0, -1) + '…';
  g.fillText(t, x, y);
}

let lastPanel = 0;
function updateRoom(day, m, t, dt) {
  if (S.view !== 'room' || !S.sel) return;
  const w = S.workers.find((x) => x.id === S.sel);
  if (day && (t - lastPanel > 0.12)) {
    lastPanel = t;
    drawScanner(day, w.id, m); drawChart(day, w.symbol, w.id, m); drawEarned(w.id);
  }
  desk.cheer = Math.max(0, desk.cheer - dt * 0.6);
  desk.press = Math.max(0, desk.press - dt * 3);
  const st = day ? workerState(day, w.id, m) : { s: 0, q: 0 };
  for (const a of desk.arms) {
    const up = desk.cheer > 0 ? Math.min(1, desk.cheer * 2) : 0;
    const typing = st.s === 1 ? Math.sin(t * 14 + a.s) * 0.12 : 0;
    a.pivot.rotation.x = 1.05 + up * 1.75 + typing;
    a.pivot.rotation.z = a.s * (0.12 + up * 0.55);
  }
  desk.headG.rotation.y = Math.sin(t * 0.8) * 0.25;
  desk.headG.position.y = 3.15 + (st.s === 2 ? Math.abs(Math.sin(t * 5)) * 0.08 : 0);
  desk.antBall.material.color.set(st.s === 2 ? (S.side[w.id] === 'P' ? COL.red : COL.green) : st.s === 1 ? (st.q >= 0 ? COL.green : COL.red) : 0xffffff);
  desk.button.position.y = 1.9 - desk.press * 0.08;
}

// ------------------------------------------------------------------------------------------------
// views
// ------------------------------------------------------------------------------------------------
function enterRoom(id) {
  S.sel = id; S.view = 'room';
  renderPass.scene = room; renderPass.camera = roomCam;
  cityCtl.enabled = false; roomCtl.enabled = true;
  bloom.strength = 0.45;
  $('roomHint').style.display = 'block';
  $('sideBtn').textContent = '◀ CITY';
  lastPanel = 0;
}
function leaveRoom() {
  S.view = 'city'; S.sel = null;
  renderPass.scene = city; renderPass.camera = cityCam;
  cityCtl.enabled = true; roomCtl.enabled = false;
  bloom.strength = 0.62;
  $('roomHint').style.display = 'none';
  $('sideBtn').textContent = 'SIDE';
}
let camTween = null;
$('sideBtn').addEventListener('click', () => {
  if (S.view === 'room') return leaveRoom();
  S.cam = S.cam === 'front' ? 'side' : 'front';
  camTween = { from: cityCam.position.clone(), fromT: cityCtl.target.clone(), to: CAMS[S.cam], k: 0 };
});
addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { if ($('sum').classList.contains('open')) closeSummary(); else if (S.view === 'room') leaveRoom(); }
  if (e.key === ' ' && e.target === document.body) { e.preventDefault(); togglePlay(); }
});

// click a tower to go inside, click the vault for payroll
{
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  let down = null;
  canvas.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
  canvas.addEventListener('pointerup', (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6 || S.view !== 'city') return;
    ndc.set((e.clientX / innerWidth) * 2 - 1, -(e.clientY / innerHeight) * 2 + 1);
    ray.setFromCamera(ndc, cityCam);
    const hit = ray.intersectObjects(pickables, false)[0];
    if (hit?.object.userData.worker) enterRoom(hit.object.userData.worker);
    else if (hit?.object.userData.vault) openSummary();
  });
}

// ------------------------------------------------------------------------------------------------
// payroll / summary
// ------------------------------------------------------------------------------------------------
function summarize(days) {
  const per = {}; let total = 0, trades = 0, wins = 0, run = 0, peak = 0, dd = 0;
  for (const w of S.workers) per[w.id] = 0;
  for (const d of days) {
    total += d.pnl; trades += d.trades; wins += d.wins;
    for (const [k, v] of Object.entries(d.workers)) per[k] = (per[k] || 0) + v;
    run += d.pnl; peak = Math.max(peak, run); dd = Math.min(dd, run - peak);
  }
  const best = days.reduce((a, d) => (!a || d.pnl > a.pnl ? d : a), null);
  const worst = days.reduce((a, d) => (!a || d.pnl < a.pnl ? d : a), null);
  return { days: days.length, total, trades, wins, win_rate: trades ? wins / trades : 0, workers: per, max_drawdown: dd,
    green: days.filter((d) => d.pnl > 0).length, red: days.filter((d) => d.pnl < 0).length, n_workers: S.workers.length,
    best: best && { label: best.label, pnl: best.pnl }, worst: worst && { label: worst.label, pnl: worst.pnl },
    source: S.replay.summary.source, option_prices: S.replay.summary.option_prices };
}

function openSummary() {
  if (S.mode === 'live') return openLivePayroll();
  const played = S.dayIdx + (S.ended ? 1 : 0);
  const days = S.replay.days.slice(0, Math.max(1, played));
  const sm = summarize(days);
  if (!played) { sm.total = 0; }
  $('sumTitle').textContent = played ? `${sm.days} trading day${sm.days === 1 ? '' : 's'}` : 'nothing played yet';
  const tot = $('sumTotal'); tot.textContent = money(sm.total); tot.classList.toggle('neg', sm.total < 0);
  $('sumSub').textContent = `${sm.days} trading days · ${sm.green} green · ${sm.red} red · ${sm.n_workers} workers`;
  const maxP = Math.max(0, ...days.map((d) => d.pnl)), maxN = Math.max(0, ...days.map((d) => -d.pnl));
  const range = maxP + maxN || 1, zero = (maxN / range) * 100;
  const bars = $('sumBars'); bars.innerHTML = `<div class="zero" style="bottom:${zero}%"></div>`;
  days.forEach((d, i) => {
    const b = document.createElement('div');
    b.className = 'b' + (d.pnl < 0 ? ' neg' : '');
    const h = (Math.abs(d.pnl) / range) * 100;
    b.innerHTML = d.pnl >= 0
      ? `<i style="position:absolute;bottom:${zero}%;height:${h}%;animation-delay:${i * 30}ms"></i><em style="position:absolute;bottom:calc(${zero + h}% + 2px)">${shortMoney(d.pnl)}</em>`
      : `<i style="position:absolute;top:${100 - zero}%;height:${h}%;transform-origin:top;animation-delay:${i * 30}ms"></i><em style="position:absolute;top:calc(${100 - zero + h}% + 2px)">${shortMoney(d.pnl)}</em>`;
    bars.appendChild(b);
  });
  $('sumDays').innerHTML = days.map((d) => `<span>${esc(d.label)}</span>`).join('');
  $('sumBest').textContent = sm.best ? `🔥 BEST DAY ${money(sm.best.pnl)} · ${sm.best.label}` : '';
  const medals = ['🥇', '🥈', '🥉', '·', '·'];
  const ranked = S.workers.map((w) => [w, sm.workers[w.id] || 0]).sort((a, b) => b[1] - a[1]);
  $('sumLeaders').innerHTML = ranked.map(([w, v], i) =>
    `<span>${medals[i] || '·'} ${esc(w.name)} <span class="${v >= 0 ? 'up' : 'dn'}">${money(v)}</span></span>`).join('');
  $('sumStats').innerHTML = [
    ['WIN RATE', `${Math.round(sm.win_rate * 100)}%`], ['TRADES', sm.trades],
    ['MAX DRAWDOWN', money(sm.max_drawdown)], ['WORST DAY', sm.worst ? `${money(sm.worst.pnl)}` : '—'],
  ].map(([k, v]) => `<div>${k}<b>${esc(v)}</b></div>`).join('');
  $('sumNote').textContent = `Data: ${sm.source}. Option prices: ${sm.option_prices}. Replay fills are modeled ` +
    `(buys pay the ask, sells hit the bid, plus fees), so real fills can be worse. Past results don't predict future ones.`;
  $('sum').classList.add('open');
}
function openLivePayroll() {
  const ws = S.live?.workers || [];
  const total = ws.reduce((a, w) => a + w.day_pnl, 0);
  $('sumTitle').textContent = 'today · ' + (S.live?.mode || '').toUpperCase();
  const tot = $('sumTotal'); tot.textContent = money(total); tot.classList.toggle('neg', total < 0);
  $('sumSub').textContent = S.live?.status || '';
  $('sumBars').innerHTML = ''; $('sumDays').innerHTML = ''; $('sumBest').textContent = '';
  $('sumLeaders').innerHTML = ws.map((w) => `<span>${esc(w.name)} <span class="${w.day_pnl >= 0 ? 'up' : 'dn'}">${money(w.day_pnl)}</span> · ${esc(w.status)}</span>`).join('');
  $('sumStats').innerHTML = '';
  $('sumNote').textContent = S.live?.error ? `Last Schwab message: ${S.live.error}` :
    (S.live?.mode === 'live' ? 'Real orders on Schwab. Check fills in your Schwab account too.' : 'Paper: real Schwab quotes, simulated fills, no orders sent.');
  $('sum').classList.add('open');
}
function closeSummary() { $('sum').classList.remove('open'); }
$('sumClose').addEventListener('click', closeSummary);
$('sumReplay').addEventListener('click', () => { closeSummary(); if (S.mode !== 'replay') setMode('replay'); startDay(0); S.playing = true; syncPlay(); });
$('sum').addEventListener('click', (e) => { if (e.target.id === 'sum') closeSummary(); });
$('payBtn').addEventListener('click', openSummary);
$('stopBtn').addEventListener('click', async () => {
  const real = S.status?.mode === 'live';
  if (!confirm(`STOP ALL: sell every position the bots hold${real ? ' (real orders on Schwab)' : ''} and stop trading until tomorrow?`)) return;
  $('stopBtn').disabled = true;
  try {
    const r = await fetch('/api/stop-all', { method: 'POST', headers: { 'X-Options-City': '1' } });
    const out = await r.json();
    alert(out.message);
    pollLive();
  } catch (e) { alert('STOP ALL failed: ' + e.message + '. Sell in the Schwab app.'); }
  $('stopBtn').disabled = false;
});

// ------------------------------------------------------------------------------------------------
// playback controls and modes
// ------------------------------------------------------------------------------------------------
function syncPlay() { $('playBtn').textContent = S.playing ? '❚❚' : '▶'; $('playBtn').setAttribute('aria-label', S.playing ? 'Pause' : 'Play'); }
function togglePlay() {
  if (S.mode !== 'replay') return;
  if (S.ended && S.dayIdx === S.replay.days.length - 1) { startDay(0); }
  S.playing = !S.playing; syncPlay();
}
$('playBtn').addEventListener('click', togglePlay);
$('speed').addEventListener('change', (e) => { S.speed = +e.target.value; });
$('replayBtn').addEventListener('click', () => setMode('replay'));
$('liveBtn').addEventListener('click', () => setMode('live'));

function setMode(mode) {
  S.mode = mode;
  $('replayBtn').setAttribute('aria-pressed', mode === 'replay');
  $('liveBtn').setAttribute('aria-pressed', mode === 'live');
  $('playBtn').disabled = $('speed').disabled = mode === 'live';
  clearInterval(S.liveTimer);
  if (mode === 'live') {
    S.earned = {}; S.dayReal = 0; S.evIdx = 0; resetHistory(0); $('tape').innerHTML = '';
    pollLive(); S.liveTimer = setInterval(pollLive, 5000);
  } else {
    startDay(0); S.playing = true; syncPlay();
  }
  updateDisclaimer();
}

async function pollLive() {
  try {
    const r = await fetch('/api/live', { cache: 'no-store' });
    const data = await r.json();
    const newDay = data.day && (!S.live?.day || S.live.day.date !== data.day.date);
    S.live = data;
    if (newDay) { S.evIdx = 0; resetHistory(0); S.earned = {}; S.dayReal = 0; renderDays(); }
    if (data.day) {
      processEvents(data.day, data.minute, false);
      for (const w of data.workers) S.earned[w.id] = w.day_pnl;
      S.minute = Math.max(0, data.minute);
    }
  } catch (e) { console.warn('live poll failed', e); }
}

function updateDisclaimer() {
  const mode = S.status?.mode;
  let text;
  if (S.mode === 'live') text = mode === 'live' ? '● LIVE · REAL MONEY ON SCHWAB' : '● PAPER · real Schwab quotes, simulated fills, no orders sent';
  else text = (S.replay?.summary.source || '').startsWith('SIMULATED')
    ? 'REPLAY · SIMULATED MARKET · made-up prices, modeled fills'
    : 'REPLAY · real past prices, modeled fills · not real money';
  $('disclaimer').textContent = text;
  $('disclaimer').style.color = S.mode === 'live' && mode === 'live' ? CSS.red : '';
}

// ------------------------------------------------------------------------------------------------
// main loop
// ------------------------------------------------------------------------------------------------
const clock = new THREE.Clock();
let chartMin = -10;
function frame() {
  const dt = Math.min(clock.getDelta(), 0.1);
  const t = clock.elapsedTime;
  let day = curDay();

  if (S.mode === 'replay' && S.replay) {
    if (S.playing && performance.now() > S.pauseUntil) {
      S.minute += dt * S.speed;
      if (S.minute >= MINUTES - 1) {
        S.minute = MINUTES - 1;
        processEvents(day, MINUTES);
        if (!S.ended) { S.ended = true; S.pauseUntil = performance.now() + 1400; }
        else if (S.dayIdx < S.replay.days.length - 1) { startDay(S.dayIdx + 1); day = curDay(); }
        else { S.playing = false; syncPlay(); openSummary(); }
      }
    }
    if (day) processEvents(day, Math.floor(S.minute));
  }
  const m = S.minute;
  if (day && Math.abs(Math.floor(m) - chartMin) >= 2 || (day && Math.floor(m) < chartMin)) {
    const sym = day.sym.QQQ ? 'QQQ' : Object.keys(day.sym)[0];
    chartWall.draw(day.sym[sym]?.c, Math.floor(m) + 1);
    chartMin = Math.floor(m);
  }

  if (!reduceMotion) root.rotation.y = Math.sin(t * 0.05) * 0.06;
  traffic(t);
  for (const s of signs) s.material.opacity = 0.88 + 0.12 * Math.sin(t * 9 + s.position.x);
  vault.pulse = Math.max(0, vault.pulse - dt);
  vault.glow.material.uniforms.opacity.value = 0.12 + vault.pulse * 0.35;
  updateTowers(day, m, t, dt);
  updateHud(day, m);
  updateRoom(day, m, t, dt);

  if (camTween) {
    camTween.k = Math.min(1, camTween.k + dt * 0.8);
    const e = 1 - Math.pow(1 - camTween.k, 3);
    cityCam.position.lerpVectors(camTween.from, camTween.to.pos, e);
    cityCtl.target.lerpVectors(camTween.fromT, camTween.to.target, e);
    if (camTween.k >= 1) camTween = null;
  }
  (S.view === 'city' ? cityCtl : roomCtl).update();
  composer.render();
  placeLabels();
  requestAnimationFrame(frame);
}

function fitCameras() {
  const aspect = innerWidth / innerHeight;
  for (const cam of [cityCam, roomCam]) {
    cam.aspect = aspect;
    cam.fov = aspect < 1 ? Math.min(cam === cityCam ? 82 : 75, 46 / Math.sqrt(aspect)) : (cam === cityCam ? 46 : 42);   // portrait phones see the whole city
    cam.updateProjectionMatrix();
  }
}
fitCameras();
addEventListener('resize', () => {
  fitCameras();
  renderer.setSize(innerWidth, innerHeight);
  composer.setSize(innerWidth, innerHeight);
  bloom.resolution.set(innerWidth / 2, innerHeight / 2);
});

// ------------------------------------------------------------------------------------------------
// boot
// ------------------------------------------------------------------------------------------------
async function boot() {
  try {
    S.status = await (await fetch('/api/status')).json();
    const md = $('mode'); md.textContent = S.status.mode.toUpperCase(); md.className = S.status.mode;
    md.title = S.status.note;
    if (S.status.live) { $('liveBtn').disabled = false; $('liveBtn').title = 'Today, trading on Schwab'; $('stopBtn').hidden = false; }
    const sw = S.status.schwab || {};
    if (sw.configured && (!sw.connected || sw.days_left < 1.5)) {
      const b = $('schwabBtn'); b.hidden = false;
      if (sw.connected) { b.textContent = `RECONNECT SCHWAB · ${sw.days_left}d left`; b.classList.add('warn'); }
    }
    $('loadMsg').textContent = S.status.mode === 'sim' ? 'simulating the market…' : 'downloading real 1-minute bars from Schwab…';
    const r = await fetch(`/api/replay?days=${S.status.replay_days}`);
    S.replay = await r.json();
    if (!S.replay.days?.length) throw new Error('the replay came back empty');
    S.workers = S.replay.workers;
    buildTowers(S.workers);
    $('source').textContent = S.replay.summary.source;
    startDay(0); syncPlay(); updateDisclaimer();
    if (S.status.mode === 'live') setMode('live');      // trading real money: open on today
    $('loading').classList.add('gone');
    requestAnimationFrame(frame);
  } catch (e) {
    console.error(e);
    $('err').style.display = 'block';
    $('err').textContent = `Couldn't build the city: ${e.message}. Reload to try again.`;
  }
}
boot();
