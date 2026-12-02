// One WebGL stage shared by the Map and Activity views (one context, reused).
import * as THREE from "three";
import { MapControls } from "../vendor/three/MapControls.js";

const BG = 0x0b1112;

class Stage {
  constructor() {
    this.el = document.getElementById("stage");
    this.canvas = document.getElementById("gl");
    this.labelsEl = document.getElementById("labels");
    this.renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: true });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(BG);
    this.camera = new THREE.PerspectiveCamera(40, 1, 1, 100000);
    this.controls = new MapControls(this.camera, this.canvas);
    Object.assign(this.controls, { enableDamping: true, dampingFactor: 0.09, maxPolarAngle: Math.PI * 0.47,
      screenSpacePanning: false, zoomToCursor: true });
    this.scene.add(new THREE.HemisphereLight(0xcfe3dc, 0x0b1112, 1.1));
    this.sun = new THREE.DirectionalLight(0xfff1dd, 2.0);
    this.scene.add(this.sun);
    this.frameFns = new Set();
    this.tween = null;
    this.content = null;
    this.maxAniso = this.renderer.capabilities.getMaxAnisotropy();
    this.maxTex = this.renderer.capabilities.maxTextureSize;
    this.ray = new THREE.Raycaster();
    addEventListener("resize", () => this.resize());
    this.resize();
    const loop = (now) => {
      requestAnimationFrame(loop);
      if (this.el.hidden) return;
      if (this.tween) this.stepTween(now);
      this.controls.update();
      this.fitNear();
      for (const fn of this.frameFns) fn(now);
      this.renderer.render(this.scene, this.camera);
    };
    requestAnimationFrame(loop);
  }

  /** Keep depth precision where the camera is looking: near plane tracks the zoom level. */
  fitNear() {
    const d = this.camera.position.distanceTo(this.controls.target);
    const near = Math.min(40, Math.max(0.5, d * 0.01));
    if (Math.abs(near - this.camera.near) / this.camera.near > 0.05) { this.camera.near = near; this.camera.updateProjectionMatrix(); }
  }

  show(on) { this.el.hidden = !on; if (on) this.resize(); }

  resize() {
    const w = this.canvas.clientWidth || innerWidth, h = this.canvas.clientHeight || innerHeight;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.size = { w, h, pr: this.renderer.getPixelRatio() };
    for (const fn of this.frameFns) fn.resize?.();
  }

  /** Replace everything the current view put in the scene. */
  setContent(group) {
    if (this.content) {
      this.scene.remove(this.content);
      this.content.traverse((o) => {
        o.geometry?.dispose();
        const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
        mats.forEach((m) => { m.map?.dispose(); m.uniforms?.uHeat?.value?.dispose?.(); m.dispose(); });
      });
    }
    this.frameFns.clear();
    if (!group) this.labelsEl.replaceChildren();
    this.content = group;
    if (group) this.scene.add(group);
  }

  onFrame(fn) { this.frameFns.add(fn); return () => this.frameFns.delete(fn); }

  frameWorld(size, { instant = false } = {}) {
    this.camera.far = size * 12;
    this.camera.updateProjectionMatrix();
    this.controls.maxDistance = size * 3;
    this.controls.minDistance = 25;
    this.scene.fog = new THREE.Fog(BG, size * 1.6, size * 5);
    this.sun.position.set(-size * 0.8, size * 0.9, size * 0.5);
    this.home = { target: new THREE.Vector3(0, 0, size * 0.04), pos: new THREE.Vector3(size * 0.1, size * 0.62, size * 0.78) };
    this.flyTo(this.home.target, this.home.pos, instant ? 0 : 900);
  }

  flyTo(target, pos, ms = 900) {
    if (!ms || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      this.controls.target.copy(target); this.camera.position.copy(pos); this.tween = null; return;
    }
    this.tween = { t0: performance.now(), ms, fromT: this.controls.target.clone(), fromP: this.camera.position.clone(), toT: target.clone(), toP: pos.clone() };
  }

  stepTween(now) {
    const t = this.tween, f = Math.min(1, (now - t.t0) / t.ms);
    const e = f < 0.5 ? 4 * f * f * f : 1 - Math.pow(-2 * f + 2, 3) / 2;
    this.controls.target.lerpVectors(t.fromT, t.toT, e);
    this.camera.position.lerpVectors(t.fromP, t.toP, e);
    if (f >= 1) this.tween = null;
  }

  /** Fly so a box of world-space points fills the view, keeping the current viewing direction. */
  frameBox(box3, pad = 1.5) {
    const c = box3.getCenter(new THREE.Vector3());
    const s = box3.getSize(new THREE.Vector3());
    const dist = Math.max(s.x, s.z, 150) * pad;
    const dir = this.camera.position.clone().sub(this.controls.target).normalize();
    if (dir.y < 0.35) dir.set(dir.x, 0.65, dir.z).normalize();
    this.flyTo(c, c.clone().add(dir.multiplyScalar(dist)));
  }

  topDown() {
    const t = this.controls.target.clone(), d = this.camera.position.distanceTo(t);
    this.flyTo(t, t.clone().add(new THREE.Vector3(0, d, 0.001)));
  }

  faceNorth() {
    const t = this.controls.target.clone(), off = this.camera.position.clone().sub(t);
    this.flyTo(t, t.clone().add(new THREE.Vector3(0, off.y, Math.hypot(off.x, off.z))));
  }

  /** Ground point under a pointer event, or null. */
  pick(ev, mesh) {
    const r = this.canvas.getBoundingClientRect();
    this.ray.setFromCamera({ x: ((ev.clientX - r.left) / r.width) * 2 - 1, y: -((ev.clientY - r.top) / r.height) * 2 + 1 }, this.camera);
    const hit = this.ray.intersectObject(mesh, false)[0];
    if (!hit) return null;
    const mPerPx = (hit.distance * 2 * Math.tan((this.camera.fov * Math.PI) / 360)) / r.height;
    return { point: hit.point, mPerPx };
  }

  /** Project a world point to CSS pixels; null when behind the camera. */
  project(v) {
    const p = v.clone().project(this.camera);
    if (p.z > 1 || p.z < -1) return null;
    return { x: (p.x * 0.5 + 0.5) * this.size.w, y: (-p.y * 0.5 + 0.5) * this.size.h };
  }
}

let stage = null;
export const getStage = () => (stage ??= new Stage());
export { THREE };
