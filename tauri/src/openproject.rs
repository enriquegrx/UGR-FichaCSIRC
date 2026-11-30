//! Cliente de ProyectosTIC (OpenProject, API v3) y por que falla cuando falla.

use crate::config::Cfg;
use crate::reglas::{redondear, Apunte};
use base64::Engine;
use serde_json::{json, Map, Value};
use std::collections::HashSet;
use std::time::Duration;

#[derive(Clone, Debug)]
pub enum ErrorOp {
    /// Falta la URL o la API key en la config.
    Config,
    /// ProyectosTIC respondio con un codigo de error.
    Http(u16),
    /// No se llego al servidor (sin red, VPN, DNS, tiempo agotado).
    Red(String),
    Otro(String),
}

impl std::fmt::Display for ErrorOp {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ErrorOp::Config => write!(f, "Falta la dirección o la API key en la configuración."),
            ErrorOp::Http(401) => write!(f, "Acceso denegado (401): la API key no es válida o ha caducado."),
            ErrorOp::Http(c) => write!(f, "ProyectosTIC respondió con un error ({c})."),
            ErrorOp::Red(e) => write!(f, "No se pudo conectar con ProyectosTIC ({e})."),
            ErrorOp::Otro(e) => write!(f, "{e}"),
        }
    }
}

pub struct Cliente {
    base: String,
    auth: String,
    http: reqwest::Client,
}

/// Un fallo de reqwest, por clases. Todo fallo de transporte sin respuesta
/// (no conecta, tiempo agotado, conexion cortada a mitad; el corte al leer
/// el cuerpo lo trata enviar_crudo) es Red, como requests.ConnectionError/Timeout en la 3.x: si se corto tras
/// mandar la peticion, no se sabe si llego, y quien escribe debe avisarlo.
fn desde_reqwest(e: reqwest::Error) -> ErrorOp {
    if let Some(s) = e.status() {
        ErrorOp::Http(s.as_u16())
    } else if e.is_connect() || e.is_timeout() || e.is_request() || e.is_body() {
        ErrorOp::Red(e.to_string())
    } else {
        ErrorOp::Otro(e.to_string())
    }
}

