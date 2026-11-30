//! Fase 5b/5c: actualizaciones, aviso diario de fichaje (tarea programada +
//! ventanita aviso.html) y bandeja del sistema con inicio con Windows.
//!
//! En pruebas, la tarea programada y el inicio con Windows llevan nombres
//! PROPIOS ("FichaCSIRC-Rust-..."): no tocan los de la app de Python.

use crate::api::{candado, Estado, VERSION};
use crate::config::{self, Cfg};
use crate::openproject::Cliente;
use crate::reglas::{fmt_horas, Apunte, Reglas, DIAS_ES};
use crate::modo;
use crate::resumen;
use chrono::{Datelike, Duration, Local, NaiveDate, NaiveDateTime};
use serde_json::{json, Map, Value};
use tauri::{AppHandle, Manager};
use tauri_plugin_opener::OpenerExt;

const GITHUB_REPO: &str = "enriquegrx/UGR-FichaCSIRC";
const HORAS_ENTRE_CHEQUEOS: i64 = 4;

const CLAVE_RUN: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
pub const AVISO_MINUTOS: u64 = 10;
/// Hora que se propone al activar el aviso diario: a las 14:00 pilla en el
/// puesto; a las 16:00 (la de antes) mucha gente ya habia apagado el equipo.
pub const HORA_POR_DEFECTO: &str = "14:00";

/// Un programa del sistema sin abrir una consola negra.
fn ejecutar(programa: &str, args: &[&str]) -> std::io::Result<std::process::Output> {
    let mut c = std::process::Command::new(programa);
    c.args(args);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    c.output()
}

fn exe() -> String {
    std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_default()
}

// ---------------------------------------------------------------- actualizaciones

/// (mayor, menor, parche, definitiva). Una version de pruebas ("-rc.1",
/// "-alpha.1") es ANTERIOR a la definitiva del mismo numero: quien tenga la
/// 4.0.0-rc.1 tiene que ver la 4.0.0 como nueva.
fn version_tupla(s: &str) -> Option<(u64, u64, u64, bool)> {
    let limpia = s.trim().trim_start_matches('v');
    let (numeros, definitiva) = match limpia.split_once('-') {
        Some((n, _)) => (n, false),
        None => (limpia, true),
    };
    let num: Vec<u64> = numeros.split('.').map(|p| p.parse().ok()).collect::<Option<_>>()?;
    (num.len() == 3).then(|| (num[0], num[1], num[2], definitiva))
}

pub async fn comprobar_actualizacion(e: &Estado, cfg: &Cfg, forzar: bool) -> Value {
    if !forzar {
        let ultimo = NaiveDateTime::parse_from_str(&cfg.texto("ultimo_chequeo_update_ts"), "%Y-%m-%dT%H:%M:%S").ok();
        if ultimo.is_some_and(|u| Local::now().naive_local() - u < Duration::hours(HORAS_ENTRE_CHEQUEOS)) {
            return json!({"al_dia": true, "version": VERSION});
        }
    }
    let http = reqwest::Client::builder().timeout(std::time::Duration::from_secs(10)).user_agent("FichaCSIRC").build();
    let r = match http {
        Ok(h) => h.get(format!("https://api.github.com/repos/{GITHUB_REPO}/releases/latest")).send().await,
        Err(_) => return json!({"error": "No se pudo comprobar."}),
    };
    let datos: Value = match r {
        Ok(resp) if resp.status().is_success() => match resp.json().await {
            Ok(d) => d,
            Err(_) => return json!({"error": "La respuesta de GitHub no era válida."}),
        },
        Ok(resp) => return json!({"error": format!("GitHub respondió {}.", resp.status().as_u16())}),
        Err(_) => return json!({"error": "No se pudo conectar con GitHub. Comprueba tu red o la VPN."}),
    };
    let mut m = Map::new();
    m.insert("ultimo_chequeo_update_ts".into(), json!(Local::now().format("%Y-%m-%dT%H:%M:%S").to_string()));
    let _ = config::guardar_valores(m);
    let tag = datos["tag_name"].as_str().unwrap_or("");
    match (version_tupla(tag), version_tupla(VERSION)) {
        (Some(nueva), Some(actual)) if nueva > actual => {
            // solo paginas e instaladores de las releases de la app (como la 3.x)
            *candado(&e.pagina_actualizacion) = datos["html_url"].as_str().filter(|u| es_pagina_de_la_app(u)).map(String::from);
            // en produccion (Windows), el instalador de la release; en pruebas, la pagina
            let instalador = datos["assets"].as_array().and_then(|a| a.iter()
                .find(|x| x["name"].as_str() == Some(modo::INSTALADOR_WINDOWS))
                .and_then(|x| x["browser_download_url"].as_str().map(String::from)))
                .filter(|u| es_instalador_de_la_app(u))
                .filter(|_| modo::PRODUCCION && cfg!(windows));
            let puede = instalador.is_some();
            *candado(&e.instalador) = instalador.map(|u| (tag.trim_start_matches('v').to_string(), u));
            json!({"version": tag.trim_start_matches('v'), "actual": VERSION, "puede_instalar": puede,
                   "experimento": !modo::PRODUCCION, "mac": cfg!(target_os = "macos")})
        }
        _ => json!({"al_dia": true, "version": VERSION}),
    }
}

/// Una pagina de las releases de la app en GitHub (nada de otros sitios ni
/// esquemas: se abre con el programa que el sistema tenga para ella).
fn es_pagina_de_la_app(url: &str) -> bool {
    tramos_en_el_repo(url).is_some_and(|t| t.len() >= 3 && t[2] == "releases")
}

/// El instalador de una release de la app en GitHub.
fn es_instalador_de_la_app(url: &str) -> bool {
    tramos_en_el_repo(url).is_some_and(|t| {
        t.len() == 6 && t[2] == "releases" && t[3] == "download" && !t[4].is_empty() && t[5] == modo::INSTALADOR_WINDOWS
    })
}

/// Los tramos de la ruta de 'url' si es https://github.com/<GITHUB_REPO>/...
/// (sin mirar mayusculas en el usuario y el repositorio: en GitHub da igual).
/// Se mira la URL YA INTERPRETADA, como la abren el navegador y reqwest: asi
/// un '..' (tambien escrito %2e%2e) o una '\' no la sacan del repositorio.
/// Sin usuario, puerto, consulta, fragmento ni '%' en la ruta.
fn tramos_en_el_repo(url: &str) -> Option<Vec<String>> {
    let u = tauri::Url::parse(url).ok()?;
    let limpia = u.scheme() == "https" && u.host_str() == Some("github.com") && u.port().is_none()
        && u.username().is_empty() && u.password().is_none() && u.query().is_none() && u.fragment().is_none()
        && !u.path().contains('%');
    if !limpia {
        return None;
    }
    let tramos: Vec<String> = u.path_segments()?.map(String::from).collect();
    let (dueno, repo) = GITHUB_REPO.split_once('/')?;
    (tramos.len() >= 2 && tramos[0].eq_ignore_ascii_case(dueno) && tramos[1].eq_ignore_ascii_case(repo)
        && tramos.iter().all(|t| !t.is_empty() && t != "." && t != ".."))
        .then_some(tramos)
}

/// Argumentos del instalador al actualizar desde la app. /UPDATE: el
/// instalador de Tauri no desinstala antes la version anterior (con ella se
/// iria el valor de "Iniciar con Windows") y conserva los accesos.
pub const ARGS_INSTALADOR: [&str; 1] = ["/UPDATE"];

