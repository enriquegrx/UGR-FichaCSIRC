//! «Tareas asignadas» (boton de arriba, junto a Por completar): las tareas de
//! ProyectosTIC asignadas a quien usa la app que no estan cerradas, con su
//! porcentaje hecho, proyecto, fechas, horas y prioridad. Las de un proyecto
//! oculto (Herramientas > Proyectos visibles) no se ensenan: solo se cuentan.
//! Las que no estaban la ultima vez que se abrio la lista salen como nuevas
//! (el aviso de «te han asignado una tarea»).

use crate::config::{self, Cfg};
use crate::openproject::{duracion, id_de_href};
use serde_json::{json, Value};
use std::collections::HashSet;

/// Campos por los que se puede ordenar la lista (el JS manda uno de estos).
const CAMPOS: [&str; 7] = ["nombre", "proyecto", "porcentaje", "fin", "prioridad", "estado", "actualizada"];

/// Una tarea de /api/v3/work_packages, con lo que ensena la lista.
pub fn wp_asignada(w: &Value) -> Option<Value> {
    let l = &w["_links"];
    let titulo = |k: &str| l[k]["title"].as_str().unwrap_or("").to_string();
    let horas = |k: &str| w[k].as_str().map(duracion).filter(|h| *h > 0.0);
    let porcentaje = w["percentageDone"].as_f64().map(|p| p.round() as i64);
    Some(json!({
        "id": w["id"].as_i64()?,
        "nombre": w["subject"].as_str().unwrap_or("?"),
        "proyecto": {"id": id_de_href(&l["project"]["href"]), "nombre": titulo("project")},
        "porcentaje": porcentaje,
        "inicio": w["startDate"].as_str(),
        "fin": w["dueDate"].as_str(),
        "estimado": horas("estimatedTime"),
        "imputado": horas("spentTime"),
        "prioridad": titulo("priority"),
        // el numero de la prioridad de ProyectosTIC sigue su orden (baja < normal < alta...)
        "prioridad_n": id_de_href(&l["priority"]["href"]),
        "estado": titulo("status"),
        "tipo": titulo("type"),
        "actualizada": w["updatedAt"].as_str(),
    }))
}

fn ids(v: Option<&Value>) -> Option<HashSet<i64>> {
    v.and_then(Value::as_array).map(|a| {
        a.iter().filter_map(|x| x.as_i64().or_else(|| x.as_str().and_then(|s| s.trim().parse().ok()))).collect()
    })
}

/// Lo que recibe la lista y el contador del boton.
pub fn vista(cfg: &Cfg, todas: Vec<Value>) -> Value {
    let ocultos = ids(cfg.get("proyectos_ocultos")).unwrap_or_default();
    // la primera vez no hay nada visto: no se marca todo como nuevo
    let vistas = ids(cfg.get("asignadas_vistas"));
    let (fuera, mut ver): (Vec<Value>, Vec<Value>) =
        todas.into_iter().partition(|t| t["proyecto"]["id"].as_i64().is_some_and(|p| ocultos.contains(&p)));
    let mut nuevas = 0;
    for t in &mut ver {
        let nueva = match (&vistas, t["id"].as_i64()) {
            (Some(v), Some(id)) => !v.contains(&id),
            _ => false,
        };
        nuevas += nueva as usize;
        t["nueva"] = json!(nueva);
    }
    json!({
        "tareas": ver,
        "ocultas": fuera.len(),
        "nuevas": nuevas,
        "orden": orden(cfg),
        "todas_ids": ver.iter().chain(fuera.iter()).filter_map(|t| t["id"].as_i64()).collect::<Vec<_>>(),
    })
}

/// El orden elegido la ultima vez (por defecto, la fecha de fin, la mas cercana antes).
fn orden(cfg: &Cfg) -> Value {
    let o = cfg.get("asignadas_orden");
    let campo = o.and_then(|o| o["campo"].as_str()).filter(|c| CAMPOS.contains(c)).unwrap_or("fin");
    json!({"campo": campo, "asc": o.and_then(|o| o["asc"].as_bool()).unwrap_or(true)})
}

