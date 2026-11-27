# Mejoras pendientes

Este documento recoge mejoras candidatas que conviene diseñar antes de
implementarlas. No debe incluir credenciales, tokens ni datos personales de
configuracion local.

## Integracion con INARI (destino de los dias de teletrabajo en SisGes)

> Estado: **implementado y publicado** (opt-in, `inari_activo` false por
> defecto). v2.5.0 introdujo la integración; **v2.6.0 cambió el modelo a
> "tarea por slot"**: cada slot es una tarea independiente de Kanboard con su
> columna/carril/categoría y un marcador de día en `reference` ("TT-AAAA-MM-DD"),
> y la clasificación se elige al registrar el slot (los valores de config son
> solo el valor inicial). El modelo de escritura se verificó contra el código
> fuente de Kanboard v1.2.50 (createTask con `time_spent` y `reference`, params
> nombrados; searchTasks por `ref:`; updateTask/moveTaskPosition/removeTask).
> Pendiente: validar la escritura en uso real de SisGes / `inarifor`. Este
> documento manda sobre el mockup `mockup_inari_slot.svg`, que ilustra un alcance
> más amplio (destino general, estado "Pendiente/Sincronizado") del acordado.

### Alcance acordado

- La integracion es **solo para SisGes** (Sistemas de Gestion), no un segundo
  destino general para todos los servicios.
- INARI es el destino de los **dias marcados como teletrabajo**. En dias normales
  la app sigue registrando en ProyectosTIC como hasta ahora; INARI no aparece.
- Fuera de alcance ahora (posible extension futura): otros servicios, como
  Microinformatica, podrian querer INARI tambien en dias presenciales.

### Modelo de dias y destinos

- **Dia normal**: ProyectosTIC. Sin cambios respecto a hoy.
- **Dia de teletrabajo** (con INARI configurado): INARI es el destino **por
  convencion**, no por un dialogo de eleccion. La app lee y muestra los slots de
  INARI de ese dia (`registrar_gui.refrescar`), y registrar en INARI es una accion
  aparte del menu contextual del dia ("Registrar slot en INARI...").
- **No hay selector de destino**: el formulario "Añadir apunte" siempre escribe en
  ProyectosTIC (`core.crear_entrada`). Se penso un chooser INARI/ProyectosTIC y un
  guardarrail que avisara si un dia tuviera horas en ambos sistemas, pero **no se
  implementaron**: con el modelo por-dia no hicieron falta.
- Como cada dia de teletrabajo se lleva en un unico sistema, ningun dia tiene horas
  en ambos: **no hay duplicacion de horas por construccion**.
- Marcar teletrabajo es una etiqueta local (`TELETRABAJO` en config); las horas de
  ese dia son los slots que se creen en INARI.

### Jornada y computo de horas

- Un dia de teletrabajo mantiene su **jornada normal segun temporada** (p. ej. 5h
  verano / 7h invierno), que se cubre con las horas de INARI.
- El computo de jornada **nunca suma** ProyectosTIC + INARI. Cuenta el destino
  que tiene las horas ese dia (INARI en teletrabajo, ProyectosTIC en el resto).
- Afecta a: barra y "faltan Xh" de la semana, aviso diario de fichaje y resumen
  del mes. En dias de teletrabajo, esos calculos leen las horas de INARI
  (`time_spent` de las tareas-slot del dia, agrupadas por su `reference`).

### Resumen del mes

Dos cubos disjuntos que suman (ningun dia esta en los dos):

```
Registrado en ProyectosTIC ....... A h   (dias no teletrabajo)
Teletrabajo en INARI ............. B h   (n dias teletrabajados)
-------------------------------------------------
Total ............................ A+B h
Objetivo del mes ................. objetivo
```

Los dias de teletrabajo se evaluan contra sus horas de INARI: no aparecen como
incompletos si INARI los cubre.

### Configuracion (Herramientas > "Integraciones (INARI)...", NO en el wizard)

La configuracion de INARI va en un dialogo nuevo de `Herramientas >
Integraciones`, fuera del configurador de primera vez (INARI lo usa una minoria;
el arranque inicial debe seguir corto). El token se enmascara igual que la
`api_key` de OpenProject y no se escribe en logs.

