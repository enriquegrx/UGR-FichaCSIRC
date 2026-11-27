/* FichaCSIRC - utilidades comunes a todas las paginas (ventana principal,
 * asistente de configuracion y aviso de fichaje).
 *
 * Todo el texto que viene de los datos se pone con textContent (nunca
 * innerHTML), para que un comentario con "<" no pueda inyectar HTML.
 */
"use strict";

const $ = (id) => document.getElementById(id);
const api = () => window.pywebview.api;

function el(tag, props = {}, ...hijos) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const h of hijos) if (h !== null && h !== undefined && h !== false) n.append(h);
  return n;
}

function fmtHoras(h) {
  return (Math.round(h * 100) / 100).toString().replace(".", ",");
}

// Barra de estado (si la pagina tiene una).
function estado(texto) {
  const e = $("estado");
  if (e) e.textContent = texto || "";
}

// Modal de pregunta propio (confirm() no es igual en todos los visores web).
// Va por encima de cualquier dialogo abierto y de la pantalla del PIN (app.css).
// Necesita el #modal de la pagina. Hay uno solo: si se pide otra pregunta con
// una abierta (dos fallos a la vez de llamar()), espera su turno en vez de
// pisarla, que dejaria la primera sin contestar para siempre.
let colaModal = Promise.resolve();
let modalTanda = 0;                  // sube al bloquear: lo que estaba en cola ya no sale
let cerrarModal = null;              // la pregunta a la vista (para cancelarla)
function preguntar(titulo, texto, opciones = {}) {
  const tanda = modalTanda;
  const turno = colaModal.then(() => (tanda === modalTanda ? mostrarPregunta(titulo, texto, opciones) : false));
  colaModal = turno.catch(() => {});
  return turno;
}
// Al bloquear (inactividad, Ctrl+L): la pregunta abierta y las que esperan
// turno se dan por contestadas con «No». Si no, saldrian sobre la pantalla del
// PIN, a la vista (con nombres de tareas) y se podrian pulsar.
function cancelarPreguntas() {
  modalTanda++;
  cerrarModal?.(false);
}
// El campo al que la pregunta devuelve el foco al cerrarse: las listas que se
// abren al entrar en un campo (Tarea, Comentario) no se abren por eso.
let focoDevuelto = null;
function mostrarPregunta(titulo, texto, { soloAceptar = false, si = "Sí", no = "No" } = {}) {
  const antes = document.activeElement;    // el foco vuelve donde estaba al cerrar
  return new Promise((resolver) => {
    $("modal-titulo").textContent = titulo;
    $("modal-texto").textContent = texto;
    $("modal-no").hidden = soloAceptar;
    $("modal-no").textContent = no;
    $("modal-si").textContent = soloAceptar ? "Aceptar" : si;
    $("modal").hidden = false;
    $("modal-si").focus();
    const cerrar = (valor) => {
      cerrarModal = null;
      $("modal").hidden = true;
      $("modal-si").onclick = $("modal-no").onclick = null;
      document.removeEventListener("keydown", teclas, true);
      if (antes?.isConnected && antes !== document.body) {
        focoDevuelto = antes;
        try { antes.focus?.(); } finally { focoDevuelto = null; }
      }
      resolver(valor);
    };
    cerrarModal = cerrar;
    const teclas = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cerrar(false); }
    };
    document.addEventListener("keydown", teclas, true);
    $("modal-si").onclick = () => cerrar(true);
    $("modal-no").onclick = () => cerrar(false);
  });
}
const avisar = (titulo, texto) => preguntar(titulo, texto, { soloAceptar: true });

// Llamada a la API de Python; si falla, lo dice y relanza el error.
async function llamar(fn, ...args) {
  try {
    return await api()[fn](...args);
  } catch (e) {
    const msg = (e && (e.message || e.toString())) || "error desconocido";
    estado(`Error: ${msg}`);
    await avisar("Algo ha fallado", msg);
    throw e;
  }
}

