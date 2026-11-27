//! config.json: leer y guardar SIN poder perderla (lo aprendido en la 3.2.x).
//!
//! - Si el fichero existe y no se puede leer, se reintenta y, si sigue igual,
//!   error: nunca se parte de vacio para escribir encima.
//! - Leer-cambiar-escribir con un candado y temporal propio: dos guardados a
//!   la vez no se pisan.
//! - Escritura atomica (temporal + rename).

use serde_json::{Map, Value};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::Duration;

static CANDADO: Mutex<()> = Mutex::new(());
static SECUENCIA: AtomicU64 = AtomicU64::new(0);

fn home() -> PathBuf {
    PathBuf::from(std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")).unwrap_or_else(|_| ".".into()))
}

/// Donde guardan su config las apps de este usuario (la de Python usa
/// <esto>/FichaCSIRC).
pub fn carpeta_base() -> PathBuf {
    if cfg!(target_os = "windows") {
        std::env::var("APPDATA").map(PathBuf::from).unwrap_or_else(|_| home())
    } else if cfg!(target_os = "macos") {
        home().join("Library").join("Application Support")
    } else {
        std::env::var("XDG_CONFIG_HOME").map(PathBuf::from).unwrap_or_else(|_| home().join(".config"))
    }
}

/// Crea (o vacia) un fichero que solo puede leer su dueño: config, copias e
/// informes llevan la API key o las horas. En Linux y macOS, 0600 (por
/// defecto saldria legible por todos); en Windows la carpeta del usuario ya
/// es solo suya.
pub fn crear_privado(ruta: &Path) -> std::io::Result<std::fs::File> {
    let mut o = std::fs::OpenOptions::new();
    o.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.mode(0o600);
    }
    o.open(ruta)
}

/// Copia un fichero creando el destino con crear_privado (fs::copy conservaria
/// los permisos del original, 0644 si lo creo una version anterior).
pub fn copiar_privado(origen: &Path, destino: &Path) -> std::io::Result<()> {
    use std::io::Write;
    let datos = std::fs::read(origen)?;
    let resultado = (|| {
        let mut f = crear_privado(destino)?;
        f.write_all(&datos)?;
        f.sync_all()
    })();
    if resultado.is_err() {
        let _ = std::fs::remove_file(destino);
    }
    resultado
}

/// Texto de config.json. El error de fuera es de E/S (no existe o bloqueado:
/// el fichero puede estar bien); el de dentro, que no es UTF-8 (DAÑADO, p. ej.
/// guardado en ANSI con tildes desde el Bloc de notas), como en la 3.x.
fn texto_de(ruta: &Path) -> std::io::Result<Result<String, String>> {
    let bytes = std::fs::read(ruta)?;
    Ok(String::from_utf8(bytes).map_err(|_| "no está en UTF-8".to_string()))
}

/// Como create_dir_all, solo para su dueño (0700 en Linux y macOS).
pub fn crear_carpeta_privada(dir: &Path) -> std::io::Result<()> {
    let mut b = std::fs::DirBuilder::new();
    b.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        b.mode(0o700);
    }
    b.create(dir)
}

/// config.json de la version Rust. En pruebas: su propia carpeta
/// (FichaCSIRC-rust), copiada la primera vez de la de la app de verdad, para
/// no tocar los datos de nadie mientras se porta el motor.
pub fn ruta_config() -> PathBuf {
    if let Ok(r) = std::env::var("FICHACSIRC_CONFIG") {
        return PathBuf::from(r);
    }
    let destino = carpeta_base().join(crate::modo::carpeta_config()).join("config.json");
    // en produccion es la MISMA config que la 3.x: nada que copiar
    if crate::modo::PRODUCCION {
        return destino;
    }
    // solo la PRIMERA vez (sin carpeta): tras "He olvidado el PIN" no hay que
    // volver a traer la config de la app de Python (con el PIN olvidado)
    if !destino.exists() && !destino.parent().is_some_and(Path::exists) {
        let real = carpeta_base().join("FichaCSIRC").join("config.json");
        if real.exists() {
            if let Some(dir) = destino.parent() {
                let _ = crear_carpeta_privada(dir);
            }
            let _ = copiar_privado(&real, &destino);
        }
    }
    destino
}

