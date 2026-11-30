//! El comando "api": cada llamada window.pywebview.api.X(...) de la interfaz
//! llega aqui como (metodo, args) y devuelve lo mismo que la clase Api de
//! registrar_web.py. Fase 1: abrir, PIN y ver la semana (solo lectura).

use crate::apuntes;
use crate::asistente;
use crate::ayuda;
use crate::herramientas as herr;
use crate::inari::{self, Inari};
use crate::permisos as perm;
use crate::resumen;
use crate::sistema;
use crate::tarea;
use crate::config::{self, Cfg};
use crate::openproject::{self, Cliente, ErrorOp};
use crate::pin;
use crate::reglas::{fmt_horas, Apunte, Reglas};
use base64::Engine;
use chrono::{Datelike, Duration, Local, NaiveDate, NaiveDateTime};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::sync::Mutex;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
const GITHUB_REPO: &str = "enriquegrx/UGR-FichaCSIRC";
const LOGO_UGR: &[u8] = include_bytes!("../../logo_ugr.png");
const ACTIVIDADES: [&str; 5] = ["actuacion tecnica", "correctivo", "formacion", "gestion/planificacion", "soporte"];
const ZOOMS: [f64; 6] = [0.8, 0.9, 1.0, 1.1, 1.25, 1.4];
const TEMAS: [&str; 3] = ["sistema", "claro", "oscuro"];
const PIN_AUTO: [i64; 5] = [0, 5, 15, 30, 60];

#[derive(Default)]
pub struct Estado {
    usuario: Mutex<Option<Value>>,
    desbloqueada: Mutex<Option<bool>>,
    /// iso -> apuntes (None = no se pudo leer)
    pub(crate) cache: Mutex<HashMap<String, Option<Vec<Apunte>>>>,
    pub(crate) error: Mutex<Option<ErrorOp>>,
    /// tipo de permiso -> horas imputadas con su actividad (ultima lectura)
    pub(crate) usadas_pt: Mutex<Option<HashMap<String, f64>>>,
    /// tareas elegidas con Buscar en esta sesion ({id, nombre})
    pub(crate) extras: Mutex<Vec<Value>>,
    /// motivo -> tarea de ausencias encontrada buscando (o null)
    pub(crate) ausencias: Mutex<HashMap<String, Value>>,
    /// ultimo CSV exportado (el unico que se puede abrir desde la app)
    pub(crate) ultima_exportacion: Mutex<Option<std::path::PathBuf>>,
    /// (version, url) del instalador de la version nueva (en produccion)
    pub(crate) instalador: Mutex<Option<(String, String)>>,
    /// pagina de la version nueva (Ayuda > Comprobar actualizaciones)
    pub(crate) pagina_actualizacion: Mutex<Option<String>>,
    /// aviso diario: el texto y los dias con huecos (dia, registrado, objetivo)
    pub(crate) aviso: Mutex<String>,
    pub(crate) pendientes: Mutex<Vec<(NaiveDate, f64, f64)>>,
    /// "Probar el aviso" (--prueba-aviso): no ficha; y si el dia es de ejemplo
    pub(crate) aviso_prueba: std::sync::atomic::AtomicBool,
    pub(crate) aviso_ejemplo: std::sync::atomic::AtomicBool,
    /// con icono en la bandeja, cerrar la ventana solo la esconde
    pub(crate) con_bandeja: std::sync::atomic::AtomicBool,
    /// se borro la config por olvidar el PIN (el asistente empieza de cero)
    pub(crate) de_cero: Mutex<bool>,
    /// fecha de la copia de la que se recupero la config al arrancar (una vez)
    recuperada: Mutex<String>,
    /// copia preparada (dia/semana anterior): (tipo, [(destino, apuntes)])
    pub(crate) copia: Mutex<Option<(String, Vec<(String, Vec<Apunte>)>)>>,
    /// acciones deshacibles, la ultima al final (Ctrl+Z repetido)
    pub(crate) pila: Mutex<Vec<crate::apuntes::Accion>>,
    /// id viejo -> id nuevo de los apuntes recreados al deshacer
    pub(crate) ids: Mutex<HashMap<String, String>>,
    /// wp_id -> [(actividad, href)]
    pub(crate) actividades: Mutex<HashMap<String, Vec<(String, String)>>>,
    /// "Por completar (n)" del menu de la bandeja
    pub(crate) n_pendientes: Mutex<u64>,
    /// "Completar hoy con ..." del menu de la bandeja: (tarea, nombre, actividad)
    pub(crate) hab_bandeja: Mutex<Vec<(String, String, String)>>,
}

pub(crate) fn candado<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl Estado {
    pub fn preparar_aviso(&self, pendientes: Vec<(NaiveDate, f64, f64)>) {
        *candado(&self.aviso) = sistema::mensaje_pendientes(&pendientes);
        *candado(&self.pendientes) = pendientes;
    }

    pub fn anotar_recuperada(&self, nombre: &str) {
        *candado(&self.recuperada) = crate::copias::fecha_de(nombre)
            .map(|f| f.format("%d/%m/%Y a las %H:%M").to_string()).unwrap_or_else(|| nombre.to_string());
    }

    /// Tras restaurar o importar: lo leido de ProyectosTIC y la config ya no valen.
    pub(crate) fn olvidar_lo_leido(&self) {
        candado(&self.usuario).take();
        candado(&self.cache).clear();
        candado(&self.usadas_pt).take();
        candado(&self.ausencias).clear();
        candado(&self.actividades).clear();
    }

    pub(crate) fn desbloquear(&self) {
        *candado(&self.desbloqueada) = Some(true);
    }

    fn desbloqueada(&self, cfg: &Cfg) -> bool {
        let mut d = candado(&self.desbloqueada);
        *d.get_or_insert_with(|| pin::guardado(cfg).is_none())
    }
    /// Para lo que no llega por el comando "api" (el menu de la bandeja).
    pub(crate) fn esta_desbloqueada(&self, cfg: &Cfg) -> bool {
        self.desbloqueada(cfg)
    }
    fn exigir_desbloqueo(&self, cfg: &Cfg) -> Result<(), String> {
        if self.desbloqueada(cfg) { Ok(()) } else { Err("FichaCSIRC está bloqueada: escribe tu PIN.".into()) }
    }
    /// Id del usuario en ProyectosTIC (sin el, no se consulta: veria las horas de otros).
    pub(crate) async fn uid(&self, cli: &Cliente) -> Result<String, ErrorOp> {
        let id = match &self.yo(cli).await?["id"] {
            Value::Number(n) => n.to_string(),
            Value::String(s) => s.clone(),
            _ => String::new(),
        };
        if id.is_empty() {
            return Err(ErrorOp::Otro("No se pudo identificar tu usuario en ProyectosTIC.".into()));
        }
        Ok(id)
    }

    async fn yo(&self, cli: &Cliente) -> Result<Value, ErrorOp> {
        if let Some(u) = candado(&self.usuario).clone() {
            return Ok(u);
        }
        let u = cli.yo().await?;
        *candado(&self.usuario) = Some(u.clone());
        Ok(u)
    }
}

fn arg_opcional(args: &[Value], i: usize) -> Option<String> {
    match args.get(i) {
        None | Some(Value::Null) => None,
        Some(_) => Some(arg(args, i)),
    }
}

fn arg_lista(args: &[Value], i: usize) -> Vec<Value> {
    args.get(i).and_then(Value::as_array).cloned().unwrap_or_default()
}

fn arg(args: &[Value], i: usize) -> String {
    match args.get(i) {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::Bool(b)) => b.to_string(),
        _ => String::new(),
    }
}

fn hoy() -> NaiveDate {
    Local::now().date_naive()
}

fn fecha(iso: &str) -> Result<NaiveDate, String> {
    NaiveDate::parse_from_str(iso, "%Y-%m-%d").map_err(|_| format!("Fecha no válida: {iso}"))
}

fn plataforma() -> &'static str {
    if cfg!(target_os = "windows") { "Windows" } else if cfg!(target_os = "macos") { "macOS" } else { "Linux" }
}

fn logo() -> String {
    format!("data:image/png;base64,{}", base64::engine::general_purpose::STANDARD.encode(LOGO_UGR))
}

fn guardar(clave: &str, valor: Value) -> Result<Value, String> {
    let mut m = Map::new();
    m.insert(clave.into(), valor);
    config::guardar_valores(m)?;
    Ok(json!({"ok": true}))
}