impl Cliente {
    pub fn desde(cfg: &Cfg) -> Result<Cliente, ErrorOp> {
        let base = cfg.texto("base_url").trim().trim_end_matches('/').to_string();
        let key = cfg.texto("api_key").trim().to_string();
        if base.is_empty() || key.is_empty() {
            return Err(ErrorOp::Config);
        }
        let auth = format!("Basic {}", base64::engine::general_purpose::STANDARD.encode(format!("apikey:{key}")));
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(30))
            .build()
            .map_err(|e| ErrorOp::Otro(e.to_string()))?;
        Ok(Cliente { base, auth, http })
    }

    async fn get(&self, ruta: &str, consulta: &[(&str, String)]) -> Result<Value, ErrorOp> {
        let mut intento = 0;
        loop {
            intento += 1;
            let r = self.http.get(format!("{}{ruta}", self.base))
                .header("Authorization", &self.auth)
                .query(consulta)
                .send()
                .await;
            match r {
                Ok(resp) => {
                    let st = resp.status();
                    if !st.is_success() {
                        return Err(ErrorOp::Http(st.as_u16()));
                    }
                    return resp.json().await.map_err(|e| ErrorOp::Otro(e.to_string()));
                }
                // un reintento ante errores pasajeros de red
                Err(e) if intento == 1 && (e.is_connect() || e.is_timeout()) => {
                    tokio::time::sleep(Duration::from_millis(800)).await;
                }
                Err(e) => return Err(desde_reqwest(e)),
            }
        }
    }

    pub async fn yo(&self) -> Result<Value, ErrorOp> {
        self.get("/api/v3/users/me", &[]).await
    }

    /// Todos los elementos de un listado, siguiendo la paginacion.
    async fn get_todos(&self, ruta: &str, mut consulta: Vec<(&str, String)>) -> Result<Vec<Value>, ErrorOp> {
        consulta.push(("pageSize", "200".into()));
        let mut out = Vec::new();
        let mut pagina = 1;
        loop {
            let mut c = consulta.clone();
            c.push(("offset", pagina.to_string()));
            let datos = self.get(ruta, &c).await?;
            let elems = datos["_embedded"]["elements"].as_array().cloned().unwrap_or_default();
            let total = datos["total"].as_u64().unwrap_or(0) as usize;
            let vacia = elems.is_empty();
            out.extend(elems);
            if vacia || out.len() >= total {
                return Ok(out);
            }
            pagina += 1;
        }
    }

    pub async fn proyectos(&self) -> Result<Vec<Value>, ErrorOp> {
        Ok(self.get_todos("/api/v3/projects", vec![]).await?.iter()
            .filter_map(|p| Some(json!({"id": p["id"].as_i64()?, "nombre": p["name"].as_str().unwrap_or("?")})))
            .collect())
    }

    pub async fn tareas_proyecto(&self, pid: i64) -> Result<Vec<Value>, ErrorOp> {
        Ok(self.get_todos(&format!("/api/v3/projects/{pid}/work_packages"), vec![]).await?
            .iter().filter_map(wp_en_arbol).collect())
    }

    /// Tareas de TODOS los proyectos visibles: por su NUMERO (la exacta), por
    /// texto en el nombre o, sin texto, todas las abiertas (hasta MAX_TODAS).
    pub async fn buscar_wp(&self, texto: &str) -> Result<Vec<Value>, ErrorOp> {
        let t = texto.trim();
        if t.is_empty() {
            let filtros = json!([{"status": {"operator": "o", "values": []}}]).to_string();
            let mut out = Vec::new();
            let mut pagina = 1;
            while out.len() < MAX_TODAS {
                let datos = self.get("/api/v3/work_packages", &[("filters", filtros.clone()), ("pageSize", "200".into()),
                    ("offset", pagina.to_string()), ("sortBy", json!([["subject", "asc"]]).to_string())]).await?;
                let elems = datos["_embedded"]["elements"].as_array().cloned().unwrap_or_default();
                let total = datos["total"].as_u64().unwrap_or(0) as usize;
                out.extend(elems.iter().filter_map(wp_resumen));
                if elems.is_empty() || out.len() >= total {
                    break;
                }
                pagina += 1;
            }
            out.truncate(MAX_TODAS);
            return Ok(out);
        }
        if let Ok(n) = t.trim_start_matches('#').parse::<u64>() {
            return match self.get(&format!("/api/v3/work_packages/{n}"), &[]).await {
                Ok(w) => Ok(wp_resumen(&w).into_iter().collect()),
                // no existe, o es de un proyecto en el que no estas
                Err(ErrorOp::Http(403 | 404)) => Ok(vec![]),
                Err(e) => Err(e),
            };
        }
        let filtros = json!([{"subject": {"operator": "~", "values": [t]}}]).to_string();
        let datos = self.get("/api/v3/work_packages", &[("filters", filtros), ("pageSize", "50".into())]).await?;
        Ok(datos["_embedded"]["elements"].as_array().map(|a| a.iter().filter_map(wp_resumen).collect()).unwrap_or_default())
    }

    /// Las tareas NO cerradas asignadas a quien usa la app (a su nombre, no a
    /// un grupo), para «Tareas asignadas».
    pub async fn asignadas(&self) -> Result<Vec<Value>, ErrorOp> {
        let filtros = json!([{"assignee": {"operator": "=", "values": ["me"]}},
                             {"status": {"operator": "o", "values": []}}]).to_string();
        Ok(self.get_todos("/api/v3/work_packages", vec![("filters", filtros)]).await?
            .iter().filter_map(crate::asignadas::wp_asignada).collect())
    }

    /// Los apuntes de ESE usuario entre dos fechas (incluidas), paginando.
    pub async fn entradas_rango(&self, uid: &str, desde: &str, hasta: &str) -> Result<Vec<Apunte>, ErrorOp> {
        if uid.is_empty() {
            return Err(ErrorOp::Otro("No se pudo identificar tu usuario en ProyectosTIC.".into()));
        }
        let filtros = json!([{"spent_on": {"operator": "<>d", "values": [desde, hasta]}},
                             {"user": {"operator": "=", "values": [uid]}}]).to_string();
        let mut out = Vec::new();
        let mut pagina = 1;
        loop {
            let datos = self.get("/api/v3/time_entries", &[("filters", filtros.clone()),
                                                          ("pageSize", "200".into()),
                                                          ("offset", pagina.to_string())]).await?;
            let elems = datos["_embedded"]["elements"].as_array().cloned().unwrap_or_default();
            let total = datos["total"].as_u64().unwrap_or(0) as usize;
            out.extend(elems.iter().map(apunte));
            if elems.is_empty() || out.len() >= total {
                return Ok(out);
            }
            pagina += 1;
        }
    }

    /// Una peticion que escribe: el codigo y el texto de la respuesta, sin interpretar.
    async fn enviar_crudo(&self, metodo: reqwest::Method, ruta: &str, cuerpo: Option<&Value>) -> Result<(u16, String), ErrorOp> {
        let mut pet = self.http.request(metodo, format!("{}{ruta}", self.base)).header("Authorization", &self.auth);
        if let Some(c) = cuerpo {
            pet = pet.json(c);
        }
        let resp = pet.send().await.map_err(desde_reqwest)?;
        let codigo = resp.status().as_u16();
        // text() decodifica sin fallar (con perdida): si falla es que la
        // conexion se corto al leer el cuerpo (reqwest lo marca como Decode),
        // y entonces tampoco se sabe si se guardo: es Red, no un cuerpo vacio
        let texto = resp.text().await.map_err(|e| ErrorOp::Red(e.to_string()))?;
        Ok((codigo, texto))
    }

    async fn enviar(&self, metodo: reqwest::Method, ruta: &str, cuerpo: Option<&Value>, oks: &[u16]) -> Result<Value, ErrorOp> {
        let (codigo, texto) = self.enviar_crudo(metodo, ruta, cuerpo).await?;
        if !oks.contains(&codigo) {
            if codigo == 401 || codigo >= 500 {
                return Err(ErrorOp::Http(codigo));
            }
            // 403, 422 y compania: el motivo que da ProyectosTIC, en claro
            return Err(ErrorOp::Otro(mensaje_error_apunte(&texto, codigo)));
        }
        Ok(serde_json::from_str(&texto).unwrap_or(Value::Null))
    }

    /// Crea un apunte y devuelve su id (para poder deshacerlo).
    pub async fn crear(&self, fecha: &str, wp_id: &str, horas: f64, comentario: &str,
                       actividad_href: Option<&str>) -> Result<Option<String>, ErrorOp> {
        let mut cuerpo = json!({
            "hours": iso_dur(horas),
            "spentOn": fecha,
            "comment": {"raw": comentario},
            "_links": {"workPackage": {"href": format!("/api/v3/work_packages/{wp_id}")}},
        });
        if let Some(h) = actividad_href {
            cuerpo["_links"]["activity"] = json!({"href": h});
        }
        let r = self.enviar(reqwest::Method::POST, "/api/v3/time_entries", Some(&cuerpo), &[200, 201]).await?;
        Ok(match &r["id"] {
            Value::Number(n) => Some(n.to_string()),
            Value::String(s) => Some(s.clone()),
            _ => None,
        })
    }

    /// Cambia horas y comentario (y la actividad, si se da su href).
    pub async fn actualizar(&self, id: &str, horas: f64, comentario: &str, actividad_href: Option<&str>) -> Result<(), ErrorOp> {
        let mut cuerpo = json!({"hours": iso_dur(horas), "comment": {"raw": comentario}});
        if let Some(h) = actividad_href {
            cuerpo["_links"] = json!({"activity": {"href": h}});
        }
        self.enviar(reqwest::Method::PATCH, &format!("/api/v3/time_entries/{id}"), Some(&cuerpo), &[200, 201]).await?;
        Ok(())
    }

    pub async fn eliminar(&self, id: &str) -> Result<(), ErrorOp> {
        self.enviar(reqwest::Method::DELETE, &format!("/api/v3/time_entries/{id}"), None, &[200, 204]).await?;
        Ok(())
    }

    /// Actividades permitidas en ESA tarea, con su href (formulario de time_entries).
    pub async fn actividades_href(&self, wp_id: &str) -> Result<Vec<(String, String)>, ErrorOp> {
        let cuerpo = json!({"_links": {"workPackage": {"href": format!("/api/v3/work_packages/{wp_id}")}}});
        let datos = self.enviar(reqwest::Method::POST, "/api/v3/time_entries/form", Some(&cuerpo), &[200]).await?;
        let vals = datos["_embedded"]["schema"]["activity"]["_embedded"]["allowedValues"]
            .as_array().cloned().unwrap_or_default();
        Ok(vals.iter().filter_map(|v| {
            let nombre = v["name"].as_str().or_else(|| v["_links"]["self"]["title"].as_str())?;
            let href = v["_links"]["self"]["href"].as_str()?;
            (!nombre.is_empty() && !href.is_empty()).then(|| (nombre.to_string(), href.to_string()))
        }).collect())
    }

    /// Solo los nombres de las actividades de ESA tarea.
    pub async fn actividades(&self, wp_id: &str) -> Result<Vec<String>, ErrorOp> {
        Ok(self.actividades_href(wp_id).await?.into_iter().map(|(n, _)| n).collect())
    }

    // ---- crear tareas ----

    /// Los proyectos en los que ProyectosTIC deja a este usuario crear tareas
    /// (permiso "añadir paquetes de trabajo", que va por proyecto y rol).
    pub async fn proyectos_crear(&self) -> Result<Vec<Value>, ErrorOp> {
        Ok(por_nombre(self.get_todos("/api/v3/projects", vec![]).await?.iter().filter_map(proyecto_crear).collect()))
    }

    /// Los proyectos en los que este usuario puede MODIFICAR tareas (permiso
    /// "editar paquetes de trabajo"). Los proyectos no lo dicen con un enlace,
    /// como el de crear: se pregunta a /api/v3/capabilities.
    pub async fn proyectos_modificar(&self) -> Result<Vec<Value>, ErrorOp> {
        let Some(uid) = self.yo().await?["id"].as_i64() else { return Ok(vec![]) };
        Ok(por_nombre(self.get_todos("/api/v3/capabilities", vec![("filters", filtro_capacidad(uid, "work_packages/update"))]).await?
            .iter().filter_map(proyecto_de_capacidad).collect()))
    }

    /// Las personas a las que ProyectosTIC deja asignar tareas en el proyecto
    /// (sus miembros con un rol asignable), por nombre.
    pub async fn asignables(&self, pid: i64) -> Result<Vec<Value>, ErrorOp> {
        let todos = self.get_todos(&format!("/api/v3/projects/{pid}/available_assignees"), vec![]).await?;
        Ok(ordenar_asignables(todos.iter().filter_map(asignable_de).collect()))
    }

    /// Peticion que crea, valida o cambia una tarea: lo que diga ProyectosTIC,
    /// con su motivo en claro ('motivo') si no la acepta (422, 403, 404, 409).
    async fn enviar_tarea(&self, metodo: reqwest::Method, ruta: &str, cuerpo: &Value, oks: &[u16],
                          motivo: fn(&str, u16) -> String) -> Result<Value, ErrorOp> {
        let (codigo, texto) = self.enviar_crudo(metodo, ruta, Some(cuerpo)).await?;
        match codigo {
            c if oks.contains(&c) => Ok(serde_json::from_str(&texto).unwrap_or(Value::Null)),
            401 => Err(ErrorOp::Http(401)),
            c if c >= 500 => Err(ErrorOp::Http(c)),
            c => Err(ErrorOp::Otro(motivo(&texto, c))),
        }
    }

    /// El "formulario" de crear tarea: NO crea nada. Dice que tipos admite el
    /// proyecto, los valores por defecto y que le falta al cuerpo para valer.
    pub async fn formulario_tarea(&self, cuerpo: &Value) -> Result<Value, ErrorOp> {
        self.enviar_tarea(reqwest::Method::POST, "/api/v3/work_packages/form", cuerpo, &[200], mensaje_error).await
    }

    /// Crea la tarea y devuelve lo que ProyectosTIC ha guardado. 'avisar':
    /// con los avisos de siempre a quien siga el proyecto; al duplicar un
    /// arbol entero se crean sin avisos (notify=false), que serian decenas.
    pub async fn crear_tarea(&self, cuerpo: &Value, avisar: bool) -> Result<Value, ErrorOp> {
        let ruta = if avisar { "/api/v3/work_packages" } else { "/api/v3/work_packages?notify=false" };
        self.enviar_tarea(reqwest::Method::POST, ruta, cuerpo, &[200, 201], mensaje_error).await
    }

    // ---- modificar y duplicar tareas ----

    /// Una tarea tal como esta en ProyectosTIC (la respuesta entera).
    pub async fn tarea(&self, id: i64) -> Result<Value, ErrorOp> {
        self.get(&format!("/api/v3/work_packages/{id}"), &[]).await
    }

    /// El "formulario" de MODIFICAR una tarea: no cambia nada; dice que campos
    /// deja tocar ProyectosTIC a este usuario (schema.<campo>.writable).
    pub async fn formulario_cambio(&self, id: i64, version: i64) -> Result<Value, ErrorOp> {
        self.enviar_tarea(reqwest::Method::POST, &format!("/api/v3/work_packages/{id}/form"),
                          &json!({"lockVersion": version}), &[200], mensaje_error_cambio).await
    }

    /// Cambia una tarea (solo lo que va en el cuerpo) y devuelve como queda.
    pub async fn modificar_tarea(&self, id: i64, cuerpo: &Value) -> Result<Value, ErrorOp> {
        self.enviar_tarea(reqwest::Method::PATCH, &format!("/api/v3/work_packages/{id}"), cuerpo, &[200],
                          mensaje_error_cambio).await
    }

    /// Los estados de ProyectosTIC que cuentan como "cerrada".
    pub async fn estados_cerrados(&self) -> Result<HashSet<i64>, ErrorOp> {
        Ok(self.get_todos("/api/v3/statuses", vec![]).await?.iter()
            .filter(|s| s["isClosed"].as_bool().unwrap_or(false))
            .filter_map(|s| s["id"].as_i64()).collect())
    }

    /// Todas las tareas que cuelgan de 'id', a cualquier nivel, abiertas y
    /// cerradas (con el filtro puesto no se aplica el de "solo abiertas").
    /// Nivel a nivel, primero las de arriba. None si pasan de 'tope'; y un
    /// error si bajan mas de MAX_NIVELES (no se da por completo un arbol cortado).
    pub async fn descendientes(&self, id: i64, tope: usize) -> Result<Option<Vec<Value>>, ErrorOp> {
        let mut out: Vec<Value> = Vec::new();
        let mut vistas: HashSet<i64> = HashSet::from([id]);
        let mut nivel = vec![id];
        // una vuelta de mas: solo para saber si las del ultimo nivel tienen hijas
        for vuelta in 0..=MAX_NIVELES {
            let mut siguiente = Vec::new();
            for trozo in nivel.chunks(40) {
                let filtros = filtro_hijas(trozo);
                for w in self.get_todos("/api/v3/work_packages", vec![("filters", filtros)]).await? {
                    let Some(n) = w["id"].as_i64() else { continue };
                    if !vistas.insert(n) {
                        continue;
                    }
                    if vuelta == MAX_NIVELES {
                        return Err(ErrorOp::Otro(format!(
                            "De esta tarea cuelgan tareas a más de {MAX_NIVELES} niveles: son demasiados para duplicarla desde aquí.")));
                    }
                    if out.len() >= tope {
                        return Ok(None);
                    }
                    siguiente.push(n);
                    out.push(w);
                }
            }
            if siguiente.is_empty() {
                break;
            }
            nivel = siguiente;
        }
        Ok(Some(out))
    }
}