/// Descarga el instalador de la version nueva y lo lanza. La app sigue
/// abierta: el instalador la cierra al instalar (si se cancela, sigue ahi).
pub async fn instalar_actualizacion(e: &Estado) -> Value {
    let Some((version, url)) = candado(&e.instalador).clone() else {
        return json!({"error": "No hay ninguna actualización preparada.", "pagina": true});
    };
    if !es_instalador_de_la_app(&url) {
        return json!({"error": "El instalador no viene de las versiones de FichaCSIRC en GitHub.", "pagina": true});
    }
    let ruta = std::env::temp_dir().join(format!("FichaCSIRC-Instalador-{version}.exe"));
    let descarga = async {
        // sin limite, una conexion colgada a media descarga no acabaria nunca
        let http = reqwest::Client::builder().user_agent("FichaCSIRC")
            .connect_timeout(std::time::Duration::from_secs(15))
            .timeout(std::time::Duration::from_secs(600))
            .build().map_err(|x| x.to_string())?;
        let r = http.get(&url).send().await.map_err(|x| x.to_string())?;
        if !r.status().is_success() {
            return Err(format!("respuesta {}", r.status().as_u16()));
        }
        let bytes = r.bytes().await.map_err(|x| x.to_string())?;
        std::fs::write(&ruta, &bytes).map_err(|x| x.to_string())
    };
    if let Err(x) = descarga.await {
        return json!({"error": format!("No se pudo descargar el instalador: {x}"), "pagina": true});
    }
    match std::process::Command::new(&ruta).args(ARGS_INSTALADOR).spawn() {
        Ok(_) => json!({"ok": true, "mac": false}),
        Err(x) => json!({"error": format!("No se pudo abrir el instalador: {x}"), "pagina": true}),
    }
}

pub fn abrir_pagina_actualizacion(e: &Estado, app: &AppHandle) -> Value {
    let url = candado(&e.pagina_actualizacion).clone().filter(|u| es_pagina_de_la_app(u))
        .unwrap_or_else(|| format!("https://github.com/{GITHUB_REPO}/releases/latest"));
    let _ = app.opener().open_url(url, None::<&str>);
    json!({"ok": true})
}

// ---------------------------------------------------------------- aviso diario

/// Salida de `schtasks /xml`: en la codificacion de la consola o en UTF-16.
/// De aqui se usa con fiabilidad la HORA (ASCII); la ruta puede traer las
/// tildes mal.
fn decodificar(datos: &[u8]) -> String {
    let utf16 = |d: &[u8], be: bool| {
        let u: Vec<u16> = d.chunks_exact(2)
            .map(|c| if be { u16::from_be_bytes([c[0], c[1]]) } else { u16::from_le_bytes([c[0], c[1]]) }).collect();
        String::from_utf16_lossy(&u)
    };
    if datos.starts_with(&[0xff, 0xfe]) {
        return utf16(&datos[2..], false);
    }
    if datos.starts_with(&[0xfe, 0xff]) {
        return utf16(&datos[2..], true);
    }
    if datos.iter().take(200).any(|b| *b == 0) {
        return utf16(datos, false);
    }
    String::from_utf8_lossy(datos).into_owned()
}

/// (hora "HH:MM", ejecutable) de la tarea programada, a partir de su XML.
fn programado_de(xml: &str) -> Option<(String, String)> {
    let entre = |a: &str, b: &str| {
        let i = xml.find(a)? + a.len();
        let j = xml[i..].find(b)? + i;
        Some(&xml[i..j])
    };
    let inicio = entre("<StartBoundary>", "</StartBoundary>")?;
    let t = inicio.find('T')? + 1;
    let hora = inicio.get(t..t + 5)?;
    chrono::NaiveTime::parse_from_str(hora, "%H:%M").ok()?;
    let cmd = entre("<Command>", "</Command>")?
        .replace("&quot;", "\"").replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&");
    Some((hora.to_string(), cmd.trim().trim_matches('"').to_string()))
}

