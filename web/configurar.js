/* FichaCSIRC - asistente de configuracion (equivale a configurar_gui.py).
 *
 * Pasos: bienvenida, conexion, jornada, tareas favoritas y resumen. Lo valida y
 * lo guarda Python (Api.cfg_*): aqui solo se pinta y se recogen los datos.
 * La API key NO llega a esta pagina: si el campo se deja vacio se conserva la
 * guardada. Se abre solo la primera vez (sin config.json) o desde Herramientas.
 */
"use strict";

const W = {
  ini: null,
  paso: 0,
  d: {},                 // datos que se van rellenando
  probada: null,         // "url|key" de la ultima conexion correcta
  proyectos: null,
  tareas: [],
};

const PASOS = [
  { titulo: "Bienvenida", pintar: pBienvenida },
  { titulo: "Conexión", pintar: pConexion, validar: vConexion },
  { titulo: "Jornada", pintar: pJornada, validar: vJornada },
  { titulo: "Tareas", pintar: pTareas },
  { titulo: "PIN", pintar: pPin, validar: vPin },
  { titulo: "Resumen", pintar: pResumen },
];

const caja = () => $("contenido");
// append() de DOM escribe "null" si le llega un null (salia "nullnull" en la
// bienvenida al abrir el asistente desde Herramientas): se filtran.
const poner = (...nodos) => caja().append(...nodos.filter((n) => n !== null && n !== undefined && n !== false));
// Titulo de paso con la etiqueta "Solo en este equipo": todo lo del asistente
// se guarda en tu FichaCSIRC; nada cambia en ProyectosTic.
const tituloLocal = (texto) => el("h2", { class: "titulo-local" }, texto,
  el("span", { class: "chip-local", title: "Se guarda en tu FichaCSIRC; no cambia nada en ProyectosTIC",
               text: "🖥 Solo en este equipo" }));
const fila = (etiqueta, control, ayuda) => el("div", { class: "campo-asistente" },
  el("label", { text: etiqueta }), control, ayuda ? el("span", { class: "tenue", text: ayuda }) : null);
function entrada(valor, props = {}) {
  const i = el("input", props);
  i.value = valor ?? "";
  return i;
}

// ------------------------------------------------------------------ pasos

function pBienvenida() {
  poner(
    el("h2", { text: "Bienvenido al asistente de FichaCSIRC" }),
    el("p", { text: "Te guiará para configurar el registro de horas en OpenProject (ProyectosTic):" }),
    el("ul", {},
      el("li", { text: "la dirección y tu clave de acceso (API key);" }),
      el("li", { text: "tu jornada (horas normales, desayuno y verano);" }),
      el("li", { text: "tus tareas favoritas y la actividad por defecto." })),
    el("p", { class: "nota-local" }, "🖥 ", el("b", { text: "Todo esto se guarda solo en este equipo" }),
      " (en tu FichaCSIRC). No cambia nada en ProyectosTIC/OpenProject: allí solo llegan las horas que "
      + "imputes después.", W.ini.ruta_config ? el("span", { class: "tenue", text: ` Carpeta: ${W.ini.ruta_config}` }) : null),
    W.ini.primera_vez ? el("p", { class: "tenue", text: "Es la primera vez que abres FichaCSIRC: hace falta "
      + "configurarlo antes de registrar horas." }) : null,
    W.ini.aviso ? el("p", { class: "nota ambar", text: `Tu configuración no se pudo leer (${W.ini.aviso}). `
      + "Al terminar el asistente se guardará una nueva." }) : null,
    W.ini.experimento ? el("p", { class: "nota tenue", text: "Prototipo: se guarda en la configuración del "
      + "experimento, no en la de tu FichaCSIRC normal." }) : null,
    el("p", { text: "Pulsa «Siguiente» para empezar." }));
}