#[tauri::command]
pub async fn api(metodo: String, args: Vec<Value>, estado: tauri::State<'_, Estado>, app: tauri::AppHandle) -> Result<Value, String> {
    let e: &Estado = &estado;
    // el asistente (y el PIN) funcionan tambien sin config: la primera vez,
    // tras "He olvidado el PIN" o con el fichero roto
    let sin_config_vale = metodo.starts_with("cfg_") || ["cerrar", "pin_estado", "tema"].contains(&metodo.as_str());
    let (cfg, hay_config) = match config::leer() {
        Ok(c) => (c, true),
        Err(_) if sin_config_vale => (Cfg(Map::new()), false),
        Err(x) => return Err(x),
    };
    match metodo.as_str() {
        // ---- PIN ----
        "pin_estado" => Ok(pin_estado(e, &cfg)),
        "pin_comprobar" => pin_comprobar(e, &cfg, &arg(&args, 0)),
        "pin_bloquear" => Ok(pin_bloquear(e, &cfg)),
        // ---- arranque y semana ----
        "inicio" => {
            e.exigir_desbloqueo(&cfg)?;
            // primer arranque: desde cuando se lleva el saldo de permisos
            let cfg = if perm::inicializar_anuales(&cfg, hoy()) { config::leer()? } else { cfg };
            Ok(inicio(e, &cfg))
        }
        "semana" => {
            e.exigir_desbloqueo(&cfg)?;
            semana(e, &cfg, &arg(&args, 0)).await
        }
        "repintar" => {
            e.exigir_desbloqueo(&cfg)?;
            let lunes = fecha(&arg(&args, 0))?;
            Ok(pintar_semana(e, &cfg, lunes).await)
        }
        "usuario" => {
            let nombre = match Cliente::desde(&cfg) {
                Ok(cli) => e.yo(&cli).await.ok().and_then(|u| u["name"].as_str().map(String::from)),
                Err(_) => None,
            };
            Ok(Value::String(nombre.unwrap_or_default()))
        }
        "tareas" => Ok(tareas(e, &cfg)),
        // ---- mes, franja y avisos (fase 3) ----
        "mes" => {
            e.exigir_desbloqueo(&cfg)?;
            let anio = args.first().and_then(Value::as_i64).unwrap_or(0) as i32;
            let mes = args.get(1).and_then(Value::as_u64).unwrap_or(0) as u32;
            resumen::mes(e, &cfg, anio, mes).await
        }
        "repintar_mes" => {
            e.exigir_desbloqueo(&cfg)?;
            let anio = args.first().and_then(Value::as_i64).unwrap_or(0) as i32;
            let mes = args.get(1).and_then(Value::as_u64).unwrap_or(1).clamp(1, 12) as u32;
            Ok(resumen::pintar_mes(e, &cfg, anio, mes).await)
        }
        "resumen_franja" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(resumen::resumen_franja(e, &cfg).await)
        }
        "semana_anterior_pendiente" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(resumen::semana_anterior_pendiente(e, &cfg).await)
        }
        "aviso_semana_visto" => Ok(resumen::guardar_visto("aviso_semana_vista", &arg(&args, 0))),
        "mes_pendiente" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(resumen::mes_pendiente(e, &cfg, hoy()).await)
        }
        "aviso_mes_visto" => Ok(resumen::guardar_visto("aviso_mes_visto", &hoy().to_string())),
        // ---- marcas del dia y "solo en este equipo" (fase 4a) ----
        "accion_dia" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::accion_dia(&arg(&args, 0), &arg(&args, 1), &arg(&args, 2))
        }
        "teletrabajo_lleno" => Ok(json!(herr::teletrabajo_lleno(&cfg, &arg(&args, 0))?)),
        "tarea_ausencia" => {
            e.exigir_desbloqueo(&cfg)?;
            let favs = tareas(e, &cfg).as_array().cloned().unwrap_or_default();
            Ok(herr::tarea_ausencia(e, &cfg, &arg(&args, 0), &arg_lista(&args, 1), &favs).await)
        }
        "avisos_local_no" => Ok(json!(cfg.lista("avisos_local_no"))),
        "no_avisar_local" => herr::no_avisar_local(&arg(&args, 0)),
        "volver_a_avisar_local" => guardar("avisos_local_no", json!([])),
        "tareas_local" => Ok(herr::tareas_local(&cfg)),
        "fijar_tarea_local" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::fijar_tarea_local(e, &arg(&args, 0), &arg(&args, 1), args.get(2).unwrap_or(&Value::Null), &arg(&args, 3))
        }
        // ---- plantillas y copiar ----
        "plantillas" => Ok(herr::plantillas(&cfg)),
        "guardar_plantilla_dia" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::guardar_plantilla_dia(e, &arg(&args, 0), &arg(&args, 1))
        }
        "eliminar_plantilla" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::eliminar_plantilla(&arg(&args, 0))
        }
        "guardar_plantilla_semana" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::guardar_plantilla_semana(e, &cfg, &arg(&args, 0), &arg(&args, 1)).await
        }
        "aplicar_plantilla_semana" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::aplicar_plantilla_semana(e, &cfg, &arg(&args, 0), &arg(&args, 1)).await
        }
        "abrir_informe" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(ayuda::abrir_informe(&app, &arg(&args, 0), &arg(&args, 1)))
        }
        "bandeja_habituales" => Ok(sistema::bandeja_habituales(&app, &arg_lista(&args, 0))),
        "aplicar_plantilla" => {
            e.exigir_desbloqueo(&cfg)?;
            let dias: Vec<String> = arg_lista(&args, 1).iter().filter_map(|d| d.as_str().map(String::from)).collect();
            herr::aplicar_plantilla(e, &cfg, &arg(&args, 0), &dias).await
        }
        "preparar_copia_dia" => {
            e.exigir_desbloqueo(&cfg)?;
            let dias: Vec<String> = arg_lista(&args, 0).iter().filter_map(|d| d.as_str().map(String::from)).collect();
            herr::preparar_copia_dia(e, &cfg, &dias, &arg(&args, 1)).await
        }
        "preparar_copia_dias" => {
            e.exigir_desbloqueo(&cfg)?;
            let lista = |i| arg_lista(&args, i).iter().filter_map(|d| d.as_str().map(String::from)).collect::<Vec<String>>();
            herr::preparar_copia_dias(e, &cfg, &lista(0), &lista(1)).await
        }
        "preparar_copia_semana" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::preparar_copia_semana(e, &cfg, &arg(&args, 0)).await
        }
        "ejecutar_copia" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::ejecutar_copia(e, &cfg).await
        }
        "asociar" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::asociar(&arg(&args, 0), &arg(&args, 1))
        }
        "desasociar" => {
            e.exigir_desbloqueo(&cfg)?;
            herr::desasociar(&arg(&args, 0))
        }
        // ---- por completar: los dias sin imputar del año, en bloque ----
        "por_completar" => {
            e.exigir_desbloqueo(&cfg)?;
            let anio = args.first().and_then(|v| v.as_i64().or_else(|| v.as_str()?.parse().ok()));
            Ok(crate::completar::por_completar(e, &cfg, anio, hoy()).await)
        }
        "completar_dias" => {
            e.exigir_desbloqueo(&cfg)?;
            let dias: Vec<String> = arg_lista(&args, 0).iter().filter_map(|d| d.as_str().map(String::from)).collect();
            crate::completar::completar_dias(e, &cfg, &dias, &arg(&args, 1), &arg(&args, 2), &arg(&args, 3),
                                             &arg_lista(&args, 4)).await
        }
        "buscar_apuntes" => {
            e.exigir_desbloqueo(&cfg)?;
            let anio = args.get(1).and_then(|v| v.as_i64().or_else(|| v.as_str()?.parse().ok()));
            Ok(crate::completar::buscar_apuntes(e, &cfg, &arg(&args, 0), anio, hoy()).await)
        }
        "comentarios_tareas" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(crate::completar::comentarios_tareas(e, &cfg, hoy()).await)
        }
        "bandeja_pendientes" => Ok(sistema::bandeja_pendientes(&app, args.first().and_then(Value::as_u64).unwrap_or(0))),
        "estadisticas" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(crate::estadisticas::estadisticas(e, &cfg, &arg(&args, 0), &arg(&args, 1), hoy()).await)
        }
        "resumen_mes" => {
            e.exigir_desbloqueo(&cfg)?;
            let anio = args.first().and_then(Value::as_i64).unwrap_or(0) as i32;
            let mes = args.get(1).and_then(Value::as_u64).unwrap_or(0) as u32;
            herr::resumen_mes(e, &cfg, anio, mes, hoy()).await
        }
        // ---- permisos, festivos, vacaciones y teletrabajo (fase 4b) ----
        "permisos" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(perm::permisos(e, &cfg).await)
        }
        "actualizar_usadas_pt" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::actualizar_usadas_pt(e, &cfg).await
        }
        "fijar_actividad_permiso" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::fijar_actividad_permiso(e, &arg(&args, 0), &arg(&args, 1)).await
        }
        "anadir_concesion" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::anadir_concesion(e, &arg(&args, 0), args.get(1).unwrap_or(&Value::Null), &arg(&args, 2)).await
        }
        "quitar_concesion" => {
            e.exigir_desbloqueo(&cfg)?;
            let i = arg(&args, 1).parse::<usize>().map_err(|_| "Concesión no válida.".to_string())?;
            perm::quitar_concesion(e, &arg(&args, 0), i).await
        }
        "info_permiso_dia" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::info_permiso_dia(e, &cfg, &arg(&args, 0))
        }
        "anadir_permiso" => {
            e.exigir_desbloqueo(&cfg)?;
            let confirmado = args.get(3).and_then(Value::as_bool).unwrap_or(false);
            perm::anadir_permiso(e, &cfg, &arg(&args, 0), &arg(&args, 1), args.get(2).unwrap_or(&Value::Null), confirmado)
        }
        "propuesta_permisos_anio" => Ok(perm::propuesta_permisos_anio(e, &cfg)),
        "anadir_permisos_anio" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::anadir_permisos_anio(&arg_lista(&args, 0))
        }
        "permisos_anio_no" => perm::marcar_anio_revisado(),
        "festivos" | "importar_festivos" => {
            e.exigir_desbloqueo(&cfg)?;
            let b = |i: usize| args.get(i).and_then(Value::as_bool).unwrap_or(false);
            if metodo == "festivos" {
                Ok(perm::festivos(&cfg, b(0), b(1), b(2), b(3)))
            } else {
                perm::importar_festivos(&cfg, b(0), b(1), b(2), b(3), &arg_lista(&args, 4))
            }
        }
        "anadir_dia_ugr" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::anadir_dia_ugr(&arg(&args, 0), &arg(&args, 1))
        }
        "ajustes_dias" => Ok(perm::ajustes_dias(&cfg)),
        "guardar_ajustes_dias" => {
            e.exigir_desbloqueo(&cfg)?;
            perm::guardar_ajustes_dias(args.first().unwrap_or(&Value::Null), args.get(1).unwrap_or(&Value::Null))
        }
        // ---- asistente y "He olvidado el PIN" (fase 5a) ----
        "cfg_cargar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(asistente::cfg_cargar(e, &cfg, hay_config))
        }
        "cfg_probar" => Ok(asistente::cfg_probar(&cfg, args.first().unwrap_or(&Value::Null), args.get(1).unwrap_or(&Value::Null)).await),
        "cfg_proyectos" => Ok(asistente::cfg_proyectos(&cfg, args.first().unwrap_or(&Value::Null), args.get(1).unwrap_or(&Value::Null)).await),
        "cfg_tareas" => Ok(asistente::cfg_tareas(&cfg, args.first().unwrap_or(&Value::Null), args.get(1).unwrap_or(&Value::Null),
                                                 args.get(2).unwrap_or(&Value::Null)).await),
        "cfg_validar_jornada" => Ok(asistente::cfg_validar_jornada(args.first().unwrap_or(&Value::Null))),
        "cfg_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(asistente::cfg_guardar(e, &cfg, args.first().unwrap_or(&Value::Null)))
        }
        // ---- Tareas asignadas (boton de arriba) ----
        "tareas_asignadas" => {
            e.exigir_desbloqueo(&cfg)?;
            let cli = Cliente::desde(&cfg).map_err(|err| err.to_string())?;
            let todas = cli.asignadas().await.map_err(|err| err.to_string())?;
            Ok(crate::asignadas::vista(&cfg, todas))
        }
        "asignadas_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            crate::asignadas::guardar(args.first().unwrap_or(&Value::Null))
        }
        // ---- Herramientas > Jornada (cambiar de servicio u horario) ----
        "jornada_cargar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(asistente::jornada_cargar(&cfg, false))
        }
        "jornada_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(asistente::jornada_guardar(e, args.first().unwrap_or(&Value::Null)))
        }
        "cerrar" => {
            app.exit(0);
            Ok(json!({"ok": true}))
        }
        // ---- copias, PIN, CSV y ayuda (fase 4c) ----
        "copias" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(ayuda::listar_copias())
        }
        "restaurar_copia" => {
            e.exigir_desbloqueo(&cfg)?;
            ayuda::restaurar_copia(e, &arg(&args, 0))
        }
        "exportar_config" => {
            e.exigir_desbloqueo(&cfg)?;
            ayuda::exportar_config(&cfg, &app).await
        }
        "importar_config" => {
            e.exigir_desbloqueo(&cfg)?;
            ayuda::importar_config(e, &app).await
        }
        "pin_fijar" => {
            e.exigir_desbloqueo(&cfg)?;
            ayuda::pin_fijar(&cfg, &arg(&args, 0), &arg(&args, 1), &arg(&args, 2))
        }
        "pin_quitar" => {
            e.exigir_desbloqueo(&cfg)?;
            ayuda::pin_quitar(&cfg, &arg(&args, 0))
        }
        "pin_auto" => ayuda::pin_auto(args.first().unwrap_or(&Value::Null)),
        "pin_no_sugerir" => Ok(ayuda::pin_no_sugerir()),
        "pin_olvidado" => Ok(asistente::pin_olvidado(e, &cfg)),
        "exportar_csv" => {
            e.exigir_desbloqueo(&cfg)?;
            ayuda::exportar_csv(e, &cfg, &app, &arg(&args, 0), &arg(&args, 1)).await
        }
        "abrir_exportacion" => Ok(ayuda::abrir_exportacion(e, &app)),
        "abrir_github" => Ok(ayuda::abrir_github(&app, &arg(&args, 0))),
        "novedades" => Ok(ayuda::novedades()),
        "tecnologia" => Ok(ayuda::tecnologia()),
        "diagnostico" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(ayuda::diagnostico().await)
        }
        // ---- INARI (fase 5d) ----
        "inari_config" => Ok(json!({
            "activo": cfg.get("inari_activo").and_then(Value::as_bool).unwrap_or(false),
            "url": Some(cfg.texto("inari_url")).filter(|s| !s.is_empty()).unwrap_or(inari::URL_POR_DEFECTO.into()),
            "usuario": cfg.texto("inari_usuario"), "hay_token": !cfg.texto("inari_token").is_empty(),
            "proyecto": cfg.get("inari_project_id"), "columna": cfg.get("inari_column_id"),
            "carril": cfg.get("inari_swimlane_id"), "categoria": cfg.get("inari_category_id")})),
        "inari_probar" => {
            e.exigir_desbloqueo(&cfg)?;
            let (url, u, t) = inari_creds(&cfg, &arg(&args, 0), &arg(&args, 1), &arg(&args, 2));
            if u.is_empty() || t.is_empty() {
                return Ok(json!({"error": "Escribe usuario y token."}));
            }
            let cli = Inari::nuevo(&url, &u, &t);
            let me = cli.probar().await?;
            let nombre = me["name"].as_str().filter(|s| !s.is_empty()).or(me["username"].as_str()).unwrap_or(u.as_str()).to_string();
            Ok(json!({"nombre": nombre, "usuario": u, "proyectos": cli.proyectos().await?}))
        }
        "inari_tablero" => {
            e.exigir_desbloqueo(&cfg)?;
            let (url, u, t) = inari_creds(&cfg, &arg(&args, 0), &arg(&args, 1), &arg(&args, 2));
            Inari::nuevo(&url, &u, &t).tablero(id_o(args.get(3), None)).await
        }
        "inari_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            let (url, u, t) = inari_creds(&cfg, &arg(&args, 1), &arg(&args, 2), &arg(&args, 3));
            let mut m = Map::new();
            m.insert("inari_activo".into(), json!(args.first().and_then(Value::as_bool).unwrap_or(false)));
            for (k, v) in [("inari_url", json!(url)), ("inari_usuario", json!(u)), ("inari_token", json!(t))] {
                m.insert(k.into(), v);
            }
            for (i, k) in [(4, "inari_project_id"), (5, "inari_column_id"), (6, "inari_swimlane_id"), (7, "inari_category_id")] {
                m.insert(k.into(), args.get(i).cloned().unwrap_or(Value::Null));
            }
            // Null = quitar la clave: aqui hay que guardar el null tal cual
            config::modificar(|c| { for (k, v) in m { c.insert(k, v); } })?;
            Ok(json!({"ok": true}))
        }
        "inari_opciones_slot" => {
            e.exigir_desbloqueo(&cfg)?;
            let pid = inari::proyecto(&cfg);
            let mut r = if pid > 0 { Inari::desde(&cfg).tablero(pid).await? } else { json!({}) };
            let pref = |k: &str| cfg.get(&format!("inari_last_{k}")).or(cfg.get(&format!("inari_{k}"))).cloned().unwrap_or(Value::Null);
            r["pref"] = json!({"columna": pref("column_id"), "carril": pref("swimlane_id"), "categoria": pref("category_id")});
            Ok(r)
        }
        "duracion" => Ok(json!(inari::duracion_horas(&arg(&args, 0), &arg(&args, 1)).map(fmt_horas).unwrap_or_default())),
        "inari_registrar" => {
            e.exigir_desbloqueo(&cfg)?;
            let (iso, inicio, fin) = (arg(&args, 0), arg(&args, 1), arg(&args, 2));
            if inari::duracion_horas(&inicio, &fin).is_none() {
                return Ok(json!({"error": "Escribe inicio y fin como HH:MM, con el fin posterior al inicio."}));
            }
            let mut m = Map::new();
            for (i, k) in [(4, "inari_last_column_id"), (5, "inari_last_swimlane_id"), (6, "inari_last_category_id")] {
                if let Some(v) = args.get(i).filter(|v| !v.is_null()) {
                    m.insert(k.into(), v.clone());
                }
            }
            if !m.is_empty() {
                let _ = config::guardar_valores(m);
            }
            let col = id_o(args.get(4), cfg.get("inari_column_id"));
            let car = id_o(args.get(5), cfg.get("inari_swimlane_id"));
            let cat = id_o(args.get(6), cfg.get("inari_category_id"));
            Inari::desde(&cfg).crear_slot(inari::proyecto(&cfg), &iso, &inicio, &fin, &arg(&args, 3), col, car, cat).await?;
            Ok(json!({"ok": true}))
        }
        // ---- buscar tareas ----
        "buscar_tareas" => {
            e.exigir_desbloqueo(&cfg)?;
            let cli = Cliente::desde(&cfg).map_err(|err| err.to_string())?;
            let favs = ids_favoritas(&cfg);
            let ts = cli.buscar_wp(&arg(&args, 0)).await.map_err(|err| err.to_string())?;
            Ok(json!({"tareas": ts.into_iter().map(|mut t| {
                t["favorita"] = json!(t["id"].as_i64().is_some_and(|i| favs.contains(&i)));
                t
            }).collect::<Vec<_>>()}))
        }
        "proyectos" => {
            e.exigir_desbloqueo(&cfg)?;
            let cli = Cliente::desde(&cfg).map_err(|err| err.to_string())?;
            Ok(json!(cli.proyectos().await.map_err(|err| err.to_string())?))
        }
        // Los proyectos que el usuario no quiere ver al buscar una tarea para fichar
        // (Buscar tarea y el campo Tarea). Solo en la app: en ProyectosTIC no cambia
        // nada. Se recuperan en Herramientas > Proyectos visibles.
        "proyectos_ocultos" => Ok(json!(ids_proyectos(&cfg.lista("proyectos_ocultos")))),
        "proyectos_ocultos_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            let ids = ids_proyectos(&arg_lista(&args, 0));
            let mut m = Map::new();
            m.insert("proyectos_ocultos".into(), json!(ids));
            config::guardar_valores(m)?;
            Ok(json!(ids))
        }
        // Los proyectos que el usuario dejo desplegados en el arbol de tareas (Buscar
        // tarea y el campo Tarea): la proxima vez se abren asi.
        "proyectos_desplegados" => Ok(json!(ids_proyectos(&cfg.lista("proyectos_desplegados")))),
        "proyectos_desplegados_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            let ids = ids_proyectos(&arg_lista(&args, 0));
            // desplegar y recoger lo mismo: nada que escribir
            if ids != ids_proyectos(&cfg.lista("proyectos_desplegados")) {
                let mut m = Map::new();
                m.insert("proyectos_desplegados".into(), json!(ids));
                config::guardar_valores(m)?;
            }
            Ok(json!(ids))
        }
        "tareas_de_proyecto" => {
            e.exigir_desbloqueo(&cfg)?;
            let cli = Cliente::desde(&cfg).map_err(|err| err.to_string())?;
            let pid = arg(&args, 0).parse::<i64>().map_err(|_| "Proyecto no válido.".to_string())?;
            match cli.tareas_proyecto(pid).await {
                Ok(ts) => Ok(json!({"tareas": ts})),
                Err(ErrorOp::Http(403)) => Ok(json!({"error": "No tienes permiso para ver las tareas de este proyecto."})),
                Err(err) => Err(err.to_string()),
            }
        }
        // ---- crear tareas en ProyectosTIC ----
        "nueva_tarea_proyectos" => {
            e.exigir_desbloqueo(&cfg)?;
            let cli = Cliente::desde(&cfg).map_err(|err| err.to_string())?;
            let ps = cli.proyectos_crear().await.map_err(|err| err.to_string())?;
            // quien no puede crear quiza si pueda modificar: solo entonces se pregunta
            // (si no contesta, como si no pudiera: Modificar no se ofrece)
            let ms = if ps.is_empty() { cli.proyectos_modificar().await.unwrap_or_default() } else { vec![] };
            Ok(json!({"proyectos": ps, "modificar": ms, "ultimo": cfg.get("nueva_tarea_proyecto").and_then(id_entero),
                      "plantillas": tarea::plantillas(&cfg)}))
        }
        "nueva_tarea_opciones" => {
            e.exigir_desbloqueo(&cfg)?;
            let cli = Cliente::desde(&cfg).map_err(|err| err.to_string())?;
            let pid = args.first().and_then(id_entero).ok_or("Proyecto no válido.")?;
            let uid = e.uid(&cli).await.map_err(|err| err.to_string())?;
            // con el usuario puesto de asignado: asi se sabe si se le puede asignar
            let cuerpo = openproject::cuerpo_tarea(pid, "-", args.get(1).and_then(id_entero), None, "", Some(&uid));
            match cli.formulario_tarea(&cuerpo).await {
                Ok(f) => Ok(openproject::opciones_tarea(&f)),
                Err(ErrorOp::Otro(m)) => Ok(json!({"error": m})),
                Err(err) => Err(err.to_string()),
            }
        }
        "tarea_asignables" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::asignables(e, &cfg, args.first().unwrap_or(&Value::Null)).await
        }
        "nueva_tarea_crear" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::crear(e, &cfg, args.first().unwrap_or(&Value::Null)).await
        }
        // plantillas de tarea: lo que rellena el dialogo de Nueva tarea
        "plantilla_tarea_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::guardar_plantilla(&cfg, args.first().unwrap_or(&Value::Null))
        }
        "plantilla_tarea_borrar" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::borrar_plantilla(&cfg, &arg(&args, 0))
        }
        // modificar una tarea que ya existe
        "tarea_datos" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::datos(&cfg, args.first().unwrap_or(&Value::Null)).await
        }
        "tarea_modificar" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::modificar(e, &cfg, args.first().unwrap_or(&Value::Null)).await
        }
        // duplicar una tarea con las que cuelgan de ella
        "duplicar_plan" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::plan_duplicar(&cfg, args.first().unwrap_or(&Value::Null)).await
        }
        "duplicar_una" => {
            e.exigir_desbloqueo(&cfg)?;
            tarea::duplicar_una(&cfg, args.first().unwrap_or(&Value::Null)).await
        }
        // solo la tarea (o el alta de tarea) en ProyectosTIC: el JS no abre URLs
        "abrir_tarea" | "abrir_alta_tarea" => {
            e.exigir_desbloqueo(&cfg)?;
            let base = cfg.texto("base_url").trim().trim_end_matches('/').to_string();
            let id = args.first().and_then(id_entero).filter(|n| *n > 0).ok_or("Número no válido.")?;
            if !(base.starts_with("https://") || base.starts_with("http://")) {
                return Err("La dirección de ProyectosTIC no es válida.".into());
            }
            let url = if metodo == "abrir_tarea" {
                format!("{base}/work_packages/{id}")
            } else {
                let tipo = args.get(1).and_then(id_entero).map(|t| format!("?type={t}")).unwrap_or_default();
                format!("{base}/projects/{id}/work_packages/new{tipo}")
            };
            use tauri_plugin_opener::OpenerExt;
            let _ = app.opener().open_url(url, None::<&str>);
            Ok(json!({"ok": true}))
        }
        "favorita" => {
            e.exigir_desbloqueo(&cfg)?;
            let id = args.first().and_then(id_entero).ok_or("Tarea no válida.")?;
            let si = args.get(2).and_then(Value::as_bool).unwrap_or(false);
            favorita(e, &cfg, id, &arg(&args, 1), si)?;
            Ok(json!({"tareas": tareas(e, &config::leer()?)}))
        }
        // El orden de las favoritas (Mis favoritas): el de la pestaña y el del campo Tarea.
        "favoritas_ordenar" => {
            e.exigir_desbloqueo(&cfg)?;
            let ids: Vec<i64> = arg_lista(&args, 0).iter().filter_map(id_entero).collect();
            let antes = cfg.lista("favoritos");
            let nuevo = ordenar_favoritas(&antes, &ids);
            // el mismo orden: nada que escribir
            if nuevo != antes {
                let mut m = Map::new();
                m.insert("favoritos".into(), Value::Array(nuevo));
                config::guardar_valores(m)?;
            }
            Ok(json!({"tareas": tareas(e, &config::leer()?)}))
        }
        "elegir_tareas" => {
            e.exigir_desbloqueo(&cfg)?;
            let a_favoritas = args.get(1).and_then(Value::as_bool).unwrap_or(false);
            for t in arg_lista(&args, 0).iter().rev() {
                let Some(id) = id_entero(&t["id"]) else { continue };
                let nombre = t["nombre"].as_str().unwrap_or("").to_string();
                if a_favoritas {
                    favorita(e, &config::leer()?, id, &nombre, true)?;
                } else {
                    let mut ex = candado(&e.extras);
                    if !ex.iter().any(|x| id_entero(&x["id"]) == Some(id)) {
                        ex.insert(0, json!({"id": id, "nombre": nombre}));
                    }
                }
            }
            Ok(tareas(e, &config::leer()?))
        }
        // ---- fichar (fase 2) ----
        "comprobar" => {
            e.exigir_desbloqueo(&cfg)?;
            let dias: Vec<String> = arg_lista(&args, 0).iter().filter_map(|d| d.as_str().map(String::from)).collect();
            Ok(apuntes::comprobar(e, &cfg, &dias, &arg(&args, 1), args.get(2).unwrap_or(&Value::Null)))
        }
        "anadir" => {
            e.exigir_desbloqueo(&cfg)?;
            let dias: Vec<String> = arg_lista(&args, 0).iter().filter_map(|d| d.as_str().map(String::from)).collect();
            let repetir = args.get(5).and_then(Value::as_bool).unwrap_or(true);
            apuntes::anadir(e, &cfg, &dias, &arg(&args, 1), args.get(2).unwrap_or(&Value::Null),
                            &arg(&args, 3), &arg(&args, 4), repetir).await
        }
        "eliminar" => {
            e.exigir_desbloqueo(&cfg)?;
            apuntes::eliminar(e, &cfg, &arg_lista(&args, 0)).await
        }
        "editar" => {
            e.exigir_desbloqueo(&cfg)?;
            apuntes::editar(e, &cfg, &arg(&args, 0), &arg(&args, 1), args.get(2).unwrap_or(&Value::Null),
                            arg_opcional(&args, 3), arg_opcional(&args, 4)).await
        }
        "guardar_dia" => {
            e.exigir_desbloqueo(&cfg)?;
            apuntes::guardar_dia(e, &cfg, &arg(&args, 0), args.get(1).unwrap_or(&Value::Null)).await
        }
        "mover_apunte" => {
            e.exigir_desbloqueo(&cfg)?;
            apuntes::mover(e, &cfg, &arg(&args, 0), &arg(&args, 1), &arg(&args, 2)).await
        }
        "deshacer" => {
            e.exigir_desbloqueo(&cfg)?;
            apuntes::deshacer(e, &cfg).await
        }
        "deshacer_estado" => Ok(apuntes::deshacer_estado(e)),
        "actividades" => Ok(actividades(&cfg, &arg(&args, 0)).await),
        // ---- preferencias de la ventana ----
        "vista" => Ok(Value::String(vista(&cfg))),
        "zoom" => Ok(json!(zoom(&cfg))),
        "tema" => Ok(Value::String(tema(&cfg))),
        "paneles" => Ok(paneles(&cfg)),
        "guardar_vista" => Ok(guardar_vista(&arg(&args, 0))),
        // la pestaña abierta en la caja de habituales y favoritas: se abre como se dejo
        "pestana_tareas" => Ok(Value::String(pestana_tareas(&cfg))),
        "guardar_pestana_tareas" => {
            let p = arg(&args, 0);
            if !PESTANAS_TAREAS.contains(&p.as_str()) { return Ok(json!({"error": "Pestaña desconocida."})) }
            // comodidad: nunca debe romper nada
            let _ = guardar("pestana_tareas", Value::String(p));
            Ok(json!({"ok": true}))
        }
        "guardar_tema" => {
            let t = arg(&args, 0);
            if !TEMAS.contains(&t.as_str()) { return Ok(json!({"error": "Tema desconocido."})) }
            guardar("tema", Value::String(t))
        }
        "guardar_zoom" => Ok(guardar_zoom(args.first().and_then(Value::as_f64).unwrap_or(1.0))),
        "guardar_paneles" => {
            let mut todos = paneles(&cfg).as_object().cloned().unwrap_or_default();
            if let Some(m) = args.first().and_then(Value::as_object) {
                for (k, v) in m {
                    if estados_panel(k).contains(&v.as_str().unwrap_or("")) {
                        todos.insert(k.clone(), v.clone());
                    }
                }
            }
            let _ = guardar("paneles", Value::Object(todos));
            Ok(paneles(&config::leer()?))
        }
        // ---- avisos que aun no estan: en silencio, sin molestar ----
        "aviso_aplicaciones" => Ok(Value::Null),
        "abrir_aplicaciones" => Ok(json!({"ok": true})),
        // ---- actualizaciones, aviso diario y bandeja (fase 5b/5c) ----
        "comprobar_actualizacion" => {
            let forzar = args.first().and_then(Value::as_bool).unwrap_or(false);
            Ok(sistema::comprobar_actualizacion(e, &cfg, forzar).await)
        }
        "abrir_pagina_actualizacion" => Ok(sistema::abrir_pagina_actualizacion(e, &app)),
        "instalar_actualizacion" => Ok(sistema::instalar_actualizacion(e).await),
        "recordatorio_estado" => Ok(sistema::recordatorio_estado(&cfg)),
        "recordatorio_ofrecido" => Ok(sistema::recordatorio_ofrecido()),
        "recordatorio_probar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(sistema::recordatorio_probar())
        }
        "recordatorio_activar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(sistema::recordatorio_activar(&arg(&args, 0)))
        }
        "recordatorio_desactivar" => {
            e.exigir_desbloqueo(&cfg)?;
            Ok(sistema::recordatorio_desactivar())
        }
        "aviso_datos" => Ok(sistema::aviso_datos(e, &cfg).await),
        "aviso_fichar" => {
            e.exigir_desbloqueo(&cfg)?;
            sistema::aviso_fichar(e, &cfg, &arg(&args, 0), &arg(&args, 1), args.get(2).unwrap_or(&Value::Null), &arg(&args, 3)).await
        }
        "aviso_responder" => Ok(sistema::aviso_responder(&app, args.first().and_then(Value::as_bool).unwrap_or(false), &arg(&args, 1))),
        "bandeja_estado" => Ok(sistema::bandeja_estado(&cfg)),
        "bandeja_guardar" => {
            e.exigir_desbloqueo(&cfg)?;
            let b = |i: usize| args.get(i).and_then(Value::as_bool).unwrap_or(false);
            sistema::bandeja_guardar(&app, b(0), b(1))
        }
        otro => Err(format!("Función desconocida: «{otro}».")),
    }
}

