// DOM mínimo para ejecutar las vistas reales en Node (sin dependencias): solo lo
// que usan dom.js, componentes.js y las vistas. No es un navegador.
class Nodo {
  constructor() { this.parentNode = null; this.childNodes = []; }
  get textContent() { return this.childNodes.map((h) => h.textContent).join(""); }
}
class Texto extends Nodo {
  constructor(t) { super(); this.dato = String(t); }
  get textContent() { return this.dato; }
}
class Elemento extends Nodo {
  constructor(etiqueta) {
    super();
    this.tagName = etiqueta.toUpperCase();
    this.atributos = new Map();
    this.escuchas = new Map();
    this.className = "";
    this.disabled = false;
    this.value = "";
  }
  _adoptar(h) { if (h.parentNode) h.parentNode.childNodes = h.parentNode.childNodes.filter((x) => x !== h); h.parentNode = this; return h; }
  append(...hs) { for (const h of hs) this.childNodes.push(this._adoptar(h)); }
  replaceChildren(...hs) { for (const h of this.childNodes) h.parentNode = null; this.childNodes = []; this.append(...hs); }
  setAttribute(n, v) { this.atributos.set(n, String(v)); if (n === "value") this.value = String(v); if (n === "disabled") this.disabled = true; }
  removeAttribute(n) { this.atributos.delete(n); }
  getAttribute(n) { return this.atributos.has(n) ? this.atributos.get(n) : null; }
  addEventListener(tipo, fn) { if (!this.escuchas.has(tipo)) this.escuchas.set(tipo, []); this.escuchas.get(tipo).push(fn); }
  dispatchEvent(evento) { for (const fn of this.escuchas.get(evento.type) ?? []) fn(evento); return true; }
  // Como un navegador: un botón desactivado no dispara `click`.
  click() { if (this.disabled) return; this.dispatchEvent({ type: "click", target: this, currentTarget: this, preventDefault() {} }); }
  focus() { globalThis.document.activeElement = this; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === globalThis.document.body; }
  *descendientes() { for (const h of this.childNodes) if (h instanceof Elemento) { yield h; yield* h.descendientes(); } }
  querySelector(selector) {
    const etiquetas = selector.split(",").map((s) => s.trim().toUpperCase());
    for (const d of this.descendientes()) if (etiquetas.includes(d.tagName)) return d;
    return null;
  }
}

export function instalarDom() {
  const body = new Elemento("body");
  const documento = new Elemento("document");
  Object.assign(documento, {
    body, cookie: "", activeElement: null,
    createElement: (e) => new Elemento(e),
    createTextNode: (t) => new Texto(t),
  });
  globalThis.Node = Nodo;
  globalThis.document = documento;
  globalThis.window = { confirm: () => true };
  return body;
}

/** Botones visibles (conectados al documento) cuyo texto es exactamente `texto`. */
export function botones(raiz, texto) {
  return [...raiz.descendientes()].filter((n) => n.tagName === "BUTTON" && n.textContent === texto);
}

export async function hasta(condicion, descripcion = "condición") {
  for (let i = 0; i < 200; i += 1) {
    if (condicion()) return;
    await new Promise((r) => setTimeout(r, 0));
  }
  throw new Error(`No se cumplió: ${descripcion}`);
}

/** fetch simulado: `rutas(metodo, url, init)` devuelve [estado, cuerpo]. Registra las llamadas. */
export function instalarFetch(rutas) {
  const llamadas = [];
  globalThis.fetch = async (url, init) => {
    const cabeceras = Object.fromEntries(new Headers(init.headers).entries());
    llamadas.push({ metodo: init.method, url, cabeceras });
    const [estado, cuerpo] = rutas(init.method, url, init);
    return new Response(JSON.stringify(cuerpo), { status: estado, headers: { "Content-Type": "application/json" } });
  };
  return llamadas;
}