function pConexion() {
  const url = entrada(W.d.url, { class: "ancho", id: "c-url" });
  const key = entrada(W.d.key, { type: "password", class: "ancho", id: "c-key",
    placeholder: W.ini.hay_key ? "(guardada; escríbela solo para cambiarla)" : "" });
  const msg = el("p", { id: "c-msg", class: "nota" });
  const guardar = () => { W.d.url = url.value.trim(); W.d.key = key.value.trim(); };
  url.addEventListener("input", guardar);
  key.addEventListener("input", guardar);
  poner(
    tituloLocal("Conexión con ProyectosTic"),
    fila("URL de OpenProject", url),
    fila("API key", key, "Se saca en: avatar (arriba a la derecha) › Mi cuenta › Tokens de acceso › API"),
    el("p", { class: "tenue pequeno", text: "La API key se guarda solo en este equipo; «Probar conexión» "
      + "solo lee de ProyectosTIC, no cambia nada." }),
    el("button", { text: "Probar conexión", onclick: () => probar(msg) }), msg);
  url.focus();
}

async function probar(msg) {
  msg.textContent = "Probando…";
  msg.className = "nota tenue";
  // lo que se prueba es lo que habia al pulsar: si se corrige la URL o la
  // clave mientras tanto, eso nuevo queda sin probar
  const { url, key } = W.d;
  const r = await llamar("cfg_probar", url, key);
  if (r.error) {
    msg.textContent = r.error;
    msg.className = "nota rojo";
    return false;
  }
  W.probada = `${url}|${key}`;
  W.proyectos = null;                       // con otra cuenta, otros proyectos
  msg.textContent = `Conexión correcta. Hola, ${r.nombre}.`;
  msg.className = "nota verde";
  return true;
}

async function vConexion() {
  if (!W.d.url || (!W.d.key && !W.ini.hay_key)) {
    await avisar("Faltan datos", "Escribe la URL y la API key.");
    return false;
  }
  // si se corrige la URL o la clave mientras se prueba, se prueba otra vez
  // lo nuevo: no se avanza con unos datos que nadie ha probado
  for (;;) {
    const datos = `${W.d.url}|${W.d.key}`;
    if (W.probada === datos) return true;
    const bien = await probar($("c-msg"));
    if (datos !== `${W.d.url}|${W.d.key}`) continue;
    if (bien) return true;
    break;
  }
  return preguntar("Sin conexión", `${$("c-msg").textContent}\n\n¿Continuar de todas formas?`);
}

function pJornada() {
  const d = W.d;
  const jor = entrada(d.jornada, { class: "horas", inputmode: "decimal" });
  const tdes = el("input", { type: "checkbox", checked: d.desayuno_si });
  const des = entrada(d.desayuno, { class: "horas", inputmode: "decimal" });
  const vivo = el("p", { class: "nota azul" });
  const tver = el("input", { type: "checkbox", checked: d.verano_si });
  const ver = entrada(d.verano, { class: "horas", inputmode: "decimal" });
  const vini = entrada(d.verano_inicio, { class: "horas", placeholder: "DD/MM" });
  const vfin = entrada(d.verano_fin, { class: "horas", placeholder: "DD/MM" });
  let seq = 0;
  const recalcular = async () => {
    Object.assign(d, { jornada: jor.value, desayuno_si: tdes.checked, desayuno: des.value,
      verano_si: tver.checked, verano: ver.value, verano_inicio: vini.value, verano_fin: vfin.value });
    des.disabled = !tdes.checked;
    for (const c of [ver, vini, vfin]) c.disabled = !tver.checked;
    const mio = ++seq;
    const r = await llamar("cfg_validar_jornada", d);
    if (mio !== seq) return;
    vivo.textContent = r.error || r.texto;
    vivo.className = `nota ${r.error ? "ambar" : "azul"}`;
  };
  for (const c of [jor, des, ver, vini, vfin]) c.addEventListener("input", recalcular);
  for (const c of [tdes, tver]) c.addEventListener("change", recalcular);
  poner(
    tituloLocal("Tu jornada (lunes a viernes)"),
    el("p", { class: "tenue pequeno", text: "Sirve para calcular lo que te falta cada día. No cambia tu "
      + "jornada en ProyectosTIC ni en el portal de personal." }),
    fila("Horas por día", jor, "tu jornada OFICIAL, p. ej. 7"),
    el("label", { class: "check bloque" }, tdes, " Descontar desayuno (no se ficha)"),
    fila("Desayuno (horas)", des, "p. ej. 0,5"),
    vivo,
    el("label", { class: "check bloque separado" }, tver, " Tengo horario de verano distinto"),
    fila("Horas por día (verano)", ver, "puedes poner medias horas, p. ej. 4,5"),
    fila("Inicio del verano", vini, "DD/MM"),
    fila("Fin del verano", vfin, "DD/MM"));
  recalcular();
  jor.focus();
}