// ---------------------------------------------------------------- PIN

fn pin_auto_min(cfg: &Cfg) -> i64 {
    cfg.get("pin_auto_min").and_then(Value::as_i64).filter(|m| PIN_AUTO.contains(m)).unwrap_or(15)
}

fn pin_estado(e: &Estado, cfg: &Cfg) -> Value {
    json!({"activo": pin::guardado(cfg).is_some(), "desbloqueada": e.desbloqueada(cfg),
           "auto_min": pin_auto_min(cfg), "logo": logo(), "version": VERSION, "tema": tema(cfg)})
}

fn pin_bloquear(e: &Estado, cfg: &Cfg) -> Value {
    if pin::guardado(cfg).is_some() {
        *candado(&e.desbloqueada) = Some(false);
    }
    json!({"bloqueada": !e.desbloqueada(cfg)})
}

fn pin_comprobar(e: &Estado, cfg: &Cfg, intento: &str) -> Result<Value, String> {
    pin_comprobar_a(e, cfg, intento, Local::now().naive_local())
}

/// pin_comprobar con la hora dada (las pruebas no tienen que esperar).
fn pin_comprobar_a(e: &Estado, cfg: &Cfg, intento: &str, ahora: NaiveDateTime) -> Result<Value, String> {
    let Some(g) = pin::guardado(cfg) else {
        *candado(&e.desbloqueada) = Some(true);
        return Ok(json!({"ok": true}));
    };
    let intentos = cfg.objeto("pin_intentos");
    let hasta = intentos.get("hasta").and_then(Value::as_str)
        .and_then(|s| NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S").ok());
    if let Some(h) = hasta.filter(|h| *h > ahora) {
        let s = (h - ahora).num_seconds() + 1;
        return Ok(json!({"error": format!("Demasiados intentos. Espera {s} s."), "espera": s}));
    }
    if pin::correcto(intento, &g) {
        *candado(&e.desbloqueada) = Some(true);
        if !intentos.is_empty() {
            guardar("pin_intentos", Value::Null)?;
        }
        return Ok(json!({"ok": true}));
    }
    let fallos = intentos.get("fallos").and_then(Value::as_u64).unwrap_or(0) as u32 + 1;
    let espera = pin::espera(fallos);
    let mut nuevo = json!({"fallos": fallos});
    if espera > 0 {
        nuevo["hasta"] = json!((ahora + Duration::seconds(espera)).format("%Y-%m-%dT%H:%M:%S").to_string());
    }
    guardar("pin_intentos", nuevo)?;
    if espera > 0 {
        return Ok(json!({"error": format!("PIN incorrecto. Espera {espera} s antes de volver a probar."), "espera": espera}));
    }
    Ok(json!({"error": "PIN incorrecto."}))
}

// ---------------------------------------------------------------- arranque

fn vista(cfg: &Cfg) -> String {
    let v = cfg.texto("vista_inicio");
    if v == "mes" { v } else { "semana".into() }
}

fn zoom(cfg: &Cfg) -> f64 {
    cfg.get("zoom").and_then(Value::as_f64).filter(|z| ZOOMS.contains(z)).unwrap_or(1.0)
}

fn tema(cfg: &Cfg) -> String {
    let t = cfg.texto("tema");
    if TEMAS.contains(&t.as_str()) { t } else { "sistema".into() }
}

// La vista y el zoom son comodidad: si no se pueden guardar (config.json
// bloqueado un instante), nunca debe salir un error (como la 3.x).
fn guardar_vista(v: &str) -> Value {
    if v != "semana" && v != "mes" {
        return json!({"error": "Vista desconocida."});
    }
    let _ = guardar("vista_inicio", json!(v));
    json!({"ok": true})
}

fn guardar_zoom(z: f64) -> Value {
    if !ZOOMS.contains(&z) {
        return json!({"error": "Zoom no válido."});
    }
    let _ = guardar("zoom", json!(z));
    json!({"ok": true, "zoom": z})
}

const PESTANAS_TAREAS: [&str; 2] = ["habituales", "favoritas"];

fn pestana_tareas(cfg: &Cfg) -> String {
    let p = cfg.texto("pestana_tareas");
    if PESTANAS_TAREAS.contains(&p.as_str()) { p } else { "habituales".into() }
}

fn estados_panel(panel: &str) -> &'static [&'static str] {
    match panel {
        "form" | "habituales" | "apuntes" => &["abierto", "min", "oculto"],
        "franja" | "leyenda" => &["abierto", "oculto"],
        _ => &[],
    }
}

