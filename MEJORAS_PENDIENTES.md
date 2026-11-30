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

> De los 115 hallazgos de la revision de la rc.8, 87 se arreglaron en la rama
> `rust/arreglos`. Quedan estos: unos piden una decision (como debe funcionar la
> app), otros son grandes o solo se pueden hacer con acceso a GitHub. Cuando se
> haga uno, se quita de aqui.

### Por decidir

- **Que protege el PIN.** En Rust y en Python protege cosas distintas; varios
  metodos (aviso diario, `cfg_probar`/`cfg_proyectos`/`cfg_tareas` con la API key
  guardada) funcionan sin desbloquear. Hoy esta documentado como bloqueo de
  pantalla (`registrar_web.py:794`, `tauri/src/api.rs:419` y `:457`).
- **API key y token de INARI en claro** en `config.json` y en cada copia
  (`tauri/src/copias.rs:127`). Cifrarlos o llevarlos al almacen del sistema.
- **CSP desactivada** en Tauri (`tauri/tauri.conf.json:13`); activarla obliga a
  probar `el()` con `style` y el logo en `data:`.
- **Firma del instalador** que descarga el actualizador (minisign, Authenticode o
  `.sig` en la release); la URL y el tiempo de espera ya se comprueban
  (`tauri/src/sistema.rs:101`).
- **Enviar la API key solo por https**: ya lo hace el asistente de la 4.0; faltan
  el token de INARI, `Cliente::desde` y la 3.x (`tauri/src/asistente.rs:66`).
- **Aviso diario en Mac** de quien viene de la 3.x: la documentacion ya explica
  como quitarlo; falta que la 4.0 retire o gestione el LaunchAgent (`README.md:234`).
- **Desinstalar la 4.x deja la tarea programada del aviso**: si se borra al
  desinstalar, tambien se borraria al actualizar a mano con «Desinstalar antes de
  instalar» (`tauri/nsis/hooks.nsh:89`).
- **Permiso parcial**: marcado en local descuenta de la jornada fichada;
  imputado como actividad, de la oficial con desayuno. Elegir una regla para los
  dos (`rellenar_horas.py:1319`).
- **Dia de teletrabajo con INARI**: los apuntes de ProyectosTIC de ese dia no se
  ven ni cuentan para repetidos y excesos (`tauri/src/apuntes.rs:237`).
- **Contraste del tema oscuro**: texto blanco sobre el azul claro (2,8:1), el
  ambar y el rojo; hay que elegir colores (`web/app.css:184`).
- **Barra de la semana en la ventana minima**: en dos lineas ocupa un 16-20 % del
  alto; el titulo ya va en una linea, falta decidir si se ocultan el total o las
  etiquetas (`web/app.css:233`).
- **Buscar en todo**: un texto que es solo un numero busca siempre la tarea con
  ese id, y la busqueda por texto se corta en 50 sin decirlo
  (`tauri/src/openproject.rs:147`).

- **Plantillas de tarea con persona**: hoy solo guardan «a mí» o «a nadie»;
  para quien crea a menudo la misma tarea para un companero, que recuerden a
  quien (salio al repasar el flujo de asignar; de momento no se hace).

### Grandes

- **Pruebas de la escritura de apuntes en Rust** (anadir, borrar, editar dia,
  mover, deshacer, completar, copiar): hace falta un cliente de ProyectosTIC
  falso (trait o servidor HTTP de prueba) (`tauri/src/apuntes.rs:440`).
- **Accesibilidad**: menus con roles y flechas, fondo inerte bajo el modal y el
  PIN, trampa y devolucion del foco en los dialogos (`web/app.js:325`,
  `web/dialogos.js:33`).
- **«+» de una favorita a varios dias con horas distintas**: deja varios pasos de
  Deshacer; hace falta un metodo del motor que acepte horas por dia
  (`web/app.js:861`).
- **Buscar tarea**: cursor y ancla de Mayus por indice de fila; al llegar tareas
  de un proyecto de mas arriba apuntan a otra fila (`web/dialogos.js:2396`).
- **Menus del «+», Copiar y Plantillas** no siguen al desplazar la pagina (el
  buscador de tareas ya si) (`web/app.js:341`).
- **demo.js** valida menos que el motor en `mover_apunte` y no imita la espera
  de `pin_comprobar` (`web/demo.js:481`).

### Publicacion (GitHub)

- **La release se publica por partes**: cada sistema sube lo suyo a una release
  ya visible. Crearla como borrador y publicarla al final; probarlo con una
  etiqueta de ensayo (`.github/workflows/release.yml:157`).
- **Fijar por SHA las acciones de terceros** y la version de `@tauri-apps/cli`
  (los permisos por job ya estan) (`.github/workflows/release.yml:139`).
- **`cargo test` en cada pata de la matriz**: ya tiene limite de tiempo; falta
  decidir si se pasa a un job unico (`.github/workflows/release.yml:129`).
- **Causa del cuelgue de mac-x64 en la rc.7**: sin confirmar; hace falta el log
  de esa ejecucion (`CONTEXTO_DESARROLLO.md`).

### Descartados por ahora

- Una respuesta 200 que no es JSON (portal cautivo) da un error en ingles: con
  https casi no se da (`tauri/src/openproject.rs:79`).
- Los id de apunte que llegan del JS van tal cual a la ruta de DELETE/PATCH: hace
  falta JS manipulado, que ya puede llamar a todo (`tauri/src/openproject.rs:233`).
