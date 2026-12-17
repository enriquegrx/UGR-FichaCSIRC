#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
registrar_web.py - FichaCSIRC (desde 3.0): ventana con interfaz HTML (pywebview).

Sustituye a registrar_gui.py + configurar_gui.py (Tkinter), que siguen en el
repo pero ya no se empaquetan. La pantalla es HTML/CSS/JS (carpeta web/) y toda
la logica sigue en Python: el motor (rellenar_horas, destinos) se usa tal cual
y la clase Api es lo unico que ve el JavaScript (window.pywebview.api).

Hace TODO lo de la app Tkinter, incluido el asistente de configuracion (que se
abre solo si no hay config), el aviso diario (--recordatorio) y las
actualizaciones. Mientras EXPERIMENTO sea True:
  - Usa su PROPIA configuracion (FichaCSIRC-experimento), copiada de la real la
    primera vez: lo que se toque en local no afecta a la app de produccion. Los
    apuntes SI van a ProyectosTic (es la misma cuenta).
  - Comprueba si hay version nueva pero NO la instala (instalaria la de
    produccion encima).
  - No programa ni repara el aviso diario: es la MISMA tarea programada que usa
    la app de verdad y la secuestraria.
Pasar a produccion = EXPERIMENTO = False (y empaquetarla en lugar de la Tkinter).

Ejecuta:  python registrar_web.py      (necesita: pip install pywebview)
          python registrar_web.py --recordatorio   (solo el aviso de fichaje)
          python registrar_web.py --configurar     (abre el asistente)
"""

import os
import csv
import sys
import importlib
import threading
import shutil
import base64
import json
import math
import hashlib
import hmac
import secrets
import socket
import calendar
import collections
import subprocess
import webbrowser
import datetime as dt


# Interruptor del experimento (ver docstring). False = comportarse como la app
# de produccion: config real, instalar actualizaciones, programar el aviso.
# Para volver a probar algo arriesgado sin tocar la config real: True.
EXPERIMENTO = False


# ---------------- configuracion aislada (ANTES de importar el motor) ----------------

def _carpeta_config(nombre):
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~/Library/Application Support"), nombre)
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), nombre)
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                        nombre)


def preparar_config_experimento():
    """Apunta el motor a una config propia del experimento. La primera vez copia
    la real (la de la app instalada o, si no, la de la carpeta del codigo)."""
    if os.environ.get("FICHACSIRC_CONFIG"):
        return os.environ["FICHACSIRC_CONFIG"]
    destino = os.path.join(_carpeta_config("FichaCSIRC-experimento"), "config.json")
    if not os.path.exists(destino):
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        for origen in (os.path.join(_carpeta_config("FichaCSIRC"), "config.json"),
                       os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "config.json")):
            if os.path.exists(origen):
                shutil.copyfile(origen, destino)
                break
    os.environ["FICHACSIRC_CONFIG"] = destino
    return destino


if __name__ == "__main__" and EXPERIMENTO:
    preparar_config_experimento()

import configurar as ccore      # noqa: E402  (asistente: no necesita config.json)

core = destinos = None
ERROR_ARRANQUE = ""


def _cargar_motor():
    """Importa el motor o, si ya estaba, lo RECARGA (tras guardar el asistente:
    BASE_URL, API_KEY, jornada, favoritas... se leen al importarse). Devuelve
    True si hay motor; si no hay config.json deja el motivo en ERROR_ARRANQUE.
    La recarga muta el mismo objeto modulo, asi que quien ya lo tenia importado
    (destinos, recordatorio) ve los valores nuevos."""
    global core, destinos, ERROR_ARRANQUE
    try:
        if core is None:
            import rellenar_horas as _core
            import destinos as _destinos
            core, destinos = _core, _destinos
        else:
            importlib.reload(core)
            importlib.reload(destinos)
    except SystemExit as e:            # sin config.json: el motor hace sys.exit
        core = destinos = None
        ERROR_ARRANQUE = str(e)
        return False
    ERROR_ARRANQUE = ""
    return True


RECUPERADA = ""     # fecha de la copia de la que se recupero la config al arrancar


def _recuperar_config():
    """config.json sin URL/API key (o roto) y una copia buena: se recupera sola
    ANTES de cargar el motor (si no, la app abre con todo "sin conexion")."""
    global RECUPERADA
    try:
        nombre = ccore.recuperar_si_hace_falta()
    except Exception:
        return
    if nombre:
        import copias
        f = copias._fecha(nombre)
        RECUPERADA = f.strftime("%d/%m/%Y a las %H:%M") if f else nombre


_recuperar_config()
_cargar_motor()
if RECUPERADA and core is not None:
    core.LOG.warning("config.json sin conexion: recuperada de la copia del %s", RECUPERADA)


def _recurso(*partes):
    base = getattr(sys, "_MEIPASS", "") or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, *partes)


# ---------------- estado de un dia (lo que pinta cada tarjeta) ----------------

def _horas(h):
    """6.5 -> '6,5h': como se escribe en España. Toda cifra de horas que pinta la
    interfaz pasa por aqui (core._fmt da punto, y mezclar '6.5h' en una fila con
    '6,5 h' en su cabecera quedaba incoherente)."""
    return core._fmt(h).replace(".", ",")


def actividades_de_permiso():
    """Nombres (en minusculas) de las actividades enlazadas a algun permiso."""
    return {core.actividad_de_permiso(t["id"]).lower()
            for t in core.permisos_tipos()} - {""}


def _sin_tildes(texto):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(texto or "").lower())
                   if unicodedata.category(c) != "Mn")


def _dia_corto(iso):
    """'martes 10/11' para los textos de Deshacer."""
    try:
        d = dt.date.fromisoformat(iso)
        return f"{core.DIAS_ES[d.weekday()].lower()} {d.strftime('%d/%m')}"
    except (ValueError, IndexError, TypeError):
        return str(iso)


def repartir(falta, pesos):
    """Reparte 'falta' horas segun 'pesos' (p. ej. [70, 30]) a cuartos de
    hora; lo que deje el redondeo va a la ultima, para que sume justo lo que
    falta. 7h a 70/30 -> [5, 2]."""
    total = sum(pesos)
    out, resto = [], round(falta, 2)
    for i, p in enumerate(pesos):
        if i == len(pesos) - 1:
            h = resto
        else:
            h = min(resto, int(falta * p / total * 4 + 0.5) / 4)
        h = round(max(h, 0.0), 2)
        out.append(h)
        resto = round(resto - h, 2)
    return out


MAX_COMENTARIOS = 8
DIAS_COMENTARIOS = 365


def comentarios_por_tarea(apuntes, guardia="", maximo=MAX_COMENTARIOS):
    """{wp_id: [comentarios]}: los ultimos comentarios distintos usados con cada
    tarea, el mas reciente primero (el desplegable del campo Comentario). No
    cuentan los vacios ni el de guardia, y dos que solo se diferencian en
    mayusculas, tildes o espacios son el mismo."""
    limpio = lambda s: " ".join(str(s or "").split())
    guardia = limpio(guardia)
    out, vistos = {}, set()
    # estable: a igual fecha, en el orden en que llegaron
    for a in sorted(apuntes, key=lambda a: str(a.get("fecha") or ""), reverse=True):
        wp, com = str(a.get("wp_id") or ""), limpio(a.get("comentario"))
        if not wp or not com or com == guardia:
            continue
        lista = out.setdefault(wp, [])
        clave = (wp, _sin_tildes(com))
        if len(lista) >= maximo or clave in vistos:
            continue
        vistos.add(clave)
        lista.append(com)
    return out


def texto_fichar_hoy(r, tarea):
    """Lo que dice el aviso tras "Completar hoy con ..." desde la bandeja."""
    if r.get("error"):
        return f"No se pudo fichar: {r['error']}"
    if r.get("creados"):
        return f"Hoy: {r['horas']} en «{tarea}». Para quitarlo, Deshacer en FichaCSIRC."
    if r.get("errores"):
        return f"No se pudo fichar: {r.get('ultimo') or 'error'}"
    return "Hoy no falta nada por fichar."


def horas_dia(apuntes):
    """Lo registrado en un dia, a centesimas como lo pinta la tarjeta.
    ProyectosTIC guarda minutos: 5,17 h vuelven como 5,1667 y, sin redondear,
    un dia con un permiso de 1:20 quedaba para siempre "falta 0h"."""
    return round(sum(a.get("horas") or 0 for a in (apuntes or [])), 2)


def _horas_permiso_pt(apuntes, acts_permiso):
    """Horas de un dia imputadas con una actividad de permiso."""
    return sum(a.get("horas") or 0 for a in (apuntes or [])
               if str(a.get("actividad") or "").strip().lower() in acts_permiso)


def _dia_permiso_pt(h_permiso_pt):
    """Un dia entero de permiso imputado: ni falta ni sobra, tambien en verano."""
    return bool(h_permiso_pt) and h_permiso_pt >= core.horas_dia_permiso() - 0.01


def objetivo_dia(d, apuntes, acts_permiso=None):
    """Objetivo del dia contando los permisos IMPUTADOS como actividad.

    Un permiso imputado va en jornada OFICIAL, la del portal: con 2 h de
    asuntos propios se trabajan 5 h, no 4,5 (5 + 2 = 7, la oficial), aunque un
    dia normal se fichen 6,5 porque el desayuno no se imputa. Asi que, si ese
    dia hay horas de una actividad de permiso, el objetivo suma el desayuno.
    (El desayuno es de la jornada de invierno; en verano no se toca.)

    Un dia ENTERO de permiso imputado (horas de actividad de permiso >= la
    jornada oficial) tiene de objetivo lo registrado (como minimo el de
    siempre): asi la tarjeta, Por completar, las estadisticas y los totales lo
    cuentan igual, sin falta ni exceso (en verano, 7 h de asuntos propios no
    son "2 h de mas")."""
    obj = core.objetivo_de(d)
    if not obj or not apuntes:
        return obj
    if acts_permiso is None:
        acts_permiso = actividades_de_permiso()
    if _dia_permiso_pt(_horas_permiso_pt(apuntes, acts_permiso)):
        return max(obj, horas_dia(apuntes))
    if core.es_verano(d):
        return obj
    if any(str(a.get("actividad") or "").strip().lower() in acts_permiso for a in apuntes):
        return round(obj + core.desayuno(), 2)
    return obj


def ordenar_favoritas(favoritas, ids):
    """Las favoritas en el orden de 'ids' (numeros de tarea). Las que 'ids' no
    nombra se quedan detras, como estaban; lo que no es favorita o viene
    repetido no cuenta. Ni añade ni quita ninguna."""
    por_id = {}
    for f in favoritas:
        por_id.setdefault(str(f["id"]), f)
    if not isinstance(ids, (list, tuple)):
        ids = []
    vistas, out = set(), []
    for i in ids:
        k = str(i).strip().lstrip("#")
        if k in por_id and k not in vistas:
            vistas.add(k)
            out.append(por_id[k])
    return out + [f for f in favoritas if str(f["id"]) not in vistas]


def emparejar_copia(origenes, destinos, laborable):
    """Que dia copiado va a cual (los dos, por fecha): [(origen, destino)].
    Con varios destinos, el primero al primero y, si sobran destinos, se repite
    el patron; si faltan, solo los primeros. Con UN destino y varios copiados,
    a partir de ese dia en los laborables siguientes (ese dia cuenta siempre:
    lo ha elegido la persona). Un dia nunca va sobre si mismo: ese par se salta."""
    o, d = sorted(set(origenes)), sorted(set(destinos))
    if not o or not d:
        return []
    if len(d) == 1 and len(o) > 1:
        dia = dt.date.fromisoformat(d[0])
        # con tope: un año entero de vacaciones no deja esto dando vueltas
        for _ in range(366):
            if len(d) >= len(o):
                break
            dia += dt.timedelta(days=1)
            if laborable(dia):
                d.append(dia.isoformat())
    return [(o[i % len(o)], x) for i, x in enumerate(d) if o[i % len(o)] != x]


def estado_dia(d, apuntes, hoy=None, acts_permiso=None):
    """Lo que necesita la tarjeta de un dia. Misma logica que
    registrar_gui._pintar_semana, pero devuelta como datos: el HTML no decide
    nada, solo pinta segun 'estado'.

    Un dia cubierto por un permiso IMPUTADO como actividad (p. ej. 7 h de
    "Asuntos propios") es un dia de permiso completo, no "7h · +0,5h": el
    permiso vale la jornada oficial y el objetivo es la fichada."""
    hoy = hoy or dt.date.today()
    iso = d.isoformat()
    if acts_permiso is None:
        acts_permiso = actividades_de_permiso()
    obj = objetivo_dia(d, apuntes, acts_permiso)
    nolab = core.es_no_laborable(iso)
    reg = horas_dia(apuntes)
    h_permiso = 0 if nolab else core.horas_permiso(iso)
    h_permiso_pt = _horas_permiso_pt(apuntes, acts_permiso)
    dia_permiso_pt = _dia_permiso_pt(h_permiso_pt)
    # Guardia, teletrabajo y permiso IMPUTADOS en ProyectosTic (no solo
    # marcados aqui): su tarea elegida en Herramientas > Permisos; la guardia,
    # tambien por el comentario de guardia; el permiso, tambien por actividad.
    elegidas = core.config_valor("tareas_local") or {}
    wp_de = lambda m: str((elegidas.get(m) or {}).get("id") or "")
    en_tarea = lambda m, a: bool(wp_de(m)) and str(a.get("wp_id") or "") == wp_de(m)
    com_guardia = core.comentario_guardia() or ""
    guardia_pt = any(en_tarea("guardia", a) or (com_guardia and (a.get("comentario") or "").strip() == com_guardia)
                     for a in (apuntes or []))
    tele_pt = any(en_tarea("teletrabajo", a) for a in (apuntes or []))
    h_permiso_pt_tarea = h_permiso_pt + sum(
        a["horas"] for a in (apuntes or []) if en_tarea("permiso", a)
        and str(a.get("actividad") or "").strip().lower() not in acts_permiso)
    if nolab:
        estado = "vacaciones" if core.es_vacaciones(iso) else "nolab"
        frac = 1.0
        texto = core.motivo_no_laborable(iso).capitalize()
        if reg:
            texto = f"{_horas(reg)} · {texto}"
    elif apuntes is None:
        estado, frac, texto = "error", 0.0, "sin conexión"
    elif (h_permiso and obj == 0) or dia_permiso_pt:
        estado, frac, texto = "permiso", 1.0, "Permiso (día completo)"
        if reg:
            texto = f"{_horas(reg)} · {texto}"
    elif reg > obj + 0.001:
        # Pasarse no es un error: azul y "+0,5h", no rojo y "te pasas".
        estado, frac = "pasado", 1.0
        texto = f"{_horas(reg)} / {_horas(obj)} · +{_horas(reg - obj)}"
    elif reg >= obj - 0.001 and reg > 0:
        estado, frac = "completo", 1.0
        texto = f"{_horas(reg)} / {_horas(obj)}  ✔"
    elif reg > 0:
        estado, frac = "parcial", (reg / obj if obj else 0.0)
        texto = f"{_horas(reg)} / {_horas(obj)}"
    else:
        estado, frac, texto = "vacio", 0.0, f"0h / {_horas(obj)}"
    return {
        "iso": iso,
        "nombre": core.DIAS_ES[d.weekday()],
        "fecha": d.strftime("%d/%m"),
        "es_hoy": d == hoy,
        "estado": estado,
        "frac": round(max(0.0, min(frac, 1.0)), 3),
        "texto": texto,
        "reg": reg,
        "obj": obj,
        "falta": round(obj - reg, 2) if not (nolab or dia_permiso_pt) else 0.0,
        "exceso": round(reg - obj, 2) if (not (nolab or dia_permiso_pt) and reg > obj) else 0.0,
        "no_laborable": nolab,
        "motivo": core.motivo_no_laborable(iso) if nolab else "",
        "guardia": core.es_guardia(iso),
        "teletrabajo": core.es_teletrabajo(iso),
        "permiso": core.fmt_horas_hhmm(h_permiso) if h_permiso else "",
        # lo mismo, pero imputado en ProyectosTic (etiqueta rellena; la local, con borde)
        "guardia_pt": guardia_pt,
        "teletrabajo_pt": tele_pt,
        "permiso_pt": core.fmt_horas_hhmm(h_permiso_pt_tarea) if h_permiso_pt_tarea else "",
        "permiso_detalle": [
            f"{(core.tipo_permiso(p.get('tipo')) or {}).get('nombre', p.get('tipo'))}: "
            f"{core.fmt_horas_hhmm(p.get('horas') or 0)}" for p in core.permisos_dia(iso)],
        "apuntes": [
            {"id": str(a["id"]), "horas": a["horas"], "horas_txt": _horas(a["horas"]),
             "wp_id": str(a.get("wp_id") or ""), "tarea": a["wp_titulo"],
             "actividad": a["actividad"], "comentario": a["comentario"],
             "destino": a.get("destino", "op")}
            for a in (apuntes or [])],
    }


# ---------------- utilidades del asistente (las mismas reglas que configurar_gui) ----------------

def _num_jornada(txt):
    """'6,5' o '7' -> numero valido de jornada (0-24]; None si no vale."""
    v = ccore.parsear_numero(txt)
    return v if v is not None and 0 < v <= 24 else None


def _fmt_num(v):
    """7 -> '7', 6.5 -> '6,5' (como se escribe en España)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "7"
    return (str(int(f)) if f == int(f) else f"{f:g}").replace(".", ",")


def _fecha_a_lista(txt, defecto):
    """'16/06' -> [6, 16] (mes, dia); el defecto si no es una fecha DD/MM."""
    try:
        p = str(txt).replace("-", "/").split("/")
        d, m = int(p[0]), int(p[1])
        if 1 <= m <= 12 and 1 <= d <= 31:
            return [m, d]
    except (ValueError, IndexError):
        pass
    return defecto


def _lista_a_fecha(lst):
    try:
        return f"{int(lst[1]):02d}/{int(lst[0]):02d}"
    except (TypeError, ValueError, IndexError):
        return "16/06"


URL_NO_SEGURA = "La URL tiene que empezar por https:// (la API key no puede viajar sin cifrar)."
URL_CAMBIADA = "Has cambiado la URL: escribe también la API key de ese servidor."


def _url_segura(url):
    """La API key viaja en cada peticion: solo por https (http, solo en este
    equipo). Como url_segura de la 4.x."""
    u = (url or "").lower()
    if u.startswith("https://"):
        return True
    for p in ("http://localhost", "http://127.0.0.1"):
        if u.startswith(p):
            resto = u[len(p):]
            if not resto or resto[0] in "/:":
                return True
    return False


def _motivo_conexion(e):
    """Error de requests -> frase para el usuario (sin volcar trazas)."""
    txt = str(e)
    if "401" in txt:
        return "La API key no es válida o ha caducado (401). Genera otra en ProyectosTic."
    if "403" in txt:
        return "Sin permiso (403)."
    if any(p in txt for p in ("Max retries", "Failed to resolve", "NameResolution",
                              "ConnectTimeout", "ConnectionError", "timed out")):
        return "No se pudo conectar. Revisa la URL y tu red (o la VPN)."
    return f"No se pudo conectar: {txt[:160]}"


def _hay_internet(timeout=3):
    """Responde la web publica de la UGR? Distingue "sin Internet" de "fuera
    de la red de la UGR" (ProyectosTic tiene direccion interna: desde casa
    solo con la VPN)."""
    try:
        socket.create_connection(("www.ugr.es", 443), timeout=timeout).close()
        return True
    except OSError:
        return False


def diagnostico_conexion(e):
    """Por que no se pudo leer ProyectosTic, dicho para el usuario y con que
    hacer: {tipo, titulo, texto}. tipo: config, clave, permiso, servidor, vpn,
    internet u otro. (Nov 2026: "ProyectosTic esta caido" era la config sin
    URL ni API key; todo salia igual, "sin conexion".)"""
    if core is None or not (core.BASE_URL and core.API_KEY):
        return {"tipo": "config", "titulo": "Falta la conexión con ProyectosTIC",
                "texto": "La configuración no tiene la dirección o la API key. Ponlas en el "
                         "asistente o restaura una copia de seguridad."}
    codigo = getattr(getattr(e, "response", None), "status_code", None)
    txt = str(e)
    if codigo == 401 or "(401)" in txt:
        return {"tipo": "clave", "titulo": "ProyectosTIC no acepta tu API key",
                "texto": "Ha caducado o se ha revocado. Genera una nueva en ProyectosTIC (tu avatar → "
                         "Mi cuenta → Tokens de acceso → API) y ponla en el asistente."}
    if codigo == 403:
        return {"tipo": "permiso", "titulo": "ProyectosTIC no te deja ver tus horas (403)",
                "texto": "Tu usuario no tiene permiso. Consúltalo con quien administra ProyectosTIC."}
    if codigo and codigo >= 500:
        return {"tipo": "servidor", "titulo": f"ProyectosTIC no responde bien (error {codigo})",
                "texto": "Es un problema del servidor, no de tu equipo. Prueba de nuevo en un rato."}
    if core is not None and isinstance(e, (core.requests.ConnectionError, core.requests.Timeout)):
        if _hay_internet():
            return {"tipo": "vpn", "titulo": "No llego a ProyectosTIC",
                    "texto": "La web de la UGR sí responde, pero ProyectosTIC no. Si estás fuera de la "
                             "UGR, conecta la VPN; si ya estás dentro, ProyectosTIC puede estar caído: "
                             "prueba en un rato."}
        return {"tipo": "internet", "titulo": "Sin conexión a Internet",
                "texto": "Este equipo no llega a Internet. Revisa el cable, el wifi o la red."}
    return {"tipo": "otro", "titulo": "No se pudo leer ProyectosTIC", "texto": txt[:200]}


# ---------------- API expuesta al JavaScript ----------------

def _logo_b64():
    """El logo de la UGR como data URL (cabecera, asistente, pantalla del PIN)."""
    try:
        with open(_recurso("logo_ugr.png"), "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()
    except OSError:
        return ""


# ---------------------------------------------------------------- PIN de acceso
# Bloqueo de pantalla, NO cifrado: la API key sigue en config.json (asi el aviso
# diario puede mirar las horas sin pedir nada). Del PIN solo se guarda un hash
# lento con sal; los fallos se apuntan en config.json para que cerrar y volver
# a abrir la app no se salte la espera.
PIN_ITERACIONES = 200_000
PIN_FALLOS_LIBRES = 3          # a partir del 4.o fallo, espera creciente
PIN_ESPERA_MAX = 300
PIN_SUGERENCIA_DIAS = 30       # "No mostrar mas" calla la sugerencia este tiempo


def _pin_hash(pin, sal_hex, iteraciones=PIN_ITERACIONES):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(sal_hex),
                               iteraciones).hex()


def _pin_formato(pin):
    """El PIN limpio si son 4-8 cifras; si no, None."""
    pin = str(pin or "").strip()
    return pin if pin.isdigit() and 4 <= len(pin) <= 8 else None


def _pin_nuevo(pin):
    sal = secrets.token_hex(16)
    return {"hash": _pin_hash(pin, sal), "sal": sal, "iter": PIN_ITERACIONES}


# config.json existe pero no se puede leer en este instante (bloqueado por
# otra escritura, el antivirus...): se trata como "hay PIN", nunca como "no hay"
PIN_ILEGIBLE = {"ilegible": True}
PIN_ILEGIBLE_TEXTO = ("No se pudo leer la configuración para comprobar el PIN. "
                      "Vuelve a probar en un momento.")

# Lo que la copia abierta ejecuta al pulsar otro acceso (Api._otra_copia)
JS_ABRIR_CONFIGURAR = ('if (typeof abrirConfigurarDesdeFuera === "function") '
                       'void abrirConfigurarDesdeFuera();')
JS_POR_COMPLETAR = 'if (typeof entrarPendientes === "function") entrarPendientes();'


