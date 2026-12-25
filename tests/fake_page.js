// A small stand-in for a browser, enough to run the whole page's script in node: elements with
// their classes, attributes and handlers from the page's own HTML, the selectors the page uses,
// and clicks and keys that travel from window down to the element and up again.
// Not here: layout, styles, video. What the page sends to the server ends up in page.sent.
"use strict";

class Classes {
  constructor(el) { this.el = el; }
  get all() { return (this.el.attrs.class || "").split(/\s+/).filter(Boolean); }
  contains(c) { return this.all.includes(c); }
  add(...cs) { this.el.attrs.class = [...new Set([...this.all, ...cs])].join(" "); }
  remove(...cs) { this.el.attrs.class = this.all.filter(c => !cs.includes(c)).join(" "); }
  toggle(c, on = !this.contains(c)) { on ? this.add(c) : this.remove(c); return on; }
}
class Target {
  constructor() { this.handlers = {}; }
  addEventListener(type, f, opt) { (this.handlers[type] ||= []).push({ f, capture: opt === true || !!(opt && opt.capture) }); }
  removeEventListener() {}
  own(type, e, capture) {
    for (const h of this.handlers[type] || []) if (h.capture === capture) h.f.call(this, e);
    if (!capture && typeof this["on" + type] === "function") this["on" + type](e); }
}
class Text { constructor(t) { this.text = String(t); } get textContent() { return this.text; } set textContent(t) { this.text = String(t); } }
class Element extends Target {
  constructor(tag, page) {
    super();
    Object.assign(this, { tag, page, attrs: {}, childNodes: [], parent: null, value: "", style: {}, scrollHeight: 100, scrollTop: 0,
      clientWidth: 1000, clientHeight: 700, offsetWidth: 200, offsetHeight: 80 });
    this.classList = new Classes(this);
    this.dataset = new Proxy(this.attrs, { get: (a, k) => a["data-" + k], set: (a, k, v) => { a["data-" + k] = String(v); return true; },
      has: (a, k) => "data-" + k in a }); }
  get className() { return this.attrs.class || ""; } set className(v) { this.attrs.class = v; }
  get id() { return this.attrs.id || ""; } set id(v) { this.attrs.id = v; }
  get children() { return this.childNodes.filter(n => n instanceof Element); }
  get firstChild() { return this.childNodes[0] || null; } get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get textContent() { return this.childNodes.map(n => n.textContent).join(""); }
  set textContent(t) { this.replaceChildren(...(t === "" ? [] : [new Text(t)])); }
  get innerHTML() { return this.html || ""; } set innerHTML(h) { this.html = h; this.replaceChildren(...parse(h, this.page)); }
  set outerHTML(h) { const p = this.parent, i = p.childNodes.indexOf(this), n = parse(h, this.page); n.forEach(x => x.parent = p); p.childNodes.splice(i, 1, ...n); }
  hasAttribute(k) { return k in this.attrs; } getAttribute(k) { return this.attrs[k] ?? null; } setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...ns) { for (let n of ns) { if (!(n instanceof Element) && !(n instanceof Text)) n = new Text(n); if (n.remove) n.remove(); n.parent = this; this.childNodes.push(n); } }
  replaceChildren(...ns) { this.childNodes = []; this.append(...ns); }
  remove() { if (this.parent) this.parent.childNodes = this.parent.childNodes.filter(n => n !== this); this.parent = null; }
  contains(n) { for (; n; n = n.parent) if (n === this) return true; return false; }
  *walk() { for (const c of this.children) { yield c; yield* c.walk(); } }
  closest(sel) { for (let n = this; n instanceof Element; n = n.parent) if (n.matches(sel)) return n; return null; }
  matches(sel) { return sel.split(",").some(s => matches(this, s.trim())); }
  querySelectorAll(sel) { return [...this.walk()].filter(e => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  focus() { this.page.document.activeElement = this; } select() {} setPointerCapture() {}
  getBoundingClientRect() { return { left: 0, top: 0, right: 960, bottom: 540, width: 960, height: 540 }; }
  getContext() { return this.ctx ||= { drawImage() {}, getImageData: () => ({ data: new Array(32 * 18 * 4).fill(this.page.dark ? 0 : 200) }) }; }
  click() { this.page.fire(this, "click"); }
}
for (const k of ["title", "src", "href", "type", "name", "placeholder"]) Object.defineProperty(Element.prototype, k,
  { get() { return this.attrs[k] || ""; }, set(v) { this.attrs[k] = String(v); } });
for (const k of ["hidden", "disabled", "readOnly", "open"]) Object.defineProperty(Element.prototype, k,
  { get() { return k in this.attrs; }, set(v) { if (v) this.attrs[k] = ""; else delete this.attrs[k]; } });

function one(el, s) {   // tag, #id, .class, [attribute], :not(...)
  if (!(el instanceof Element)) return false;
  for (const part of s.match(/:not\([^)]*\)|\[[^\]]+\]|[#.]?[\w-]+/g)) {
    const [c, rest] = [part[0], part.slice(1)];
    if (c === "#") { if (el.id !== rest) return false; }
    else if (c === ".") { if (!el.classList.contains(rest)) return false; }
    else if (c === "[") { if (!(rest.slice(0, -1) in el.attrs)) return false; }
    else if (c === ":") { if (one(el, part.slice(5, -1))) return false; }
    else if (el.tag !== part) return false; }
  return true;
}
function matches(el, sel) {
  const parts = sel.split(/\s+/);
  if (!one(el, parts.pop())) return false;
  for (let p = el.parent; parts.length; p = p.parent) { if (!p) return false; if (one(p, parts[parts.length - 1])) parts.pop(); }
  return true;
}
const VOID = new Set(["input", "br", "img", "meta", "link"]);
const NAMED = { amp: "&", lt: "<", gt: ">", quot: '"', middot: "\u00b7", bull: "\u2022", rsquo: "\u2019", ldquo: "\u201c", rdquo: "\u201d", nbsp: "\u00a0" };
const plain = t => t.replace(/&(\w+);/g, (m, n) => NAMED[n] ?? m).replace(/&#(\d+);/g, (m, n) => String.fromCodePoint(+n));
function parse(html, page) {
  const top = new Element("top", page); let at = top;
  for (const m of html.replace(/<!--[^]*?-->/g, "").matchAll(/<(\/?)([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*?)(\/?)>|[^<]+/g)) {
    if (!m[2]) { if (m[0].trim()) at.append(new Text(plain(m[0]))); continue; }
    const tag = m[2].toLowerCase();
    if (m[1]) { let p = at; while (p !== top && p.tag !== tag) p = p.parent; if (p !== top) at = p.parent; continue; }
    const el = new Element(tag, page);
    for (const a of m[3].matchAll(/([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|(\S+)))?/g)) el.attrs[a[1]] = plain(a[2] ?? a[3] ?? a[4] ?? "");
    if ("value" in el.attrs) el.value = el.attrs.value;
    at.append(el);
    if (!m[4] && !VOID.has(tag)) at = el; }
  const out = top.childNodes; out.forEach(n => n.parent = null);
  return out;
}

// html, js: the page's own. opts.app false: opened outside the app. opts.stored: what it kept before.
function openPage(html, js, opts = {}) {
  const page = { sent: [], sockets: [], timers: new Set(), dark: false, copied: [] };
  const win = page.window = new Target(), doc = page.document = new Element("#document", page);
  win.document = doc; doc.hidden = false;
  doc.append(...parse(html, page));
  doc.body = doc.querySelector("body"); doc.activeElement = doc.body;
  doc.getElementById = id => doc.querySelector("#" + id);
  doc.createElement = tag => new Element(tag, page);
  if (opts.app !== false) win.webkit = { messageHandlers: { ftvr: {} } };
  const stored = page.stored = new Map(Object.entries(opts.stored || {}));
  class Socket {
    constructor(url) { this.url = url; this.readyState = 0; page.sockets.push(this); }
    send(s) { page.sent.push(JSON.parse(s)); }
  }
  const later = (make, clear) => [(f, ms) => { const id = make(f, ms); page.timers.add([clear, id]); return id; }, clear];
  const [setT, clearT] = later(setTimeout, clearTimeout), [setI, clearI] = later(setInterval, clearInterval);
  const world = { window: win, document: doc, location: { search: "?t=tok%2Ben", host: "127.0.0.1:1", reload() { page.reloaded = true; } }, WebSocket: Socket,
    localStorage: { getItem: k => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, String(v)) },
    navigator: { onLine: true, clipboard: { writeText: async t => { page.copied.push(t); } } },
    ResizeObserver: class { observe() {} }, addEventListener: win.addEventListener.bind(win),
    getComputedStyle: () => ({ paddingLeft: "0", paddingRight: "0", paddingTop: "0", paddingBottom: "0" }), getSelection: () => "",
    requestAnimationFrame: f => setT(f, 0), cancelAnimationFrame: clearT, setTimeout: setT, clearTimeout: clearT, setInterval: setI, clearInterval: clearI,
    innerWidth: 1400, innerHeight: 900, fetch: async u => { page.fetched = u; throw new Error("no server"); } };
  // Window first, down to the element, and up again; stopPropagation and preventDefault work.
  page.fire = (el, type, more = {}) => {
    const path = []; for (let n = el; n; n = n.parent) path.push(n); path.push(win);
    let stop = false;
    const e = { type, target: el, button: 0, pointerId: 1, clientX: 10, clientY: 10, key: "", defaultPrevented: false,
      preventDefault() { e.defaultPrevented = true; }, stopPropagation() { stop = true; }, ...more };
    for (const n of [...path].reverse()) { if (stop) return e; n.own(type, e, true); }
    for (const n of path) { if (stop) return e; n.own(type, e, false); }
    return e; };
  page.$ = id => doc.getElementById(id);
  page.press = el => { for (const t of ["pointerdown", "pointerup", "click"]) page.fire(el, t); };   // a real click
  page.key = (key, more = {}) => page.fire(doc.activeElement, "keydown", { key, ...more });
  page.type = (el, text) => { el.value = text; page.fire(el, "input"); };
  page.say = m => page.sockets[page.sockets.length - 1].onmessage({ data: JSON.stringify(m) });   // from the server
  page.took = f => { page.sent.length = 0; f(); return page.sent.filter(m => m.t !== "note"); };   // what f made it send
  page.close = () => page.timers.forEach(([clear, id]) => clear(id));
  const run = new Function(...Object.keys(world), js + "\n;return {report};");
  try { run(...Object.values(world)); } catch (e) { page.error = e; }
  const s = page.sockets[0];
  if (s) { s.readyState = 1; s.onopen(); }
  return page;
}
module.exports = { openPage };