/// Hasta donde se baja buscando las que cuelgan de una tarea.
const MAX_NIVELES: usize = 15;

/// El filtro "las que cuelgan directamente de estas tareas".
pub fn filtro_hijas(ids: &[i64]) -> String {
    json!([{"parent": {"operator": "=", "values": ids.iter().map(|n| n.to_string()).collect::<Vec<_>>()}}]).to_string()
}

/// Un proyecto en el que se pueden crear tareas: ProyectosTIC solo pone el
/// enlace "createWorkPackage" a quien tiene el permiso en ese proyecto.
pub fn proyecto_crear(p: &Value) -> Option<Value> {
    let enlace = |k: &str| p["_links"][k]["href"].as_str().is_some_and(|h| !h.is_empty());
    if !enlace("createWorkPackageImmediately") && !enlace("createWorkPackage") {
        return None;
    }
    Some(json!({"id": p["id"].as_i64()?, "nombre": p["name"].as_str().unwrap_or("?")}))
}

/// El filtro "lo que este usuario puede hacer de esta clase" de /capabilities.
pub fn filtro_capacidad(uid: i64, accion: &str) -> String {
    json!([{"principal": {"operator": "=", "values": [uid.to_string()]}},
           {"action": {"operator": "=", "values": [accion]}}]).to_string()
}

/// El proyecto de un permiso de /capabilities (None si no va por proyecto).
pub fn proyecto_de_capacidad(c: &Value) -> Option<Value> {
    let ctx = &c["_links"]["context"];
    if !ctx["href"].as_str()?.contains("/projects/") {
        return None;
    }
    Some(json!({"id": id_de_href(&ctx["href"])?, "nombre": ctx["title"].as_str().unwrap_or("?")}))
}

/// ".../api/v3/types/7" -> 7
pub fn id_de_href(v: &Value) -> Option<i64> {
    v.as_str()?.trim_end_matches('/').rsplit('/').next()?.parse().ok()
}

/// El color de un tipo, solo si es un color de verdad (va a un style).
fn color_valido(c: &str) -> &str {
    let hex = c.strip_prefix('#').unwrap_or("-");
    if [3, 4, 6, 8].contains(&hex.len()) && hex.chars().all(|x| x.is_ascii_hexdigit()) { c } else { "" }
}

/// Los mensajes de un error de ProyectosTIC (uno, o varios juntos).
fn mensajes_de(v: &Value) -> Vec<String> {
    let varios: Vec<String> = v["_embedded"]["errors"].as_array()
        .map(|a| a.iter().filter_map(|x| x["message"].as_str()).map(String::from).collect())
        .unwrap_or_default();
    if !varios.is_empty() {
        return varios;
    }
    v["message"].as_str().filter(|m| !m.trim().is_empty()).map(|m| vec![m.to_string()]).unwrap_or_default()
}

/// Lo que dice ProyectosTIC en su respuesta de error; si no dice nada, 'si_no'.
fn motivo_o(texto: &str, si_no: String) -> String {
    let msgs = serde_json::from_str::<Value>(texto).map(|v| mensajes_de(&v)).unwrap_or_default();
    if msgs.is_empty() { si_no } else { msgs.join(" ") }
}

/// Por que ProyectosTIC no ha aceptado una tarea, para el usuario.
pub fn mensaje_error(texto: &str, codigo: u16) -> String {
    match codigo {
        403 => "ProyectosTIC no te deja crear tareas en este proyecto.".into(),
        404 => "ProyectosTIC no encuentra el proyecto (o la tarea de la que cuelga): ya no existe o no lo ves.".into(),
        _ => motivo_o(texto, format!("ProyectosTIC no ha aceptado la tarea (error {codigo}).")),
    }
}

/// Por que ProyectosTIC no ha aceptado un apunte (crearlo, cambiarlo,
/// borrarlo o pedir sus actividades): el mensaje de su respuesta, no el JSON
/// crudo; si no trae ninguno, "Error 422: " y el principio de la respuesta.
pub fn mensaje_error_apunte(texto: &str, codigo: u16) -> String {
    match codigo {
        403 => "ProyectosTIC no te deja imputar ni cambiar horas en esta tarea (403): pide permiso en su proyecto.".into(),
        404 => "ProyectosTIC no encuentra el apunte o la tarea (404): ya no existe o no la ves.".into(),
        _ => {
            let corto: String = texto.chars().take(200).collect();
            motivo_o(texto, format!("Error {codigo}: {corto}").trim_end().to_string())
        }
    }
}