El dialogo permite: activar/desactivar, URL, usuario y token (con pegado rapido
`usuario:token` que se separa solo), **Probar conexion**, y elegir por API el
proyecto y los valores **por defecto** de columna, carril/swimlane y categoria.
Desde v2.6.0 esos tres son solo la semilla: la clasificacion real se elige al
registrar cada slot (ver "Formulario de slot INARI").

Campos en `config.json`:

```json
{
  "inari_activo": false,
  "inari_url": "https://inari.ugr.es/kanboard/jsonrpc.php",
  "inari_usuario": "",
  "inari_token": "",
  "inari_project_id": null,
  "inari_column_id": null,
  "inari_swimlane_id": null,
  "inari_category_id": null
}
```

`inari_column_id`/`swimlane_id`/`category_id` son los valores por defecto. La
app recuerda ademas el ultimo usado por slot en `inari_last_column_id`,
`inari_last_swimlane_id` e `inari_last_category_id` (opt-in, se crean solos).

Se descartan del borrador anterior `inari_por_defecto`, `inari_sugerir_en_teletrabajo`,
`mostrar_selector_destino`, `recordar_ultimo_destino` y `ultimo_destino`: con el
modelo por-dia (INARI = destino de teletrabajo) y el selector visible solo en
dias de teletrabajo, dejan de tener sentido.

### Indicadores de conexion (pie de la ventana)

- La app ya tiene un indicador `● ...` de color (verde/ambar/rojo) para
  ProyectosTIC (`_poner_conexion` / `lbl_conn` en `registrar_gui.py`).
- Se añade un **gemelo para INARI**, con estado independiente, visible **solo si
  `inari_activo`**. Diferenciados por nombre: `● ProyectosTIC` / `● INARI`.
- INARI se comprueba con un `getMe` ligero en cada refresco (una llamada barata,
  en el hilo de fondo que ya existe), para que el punto este siempre vivo.

### API de INARI (Kanboard JSON-RPC)

- Produccion: `https://inari.ugr.es/kanboard/jsonrpc.php`
- Version observada: Kanboard `1.2.50`
- Autenticacion: HTTP Basic con `usuario:token_personal`.
- El entorno de formacion (`inarifor.ugr.es`) usa otra autenticacion/token; un
  token de produccion no sirve alli.

Metodos Kanboard relevantes:

- `getMe`: validar credenciales y obtener el usuario actual (tambien vale para el
  indicador de conexion).
- `getMyProjects`: listar proyectos visibles.
- `getColumns`, `getActiveSwimlanes`, `getAllCategories`: descubrir opciones del
  tablero.
- `createTask`: crear un slot (tarea) con `time_spent`, `reference` y
  column/swimlane/category. **Params nombrados** (`time_spent` es posicional 21).
  Devuelve el id entero (o `false`).
- `searchTasks`: leer los slots de un dia por `ref:TT-AAAA-MM-DD status:open`.
- `updateTask` (clave `id`): editar titulo/descripcion/categoria/`time_spent`.
- `moveTaskPosition` (clave `task_id`): mover de columna/carril (updateTask no
  puede).
- `removeTask` (clave `task_id`): borrar un slot.

No guardar IDs de proyecto, columna, swimlane o categoria en codigo: descubrirlos
por API y persistirlos en `config.json`, igual que la configuracion de
OpenProject.

**Modelo de tiempo confirmado** (codigo fuente Kanboard v1.2.50): la tabla
`tasks` tiene columnas propias `time_spent`/`time_estimated`; `createTask` y
`updateTask` las escriben directamente. Las horas del slot van en `time_spent`
de **la tarea**, NO en subtareas: una subtarea con `time_spent` dispararia
`SubtaskTimeTrackingModel`, que sobreescribe el `time_spent` de la tarea con la
suma de sus subtareas (doble fuente de verdad). La franja "09:00-10:30" va en el
**titulo** de la tarea; el dia se marca en `reference` = "TT-AAAA-MM-DD"
(agrupacion determinista, independiente de zona horaria).

### Modelo del registro y de los apuntes

- **Cada slot es una TAREA independiente** de Kanboard (no hay tarea diaria ni
  subtareas). Titulo `09:00-10:30 - <descripcion>`, horas en `time_spent`,
  columna/carril/categoria propias, y `reference` = "TT-AAAA-MM-DD" como
  marcador de dia para agrupar los slots.