/// Guarda lo visto (las tareas que habia al abrir la lista) y el orden elegido.
pub fn guardar(d: &Value) -> Result<Value, String> {
    let vistas = ids(d.get("vistas"));
    let campo = d["orden"]["campo"].as_str().filter(|c| CAMPOS.contains(c)).map(String::from);
    let asc = d["orden"]["asc"].as_bool().unwrap_or(true);
    if vistas.is_none() && campo.is_none() {
        return Ok(json!({"ok": true}));
    }
    config::modificar(|c| {
        if let Some(v) = &vistas {
            let mut v: Vec<i64> = v.iter().copied().collect();
            v.sort_unstable();
            c.insert("asignadas_vistas".into(), json!(v));
        }
        if let Some(campo) = &campo {
            c.insert("asignadas_orden".into(), json!({"campo": campo, "asc": asc}));
        }
    })?;
    Ok(json!({"ok": true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Map;

    fn wp(id: i64, proyecto: i64) -> Value {
        json!({"id": id, "subject": format!("Tarea {id}"), "percentageDone": 40, "dueDate": "2026-12-15",
               "estimatedTime": "PT10H", "spentTime": "PT2H30M", "updatedAt": "2026-11-30T09:00:00Z",
               "_links": {"project": {"href": format!("/api/v3/projects/{proyecto}"), "title": format!("Proyecto {proyecto}")},
                          "priority": {"href": "/api/v3/priorities/9", "title": "Alta"},
                          "status": {"href": "/api/v3/statuses/7", "title": "En curso"},
                          "type": {"href": "/api/v3/types/1", "title": "Tarea"}}})
    }

    #[test]
    fn lo_que_ensena_de_cada_tarea() {
        let t = wp_asignada(&wp(5, 2)).unwrap();
        assert_eq!(t["proyecto"], json!({"id": 2, "nombre": "Proyecto 2"}));
        assert_eq!((t["porcentaje"].as_i64(), t["estimado"].as_f64(), t["imputado"].as_f64()), (Some(40), Some(10.0), Some(2.5)));
        assert_eq!((t["prioridad"].as_str(), t["prioridad_n"].as_i64()), (Some("Alta"), Some(9)));
        // sin fechas ni horas: nulos, no ceros
        let t = wp_asignada(&json!({"id": 6, "subject": "x", "estimatedTime": null, "_links": {}})).unwrap();
        assert!(t["fin"].is_null() && t["estimado"].is_null() && t["porcentaje"].is_null());
    }

    #[test]
    fn ocultas_y_nuevas() {
        let todas = || vec![wp_asignada(&wp(1, 2)).unwrap(), wp_asignada(&wp(2, 3)).unwrap(), wp_asignada(&wp(3, 2)).unwrap()];
        // la primera vez nada es nuevo
        let v = vista(&Cfg(Map::new()), todas());
        assert_eq!((v["tareas"].as_array().unwrap().len(), v["nuevas"].as_i64()), (3, Some(0)));
        assert_eq!(v["orden"], json!({"campo": "fin", "asc": true}));
        // proyecto 3 oculto; la 3 no estaba la ultima vez
        let cfg = Cfg(json!({"proyectos_ocultos": [3], "asignadas_vistas": [1, 2],
                             "asignadas_orden": {"campo": "porcentaje", "asc": false}}).as_object().unwrap().clone());
        let v = vista(&cfg, todas());
        let ids: Vec<i64> = v["tareas"].as_array().unwrap().iter().map(|t| t["id"].as_i64().unwrap()).collect();
        assert_eq!(ids, [1, 3]);
        assert_eq!((v["ocultas"].as_i64(), v["nuevas"].as_i64()), (Some(1), Some(1)));
        assert_eq!(v["tareas"][1]["nueva"], true);
        assert_eq!(v["orden"]["campo"], "porcentaje");
        assert_eq!(v["todas_ids"], json!([1, 3, 2]));
    }
}