/// Por que ProyectosTIC no ha aceptado el cambio de una tarea.
pub fn mensaje_error_cambio(texto: &str, codigo: u16) -> String {
    match codigo {
        403 => "ProyectosTIC no te deja modificar esta tarea.".into(),
        404 => "ProyectosTIC no encuentra la tarea: ya no existe o no la ves.".into(),
        409 => "Alguien ha cambiado la tarea mientras tanto. Vuelve a abrirla para ver cómo está y repite el cambio.".into(),
        _ => motivo_o(texto, format!("ProyectosTIC no ha aceptado el cambio (error {codigo}).")),
    }
}

/// Una persona a la que se le puede asignar una tarea (None si es un grupo u
/// otra cosa: de momento solo se asigna a personas).
pub fn asignable_de(x: &Value) -> Option<Value> {
    if x["_type"].as_str() != Some("User") {
        return None;
    }
    Some(json!({"id": x["id"].as_i64()?, "nombre": x["name"].as_str().unwrap_or("?")}))
}

/// Por nombre (sin distinguir mayusculas) y, a igualdad, por numero.
pub fn ordenar_asignables(ps: Vec<Value>) -> Vec<Value> {
    por_nombre(ps)
}

/// Por orden alfabetico del nombre, sin distinguir mayusculas ni tildes
/// («Área» junto a «Archivo»), y a igualdad por numero. Los proyectos de
/// Nueva tarea y Modificar llegan en el orden de ProyectosTIC, que no es este.
pub fn por_nombre(mut ps: Vec<Value>) -> Vec<Value> {
    ps.sort_by_cached_key(|p| (crate::herramientas::sin_tildes(p["nombre"].as_str().unwrap_or("")), p["id"].as_i64().unwrap_or(0)));
    ps
}

/// Lo que se manda para crear (o validar) una tarea. Solo el titulo y el
/// proyecto son obligatorios; lo demas toma los valores por defecto.
pub fn cuerpo_tarea(pid: i64, titulo: &str, tipo: Option<i64>, padre: Option<i64>, descripcion: &str,
                    asignado: Option<&str>) -> Value {
    let mut links = json!({"project": {"href": format!("/api/v3/projects/{pid}")}});
    if let Some(t) = tipo {
        links["type"] = json!({"href": format!("/api/v3/types/{t}")});
    }
    if let Some(p) = padre {
        links["parent"] = json!({"href": format!("/api/v3/work_packages/{p}")});
    }
    if let Some(u) = asignado.filter(|u| !u.is_empty()) {
        links["assignee"] = json!({"href": format!("/api/v3/users/{u}")});
    }
    let mut cuerpo = json!({"subject": titulo, "_links": links});
    if !descripcion.trim().is_empty() {
        cuerpo["description"] = json!({"format": "markdown", "raw": descripcion.trim()});
    }
    cuerpo
}

/// El tiempo estimado de una tarea que se va a crear (sin el, no se manda).
pub fn poner_estimado(cuerpo: &mut Value, horas: Option<f64>) {
    if let Some(h) = horas {
        cuerpo["estimatedTime"] = json!(iso_dur(h));
    }
}

/// "PT1H30M" -> 1.5; sin tiempo (o a cero), None.
fn horas_estimadas(w: &Value) -> Option<f64> {
    w["estimatedTime"].as_str().map(duracion).filter(|h| *h > 0.0)
}

/// ¿Deja ProyectosTIC a este usuario modificar la tarea? (solo entonces le
/// pone el enlace "update").
pub fn es_editable(w: &Value) -> bool {
    ["updateImmediately", "update"].iter().any(|k| w["_links"][*k]["href"].as_str().is_some_and(|h| !h.is_empty()))
}

/// De una tarea de ProyectosTIC, lo que ensena el dialogo de Modificar. Con el
/// formulario de modificarla ('form') se sabe que campos deja tocar; sin el se
/// dan por buenos (lo que no deje, lo dira al guardar).
pub fn datos_tarea(w: &Value, form: Option<&Value>) -> Option<Value> {
    let id = w["id"].as_i64()?;
    let links = &w["_links"];
    let deja = |campo: &str| form.is_none_or(|f| f["_embedded"]["schema"][campo]["writable"].as_bool().unwrap_or(true));
    let padre = id_de_href(&links["parent"]["href"])
        .map(|p| json!({"id": p, "nombre": links["parent"]["title"].as_str().unwrap_or("?")}));
    let asignado = id_de_href(&links["assignee"]["href"])
        .map(|a| json!({"id": a, "nombre": links["assignee"]["title"].as_str().unwrap_or("?")}));
    Some(json!({
        "id": id,
        "titulo": w["subject"].as_str().unwrap_or(""),
        "descripcion": w["description"]["raw"].as_str().unwrap_or(""),
        "estimado": horas_estimadas(w),
        "version": w["lockVersion"].as_i64().unwrap_or(0),
        "proyecto": {"id": id_de_href(&links["project"]["href"]), "nombre": links["project"]["title"].as_str().unwrap_or("")},
        "tipo": links["type"]["title"].as_str().unwrap_or(""),
        "estado": links["status"]["title"].as_str().unwrap_or(""),
        "padre": padre,
        "asignado": asignado,
        "editable": es_editable(w),
        "puede": {"titulo": deja("subject"), "descripcion": deja("description"),
                  "estimado": deja("estimatedTime"), "padre": deja("parent"),
                  "asignado": deja("assignee")},
    }))
}

/// Lo que se manda para modificar una tarea: la version que se leyo (si
/// alguien la cambio despues, ProyectosTIC lo rechaza) y SOLO lo que cambia.
/// estimado / padre / asignado: Some(None) lo quita.
pub fn cuerpo_cambio(version: i64, titulo: Option<&str>, descripcion: Option<&str>, estimado: Option<Option<f64>>,
                     padre: Option<Option<i64>>, asignado: Option<Option<i64>>) -> Value {
    let mut cuerpo = json!({"lockVersion": version});
    if let Some(t) = titulo {
        cuerpo["subject"] = json!(t);
    }
    if let Some(d) = descripcion {
        cuerpo["description"] = json!({"format": "markdown", "raw": d});
    }
    if let Some(e) = estimado {
        cuerpo["estimatedTime"] = json!(e.map(iso_dur));
    }
    if let Some(p) = padre {
        cuerpo["_links"] = json!({"parent": {"href": p.map(|n| format!("/api/v3/work_packages/{n}"))}});
    }
    if let Some(a) = asignado {
        cuerpo["_links"]["assignee"] = json!({"href": a.map(|n| format!("/api/v3/users/{n}"))});
    }
    cuerpo
}

/// Una tarea del arbol que se va a duplicar: su tipo, de cual cuelga, si esta
/// cerrada (su estado esta entre 'cerrados') y su tiempo estimado.
pub fn nodo_plan(w: &Value, cerrados: &HashSet<i64>) -> Option<Value> {
    let links = &w["_links"];
    Some(json!({
        "id": w["id"].as_i64()?,
        "nombre": w["subject"].as_str().unwrap_or("?"),
        "padre_id": id_de_href(&links["parent"]["href"]),
        "tipo": {"id": id_de_href(&links["type"]["href"]), "nombre": links["type"]["title"].as_str().unwrap_or("")},
        "cerrada": id_de_href(&links["status"]["href"]).is_some_and(|s| cerrados.contains(&s)),
        "estimado": horas_estimadas(w),
    }))
}

/// Lo que se manda para crear la copia de 'origen' en el proyecto 'pid': su
/// descripcion y su prioridad, con el titulo, el tipo y el padre que se digan.
/// El tiempo estimado, solo si se pide (en las que tendran tareas colgando lo
/// calcula ProyectosTIC). Ni asignado, ni fechas, ni estado: nace como nueva.
pub fn cuerpo_copia(origen: &Value, pid: i64, titulo: &str, tipo: Option<i64>, padre: Option<i64>,
                    con_estimado: bool) -> Value {
    let mut cuerpo = cuerpo_tarea(pid, titulo, tipo, padre, origen["description"]["raw"].as_str().unwrap_or(""), None);
    if let Some(p) = origen["_links"]["priority"]["href"].as_str().filter(|h| h.contains("/api/v3/priorities/")) {
        cuerpo["_links"]["priority"] = json!({"href": p});
    }
    if con_estimado {
        poner_estimado(&mut cuerpo, horas_estimadas(origen));
    }
    cuerpo
}

