#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rellenar_horas.py - Registro interactivo de horas en OpenProject (API REST v3).

Eliges un dia y vas anadiendo apuntes: tarea + horas + comentario + actividad.
Muestra en todo momento cuantas horas llevas y cuantas faltan para tu jornada,
pero puedes cerrar el dia sin completarlo. Puedes borrar apuntes.

   python rellenar_horas.py
"""

import os
import re
import threading
import sys
import json
import csv
import platform
import posixpath
import subprocess
import math
import time
import logging
import logging.handlers
import datetime as dt
import base64

try:
    import requests
except ImportError:
    sys.exit("Falta 'requests'. Instala con:  pip install requests")

def _config_path():
    ruta = os.environ.get("FICHACSIRC_CONFIG")  # para tests o configs alternativas
    if ruta:
        return ruta
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~/Library/Application Support"), "FichaCSIRC")
        elif os.name == "nt":
            base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "FichaCSIRC")
        else:
            base = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                                "FichaCSIRC")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, "config.json")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


CONFIG_PATH = _config_path()

VERSION = "3.2.2"
# Repo de GitHub "usuario/repositorio" para avisar de versiones nuevas.
# Vacio = comprobacion desactivada.
GITHUB_REPO = "enriquegrx/UGR-FichaCSIRC"
UPDATE_CHECK_INTERVAL_HOURS = 4
WINDOWS_INSTALLER_ASSET = "FichaCSIRC-Instalador.exe"
MAC_INSTALLER_ASSET = "FichaCSIRC-mac-{arch}.dmg"


class ComprobacionFallida(RuntimeError):
    """No se pudo comprobar si hay version nueva (red caida, limite de GitHub...).

    Importa distinguirlo de "no hay version nueva": antes ambos casos devolvian
    None y la app acababa diciendo "ya tienes la ultima version" aunque en
    realidad no hubiera podido preguntar."""


def _motivo_http(r):
    """Mensaje claro para el usuario segun por que fallo la consulta."""
    limite = r.headers.get("X-RateLimit-Remaining") == "0"
    if r.status_code in (403, 429) and limite:
        cuando = ""
        try:
            reset = int(r.headers.get("X-RateLimit-Reset", 0))
            if reset:
                cuando = (" Podrás intentarlo a partir de las "
                          + dt.datetime.fromtimestamp(reset).strftime("%H:%M") + ".")
        except (TypeError, ValueError):
            pass
        return ("Se ha alcanzado el límite de consultas de GitHub." + cuando
                + "\n\nEl límite es por conexión y lo comparten todos los equipos "
                  "que salen a internet por la misma dirección, así que puede "
                  "deberse a otro uso de la red.")
    return f"GitHub respondió con un error (HTTP {r.status_code})."


def buscar_actualizacion(forzar=False):
    """Devuelve (version, pagina, instalador) si hay release nueva, o None.

    Comprueba como mucho cada pocas horas (para no gastar el limite de la API de
    GitHub, sobre todo si varios usuarios salen por la misma IP). Con
    forzar=True salta esa restriccion (util para un boton "comprobar ahora") y,
    si no se puede comprobar, lanza ComprobacionFallida en vez de callarse: al
    pedirlo a mano el usuario merece saber que no se pudo mirar."""
    if not GITHUB_REPO:
        return None
    if not forzar and _chequeo_update_reciente():
        return None
    try:
        r = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            timeout=10)
    except Exception:
        # Sin conexion: no marcamos el dia, se reintenta luego.
        if forzar:
            raise ComprobacionFallida(
                "No se pudo conectar con GitHub. Comprueba tu red o la VPN.")
        return None
    if r.status_code != 200:
        if forzar:
            raise ComprobacionFallida(_motivo_http(r))
        return None
    try:
        data = r.json()
    except ValueError:
        if forzar:
            raise ComprobacionFallida("La respuesta de GitHub no era válida.")
        return None
    try:
        guardar_config_valor("ultimo_chequeo_update_ts",
                             dt.datetime.now().isoformat(timespec="seconds"))
    except Exception:
        pass

    tag = str(data.get("tag_name", ""))
    if _version_tuple(tag) and _version_tuple(tag) > _version_tuple(VERSION):
        return tag.lstrip("v"), data.get("html_url", ""), _asset_instalador(data)
    return None


def _version_tuple(s):
    try:
        return tuple(int(x) for x in str(s).lstrip("v").split("."))
    except ValueError:
        return ()


def _chequeo_update_reciente():
    ultimo = config_valor("ultimo_chequeo_update_ts")
    if not ultimo:
        return False
    try:
        anterior = dt.datetime.fromisoformat(ultimo)
    except ValueError:
        return False
    intervalo = dt.timedelta(hours=UPDATE_CHECK_INTERVAL_HOURS)
    return dt.datetime.now() - anterior < intervalo


def arquitectura_mac():
    """'arm64' o 'x64' segun el HARDWARE, no el proceso.

    Una app Intel corriendo con Rosetta en un Mac M1/M2... ve platform.machine()
    == 'x86_64' y se quedaria actualizando a la de Intel para siempre; el sysctl
    hw.optional.arm64 dice la verdad aunque el proceso este traducido (en un Mac
    Intel la clave no existe y se cae al platform.machine())."""
    try:
        r = subprocess.run(["sysctl", "-n", "hw.optional.arm64"],
                           capture_output=True, text=True, timeout=5)
        if r.stdout.strip() == "1":
            return "arm64"
    except Exception:
        pass
    return "arm64" if platform.machine() == "arm64" else "x64"


def _asset_instalador(data):
    """URL del instalador de esta plataforma en la release (.exe o .dmg)."""
    if os.name == "nt":
        nombre = WINDOWS_INSTALLER_ASSET
    elif sys.platform == "darwin":
        nombre = MAC_INSTALLER_ASSET.format(arch=arquitectura_mac())
    else:
        return ""
    for asset in data.get("assets", []):
        if asset.get("name") == nombre:
            return asset.get("browser_download_url", "")
    return ""


def fuera_de_aplicaciones(ejecutable=None):
    """En macOS, motivo por el que la app empaquetada NO esta en Aplicaciones
    ('dmg', 'translocada', 'otra') o None si esta bien instalada (o no aplica).

    Importa porque una .app abierta desde Descargas o desde el propio .dmg no se
    sustituye al actualizar: cada version deja otra copia y Launchpad muestra un
    icono por copia (paso de verdad: 5 iconos de FichaCSIRC)."""
    if ejecutable is None:
        if sys.platform != "darwin" or not getattr(sys, "frozen", False):
            return None
        ejecutable = sys.executable
    # .../FichaCSIRC.app/Contents/MacOS/FichaCSIRC -> .../FichaCSIRC.app
    # (posixpath: son rutas de macOS, y asi se puede probar desde Windows)
    d = posixpath.dirname
    bundle = d(d(d(ejecutable)))
    if not bundle.endswith(".app"):
        return None
    if "/AppTranslocation/" in bundle:
        # macOS la ejecuta desde una copia temporal porque se abrio sin moverla
        return "translocada"
    if bundle.startswith("/Volumes/"):
        return "dmg"
    for base in ("/Applications/", posixpath.expanduser("~/Applications") + "/"):
        if bundle.startswith(base):
            return None
    return "otra"


def descargar_archivo(url, destino):
    """Descarga un archivo a destino de forma atomica."""
    if not url:
        raise ValueError("No hay URL de descarga")
    tmp = destino + ".tmp"
    try:
        r = requests.get(url, stream=True, timeout=60)
        try:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=128 * 1024):
                    if chunk:
                        f.write(chunk)
            os.replace(tmp, destino)
            return destino
        finally:
            close = getattr(r, "close", None)
            if close:
                close()
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _configurar_log():
    """Log a fichero junto a la config (para diagnosticar problemas a distancia)."""
    log = logging.getLogger("fichacsirc")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    try:
        ruta = os.path.join(os.path.dirname(CONFIG_PATH) or ".", "fichacsirc.log")
        h = logging.handlers.RotatingFileHandler(
            ruta, maxBytes=200_000, backupCount=1, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
    except Exception:
        log.addHandler(logging.NullHandler())
    return log


LOG = _configurar_log()


def _msg_configurar():
    # Desde la 3.0 el asistente va dentro de la app (y en Windows tiene su
    # acceso "FichaCSIRC - Configurar" en el menu Inicio).
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return "En FichaCSIRC: Herramientas > Configuración (asistente)."
        return ('Abre "FichaCSIRC - Configurar" (menú Inicio) o, en la app, '
                "Herramientas > Configuración (asistente).")
    if os.name != "nt":
        return 'Ejecuta primero "python3 configurar_gui.py"'
    return 'Ejecuta primero "FichaCSIRC - Configurar.bat"'


def _cargar_config():
    if not os.path.exists(CONFIG_PATH):
        sys.exit("No encuentro 'config.json'. " + _msg_configurar())
    try:
        with open(CONFIG_PATH, encoding="utf-8-sig") as f:  # tolera BOM (Bloc de notas)
            return json.load(f)
    except Exception as e:
        sys.exit(f"No se pudo leer config.json: {e}")


_cfg = _cargar_config()
BASE_URL = str(_cfg.get("base_url", "")).rstrip("/")
API_KEY = _cfg.get("api_key", "")
ACTIVIDAD_DEFECTO = _cfg.get("actividad_defecto") or _cfg.get("actividad") or None
JORNADA_INV = _cfg.get("jornada_invierno", 7)
JORNADA_VER = _cfg.get("jornada_verano", JORNADA_INV)
TIENE_VERANO = _cfg.get("tiene_verano", True)
VERANO_INICIO = tuple(_cfg.get("verano_inicio", [6, 16]))
VERANO_FIN = tuple(_cfg.get("verano_fin", [9, 15]))
FAVORITOS = _cfg.get("favoritos", [])
NO_LABORABLES = dict(_cfg.get("no_laborables", {}))  # "AAAA-MM-DD" -> motivo
PLANTILLAS = list(_cfg.get("plantillas", []))
# Permisos por horas: "AAAA-MM-DD" -> [{"tipo": id, "horas": float}]. A diferencia
# de un dia no laborable (objetivo 0), un permiso RESTA horas al objetivo del dia.
PERMISOS = dict(_cfg.get("permisos", {}))
# Modalidades de trabajo (NO son dias no laborables: se trabaja igual). Cada
# una es un conjunto de fechas "AAAA-MM-DD".
GUARDIAS = set(_cfg.get("guardias", []))
TELETRABAJO = set(_cfg.get("teletrabajo", []))


def config_valor(clave, defecto=None):
    return _cfg.get(clave, defecto)


def escribir_json_atomico(ruta, datos):
    """Escribe el JSON en un temporal y lo pone en su sitio de golpe (os.replace).

    config.json se reescribe a menudo (geometria al cerrar, ultimo chequeo de
    version, cada marca de dia...). Escribiendo encima, un corte de luz o un
    cierre a mitad lo dejaba truncado y la app ya no arrancaba, perdiendo API
    key, permisos, plantillas y festivos. Asi o queda el viejo o el nuevo."""
    tmp = f"{ruta}.{os.getpid()}-{threading.get_ident()}.tmp"   # propio: nunca dos sobre el mismo
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    for intento in (1, 2, 3):
        try:
            os.replace(tmp, ruta)
            if os.path.abspath(ruta) == os.path.abspath(CONFIG_PATH):
                _copia_de_seguridad(datos)
            return
        except PermissionError:
            # Windows: otro proceso (el aviso de fichaje) puede tenerlo abierto
            # justo en ese instante.
            if intento == 3:
                raise
            time.sleep(0.2)


def _copia_de_seguridad(cfg):
    """Copia en copias/ si cambio algo que importa (ver copias.py). Nunca debe
    impedir guardar."""
    try:
        import copias
        copias.quizas_copiar(CONFIG_PATH, cfg)
    except Exception as e:
        LOG.warning("No se pudo hacer la copia de seguridad: %s", e)


def guardar_config_valores(valores):
    """Actualiza varias claves de config.json en una sola lectura/escritura.
    Con el turno de config.json: leer, cambiar y escribir sin que otro hilo
    escriba en medio (si no, uno pisaba al otro y se perdia un cambio)."""
    # 3.2.2: si no se puede leer, NO se parte de vacio (asi se perdio una
    # config entera en la 3.2.0): leer_para_cambiar lanza y no se escribe.
    import configurar
    with configurar.CANDADO_CONFIG:
        cfg = configurar.leer_para_cambiar()
        cfg.update(valores)
        configurar.escribir_config(cfg)
        _cfg.update(valores)


def guardar_config_valor(clave, valor):
    """Actualiza una clave de config.json sin tocar el resto."""
    guardar_config_valores({clave: valor})

ACTIVIDADES = ["actuacion tecnica", "correctivo", "formacion",
               "gestion/planificacion", "soporte"]
DIAS_ES = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes"]


# ----------------------- API -----------------------

def _auth():
    token = base64.b64encode(f"apikey:{API_KEY}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


def _get(path, params=None):
    r = None
    for intento in (1, 2):  # un reintento ante errores transitorios de red
        try:
            r = requests.get(f"{BASE_URL}{path}", headers=_auth(),
                             params=params, timeout=30)
            break
        except (requests.ConnectionError, requests.Timeout) as e:
            if intento == 2:
                LOG.warning("GET %s fallo tras reintentar: %s", path, e)
                raise
            time.sleep(0.8)
    if r.status_code >= 400:
        LOG.warning("GET %s -> %s", path, r.status_code)
    if r.status_code == 401:
        raise RuntimeError("Acceso denegado (401): la API key no es válida o ha caducado. "
                           + _msg_configurar())
    r.raise_for_status()
    return r.json()


def _get_todos(path, params=None):
    """Todos los elementos de un listado, siguiendo la paginacion por offset
    (con pageSize fijo los resultados a partir del 200 se perdian en silencio)."""
    params = dict(params or {})
    params.setdefault("pageSize", 200)
    out = []
    offset = 1
    while True:
        params["offset"] = offset
        data = _get(path, params=params)
        elems = data.get("_embedded", {}).get("elements", [])
        out.extend(elems)
        total = data.get("total", len(out))
        if not elems or len(out) >= total:
            return out
        offset += 1


_ME = None


def _me(estricto=False):
    """Datos del usuario autenticado (cacheados tras la primera respuesta valida).

    Por defecto un fallo devuelve {} (para pintar el nombre no merece la pena
    romper nada). Con estricto=True el error se propaga: lo usa quien NO puede
    seguir sin saber quien eres."""
    global _ME
    if not _ME:
        try:
            _ME = _get("/api/v3/users/me")
        except Exception:
            if estricto:
                raise
            return {}
    return _ME


def _user_id(estricto=False):
    return str(_me(estricto).get("id", ""))


def nombre_usuario():
    return _me().get("name", "")


_DUR_FECHA = {"W": 168.0, "D": 24.0}
_DUR_HORA = {"H": 1.0, "M": 1 / 60.0, "S": 1 / 3600.0}


def _parse_horas(iso):
    """'PT3H30M' -> 3.5; 'P1DT6H' -> 30 (como duracion() de la 4.0).

    Semanas (168 h), dias (24 h), horas, minutos y segundos; anos y meses no
    se cuentan (no tienen horas fijas). La M antes de la T es un mes."""
    if not iso:
        return 0.0
    fecha, _, hora = str(iso).strip().upper().partition("T")
    total = 0.0
    for parte, unidades in ((fecha, _DUR_FECHA), (hora, _DUR_HORA)):
        for num, u in re.findall(r"(\d+(?:[.,]\d+)?)([A-Z])", parte):
            total += float(num.replace(",", ".")) * unidades.get(u, 0.0)
    return round(total, 4)


def _iso_dur(horas):
    total = int(round(horas * 60))
    h, m = divmod(total, 60)
    s = "PT"
    if h:
        s += f"{h}H"
    if m:
        s += f"{m}M"
    return s if s != "PT" else "PT0H"


def _fmt(horas):
    return (f"{horas:.2f}".rstrip("0").rstrip(".")) + "h"


def horas_csv(horas):
    """Horas para el CSV: '6,5' y no '6.5'. El CSV va con ';' para el Excel en
    español, que usa coma decimal: con punto, '6.5' se leia como texto o como
    fecha (6 de mayo) y los totales no sumaban."""
    return _fmt(horas)[:-1].replace(".", ",")


def entradas_dia(fecha_iso):
    # Sin saber quien eres NO se consulta. Antes, si /users/me fallaba (un
    # corte puntual), se pedia el dia SIN filtro de usuario y la API devolvia
    # los apuntes de todos los que puedes ver: en un proyecto con permiso de
    # ver horas, las de tus compañeros se sumaban a tu jornada y aparecian en
    # la tabla como tuyas (con su boton de eliminar).
    uid = _user_id(estricto=True)
    if not uid:
        raise RuntimeError("No se pudo identificar tu usuario en ProyectosTic.")
    filtros = [{"spent_on": {"operator": "=d", "values": [fecha_iso]}},
               {"user": {"operator": "=", "values": [uid]}}]
    data = _get("/api/v3/time_entries",
                params={"filters": json.dumps(filtros), "pageSize": 100})
    return [_apunte(e) for e in data.get("_embedded", {}).get("elements", [])]


def _apunte(e):
    """Un time_entry de la API -> el dict de apunte que usa toda la app."""
    links = e.get("_links", {})
    wp = links.get("workPackage", {})
    _href = wp.get("href", "") or ""
    _wpid = _href.rstrip("/").split("/")[-1] if _href else ""
    return {
        "id": e["id"],
        "wp_id": _wpid,
        "horas": _parse_horas(e.get("hours")),
        "wp_titulo": wp.get("title", "?"),
        "comentario": (e.get("comment") or {}).get("raw", ""),
        "actividad": links.get("activity", {}).get("title", ""),
    }


def entradas_rango(desde_iso, hasta_iso):
    """Tus apuntes entre dos fechas (ambas incluidas), en UNA consulta paginada.
    Cada apunte lleva ademas su 'fecha'. Mismo blindaje que entradas_dia: sin
    usuario identificado no se consulta."""
    uid = _user_id(estricto=True)
    if not uid:
        raise RuntimeError("No se pudo identificar tu usuario en ProyectosTic.")
    filtros = [{"spent_on": {"operator": "<>d", "values": [desde_iso, hasta_iso]}},
               {"user": {"operator": "=", "values": [uid]}}]
    out = []
    for e in _get_todos("/api/v3/time_entries", {"filters": json.dumps(filtros)}):
        a = _apunte(e)
        a["fecha"] = str(e.get("spentOn", ""))
        out.append(a)
    return out


# Caché de actividades POR work package: las actividades permitidas se
# configuran por proyecto, asi que no se pueden compartir entre tareas.
_ACT_CACHE = {}


def _actividades_disponibles(wp_id):
    """Devuelve {nombre: href} de las actividades permitidas para ESE work
    package, via el formulario de time_entries (compatible con todas las
    versiones de OpenProject). Se cachea por wp_id."""
    key = str(wp_id)
    if key in _ACT_CACHE:
        return _ACT_CACHE[key]
    body = {"_links": {"workPackage": {"href": f"/api/v3/work_packages/{wp_id}"}}}
    # Va antes de crear o cambiar un apunte: un corte o un 401 aqui llegaban en
    # crudo ("HTTPSConnectionPool ... Max retries exceeded"). Es solo una
    # consulta: no se ha escrito nada todavia.
    try:
        r = requests.post(f"{BASE_URL}/api/v3/time_entries/form",
                          headers=_auth(), json=body, timeout=30)
    except requests.Timeout as e:
        LOG.warning("Actividades de wp=%s: tiempo agotado: %s", wp_id, e)
        raise RuntimeError("ProyectosTIC no ha contestado a tiempo al consultar las actividades "
                           "de la tarea: no se ha cambiado nada. Vuelve a probar.") from e
    except requests.ConnectionError as e:
        LOG.warning("Actividades de wp=%s: sin conexion: %s", wp_id, e)
        raise RuntimeError("Se ha perdido la conexión con ProyectosTIC (mira la red o la VPN): "
                           "no se ha cambiado nada.") from e
    if r.status_code == 401:
        raise RuntimeError("Acceso denegado (401): la API key no es válida o ha caducado. "
                           + _msg_configurar())
    r.raise_for_status()
    data = r.json()
    vals = (data.get("_embedded", {}).get("schema", {})
                .get("activity", {}).get("_embedded", {}).get("allowedValues", []))
    acts = {}
    for v in vals:
        nombre = v.get("name") or v.get("_links", {}).get("self", {}).get("title", "")
        href = v.get("_links", {}).get("self", {}).get("href", "")
        if nombre and href:
            acts[nombre] = href
    _ACT_CACHE[key] = acts
    return acts


def _actividad_href(wp_id, nombre):
    """href de la actividad 'nombre' en esa tarea, o None si no existe en ella.

    Si la consulta FALLA se propaga el error: antes se tragaba y el apunte se
    creaba igualmente sin actividad, asi que OpenProject le ponia la de por
    defecto y el usuario no se enteraba de que se habia imputado con otra.
    Por parte del nombre solo vale si casa con UNA: con "soporte" entre
    "Soporte remoto" y "Soporte presencial" no se elige una al azar."""
    acts = _actividades_disponibles(wp_id)
    buscado = str(nombre).lower()
    for name, href in acts.items():
        if name.lower() == buscado:
            return href
    parciales = [href for name, href in acts.items() if buscado in name.lower()]
    return parciales[0] if len(parciales) == 1 else None


class ActividadNoDisponible(RuntimeError):
    """La actividad pedida no existe (o no es la unica que encaja) en la tarea."""


def _href_o_error(wp_id, actividad, que):
    href = _actividad_href(wp_id, actividad)
    if not href:
        LOG.warning("La actividad %r no existe en wp=%s", actividad, wp_id)
        raise ActividadNoDisponible(
            f"La actividad «{actividad}» no está disponible en esa tarea: elige otra "
            f"({que}).")
    return href


def _escribir(metodo, path, **kw):
    """POST/PATCH/DELETE de un apunte con los mismos textos que las lecturas:
    antes un corte o un tiempo agotado llegaba en crudo ("HTTPSConnectionPool
    ... Read timed out") y un 401 como "Error 401: {...}". Con tiempo agotado
    el cambio PUEDE haberse hecho: se dice, para no repetirlo a ciegas."""
    try:
        r = getattr(requests, metodo.lower())(f"{BASE_URL}{path}", headers=_auth(), timeout=30, **kw)
    except requests.ConnectTimeout as e:
        # hereda de Timeout y de ConnectionError: no llego a conectar, asi que
        # la peticion no salio (no es el "no se sabe" de un ReadTimeout)
        LOG.warning("%s %s: no se pudo conectar: %s", metodo, path, e)
        raise RuntimeError("No se ha podido conectar con ProyectosTIC (mira la red o la VPN): "
                           "no se ha cambiado nada.") from e
    except requests.Timeout as e:
        LOG.warning("%s %s: tiempo agotado: %s", metodo, path, e)
        raise RuntimeError("ProyectosTIC no ha contestado a tiempo y no se sabe si el cambio "
                           "llegó a hacerse: recarga (F5) antes de repetirlo.") from e
    except requests.ConnectionError as e:
        LOG.warning("%s %s: sin conexion: %s", metodo, path, e)
        raise RuntimeError("Se ha perdido la conexión con ProyectosTIC (mira la red o la VPN). "
                           "Recarga (F5) antes de repetir, por si llegó a hacerse.") from e
    if r.status_code == 401:
        raise RuntimeError("Acceso denegado (401): la API key no es válida o ha caducado. "
                           + _msg_configurar())
    return r


def crear_entrada(fecha_iso, wp_id, horas, comentario, actividad):
    """Crea el apunte. Si la actividad no existe en la tarea NO se crea
    (ActividadNoDisponible): antes se creaba sin ella, OpenProject le ponia la
    de por defecto y la app decia "creado" como si nada."""
    payload = {
        "hours": _iso_dur(horas),
        "spentOn": fecha_iso,
        "comment": {"raw": comentario or ""},
        "_links": {"workPackage": {"href": f"/api/v3/work_packages/{wp_id}"}},
    }
    if actividad:
        payload["_links"]["activity"] = {"href": _href_o_error(wp_id, actividad, "no se ha imputado nada")}
    r = _escribir("POST", "/api/v3/time_entries", json=payload)
    if r.status_code not in (200, 201):
        LOG.error("Crear apunte fallo %s: %s", r.status_code, r.text[:200])
        raise RuntimeError(mensaje_error_apunte(r.text, r.status_code))
    LOG.info("Apunte creado: %s %sh wp=%s", fecha_iso, horas, wp_id)
    # El id permite deshacer un alta (Editar dia -> Deshacer la borra).
    try:
        return r.json().get("id")
    except Exception:
        return None


def actualizar_entrada(entry_id, horas, comentario, actividad=None, wp_id=None):
    """Edita horas/comentario (y la actividad, si se pasa) de un apunte. Para
    no tocar la actividad, actividad=None. Si la pedida no existe en la tarea,
    no se cambia nada (ActividadNoDisponible): antes se guardaban las horas y
    la actividad se quedaba como estaba, sin decirlo."""
    payload = {
        "hours": _iso_dur(horas),
        "comment": {"raw": comentario or ""},
    }
    if actividad and wp_id:
        payload["_links"] = {"activity": {"href": _href_o_error(wp_id, actividad, "no se ha cambiado el apunte")}}
    r = _escribir("PATCH", f"/api/v3/time_entries/{entry_id}", json=payload)
    if r.status_code not in (200, 201):
        LOG.error("Actualizar apunte %s fallo %s: %s",
                  entry_id, r.status_code, r.text[:200])
        raise RuntimeError(mensaje_error_apunte(r.text, r.status_code))
    LOG.info("Apunte %s actualizado: %sh", entry_id, horas)


def eliminar_entrada(entry_id):
    r = _escribir("DELETE", f"/api/v3/time_entries/{entry_id}")
    if r.status_code not in (200, 204):
        LOG.error("Eliminar apunte %s fallo %s: %s",
                  entry_id, r.status_code, r.text[:200])
        raise RuntimeError(mensaje_error_apunte(r.text, r.status_code))
    LOG.info("Apunte %s eliminado", entry_id)


def info_wp(wp_id):
    try:
        w = _get(f"/api/v3/work_packages/{wp_id}")
        return {"id": int(w["id"]), "nombre": w.get("subject", "?")}
    except Exception:
        return None


def proyectos():
    return [{"id": int(p["id"]), "nombre": p.get("name", "?")}
            for p in _get_todos("/api/v3/projects")]


def _wp_resumen(w):
    """Lo que se ensena de una tarea: id, nombre, su proyecto y su tarea padre.
    El proyecto y el padre distinguen las muchas "Mantenimientos" que hay
    colgando de padres distintos (vienen en _links, sin consultas extra)."""
    links = w.get("_links") or {}
    return {"id": int(w["id"]), "nombre": w.get("subject", "?"),
            "proyecto": (links.get("project") or {}).get("title") or "",
            "padre": (links.get("parent") or {}).get("title") or ""}


def tareas_proyecto(pid):
    """Las tareas abiertas de un proyecto. Cada una dice ademas de cual cuelga
    (padre_id; None si cuelga del proyecto), para pintarlas en arbol."""
    out = []
    for w in _get_todos(f"/api/v3/projects/{pid}/work_packages"):
        t = _wp_resumen(w)
        padre = ((w.get("_links") or {}).get("parent") or {}).get("href")
        t["padre_id"] = _id_de_href(padre) if padre else None
        out.append(t)
    return out


MAX_TODAS = 1000      # "Buscar en todo" sin texto: tope de tareas que se traen


def buscar_wp(texto, limite=50):
    """Busca tareas en TODOS los proyectos visibles: por su NUMERO (12345 o
    #12345, la tarea exacta), por texto en el nombre (de 1 letra en adelante)
    o, sin texto, TODAS las abiertas (hasta MAX_TODAS). Lanza excepcion si
    falla la red (el que llama decide como avisar)."""
    t = (texto or "").strip()
    if not t:
        filtros = [{"status": {"operator": "o", "values": []}}]
        out, offset = [], 1
        while len(out) < MAX_TODAS:
            data = _get("/api/v3/work_packages",
                        params={"filters": json.dumps(filtros), "pageSize": 200, "offset": offset,
                                "sortBy": json.dumps([["subject", "asc"]])})
            elems = data.get("_embedded", {}).get("elements", [])
            out.extend(_wp_resumen(w) for w in elems)
            if not elems or len(out) >= data.get("total", len(out)):
                break
            offset += 1
        return out[:MAX_TODAS]
    m = re.fullmatch(r"#?(\d+)", t)
    if m:
        try:
            return [_wp_resumen(_get(f"/api/v3/work_packages/{int(m.group(1))}"))]
        except requests.HTTPError as e:
            # no existe, o es de un proyecto en el que no estas: "no encontrada"
            if e.response is not None and e.response.status_code in (403, 404):
                return []
            raise
    filtros = [{"subject": {"operator": "~", "values": [t]}}]
    data = _get("/api/v3/work_packages",
                params={"filters": json.dumps(filtros), "pageSize": limite})
    return [_wp_resumen(w) for w in data.get("_embedded", {}).get("elements", [])]


# ----------------------- crear tareas -----------------------
# (igual que tauri/src/openproject.rs: la app de Rust y esta hacen lo mismo)

class TareaRechazada(RuntimeError):
    """ProyectosTIC no ha aceptado la tarea; el mensaje dice por que."""


def proyectos_crear():
    """Los proyectos en los que ProyectosTIC deja a este usuario crear tareas
    (permiso "añadir paquetes de trabajo", que va por proyecto y rol): solo a
    quien lo tiene le pone el enlace createWorkPackage."""
    out = []
    for p in _get_todos("/api/v3/projects"):
        links = p.get("_links") or {}
        if any((links.get(k) or {}).get("href")
               for k in ("createWorkPackageImmediately", "createWorkPackage")):
            out.append({"id": int(p["id"]), "nombre": p.get("name", "?")})
    return out


def proyecto_de_capacidad(c):
    """El proyecto de un permiso de /capabilities (None si no va por proyecto)."""
    ctx = (c.get("_links") or {}).get("context") or {}
    if "/projects/" not in str(ctx.get("href") or ""):
        return None
    pid = _id_de_href(ctx["href"])
    return {"id": pid, "nombre": ctx.get("title") or "?"} if pid else None


def proyectos_modificar():
    """Los proyectos en los que este usuario puede MODIFICAR tareas (permiso
    "editar paquetes de trabajo"). Los proyectos no lo dicen con un enlace,
    como el de crear: se pregunta a /api/v3/capabilities."""
    uid = _user_id()
    if not uid:
        return []
    filtros = json.dumps([{"principal": {"operator": "=", "values": [uid]}},
                          {"action": {"operator": "=", "values": ["work_packages/update"]}}])
    caps = _get_todos("/api/v3/capabilities", {"filters": filtros})
    return [p for p in map(proyecto_de_capacidad, caps) if p]


def asignable_de(x):
    """Una persona a la que se le puede asignar una tarea (None si es un grupo
    u otra cosa: de momento solo se asigna a personas)."""
    if not isinstance(x, dict) or x.get("_type") != "User" or x.get("id") is None:
        return None
    return {"id": int(x["id"]), "nombre": x.get("name") or "?"}


def asignables(pid):
    """Las personas a las que ProyectosTIC deja asignar tareas en el proyecto
    (sus miembros con un rol asignable), por nombre."""
    out = [p for p in map(asignable_de, _get_todos(f"/api/v3/projects/{int(pid)}/available_assignees")) if p]
    return sorted(out, key=lambda p: (p["nombre"].lower(), p["id"]))


def _id_de_href(href):
    try:
        return int(str(href).rstrip("/").rsplit("/", 1)[-1])
    except (TypeError, ValueError):
        return None


def _mensajes_error(v):
    """Los mensajes de un error de ProyectosTIC (uno, o varios juntos)."""
    if not isinstance(v, dict):
        return []
    varios = [x.get("message") for x in (v.get("_embedded") or {}).get("errors") or []
              if isinstance(x, dict) and x.get("message")]
    if varios:
        return varios
    m = v.get("message")
    return [m] if isinstance(m, str) and m.strip() else []


def _motivo_o(texto, si_no):
    """Lo que dice ProyectosTIC en su respuesta de error; si no dice nada, si_no."""
    try:
        msgs = _mensajes_error(json.loads(texto))
    except ValueError:
        msgs = []
    return " ".join(msgs) if msgs else si_no


def mensaje_error_tarea(texto, codigo):
    """Por que ProyectosTIC no ha aceptado una tarea, para el usuario."""
    if codigo == 403:
        return "ProyectosTIC no te deja crear tareas en este proyecto."
    if codigo == 404:
        return ("ProyectosTIC no encuentra el proyecto (o la tarea de la que cuelga): "
                "ya no existe o no lo ves.")
    return _motivo_o(texto, f"ProyectosTIC no ha aceptado la tarea (error {codigo}).")


TAREA_NO_ESTA = "ProyectosTIC no encuentra la tarea: ya no existe o no la ves."


def mensaje_error_cambio(texto, codigo):
    """Por que ProyectosTIC no ha aceptado el cambio de una tarea."""
    if codigo == 403:
        return "ProyectosTIC no te deja modificar esta tarea."
    if codigo == 404:
        return TAREA_NO_ESTA
    if codigo == 409:
        return ("Alguien ha cambiado la tarea mientras tanto. Vuelve a abrirla para ver "
                "cómo está y repite el cambio.")
    return _motivo_o(texto, f"ProyectosTIC no ha aceptado el cambio (error {codigo}).")


def mensaje_error_apunte(texto, codigo):
    """Por que ProyectosTIC no ha aceptado un apunte (crearlo, cambiarlo o
    borrarlo): el mensaje de su respuesta, no el JSON crudo; si no trae
    ninguno, "Error 422: " y el principio de la respuesta (como la 4.0)."""
    if codigo == 403:
        return ("ProyectosTIC no te deja imputar ni cambiar horas en esta tarea (403): "
                "pide permiso en su proyecto.")
    if codigo == 404:
        return "ProyectosTIC no encuentra el apunte o la tarea (404): ya no existe o no la ves."
    texto = texto if isinstance(texto, str) else ""
    return _motivo_o(texto, f"Error {codigo}: {texto[:200]}".rstrip())


def cuerpo_tarea(pid, titulo, tipo=None, padre=None, descripcion="", asignado=None, estimado=None):
    """Lo que se manda para crear (o validar) una tarea. Solo el titulo y el
    proyecto son obligatorios; lo demas toma los valores por defecto.
    estimado: horas de tiempo estimado (sin el, no se manda)."""
    links = {"project": {"href": f"/api/v3/projects/{int(pid)}"}}
    if tipo:
        links["type"] = {"href": f"/api/v3/types/{int(tipo)}"}
    if padre:
        links["parent"] = {"href": f"/api/v3/work_packages/{int(padre)}"}
    if asignado:
        links["assignee"] = {"href": f"/api/v3/users/{asignado}"}
    cuerpo = {"subject": titulo, "_links": links}
    if (descripcion or "").strip():
        cuerpo["description"] = {"format": "markdown", "raw": descripcion.strip()}
    if estimado:
        cuerpo["estimatedTime"] = _iso_dur(estimado)
    return cuerpo


def _horas_estimadas(w):
    """ "PT1H30M" -> 1.5; sin tiempo (o a cero), None."""
    h = _parse_horas(w.get("estimatedTime"))
    return round(h, 4) if h > 0 else None


def es_editable(w):
    """¿Deja ProyectosTIC a este usuario modificar la tarea? (solo entonces le
    pone el enlace "update")."""
    links = w.get("_links") or {}
    return any((links.get(k) or {}).get("href") for k in ("updateImmediately", "update"))


def datos_tarea(w, form=None):
    """De una tarea de ProyectosTIC, lo que ensena el dialogo de Modificar. Con
    el formulario de modificarla (form) se sabe que campos deja tocar; sin el se
    dan por buenos (lo que no deje, lo dira al guardar)."""
    links = w.get("_links") or {}
    esquema = ((form or {}).get("_embedded") or {}).get("schema") or {}

    def deja(campo):
        v = (esquema.get(campo) or {}).get("writable")
        return v if isinstance(v, bool) else True

    def enlace(k):
        return links.get(k) or {}

    padre = _id_de_href(enlace("parent").get("href")) if enlace("parent").get("href") else None
    asignado = _id_de_href(enlace("assignee").get("href")) if enlace("assignee").get("href") else None
    proyecto = _id_de_href(enlace("project").get("href")) if enlace("project").get("href") else None
    return {
        "id": int(w["id"]),
        "titulo": w.get("subject") or "",
        "descripcion": (w.get("description") or {}).get("raw") or "",
        "estimado": _horas_estimadas(w),
        "version": int(w.get("lockVersion") or 0),
        "proyecto": {"id": proyecto, "nombre": enlace("project").get("title") or ""},
        "tipo": enlace("type").get("title") or "",
        "estado": enlace("status").get("title") or "",
        "padre": {"id": padre, "nombre": enlace("parent").get("title") or "?"} if padre is not None else None,
        "asignado": ({"id": asignado, "nombre": enlace("assignee").get("title") or "?"}
                     if asignado is not None else None),
        "editable": es_editable(w),
        "puede": {"titulo": deja("subject"), "descripcion": deja("description"),
                  "estimado": deja("estimatedTime"), "padre": deja("parent"),
                  "asignado": deja("assignee")},
    }


def cuerpo_cambio(version, cambios):
    """Lo que se manda para modificar una tarea: la version que se leyo (si
    alguien la cambio despues, ProyectosTIC lo rechaza) y SOLO lo que cambia.
    cambios: las claves que cambian de titulo, descripcion, estimado (None lo
    quita), padre (None: que no cuelgue de ninguna) y asignado (el numero de
    la persona; None: sin asignar)."""
    cuerpo = {"lockVersion": version}
    if "titulo" in cambios:
        cuerpo["subject"] = cambios["titulo"]
    if "descripcion" in cambios:
        cuerpo["description"] = {"format": "markdown", "raw": cambios["descripcion"]}
    if "estimado" in cambios:
        cuerpo["estimatedTime"] = _iso_dur(cambios["estimado"]) if cambios["estimado"] else None
    if "padre" in cambios:
        p = cambios["padre"]
        cuerpo["_links"] = {"parent": {"href": f"/api/v3/work_packages/{int(p)}" if p else None}}
    if "asignado" in cambios:
        a = cambios["asignado"]
        cuerpo.setdefault("_links", {})["assignee"] = {"href": f"/api/v3/users/{int(a)}" if a else None}
    return cuerpo


def nodo_plan(w, cerrados):
    """Una tarea del arbol que se va a duplicar: su tipo, de cual cuelga, si
    esta cerrada (su estado esta entre 'cerrados') y su tiempo estimado."""
    links = w.get("_links") or {}

    def num(k):
        href = (links.get(k) or {}).get("href")
        return _id_de_href(href) if href else None

    return {"id": int(w["id"]), "nombre": w.get("subject") or "?", "padre_id": num("parent"),
            "tipo": {"id": num("type"), "nombre": (links.get("type") or {}).get("title") or ""},
            "cerrada": num("status") in cerrados,
            "estimado": _horas_estimadas(w)}


def cuerpo_copia(origen, pid, titulo, tipo=None, padre=None, con_estimado=False):
    """Lo que se manda para crear la copia de 'origen' en el proyecto pid: su
    descripcion y su prioridad, con el titulo, el tipo y el padre que se digan.
    El tiempo estimado, solo si se pide (en las que tendran tareas colgando lo
    calcula ProyectosTIC). Ni asignado, ni fechas, ni estado: nace como nueva."""
    cuerpo = cuerpo_tarea(pid, titulo, tipo, padre, (origen.get("description") or {}).get("raw") or "",
                          estimado=_horas_estimadas(origen) if con_estimado else None)
    prioridad = ((origen.get("_links") or {}).get("priority") or {}).get("href") or ""
    if "/api/v3/priorities/" in prioridad:
        cuerpo["_links"]["priority"] = {"href": prioridad}
    return cuerpo


def filtro_hijas(ids):
    """El filtro "las que cuelgan directamente de estas tareas"."""
    return json.dumps([{"parent": {"operator": "=", "values": [str(i) for i in ids]}}], separators=(",", ":"))


_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")


def opciones_tarea(form):
    """Del formulario de crear tarea, lo que pinta el dialogo: los tipos del
    proyecto (con su color), el que viene por defecto, si la tarea se le puede
    asignar al usuario (se valida con el puesto) y lo que ProyectosTIC pide de
    mas y la app no rellena (campos propios obligatorios)."""
    emb = form.get("_embedded") or {}
    esquema = (emb.get("schema") or {}).get("type") or {}
    tipos = [{"id": int(t["id"]), "nombre": t.get("name") or "?",
              "color": t["color"] if _COLOR.fullmatch(str(t.get("color") or "")) else "",
              "hito": bool(t.get("isMilestone"))}
             for t in (esquema.get("_embedded") or {}).get("allowedValues") or [] if t.get("id") is not None]
    if not tipos:      # solo enlazados (sin incrustar): el nombre y el numero, sin color
        tipos = [{"id": _id_de_href(t.get("href")), "nombre": t.get("title") or "?", "color": "", "hito": False}
                 for t in (esquema.get("_links") or {}).get("allowedValues") or []
                 if _id_de_href(t.get("href")) is not None]
    errores = emb.get("validationErrors") or {}
    faltan = [m for k, v in errores.items() if k not in ("assignee", "subject") for m in _mensajes_error(v)]
    estimable = (((emb.get("schema") or {}).get("estimatedTime") or {}).get("writable"))
    return {"tipos": tipos,
            "tipo": _id_de_href((((emb.get("payload") or {}).get("_links") or {}).get("type") or {}).get("href")),
            "asignable": "assignee" not in errores,
            # el tiempo estimado se puede poner salvo que el formulario diga que no
            "estimable": estimable if isinstance(estimable, bool) else True,
            "faltan": faltan}


def _enviar_tarea(ruta, cuerpo, oks, metodo="post", motivo=mensaje_error_tarea):
    """Peticion que crea, valida o cambia una tarea: lo que diga ProyectosTIC,
    con su motivo en claro (motivo) si no la acepta (422, 403, 404, 409)."""
    r = getattr(requests, metodo)(f"{BASE_URL}{ruta}", headers=_auth(), json=cuerpo, timeout=30)
    if r.status_code in oks:
        return r.json()
    LOG.warning("%s %s -> %s: %s", metodo.upper(), ruta, r.status_code, r.text[:200])
    if r.status_code == 401:
        raise RuntimeError("Acceso denegado (401): la API key no es válida o ha caducado. "
                           + _msg_configurar())
    if r.status_code >= 500:
        raise RuntimeError(f"ProyectosTIC respondió con un error ({r.status_code}).")
    raise TareaRechazada(motivo(r.text, r.status_code))


def formulario_tarea(cuerpo):
    """El "formulario" de crear tarea: NO crea nada. Dice que tipos admite el
    proyecto, los valores por defecto y que le falta al cuerpo para valer."""
    return _enviar_tarea("/api/v3/work_packages/form", cuerpo, (200,))


def crear_tarea(cuerpo, avisar=True):
    """Crea la tarea y devuelve su resumen (id, nombre, proyecto y padre).
    avisar: con los avisos de siempre a quien siga el proyecto; al duplicar un
    arbol entero se crean sin avisos (notify=false), que serian decenas."""
    w = _enviar_tarea("/api/v3/work_packages" + ("" if avisar else "?notify=false"), cuerpo, (200, 201))
    LOG.info("Tarea creada: %s", w.get("id"))
    return _wp_resumen(w)


# ---- modificar y duplicar tareas ----

def tarea(wp_id):
    """Una tarea tal como esta en ProyectosTIC (la respuesta entera)."""
    try:
        return _get(f"/api/v3/work_packages/{int(wp_id)}")
    except requests.HTTPError as e:
        if getattr(e.response, "status_code", None) in (403, 404):
            raise TareaRechazada(TAREA_NO_ESTA) from None
        raise


def formulario_cambio(wp_id, version):
    """El "formulario" de MODIFICAR una tarea: no cambia nada; dice que campos
    deja tocar ProyectosTIC a este usuario (schema.<campo>.writable)."""
    return _enviar_tarea(f"/api/v3/work_packages/{int(wp_id)}/form", {"lockVersion": version}, (200,),
                         motivo=mensaje_error_cambio)


def modificar_tarea(wp_id, cuerpo):
    """Cambia una tarea (solo lo que va en el cuerpo) y devuelve su resumen."""
    w = _enviar_tarea(f"/api/v3/work_packages/{int(wp_id)}", cuerpo, (200,), metodo="patch",
                      motivo=mensaje_error_cambio)
    LOG.info("Tarea modificada: %s", w.get("id"))
    return _wp_resumen(w)


def estados_cerrados():
    """Los estados de ProyectosTIC que cuentan como "cerrada"."""
    return {int(s["id"]) for s in _get_todos("/api/v3/statuses") if s.get("isClosed") and s.get("id") is not None}


MAX_NIVELES = 15      # hasta donde se baja buscando las que cuelgan de una tarea


class ArbolDemasiadoHondo(RuntimeError):
    """De la tarea cuelgan tareas a mas de MAX_NIVELES niveles: no se da por
    completo un arbol cortado."""


def descendientes(wp_id, tope):
    """Todas las tareas que cuelgan de wp_id, a cualquier nivel, abiertas y
    cerradas (con el filtro puesto no se aplica el de "solo abiertas"). Nivel a
    nivel, primero las de arriba. None si pasan de 'tope'; ArbolDemasiadoHondo
    si bajan mas de MAX_NIVELES."""
    out, vistas, nivel = [], {int(wp_id)}, [int(wp_id)]
    # una vuelta de mas: solo para saber si las del ultimo nivel tienen hijas
    for vuelta in range(MAX_NIVELES + 1):
        siguiente = []
        for i in range(0, len(nivel), 40):
            for w in _get_todos("/api/v3/work_packages", {"filters": filtro_hijas(nivel[i:i + 40])}):
                n = w.get("id")
                if n is None or int(n) in vistas:
                    continue
                vistas.add(int(n))
                if vuelta == MAX_NIVELES:
                    raise ArbolDemasiadoHondo(
                        f"De esta tarea cuelgan tareas a más de {MAX_NIVELES} niveles: "
                        "son demasiados para duplicarla desde aquí.")
                if len(out) >= tope:
                    return None
                siguiente.append(int(n))
                out.append(w)
        if not siguiente:
            break
        nivel = siguiente
    return out


# ----------------------- entradas de usuario -----------------------

def preguntar_horas(pregunta):
    while True:
        r = input(pregunta).strip().replace(",", ".")
        try:
            v = float(r)
            if v > 0:
                return v
        except ValueError:
            pass
        print("  Escribe un numero de horas (ej. 3  o  3.5).")


def elegir_actividad(wp_id=None):
    nombres = []
    if wp_id:
        try:
            nombres = list(_actividades_disponibles(wp_id).keys())
        except Exception:
            nombres = []
    if not nombres:
        nombres = ACTIVIDADES
    def_idx = None
    for i, a in enumerate(nombres):
        if ACTIVIDAD_DEFECTO and a.lower() == str(ACTIVIDAD_DEFECTO).lower():
            def_idx = i
    print("  Actividad:")
    for i, a in enumerate(nombres, 1):
        marca = "  (por defecto)" if def_idx is not None and (i - 1) == def_idx else ""
        print(f"    {i}) {a}{marca}")
    etiqueta = nombres[def_idx] if def_idx is not None else (ACTIVIDAD_DEFECTO or "Enter")
    r = input(f"  Elige [{etiqueta}]: ").strip()
    if not r:
        return nombres[def_idx] if def_idx is not None else ACTIVIDAD_DEFECTO
    if r.isdigit() and 1 <= int(r) <= len(nombres):
        return nombres[int(r) - 1]
    return r


def elegir_tarea():
    print("\n  Elegir tarea:")
    if FAVORITOS:
        print("  Favoritas:")
        for i, wp in enumerate(FAVORITOS, 1):
            print(f"    {i}) {wp['id']}  {wp['nombre'][:44]}")
    print("  Escribe: numero de favorita  |  un ID (ej. 12065)  |  texto para buscar")
    while True:
        r = input("  > ").strip()
        if not r:
            return None
        if r.isdigit() and 1 <= int(r) <= len(FAVORITOS):
            wp = FAVORITOS[int(r) - 1]
            return {"id": int(wp["id"]), "nombre": wp["nombre"]}
        if r.isdigit():
            wp = info_wp(r)
            if wp:
                return wp
            print("  No existe ese ID o no tienes acceso.")
            continue
        try:
            res = buscar_wp(r)
        except Exception as e:
            print(f"  Error al buscar: {e}")
            continue
        if not res:
            print("  Sin resultados. Prueba otro texto o un ID.")
            continue
        print("  Resultados:")
        for i, wp in enumerate(res, 1):
            print(f"    {i}) {wp['id']}  {wp['nombre'][:50]}")
        sel = input("  Elige numero (Enter para cancelar): ").strip()
        if sel.isdigit() and 1 <= int(sel) <= len(res):
            return res[int(sel) - 1]
        print("  Cancelado, prueba otra vez.")


# ----------------------- fechas -----------------------

def _hoy():
    return dt.date.today()


def _lunes():
    h = _hoy()
    return h - dt.timedelta(days=h.weekday())


def es_verano(dia):
    if not TIENE_VERANO:
        return False
    return VERANO_INICIO <= (dia.month, dia.day) <= VERANO_FIN


def jornada_de(dia):
    return JORNADA_VER if es_verano(dia) else JORNADA_INV


def es_no_laborable(fecha_iso):
    return fecha_iso in NO_LABORABLES


def motivo_no_laborable(fecha_iso):
    return NO_LABORABLES.get(fecha_iso, "")


def marcar_no_laborable(fecha_iso, motivo="festivo"):
    NO_LABORABLES[fecha_iso] = motivo
    guardar_config_valor("no_laborables", NO_LABORABLES)


def quitar_no_laborable(fecha_iso):
    NO_LABORABLES.pop(fecha_iso, None)
    guardar_config_valor("no_laborables", NO_LABORABLES)


# ----------------------- festivos -----------------------

AMBITOS = ("nacional", "andalucia", "local")


def _pascua(anio):
    """Domingo de Pascua del anio (algoritmo de Gauss/Butcher)."""
    a = anio % 19
    b, c = divmod(anio, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ll = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ll) // 451
    mes = (h + ll - 7 * m + 114) // 31
    dia = ((h + ll - 7 * m + 114) % 31) + 1
    return dt.date(anio, mes, dia)


def festivos_del_anio(anio, ambitos=AMBITOS):
    """Festivos {fecha_iso: (nombre, ambito)} CALCULADOS para el anio.

    - nacional: fijos + Jueves/Viernes Santo (derivados de la Pascua).
    - andalucia: Dia de Andalucia (28-feb).
    - local: Granada = Toma de Granada (2-ene) + Corpus (Pascua+60), mas los
      festivos locales extra de config (`festivos_locales_extra`, lista de
      'MM-DD' para quien este en otro municipio).
    """
    pascua = _pascua(anio)
    festivos = {}

    def _add(fecha, nombre, ambito):
        # Los festivos que caen en DOMINGO se trasladan al lunes (practica
        # habitual del BOE/Junta; el dialogo de importar pide revisarlos
        # porque la decision final es anual). Los de sabado no se trasladan.
        if fecha.weekday() == 6:
            fecha += dt.timedelta(days=1)
            nombre += " (traslado)"
        festivos[fecha.isoformat()] = (nombre, ambito)

    if "nacional" in ambitos:
        for mes, dia, nombre in [
            (1, 1, "Año Nuevo"), (1, 6, "Reyes"), (5, 1, "Día del Trabajo"),
            (8, 15, "Asunción"), (10, 12, "Fiesta Nacional"),
            (11, 1, "Todos los Santos"), (12, 6, "La Constitución"),
            (12, 8, "La Inmaculada"), (12, 25, "Navidad"),
        ]:
            _add(dt.date(anio, mes, dia), nombre, "nacional")
        _add(pascua - dt.timedelta(days=3), "Jueves Santo", "nacional")
        _add(pascua - dt.timedelta(days=2), "Viernes Santo", "nacional")

    if "andalucia" in ambitos:
        _add(dt.date(anio, 2, 28), "Día de Andalucía", "andalucia")

    if "local" in ambitos:
        _add(dt.date(anio, 1, 2), "Toma de Granada", "local")
        _add(pascua + dt.timedelta(days=60), "Corpus Christi", "local")
        for md in config_valor("festivos_locales_extra", []) or []:
            try:
                mes, dia = (int(x) for x in str(md).split("-"))
                _add(dt.date(anio, mes, dia), "Festivo local", "local")
            except (ValueError, TypeError):
                pass

    return festivos


def dias_ugr():
    """Dias propios de la UGR añadidos a mano: {"AAAA-MM-DD": "nombre"} en la
    clave de config `dias_ugr` (ver anadir_dia_ugr)."""
    return dict(config_valor("dias_ugr", {}) or {})


def propuesta_dias_ugr(anio):
    """Dias propios de la UGR que suelen repetirse cada curso, calculados para
    el año: cierre de Navidad (laborables del 24/12 al 6/1), Semana Santa (lunes
    a miercoles santo), San Pascual Bailon (17/5, patron del PTGAS) y el viernes
    de la Feria del Corpus. Es una PROPUESTA: las fechas exactas las fija cada
    año el calendario laboral del PTGAS (que solo se publica en PDF), asi que el
    usuario las revisa y confirma en "Importar festivos". No incluye lo que ya
    es festivo nacional, andaluz o local."""
    pascua = _pascua(anio)
    otros = set(festivos_del_anio(anio, AMBITOS)) | set(festivos_del_anio(anio + 1, AMBITOS))
    out = {}

    def _add(fecha, nombre):
        iso = fecha.isoformat()
        if fecha.weekday() < 5 and iso not in otros:
            out[iso] = nombre
    d = dt.date(anio, 12, 24)
    while d <= dt.date(anio + 1, 1, 6):
        _add(d, "Cierre de Navidad (UGR)")
        d += dt.timedelta(days=1)
    for i in (6, 5, 4):
        _add(pascua - dt.timedelta(days=i), "Semana Santa (UGR)")
    _add(dt.date(anio, 5, 17), "San Pascual Bailón (UGR)")
    _add(pascua + dt.timedelta(days=61), "Feria del Corpus (UGR)")
    return out


def anadir_dia_ugr(fecha_iso, nombre):
    """Un dia propio de la UGR que la propuesta no trae: queda en la config y
    se ofrece en "Importar festivos" como los demas."""
    dt.date.fromisoformat(fecha_iso)          # ValueError si no es una fecha
    nombre = (nombre or "").strip() or "Día propio UGR"
    dias = dias_ugr()
    dias[fecha_iso] = nombre
    guardar_config_valor("dias_ugr", dias)


def festivos_pendientes(ambitos=AMBITOS, incluir_ugr=True):
    """Festivos de los ambitos pedidos que caen en dia laborable y aun no
    estan marcados. Devuelve {fecha_iso: nombre}. A partir de noviembre se
    incluye tambien el año siguiente (deja enero preparado sin ofrecer 18
    meses de golpe el resto del año)."""
    hoy = _hoy()
    anios = (hoy.year, hoy.year + 1) if hoy.month >= 11 else (hoy.year,)
    catalogo = {}
    for anio in anios:
        for fecha, (nombre, _amb) in festivos_del_anio(anio, ambitos).items():
            catalogo[fecha] = nombre
    if incluir_ugr:
        for anio in anios:
            catalogo.update(propuesta_dias_ugr(anio))
        catalogo.update(dias_ugr())
    out = {}
    for fecha, nombre in catalogo.items():
        if fecha in NO_LABORABLES:
            continue
        if dt.date.fromisoformat(fecha).weekday() >= 5:
            continue
        out[fecha] = nombre
    return out


def importar_festivos(ambitos=AMBITOS, incluir_ugr=True, excluir=()):
    """Marca como no laborables (motivo = nombre del festivo) los pendientes,
    menos los que el usuario desmarco (excluir: fechas iso)."""
    pendientes = {f: n for f, n in festivos_pendientes(ambitos, incluir_ugr).items()
                  if f not in set(excluir or ())}
    NO_LABORABLES.update(pendientes)
    if pendientes:
        guardar_config_valor("no_laborables", NO_LABORABLES)
    return len(pendientes)


def objetivo_de(dia):
    """Jornada objetivo del dia, descontando dias no laborables y permisos.
    - Dia no laborable (festivo, vacaciones, baja...): objetivo 0.
    - Permiso por horas (asuntos particulares, conciliacion...): resta esas horas.
    Guardia y teletrabajo NO cambian el objetivo (se trabaja igual)."""
    if es_no_laborable(dia.isoformat()):
        return 0
    return max(0, round(jornada_de(dia) - horas_permiso(dia.isoformat()), 2))


# ----------------------- vacaciones (cupo anual) -----------------------

# Motivo canonico: lo escriben el menu contextual de la GUI y lo lee el cupo.
# Usar siempre esta constante para que ambos no se desincronicen.
MOTIVO_VACACIONES = "vacaciones"


def es_vacaciones(fecha_iso):
    """Un dia no laborable cuyo motivo son vacaciones (cuenta al cupo)."""
    return motivo_no_laborable(fecha_iso).strip().lower() == MOTIVO_VACACIONES


def cupo_vacaciones():
    return config_valor("cupo_vacaciones", 22)


def vacaciones_usadas(anio):
    """Dias laborables marcados como vacaciones en ese año."""
    n = 0
    for fecha in NO_LABORABLES:
        if not es_vacaciones(fecha):
            continue
        try:
            d = dt.date.fromisoformat(fecha)
        except ValueError:
            continue
        if d.year == anio and d.weekday() < 5:
            n += 1
    return n


# ----------------------- permisos por horas -----------------------
#
# El portal de personal mide casi todos los permisos EN HORAS (asuntos
# particulares, conciliacion, compensacion por servicios minimos), no en dias
# completos. Aqui un permiso consume horas de un cupo anual y RESTA esas horas al
# objetivo del dia (ver objetivo_de). Un dia entero = meter las horas de tu
# jornada. Las vacaciones siguen contandose en DIAS (ver cupo_vacaciones).
#
# Los cupos se copian a mano del portal: no hay API que los exponga.

# Catalogo por defecto; "permisos_tipos" en config lo sobrescribe.
#
# Las horas de un tipo NO son un cupo fijo: se conceden en "bolsas" (concesiones),
# cada una con sus horas y su fecha limite. Los servicios extraordinarios van
# sumando concesiones nuevas. El total del tipo es la suma de sus concesiones.
# La caducidad solo AVISA: no descuenta horas sola (decision de producto).
PERMISOS_TIPOS_DEFECTO = [
    {"id": "asuntos_particulares", "nombre": "Asuntos particulares por horas",
     "concesiones": [{"horas": 70.0, "fecha_limite": ""}]},
    {"id": "servicios_minimos", "nombre": "Compensación por servicios mínimos",
     "concesiones": [{"horas": 56.0, "fecha_limite": ""}]},
    {"id": "conciliacion", "nombre": "Conciliación vida laboral y familiar",
     "concesiones": [{"horas": 30.0, "fecha_limite": ""}]},
]

# Aviso cuando a una concesion le quedan <= estos dias para caducar.
DIAS_AVISO_CADUCIDAD = 30


def parsear_horas(txt):
    """'3:30', '3,5' o '3.5' -> 3.5 (horas, float). None si no vale.

    Admite HH:MM sin tope de 24 h (los cupos son '70:00')."""
    s = str(txt).strip().replace(",", ".")
    if not s:
        return None
    if ":" in s:
        try:
            hh, mm = s.split(":", 1)
            h, m = int(hh), int(mm)
        except ValueError:
            return None
        if h < 0 or not 0 <= m < 60:
            return None
        return round(h + m / 60, 2)
    try:
        h = float(s)
    except ValueError:
        return None
    if not math.isfinite(h) or h < 0:
        return None
    return round(h, 2)


def fmt_horas_hhmm(horas):
    """3.5 -> '3:30' (el formato del portal de permisos)."""
    total = int(round(float(horas) * 60))
    signo = "-" if total < 0 else ""
    total = abs(total)
    return f"{signo}{total // 60}:{total % 60:02d}"


def desayuno():
    """Horas de desayuno que NO se fichan.

    La jornada oficial puede ser de 7 h pero imputarse 6,5 porque media hora es
    de desayuno. Se guarda aparte para no perder el dato: la jornada oficial
    hace falta para los permisos (ver horas_dia_permiso)."""
    return parsear_horas(config_valor("desayuno", 0)) or 0.0


def horas_dia_permiso():
    """Lo que vale un DIA COMPLETO de permiso (asuntos propios, baja,
    conciliacion, vacaciones): la jornada OFICIAL, no la que se ficha.

    Importa porque el cupo se mide con la oficial: 70:00 h de asuntos
    particulares son 10 dias de 7 h. Si se usara la jornada fichada (6,5 h) se
    consumiria media hora de menos por dia y el saldo acabaria descuadrado
    respecto al portal de personal."""
    explicito = parsear_horas(config_valor("horas_dia_permiso"))
    if explicito:
        return explicito
    # Sin configurar: jornada de invierno mas el desayuno que se descuenta.
    return round((parsear_horas(JORNADA_INV) or 0.0) + desayuno(), 2)


def permisos_tipos():
    """Catalogo de tipos de permiso. La config manda sobre el de por defecto."""
    tipos = config_valor("permisos_tipos") or PERMISOS_TIPOS_DEFECTO
    return [dict(t) for t in tipos]


def tipo_permiso(tipo_id):
    """El dict del tipo, o None si no existe."""
    return next((t for t in permisos_tipos() if t.get("id") == tipo_id), None)


def permisos_dia(fecha_iso):
    """[{'tipo': id, 'horas': float}] de ese dia (vacia si no hay)."""
    return [dict(p) for p in PERMISOS.get(fecha_iso, [])]


def horas_permiso(fecha_iso):
    """Horas de permiso de ese dia (suma de todos sus permisos)."""
    total = 0.0
    for p in PERMISOS.get(fecha_iso, []):
        try:
            total += float(p.get("horas") or 0)
        except (TypeError, ValueError):
            continue
    return round(total, 2)


def dia_sin_permiso(fecha_iso):
    """Por que ese dia no admite un permiso (texto), o None si lo admite."""
    try:
        dia = dt.date.fromisoformat(fecha_iso)
    except (TypeError, ValueError):
        return "Fecha no válida."
    # En un dia no laborable no cuenta (ni se ve): se descontaria del saldo sin motivo.
    if dia.weekday() >= 5 or es_no_laborable(fecha_iso):
        return "Ese día no es laborable: un permiso solo se pone en un día de trabajo."
    return None


def anadir_permiso(fecha_iso, tipo_id, horas):
    """Añade un permiso de 'horas' al dia. Lanza ValueError si no es valido.

    Las horas de permiso de un dia nunca pueden pasar de su jornada: un dia
    entero de permiso deja el objetivo en 0, no en negativo."""
    h = parsear_horas(horas)
    if not h or h <= 0:
        raise ValueError("Las horas del permiso deben ser un número positivo.")
    if tipo_permiso(tipo_id) is None:
        raise ValueError("Tipo de permiso desconocido.")
    motivo = dia_sin_permiso(fecha_iso)
    if motivo:
        raise ValueError(motivo)
    dia = dt.date.fromisoformat(fecha_iso)
    # Tope: lo que valga un dia completo de permiso (7 h) o la jornada si fuera
    # mayor. Con jornada fichada 6,5 h un dia entero de permiso son 7 h, asi que
    # no se puede topar en la jornada o no dejaria registrarlo.
    tope = max(jornada_de(dia), horas_dia_permiso())
    if horas_permiso(fecha_iso) + h > tope + 1e-9:
        raise ValueError(
            f"Las horas de permiso del día no pueden superar la jornada ({_fmt(tope)}).")
    PERMISOS.setdefault(fecha_iso, []).append({"tipo": tipo_id, "horas": h})
    guardar_config_valor("permisos", PERMISOS)
    return h


def quitar_permiso(fecha_iso, indice):
    """Quita el permiso 'indice' de ese dia. True si quito algo."""
    ps = PERMISOS.get(fecha_iso) or []
    if not 0 <= indice < len(ps):
        return False
    ps.pop(indice)
    if ps:
        PERMISOS[fecha_iso] = ps
    else:
        PERMISOS.pop(fecha_iso, None)
    guardar_config_valor("permisos", PERMISOS)
    return True


def permisos_desde():
    """Fecha desde la que se lleva el saldo de permisos (date).

    Las horas NO se reinician el 1 de enero: lo que sobra se arrastra y las
    concesiones de cada año se suman a lo que queda (como pide el servicio). Por
    eso las usadas se cuentan desde que se empezo a llevar la cuenta, no por año
    natural. Por defecto, el 1 de enero del año en curso."""
    try:
        return dt.date.fromisoformat(str(config_valor("permisos_desde") or ""))
    except ValueError:
        return dt.date(_hoy().year, 1, 1)


def permiso_usadas(tipo_id, anio=None):
    """Horas de ese tipo MARCADAS EN EL DIA (permiso local).

    Sin 'anio': todas desde permisos_desde() (lo que cuenta para el saldo). Con
    'anio': solo las de ese año (dato informativo).

    No cuentan las de un dia que ya no es laborable (un festivo importado
    despues, vacaciones...) ni las de un fin de semana: la tarjeta no las
    muestra y el saldo bajaba sin que se viera por que."""
    desde = permisos_desde()
    total = 0.0
    for fecha, ps in PERMISOS.items():
        try:
            d = dt.date.fromisoformat(fecha)
        except ValueError:
            continue
        if (d.year != anio) if anio is not None else (d < desde):
            continue
        if d.weekday() >= 5 or es_no_laborable(fecha):
            continue
        for p in ps:
            if p.get("tipo") == tipo_id:
                try:
                    total += float(p.get("horas") or 0)
                except (TypeError, ValueError):
                    continue
    return round(total, 2)


# Horas de permiso imputadas en ProyectosTic como ACTIVIDAD (servicios donde
# los asuntos propios se imputan en una tarea, no se marcan en local). Se
# calcula con red, asi que se guarda aqui la ultima lectura para no bloquear
# la interfaz: {tipo_id: horas}.
_USADAS_PT = {}


def actividad_de_permiso(tipo_id):
    """Actividad de ProyectosTic con la que se imputa ese permiso ('' = local)."""
    t = tipo_permiso(tipo_id) or {}
    return str(t.get("actividad") or "").strip()


def fijar_actividad_permiso(tipo_id, actividad):
    """Enlaza (o desenlaza, con '') un tipo de permiso con una actividad.

    Lanza ValueError si otro tipo ya va con esa actividad: sus horas se
    descontarian de los dos saldos a la vez."""
    actividad = (actividad or "").strip()
    for t in permisos_tipos():
        if (actividad and t["id"] != tipo_id
                and str(t.get("actividad") or "").strip().lower() == actividad.lower()):
            otro = t.get("nombre", t["id"])
            raise ValueError(f"La actividad «{actividad}» ya va con «{otro}»: sus horas se "
                             f"descontarían de los dos permisos. Elige otra o quítasela antes a «{otro}».")
    nuevos = []
    for t in permisos_tipos():
        t = dict(t)
        t["concesiones"] = [dict(c) for c in concesiones(t["id"])]
        t.pop("cupo", None)
        t.pop("fecha_limite", None)
        if t["id"] == tipo_id:
            if actividad:
                t["actividad"] = actividad
            else:
                t.pop("actividad", None)
        nuevos.append(t)
    guardar_config_valor("permisos_tipos", nuevos)
    _USADAS_PT.pop(tipo_id, None)


def actualizar_usadas_proyectostic():
    """Lee de ProyectosTic las horas imputadas con la actividad de cada permiso
    (desde permisos_desde() hasta fin del año siguiente, por si hay alguno ya
    planificado). Una sola consulta paginada. Devuelve {tipo_id: horas}."""
    mapa = {t["id"]: actividad_de_permiso(t["id"]) for t in permisos_tipos()}
    mapa = {tid: act.lower() for tid, act in mapa.items() if act}
    if not mapa:
        _USADAS_PT.clear()
        return {}
    hasta = dt.date(_hoy().year + 1, 12, 31)
    apuntes = entradas_rango(permisos_desde().isoformat(), hasta.isoformat())
    res = {tid: 0.0 for tid in mapa}
    for a in apuntes:
        act = str(a.get("actividad") or "").strip().lower()
        for tid, buscada in mapa.items():
            if act == buscada:
                res[tid] += a["horas"]
    res = {tid: round(h, 2) for tid, h in res.items()}
    _USADAS_PT.clear()
    _USADAS_PT.update(res)
    return dict(res)


def permiso_usadas_proyectostic(tipo_id):
    """Ultima lectura de las horas imputadas como actividad (0 si no aplica)."""
    return _USADAS_PT.get(tipo_id, 0.0) if actividad_de_permiso(tipo_id) else 0.0


def concesiones(tipo_id):
    """Bolsas de horas concedidas de ese tipo: [{'horas': float, 'fecha_limite': str}].

    Tolera el modelo antiguo de un solo 'cupo' (lo convierte en una concesion)."""
    t = tipo_permiso(tipo_id)
    if not t:
        return []
    cs = t.get("concesiones")
    if cs is None:  # compat con configs viejas: {"cupo": 70, "fecha_limite": ...}
        cupo = parsear_horas(t.get("cupo") or 0) or 0.0
        if not cupo:
            return []
        return [{"horas": cupo, "fecha_limite": (t.get("fecha_limite") or "").strip()}]
    out = []
    for c in cs:
        h = parsear_horas(c.get("horas") or 0) or 0.0
        if h <= 0:
            continue
        out.append({"horas": h, "fecha_limite": (c.get("fecha_limite") or "").strip()})
    return out


def cupo_total(tipo_id):
    """Horas totales concedidas de ese tipo (suma de sus concesiones)."""
    return round(sum(c["horas"] for c in concesiones(tipo_id)), 2)


def _limite(concesion):
    """La fecha limite como date, o None si no tiene o no es valida."""
    f = concesion.get("fecha_limite") or ""
    try:
        return dt.date.fromisoformat(f) if f else None
    except ValueError:
        return None


def concesiones_caducadas(tipo_id, hoy=None):
    """Concesiones cuya fecha limite ya paso. Solo informan: no descuentan."""
    hoy = hoy or _hoy()
    return [c for c in concesiones(tipo_id)
            if (_limite(c) is not None and _limite(c) < hoy)]


def concesiones_por_caducar(tipo_id, dias=DIAS_AVISO_CADUCIDAD, hoy=None):
    """Concesiones que caducan dentro de 'dias' (aun vigentes)."""
    hoy = hoy or _hoy()
    out = []
    for c in concesiones(tipo_id):
        lim = _limite(c)
        if lim is not None and hoy <= lim <= hoy + dt.timedelta(days=dias):
            out.append(c)
    return out


def anadir_concesion(tipo_id, horas, fecha_limite=""):
    """Suma una bolsa de horas concedidas (p. ej. por servicios extraordinarios)."""
    h = parsear_horas(horas)
    if not h or h <= 0:
        raise ValueError("Las horas concedidas deben ser un número positivo.")
    fecha_limite = (fecha_limite or "").strip()
    if fecha_limite:
        try:
            dt.date.fromisoformat(fecha_limite)
        except ValueError:
            raise ValueError("La fecha límite debe ser AAAA-MM-DD.")
    if tipo_permiso(tipo_id) is None:
        raise ValueError("Tipo de permiso desconocido.")
    _guardar_tipos({tipo_id: concesiones(tipo_id) +
                    [{"horas": h, "fecha_limite": fecha_limite}]})
    return h


def quitar_concesion(tipo_id, indice):
    """Quita la concesion 'indice' de ese tipo. True si quito algo."""
    cs = concesiones(tipo_id)
    if not 0 <= indice < len(cs):
        return False
    cs.pop(indice)
    _guardar_tipos({tipo_id: cs})
    return True


def _guardar_tipos(cambios):
    """Reescribe 'permisos_tipos' cambiando las concesiones de los tipos dados.

    Normaliza todos los tipos al modelo de concesiones (migra el 'cupo' viejo)."""
    nuevos = []
    for t in permisos_tipos():
        t = dict(t)
        cs = cambios.get(t["id"], concesiones(t["id"]))
        t.pop("cupo", None)          # el modelo viejo ya no manda
        t.pop("fecha_limite", None)
        t["concesiones"] = [dict(c) for c in cs]
        nuevos.append(t)
    guardar_config_valor("permisos_tipos", nuevos)


def permiso_usadas_total(tipo_id):
    """Todo lo consumido para el saldo: lo marcado en el dia mas lo imputado en
    ProyectosTic con su actividad (segun el servicio se hace de una forma u
    otra)."""
    return round(permiso_usadas(tipo_id) + permiso_usadas_proyectostic(tipo_id), 2)


def permiso_disponible(tipo_id):
    """Saldo: todo lo concedido menos todo lo usado desde permisos_desde().

    Las concesiones caducadas siguen sumando: la caducidad solo avisa."""
    if tipo_permiso(tipo_id) is None:
        return 0.0
    return round(cupo_total(tipo_id) - permiso_usadas_total(tipo_id), 2)


def resumen_permisos(hoy=None):
    """Tabla de saldos: [{id, nombre, cupo, usadas, usadas_local, usadas_pt,
    actividad, disponibles, concesiones, caducadas, por_caducar}]"""
    filas = []
    for t in permisos_tipos():
        tid = t["id"]
        local = permiso_usadas(tid)
        pt = permiso_usadas_proyectostic(tid)
        usadas = round(local + pt, 2)
        cupo = cupo_total(tid)
        filas.append({"id": tid, "nombre": t.get("nombre", tid),
                      "cupo": cupo, "usadas": usadas,
                      "usadas_local": local, "usadas_pt": pt,
                      "actividad": actividad_de_permiso(tid),
                      "disponibles": round(cupo - usadas, 2),
                      "concesiones": concesiones(tid),
                      "caducadas": concesiones_caducadas(tid, hoy),
                      "por_caducar": concesiones_por_caducar(tid, hoy=hoy)})
    return filas


# ---- permisos del año nuevo (aviso opcional a partir del 1 de enero) ----

def inicializar_permisos_anuales(hoy=None):
    """Primer arranque con esta version: fija desde cuando se lleva el saldo y
    da por revisado el año en curso (el aviso es para el año QUE EMPIEZA, no
    para preguntar a mitad de año a quien ya tiene sus permisos)."""
    hoy = hoy or _hoy()
    nuevos = {}
    if not config_valor("permisos_desde"):
        nuevos["permisos_desde"] = dt.date(hoy.year, 1, 1).isoformat()
    if not config_valor("permisos_anio_revisado"):
        nuevos["permisos_anio_revisado"] = hoy.year
    if nuevos:
        guardar_config_valores(nuevos)


def toca_anadir_permisos_del_anio(hoy=None):
    """True si ha empezado un año cuyos permisos aun no se han revisado."""
    hoy = hoy or _hoy()
    try:
        revisado = int(config_valor("permisos_anio_revisado") or hoy.year)
    except (TypeError, ValueError):
        revisado = hoy.year
    return hoy.year > revisado and bool(permisos_tipos())


def marcar_permisos_anio_revisado(anio):
    guardar_config_valor("permisos_anio_revisado", int(anio))


def _un_anio_despues(fecha_iso):
    """'2027-01-15' -> '2028-01-15' (29-feb -> 28-feb). '' si no hay fecha."""
    try:
        d = dt.date.fromisoformat(fecha_iso)
    except (TypeError, ValueError):
        return ""
    try:
        return d.replace(year=d.year + 1).isoformat()
    except ValueError:
        return d.replace(year=d.year + 1, day=28).isoformat()


def propuesta_permisos_del_anio():
    """Lo que se propone añadir al empezar el año: por tipo, las horas de su
    ultima concesion y su fecha limite un año mas tarde. Solo es el valor
    inicial del dialogo; el usuario lo corrige o lo deja en blanco."""
    out = []
    for t in permisos_tipos():
        cs = concesiones(t["id"])
        ultima = cs[-1] if cs else {"horas": 0.0, "fecha_limite": ""}
        out.append({"id": t["id"], "nombre": t.get("nombre", t["id"]),
                    "horas": ultima["horas"],
                    "fecha_limite": _un_anio_despues(ultima.get("fecha_limite", ""))})
    return out


# ----------------------- guardias (modalidad) -----------------------

def es_guardia(fecha_iso):
    return fecha_iso in GUARDIAS


def marcar_guardia(fecha_iso):
    GUARDIAS.add(fecha_iso)
    guardar_config_valor("guardias", sorted(GUARDIAS))


def quitar_guardia(fecha_iso):
    GUARDIAS.discard(fecha_iso)
    guardar_config_valor("guardias", sorted(GUARDIAS))


def comentario_guardia():
    return config_valor("comentario_guardia", "Servicio de Guardia")


# ----------------------- teletrabajo (modalidad, cupo semanal) -----------------------

def es_teletrabajo(fecha_iso):
    return fecha_iso in TELETRABAJO


def marcar_teletrabajo(fecha_iso):
    TELETRABAJO.add(fecha_iso)
    guardar_config_valor("teletrabajo", sorted(TELETRABAJO))


def quitar_teletrabajo(fecha_iso):
    TELETRABAJO.discard(fecha_iso)
    guardar_config_valor("teletrabajo", sorted(TELETRABAJO))


def teletrabajo_por_semana():
    try:
        return int(config_valor("teletrabajo_por_semana", 1))
    except (ValueError, TypeError):
        return 1


def teletrabajo_en_semana(lunes):
    """Cuenta los dias de teletrabajo marcados en la semana de ese lunes (L-V)."""
    dias = {(lunes + dt.timedelta(days=i)).isoformat() for i in range(5)}
    return len(TELETRABAJO & dias)


# ----------------------- franjas horarias (slots de INARI) -----------------------
# Funciones puras (sin red): validan los slots de tiempo que se registran en
# INARI. OpenProject no usa franjas; esto es solo para el destino INARI.

def parsear_hora(txt):
    """'9:30' o '09:30' -> minutos desde medianoche (int); None si no vale."""
    try:
        h, m = (int(x) for x in str(txt).strip().split(":"))
    except (ValueError, AttributeError):
        return None
    if 0 <= h < 24 and 0 <= m < 60:
        return h * 60 + m
    return None


def duracion_horas(inicio, fin):
    """Horas (float, 2 decimales) entre dos 'HH:MM' con fin > inicio; None si no."""
    a, b = parsear_hora(inicio), parsear_hora(fin)
    if a is None or b is None or b <= a:
        return None
    return round((b - a) / 60, 2)


def validar_franjas(franjas):
    """franjas: lista de (inicio, fin) en 'HH:MM'. Devuelve una lista de mensajes
    de error (vacia si todo correcto): formato, fin>inicio y ausencia de solapes."""
    problemas = []
    intervalos = []
    for i, (ini, fin) in enumerate(franjas, 1):
        a, b = parsear_hora(ini), parsear_hora(fin)
        if a is None or b is None:
            problemas.append(f"Franja {i}: hora no valida ({ini}-{fin}).")
        elif b <= a:
            problemas.append(f"Franja {i}: el fin ({fin}) no es posterior al inicio ({ini}).")
        else:
            intervalos.append((a, b, i))
    for (a1, b1, i1), (a2, b2, i2) in zip(sorted(intervalos), sorted(intervalos)[1:]):
        if a2 < b1:
            problemas.append(f"Las franjas {i1} y {i2} se solapan.")
    return problemas


def objetivo_con_permisos(d, apuntes):
    """Objetivo del dia contando un permiso IMPUTADO como actividad: va en
    jornada oficial, asi que suma el desayuno (como registrar_web.objetivo_dia
    y objetivo_dia de la 4.x)."""
    obj = objetivo_de(d)
    if not obj or not apuntes or es_verano(d):
        return obj
    acts = {actividad_de_permiso(t["id"]).lower() for t in permisos_tipos()} - {""}
    if any(str(a.get("actividad") or "").strip().lower() in acts for a in apuntes):
        return round(obj + desayuno(), 2)
    return obj


def falta_del_dia(d, apuntes, con_inari):
    """(registrado, objetivo) de un dia al que le faltan horas, o None si no
    le falta nada o ese dia no se ficha aqui. Como Por completar y la 4.x: con
    INARI, el teletrabajo va alli; un permiso imputado suma el desayuno."""
    if con_inari and es_teletrabajo(d.isoformat()):
        return None
    obj = objetivo_con_permisos(d, apuntes)
    # a centesimas: ProyectosTIC guarda minutos (5,17 h vuelven como 5,1667)
    reg = round(sum(a["horas"] for a in apuntes), 2)
    return (reg, obj) if obj and reg < obj - 0.001 else None


def _inari_configurado():
    try:
        import destinos
        return destinos.configurado()
    except Exception:
        return False


def dias_pendientes_semana(referencia=None, incluir_futuros=False):
    """Dias laborables de la semana de 'referencia' que aun no llegan a su
    jornada. Devuelve lista de (dia, registrado, objetivo), o None si no hay
    conexion (para no molestar con un aviso cuando la culpa es la red)."""
    hoy = referencia or _hoy()
    lunes = hoy - dt.timedelta(days=hoy.weekday())
    con_inari = _inari_configurado()
    pendientes = []
    for i in range(5):
        d = lunes + dt.timedelta(days=i)
        if not incluir_futuros and d > hoy:
            continue
        if not objetivo_de(d) or (con_inari and es_teletrabajo(d.isoformat())):
            continue
        try:
            apuntes = entradas_dia(d.isoformat())
        except Exception:
            return None
        falta = falta_del_dia(d, apuntes, con_inari)
        if falta:
            pendientes.append((d, *falta))
    return pendientes


def quitar_favorito(wp_id):
    """Quita una tarea de favoritas (si estaba) y lo persiste."""
    quedan = [f for f in FAVORITOS if str(f["id"]) != str(wp_id)]
    if len(quedan) != len(FAVORITOS):
        FAVORITOS[:] = quedan
        guardar_config_valor("favoritos", FAVORITOS)


def anadir_favorito(wp):
    """Anade una tarea a favoritas y lo persiste en config.json."""
    if any(str(f["id"]) == str(wp["id"]) for f in FAVORITOS):
        return
    FAVORITOS.append({"id": int(wp["id"]), "nombre": wp["nombre"]})
    guardar_config_valor("favoritos", FAVORITOS)


def guardar_plantilla(nombre, apuntes):
    PLANTILLAS[:] = [p for p in PLANTILLAS if p.get("nombre") != nombre]
    PLANTILLAS.append({"nombre": nombre, "apuntes": apuntes})
    guardar_config_valor("plantillas", PLANTILLAS)


def guardar_plantilla_semana(nombre, dias):
    """Plantilla de SEMANA: dias = [apuntes del lunes, ..., del viernes]. (Las
    versiones anteriores la ven como una plantilla sin apuntes: no molesta.)"""
    PLANTILLAS[:] = [p for p in PLANTILLAS if p.get("nombre") != nombre]
    PLANTILLAS.append({"nombre": nombre, "semana": True, "dias": dias})
    guardar_config_valor("plantillas", PLANTILLAS)


def eliminar_plantilla(nombre):
    PLANTILLAS[:] = [p for p in PLANTILLAS if p.get("nombre") != nombre]
    guardar_config_valor("plantillas", PLANTILLAS)


# ----------------------- pantallas -----------------------

def gestionar_dia(dia):
    fecha = dia.isoformat()
    while True:
        try:
            apuntes = entradas_dia(fecha)
        except Exception as e:
            print(f"\n  No pude leer los apuntes del dia: {e}")
            input("  Enter para volver...")
            return
        registrado = sum(a["horas"] for a in apuntes)
        objetivo = jornada_de(dia)
        faltan = objetivo - registrado
        print("\n" + "=" * 58)
        print(f"  {DIAS_ES[dia.weekday()]} {dia.strftime('%d/%m/%Y')}"
              f"  ({'verano' if es_verano(dia) else 'normal'}: jornada {objetivo}h)")
        print("=" * 58)
        if apuntes:
            print("  Apuntes de este dia:")
            for i, a in enumerate(apuntes, 1):
                com = f'  "{a["comentario"]}"' if a["comentario"] else ""
                act = f" [{a['actividad']}]" if a["actividad"] else ""
                print(f"    {i}) {_fmt(a['horas']):>6}  {a['wp_titulo'][:36]}{act}{com}")
        else:
            print("  (Sin apuntes todavia)")
        print("  " + "-" * 54)
        print(f"  Registrado: {_fmt(registrado)}   |   ", end="")
        if faltan > 0.001:
            print(f"Faltan {_fmt(faltan)} para la jornada")
        elif faltan < -0.001:
            print(f"Te has pasado {_fmt(-faltan)}")
        else:
            print("Jornada completa")
        print("  " + "-" * 54)
        print("  a) Anadir apunte    e) Eliminar apunte    f) Terminar este dia")
        op = input("  > ").strip().lower()
        if op in ("f", "", "q"):
            return
        if op == "e":
            if not apuntes:
                continue
            sel = input("  Numero del apunte a eliminar: ").strip()
            if sel.isdigit() and 1 <= int(sel) <= len(apuntes):
                try:
                    eliminar_entrada(apuntes[int(sel) - 1]["id"])
                    print("  Eliminado.")
                except Exception as e:
                    print(f"  No se pudo eliminar: {e}")
            continue
        if op == "a":
            tarea = elegir_tarea()
            if not tarea:
                continue
            sug = f" (faltan {_fmt(faltan)})" if faltan > 0.001 else ""
            horas = preguntar_horas(f"  Horas para '{tarea['nombre'][:30]}'{sug}: ")
            comentario = input("  Comentario (opcional, Enter para nada): ").strip()
            actividad = elegir_actividad(tarea["id"])
            print(f"\n  Vas a registrar: {_fmt(horas)} en '{tarea['nombre'][:30]}' "
                  f"[{actividad}] el {dia.strftime('%d/%m')}")
            if input("  Confirmar? (s/n): ").strip().lower() in ("s", "si", "y"):
                try:
                    crear_entrada(fecha, tarea["id"], horas, comentario, actividad)
                    print("  Registrado correctamente.")
                except Exception as e:
                    print(f"  ERROR al registrar: {e}")
            else:
                print("  Cancelado.")
            continue
        print("  Opcion no valida.")



def preguntar_fecha(pregunta, defecto):
    while True:
        r = input(f"{pregunta} [{defecto}]: ").strip()
        if not r:
            r = defecto
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
            try:
                return dt.datetime.strptime(r, fmt).date()
            except ValueError:
                continue
        print("  Formato no valido. Usa AAAA-MM-DD o DD/MM/AAAA.")


def listar_exportar():
    hoy = _hoy()
    ini_mes = hoy.replace(day=1)
    desde = preguntar_fecha("  Desde", ini_mes.isoformat())
    hasta = preguntar_fecha("  Hasta", hoy.isoformat())
    if hasta < desde:
        desde, hasta = hasta, desde
    print(f"\n  Consultando del {desde.strftime('%d/%m/%Y')} al {hasta.strftime('%d/%m/%Y')}...")
    filas = []
    d = desde
    while d <= hasta:
        try:
            for a in entradas_dia(d.isoformat()):
                filas.append([d.isoformat(), horas_csv(a["horas"]),
                              a["wp_titulo"], a["actividad"], a["comentario"]])
        except Exception as e:
            print(f"  (Error el {d}: {e})")
        d += dt.timedelta(days=1)
    if not filas:
        print("  No hay apuntes en ese rango.\n")
        input("  Enter para volver...")
        return
    print("\n  " + "-" * 70)
    print(f"  {'Fecha':<12}{'Horas':>6}  {'Tarea':<32} {'Actividad'}")
    print("  " + "-" * 70)
    total = 0.0
    for f in filas:
        total += float(f[1].replace(",", "."))
        print(f"  {f[0]:<12}{f[1]:>6}  {f[2][:32]:<32} {f[3]}")
    print("  " + "-" * 70)
    print(f"  {len(filas)} apuntes   TOTAL: {total:g}h\n")
    nombre = f"horas_{desde.isoformat()}_a_{hasta.isoformat()}.csv"
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), nombre)
    try:
        with open(ruta, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["Fecha", "Horas", "Tarea", "Actividad", "Comentario"])
            w.writerows(filas)
            w.writerow([])
            w.writerow(["", horas_csv(total), "TOTAL"])
        print(f"  Exportado a: {ruta}")
        print("  (Se abre con Excel; separador punto y coma.)\n")
    except Exception as e:
        print(f"  No se pudo escribir el CSV: {e}\n")
    input("  Enter para volver...")


def gestionar_varios_dias(dias):
    obj = jornada_de(dias[0])
    etiquetas = ", ".join(d.strftime("%a %d/%m") for d in dias)
    print("\n" + "=" * 58)
    print(f"  Aplicar los MISMOS apuntes a {len(dias)} dias:")
    print(f"  {etiquetas}   (jornada {obj}h/dia)")
    print("=" * 58)
    apuntes = []
    while True:
        total = sum(a["horas"] for a in apuntes)
        faltan = obj - total
        if apuntes:
            print("\n  Apuntes que se aplicaran a cada dia:")
            for i, a in enumerate(apuntes, 1):
                com = f'  "{a["comentario"]}"' if a["comentario"] else ""
                print(f"    {i}) {_fmt(a['horas']):>6}  {a['nombre'][:32]} [{a['actividad']}]{com}")
            print(f"  Total por dia: {_fmt(total)}  ", end="")
            if faltan > 0.001:
                print(f"(faltan {_fmt(faltan)})")
            elif faltan < -0.001:
                print(f"(te pasas {_fmt(-faltan)})")
            else:
                print("(jornada completa)")
        else:
            print("\n  (Aun no has anadido apuntes)")
        print("  " + "-" * 54)
        print("  a) Anadir apunte   q) Quitar apunte   g) GUARDAR en todos   c) Cancelar")
        op = input("  > ").strip().lower()
        if op in ("c", ""):
            print("  Cancelado.")
            return
        if op == "q" and apuntes:
            sel = input("  Numero a quitar: ").strip()
            if sel.isdigit() and 1 <= int(sel) <= len(apuntes):
                apuntes.pop(int(sel) - 1)
            continue
        if op == "a":
            tarea = elegir_tarea()
            if not tarea:
                continue
            sug = f" (faltan {_fmt(faltan)})" if faltan > 0.001 else ""
            horas = preguntar_horas(f"  Horas/dia para '{tarea['nombre'][:26]}'{sug}: ")
            comentario = input("  Comentario (opcional, Enter para nada): ").strip()
            actividad = elegir_actividad(tarea["id"])
            apuntes.append({"id": tarea["id"], "nombre": tarea["nombre"],
                            "horas": horas, "comentario": comentario, "actividad": actividad})
            continue
        if op == "g":
            if not apuntes:
                print("  No hay apuntes que guardar.")
                continue
            print(f"\n  Se crearan {len(apuntes)} apunte(s) en cada uno de los {len(dias)} dias.")
            if input("  Confirmar? (s/n): ").strip().lower() not in ("s", "si", "y"):
                print("  Cancelado.")
                continue
            creados = saltados = 0
            for d in dias:
                fecha = d.isoformat()
                try:
                    existentes = entradas_dia(fecha)
                except Exception:
                    existentes = []
                for a in apuntes:
                    if any(str(e.get("wp_id")) == str(a["id"]) for e in existentes):
                        print(f"    [=] {d.strftime('%a %d/%m')} {a['nombre'][:18]}: ya tenia, salto.")
                        saltados += 1
                        continue
                    try:
                        crear_entrada(fecha, a["id"], a["horas"], a["comentario"], a["actividad"])
                        print(f"    [OK] {d.strftime('%a %d/%m')} {a['nombre'][:18]}: {_fmt(a['horas'])}")
                        creados += 1
                    except Exception as e:
                        print(f"    [ERROR] {d.strftime('%a %d/%m')} {a['nombre'][:18]}: {e}")
            print(f"\n  Hecho: {creados} creados, {saltados} saltados.\n")
            input("  Enter para volver...")
            return
        print("  Opcion no valida.")


def menu_semana():
    lunes = _lunes()
    while True:
        domingo = lunes + dt.timedelta(days=6)
        print("\n" + "#" * 58)
        print(f"  Semana del {lunes.strftime('%d/%m/%Y')} al {domingo.strftime('%d/%m/%Y')}")
        print("#" * 58)
        dias = []
        for i in range(5):
            d = lunes + dt.timedelta(days=i)
            dias.append(d)
            try:
                reg = sum(a["horas"] for a in entradas_dia(d.isoformat()))
                obj = jornada_de(d)
                if reg >= obj - 0.001 and reg > 0:
                    estado = f"[OK] {_fmt(reg)}/{obj}h"
                elif reg > 0:
                    estado = f"[..] {_fmt(reg)}/{obj}h"
                else:
                    estado = f"[  ] 0/{obj}h"
            except Exception:
                estado = "[?]"
            hoy = "  <- hoy" if d == _hoy() else ""
            print(f"  {i+1}) {DIAS_ES[i]:<10} {d.strftime('%d/%m')}   {estado}{hoy}")
        print("-" * 58)
        print("  1-5) un dia (o varios: 1,3,5)   t) toda la semana   x) exportar")
        print("  < semana ant.   > semana sig.   q) salir")
        op = input("  > ").strip().lower()
        if op in ("q", "salir", ""):
            print("Hasta luego.\n")
            return
        if op == "<":
            lunes -= dt.timedelta(days=7)
            continue
        if op == ">":
            lunes += dt.timedelta(days=7)
            continue
        if op == "x":
            listar_exportar()
            continue
        if op in ("t", "todos"):
            seleccion = list(dias)
        else:
            try:
                idx = [int(x) for x in op.replace(" ", ",").split(",") if x]
                if not idx or any(i < 1 or i > 5 for i in idx):
                    raise ValueError
                seleccion = [dias[i - 1] for i in sorted(set(idx))]
            except ValueError:
                print("  Opcion no valida.")
                continue
        if len(seleccion) == 1:
            gestionar_dia(seleccion[0])
        else:
            gestionar_varios_dias(seleccion)


def _check():
    if not BASE_URL or "tuempresa" in BASE_URL or not API_KEY:
        sys.exit("Configuración incompleta. " + _msg_configurar())


if __name__ == "__main__":
    _check()
    try:
        menu_semana()
    except KeyboardInterrupt:
        print("\nSaliendo.\n")