/// Por que no se pudo leer config.json: el que escribe una config COMPLETA (el
/// asistente) puede sustituir un fichero DAÑADO, pero nunca uno que solo
/// estaba bloqueado (antivirus, el aviso diario...): ese sigue teniendo todo.
#[derive(Debug)]
struct Ilegible {
    mensaje: String,
    danado: bool,
}

fn leer_de_con_motivo(ruta: &Path) -> Result<Map<String, Value>, Ilegible> {
    let (mut ultimo, mut danado) = (String::new(), false);
    for i in 0..6 {
        match texto_de(ruta) {
            Ok(Ok(t)) => match serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')) {
                Ok(Value::Object(m)) => return Ok(m),
                Ok(_) => (ultimo, danado) = ("no es una configuración".into(), true),
                Err(e) => (ultimo, danado) = (e.to_string(), true),
            },
            Ok(Err(e)) => (ultimo, danado) = (e, true),
            Err(e) => (ultimo, danado) = (e.to_string(), false),
        }
        if i < 5 {
            std::thread::sleep(Duration::from_millis(150));
        }
    }
    Err(Ilegible {
        mensaje: format!("No se pudo leer la configuración ({ultimo}). No se ha guardado nada, para no perderla."),
        danado,
    })
}

fn leer_de(ruta: &Path) -> Result<Map<String, Value>, String> {
    leer_de_con_motivo(ruta).map_err(|e| e.mensaje)
}

/// Ninguna escritura quita la URL o la API key que habia (como
/// _sin_perder_conexion de la 3.x): "He olvidado el PIN" BORRA el fichero.
fn sin_perder_conexion(antes: &Map<String, Value>, despues: &mut Map<String, Value>) {
    for k in crate::copias::CONEXION {
        let vacia = |m: &Map<String, Value>| m.get(k).and_then(Value::as_str).is_none_or(str::is_empty);
        if vacia(despues) && !vacia(antes) {
            despues.insert(k.into(), antes[k].clone());
        }
    }
}

/// La config entera. Sin fichero: error (la version Rust aun no tiene asistente).
pub fn leer() -> Result<Cfg, String> {
    let ruta = ruta_config();
    if !ruta.exists() {
        return Err(format!(
            "No encuentro la configuración ({}). Configura primero FichaCSIRC normal: \
             esta versión en pruebas copia su configuración.",
            ruta.display()
        ));
    }
    leer_de(&ruta).map(Cfg)
}

/// Cambia varias claves (Null = quitarla) en una sola lectura-escritura.
pub fn guardar_valores(valores: Map<String, Value>) -> Result<(), String> {
    guardar_valores_en(&ruta_config(), valores)
}

fn guardar_valores_en(ruta: &Path, valores: Map<String, Value>) -> Result<(), String> {
    modificar_en(ruta, false, |cfg| {
        for (k, v) in valores {
            if v.is_null() {
                cfg.remove(&k);
            } else {
                cfg.insert(k, v);
            }
        }
    })
}

/// Leer-cambiar-escribir en un solo turno: f recibe la config entera y la
/// cambia; nadie escribe en medio. Si no se puede leer, no se escribe.
pub fn modificar<R>(f: impl FnOnce(&mut Map<String, Value>) -> R) -> Result<R, String> {
    modificar_en(&ruta_config(), false, f)
}

/// Como modificar, para quien escribe una config COMPLETA (el asistente): si
/// el fichero esta DAÑADO (no es JSON), f parte de vacio y lo sustituye (el
/// dañado se deja al lado). Si solo no se pudo leer (bloqueado), error y no
/// se escribe nada: sustituirlo perderia festivos, permisos, plantillas, PIN...
pub fn modificar_o_sustituir<R>(f: impl FnOnce(&mut Map<String, Value>) -> R) -> Result<R, String> {
    modificar_en(&ruta_config(), true, f)
}

