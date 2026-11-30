//! Fase 5a: el asistente de configuracion (configurar.html) y "He olvidado el
//! PIN". Port de cfg_* y pin_olvidado de registrar_web.py: guarda SOBRE la
//! config existente (nunca borra festivos, permisos, plantillas...).

use crate::api::{candado, Estado, VERSION};
use crate::config::{self, Cfg};
use crate::copias;
use crate::openproject::{Cliente, ErrorOp};
use crate::pin;
use crate::reglas::parsear_horas;
use base64::Engine;
use chrono::{Duration, Local};
use serde_json::{json, Map, Value};

const LOGO_UGR: &[u8] = include_bytes!("../../logo_ugr.png");
const ACTIVIDADES: [&str; 5] = ["actuacion tecnica", "correctivo", "formacion", "gestion/planificacion", "soporte"];

fn texto(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

/// 7 -> "7", 6.5 -> "6,5"
fn fmt_num(v: f64) -> String {
    if v.fract() == 0.0 { format!("{}", v as i64) } else { format!("{v}").replace('.', ",") }
}

/// "6,5" o "7" -> jornada valida (0, 24]
fn num_jornada(v: &Value) -> Option<f64> {
    parsear_horas(&texto(v)).filter(|h| *h > 0.0 && *h <= 24.0)
}

/// "16/06" -> [6, 16] (mes, dia)
fn fecha_a_lista(v: &Value) -> Option<[u32; 2]> {
    let t = texto(v).replace('-', "/");
    let mut p = t.split('/');
    let d: u32 = p.next()?.trim().parse().ok()?;
    let m: u32 = p.next()?.trim().parse().ok()?;
    ((1..=12).contains(&m) && (1..=31).contains(&d)).then_some([m, d])
}

fn lista_a_fecha(v: Option<&Value>, defecto: &str) -> String {
    match v.and_then(Value::as_array) {
        Some(a) if a.len() >= 2 => match (a[0].as_u64(), a[1].as_u64()) {
            (Some(m), Some(d)) => format!("{d:02}/{m:02}"),
            _ => defecto.into(),
        },
        _ => defecto.into(),
    }
}

/// Error de conexion -> frase para el usuario.
fn motivo(e: &ErrorOp) -> String {
    match e {
        ErrorOp::Http(401) => "La API key no es válida o ha caducado (401). Genera otra en ProyectosTic.".into(),
        ErrorOp::Http(403) => "Sin permiso (403).".into(),
        ErrorOp::Red(_) => "No se pudo conectar. Revisa la URL y tu red (o la VPN).".into(),
        otro => format!("No se pudo conectar: {}", otro.to_string().chars().take(160).collect::<String>()),
    }
}

fn url_limpia(url: &Value) -> String {
    texto(url).trim().trim_end_matches('/').to_string()
}

/// La API key escrita, o la guardada si el campo se dejo vacio. La guardada
/// solo vale para SU servidor: con otra URL no se manda a ningun sitio.
fn clave(cfg: &Cfg, url: &str, escrita: &Value) -> String {
    let k = texto(escrita).trim().to_string();
    let mismo_servidor = cfg.texto("base_url").trim().trim_end_matches('/').eq_ignore_ascii_case(url);
    if k.is_empty() && mismo_servidor { cfg.texto("api_key") } else { k }
}

/// La API key viaja en cada peticion: solo por https (http, solo en este equipo).
fn url_segura(url: &str) -> bool {
    let u = url.to_ascii_lowercase();
    u.starts_with("https://") || ["http://localhost", "http://127.0.0.1"].iter()
        .any(|p| u.strip_prefix(p).is_some_and(|r| r.is_empty() || r.starts_with(['/', ':'])))
}

const URL_NO_SEGURA: &str = "La URL tiene que empezar por https:// (la API key no puede viajar sin cifrar).";

fn cliente(cfg: &Cfg, url: &Value, key: &Value) -> Result<Cliente, String> {
    let url = url_limpia(url);
    if url.is_empty() {
        return Err("Escribe la URL y la API key.".into());
    }
    if !url_segura(&url) {
        return Err(URL_NO_SEGURA.into());
    }
    let key = clave(cfg, &url, key);
    if key.is_empty() && !cfg.texto("api_key").is_empty() {
        return Err("Has cambiado la URL: escribe también la API key de ese servidor.".into());
    }
    let mut m = Map::new();
    m.insert("base_url".into(), json!(url));
    m.insert("api_key".into(), json!(key));
    Cliente::desde(&Cfg(m)).map_err(|_| "Escribe la URL y la API key.".to_string())
}

pub fn cfg_cargar(e: &Estado, cfg: &Cfg, hay_config: bool) -> Value {
    let favoritos: Vec<Value> = cfg.lista("favoritos").iter().filter_map(|f| {
        let id = f["id"].as_i64().or_else(|| texto(&f["id"]).parse().ok())?;
        Some(json!({"id": id, "nombre": f["nombre"].as_str().unwrap_or("")}))
    }).collect();
    let ruta = config::ruta_config();
    let tema = { let t = cfg.texto("tema"); if ["sistema", "claro", "oscuro"].contains(&t.as_str()) { t } else { "sistema".to_string() } };
    let url = { let u = cfg.texto("base_url"); if u.is_empty() { "https://proyectostic.ugr.es".to_string() } else { u } };
    let actividad = [cfg.texto("actividad_defecto"), cfg.texto("actividad")].into_iter().find(|s| !s.is_empty()).unwrap_or("soporte".into());
    let mut r = json!({
        "primera_vez": !hay_config || *candado(&e.de_cero),
        "ruta_config": ruta.parent().map(|p| p.display().to_string()).unwrap_or_default(),
        "tema": tema,
        "hay_pin": cfg.0.contains_key("pin"),
        "aviso": "",
        "experimento": false,
        "aviso_soportado": cfg!(windows),
        "logo": format!("data:image/png;base64,{}", base64::engine::general_purpose::STANDARD.encode(LOGO_UGR)),
        "url": url,
        "hay_key": !cfg.texto("api_key").is_empty(),
        "actividad": actividad,
        "actividades": ACTIVIDADES,
        "favoritos": favoritos,
    });
    if let (Some(m), Value::Object(j)) = (r.as_object_mut(), jornada_cargar(cfg, !hay_config)) {
        m.extend(j);
    }
    r
}

/// La jornada tal como la ensenan el asistente y Herramientas > Jornada: las
/// horas OFICIALES de cada temporada (lo fichado mas su desayuno), lo que vale
/// un dia de permiso en cada una y la regla del permiso por horas. 'nueva':
/// sin config, el dia de permiso de verano propone la jornada de verano; con
/// una config de antes, vale lo mismo que en invierno (como hasta ahora).
pub fn jornada_cargar(cfg: &Cfg, nueva: bool) -> Value {
    let r = |v: f64| crate::reglas::redondear(v, 2);
    let des = cfg.horas("desayuno").unwrap_or(0.0);
    let jornada = cfg.horas("jornada_invierno").unwrap_or(7.0);
    let des_ver = cfg.horas("desayuno_verano").unwrap_or(0.0);
    let verano = r(cfg.horas("jornada_verano").unwrap_or(5.0) + des_ver);
    let dia = cfg.horas("horas_dia_permiso").filter(|h| *h > 0.0).unwrap_or_else(|| r(jornada + des));
    let dia_ver = cfg.horas("horas_dia_permiso_verano").filter(|h| *h > 0.0)
        .unwrap_or(if nueva { verano } else { dia });
    json!({
        "jornada_ampliada": true,
        "jornada": fmt_num(r(jornada + des)),
        "desayuno_si": des > 0.0,
        "desayuno": fmt_num(if des > 0.0 { des } else { 0.5 }),
        "verano_si": cfg.get("tiene_verano").map(|v| v.as_bool().unwrap_or(true)).unwrap_or(true),
        "verano": fmt_num(verano),
        "desayuno_ver_si": des_ver > 0.0,
        "desayuno_ver": fmt_num(if des_ver > 0.0 { des_ver } else { 0.5 }),
        "verano_inicio": lista_a_fecha(cfg.get("verano_inicio"), "16/06"),
        "verano_fin": lista_a_fecha(cfg.get("verano_fin"), "15/09"),
        "permiso_dia": fmt_num(dia),
        "permiso_dia_ver": fmt_num(dia_ver),
        "permiso_parcial": if cfg.texto("permiso_parcial") == "oficial" { "oficial" } else { "fichada" },
    })
}

/// La jornada que llega del formulario, ya comprobada.
struct Jornada {
    oficial: f64,
    des: f64,
    verano_si: bool,
    verano: Option<f64>,
    des_ver: f64,
    inicio: Option<[u32; 2]>,
    fin: Option<[u32; 2]>,
    /// None: un formulario sin estos campos (no se tocan)
    dia: Option<f64>,
    dia_ver: Option<f64>,
    parcial: Option<String>,
}

fn leer_jornada(d: &Value) -> Result<Jornada, String> {
    let marcado = |k: &str| d[k].as_bool() == Some(true);
    let r = |v: f64| crate::reglas::redondear(v, 2);
    let oficial = num_jornada(&d["jornada"]).ok_or_else(|| {
        "Las horas por día (normal) deben ser un número entre 0 y 24 (puedes usar medias horas, p. ej. 6,5).".to_string()
    })?;
    let verano_si = marcado("verano_si");
    if verano_si {
        if num_jornada(&d["verano"]).is_none() {
            return Err("Las horas por día (verano) deben ser un número entre 0 y 24.".into());
        }
        for (k, que) in [("verano_inicio", "inicio"), ("verano_fin", "fin")] {
            if fecha_a_lista(&d[k]).is_none() {
                return Err(format!("La fecha de {que} del verano no es válida. Escríbela como DD/MM (ej. 16/06)."));
            }
        }
    }
    let des = if marcado("desayuno_si") { num_jornada(&d["desayuno"]).unwrap_or(0.0) } else { 0.0 };
    if des > 0.0 && r(oficial - des) <= 0.0 {
        return Err("El desayuno no puede ser igual o mayor que la jornada.".into());
    }
    let verano = num_jornada(&d["verano"]);
    let des_ver = if verano_si && marcado("desayuno_ver_si") { num_jornada(&d["desayuno_ver"]).unwrap_or(0.0) } else { 0.0 };
    if des_ver > 0.0 && r(verano.unwrap_or(0.0) - des_ver) <= 0.0 {
        return Err("El desayuno de verano no puede ser igual o mayor que la jornada de verano.".into());
    }
    let dia_de = |k: &str, que: &str| -> Result<Option<f64>, String> {
        match d.get(k) {
            None | Some(Value::Null) => Ok(None),
            Some(v) => num_jornada(v).map(Some)
                .ok_or_else(|| format!("Lo que cuenta un día de permiso ({que}) debe ser un número entre 0 y 24.")),
        }
    };
    let dia = dia_de("permiso_dia", "normal")?;
    let dia_ver = if verano_si { dia_de("permiso_dia_ver", "verano")? } else { None };
    let parcial = d["permiso_parcial"].as_str()
        .map(|p| if p == "oficial" { "oficial".to_string() } else { "fichada".to_string() });
    Ok(Jornada { oficial, des, verano_si, verano, des_ver, inicio: fecha_a_lista(&d["verano_inicio"]),
                 fin: fecha_a_lista(&d["verano_fin"]), dia, dia_ver, parcial })
}

/// Escribe la jornada en la config (asistente y Herramientas > Jornada).
fn aplicar_jornada(c: &mut Map<String, Value>, j: &Jornada) {
    let r = |v: f64| crate::reglas::redondear(v, 2);
    c.insert("jornada_invierno".into(), json!(r(j.oficial - j.des)));
    c.insert("desayuno".into(), json!(j.des));
    // lo que vale un dia completo de permiso: la jornada OFICIAL si no se dice otra cosa
    c.insert("horas_dia_permiso".into(), json!(j.dia.unwrap_or(j.oficial)));
    c.insert("tiene_verano".into(), json!(j.verano_si));
    if let Some(v) = j.verano {
        c.insert("jornada_verano".into(), json!(r(v - j.des_ver)));
    }
    c.insert("desayuno_verano".into(), json!(j.des_ver));
    if let Some(v) = j.dia_ver {
        c.insert("horas_dia_permiso_verano".into(), json!(v));
    }
    if let Some(p) = &j.parcial {
        c.insert("permiso_parcial".into(), json!(p));
    }
    c.insert("verano_inicio".into(), json!(j.inicio.unwrap_or([6, 16])));
    c.insert("verano_fin".into(), json!(j.fin.unwrap_or([9, 15])));
}

/// Herramientas > Jornada: cambia solo la jornada (de servicio, de horario...).
pub fn jornada_guardar(e: &Estado, d: &Value) -> Value {
    let j = match leer_jornada(d) {
        Ok(j) => j,
        Err(m) => return json!({"error": m}),
    };
    if let Err(x) = config::modificar(|c| aplicar_jornada(c, &j)) {
        return json!({"error": x});
    }
    e.olvidar_lo_leido();
    json!({"ok": true})
}

pub async fn cfg_probar(cfg: &Cfg, url: &Value, key: &Value) -> Value {
    let cli = match cliente(cfg, url, key) {
        Ok(c) => c,
        Err(m) => return json!({"error": m}),
    };
    match cli.yo().await {
        Ok(me) => json!({"nombre": me["name"].as_str().unwrap_or("usuario")}),
        Err(err) => json!({"error": motivo(&err)}),
    }
}

pub async fn cfg_proyectos(cfg: &Cfg, url: &Value, key: &Value) -> Value {
    let cli = match cliente(cfg, url, key) {
        Ok(c) => c,
        Err(m) => return json!({"error": m}),
    };
    match cli.proyectos().await {
        Ok(ps) => json!({"proyectos": ps}),
        Err(err) => json!({"error": motivo(&err)}),
    }
}

pub async fn cfg_tareas(cfg: &Cfg, url: &Value, key: &Value, pid: &Value) -> Value {
    let cli = match cliente(cfg, url, key) {
        Ok(c) => c,
        Err(m) => return json!({"error": m}),
    };
    let Ok(pid) = texto(pid).parse::<i64>() else { return json!({"error": "Proyecto no válido."}) };
    match cli.tareas_proyecto(pid).await {
        Ok(ts) => json!({"tareas": ts.iter().map(|t| json!({"id": t["id"], "nombre": t["nombre"]})).collect::<Vec<_>>()}),
        Err(ErrorOp::Http(403)) => json!({"error": "No tienes permiso para ver las tareas de este proyecto. Elige otro (por ejemplo el de tus tareas habituales)."}),
        Err(err) => json!({"error": motivo(&err)}),
    }
}

pub fn cfg_validar_jornada(d: &Value) -> Value {
    let j = match leer_jornada(d) {
        Ok(j) => j,
        Err(m) => return json!({"error": m}),
    };
    let r = |v: f64| crate::reglas::redondear(v, 2);
    let cuenta = |of: f64, des: f64| if des > 0.0 {
        format!("{} h − {} h de desayuno = fichas {} h al día", fmt_num(of), fmt_num(des), fmt_num(r(of - des)))
    } else {
        format!("fichas {} h al día", fmt_num(of))
    };
    let dia = j.dia.unwrap_or(j.oficial);
    let mut texto = format!("Normal: {} (un día de permiso cuenta como {} h).", cuenta(j.oficial, j.des), fmt_num(dia));
    if let (true, Some(v)) = (j.verano_si, j.verano) {
        texto += &format!("\nVerano: {} (un día de permiso cuenta como {} h).", cuenta(v, j.des_ver),
                          fmt_num(j.dia_ver.unwrap_or(dia)));
    }
    json!({"texto": texto})
}

pub fn cfg_guardar(e: &Estado, cfg: &Cfg, d: &Value) -> Value {
    let hay_pin = pin::guardado(cfg).is_some();
    let mut pin_nuevo = None;
    if d["pin_si"].as_bool() == Some(true) && !hay_pin {
        let p = texto(&d["pin"]).trim().to_string();
        let valido = p.chars().all(|c| c.is_ascii_digit()) && (4..=8).contains(&p.len());
        if !valido || p != texto(&d["pin2"]).trim() {
            return json!({"error": "Revisa el PIN: de 4 a 8 cifras y el mismo las dos veces."});
        }
        pin_nuevo = Some(crate::ayuda::pin_nuevo(&p));
    }
    let url = url_limpia(&d["url"]);
    let key = clave(cfg, &url, &d["key"]);
    if !url.is_empty() && key.is_empty() && !cfg.texto("api_key").is_empty() {
        return json!({"error": "Has cambiado la URL: escribe también la API key de ese servidor."});
    }
    if url.is_empty() || key.is_empty() {
        return json!({"error": "Faltan la URL o la API key."});
    }
    if !url_segura(&url) {
        return json!({"error": URL_NO_SEGURA});
    }
    let jornada = match leer_jornada(d) {
        Ok(j) => j,
        Err(m) => return json!({"error": m}),
    };
    let favoritos: Vec<Value> = d["favoritos"].as_array().cloned().unwrap_or_default().iter().filter_map(|f| {
        let id = f["id"].as_i64().or_else(|| texto(&f["id"]).parse().ok())?;
        Some(json!({"id": id, "nombre": texto(&f["nombre"])}))
    }).collect();
    let cambiar = |c: &mut Map<String, Value>| {
        c.insert("base_url".into(), json!(url));
        c.insert("api_key".into(), json!(key));
        if !c.contains_key("jornada_verano") && jornada.verano.is_none() {
            c.insert("jornada_verano".into(), json!(5));
        }
        aplicar_jornada(c, &jornada);
        c.insert("actividad_defecto".into(), json!(Some(texto(&d["actividad"])).filter(|s| !s.is_empty()).unwrap_or("soporte".into())));
        c.insert("favoritos".into(), json!(favoritos));
        if let Some(p) = &pin_nuevo {
            c.insert("pin".into(), p.clone());
        } else if !hay_pin {
            c.insert("pin_sugerencia_hasta".into(), json!((Local::now().date_naive() + Duration::days(30)).to_string()));
        }
        // recien configurada: sus novedades no son "nuevas" para nadie
        c.entry("ultima_version_abierta").or_insert(json!(VERSION));
    };
    // sobre la config que haya; si estuviera ROTA (no JSON), se sustituye por
    // una completa. Si solo no se pudo leer o escribir (bloqueada por el
    // antivirus...), error y nada escrito: sustituirla perderia festivos,
    // permisos, plantillas y el PIN.
    if let Err(x) = config::modificar_o_sustituir(cambiar) {
        return json!({"error": x});
    }
    *candado(&e.de_cero) = false;
    e.olvidar_lo_leido();
    json!({"ok": true})
}

/// Sin el PIN no se puede entrar: se borra la configuracion (las horas de
/// ProyectosTIC no se tocan) y se vuelve al asistente. Las copias se
/// conservan para recuperar favoritas y plantillas, pero ya no se usan solas
/// al arrancar (traerian el PIN olvidado).
pub fn pin_olvidado(e: &Estado, cfg: &Cfg) -> Value {
    if pin::guardado(cfg).is_none() {
        return json!({"ok": true});
    }
    let ruta = config::ruta_config();
    if let Err(x) = std::fs::remove_file(&ruta) {
        if x.kind() != std::io::ErrorKind::NotFound {
            return json!({"error": format!("No se pudo borrar la configuración: {x}")});
        }
    }
    copias::marcar_de_cero(&ruta);
    e.olvidar_lo_leido();
    *candado(&e.de_cero) = true;
    e.desbloquear();
    json!({"ok": true})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jornada_con_desayuno() {
        let r = cfg_validar_jornada(&json!({"jornada": "7", "desayuno_si": true, "desayuno": "0,5"}));
        assert_eq!(r["texto"], "Normal: 7 h − 0,5 h de desayuno = fichas 6,5 h al día (un día de permiso cuenta como 7 h).");
        assert_eq!(cfg_validar_jornada(&json!({"jornada": "6,5"}))["texto"],
                   "Normal: fichas 6,5 h al día (un día de permiso cuenta como 6,5 h).");
        let v = cfg_validar_jornada(&json!({"jornada": "7", "verano_si": true, "verano": "5", "desayuno_ver_si": true,
                                            "desayuno_ver": "0,25", "verano_inicio": "16/06", "verano_fin": "15/09",
                                            "permiso_dia": "7", "permiso_dia_ver": "5"}));
        assert_eq!(v["texto"], "Normal: fichas 7 h al día (un día de permiso cuenta como 7 h).\nVerano: 5 h − 0,25 h de desayuno = fichas 4,75 h al día (un día de permiso cuenta como 5 h).");
        assert!(cfg_validar_jornada(&json!({"jornada": "7", "permiso_dia": "x"}))["error"].is_string());
        assert!(cfg_validar_jornada(&json!({"jornada": "7", "verano_si": true, "verano": "5", "desayuno_ver_si": true,
                                            "desayuno_ver": "5", "verano_inicio": "16/06", "verano_fin": "15/09"}))["error"]
            .as_str().unwrap().contains("verano"));
        assert!(cfg_validar_jornada(&json!({"jornada": "25"}))["error"].is_string());
        assert!(cfg_validar_jornada(&json!({"jornada": "7", "desayuno_si": true, "desayuno": "7"}))["error"].is_string());
        assert!(cfg_validar_jornada(&json!({"jornada": "7", "verano_si": true, "verano": "5", "verano_inicio": "32/06", "verano_fin": "15/09"}))["error"]
            .as_str().unwrap().contains("inicio"));
    }

    #[test]
    fn la_api_key_guardada_solo_va_a_su_servidor_y_por_https() {
        let cfg = Cfg(json!({"base_url": "https://proyectostic.ugr.es", "api_key": "GUARDADA"}).as_object().unwrap().clone());
        assert_eq!(clave(&cfg, "https://proyectostic.ugr.es", &json!("")), "GUARDADA");
        assert_eq!(clave(&cfg, "https://ProyectosTIC.ugr.es", &json!(" ")), "GUARDADA");
        assert_eq!(clave(&cfg, "https://otro.example", &json!("")), "");
        assert_eq!(clave(&cfg, "https://otro.example", &json!("NUEVA")), "NUEVA");
        assert!(cliente(&cfg, &json!("https://proyectostic.ugr.es/"), &json!("")).is_ok());
        assert!(cliente(&cfg, &json!("https://proyectostic.ugr.ex"), &json!("")).err().unwrap().contains("cambiado la URL"));
        assert!(cliente(&cfg, &json!("http://proyectostic.ugr.es"), &json!("")).err().unwrap().contains("https://"));
        assert!(url_segura("https://x") && url_segura("http://localhost:8080") && url_segura("http://127.0.0.1/op"));
        assert!(!url_segura("http://localhost.ejemplo.com") && !url_segura("ftp://x") && !url_segura("proyectostic.ugr.es"));
    }

    /// Lo que se escribe en la config y lo que se vuelve a leer, ida y vuelta;
    /// una config de antes (sin los campos nuevos) se ensena como hasta ahora.
    #[test]
    fn jornada_ida_y_vuelta() {
        let antes = Cfg(json!({"jornada_invierno": 6.5, "desayuno": 0.5, "jornada_verano": 5}).as_object().unwrap().clone());
        let l = jornada_cargar(&antes, false);
        assert_eq!((l["jornada"].as_str(), l["verano"].as_str()), (Some("7"), Some("5")));
        assert_eq!((l["permiso_dia"].as_str(), l["permiso_dia_ver"].as_str()), (Some("7"), Some("7")));
        assert_eq!((l["desayuno_ver_si"].as_bool(), l["permiso_parcial"].as_str()), (Some(false), Some("fichada")));
        // nueva: el dia de permiso de verano propone la jornada de verano
        assert_eq!(jornada_cargar(&Cfg(Map::new()), true)["permiso_dia_ver"], "5");

        let mut c = antes.0.clone();
        let d = json!({"jornada": "7", "desayuno_si": true, "desayuno": "0,5", "verano_si": true, "verano": "5",
                       "desayuno_ver_si": true, "desayuno_ver": "0,25", "verano_inicio": "16/06", "verano_fin": "15/09",
                       "permiso_dia": "7", "permiso_dia_ver": "5", "permiso_parcial": "oficial"});
        aplicar_jornada(&mut c, &leer_jornada(&d).unwrap());
        assert_eq!(c["jornada_invierno"], json!(6.5));
        assert_eq!(c["jornada_verano"], json!(4.75));
        assert_eq!(c["desayuno_verano"], json!(0.25));
        assert_eq!(c["horas_dia_permiso_verano"], json!(5.0));
        assert_eq!(c["permiso_parcial"], "oficial");
        let l = jornada_cargar(&Cfg(c), false);
        for k in ["jornada", "desayuno", "verano", "desayuno_ver", "permiso_dia", "permiso_dia_ver", "permiso_parcial"] {
            assert_eq!(l[k], d[k], "{k}");
        }
    }

    #[test]
    fn fechas_del_verano() {
        assert_eq!(fecha_a_lista(&json!("16/06")), Some([6, 16]));
        assert_eq!(fecha_a_lista(&json!("15-09")), Some([9, 15]));
        assert_eq!(fecha_a_lista(&json!("x")), None);
        assert_eq!(lista_a_fecha(Some(&json!([6, 16])), "?"), "16/06");
        assert_eq!(fmt_num(6.5), "6,5");
        assert_eq!(fmt_num(7.0), "7");
    }
}