fn paneles(cfg: &Cfg) -> Value {
    let guardado = cfg.objeto("paneles");
    let mut out = Map::new();
    for p in ["form", "habituales", "apuntes", "franja", "leyenda"] {
        let v = guardado.get(p).and_then(Value::as_str).filter(|v| estados_panel(p).contains(v)).unwrap_or("abierto");
        out.insert(p.into(), json!(v));
    }
    Value::Object(out)
}

/// Numeros de proyecto validos y sin repetir, en el orden en que vienen.
fn ids_proyectos(vs: &[Value]) -> Vec<i64> {
    let mut out: Vec<i64> = Vec::new();
    for n in vs.iter().filter_map(id_entero).filter(|n| *n > 0) {
        if !out.contains(&n) {
            out.push(n);
        }
    }
    out
}

pub(crate) fn id_entero(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_str().and_then(|s| s.trim().trim_start_matches('#').parse().ok()))
}

fn ids_favoritas(cfg: &Cfg) -> std::collections::HashSet<i64> {
    cfg.lista("favoritos").iter().filter_map(|f| id_entero(&f["id"])).collect()
}

/// Las favoritas en el orden de 'ids' (numeros de tarea). Las que 'ids' no
/// nombra se quedan detras, como estaban; lo que no es favorita o viene
/// repetido no cuenta. Ni añade ni quita ninguna.
fn ordenar_favoritas(favs: &[Value], ids: &[i64]) -> Vec<Value> {
    let mut vistas: Vec<i64> = Vec::new();
    let mut out: Vec<Value> = Vec::new();
    for id in ids {
        if vistas.contains(id) { continue }
        if let Some(f) = favs.iter().find(|f| id_entero(&f["id"]) == Some(*id)) {
            vistas.push(*id);
            out.push(f.clone());
        }
    }
    out.extend(favs.iter().filter(|f| !id_entero(&f["id"]).is_some_and(|i| vistas.contains(&i))).cloned());
    out
}