def _pin_guardado():
    """El PIN de config.json, None si no hay, o PIN_ILEGIBLE si el fichero no
    se puede leer ahora (antes eso contaba como "sin PIN": la app nacia
    desbloqueada, no se bloqueaba y aceptaba cualquier PIN). Un fichero roto
    de verdad (no un bloqueo pasajero) sigue contando como sin PIN: no hay
    nada que proteger en el y la app no podria desbloquearse nunca."""
    try:
        cfg = ccore.leer_para_cambiar(intentos=3, espera=0.1)
    except ccore.ConfigIlegible as e:
        if e.danado:
            return None
        return PIN_ILEGIBLE
    p = cfg.get("pin")
    return p if isinstance(p, dict) and p.get("hash") and p.get("sal") else None


def _pin_correcto(pin, guardado):
    if guardado.get("ilegible"):
        return False
    calc = _pin_hash(str(pin or "").strip(), guardado["sal"],
                     int(guardado.get("iter", PIN_ITERACIONES)))
    return hmac.compare_digest(calc, guardado["hash"])


def _config_cambiar(**valores):
    """Cambia claves de config.json SIN el motor (sirve tambien en el asistente
    y con la app aun bloqueada). None = quitar la clave."""
    with ccore.CANDADO_CONFIG:          # leer-cambiar-escribir sin que otro hilo se cuele
        cfg = ccore.leer_para_cambiar()   # ilegible: error, nunca escribir encima
        for k, v in valores.items():
            if v is None:
                cfg.pop(k, None)
            else:
                cfg[k] = v
        ccore.escribir_config(cfg)


