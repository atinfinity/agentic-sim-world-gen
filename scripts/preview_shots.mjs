#!/usr/bin/env node
// Screenshots and layout measurements of an agentic-sim-world-gen preview page (headless Chrome over CDP).
// Node standard library only (Node 22+: global fetch and WebSocket). No npm packages.
//
// Usage:
//   node scripts/preview_shots.mjs <url> --shot out.png [--width 1280] [--scale 2] [--theme light|dark]
//   node scripts/preview_shots.mjs <url> --measure [--out measure.json]
//
//   <url>      the preview page, e.g. http://127.0.0.1:8765/<scene>/preview.html
//              (start it with `agentic-sim-world-gen preview --serve <scene>/scene.resolved.json`)
//   --shot F   full-page screenshot to F (.png, or .jpg/.jpeg for JPEG)
//   --width N  viewport width in CSS px (default 1280; a width <= 600 emulates a phone)
//   --scale N  deviceScaleFactor (default 2)
//   --theme T  prefers-color-scheme: light (default) or dark
//   --measure  print JSON for 390px and 1280px: header height/position, "undo" button height,
//              document scrollWidth, right edges of table.assume and .opt-card (also with the
//              <details> opened), and the elements wider than the viewport
//   --a11y     print JSON for both themes (light and dark): text/background contrast of the first .step in each state
//              (now/done/warn/plain) and of .badge.ok, buttons sharing one accessible name, select/input without a
//              label, number of tabindex attributes
//   --keys     drive the editing page with real key and mouse events (Input.dispatchKeyEvent / dispatchMouseEvent) and
//              print JSON: arrows x5 save +0.25 m as one history entry, a burst of keys across a save does not jump,
//              ] x2 then Esc saves nothing, Enter on a card keeps the focus, mouse drag / turn / deselect / Esc.
//              It MOVES an object and puts it back (op move to the first position it saw): use a scratch scene,
//              served by `agentic-sim-world-gen preview --serve` on 127.0.0.1. --object ID picks the object (default: first free one)
//   --wording  print JSON for the words of a page by how its server was started: the page's data-launcher, how many
//              .l-mcp / .l-other are visible (one side must be 0), the visible lines that are only English (lang="en", svg and
//              the candidates' own captions left out), then REAL double clicks on the top view: outside the room (no note form, a toast) and inside it
//              (the note form opens; Esc closes it, nothing is saved). --launcher cli|mcp says what to expect. Serve a scratch scene.
//   --poll     keep the page open for --seconds N (default 30) while it is shown, then N more while it is hidden (a second
//              tab is brought to the front), and print JSON: per phase and per URL (query left out) the number of requests and
//              the bytes (encodedDataLength) the page fetched, with a per-minute figure. Serve a scratch scene
//   --seconds N  seconds per phase for --poll (default 30)
//   --first-screen  with --shot: only the first screen (--width x --height, default 800), not the whole page
//   --no-mobile  do not emulate a phone for widths <= 600 (a page wider than the screen is then not zoomed out)
//   --quality N  JPEG quality for a .jpg shot (default 90)
//   --wait MS  wait after load (default 2500)
//   --port P   remote debugging port (default 9333; it must be free, else the script stops)
//   --chrome F Chrome binary (default: CHROME env, else a known location)
//
// It starts its own headless Chrome (temporary profile) and always stops it on exit.
import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";