/// Tareas del desplegable: las buscadas en la sesion y las favoritas.
/// 'orden': el puesto de cada favorita en la lista guardada (las buscadas van
/// delante y la descolocarian); null si no es favorita.
pub(crate) fn tareas(e: &Estado, cfg: &Cfg) -> Value {
    let guardadas = cfg.lista("favoritos");
    let puesto = |id: i64| guardadas.iter().position(|f| id_entero(&f["id"]) == Some(id));
    let mut vistas = std::collections::HashSet::new();
    let todas: Vec<Value> = candado(&e.extras).iter().cloned().chain(guardadas.iter().cloned()).collect();
    let out: Vec<Value> = todas.iter().filter_map(|f| {
        let id = id_entero(&f["id"])?;
        if !vistas.insert(id) { return None }
        let nombre = f["nombre"].as_str().unwrap_or("").to_string();
        let orden = puesto(id);
        Some(json!({"id": id, "nombre": nombre, "texto": format!("{id} - {nombre}"), "favorita": orden.is_some(), "orden": orden}))
    }).collect();
    Value::Array(out)
}

/// La estrella del buscador: marca o quita una tarea de favoritas.
pub(crate) fn favorita(e: &Estado, cfg: &Cfg, id: i64, nombre: &str, si: bool) -> Result<(), String> {
    let mut favs = cfg.lista("favoritos");
    let esta = favs.iter().any(|f| id_entero(&f["id"]) == Some(id));
    if si && !esta {
        favs.push(json!({"id": id, "nombre": nombre}));
    } else if !si && esta {
        favs.retain(|f| id_entero(&f["id"]) != Some(id));
        // sigue en el desplegable de esta sesion, como una buscada
        let mut ex = candado(&e.extras);
        if !ex.iter().any(|x| id_entero(&x["id"]) == Some(id)) {
            ex.insert(0, json!({"id": id, "nombre": nombre}));
        }
    } else {
        return Ok(());
    }
    let mut m = Map::new();
    m.insert("favoritos".into(), Value::Array(favs));
    config::guardar_valores(m)
}