fn escapar_xml(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

/// El XML ENTERO de la tarea del aviso: de lunes a viernes a 'hora', con
/// 'exe' --recordatorio, en la sesion del usuario, y con lo que schtasks
/// /create no deja poner: que salga tambien con el portatil sin enchufar y,
/// si a esa hora el equipo estaba apagado, en cuanto se encienda. Se hace
/// entero (no se relee el de schtasks /query /xml: sale en la pagina de
/// codigos de la consola y una tilde en el perfil o el usuario lo rompia).
fn xml_tarea(hora: &str, exe: &str, desde: NaiveDate) -> String {
    let dias: String = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"].iter().map(|d| format!("<{d} />")).collect();
    format!(
        "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\n\
         <Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">\r\n\
         <RegistrationInfo><Description>FichaCSIRC: aviso diario de fichaje</Description></RegistrationInfo>\r\n\
         <Triggers><CalendarTrigger><StartBoundary>{desde}T{hora}:00</StartBoundary><Enabled>true</Enabled>\
         <ScheduleByWeek><DaysOfWeek>{dias}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>\
         </CalendarTrigger></Triggers>\r\n\
         <Principals><Principal id=\"Author\"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\r\n\
         <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\
         <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\
         <AllowHardTerminate>true</AllowHardTerminate><StartWhenAvailable>true</StartWhenAvailable>\
         <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\
         <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>\
         <AllowStartOnDemand>true</AllowStartOnDemand><Enabled>true</Enabled><Hidden>false</Hidden>\
         <RunOnlyIfIdle>false</RunOnlyIfIdle><WakeToRun>false</WakeToRun><ExecutionTimeLimit>PT72H</ExecutionTimeLimit>\
         <Priority>7</Priority></Settings>\r\n\
         <Actions Context=\"Author\"><Exec><Command>{}</Command><Arguments>--recordatorio</Arguments></Exec></Actions>\r\n\
         </Task>\r\n",
        escapar_xml(&format!("\"{exe}\""))
    )
}

/// Vuelve a registrar la tarea del aviso (ya creada con schtasks /create /tr)
/// con su XML entero (xml_tarea), en UTF-16. Si algo falla, la tarea se queda
/// como estaba.
fn ajustar_tarea(hora: &str) -> bool {
    let xml = xml_tarea(hora, &exe(), Local::now().date_naive());
    let ruta = std::env::temp_dir().join(format!("FichaCSIRC-aviso-{}.xml", std::process::id()));
    let bytes: Vec<u8> = [0xff, 0xfe].into_iter().chain(xml.encode_utf16().flat_map(u16::to_le_bytes)).collect();
    if std::fs::write(&ruta, bytes).is_err() {
        return false;
    }
    let r = ejecutar("schtasks", &["/create", "/tn", modo::tarea_recordatorio(), "/xml", &ruta.display().to_string(), "/f"]);
    let _ = std::fs::remove_file(&ruta);
    r.is_ok_and(|o| o.status.success())
}

fn programado() -> Option<(String, String)> {
    let o = ejecutar("schtasks", &["/query", "/tn", modo::tarea_recordatorio(), "/xml"]).ok()?;
    if !o.status.success() {
        return None;
    }
    programado_de(&decodificar(&o.stdout))
}

fn misma_ruta(a: &str, b: &str) -> bool {
    let n = |s: &str| s.trim().trim_matches('"').replace('/', r"\").to_lowercase();
    n(a) == n(b)
}

/// Para la campana de la ventana y el aviso: si esta puesto, a que hora y si
/// toca ofrecerlo (una sola vez, a quien nunca lo ha tenido).
pub fn recordatorio_estado(cfg: &Cfg) -> Value {
    let soportado = cfg!(windows);
    let prog = if soportado { programado() } else { None };
    // con la tarea pero sin poder leerle la hora, sigue estando activo
    let activo = prog.is_some()
        || (soportado && ejecutar("schtasks", &["/query", "/tn", modo::tarea_recordatorio()]).is_ok_and(|o| o.status.success()));
    let ofrecido = cfg.get("aviso_diario_ofrecido").and_then(Value::as_bool).unwrap_or(false);
    json!({"soportado": soportado, "activo": activo, "hora": prog.map(|p| p.0).unwrap_or_default(),
           "por_defecto": HORA_POR_DEFECTO, "experimento": false, "ofrecer": soportado && !activo && !ofrecido})
}

/// Ya se le ha ofrecido (lo active o no): no se vuelve a preguntar.
pub fn recordatorio_ofrecido() -> Value {
    let mut m = Map::new();
    m.insert("aviso_diario_ofrecido".into(), json!(true));
    let _ = config::guardar_valores(m);
    json!({"ok": true})
}

/// Veces seguidas que reparar_recordatorio intenta ajustar la tarea: si
/// schtasks no la acepta, no se repite en cada arranque para siempre.
const MAX_INTENTOS_AJUSTE: u64 = 3;

/// A que ejecutable apunta la tarea, si ya lleva los ajustes de xml_tarea y
/// cuantas veces seguidas no se ha podido (para reparar_recordatorio).
fn anotar_recordatorio(ajustada: bool, fallos: u64) {
    let mut m = Map::new();
    m.insert("recordatorio_ejecutable".into(), json!(exe()));
    m.insert("recordatorio_ajustado".into(), json!(ajustada));
    m.insert("recordatorio_fallos_ajuste".into(), json!(if ajustada { 0 } else { fallos }));
    m.insert("aviso_diario_ofrecido".into(), json!(true));
    let _ = config::guardar_valores(m);
}

/// Si reparar_recordatorio no tiene nada que hacer: la tarea apunta a 'este'
/// y ya esta ajustada (o se ha intentado bastantes veces).
fn recordatorio_al_dia(c: &Cfg, este: &str) -> bool {
    c.texto("recordatorio_ejecutable") == este
        && (c.get("recordatorio_ajustado").and_then(Value::as_bool) == Some(true)
            || fallos_ajuste(c) >= MAX_INTENTOS_AJUSTE)
}

fn fallos_ajuste(c: &Cfg) -> u64 {
    c.get("recordatorio_fallos_ajuste").and_then(Value::as_u64).unwrap_or(0)
}

/// Si la tarea del aviso apunta a un ejecutable que ya no es este (la 3.x al
/// pasar a la 4.0, u otra carpeta de instalacion), se reprograma a LA MISMA
/// hora: el aviso se queda como se dejo hasta que su dueño lo cambie o lo
/// quite. Como reparar_recordatorio de la app de Python. Se llama al arrancar.
pub fn reparar_recordatorio() -> bool {
    // compilada para desarrollo no se toca: apuntaria la tarea a target/debug
    if cfg!(debug_assertions) || !cfg!(windows) {
        return false;
    }
    let este = exe();
    if config::leer().is_ok_and(|c| recordatorio_al_dia(&c, &este)) {
        return false;
    }
    let Some((hora, apunta_a)) = programado() else { return false };
    if misma_ruta(&apunta_a, &este) {
        // ya apuntaba aqui: solo anotarlo y, si es de antes, ponerle los
        // ajustes (bateria, equipo apagado a esa hora)
        let cfg = config::leer().ok();
        let ya = cfg.as_ref().is_some_and(|c| c.get("recordatorio_ajustado").and_then(Value::as_bool) == Some(true));
        let fallos = cfg.as_ref().map(fallos_ajuste).unwrap_or(0);
        anotar_recordatorio(ya || ajustar_tarea(&hora), fallos + 1);
        return false;
    }
    recordatorio_activar(&hora).get("ok").is_some()
}

/// Alto de la ventanita del aviso segun los dias que trae (de 1 a 5): que
/// quepan sin barra de desplazamiento. Como alto_aviso de la app de Python.
pub fn alto_aviso(n_dias: usize) -> f64 {
    let n = n_dias.clamp(1, 5);
    // titulo y pie + un renglon por dia + (con varios) el rotulo y «Fichar todo»
    (210 + 55 * n + if n > 1 { 70 } else { 0 }).max(300) as f64
}

pub fn recordatorio_activar(hora: &str) -> Value {
    let hora = hora.trim();
    if chrono::NaiveTime::parse_from_str(hora, "%H:%M").is_err() {
        return json!({"error": "Escribe la hora como HH:MM (ej. 14:00)."});
    }
    if !cfg!(windows) {
        return json!({"error": "De momento, el aviso diario de esta versión solo está en Windows."});
    }
    let comando = format!("\"{}\" --recordatorio", exe());
    match ejecutar("schtasks", &["/create", "/tn", modo::tarea_recordatorio(), "/tr", &comando, "/sc", "weekly",
                                 "/d", "MON,TUE,WED,THU,FRI", "/st", hora, "/f"]) {
        // se queda a esa hora hasta que se cambie o se quite: la tarea no
        // caduca, y si el ejecutable cambia de sitio se reprograma igual
        Ok(o) if o.status.success() => {
            anotar_recordatorio(ajustar_tarea(hora), 1);
            json!({"ok": true, "hora": hora})
        }
        Ok(o) => json!({"error": String::from_utf8_lossy(if o.stderr.is_empty() { &o.stdout } else { &o.stderr }).trim().to_string()}),
        Err(x) => json!({"error": x.to_string()}),
    }
}

pub const ALTO_FRANJA_PRUEBA: f64 = 50.0;

/// "Probar el aviso" sin nada pendiente: hoy, como si no se hubiera fichado
/// (7h si hoy no se trabaja).
pub fn aviso_de_ejemplo(cfg: &Cfg, hoy: NaiveDate) -> Vec<(NaiveDate, f64, f64)> {
    let obj = Reglas::desde(cfg).objetivo_de(hoy);
    vec![(hoy, 0.0, if obj > 0.0 { obj } else { 7.0 })]
}

/// La campana: abre ahora la ventanita del aviso, de prueba, con lo que falte
/// de verdad o, si no falta nada, un dia de ejemplo (el aviso de verdad solo
/// sale si faltan horas, y asi no hay forma de verlo). Desde la prueba no se
/// ficha.
pub fn recordatorio_probar() -> Value {
    match std::process::Command::new(exe()).args(["--recordatorio", "--prueba-aviso"]).spawn() {
        Ok(_) => json!({"ok": true}),
        Err(x) => json!({"error": format!("No se pudo abrir el aviso: {x}")}),
    }
}

pub fn recordatorio_desactivar() -> Value {
    let r = ejecutar("schtasks", &["/delete", "/tn", modo::tarea_recordatorio(), "/f"]);
    // si no se pudo borrar y sigue ahi, decirlo (si no existia, ya esta quitado)
    let sigue = || ejecutar("schtasks", &["/query", "/tn", modo::tarea_recordatorio()]).is_ok_and(|o| o.status.success());
    match r {
        Ok(o) if !o.status.success() && sigue() => {
            json!({"error": String::from_utf8_lossy(if o.stderr.is_empty() { &o.stdout } else { &o.stderr }).trim().to_string()})
        }
        Err(x) if sigue() => json!({"error": x.to_string()}),
        _ => json!({"ok": true}),
    }
}

/// Dias de esta semana (hasta hoy) que no llegan a su jornada: (dia, reg, obj).
/// None sin red: no se molesta con un aviso cuando la culpa es la red.
pub async fn dias_pendientes(e: &Estado, cfg: &Cfg, hoy: NaiveDate) -> Option<Vec<(NaiveDate, f64, f64)>> {
    let lunes = hoy - Duration::days(hoy.weekday().num_days_from_monday() as i64);
    let cli = Cliente::desde(cfg).ok()?;
    let uid = e.uid(&cli).await.ok()?;
    let aps = cli.entradas_rango(&uid, &lunes.to_string(), &(lunes + Duration::days(4)).to_string()).await.ok()?;
    Some(pendientes_semana(&Reglas::desde(cfg), &aps, hoy, crate::inari::configurado(cfg)))
}

/// Lo que le falta a un dia con estos apuntes (de ProyectosTIC): (reg, obj),
/// o None si no le falta nada o ese dia no se ficha aqui. Como Por completar:
/// con INARI, el teletrabajo va alli; y un permiso imputado como actividad
/// suma el desayuno.
fn falta_del_dia(reglas: &Reglas, d: NaiveDate, aps: &[Apunte], con_inari: bool) -> Option<(f64, f64)> {
    if con_inari && reglas.es_teletrabajo(&d.to_string()) {
        return None;
    }
    let del_dia: Vec<Apunte> = aps.iter().filter(|a| a.fecha == d.to_string()).cloned().collect();
    let obj = reglas.objetivo_dia(d, Some(&del_dia), &reglas.actividades_de_permiso());
    // a centesimas: ProyectosTIC guarda minutos (5,17 h vuelven como 5,1667)
    let reg = crate::reglas::horas_dia(&del_dia);
    (obj > 0.0 && reg < obj - 0.001).then_some((reg, obj))
}

/// Los dias de la semana de 'hoy', hasta hoy, que no llegan a su jornada.
pub fn pendientes_semana(reglas: &Reglas, aps: &[Apunte], hoy: NaiveDate, con_inari: bool) -> Vec<(NaiveDate, f64, f64)> {
    let lunes = hoy - Duration::days(hoy.weekday().num_days_from_monday() as i64);
    (0..5).map(|i| lunes + Duration::days(i)).filter(|d| *d <= hoy)
        .filter_map(|d| falta_del_dia(reglas, d, aps, con_inari).map(|(reg, obj)| (d, reg, obj))).collect()
}

pub fn mensaje_pendientes(p: &[(NaiveDate, f64, f64)]) -> String {
    if p.is_empty() {
        return String::new();
    }
    let total: f64 = p.iter().map(|(_, r, o)| o - r).sum();
    let mut l = vec![format!("Te faltan horas por fichar esta semana ({} en total):", fmt_horas(total).replace(',', ".")), String::new()];
    for (d, r, o) in p {
        l.push(format!("  {} {}: {} de {}", DIAS_ES[d.weekday().num_days_from_monday() as usize], d.format("%d/%m"),
                       fmt_horas(*r).replace(',', "."), fmt_horas(*o).replace(',', ".")));
    }
    l.join("\n")
}

/// Para la ventanita del aviso: el texto, los dias con huecos y 3 habituales.
pub async fn aviso_datos(e: &Estado, cfg: &Cfg) -> Value {
    let pend = candado(&e.pendientes).clone();
    let dias: Vec<Value> = pend.iter().map(|(d, r, o)| json!({
        "iso": d.to_string(), "nombre": DIAS_ES[d.weekday().num_days_from_monday() as usize],
        "fecha": d.format("%d/%m").to_string(), "falta": crate::reglas::redondear(o - r, 2), "falta_txt": fmt_horas(o - r)})).collect();
    let mut habituales = Value::Array(vec![]);
    if !dias.is_empty() {
        let hoy = Local::now().date_naive();
        let ant = NaiveDate::from_ymd_opt(hoy.year(), hoy.month(), 1).unwrap() - Duration::days(1);
        let desde = NaiveDate::from_ymd_opt(ant.year(), ant.month(), 1).unwrap();
        if let Ok(cli) = Cliente::desde(cfg) {
            if let Ok(uid) = e.uid(&cli).await {
                if let Ok(aps) = cli.entradas_rango(&uid, &desde.to_string(), &hoy.to_string()).await {
                    let h = resumen::habituales(&aps, desde);
                    habituales = json!(h["filas"].as_array().map(|f| f.iter().take(3).cloned().collect::<Vec<_>>()).unwrap_or_default());
                }
            }
        }
    }
    // y los dias del año que siguen sin completar (para abrir ese panel)
    let por_completar = if dias.is_empty() { 0 } else {
        crate::completar::por_completar(e, cfg, None, Local::now().date_naive()).await["n"].as_u64().unwrap_or(0)
    };
    let tema = Some(cfg.texto("tema")).filter(|t| !t.is_empty()).unwrap_or("sistema".into());
    json!({"texto": candado(&e.aviso).clone(), "minutos": AVISO_MINUTOS, "dias": dias, "habituales": habituales,
           "pin": crate::pin::guardado(cfg).is_some(), "tema": tema, "por_completar": por_completar,
           // "Probar el aviso": no ficha; 'ejemplo' si el dia es inventado
           "prueba": e.aviso_prueba.load(std::sync::atomic::Ordering::SeqCst),
           "ejemplo": e.aviso_ejemplo.load(std::sync::atomic::Ordering::SeqCst)})
}

/// Desde el aviso: un apunte en ese dia; devuelve lo que sigue faltando.
pub async fn aviso_fichar(e: &Estado, cfg: &Cfg, iso: &str, wp_id: &str, horas: &Value, actividad: &str) -> Result<Value, String> {
    if e.aviso_prueba.load(std::sync::atomic::Ordering::SeqCst) {
        return Ok(json!({"error": "Es una prueba del aviso: desde aquí no se ficha nada."}));
    }
    let Some(h) = crate::apuntes::horas_de(horas).filter(|h| *h > 0.0 && *h <= 24.0) else {
        return Ok(json!({"error": "Horas no válidas."}));
    };
    let cli = Cliente::desde(cfg).map_err(|x| x.to_string())?;
    if let Err(x) = e.crear(&cli, iso, wp_id, h, "", actividad).await {
        return Ok(json!({"error": format!("No se pudo fichar: {x}")}));
    }
    let Ok(d) = NaiveDate::parse_from_str(iso, "%Y-%m-%d") else { return Ok(json!({"error": "Fecha no válida."})) };
    let mut pend: Vec<_> = candado(&e.pendientes).iter().filter(|(x, _, _)| *x != d).cloned().collect();
    if let Ok(uid) = e.uid(&cli).await {
        if let Ok(aps) = cli.entradas_rango(&uid, iso, iso).await {
            if let Some((reg, obj)) = falta_del_dia(&Reglas::desde(cfg), d, &aps, crate::inari::configurado(cfg)) {
                pend.push((d, reg, obj));
                pend.sort_by_key(|x| x.0);
            }
        }
    }
    *candado(&e.aviso) = mensaje_pendientes(&pend);
    *candado(&e.pendientes) = pend;
    let mut r = aviso_datos(e, cfg).await;
    r["ok"] = json!(true);
    Ok(r)
}

/// "Abrir FichaCSIRC" o "Ahora no": se cierra el aviso (y se abre la app).
pub fn aviso_responder(app: &AppHandle, abrir: bool, destino: &str) -> Value {
    if abrir {
        let mut c = std::process::Command::new(exe());
        if destino == "pendientes" {
            c.arg("--por-completar");
        }
        let _ = c.spawn();
    }
    app.exit(0);
    json!({"ok": true})
}

// ---------------------------------------------------------------- bandeja

pub fn inicio_activo() -> bool {
    cfg!(windows) && ejecutar("reg", &["query", CLAVE_RUN, "/v", modo::valor_inicio()]).is_ok_and(|o| o.status.success())
}

fn activar_inicio(si: bool) -> Result<(), String> {
    let r = if si {
        let comando = format!("\"{}\" --minimizado", exe());
        ejecutar("reg", &["add", CLAVE_RUN, "/v", modo::valor_inicio(), "/t", "REG_SZ", "/d", &comando, "/f"])
    } else {
        if !inicio_activo() {
            return Ok(());
        }
        ejecutar("reg", &["delete", CLAVE_RUN, "/v", modo::valor_inicio(), "/f"])
    };
    match r {
        Ok(o) if o.status.success() => Ok(()),
        Ok(o) => Err(String::from_utf8_lossy(&o.stderr).trim().to_string()),
        Err(x) => Err(x.to_string()),
    }
}

/// En config.json: si su dueño dejo puesto "Iniciar con Windows".
pub const INICIO_ANOTADO: &str = "inicio_windows";

#[derive(Debug, PartialEq)]
enum Inicio {
    Nada,
    /// anotar en la config lo que hay en el registro (config de antes de anotarlo)
    Anotar(bool),
    /// volver a poner el valor Run, que se ha perdido
    Reponer,
}

fn que_hacer_inicio(anotado: Option<bool>, activo: bool, bandeja: bool) -> Inicio {
    match anotado {
        None if activo => Inicio::Anotar(true),
        Some(true) if !activo && bandeja => Inicio::Reponer,
        Some(false) if activo => Inicio::Anotar(true),
        _ => Inicio::Nada,
    }
}

/// Al arrancar: si "Iniciar con Windows" estaba puesto y el valor Run ya no
/// esta, se repone. Lo quita el desinstalador de Tauri cuando, al actualizar
/// con el instalador a mano, se deja marcada "Desinstalar antes de instalar".
pub fn reparar_inicio() -> bool {
    // compilada para desarrollo no se toca: apuntaria a target/debug
    if cfg!(debug_assertions) || !cfg!(windows) {
        return false;
    }
    let Ok(cfg) = config::leer() else { return false };
    let anotado = cfg.get(INICIO_ANOTADO).and_then(Value::as_bool);
    match que_hacer_inicio(anotado, inicio_activo(), bandeja_activa(&cfg)) {
        Inicio::Nada => false,
        Inicio::Anotar(si) => {
            let mut m = Map::new();
            m.insert(INICIO_ANOTADO.into(), json!(si));
            let _ = config::guardar_valores(m);
            false
        }
        Inicio::Reponer => activar_inicio(true).is_ok(),
    }
}

pub fn bandeja_activa(cfg: &Cfg) -> bool {
    cfg!(windows) && cfg.get("bandeja").and_then(Value::as_bool).unwrap_or(false)
}

pub fn bandeja_estado(cfg: &Cfg) -> Value {
    json!({"soportada": cfg!(windows), "activa": bandeja_activa(cfg), "inicio": inicio_activo(), "mac": cfg!(target_os = "macos")})
}

pub fn bandeja_guardar(app: &AppHandle, activa: bool, inicio: bool) -> Result<Value, String> {
    if !cfg!(windows) {
        return Ok(json!({"error": "La bandeja del sistema solo está disponible en Windows."}));
    }
    let activa = activa || inicio; // arrancar con Windows exige bandeja
    // primero el registro: si no se puede, no se guarda nada (la config no
    // dice una cosa y la bandeja otra)
    let antes = inicio_activo();
    if let Err(x) = activar_inicio(inicio) {
        return Ok(json!({"error": format!("No se pudo cambiar el inicio con Windows: {x}")}));
    }
    let mut m = Map::new();
    m.insert("bandeja".into(), json!(activa));
    // para reponerlo si una actualizacion o reinstalacion lo quita
    m.insert(INICIO_ANOTADO.into(), json!(inicio));
    if let Err(x) = config::guardar_valores(m) {
        let _ = activar_inicio(antes);
        return Err(x);
    }
    if activa {
        poner_bandeja(app).map_err(|x| x.to_string())?;
    } else {
        quitar_bandeja(app);
    }
    let mut r = bandeja_estado(&config::leer()?);
    r["ok"] = json!(true);
    Ok(r)
}

/// Lo que se dice cuando la ventana no se puede crear (WebView2 no arranca).
pub fn texto_sin_ventana(error: &str) -> String {
    format!(
        "FichaCSIRC no ha podido abrir su ventana.\n\n\
         Suele pasar cuando la abre otro programa que tiene menos permisos que tu \
         sesión: por ejemplo, un instalador lanzado desde las descargas del navegador.\n\n\
         Cierra este aviso y ábrela desde el acceso directo del escritorio o del menú Inicio.\n\n\
         Si tampoco se abre así, reinstala «Microsoft Edge WebView2 Runtime».\n\n\
         Detalle: {error}"
    )
}

/// La ventana no se ha podido crear: se dice y se sale. Antes el programa
/// moria en silencio y parecia que "no arrancaba" (paso de verdad: en una
/// sesion de Administrador, la app lanzada por un instalador abierto desde
/// Firefox hereda su integridad media y ahi WebView2 no llega a crearse). Con
/// un cuadro de Windows, que es lo unico que se puede pintar sin WebView2.
pub fn salir_sin_ventana(error: &str) -> ! {
    let texto = texto_sin_ventana(error);
    #[cfg(windows)]
    {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBoxW(ventana: *mut std::ffi::c_void, texto: *const u16, titulo: *const u16, tipo: u32) -> i32;
        }
        let ancho = |s: &str| s.encode_utf16().chain(std::iter::once(0)).collect::<Vec<u16>>();
        let (t, c) = (ancho(&texto), ancho("FichaCSIRC"));
        // MB_OK | MB_ICONERROR | MB_SETFOREGROUND | MB_TOPMOST
        unsafe { MessageBoxW(std::ptr::null_mut(), t.as_ptr(), c.as_ptr(), 0x10 | 0x0001_0000 | 0x0004_0000) };
    }
    #[cfg(not(windows))]
    eprintln!("{texto}");
    std::process::exit(1)
}

/// Las ventanas solo cargan paginas de la app. Sin esto, soltar en ellas un
/// archivo o un enlace desde el Explorador las hacia navegar a el (y la
/// interfaz desaparecia): el arrastrar de Tauri esta quitado para que vaya
/// el de las tareas.
pub fn navegacion_propia(url: &tauri::Url) -> bool {
    match url.scheme() {
        "tauri" => true,                                           // macOS y Linux
        "http" | "https" => url.host_str() == Some("tauri.localhost"), // Windows
        "about" => url.as_str() == "about:blank",
        _ => false,
    }
}

pub fn mostrar(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("principal") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

/// El icono junto al reloj: abrir, fichar hoy y salir. Con el, cerrar la
/// ventana solo la esconde.
/// "Completar hoy con «tarea» · actividad" (la tarea, recortada).
pub fn texto_habitual(tarea: &str, actividad: &str) -> String {
    let t = if tarea.is_empty() { "tarea" } else { tarea };
    let t: String = if t.chars().count() <= 34 { t.to_string() } else { format!("{}…", t.chars().take(33).collect::<String>()) };
    if actividad.is_empty() { format!("Completar hoy con «{t}»") } else { format!("Completar hoy con «{t}» · {actividad}") }
}

/// Lo que dice el aviso tras "Completar hoy con ..." (como texto_fichar_hoy de Python).
pub fn texto_fichar_hoy(r: &Value, tarea: &str) -> String {
    if let Some(e) = r["error"].as_str() {
        return format!("No se pudo fichar: {e}");
    }
    if r["creados"].as_u64().unwrap_or(0) > 0 {
        return format!("Hoy: {} en «{tarea}». Para quitarlo, Deshacer en FichaCSIRC.", r["horas"].as_str().unwrap_or(""));
    }
    if r["errores"].as_u64().unwrap_or(0) > 0 {
        return format!("No se pudo fichar: {}", r["ultimo"].as_str().filter(|u| !u.is_empty()).unwrap_or("error"));
    }
    "Hoy no falta nada por fichar.".into()
}

/// El menu del icono: abrir, ir a hoy, completar hoy con una habitual, por
/// completar y salir. Se rehace cuando cambian las habituales o el contador.
fn menu_bandeja(app: &AppHandle) -> tauri::Result<tauri::menu::Menu<tauri::Wry>> {
    use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
    let e = app.state::<Estado>();
    let menu = Menu::new(app)?;
    menu.append(&MenuItem::with_id(app, "abrir", "Abrir FichaCSIRC", true, None::<&str>)?)?;
    menu.append(&MenuItem::with_id(app, "hoy", "Fichar hoy", true, None::<&str>)?)?;
    let hab = candado(&e.hab_bandeja).clone();
    if !hab.is_empty() {
        menu.append(&PredefinedMenuItem::separator(app)?)?;
        for (i, (_wp, tarea, act)) in hab.iter().enumerate() {
            menu.append(&MenuItem::with_id(app, format!("hab{i}"), texto_habitual(tarea, act), true, None::<&str>)?)?;
        }
    }
    menu.append(&PredefinedMenuItem::separator(app)?)?;
    let n = *candado(&e.n_pendientes);
    menu.append(&MenuItem::with_id(app, "pend", texto_pendientes(n), true, None::<&str>)?)?;
    menu.append(&PredefinedMenuItem::separator(app)?)?;
    menu.append(&MenuItem::with_id(app, "salir", "Salir", true, None::<&str>)?)?;
    Ok(menu)
}

fn rehacer_menu(app: &AppHandle) {
    if let Some(t) = app.tray_by_id("bandeja") {
        if let Ok(m) = menu_bandeja(app) {
            let _ = t.set_menu(Some(m));
        }
    }
}

pub const MAX_HAB_BANDEJA: usize = 3;

/// Las habituales validas de lo que manda la ventana: (tarea, nombre, actividad).
pub fn habituales_de(filas: &[Value]) -> Vec<(String, String, String)> {
    let txt = |v: &Value| match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    };
    filas.iter().take(MAX_HAB_BANDEJA).filter_map(|f| {
        let wp = txt(&f["wp_id"]);
        wp.parse::<i64>().ok().map(|_| (wp, txt(&f["tarea"]), txt(&f["actividad"])))
    }).collect()
}

/// Las tareas que ofrece el menu para completar hoy con un clic.
pub fn bandeja_habituales(app: &AppHandle, filas: &[Value]) -> Value {
    let nuevas = habituales_de(filas);
    let e = app.state::<Estado>();
    let cambia = *candado(&e.hab_bandeja) != nuevas;
    if cambia {
        *candado(&e.hab_bandeja) = nuevas;
        rehacer_menu(app);
    }
    json!({"ok": true})
}

/// Menu del icono > "Completar hoy con ...": lo que le falta a hoy, en esa
/// tarea, sin abrir la ventana; el resultado, en un aviso junto al reloj.
/// Con PIN y bloqueada, abre la ventana (para pedirlo).
async fn completar_hoy(app: &AppHandle, i: usize) {
    use tauri_plugin_notification::NotificationExt;
    let e = app.state::<Estado>();
    let Ok(cfg) = crate::config::leer() else { return };
    if !e.esta_desbloqueada(&cfg) {
        mostrar(app);
        return;
    }
    let Some((wp, tarea, act)) = candado(&e.hab_bandeja).get(i).cloned() else { return };
    let hoy = Local::now().date_naive().to_string();
    let r = match crate::completar::completar_dias(&e, &cfg, &[hoy], &wp, &act, "", &[]).await {
        Ok(r) => r,
        Err(x) => json!({"error": x}),
    };
    let texto = texto_fichar_hoy(&r, &tarea);
    let _ = app.notification().builder().title("FichaCSIRC").body(&texto).show();
    if r["creados"].as_u64().unwrap_or(0) > 0 {
        // la ventana (si esta a la vista) se pone al dia, con su Deshacer
        if let Some(w) = app.get_webview_window("principal") {
            let _ = w.eval(format!("alFicharFuera({r}, {})", json!(texto)));
        }
    }
}

pub fn poner_bandeja(app: &AppHandle) -> tauri::Result<()> {
    use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
    app.state::<Estado>().con_bandeja.store(true, std::sync::atomic::Ordering::SeqCst);
    if app.tray_by_id("bandeja").is_some() {
        return Ok(());
    }
    let menu = menu_bandeja(app)?;
    let mut b = TrayIconBuilder::with_id("bandeja").tooltip(format!("FichaCSIRC{}", modo::sufijo())).menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, ev| match ev.id().as_ref() {
            "abrir" => mostrar(app),
            "hoy" => {
                mostrar(app);
                if let Some(w) = app.get_webview_window("principal") {
                    let _ = w.eval("navegar(0)");
                }
            }
            "pend" => {
                mostrar(app);
                if let Some(w) = app.get_webview_window("principal") {
                    let _ = w.eval("entrarPendientes()");
                }
            }
            "salir" => app.exit(0),
            // "Completar hoy con ...": habla con ProyectosTIC, fuera del hilo del menu
            id if id.starts_with("hab") => {
                if let Ok(i) = id[3..].parse::<usize>() {
                    let app = app.clone();
                    tauri::async_runtime::spawn(async move { completar_hoy(&app, i).await; });
                }
            }
            _ => {}
        })
        .on_tray_icon_event(|t, ev| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = ev {
                mostrar(t.app_handle());
            }
        });
    if let Some(icono) = app.default_window_icon() {
        b = b.icon(icono.clone());
    }
    b.build(app)?;
    Ok(())
}

