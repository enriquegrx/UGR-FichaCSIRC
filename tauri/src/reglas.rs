//! Reglas de la jornada: objetivo de cada dia, verano, festivos, permisos,
//! guardias y teletrabajo, y lo que pinta la tarjeta de un dia.
//!
//! Port 1:1 de rellenar_horas.py (objetivo_de, es_verano, horas_permiso...)
//! y de registrar_web.py (objetivo_dia, estado_dia). Si cambia alli, cambia
//! aqui: los tests de abajo son los mismos casos.

use crate::config::Cfg;
use chrono::{Datelike, NaiveDate};
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

pub const DIAS_ES: [&str; 7] = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"];

pub fn redondear(x: f64, decimales: i32) -> f64 {
    let f = 10f64.powi(decimales);
    (x * f).round() / f
}

/// '3:30', '3,5' o '3.5' -> 3.5. None si no vale (como parsear_horas).
pub fn parsear_horas(txt: &str) -> Option<f64> {
    let s = txt.trim().replace(',', ".");
    if s.is_empty() {
        return None;
    }
    if let Some((hh, mm)) = s.split_once(':') {
        let h: i64 = hh.trim().parse().ok()?;
        let m: i64 = mm.trim().parse().ok()?;
        if h < 0 || !(0..60).contains(&m) {
            return None;
        }
        return Some(redondear(h as f64 + m as f64 / 60.0, 2));
    }
    let h: f64 = s.parse().ok()?;
    if !h.is_finite() || h < 0.0 {
        return None;
    }
    Some(redondear(h, 2))
}

/// Lo registrado en un dia, a centesimas como lo pinta la tarjeta.
/// ProyectosTIC guarda minutos: 5,17 h vuelven como 5,1667 y, sin redondear,
/// un dia con un permiso de 1:20 quedaba para siempre «falta 0h».
pub fn horas_dia(apuntes: &[Apunte]) -> f64 {
    redondear(apuntes.iter().map(|a| a.horas).sum(), 2)
}

/// Horas de un valor de la config: numero o texto.
pub fn horas_de_valor(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64().filter(|h| h.is_finite() && *h >= 0.0).map(|h| redondear(h, 2)),
        Value::String(s) => parsear_horas(s),
        _ => None,
    }
}

/// 6.5 -> "6,5h" (como _horas de registrar_web).
pub fn fmt_horas(h: f64) -> String {
    let s = format!("{h:.2}");
    let s = s.trim_end_matches('0').trim_end_matches('.');
    format!("{}h", s.replace('.', ","))
}

/// 3.5 -> "3:30" (el formato del portal de permisos).
pub fn fmt_hhmm(h: f64) -> String {
    let total = (h * 60.0).round() as i64;
    let signo = if total < 0 { "-" } else { "" };
    let t = total.abs();
    format!("{signo}{}:{:02}", t / 60, t % 60)
}

fn capitalizar(s: &str) -> String {
    let mut c = s.chars();
    match c.next() {
        Some(p) => p.to_uppercase().collect::<String>() + &c.as_str().to_lowercase(),
        None => String::new(),
    }
}

/// Un apunte de ProyectosTIC (time_entry), como el dict de _apunte().
#[derive(Clone, Debug, Default)]
pub struct Apunte {
    pub id: String,
    pub wp_id: String,
    pub horas: f64,
    pub wp_titulo: String,
    pub comentario: String,
    pub actividad: String,
    pub fecha: String,
    /// "op" (ProyectosTIC, por defecto) o "inari" (slot de teletrabajo)
    pub destino: String,
}