async fn actividades(cfg: &Cfg, wp_id: &str) -> Value {
    let nombres = match Cliente::desde(cfg) {
        Ok(cli) => cli.actividades(wp_id).await.unwrap_or_else(|_| ACTIVIDADES.iter().map(|s| s.to_string()).collect()),
        Err(_) => ACTIVIDADES.iter().map(|s| s.to_string()).collect(),
    };
    let por_tarea = cfg.objeto("actividades_tarea");
    let pref = por_tarea.get(wp_id).and_then(Value::as_str).map(String::from)
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| actividad_preferida(cfg));
    let comentario = cfg.objeto("comentarios_tarea").get(wp_id).and_then(Value::as_str).unwrap_or("").to_string();
    json!({"nombres": nombres, "preferida": pref, "comentario": comentario})
}

fn actividad_preferida(cfg: &Cfg) -> String {
    ["ultima_actividad", "actividad_defecto", "actividad"].iter()
        .map(|k| cfg.texto(k)).find(|s| !s.is_empty()).unwrap_or_default()
}

/// La primera vez que se abre una version distinta de la ultima abierta (= se
/// acaba de actualizar): {desde: version anterior}, para ensenar solas las
/// Novedades; si no, null. Queda apuntada al momento: sale una sola vez. Una
/// instalacion nueva no la ve (el asistente ya deja apuntada la version); sin
/// nada apuntado (se viene de la 3.0.x o anterior), 'desde' va vacio.
/// Como _novedades_tras_actualizar de registrar_web.py.
fn novedades_tras_actualizar(cfg: &Cfg) -> Value {
    let anterior = cfg.texto("ultima_version_abierta");
    if anterior == VERSION {
        return Value::Null;
    }
    // si no se puede apuntar, saldria en cada arranque
    match guardar("ultima_version_abierta", json!(VERSION)) {
        Ok(_) => json!({"desde": anterior}),
        Err(_) => Value::Null,
    }
}