fn modificar_en<R>(ruta: &Path, danado_vale_vacio: bool, f: impl FnOnce(&mut Map<String, Value>) -> R) -> Result<R, String> {
    let _turno = CANDADO.lock().unwrap_or_else(|e| e.into_inner());
    let antes = if ruta.exists() {
        match leer_de_con_motivo(ruta) {
            Ok(m) => m,
            Err(Ilegible { danado: true, .. }) if danado_vale_vacio => {
                // sin la copia al lado no se sustituye: se perderia lo que habia
                let sello = chrono::Local::now().format("%Y%m%d-%H%M%S");
                copiar_privado(ruta, &ruta.with_extension(format!("json.danado-{sello}"))).map_err(|e| {
                    format!("La configuración está dañada y no se pudo guardar una copia de ella ({e}). No se ha guardado nada.")
                })?;
                Map::new()
            }
            Err(e) => return Err(e.mensaje),
        }
    } else {
        // la carpeta solo la crea quien escribe una config COMPLETA (el
        // asistente); un cambio suelto sin config no debe dejar una a medias
        if danado_vale_vacio {
            if let Some(dir) = ruta.parent() {
                let _ = crear_carpeta_privada(dir);
            }
        }
        Map::new()
    };
    let mut cfg = antes.clone();
    let r = f(&mut cfg);
    sin_perder_conexion(&antes, &mut cfg);
    escribir(ruta, &cfg)?;
    Ok(r)
}

fn escribir(ruta: &Path, cfg: &Map<String, Value>) -> Result<(), String> {
    let n = SECUENCIA.fetch_add(1, Ordering::SeqCst);
    let tmp = ruta.with_extension(format!("json.{}-{n}.tmp", std::process::id()));
    let texto = serde_json::to_string_pretty(cfg).map_err(|e| e.to_string())?;
    let resultado = (|| -> std::io::Result<()> {
        use std::io::Write;
        let mut f = crear_privado(&tmp)?;
        f.write_all(texto.as_bytes())?;
        f.sync_all()?;
        drop(f);
        let mut intento = 0;
        loop {
            match std::fs::rename(&tmp, ruta) {
                Ok(()) => {
                    // copia de seguridad si cambio algo que importa (nunca impide guardar)
                    let _ = crate::copias::quizas_copiar(ruta, cfg);
                    return Ok(());
                }
                // Windows: otro proceso (antivirus, el aviso) lo tiene abierto un instante
                Err(e) if intento < 3 && e.kind() == std::io::ErrorKind::PermissionDenied => {
                    intento += 1;
                    std::thread::sleep(Duration::from_millis(200));
                }
                Err(e) => return Err(e),
            }
        }
    })();
    if resultado.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    resultado.map_err(|e| format!("No se pudo guardar la configuración: {e}"))
}

/// Al arrancar: si config.json se ha quedado sin URL o API key (o roto) y hay
/// una copia que si las tiene, se rehace desde ella; lo que haya en el fichero
/// actual manda (es mas nuevo) y el fichero tal como estaba se deja al lado.
/// Devuelve el nombre de la copia usada.
pub fn recuperar_si_hace_falta() -> Option<String> {
    recuperar_en(&ruta_config())
}

fn recuperar_en(ruta: &Path) -> Option<String> {
    let ruta = ruta.to_path_buf();
    let _turno = CANDADO.lock().unwrap_or_else(|e| e.into_inner());
    let texto = texto_de(&ruta).ok()?; // sin fichero o bloqueado: nada
    let actual = match texto.map(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}'))) {
        Ok(Ok(Value::Object(m))) => Some(m),
        _ => None, // roto (o no es UTF-8)
    };
    if actual.as_ref().is_some_and(crate::copias::completa) {
        return None;
    }
    let (nombre, mut nueva) = crate::copias::ultima_completa(&ruta)?;
    let motivo = if actual.is_some() { "incompleto" } else { "danado" };
    for (k, v) in actual.unwrap_or_default() {
        let vacio = v.is_null() || v.as_str() == Some("");
        if !(vacio && crate::copias::CONEXION.contains(&k.as_str())) {
            nueva.insert(k, v);
        }
    }
    let sello = chrono::Local::now().format("%Y%m%d-%H%M%S");
    // sin la copia al lado no se rehace: se perderia el fichero tal como estaba
    copiar_privado(&ruta, &ruta.with_extension(format!("json.{motivo}-{sello}"))).ok()?;
    escribir(&ruta, &nueva).ok()?;
    Some(nombre)
}

