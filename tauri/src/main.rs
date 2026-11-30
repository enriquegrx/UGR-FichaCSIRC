// FichaCSIRC en Rust + Tauri (rama rust/tauri, en pruebas).
//
// La interfaz es la MISMA que la de la app de Python (carpeta web/): el
// puente web/puente-tauri.js convierte sus llamadas window.pywebview.api.X()
// en el comando "api" de aqui. El motor se va portando por fases; lo que aun
// no esta devuelve un error claro ("aun no esta en la version Rust").
//
// Para no tocar los datos de la app de verdad, usa su propia config
// (FichaCSIRC-rust), copiada de la real la primera vez.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod api;
mod asignadas;
mod apuntes;
mod asistente;
mod completar;
mod ayuda;
mod config;
mod copias;
mod estadisticas;
mod herramientas;
mod modo;
mod inari;
mod openproject;
mod permisos;
mod pin;
mod reglas;
mod resumen;
mod sistema;
mod tarea;

fn titulo_principal() -> String {
    format!("FichaCSIRC {}{}", api::VERSION, modo::sufijo())
}

/// Al abrir la ventana principal (en un hilo aparte, que llama a schtasks y reg).
fn reparar_al_abrir() {
    // el aviso diario sigue a su hora aunque el ejecutable haya cambiado de
    // sitio (al actualizar): se reprograma solo, a la misma hora
    sistema::reparar_recordatorio();
    // y "Iniciar con Windows", si una actualizacion le ha quitado el valor Run
    sistema::reparar_inicio();
}