const argv = process.argv.slice(2);
const flag = (n) => argv.includes(n);
const opt = (n, d) => { const i = argv.indexOf(n); return i >= 0 && i + 1 < argv.length ? argv[i + 1] : d; };
const valueFlags = new Set(["--shot", "--width", "--scale", "--theme", "--wait", "--port", "--chrome", "--out", "--height", "--quality", "--object", "--launcher", "--seconds"]);
const positional = argv.filter((a, i) => !a.startsWith("--") && !valueFlags.has(argv[i - 1]));
const url = positional[0];
const shotOut = opt("--shot");
const measure = flag("--measure");
const a11y = flag("--a11y");
const keys = flag("--keys");
const wording = flag("--wording");
const poll = flag("--poll");
if (!url || (!shotOut && !measure && !a11y && !keys && !wording && !poll)) {
  console.error("usage: preview_shots.mjs <url> (--shot <out> [--width N] | --measure | --a11y | --keys | --wording [--launcher cli|mcp] | --poll [--seconds N]) [--scale N] [--theme light|dark] [--out F]");
  process.exit(2);
}
const width = Number(opt("--width", "1280"));
const height = Number(opt("--height", "800"));
const scale = Number(opt("--scale", "2"));
const theme = opt("--theme", "light");
const waitMs = Number(opt("--wait", "2500"));
const port = Number(opt("--port", "9333"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const CHROME_CANDIDATES = [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser",
];
const chromePath = opt("--chrome", process.env.CHROME || CHROME_CANDIDATES.find((p) => fs.existsSync(p)));
if (!chromePath) { console.error("Chrome not found; pass --chrome or set CHROME"); process.exit(2); }

const portFree = (p) => new Promise((res) => {
  const s = net.createServer();
  s.once("error", () => res(false));
  s.listen(p, "127.0.0.1", () => s.close(() => res(true)));
});
if (!(await portFree(port))) { console.error(`port ${port} is in use; pass another --port`); process.exit(2); }

const profile = fs.mkdtempSync(path.join(os.tmpdir(), "preview-shots-"));
const chrome = spawn(chromePath, [
  "--headless=new", `--remote-debugging-port=${port}`, "--remote-debugging-address=127.0.0.1",
  `--user-data-dir=${profile}`, "--no-first-run", "--no-default-browser-check", "--disable-gpu",
  "--hide-scrollbars", "about:blank",
], { stdio: "ignore" });
let cleaned = false;
const cleanup = () => {
  if (cleaned) return; cleaned = true;
  try { chrome.kill("SIGKILL"); } catch {}
  try { fs.rmSync(profile, { recursive: true, force: true }); } catch {}
};
process.on("exit", cleanup);
for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, () => { cleanup(); process.exit(130); });

async function connect() {
  for (let i = 0; i < 100; i++) {
    try {
      const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
      const page = targets.find((t) => t.type === "page");
      if (page) return page.webSocketDebuggerUrl;
    } catch {}
    await sleep(100);
  }
  throw new Error("Chrome did not start");
}

async function main() {
  const ws = new WebSocket(await connect());
  await new Promise((r, j) => { ws.addEventListener("open", r); ws.addEventListener("error", j); });
  let id = 0; const pend = new Map();
  ws.addEventListener("message", (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pend.has(m.id)) { const { res, rej } = pend.get(m.id); pend.delete(m.id); m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result); }
  });
  const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pend.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params })); });
  const evaluate = async (expr) => {
    const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 500));
    return r.result.value;
  };
  await send("Page.enable"); await send("Runtime.enable");

  const KEYDEF = {
    ArrowRight: { key: "ArrowRight", code: "ArrowRight", vk: 39 }, ArrowLeft: { key: "ArrowLeft", code: "ArrowLeft", vk: 37 },
    "]": { key: "]", code: "BracketRight", vk: 221, text: "]" }, "[": { key: "[", code: "BracketLeft", vk: 219, text: "[" },
    Escape: { key: "Escape", code: "Escape", vk: 27 }, Enter: { key: "Enter", code: "Enter", vk: 13, text: "\r" },
  };
  const press = async (name) => {
    const k = KEYDEF[name];
    const base = { key: k.key, code: k.code, windowsVirtualKeyCode: k.vk, nativeVirtualKeyCode: k.vk };
    await send("Input.dispatchKeyEvent", { type: k.text ? "keyDown" : "rawKeyDown", ...base, ...(k.text ? { text: k.text } : {}) });
    await send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
  };
  const mouse = (type, x, y, extra = {}) => send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, ...extra });
  // Settled = no edit in flight AND the page shows what the server has: a save is followed by a regeneration, and the page
  // only catches up with it on its next 1 s poll (a slow machine: several seconds). Waiting a fixed time was the flake.
  const synced = () => evaluate(`(async () => { const j = await (await fetch("preview.json?t=" + Date.now(), { cache: "no-store" })).json();
    return !(ed.pending || ed.keyWait || ed.drag) && j.v === document.body.dataset.v; })()`);
  const idle = async () => { await sleep(300); for (let ok = 0, i = 0; ok < 3 && i < 600; i++) { ok = (await synced()) ? ok + 1 : 0; await sleep(300); } await sleep(300); };
  const near = (a, b, tol = 0.006) => Math.abs(a - b) <= tol;

  async function runKeys() {
    const checks = {};
    const ST = (id) => `(async () => {
      const g = [...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(id)});
      const j = await (await fetch("preview.json?t=" + Date.now(), { cache: "no-store" })).json();
      const a = document.activeElement;
      return g ? { x: +g.dataset.x, y: +g.dataset.y, yaw: +g.dataset.yaw, front: +g.dataset.front, transform: g.getAttribute("transform"),
        history: ((j.history || []).at(-1) || {}).version || 0,  // the last version, not the length: preview.json keeps only 200 events
         activeId: a && a.closest && a.closest("g.wg-obj") ? a.closest("g.wg-obj").dataset.id : null,
        focused: a === g, sel: g.classList.contains("sel"), handle: !!document.querySelector(".wg-handle"),
        toastRole: (document.getElementById("wg-toast") || {}).getAttribute ? document.getElementById("wg-toast").getAttribute("role") : null,
        tabindex: g.getAttribute("tabindex") } : null;
    })()`;
    const pick = opt("--object") || await evaluate(`(() => { const g = document.querySelector("g.wg-obj.edit:not([data-layout])"); return g && g.dataset.id; })()`);
    if (!pick) return { ok: false, error: "no editable object (is this the served page?)" };
    const s0 = await evaluate(ST(pick));
    const orig = { x: s0.x, y: s0.y, facing: s0.yaw + s0.front };
    const result = { object: pick, start: s0, checks };
    const fin = [];
    const putBack = () => evaluate(`(async () => { const t = document.querySelector("meta[name=wg-token]").content;
      const r = await fetch("api/edit", { method: "POST", headers: { "Content-Type": "application/json", "X-Agentic-Sim-World-Gen-Token": t },
        body: JSON.stringify({ op: "move", id: ${JSON.stringify(pick)}, position: [${orig.x}, ${orig.y}], facing_deg: ${orig.facing} }) });
      return r.status; })()`);
    try {
      await evaluate(`(() => { const g = [...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(pick)}); g.scrollIntoView({block: "center"}); g.focus(); })()`);
      await sleep(300);
      const f = await evaluate(ST(pick));
      checks.focusShowsHandle = { focused: f.focused, sel: f.sel, handle: f.handle, toastRole: f.toastRole, tabindex: f.tabindex, pass: f.focused && f.sel && f.handle && f.toastRole === "status" };

      // 1. arrows x5, wait 1.5 s: +0.25 m, one history entry, focus stays
      for (let i = 0; i < 5; i++) { await press("ArrowRight"); await sleep(40); }
      await idle();  // the save (600 ms after the last key, then the server) takes as long as the machine needs: wait for it, do not guess
      const a = await evaluate(ST(pick));
      checks.arrowsX5 = { dx: +(a.x - s0.x).toFixed(4), historyAdded: a.history - s0.history, activeId: a.activeId, transform: a.transform,
        pass: near(a.x - s0.x, 0.25) && a.history - s0.history === 1 && a.activeId === pick && !a.transform };

      // 2. a burst of keys across a save: x only moves by multiples of 0.05, never back, never beyond the presses
      checks.stateBeforeBurst = { pass: true, ...JSON.parse(await evaluate("JSON.stringify({keyWait: ed.keyWait, pending: ed.pending, drag: !!ed.drag, keyTimer: !!ed.keyTimer})")) };
      const samples = []; let sampling = true;
      const sampler = (async () => { while (sampling) { try { samples.push((await evaluate(ST(pick))).x); } catch (e) { /* a fetch of the sampler itself failed: skip */ } await sleep(60); } })();
      // 3 keys, a pause so the save fires, then keys every 30 ms across the save and the page update; twice. Left, away from the wall.
      let presses = 0;
      for (let round = 0; round < 2; round++) {
        for (let i = 0; i < 3; i++) { await press("ArrowLeft"); presses++; await sleep(30); }
        await sleep(700);
        for (let i = 0; i < 40; i++) { await press("ArrowLeft"); presses++; await sleep(30); }
      }
      await sleep(2500); sampling = false; await sampler;
      const b = await evaluate(ST(pick));
      const dist = [...new Set(samples)]; let jumps = [];
      for (let i = 1; i < dist.length; i++) { const d = dist[i - 1] - dist[i]; const n = Math.round(d / 0.05); if (d < -0.002 || n < 1 || Math.abs(d - n * 0.05) > 0.006 || n > presses) jumps.push(+d.toFixed(4)); }
      const total = a.x - b.x;
      checks.burstAcrossSave = { presses, finalDx: +total.toFixed(4), steps: dist.map((x) => +(a.x - x).toFixed(3)), badSteps: jumps,
        historyAdded: b.history - a.history, transform: b.transform, activeId: b.activeId,
        pass: jumps.length === 0 && total > 0.04 && total <= presses * 0.05 + 0.006 && Math.abs(total / 0.05 - Math.round(total / 0.05)) < 0.1 && !b.transform && b.activeId === pick };

      // 3. ] x2 then Esc: nothing saved, position and history unchanged
      await sleep(500);
      await press("]"); await press("]"); await sleep(250);
      const mid = await evaluate(`(() => { const g = [...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(pick)}); return g.getAttribute("transform"); })()`);
      await press("Escape"); await idle();
      const c = await evaluate(ST(pick));
      checks.turnThenEsc = { transformWhileTurning: mid, historyAdded: c.history - b.history, dyaw: c.yaw - b.yaw, x: c.x - b.x, transform: c.transform, activeId: c.activeId,
        pass: !!mid && c.history === b.history && near(c.yaw, b.yaw, 0.01) && near(c.x, b.x, 0.001) && !c.transform && c.activeId === pick };

      // 3b. ] x2 and Enter: -30 deg, one entry
      await press("]"); await press("]"); await press("Enter"); await idle();
      const e2 = await evaluate(ST(pick));
      let dy = ((e2.yaw - c.yaw + 540) % 360) - 180;
      checks.turnEnter = { dyaw: +dy.toFixed(2), historyAdded: e2.history - c.history, pass: near(dy, -30, 0.2) && e2.history - c.history === 1 && e2.activeId === pick };

      await idle();
      // 4. a card: Enter keeps the focus on the card, and the pressed card moves
      const card = await evaluate(`(() => { const c = [...document.querySelectorAll("button.card[data-obj][data-i]")].find((c) => c.getAttribute("aria-pressed") === "false");
        if (!c) return null; const sel = [...document.querySelectorAll('button.card[data-obj="' + c.dataset.obj + '"]')].find((x) => x.getAttribute("aria-pressed") === "true");
        for (let d = c.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true; c.scrollIntoView({block: "center"}); c.focus(); return { obj: c.dataset.obj, i: c.dataset.i, was: sel ? sel.dataset.i : null }; })()`);
      if (card) {
        await sleep(300);
        checks.cardFocusDebug = { pass: true, active: await evaluate('(() => { const a = document.activeElement; return a.tagName + ":" + (a.className.baseVal ?? a.className) + ":" + (a.dataset.obj || a.dataset.id); })()') };
        const CARD = (i) => `(() => { const c = [...document.querySelectorAll('button.card[data-obj="${card.obj}"]')].find((c) => c.dataset.i === "${i}"); const a = document.activeElement;
          return c ? { pressed: c.getAttribute("aria-pressed"), focused: a === c, active: a && (a.className + ":" + (a.dataset.obj || a.tagName)) } : null; })()`;
        await press("Enter"); await sleep(500); await idle();
        const k1 = await evaluate(CARD(card.i));
        const k0 = await evaluate(CARD(card.was));
        checks.cardEnter = { card, toast: await evaluate('document.getElementById("wg-toast").textContent'), pendingNow: await evaluate("ed.pending"), after: k1, previous: k0, pass: !!k1 && k1.pressed === "true" && k1.focused && (!k0 || k0.pressed === "false") };
        // put it back: focus the previous card, Enter
        if (card.was !== null) {
          await evaluate(`[...document.querySelectorAll('button.card[data-obj="${card.obj}"]')].find((c) => c.dataset.i === "${card.was}").focus()`);
          await press("Enter"); await sleep(500); await idle();
          checks.cardRestored = await evaluate(CARD(card.was));
        }
      } else checks.cardEnter = { pass: false, error: "no unselected candidate card" };

      // 4b. arrows x3, then 0.3 s later (inside the 600 ms window) a click on another object: the keys are saved, nothing is left on the first one
      const other = await evaluate(`(() => { const g = [...document.querySelectorAll("g.wg-obj.edit")].find((g) => g.dataset.id !== ${JSON.stringify(pick)}); return g && g.dataset.id; })()`);
      if (other) {
        await putBack(); await idle();
        const k0 = await evaluate(ST(pick));
        await evaluate(`(() => { const g = [...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(pick)}); g.scrollIntoView({block: "center"}); g.focus(); })()`);
        await sleep(200);
        for (let i = 0; i < 3; i++) { await press("ArrowLeft"); await sleep(40); }
        await sleep(300);
        const og = await evaluate(`(() => { const g = [...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(other)}); g.scrollIntoView({block: "center"});
          const r = g.querySelector("polygon").getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, hit: !!document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2).closest("g.wg-obj") }; })()`);
        await mouse("mouseMoved", og.x, og.y, { buttons: 0 }); await mouse("mousePressed", og.x, og.y); await mouse("mouseReleased", og.x, og.y);
        await idle();
        const k1 = await evaluate(ST(pick));
        const left = await evaluate(`[...document.querySelectorAll("g.wg-obj")].filter((g) => g.getAttribute("transform") || g.classList.contains("drag")).length`);
        checks.keysThenClickElsewhere = { other, dx: +(k0.x - k1.x).toFixed(4), historyAdded: k1.history - k0.history, leftOver: left,
          pass: near(k0.x - k1.x, 0.15) && k1.history - k0.history === 1 && left === 0 };
      }

      // 5. the mouse: drag, turn with the handle, Esc during a drag, click on empty space
      const geo = (id) => `(() => { const g = [...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(id)}); g.scrollIntoView({block: "center"});
        const svg = g.ownerSVGElement, m = svg.getScreenCTM(); const p = g.querySelector("polygon").getBoundingClientRect();
        const h = g.querySelector(".wg-handle"); const hr = h && h.getBoundingClientRect();
        const lr = g.querySelector(".wg-handle-line"); let ox = p.left + p.width / 2, oy = p.top + p.height / 2;
        if (lr) { const q = svg.createSVGPoint(); q.x = +lr.getAttribute("x1"); q.y = +lr.getAttribute("y1"); const w = q.matrixTransform(m); ox = w.x; oy = w.y; }
        let cx = p.left + p.width / 2, cy = p.top + p.height / 2, hit = document.elementFromPoint(cx, cy);
        for (let fy = 0.2; fy < 0.9 && !(hit && hit.closest("g.wg-obj") === g && !hit.closest(".wg-handle")); fy += 0.1) for (let fx = 0.2; fx < 0.9; fx += 0.1) {
          const x = p.left + p.width * fx, y = p.top + p.height * fy, e = document.elementFromPoint(x, y);
          if (e && e.closest("g.wg-obj") === g) { cx = x; cy = y; hit = e; break; } }
        return { cx, cy, ox, oy, scale: m.a, ppm: +svg.dataset.ppm, onTop: !!(hit && hit.closest("g.wg-obj") === g), handle: hr ? { x: hr.left + hr.width / 2, y: hr.top + hr.height / 2 } : null }; })()`;
      // the key steps left the object somewhere else (how far depends on how many presses were saved): start the mouse
      // steps from where it began, so what lies over its handle is the same every run
      await putBack(); await idle();
      let gm = await evaluate(geo(pick));
      const m0 = await evaluate(ST(pick));
      const px = 40, py = 0;
      await mouse("mouseMoved", gm.cx, gm.cy, { buttons: 0 }); await mouse("mousePressed", gm.cx, gm.cy);
      for (let i = 1; i <= 8; i++) { await mouse("mouseMoved", gm.cx + px * i / 8, gm.cy + py * i / 8); await sleep(30); }
      await mouse("mouseReleased", gm.cx + px, gm.cy + py); await sleep(300); await idle();
      const m1 = await evaluate(ST(pick));
      const expect = px / (gm.scale * gm.ppm);
      checks.mouseDrag = { onTop: gm.onTop, dx: +(m1.x - m0.x).toFixed(4), expected: +expect.toFixed(4), dy: +(m1.y - m0.y).toFixed(4), historyAdded: m1.history - m0.history, selected: m1.sel,
        pass: gm.onTop && near(m1.x - m0.x, expect, 0.01) && near(m1.y, m0.y, 0.01) && m1.history - m0.history === 1 && m1.sel };
      gm = await evaluate(geo(pick));
      if (gm.handle) {
        // rotate: drag the handle a quarter turn around the object's centre (screen), expect a multiple of 15 deg
        const r = Math.hypot(gm.handle.x - gm.ox, gm.handle.y - gm.oy), a0 = Math.atan2(gm.handle.y - gm.oy, gm.handle.x - gm.ox);
        const a1 = a0 - Math.PI / 2;  // screen y is down: minus = counter-clockwise = yaw +90
        await mouse("mouseMoved", gm.handle.x, gm.handle.y, { buttons: 0 }); await mouse("mousePressed", gm.handle.x, gm.handle.y);
        for (let i = 1; i <= 10; i++) { const t = a0 + (a1 - a0) * i / 10; await mouse("mouseMoved", gm.ox + r * Math.cos(t), gm.oy + r * Math.sin(t)); await sleep(30); }
        await mouse("mouseReleased", gm.ox + r * Math.cos(a1), gm.oy + r * Math.sin(a1)); await sleep(300); await idle();
        const m2 = await evaluate(ST(pick));
        const dyaw = ((m2.yaw - m1.yaw + 540) % 360) - 180;
        checks.mouseTurn = { dyaw: +dyaw.toFixed(2), historyAdded: m2.history - m1.history, facing: m2.yaw + m2.front, pass: Math.abs(dyaw - 90) <= 15 && Math.abs(((m2.yaw + m2.front) % 15 + 15) % 15) < 0.2 && m2.history - m1.history === 1 };
        // Esc during a drag
        gm = await evaluate(geo(pick));
        await mouse("mousePressed", gm.cx, gm.cy);
        for (let i = 1; i <= 5; i++) { await mouse("mouseMoved", gm.cx + 8 * i, gm.cy); await sleep(30); }
        const during = await evaluate(`[...document.querySelectorAll("g.wg-obj")].find((g) => g.dataset.id === ${JSON.stringify(pick)}).getAttribute("transform")`);
        await press("Escape"); await mouse("mouseReleased", gm.cx + 40, gm.cy); await idle();
        const m3 = await evaluate(ST(pick));
        checks.mouseEsc = { transformWhileDragging: during, historyAdded: m3.history - m2.history, pass: !!during && m3.history === m2.history && !m3.transform && near(m3.x, m2.x, 0.001) };
        // click on empty space deselects
        const empty = await evaluate(`(() => { const svg = document.querySelector("svg.wg-plan"); const b = svg.getBoundingClientRect();
          for (let y = b.top + 4; y < b.bottom - 4; y += 6) for (let x = b.left + 4; x < b.right - 4; x += 6) { const e = document.elementFromPoint(x, y); if (e && e.ownerSVGElement === svg && !e.closest("g.wg-obj") && e.closest("svg") === svg && e.tagName !== "text") return {x, y}; } return null; })()`);
        if (empty) {
          await mouse("mousePressed", empty.x, empty.y); await mouse("mouseReleased", empty.x, empty.y); await sleep(300);
          const m4 = await evaluate(ST(pick));
          checks.mouseDeselect = { sel: m4.sel, handle: m4.handle, pass: !m4.sel && !m4.handle };
        } else checks.mouseDeselect = { pass: false, error: "no empty spot found" };
      } else checks.mouseTurn = { pass: false, error: "no handle after the drag" };
    } finally {
      // put the object back, exactly, through the same call the page uses
      const back = await putBack().catch((e) => "ERR " + e.message);
      await idle().catch(() => {});
      const s9 = await evaluate(ST(pick)).catch(() => null);
      result.restore = { status: back, now: s9 && { x: s9.x, y: s9.y, facing: s9.yaw + s9.front }, expected: orig };
    }
    result.ok = Object.values(checks).every((c) => c.pass !== false);
    return result;
  }

  // the words by launcher, and a double click outside / inside the room, with real mouse events
  const WORDING = `(() => {
    const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
    const dets = [...document.querySelectorAll("details")], was = dets.map((d) => d.open);
    dets.forEach((d) => (d.open = true));
    const count = (sel) => { const all = [...document.querySelectorAll(sel)]; return { total: all.length, visible: all.filter(shown).length }; };
    const lines = new Set();
    const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n; (n = tw.nextNode());) {
      const e = n.parentElement, t = n.textContent.replace(/\\s+/g, " ").trim();
      if (!t || !e || e.closest("script, style, svg, [lang=en], [hidden], details.obj, .cand-list, .cands") || !shown(e)) continue;
      if (!/[A-Za-z]{3,}( [A-Za-z]{2,})+/.test(t) || /[\\u3040-\\u30ff\\u3400-\\u9fff]/.test(t)) continue;  // two English words in a row and no Japanese
      lines.add(t.slice(0, 100));
    }
    const out = { meta: (document.querySelector("meta[name=wg-launcher]") || {}).content || null, dataLauncher: document.documentElement.dataset.launcher || null,
      lMcp: count(".l-mcp"), lOther: count(".l-other"), englishOnlyLines: [...lines].slice(0, 40), englishOnlyCount: lines.size };
    dets.forEach((d, i) => (d.open = was[i]));
    return out;
  })()`;
  const SPOTS = `(() => {
    const svg = document.querySelector("svg.wg-plan"); if (!svg || typeof inRoom !== "function") return null;  // an older page has no inRoom
    svg.scrollIntoView({ block: "start" });
    const b = svg.getBoundingClientRect(), r = { inside: null, outside: null, box: [b.left, b.top, b.right, b.bottom].map(Math.round) };
    for (let y = Math.max(b.top, 0) + 3; y < Math.min(b.bottom, innerHeight) - 3; y += 5) for (let x = b.left + 3; x < b.right - 3; x += 5) {
      const e = document.elementFromPoint(x, y); if (!e || e.closest("svg") !== svg || e.closest("g.wg-obj") || e.tagName === "text") continue;
      const inn = inRoom(svg, toM(svg, { clientX: x, clientY: y }));
      if (inn && !r.inside) r.inside = { x, y };
      if (!inn && !r.outside) r.outside = { x, y };
    }
    return r;
  })()`;
  async function runWording() {
    const expect = opt("--launcher");
    const out = { url, expect: expect || null };
    out.words = await evaluate(WORDING);
    const w = out.words, pass = {};
    if (expect) {
      pass.dataLauncher = w.dataLauncher === (expect === "mcp" ? "mcp" : null) || w.dataLauncher === expect;
      pass.meta = w.meta === expect;
      const hidden = expect === "mcp" ? w.lOther : w.lMcp, seen = expect === "mcp" ? w.lMcp : w.lOther;
      pass.onlyOneSide = hidden.visible === 0 && (seen.total === 0 || seen.visible > 0);
    }
    await evaluate(`(() => { window.__posts = 0; const f = window.fetch; window.fetch = (u, o) => { if (o && o.method === "POST") window.__posts++; return f(u, o); }; })()`);
    const spots = await evaluate(SPOTS);
    out.spots = spots;
    const toastOf = () => evaluate(`(() => { const t = document.getElementById("wg-toast"); return { text: t ? t.textContent : null, bad: !!t && t.classList.contains("bad"), hidden: !t || t.classList.contains("hide") }; })()`);
    const dbl = async (pt) => {
      await mouse("mouseMoved", pt.x, pt.y, { buttons: 0 });
      for (const n of [1, 2]) { await mouse("mousePressed", pt.x, pt.y, { clickCount: n }); await mouse("mouseReleased", pt.x, pt.y, { clickCount: n }); }
      await sleep(400);
    };
    if (spots && spots.outside) {
      await dbl(spots.outside);
      const t = await toastOf(), form = await evaluate("!!document.querySelector('.note-form')");
      out.outsideRoom = { formOpened: form, toast: t, posts: await evaluate("window.__posts") };
      pass.outsideNoForm = !form && !t.hidden && /部屋の中/.test(t.text || "") && out.outsideRoom.posts === 0;
    } else pass.outsideNoForm = false, out.outsideRoom = { error: "no spot outside the room found" };
    await evaluate(`document.getElementById("wg-toast").className = "hide"`);
    if (spots && spots.inside) {
      await dbl(spots.inside);
      const form = await evaluate("!!document.querySelector('.note-form')");
      const focused = await evaluate("document.activeElement && document.activeElement.tagName === 'INPUT' && !!document.activeElement.closest('.note-form')");
      await press("Escape"); await sleep(200);
      const gone = await evaluate("!document.querySelector('.note-form')");
      out.insideRoom = { formOpened: form, inputFocused: focused, goneAfterEsc: gone, posts: await evaluate("window.__posts") };
      pass.insideForm = form && focused && gone && out.insideRoom.posts === 0;
    } else pass.insideForm = false, out.insideRoom = { error: "no spot inside the room found" };
    out.pass = pass;
    out.ok = Object.values(pass).every(Boolean);
    return out;
  }

  const setup = async (w, h, sc, th) => {
    if (keys || wording) await send("Emulation.setFocusEmulationEnabled", { enabled: true });  // headless: focus events only fire on a focused page
    await send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: sc, mobile: w <= 600 && !flag("--no-mobile") });
    await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: th }] });
    await send("Page.navigate", { url });
    await sleep(waitMs);
  };

  const MEASURE = `(() => {
    const r = (e) => e.getBoundingClientRect();
    const h = document.querySelector("header");
    const undo = document.getElementById("undo");
    const right = (sel) => [...document.querySelectorAll(sel)].map((e) => Math.round(r(e).right));
    // Inside an ancestor whose overflow is not visible (e.g. a horizontally scrolling box): not page overflow.
    const clipped = (e) => { for (let a = e.parentElement; a && a !== document.body && a !== document.documentElement; a = a.parentElement) { if (getComputedStyle(a).overflowX !== "visible") return true; } return false; };
    const wide = () => [...document.querySelectorAll("body *")]
      .filter((e) => r(e).right > innerWidth + 1 && !e.closest("svg") && !clipped(e))
      .slice(0, 10).map((e) => e.tagName.toLowerCase() + (e.className && typeof e.className === "string" ? "." + e.className : "") + ":" + Math.round(r(e).right));
    const maxOf = (a) => (a.length ? Math.max(...a) : null);
    const state = () => ({
      scrollWidth: document.documentElement.scrollWidth,
      assumeRight: right("table.assume"), assumeRightMax: maxOf(right("table.assume")),
      optCardRight: right(".opt-card"), optCardRightMax: maxOf(right(".opt-card")),
      assumeColumns: (() => { const tr = document.querySelector("table.assume tr"); return tr ? tr.children.length : null; })(),
      wide: wide(),
    });
    const closed = state();
    const dets = [...document.querySelectorAll("details")];
    const was = dets.map((d) => d.open);
    dets.forEach((d) => (d.open = true));
    const opened = state();
    dets.forEach((d, i) => (d.open = was[i]));
    const cs = (e, p) => (e ? getComputedStyle(e)[p] : null);
    const top = (sel) => { const e = document.querySelector(sel); return e ? Math.round(r(e).top + scrollY) : null; };
    return {
      innerWidth, innerHeight,
      header: h ? { height: Math.round(r(h).height), position: cs(h, "position") } : null,
      scrollPaddingTop: cs(document.documentElement, "scrollPaddingTop"),
      undo: undo ? { height: Math.round(r(undo).height), lineHeight: cs(undo, "lineHeight"), whiteSpace: cs(undo, "whiteSpace") } : null,
      detailsCount: dets.length,
      closed, opened,
      tops: { layout: top("section.layout"), usdState: top("#usd-state"), firstH2: top("h2") },
    };
  })()`;

  const A11Y = `(() => {
    const parse = (c) => { const m = c.match(/rgba?\\(([^)]+)\\)/); if (!m) return null; const v = m[1].split(/[ ,\\/]+/).filter(Boolean).map(Number); return { r: v[0], g: v[1], b: v[2], a: v.length > 3 ? v[3] : 1 }; };
    const over = (top, bot) => ({ r: top.r * top.a + bot.r * (1 - top.a), g: top.g * top.a + bot.g * (1 - top.a), b: top.b * top.a + bot.b * (1 - top.a), a: 1 });
    // background: walk up through transparent layers, composite translucent ones over what is behind
    const bgOf = (e) => { const layers = []; for (let a = e; a; a = a.parentElement) { const c = parse(getComputedStyle(a).backgroundColor); if (c && c.a > 0) { layers.push(c); if (c.a >= 1) break; } } let acc = { r: 255, g: 255, b: 255, a: 1 }; if (layers.length && layers[layers.length - 1].a >= 1) acc = layers.pop(); while (layers.length) acc = over(layers.pop(), acc); return acc; };
    const lum = (c) => { const f = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); }; return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
    const ratio = (a, b) => { const l1 = lum(a), l2 = lum(b); return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05); };
    const hex = (c) => "#" + [c.r, c.g, c.b].map((x) => Math.round(x).toString(16).padStart(2, "0")).join("");
    const chip = (sel) => { const e = document.querySelector(sel); if (!e) return null; const bg = bgOf(e); const fg0 = parse(getComputedStyle(e).color); const fg = over(fg0, bg); return { selector: sel, text: e.textContent.trim().slice(0, 24), color: hex(fg), background: hex(bg), ratio: Math.round(ratio(fg, bg) * 100) / 100 }; };
    const chips = {
      now: chip(".step.now"), done: chip(".step.done"), warn: chip(".step.warn"),
      plain: chip(".step:not(.now):not(.done):not(.warn)"), badgeOk: chip(".badge.ok"),
    };
    const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    const nameOf = (e) => {
      const lb = e.getAttribute("aria-labelledby");
      if (lb) return lb.split(/\\s+/).map((i) => (document.getElementById(i) || {}).textContent || "").join(" ").trim();
      const al = e.getAttribute("aria-label"); if (al && al.trim()) return al.trim();
      return (e.textContent || e.value || e.title || "").replace(/\\s+/g, " ").trim();
    };
    const btns = [...document.querySelectorAll("button, [role=button], input[type=button], input[type=submit]")].filter(vis);
    const groups = new Map();
    for (const b of btns) { const n = nameOf(b); if (!groups.has(n)) groups.set(n, []); groups.get(n).push(b); }
    const dup = [...groups].filter(([n, l]) => l.length > 1).map(([name, l]) => ({ name, count: l.length, sample: l[0].className || l[0].id || l[0].tagName.toLowerCase() })).sort((x, y) => y.count - x.count);
    const dupNoCard = dup.filter((d) => !/(^| )card( |$)/.test(d.sample));
    const hasLabel = (e) => {
      if (e.getAttribute("aria-label") || e.getAttribute("aria-labelledby") || e.title) return true;
      if (e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]')) return true;
      return !!e.closest("label");
    };
    const unlabeled = [...document.querySelectorAll("select, textarea, input:not([type=hidden]):not([type=button]):not([type=submit])")]
      .filter(vis).filter((e) => !hasLabel(e))
      .map((e) => e.tagName.toLowerCase() + (e.type && e.tagName === "INPUT" ? "[" + e.type + "]" : "") + (e.name ? "[name=" + e.name + "]" : "") + (e.id ? "#" + e.id : ""));
    return {
      chips,
      buttons: { total: btns.length, duplicateNames: dup.length, duplicateTotal: dup.reduce((n, d) => n + d.count, 0), top: dup.slice(0, 10), topExcludingCards: dupNoCard.slice(0, 10) },
      unlabeledFields: { count: unlabeled.length, items: unlabeled.slice(0, 20) },
      tabindex: { count: document.querySelectorAll("[tabindex]").length, nonNegative: document.querySelectorAll("[tabindex]:not([tabindex^='-'])").length },
    };
  })()`;

  // how much the page fetches by itself, per URL, while shown and while hidden
  async function runPoll() {
    const secs = Number(opt("--seconds", "30"));
    const reqs = new Map(), phases = { visible: {}, hidden: {} };
    let phase = null;
    ws.addEventListener("message", (ev) => {
      const m = JSON.parse(ev.data);
      if (m.method === "Network.requestWillBeSent") reqs.set(m.params.requestId, { url: m.params.request.url.split(/[?#]/)[0], phase });
      else if (m.method === "Network.loadingFinished" || m.method === "Network.loadingFailed") {
        const r = reqs.get(m.params.requestId); if (!r || !r.phase) return;
        const e = (phases[r.phase][r.url] ||= { requests: 0, bytes: 0 });
        e.requests++; e.bytes += m.params.encodedDataLength || 0;
      }
    });
    await send("Network.enable");
    await setup(width, height, 1, theme);
    const vis = () => evaluate("document.visibilityState");
    const out = { url, secondsPerPhase: secs };
    phase = null;
    out.stateAtStart = await vis();
    phase = "visible"; await sleep(secs * 1000); phase = null;
    // a second tab in front hides the first one
    const other = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
    await fetch(`http://127.0.0.1:${port}/json/activate/${other.id}`);
    await sleep(500);
    out.stateWhenHidden = await vis();
    phase = "hidden"; await sleep(secs * 1000); phase = null;
    out.stateAtEnd = await vis();
    await fetch(`http://127.0.0.1:${port}/json/close/${other.id}`).catch(() => {});
    for (const name of ["visible", "hidden"]) {
      const per = {}; let requests = 0, bytes = 0;
      for (const [u, e] of Object.entries(phases[name])) {
        per[u] = { ...e, bytesPerMinute: Math.round(e.bytes * 60 / secs), requestsPerMinute: +(e.requests * 60 / secs).toFixed(1) };
        requests += e.requests; bytes += e.bytes;
      }
      out[name] = { requests, bytes, requestsPerMinute: +(requests * 60 / secs).toFixed(1), bytesPerMinute: Math.round(bytes * 60 / secs), urls: per };
    }
    out.ok = out.stateAtStart === "visible" && out.stateWhenHidden === "hidden";
    return out;
  }

  if (poll) {
    const res = await runPoll();
    const text = JSON.stringify(res, null, 2), out = opt("--out");
    if (out) fs.writeFileSync(out, text + "\n"); else console.log(text);
    if (!res.ok) process.exitCode = 1;
  } else
  if (wording) {
    await setup(width, 1000, 1, theme);
    const res = await runWording();
    const text = JSON.stringify(res, null, 2), out = opt("--out");
    if (out) fs.writeFileSync(out, text + "\n"); else console.log(text);
    if (!res.ok) process.exitCode = 1;
  } else
  if (keys) {
    await setup(width, height, 1, theme);
    const out = opt("--out");
    const res = await runKeys();
    const text = JSON.stringify({ url, ...res }, null, 2);
    if (out) fs.writeFileSync(out, text + "\n"); else console.log(text);
    if (!res.ok) process.exitCode = 1;
  } else
  if (a11y) {
    const result = {};
    for (const th of ["light", "dark"]) {
      await setup(width, height, 1, th);
      result[th] = await evaluate(A11Y);
    }
    const text = JSON.stringify({ url, width, ...result }, null, 2);
    const out = opt("--out");
    if (out) fs.writeFileSync(out, text + "\n"); else console.log(text);
  } else
  if (measure) {
    const result = {};
    for (const w of [390, 1280]) {
      await setup(w, w === 390 ? 844 : 800, 1, theme);
      result[String(w)] = await evaluate(MEASURE);
    }
    const text = JSON.stringify({ url, theme, ...result }, null, 2);
    const out = opt("--out");
    if (out) fs.writeFileSync(out, text + "\n"); else console.log(text);
  } else {
    await setup(width, height, scale, theme);
    const full = await evaluate("({w: Math.max(document.documentElement.scrollWidth, innerWidth), h: Math.ceil(document.documentElement.scrollHeight)})");
    // Resize the viewport to the whole page so sticky headers and 100vh blocks render once, not per tile.
    // the page scrolls to the focused object on load; a first-screen shot starts from the top
    if (flag("--first-screen")) { for (let i = 0; i < 4; i++) { await evaluate("scrollTo(0, 0)"); await sleep(700); } }
    const h = flag("--first-screen") ? height : full.h;
    await send("Emulation.setDeviceMetricsOverride", { width, height: h, deviceScaleFactor: scale, mobile: width <= 600 && !flag("--no-mobile") });
    await sleep(500);
    const jpeg = /\.jpe?g$/i.test(shotOut);
    const r = await send("Page.captureScreenshot", { format: jpeg ? "jpeg" : "png", ...(jpeg ? { quality: Number(opt("--quality", "90")) } : {}), captureBeyondViewport: !flag("--first-screen") });
    fs.writeFileSync(shotOut, Buffer.from(r.data, "base64"));
    console.log(`${shotOut} (${width}px x ${h}px, scale ${scale}, ${theme})`);
  }
  ws.close();
}

try { await main(); } catch (e) { console.error("ERR", e.message); process.exitCode = 1; } finally { cleanup(); }