- Un dia de teletrabajo puede tener varios slots en **distinta** columna/carril/
  categoria (era justo el motivo del cambio de modelo).
- En la tabla de la app, cada apunte lleva su **destino** (ProyectosTIC / INARI) y
  su **id externo** (id de `time_entry` de OpenProject o `task_id` de Kanboard),
  para enrutar editar/borrar al sistema correcto (`removeTask` en INARI).

### Formulario de slot INARI

- Muestra **Inicio / Fin / Descripcion** (con la duracion calculada) y, ademas,
  **Columna / Carril / Categoria** por slot, prerrellenados con el ultimo valor
  usado (o el de por defecto de config). Cargar las opciones del tablero es una
  llamada en segundo plano al abrir; si falla, se usan los valores por defecto.
- Validacion de slots como **funciones puras** (testeables como `_pascua`):
  horas positivas, `duracion = fin - inicio`, sin solapes, y opcionalmente aviso
  si el total del dia no llega a la jornada.

### Fases (ambas completadas)

1. **Fase 1 - solo lectura**: modulo `inari.py` (getMe, getMyProjects, getColumns,
   getActiveSwimlanes, getAllCategories), dialogo de config en Herramientas,
   "Probar conexion", descubrimiento y persistencia de IDs. No escribe nada.
   Tests con red mockeada del cliente y de la validacion de franjas.
2. **Fase 2 - escritura inmediata**: formulario de slot (`dialogos.abrir_slot_inari`),
   `createTask` + `time_spent` (una tarea por franja; **sin subtareas**), los dos
   indicadores de conexion y el resumen con los dos cubos.

Lo que **no** se implemento de este borrador: el selector de destino, el
guardarrail de exclusividad y una columna "Destino" en la tabla (el destino se
guarda como *tag* de la fila, no como columna visible). Del borrado se encarga
`destinos.borrar` -> `removeTask`; **editar un slot de INARI esta bloqueado** en la
GUI: hay que borrarlo y volver a registrarlo.

Se descarta la cola diferida y el estado "Pendiente/Sincronizado" del mockup: con
escritura inmediata y el modelo exclusivo por dia no hace falta.

### Decisiones tomadas

- Solo SisGes; INARI = destino de los dias de teletrabajo (por convencion).
- Un dia de teletrabajo se lleva en un unico sistema (nunca en ambos).
- Jornada de un dia de teletrabajo = jornada normal por temporada.
- El computo nunca suma ambos destinos; el resumen usa dos cubos disjuntos.
- Configuracion en Herramientas > "Integraciones (INARI)...", no en el wizard.
- Escritura inmediata (sin cola diferida).
- Dos indicadores de conexion diferenciados; el de INARI solo si esta activo.

### Preguntas pendientes

- Confirmar la practica real de SisGes: la convencion **una tarea por franja**, con
  la franja en el titulo y el dia en `reference`, la impone la app; Kanboard no la
  exige. Validar que encaja con como trabaja el servicio.
- Validar la **escritura real** contra `inarifor` con un token de formacion
  desechable (y revocarlo despues). Es lo unico del modelo que no se puede probar
  sin el servidor.
- Corregir un slot ya enviado = `removeTask` + volver a crearlo. La GUI ya obliga a
  eso (editar un slot de INARI esta bloqueado). Decidir si merece la pena permitir
  editar en el sitio con `updateTask` (titulo/descripcion/categoria/`time_spent`) y
  `moveTaskPosition` (columna/carril).

### Seguridad

- No versionar tokens ni configuraciones reales.
- No registrar tokens en logs ni mostrarlos en mensajes de error.
- Enmascarar credenciales en la pantalla de configuracion.
- Documentar que los tokens temporales deben revocarse tras las pruebas.

## Revision de la rc.8 (27-11-2026)

> Hallazgos de una revision de solo lectura de la rama `rust/barra-fija` (rc.8 +
> barra fija): cada uno lo encontro un agente y lo comprobaron otros dos por
> separado, leyendo el codigo (sin ejecutar nada contra ProyectosTIC). Son fallos
> y mejoras, no decisiones de diseno. Cuando se arregle uno, se quita de aqui.

### Gravedad alta

- La confirmacion de «He olvidado el PIN» (y cualquier aviso) queda tapada por la pantalla de bloqueo (`web/comun.js:154`)