fn main() {
    // config.json sin URL/API key (o roto) y una copia buena: se recupera sola
    // ANTES de nada (como la 3.2.2), y se avisa al abrir.
    let estado = api::Estado::default();
    if let Some(nombre) = config::recuperar_si_hace_falta() {
        estado.anotar_recuperada(&nombre);
    }
    let args: Vec<String> = std::env::args().collect();
    let recordatorio = args.iter().any(|a| a == "--recordatorio");
    let minimizado = args.iter().any(|a| a == "--minimizado");
    // "Probar el aviso" (campana): sale siempre, y no ficha
    let prueba_aviso = args.iter().any(|a| a == "--prueba-aviso");
    // --recordatorio: lo lanza la tarea programada. Si no falta nada (o no hay
    // red), se sale en silencio; si falta, una ventanita encima de todo.
    let mut dias_aviso = 0;
    if recordatorio {
        let Ok(cfg) = config::leer() else { return };
        let hoy = chrono::Local::now().date_naive();
        match tauri::async_runtime::block_on(sistema::dias_pendientes(&estado, &cfg, hoy)) {
            Some(p) if !p.is_empty() => {
                dias_aviso = p.len();
                estado.preparar_aviso(p)
            }
            // la prueba, sin nada pendiente: un dia de ejemplo
            _ if prueba_aviso => {
                let p = sistema::aviso_de_ejemplo(&cfg, hoy);
                dias_aviso = p.len();
                estado.preparar_aviso(p);
                estado.aviso_ejemplo.store(true, std::sync::atomic::Ordering::SeqCst);
            }
            _ => return,
        }
        estado.aviso_prueba.store(prueba_aviso, std::sync::atomic::Ordering::SeqCst);
    }
    let mut builder = tauri::Builder::default();
    // Una sola abierta: con la ventana escondida en la bandeja, el acceso del
    // escritorio arrancaba otra copia que no llegaba a verse. Ahora la nueva
    // le pide a la abierta que se muestre (y que abra Por completar, si viene
    // del aviso diario) y sale. El aviso diario (--recordatorio) es aparte:
    // tiene que poder salir aunque la app este abierta.
    if !recordatorio {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            sistema::mostrar(app);
            if args.iter().any(|a| a == "--por-completar") {
                use tauri::Manager;
                if let Some(w) = app.get_webview_window("principal") {
                    let _ = w.eval("entrarPendientes()");
                }
            }
        }));
    }
    builder
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .manage(estado)
        .on_window_event(|w, ev| {
            // con icono en la bandeja, cerrar la ventana principal solo la esconde
            if let tauri::WindowEvent::CloseRequested { api, .. } = ev {
                use tauri::Manager;
                let con_bandeja = w.app_handle().state::<api::Estado>().con_bandeja.load(std::sync::atomic::Ordering::SeqCst);
                if w.label() == "principal" && con_bandeja {
                    api.prevent_close();
                    let _ = w.hide();
                }
            }
        })
        .setup(move |app| {
            if recordatorio {
                tauri::WebviewWindowBuilder::new(app, "aviso", tauri::WebviewUrl::App("aviso.html".into()))
                    .title("FichaCSIRC - Recordatorio")
                    // tan alta como dias trae: sin barra de desplazamiento
                    // (la prueba lleva una franja que lo dice: su renglon de mas)
                    .inner_size(660.0, sistema::alto_aviso(dias_aviso) + if prueba_aviso { sistema::ALTO_FRANJA_PRUEBA } else { 0.0 })
                    .resizable(false)
                    .always_on_top(true)
                    .on_navigation(sistema::navegacion_propia)
                    .build()?;
                // se cierra solo: si nadie lo atiende, el proceso no se queda vivo
                let h = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_secs(sistema::AVISO_MINUTOS * 60));
                    h.exit(0);
                });
                return Ok(());
            }
            // sin config (primera vez, o tras olvidar el PIN) o con --configurar:
            // el asistente; si no, la ventana principal
            let asistente = std::env::args().any(|a| a == "--configurar") || !config::ruta_config().exists();
            let bandeja = !asistente && config::leer().is_ok_and(|c| sistema::bandeja_activa(&c));
            let (pagina, titulo, ancho, alto) = if asistente {
                ("configurar.html", format!("FichaCSIRC · configuración{}", modo::sufijo()), 900.0, 760.0)
            } else {
                ("index.html", titulo_principal(), 1280.0, 860.0)
            };
            let mut ventana = tauri::WebviewWindowBuilder::new(app, "principal", tauri::WebviewUrl::App(pagina.into()));
            if asistente {
                // al terminar el asistente la MISMA ventana pasa a index.html:
                // que sea entonces la de siempre (titulo, maximizada) y que el
                // aviso y el inicio con Windows se pongan al dia, como al abrir
                let hecho = std::sync::atomic::AtomicBool::new(false);
                ventana = ventana.on_page_load(move |w, p| {
                    use tauri::webview::PageLoadEvent;
                    if p.event() == PageLoadEvent::Finished && p.url().path().ends_with("/index.html")
                        && !hecho.swap(true, std::sync::atomic::Ordering::SeqCst) {
                        let _ = w.set_title(&titulo_principal());
                        let _ = w.maximize();
                        std::thread::spawn(reparar_al_abrir);
                    }
                });
            }
            ventana
                // Tauri captura por defecto el arrastrar y soltar (para recibir
                // archivos del Explorador) y eso anula el del HTML: sin esto no
                // se pueden arrastrar tareas de una ficha a otra
                .disable_drag_drop_handler()
                // ...pero entonces soltar un archivo la haria navegar a el
                .on_navigation(sistema::navegacion_propia)
                .title(titulo)
                .inner_size(ancho, alto)
                .min_inner_size(820.0, 600.0)
                // como la de Python: la principal, maximizada; y el fondo del
                // tema desde el primer instante (sin fogonazo blanco en oscuro)
                .maximized(!asistente)
                .background_color(if config::leer().is_ok_and(|c| c.texto("tema") == "oscuro") {
                    tauri::window::Color(0x14, 0x18, 0x1d, 0xff)
                } else {
                    tauri::window::Color(0xe9, 0xed, 0xf2, 0xff)
                })
                // --minimizado (inicio con Windows): escondida en la bandeja
                .visible(!(minimizado && bandeja))
                .build()
                // sin ventana no hay programa: decirlo, no morir en silencio
                .unwrap_or_else(|e| sistema::salir_sin_ventana(&e.to_string()));
            if bandeja {
                sistema::poner_bandeja(app.handle())?;
            }
            if !asistente {
                std::thread::spawn(reparar_al_abrir);
            }
            // los informes de Estadisticas de hace mas de una semana, fuera de
            // la carpeta temporal
            std::thread::spawn(|| {
                ayuda::limpiar_informes(&std::env::temp_dir(), ayuda::DIAS_INFORME);
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![api::api])
        .run(tauri::generate_context!())
        .expect("no se pudo arrancar FichaCSIRC");
}