/// La config leida, con ayudas para sacar valores.
pub struct Cfg(pub Map<String, Value>);

impl Cfg {
    pub fn get(&self, k: &str) -> Option<&Value> {
        self.0.get(k).filter(|v| !v.is_null())
    }
    pub fn texto(&self, k: &str) -> String {
        match self.get(k) {
            Some(Value::String(s)) => s.clone(),
            Some(Value::Number(n)) => n.to_string(),
            _ => String::new(),
        }
    }
    pub fn horas(&self, k: &str) -> Option<f64> {
        self.get(k).and_then(crate::reglas::horas_de_valor)
    }
    pub fn objeto(&self, k: &str) -> Map<String, Value> {
        match self.get(k) {
            Some(Value::Object(m)) => m.clone(),
            _ => Map::new(),
        }
    }
    pub fn lista(&self, k: &str) -> Vec<Value> {
        match self.get(k) {
            Some(Value::Array(a)) => a.clone(),
            _ => Vec::new(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn con_config(nombre: &str, contenido: Option<&str>) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("fichacsirc-rs-{nombre}-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let ruta = dir.join("config.json");
        let _ = std::fs::remove_file(&ruta);
        if let Some(c) = contenido {
            std::fs::write(&ruta, c).unwrap();
        }
        ruta
    }

    #[test]
    fn un_fichero_roto_no_se_lee_como_vacio() {
        let ruta = con_config("roto", Some("{\"base_url\": \"https://op.te"));
        assert!(leer_de(&ruta).is_err());
    }

    #[test]
    fn escribir_y_leer() {
        let ruta = con_config("ok", None);
        let mut m = Map::new();
        m.insert("api_key".into(), Value::String("k".into()));
        escribir(&ruta, &m).unwrap();
        assert_eq!(leer_de(&ruta).unwrap().get("api_key").unwrap(), "k");
    }

    /// Una carpeta vacia para cada prueba (con su copias/).
    fn carpeta_limpia(nombre: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("fichacsirc-rs-cfg-{nombre}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir.join("config.json")
    }

    fn mapa(v: Value) -> Map<String, Value> {
        v.as_object().unwrap().clone()
    }

    fn al_lado(ruta: &Path, prefijo: &str) -> usize {
        std::fs::read_dir(ruta.parent().unwrap()).unwrap().filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().starts_with(prefijo)).count()
    }

    const BUENA: &str = r#"{"base_url": "https://op", "api_key": "K", "plantillas": [1], "pin": {"hash": "h"}}"#;

    #[test]
    fn guardar_con_el_fichero_roto_no_lo_pisa() {
        let ruta = carpeta_limpia("roto-guardar");
        std::fs::write(&ruta, "{\"base_url\": \"https://op.te").unwrap();
        assert!(guardar_valores_en(&ruta, mapa(serde_json::json!({"zoom": 1}))).is_err());
        assert_eq!(std::fs::read_to_string(&ruta).unwrap(), "{\"base_url\": \"https://op.te");
        // tampoco modificar a secas
        assert!(modificar_en(&ruta, false, |c| { c.insert("x".into(), Value::Bool(true)); }).is_err());
        assert_eq!(std::fs::read_to_string(&ruta).unwrap(), "{\"base_url\": \"https://op.te");
    }

    #[test]
    fn el_asistente_sustituye_un_fichero_roto_y_lo_deja_al_lado() {
        let ruta = carpeta_limpia("roto-asistente");
        std::fs::write(&ruta, "{\"base_url\": \"https://op.te").unwrap();
        modificar_en(&ruta, true, |c| { c.insert("base_url".into(), "https://op".into()); }).unwrap();
        assert_eq!(leer_de(&ruta).unwrap()["base_url"], "https://op");
        assert_eq!(al_lado(&ruta, "config.json.danado-"), 1);
    }

    /// Guardado en ANSI con el Bloc de notas (é = 0xE9): dañado, no bloqueado.
    const ANSI: &[u8] = b"{\"base_url\": \"https://op\", \"nombre\": \"Jos\xe9\"}";

    #[test]
    fn un_fichero_que_no_es_utf8_cuenta_como_danado() {
        let ruta = carpeta_limpia("ansi");
        std::fs::write(&ruta, ANSI).unwrap();
        assert!(leer_de_con_motivo(&ruta).unwrap_err().danado);
        // guardar a secas no lo pisa...
        assert!(guardar_valores_en(&ruta, mapa(serde_json::json!({"zoom": 1}))).is_err());
        assert_eq!(std::fs::read(&ruta).unwrap(), ANSI);
        // ...pero el asistente lo sustituye y deja el original al lado, tal cual
        modificar_en(&ruta, true, |c| { c.insert("base_url".into(), "https://op".into()); }).unwrap();
        assert_eq!(leer_de(&ruta).unwrap()["base_url"], "https://op");
        let danado = std::fs::read_dir(ruta.parent().unwrap()).unwrap().filter_map(|e| e.ok())
            .find(|e| e.file_name().to_string_lossy().starts_with("config.json.danado-")).unwrap().path();
        assert_eq!(std::fs::read(&danado).unwrap(), ANSI);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(std::fs::metadata(&danado).unwrap().permissions().mode() & 0o777, 0o600);
        }
    }

    #[test]
    fn un_fichero_que_no_es_utf8_se_recupera_de_la_copia() {
        let ruta = carpeta_limpia("ansi-recuperar");
        escribir(&ruta, &mapa(serde_json::from_str(BUENA).unwrap())).unwrap(); // deja su copia
        std::fs::write(&ruta, ANSI).unwrap();
        assert!(recuperar_en(&ruta).is_some());
        assert_eq!(leer_de(&ruta).unwrap()["api_key"], "K");
        assert_eq!(al_lado(&ruta, "config.json.danado-"), 1);
    }

    #[test]
    fn copiar_privado_no_deja_nada_si_falla() {
        let ruta = carpeta_limpia("copiar-falla");
        std::fs::write(&ruta, BUENA).unwrap();
        // el destino es una carpeta que no existe: falla y lo dice
        let destino = ruta.parent().unwrap().join("no-existe").join("x.json");
        assert!(copiar_privado(&ruta, &destino).is_err());
        assert!(!destino.exists());
        let bien = ruta.with_extension("copia");
        copiar_privado(&ruta, &bien).unwrap();
        assert_eq!(std::fs::read_to_string(&bien).unwrap(), BUENA);
    }

    #[cfg(windows)]
    #[test]
    fn el_asistente_no_sustituye_un_fichero_bloqueado() {
        use std::os::windows::fs::OpenOptionsExt;
        let ruta = carpeta_limpia("bloqueado");
        std::fs::write(&ruta, BUENA).unwrap();
        // abierto por otro sin dejar compartirlo (antivirus, copia de seguridad...)
        let candado = std::fs::OpenOptions::new().read(true).share_mode(0).open(&ruta).unwrap();
        let r = modificar_en(&ruta, true, |c| { c.clear(); c.insert("base_url".into(), "https://op".into()); });
        drop(candado);
        assert!(r.is_err());
        let cfg = leer_de(&ruta).unwrap();
        assert_eq!((cfg["plantillas"].clone(), cfg["pin"].clone()), (serde_json::json!([1]), serde_json::json!({"hash": "h"})));
        assert_eq!(al_lado(&ruta, "config.json.danado-"), 0);
    }

    #[test]
    fn ninguna_escritura_quita_la_conexion() {
        let ruta = carpeta_limpia("conexion");
        std::fs::write(&ruta, BUENA).unwrap();
        modificar_en(&ruta, false, |c| { c.remove("api_key"); c.insert("base_url".into(), "".into()); }).unwrap();
        guardar_valores_en(&ruta, mapa(serde_json::json!({"api_key": null}))).unwrap();
        let cfg = leer_de(&ruta).unwrap();
        assert_eq!((cfg["base_url"].as_str(), cfg["api_key"].as_str()), (Some("https://op"), Some("K")));
        // cambiarlas si se puede
        guardar_valores_en(&ruta, mapa(serde_json::json!({"api_key": "NUEVA"}))).unwrap();
        assert_eq!(leer_de(&ruta).unwrap()["api_key"], "NUEVA");
    }

    #[test]
    fn se_recupera_de_la_ultima_copia_completa() {
        let ruta = carpeta_limpia("recuperar");
        escribir(&ruta, &mapa(serde_json::from_str(BUENA).unwrap())).unwrap(); // deja su copia
        // el caso real de la 3.2.0: se quedo solo con los dias marcados
        std::fs::write(&ruta, r#"{"no_laborables": {"2026-11-20": "Fiesta"}}"#).unwrap();
        assert!(recuperar_en(&ruta).is_some());
        let cfg = leer_de(&ruta).unwrap();
        assert_eq!(cfg["api_key"], "K");
        assert_eq!(cfg["pin"], serde_json::json!({"hash": "h"}));
        assert_eq!(cfg["no_laborables"]["2026-11-20"], "Fiesta"); // lo del fichero actual manda
        assert_eq!(al_lado(&ruta, "config.json.incompleto-"), 1);
        // ya completa: nada que hacer
        assert!(recuperar_en(&ruta).is_none());
    }

    #[test]
    fn sin_copia_buena_no_se_toca_nada() {
        let ruta = carpeta_limpia("sin-copia");
        std::fs::write(&ruta, "{roto").unwrap();
        assert!(recuperar_en(&ruta).is_none());
        assert_eq!(std::fs::read_to_string(&ruta).unwrap(), "{roto");
    }

    #[test]
    fn config_y_copias_solo_para_su_dueno() {
        let ruta = carpeta_limpia("privada");
        escribir(&ruta, &mapa(serde_json::from_str(BUENA).unwrap())).unwrap();
        let copia = std::fs::read_dir(crate::copias::carpeta(&ruta)).unwrap().filter_map(|e| e.ok())
            .find(|e| e.file_name().to_string_lossy().starts_with("config-")).unwrap().path();
        // crear_privado vacia lo que hubiera
        std::fs::write(ruta.with_extension("x"), "mucho texto").unwrap();
        drop(crear_privado(&ruta.with_extension("x")).unwrap());
        assert_eq!(std::fs::read_to_string(ruta.with_extension("x")).unwrap(), "");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let modo = |p: &Path| std::fs::metadata(p).unwrap().permissions().mode() & 0o777;
            assert_eq!((modo(&ruta), modo(&copia)), (0o600, 0o600));
            let dir = ruta.parent().unwrap().join("nueva").join("sub");
            crear_carpeta_privada(&dir).unwrap();
            assert_eq!(modo(&dir), 0o700);
        }
        assert!(copia.exists());
    }

    #[test]
    fn tres_hilos_guardando_a_la_vez_no_se_pisan() {
        let ruta = carpeta_limpia("hilos");
        std::fs::write(&ruta, BUENA).unwrap();
        let hilos: Vec<_> = (0..3).map(|h| {
            let ruta = ruta.clone();
            std::thread::spawn(move || {
                for i in 0..15 {
                    guardar_valores_en(&ruta, mapa(serde_json::json!({format!("h{h}-{i}"): i}))).unwrap();
                }
            })
        }).collect();
        for h in hilos {
            h.join().unwrap();
        }
        let cfg = leer_de(&ruta).unwrap();
        assert!((0..3).all(|h| (0..15).all(|i| cfg.contains_key(&format!("h{h}-{i}")))));
        assert_eq!(cfg["plantillas"], serde_json::json!([1]));
    }
}