/// Al abrir, sin PIN: sugerir ponerlo, salvo que se pidiera "No mostrar mas"
/// hace poco (pin_sugerencia_hasta, que tambien pone el asistente). Como _sugerir_pin.
fn sugerir_pin(cfg: &Cfg, hoy: NaiveDate) -> bool {
    if pin::guardado(cfg).is_some() {
        return false;
    }
    match NaiveDate::parse_from_str(&cfg.texto("pin_sugerencia_hasta"), "%Y-%m-%d") {
        Ok(hasta) => hoy >= hasta,
        Err(_) => true,
    }
}

fn inicio(e: &Estado, cfg: &Cfg) -> Value {
    let h = hoy();
    let lunes = h - Duration::days(h.weekday().num_days_from_monday() as i64);
    let asociaciones: Map<String, Value> = cfg.objeto("tareas_actividad").into_iter()
        .filter_map(|(k, v)| id_entero(&v).map(|id| (k, json!(id)))).collect();
    let reglas = Reglas::desde(cfg);
    json!({
        "version": VERSION,
        "experimento": false,
        "github": GITHUB_REPO,
        "inari_listo": inari::configurado(cfg),
        "inari": cfg.get("inari_activo").and_then(Value::as_bool).unwrap_or(false),
        "asociaciones": asociaciones,
        "toca_permisos_anio": perm::toca_permisos_anio(cfg),
        // desde el aviso diario: "Abrir «Por completar»"
        "abrir_pendientes": std::env::args().any(|a| a == "--por-completar"),
        "novedades_tras_actualizar": novedades_tras_actualizar(cfg),
        "recuperada": std::mem::take(&mut *candado(&e.recuperada)),
        "sugerir_pin": sugerir_pin(cfg, h),
        "avisos_local_no": cfg.lista("avisos_local_no"),
        "pin": pin_estado(e, cfg),
        // Herramientas > Jornada (solo la 4.0)
        "jornada_ampliada": true,
        // el boton «Tareas asignadas» (solo la 4.0)
        "asignadas": true,
        "zoom": zoom(cfg),
        "tema": tema(cfg),
        "plataforma": format!("{}{}", plataforma(), if crate::modo::PRODUCCION { "" } else { " · Rust (en pruebas)" }),
        "lunes": lunes.to_string(),
        "logo": logo(),
        "tareas": tareas(e, cfg),
        "actividades": ACTIVIDADES,
        "actividad_preferida": actividad_preferida(cfg),
        "comentario_guardia": reglas.comentario_guardia,
        "vista": vista(cfg),
        "paneles": paneles(cfg),
        "pestana_tareas": pestana_tareas(cfg),
    })
}

// ---------------------------------------------------------------- semana

async fn semana(e: &Estado, cfg: &Cfg, lunes_iso: &str) -> Result<Value, String> {
    let lunes = fecha(lunes_iso)?;
    let dias: Vec<NaiveDate> = (0..5).map(|i| lunes + Duration::days(i)).collect();
    let leido: Result<Vec<Apunte>, ErrorOp> = async {
        let cli = Cliente::desde(cfg)?;
        let uid = e.uid(&cli).await?;
        cli.entradas_rango(&uid, &dias[0].to_string(), &dias[4].to_string()).await
    }.await;
    {
        let mut cache = candado(&e.cache);
        match leido {
            Ok(aps) => {
                let mut por_dia: HashMap<String, Vec<Apunte>> = HashMap::new();
                for a in aps {
                    por_dia.entry(a.fecha.clone()).or_default().push(a);
                }
                for d in &dias {
                    cache.insert(d.to_string(), Some(por_dia.remove(&d.to_string()).unwrap_or_default()));
                }
                *candado(&e.error) = None;
            }
            Err(err) => {
                for d in &dias {
                    cache.insert(d.to_string(), None);
                }
                *candado(&e.error) = Some(err);
            }
        }
    }
    inari_en_cache(e, cfg, &dias).await;
    Ok(pintar_semana(e, cfg, lunes).await)
}

/// Teletrabajo con INARI: esos dias se ven (y cuentan) los slots de INARI,
/// no lo de ProyectosTIC. Sin poder leerlos, el dia queda "sin conexion".
/// Tras el primer fallo no se sigue preguntando (sin VPN cada dia esperaba
/// sus 20 s): los que faltan quedan tambien "sin conexion".
pub(crate) async fn inari_en_cache(e: &Estado, cfg: &Cfg, dias: &[NaiveDate]) {
    if !inari::configurado(cfg) {
        return;
    }
    let reglas = Reglas::desde(cfg);
    let cli = Inari::desde(cfg);
    let pid = inari::proyecto(cfg);
    let mut caido = false;
    for d in dias {
        let iso = d.to_string();
        if reglas.es_teletrabajo(&iso) {
            let r = if caido { None } else { cli.slots_dia(pid, &iso).await.ok() };
            caido = r.is_none();
            candado(&e.cache).insert(iso, r);
        }
    }
}

/// usuario/token del cuadro de INARI: el token NO viaja al JS; vacio = el
/// guardado (o "usuario:token" pegado en el campo de usuario).
fn inari_creds(cfg: &Cfg, url: &str, usuario: &str, token: &str) -> (String, String, String) {
    let (mut u, mut t) = (usuario.trim().to_string(), token.trim().to_string());
    if t.is_empty() {
        let (u2, t2) = inari::separar_credencial(&u);
        if t2.is_empty() {
            t = cfg.texto("inari_token");
        } else {
            (u, t) = (u2, t2);
        }
    }
    let url = if url.trim().is_empty() { inari::URL_POR_DEFECTO.to_string() } else { url.trim().to_string() };
    (url, u, t)
}

fn id_o(v: Option<&Value>, defecto: Option<&Value>) -> i64 {
    let n = |x: &Value| x.as_i64().or_else(|| x.as_str().and_then(|s| s.parse().ok()));
    v.and_then(n).or_else(|| defecto.and_then(n)).unwrap_or(0)
}

async fn pintar_semana(e: &Estado, cfg: &Cfg, lunes: NaiveDate) -> Value {
    let reglas = Reglas::desde(cfg);
    let acts = reglas.actividades_de_permiso();
    let h = hoy();
    let dias: Vec<NaiveDate> = (0..5).map(|i| lunes + Duration::days(i)).collect();
    let (tarjetas, fallos) = {
        let cache = candado(&e.cache);
        let mut fallos = 0;
        let t: Vec<Value> = dias.iter().map(|d| {
            let aps = cache.get(&d.to_string()).cloned().unwrap_or(None);
            if aps.is_none() { fallos += 1 }
            reglas.estado_dia(*d, aps.as_deref(), h, &acts)
        }).collect();
        (t, fallos)
    };
    let reg: f64 = tarjetas.iter().map(|t| t["reg"].as_f64().unwrap_or(0.0)).sum();
    let obj: f64 = tarjetas.iter().map(|t| t["obj"].as_f64().unwrap_or(0.0)).sum();
    let error = candado(&e.error).clone();
    let detalle = match (fallos, error) {
        (0, _) | (_, None) => Value::Null,
        (_, Some(err)) => openproject::diagnostico(&err).await,
    };
    let cupo = reglas.teletrabajo_por_semana;
    let dom = lunes + Duration::days(6);
    json!({
        "titulo": format!("Semana {} - {}", lunes.format("%d/%m/%Y"), dom.format("%d/%m/%Y")),
        "total": format!("{} / {}", fmt_horas(reg), fmt_horas(obj)),
        "teletrabajo": if cupo > 0 { format!("{}/{cupo}", reglas.teletrabajo_en_semana(lunes)) } else { String::new() },
        "conexion": if fallos >= dias.len() { "error" } else if fallos > 0 { "warn" } else { "ok" },
        "conexion_detalle": detalle,
        "dias": tarjetas,
    })
}

/// Pruebas que leen y escriben config.json: siempre en un temporal
/// (FICHACSIRC_CONFIG), nunca en la del usuario, y de una en una (la variable
/// es de todo el proceso).
#[cfg(test)]
pub(crate) mod config_de_prueba {
    use std::path::PathBuf;
    use std::sync::{Mutex, MutexGuard};

    static TURNO: Mutex<()> = Mutex::new(());