// Ejecuta fn cuando esten la pagina entera y la API: pywebview la inyecta y
// avisa con 'pywebviewready', que puede llegar antes o despues de DOMContentLoaded.
function cuandoListo(fn) {
  const iniciar = () => {
    if (window.pywebview?.api && Object.keys(window.pywebview.api).length) fn();
    else window.addEventListener("pywebviewready", fn, { once: true });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", iniciar);
  else iniciar();
}

// Tema: "sistema" (el del SO), "claro" u "oscuro". El CSS mira data-tema; en
// "sistema" se añade .sistema-oscuro segun prefers-color-scheme (y se sigue
// el cambio en caliente).
let temaMQ = null;
function aplicarTema(tema) {
  const raiz = document.documentElement;
  raiz.dataset.tema = ["claro", "oscuro"].includes(tema) ? tema : "sistema";
  temaMQ ??= matchMedia("(prefers-color-scheme: dark)");
  const pintar = () => raiz.classList.toggle("sistema-oscuro", raiz.dataset.tema === "sistema" && temaMQ.matches);
  temaMQ.onchange = pintar;
  pintar();
}

// El logo de la app (reloj con check) dibujado a mano, sin innerHTML.
function iconoApp() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 64 64");
  svg.setAttribute("class", "icono-app");
  svg.setAttribute("aria-hidden", "true");
  const pieza = (tag, attrs) => {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    svg.append(n);
  };
  pieza("rect", { width: "64", height: "64", rx: "14", fill: "#0b66c3" });
  pieza("circle", { cx: "32", cy: "32", r: "20", fill: "#fff" });
  pieza("path", { d: "M23 33l7 7 13-15", fill: "none", stroke: "#248a46", "stroke-width": "5",
                  "stroke-linecap": "round", "stroke-linejoin": "round" });
  return svg;
}

// PIN de acceso: si esta activo y la app sigue bloqueada, una pantalla que
// lo tapa todo hasta acertarlo. Devuelve true al desbloquear y false si se
// borro la configuracion por haberlo olvidado (hay que ir al asistente).
// Python no da datos hasta entonces (Api._exigir_desbloqueo).
async function desbloquear() {
  const e = await llamar("pin_estado");
  if (!e.activo || e.desbloqueada) return true;
  aplicarTema(e.tema);                 // la pantalla del PIN sale antes que todo lo demas
  return new Promise((resolver) => {
    const pin = el("input", { type: "password", inputmode: "numeric", autocomplete: "off",
                              maxlength: "8", "aria-label": "PIN", class: "pin-campo" });
    const msg = el("p", { class: "pin-msg", role: "alert" });
    const entrar = el("button", { class: "primario", type: "submit", text: "Entrar" });
    const olvido = el("button", { type: "button", class: "enlace", text: "He olvidado el PIN" });
    const icono = iconoApp();
    const capa = el("div", { class: "bloqueo" },
      el("form", { class: "bloqueo-caja" },
        e.logo ? el("img", { class: "bloqueo-ugr", src: e.logo, alt: "Universidad de Granada" }) : null,
        el("div", { class: "marca" }, icono,
          el("h1", {}, "Ficha", el("b", { text: "CSIRC" }))),
        el("p", { class: "tenue", text: "Escribe tu PIN para entrar." }),
        pin, msg, entrar, olvido,
        e.version ? el("p", { class: "tenue pequeno bloqueo-version", text: `Versión ${e.version}` }) : null));
    const form = capa.firstChild;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!pin.value.trim()) { pin.focus(); return; }
      entrar.disabled = true;
      const r = await llamar("pin_comprobar", pin.value).catch(() => ({ error: "" }));
      if (r.ok) { capa.remove(); resolver(true); return; }
      msg.textContent = r.error || "";
      pin.value = "";
      pin.focus();
      if (r.espera) setTimeout(() => { entrar.disabled = false; }, r.espera * 1000);
      else entrar.disabled = false;
    });
    olvido.addEventListener("click", async () => {
      if (!(await preguntar("He olvidado el PIN",
          "Sin el PIN no se puede entrar. Si sigues, se borra la configuración de FichaCSIRC "
          + "en este equipo (API key, favoritas, plantillas, permisos, festivos y el aviso "
          + "diario) y empezarás de cero con el asistente.\n\n"
          + "Tus horas en ProyectosTIC no se tocan.\n\n¿Borrar la configuración?",
          { si: "Borrar y empezar de cero", no: "Cancelar" }))) { pin.focus(); return; }
      const r = await llamar("pin_olvidado");
      if (r.error) { msg.textContent = r.error; return; }
      capa.remove();
      resolver(false);
    });
    document.body.append(capa);
    pin.focus();
  });
}

// Sin el menu contextual del navegador (no es una web), salvo en los campos.
document.addEventListener("contextmenu", (e) => {
  if (!["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) e.preventDefault();
});