pub struct TipoPermiso {
    pub id: String,
    pub nombre: String,
    pub actividad: String,
    /// las bolsas de horas concedidas de este tipo
    pub concesiones: Vec<Concesion>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Concesion {
    pub horas: f64,
    /// "AAAA-MM-DD" o "" si no caduca
    pub fecha_limite: String,
}

impl Concesion {
    pub fn limite(&self) -> Option<NaiveDate> {
        NaiveDate::parse_from_str(&self.fecha_limite, "%Y-%m-%d").ok()
    }
}

impl TipoPermiso {
    pub fn cupo(&self) -> f64 {
        redondear(self.concesiones.iter().map(|c| c.horas).sum(), 2)
    }
}

fn concesion(horas: f64) -> Concesion {
    Concesion { horas, fecha_limite: String::new() }
}

/// Concesiones de un tipo de la config (tolera el modelo viejo de un "cupo").
pub fn concesiones_de(t: &Value) -> Vec<Concesion> {
    let lim = |v: &Value| v.as_str().unwrap_or("").trim().to_string();
    match t.get("concesiones") {
        Some(Value::Array(cs)) => cs.iter()
            .filter_map(|c| horas_de_valor(&c["horas"]).filter(|h| *h > 0.0).map(|h| Concesion { horas: h, fecha_limite: lim(&c["fecha_limite"]) }))
            .collect(),
        Some(Value::Null) | None => t.get("cupo").and_then(horas_de_valor).filter(|h| *h > 0.0)
            .map(|h| Concesion { horas: h, fecha_limite: lim(&t["fecha_limite"]) }).into_iter().collect(),
        _ => vec![],
    }
}

pub struct Reglas {
    jornada_inv: f64,
    jornada_ver: f64,
    tiene_verano: bool,
    verano_inicio: (u32, u32),
    verano_fin: (u32, u32),
    no_laborables: HashMap<String, String>,
    permisos: HashMap<String, Vec<(String, f64)>>,
    guardias: HashSet<String>,
    teletrabajo: HashSet<String>,
    desayuno: f64,
    desayuno_ver: f64,
    horas_dia_permiso: f64,
    horas_dia_permiso_ver: f64,
    /// Regla del permiso por horas (medico, deber inexcusable...): true = se
    /// descuenta de la jornada OFICIAL (con desayuno), marcado en el dia o
    /// imputado; false (por defecto) = de lo que se ficha. Cada servicio lo
    /// cuenta a su manera: se elige en la configuracion (Jornada).
    permiso_oficial: bool,
    pub tipos: Vec<TipoPermiso>,
    tareas_local: Map<String, Value>,
    pub comentario_guardia: String,
    pub teletrabajo_por_semana: i64,
    permisos_desde: Option<NaiveDate>,
    pub cupo_vacaciones: f64,
}

fn par(v: Option<&Value>, defecto: (u32, u32)) -> (u32, u32) {
    match v {
        Some(Value::Array(a)) if a.len() >= 2 => {
            match (a[0].as_u64(), a[1].as_u64()) {
                (Some(m), Some(d)) => (m as u32, d as u32),
                _ => defecto,
            }
        }
        _ => defecto,
    }
}

fn texto(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

fn conjunto(cfg: &Cfg, k: &str) -> HashSet<String> {
    cfg.lista(k).iter().map(texto).filter(|s| !s.is_empty()).collect()
}

impl Reglas {
    pub fn desde(cfg: &Cfg) -> Reglas {
        let jornada_inv = cfg.horas("jornada_invierno").unwrap_or(7.0);
        let desayuno = cfg.horas("desayuno").unwrap_or(0.0);
        let tipos_cfg = cfg.lista("permisos_tipos");
        let tipos = if tipos_cfg.is_empty() {
            vec![
                TipoPermiso { id: "asuntos_particulares".into(), nombre: "Asuntos particulares por horas".into(), actividad: String::new(), concesiones: vec![concesion(70.0)] },
                TipoPermiso { id: "servicios_minimos".into(), nombre: "Compensación por servicios mínimos".into(), actividad: String::new(), concesiones: vec![concesion(56.0)] },
                TipoPermiso { id: "conciliacion".into(), nombre: "Conciliación vida laboral y familiar".into(), actividad: String::new(), concesiones: vec![concesion(30.0)] },
            ]
        } else {
            tipos_cfg
                .iter()
                .map(|t| TipoPermiso {
                    id: texto(&t["id"]),
                    nombre: texto(&t["nombre"]),
                    actividad: texto(&t["actividad"]).trim().to_string(),
                    concesiones: concesiones_de(t),
                })
                .collect()
        };
        let permisos = cfg
            .objeto("permisos")
            .iter()
            .map(|(iso, lista)| {
                let ps = lista
                    .as_array()
                    .map(|a| {
                        a.iter()
                            .map(|p| (texto(&p["tipo"]), horas_de_valor(&p["horas"]).unwrap_or(0.0)))
                            .collect()
                    })
                    .unwrap_or_default();
                (iso.clone(), ps)
            })
            .collect();
        let horas_dia_permiso = cfg
            .horas("horas_dia_permiso")
            .filter(|h| *h > 0.0)
            .unwrap_or_else(|| redondear(jornada_inv + desayuno, 2));
        Reglas {
            jornada_inv,
            jornada_ver: cfg.horas("jornada_verano").unwrap_or(jornada_inv),
            tiene_verano: cfg.get("tiene_verano").map(|v| v.as_bool().unwrap_or(true)).unwrap_or(true),
            verano_inicio: par(cfg.get("verano_inicio"), (6, 16)),
            verano_fin: par(cfg.get("verano_fin"), (9, 15)),
            no_laborables: cfg.objeto("no_laborables").iter().map(|(k, v)| (k.clone(), texto(v))).collect(),
            permisos,
            guardias: conjunto(cfg, "guardias"),
            teletrabajo: conjunto(cfg, "teletrabajo"),
            desayuno,
            desayuno_ver: cfg.horas("desayuno_verano").unwrap_or(0.0),
            horas_dia_permiso,
            // sin configurar, un dia de permiso en verano vale lo mismo que en
            // invierno (como antes de poder elegirlo)
            horas_dia_permiso_ver: cfg.horas("horas_dia_permiso_verano").filter(|h| *h > 0.0).unwrap_or(horas_dia_permiso),
            permiso_oficial: cfg.texto("permiso_parcial") == "oficial",
            tipos,
            tareas_local: cfg.objeto("tareas_local"),
            comentario_guardia: if cfg.0.contains_key("comentario_guardia") {
                cfg.texto("comentario_guardia")
            } else {
                "Servicio de Guardia".into()
            },
            teletrabajo_por_semana: cfg.get("teletrabajo_por_semana").and_then(|v| v.as_i64()).unwrap_or(1),
            permisos_desde: NaiveDate::parse_from_str(&cfg.texto("permisos_desde"), "%Y-%m-%d").ok(),
            cupo_vacaciones: cfg.get("cupo_vacaciones").and_then(Value::as_f64).unwrap_or(22.0),
        }
    }

    /// Lo que vale un dia completo de permiso ese dia (en verano puede ser
    /// otro valor): por defecto, la jornada OFICIAL.
    pub fn horas_dia_permiso_de(&self, d: NaiveDate) -> f64 {
        if self.es_verano(d) { self.horas_dia_permiso_ver } else { self.horas_dia_permiso }
    }

    /// Desayuno que no se ficha ese dia (el de verano puede ser otro, o nada).
    pub fn desayuno_de(&self, d: NaiveDate) -> f64 {
        if self.es_verano(d) { self.desayuno_ver } else { self.desayuno }
    }

    pub fn es_verano(&self, d: NaiveDate) -> bool {
        self.tiene_verano && self.verano_inicio <= (d.month(), d.day()) && (d.month(), d.day()) <= self.verano_fin
    }
    pub fn jornada_de(&self, d: NaiveDate) -> f64 {
        if self.es_verano(d) { self.jornada_ver } else { self.jornada_inv }
    }
    pub fn es_no_laborable(&self, iso: &str) -> bool {
        self.no_laborables.contains_key(iso)
    }
    pub fn motivo(&self, iso: &str) -> String {
        self.no_laborables.get(iso).cloned().unwrap_or_default()
    }
    pub fn es_vacaciones(&self, iso: &str) -> bool {
        self.motivo(iso).trim().to_lowercase() == "vacaciones"
    }
    pub fn es_guardia(&self, iso: &str) -> bool {
        self.guardias.contains(iso)
    }
    pub fn es_teletrabajo(&self, iso: &str) -> bool {
        self.teletrabajo.contains(iso)
    }
    pub fn horas_permiso(&self, iso: &str) -> f64 {
        redondear(self.permisos.get(iso).map(|ps| ps.iter().map(|p| p.1).sum()).unwrap_or(0.0), 2)
    }
    /// Desde cuando se lleva el saldo de permisos (por defecto, el 1 de enero).
    pub fn permisos_desde(&self, hoy: NaiveDate) -> NaiveDate {
        self.permisos_desde.unwrap_or_else(|| NaiveDate::from_ymd_opt(hoy.year(), 1, 1).unwrap())
    }

    /// Horas de ese tipo MARCADAS en el dia desde 'desde' (permiso local). No
    /// cuentan las de un dia que ya no es laborable (festivo importado despues,
    /// vacaciones...) ni las de un fin de semana: la tarjeta no las muestra.
    pub fn permiso_usadas_local(&self, tipo: &str, desde: NaiveDate) -> f64 {
        let total: f64 = self.permisos.iter()
            .filter(|(iso, _)| NaiveDate::parse_from_str(iso, "%Y-%m-%d")
                .map(|d| d >= desde && d.weekday().num_days_from_monday() < 5).unwrap_or(false))
            .filter(|(iso, _)| !self.es_no_laborable(iso))
            .flat_map(|(_, ps)| ps.iter().filter(|(t, _)| t == tipo).map(|(_, h)| *h))
            .sum();
        redondear(total, 2)
    }

    /// Dias laborables marcados como vacaciones en ese año.
    pub fn vacaciones_usadas(&self, anio: i32) -> usize {
        self.no_laborables.keys().filter(|iso| self.es_vacaciones(iso)).filter_map(|iso| NaiveDate::parse_from_str(iso, "%Y-%m-%d").ok())
            .filter(|d| d.year() == anio && d.weekday().num_days_from_monday() < 5).count()
    }

    pub fn teletrabajo_en_semana(&self, lunes: NaiveDate) -> usize {
        (0..5).filter(|i| self.es_teletrabajo(&(lunes + chrono::Duration::days(*i)).to_string())).count()
    }

    /// Jornada objetivo: 0 si no laborable; si no, la jornada menos los
    /// permisos. Con la regla «jornada oficial», un permiso se descuenta de la
    /// jornada con desayuno.
    pub fn objetivo_de(&self, d: NaiveDate) -> f64 {
        let iso = d.to_string();
        if self.es_no_laborable(&iso) {
            return 0.0;
        }
        let h = self.horas_permiso(&iso);
        let base = if h > 0.0 && self.permiso_oficial { self.jornada_de(d) + self.desayuno_de(d) } else { self.jornada_de(d) };
        redondear(base - h, 2).max(0.0)
    }

    /// Nombres (en minusculas) de las actividades enlazadas a algun permiso.
    pub fn actividades_de_permiso(&self) -> HashSet<String> {
        self.tipos.iter().map(|t| t.actividad.to_lowercase()).filter(|a| !a.is_empty()).collect()
    }

    /// Horas de un dia imputadas con una actividad de permiso.
    fn horas_permiso_pt(apuntes: &[Apunte], acts: &HashSet<String>) -> f64 {
        apuntes.iter().filter(|a| acts.contains(&a.actividad.trim().to_lowercase())).map(|a| a.horas).sum()
    }

    /// Un dia entero de permiso imputado (horas de actividad de permiso >= lo
    /// que vale un dia de permiso): ni falta ni sobra, tambien en verano.
    fn es_dia_permiso_pt(&self, d: NaiveDate, h_permiso_pt: f64) -> bool {
        h_permiso_pt > 0.0 && h_permiso_pt >= self.horas_dia_permiso_de(d) - 0.01
    }

    /// Objetivo contando los permisos IMPUTADOS como actividad. Con la regla
    /// «jornada oficial» ese dia el objetivo suma el desayuno de la temporada
    /// (si ya hay un permiso marcado en el dia, objetivo_de ya lo sumo); con
    /// «lo que fichas», el de siempre.
    /// Un dia entero de permiso imputado tiene de objetivo lo registrado (como
    /// minimo el de siempre): asi la tarjeta, Por completar, las estadisticas
    /// y los totales lo cuentan igual, sin falta ni exceso (en verano, 7 h de
    /// asuntos propios no son «2 h de mas»).
    pub fn objetivo_dia(&self, d: NaiveDate, apuntes: Option<&[Apunte]>, acts: &HashSet<String>) -> f64 {
        let obj = self.objetivo_de(d);
        let ap = match apuntes {
            Some(a) if !a.is_empty() => a,
            _ => return obj,
        };
        if obj == 0.0 {
            return obj;
        }
        if self.es_dia_permiso_pt(d, Self::horas_permiso_pt(ap, acts)) {
            return obj.max(horas_dia(ap));
        }
        if self.permiso_oficial && self.horas_permiso(&d.to_string()) == 0.0
            && ap.iter().any(|a| acts.contains(&a.actividad.trim().to_lowercase())) {
            return redondear(obj + self.desayuno_de(d), 2);
        }
        obj
    }

    fn wp_de(&self, motivo: &str) -> String {
        self.tareas_local.get(motivo).and_then(|v| v.get("id")).map(texto).unwrap_or_default()
    }

    fn nombre_tipo(&self, id: &str) -> String {
        self.tipos.iter().find(|t| t.id == id).map(|t| t.nombre.clone()).unwrap_or_else(|| id.to_string())
    }

    /// Lo que necesita la tarjeta de un dia (estado_dia de registrar_web).
    /// apuntes None = no se pudo leer ProyectosTIC.
    pub fn estado_dia(&self, d: NaiveDate, apuntes: Option<&[Apunte]>, hoy: NaiveDate, acts: &HashSet<String>) -> Value {
        let iso = d.to_string();
        let obj = self.objetivo_dia(d, apuntes, acts);
        let nolab = self.es_no_laborable(&iso);
        let lista: &[Apunte] = apuntes.unwrap_or(&[]);
        let reg = horas_dia(lista);
        let h_permiso = if nolab { 0.0 } else { self.horas_permiso(&iso) };
        let es_act_permiso = |a: &Apunte| acts.contains(&a.actividad.trim().to_lowercase());
        let h_permiso_pt = Self::horas_permiso_pt(lista, acts);
        let dia_permiso_pt = self.es_dia_permiso_pt(d, h_permiso_pt);
        // imputado en ProyectosTIC (no solo marcado aqui)
        let (wp_guardia, wp_tele, wp_permiso) = (self.wp_de("guardia"), self.wp_de("teletrabajo"), self.wp_de("permiso"));
        let en = |wp: &str, a: &Apunte| !wp.is_empty() && a.wp_id == wp;
        let guardia_pt = lista.iter().any(|a| {
            en(&wp_guardia, a) || (!self.comentario_guardia.is_empty() && a.comentario.trim() == self.comentario_guardia)
        });
        let tele_pt = lista.iter().any(|a| en(&wp_tele, a));
        let h_permiso_pt_tarea = h_permiso_pt
            + lista.iter().filter(|a| en(&wp_permiso, a) && !es_act_permiso(a)).map(|a| a.horas).sum::<f64>();

        let (estado, frac, mut texto_dia);
        if nolab {
            estado = if self.es_vacaciones(&iso) { "vacaciones" } else { "nolab" };
            frac = 1.0;
            texto_dia = capitalizar(&self.motivo(&iso));
            if reg > 0.0 {
                texto_dia = format!("{} · {}", fmt_horas(reg), texto_dia);
            }
        } else if apuntes.is_none() {
            estado = "error";
            frac = 0.0;
            texto_dia = "sin conexión".to_string();
        } else if (h_permiso > 0.0 && obj == 0.0) || dia_permiso_pt {
            estado = "permiso";
            frac = 1.0;
            texto_dia = "Permiso (día completo)".to_string();
            if reg > 0.0 {
                texto_dia = format!("{} · {}", fmt_horas(reg), texto_dia);
            }
        } else if reg > obj + 0.001 {
            estado = "pasado";
            frac = 1.0;
            texto_dia = format!("{} / {} · +{}", fmt_horas(reg), fmt_horas(obj), fmt_horas(reg - obj));
        } else if reg >= obj - 0.001 && reg > 0.0 {
            estado = "completo";
            frac = 1.0;
            texto_dia = format!("{} / {}  ✔", fmt_horas(reg), fmt_horas(obj));
        } else if reg > 0.0 {
            estado = "parcial";
            frac = if obj > 0.0 { reg / obj } else { 0.0 };
            texto_dia = format!("{} / {}", fmt_horas(reg), fmt_horas(obj));
        } else {
            estado = "vacio";
            frac = 0.0;
            texto_dia = format!("0h / {}", fmt_horas(obj));
        }
        let sin_falta = nolab || dia_permiso_pt;
        let detalle: Vec<String> = self
            .permisos
            .get(&iso)
            .map(|ps| ps.iter().map(|(t, h)| format!("{}: {}", self.nombre_tipo(t), fmt_hhmm(*h))).collect())
            .unwrap_or_default();
        json!({
            "iso": iso,
            "nombre": DIAS_ES[d.weekday().num_days_from_monday() as usize],
            "fecha": d.format("%d/%m").to_string(),
            "es_hoy": d == hoy,
            "estado": estado,
            "frac": redondear(frac.clamp(0.0, 1.0), 3),
            "texto": texto_dia,
            "reg": reg,
            "obj": obj,
            "falta": if sin_falta { 0.0 } else { redondear(obj - reg, 2) },
            "exceso": if !sin_falta && reg > obj { redondear(reg - obj, 2) } else { 0.0 },
            "no_laborable": nolab,
            "motivo": if nolab { self.motivo(&iso) } else { String::new() },
            "guardia": self.es_guardia(&iso),
            "teletrabajo": self.es_teletrabajo(&iso),
            "permiso": if h_permiso > 0.0 { fmt_hhmm(h_permiso) } else { String::new() },
            "guardia_pt": guardia_pt,
            "teletrabajo_pt": tele_pt,
            "permiso_pt": if h_permiso_pt_tarea > 0.0 { fmt_hhmm(h_permiso_pt_tarea) } else { String::new() },
            "permiso_detalle": detalle,
            "apuntes": lista.iter().map(|a| json!({
                "id": a.id, "horas": a.horas, "horas_txt": fmt_horas(a.horas), "wp_id": a.wp_id,
                "tarea": a.wp_titulo, "actividad": a.actividad, "comentario": a.comentario,
                "destino": if a.destino.is_empty() { "op" } else { a.destino.as_str() }})).collect::<Vec<_>>(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reglas(cfg: Value) -> Reglas {
        Reglas::desde(&Cfg(cfg.as_object().unwrap().clone()))
    }
    fn dia(s: &str) -> NaiveDate {
        NaiveDate::parse_from_str(s, "%Y-%m-%d").unwrap()
    }
    fn ap(horas: f64, actividad: &str) -> Apunte {
        Apunte { id: "1".into(), wp_id: "5".into(), horas, wp_titulo: "T".into(), actividad: actividad.into(), ..Default::default() }
    }

    #[test]
    fn horas_y_formatos() {
        assert_eq!(parsear_horas("3:30"), Some(3.5));
        assert_eq!(parsear_horas("6,5"), Some(6.5));
        assert_eq!(parsear_horas("70:00"), Some(70.0));
        assert_eq!(parsear_horas("3:75"), None);
        assert_eq!(parsear_horas("-1"), None);
        assert_eq!(fmt_horas(6.5), "6,5h");
        assert_eq!(fmt_horas(7.0), "7h");
        assert_eq!(fmt_horas(0.25), "0,25h");
        assert_eq!(fmt_hhmm(3.5), "3:30");
        assert_eq!(fmt_hhmm(-0.5), "-0:30");
    }

    #[test]
    fn verano_festivos_y_permisos() {
        let r = reglas(json!({"jornada_invierno": 6.5, "jornada_verano": 5, "no_laborables": {"2026-11-09": "festivo"},
                              "permisos": {"2026-11-10": [{"tipo": "conciliacion", "horas": 2}]}}));
        assert_eq!(r.objetivo_de(dia("2026-07-01")), 5.0);
        assert_eq!(r.objetivo_de(dia("2026-11-09")), 0.0);
        assert_eq!(r.objetivo_de(dia("2026-11-10")), 4.5);
        assert_eq!(r.objetivo_de(dia("2026-11-11")), 6.5);
    }

    #[test]
    fn estados_de_la_tarjeta() {
        let r = reglas(json!({"jornada_invierno": 6.5, "desayuno": 0.5,
                              "permisos_tipos": [{"id": "ap", "nombre": "Asuntos", "actividad": "Asuntos propios"}]}));
        let acts = r.actividades_de_permiso();
        let hoy = dia("2026-11-12");
        let e = |aps: Option<&[Apunte]>| r.estado_dia(dia("2026-11-11"), aps, hoy, &acts);
        assert_eq!(e(None)["estado"], "error");
        assert_eq!(e(Some(&[]))["texto"], "0h / 6,5h");
        assert_eq!(e(Some(&[ap(3.0, "soporte")]))["estado"], "parcial");
        let c = e(Some(&[ap(3.5, "soporte"), ap(3.0, "soporte")]));
        assert_eq!((c["estado"].as_str(), c["texto"].as_str()), (Some("completo"), Some("6,5h / 6,5h  ✔")));
        assert_eq!(e(Some(&[ap(7.5, "soporte")]))["texto"], "7,5h / 6,5h · +1h");
        // 7 h de "Asuntos propios" = dia de permiso completo (no "+0,5h")
        let p = e(Some(&[ap(7.0, "Asuntos propios")]));
        assert_eq!(p["estado"], "permiso");
        assert_eq!(p["falta"], 0.0);
        // 2 h de permiso imputado, regla «lo que fichas» (por defecto): el
        // objetivo de siempre (6,5), faltan 4,5
        let parcial = e(Some(&[ap(2.0, "Asuntos propios")]));
        assert_eq!(parcial["obj"], 6.5);
        assert_eq!(parcial["falta"], 4.5);
    }

    /// La regla del permiso por horas vale igual marcado en el dia que
    /// imputado: con «jornada oficial» los dos suman el desayuno.
    #[test]
    fn regla_del_permiso_parcial() {
        let base = json!({"jornada_invierno": 6.5, "desayuno": 0.5,
                          "permisos_tipos": [{"id": "ap", "nombre": "Asuntos", "actividad": "Asuntos propios"}]});
        let con = |regla: &str, extra: Value| {
            let mut c = base.clone();
            c["permiso_parcial"] = json!(regla);
            for (k, v) in extra.as_object().unwrap() { c[k] = v.clone(); }
            reglas(c)
        };
        let nov = dia("2026-11-11");
        let marcado = json!({"permisos": {"2026-11-11": [{"tipo": "ap", "horas": 2}]}});
        // marcado en el dia
        assert_eq!(con("fichada", marcado.clone()).objetivo_de(nov), 4.5);
        assert_eq!(con("oficial", marcado.clone()).objetivo_de(nov), 5.0);
        // imputado: 2 h de permiso + lo que falte
        for (regla, obj) in [("fichada", 6.5), ("oficial", 7.0)] {
            let r = con(regla, json!({}));
            let acts = r.actividades_de_permiso();
            assert_eq!(r.objetivo_dia(nov, Some(&[ap(2.0, "Asuntos propios")]), &acts), obj);
        }
        // marcado y ademas imputado con «oficial»: el desayuno una sola vez
        let r = con("oficial", marcado);
        let acts = r.actividades_de_permiso();
        assert_eq!(r.objetivo_dia(nov, Some(&[ap(1.0, "Asuntos propios")]), &acts), 5.0);
        // un dia entero marcado no deja el objetivo en negativo con ninguna regla
        let entero = json!({"permisos": {"2026-11-11": [{"tipo": "ap", "horas": 7}]}});
        assert_eq!(con("fichada", entero.clone()).objetivo_de(nov), 0.0);
        assert_eq!(con("oficial", entero).objetivo_de(nov), 0.0);
    }

    /// Desayuno y dia de permiso de verano, cada uno el suyo; sin configurar,
    /// como antes (verano sin desayuno, dia de permiso = el de invierno).
    #[test]
    fn desayuno_y_dia_de_permiso_de_verano() {
        let julio = dia("2026-07-15");
        let antes = reglas(json!({"jornada_invierno": 6.5, "jornada_verano": 5, "desayuno": 0.5}));
        assert_eq!(antes.desayuno_de(julio), 0.0);
        assert_eq!(antes.horas_dia_permiso_de(julio), 7.0);
        let r = reglas(json!({"jornada_invierno": 6.5, "jornada_verano": 4.75, "desayuno": 0.5,
                              "desayuno_verano": 0.25, "horas_dia_permiso_verano": 5, "permiso_parcial": "oficial",
                              "permisos_tipos": [{"id": "ap", "nombre": "Asuntos", "actividad": "Asuntos propios"}],
                              "permisos": {"2026-07-14": [{"tipo": "ap", "horas": 1}]}}));
        assert_eq!(r.desayuno_de(julio), 0.25);
        assert_eq!(r.horas_dia_permiso_de(julio), 5.0);
        assert_eq!(r.horas_dia_permiso_de(dia("2026-11-11")), 7.0);
        // 1 h marcada en verano con «oficial»: 4,75 + 0,25 − 1
        assert_eq!(r.objetivo_de(dia("2026-07-14")), 4.0);
        // 5 h de asuntos propios imputadas en verano = dia completo
        let acts = r.actividades_de_permiso();
        let t = r.estado_dia(julio, Some(&[ap(5.0, "Asuntos propios")]), dia("2026-07-20"), &acts);
        assert_eq!(t["estado"], "permiso");
    }

    /// ProyectosTIC guarda minutos: un permiso de 1:20 deja el objetivo en
    /// 5,17 h, que se envian como 5 h 10 min y vuelven como 5,1667.
    #[test]
    fn lo_registrado_a_centesimas() {
        assert_eq!(horas_dia(&[ap(5.0 + 10.0 / 60.0, "soporte")]), 5.17);
        assert_eq!(horas_dia(&[ap(6.0 + 5.0 / 60.0, "soporte")]), 6.08);
        assert_eq!(horas_dia(&[]), 0.0);
        let r = reglas(json!({"jornada_invierno": 6.5, "permisos": {"2026-11-09": [{"tipo": "conciliacion", "horas": "1:20"}]}}));
        assert_eq!(r.objetivo_de(dia("2026-11-09")), 5.17);
        let t = r.estado_dia(dia("2026-11-09"), Some(&[ap(5.0 + 10.0 / 60.0, "soporte")]), dia("2026-11-12"), &HashSet::new());
        assert_eq!((t["estado"].as_str(), t["falta"].as_f64()), (Some("completo"), Some(0.0)));
    }

    /// Un dia entero de permiso imputado en verano (7 h oficiales, se fichan 5):
    /// su objetivo es lo registrado, para que nadie lo cuente como 2 h de mas.
    #[test]
    fn dia_entero_de_permiso_imputado_en_verano() {
        let r = reglas(json!({"jornada_invierno": 6.5, "jornada_verano": 5, "desayuno": 0.5,
                              "permisos_tipos": [{"id": "ap", "nombre": "Asuntos", "actividad": "Asuntos propios"}]}));
        let acts = r.actividades_de_permiso();
        let julio = dia("2026-07-15");
        assert_eq!(r.objetivo_dia(julio, Some(&[ap(7.0, "Asuntos propios")]), &acts), 7.0);
        assert_eq!(r.objetivo_dia(julio, Some(&[ap(7.0, "Asuntos propios"), ap(1.0, "soporte")]), &acts), 8.0);
        // un rato de permiso en verano: el objetivo de siempre (sin desayuno)
        assert_eq!(r.objetivo_dia(julio, Some(&[ap(2.0, "Asuntos propios")]), &acts), 5.0);
        // en invierno, un dia entero: 7 (lo registrado)
        assert_eq!(r.objetivo_dia(dia("2026-11-11"), Some(&[ap(7.0, "Asuntos propios")]), &acts), 7.0);
        let t = r.estado_dia(julio, Some(&[ap(7.0, "Asuntos propios")]), dia("2026-07-20"), &acts);
        assert_eq!((t["estado"].as_str(), t["obj"].as_f64(), t["exceso"].as_f64()), (Some("permiso"), Some(7.0), Some(0.0)));
    }

    /// Los mismos bordes que test_fichacsirc (verano del 16/06 al 15/09).
    #[test]
    fn bordes_del_verano() {
        let r = reglas(json!({"jornada_invierno": 7, "jornada_verano": 5}));
        assert!(!r.es_verano(dia("2026-06-15")));
        assert!(r.es_verano(dia("2026-06-16")));
        assert!(r.es_verano(dia("2026-09-15")));
        assert!(!r.es_verano(dia("2026-09-16")));
        let sin = reglas(json!({"jornada_invierno": 7, "jornada_verano": 5, "tiene_verano": false}));
        assert_eq!(sin.jornada_de(dia("2026-07-01")), 7.0);
    }

    /// Saldo continuo desde permisos_desde (test_saldo_continuo_no_se_reinicia_en_enero)
    /// y sin los de un dia no laborable o de fin de semana.
    #[test]
    fn permisos_marcados_que_cuentan_para_el_saldo() {
        let r = reglas(json!({"no_laborables": {"2026-12-07": "La Constitución (traslado)"}, "permisos": {
            "2025-05-05": [{"tipo": "ap", "horas": 10}],
            "2026-01-01": [{"tipo": "ap", "horas": 0.5}],
            "2026-03-02": [{"tipo": "ap", "horas": 3}],
            "2026-04-01": [{"tipo": "ap", "horas": 2}, {"tipo": "conciliacion", "horas": 1}],
            "2026-12-07": [{"tipo": "ap", "horas": 3}],
            "2026-12-12": [{"tipo": "ap", "horas": 2}],
            "2027-01-12": [{"tipo": "ap", "horas": "4:00"}]}}));
        let desde = dia("2026-01-01");
        // el 1/1/2026 es jueves: cuenta (desde incluido); el 07/12 festivo y el 12/12 sabado, no
        assert_eq!(r.permiso_usadas_local("ap", desde), 9.5);
        assert_eq!(r.permiso_usadas_local("conciliacion", desde), 1.0);
        assert_eq!(r.permiso_usadas_local("ap", dia("2026-03-02")), 9.0);
        assert_eq!(r.permiso_usadas_local("ap", dia("2026-03-03")), 6.0);
        assert_eq!(r.permisos_desde(dia("2026-05-01")), desde);
    }

    #[test]
    fn concesiones_con_el_modelo_viejo_de_cupo() {
        assert_eq!(concesiones_de(&json!({"cupo": "10:30", "fecha_limite": "2027-01-07"})),
                   vec![Concesion { horas: 10.5, fecha_limite: "2027-01-07".into() }]);
        assert!(concesiones_de(&json!({"cupo": 0})).is_empty());
        assert_eq!(concesiones_de(&json!({"concesiones": [{"horas": 56}, {"horas": "0"}, {"horas": "14:00", "fecha_limite": "2027-03-31"}]})),
                   vec![Concesion { horas: 56.0, fecha_limite: String::new() }, Concesion { horas: 14.0, fecha_limite: "2027-03-31".into() }]);
        let r = reglas(json!({"permisos_tipos": [{"id": "sm", "nombre": "SM", "concesiones": [{"horas": 56}, {"horas": 14}]}]}));
        assert_eq!(r.tipos[0].cupo(), 70.0);
    }

    #[test]
    fn vacaciones_y_teletrabajo_de_la_semana() {
        let r = reglas(json!({"no_laborables": {"2026-08-03": "vacaciones", "2026-08-04": "Vacaciones ", "2026-08-08": "vacaciones",
                                                "2026-08-05": "festivo", "2025-12-30": "vacaciones"},
                              "teletrabajo": ["2026-11-10", "2026-11-12", "2026-11-14"]}));
        assert_eq!(r.vacaciones_usadas(2026), 2);   // el sabado y el festivo no cuentan
        assert_eq!(r.vacaciones_usadas(2025), 1);
        assert_eq!(r.teletrabajo_en_semana(dia("2026-11-09")), 2);
    }

    /// Paridad con la app de Python sobre datos de verdad (no va en el repo):
    /// FICHACSIRC_PARIDAD=entrada.json cargo test paridad -- --ignored
    /// entrada: {config, hoy, dias: [{iso, apuntes|null}]}; escribe
    /// <entrada>.rust.json con lo que pinta cada tarjeta, para compararlo con
    /// estado_dia de registrar_web.py (tests/paridad_rust.py).
    #[test]
    #[ignore]
    fn paridad() {
        let Ok(ruta) = std::env::var("FICHACSIRC_PARIDAD") else { return };
        let entrada: Value = serde_json::from_str(&std::fs::read_to_string(&ruta).unwrap()).unwrap();
        let r = Reglas::desde(&Cfg(entrada["config"].as_object().unwrap().clone()));
        let acts = r.actividades_de_permiso();
        let hoy = dia(entrada["hoy"].as_str().unwrap());
        let salida: Vec<Value> = entrada["dias"].as_array().unwrap().iter().map(|d| {
            let aps: Option<Vec<Apunte>> = d["apuntes"].as_array().map(|a| a.iter().map(|x| Apunte {
                id: x["id"].to_string().trim_matches('"').to_string(),
                wp_id: x["wp_id"].as_str().unwrap_or("").to_string(),
                horas: x["horas"].as_f64().unwrap(),
                wp_titulo: x["wp_titulo"].as_str().unwrap_or("").to_string(),
                comentario: x["comentario"].as_str().unwrap_or("").to_string(),
                actividad: x["actividad"].as_str().unwrap_or("").to_string(),
                fecha: String::new(),
                destino: String::new(),
            }).collect());
            r.estado_dia(dia(d["iso"].as_str().unwrap()), aps.as_deref(), hoy, &acts)
        }).collect();
        // (la franja la compara resumen::tests::paridad_franja)
        std::fs::write(format!("{ruta}.rust.json"), serde_json::to_string_pretty(&salida).unwrap()).unwrap();
    }
}