    /// Deja config.json con 'contenido' (None: sin fichero) y devuelve el turno
    /// (mientras se tenga, nadie mas la toca) y su ruta.
    pub(crate) fn con(nombre: &str, contenido: Option<&str>) -> (MutexGuard<'static, ()>, PathBuf) {
        let turno = TURNO.lock().unwrap_or_else(|e| e.into_inner());
        let dir = std::env::temp_dir().join(format!("fichacsirc-rs-api-{nombre}-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let ruta = dir.join("config.json");
        let _ = std::fs::remove_file(&ruta);
        if let Some(c) = contenido {
            std::fs::write(&ruta, c).unwrap();
        }
        std::env::set_var("FICHACSIRC_CONFIG", &ruta);
        (turno, ruta)
    }

    /// Una config en una carpeta que no existe: ni se lee ni se puede guardar.
    pub(crate) fn imposible(nombre: &str) -> MutexGuard<'static, ()> {
        let turno = TURNO.lock().unwrap_or_else(|e| e.into_inner());
        let ruta = std::env::temp_dir().join(format!("fichacsirc-rs-no-existe-{nombre}-{}", std::process::id()))
            .join("no-existe").join("config.json");
        std::env::set_var("FICHACSIRC_CONFIG", &ruta);
        turno
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// El PIN 1234 tal como lo guarda la app de Python (1000 iteraciones).
    const PIN_1234: &str = r#"{"hash": "b8ad0f1dacec0beb4f418fadcb2ee5939ef45823391bb89692028dd1b67e9cef",
                                "sal": "00112233445566778899aabbccddeeff", "iter": 1000}"#;

    fn a_las(hms: &str) -> NaiveDateTime {
        NaiveDateTime::parse_from_str(&format!("2026-11-27T{hms}"), "%Y-%m-%dT%H:%M:%S").unwrap()
    }

    #[test]
    fn el_pin_espera_tras_varios_fallos_aunque_se_reinicie() {
        let (_turno, _) = config_de_prueba::con("pin-espera", Some(&format!(r#"{{"pin": {PIN_1234}}}"#)));
        let e = Estado::default();
        assert!(!e.desbloqueada(&config::leer().unwrap()));
        // los primeros fallos, sin espera
        for _ in 0..pin::FALLOS_LIBRES {
            let r = pin_comprobar_a(&e, &config::leer().unwrap(), "0000", a_las("10:00:00")).unwrap();
            assert_eq!(r, json!({"error": "PIN incorrecto."}));
        }
        let r = pin_comprobar_a(&e, &config::leer().unwrap(), "0000", a_las("10:00:00")).unwrap();
        assert_eq!(r["espera"], 5);
        // se reinicia la app (estado nuevo): la espera sigue, aun acertando
        let e = Estado::default();
        let r = pin_comprobar_a(&e, &config::leer().unwrap(), "1234", a_las("10:00:02")).unwrap();
        assert_eq!(r["espera"], 4, "{r}");
        assert!(!e.desbloqueada(&config::leer().unwrap()));
        // pasada la espera, el bueno abre y se olvidan los fallos
        let r = pin_comprobar_a(&e, &config::leer().unwrap(), "1234", a_las("10:00:06")).unwrap();
        assert_eq!(r, json!({"ok": true}));
        assert!(e.desbloqueada(&config::leer().unwrap()));
        assert!(config::leer().unwrap().get("pin_intentos").is_none());
        // solo se guarda el hash, nunca el PIN
        assert!(!std::fs::read_to_string(config::ruta_config()).unwrap().contains("\"1234\""));
    }

    #[test]
    fn bloquear_solo_con_pin_y_cambiarlo_o_quitarlo_pide_el_actual() {
        let (_turno, _) = config_de_prueba::con("pin-quitar", Some(&format!(r#"{{"pin": {PIN_1234}}}"#)));
        let e = Estado::default();
        let cfg = config::leer().unwrap();
        e.desbloquear();
        assert_eq!(pin_bloquear(&e, &cfg), json!({"bloqueada": true}));
        assert!(e.exigir_desbloqueo(&cfg).is_err());
        // cambiarlo o quitarlo sin el actual: no
        assert!(ayuda::pin_fijar(&cfg, "5678", "5678", "0000").unwrap()["error"].is_string());
        assert!(ayuda::pin_quitar(&cfg, "0000").unwrap()["error"].is_string());
        assert!(pin::guardado(&config::leer().unwrap()).is_some());
        // con el actual: si
        assert_eq!(ayuda::pin_quitar(&cfg, "1234").unwrap(), json!({"ok": true}));
        let cfg = config::leer().unwrap();
        assert!(pin::guardado(&cfg).is_none());
        // sin PIN, bloquear no bloquea
        let e = Estado::default();
        assert_eq!(pin_bloquear(&e, &cfg), json!({"bloqueada": false}));
    }

    #[test]
    fn la_vista_y_el_zoom_no_dan_error_si_no_se_pueden_guardar() {
        let _turno = config_de_prueba::imposible("vista");
        assert_eq!(guardar_vista("mes"), json!({"ok": true}));
        assert_eq!(guardar_zoom(1.25), json!({"ok": true, "zoom": 1.25}));
        assert!(guardar_vista("otra")["error"].is_string());
        assert!(guardar_zoom(3.0)["error"].is_string());
    }

    #[test]
    fn las_novedades_salen_una_vez_tras_actualizar() {
        let (_turno, ruta) = config_de_prueba::con("novedades", Some(r#"{"ultima_version_abierta": "3.2.2"}"#));
        assert_eq!(novedades_tras_actualizar(&config::leer().unwrap()), json!({"desde": "3.2.2"}));
        // queda apuntada: la segunda vez, nada
        let cfg = config::leer().unwrap();
        assert_eq!(cfg.texto("ultima_version_abierta"), VERSION);
        assert_eq!(novedades_tras_actualizar(&cfg), Value::Null);
        // sin nada apuntado (de la 3.0.x o antes): 'desde' vacio
        std::fs::write(&ruta, "{}").unwrap();
        assert_eq!(novedades_tras_actualizar(&config::leer().unwrap()), json!({"desde": ""}));
    }

    #[test]
    fn sin_pin_se_sugiere_salvo_que_se_pidiera_no_mostrarlo() {
        let cfg = |v: Value| Cfg(v.as_object().cloned().unwrap());
        let hoy = NaiveDate::from_ymd_opt(2026, 11, 27).unwrap();
        assert!(sugerir_pin(&cfg(json!({})), hoy));
        assert!(!sugerir_pin(&cfg(json!({"pin_sugerencia_hasta": "2026-12-27"})), hoy));
        assert!(sugerir_pin(&cfg(json!({"pin_sugerencia_hasta": "2026-11-27"})), hoy));
        assert!(sugerir_pin(&cfg(json!({"pin_sugerencia_hasta": "basura"})), hoy));
        let con_pin: Value = serde_json::from_str(&format!(r#"{{"pin": {PIN_1234}}}"#)).unwrap();
        assert!(!sugerir_pin(&cfg(con_pin), hoy));
    }

    #[test]
    fn las_favoritas_se_ordenan_sin_anadir_ni_quitar() {
        let f = |id: i64| json!({"id": id, "nombre": format!("T{id}")});
        let ids = |vs: &[Value]| vs.iter().filter_map(|v| id_entero(&v["id"])).collect::<Vec<_>>();
        let favs = vec![f(1), f(2), f(3), json!({"id": "4", "nombre": "T4"})];
        assert_eq!(ids(&ordenar_favoritas(&favs, &[3, 1, 4, 2])), vec![3, 1, 4, 2]);
        // las que no se nombran, detras y como estaban
        assert_eq!(ids(&ordenar_favoritas(&favs, &[4])), vec![4, 1, 2, 3]);
        // ni se cuela una que no es favorita ni se repite ninguna
        assert_eq!(ids(&ordenar_favoritas(&favs, &[9, 2, 2, 1])), vec![2, 1, 3, 4]);
        assert_eq!(ordenar_favoritas(&favs, &[]), favs);
        assert!(ordenar_favoritas(&[], &[1, 2]).is_empty());
        // se conserva la favorita entera (su nombre), no solo el numero
        assert_eq!(ordenar_favoritas(&favs, &[2])[0]["nombre"], "T2");
    }

    #[test]
    fn la_pestana_de_tareas_se_lee_limpia() {
        let cfg = |v: Value| Cfg(v.as_object().cloned().unwrap());
        assert_eq!(pestana_tareas(&cfg(json!({"pestana_tareas": "favoritas"}))), "favoritas");
        assert_eq!(pestana_tareas(&cfg(json!({"pestana_tareas": "otra"}))), "habituales");
        assert_eq!(pestana_tareas(&cfg(json!({}))), "habituales");
    }

    #[test]
    fn los_proyectos_ocultos_son_numeros_sin_repetir() {
        let vs = vec![json!(285), json!("12"), json!(285), json!(0), json!(-3), json!("x"), Value::Null, json!(7)];
        assert_eq!(ids_proyectos(&vs), vec![285, 12, 7]);
        assert!(ids_proyectos(&[]).is_empty());
    }
}