async function vJornada() {
  const r = await llamar("cfg_validar_jornada", W.d);
  if (r.error) { await avisar("Revisa la jornada", r.error); return false; }
  return true;
}

function pTareas() {
  const proy = el("select", {}, el("option", { value: "", text: "Cargando proyectos…" }));
  const tareas = el("select", { multiple: true, size: "10", class: "lista" });
  const favs = el("select", { size: "10", class: "lista" });
  const msg = el("p", { class: "nota tenue" });
  const act = el("select", {}, ...W.ini.actividades.map((a) => el("option", { value: a, text: a })));
  act.value = W.d.actividad;
  act.addEventListener("change", () => { W.d.actividad = act.value; });
  const pintarFavs = () => {
    favs.replaceChildren(...W.d.favoritos.map((f, i) => el("option", { value: String(i), text: `${f.id} - ${f.nombre}` })));
  };
  const pintarTareas = () => {
    tareas.replaceChildren(...W.tareas.map((t, i) => el("option", { value: String(i), text: `${t.id} - ${t.nombre}` })));
  };
  let seq = 0;
  const cargarTareas = async () => {
    if (!proy.value) return;
    msg.textContent = "Cargando tareas…";
    // si se cambia de proyecto antes de que llegue, la lista que vale es la del ultimo
    const mio = ++seq;
    const r = await llamar("cfg_tareas", W.d.url, W.d.key, proy.value);
    if (mio !== seq) return;
    if (r.error) { msg.textContent = r.error; W.tareas = []; pintarTareas(); return; }
    W.tareas = r.tareas;
    pintarTareas();
    msg.textContent = `${W.tareas.length} tareas. Marca las que uses (Ctrl o Mayús: varias).`;
  };
  proy.addEventListener("change", cargarTareas);
  tareas.addEventListener("dblclick", () => anadirFavs());
  const anadirFavs = () => {
    const ids = new Set(W.d.favoritos.map((f) => String(f.id)));
    for (const o of tareas.selectedOptions) {
      const t = W.tareas[Number(o.value)];
      if (!ids.has(String(t.id))) { W.d.favoritos.push({ id: t.id, nombre: t.nombre }); ids.add(String(t.id)); }
    }
    pintarFavs();
  };
  poner(
    tituloLocal("Tareas favoritas y actividad"),
    el("p", { class: "tenue pequeno", text: "Tus favoritas son un atajo en tu FichaCSIRC: no te apuntan "
      + "ni te quitan de ninguna tarea en ProyectosTIC." }),
    fila("Proyecto", proy),
    el("div", { class: "dos-listas" },
      el("div", {}, el("h4", { text: "Tareas del proyecto" }), tareas,
        el("button", { text: "Añadir marcadas a favoritas »", onclick: anadirFavs })),
      el("div", {}, el("h4", { text: "Favoritas" }), favs,
        el("button", { text: "Quitar seleccionada", onclick: () => {
          if (favs.selectedIndex >= 0) { W.d.favoritos.splice(favs.selectedIndex, 1); pintarFavs(); }
        } }))),
    msg,
    fila("Actividad por defecto", act));
  pintarFavs();
  (async () => {
    if (!W.proyectos) {
      const r = await llamar("cfg_proyectos", W.d.url, W.d.key);
      if (r.error) { msg.textContent = r.error; proy.replaceChildren(el("option", { value: "", text: "—" })); return; }
      W.proyectos = r.proyectos;
    }
    proy.replaceChildren(el("option", { value: "", text: "— elige un proyecto —" }),
      ...W.proyectos.map((p) => el("option", { value: String(p.id), text: `${p.id} - ${p.nombre}` })));
    msg.textContent = `${W.proyectos.length} proyectos. Elige uno para ver sus tareas.`;
  })();
}