/// Del formulario de crear tarea, lo que pinta el dialogo: los tipos del
/// proyecto (con su color), el que viene por defecto, si la tarea se le puede
/// asignar al usuario (se valida con el puesto) y lo que ProyectosTIC pide de
/// mas y la app no rellena (campos propios obligatorios).
pub fn opciones_tarea(form: &Value) -> Value {
    let esquema = &form["_embedded"]["schema"]["type"];
    let mut tipos: Vec<Value> = esquema["_embedded"]["allowedValues"].as_array().map(|a| a.iter().filter_map(|t| {
        Some(json!({"id": t["id"].as_i64()?, "nombre": t["name"].as_str().unwrap_or("?"),
                    "color": color_valido(t["color"].as_str().unwrap_or("")),
                    "hito": t["isMilestone"].as_bool().unwrap_or(false)}))
    }).collect()).unwrap_or_default();
    if tipos.is_empty() {
        // solo enlazados (sin incrustar): el nombre y el numero, sin color
        tipos = esquema["_links"]["allowedValues"].as_array().map(|a| a.iter().filter_map(|t| {
            Some(json!({"id": id_de_href(&t["href"])?, "nombre": t["title"].as_str().unwrap_or("?"), "color": "", "hito": false}))
        }).collect()).unwrap_or_default();
    }
    let vacio = Map::new();
    let errores = form["_embedded"]["validationErrors"].as_object().unwrap_or(&vacio);
    let faltan: Vec<String> = errores.iter().filter(|(k, _)| k.as_str() != "assignee" && k.as_str() != "subject")
        .flat_map(|(_, v)| mensajes_de(v)).collect();
    json!({"tipos": tipos,
           "tipo": id_de_href(&form["_embedded"]["payload"]["_links"]["type"]["href"]),
           "asignable": !errores.contains_key("assignee"),
           // el tiempo estimado se puede poner salvo que el formulario diga que no
           "estimable": form["_embedded"]["schema"]["estimatedTime"]["writable"].as_bool().unwrap_or(true),
           "faltan": faltan})
}

/// "Buscar en todo" sin texto: tope de tareas que se traen.
pub const MAX_TODAS: usize = 1000;

/// Lo que se enseña de una tarea: id, nombre, su proyecto y su tarea padre.
pub fn wp_resumen(w: &Value) -> Option<Value> {
    let id = w["id"].as_i64()?;
    Some(json!({"id": id, "nombre": w["subject"].as_str().unwrap_or("?"),
                "proyecto": w["_links"]["project"]["title"].as_str().unwrap_or(""),
                "padre": w["_links"]["parent"]["title"].as_str().unwrap_or("")}))
}

/// Una tarea de la lista de un proyecto: el resumen y, para pintarlas en
/// arbol, el numero de la tarea de la que cuelga (null si cuelga del proyecto).
pub fn wp_en_arbol(w: &Value) -> Option<Value> {
    let mut t = wp_resumen(w)?;
    t["padre_id"] = json!(id_de_href(&w["_links"]["parent"]["href"]));
    Some(t)
}

/// 3.5 -> "PT3H30M" (como _iso_dur).
pub fn iso_dur(horas: f64) -> String {
    let total = (horas * 60.0).round() as i64;
    let (h, m) = (total / 60, total % 60);
    let mut s = String::from("PT");
    if h != 0 {
        s += &format!("{h}H");
    }
    if m != 0 {
        s += &format!("{m}M");
    }
    if s == "PT" { "PT0H".into() } else { s }
}

/// La actividad 'nombre' entre las de la tarea: igual (sin mayusculas) o,
/// si no, la que la contenga (como _actividad_href).
pub fn elegir_actividad<'a>(acts: &'a [(String, String)], nombre: &str) -> Option<&'a str> {
    let n = nombre.to_lowercase();
    acts.iter().find(|(a, _)| a.to_lowercase() == n)
        .or_else(|| acts.iter().find(|(a, _)| a.to_lowercase().contains(&n)))
        .map(|(_, h)| h.as_str())
}

/// "PT3H30M" -> 3.5; "P1DT6H" -> 30 (como _parse_horas). Semanas (168 h),
/// dias (24 h), horas, minutos y segundos; años y meses no se cuentan (no
/// tienen horas fijas y ProyectosTIC no los usa). La M antes de la T es un mes.
pub fn duracion(iso: &str) -> f64 {
    let mut horas = 0.0;
    let mut tras_t = false;
    let mut numero = String::new();
    for c in iso.trim().chars() {
        match c {
            'T' | 't' => {
                tras_t = true;
                numero.clear();
            }
            '0'..='9' | '.' | ',' => numero.push(if c == ',' { '.' } else { c }),
            _ => {
                let n: f64 = numero.parse().unwrap_or(0.0);
                numero.clear();
                horas += match (c.to_ascii_uppercase(), tras_t) {
                    ('W', false) => n * 168.0,
                    ('D', false) => n * 24.0,
                    ('H', true) => n,
                    ('M', true) => n / 60.0,
                    ('S', true) => n / 3600.0,
                    _ => 0.0,
                };
            }
        }
    }
    redondear(horas, 4)
}

fn apunte(e: &Value) -> Apunte {
    let links = &e["_links"];
    let wp = &links["workPackage"];
    let href = wp["href"].as_str().unwrap_or("");
    Apunte {
        id: match &e["id"] { Value::Number(n) => n.to_string(), Value::String(s) => s.clone(), _ => String::new() },
        wp_id: href.trim_end_matches('/').rsplit('/').next().unwrap_or("").to_string(),
        horas: duracion(e["hours"].as_str().unwrap_or("")),
        wp_titulo: wp["title"].as_str().unwrap_or("?").to_string(),
        comentario: e["comment"]["raw"].as_str().unwrap_or("").to_string(),
        actividad: links["activity"]["title"].as_str().unwrap_or("").to_string(),
        fecha: e["spentOn"].as_str().unwrap_or("").to_string(),
        destino: String::new(),
    }
}

/// ¿Responde la web publica de la UGR? (sin Internet vs fuera de la UGR)
pub async fn hay_internet() -> bool {
    matches!(tokio::time::timeout(Duration::from_secs(3), tokio::net::TcpStream::connect("www.ugr.es:443")).await,
             Ok(Ok(_)))
}