class Api:
    """Todo lo que el HTML puede pedir. pywebview llama a cada metodo en su
    propio hilo y el JS recibe una promesa: la interfaz nunca se congela.

    Los metodos devuelven siempre datos serializables a JSON. Los atributos con
    '_' delante no se exponen al JavaScript."""

    def __init__(self):
        self._cache = {}          # iso -> apuntes (None si fallo la lectura)
        self._pila = []           # acciones deshacibles, la ultima al final (Ctrl+Z repetido)
        self._ids = {}            # id viejo -> id nuevo de los apuntes recreados al deshacer
        self._extras = []         # tareas elegidas con Buscar en esta sesion
        self._copia = None        # copia preparada (dia/semana anterior)
        self._ventana = None      # ventana pywebview (dialogo de guardar)
        self._desbloqueada = _pin_guardado() is None
        self._de_cero = False     # se borro la config por olvidar el PIN
        self._candado_completar = threading.Lock()   # un "Completar" cada vez

    def _exigir_desbloqueo(self):
        if not self._desbloqueada:
            raise PermissionError("FichaCSIRC está bloqueada: escribe tu PIN.")

    # ---- PIN de acceso ----
    def pin_estado(self):
        return {"activo": _pin_guardado() is not None, "desbloqueada": self._desbloqueada,
                "auto_min": self._pin_auto_min(), "logo": _logo_b64(), "version": getattr(core, "VERSION", ""),
                "tema": self.tema()}

    PIN_AUTO_DEFECTO = 15      # minutos sin usar la app hasta volver a pedir el PIN

    def _pin_auto_min(self):
        v = (ccore.cargar_previa() or {}).get("pin_auto_min", self.PIN_AUTO_DEFECTO)
        try:
            return int(v) if int(v) in (0, 5, 15, 30, 60) else self.PIN_AUTO_DEFECTO
        except (TypeError, ValueError):
            return self.PIN_AUTO_DEFECTO

    def pin_auto(self, minutos):
        """Cada cuanto tiempo sin usar la app se vuelve a pedir el PIN (0 = nunca)."""
        try:
            m = int(minutos)
        except (TypeError, ValueError):
            return {"error": "Minutos no válidos."}
        if m not in (0, 5, 15, 30, 60):
            return {"error": "Elige 0, 5, 15, 30 o 60 minutos."}
        _config_cambiar(pin_auto_min=m)
        return {"ok": True}

    def pin_bloquear(self):
        """Pasado el tiempo sin usar la app (JS): vuelve a pedir el PIN."""
        if _pin_guardado() is not None:
            self._desbloqueada = False
        return {"bloqueada": not self._desbloqueada}

    def pin_comprobar(self, pin):
        guardado = _pin_guardado()
        if guardado is None:
            self._desbloqueada = True
            return {"ok": True}
        if guardado.get("ilegible"):
            return {"error": PIN_ILEGIBLE_TEXTO}
        intentos = (ccore.cargar_previa() or {}).get("pin_intentos") or {}
        ahora = dt.datetime.now()
        try:
            hasta = dt.datetime.fromisoformat(intentos.get("hasta", ""))
        except ValueError:
            hasta = None
        if hasta and hasta > ahora:
            s = int((hasta - ahora).total_seconds()) + 1
            return {"error": f"Demasiados intentos. Espera {s} s.", "espera": s}
        if _pin_correcto(pin, guardado):
            self._desbloqueada = True
            if intentos:
                _config_cambiar(pin_intentos=None)
            return {"ok": True}
        fallos = int(intentos.get("fallos", 0)) + 1
        espera = 0
        if fallos > PIN_FALLOS_LIBRES:
            espera = min(5 * 2 ** (fallos - PIN_FALLOS_LIBRES - 1), PIN_ESPERA_MAX)
        nuevo = {"fallos": fallos}
        if espera:
            nuevo["hasta"] = (ahora + dt.timedelta(seconds=espera)).isoformat(timespec="seconds")
        _config_cambiar(pin_intentos=nuevo)
        if espera:
            return {"error": f"PIN incorrecto. Espera {espera} s antes de volver a probar.",
                    "espera": espera}
        return {"error": "PIN incorrecto."}

    def _sugerir_pin(self):
        """Al abrir, sin PIN: sugerir ponerlo, salvo que se pidiera "No mostrar
        mas" hace menos de PIN_SUGERENCIA_DIAS (o el asistente acabe de
        preguntarlo)."""
        if _pin_guardado() is not None:
            return False
        hasta = core.config_valor("pin_sugerencia_hasta") or ""
        try:
            return dt.date.today() >= dt.date.fromisoformat(hasta)
        except ValueError:
            return True

    def pin_no_sugerir(self):
        hasta = dt.date.today() + dt.timedelta(days=PIN_SUGERENCIA_DIAS)
        try:
            core.guardar_config_valor("pin_sugerencia_hasta", hasta.isoformat())
        except Exception:
            pass
        return {"ok": True, "hasta": hasta.strftime("%d/%m/%Y")}

    def pin_fijar(self, nuevo, repetido, actual=""):
        """Activa o cambia el PIN. Si ya habia uno, hay que escribir el actual
        (la app puede estar abierta en un equipo desatendido)."""
        self._exigir_desbloqueo()
        guardado = _pin_guardado()
        if guardado is not None and guardado.get("ilegible"):
            return {"error": PIN_ILEGIBLE_TEXTO}
        if guardado is not None and not _pin_correcto(actual, guardado):
            return {"error": "El PIN actual no es correcto."}
        pin = _pin_formato(nuevo)
        if pin is None:
            return {"error": "El PIN debe tener entre 4 y 8 cifras."}
        if pin != str(repetido or "").strip():
            return {"error": "Los dos PIN no coinciden."}
        _config_cambiar(pin=_pin_nuevo(pin), pin_intentos=None)
        return {"ok": True}

    def pin_quitar(self, actual):
        self._exigir_desbloqueo()
        guardado = _pin_guardado()
        if guardado is not None and guardado.get("ilegible"):
            return {"error": PIN_ILEGIBLE_TEXTO}
        if guardado is not None and not _pin_correcto(actual, guardado):
            return {"error": "El PIN actual no es correcto."}
        _config_cambiar(pin=None, pin_intentos=None)
        return {"ok": True}

    def pin_olvidado(self):
        """Sin el PIN no hay forma de entrar: se borra la configuracion entera
        (API key, favoritas, plantillas, permisos, festivos...) y se empieza de
        cero con el asistente. Las horas de OpenProject no se tocan. Reinstalar
        no serviria: config.json vive en la carpeta del usuario, no en la del
        programa, y el desinstalador no la borra."""
        if _pin_guardado() is None:
            return {"ok": True}
        try:
            import recordatorio
            if recordatorio.recordatorios_soportados() and recordatorio.recordatorio_activo():
                recordatorio.desactivar_recordatorio()
        except Exception:
            pass      # el aviso, sin config, ya no puede consultar nada
        try:
            os.remove(ccore.CONFIG_PATH)
        except FileNotFoundError:
            pass
        except OSError as e:
            return {"error": f"No se pudo borrar la configuración: {e}"}
        try:          # las copias de antes no deben recuperarse solas (traen el PIN)
            import copias
            copias.marcar_de_cero(ccore.CONFIG_PATH)
        except Exception:
            pass
        self._cache.clear()
        self._desbloqueada = True
        self._de_cero = True
        return {"ok": True}

    # ---- arranque ----
    def inicio(self):
        self._exigir_desbloqueo()
        logo = ""
        try:
            with open(_recurso("logo_ugr.png"), "rb") as f:
                logo = "data:image/png;base64," + base64.b64encode(f.read()).decode()
        except OSError:
            pass
        hoy = dt.date.today()
        try:
            core.inicializar_permisos_anuales()
        except Exception:
            pass
        return {
            "version": core.VERSION,
            "experimento": EXPERIMENTO,
            "github": core.GITHUB_REPO,
            "inari_listo": destinos.configurado(),
            "asociaciones": self.asociaciones(),
            "toca_permisos_anio": core.toca_anadir_permisos_del_anio(),
            # desde el aviso diario: "Abrir «Por completar»"
            "abrir_pendientes": "--por-completar" in sys.argv[1:],
            "novedades_tras_actualizar": self._novedades_tras_actualizar(),
            "recuperada": self._recuperada(),
            "sugerir_pin": self._sugerir_pin(),
            "avisos_local_no": self.avisos_local_no(),
            "pin": self.pin_estado(),
            "zoom": self.zoom(),
            "tema": self.tema(),
            "plataforma": "macOS" if sys.platform == "darwin" else
                          ("Windows" if os.name == "nt" else
                           ("Linux" if sys.platform.startswith("linux") else sys.platform)),
            "lunes": (hoy - dt.timedelta(days=hoy.weekday())).isoformat(),
            "inari": destinos.inari_activo(),
            "logo": logo,
            "tareas": self.tareas(),
            "actividades": list(core.ACTIVIDADES),
            "actividad_preferida": core.config_valor("ultima_actividad")
                                   or core.ACTIVIDAD_DEFECTO or "",
            "comentario_guardia": core.comentario_guardia(),
            # Ultima vista elegida (semana/mes): se abre como se dejo.
            "vista": self.vista(),
            "paneles": self.paneles(),
            "pestana_tareas": self.pestana_tareas(),
        }

    def _recuperada(self):
        """Fecha de la copia de la que se recupero la config, una sola vez."""
        global RECUPERADA
        r, RECUPERADA = RECUPERADA, ""
        return r

    def _novedades_tras_actualizar(self):
        """La primera vez que se abre una version distinta de la ultima abierta
        (= se acaba de actualizar) devuelve {'desde': version anterior} para
        ensenar solas las Novedades; si no, None. Queda apuntada al momento:
        sale una sola vez. Una instalacion nueva no la ve, porque el asistente
        ya deja apuntada la version; sin nada apuntado (se viene de la 3.0.x o
        anterior) 'desde' va vacio y se ensena la ultima version."""
        anterior = core.config_valor("ultima_version_abierta") or ""
        if anterior == core.VERSION:
            return None
        try:
            core.guardar_config_valor("ultima_version_abierta", core.VERSION)
        except Exception:
            return None     # si no se puede apuntar, saldria en cada arranque
        return {"desde": anterior}

    def usuario(self):
        return core.nombre_usuario()

    def tareas(self):
        """Tareas del desplegable: las buscadas en la sesion y las favoritas
        (marcadas, para la estrella del buscador)."""
        # 'orden': el puesto de cada favorita en la lista guardada (las buscadas
        # van delante y la descolocarian); None si no es favorita
        orden = {int(f["id"]): i for i, f in enumerate(core.FAVORITOS)}
        vistas, out = set(), []
        for w in self._extras + list(core.FAVORITOS):
            if int(w["id"]) in vistas:
                continue
            vistas.add(int(w["id"]))
            out.append({"id": int(w["id"]), "nombre": w["nombre"],
                        "texto": f"{w['id']} - {w['nombre']}", "favorita": int(w["id"]) in orden,
                        "orden": orden.get(int(w["id"]))})
        return out

    def favorita(self, wp_id, nombre, si):
        """La estrella del buscador: marca o quita una tarea de favoritas."""
        if si:
            core.anadir_favorito({"id": int(wp_id), "nombre": nombre})
        else:
            core.quitar_favorito(int(wp_id))
            # sigue en el desplegable de esta sesion, como una buscada
            if all(int(e["id"]) != int(wp_id) for e in self._extras):
                self._extras.insert(0, {"id": int(wp_id), "nombre": nombre})
        return {"tareas": self.tareas()}

    def favoritas_ordenar(self, ids):
        """El orden de las favoritas (Mis favoritas): el de la pestaña y el del
        campo Tarea. Ni añade ni quita: solo las cambia de sitio."""
        nuevo = ordenar_favoritas(core.FAVORITOS, ids)
        if nuevo != list(core.FAVORITOS):          # el mismo orden: nada que escribir
            core.FAVORITOS[:] = nuevo
            core.guardar_config_valor("favoritos", core.FAVORITOS)
        return {"tareas": self.tareas()}

    # ---- semana ----
    def semana(self, lunes_iso):
        lunes = dt.date.fromisoformat(lunes_iso)
        dias = [lunes + dt.timedelta(days=i) for i in range(5)]
        inari_cfg = destinos.configurado()
        fallos = 0
        self._error_lectura = None
        for d in dias:
            iso = d.isoformat()
            try:
                if inari_cfg and core.es_teletrabajo(iso):
                    self._cache[iso] = [
                        {"id": s["id"], "horas": s["horas"], "wp_titulo": s["titulo"],
                         "actividad": "INARI · Teletrabajo", "comentario": "",
                         "wp_id": None, "destino": "inari"}
                        for s in destinos.slots_dia(iso)]
                else:
                    self._cache[iso] = [dict(a, destino="op")
                                        for a in core.entradas_dia(iso)]
            except Exception as e:
                self._cache[iso] = None
                fallos += 1
                self._error_lectura = e
        return self._pintar(dias, fallos)

    def repintar(self, lunes_iso):
        """Sin red: tras marcar festivo/guardia/teletrabajo (cambios locales).
        Los dias que no se pudieron leer siguen sin poderse leer."""
        lunes = dt.date.fromisoformat(lunes_iso)
        dias = [lunes + dt.timedelta(days=i) for i in range(5)]
        return self._pintar(dias, sum(self._cache.get(d.isoformat(), []) is None for d in dias))

    def _detalle_conexion(self, fallos):
        """Si algun dia no se pudo leer: por que (y al log, una vez por motivo)."""
        e = getattr(self, "_error_lectura", None)
        if not fallos or e is None:
            return None
        d = diagnostico_conexion(e)
        if d != getattr(self, "_ultimo_diag", None):
            core.LOG.warning("No se pudo leer ProyectosTic (%s): %s", d["tipo"], str(e)[:300])
            self._ultimo_diag = d
        return d

    def _pintar(self, dias, fallos):
        acts = actividades_de_permiso()
        tarjetas = [estado_dia(d, self._cache.get(d.isoformat()), acts_permiso=acts)
                    for d in dias]
        reg = sum(t["reg"] for t in tarjetas)
        obj = sum(t["obj"] for t in tarjetas)
        dom = dias[0] + dt.timedelta(days=6)
        cupo_tt = core.teletrabajo_por_semana()
        return {
            "titulo": f"Semana {dias[0].strftime('%d/%m/%Y')} - {dom.strftime('%d/%m/%Y')}",
            "total": f"{_horas(reg)} / {_horas(obj)}",
            "teletrabajo": (f"{core.teletrabajo_en_semana(dias[0])}/{cupo_tt}"
                            if cupo_tt else ""),
            "conexion": "error" if fallos >= len(dias) else ("warn" if fallos else "ok"),
            "conexion_detalle": self._detalle_conexion(fallos),
            "dias": tarjetas,
        }

    # ---- mes ----
    MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
             "septiembre", "octubre", "noviembre", "diciembre"]

    @staticmethod
    def _semanas_de(anio, mes):
        """Lunes de cada semana (L-V) que toca el mes: la cuadricula completa,
        con los dias del mes anterior/siguiente que la rellenan."""
        primero = dt.date(anio, mes, 1)
        ultimo = dt.date(anio, mes, calendar.monthrange(anio, mes)[1])
        lunes = primero - dt.timedelta(days=primero.weekday())
        out = []
        while lunes <= ultimo:
            if lunes + dt.timedelta(days=4) >= primero:   # semana con algun L-V del mes
                out.append(lunes)
            lunes += dt.timedelta(days=7)
        return out

    def mes(self, anio, mes):
        """Vista mensual: semanas completas de L-V con el estado de cada dia, en
        UNA consulta por rango (no una por dia). Rellena la misma cache que la
        semana, asi que anadir, borrar, plantillas y avisos funcionan igual
        sobre cualquier dia de la cuadricula, tambien los de los meses vecinos."""
        anio, mes = int(anio), int(mes)
        semanas = self._semanas_de(anio, mes)
        dias = [l + dt.timedelta(days=i) for l in semanas for i in range(5)]
        inari_cfg = destinos.configurado()
        fallos = 0
        self._error_lectura = None
        try:
            por_dia = {}
            for a in core.entradas_rango(dias[0].isoformat(), dias[-1].isoformat()):
                por_dia.setdefault(a["fecha"], []).append(a)
            for d in dias:
                self._cache[d.isoformat()] = [dict(a, destino="op")
                                              for a in por_dia.get(d.isoformat(), [])]
        except Exception as e:
            for d in dias:
                self._cache[d.isoformat()] = None
            fallos = len(dias)
            self._error_lectura = e
        if inari_cfg and not fallos:
            # Teletrabajo con INARI: esas horas son las de INARI (cubos disjuntos).
            for d in dias:
                iso = d.isoformat()
                if not core.es_teletrabajo(iso):
                    continue
                try:
                    self._cache[iso] = [
                        {"id": s["id"], "horas": s["horas"], "wp_titulo": s["titulo"],
                         "actividad": "INARI · Teletrabajo", "comentario": "",
                         "wp_id": None, "destino": "inari"}
                        for s in destinos.slots_dia(iso)]
                except Exception as e:
                    self._cache[iso] = None
                    fallos += 1
                    self._error_lectura = e
        return self._pintar_mes(anio, mes, semanas, fallos)

    def repintar_mes(self, anio, mes):
        """Sin red: tras una marca local (festivo, guardia, permiso...)."""
        anio, mes = int(anio), int(mes)
        semanas = self._semanas_de(anio, mes)
        fallos = sum(self._cache.get((l + dt.timedelta(days=i)).isoformat(), []) is None
                     for l in semanas for i in range(5))
        return self._pintar_mes(anio, mes, semanas, fallos)

    def _pintar_mes(self, anio, mes, semanas, fallos):
        hoy = dt.date.today()
        acts = actividades_de_permiso()
        filas, reg, obj, obj_hoy, reg_hoy = [], 0.0, 0.0, 0.0, 0.0
        for lunes in semanas:
            fila = []
            for i in range(5):
                d = lunes + dt.timedelta(days=i)
                t = estado_dia(d, self._cache.get(d.isoformat()), hoy, acts)
                t.update(dia=d.day, del_mes=(d.month == mes), futuro=(d > hoy))
                fila.append(t)
                if d.month == mes:          # los totales, solo los del mes
                    reg += t["reg"]
                    o = t["obj"]
                    obj += o
                    if d <= hoy:
                        obj_hoy += o
                        reg_hoy += t["reg"]
            filas.append(fila)
        # "al dia": lo puesto hasta hoy frente al objetivo hasta hoy (las
        # vacaciones ya imputadas la semana que viene no tapan los huecos)
        al_dia = reg_hoy >= obj_hoy - 0.001
        total_dias = len(semanas) * 5
        return {
            "titulo": f"{self.MESES[mes - 1].capitalize()} {anio}",
            "anio": anio, "mes": mes,
            "total": f"{_horas(reg)} / {_horas(obj)}",
            "al_dia": al_dia,
            "estado": "Al día ✔" if al_dia else f"Te faltan {_horas(obj_hoy - reg_hoy)}",
            "frac": round(max(0.0, min(reg / obj if obj else 0.0, 1.0)), 3),
            "conexion": "error" if fallos >= total_dias else ("warn" if fallos else "ok"),
            "conexion_detalle": self._detalle_conexion(fallos),
            "semanas": filas,
        }

    NOMBRES_CORTOS = {"asuntos_particulares": "Asuntos particulares",
                      "servicios_minimos": "Servicios mínimos",
                      "conciliacion": "Conciliación"}

    def _estado_mes(self, anio, mes, por_dia, hasta, inari=None):
        """(registrado, objetivo hasta 'hasta', INARI sin leer) de un mes con
        los apuntes ya leidos. Teletrabajo con INARI: cuentan sus horas (cubos
        disjuntos); un dia que no se pudo leer no cuenta (ni horas ni
        objetivo) y, tras el primer fallo, no se sigue preguntando (sin VPN
        cada dia esperaba su tiempo). 'inari' ({"caido": bool}) comparte ese
        corte entre los meses de la franja."""
        inari_cfg = destinos.configurado()
        acts = actividades_de_permiso()
        inari = inari if inari is not None else {"caido": False}
        reg = obj = 0.0
        sin_leer = False
        for n in range(1, calendar.monthrange(anio, mes)[1] + 1):
            d = dt.date(anio, mes, n)
            if d.weekday() >= 5 or d > hasta:
                continue
            iso = d.isoformat()
            if inari_cfg and core.es_teletrabajo(iso):
                h = None
                if not inari["caido"]:
                    try:
                        h = round(destinos.horas_dia(iso), 2)
                    except Exception:
                        inari["caido"] = True
                if h is None:
                    sin_leer = True
                    continue
                reg += h
            else:
                reg += horas_dia(por_dia.get(iso))
            obj += objetivo_dia(d, por_dia.get(iso), acts)
        return reg, obj, sin_leer

    @staticmethod
    def _texto_mes(reg, obj, sin_leer):
        """(al dia, texto) de un mes de la franja: si algun dia de INARI no se
        pudo leer se dice, en vez de darlo por 0 h."""
        cubierto = reg >= obj - 0.001
        if cubierto:
            texto = "INARI sin leer" if sin_leer else "al día ✔"
        else:
            texto = f"faltan {_horas(obj - reg)}" + (" (INARI sin leer)" if sin_leer else "")
        return cubierto and not sin_leer, texto

    MAX_HABITUALES = 5

    @classmethod
    def _habituales(cls, apuntes, desde):
        """Tareas mas usadas en el periodo (por tarea Y actividad): sus horas,
        su parte del total y sus horas HABITUALES por dia (las que mas se
        repiten), que son las que propone el boton "+"."""
        total = sum(a["horas"] for a in apuntes)
        horas, por_dia, nombres = collections.Counter(), {}, {}
        for a in apuntes:
            if not a.get("wp_id"):
                continue
            k = (str(a["wp_id"]), a.get("actividad") or "")
            horas[k] += a["horas"]
            nombres[k] = a["wp_titulo"]
            dia = por_dia.setdefault(k, collections.Counter())
            dia[a["fecha"]] += a["horas"]
        filas = []
        for (wp, act), h in horas.most_common(cls.MAX_HABITUALES):
            # la cantidad diaria que mas se repite (a igualdad, la mayor)
            frec = collections.Counter(round(v, 2) for v in por_dia[(wp, act)].values())
            tipico = max(frec.items(), key=lambda kv: (kv[1], kv[0]))[0]
            filas.append({"wp_id": int(wp), "tarea": nombres[(wp, act)], "actividad": act,
                          "horas": round(h, 2), "horas_txt": _horas(h),
                          "pct": round(100 * h / total) if total else 0,
                          "tipico": tipico, "tipico_txt": _horas(tipico)})
        return {"desde": f"desde el {desde.day} de {cls.MESES[desde.month - 1]}",
                "total": _horas(total), "filas": filas}

    def resumen_franja(self):
        """La franja de resumen (como va el mes, si el anterior quedo a medias,
        el saldo de cada permiso y las vacaciones) y las tareas habituales.
        UNA consulta por rango desde el dia 1 del mes anterior para todo."""
        hoy = dt.date.today()
        ant = (hoy.replace(day=1) - dt.timedelta(days=1))
        out = {"permisos": [], "meses": [], "habituales": None}
        try:
            por_dia = {}
            apuntes = core.entradas_rango(ant.replace(day=1).isoformat(), hoy.isoformat())
            for a in apuntes:
                por_dia.setdefault(a["fecha"], []).append(a)
            out["habituales"] = self._habituales(apuntes, ant.replace(day=1))
            # las de una actividad de permiso no se proponen para rellenar huecos
            acts = actividades_de_permiso()
            for f in out["habituales"]["filas"]:
                f["permiso"] = f["actividad"].strip().lower() in acts
            inari = {"caido": False}
            for anio, mes, hasta, siempre in ((hoy.year, hoy.month, hoy, True),
                                              (ant.year, ant.month, ant, False)):
                reg, obj, sin_leer = self._estado_mes(anio, mes, por_dia, hasta, inari)
                al_dia, texto = self._texto_mes(reg, obj, sin_leer)
                if siempre or not al_dia:      # el anterior, solo si quedo a medias
                    out["meses"].append({
                        "titulo": self.MESES[mes - 1].capitalize(), "anio": anio, "mes": mes,
                        "al_dia": al_dia, "texto": texto})
        except Exception:
            out["meses"] = []                  # sin red: el resto sigue valiendo
        for t in core.permisos_tipos():
            if not core.concesiones(t["id"]):
                continue
            disp = core.permiso_disponible(t["id"])
            out["permisos"].append({
                "nombre": self.NOMBRES_CORTOS.get(t["id"], t.get("nombre", t["id"])[:26]),
                "disponible": core.fmt_horas_hhmm(disp), "negativo": disp < 0})
        cupo = core.cupo_vacaciones()
        if cupo:
            usadas = core.vacaciones_usadas(hoy.year)
            out["vacaciones"] = {"quedan": cupo - usadas, "cupo": cupo}
        return out

    def vista(self):
        v = core.config_valor("vista_inicio", "semana")
        return v if v in ("semana", "mes") else "semana"

    # Cajas que se pueden minimizar o cerrar (y volver a poner desde Ver), y
    # los estados que admite cada una. Se recuerdan en config.json.
    PANELES = {"form": ("abierto", "min", "oculto"),
               "habituales": ("abierto", "min", "oculto"),
               "apuntes": ("abierto", "min", "oculto"),
               "franja": ("abierto", "oculto"),
               "leyenda": ("abierto", "oculto")}

    def paneles(self):
        guardado = core.config_valor("paneles") or {}
        return {k: guardado.get(k) if guardado.get(k) in v else "abierto"
                for k, v in self.PANELES.items()}

    def guardar_paneles(self, estados):
        limpio = {k: v for k, v in (estados or {}).items()
                  if k in self.PANELES and v in self.PANELES[k]}
        try:
            core.guardar_config_valor("paneles", {**self.paneles(), **limpio})
        except Exception:
            pass      # comodidad: nunca debe romper nada
        return self.paneles()

    # La pestaña abierta en la caja de habituales y favoritas: se abre como se dejo.
    PESTANAS_TAREAS = ("habituales", "favoritas")

    def pestana_tareas(self):
        p = core.config_valor("pestana_tareas")
        return p if p in self.PESTANAS_TAREAS else "habituales"

    def guardar_pestana_tareas(self, cual):
        if cual not in self.PESTANAS_TAREAS:
            return {"error": "Pestaña desconocida."}
        try:
            core.guardar_config_valor("pestana_tareas", cual)
        except Exception:
            pass      # comodidad: nunca debe romper nada
        return {"ok": True}

    TEMAS = ("sistema", "claro", "oscuro")

    def tema(self):
        t = (ccore.cargar_previa() or {}).get("tema", "sistema")
        return t if t in self.TEMAS else "sistema"

    def guardar_tema(self, tema):
        if tema not in self.TEMAS:
            return {"error": "Tema desconocido."}
        _config_cambiar(tema=tema)
        return {"ok": True}

    ZOOMS = (0.8, 0.9, 1.0, 1.1, 1.25, 1.4)

    def zoom(self):
        try:
            z = float(core.config_valor("zoom", 1.0))
        except (TypeError, ValueError):
            z = 1.0
        return z if z in self.ZOOMS else 1.0

    def guardar_zoom(self, zoom):
        try:
            z = float(zoom)
        except (TypeError, ValueError):
            return {"error": "Zoom no válido."}
        if z not in self.ZOOMS:
            return {"error": "Zoom no válido."}
        try:
            core.guardar_config_valor("zoom", z)
        except Exception:
            pass
        return {"ok": True, "zoom": z}

    def semana_anterior_pendiente(self):
        """Si la semana pasada quedo con huecos (y no se ha cerrado el aviso
        para esa semana): {lunes, texto, dias:[iso]}; si no, None. Una
        consulta por rango, sin tocar la cache de la semana visible."""
        hoy = dt.date.today()
        lunes = hoy - dt.timedelta(days=hoy.weekday() + 7)
        if core.config_valor("aviso_semana_vista") == lunes.isoformat():
            return None
        try:
            apuntes = core.entradas_rango(lunes.isoformat(),
                                          (lunes + dt.timedelta(days=4)).isoformat())
        except Exception:
            return None                    # sin red no se avisa de nada
        por_dia = {}
        for a in apuntes:
            por_dia.setdefault(a["fecha"], []).append(a)
        acts = actividades_de_permiso()
        faltan, dias, total = [], [], 0.0
        for i in range(5):
            d = lunes + dt.timedelta(days=i)
            ap = por_dia.get(d.isoformat(), [])
            obj = objetivo_dia(d, ap, acts)
            reg = horas_dia(ap)
            if obj and reg < obj - 0.001:
                total += obj - reg
                dias.append(d.isoformat())
                faltan.append(f"{core.DIAS_ES[d.weekday()].lower()} {d.strftime('%d/%m')} "
                              f"({_horas(reg)} de {_horas(obj)})")
        if not dias:
            return None
        return {"lunes": lunes.isoformat(), "dias": dias,
                "texto": f"La semana pasada te faltan {_horas(total)}: " + ", ".join(faltan) + "."}

    DIAS_AVISO_MES = 5        # ultimos dias laborables del mes en que se avisa del cierre
    DIAS_AVISO_MES_SIGUIENTE = 3   # y primeros del siguiente, por el que acaba de cerrar

    def _laborables(self, anio, mes):
        return [dt.date(anio, mes, n) for n in range(1, calendar.monthrange(anio, mes)[1] + 1)
                if dt.date(anio, mes, n).weekday() < 5
                and not core.es_no_laborable(dt.date(anio, mes, n).isoformat())]

    def mes_pendiente(self, hoy=None):
        """Cierre de mes: en los ultimos DIAS_AVISO_MES laborables del mes, los
        dias con huecos de ese mes hasta ayer; en los primeros
        DIAS_AVISO_MES_SIGUIENTE del siguiente, los del mes que acaba de
        cerrar. Una vez al dia (la X lo calla hasta manana). {anio, mes,
        texto, dias:[{iso, texto}]} o None. Sin red, nada."""
        hoy = hoy or dt.date.today()
        if core.config_valor("aviso_mes_visto") == hoy.isoformat():
            return None
        lab = self._laborables(hoy.year, hoy.month)
        if len(lab) >= self.DIAS_AVISO_MES and hoy >= lab[-self.DIAS_AVISO_MES]:
            anio, mes, hasta = hoy.year, hoy.month, hoy - dt.timedelta(days=1)
        elif lab and hoy <= lab[min(self.DIAS_AVISO_MES_SIGUIENTE, len(lab)) - 1]:
            fin = hoy.replace(day=1) - dt.timedelta(days=1)
            anio, mes, hasta = fin.year, fin.month, fin
        else:
            return None
        desde = dt.date(anio, mes, 1)
        if hasta < desde:
            return None
        try:
            apuntes = core.entradas_rango(desde.isoformat(), hasta.isoformat())
        except Exception:
            return None
        por_dia = {}
        for a in apuntes:
            por_dia.setdefault(a["fecha"], []).append(a)
        acts = actividades_de_permiso()
        con_inari = destinos.configurado()
        dias, total = [], 0.0
        d = desde
        while d <= hasta:
            iso = d.isoformat()
            # teletrabajo con INARI: sus horas no estan en ProyectosTic
            if d.weekday() < 5 and not (con_inari and core.es_teletrabajo(iso)):
                ap = por_dia.get(iso, [])
                obj = objetivo_dia(d, ap, acts)
                reg = horas_dia(ap)
                if obj and reg < obj - 0.001:
                    total += obj - reg
                    dias.append({"iso": iso, "texto": f"{core.DIAS_ES[d.weekday()].lower()} "
                                 f"{d.strftime('%d/%m')} ({_horas(reg)} de {_horas(obj)})"})
            d += dt.timedelta(days=1)
        if not dias:
            return None
        nombre = self.MESES[mes - 1]
        cierra = "cierra" if mes == hoy.month else "se ha cerrado"
        return {"anio": anio, "mes": mes, "dias": dias,
                "texto": f"{nombre.capitalize()} {cierra} y te faltan {_horas(total)} en "
                         f"{len(dias)} {'día' if len(dias) == 1 else 'días'}:"}

    def aviso_mes_visto(self):
        try:
            core.guardar_config_valor("aviso_mes_visto", dt.date.today().isoformat())
        except Exception:
            pass
        return {"ok": True}

    def diagnostico(self):
        """Ayuda > Copiar diagnostico: texto para pegar en un correo cuando
        "no me va". Version, equipo, configuracion (resumida), que responde
        ProyectosTic y el final del log. NUNCA la API key, el token de INARI
        ni el PIN (y por si acaso, se tachan si aparecieran)."""
        self._exigir_desbloqueo()
        import platform
        import copias
        lin = [f"FichaCSIRC {getattr(core, 'VERSION', '?')} · {platform.system()} {platform.release()} "
               f"· {dt.datetime.now():%d/%m/%Y %H:%M}"]
        try:
            cfg = ccore.leer_para_cambiar(espera=0.05)
            leida = "se lee bien"
        except ccore.ConfigIlegible as e:
            cfg, leida = {}, f"NO SE PUEDE LEER ({e})"
        url, key = (cfg.get("base_url") or "").rstrip("/"), cfg.get("api_key") or ""
        lista = copias.listar(ccore.CONFIG_PATH)
        buena = copias.ultima_completa(ccore.CONFIG_PATH)
        lin += ["", f"Configuración: {ccore.CONFIG_PATH} ({leida})",
                f"  Dirección: {url or '(FALTA)'}",
                f"  API key: {'sí, ' + str(len(key)) + ' caracteres' if key else '(FALTA)'}",
                f"  PIN: {'sí' if cfg.get('pin') else 'no'}",
                f"  Favoritas: {len(cfg.get('favoritos') or [])} · plantillas: {len(cfg.get('plantillas') or [])}"
                f" · días marcados: {len(cfg.get('no_laborables') or {})}",
                f"  Copias de seguridad: {len(lista)}"
                + (f" (última con conexión: {copias._fecha(buena[0]):%d/%m/%Y %H:%M})" if buena else
                   " (ninguna con conexión)")]
        lin += ["", f"Internet (web de la UGR): {'responde' if _hay_internet() else 'NO responde'}"]
        if url and key:
            import requests
            cab = {"Authorization": "Basic " + base64.b64encode(f"apikey:{key}".encode()).decode()}
            t0 = dt.datetime.now()
            try:
                r = requests.get(f"{url}/api/v3/users/me", headers=cab, timeout=15)
                seg = (dt.datetime.now() - t0).total_seconds()
                lin.append(f"ProyectosTIC: responde {r.status_code} en {seg:.1f} s"
                           + (" (API key aceptada)" if r.ok else " (API key RECHAZADA)" if r.status_code == 401 else ""))
            except Exception as e:
                lin.append(f"ProyectosTIC: no responde ({type(e).__name__}: {str(e)[:150]})")
        else:
            lin.append("ProyectosTIC: no se prueba (falta la dirección o la API key)")
        ruta_log = os.path.join(os.path.dirname(os.path.abspath(ccore.CONFIG_PATH)), "fichacsirc.log")
        try:
            with open(ruta_log, encoding="utf-8", errors="replace") as f:
                cola = f.readlines()[-25:]
            lin += ["", "Últimas líneas del registro:"] + [c.rstrip() for c in cola]
        except OSError:
            lin += ["", "(sin registro)"]
        texto = "\n".join(lin)
        pin = cfg.get("pin") if isinstance(cfg.get("pin"), dict) else {}
        for secreto in (key, cfg.get("inari_token"), pin.get("hash"), pin.get("sal")):
            if secreto and len(str(secreto)) >= 6:
                texto = texto.replace(str(secreto), "***")
        return {"texto": texto}

    def aviso_semana_visto(self, lunes_iso):
        try:
            core.guardar_config_valor("aviso_semana_vista", lunes_iso)
        except Exception:
            pass
        return {"ok": True}

    def guardar_vista(self, vista):
        if vista not in ("semana", "mes"):
            return {"error": "Vista desconocida."}
        try:
            core.guardar_config_valor("vista_inicio", vista)
        except Exception:
            pass      # comodidad: nunca debe romper nada
        return {"ok": True}

    # ---- formulario ----
    def actividades(self, wp_id):
        """Actividades de ESA tarea y la que conviene preseleccionar."""
        try:
            nombres = list(core._actividades_disponibles(wp_id).keys())
        except Exception:
            nombres = list(core.ACTIVIDADES)
        pref = ((core.config_valor("actividades_tarea") or {}).get(str(wp_id))
                or core.config_valor("ultima_actividad") or core.ACTIVIDAD_DEFECTO or "")
        return {"nombres": nombres, "preferida": pref,
                "comentario": (core.config_valor("comentarios_tarea") or {}).get(str(wp_id), "")}

    def comprobar(self, dias_iso, wp_id, horas):
        """Avisos ANTES de añadir (los mismos que la app de verdad). Devuelve
        {'error': str} si no se puede, o {'avisos': [{clave, titulo, texto}]}
        para que el JS los vaya confirmando uno a uno."""
        try:
            horas = float(str(horas).replace(",", "."))
        except ValueError:
            return {"error": "Escribe un número de horas válido (ej. 3 o 3,5)."}
        if not 0 < horas <= 24:
            return {"error": "Las horas deben estar entre 0 y 24."}
        if not dias_iso:
            return {"error": "Marca al menos un día."}
        avisos = []
        nombre = lambda iso: (f"{core.DIAS_ES[dt.date.fromisoformat(iso).weekday()]} "
                              f"{dt.date.fromisoformat(iso).strftime('%d/%m')}")
        sin_leer = [nombre(i) for i in dias_iso if self._cache.get(i, []) is None]
        if sin_leer:
            avisos.append({"clave": "sin_leer", "titulo": "No se pudieron leer algunos días",
                           "texto": "No se pudieron leer los apuntes de: " + ", ".join(sin_leer)
                                    + ". Puede que ya tengan horas de esta tarea. "
                                      "¿Añadir igualmente?"})
        nolab = [f"{nombre(i)} ({core.motivo_no_laborable(i)})" for i in dias_iso
                 if core.es_no_laborable(i)]
        if nolab:
            avisos.append({"clave": "nolab", "titulo": "Día no laborable",
                           "texto": "Vas a imputar horas en días no laborables: "
                                    + ", ".join(nolab) + ". ¿Continuar?"})
        repetidos = []
        for i in dias_iso:
            ya = sum(e["horas"] for e in (self._cache.get(i) or [])
                     if str(e.get("wp_id")) == str(wp_id))
            if ya:
                repetidos.append(f"{nombre(i)} (ya tiene {_horas(ya)})")
        if repetidos:
            avisos.append({"clave": "repetir", "titulo": "Esa tarea ya tiene horas ese día",
                           "texto": "Ya hay horas de esta tarea en: " + ", ".join(repetidos)
                                    + f". ¿Añadir {_horas(horas)} más? "
                                      "(Si dices que no, esos días se dejan como están.)"})
        exceso = []
        for i in dias_iso:
            if core.es_no_laborable(i):
                continue
            reg = horas_dia(self._cache.get(i))
            obj = objetivo_dia(dt.date.fromisoformat(i), self._cache.get(i))
            if reg + horas > obj + 0.001:
                exceso.append(f"{nombre(i)} ({_horas(reg + horas)} de {_horas(obj)})")
        if exceso:
            avisos.append({"clave": "exceso", "titulo": "Jornada superada",
                           "texto": "Con este apunte te pasarás de la jornada en: "
                                    + ", ".join(exceso) + ". ¿Continuar?"})
        return {"avisos": avisos}

    def anadir(self, dias_iso, wp_id, horas, comentario, actividad, permitir_repetir=True):
        horas = float(str(horas).replace(",", "."))
        comentario = (comentario or "").strip()
        guardia_auto = comentario == core.comentario_guardia()
        creados = saltados = errores = 0
        ultimo = ""
        deshacer = []
        for iso in dias_iso:
            existentes = self._cache.get(iso) or []
            if (not permitir_repetir
                    and any(str(e.get("wp_id")) == str(wp_id) for e in existentes)):
                saltados += 1
                continue
            if core.es_guardia(iso):
                com = comentario or core.comentario_guardia()
            else:
                com = "" if guardia_auto else comentario
            try:
                nuevo = core.crear_entrada(iso, int(wp_id), horas, com, actividad or None)
                if nuevo:
                    deshacer.append({"tipo": "borrar", "id": nuevo})
                creados += 1
            except Exception as e:
                errores += 1
                ultimo = str(e)
        if creados:
            self._recordar(wp_id, comentario, actividad)
        self._apilar(f"añadir {_horas(horas)} a {creados} día(s)" if creados > 1
                     else f"añadir {_horas(horas)} al {_dia_corto(dias_iso[0])}", deshacer)
        return {"creados": creados, "saltados": saltados, "errores": errores,
                "ultimo": ultimo, "puede_deshacer": bool(deshacer), "quedan": len(self._pila)}

    # ---- arrastrar un apunte a otro dia (Mayus = moverlo) ----
    def mover_apunte(self, fecha, entry_id, destino_iso):
        """Lo crea en el otro dia y lo borra de este; Deshacer lo devuelve."""
        a = next((x for x in (self._cache.get(fecha) or [])
                  if str(x["id"]) == str(entry_id)), None)
        if a is None:
            return {"error": "Ese apunte ya no está en la semana cargada (pulsa F5)."}
        if a.get("destino") == "inari":
            return {"error": "Un slot de INARI no se puede mover: bórralo y regístralo en el otro día."}
        if destino_iso == fecha:
            return {"ok": True}
        nuevo = core.crear_entrada(destino_iso, a["wp_id"], a["horas"], a["comentario"],
                                   a["actividad"] or None)
        deshacer = [{"tipo": "borrar", "id": nuevo}] if nuevo else []
        try:
            deshacer.append(self._borrar_uno(fecha, entry_id, "op"))
        except Exception as e:
            self._apilar("mover un apunte", deshacer)
            return {"error": f"Se copió al otro día, pero no se pudo quitar de este: {e}",
                    "puede_deshacer": bool(deshacer), "quedan": len(self._pila)}
        si = self._apilar(f"mover un apunte al {_dia_corto(destino_iso)}", deshacer)
        return {"ok": True, "puede_deshacer": si, "quedan": len(self._pila)}

    def _recordar(self, wp_id, comentario, actividad):
        try:
            cambios = {}
            if comentario and comentario != core.comentario_guardia():
                m = dict(core.config_valor("comentarios_tarea") or {})
                m[str(wp_id)] = comentario
                cambios["comentarios_tarea"] = m
            if actividad:
                m = dict(core.config_valor("actividades_tarea") or {})
                m[str(wp_id)] = actividad
                cambios["actividades_tarea"] = m
                cambios["ultima_actividad"] = actividad
            if cambios:
                core.guardar_config_valores(cambios)
        except Exception:
            pass   # comodidad: nunca debe romper el registro

    # ---- borrar / deshacer ----
    def _borrar_uno(self, fecha, entry_id, destino):
        """Borra un apunte y devuelve el paso para deshacerlo (None si es un
        slot de INARI: esos no se pueden recrear tal cual).
        Si el apunte esta cargado, manda su destino (la web pone "op" cuando no
        lo sabe): un slot de INARI nunca debe acabar en un DELETE de ProyectosTic."""
        datos = next((a for a in (self._cache.get(fecha) or [])
                      if str(a["id"]) == str(entry_id)), None)
        if datos and datos.get("destino"):
            destino = datos["destino"]
        if destino == "inari":
            destinos.borrar(entry_id)
            return None
        core.eliminar_entrada(entry_id)
        if not datos:
            return None
        return {"tipo": "crear", "fecha": fecha, "wp_id": datos["wp_id"],
                "horas": datos["horas"], "comentario": datos["comentario"],
                "actividad": datos["actividad"], "id_original": str(entry_id)}

    def eliminar(self, items):
        """items: [{id, fecha, destino}]. Borra y guarda lo necesario para deshacer."""
        n_ok, errores, ultimo, deshacer = 0, 0, "", []
        for it in items:
            try:
                paso = self._borrar_uno(it["fecha"], it["id"], it.get("destino"))
                if paso:
                    deshacer.append(paso)
                n_ok += 1
            except Exception as e:
                errores += 1
                ultimo = str(e)
        dias = sorted({it["fecha"] for it in items})
        self._apilar(f"borrar {n_ok} apunte(s)" + (f" del {_dia_corto(dias[0])}" if len(dias) == 1 else ""),
                     deshacer)
        return {"eliminados": n_ok, "errores": errores, "ultimo": ultimo,
                "puede_deshacer": bool(deshacer), "quedan": len(self._pila)}

    # ---- deshacer en varios niveles ----
    MAX_DESHACER = 20

    def _apilar(self, texto, pasos):
        """Una accion deshacible a la pila (las MAX_DESHACER ultimas)."""
        pasos = [p for p in pasos or [] if p]
        if pasos:
            self._pila.append({"texto": texto, "pasos": pasos})
            del self._pila[:-self.MAX_DESHACER]
        return bool(pasos)

    def _id_actual(self, i):
        """Un apunte borrado y recreado al deshacer tiene OTRO id en
        ProyectosTic (no se puede recuperar el original): los pasos mas
        antiguos que lo nombran usan el nuevo. Puede haber cadena (borrado,
        recreado, vuelto a borrar...)."""
        s = str(i)
        if s not in self._ids:
            return i
        vistos = set()
        while s in self._ids and s not in vistos:
            vistos.add(s)
            s = self._ids[s]
        return s

    def deshacer_estado(self):
        return {"quedan": len(self._pila),
                "siguiente": self._pila[-1]["texto"] if self._pila else ""}

    def deshacer(self):
        """Deshace la ULTIMA accion de la pila; Ctrl+Z otra vez, la anterior.
        Del final al principio: recrea lo borrado, devuelve las horas editadas a
        como estaban y borra lo que se anadio. Lo que ya no existe (404) al
        borrar se da por hecho, y al editar se quita de la pila con aviso; el
        resto de fallos (sin red, 5xx, otros errores) se queda en la pila para
        reintentarlo con el siguiente Ctrl+Z, en vez de perderse."""
        if not self._pila:
            return {"restaurados": 0, "errores": 0, "ultimo": "", "texto": "",
                    "pendiente": False, **self.deshacer_estado()}
        accion = self._pila.pop()
        restaurados, errores, ultimo, fallidos = 0, 0, "", []
        sin_actividad = []     # actividades que ya no existen en su tarea
        for p in reversed(accion["pasos"]):
            try:
                if p["tipo"] == "crear":
                    try:
                        nuevo = core.crear_entrada(p["fecha"], p["wp_id"], p["horas"],
                                                   p["comentario"], p["actividad"])
                    except core.ActividadNoDisponible:
                        # un apunte antiguo cuya actividad ya no esta en la tarea:
                        # reintentarlo daria siempre el mismo error y atascaria
                        # la pila. Se recrea con la de por defecto, avisando.
                        nuevo = core.crear_entrada(p["fecha"], p["wp_id"], p["horas"],
                                                   p["comentario"], None)
                        sin_actividad.append(p["actividad"])
                    if nuevo and p.get("id_original"):
                        self._ids[str(p["id_original"])] = str(nuevo)
                elif p["tipo"] == "editar":
                    eid = self._id_actual(p["id"])
                    try:
                        core.actualizar_entrada(eid, p["horas"], p["comentario"],
                                                p["actividad"] or None, p["wp_id"])
                    except core.ActividadNoDisponible:
                        # igual: se devuelven horas y comentario, la actividad se queda
                        core.actualizar_entrada(eid, p["horas"], p["comentario"], None, p["wp_id"])
                        sin_actividad.append(p["actividad"])
                else:
                    core.eliminar_entrada(self._id_actual(p["id"]))
                restaurados += 1
            except Exception as e:
                # Un 404 al borrar o editar: el apunte ya no existe (se quito desde
                # la web...). Reintentarlo fallaria siempre y atascaria la pila:
                # borrarlo ya esta hecho; editarlo se descarta y se dice.
                no_existe = str(e).startswith("Error 404") and p["tipo"] in ("borrar", "editar")
                if no_existe and p["tipo"] == "borrar":
                    restaurados += 1
                    continue
                errores += 1
                if no_existe:
                    ultimo = "ese apunte ya no existe en ProyectosTIC (se ha quitado de Deshacer)"
                    continue
                ultimo = str(e)
                fallidos.append(p)
        if fallidos:
            # en su orden original, para que el proximo Ctrl+Z los reintente
            self._pila.append({"texto": accion["texto"], "pasos": list(reversed(fallidos))})
        aviso = ""
        if sin_actividad:
            nombres = ", ".join(f"«{a}»" for a in dict.fromkeys(sin_actividad))
            aviso = (f"La actividad {nombres} ya no está disponible en su tarea: "
                     "se ha dejado la que había o la de por defecto; cámbiala si hace falta.")
        return {"restaurados": restaurados, "errores": errores, "ultimo": ultimo,
                "texto": accion["texto"], "pendiente": bool(fallidos), "aviso": aviso,
                **self.deshacer_estado()}

    # ---- editar un dia entero (boton derecho -> Editar dia) ----
    def guardar_dia(self, fecha, cambios):
        """Aplica de una vez lo cambiado en "Editar día":
        cambios = {editar: [{id, horas, actividad}], borrar: [{id, destino}],
                   anadir: [{wp_id, horas, actividad, comentario}]}.
        Se valida TODO antes de tocar nada (una hora mal escrita no deja el dia
        a medias) y de cada paso que sale bien se guarda su contrario, para que
        "Deshacer" devuelva el dia a como estaba."""
        def num(v):
            h = float(str(v).replace(",", "."))
            if not 0 < h <= 24:
                raise ValueError
            return h

        actuales = {str(a["id"]): a for a in (self._cache.get(fecha) or [])}
        editar, anadir = [], []
        try:
            for e in cambios.get("editar") or []:
                a = actuales.get(str(e["id"]))
                if a is None:
                    return {"error": "Algún apunte ya no está en la semana cargada (pulsa F5)."}
                h = num(e["horas"])
                act = e.get("actividad") or a["actividad"]
                if abs(h - a["horas"]) < 0.001 and act == a["actividad"]:
                    continue
                if a.get("destino") == "inari":
                    return {"error": "Para corregir un slot de INARI, bórralo y vuelve a registrarlo."}
                editar.append((a, h, act))
            for n in cambios.get("anadir") or []:
                anadir.append((n, num(n["horas"]), int(n["wp_id"])))
        except (ValueError, TypeError, KeyError):
            return {"error": "Las horas deben ser un número entre 0 y 24 (por ejemplo 3,5)."}

        hechos, errores, ultimo, deshacer = 0, 0, "", []
        for a, h, act in editar:
            cambia_act = bool(act) and act != a["actividad"]     # si no cambia, ni se mira
            try:
                core.actualizar_entrada(a["id"], h, a["comentario"], act if cambia_act else None, a["wp_id"])
                deshacer.append({"tipo": "editar", "id": a["id"], "horas": a["horas"],
                                 "comentario": a["comentario"],
                                 "actividad": a["actividad"] if cambia_act else None,
                                 "wp_id": a["wp_id"]})
                hechos += 1
            except Exception as e:
                errores += 1
                ultimo = str(e)
        for b in cambios.get("borrar") or []:
            try:
                paso = self._borrar_uno(fecha, b["id"], b.get("destino"))
                if paso:
                    deshacer.append(paso)
                hechos += 1
            except Exception as e:
                errores += 1
                ultimo = str(e)
        for n, h, wp_id in anadir:
            com = (n.get("comentario") or "").strip()
            if not com and core.es_guardia(fecha):
                com = core.comentario_guardia()
            try:
                nuevo = core.crear_entrada(fecha, wp_id, h, com, n.get("actividad") or None)
                if nuevo:
                    deshacer.append({"tipo": "borrar", "id": nuevo})
                self._recordar(wp_id, com, n.get("actividad"))
                hechos += 1
            except Exception as e:
                errores += 1
                ultimo = str(e)
        self._apilar(f"editar el {_dia_corto(fecha)}", deshacer)
        return {"hechos": hechos, "errores": errores, "ultimo": ultimo,
                "puede_deshacer": bool(deshacer), "quedan": len(self._pila)}

    # ---- marcas que SOLO viven en este equipo (no van a ProyectosTic) ----
    # Por que: festivo, vacaciones, baja, permiso por horas, guardia y
    # teletrabajo (estos dos desde la 3.2.2) pintan el dia y
    # ajustan lo que falta, pero no envian nada; en algunos servicios eso se
    # imputa en una tarea de permisos/bajas y alguien podia creer que ya lo
    # habia comunicado. Antes de marcar se avisa y, si hay una tarea de
    # ausencias en ProyectosTic, se ofrece imputar ahi.
    PALABRAS_AUSENCIA = {
        "baja": ("baja", "permiso", "ausencia", "licencia", "incapacidad"),
        "vacaciones": ("vacacion", "permiso", "ausencia"),
        "permiso": ("permiso", "asuntos", "ausencia", "licencia", "conciliac"),
        "guardia": ("guardia",),   # "disponibilidad", "reten"...: falsos positivos (alta disponibilidad, retencion de logs)
        "teletrabajo": ("teletrabajo", "trabajo a distancia", "no presencial"),
    }

    # Herramientas > Permisos: en que tarea imputa ESTE usuario cada cosa que
    # se marca en local. Sin elegir, la app la deduce por el nombre (y en cada
    # servicio se llama distinto, o una tarea tecnica dice "permisos").
    TITULOS_LOCAL = {"permiso": "Permisos por horas", "baja": "Bajas", "vacaciones": "Vacaciones",
                     "guardia": "Guardias", "teletrabajo": "Teletrabajo"}

    def tareas_local(self):
        guardadas = core.config_valor("tareas_local") or {}
        out = []
        for m, titulo in self.TITULOS_LOCAL.items():
            g = guardadas.get(m) or {}
            modo = "ninguna" if g.get("ninguna") else "tarea" if g.get("id") else "auto"
            out.append({"motivo": m, "titulo": titulo, "modo": modo,
                        "id": g.get("id") or "", "nombre": g.get("nombre") or ""})
        return out

    def fijar_tarea_local(self, motivo, modo, wp_id=None, nombre=""):
        """modo: auto (la busca la app), tarea (wp_id) o ninguna (no ofrecer)."""
        if motivo not in self.TITULOS_LOCAL:
            return {"error": f"Motivo desconocido: {motivo}"}
        guardadas = dict(core.config_valor("tareas_local") or {})
        if modo == "auto":
            guardadas.pop(motivo, None)
        elif modo == "ninguna":
            guardadas[motivo] = {"ninguna": True}
        elif modo == "tarea":
            try:
                wp = int(str(wp_id).strip().lstrip("#"))
            except (TypeError, ValueError):
                return {"error": "Elige una tarea de la lista."}
            guardadas[motivo] = {"id": wp, "nombre": str(nombre or "").strip()[:200]}
        else:
            return {"error": f"Modo desconocido: {modo}"}
        core.guardar_config_valor("tareas_local", guardadas)
        getattr(self, "_ausencias_buscadas", {}).pop(motivo, None)
        return {"ok": True, "filas": self.tareas_local()}

    def avisos_local_no(self):
        return list(core.config_valor("avisos_local_no") or [])

    def no_avisar_local(self, motivo):
        """La casilla "No volver a preguntarme" de ese motivo."""
        lista = self.avisos_local_no()
        if motivo not in lista:
            lista.append(motivo)
            core.guardar_config_valor("avisos_local_no", lista)
        return {"ok": True, "avisos_local_no": lista}

    def volver_a_avisar_local(self):
        core.guardar_config_valor("avisos_local_no", [])
        return {"ok": True}

    def tarea_ausencia(self, motivo, habituales=None):
        """La tarea de ProyectosTic donde este usuario imputaria ese motivo
        (baja, vacaciones, permiso, guardia, teletrabajo), o None. De mas fiable a menos:
        0) la elegida en Herramientas > Permisos ("Ninguna": None, sin buscar);
        1) la tarea asociada a mano a una actividad de ausencias o la de un
           permiso enlazado a su actividad; 2) habituales, favoritas y buscadas
           cuyo nombre lo diga; 3) una busqueda en ProyectosTic (sin red: nada)."""
        palabras = self.PALABRAS_AUSENCIA.get(motivo)
        if not palabras:
            return None
        elegida = (core.config_valor("tareas_local") or {}).get(motivo) or {}
        if elegida.get("ninguna"):
            return None
        if elegida.get("id"):
            return {"id": int(elegida["id"]), "nombre": elegida.get("nombre") or f"Tarea {elegida['id']}",
                    "proyecto": "", "padre": "", "actividad": ""}
        encaja = lambda texto: any(p in _sin_tildes(texto) for p in palabras)
        asociadas = core.config_valor("tareas_actividad") or {}
        acts = [core.actividad_de_permiso(t["id"]) for t in core.permisos_tipos()]
        for act, wp in asociadas.items():
            if encaja(act) or (motivo == "permiso" and act in acts):
                nombre = next((t["nombre"] for t in self.tareas() if int(t["id"]) == int(wp)), "")
                return {"id": int(wp), "nombre": nombre or f"Tarea {wp}", "proyecto": "", "padre": "",
                        "actividad": act}
        candidatas = [{"id": int(h["wp_id"]), "nombre": h["tarea"], "actividad": h.get("actividad", "")}
                      for h in (habituales or []) if h.get("wp_id")]
        candidatas += [{"id": int(t["id"]), "nombre": t["nombre"], "actividad": ""} for t in self.tareas()]
        for t in candidatas:
            if encaja(t["nombre"]):
                return {**t, "proyecto": "", "padre": ""}
        busqueda = getattr(self, "_ausencias_buscadas", {})
        if motivo not in busqueda:
            busqueda[motivo] = None
            try:
                for t in core.buscar_wp(palabras[0] if motivo != "permiso" else "permiso", limite=20):
                    if encaja(t["nombre"]):
                        busqueda[motivo] = {**t, "actividad": ""}
                        break
            except Exception:
                del busqueda[motivo]              # sin red: se reintenta otro dia
                return None
            self._ausencias_buscadas = busqueda
        return busqueda.get(motivo)

    # ---- menu del dia (marcas locales) ----
    def accion_dia(self, iso, accion, motivo=""):
        acciones = {
            "no_laborable": lambda: core.marcar_no_laborable(iso, motivo or "festivo"),
            "quitar_no_laborable": lambda: core.quitar_no_laborable(iso),
            "guardia": lambda: core.marcar_guardia(iso),
            "quitar_guardia": lambda: core.quitar_guardia(iso),
            "teletrabajo": lambda: core.marcar_teletrabajo(iso),
            "quitar_teletrabajo": lambda: core.quitar_teletrabajo(iso),
            "quitar_permiso": lambda: core.quitar_permiso(iso, int(motivo)),
        }
        if accion not in acciones:
            return {"error": f"Acción desconocida: {accion}"}
        acciones[accion]()
        return {"ok": True}

    def teletrabajo_lleno(self, iso):
        """True si marcar ese dia supera el cupo semanal de teletrabajo."""
        d = dt.date.fromisoformat(iso)
        cupo = core.teletrabajo_por_semana()
        return bool(cupo) and core.teletrabajo_en_semana(d - dt.timedelta(days=d.weekday())) >= cupo


    # =============================================================== dialogos

    # ---- editar un apunte ----
    def editar(self, fecha, entry_id, horas, comentario=None, actividad=None):
        """comentario/actividad None = dejarlos como estan (cambiar solo las
        horas desde la propia ficha)."""
        try:
            horas = float(str(horas).replace(",", "."))
        except ValueError:
            return {"error": "Escribe un número de horas válido."}
        if not 0 < horas <= 24:
            return {"error": "Las horas deben estar entre 0 y 24."}
        apunte = next((a for a in (self._cache.get(fecha) or [])
                       if str(a["id"]) == str(entry_id)), None)
        if apunte is None:
            return {"error": "Ese apunte ya no está en la semana cargada (pulsa F5)."}
        if apunte.get("destino") == "inari":
            return {"error": "Para corregir un slot de INARI, bórralo y vuelve a registrarlo."}
        comentario = apunte["comentario"] if comentario is None else (comentario or "").strip()
        # la actividad solo se manda si cambia (la de un apunte antiguo puede
        # no estar ya en la tarea: eso no debe impedir corregir las horas)
        cambia_act = bool(actividad) and actividad != apunte["actividad"]
        try:
            core.actualizar_entrada(entry_id, horas, comentario, actividad if cambia_act else None,
                                    apunte["wp_id"])
        except core.ActividadNoDisponible as e:
            return {"error": str(e)}
        self._apilar(f"cambiar «{apunte.get('wp_titulo') or 'un apunte'}» del {_dia_corto(fecha)}",
                     [{"tipo": "editar", "id": apunte["id"], "horas": apunte["horas"],
                       "comentario": apunte["comentario"],
                       "actividad": apunte["actividad"] if cambia_act else None,
                       "wp_id": apunte["wp_id"]}])
        return {"ok": True, "puede_deshacer": True, "quedan": len(self._pila)}

    # ---- asociar actividad <-> tarea (en los dos sentidos) ----
    def asociaciones(self):
        """{actividad: wp_id} creadas a mano: elegir la actividad lleva a su tarea."""
        return {k: int(v) for k, v in (core.config_valor("tareas_actividad") or {}).items()}

    def asociar(self, wp_id, actividad):
        por_tarea = dict(core.config_valor("actividades_tarea") or {})
        por_act = dict(core.config_valor("tareas_actividad") or {})
        por_tarea[str(wp_id)] = actividad
        por_act[actividad] = int(wp_id)
        core.guardar_config_valores({"actividades_tarea": por_tarea,
                                     "tareas_actividad": por_act})
        return self.asociaciones()

    def desasociar(self, actividad):
        por_act = dict(core.config_valor("tareas_actividad") or {})
        wp_id = por_act.pop(actividad, None)
        por_tarea = dict(core.config_valor("actividades_tarea") or {})
        if wp_id is not None:
            por_tarea.pop(str(wp_id), None)
        core.guardar_config_valores({"actividades_tarea": por_tarea,
                                     "tareas_actividad": por_act})
        return self.asociaciones()

    # ---- buscar tareas ----
    def proyectos(self):
        return core.proyectos()

    @staticmethod
    def _ids_proyectos(valor):
        """Numeros de proyecto validos y sin repetir, en el orden en que vienen."""
        out = []
        for x in valor if isinstance(valor, list) else []:
            try:
                n = int(str(x).strip())
            except (TypeError, ValueError):
                continue
            if n > 0 and n not in out:
                out.append(n)
        return out

    def proyectos_ocultos(self):
        """Los proyectos que el usuario no quiere ver al buscar una tarea para
        fichar (Buscar tarea y el campo Tarea). Solo en la app: en ProyectosTIC
        no cambia nada. Se recuperan en Herramientas > Proyectos visibles."""
        return self._ids_proyectos(core.config_valor("proyectos_ocultos"))

    def proyectos_ocultos_guardar(self, ids):
        limpios = self._ids_proyectos(ids)
        core.guardar_config_valores({"proyectos_ocultos": limpios})
        return limpios

    def proyectos_desplegados(self):
        """Los proyectos que el usuario dejo desplegados en el arbol de tareas
        (Buscar tarea y el campo Tarea): la proxima vez se abren asi."""
        return self._ids_proyectos(core.config_valor("proyectos_desplegados"))

    def proyectos_desplegados_guardar(self, ids):
        limpios = self._ids_proyectos(ids)
        if limpios != self.proyectos_desplegados():      # desplegar y recoger lo mismo: nada que escribir
            core.guardar_config_valores({"proyectos_desplegados": limpios})
        return limpios

    def tareas_de_proyecto(self, pid):
        try:
            return {"tareas": core.tareas_proyecto(int(pid))}
        except Exception as e:
            if "403" in str(e):
                return {"error": "No tienes permiso para ver las tareas de este proyecto."}
            raise

    def buscar_tareas(self, texto):
        """Por nombre (desde 1 letra), por el NUMERO de la tarea o, sin texto,
        todas las abiertas de todos tus proyectos. Antes pedia 3 letras: no hace
        falta y los usuarios querian buscar en todo sin escribir nada."""
        texto = (texto or "").strip()
        favs = {int(f["id"]) for f in core.FAVORITOS}
        return {"tareas": [{**t, "favorita": t["id"] in favs} for t in core.buscar_wp(texto)]}

    def elegir_tareas(self, tareas, a_favoritas):
        """Añade las tareas al desplegable (y a favoritas si se pide)."""
        for t in reversed(tareas):
            t = {"id": int(t["id"]), "nombre": t["nombre"]}
            if a_favoritas:
                core.anadir_favorito(t)
            elif all(int(e["id"]) != t["id"] for e in self._extras):
                self._extras.insert(0, t)
        return self.tareas()

    # ---- crear tareas en ProyectosTIC ----
    MAX_TITULO = 255      # lo que admite ProyectosTIC

    @staticmethod
    def _id(v):
        try:
            return int(str(v).strip().lstrip("#"))
        except (TypeError, ValueError):
            return None

    MAX_ESTIMADO = 10000
    MAX_PLANTILLAS_TAREA = 40
    MAX_NOMBRE_PLANTILLA = 60
    MAX_DESCRIPCION = 10000
    MAX_DUPLICAR = 200    # duplicar: tope de tareas del arbol (cada una son dos llamadas)

    class _NoVale(ValueError):
        """Lo que ha escrito el usuario no vale; el mensaje dice por que."""

    @staticmethod
    def _en_una_linea(v):
        return " ".join(v.split()) if isinstance(v, str) else ""

    def _titulo_valido(self, v):
        t = self._en_una_linea(v)
        if not t:
            raise self._NoVale("Escribe el título de la tarea.")
        if len(t) > self.MAX_TITULO:
            raise self._NoVale(f"El título es demasiado largo: como mucho, {self.MAX_TITULO} letras.")
        return t

    def _estimado(self, v):
        """El tiempo estimado: vacio (None) o las horas ("1", "1,5", 1.5)."""
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        try:
            if isinstance(v, bool):
                raise ValueError
            h = float(str(v).strip().replace(",", "."))
            if not (math.isfinite(h) and 0 < h <= self.MAX_ESTIMADO):
                raise ValueError
        except (TypeError, ValueError):
            raise self._NoVale("El tiempo estimado no vale: escribe las horas (ej. 1 o 1,5).") from None
        return h

    def nueva_tarea_proyectos(self):
        """Los proyectos en los que se puede crear, el ultimo que se uso y las
        plantillas de tarea."""
        self._exigir_desbloqueo()
        proyectos = core.proyectos_crear()
        # quien no puede crear quiza si pueda modificar: solo entonces se pregunta
        # (si no contesta, como si no pudiera: Modificar no se ofrece)
        modificar = []
        if not proyectos:
            try:
                modificar = core.proyectos_modificar()
            except Exception as e:
                core.LOG.warning("No se pudo preguntar donde se pueden modificar tareas: %s", str(e)[:200])
        return {"proyectos": proyectos, "modificar": modificar,
                "ultimo": self._id(core.config_valor("nueva_tarea_proyecto")),
                "plantillas": self._plantillas_tarea()}

    def nueva_tarea_opciones(self, pid, tipo=None):
        """Tipos del proyecto, el de por defecto, si se le puede asignar y lo
        que falta. Usa el formulario de ProyectosTIC: no crea nada."""
        self._exigir_desbloqueo()
        pid = self._id(pid)
        if pid is None:
            raise ValueError("Proyecto no válido.")
        # con el usuario puesto de asignado: asi se sabe si se le puede asignar
        cuerpo = core.cuerpo_tarea(pid, "-", self._id(tipo), asignado=core._user_id(estricto=True))
        try:
            return core.opciones_tarea(core.formulario_tarea(cuerpo))
        except core.TareaRechazada as e:
            return {"error": str(e)}

    def tarea_asignables(self, pid):
        """A quien se le puede asignar una tarea del proyecto: sus miembros con
        un rol asignable (solo personas) y cual de ellos es el usuario. Si
        ProyectosTIC no deja ver la lista, va vacia y se dice."""
        self._exigir_desbloqueo()
        pid = self._id(pid)
        if pid is None:
            raise ValueError("Proyecto no válido.")
        yo = self._id(core._user_id(estricto=True))
        try:
            return {"yo": yo, "personas": core.asignables(pid)}
        except core.requests.HTTPError as e:
            if getattr(e.response, "status_code", None) in (403, 404):
                return {"yo": yo, "personas": [],
                        "error": "ProyectosTIC no te deja ver a quién se puede asignar en este proyecto."}
            raise

    def nueva_tarea_crear(self, d):
        """Crea una tarea en ProyectosTIC y la deja en el desplegable (o en favoritas).
        d: {proyecto, titulo, tipo, padre, descripcion, estimado, asignar, asignado, favorita}
        asignado: el numero de la persona a la que se asigna; sin el, asignar
        (True) se la asigna al usuario."""
        self._exigir_desbloqueo()
        d = d or {}
        pid = self._id(d.get("proyecto"))
        if pid is None:
            return {"error": "Elige el proyecto de la tarea."}
        try:
            titulo = self._titulo_valido(d.get("titulo"))
            estimado = self._estimado(d.get("estimado"))
        except self._NoVale as e:
            return {"error": str(e)}
        otro = self._id(d.get("asignado"))
        if otro is not None and otro > 0:
            asignado = str(otro)
        else:
            asignado = core._user_id(estricto=True) if d.get("asignar") else None
        cuerpo = core.cuerpo_tarea(pid, titulo, self._id(d.get("tipo")), self._id(d.get("padre")),
                                   d.get("descripcion") or "", asignado, estimado=estimado)
        try:
            t = core.crear_tarea(cuerpo)
        except core.TareaRechazada as e:
            return {"error": str(e)}
        except (core.requests.ConnectionError, core.requests.Timeout):
            # sin respuesta no se sabe si llego: que no la repita a ciegas
            return {"error": "No se pudo conectar con ProyectosTIC. Antes de repetirla, "
                             "mira en ProyectosTIC si la tarea llegó a crearse."}
        # La tarea YA esta creada: lo que falle de aqui en adelante es local y
        # no puede devolverse como error (el usuario la crearia otra vez).
        aviso = None
        en_favoritas = False
        if d.get("favorita"):
            try:
                core.anadir_favorito(t)
                en_favoritas = True
            except Exception:   # noqa: BLE001  config.json bloqueado o sin sitio
                # si ya era favorita no se llega aqui: es la que se acaba de anadir
                core.FAVORITOS[:] = [f for f in core.FAVORITOS if int(f["id"]) != int(t["id"])]
                aviso = "La tarea se ha creado, pero no se pudo guardar en favoritas."
        if not en_favoritas and all(int(e["id"]) != t["id"] for e in self._extras):
            self._extras.insert(0, {"id": t["id"], "nombre": t["nombre"]})
        try:
            core.guardar_config_valores({"nueva_tarea_proyecto": pid})   # la proxima vez, el mismo
        except Exception:   # noqa: BLE001  solo es una comodidad: no se avisa
            pass
        r = {"ok": True, "tarea": t, "tareas": self.tareas()}
        if aviso:
            r["aviso"] = aviso
        return r

    # ---- plantillas de tarea: lo que rellena el dialogo de Nueva tarea ----
    def _plantilla_tarea(self, p):
        """Una plantilla de tarea tal como se guarda. Solo el nombre es
        obligatorio; en el titulo, un * marca lo que se cambia cada vez
        ("Incidencia de Iris con ticket: *"). Lanza _NoVale si no vale."""
        p = p if isinstance(p, dict) else {}
        nombre = self._en_una_linea(p.get("nombre"))
        if not nombre:
            raise self._NoVale("Ponle un nombre a la plantilla.")
        if len(nombre) > self.MAX_NOMBRE_PLANTILLA:
            raise self._NoVale(f"El nombre es demasiado largo: como mucho, {self.MAX_NOMBRE_PLANTILLA} letras.")
        titulo = self._en_una_linea(p.get("titulo"))
        if len(titulo) > self.MAX_TITULO:
            raise self._NoVale(f"El título es demasiado largo: como mucho, {self.MAX_TITULO} letras.")
        descripcion = p["descripcion"].strip() if isinstance(p.get("descripcion"), str) else ""
        if len(descripcion) > self.MAX_DESCRIPCION:
            raise self._NoVale("La descripción es demasiado larga para guardarla en una plantilla.")
        padre = p.get("padre") if isinstance(p.get("padre"), dict) else {}
        padre_id = self._id(padre.get("id"))
        return {"nombre": nombre, "titulo": titulo,
                "proyecto": self._id(p.get("proyecto")), "tipo": self._id(p.get("tipo")),
                "padre": ({"id": padre_id, "nombre": self._en_una_linea(padre.get("nombre"))}
                          if padre_id and padre_id > 0 else None),
                "estimado": self._estimado(p.get("estimado")), "descripcion": descripcion,
                "asignar": p.get("asignar") is True, "favorita": p.get("favorita") is True}

    def _plantillas_tarea(self):
        """Las plantillas de tarea guardadas (las que no valgan, fuera)."""
        guardadas = core.config_valor("plantillas_tarea")
        out = []
        for p in guardadas if isinstance(guardadas, list) else []:
            try:
                out.append(self._plantilla_tarea(p))
            except self._NoVale:
                pass
        return out

    def plantilla_tarea_guardar(self, p):
        """Guarda una plantilla de tarea: sustituye a la del mismo nombre o va al final."""
        self._exigir_desbloqueo()
        try:
            nueva = self._plantilla_tarea(p)
        except self._NoVale as e:
            return {"error": str(e)}
        lista = self._plantillas_tarea()
        iguales = [i for i, x in enumerate(lista) if x["nombre"].lower() == nueva["nombre"].lower()]
        if iguales:
            lista[iguales[0]] = nueva
        elif len(lista) >= self.MAX_PLANTILLAS_TAREA:
            return {"error": f"Ya tienes {self.MAX_PLANTILLAS_TAREA} plantillas de tarea: "
                             "borra alguna antes de guardar otra."}
        else:
            lista.append(nueva)
        core.guardar_config_valores({"plantillas_tarea": lista})
        return {"plantillas": lista}

    def plantilla_tarea_borrar(self, nombre):
        self._exigir_desbloqueo()
        nombre = str(nombre or "").strip().lower()
        lista = [p for p in self._plantillas_tarea() if p["nombre"].lower() != nombre]
        core.guardar_config_valores({"plantillas_tarea": lista})
        return {"plantillas": lista}

    # ---- modificar una tarea que ya existe ----
    SIN_RESPUESTA = "No se pudo conectar con ProyectosTIC."

    def tarea_datos(self, wp_id):
        """Lo que el dialogo de Modificar ensena de una tarea y lo que
        ProyectosTIC deja cambiarle (lo dice su formulario, que no cambia nada)."""
        self._exigir_desbloqueo()
        n = self._id(wp_id)
        if not n or n < 1:
            return {"error": "Elige la tarea."}
        try:
            w = core.tarea(n)
        except core.TareaRechazada as e:
            return {"error": str(e)}
        form = None
        if core.es_editable(w):
            try:
                form = core.formulario_cambio(n, w.get("lockVersion") or 0)
            except Exception:   # noqa: BLE001  si no responde se da por bueno: lo que no deje, lo dira al guardar
                form = None
        if w.get("id") is None:
            return {"error": "ProyectosTIC ha respondido, pero sin los datos de la tarea."}
        return core.datos_tarea(w, form)

    def _cambios_de(self, n, d):
        """Lo que cambia de la tarea n. d trae SOLO lo que cambia: titulo,
        descripcion, estimado ("" o None lo quita), padre (None: que no cuelgue
        de ninguna), asignado (None: sin asignar). Lanza _NoVale si no vale."""
        cambios = {}
        if "titulo" in d:
            cambios["titulo"] = self._titulo_valido(d["titulo"])
        if "descripcion" in d:
            cambios["descripcion"] = d["descripcion"].strip() if isinstance(d["descripcion"], str) else ""
        if "estimado" in d:
            cambios["estimado"] = self._estimado(d["estimado"])
        if "padre" in d:
            p = self._id(d["padre"])
            cambios["padre"] = p if p and p > 0 else None
            if cambios["padre"] == n:
                raise self._NoVale("Una tarea no puede colgar de sí misma.")
        if "asignado" in d:
            a = self._id(d["asignado"])
            cambios["asignado"] = a if a and a > 0 else None
        if not cambios:
            raise self._NoVale("No has cambiado nada.")
        return cambios

    def tarea_modificar(self, d):
        """Cambia una tarea de ProyectosTIC. d: {id, version} y lo que cambia."""
        self._exigir_desbloqueo()
        d = d if isinstance(d, dict) else {}
        n = self._id(d.get("id"))
        if not n or n < 1:
            return {"error": "Elige la tarea."}
        version = d.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            return {"error": "Vuelve a abrir la tarea antes de modificarla."}
        try:
            cambios = self._cambios_de(n, d)
            t = core.modificar_tarea(n, core.cuerpo_cambio(version, cambios))
        except (self._NoVale, core.TareaRechazada) as e:
            return {"error": str(e)}
        except (core.requests.ConnectionError, core.requests.Timeout):
            return {"error": f"{self.SIN_RESPUESTA} Antes de repetirlo, mira en ProyectosTIC "
                             "si el cambio llegó a guardarse."}
        # el nombre nuevo, tambien donde la app lo tiene guardado; el cambio YA
        # esta guardado en ProyectosTIC: lo local no puede dar error
        aviso = None
        for e in self._extras:
            if int(e["id"]) == t["id"]:
                e["nombre"] = t["nombre"]
        if any(int(f["id"]) == t["id"] and f.get("nombre") != t["nombre"] for f in core.FAVORITOS):
            for f in core.FAVORITOS:
                if int(f["id"]) == t["id"]:
                    f["nombre"] = t["nombre"]
            try:
                core.guardar_config_valor("favoritos", core.FAVORITOS)
            except Exception:   # noqa: BLE001  config.json bloqueado o sin sitio
                aviso = ("El cambio se ha guardado, pero no se pudo poner el nombre nuevo "
                         "en tus favoritas.")
        r = {"ok": True, "tarea": t, "tareas": self.tareas()}
        if aviso:
            r["aviso"] = aviso
        return r

    # ---- duplicar una tarea con las que cuelgan de ella ----
    def duplicar_plan(self, wp_id):
        """El arbol que se duplicaria: la tarea y todas las que cuelgan de ella
        (abiertas y cerradas), cada una con su tipo y de cual cuelga."""
        self._exigir_desbloqueo()
        n = self._id(wp_id)
        if not n or n < 1:
            return {"error": "Elige la tarea que quieres duplicar."}
        try:
            raiz = core.tarea(n)
        except core.TareaRechazada as e:
            return {"error": str(e)}
        try:
            cerrados = core.estados_cerrados()
        except Exception:   # noqa: BLE001  sin la lista de estados no se sabe cuales estan cerradas: se dan por abiertas
            cerrados = set()
        try:
            resto = core.descendientes(n, self.MAX_DUPLICAR - 1)
        except core.ArbolDemasiadoHondo as e:
            # demasiados niveles: se dice, en vez de duplicar un arbol cortado
            return {"error": str(e)}
        if resto is None:
            return {"error": f"De esta tarea cuelgan más de {self.MAX_DUPLICAR} tareas: "
                             "son demasiadas para duplicarlas desde aquí."}
        proyecto = (raiz.get("_links") or {}).get("project") or {}
        return {"raiz": n, "tareas": [core.nodo_plan(w, cerrados) for w in [raiz] + resto if w.get("id") is not None],
                "proyecto": {"id": core._id_de_href(proyecto.get("href")) if proyecto.get("href") else None,
                             "nombre": proyecto.get("title") or ""}}

    def duplicar_una(self, d):
        """Crea la copia de UNA tarea del arbol (la interfaz va de arriba abajo
        y dice de cual cuelga cada copia). d: {origen, proyecto, padre, titulo,
        tipo, estimado}. Se copian titulo, tipo, descripcion, prioridad y tiempo
        estimado; ni horas, ni asignacion, ni fechas. Sin avisos por correo."""
        self._exigir_desbloqueo()
        d = d if isinstance(d, dict) else {}
        origen, pid = self._id(d.get("origen")), self._id(d.get("proyecto"))
        if not origen or origen < 1:
            return {"error": "Falta la tarea de origen."}
        if pid is None:
            return {"error": "Elige el proyecto de destino."}
        padre = self._id(d.get("padre"))
        try:
            titulo = self._titulo_valido(d.get("titulo"))
            w = core.tarea(origen)
            cuerpo = core.cuerpo_copia(w, pid, titulo, self._id(d.get("tipo")), padre if padre and padre > 0 else None,
                                       d.get("estimado") is True)
            return {"ok": True, "tarea": core.crear_tarea(cuerpo, avisar=False)}
        except (self._NoVale, core.TareaRechazada) as e:
            return {"error": str(e)}
        except (core.requests.ConnectionError, core.requests.Timeout):
            return {"error": f"{self.SIN_RESPUESTA} Antes de seguir, mira en ProyectosTIC "
                             "si esta tarea llegó a crearse."}

    def _abrir_en_proyectostic(self, ruta):
        base = (core.BASE_URL or "").strip().rstrip("/")
        if not base.startswith(("https://", "http://")):
            raise ValueError("La dirección de ProyectosTIC no es válida.")
        webbrowser.open(base + ruta)
        return {"ok": True}

    def abrir_tarea(self, wp_id):
        """Solo la tarea en ProyectosTIC (el JS no puede abrir URLs arbitrarias)."""
        self._exigir_desbloqueo()
        n = self._id(wp_id)
        if not n or n < 1:
            raise ValueError("Número no válido.")
        return self._abrir_en_proyectostic(f"/work_packages/{n}")

    def abrir_alta_tarea(self, pid, tipo=None):
        """La pagina de ProyectosTIC para dar de alta una tarea en ese proyecto."""
        self._exigir_desbloqueo()
        n, t = self._id(pid), self._id(tipo)
        if not n or n < 1:
            raise ValueError("Número no válido.")
        return self._abrir_en_proyectostic(f"/projects/{n}/work_packages/new" + (f"?type={t}" if t else ""))

    # ---- copiar dia / semana anterior ----
    def _copiar(self, pares, saltar_no_laborables):
        """pares: [(iso_destino, apuntes_origen)]. Nunca a ciegas: un dia que no
        se pudo leer se salta (podria duplicar), igual que la app de verdad.
        Un dia de teletrabajo con INARI tambien se salta (como Completar y la
        plantilla de semana): ese dia se pinta con INARI, asi que lo creado en
        ProyectosTIC no se veria y se podria duplicar sin saberlo."""
        creados = saltados = errores = dias_inari = 0
        ultimo = ""
        deshacer = []
        con_inari = destinos.configurado()
        for iso, apuntes in pares:
            if con_inari and core.es_teletrabajo(iso):
                # aparte: no es que "ya existieran" (la interfaz lo decia asi)
                dias_inari += 1
                continue
            if saltar_no_laborables and core.es_no_laborable(iso):
                saltados += len(apuntes)
                continue
            existentes = self._cache.get(iso)
            if existentes is None:
                errores += len(apuntes)
                ultimo = (f"no se pudieron leer los apuntes del "
                          f"{dt.date.fromisoformat(iso).strftime('%d/%m')}; se ha saltado")
                continue
            for a in apuntes:
                if any(str(e.get("wp_id")) == str(a["wp_id"]) for e in existentes):
                    saltados += 1
                    continue
                try:
                    nuevo = core.crear_entrada(iso, a["wp_id"], a["horas"], a["comentario"],
                                               a["actividad"])
                    if nuevo:
                        deshacer.append({"tipo": "borrar", "id": nuevo})
                    creados += 1
                except Exception as e:
                    errores += 1
                    ultimo = str(e)
        self._apilar(f"copiar {creados} apunte(s)", deshacer)
        return {"creados": creados, "saltados": saltados, "errores": errores,
                "dias_inari": dias_inari,
                "ultimo": ultimo, "puede_deshacer": bool(deshacer), "quedan": len(self._pila)}

    def preparar_copia_dia(self, dias_iso, origen=None):
        """Busca el ultimo dia laborable con horas (14 dias atras) antes del
        primero marcado; con origen (Ctrl+C / Ctrl+V), copia ESE dia. Devuelve
        el resumen para confirmar, o {'vacio': ...}."""
        if not dias_iso:
            return {"error": "Marca al menos un día de destino."}
        # los de teletrabajo con INARI no se ofrecen: _copiar los saltaria igual
        con_inari = destinos.configurado()
        dias_iso = [i for i in dias_iso if not (con_inari and core.es_teletrabajo(i))]
        if not dias_iso:
            return {"error": "Esos días son de teletrabajo con INARI: ahí no se copia "
                             "(se rellenan con INARI)."}
        if origen:
            o = dt.date.fromisoformat(origen)
            apuntes = [a for a in core.entradas_dia(origen) if a.get("destino", "op") == "op"]
            if not apuntes:
                return {"vacio": f"El {o.strftime('%d/%m')} ya no tiene apuntes que copiar."}
            destino = sorted(i for i in dias_iso if i != origen)
            if not destino:
                return {"error": "Elige otro día: no se puede pegar un día sobre sí mismo."}
            self._copia = ("dia", [(i, apuntes) for i in destino])
            return {"origen": f"{core.DIAS_ES[o.weekday()]} {o.strftime('%d/%m')}",
                    "lineas": [f"{_horas(a['horas'])}  {a['wp_titulo']}" for a in apuntes],
                    "n": len(apuntes), "dias": len(destino)}
        primero = dt.date.fromisoformat(min(dias_iso))
        d = primero - dt.timedelta(days=1)
        for _ in range(14):
            if d.weekday() < 5:
                apuntes = core.entradas_dia(d.isoformat())
                if apuntes:
                    self._copia = ("dia", [(i, apuntes) for i in sorted(dias_iso)])
                    return {"origen": f"{core.DIAS_ES[d.weekday()]} {d.strftime('%d/%m')}",
                            "lineas": [f"{_horas(a['horas'])}  {a['wp_titulo']}"
                                       for a in apuntes],
                            "n": len(apuntes), "dias": len(dias_iso)}
            d -= dt.timedelta(days=1)
        return {"vacio": f"No hay apuntes en los 14 días anteriores al "
                         f"{primero.strftime('%d/%m')}."}

    def preparar_copia_dias(self, origenes, dias_iso):
        """Pegar VARIOS dias copiados (Ctrl+C con varios marcados) en otros: lee
        lo que tienen ahora, los empareja (emparejar_copia) y deja la copia
        preparada, con una linea por par para la confirmacion. Los copiados
        que ya no tienen apuntes no cuentan."""
        self._copia = None        # si esta no sale, que no quede la de antes
        if not origenes:
            return {"error": "No hay ningún día copiado."}
        if not dias_iso:
            return {"error": "Marca al menos un día de destino."}
        por_dia = {}
        for o in sorted(set(origenes)):
            apuntes = [a for a in core.entradas_dia(o) if a.get("destino", "op") == "op"]
            if apuntes:
                por_dia[o] = apuntes
        if not por_dia:
            return {"vacio": "Los días copiados ya no tienen apuntes que copiar."}
        con_inari = destinos.configurado()
        pares = emparejar_copia(
            por_dia, dias_iso,
            lambda d: (d.weekday() < 5 and core.objetivo_de(d) > 0
                       and not (con_inari and core.es_teletrabajo(d.isoformat()))))
        if not pares:
            return {"error": "Elige otros días: no se puede pegar un día sobre sí mismo."}
        # los destinos se leen SIEMPRE ahora, tambien los ya cargados: pueden
        # no estar a la vista (la semana siguiente) y lo recordado de ellos
        # quedarse viejo (un pegado anterior no lo apunta); sin saber lo que
        # ya tienen se duplicaria. Solo se respeta lo cargado de un dia de
        # teletrabajo con INARI (sus slots).
        faltan = sorted({d for _, d in pares
                         if not (d in self._cache and con_inari and core.es_teletrabajo(d))})
        if faltan:
            try:
                leidos = {}
                for a in core.entradas_rango(faltan[0], faltan[-1]):
                    leidos.setdefault(a["fecha"], []).append(a)
            except Exception as e:
                return {"error": diagnostico_conexion(e)["titulo"]}
            for d in faltan:
                self._cache[d] = [dict(a, destino="op") for a in leidos.get(d, [])]

        def largo(iso):
            f = dt.date.fromisoformat(iso)
            return f"{(core.DIAS_ES + ['Sábado', 'Domingo'])[f.weekday()]} {f.strftime('%d/%m')}"
        self._copia = ("dia", [(d, por_dia[o]) for o, d in pares])
        return {"n": sum(len(por_dia[o]) for o, _ in pares), "dias": len(pares),
                "lineas": [f"{largo(o)} → {largo(d)}: {len(por_dia[o])} apunte(s), "
                           f"{_horas(sum(a['horas'] for a in por_dia[o]))}" for o, d in pares],
                "pares": [{"origen": o, "destino": d} for o, d in pares]}

    def preparar_copia_semana(self, lunes_iso):
        lunes = dt.date.fromisoformat(lunes_iso)
        destino = [lunes + dt.timedelta(days=i) for i in range(5)]
        origen = [d - dt.timedelta(days=7) for d in destino]
        leidos = {d.isoformat(): core.entradas_dia(d.isoformat()) for d in origen}
        total = sum(len(v) for v in leidos.values())
        if not total:
            return {"vacio": f"La semana del {origen[0].strftime('%d/%m')} no tiene apuntes."}
        self._copia = ("semana", [(destino[i].isoformat(), leidos[o.isoformat()])
                                  for i, o in enumerate(origen)])
        return {"origen": origen[0].strftime("%d/%m"), "n": total,
                "lineas": [f"{core.DIAS_ES[i]}: {len(leidos[o.isoformat()])} apunte(s), "
                           f"{_horas(sum(a['horas'] for a in leidos[o.isoformat()]))}"
                           for i, o in enumerate(origen) if leidos[o.isoformat()]]}

    def ejecutar_copia(self):
        if not self._copia:
            return {"error": "No hay ninguna copia preparada."}
        tipo, pares = self._copia
        self._copia = None
        return self._copiar(pares, saltar_no_laborables=(tipo == "semana"))

    # ---- plantillas ----
    def plantillas(self):
        """De dia (apuntes) y de semana (dias: lunes..viernes)."""
        out = []
        for p in core.PLANTILLAS:
            semana = bool(p.get("semana"))
            aps = ([a for d in p.get("dias", []) for a in d] if semana else p.get("apuntes", []))
            out.append({"nombre": p["nombre"], "n": len(aps), "semana": semana,
                        "total": _horas(sum(a.get("horas", 0) for a in aps))})
        return out

    def guardar_plantilla_semana(self, lunes_iso, nombre):
        """La semana (lunes a viernes) tal como esta en ProyectosTIC, cada dia
        con sus apuntes: para aplicarla entera a otra semana."""
        nombre = (nombre or "").strip()
        if not nombre:
            return {"error": "Ponle un nombre a la plantilla."}
        try:
            lunes = dt.date.fromisoformat(lunes_iso)
        except (TypeError, ValueError):
            return {"error": "Semana no válida."}
        lunes -= dt.timedelta(days=lunes.weekday())
        try:
            apuntes = core.entradas_rango(lunes.isoformat(), (lunes + dt.timedelta(days=4)).isoformat())
        except Exception as e:
            return {"error": diagnostico_conexion(e)["titulo"]}
        if not apuntes:
            return {"error": "Esa semana no tiene apuntes de ProyectosTIC que guardar."}
        dias = [[] for _ in range(5)]
        for a in apuntes:
            i = (dt.date.fromisoformat(a["fecha"]) - lunes).days
            if 0 <= i < 5:
                dias[i].append({"id": a["wp_id"], "nombre": a["wp_titulo"], "horas": a["horas"],
                                "comentario": a["comentario"], "actividad": a["actividad"]})
        core.guardar_plantilla_semana(nombre, dias)
        return {"ok": True, "n": sum(len(d) for d in dias),
                "total": _horas(sum(a["horas"] for d in dias for a in d))}

    def aplicar_plantilla_semana(self, nombre, lunes_iso):
        """Cada dia de la plantilla, a su dia de esa semana. Como al copiar la
        semana anterior: se saltan los dias no laborables y las tareas que ya
        tengan apunte ese dia. Un solo Deshacer."""
        p = next((x for x in core.PLANTILLAS if x.get("nombre") == nombre and x.get("semana")), None)
        if p is None:
            return {"error": "Esa plantilla de semana ya no existe."}
        try:
            lunes = dt.date.fromisoformat(lunes_iso)
        except (TypeError, ValueError):
            return {"error": "Semana no válida."}
        lunes -= dt.timedelta(days=lunes.weekday())
        fechas = [(lunes + dt.timedelta(days=i)).isoformat() for i in range(5)]
        # lo que ya hay esa semana, leido ahora (puede no ser la que esta en pantalla)
        try:
            por_dia = {}
            for a in core.entradas_rango(fechas[0], fechas[-1]):
                por_dia.setdefault(a["fecha"], []).append(a)
        except Exception as e:
            return {"error": diagnostico_conexion(e)["titulo"]}
        con_inari = destinos.configurado()
        pares = []
        for iso, dia in zip(fechas, (p.get("dias") or []) + [[]] * 5):
            if not dia or (con_inari and core.es_teletrabajo(iso)):
                continue
            self._cache[iso] = [dict(a, destino="op") for a in por_dia.get(iso, [])]
            pares.append((iso, [{"wp_id": a["id"], "horas": a["horas"],
                                 "comentario": a.get("comentario", ""), "actividad": a.get("actividad")}
                                for a in dia]))
        if not pares:
            return {"error": "Esa plantilla no tiene apuntes para los días de esa semana."}
        return self._copiar(pares, True)

    def guardar_plantilla_dia(self, iso, nombre):
        nombre = (nombre or "").strip()
        apuntes = [a for a in (self._cache.get(iso) or []) if a.get("destino", "op") == "op"]
        if not nombre:
            return {"error": "Ponle un nombre a la plantilla."}
        if not apuntes:
            return {"error": "Ese día no tiene apuntes de ProyectosTic que guardar."}
        core.guardar_plantilla(nombre, [
            {"id": a["wp_id"], "nombre": a["wp_titulo"], "horas": a["horas"],
             "comentario": a["comentario"], "actividad": a["actividad"]} for a in apuntes])
        return {"ok": True, "n": len(apuntes)}

    def aplicar_plantilla(self, nombre, dias_iso):
        p = next((x for x in core.PLANTILLAS if x.get("nombre") == nombre), None)
        if p is None:
            return {"error": "Esa plantilla ya no existe."}
        if p.get("semana"):
            return {"error": "Esa plantilla es de una semana entera: aplícala a la semana."}
        if not dias_iso:
            return {"error": "Marca al menos un día de destino."}
        apuntes = [{"wp_id": a["id"], "horas": a["horas"],
                    "comentario": a.get("comentario", ""), "actividad": a.get("actividad")}
                   for a in p.get("apuntes", [])]
        return self._copiar([(i, apuntes) for i in sorted(dias_iso)], False)

    def eliminar_plantilla(self, nombre):
        core.eliminar_plantilla(nombre)
        return self.plantillas()

    # ---- estadisticas: semana, mes o año (una consulta por rango) ----
    MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
    MAX_TAREAS_ESTAD = 8

    def estadisticas(self, periodo="mes", ref=None, hoy=None):
        """El panel de estadisticas: horas, jornada cumplida, media, horas de
        mas, tareas y actividades mas hechas, el año mes a mes y detalles
        (racha, teletrabajo, guardias, incompletos, permisos). Lo que cuenta
        para "cumplida" llega hasta hoy; las tareas, todo el periodo."""
        hoy = hoy or dt.date.today()
        try:
            r = dt.date.fromisoformat(ref) if ref else hoy
        except (TypeError, ValueError):
            r = hoy
        if periodo == "semana":
            desde = r - dt.timedelta(days=r.weekday())
            hasta = desde + dt.timedelta(days=4)
            titulo = f"Semana del {desde.strftime('%d/%m')} al {hasta.strftime('%d/%m/%Y')}"
        elif periodo == "anio":
            desde, hasta = dt.date(r.year, 1, 1), dt.date(r.year, 12, 31)
            titulo = str(r.year)
        else:
            periodo = "mes"
            desde = dt.date(r.year, r.month, 1)
            hasta = dt.date(r.year, r.month, calendar.monthrange(r.year, r.month)[1])
            titulo = f"{self.MESES[r.month - 1].capitalize()} {r.year}"
        try:
            apuntes = core.entradas_rango(desde.isoformat(), hasta.isoformat())
        except Exception as e:
            return {"error": diagnostico_conexion(e)["titulo"]}
        por_dia = {}
        for a in apuntes:
            por_dia.setdefault(a["fecha"], []).append(a)
        acts = actividades_de_permiso()
        con_inari = destinos.configurado()
        obj_total = obj_periodo = reg_hoy = reg_finde = exceso = faltan = permisos = 0.0
        dias_lab = incompletos = racha = tele = guardias = 0
        lista_incompletos = []
        obj_mes, reg_mes = collections.Counter(), collections.Counter()
        d = desde
        while d <= hasta:
            iso = d.isoformat()
            ap = por_dia.get(iso, [])
            reg = horas_dia(ap)
            reg_mes[d.month] += reg
            if d.weekday() >= 5 and d <= hoy:
                # sabado o domingo ya pasado: lo puesto para compensar cuenta
                # para "Al dia" (como antes, cuando se comparaba con el total)
                reg_finde += reg
            # objetivo del periodo entero (tambien lo que queda por venir)
            if d.weekday() < 5 and not (con_inari and core.es_teletrabajo(iso)):
                obj_periodo += objetivo_dia(d, ap, acts)
            if d.weekday() < 5 and d <= hoy:
                tele += core.es_teletrabajo(iso)
                guardias += core.es_guardia(iso)
                if not core.es_no_laborable(iso):
                    permisos += core.horas_permiso(iso)
                # teletrabajo con INARI: sus horas no estan en ProyectosTIC
                if not (con_inari and core.es_teletrabajo(iso)):
                    obj = objetivo_dia(d, ap, acts)
                    obj_mes[d.month] += obj
                    obj_total += obj
                    reg_hoy += reg
                    exceso += max(0.0, reg - obj)
                    if obj:
                        dias_lab += 1
                        if reg < obj - 0.001:
                            incompletos += 1
                            faltan += obj - reg
                            racha = 0
                            lista_incompletos.append({
                                "iso": iso, "dia": f"{core.DIAS_ES[d.weekday()]} {d.strftime('%d/%m')}",
                                "horas": f"{_horas(reg)} / {_horas(obj)}"})
                        else:
                            racha += 1
            d += dt.timedelta(days=1)
        # lo registrado, dia a dia a centesimas (como la tarjeta): con minutos
        # sueltos la suma cruda quedaba un pelo por debajo y salia "Te faltan 0h"
        total = sum(horas_dia(v) for v in por_dia.values())
        horas_t, nombres = collections.Counter(), {}
        for a in apuntes:
            k = str(a.get("wp_id") or a["wp_titulo"])
            horas_t[k] += a["horas"]
            nombres[k] = a["wp_titulo"]
        horas_a = collections.Counter()
        for a in apuntes:
            horas_a[a.get("actividad") or "Sin actividad"] += a["horas"]
        pct = lambda h: round(100 * h / total) if total else 0
        tareas = [{"wp_id": k, "nombre": nombres[k], "horas": round(h, 2), "horas_txt": _horas(h), "pct": pct(h)}
                  for k, h in horas_t.most_common(self.MAX_TAREAS_ESTAD)]
        otras = total - sum(t["horas"] for t in tareas)
        if len(horas_t) > self.MAX_TAREAS_ESTAD and otras > 0.001:
            tareas.append({"wp_id": "", "nombre": f"Otras {len(horas_t) - self.MAX_TAREAS_ESTAD}",
                           "horas": round(otras, 2), "horas_txt": _horas(otras), "pct": pct(otras)})
        actividades = [{"nombre": k, "horas_txt": _horas(h), "pct": pct(h)} for k, h in horas_a.most_common()]
        meses = []
        if periodo == "anio":
            for m in range(1, 13):
                if dt.date(r.year, m, 1) > hoy:
                    estado = "futuro"
                elif not obj_mes[m]:
                    estado = "nolab"
                else:
                    estado = "completo" if reg_mes[m] >= obj_mes[m] - 0.001 else "parcial"
                meses.append({"mes": self.MESES_CORTOS[m - 1], "reg": round(reg_mes[m], 2),
                              "obj": round(obj_mes[m], 2), "estado": estado,
                              "texto": f"{_horas(reg_mes[m])} de {_horas(obj_mes[m])}"})
        permisos += sum(a["horas"] for a in apuntes
                        if str(a.get("actividad") or "").strip().lower() in acts)
        # "Como va" (lo que era el Resumen del mes): lo registrado frente al
        # objetivo hasta hoy y al del periodo entero. "Al dia" compara lo puesto
        # hasta hoy (no lo ya imputado en dias que vienen) con el objetivo hasta hoy;
        # las horas de un fin de semana ya pasado, en ProyectosTIC, tambien cuentan
        puesto = reg_hoy + reg_finde
        al_dia = puesto >= obj_total - 0.001
        return {
            "como_va": {"al_dia": al_dia, "objetivo_hoy": _horas(obj_total), "objetivo_periodo": _horas(obj_periodo),
                        "frac": round(max(0.0, min(total / obj_periodo if obj_periodo else 0.0, 1.0)), 3),
                        "estado": "Al día ✔" if al_dia else f"Te faltan {_horas(obj_total - puesto)} para estar al día",
                        "incompletos": lista_incompletos},
            "periodo": periodo, "titulo": titulo, "desde": desde.isoformat(), "hasta": hasta.isoformat(),
            "total": _horas(total), "cumplida": round(100 * reg_hoy / obj_total) if obj_total else None,
            "media": _horas(reg_hoy / dias_lab) if dias_lab else "—",
            "exceso": _horas(exceso), "tareas": tareas, "actividades": actividades, "meses": meses,
            "detalles": {"racha": racha, "teletrabajo": tele, "guardias": guardias,
                         "incompletos": incompletos, "faltan": _horas(faltan), "permisos": _horas(permisos)},
        }

    # ---- por completar: los dias sin imputar del año, para rellenarlos en bloque ----
    ANIOS_ATRAS_PENDIENTES = 3

    def por_completar(self, anio=None, hoy=None):
        """Los dias laborables del año, hasta AYER, con menos horas que su
        objetivo (los mismos que "Cómo va" de Estadisticas): festivos,
        vacaciones, permisos y teletrabajo con INARI no cuentan. Una consulta
        por rango; deja esos dias en la cache, para que completar, copiar y
        las plantillas sepan lo que ya tienen. 'modelo': el ultimo dia
        completo, para copiarlo."""
        hoy = hoy or dt.date.today()
        try:
            anio = int(anio or hoy.year)
        except (TypeError, ValueError):
            anio = hoy.year
        anio = max(hoy.year - self.ANIOS_ATRAS_PENDIENTES, min(anio, hoy.year))
        desde = dt.date(anio, 1, 1)
        hasta = min(dt.date(anio, 12, 31), hoy - dt.timedelta(days=1))
        base = {"anio": anio, "titulo": f"Por completar · {anio}", "dias": [], "n": 0, "falta": "0h",
                "modelo": None, "anterior": anio > hoy.year - self.ANIOS_ATRAS_PENDIENTES,
                "siguiente": anio < hoy.year, "frac": 0.0, "excesos": [], "n_excesos": 0, "sobra": "0h",
                "meses": self._fichas_meses(anio, hasta, {}, {}, {}, {})}
        if hasta < desde:
            return base
        try:
            apuntes = core.entradas_rango(desde.isoformat(), hasta.isoformat())
        except Exception as e:
            return {**base, "error": diagnostico_conexion(e)["titulo"]}
        por_dia = {}
        for a in apuntes:
            por_dia.setdefault(a["fecha"], []).append(a)
        acts = actividades_de_permiso()
        con_inari = destinos.configurado()
        dias, total, modelo, excesos = [], 0.0, None, []
        obj_mes, cub_mes = collections.Counter(), collections.Counter()
        n_mes, falta_mes = collections.Counter(), collections.Counter()
        d = desde
        while d <= hasta:
            iso = d.isoformat()
            # teletrabajo con INARI: sus horas no estan en ProyectosTIC
            if d.weekday() < 5 and not (con_inari and core.es_teletrabajo(iso)):
                ap = por_dia.get(iso, [])
                obj = objetivo_dia(d, ap, acts)
                reg = horas_dia(ap)
                obj_mes[d.month] += obj
                cub_mes[d.month] += min(reg, obj)     # lo de mas un dia no tapa el hueco de otro
                if obj and reg < obj - 0.001:
                    falta = round(obj - reg, 2)
                    total += falta
                    n_mes[d.month] += 1
                    falta_mes[d.month] += falta
                    self._cache[iso] = [dict(a, destino="op") for a in ap]
                    dias.append({"iso": iso, "mes": d.month,
                                 "dia": f"{core.DIAS_ES[d.weekday()]} {d.strftime('%d/%m')}",
                                 "reg": round(reg, 2), "obj": round(obj, 2), "falta": falta,
                                 "texto": f"{_horas(reg)} de {_horas(obj)}", "falta_txt": _horas(falta),
                                 "vacio": not ap, "guardia": core.es_guardia(iso),
                                 "teletrabajo": core.es_teletrabajo(iso)})
                elif obj and ap and reg <= obj + 0.001:
                    modelo = iso
                # te pasas: mas horas que la jornada (o horas en un dia no
                # laborable que no es de guardia): a menudo, un apunte repetido
                if ap and reg > obj + 0.001 and (obj or not core.es_guardia(iso)):
                    excesos.append(self._exceso(d, ap, reg, obj))
                    # en la cache: quitar un apunte desde la lista se puede deshacer
                    self._cache[iso] = [dict(a, destino="op") for a in ap]
            d += dt.timedelta(days=1)
        obj_t = sum(obj_mes.values())
        return {**base, "dias": dias, "n": len(dias), "falta": _horas(total), "modelo": modelo,
                "excesos": excesos, "n_excesos": len(excesos),
                "sobra": _horas(sum(x["sobra"] for x in excesos)),
                "frac": round(sum(cub_mes.values()) / obj_t, 3) if obj_t else 1.0,
                "meses": self._fichas_meses(anio, hasta, obj_mes, cub_mes, n_mes, falta_mes)}

    @staticmethod
    def _exceso(d, ap, reg, obj):
        iso = d.isoformat()
        veces = collections.Counter((str(a.get("wp_id")), a.get("actividad") or "") for a in ap)
        return {"iso": iso, "mes": d.month, "dia": f"{core.DIAS_ES[d.weekday()]} {d.strftime('%d/%m')}",
                "reg": round(reg, 2), "obj": round(obj, 2), "sobra": round(reg - obj, 2),
                "sobra_txt": _horas(reg - obj), "texto": f"{_horas(reg)} de {_horas(obj)}",
                "nolab": not obj, "motivo": (core.motivo_no_laborable(iso) or "permiso") if not obj else "",
                "duplicado": any(n > 1 for n in veces.values()),
                # repetido: la misma tarea y actividad mas de una vez ese dia;
                # justo: quitandolo, el dia queda en su jornada exacta
                "apuntes": [{"id": str(a.get("id", "")), "tarea": a.get("wp_titulo", ""),
                             "horas": a["horas"], "horas_txt": _horas(a["horas"]),
                             "actividad": a.get("actividad") or "", "comentario": a.get("comentario") or "",
                             "repetido": veces[(str(a.get("wp_id")), a.get("actividad") or "")] > 1,
                             "justo": abs(round(a["horas"], 2) - round(reg - obj, 2)) < 0.001} for a in ap]}

    def _fichas_meses(self, anio, hasta, obj_mes, cub_mes, n_mes, falta_mes):
        """Una ficha por mes: 'pendiente' (con dias por completar), 'completo',
        'nolab' (sin dias laborables) o 'futuro' (aun no ha empezado)."""
        out = []
        for m in range(1, 13):
            if dt.date(anio, m, 1) > hasta:
                estado = "futuro"
            elif n_mes.get(m):
                estado = "pendiente"
            elif not obj_mes.get(m):
                estado = "nolab"
            else:
                estado = "completo"
            obj = obj_mes.get(m, 0.0)
            out.append({"mes": m, "nombre": self.MESES[m - 1].capitalize(), "estado": estado,
                        "n": n_mes.get(m, 0), "falta": _horas(falta_mes.get(m, 0.0)),
                        "frac": round(cub_mes.get(m, 0.0) / obj, 3) if obj else (0.0 if estado == "futuro" else 1.0)})
        return out

    def completar_dias(self, dias_iso, wp_id, actividad="", comentario="", reparto=None):
        """Completa cada dia con lo que le falta: con UNA tarea, o repartido
        entre varias (reparto = [{wp_id, actividad, peso}], p. ej. 70/30), a
        cuartos de hora y sumando justo lo que falta. Lo que falta se calcula
        ahora, con lo que haya en ProyectosTIC (no con lo que se pinto hace un
        rato). Todo va en una sola accion de Deshacer.
        Uno cada vez: dos a la vez (dos clics en "Completar hoy con..." de la
        bandeja con ProyectosTIC lento, o bandeja y ventana) leian la misma
        falta y la fichaban dos veces."""
        if not self._candado_completar.acquire(blocking=False):
            return {"error": "Ya se está completando: espera a que acabe y mira el resultado."}
        try:
            return self._completar_dias(dias_iso, wp_id, actividad, comentario, reparto)
        finally:
            self._candado_completar.release()

    def _completar_dias(self, dias_iso, wp_id, actividad, comentario, reparto):
        dias = sorted({str(i) for i in dias_iso or []})
        if not dias:
            return {"error": "Marca al menos un día."}
        partes = []
        for p in (reparto or [{"wp_id": wp_id, "actividad": actividad, "peso": 1}]):
            try:
                wp, peso = int(p.get("wp_id")), float(p.get("peso") or 0)
            except (TypeError, ValueError, AttributeError):
                return {"error": "Elige la tarea con la que completar."}
            if peso > 0:
                partes.append((wp, p.get("actividad") or "", peso))
        if not partes:
            return {"error": "Elige la tarea con la que completar."}
        try:
            apuntes = core.entradas_rango(dias[0], dias[-1])
        except Exception as e:
            return {"error": diagnostico_conexion(e)["titulo"]}
        por_dia = {}
        for a in apuntes:
            por_dia.setdefault(a["fecha"], []).append(a)
        acts = actividades_de_permiso()
        con_inari = destinos.configurado()
        comentario = (comentario or "").strip()
        guardia_auto = comentario == core.comentario_guardia()
        creados = saltados = errores = n_apuntes = 0
        ultimo, horas, fallidos, hechos, deshacer = "", 0.0, [], [], []
        for iso in dias:
            d = dt.date.fromisoformat(iso)
            ap = por_dia.get(iso, [])
            if d.weekday() >= 5 or core.es_no_laborable(iso) or (con_inari and core.es_teletrabajo(iso)):
                saltados += 1
                continue
            self._cache[iso] = [dict(a, destino="op") for a in ap]
            # con una actividad de permiso, el objetivo es el de la jornada oficial
            obj = objetivo_dia(d, ap + [{"actividad": act} for _wp, act, _p in partes], acts)
            falta = round(obj - horas_dia(ap), 2)
            if falta <= 0.001:
                saltados += 1
                continue
            if core.es_guardia(iso):
                com = comentario or core.comentario_guardia()
            else:
                com = "" if guardia_auto else comentario
            hecho = False
            for (wp, act, _p), h in zip(partes, repartir(falta, [p for _w, _a, p in partes])):
                if h <= 0.001:
                    continue
                try:
                    nuevo = core.crear_entrada(iso, wp, h, com, act or None)
                    if nuevo:
                        deshacer.append({"tipo": "borrar", "id": nuevo})
                    n_apuntes += 1
                    horas += h
                    hecho = True
                except Exception as e:
                    errores += 1
                    ultimo = str(e)
                    if _dia_corto(iso) not in fallidos:
                        fallidos.append(_dia_corto(iso))
            if hecho:
                creados += 1
                hechos.append(iso)
        if creados:
            for wp, act, _p in partes:
                self._recordar(wp, comentario, act)
        texto = (f"completar {creados} días ({_horas(horas)})" if creados > 1
                 else f"completar el {_dia_corto((hechos or dias)[0])}")
        if len(partes) > 1:
            texto += f" entre {len(partes)} tareas"
        self._apilar(texto, deshacer)
        return {"creados": creados, "apuntes": n_apuntes, "saltados": saltados, "errores": errores,
                "ultimo": ultimo, "fallidos": fallidos, "horas": _horas(horas),
                "puede_deshacer": bool(deshacer), "quedan": len(self._pila)}

    # ---- buscar en los apuntes del año ----
    MAX_BUSQUEDA = 300

    def buscar_apuntes(self, texto, anio=None, hoy=None):
        """Los apuntes del año cuyo comentario, tarea, actividad o fecha
        (dd/mm) contienen TODAS las palabras buscadas (sin tildes ni
        mayusculas). Los mas recientes primero. Una consulta por rango."""
        hoy = hoy or dt.date.today()
        palabras = _sin_tildes(texto or "").split()
        try:
            anio = int(anio or hoy.year)
        except (TypeError, ValueError):
            anio = hoy.year
        base = {"anio": anio, "resultados": [], "n": 0, "total": "0h", "recortado": False}
        if not palabras or len("".join(palabras)) < 2:
            return base
        desde, hasta = dt.date(anio, 1, 1), min(dt.date(anio, 12, 31), hoy)
        if hasta < desde:
            return base
        try:
            apuntes = core.entradas_rango(desde.isoformat(), hasta.isoformat())
        except Exception as e:
            return {**base, "error": diagnostico_conexion(e)["titulo"]}
        out = []
        for a in apuntes:
            d = dt.date.fromisoformat(a["fecha"])
            heno = _sin_tildes(f"{a.get('wp_titulo', '')} {a.get('wp_id') or ''} {a.get('actividad') or ''} "
                               f"{a.get('comentario') or ''} {d.strftime('%d/%m')} {core.DIAS_ES[d.weekday()]}")
            if all(p in heno for p in palabras):
                out.append({"iso": a["fecha"], "dia": f"{core.DIAS_ES[d.weekday()]} {d.strftime('%d/%m')}",
                            "horas": a["horas"], "horas_txt": _horas(a["horas"]), "tarea": a.get("wp_titulo", ""),
                            "actividad": a.get("actividad") or "", "comentario": a.get("comentario") or ""})
        out.sort(key=lambda x: x["iso"], reverse=True)
        total = sum(x["horas"] for x in out)
        return {**base, "resultados": out[:self.MAX_BUSQUEDA], "n": len(out), "total": _horas(total),
                "recortado": len(out) > self.MAX_BUSQUEDA}

    def comentarios_tareas(self, hoy=None):
        """Los comentarios que has usado con cada tarea en el ultimo año, para
        ofrecerlos en el campo Comentario. Una consulta por rango; es una
        ayuda: sin conexion no hay sugerencias, y no se avisa."""
        hoy = hoy or dt.date.today()
        desde = hoy - dt.timedelta(days=DIAS_COMENTARIOS)
        try:
            apuntes = core.entradas_rango(desde.isoformat(), hoy.isoformat())
        except Exception:
            return {"por_tarea": {}}
        return {"por_tarea": comentarios_por_tarea(apuntes, core.comentario_guardia() or "")}

    # (resumen_mes ya no existe: "Como va" de Estadisticas y la franja, con
    # resumen_franja, lo sustituyeron y la interfaz no lo llamaba)

    # ---- exportar CSV ----
    def exportar_csv(self, desde, hasta):
        try:
            d1, d2 = dt.date.fromisoformat(desde), dt.date.fromisoformat(hasta)
        except (TypeError, ValueError):
            return {"error": "Elige las dos fechas."}
        if d2 < d1:
            d1, d2 = d2, d1
        apuntes = sorted(core.entradas_rango(d1.isoformat(), d2.isoformat()),
                         key=lambda a: a["fecha"])
        if not apuntes:
            return {"error": "No hay apuntes en ese rango."}
        ruta = self._pedir_ruta(f"horas_{d1.isoformat()}_a_{d2.isoformat()}.csv")
        if not ruta:
            return {"cancelado": True}
        total = sum(a["horas"] for a in apuntes)
        try:
            fh = open(ruta, "w", encoding="utf-8-sig", newline="")
        except OSError as e:
            return {"error": "No se pudo guardar el CSV: si lo tienes abierto en Excel, "
                             f"ciérralo y vuelve a exportar ({e.strerror or e})."}
        with fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["Fecha", "Horas", "Tarea", "Actividad", "Comentario"])
            for a in apuntes:
                w.writerow([a["fecha"], core.horas_csv(a["horas"]), a["wp_titulo"],
                            a["actividad"], a["comentario"]])
            w.writerow([])
            w.writerow(["", core.horas_csv(total), "TOTAL"])
        self._ultima_exportacion = ruta
        return {"ruta": ruta, "n": len(apuntes), "total": _horas(total)}

    def _pedir_ruta(self, nombre, tipos=("CSV (Excel) (*.csv)",), abrir=False):
        import webview
        if abrir:
            res = self._ventana.create_file_dialog(webview.FileDialog.OPEN, file_types=tipos)
        else:
            res = self._ventana.create_file_dialog(
                webview.FileDialog.SAVE, save_filename=nombre, file_types=tipos)
        if isinstance(res, (list, tuple)):
            res = res[0] if res else None
        return res or None

    # ---- copias de seguridad, restaurar y exportar/importar ----
    def copias(self):
        import copias
        return [{"id": c["id"], "fecha": c["fecha"].strftime("%d/%m/%Y %H:%M"),
                 "resumen": c["resumen"]} for c in copias.listar(ccore.CONFIG_PATH)]

    def _aplicar_config(self, nueva):
        """Pone una config restaurada/importada: antes se guarda copia de la
        actual (asi tambien se puede volver atras) y se recarga el motor."""
        import copias
        actual = ccore.leer_para_cambiar(danado_vale_vacio=True)
        copias.quizas_copiar(ccore.CONFIG_PATH, actual)
        ccore.escribir_config(copias.combinar(actual, nueva))
        if not _cargar_motor():
            return {"error": f"Se guardó, pero no se pudo cargar: {ERROR_ARRANQUE}"}
        self._cache.clear()
        return {"ok": True}

    def restaurar_copia(self, nombre):
        self._exigir_desbloqueo()
        import copias
        try:
            datos = copias.leer(ccore.CONFIG_PATH, nombre)
        except (OSError, ValueError):
            return {"error": "Esa copia ya no existe o está dañada."}
        return self._aplicar_config(datos)

    def exportar_config(self):
        """Para llevarla a otro equipo: sin API key, token de INARI ni PIN."""
        self._exigir_desbloqueo()
        import copias
        ruta = self._pedir_ruta(f"FichaCSIRC-configuracion-{dt.date.today():%Y-%m-%d}.json",
                                ("Configuración de FichaCSIRC (*.json)",))
        if not ruta:
            return {"cancelado": True}
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(copias.para_exportar(ccore.cargar_previa() or {}, core.VERSION),
                      f, ensure_ascii=False, indent=2)
        return {"ok": True, "ruta": ruta}

    def importar_config(self):
        self._exigir_desbloqueo()
        import copias
        ruta = self._pedir_ruta("", ("Configuración de FichaCSIRC (*.json)",), abrir=True)
        if not ruta:
            return {"cancelado": True}
        try:
            with open(ruta, encoding="utf-8-sig") as f:
                datos = json.load(f)
        except (OSError, ValueError):
            return {"error": "No se pudo leer ese archivo."}
        if not copias.es_exportacion(datos):
            return {"error": "Ese archivo no es una configuración de FichaCSIRC."}
        return self._aplicar_config(datos)

    MAX_INFORME = 2 * 1024 * 1024

    def abrir_informe(self, html, nombre=""):
        """El informe de Estadisticas (una pagina HTML que monta la interfaz)
        a un fichero temporal, abierto en el navegador: desde ahi se imprime o
        se guarda como PDF. La ruta la decide esto, no el JS."""
        import re
        import tempfile
        html = str(html or "")
        if not html.strip() or len(html.encode("utf-8")) > self.MAX_INFORME:
            return {"error": "No se pudo preparar el informe."}
        limpio = re.sub(r"[^A-Za-z0-9_-]+", "-", str(nombre or "")).strip("-")[:60] or "informe"
        ruta = os.path.join(tempfile.gettempdir(), f"FichaCSIRC-{limpio}.html")
        try:
            with open(ruta, "w", encoding="utf-8") as fh:
                fh.write(html)
            if os.name == "nt":
                os.startfile(ruta)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", ruta])
            else:
                subprocess.Popen(["xdg-open", ruta])
        except OSError as e:
            return {"error": f"No se pudo abrir el informe: {e}"}
        return {"ok": True, "ruta": ruta}

    def abrir_exportacion(self):
        """Abre el ultimo CSV exportado con su programa (Excel). Solo ese: el JS
        no puede pedir abrir rutas arbitrarias."""
        ruta = getattr(self, "_ultima_exportacion", None)
        if not ruta or not os.path.exists(ruta):
            return {"error": "No hay ninguna exportación que abrir."}
        if os.name == "nt":
            os.startfile(ruta)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", ruta])
        else:
            subprocess.Popen(["xdg-open", ruta])
        return {"ok": True}

    # ---- festivos ----
    def festivos(self, nacional, andalucia, local, ugr):
        amb = tuple(a for a, si in (("nacional", nacional), ("andalucia", andalucia),
                                    ("local", local)) if si)
        pend = core.festivos_pendientes(amb, incluir_ugr=bool(ugr))
        return [{"iso": f, "fecha": dt.date.fromisoformat(f).strftime("%d/%m/%Y"), "nombre": m,
                 "ugr": m.endswith("(UGR)") or f in core.dias_ugr()}
                for f, m in sorted(pend.items())]

    def importar_festivos(self, nacional, andalucia, local, ugr, excluir=None):
        amb = tuple(a for a, si in (("nacional", nacional), ("andalucia", andalucia),
                                    ("local", local)) if si)
        return {"n": core.importar_festivos(amb, incluir_ugr=bool(ugr), excluir=excluir or ())}

    def anadir_dia_ugr(self, fecha_iso, nombre):
        try:
            core.anadir_dia_ugr(fecha_iso, nombre)
        except ValueError:
            return {"error": "Elige una fecha."}
        return {"ok": True}

    # ---- vacaciones y teletrabajo ----
    def ajustes_dias(self):
        anio = dt.date.today().year
        return {"anio": anio, "cupo": core.cupo_vacaciones(),
                "usadas": core.vacaciones_usadas(anio), "tt": core.teletrabajo_por_semana()}

    def guardar_ajustes_dias(self, cupo, tt):
        try:
            cupo = int(float(str(cupo).replace(",", ".")))
            tt = int(float(str(tt).replace(",", ".")))
        except (ValueError, OverflowError):
            return {"error": "Escribe números válidos."}
        if not (0 <= cupo <= 60 and 0 <= tt <= 5):
            return {"error": "El cupo de vacaciones va de 0 a 60 días y el teletrabajo "
                             "de 0 a 5 días por semana."}
        core.guardar_config_valores({"cupo_vacaciones": cupo, "teletrabajo_por_semana": tt})
        return {"ok": True}

    # ---- permisos ----
    def permisos(self):
        # Actividades de verdad (las de ProyectosTic se llaman p. ej. "Asuntos
        # propios"; la lista generica del motor no las tiene): las ya usadas o
        # asociadas y las de las tareas elegidas para permisos/bajas/vacaciones.
        conocidas = set((core.config_valor("tareas_actividad") or {}).keys())
        conocidas |= set((core.config_valor("actividades_tarea") or {}).values())
        conocidas.add(core.config_valor("ultima_actividad") or "")
        conocidas |= {core.actividad_de_permiso(t["id"]) for t in core.permisos_tipos()}
        for m in ("permiso", "baja", "vacaciones"):
            wp = ((core.config_valor("tareas_local") or {}).get(m) or {}).get("id")
            if wp:
                try:
                    conocidas |= set(core._actividades_disponibles(wp).keys())
                except Exception:
                    pass          # sin red: con las que ya se conocen
        if not any(conocidas):
            conocidas = set(core.ACTIVIDADES)
        filas = []
        for f in core.resumen_permisos():
            filas.append({
                "id": f["id"], "nombre": f["nombre"], "actividad": f["actividad"],
                "concedidas": core.fmt_horas_hhmm(f["cupo"]),
                "usadas": core.fmt_horas_hhmm(f["usadas"]),
                "usadas_local": core.fmt_horas_hhmm(f["usadas_local"]),
                "usadas_pt": core.fmt_horas_hhmm(f["usadas_pt"]),
                # enlazado a una actividad y sin lectura todavia: la web lo
                # dice, en vez de dar "0:00 imputadas" por bueno
                "pt_leidas": not f["actividad"] or f["id"] in core._USADAS_PT,
                "disponibles": core.fmt_horas_hhmm(f["disponibles"]),
                "negativo": f["disponibles"] < 0,
                "concesiones": [
                    {"horas": core.fmt_horas_hhmm(c["horas"]), "fecha_limite": c["fecha_limite"],
                     "estado": ("caducada" if c in f["caducadas"] else
                                "por_caducar" if c in f["por_caducar"] else "")}
                    for c in f["concesiones"]]})
        return {"desde": core.permisos_desde().strftime("%d/%m/%Y"),
                "anio": dt.date.today().year, "filas": filas,
                "hay_actividades": any(f["actividad"] for f in filas),
                "actividades": sorted({a for a in conocidas if a}, key=str.lower)}

    def actualizar_usadas_pt(self):
        # sin conexion sube el error (la web dice "se muestra la ultima
        # lectura") y la lectura buena que hubiera se queda como estaba
        core.actualizar_usadas_proyectostic()
        return self.permisos()

    def anadir_concesion(self, tipo_id, horas, fecha):
        try:
            core.anadir_concesion(tipo_id, horas, fecha)
        except ValueError as e:
            return {"error": str(e)}
        return self.permisos()

    def quitar_concesion(self, tipo_id, indice):
        core.quitar_concesion(tipo_id, int(indice))
        return self.permisos()

    def fijar_actividad_permiso(self, tipo_id, actividad):
        core.fijar_actividad_permiso(tipo_id, actividad)
        return self.permisos()

    def info_permiso_dia(self, iso):
        d = dt.date.fromisoformat(iso)
        jornada = core.jornada_de(d)
        dia_entero = core.horas_dia_permiso()
        ya = core.horas_permiso(iso)
        libre = round(max(jornada, dia_entero) - ya, 2)
        tipos = []
        for t in core.permisos_tipos():
            cad = core.concesiones_caducadas(t["id"])
            prox = core.concesiones_por_caducar(t["id"])
            tipos.append({"id": t["id"], "nombre": t.get("nombre", t["id"]),
                          "disponible": core.fmt_horas_hhmm(core.permiso_disponible(t["id"])),
                          "actividad": core.actividad_de_permiso(t["id"]),
                          "caducadas": len(cad),
                          "caduca": min(c["fecha_limite"] for c in prox) if prox else ""})
        return {"dia": f"{core.DIAS_ES[d.weekday()]} {d.strftime('%d/%m/%Y')}",
                "tipos": tipos, "libre": core.fmt_horas_hhmm(libre), "lleno": libre <= 0,
                "ya": core.fmt_horas_hhmm(ya), "jornada": core.fmt_horas_hhmm(jornada),
                "dia_entero": core.fmt_horas_hhmm(dia_entero),
                "dia_completo": core.fmt_horas_hhmm(round(dia_entero - ya, 2)),
                "distintas": abs(dia_entero - jornada) > 0.01}

    def anadir_permiso(self, iso, tipo_id, horas, confirmado=False):
        h = core.parsear_horas(horas)
        if not h or h <= 0:
            return {"error": "Escribe las horas como 3:00 o 3,5."}
        # el dia, antes que el saldo: no se pide confirmar algo que se va a rechazar
        motivo = core.dia_sin_permiso(iso)
        if motivo:
            return {"error": motivo}
        disp = core.permiso_disponible(tipo_id)
        if h > disp and not confirmado:
            t = core.tipo_permiso(tipo_id) or {}
            return {"confirmar": f"Te quedan {core.fmt_horas_hhmm(disp)} de "
                                 f"«{t.get('nombre', tipo_id)}» y vas a usar "
                                 f"{core.fmt_horas_hhmm(h)}. ¿Continuar?"}
        try:
            core.anadir_permiso(iso, tipo_id, h)
        except ValueError as e:
            return {"error": str(e)}
        return {"ok": True, "horas": core.fmt_horas_hhmm(h)}

    def propuesta_permisos_anio(self):
        return {"anio": dt.date.today().year, "filas": [
            dict(p, horas=core.fmt_horas_hhmm(p["horas"]) if p["horas"] else "",
                 quedan=core.fmt_horas_hhmm(core.permiso_disponible(p["id"])))
            for p in core.propuesta_permisos_del_anio()]}

    def anadir_permisos_anio(self, filas):
        """filas: [{id, nombre, horas, fecha_limite}]. Se valida TODO antes de
        guardar nada: o se añade todo o nada."""
        pendientes = []
        for f in filas:
            txt = str(f.get("horas") or "").strip()
            if not txt:
                continue
            h = core.parsear_horas(txt)
            if not h or h <= 0:
                return {"error": f"{f['nombre']}: escribe las horas como 70:00 o 70, "
                                 "o déjalo en blanco."}
            fecha = str(f.get("fecha_limite") or "").strip()
            if fecha:
                try:
                    dt.date.fromisoformat(fecha)
                except ValueError:
                    return {"error": f"{f['nombre']}: la fecha límite debe ser AAAA-MM-DD "
                                     "(o vacía si no caduca)."}
            pendientes.append((f["id"], h, fecha))
        for tid, h, fecha in pendientes:
            core.anadir_concesion(tid, h, fecha)
        core.marcar_permisos_anio_revisado(dt.date.today().year)
        return {"n": len(pendientes)}

    def permisos_anio_no(self):
        core.marcar_permisos_anio_revisado(dt.date.today().year)
        return {"ok": True}

    # ---- INARI ----
    def inari_config(self):
        import inari
        return {"activo": bool(core.config_valor("inari_activo", False)),
                "url": core.config_valor("inari_url", inari.URL_POR_DEFECTO),
                "usuario": core.config_valor("inari_usuario", ""),
                "hay_token": bool(core.config_valor("inari_token")),
                "proyecto": core.config_valor("inari_project_id"),
                "columna": core.config_valor("inari_column_id"),
                "carril": core.config_valor("inari_swimlane_id"),
                "categoria": core.config_valor("inari_category_id")}

    def _inari_creds(self, url, usuario, token):
        import inari
        usuario, token = (usuario or "").strip(), (token or "").strip()
        if not token:
            u2, t2 = inari.separar_credencial(usuario)
            usuario, token = (u2, t2) if t2 else (usuario, core.config_valor("inari_token", ""))
        return (url or "").strip() or inari.URL_POR_DEFECTO, usuario, token

    def inari_probar(self, url, usuario, token):
        """El token NO viaja de vuelta al JS: si el campo va vacio se usa el guardado."""
        import inari
        url, usuario, token = self._inari_creds(url, usuario, token)
        if not (usuario and token):
            return {"error": "Escribe usuario y token."}
        me = inari.probar_conexion(url, usuario, token)
        return {"nombre": me.get("name") or me.get("username") or usuario,
                "usuario": usuario, "proyectos": inari.proyectos(url, usuario, token)}

    def inari_tablero(self, url, usuario, token, pid):
        import inari
        url, usuario, token = self._inari_creds(url, usuario, token)
        return {"columnas": inari.columnas(url, usuario, token, pid),
                "carriles": inari.carriles(url, usuario, token, pid),
                "categorias": inari.categorias(url, usuario, token, pid)}

    def inari_guardar(self, activo, url, usuario, token, proyecto, columna, carril, categoria):
        url, usuario, token = self._inari_creds(url, usuario, token)
        core.guardar_config_valores({
            "inari_activo": bool(activo), "inari_url": url, "inari_usuario": usuario,
            "inari_token": token, "inari_project_id": proyecto, "inari_column_id": columna,
            "inari_swimlane_id": carril, "inari_category_id": categoria})
        return {"ok": True}

    def inari_opciones_slot(self):
        url, usuario, token = destinos._creds()
        pid = destinos._proyecto()
        tablero = self.inari_tablero(url, usuario, "", pid) if pid else {}

        def pref(clave):
            return (core.config_valor(f"inari_last_{clave}")
                    or core.config_valor(f"inari_{clave}"))
        return dict(tablero, pref={"columna": pref("column_id"), "carril": pref("swimlane_id"),
                                   "categoria": pref("category_id")})

    def duracion(self, inicio, fin):
        h = core.duracion_horas(inicio, fin)
        return _horas(h) if h else ""

    def inari_registrar(self, iso, inicio, fin, descripcion, columna, carril, categoria):
        if core.duracion_horas(inicio, fin) is None:
            return {"error": "Escribe inicio y fin como HH:MM, con el fin posterior al inicio."}
        core.guardar_config_valores({k: v for k, v in (
            ("inari_last_column_id", columna), ("inari_last_swimlane_id", carril),
            ("inari_last_category_id", categoria)) if v is not None})
        destinos.registrar(iso, inicio, fin, descripcion, columna, carril, categoria)
        return {"ok": True}

    # ---- ayuda ----
    def novedades(self):
        return self._md_a_bloques("NOVEDADES.md", "Versión ", "el fichero de novedades")

    def tecnologia(self):
        """Ayuda > Tecnologia utilizada: TECNOLOGIA.md, pintado como Novedades."""
        return self._md_a_bloques("TECNOLOGIA.md", "", "la explicación de la tecnología")

    @staticmethod
    def _md_a_bloques(nombre, prefijo_seccion, que):
        """Un .md de los que van con la app como bloques {estilo, texto} (mismo
        criterio que la app Tkinter: las lineas cortadas a 80 columnas se vuelven
        a juntar). '## X' es un titulo de seccion (estilo 'version')."""
        try:
            with open(_recurso(nombre), encoding="utf-8") as f:
                lineas = f.read().splitlines()
        except OSError:
            return [{"estilo": "normal", "texto": f"No se encontró {que}."}]
        sin = lambda t: t.replace("**", "").replace("*", "").replace("`", "")
        out, actual = [], {"estilo": "normal", "texto": ""}

        def volcar():
            if actual["texto"].strip():
                out.append({"estilo": actual["estilo"], "texto": actual["texto"].strip()})
            actual.update(estilo="normal", texto="")
        for ln in lineas:
            limpio = ln.strip()
            if limpio == "---" or limpio.startswith("# "):
                continue
            if limpio.startswith("## "):
                volcar()
                out.append({"estilo": "version", "texto": prefijo_seccion + limpio[3:]})
            elif limpio.startswith("**") and limpio.endswith("**"):
                volcar()
                out.append({"estilo": "apartado", "texto": sin(limpio)})
            elif limpio.startswith("- "):
                volcar()
                actual.update(estilo="subpunto" if ln[:1] in (" ", "\t") else "punto", texto=sin(limpio[2:]))
            elif limpio:
                actual["texto"] = (actual["texto"] + " " + sin(limpio)).strip()
            else:
                volcar()
        volcar()
        return out

    def abrir_github(self, seccion=""):
        """Solo el repositorio de la app (el JS no puede abrir URLs arbitrarias)."""
        if core.GITHUB_REPO and seccion in ("", "releases"):
            webbrowser.open(f"https://github.com/{core.GITHUB_REPO}"
                            + (f"/{seccion}" if seccion else ""))
        return {"ok": True}


    # =============================================================== asistente

    def cfg_cargar(self):
        """Lo que el asistente necesita para rellenar sus pasos. La API key NO se
        manda: solo si hay una guardada (campo vacio = conservarla)."""
        self._exigir_desbloqueo()
        previa = ccore.cargar_previa() or {}
        des = previa.get("desayuno") or 0
        logo = ""
        try:
            with open(_recurso("logo_ugr.png"), "rb") as f:
                logo = "data:image/png;base64," + base64.b64encode(f.read()).decode()
        except OSError:
            pass
        return {
            "primera_vez": core is None or self._de_cero,
            # donde se guarda (para decirlo: nada de esto va a ProyectosTic)
            "ruta_config": os.path.dirname(os.path.abspath(ccore.CONFIG_PATH)),
            "tema": self.tema(),
            "hay_pin": "pin" in previa,
            "aviso": ERROR_ARRANQUE if ERROR_ARRANQUE and "No encuentro" not in ERROR_ARRANQUE else "",
            "experimento": EXPERIMENTO,
            # para ofrecer el aviso diario en el resumen (sin importar el
            # motor, que sin config aun no existe)
            "aviso_soportado": not EXPERIMENTO and (
                os.name == "nt" or sys.platform == "darwin"
                or (sys.platform.startswith("linux") and bool(shutil.which("systemctl")))),
            "logo": logo,
            "url": previa.get("base_url", "https://proyectostic.ugr.es"),
            "hay_key": bool(previa.get("api_key")),
            "jornada": _fmt_num(float(previa.get("jornada_invierno", 7)) + float(des)),
            "desayuno_si": bool(des),
            "desayuno": _fmt_num(des or 0.5),
            "verano_si": bool(previa.get("tiene_verano", True)),
            "verano": _fmt_num(previa.get("jornada_verano", 5)),
            "verano_inicio": _lista_a_fecha(previa.get("verano_inicio", [6, 16])),
            "verano_fin": _lista_a_fecha(previa.get("verano_fin", [9, 15])),
            "actividad": previa.get("actividad_defecto") or previa.get("actividad") or "soporte",
            "actividades": list(ccore.ACTIVIDADES),
            "favoritos": [{"id": int(f["id"]), "nombre": f["nombre"]}
                          for f in previa.get("favoritos", [])],
        }

    def _cfg_key(self, url, key):
        """La API key escrita, o la guardada si el campo se dejo vacio. La
        guardada solo vale para SU servidor: con otra URL no se manda a ningun
        sitio (como clave() de la 4.x)."""
        key = (key or "").strip()
        previa = ccore.cargar_previa() or {}
        mismo = str(previa.get("base_url") or "").strip().rstrip("/").lower() == (url or "").lower()
        return key or (previa.get("api_key", "") if mismo else "")

    def _cfg_conexion(self, url, key):
        """(url, key, error) para hablar con ProyectosTIC desde el asistente,
        con las mismas reglas y mensajes que cliente() de la 4.x."""
        url = (url or "").strip().rstrip("/")
        if not url:
            return url, "", "Escribe la URL y la API key."
        if not _url_segura(url):
            return url, "", URL_NO_SEGURA
        key = self._cfg_key(url, key)
        if not key:
            if (ccore.cargar_previa() or {}).get("api_key"):
                return url, "", URL_CAMBIADA
            return url, "", "Escribe la URL y la API key."
        return url, key, ""

    def cfg_probar(self, url, key):
        url, key, error = self._cfg_conexion(url, key)
        if error:
            return {"error": error}
        try:
            me = ccore._api_get(url, key, "/api/v3/users/me")
        except Exception as e:
            return {"error": _motivo_conexion(e)}
        return {"nombre": me.get("name", "usuario")}

    def cfg_proyectos(self, url, key):
        url, key, error = self._cfg_conexion(url, key)
        if error:
            return {"error": error}
        try:
            elems = ccore._api_get_todos(url, key, "/api/v3/projects")
        except Exception as e:
            return {"error": _motivo_conexion(e)}
        return {"proyectos": [{"id": int(p["id"]), "nombre": p.get("name", "?")} for p in elems]}

    def cfg_tareas(self, url, key, pid):
        url, key, error = self._cfg_conexion(url, key)
        if error:
            return {"error": error}
        try:
            elems = ccore._api_get_todos(url, key, f"/api/v3/projects/{int(pid)}/work_packages")
        except Exception as e:
            if "403" in str(e):
                return {"error": "No tienes permiso para ver las tareas de este proyecto. "
                                 "Elige otro (por ejemplo el de tus tareas habituales)."}
            return {"error": _motivo_conexion(e)}
        return {"tareas": [{"id": int(w["id"]), "nombre": w.get("subject", "?")} for w in elems]}

    # Herramientas > Jornada y permisos es de la 4.0 (desayuno de verano, dia
    # de permiso por temporada y regla del permiso por horas): la 3.x no lo
    # ofrece en el menu (no manda "jornada_ampliada"); si llegara, lo dice.
    # «Tareas asignadas» tambien es de la 4.0: la 3.x no ensena el boton.
    def tareas_asignadas(self):
        return {"error": "Esto es de la versión 4.0."}

    def asignadas_guardar(self, d):
        return self.tareas_asignadas()

    def jornada_cargar(self):
        return {"error": "Esto es de la versión 4.0. Aquí se cambia en Herramientas > Configuración (asistente)."}

    def jornada_guardar(self, d):
        return self.jornada_cargar()

    def cfg_validar_jornada(self, d):
        """Mismas reglas que el asistente Tkinter. Devuelve {'error'} o el texto
        en vivo de cuanto se ficha."""
        oficial = _num_jornada(d.get("jornada"))
        if oficial is None:
            return {"error": "Las horas por día (normal) deben ser un número entre 0 y 24 "
                             "(puedes usar medias horas, p. ej. 6,5)."}
        if d.get("verano_si"):
            if _num_jornada(d.get("verano")) is None:
                return {"error": "Las horas por día (verano) deben ser un número entre 0 y 24."}
            for nombre in ("verano_inicio", "verano_fin"):
                if _fecha_a_lista(d.get(nombre, ""), None) is None:
                    return {"error": f"La fecha de {'inicio' if 'inicio' in nombre else 'fin'} "
                                     "del verano no es válida. Escríbela como DD/MM (ej. 16/06)."}
        des = (_num_jornada(d.get("desayuno")) or 0) if d.get("desayuno_si") else 0
        fichas = round(oficial - des, 2)
        if des and fichas <= 0:
            return {"error": "El desayuno no puede ser igual o mayor que la jornada."}
        if des:
            texto = (f"Jornada {_fmt_num(oficial)} h − {_fmt_num(des)} h de desayuno = fichas "
                     f"{_fmt_num(fichas)} h al día (un día de permiso cuenta como "
                     f"{_fmt_num(oficial)} h)")
        else:
            texto = f"Fichas {_fmt_num(oficial)} h al día."
        return {"texto": texto}

    def cfg_guardar(self, d):
        """Guarda las claves del asistente SOBRE la config existente (nunca borra
        festivos, permisos, plantillas...) y recarga el motor con ellas."""
        self._exigir_desbloqueo()
        pin = None
        guardado = _pin_guardado()
        if d.get("pin_si") and guardado is not None and guardado.get("ilegible"):
            # antes contaba como "ya hay PIN" y el pedido se descartaba sin decirlo
            return {"error": "No se pudo leer la configuración para guardar el PIN. "
                             "Vuelve a probar en un momento."}
        if d.get("pin_si") and not guardado:
            pin = _pin_formato(d.get("pin"))
            if pin is None or pin != str(d.get("pin2") or "").strip():
                return {"error": "Revisa el PIN: de 4 a 8 cifras y el mismo las dos veces."}
        url = (d.get("url") or "").strip().rstrip("/")
        key = self._cfg_key(url, d.get("key"))
        if url and not key and (ccore.cargar_previa() or {}).get("api_key"):
            return {"error": URL_CAMBIADA}
        if not url or not key:
            return {"error": "Faltan la URL o la API key."}
        if not _url_segura(url):
            return {"error": URL_NO_SEGURA}
        val = self.cfg_validar_jornada(d)
        if "error" in val:
            return val
        oficial = _num_jornada(d["jornada"])
        des = (_num_jornada(d.get("desayuno")) or 0) if d.get("desayuno_si") else 0
        cfg = ccore.leer_para_cambiar(danado_vale_vacio=True)
        cfg.update({
            "base_url": url,
            "api_key": key,
            "jornada_invierno": round(oficial - des, 2),
            "desayuno": des,
            # lo que vale un dia completo de permiso: la jornada OFICIAL
            "horas_dia_permiso": oficial,
            "tiene_verano": bool(d.get("verano_si")),
            "jornada_verano": _num_jornada(d.get("verano")) or cfg.get("jornada_verano", 5),
            "verano_inicio": _fecha_a_lista(d.get("verano_inicio", ""), [6, 16]),
            "verano_fin": _fecha_a_lista(d.get("verano_fin", ""), [9, 15]),
            "actividad_defecto": d.get("actividad") or "soporte",
            "favoritos": [{"id": int(f["id"]), "nombre": f["nombre"]}
                          for f in d.get("favoritos", [])],
        })
        if pin:
            cfg["pin"] = _pin_nuevo(pin)
        elif not guardado:
            cfg["pin_sugerencia_hasta"] = (dt.date.today() + dt.timedelta(
                days=PIN_SUGERENCIA_DIAS)).isoformat()
        # recien configurada: sus novedades no son "nuevas" para nadie (la primera
        # vez aun no hay motor: se apunta despues de cargarlo)
        sin_motor = core is None
        if not sin_motor and not cfg.get("ultima_version_abierta"):
            cfg["ultima_version_abierta"] = core.VERSION
        ccore.escribir_config(cfg)
        self._de_cero = False
        if not _cargar_motor():
            return {"error": f"Se guardó, pero no se pudo cargar: {ERROR_ARRANQUE}"}
        if sin_motor and not core.config_valor("ultima_version_abierta"):
            core.guardar_config_valor("ultima_version_abierta", core.VERSION)
        self._cache.clear()
        return {"ok": True}

    def cerrar(self):
        if getattr(self, "_bandeja", None):
            self._bandeja.salir()          # con bandeja, cerrar la ventana solo la esconde
        elif self._ventana is not None:
            threading.Timer(0.1, self._ventana.destroy).start()
        return {"ok": True}

    # ---- bandeja del sistema e inicio con Windows ----
    def bandeja_estado(self):
        import bandeja
        return {"soportada": bandeja.soportada(), "activa": bandeja.activa(),
                "inicio": bandeja.inicio_activo(), "mac": sys.platform == "darwin"}

    def bandeja_guardar(self, activa, inicio):
        import bandeja
        if not bandeja.soportada():
            return {"error": "La bandeja del sistema solo está disponible en Windows."}
        activa = bool(activa) or bool(inicio)      # arrancar con Windows exige bandeja
        core.guardar_config_valor("bandeja", activa)
        try:
            bandeja.activar_inicio(bool(inicio))
        except OSError as e:
            return {"error": f"No se pudo cambiar el inicio con Windows: {e}"}
        if activa and not getattr(self, "_bandeja", None):
            self._arrancar_bandeja()
        elif not activa and getattr(self, "_bandeja", None):
            self._bandeja.parar()
            self._bandeja = None
        return {"ok": True, **self.bandeja_estado()}

    def _arrancar_bandeja(self):
        import bandeja
        if self._ventana is None or not bandeja.soportada():
            return
        def fichar_hoy():
            self._ventana.evaluate_js("navegar(0)")

        def por_completar():
            self._ventana.evaluate_js("entrarPendientes()")
        self._bandeja = bandeja.Bandeja(self._ventana, al_fichar_hoy=fichar_hoy,
                                        al_por_completar=por_completar,
                                        al_completar_hoy=self._completar_hoy_bandeja)
        self._bandeja.poner_habituales(getattr(self, "_hab_bandeja", []))
        self._bandeja.arrancar()

    MAX_HAB_BANDEJA = 3

    def bandeja_habituales(self, filas):
        """Las tareas habituales que ofrece el menu del icono para completar
        hoy con un clic (las manda la ventana cuando las calcula)."""
        limpias = []
        for f in (filas or [])[:self.MAX_HAB_BANDEJA]:
            try:
                limpias.append({"wp_id": int(f["wp_id"]), "tarea": str(f.get("tarea") or ""),
                                "actividad": str(f.get("actividad") or "")})
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        self._hab_bandeja = limpias
        b = getattr(self, "_bandeja", None)
        if b:
            b.poner_habituales(limpias)
        return {"ok": True}

    def _completar_hoy_bandeja(self, indice):
        """Menu del icono > "Completar hoy con ...": lo que le falta a hoy, en
        esa tarea, sin abrir la ventana. Devuelve el texto del aviso (y lo
        ensena junto al reloj). Con PIN y bloqueada, abre la ventana."""
        b = getattr(self, "_bandeja", None)
        if not self._desbloqueada:
            if b:
                b.mostrar()
            return ""
        hab = getattr(self, "_hab_bandeja", [])
        if not 0 <= indice < len(hab):
            return ""
        h = hab[indice]
        try:
            r = self.completar_dias([dt.date.today().isoformat()], h["wp_id"], h["actividad"], "")
        except Exception as e:
            r = {"error": str(e)}
        texto = texto_fichar_hoy(r, h["tarea"])
        if b:
            b.notificar(texto)
        if r.get("creados") and self._ventana is not None:
            try:      # la ventana (si esta a la vista) se pone al dia, con su Deshacer
                self._ventana.evaluate_js(f"alFicharFuera({json.dumps(r)}, {json.dumps(texto)})")
            except Exception:
                pass
        return texto

    def _otra_copia(self, args):
        """Se ha pulsado el acceso con esta ya abierta (quiza escondida en la
        bandeja): mostrar la ventana, y abrir Por completar si lo pide.
        --configurar (el acceso del menu Inicio): el asistente se abre en ESTA
        copia, para que al guardar recargue su motor; antes arrancaba otra y
        esta seguia con la configuracion vieja (y pisaba favoritas, festivos...)."""
        if getattr(self, "_bandeja", None):
            self._bandeja.mostrar()
        elif self._ventana is not None:
            self._ventana.show()
            self._ventana.restore()
        if self._ventana is None:
            return
        # Solo en la app (index.html): en el asistente ninguna de las dos existe
        # (antes se recargaba configurar.html y se perdia lo escrito en los
        # pasos, o saltaba un ReferenceError con --por-completar).
        if "--configurar" in args:
            # pregunta antes si hay un dialogo a medias o algo en curso (void: no
            # esperar a la respuesta del usuario en el hilo que escucha)
            self._ventana.evaluate_js(JS_ABRIR_CONFIGURAR)
        elif "--por-completar" in args:
            self._ventana.evaluate_js(JS_POR_COMPLETAR)

    def bandeja_pendientes(self, n):
        """El numero de "Por completar (n)" en el menu del icono."""
        b = getattr(self, "_bandeja", None)
        if b:
            try:
                b.poner_pendientes(int(n or 0))
            except (TypeError, ValueError):
                pass
        return {"ok": True}

    # =============================================================== actualizaciones

    def comprobar_actualizacion(self, forzar=False):
        """{'version', 'puede_instalar'} si hay nueva, {'al_dia'} o {'error'}.
        Sin forzar, como mucho cada pocas horas y sin molestar si falla."""
        try:
            res = core.buscar_actualizacion(forzar=bool(forzar))
        except core.ComprobacionFallida as e:
            return {"error": str(e)}
        if not res:
            return {"al_dia": True, "version": core.VERSION}
        version, pagina, instalador = res[0], res[1], (res[2] if len(res) > 2 else "")
        self._actualizacion = (version, pagina, instalador)
        return {"version": version, "actual": core.VERSION,
                "puede_instalar": bool(instalador) and not EXPERIMENTO,
                "experimento": EXPERIMENTO, "mac": sys.platform == "darwin"}

    def instalar_actualizacion(self):
        if EXPERIMENTO:
            return {"error": "El prototipo no instala actualizaciones: instalaría la versión "
                             "de producción encima. Actualiza desde tu FichaCSIRC normal."}
        version, pagina, url = getattr(self, "_actualizacion", (None, "", ""))
        if not url:
            return {"error": "No hay ninguna actualización preparada."}
        import tempfile
        if sys.platform == "darwin":
            nombre = f"FichaCSIRC-{version}-mac-{core.arquitectura_mac()}.dmg"
        else:
            nombre = f"FichaCSIRC-Instalador-{version}.exe"
        try:
            ruta = core.descargar_archivo(url, os.path.join(tempfile.gettempdir(), nombre))
        except Exception as e:
            return {"error": f"No se pudo descargar el instalador: {e}", "pagina": True}
        # Mac: se abre el dmg y la app se cierra (el Finder no deja reemplazar
        # una app abierta). Windows: la app se queda ABIERTA hasta que el
        # instalador la cierra al pulsar "Instalar": asi nunca hay un rato con
        # la pantalla vacia, y si se cancela el instalador, la app sigue ahi.
        if sys.platform == "darwin":
            subprocess.Popen(["open", ruta], close_fds=True)
            threading.Timer(1.5, self.cerrar).start()
            return {"ok": True, "mac": True}
        subprocess.Popen([ruta], close_fds=True)
        return {"ok": True, "mac": False}

    def abrir_pagina_actualizacion(self):
        _v, pagina, _u = getattr(self, "_actualizacion", (None, "", ""))
        if pagina.startswith("https://github.com/"):
            webbrowser.open(pagina)
        return {"ok": True}

    # =============================================================== aviso diario

    def recordatorio_estado(self):
        """Para la campana de la ventana y el aviso: si esta puesto, a que hora
        y si toca ofrecerlo (una sola vez, a quien nunca lo ha tenido)."""
        import recordatorio
        soportado = recordatorio.recordatorios_soportados()
        activo = bool(soportado and recordatorio.recordatorio_activo())
        ofrecido = bool(core.config_valor("aviso_diario_ofrecido")) if core else True
        return {"soportado": soportado, "activo": activo,
                "hora": recordatorio.hora_programada() if activo else "",
                "por_defecto": recordatorio.HORA_POR_DEFECTO, "experimento": EXPERIMENTO,
                "ofrecer": bool(soportado and not activo and not EXPERIMENTO and not ofrecido)}

    def recordatorio_ofrecido(self):
        """Ya se le ha ofrecido (lo activara o no): no se vuelve a preguntar."""
        try:
            core.guardar_config_valor("aviso_diario_ofrecido", True)
        except Exception:
            pass
        return {"ok": True}

    def recordatorio_probar(self):
        """La campana: abre ahora la ventanita del aviso, de prueba, con lo que
        te falte de verdad o, si no falta nada, un dia de ejemplo (el aviso de
        verdad solo sale si faltan horas, y asi no hay forma de verlo). Desde
        la prueba no se ficha."""
        args = ["--recordatorio", "--prueba-aviso"]
        try:
            if getattr(sys, "frozen", False):
                subprocess.Popen([sys.executable, *args])
            else:
                subprocess.Popen([sys.executable, os.path.abspath(__file__), *args])
        except OSError as e:
            return {"error": f"No se pudo abrir el aviso: {e}"}
        return {"ok": True}

    def recordatorio_activar(self, hora):
        if EXPERIMENTO:
            return {"error": "En el prototipo no se programa el aviso (secuestraría el de tu app normal)."}
        import recordatorio
        hora = (hora or "").strip()
        try:
            dt.datetime.strptime(hora, "%H:%M")
        except ValueError:
            return {"error": "Escribe la hora como HH:MM (ej. 14:00)."}
        # se queda a esa hora hasta que se cambie o se quite: la tarea
        # programada no caduca, y si el ejecutable cambia de sitio se
        # reprograma a la misma hora (reparar_recordatorio)
        recordatorio.activar_recordatorio(hora)
        self.recordatorio_ofrecido()
        return {"ok": True, "hora": hora}

    def recordatorio_desactivar(self):
        if EXPERIMENTO:
            return {"error": "En el prototipo no se toca el aviso de tu app normal."}
        import recordatorio
        recordatorio.desactivar_recordatorio()
        return {"ok": True}

    def aviso_datos(self):
        """Para la ventanita del aviso (aviso.html): el texto, los dias con
        huecos y las tareas habituales, para fichar desde ahi mismo sin abrir
        la app. Las habituales se leen una vez (una consulta por rango)."""
        dias = [{"iso": d.isoformat(), "nombre": core.DIAS_ES[d.weekday()],
                 "fecha": d.strftime("%d/%m"), "falta": round(obj - reg, 2),
                 "falta_txt": _horas(obj - reg)}
                for d, reg, obj in getattr(self, "_pendientes", None) or []]
        habituales = []
        if dias:
            try:
                hoy = dt.date.today()
                desde = (hoy.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
                h = self._habituales(core.entradas_rango(desde.isoformat(), hoy.isoformat()), desde)
                habituales = h["filas"][:3]
            except Exception:
                habituales = []
        # y los dias del año que siguen sin completar (para abrir ese panel)
        por_completar = 0
        if dias:
            try:
                por_completar = self.por_completar().get("n", 0)
            except Exception:
                por_completar = 0
        return {"texto": getattr(self, "_aviso", ""), "minutos": 10, "dias": dias,
                "habituales": habituales, "pin": _pin_guardado() is not None,
                "tema": self.tema(), "por_completar": por_completar,
                # "Probar el aviso": no ficha; 'ejemplo' si el dia es inventado
                "prueba": bool(getattr(self, "_prueba", False)),
                "ejemplo": bool(getattr(self, "_ejemplo", False))}

    def aviso_fichar(self, iso, wp_id, horas, actividad):
        """Desde el aviso: un apunte en ese dia. Devuelve lo que sigue faltando
        (para que la ventanita se vaya quedando vacia y se cierre sola)."""
        self._exigir_desbloqueo()
        if getattr(self, "_prueba", False):
            return {"error": "Es una prueba del aviso: desde aquí no se ficha nada."}
        try:
            h = float(str(horas).replace(",", "."))
            if not 0 < h <= 24:
                raise ValueError
        except (TypeError, ValueError):
            return {"error": "Horas no válidas."}
        try:
            core.crear_entrada(iso, int(wp_id), h, "", actividad or None)
        except Exception as e:
            return {"error": f"No se pudo fichar: {e}"}
        pend = [(d, reg, obj) for d, reg, obj in (getattr(self, "_pendientes", None) or [])
                if d.isoformat() != iso]
        d = dt.date.fromisoformat(iso)
        try:
            # la misma regla que al montar el aviso (core.falta_del_dia)
            falta = core.falta_del_dia(d, core.entradas_dia(iso), destinos.configurado())
            if falta:
                pend.append((d, *falta))
                pend.sort()
        except Exception:
            pass
        self._pendientes = pend
        import recordatorio
        self._aviso = recordatorio.mensaje_pendientes(pend) if pend else ""
        return {"ok": True, **self.aviso_datos()}

    def aviso_responder(self, abrir, destino=""):
        if abrir:
            extra = ["--por-completar"] if destino == "pendientes" else []
            if getattr(sys, "frozen", False):
                subprocess.Popen([sys.executable, *extra])
            else:
                subprocess.Popen([sys.executable, os.path.abspath(__file__), *extra])
        return self.cerrar()

    # =============================================================== Mac: Aplicaciones

    def aviso_aplicaciones(self):
        """En Mac (y solo en produccion), por que la app no esta en Aplicaciones
        (o '' si esta bien). Una vez por ruta, como la app Tkinter."""
        if EXPERIMENTO:
            return ""
        motivo = core.fuera_de_aplicaciones()
        if not motivo or core.config_valor("aviso_aplicaciones") == sys.executable:
            return ""
        try:
            core.guardar_config_valor("aviso_aplicaciones", sys.executable)
        except Exception:
            pass
        return motivo

    def abrir_aplicaciones(self):
        if sys.platform == "darwin":
            subprocess.Popen(["open", "/Applications"])
        return {"ok": True}


def _titulo(extra=""):
    v = core.VERSION if core else ""
    return f"FichaCSIRC {v}{' · prototipo web' if EXPERIMENTO else ''}{extra}".strip()


def _fondo_ventana(claro):
    """Color de la ventana hasta que carga el CSS: en tema oscuro, oscuro (si
    no, un fogonazo blanco al abrir)."""
    return "#14181d" if (ccore.cargar_previa() or {}).get("tema") == "oscuro" else claro


ALTO_FRANJA_PRUEBA = 50


def alto_aviso(n_dias):
    """Alto del contenido de la ventanita del aviso segun los dias que trae
    (de 1 a 5): que quepan sin barra de desplazamiento."""
    n = max(1, min(int(n_dias), 5))
    # titulo y pie + un renglon por dia + (con varios) el rotulo y «Fichar todo»
    return max(300, 210 + 55 * n + (70 if n > 1 else 0))


def aviso_de_ejemplo(hoy=None):
    """"Probar el aviso" sin nada pendiente: hoy, como si no se hubiera fichado
    (7h si hoy no se trabaja)."""
    hoy = hoy or dt.date.today()
    return [(hoy, 0.0, core.objetivo_de(hoy) or 7.0)]


def _main_recordatorio(webview):
    """--recordatorio: lo lanza la tarea programada. Si no falta nada (o no hay
    red), sale en silencio; si falta, una ventanita propia (encima de todo, que
    se cierra sola a los 10 minutos para no dejar el proceso vivo).
    Con --prueba-aviso ("Probar el aviso", en la campana) sale siempre: con lo
    que falte o, si no falta nada, con un dia de ejemplo; y no ficha."""
    if core is None:
        return
    import recordatorio
    prueba = "--prueba-aviso" in sys.argv[1:]
    pendientes = core.dias_pendientes_semana()
    ejemplo = False
    if not pendientes:
        if not prueba:
            return
        pendientes, ejemplo = aviso_de_ejemplo(), True
    api = Api()
    api._aviso = recordatorio.mensaje_pendientes(pendientes)
    api._pendientes = pendientes
    api._prueba, api._ejemplo = prueba, ejemplo
    api._ventana = webview.create_window(
        "FichaCSIRC - Recordatorio", _recurso("web", "aviso.html"), js_api=api,
        # la prueba lleva una franja que lo dice: su renglon de mas
        width=660, height=alto_aviso(len(pendientes)) + 40 + (ALTO_FRANJA_PRUEBA if prueba else 0),
        resizable=False, on_top=True,
        background_color=_fondo_ventana("#ffffff"))
    webview.start()


def _usar_bandeja(asistente):
    """Si hay que poner el icono en la bandeja al arrancar.

    bandeja.py importa el motor, y el motor SIN config.json hace sys.exit: en
    una instalacion nueva (3.1.0) importarlo aqui cerraba la app antes de
    abrir el asistente, sin decir nada. Por eso solo se importa con motor, y
    cualquier fallo de la bandeja (incluido un SystemExit) deja la app sin
    bandeja en vez de sin app."""
    if asistente or core is None or EXPERIMENTO:
        return False
    try:
        import bandeja
        return bandeja.activa()
    except (Exception, SystemExit) as e:
        core.LOG.warning("Sin bandeja del sistema: %s", e)
        return False


DIAS_INFORME = 7


def limpiar_informes(carpeta=None, dias=DIAS_INFORME):
    """Borra los informes de Estadisticas (FichaCSIRC-informe*.html) que la app
    dejo en la carpeta temporal hace mas de una semana: Windows solo limpia
    los temporales si el Sensor de almacenamiento esta activado, y llevan tus
    tareas y tus horas. Devuelve cuantos ha borrado."""
    import glob
    import tempfile
    import time
    limite = time.time() - dias * 86400
    n = 0
    for ruta in glob.glob(os.path.join(carpeta or tempfile.gettempdir(), "FichaCSIRC-informe*.html")):
        try:
            if os.path.isfile(ruta) and os.path.getmtime(ruta) < limite:
                os.remove(ruta)
                n += 1
        except OSError:
            pass                      # abierto por otro programa, sin permiso...: otro dia
    return n


def main():
    import webview
    if "--recordatorio" in sys.argv[1:]:
        _main_recordatorio(webview)
        return
    threading.Thread(target=limpiar_informes, daemon=True).start()
    if core is not None and not EXPERIMENTO:
        import recordatorio
        # Aviso diario que apunte a un .exe/.app que ya no existe: se repara solo.
        threading.Thread(target=recordatorio.reparar_recordatorio, daemon=True).start()
    api = Api()
    # Sin config.json (primera vez): el propio asistente, no un mensaje de error.
    # --configurar: el acceso "FichaCSIRC - Configurar" del menu Inicio.
    asistente = core is None or "--configurar" in sys.argv[1:]
    # Una sola abierta: si ya hay una (p. ej. escondida en la bandeja), se le
    # pide que se muestre y esta copia sale. Antes, el acceso del escritorio
    # arrancaba otra que no llegaba a verse. Con --configurar tambien: la
    # abierta abre el asistente en su ventana (y recarga su motor al guardar).
    import instancia
    carpeta_config = os.path.dirname(ccore.CONFIG_PATH)
    # Tambien sin motor (no cargo por un error o porque config.json estaba
    # ocupado un instante): antes arrancaba otra que se ponia a escuchar,
    # pisaba instancia.json y la de la bandeja dejaba de ser localizable.
    if instancia.avisar_a_la_abierta(carpeta_config, sys.argv[1:]):
        return
    pagina = "configurar.html" if asistente else "index.html"
    con_bandeja = _usar_bandeja(asistente)
    # --minimizado (inicio con Windows): nace escondida en la bandeja.
    escondida = con_bandeja and "--minimizado" in sys.argv[1:]
    api._ventana = webview.create_window(
        _titulo() if not asistente else "FichaCSIRC · configuración",
        _recurso("web", pagina), js_api=api, width=1180, height=820,
        min_size=(900, 660), maximized=core is not None, hidden=escondida,
        background_color=_fondo_ventana("#e9edf2"))
    if con_bandeja:
        try:
            api._arrancar_bandeja()
        except Exception as e:            # sin bandeja se sigue funcionando igual
            core.LOG.warning("No se pudo poner el icono en la bandeja: %s", e)
            if escondida:
                api._ventana.show()
    # Tambien la del asistente: al guardar pasa a ser la app (index.html), y el
    # acceso del escritorio debe mostrarla en vez de abrir otra.
    try:
        instancia.escuchar(carpeta_config, api._otra_copia)
    except OSError as e:                   # sin ello, solo se pierde lo de "una sola"
        if core is not None:
            core.LOG.warning("No se pudo vigilar otras copias abiertas: %s", e)
    webview.start()


if __name__ == "__main__":
    main()