// PIN de acceso, opcional. Si ya hay uno, aqui solo se dice donde cambiarlo:
// el asistente no lo pisa.
function pPin() {
  if (W.ini.hay_pin) {
    poner(tituloLocal("PIN de acceso"),
      el("p", { text: "Ya tienes un PIN de acceso: FichaCSIRC lo pide al abrirse." }),
      el("p", { class: "tenue", text: "Para cambiarlo o quitarlo: Herramientas → PIN de acceso." }));
    return;
  }
  const si = el("input", { type: "checkbox", id: "p-si" });
  si.checked = !!W.d.pin_si;
  const campo = (valor, etiqueta) => entrada(valor, { type: "password", inputmode: "numeric", maxlength: "8",
                                                      autocomplete: "off", "aria-label": etiqueta });
  const pin = campo(W.d.pin, "PIN"), pin2 = campo(W.d.pin2, "Repite el PIN");
  const campos = el("div", {}, fila("PIN (4 a 8 cifras)", pin), fila("Repítelo", pin2));
  const guardar = () => { W.d.pin_si = si.checked; W.d.pin = pin.value.trim(); W.d.pin2 = pin2.value.trim(); };
  const pintar = () => { campos.hidden = !si.checked; guardar(); };
  si.onchange = () => { pintar(); if (si.checked) pin.focus(); };
  pin.oninput = pin2.oninput = guardar;
  poner(
    tituloLocal("PIN de acceso (opcional)"),
    el("p", { text: "Si compartes el equipo, FichaCSIRC puede pedir un PIN cada vez que se abre." }),
    el("label", { class: "check" }, si, " Pedir un PIN al abrir FichaCSIRC"),
    campos,
    el("p", { class: "tenue", text: "Si lo olvidas, habrá que borrar la configuración de este equipo y "
      + "volver a pasar por este asistente. Tus horas en ProyectosTIC no se pierden. "
      + "Puedes activarlo, cambiarlo o quitarlo cuando quieras en Herramientas → PIN de acceso." }));
  pintar();
}

async function vPin() {
  if (W.ini.hay_pin || !W.d.pin_si) return true;
  if (!/^\d{4,8}$/.test(W.d.pin || "")) { await avisar("PIN de acceso", "El PIN debe tener entre 4 y 8 cifras."); return false; }
  if (W.d.pin !== W.d.pin2) { await avisar("PIN de acceso", "Los dos PIN no coinciden."); return false; }
  return true;
}

function pResumen() {
  const d = W.d;
  const lineas = [
    ["OpenProject", d.url],
    ["API key", d.key ? "nueva (se guardará)" : (W.ini.hay_key ? "la guardada" : "—")],
    ["Jornada", `${d.jornada} h/día${d.desayuno_si ? ` (fichas ${(parseFloat(String(d.jornada).replace(",", ".")) - parseFloat(String(d.desayuno).replace(",", "."))).toString().replace(".", ",")} h: ${d.desayuno} h de desayuno)` : ""}`],
    ["Horario de verano", d.verano_si ? `${d.verano} h/día, del ${d.verano_inicio} al ${d.verano_fin}` : "No"],
    ["Actividad por defecto", d.actividad],
    ["Tareas favoritas", String(d.favoritos.length)],
    ["PIN de acceso", W.ini.hay_pin ? "el que ya tienes" : (d.pin_si ? "sí (se pedirá al abrir)" : "no")],
  ];
  const MAX = 10;   // no alargar el resumen sin fin si hay muchas favoritas
  // Instalacion nueva: el aviso diario viene marcado, a las 14:00 (se programa
  // al finalizar; luego se cambia o se quita con la campana de la ventana).
  const conAviso = !!(W.ini.primera_vez && W.ini.aviso_soportado);
  if (conAviso && d.aviso_si === undefined) d.aviso_si = true;
  const siAviso = el("input", { type: "checkbox", id: "r-aviso" });
  siAviso.checked = !!d.aviso_si;
  siAviso.onchange = () => { d.aviso_si = siAviso.checked; };
  poner(
    el("h2", { text: "Resumen" }),
    el("table", { class: "tabla-dlg" }, el("tbody", {},
      ...lineas.map(([k, v]) => el("tr", {}, el("td", { class: "tenue", text: k }), el("td", { text: v }))))),
    el("ul", { class: "favs-resumen" },
      ...d.favoritos.slice(0, MAX).map((f) => el("li", { text: `${f.id}  ${f.nombre}` })),
      d.favoritos.length > MAX ? el("li", { class: "tenue", text: `… y ${d.favoritos.length - MAX} más` }) : null),
    conAviso ? el("label", { class: "check bloque" }, siAviso,
      " 🔔 Avisarme los días laborables a las 14:00 si me faltan horas por fichar") : null,
    conAviso ? el("p", { class: "tenue pequeno", text: "La hora se cambia, o el aviso se quita, con la campana de la ventana principal." }) : null,
    el("p", { class: "nota-local" }, "🖥 Se guardará ", el("b", { text: "solo en este equipo" }),
      W.ini.ruta_config ? ` (${W.ini.ruta_config})` : "", ". ProyectosTIC no cambia."),
    el("p", { class: "tenue", text: "Pulsa «Finalizar» para guardar." }));
}