pub fn texto_pendientes(n: u64) -> String {
    if n > 0 { format!("Por completar ({n})") } else { "Por completar ✔".into() }
}

/// El numero de "Por completar (n)" en el menu del icono (lo pone la ventana).
pub fn bandeja_pendientes(app: &AppHandle, n: u64) -> Value {
    let e = app.state::<Estado>();
    let cambia = *candado(&e.n_pendientes) != n;
    if cambia {
        *candado(&e.n_pendientes) = n;
        rehacer_menu(app);
    }
    json!({"ok": true})
}

pub fn quitar_bandeja(app: &AppHandle) {
    app.state::<Estado>().con_bandeja.store(false, std::sync::atomic::Ordering::SeqCst);
    let _ = app.remove_tray_by_id("bandeja");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sin_ventana_dice_que_hacer_y_el_detalle() {
        let t = texto_sin_ventana("WebView2 error: 0x80010108");
        assert!(t.contains("no ha podido abrir su ventana"));
        assert!(t.contains("acceso directo del escritorio"));
        assert!(t.ends_with("Detalle: WebView2 error: 0x80010108"));
    }

    #[test]
    fn la_hora_y_el_ejecutable_de_la_tarea() {
        let xml = "<Task><Triggers><CalendarTrigger><StartBoundary>2026-11-18T14:00:00</StartBoundary></CalendarTrigger></Triggers>\
                   <Actions><Exec><Command>\"C:/Programas/Ficha &amp; CSIRC/FichaCSIRC.exe\"</Command>\
                   <Arguments>--recordatorio</Arguments></Exec></Actions></Task>";
        let (hora, exe) = programado_de(xml).unwrap();
        assert_eq!(hora, "14:00");
        assert_eq!(exe, "C:/Programas/Ficha & CSIRC/FichaCSIRC.exe");
        assert_eq!(programado_de("<Task></Task>"), None);
        assert_eq!(programado_de("<StartBoundary>mal</StartBoundary><Command>x</Command>"), None);
        // schtasks redirigido puede salir en UTF-16
        let u16le: Vec<u8> = [0xff, 0xfe].into_iter().chain(xml.encode_utf16().flat_map(u16::to_le_bytes)).collect();
        assert_eq!(programado_de(&decodificar(&u16le)).unwrap().0, "14:00");
        assert_eq!(programado_de(&decodificar(xml.as_bytes())).unwrap().0, "14:00");
    }

    #[test]
    fn la_tarea_sale_con_bateria_y_si_se_perdio_la_hora() {
        // un perfil con tilde y un & en la ruta: el XML se hace entero, sin releer el de schtasks
        let exe = "C:\\Users\\Jos\u{e9}\\Ficha & CSIRC\\FichaCSIRC.exe";
        let r = xml_tarea("14:00", exe, NaiveDate::from_ymd_opt(2026, 11, 27).unwrap());
        assert!(r.starts_with("<?xml version=\"1.0\" encoding=\"UTF-16\"?>"));
        for ajuste in ["<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
                       "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>", "<StartWhenAvailable>true</StartWhenAvailable>",
                       "<LogonType>InteractiveToken</LogonType>", "<Arguments>--recordatorio</Arguments>",
                       "<DaysOfWeek><Monday /><Tuesday /><Wednesday /><Thursday /><Friday /></DaysOfWeek>"] {
            assert!(r.contains(ajuste), "{ajuste}");
        }
        assert!(!r.contains("Saturday") && !r.contains("<UserId>"));
        // se lee igual que el de schtasks: misma hora y mismo ejecutable
        assert_eq!(programado_de(&r).unwrap(), ("14:00".to_string(), exe.to_string()));
        // con la tilde intacta tambien tras pasar por UTF-16 (como se escribe)
        let u16le: Vec<u8> = [0xff, 0xfe].into_iter().chain(r.encode_utf16().flat_map(u16::to_le_bytes)).collect();
        assert_eq!(programado_de(&decodificar(&u16le)).unwrap().1, exe);
    }

    #[test]
    fn si_no_se_puede_ajustar_la_tarea_no_se_reintenta_siempre() {
        let cfg = |v: Value| Cfg(v.as_object().unwrap().clone());
        let este = r"C:\App\FichaCSIRC.exe";
        assert!(recordatorio_al_dia(&cfg(json!({"recordatorio_ejecutable": este, "recordatorio_ajustado": true})), este));
        assert!(!recordatorio_al_dia(&cfg(json!({"recordatorio_ejecutable": este, "recordatorio_ajustado": false})), este));
        assert!(!recordatorio_al_dia(&cfg(json!({"recordatorio_ejecutable": este, "recordatorio_ajustado": false,
                                                 "recordatorio_fallos_ajuste": 2})), este));
        assert!(recordatorio_al_dia(&cfg(json!({"recordatorio_ejecutable": este, "recordatorio_ajustado": false,
                                                "recordatorio_fallos_ajuste": MAX_INTENTOS_AJUSTE})), este));
        // otro ejecutable: se repara siempre, aunque se hayan agotado los intentos
        assert!(!recordatorio_al_dia(&cfg(json!({"recordatorio_ejecutable": r"C:\Viejo\x.exe", "recordatorio_ajustado": true,
                                                 "recordatorio_fallos_ajuste": 9})), este));
    }

    #[test]
    fn la_actualizacion_solo_de_las_releases_de_la_app() {
        let base = format!("https://github.com/{GITHUB_REPO}");
        assert!(es_pagina_de_la_app(&format!("{base}/releases/tag/v4.0.1")));
        assert!(es_pagina_de_la_app("https://github.com/EnriqueGRX/ugr-fichacsirc/releases/tag/v4.0.1"));
        assert!(!es_pagina_de_la_app("https://malo.example/x"));
        assert!(!es_pagina_de_la_app(&format!("http://github.com/{GITHUB_REPO}/releases")));
        assert!(!es_pagina_de_la_app(&format!("file://github.com/{GITHUB_REPO}/x")));
        assert!(!es_pagina_de_la_app(&format!("https://github.com/{GITHUB_REPO}x/releases")));
        assert!(!es_pagina_de_la_app(&format!("{base}/../../otro/repo")));
        assert!(es_instalador_de_la_app(&format!("{base}/releases/download/v4.0.1/{}", modo::INSTALADOR_WINDOWS)));
        assert!(!es_instalador_de_la_app(&format!("{base}/releases/download/v4.0.1/otro.exe")));
        assert!(!es_instalador_de_la_app(&format!("https://objects.example/{}", modo::INSTALADOR_WINDOWS)));
        assert!(!es_instalador_de_la_app(&format!("{base}/releases/download/../../../x/{}", modo::INSTALADOR_WINDOWS)));
        // tampoco escrito %2e%2e, con '\' o con otro puerto o usuario
        for malo in [format!("{base}/releases/download/%2e%2e/%2e%2e/%2e%2e/otro/repo/releases/download/x/{}", modo::INSTALADOR_WINDOWS),
                     format!("{base}/releases/download/%2E%2E/%2e./%2e%2e/otro/repo/releases/download/x/{}", modo::INSTALADOR_WINDOWS),
                     format!("{base}/releases/download/..\\..\\..\\otro\\repo\\releases\\download\\x\\{}", modo::INSTALADOR_WINDOWS),
                     format!("{base}/releases/download/v4%2F..%2Fx/{}", modo::INSTALADOR_WINDOWS),
                     format!("https://github.com:444/{GITHUB_REPO}/releases/download/v4.0.1/{}", modo::INSTALADOR_WINDOWS),
                     format!("https://x@github.com/{GITHUB_REPO}/releases/download/v4.0.1/{}", modo::INSTALADOR_WINDOWS)] {
            assert!(!es_instalador_de_la_app(&malo), "{malo}");
        }
        assert!(!es_pagina_de_la_app(&format!("{base}/releases/%2e%2e/%2e%2e/%2e%2e/otro/repo/releases")));
        assert!(!es_pagina_de_la_app("https://github.com.malo.example/enriquegrx/UGR-FichaCSIRC/releases"));
        assert!(es_pagina_de_la_app(&format!("{base}/releases/latest")));
        // al actualizar desde la app no se desinstala antes (se perderia el inicio con Windows)
        assert_eq!(ARGS_INSTALADOR, ["/UPDATE"]);
    }

    #[test]
    fn el_inicio_con_windows_se_repone_si_lo_quita_una_actualizacion() {
        assert_eq!(que_hacer_inicio(Some(true), false, true), Inicio::Reponer);
        assert_eq!(que_hacer_inicio(Some(true), true, true), Inicio::Nada);
        assert_eq!(que_hacer_inicio(Some(true), false, false), Inicio::Nada); // sin bandeja no tiene sentido
        assert_eq!(que_hacer_inicio(Some(false), false, true), Inicio::Nada);  // lo quito su dueño
        // configs de antes: se anota lo que hay
        assert_eq!(que_hacer_inicio(None, true, true), Inicio::Anotar(true));
        assert_eq!(que_hacer_inicio(None, false, true), Inicio::Nada);
        assert_eq!(que_hacer_inicio(Some(false), true, true), Inicio::Anotar(true));
    }

    #[test]
    fn las_ventanas_no_navegan_fuera_de_la_app() {
        let u = |s: &str| tauri::Url::parse(s).unwrap();
        assert!(navegacion_propia(&u("http://tauri.localhost/index.html")));
        assert!(navegacion_propia(&u("https://tauri.localhost/configurar.html")));
        assert!(navegacion_propia(&u("tauri://localhost/index.html")));
        assert!(!navegacion_propia(&u("file:///C:/Users/ana/Descargas/informe.html")));
        assert!(!navegacion_propia(&u("https://ejemplo.com/")));
        assert!(!navegacion_propia(&u("http://tauri.localhost.ejemplo.com/")));
    }

    #[test]
    fn el_aviso_no_cuenta_el_teletrabajo_con_inari() {
        let ap = |fecha: &str, horas: f64, actividad: &str| Apunte {
            fecha: fecha.into(), horas, actividad: actividad.into(), ..Default::default()
        };
        let cfg = Cfg(json!({"jornada_invierno": 6.5, "desayuno": 0.5, "permiso_parcial": "oficial", "tiene_verano": false, "teletrabajo": ["2026-11-17"],
                             "permisos_tipos": [{"id": "ap", "nombre": "Asuntos propios", "actividad": "Permiso"}]})
            .as_object().unwrap().clone());
        let reglas = Reglas::desde(&cfg);
        let jueves = NaiveDate::from_ymd_opt(2026, 11, 19).unwrap();
        let d = |n: u32| NaiveDate::from_ymd_opt(2026, 11, n).unwrap();
        // lunes completo, martes de teletrabajo sin nada aqui, miercoles con
        // un permiso imputado (con «jornada oficial» suma el desayuno), jueves sin nada
        let aps = vec![ap("2026-11-16", 6.5, "Soporte"), ap("2026-11-18", 6.5, "Permiso")];
        assert_eq!(pendientes_semana(&reglas, &aps, jueves, true), vec![(d(18), 6.5, 7.0), (d(19), 0.0, 6.5)]);
        // sin INARI el teletrabajo se ficha aqui
        assert_eq!(pendientes_semana(&reglas, &aps, jueves, false).len(), 3);
        // el viernes aun no ha llegado
        assert!(pendientes_semana(&reglas, &aps, jueves, true).iter().all(|p| p.0 <= jueves));
    }

    #[test]
    fn la_tarea_apunta_a_este_ejecutable() {
        assert!(misma_ruta("\"C:/Users/Ana/App/FichaCSIRC.exe\"", r"c:\users\ana\app\fichacsirc.exe"));
        assert!(!misma_ruta(r"C:\Viejo\FichaCSIRC.exe", r"C:\Nuevo\FichaCSIRC.exe"));
    }

    #[test]
    fn el_aviso_crece_con_los_dias() {
        assert!(alto_aviso(1) < alto_aviso(3) && alto_aviso(3) < alto_aviso(5));
        assert_eq!(alto_aviso(5), alto_aviso(9));          // mas de cinco no hay
        assert_eq!(alto_aviso(0), alto_aviso(1));
    }

    #[test]
    fn aviso_de_prueba_con_un_dia_de_ejemplo() {
        let cfg = Cfg(json!({"jornada_invierno": 6, "tiene_verano": false}).as_object().unwrap().clone());
        let jueves = NaiveDate::from_ymd_opt(2026, 11, 19).unwrap();
        assert_eq!(aviso_de_ejemplo(&cfg, jueves), vec![(jueves, 0.0, 6.0)]);
        // un dia en que no se trabaja (festivo): 7h, para que haya algo que enseñar
        let cfg = Cfg(json!({"jornada_invierno": 6, "tiene_verano": false,
                             "no_laborables": {"2026-11-19": "Fiesta"}}).as_object().unwrap().clone());
        assert_eq!(aviso_de_ejemplo(&cfg, jueves), vec![(jueves, 0.0, 7.0)]);
    }

    #[test]
    fn versiones() {
        assert_eq!(version_tupla("v3.2.2"), Some((3, 2, 2, true)));
        assert_eq!(version_tupla("4.0.0-alpha.1"), Some((4, 0, 0, false)));
        assert!(version_tupla("v3.2.2") < version_tupla(VERSION));
        assert_eq!(version_tupla("x"), None);
        assert_eq!(version_tupla("v2.1"), None);
        // la de pruebas es anterior a la definitiva del mismo numero, y posterior a la 3.x
        assert!(version_tupla("v4.0.0-rc.1") < version_tupla("v4.0.0"));
        assert!(version_tupla("v3.9.9") < version_tupla("v4.0.0-rc.1"));
        assert!(version_tupla("v4.0.0") < version_tupla("v4.0.1-rc.1"));
    }

    #[test]
    fn mensaje_del_aviso_como_python() {
        let d = NaiveDate::from_ymd_opt(2026, 11, 10).unwrap();
        assert_eq!(mensaje_pendientes(&[(d, 3.0, 6.5)]),
                   "Te faltan horas por fichar esta semana (3.5h en total):\n\n  Martes 10/11: 3h de 6.5h");
        assert_eq!(mensaje_pendientes(&[]), "");
        assert_eq!(texto_pendientes(5), "Por completar (5)");
        assert_eq!(texto_pendientes(0), "Por completar ✔");
        assert_eq!(texto_habitual("Mantenimientos", "Soporte"), "Completar hoy con «Mantenimientos» · Soporte");
        assert!(texto_habitual(&"x".repeat(80), "").chars().count() <= 60);
        let h = habituales_de(&[json!({"wp_id": "20", "tarea": "A", "actividad": "S"}), json!({"wp_id": "x"}),
                                json!({"wp_id": 30, "tarea": "B"})]);
        assert_eq!(h, vec![("20".to_string(), "A".to_string(), "S".to_string()), ("30".to_string(), "B".to_string(), String::new())]);
        assert_eq!(texto_fichar_hoy(&json!({"creados": 1, "horas": "7h"}), "A"), "Hoy: 7h en «A». Para quitarlo, Deshacer en FichaCSIRC.");
        assert_eq!(texto_fichar_hoy(&json!({"creados": 0, "saltados": 1}), "A"), "Hoy no falta nada por fichar.");
        assert!(texto_fichar_hoy(&json!({"error": "sin conexión"}), "A").starts_with("No se pudo"));
    }
}