### Gravedad media

- La barra fija tapa la barra de acciones de «Por completar» (que ya era sticky en top:0) (`web/app.css:216`)
- El «+» de una favorita que no es habitual crea el apunte sin actividad (no usa la recordada de la tarea) (`web/app.js:823`)
- Aviso «ya no es favorita · Deshacer» comparte banner con el Deshacer de apuntes: Ctrl+Z hace otra cosa (`web/app.js:878`)
- Con el zoom de la app (Ctrl +) las media queries de la barra no saltan: el titulo de la semana se monta sobre los botones (`web/app.css:228`)
- Rust: «inicio» nunca enseña las Novedades tras actualizar ni sugiere poner PIN (valores fijos) (`tauri/src/api.rs:1018`)
- El camino de escritura de apuntes en Rust no tiene ninguna prueba (añadir, borrar, editar día, mover, deshacer) (`tauri/src/apuntes.rs:440`)
- Guardar, modificar y recuperar config.json no tienen pruebas en Rust, y el asistente trata un fichero bloqueado como roto (`tauri/src/config.rs:92`)
- Nada comprueba que api.rs atienda todos los métodos que usa la interfaz, ni cuáles exigen el PIN (`tests/test_web_api.py:1840`)
- «FichaCSIRC - Configurar» abre una segunda copia completa y la que ya estaba abierta sigue con la configuración vieja en memoria (`registrar_web.py:3852`)
- «Al dia ✔» del mes y de Estadisticas cuenta horas de dias futuros (p. ej. vacaciones imputadas por adelantado) contra el objetivo hasta hoy (Python y Rust) (`registrar_web.py:939`)
- Si la actividad no existe en la tarea, el apunte se crea con la de por defecto sin decírselo al usuario (`rellenar_horas.py:581`)
- Dias con objetivo no multiplo de minuto (permiso de 1:20, 0:10, 0:25...) quedan para siempre en «Por completar» con «falta 0h» (o como exceso de 0h) (`tauri/src/completar.rs:134`)
- Las duraciones ISO con dias (P1DT6H) se leen sin los dias: los tiempos estimados de 24 h o mas salen mal y Duplicar crea la copia con 24 h menos (Python y Rust; confirmar antes con una tarea real de mas de 24 h) (`tauri/src/openproject.rs:659`)
- Actualizar de una 4.x a otra borra el «inicio con Windows» (el instalador se lanza sin /UPDATE) (`tauri/src/sistema.rs:118`)
- El asistente sustituye la config entera por una minima ante cualquier error de modificar, no solo si esta rota (`tauri/src/asistente.rs:225`)
- El aviso diario y el de la semana pasada cuentan como pendientes los dias de teletrabajo con INARI (Python y Rust) (`tauri/src/sistema.rs:304`)
- La tarea programada del aviso diario se crea con los valores por defecto: no salta con bateria ni si el equipo estaba apagado a esa hora (Python y Rust) (`tauri/src/sistema.rs:252`)
- El bloqueo por inactividad sigue saltando tras elegir «Nunca»; los listeners se acumulan en cada llamada (`web/app.js:80`)
- El «+» de dos habituales seguidas registra la tarea equivocada (los datos viajan por los campos del formulario entre awaits) (`web/app.js:946`)
- En Estadisticas / Por completar, F5, Ctrl+Z y el fichaje desde la bandeja pisan el titulo con el de la semana; Ctrl+V, Supr y Alt+1..5 actuan sobre fichas ocultas (`web/app.js:2289`)
- Los menus (contextual y desplegables) no compensan el zoom: salen desplazados o fuera de la ventana con el texto ampliado (`web/app.js:341`)
- Completar lo que falta: con «Otra tarea» marcada se imputa a la tarea anterior (`web/dialogos.js:1018`)
- Completar lo que falta: Cancelar/Esc/X durante el envio deja el panel sin recargar y sin informe (`web/dialogos.js:1077`)
- INARI: «Guardar» con los desplegables vacíos borra proyecto, columna, carril y categoría guardados (`web/dialogos.js:4148`)
- Registrar slot en INARI y Añadir permiso: el Intro llama a la acción sin pasar por el botón (doble envío) (`web/dialogos.js:4208`)
- La release se publica por partes: cada job de la matriz sube lo suyo a una release ya visible (`.github/workflows/release.yml:157`)
- En Mac, quien venga de la 3.x con el aviso activado lo sigue recibiendo y no puede quitarlo; la documentacion dice que no hay aviso (`README.md:234`)
- Rust: una conexion cortada a mitad de crear/modificar una tarea pierde el aviso «mira si llegó a crearse» (`tauri/src/openproject.rs:39`)
- Las pruebas de humo fallan en sábado y domingo (`web/humo.js:839`)
- El bloqueo del PIN y la espera tras fallos no tienen pruebas en Rust (`tauri/src/api.rs:835`)
- Reglas de permisos, saldo y festivos probadas en Python y sin prueba en Rust (`tauri/src/reglas.rs:290`)
- Un permiso por horas marcado en local descuenta de la jornada fichada, y uno imputado como actividad de la oficial: objetivos distintos para lo mismo (`rellenar_horas.py:1319`)
- Dia completo de permiso imputado (7 h) en verano: la tarjeta dice «Permiso» pero Por completar, estadisticas y totales lo cuentan como 2 h de exceso (`tauri/src/completar.rs:150`)
- editar, mover y borrar_uno no miran el destino del apunte: un id de slot INARI puede acabar en una peticion a /time_entries (`tauri/src/apuntes.rs:141`)
- El actualizador descarga y ejecuta el instalador sin verificar firma, huella ni origen (`tauri/src/sistema.rs:101`)
- Modificar tarea: elegir otra tarea arriba descarta los cambios sin preguntar, y hacerlo mientras guarda rompe el final del guardado (`web/dialogos.js:3239`)