// ------------------------------------------------------------------ navegacion

function mostrar() {
  caja().replaceChildren();
  PASOS[W.paso].pintar();
  $("pasos").replaceChildren(...PASOS.map((p, i) => el("li", {
    class: i === W.paso ? "actual" : (i < W.paso ? "hecho" : ""), text: p.titulo })));
  $("paso-n").textContent = `Paso ${W.paso + 1} de ${PASOS.length}`;
  const ultimo = W.paso === PASOS.length - 1;
  $("b-atras").disabled = W.paso === 0;
  $("b-siguiente").hidden = ultimo;
  $("b-finalizar").hidden = !ultimo;
}

// Una sola validacion a la vez: con doble clic (o doble Intro) en «Siguiente»
// se validaba dos veces el mismo paso y se avanzaban dos, saltandose uno.
let avanzando = false;
async function siguiente() {
  if (avanzando) return;
  const paso = W.paso;
  const v = PASOS[paso].validar;
  avanzando = true;
  $("b-siguiente").disabled = true;
  try {
    if (v && !(await v())) return;
  } finally {
    avanzando = false;
    $("b-siguiente").disabled = false;
  }
  if (W.paso === paso && W.paso < PASOS.length - 1) { W.paso++; mostrar(); }
}

async function finalizar() {
  if ($("b-finalizar").disabled) return;   // el Intro llega aqui sin pasar por el boton
  $("b-finalizar").disabled = true;
  try {
    const r = await llamar("cfg_guardar", W.d);
    if (r.error) { await avisar("No se pudo guardar", r.error); return; }
    // el aviso diario (casilla del resumen): se programa ya. Si no se puede,
    // en silencio: lo ofrecera la campana de la ventana principal.
    if (W.d.aviso_si !== undefined) {
      try {
        if (W.d.aviso_si) await api().recordatorio_activar("14:00");
        else await api().recordatorio_ofrecido();
      } catch (_e) { /* nada */ }
    }
    if (W.ini.primera_vez) await avisar("Configuración guardada", "Listo. Ya puedes registrar horas.");
    location.href = "index.html";
  } finally {
    $("b-finalizar").disabled = false;
  }
}

async function cancelar() {
  if (!(await preguntar("Cancelar", "¿Cerrar el asistente sin guardar la configuración?"))) return;
  if (W.ini.primera_vez) await llamar("cerrar");     // sin config no hay a donde volver
  else location.href = "index.html";
}

async function arrancarAsistente() {
  // "FichaCSIRC - Configurar" abre el asistente directamente: con PIN, tambien
  // hay que escribirlo (si no, cualquiera cambiaria la config o el PIN).
  await desbloquear();
  const ini = W.ini = await llamar("cfg_cargar");
  aplicarTema(ini.tema);
  if (ini.logo) { $("logo").src = ini.logo; $("logo").hidden = false; }
  document.querySelector(".etiqueta-prototipo").hidden = !ini.experimento;
  W.d = { url: ini.url, key: "", jornada: ini.jornada, desayuno_si: ini.desayuno_si,
          desayuno: ini.desayuno, verano_si: ini.verano_si, verano: ini.verano,
          verano_inicio: ini.verano_inicio, verano_fin: ini.verano_fin,
          actividad: ini.actividad, favoritos: ini.favoritos };
  mostrar();
}

$("b-atras").onclick = () => { if (W.paso > 0) { W.paso--; mostrar(); } };
$("b-siguiente").onclick = siguiente;
$("b-finalizar").onclick = finalizar;
$("b-cancelar").onclick = cancelar;
document.addEventListener("keydown", (e) => {
  if (!$("modal").hidden) return;
  if (e.key === "Enter" && !e.repeat && e.target.tagName === "INPUT") {
    e.preventDefault();
    if (!$("b-siguiente").hidden) siguiente(); else finalizar();
  }
});

cuandoListo(arrancarAsistente);