/// Por que no se pudo leer ProyectosTIC, para el usuario (diagnostico_conexion).
pub async fn diagnostico(e: &ErrorOp) -> Value {
    let d = |tipo: &str, titulo: &str, texto: &str| json!({"tipo": tipo, "titulo": titulo, "texto": texto});
    match e {
        ErrorOp::Config => d("config", "Falta la conexión con ProyectosTIC",
            "La configuración no tiene la dirección o la API key. Ponlas en el asistente o restaura una copia de seguridad."),
        ErrorOp::Http(401) => d("clave", "ProyectosTIC no acepta tu API key",
            "Ha caducado o se ha revocado. Genera una nueva en ProyectosTIC (tu avatar → Mi cuenta → Tokens de acceso → API) y ponla en el asistente."),
        ErrorOp::Http(403) => d("permiso", "ProyectosTIC no te deja ver tus horas (403)",
            "Tu usuario no tiene permiso. Consúltalo con quien administra ProyectosTIC."),
        ErrorOp::Http(c) if *c >= 500 => d("servidor", &format!("ProyectosTIC no responde bien (error {c})"),
            "Es un problema del servidor, no de tu equipo. Prueba de nuevo en un rato."),
        ErrorOp::Red(_) => {
            if hay_internet().await {
                d("vpn", "No llego a ProyectosTIC",
                  "La web de la UGR sí responde, pero ProyectosTIC no. Si estás fuera de la UGR, conecta la VPN; si ya estás dentro, ProyectosTIC puede estar caído: prueba en un rato.")
            } else {
                d("internet", "Sin conexión a Internet", "Este equipo no llega a Internet. Revisa el cable, el wifi o la red.")
            }
        }
        otro => d("otro", "No se pudo leer ProyectosTIC", &otro.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};

    #[test]
    fn proyectos_por_orden_alfabetico() {
        let ps = vec![json!({"id": 3, "nombre": "Sistemas"}), json!({"id": 1, "nombre": "Área de Redes"}),
                      json!({"id": 9, "nombre": "aplicaciones"}), json!({"id": 2, "nombre": "Archivo"})];
        let nombres: Vec<String> = por_nombre(ps).iter().map(|p| p["nombre"].as_str().unwrap().to_string()).collect();
        assert_eq!(nombres, ["aplicaciones", "Archivo", "Área de Redes", "Sistemas"]);
    }

    type Responder = Box<dyn Fn(&str) -> Option<(u16, String)> + Send>;

    /// Un ProyectosTIC de mentira en 127.0.0.1 (no sale a la red): a cada
    /// peticion responde lo que diga 'responder' segun la ruta, o corta la
    /// conexion sin responder (None). Devuelve un Cliente que apunta a el.
    fn servidor_local(responder: Responder) -> Cliente {
        servidor_con(responder, false)
    }

    /// Como servidor_local, pero si 'cortar_cuerpo' manda las cabeceras
    /// prometiendo mas cuerpo del que envia y cierra: un corte al leerlo.
    fn servidor_con(responder: Responder, cortar_cuerpo: bool) -> Cliente {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let puerto = l.local_addr().unwrap().port();
        std::thread::spawn(move || {
            for c in l.incoming() {
                let Ok(mut c) = c else { break };
                let mut buf = Vec::new();
                let mut trozo = [0u8; 4096];
                // la cabecera entera y el cuerpo (Content-Length)
                let ruta = loop {
                    let Ok(n) = c.read(&mut trozo) else { break None };
                    if n == 0 { break None }
                    buf.extend_from_slice(&trozo[..n]);
                    let texto = String::from_utf8_lossy(&buf).to_string();
                    let Some(fin) = texto.find("\r\n\r\n") else { continue };
                    let largo = texto[..fin].lines().find_map(|l| {
                        let (k, v) = l.split_once(':')?;
                        k.eq_ignore_ascii_case("content-length").then(|| v.trim().parse::<usize>().ok())?
                    }).unwrap_or(0);
                    if buf.len() >= fin + 4 + largo {
                        break texto.lines().next().and_then(|l| l.split(' ').nth(1)).map(String::from);
                    }
                };
                let Some(ruta) = ruta else { continue };
                if let Some((codigo, cuerpo)) = responder(&ruta) {
                    let _ = write!(c, "HTTP/1.1 {codigo} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{cuerpo}",
                                   cuerpo.len() + if cortar_cuerpo { 100 } else { 0 });
                }
                // None: se cierra sin responder, como un corte a mitad
            }
        });
        let cfg = Cfg(json!({"base_url": format!("http://127.0.0.1:{puerto}"), "api_key": "x"}).as_object().cloned().unwrap());
        Cliente::desde(&cfg).unwrap()
    }

    fn esperar<T>(f: impl std::future::Future<Output = T>) -> T {
        tauri::async_runtime::block_on(f)
    }

    #[test]
    fn un_corte_tras_mandar_la_peticion_es_de_red() {
        // la peticion llega y la conexion se corta antes de la respuesta: no se
        // sabe si se creo, asi que es Red (quien escribe avisa de no repetir)
        let cli = servidor_local(Box::new(|_| None));
        match esperar(cli.crear_tarea(&json!({"subject": "x"}), true)) {
            Err(ErrorOp::Red(_)) => {}
            otro => panic!("deberia ser Red: {otro:?}"),
        }
        match esperar(cli.crear("2026-11-27", "11754", 1.0, "", None)) {
            Err(ErrorOp::Red(_)) => {}
            otro => panic!("deberia ser Red: {otro:?}"),
        }
    }

    #[test]
    fn un_corte_al_leer_la_respuesta_es_de_red() {
        // llegan las cabeceras (201) y la conexion se corta a mitad del cuerpo:
        // tampoco se sabe que se guardo, asi que es Red, no un "creado" sin datos
        let cli = servidor_con(Box::new(|_| Some((201, r#"{"id": 12"#.into()))), true);
        match esperar(cli.crear_tarea(&json!({"subject": "x"}), true)) {
            Err(ErrorOp::Red(_)) => {}
            otro => panic!("deberia ser Red: {otro:?}"),
        }
        match esperar(cli.crear("2026-11-27", "11754", 1.0, "", None)) {
            Err(ErrorOp::Red(_)) => {}
            otro => panic!("deberia ser Red: {otro:?}"),
        }
    }

    #[test]
    fn al_fichar_se_ve_el_motivo_de_proyectostic() {
        let cli = servidor_local(Box::new(|ruta| Some(if ruta.ends_with("/time_entries") {
            (422, r#"{"_type":"Error","errorIdentifier":"urn:openproject-org:api:v3:errors:PropertyConstraintViolation","message":"Actividad no es válida."}"#.into())
        } else if ruta.contains("/time_entries/1") {
            (403, r#"{"_type":"Error","message":"You are not authorized to access this resource."}"#.into())
        } else {
            (404, String::new())
        })));
        let err = esperar(cli.crear("2026-11-27", "11754", 1.0, "", None)).unwrap_err();
        assert_eq!(err.to_string(), "Actividad no es válida.");
        let err = esperar(cli.eliminar("1")).unwrap_err();
        assert!(err.to_string().contains("no te deja imputar"), "{err}");
        let err = esperar(cli.eliminar("2")).unwrap_err();
        assert!(err.to_string().contains("no encuentra el apunte"), "{err}");
    }

    #[test]
    fn el_mensaje_de_un_apunte_rechazado() {
        assert_eq!(mensaje_error_apunte(r#"{"message":"Horas no es válido."}"#, 422), "Horas no es válido.");
        let varios = r#"{"_type":"Error","message":"Multiple field constraints have been violated.","_embedded":{"errors":[{"message":"Actividad no es válida."},{"message":"Horas no es válido."}]}}"#;
        assert_eq!(mensaje_error_apunte(varios, 422), "Actividad no es válida. Horas no es válido.");
        // si no es JSON de ProyectosTIC: el codigo y el principio de la respuesta, como antes
        assert_eq!(mensaje_error_apunte("<html>", 409), "Error 409: <html>");
        assert_eq!(mensaje_error_apunte("", 409), "Error 409:");
        assert!(mensaje_error_apunte("", 403).contains("403"));
    }

    /// Un arbol en cadena (cada tarea, madre de la siguiente) hasta 'hondo'.
    fn arbol_en_cadena(hondo: i64) -> Cliente {
        servidor_local(Box::new(move |ruta| {
            // ?filters=[{"parent":{"operator":"=","values":["5"]}}] (codificado)
            let madre: i64 = ruta.split("values%22%3A%5B%22").nth(1)
                .and_then(|r| r.split("%22").next()).and_then(|n| n.parse().ok()).unwrap_or(0);
            let hijas: Vec<Value> = if madre < hondo { vec![json!({"id": madre + 1})] } else { vec![] };
            Some((200, json!({"total": hijas.len(), "_embedded": {"elements": hijas}}).to_string()))
        }))
    }

    #[test]
    fn un_arbol_demasiado_hondo_no_se_da_por_completo() {
        // 15 niveles por debajo: entero
        let todas = esperar(arbol_en_cadena(15).descendientes(0, 200)).unwrap().unwrap();
        assert_eq!(todas.len(), 15);
        // 17: antes salian 15 sin avisar; ahora se dice
        match esperar(arbol_en_cadena(17).descendientes(0, 200)) {
            Err(ErrorOp::Otro(m)) => assert!(m.contains("niveles"), "{m}"),
            otro => panic!("deberia avisar de los niveles: {otro:?}"),
        }
        // el tope de tareas sigue igual
        assert!(esperar(arbol_en_cadena(15).descendientes(0, 3)).unwrap().is_none());
    }

    #[test]
    fn duraciones() {
        assert_eq!(duracion("PT3H30M"), 3.5);
        assert_eq!(duracion("PT7H"), 7.0);
        assert_eq!(duracion("PT45M"), 0.75);
        assert_eq!(duracion("PT1.5H"), 1.5);
        assert_eq!(duracion(""), 0.0);
        // ProyectosTIC pasa a dias lo que llega a 24 h: hay que sumarlos
        assert_eq!(duracion("P1DT6H"), 30.0);
        assert_eq!(duracion("P1D"), 24.0);
        assert_eq!(duracion("P1W"), 168.0);
        assert_eq!(duracion("P1W1DT8H"), 200.0);
        assert_eq!(duracion("P2DT30M"), 48.5);
        assert_eq!(duracion("PT1H30M36S"), 1.51);
        // la M antes de la T es un mes, no minutos
        assert_eq!(duracion("P1M"), 0.0);
        assert_eq!(duracion("P0D"), 0.0);
    }

    #[test]
    fn duraciones_hacia_la_api() {
        assert_eq!(iso_dur(3.5), "PT3H30M");
        assert_eq!(iso_dur(7.0), "PT7H");
        assert_eq!(iso_dur(0.25), "PT15M");
        assert_eq!(iso_dur(0.0), "PT0H");
        assert_eq!(duracion(&iso_dur(6.75)), 6.75);
    }

    #[test]
    fn la_actividad_se_elige_como_en_python() {
        let acts = vec![("Actuaciones técnicas".to_string(), "/a/1".to_string()),
                        ("Formación".to_string(), "/a/2".to_string()),
                        ("Asuntos propios".to_string(), "/a/3".to_string())];
        assert_eq!(elegir_actividad(&acts, "formación"), Some("/a/2"));
        assert_eq!(elegir_actividad(&acts, "Asuntos"), Some("/a/3"));
        assert_eq!(elegir_actividad(&acts, "soporte"), None);
    }

    #[test]
    fn un_apunte_de_la_api() {
        let e = json!({"id": 64077, "hours": "PT4H", "spentOn": "2026-11-11",
                       "comment": {"raw": "Servicio de Guardia"},
                       "_links": {"workPackage": {"href": "/api/v3/work_packages/11754", "title": "[2026_ATE] Mantenimientos"},
                                  "activity": {"title": "Formación"}}});
        let a = apunte(&e);
        assert_eq!((a.id.as_str(), a.wp_id.as_str(), a.horas, a.actividad.as_str()), ("64077", "11754", 4.0, "Formación"));
    }

    #[test]
    fn las_tareas_de_un_proyecto_dicen_de_cual_cuelgan() {
        let hija = json!({"id": 7, "subject": "Hija", "_links": {
            "project": {"title": "ATE"}, "parent": {"href": "/api/v3/work_packages/5", "title": "Madre"}}});
        assert_eq!(wp_en_arbol(&hija).unwrap(),
                   json!({"id": 7, "nombre": "Hija", "proyecto": "ATE", "padre": "Madre", "padre_id": 5}));
        // la que cuelga del proyecto: el enlace viene sin href
        let raiz = json!({"id": 5, "subject": "Madre", "_links": {"parent": {"href": null}}});
        assert_eq!(wp_en_arbol(&raiz).unwrap()["padre_id"], Value::Null);
        assert_eq!(wp_en_arbol(&json!({"id": 6, "subject": "Sin enlaces"})).unwrap()["padre_id"], Value::Null);
    }

    #[test]
    fn donde_se_puede_modificar_lo_dicen_los_permisos() {
        let f: Value = serde_json::from_str(&filtro_capacidad(567, "work_packages/update")).unwrap();
        assert_eq!(f, json!([{"principal": {"operator": "=", "values": ["567"]}},
                             {"action": {"operator": "=", "values": ["work_packages/update"]}}]));
        let de_proyecto = json!({"_links": {"action": {"href": "/api/v3/actions/work_packages/update"},
                                            "context": {"href": "/api/v3/projects/123", "title": "ATE"}}});
        let global = json!({"_links": {"context": {"href": "/api/v3/capabilities/context/global", "title": "Global"}}});
        assert_eq!(proyecto_de_capacidad(&de_proyecto), Some(json!({"id": 123, "nombre": "ATE"})));
        assert_eq!(proyecto_de_capacidad(&global), None);
        assert_eq!(proyecto_de_capacidad(&json!({})), None);
    }

    #[test]
    fn solo_se_crea_donde_proyectostic_deja() {
        let con = json!({"id": 42, "name": "ATE", "_links": {"createWorkPackage": {"href": "/api/v3/projects/42/work_packages/form", "method": "post"},
                                                           "createWorkPackageImmediately": {"href": "/api/v3/projects/42/work_packages", "method": "post"}}});
        let sin = json!({"id": 43, "name": "Sistemas", "_links": {"self": {"href": "/api/v3/projects/43"}}});
        assert_eq!(proyecto_crear(&con), Some(json!({"id": 42, "nombre": "ATE"})));
        assert_eq!(proyecto_crear(&sin), None);
    }

    #[test]
    fn el_cuerpo_de_una_tarea_nueva() {
        // lo minimo: titulo y proyecto
        assert_eq!(cuerpo_tarea(42, "Renovar certificado", None, None, "  ", None),
                   json!({"subject": "Renovar certificado", "_links": {"project": {"href": "/api/v3/projects/42"}}}));
        // con todo
        let c = cuerpo_tarea(42, "Renovar certificado", Some(7), Some(11754), "Caduca el 30.\n", Some("5"));
        assert_eq!(c["_links"]["type"]["href"], "/api/v3/types/7");
        assert_eq!(c["_links"]["parent"]["href"], "/api/v3/work_packages/11754");
        assert_eq!(c["_links"]["assignee"]["href"], "/api/v3/users/5");
        assert_eq!(c["description"], json!({"format": "markdown", "raw": "Caduca el 30."}));
    }

    #[test]
    fn las_opciones_salen_del_formulario() {
        let form = json!({"_type": "Form", "_embedded": {
            "payload": {"subject": "-", "_links": {"type": {"href": "/api/v3/types/1", "title": "Tarea"}}},
            "schema": {"type": {"_embedded": {"allowedValues": [
                {"id": 1, "name": "Tarea", "color": "#1A67A3", "isMilestone": false},
                {"id": 2, "name": "Hito", "color": "javascript:alert(1)", "isMilestone": true}]}}},
            "validationErrors": {
                "assignee": {"message": "Asignado a no es válido."},
                "customField12": {"errorIdentifier": "urn:openproject-org:api:v3:errors:MultipleErrors",
                                  "_embedded": {"errors": [{"message": "Servicio no puede estar en blanco."}]}}}}});
        let o = opciones_tarea(&form);
        assert_eq!(o["tipos"], json!([{"id": 1, "nombre": "Tarea", "color": "#1A67A3", "hito": false},
                                      {"id": 2, "nombre": "Hito", "color": "", "hito": true}]));
        assert_eq!(o["tipo"], 1);
        assert_eq!(o["asignable"], false);
        assert_eq!(o["faltan"], json!(["Servicio no puede estar en blanco."]));
        // sin errores y con los tipos solo enlazados
        let form = json!({"_embedded": {"payload": {"_links": {"type": {"href": "/api/v3/types/3"}}},
            "schema": {"type": {"_links": {"allowedValues": [{"href": "/api/v3/types/3", "title": "Fase"}]}}},
            "validationErrors": {}}});
        let o = opciones_tarea(&form);
        assert_eq!(o["tipos"], json!([{"id": 3, "nombre": "Fase", "color": "", "hito": false}]));
        assert_eq!((o["asignable"].clone(), o["faltan"].clone()), (json!(true), json!([])));
        assert_eq!(o["estimable"], true);
        let form = json!({"_embedded": {"schema": {"estimatedTime": {"writable": false}}}});
        assert_eq!(opciones_tarea(&form)["estimable"], false);
    }

    fn tarea_de_ejemplo() -> Value {
        json!({"id": 7, "subject": "Hija", "lockVersion": 4, "estimatedTime": "PT1H30M",
               "description": {"format": "markdown", "raw": "Lo que hay que hacer."},
               "_links": {"project": {"href": "/api/v3/projects/42", "title": "ATE"},
                          "type": {"href": "/api/v3/types/3", "title": "Fase"},
                          "status": {"href": "/api/v3/statuses/12", "title": "Cerrada"},
                          "priority": {"href": "/api/v3/priorities/8", "title": "Normal"},
                          "assignee": {"href": "/api/v3/users/5", "title": "Otra persona"},
                          "parent": {"href": "/api/v3/work_packages/5", "title": "Madre"},
                          "updateImmediately": {"href": "/api/v3/work_packages/7", "method": "patch"}}})
    }

    #[test]
    fn lo_que_se_ve_de_una_tarea_al_modificarla() {
        let w = tarea_de_ejemplo();
        let form = json!({"_embedded": {"schema": {"subject": {"writable": true}, "parent": {"writable": false}}}});
        assert_eq!(datos_tarea(&w, Some(&form)).unwrap(), json!({
            "id": 7, "titulo": "Hija", "descripcion": "Lo que hay que hacer.", "estimado": 1.5, "version": 4,
            "proyecto": {"id": 42, "nombre": "ATE"}, "tipo": "Fase", "estado": "Cerrada",
            "padre": {"id": 5, "nombre": "Madre"}, "asignado": {"id": 5, "nombre": "Otra persona"}, "editable": true,
            "puede": {"titulo": true, "descripcion": true, "estimado": true, "padre": false, "asignado": true}}));
        // sin permiso para modificarla (sin enlace "update"), sin padre y sin tiempo
        let suelta = json!({"id": 9, "subject": "Suelta", "lockVersion": 0, "estimatedTime": null,
                            "_links": {"parent": {"href": null}}});
        let d = datos_tarea(&suelta, None).unwrap();
        assert_eq!((d["editable"].clone(), d["padre"].clone(), d["estimado"].clone(), d["puede"]["padre"].clone()),
                   (json!(false), Value::Null, Value::Null, json!(true)));
        assert_eq!(d["asignado"], Value::Null);
        // el formulario dice si deja cambiar a quien esta asignada
        let form = json!({"_embedded": {"schema": {"assignee": {"writable": false}}}});
        assert_eq!(datos_tarea(&w, Some(&form)).unwrap()["puede"]["asignado"], json!(false));
    }

    #[test]
    fn a_quien_se_puede_asignar() {
        // solo personas (los grupos, fuera), por nombre sin distinguir mayusculas
        let lista = [json!({"_type": "User", "id": 9, "name": "zoe Ruiz"}),
                     json!({"_type": "Group", "id": 30, "name": "Area de Sistemas"}),
                     json!({"_type": "User", "id": 5, "name": "Ana Lopez"}),
                     json!({"_type": "User", "name": "Sin numero"}),
                     json!({"_type": "User", "id": 7})];
        let ps = ordenar_asignables(lista.iter().filter_map(asignable_de).collect());
        assert_eq!(ps, vec![json!({"id": 7, "nombre": "?"}), json!({"id": 5, "nombre": "Ana Lopez"}),
                            json!({"id": 9, "nombre": "zoe Ruiz"})]);
    }

    #[test]
    fn solo_se_manda_lo_que_cambia() {
        assert_eq!(cuerpo_cambio(4, None, None, None, Some(Some(12)), None),
                   json!({"lockVersion": 4, "_links": {"parent": {"href": "/api/v3/work_packages/12"}}}));
        // quitarle el padre y el tiempo estimado: a null
        assert_eq!(cuerpo_cambio(4, Some("Otro"), Some(""), Some(None), Some(None), None),
                   json!({"lockVersion": 4, "subject": "Otro", "description": {"format": "markdown", "raw": ""},
                          "estimatedTime": null, "_links": {"parent": {"href": null}}}));
        assert_eq!(cuerpo_cambio(4, None, None, Some(Some(0.5)), None, None), json!({"lockVersion": 4, "estimatedTime": "PT30M"}));
        // a quien se asigna: sola, con el padre, y a null para dejarla sin asignar
        assert_eq!(cuerpo_cambio(4, None, None, None, None, Some(Some(9))),
                   json!({"lockVersion": 4, "_links": {"assignee": {"href": "/api/v3/users/9"}}}));
        assert_eq!(cuerpo_cambio(4, None, None, None, Some(Some(12)), Some(None)),
                   json!({"lockVersion": 4, "_links": {"parent": {"href": "/api/v3/work_packages/12"},
                                                       "assignee": {"href": null}}}));
    }

    #[test]
    fn por_que_no_se_guardo_el_cambio() {
        assert!(mensaje_error_cambio("", 403).contains("no te deja modificar"));
        assert!(mensaje_error_cambio("", 404).contains("no encuentra la tarea"));
        assert!(mensaje_error_cambio("", 409).contains("mientras tanto"));
        assert_eq!(mensaje_error_cambio(r#"{"message":"Padre no es válido."}"#, 422), "Padre no es válido.");
        assert_eq!(mensaje_error_cambio("<html>", 422), "ProyectosTIC no ha aceptado el cambio (error 422).");
    }

    #[test]
    fn el_arbol_que_se_duplica() {
        let cerrados = HashSet::from([12]);
        assert_eq!(nodo_plan(&tarea_de_ejemplo(), &cerrados).unwrap(),
                   json!({"id": 7, "nombre": "Hija", "padre_id": 5, "tipo": {"id": 3, "nombre": "Fase"},
                          "cerrada": true, "estimado": 1.5}));
        let n = nodo_plan(&json!({"id": 5, "subject": "Madre"}), &cerrados).unwrap();
        assert_eq!((n["padre_id"].clone(), n["cerrada"].clone(), n["estimado"].clone()), (Value::Null, json!(false), Value::Null));
        assert_eq!(filtro_hijas(&[5, 7]), r#"[{"parent":{"operator":"=","values":["5","7"]}}]"#);
    }

    #[test]
    fn la_copia_de_una_tarea() {
        let w = tarea_de_ejemplo();
        // descripcion, prioridad y tiempo estimado; ni asignado ni estado
        assert_eq!(cuerpo_copia(&w, 50, "Hija (copia)", Some(3), Some(900), true),
                   json!({"subject": "Hija (copia)", "estimatedTime": "PT1H30M",
                          "description": {"format": "markdown", "raw": "Lo que hay que hacer."},
                          "_links": {"project": {"href": "/api/v3/projects/50"}, "type": {"href": "/api/v3/types/3"},
                                     "parent": {"href": "/api/v3/work_packages/900"},
                                     "priority": {"href": "/api/v3/priorities/8"}}}));
        // la que tendra tareas colgando: sin tiempo estimado; y directamente en el proyecto
        let c = cuerpo_copia(&w, 50, "Hija", None, None, false);
        assert_eq!((c.get("estimatedTime"), c["_links"].get("parent"), c["_links"].get("type")), (None, None, None));
    }

    #[test]
    fn por_que_no_se_creo_la_tarea() {
        let uno = r#"{"_type":"Error","errorIdentifier":"urn:openproject-org:api:v3:errors:PropertyConstraintViolation","message":"Asunto no puede estar en blanco."}"#;
        assert_eq!(mensaje_error(uno, 422), "Asunto no puede estar en blanco.");
        let varios = r#"{"_type":"Error","errorIdentifier":"urn:openproject-org:api:v3:errors:MultipleErrors","message":"Multiple field constraints have been violated.","_embedded":{"errors":[{"message":"Tipo no es válido."},{"message":"Servicio no puede estar en blanco."}]}}"#;
        assert_eq!(mensaje_error(varios, 422), "Tipo no es válido. Servicio no puede estar en blanco.");
        assert_eq!(mensaje_error("<html>", 422), "ProyectosTIC no ha aceptado la tarea (error 422).");
        assert!(mensaje_error(uno, 403).contains("no te deja crear tareas"));
        assert!(mensaje_error("", 404).contains("no encuentra el proyecto"));
    }
}