### Gravedad baja

- «+» de favorita a varios dias con horas distintas: varios pasos de Deshacer y el aviso solo deshace el ultimo grupo (`web/app.js:861`)
- cambioDeDia da el dia por visto aunque no pueda recargar: la vista se queda con el «hoy» de ayer (`web/app.js:623`)
- Ctrl+V sigue activo en Estadisticas / Por completar aunque Ctrl+C se ha vetado alli (`web/app.js:2312`)
- Con la barra fija falta scroll-padding: el foco por teclado puede quedar debajo; y a 940 px la barra fija ocupa dos lineas (`web/app.css:139`)
- Tema oscuro: texto blanco sobre --primario claro (#4d9ff0) queda en 2,8:1 de contraste (`web/app.css:184`)
- El buscador de tareas y los menus (position: fixed) no siguen al desplazamiento: el campo se mete bajo la barra fija y la lista se queda flotando (`web/dialogos.js:2121`)
- El box-shadow «0 -13px 0 var(--fondo)» de la barra no hace nada (`web/app.css:218`)
- Reglas muertas y duplicadas, y z-index redefinidos mas abajo (`web/app.css:34`)
- La cache de Rust nunca se aprovecha en las releases (y ocupa cuota) (`.github/workflows/release.yml:121`)
- Desinstalar la 4.x deja huerfana la tarea programada del aviso diario (`tauri/nsis/hooks.nsh:89`)
- El comentario de `concurrency` promete una fila, pero GitHub solo guarda una ejecucion en espera por grupo (`.github/workflows/release.yml:39`)
- CONTEXTO_DESARROLLO no recoge nada de la 4.0 en «Hecho recientemente» y da por vigentes reglas de la 3.x (`CONTEXTO_DESARROLLO.md:108`)
- README sin las novedades de rc.5 a rc.8 ni sus claves de configuracion (`README.md:309`)
- Rust: «Guardar este día como plantilla» guarda los slots de INARI como apuntes (plantilla rota) (`tauri/src/herramientas.rs:325`)
- Rust no tiene en el motor las protecciones de slots de INARI de editar, guardar_dia y mover_apunte (`tauri/src/apuntes.rs:316`)
- Rust: guardar_vista y guardar_zoom propagan el error de escritura; en Python son «comodidad» silenciosa (`tauri/src/api.rs:751`)
- Rust: al fichar, un 403 de ProyectosTIC pierde el motivo que Python si enseña (`tauri/src/openproject.rs:197`)
- Metodos que el JS no llama: resumen_mes en los tres lados y otros expuestos sin uso (`registrar_web.py:2787`)
- Las pruebas de humo de Por completar fallan las dos primeras semanas de enero (`web/demo.js:379`)
- «el_saldo_no_se_reinicia_cada_1_de_enero» tiene un assert que no puede fallar y no prueba el caso que dice (`tauri/src/permisos.rs:502`)
- El test de la purga de copias en Rust pasa aunque se quite la regla que dice probar (`tauri/src/copias.rs:284`)
- En las ramas rust/** no se pasan ni el humo ni los tests de Python (`.github/workflows/rust.yml:67`)
- Assert que siempre pasa en el test de «se guardan 10 últimas» (`tests/test_copias.py:58`)
- «Completar hoy con…» de la bandeja puede fichar dos veces si se pulsa de nuevo antes de que acabe (`registrar_web.py:3496`)
- El PIN se da por inexistente si config.json no se puede leer en ese instante (falla abierto) (`registrar_web.py:503`)
- Copiar día y aplicar plantilla de día escriben en ProyectosTIC sobre un día de teletrabajo con INARI (`registrar_web.py:2200`)
- Un tiempo de espera agotado al crear un apunte se cuenta como error aunque pueda haberse creado, y el mensaje sale en crudo (`rellenar_horas.py:584`)
- En un dia de teletrabajo con INARI los apuntes de ProyectosTIC quedan invisibles y las comprobaciones de repetido/exceso no los ven (`tauri/src/apuntes.rs:237`)
- Un paso de Deshacer que da 404 (el apunte ya no existe) bloquea toda la pila (`tauri/src/apuntes.rs:482`)
- Dos tipos de permiso enlazados a la misma actividad descuentan las mismas horas de los dos saldos (`tauri/src/resumen.rs:236`)
- Horas de permiso local en un dia que luego pasa a no laborable siguen descontando del saldo (`tauri/src/reglas.rs:275`)
- horas_inari hace una llamada en serie por cada dia de teletrabajo, con cliente HTTP nuevo y 20 s de espera cada una (`tauri/src/resumen.rs:298`)
- Los errores 4xx al fichar ensenan JSON crudo cortado a 200 caracteres en vez del mensaje de ProyectosTIC (`tauri/src/openproject.rs:201`)
- Tras crear o modificar la tarea, un fallo al escribir la config local se devuelve como si la operacion hubiera fallado (`tauri/src/tarea.rs:101`)
- descendientes() corta en 15 niveles sin avisar: Duplicar dejaria fuera la parte mas honda del arbol (`tauri/src/openproject.rs:345`)
- Tras el asistente de la primera vez, la app sigue en la ventana del asistente (titulo «configuracion», 900x760) y sin reparar el aviso (`tauri/src/main.rs:121`)
- La API key guardada se manda a la URL que haya en el campo, también por http:// en claro (`tauri/src/asistente.rs:66`)
- Soltar un archivo o enlace sobre la ventana la hace navegar fuera de la app (`tauri/src/main.rs:130`)
- CSP desactivada (csp: null) con window.__TAURI__ global (`tauri/tauri.conf.json:13`)
- La página de la versión nueva se abre sin validar (en Python sí se valida) (`tauri/src/sistema.rs:124`)
- En Linux, config e informes se crean legibles por otros usuarios (sin 0600, informes en /tmp) (`tauri/src/ayuda.rs:156`)
- El workflow de release usa acciones y CLI de terceros sin fijar, con permiso de escritura (`.github/workflows/release.yml:139`)
- Ctrl + «+» con el foco en un dia amplia el texto y ademas abre el menu de anadir rapido (`web/app.js:1008`)
- st.ocupado se comprueba antes de un await y no se vuelve a mirar: dos envios seguidos pueden duplicar un apunte (`web/app.js:2053`)
- repintarLocal() no tiene numero de secuencia ni comprueba la vista con la que se pidio (`web/app.js:655`)
- preguntar() no es reentrante: un segundo modal pisa al primero y su promesa queda colgada (`web/comun.js:56`)
- Los avisos de «semana pasada incompleta» y «cierre de mes» no se actualizan al fichar (`web/app.js:648`)
- Accesibilidad: el menu no tiene roles ni flechas ni devuelve el foco; el fondo no queda inerte bajo el modal ni bajo el bloqueo (`web/app.js:325`)
- Proyectos visibles: Guardar antes de que cargue la lista vuelve a mostrar todos los ocultos (`web/dialogos.js:1679`)
- PIN: Intro llama a activar()/fijar() directamente, sin pasar por el boton (doble envio) (`web/dialogos.js:1386`)
- buscadorTarea: el MutationObserver y el listener de resize no se sueltan nunca (`web/dialogos.js:2121`)
- Por completar: las pastillas Faltan/Te pasas repintan con datos de error (o sin datos) (`web/dialogos.js:654`)
- Copiar un dia (Por completar): cancelar en el segundo paso borra las marcas igualmente (`web/dialogos.js:1263`)
- Editar dia, fila nueva: el comentario habitual puede quedar de otra tarea (`web/dialogos.js:220`)
- Estadisticas y Por completar se quedan en «Calculando…/Buscando…» si la llamada lanza (`web/dialogos.js:446`)
- dialogo(): sin trampa de foco ni devolucion del foco al cerrar (`web/dialogos.js:33`)
- Asistente: doble clic o doble Intro en «Siguiente» salta un paso entero (y su validación) (`web/configurar.js:302`)
- Nueva tarea: el tiempo estimado se manda aunque el campo esté apagado porque el proyecto no lo admite (`web/dialogos.js:2934`)
- Nueva tarea: Esc o Cancelar durante «Creando…» cierra el diálogo, pero la tarea se crea igual (y un error se pierde) (`web/dialogos.js:2954`)
- Asistente, paso Tareas: cambiar de proyecto dos veces rápido deja en la lista las tareas del primero (`web/configurar.js:171`)
- Asistente: la conexión se da por probada con lo que hay escrito al volver la respuesta, no con lo que se probó (`web/configurar.js:94`)
- Buscar tarea: cursor y ancla de Mayús son índices de fila y quedan apuntando a otra fila cuando llegan tareas de un proyecto de más arriba (`web/dialogos.js:2396`)
- «Cuelga de»: si no se pueden leer las tareas del proyecto, la lista dice que el proyecto no tiene tareas abiertas (`web/dialogos.js:2834`)
- Modificar tarea: una descripción con saltos de línea CRLF aparece como cambiada nada más abrirla (`web/dialogos.js:3091`)
- Duplicar tarea: dos comprobaciones de tipos solapadas dejan encender «Duplicar» antes de terminar la segunda (`web/dialogos.js:3474`)

### Sin confirmar del todo

Solo uno de los dos verificadores los dio por buenos; revisar antes de tocar.

- Con la barra en dos lineas se lleva un 16-20 % del alto util en la ventana minima (`web/app.css:233`)
- El globo de la campana cuelga dentro de la barra fija: en ventana estrecha tapa el titulo y ya no se va al desplazar (`web/app.css:899`)
- «Tests de Rust» en cada pata de la matriz, sin limite propio: las pruebas no tocan red ni interfaz, el tiempo se va en compilar (`.github/workflows/release.yml:129`)
- tests.yml sin `timeout-minutes` ni `permissions`, y con dependencias distintas de las que documenta el README (`.github/workflows/tests.yml:10`)
- El bloqueo por PIN protege cosas distintas en Python y en Rust (`registrar_web.py:794`)
- demo.js valida menos que el motor en varios metodos de escritura (`web/demo.js:481`)
- cfg_probar / cfg_proyectos / cfg_tareas mandan la API key guardada a la URL que diga el JS, sin exigir el PIN (`tauri/src/api.rs:419`)
- Buscar en todo: un texto que es solo un numero se trata siempre como numero de tarea; y la busqueda por texto se corta en 50 sin decirlo (`tauri/src/openproject.rs:147`)
- Una respuesta 200 que no es JSON (portal cautivo, pagina de login, proxy) acaba en un error en ingles sin diagnostico (`tauri/src/openproject.rs:79`)
- Los id de apunte que llegan del JS se meten tal cual en la ruta de DELETE/PATCH (`tauri/src/openproject.rs:233`)
- bandeja_guardar deja la config cambiada y la bandeja sin tocar si falla el registro (`tauri/src/sistema.rs:443`)
- Métodos del motor que no exigen desbloqueo con el PIN puesto (`tauri/src/api.rs:457`)
- API key y token de INARI en claro en config.json y repetidos en todas las copias (`tauri/src/copias.rs:127`)
