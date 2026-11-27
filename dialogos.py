#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dialogos.py - Ventanas secundarias (Toplevel) de FichaCSIRC.

Cada funcion recibe `app` (la ventana principal, registrar_gui.App) y opera
sobre ella: lee su cache de dias, lanza trabajo en hilo, refresca al terminar.
Separarlas de la ventana principal mantiene registrar_gui.py enfocado en el
flujo del dia a dia.
"""

import csv
import webbrowser
import calendar
import datetime as dt
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

import rellenar_horas as core
from fichaui import (COLOR_DANGER, COLOR_MUTED, COLOR_SUCCESS, COLOR_WARNING,
                     abrir_con_sistema, en_hilo, no_encoger)

MESES_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
            "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def abrir_editar(app):
    """Doble clic en un apunte: editar horas, actividad y comentario."""
    sel = app.tree.selection()
    if not sel:
        return
    tags = app.tree.item(sel[0], "tags")
    if len(tags) < 2:
        return
    entry_id, fecha = tags[0], tags[1]
    apunte = None
    for a in (app._cache_dia.get(fecha) or []):
        if str(a["id"]) == str(entry_id):
            apunte = a
            break
    if not apunte:
        return
    top = tk.Toplevel(app.root)
    top.title("Editar apunte")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text=apunte["wp_titulo"],
              font=("Segoe UI", 10, "bold")).grid(row=0, column=0,
                                                  columnspan=2, sticky="w")
    ttk.Label(frm, text=f"Fecha: {fecha}").grid(row=1, column=0, columnspan=2,
                                                sticky="w", pady=(0, 8))
    ttk.Label(frm, text="Horas:").grid(row=2, column=0, sticky="w", pady=3)
    e_h = ttk.Entry(frm, width=8)
    e_h.insert(0, f"{apunte['horas']:g}")
    e_h.grid(row=2, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="Actividad:").grid(row=3, column=0, sticky="w", pady=3)
    c_a = ttk.Combobox(frm, state="readonly", width=24,
                       values=list(app.cbo_act["values"]))
    if apunte["actividad"]:
        c_a.set(apunte["actividad"])
    c_a.grid(row=3, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="Comentario:").grid(row=4, column=0, sticky="w", pady=3)
    e_c = ttk.Entry(frm, width=42)
    e_c.insert(0, apunte["comentario"])
    e_c.grid(row=4, column=1, sticky="we", padx=6)
    frm.columnconfigure(1, weight=1)

    def guardar():
        try:
            horas = float(e_h.get().strip().replace(",", "."))
            if not 0 < horas <= 24:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Horas", "Escribe un número de horas válido.",
                                   parent=top)
            return
        actividad = c_a.get() or None
        if actividad == apunte["actividad"]:
            # sin cambiar: no se manda (si ya no existe en la tarea, el motor
            # rechazaria el cambio y no se podrian corregir las horas)
            actividad = None
        comentario = e_c.get().strip()
        top.destroy()
        app.status.config(text="Guardando cambios...")

        def al_terminar(res, err):
            if err:
                app.refrescar()
                messagebox.showerror("Error", f"No se pudo actualizar:\n{err}")
                return
            app._msg_pendiente = "Apunte actualizado."
            app.refrescar()

        en_hilo(app.root, lambda: core.actualizar_entrada(
            entry_id, horas, comentario, actividad, apunte["wp_id"]), al_terminar)

    e_h.bind("<Return>", lambda _e: guardar())
    e_c.bind("<Return>", lambda _e: guardar())
    btns = ttk.Frame(frm)
    btns.grid(row=5, column=0, columnspan=2, sticky="e", pady=(10, 0))
    ttk.Button(btns, text="Guardar", command=guardar).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")
    top._horas = e_h               # para los tests
    return top


def abrir_resumen_mes(app):
    """Resumen del mes: progreso, totales, estado y dias incompletos.
    Con ← → se navega de mes en mes; doble clic en un dia incompleto
    lleva a su semana. Devuelve el Toplevel (util para los tests)."""
    ref = app.lunes + dt.timedelta(days=3)  # jueves: mes dominante de la semana
    estado = {"anio": ref.year, "mes": ref.month, "seq": 0}
    top = tk.Toplevel(app.root)
    top.title("Resumen del mes")
    top.transient(app.root)
    top.grab_set()
    top.resizable(False, False)
    frm = ttk.Frame(top, padding=16)
    frm.pack(fill="both", expand=True)

    # Cabecera: ← Mes Año →
    head = ttk.Frame(frm)
    head.pack(fill="x", pady=(0, 10))
    b_ant = ttk.Button(head, text="←", width=3)
    b_ant.pack(side="left")
    b_sig = ttk.Button(head, text="→", width=3)
    b_sig.pack(side="right")
    lbl_mes = ttk.Label(head, text="", anchor="center",
                        font=("TkDefaultFont", 13, "bold"))
    lbl_mes.pack(side="left", expand=True, fill="x")

    # Barra de progreso del mes (como las tarjetas de dia)
    cv = tk.Canvas(frm, width=360, height=10, highlightthickness=0)
    cv.pack(fill="x", pady=(0, 12))
    barra = {"frac": 0.0, "color": COLOR_SUCCESS}

    def dibujar(_e=None):
        cv.delete("all")
        ancho = max(cv.winfo_width(), 1)
        cv.create_rectangle(0, 0, ancho, 10, fill="#e5e7eb", width=0)
        if barra["frac"] > 0:
            cv.create_rectangle(0, 0, int(ancho * barra["frac"]), 10,
                                fill=barra["color"], width=0)
    cv.bind("<Configure>", dibujar)

    # Cifras: etiqueta discreta a la izquierda, valor grande a la derecha
    datos = ttk.Frame(frm)
    datos.pack(fill="x")
    datos.columnconfigure(0, weight=1)

    def fila(fila_n, texto):
        ttk.Label(datos, text=texto,
                  foreground=COLOR_MUTED).grid(row=fila_n, column=0,
                                               sticky="w", pady=2)
        v = ttk.Label(datos, text="…", font=("TkDefaultFont", 12, "bold"))
        v.grid(row=fila_n, column=1, sticky="e", pady=2)
        return v

    v_reg = fila(0, "Registrado")
    v_hoy = fila(1, "Objetivo hasta hoy")
    v_mes = fila(2, "Objetivo del mes")

    lbl_estado = ttk.Label(frm, text="", font=("TkDefaultFont", 11, "bold"))
    lbl_estado.pack(anchor="w", pady=(10, 0))
    lbl_tt = ttk.Label(frm, text="", foreground=COLOR_MUTED)  # cubo teletrabajo INARI

    lbl_inc = ttk.Label(frm, text="Días incompletos (doble clic para ir):",
                        foreground=COLOR_MUTED)
    tv = ttk.Treeview(frm, columns=("dia", "horas"), show="", height=5)
    tv.column("dia", width=240)
    tv.column("horas", width=120, anchor="e")

    btns = ttk.Frame(frm)
    btns.pack(fill="x", side="bottom", pady=(12, 0))
    ttk.Button(btns, text="Cerrar", command=top.destroy).pack(side="right")

    def ir_a_dia(_e=None):
        sel = tv.selection()
        if not sel:
            return
        d = dt.date.fromisoformat(sel[0])
        app.lunes = d - dt.timedelta(days=d.weekday())
        top.destroy()
        app.refrescar()
    tv.bind("<Double-1>", ir_a_dia)
    tv.bind("<Return>", ir_a_dia)

    def cargar():
        anio, mes = estado["anio"], estado["mes"]
        estado["seq"] += 1
        seq = estado["seq"]
        lbl_mes.config(text=f"{MESES_ES[mes - 1].capitalize()} {anio}")
        lbl_estado.config(text="Consultando el mes...", foreground=COLOR_MUTED)
        for v in (v_reg, v_hoy, v_mes):
            v.config(text="…")
        lbl_inc.pack_forget()
        tv.pack_forget()
        tv.delete(*tv.get_children())
        ultimo = calendar.monthrange(anio, mes)[1]
        dias = [dt.date(anio, mes, n) for n in range(1, ultimo + 1)]
        hoy = dt.date.today()

        def trabajo():
            import destinos
            inari_cfg = destinos.configurado()
            total = obj_hasta_hoy = obj_mes = 0.0
            tt_horas, tt_dias = 0.0, 0
            incompletos = []
            for d in dias:
                if d.weekday() >= 5:
                    continue
                obj = core.objetivo_de(d)
                obj_mes += obj
                iso = d.isoformat()
                # En un dia de teletrabajo las horas son las de INARI (no las de
                # ProyectosTIC): cubos disjuntos, sin doble conteo.
                if inari_cfg and core.es_teletrabajo(iso):
                    reg = destinos.horas_dia(iso)
                    if reg:
                        tt_horas += reg
                        tt_dias += 1
                else:
                    reg = sum(a["horas"] for a in core.entradas_dia(iso))
                total += reg
                if d <= hoy:
                    obj_hasta_hoy += obj
                    if obj and reg < obj - 0.001:
                        incompletos.append((d, reg, obj))
            return total, obj_hasta_hoy, obj_mes, incompletos, tt_horas, tt_dias

        def al_terminar(res, err):
            if not top.winfo_exists() or seq != estado["seq"]:
                return
            if err:
                lbl_estado.config(text=f"No se pudo consultar el mes: {err}",
                                  foreground=COLOR_DANGER)
                return
            total, obj_hoy, obj_mes, incompletos, tt_horas, tt_dias = res
            v_reg.config(text=core._fmt(total))
            v_hoy.config(text=core._fmt(obj_hoy))
            v_mes.config(text=core._fmt(obj_mes))
            if tt_dias:
                lbl_tt.config(text=f"Incluye teletrabajo en INARI: "
                                   f"{core._fmt(tt_horas)} en {tt_dias} día(s)")
                lbl_tt.pack(anchor="w", before=lbl_inc if lbl_inc.winfo_ismapped() else btns)
            else:
                lbl_tt.pack_forget()
            al_dia = total >= obj_hoy - 0.001
            if al_dia:
                lbl_estado.config(text="Al día ✔", foreground=COLOR_SUCCESS)
            else:
                lbl_estado.config(
                    text=f"Te faltan {core._fmt(obj_hoy - total)} para estar al día",
                    foreground=COLOR_WARNING)
            frac = (total / obj_mes) if obj_mes else 0.0
            barra["frac"] = max(0.0, min(frac, 1.0))
            barra["color"] = COLOR_SUCCESS if al_dia else COLOR_WARNING
            dibujar()
            if incompletos:
                lbl_inc.pack(anchor="w", pady=(10, 2), before=btns)
                tv.configure(height=min(len(incompletos), 8))
                for d, reg, obj in incompletos:
                    tv.insert("", "end", iid=d.isoformat(),
                              values=(f"{core.DIAS_ES[d.weekday()]} "
                                      f"{d.strftime('%d/%m')}",
                                      f"{core._fmt(reg)} / {core._fmt(obj)}"))
                tv.pack(fill="x", before=btns)

        en_hilo(app.root, trabajo, al_terminar)

    def cambiar(delta):
        m = estado["mes"] + delta
        estado["anio"] += (m - 1) // 12
        estado["mes"] = (m - 1) % 12 + 1
        cargar()

    b_ant.configure(command=lambda: cambiar(-1))
    b_sig.configure(command=lambda: cambiar(1))
    top._resumen = {"reg": v_reg, "hoy": v_hoy, "mes": v_mes,
                    "estado": lbl_estado, "titulo": lbl_mes}  # para tests
    cargar()
    return top


def abrir_eliminar_dia(app, dia):
    """Elimina apuntes de UN dia, eligiendo uno, varios o todos.

    Desde el menu del boton derecho: senalas el dia y marcas que borrar, sin
    tener que buscarlos en la tabla ni acordarte de Ctrl+clic."""
    fecha = dia.isoformat()
    apuntes = app._cache_dia.get(fecha) or []
    cabecera = f"{core.DIAS_ES[dia.weekday()]} {dia.strftime('%d/%m/%Y')}"
    if not apuntes:
        messagebox.showinfo("Eliminar apuntes",
                            f"{cabecera} no tiene apuntes.", parent=app.root)
        return None

    top = tk.Toplevel(app.root)
    top.title("Eliminar apuntes del día")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)

    # Pie primero: los botones nunca se quedan sin hueco al encoger.
    btns = ttk.Frame(frm)
    btns.pack(fill="x", side="bottom", pady=(12, 0))
    ttk.Label(frm, text=cabecera,
              font=("TkDefaultFont", 11, "bold")).pack(anchor="w")
    ttk.Label(frm, text="Marca lo que quieras eliminar:",
              foreground=COLOR_MUTED).pack(anchor="w", pady=(0, 8))

    marcas = []
    for a in apuntes:
        v = tk.BooleanVar(value=False)
        txt = (f"{core._fmt(a['horas'])}  ·  {str(a.get('wp_titulo') or '')[:42]}"
               f"  ·  {str(a.get('actividad') or '')[:24]}")
        if a.get("comentario"):
            txt += f"  ·  «{str(a['comentario'])[:28]}»"
        ttk.Checkbutton(frm, text=txt, variable=v).pack(anchor="w", pady=1)
        marcas.append((v, a))

    v_todos = tk.BooleanVar(value=False)

    def alternar_todos():
        for v, _a in marcas:
            v.set(v_todos.get())
    ttk.Separator(frm, orient="horizontal").pack(fill="x", pady=8)
    ttk.Checkbutton(frm, text=f"Todos ({len(apuntes)})", variable=v_todos,
                    command=alternar_todos).pack(anchor="w")

    def eliminar():
        elegidos = [a for v, a in marcas if v.get()]
        if not elegidos:
            messagebox.showinfo("Eliminar apuntes",
                                "No has marcado ningún apunte.", parent=top)
            return
        lote = []
        for a in elegidos:
            destino = a.get("destino", "op")
            lote.append((str(a["id"]), destino,
                         app._datos_para_deshacer(str(a["id"]), fecha, destino)))
        top.destroy()
        app._borrar_lote(lote)

    ttk.Button(btns, text="Eliminar marcados", command=eliminar).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")
    no_encoger(top)
    top._marcas = marcas      # para los tests
    return top


def guardar_dia_como_plantilla(app, dia, parent=None):
    """Guarda los apuntes de UN dia como plantilla. Devuelve su nombre o None.

    Se usa desde el menu del boton derecho de la tarjeta (lo natural: senalas el
    dia que quieres) y desde el dialogo de Plantillas."""
    ventana = parent or app.root
    apuntes = app._cache_dia.get(dia.isoformat()) or []
    if not apuntes:
        messagebox.showinfo(
            "Plantilla",
            f"{core.DIAS_ES[dia.weekday()]} {dia.strftime('%d/%m')} no tiene "
            "apuntes que guardar.", parent=ventana)
        return None
    sugerido = f"Día tipo ({core._fmt(sum(a['horas'] for a in apuntes))})"
    nombre = simpledialog.askstring(
        "Plantilla", f"Nombre para la plantilla del "
                     f"{core.DIAS_ES[dia.weekday()]} {dia.strftime('%d/%m')}:",
        initialvalue=sugerido, parent=ventana)
    if not nombre or not nombre.strip():
        return None
    core.guardar_plantilla(nombre.strip(), [
        {"id": a["wp_id"], "nombre": a["wp_titulo"], "horas": a["horas"],
         "comentario": a["comentario"], "actividad": a["actividad"]}
        for a in apuntes])
    app.status.config(text=f"Plantilla «{nombre.strip()}» guardada "
                           f"({len(apuntes)} apuntes).")
    return nombre.strip()


def abrir_plantillas(app):
    top = tk.Toplevel(app.root)
    top.title("Plantillas de apuntes")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=10)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Una plantilla guarda los apuntes de un día típico\n"
                        "para aplicarlos de golpe a los días marcados.",
              foreground="#666").pack(anchor="w")
    lb = tk.Listbox(frm, height=8, exportselection=False)
    lb.pack(fill="both", expand=True, pady=6)
    # Con la lista vacia hay que decir COMO se crea la primera: un recuadro en
    # blanco no explica nada y se acaba pulsando "Aplicar", que no es el camino.
    lbl_vacia = ttk.Label(
        frm, foreground=COLOR_MUTED, justify="left", wraplength=420,
        text="Todavía no tienes plantillas.\n\nPara crear una: marca el día con "
             "las horas que quieras guardar y pulsa «Guardar día marcado como "
             "plantilla».\nTambién con botón derecho sobre el día → Apuntes del "
             "día → Guardar este día como plantilla.")

    def repintar():
        lb.delete(0, "end")
        for p in core.PLANTILLAS:
            n = len(p.get("apuntes", []))
            tot = sum(a.get("horas", 0) for a in p.get("apuntes", []))
            lb.insert("end", f"{p['nombre']}  ({n} apuntes, {core._fmt(tot)})")
        vacia = not core.PLANTILLAS
        if vacia:
            lbl_vacia.pack(anchor="w", pady=(0, 6))
        else:
            lbl_vacia.pack_forget()
        # Aplicar y Eliminar no tienen sentido sin plantillas: desactivados.
        for b in getattr(top, "_botones_plantilla", ()):
            b.configure(state=("disabled" if vacia else "normal"))
    repintar()

    def guardar_actual():
        marcados = app._dias_marcados()
        if len(marcados) != 1:
            messagebox.showwarning(
                "Plantilla", "Marca exactamente un día (el que quieres guardar).",
                parent=top)
            return
        if guardar_dia_como_plantilla(app, marcados[0], parent=top):
            repintar()

    def aplicar():
        sel = lb.curselection()
        if not sel:
            messagebox.showinfo("Plantilla", "Elige una plantilla de la lista.",
                                parent=top)
            return
        plantilla = core.PLANTILLAS[sel[0]]
        dias = app._dias_marcados()
        if not dias:
            messagebox.showwarning("Plantilla", "Marca al menos un día de destino.",
                                   parent=top)
            return
        if not messagebox.askyesno(
                "Plantilla",
                f"¿Aplicar '{plantilla['nombre']}' "
                f"({len(plantilla['apuntes'])} apuntes) a {len(dias)} día(s)?\n"
                "(Se saltan las tareas que ya tengan apunte ese día.)",
                parent=top):
            return
        top.destroy()
        cache = dict(app._cache_dia)
        app.status.config(text="Aplicando plantilla...")

        def trabajo():
            creados = saltados = errores = 0
            ultimo = ""
            for d in dias:
                existentes = cache.get(d.isoformat())
                if existentes is None:
                    # No se pudo leer: aplicar a ciegas podria duplicar.
                    errores += len(plantilla["apuntes"])
                    ultimo = (f"no se pudieron leer los apuntes del "
                              f"{d.strftime('%d/%m')}; se ha saltado")
                    continue
                for a in plantilla["apuntes"]:
                    if any(str(e.get("wp_id")) == str(a["id"])
                           for e in existentes):
                        saltados += 1
                        continue
                    try:
                        core.crear_entrada(d.isoformat(), a["id"], a["horas"],
                                           a.get("comentario", ""),
                                           a.get("actividad"))
                        creados += 1
                    except Exception as ex:
                        errores += 1
                        ultimo = str(ex)
            return creados, saltados, errores, ultimo

        def al_terminar(res, err):
            if err:
                app.refrescar()
                messagebox.showerror("Error", f"No se pudo aplicar:\n{err}")
                return
            creados, saltados, errores, ultimo = res
            msg = f"Plantilla aplicada: {creados} apuntes."
            if saltados:
                msg += f" Saltados {saltados} (ya existían)."
            if errores:
                messagebox.showwarning(
                    "Con errores", f"{msg}\nErrores: {errores}. Último: {ultimo}")
            app._msg_pendiente = msg
            app.refrescar()

        en_hilo(app.root, trabajo, al_terminar)

    def borrar():
        sel = lb.curselection()
        if not sel:
            return
        nombre = core.PLANTILLAS[sel[0]]["nombre"]
        if messagebox.askyesno("Plantilla", f"¿Eliminar la plantilla '{nombre}'?",
                               parent=top):
            core.eliminar_plantilla(nombre)
            repintar()

    btns = ttk.Frame(frm)
    btns.pack(fill="x")
    b_aplicar = ttk.Button(btns, text="Aplicar a días marcados", command=aplicar)
    b_aplicar.pack(side="left")
    ttk.Button(btns, text="Guardar día marcado como plantilla",
               command=guardar_actual).pack(side="left", padx=6)
    b_borrar = ttk.Button(btns, text="Eliminar", command=borrar)
    b_borrar.pack(side="left")
    top._botones_plantilla = (b_aplicar, b_borrar)
    repintar()            # ya con los botones creados, para poder desactivarlos
    ttk.Button(btns, text="Cerrar", command=top.destroy).pack(side="right")


def abrir_buscar_tarea(app):
    top = tk.Toplevel(app.root)
    top.title("Buscar tarea")
    top.geometry("580x480")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=10)
    frm.pack(fill="both", expand=True)

    ttk.Label(frm, text="Proyecto:").grid(row=0, column=0, sticky="w")
    cbo = ttk.Combobox(frm, state="readonly", width=52)
    cbo.grid(row=0, column=1, sticky="we", padx=4, pady=3)
    ttk.Label(frm, text="Filtro:").grid(row=1, column=0, sticky="w")
    ent = ttk.Entry(frm)
    ent.grid(row=1, column=1, sticky="we", padx=4, pady=3)
    b_todo = ttk.Button(frm, text="Buscar en todo")
    b_todo.grid(row=1, column=2, padx=(4, 0), pady=3)
    lb = tk.Listbox(frm, height=16, selectmode="extended", exportselection=False)
    lb.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=6)
    sb = ttk.Scrollbar(frm, orient="vertical", command=lb.yview)
    sb.grid(row=2, column=2, sticky="ns")
    lb.configure(yscrollcommand=sb.set)
    estado = ttk.Label(frm, text="Cargando proyectos...")
    estado.grid(row=3, column=0, columnspan=2, sticky="w")
    var_fav = tk.BooleanVar(value=False)
    ttk.Checkbutton(frm, text="Añadir también a favoritas (se guarda en la configuración)",
                    variable=var_fav).grid(row=4, column=0, columnspan=2,
                                           sticky="w", pady=(4, 0))
    frm.rowconfigure(2, weight=1)
    frm.columnconfigure(1, weight=1)

    estado_data = {"tareas": [], "filtradas": []}
    proyectos = []
    carga_seq = [0]

    def proyectos_cargados(res, err):
        if not top.winfo_exists():
            return
        if err:
            top.destroy()
            messagebox.showerror("Sin conexión",
                                 f"No pude cargar los proyectos de ProyectosTic:\n{err}")
            return
        if not res:
            top.destroy()
            messagebox.showinfo("Buscar", "No apareces asignado a ningún proyecto.")
            return
        proyectos[:] = res
        cbo["values"] = [f"{p['id']} - {p['nombre']}" for p in proyectos]
        estado.config(text=f"{len(proyectos)} proyectos. Elige uno para ver sus tareas.")

    en_hilo(app.root, core.proyectos, proyectos_cargados)

    def pintar(*_):
        f = ent.get().strip().lower()
        lb.delete(0, "end")
        estado_data["filtradas"] = [
            t for t in estado_data["tareas"]
            if f in t["nombre"].lower() or f in str(t["id"])]
        for t in estado_data["filtradas"]:
            lb.insert("end", f"{t['id']} - {t['nombre']}")

    def cargar(*_):
        idx = cbo.current()
        if idx < 0:
            return
        estado.config(text="Cargando tareas...")
        pid = proyectos[idx]["id"]
        carga_seq[0] += 1
        seq = carga_seq[0]

        def tareas_cargadas(res, err):
            if not top.winfo_exists() or seq != carga_seq[0]:
                return  # dialogo cerrado o ya se pidio otro proyecto
            if err:
                estado.config(text="")
                if "403" in str(err):
                    messagebox.showinfo(
                        "Sin permiso",
                        "No tienes permiso para ver las tareas de este proyecto.\n"
                        "Elige otro proyecto.", parent=top)
                else:
                    messagebox.showerror(
                        "Error", f"No pude cargar las tareas:\n{err}", parent=top)
                return
            estado_data["tareas"] = res
            pintar()
            estado.config(text=f"{len(res)} tareas. "
                               "Filtra y elige (Ctrl o Mayús: varias).")

        en_hilo(app.root, lambda: core.tareas_proyecto(pid), tareas_cargadas)

    def buscar_global(*_):
        """Busca por texto en TODOS los proyectos (sin pasar por proyecto)."""
        texto = ent.get().strip()
        if len(texto) < 3:
            estado.config(text="Escribe al menos 3 letras y pulsa "
                               "'Buscar en todo' (o Enter).")
            return
        estado.config(text=f"Buscando «{texto}» en todos los proyectos...")
        carga_seq[0] += 1
        seq = carga_seq[0]

        def encontradas(res, err):
            if not top.winfo_exists() or seq != carga_seq[0]:
                return
            if err:
                estado.config(text="")
                messagebox.showerror("Error", f"No pude buscar:\n{err}",
                                     parent=top)
                return
            estado_data["tareas"] = res
            pintar()
            estado.config(
                text=(f"{len(res)} tareas encontradas en todos tus proyectos."
                      if res else f"Nada con «{texto}» en tus proyectos."))

        en_hilo(app.root, lambda: core.buscar_wp(texto), encontradas)

    b_todo.configure(command=buscar_global)
    ent.bind("<Return>", buscar_global)

    def elegir(*_):
        sels = lb.curselection()
        if not sels:
            return
        nuevas = [estado_data["filtradas"][i] for i in sels]
        for t in reversed(nuevas):
            if var_fav.get():
                core.anadir_favorito(t)
            elif all(str(t["id"]) != str(e["id"]) for e in app._extras):
                app._extras.insert(0, t)
        app._poblar_tareas()
        t0 = nuevas[0]
        app.cbo_tarea.set(f"{t0['id']} - {t0['nombre']}")
        if var_fav.get():
            app.status.config(
                text=f"{len(nuevas)} tarea(s) guardada(s) como favoritas.")
        elif len(nuevas) > 1:
            app.status.config(
                text=f"{len(nuevas)} tareas añadidas al desplegable de tareas.")
        top.destroy()

    cbo.bind("<<ComboboxSelected>>", cargar)
    ent.bind("<KeyRelease>", pintar)
    lb.bind("<Double-1>", elegir)
    lb.bind("<Return>", elegir)
    btns = ttk.Frame(frm)
    btns.grid(row=5, column=0, columnspan=2, sticky="e", pady=(6, 0))
    ttk.Button(btns, text="Elegir", command=elegir).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")


def abrir_exportar(app):
    hoy = dt.date.today()
    top = tk.Toplevel(app.root)
    top.title("Exportar a CSV")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Desde (DD/MM/AAAA):").grid(row=0, column=0, sticky="w", pady=3)
    e_desde = ttk.Entry(frm, width=14)
    e_desde.insert(0, hoy.replace(day=1).strftime("%d/%m/%Y"))
    e_desde.grid(row=0, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="Hasta (DD/MM/AAAA):").grid(row=1, column=0, sticky="w", pady=3)
    e_hasta = ttk.Entry(frm, width=14)
    e_hasta.insert(0, hoy.strftime("%d/%m/%Y"))
    e_hasta.grid(row=1, column=1, sticky="w", padx=6)
    lbl = ttk.Label(frm, text="")
    lbl.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

    vivo = {"v": True}

    def cerrar():
        vivo["v"] = False
        top.destroy()

    top.protocol("WM_DELETE_WINDOW", cerrar)

    def parsear(txt):
        for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
            try:
                return dt.datetime.strptime(txt.strip(), fmt).date()
            except ValueError:
                continue
        return None

    def progreso(texto):
        def _set():
            if top.winfo_exists():
                lbl.config(text=texto)
        try:
            app.root.after(0, _set)
        except Exception:
            pass

    def exportar():
        desde, hasta = parsear(e_desde.get()), parsear(e_hasta.get())
        if not desde or not hasta:
            messagebox.showwarning("Fechas",
                                   "Escribe las fechas como DD/MM/AAAA.", parent=top)
            return
        if hasta < desde:
            desde, hasta = hasta, desde
        ruta = filedialog.asksaveasfilename(
            parent=top, defaultextension=".csv",
            filetypes=[("CSV (Excel)", "*.csv")],
            initialfile=f"horas_{desde.isoformat()}_a_{hasta.isoformat()}.csv")
        if not ruta:
            return
        btn_exp.config(state="disabled")

        def trabajo():
            filas, total = [], 0.0
            d = desde
            while d <= hasta:
                if not vivo["v"]:
                    return None  # dialogo cerrado: cancelar
                progreso(f"Consultando {d.strftime('%d/%m/%Y')}...")
                try:
                    for a in core.entradas_dia(d.isoformat()):
                        filas.append([d.isoformat(),
                                      core.horas_csv(a["horas"]),
                                      a["wp_titulo"], a["actividad"], a["comentario"]])
                        total += a["horas"]
                except Exception as e:
                    raise RuntimeError(
                        f"No pude leer el {d.strftime('%d/%m/%Y')}:\n{e}")
                d += dt.timedelta(days=1)
            return filas, total

        def al_terminar(res, err):
            if not vivo["v"] or not top.winfo_exists():
                return
            btn_exp.config(state="normal")
            if err:
                lbl.config(text="")
                messagebox.showerror("Error", str(err), parent=top)
                return
            filas, total = res
            if not filas:
                lbl.config(text="")
                messagebox.showinfo("Exportar", "No hay apuntes en ese rango.", parent=top)
                return
            try:
                with open(ruta, "w", encoding="utf-8-sig", newline="") as fh:
                    w = csv.writer(fh, delimiter=";")
                    w.writerow(["Fecha", "Horas", "Tarea", "Actividad", "Comentario"])
                    w.writerows(filas)
                    w.writerow([])
                    w.writerow(["", core.horas_csv(total), "TOTAL"])
            except Exception as e:
                messagebox.showerror("Error",
                                     f"No se pudo escribir el CSV:\n{e}", parent=top)
                return
            cerrar()
            app.status.config(text=f"Exportados {len(filas)} apuntes ({total:g}h) a {ruta}")
            if messagebox.askyesno(
                    "Exportado",
                    f"{len(filas)} apuntes ({total:g}h) exportados a:\n{ruta}\n\n"
                    "¿Abrir el archivo ahora?"):
                try:
                    abrir_con_sistema(ruta)
                except Exception:
                    pass

        en_hilo(app.root, trabajo, al_terminar)

    btns2 = ttk.Frame(frm)
    btns2.grid(row=3, column=0, columnspan=2, sticky="e", pady=(10, 0))
    btn_exp = ttk.Button(btns2, text="Exportar", command=exportar)
    btn_exp.pack(side="right", padx=4)
    ttk.Button(btns2, text="Cancelar", command=cerrar).pack(side="right")


def abrir_importar_festivos(app):
    """Marca festivos como no laborables, eligiendo el ámbito."""
    top = tk.Toplevel(app.root)
    top.title("Importar festivos")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Marca como no laborables los festivos de:",
              font=("TkDefaultFont", 10, "bold")).pack(anchor="w")

    v_nac = tk.BooleanVar(value=True)
    v_and = tk.BooleanVar(value=True)
    v_loc = tk.BooleanVar(value=True)
    v_ugr = tk.BooleanVar(value=True)
    for txt, var in (("Nacionales", v_nac), ("Andalucía", v_and),
                     ("Locales (Granada capital)", v_loc),
                     ("Días propios UGR (Navidad, Semana Santa, San Pascual…)", v_ugr)):
        ttk.Checkbutton(frm, text=txt, variable=var,
                        command=lambda: recalc()).pack(anchor="w", pady=1)

    lbl = ttk.Label(frm, text="", justify="left", font=("Consolas", 9))
    lbl.pack(anchor="w", pady=(8, 0))
    ttk.Label(frm, text="Los festivos en domingo se estiman trasladados al lunes;\n"
                        "revísalos: el traslado real lo decide la Junta cada año.\n"
                        "Cualquiera se quita con botón derecho sobre su día.",
              foreground=COLOR_MUTED, justify="left").pack(anchor="w", pady=(8, 0))

    def _ambitos():
        amb = []
        if v_nac.get():
            amb.append("nacional")
        if v_and.get():
            amb.append("andalucia")
        if v_loc.get():
            amb.append("local")
        return tuple(amb)

    def recalc():
        pend = core.festivos_pendientes(_ambitos(), incluir_ugr=v_ugr.get())
        if not pend:
            lbl.config(text="No hay festivos nuevos que marcar con esta selección.")
        else:
            lineas = "\n".join(
                f"  {dt.date.fromisoformat(f).strftime('%d/%m/%Y')}  ·  {m}"
                for f, m in sorted(pend.items()))
            lbl.config(text=f"Se marcarán {len(pend)} días:\n{lineas}")
        b_imp.config(state=("normal" if pend else "disabled"))

    def importar():
        n = core.importar_festivos(_ambitos(), incluir_ugr=v_ugr.get())
        top.destroy()
        if n:
            app._msg_pendiente = f"{n} festivos marcados."
        app.repintar_local()

    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(12, 0))
    ttk.Button(btns, text="Cerrar", command=top.destroy).pack(side="right")
    b_imp = ttk.Button(btns, text="Importar", command=importar)
    b_imp.pack(side="right", padx=4)
    recalc()


def abrir_ajustes_dias(app):
    """Ajustes de vacaciones (cupo anual) y teletrabajo (cupo semanal)."""
    anio = dt.date.today().year
    top = tk.Toplevel(app.root)
    top.title("Vacaciones y teletrabajo")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)

    negrita = ("TkDefaultFont", 10, "bold")
    ttk.Label(frm, text="Vacaciones", font=negrita).grid(
        row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frm, text=f"Días de vacaciones al año ({anio}):").grid(
        row=1, column=0, sticky="w", pady=3)
    e_cupo = ttk.Spinbox(frm, from_=0, to=60, width=6)
    e_cupo.set(core.cupo_vacaciones())
    e_cupo.grid(row=1, column=1, sticky="w", padx=6)
    usadas = core.vacaciones_usadas(anio)
    ttk.Label(frm, text=f"Ya usados este año: {usadas}",
              foreground=COLOR_MUTED).grid(row=2, column=0, columnspan=2, sticky="w")
    ttk.Label(frm, text="Fijos: 22, +1 a los 15/20/25/30 años.\n"
                        "Interinos: los que te corresponden por prorrateo (RRHH).",
              foreground=COLOR_MUTED).grid(row=3, column=0, columnspan=2,
                                           sticky="w", pady=(2, 10))

    ttk.Label(frm, text="Teletrabajo", font=negrita).grid(
        row=4, column=0, columnspan=2, sticky="w")
    ttk.Label(frm, text="Días de teletrabajo por semana:").grid(
        row=5, column=0, sticky="w", pady=3)
    e_tt = ttk.Spinbox(frm, from_=0, to=5, width=6)
    e_tt.set(core.teletrabajo_por_semana())
    e_tt.grid(row=5, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="0 = no llevar la cuenta.",
              foreground=COLOR_MUTED).grid(row=6, column=0, columnspan=2, sticky="w")

    def guardar():
        # El Spinbox admite texto libre: validar tipo, finitud y rango
        # (int(float('1e999')) lanza OverflowError, que no es ValueError).
        try:
            cupo = int(float(str(e_cupo.get()).replace(",", ".")))
            tt = int(float(str(e_tt.get()).replace(",", ".")))
        except (ValueError, OverflowError):
            messagebox.showwarning("Valores", "Escribe números válidos.", parent=top)
            return
        if not (0 <= cupo <= 60 and 0 <= tt <= 5):
            messagebox.showwarning(
                "Valores",
                "El cupo de vacaciones va de 0 a 60 días\n"
                "y el teletrabajo de 0 a 5 días por semana.", parent=top)
            return
        core.guardar_config_valores({"cupo_vacaciones": cupo,
                                     "teletrabajo_por_semana": tt})
        top.destroy()
        app.repintar_local()

    btns = ttk.Frame(frm)
    btns.grid(row=7, column=0, columnspan=2, sticky="e", pady=(12, 0))
    ttk.Button(btns, text="Guardar", command=guardar).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")
    no_encoger(top)   # si se encoge, Guardar/Cancelar quedarian fuera


def abrir_integraciones(app):
    """Configura la integración con INARI (Kanboard). Fase 1: solo lectura —
    activar, credenciales, probar conexión y descubrir proyecto/columna/carril/
    categoría por defecto. No escribe nada en INARI todavía."""
    import inari

    top = tk.Toplevel(app.root)
    top.title("Integraciones · INARI")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)
    frm.columnconfigure(1, weight=1)

    ttk.Label(frm, text="INARI (registro de días de teletrabajo en SisGes)",
              font=("TkDefaultFont", 10, "bold")).grid(
        row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

    v_activo = tk.BooleanVar(value=bool(core.config_valor("inari_activo", False)))
    ttk.Checkbutton(frm, text="Activar la integración con INARI",
                    variable=v_activo).grid(row=1, column=0, columnspan=3, sticky="w")

    def _fila(r, etiqueta, valor, oculto=False):
        ttk.Label(frm, text=etiqueta).grid(row=r, column=0, sticky="w", pady=3)
        e = ttk.Entry(frm, show="*" if oculto else "")
        e.insert(0, valor or "")
        e.grid(row=r, column=1, columnspan=2, sticky="we", padx=6)
        return e

    e_url = _fila(2, "URL jsonrpc:", core.config_valor("inari_url", inari.URL_POR_DEFECTO))
    e_usuario = _fila(3, "Usuario:", core.config_valor("inari_usuario", ""))
    e_token = _fila(4, "Token:", core.config_valor("inari_token", ""), oculto=True)
    ttk.Label(frm, text="Puedes pegar «usuario:token» en el campo Usuario.",
              foreground=COLOR_MUTED).grid(row=5, column=1, columnspan=2, sticky="w")

    lbl_test = ttk.Label(frm, text="")
    lbl_test.grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))

    # Desplegables de descubrimiento (se rellenan tras conectar)
    cbo_proy = ttk.Combobox(frm, state="readonly")
    cbo_col = ttk.Combobox(frm, state="readonly")
    cbo_car = ttk.Combobox(frm, state="readonly")
    cbo_cat = ttk.Combobox(frm, state="readonly")
    for r, txt, cbo in ((7, "Proyecto:", cbo_proy),
                        (8, "Columna (por defecto):", cbo_col),
                        (9, "Carril (por defecto):", cbo_car),
                        (10, "Categoría (por defecto):", cbo_cat)):
        ttk.Label(frm, text=txt).grid(row=r, column=0, sticky="w", pady=3)
        cbo.grid(row=r, column=1, columnspan=2, sticky="we", padx=6)
    ttk.Label(frm, text="Columna, carril y categoría son solo el valor inicial: "
                        "al registrar cada slot puedes cambiarlos.",
              foreground=COLOR_MUTED, wraplength=360, justify="left").grid(
        row=11, column=0, columnspan=3, sticky="w", pady=(2, 0))

    datos = {"proyectos": [], "columnas": [], "carriles": [], "categorias": []}

    def _leer_creds():
        # Aplica el pegado "usuario:token" si el token está vacío.
        usuario, token = e_usuario.get().strip(), e_token.get().strip()
        if not token:
            u2, t2 = inari.separar_credencial(usuario)
            if t2:
                usuario, token = u2, t2
                e_usuario.delete(0, "end"); e_usuario.insert(0, usuario)
                e_token.delete(0, "end"); e_token.insert(0, token)
        return e_url.get().strip(), usuario, token

    def _poblar(cbo, items, id_guardado, clave):
        datos[clave] = items
        cbo["values"] = [f"{i['id']} - {i['nombre']}" for i in items]
        idx = next((n for n, i in enumerate(items) if str(i["id"]) == str(id_guardado)), 0)
        if items:
            cbo.current(idx)

    def _sel_id(cbo, clave):
        i = cbo.current()
        return datos[clave][i]["id"] if 0 <= i < len(datos[clave]) else None

    def cargar_tablero(_e=None):
        url, usuario, token = _leer_creds()
        pid = _sel_id(cbo_proy, "proyectos")
        if pid is None:
            return
        lbl_test.config(text="Cargando columnas, carriles y categorías...",
                        foreground=COLOR_MUTED)

        def trabajo():
            return (inari.columnas(url, usuario, token, pid),
                    inari.carriles(url, usuario, token, pid),
                    inari.categorias(url, usuario, token, pid))

        def al_terminar(res, err):
            if not top.winfo_exists():
                return
            if err:
                lbl_test.config(text=str(err), foreground=COLOR_DANGER)
                return
            cols, cars, cats = res
            _poblar(cbo_col, cols, core.config_valor("inari_column_id"), "columnas")
            _poblar(cbo_car, cars, core.config_valor("inari_swimlane_id"), "carriles")
            _poblar(cbo_cat, cats, core.config_valor("inari_category_id"), "categorias")
            lbl_test.config(text="Tablero cargado. Elige los valores por defecto.",
                            foreground=COLOR_SUCCESS)

        en_hilo(app.root, trabajo, al_terminar)

    cbo_proy.bind("<<ComboboxSelected>>", cargar_tablero)

    def probar():
        url, usuario, token = _leer_creds()
        if not (url and usuario and token):
            lbl_test.config(text="Escribe URL, usuario y token.", foreground=COLOR_WARNING)
            return
        lbl_test.config(text="Probando conexión...", foreground=COLOR_MUTED)

        def al_terminar(res, err):
            if not top.winfo_exists():
                return
            if err:
                lbl_test.config(text=str(err), foreground=COLOR_DANGER)
                return
            nombre = (res or {}).get("name") or (res or {}).get("username") or "usuario"
            lbl_test.config(text=f"Conexión correcta. Hola, {nombre}. Cargando proyectos...",
                            foreground=COLOR_SUCCESS)

            def proy_ok(res2, err2):
                if not top.winfo_exists():
                    return
                if err2:
                    lbl_test.config(text=str(err2), foreground=COLOR_DANGER)
                    return
                _poblar(cbo_proy, res2, core.config_valor("inari_project_id"), "proyectos")
                if res2:
                    cargar_tablero()

            en_hilo(app.root, lambda: inari.proyectos(url, usuario, token), proy_ok)

        en_hilo(app.root, lambda: inari.probar_conexion(url, usuario, token), al_terminar)

    def guardar():
        url, usuario, token = _leer_creds()
        core.guardar_config_valores({
            "inari_activo": bool(v_activo.get()),
            "inari_url": url or inari.URL_POR_DEFECTO,
            "inari_usuario": usuario,
            "inari_token": token,
            "inari_project_id": _sel_id(cbo_proy, "proyectos"),
            "inari_column_id": _sel_id(cbo_col, "columnas"),
            "inari_swimlane_id": _sel_id(cbo_car, "carriles"),
            "inari_category_id": _sel_id(cbo_cat, "categorias"),
        })
        top.destroy()
        app.status.config(text="Configuración de INARI guardada.")

    btns = ttk.Frame(frm)
    btns.grid(row=12, column=0, columnspan=3, sticky="e", pady=(12, 0))
    ttk.Button(btns, text="Probar conexión", command=probar).pack(side="left")
    ttk.Button(btns, text="Guardar", command=guardar).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")

    no_encoger(top)   # si se encoge, la fila de botones quedaria fuera

    # Si ya había credenciales guardadas, intenta poblar los desplegables al abrir.
    if core.config_valor("inari_usuario") and core.config_valor("inari_token"):
        probar()


def abrir_slot_inari(app, dia):
    """Registrar un slot de teletrabajo en INARI para 'dia' (date).

    Cada slot es una tarea independiente de INARI, con su columna/carril/
    categoría propias (se eligen aquí, prerrellenadas con el último valor usado
    o el de por defecto). Escribe de inmediato."""
    import destinos
    import inari
    fecha = dia.isoformat()
    url, usuario, token = destinos._creds()
    pid = destinos._proyecto()

    top = tk.Toplevel(app.root)
    top.title("Registrar slot en INARI")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)
    frm.columnconfigure(1, weight=1)

    ttk.Label(frm, text=f"{core.DIAS_ES[dia.weekday()]} {dia.strftime('%d/%m/%Y')} · teletrabajo",
              font=("TkDefaultFont", 10, "bold")).grid(row=0, column=0, columnspan=3,
                                                       sticky="w", pady=(0, 8))

    ttk.Label(frm, text="Inicio (HH:MM):").grid(row=1, column=0, sticky="w", pady=3)
    e_ini = ttk.Entry(frm, width=8)
    e_ini.grid(row=1, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="Fin (HH:MM):").grid(row=2, column=0, sticky="w", pady=3)
    e_fin = ttk.Entry(frm, width=8)
    e_fin.grid(row=2, column=1, sticky="w", padx=6)
    lbl_dur = ttk.Label(frm, text="", foreground=COLOR_MUTED)
    lbl_dur.grid(row=2, column=2, sticky="w")
    ttk.Label(frm, text="Descripción:").grid(row=3, column=0, sticky="w", pady=3)
    e_desc = ttk.Entry(frm, width=42)
    e_desc.grid(row=3, column=1, columnspan=2, sticky="we", padx=6)

    # Clasificación por slot: columna / carril / categoría.
    cbo_col = ttk.Combobox(frm, state="readonly")
    cbo_car = ttk.Combobox(frm, state="readonly")
    cbo_cat = ttk.Combobox(frm, state="readonly")
    for r, txt, cbo in ((4, "Columna:", cbo_col), (5, "Carril:", cbo_car),
                        (6, "Categoría:", cbo_cat)):
        ttk.Label(frm, text=txt).grid(row=r, column=0, sticky="w", pady=3)
        cbo.grid(row=r, column=1, columnspan=2, sticky="we", padx=6)

    lbl_msg = ttk.Label(frm, text="Cargando opciones del tablero...",
                        foreground=COLOR_MUTED, wraplength=380, justify="left")
    lbl_msg.grid(row=7, column=0, columnspan=3, sticky="w", pady=(6, 0))

    datos = {"columnas": [], "carriles": [], "categorias": []}

    def _poblar(cbo, items, id_pref, clave):
        datos[clave] = items
        cbo["values"] = [f"{i['nombre']}" for i in items]
        idx = next((n for n, i in enumerate(items) if str(i["id"]) == str(id_pref)), 0)
        if items:
            cbo.current(idx)

    def _sel_id(cbo, clave):
        i = cbo.current()
        return datos[clave][i]["id"] if 0 <= i < len(datos[clave]) else None

    # Preferencia: último valor usado; si no, el de por defecto de config.
    def _pref(clave):
        return (core.config_valor(f"inari_last_{clave}")
                or core.config_valor(f"inari_{clave}"))

    def cargar_tablero():
        def trabajo():
            return (inari.columnas(url, usuario, token, pid),
                    inari.carriles(url, usuario, token, pid),
                    inari.categorias(url, usuario, token, pid))

        def al_terminar(res, err):
            if not top.winfo_exists():
                return
            if err:
                # Sin opciones: se registrará con los valores por defecto de config.
                for c in (cbo_col, cbo_car, cbo_cat):
                    c.config(state="disabled")
                lbl_msg.config(
                    text="No se pudieron cargar las opciones; se usarán los valores "
                         "por defecto. " + str(err), foreground=COLOR_WARNING)
                return
            cols, cars, cats = res
            _poblar(cbo_col, cols, _pref("column_id"), "columnas")
            _poblar(cbo_car, cars, _pref("swimlane_id"), "carriles")
            _poblar(cbo_cat, cats, _pref("category_id"), "categorias")
            lbl_msg.config(text="", foreground=COLOR_MUTED)

        en_hilo(app.root, trabajo, al_terminar)

    def _dur(_e=None):
        h = core.duracion_horas(e_ini.get().strip(), e_fin.get().strip())
        lbl_dur.config(text=(f"= {core._fmt(h)}" if h else ""))
    e_ini.bind("<KeyRelease>", _dur)
    e_fin.bind("<KeyRelease>", _dur)

    def registrar():
        ini, fin, desc = (e_ini.get().strip(), e_fin.get().strip(),
                          e_desc.get().strip())
        if core.duracion_horas(ini, fin) is None:
            messagebox.showwarning(
                "Franja no válida",
                "Escribe inicio y fin como HH:MM, con el fin posterior al inicio.",
                parent=top)
            return
        col = _sel_id(cbo_col, "columnas")
        car = _sel_id(cbo_car, "carriles")
        cat = _sel_id(cbo_cat, "categorias")
        # Recordar la última clasificación usada para el próximo slot.
        core.guardar_config_valores({k: v for k, v in (
            ("inari_last_column_id", col), ("inari_last_swimlane_id", car),
            ("inari_last_category_id", cat)) if v is not None})
        b_reg.config(state="disabled")
        lbl_msg.config(text="Registrando en INARI...", foreground=COLOR_MUTED)

        def al_terminar(res, err):
            if not top.winfo_exists():
                return
            b_reg.config(state="normal")
            if err:
                lbl_msg.config(text=str(err), foreground=COLOR_DANGER)
                return
            top.destroy()
            app._msg_pendiente = "Slot registrado en INARI."
            app.refrescar()

        en_hilo(app.root,
                lambda: destinos.registrar(fecha, ini, fin, desc, col, car, cat),
                al_terminar)

    e_desc.bind("<Return>", lambda _e: registrar())
    btns = ttk.Frame(frm)
    btns.grid(row=8, column=0, columnspan=3, sticky="e", pady=(12, 0))
    b_reg = ttk.Button(btns, text="Registrar", command=registrar)
    b_reg.pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")

    cargar_tablero()


# ----------------------- permisos por horas -----------------------

def abrir_permiso_dia(app, dia):
    """Añade un permiso por horas a 'dia' (date). Resta esas horas al objetivo."""
    fecha = dia.isoformat()
    tipos = core.permisos_tipos()
    if not tipos:
        messagebox.showinfo("Permisos",
                            "No hay tipos de permiso configurados.\n"
                            "Revisa Herramientas > Permisos (horas).")
        return
    jornada = core.jornada_de(dia)          # lo que se ficha ese dia (p. ej. 6,5 h)
    dia_entero = core.horas_dia_permiso()   # lo que vale un dia de permiso (7 h)
    ya = core.horas_permiso(fecha)
    libre = round(max(jornada, dia_entero) - ya, 2)
    if libre <= 0:
        messagebox.showinfo(
            "Permisos",
            f"Ese día ya tiene {core.fmt_horas_hhmm(ya)} de permiso,\n"
            f"que cubren toda la jornada ({core.fmt_horas_hhmm(jornada)}).")
        return

    top = tk.Toplevel(app.root)
    top.title("Añadir permiso por horas")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)
    frm.columnconfigure(1, weight=1)

    ttk.Label(frm, text=f"{core.DIAS_ES[dia.weekday()]} {dia.strftime('%d/%m/%Y')}",
              font=("TkDefaultFont", 10, "bold")).grid(
        row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

    ttk.Label(frm, text="Tipo:").grid(row=1, column=0, sticky="w", pady=3)
    cbo = ttk.Combobox(frm, state="readonly", width=38,
                       values=[t.get("nombre", t["id"]) for t in tipos])
    cbo.current(0)
    cbo.grid(row=1, column=1, sticky="we", padx=6)

    ttk.Label(frm, text="Horas (H:MM):").grid(row=2, column=0, sticky="w", pady=3)
    e_horas = ttk.Entry(frm, width=10)
    e_horas.grid(row=2, column=1, sticky="w", padx=6)

    def _dia_completo():
        """Un dia entero de permiso vale la jornada OFICIAL (7 h), no la que se
        ficha (6,5 h): es asi como lo descuenta el portal del cupo."""
        e_horas.delete(0, "end")
        e_horas.insert(0, core.fmt_horas_hhmm(round(dia_entero - ya, 2)))
    ttk.Button(frm, text=f"Día completo ({core.fmt_horas_hhmm(dia_entero)})",
               command=_dia_completo).grid(row=2, column=2, sticky="w", padx=(0, 2))

    lbl_info = ttk.Label(frm, text="", foreground=COLOR_MUTED,
                         wraplength=420, justify="left")
    lbl_info.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))

    def _refrescar_info(_e=None):
        t = tipos[cbo.current()] if 0 <= cbo.current() < len(tipos) else None
        if not t:
            return
        disp = core.permiso_disponible(t["id"])
        txt = (f"Te quedan: {core.fmt_horas_hhmm(disp)}   ·   "
               f"Máximo hoy: {core.fmt_horas_hhmm(libre)}   ·   "
               f"día completo = {core.fmt_horas_hhmm(dia_entero)}")
        if abs(dia_entero - jornada) > 0.01:
            txt += ("\n(fichas " + core.fmt_horas_hhmm(jornada) + " al día; un día"
                    " de permiso cuenta como " + core.fmt_horas_hhmm(dia_entero) + ")")
        act = core.actividad_de_permiso(t["id"])
        if act:
            # En ese servicio el permiso se imputa como actividad: si ademas se
            # marca aqui, contaria dos veces (resta jornada Y gasta saldo doble).
            txt += (f"\nℹ En tu servicio este permiso se imputa en ProyectosTic con "
                    f"la actividad «{act}». Si lo imputas allí, no lo marques "
                    f"también aquí o contará dos veces.")
        color = COLOR_MUTED
        caducadas = core.concesiones_caducadas(t["id"])
        proximas = core.concesiones_por_caducar(t["id"])
        if caducadas:
            txt += (f"\n⚠ Tienes {len(caducadas)} concesión(es) caducada(s) de este "
                    f"permiso (siguen sumando; revísalas en Herramientas > Permisos).")
            color = COLOR_WARNING
        elif proximas:
            pronto = min(c["fecha_limite"] for c in proximas)
            txt += f"\n⏳ Una concesión de este permiso caduca el {pronto}."
            color = COLOR_WARNING
        lbl_info.config(text=txt, foreground=color)
    cbo.bind("<<ComboboxSelected>>", _refrescar_info)
    _refrescar_info()
    # Si algun permiso se imputa como actividad, el saldo depende de la red:
    # se pinta ya con la ultima lectura y se corrige al llegar la nueva.
    _refrescar_usadas_pt(app, lambda: top.winfo_exists() and _refrescar_info())

    def guardar():
        i = cbo.current()
        if not 0 <= i < len(tipos):
            return
        t = tipos[i]
        h = core.parsear_horas(e_horas.get())
        if not h or h <= 0:
            messagebox.showwarning("Horas no válidas",
                                   "Escribe las horas como 3:00 o 3,5.", parent=top)
            return
        disp = core.permiso_disponible(t["id"])
        if h > disp and not messagebox.askyesno(
                "Sin cupo suficiente",
                f"Te quedan {core.fmt_horas_hhmm(disp)} de «{t.get('nombre')}» "
                f"y vas a usar {core.fmt_horas_hhmm(h)}.\n\n¿Continuar?",
                parent=top):
            return
        try:
            core.anadir_permiso(fecha, t["id"], h)
        except ValueError as e:
            messagebox.showwarning("No se pudo añadir", str(e), parent=top)
            return
        top.destroy()
        app.status.config(text=f"Permiso añadido: {core.fmt_horas_hhmm(h)}.")
        app.repintar_local()

    e_horas.bind("<Return>", lambda _e: guardar())
    btns = ttk.Frame(frm)
    btns.grid(row=4, column=0, columnspan=3, sticky="e", pady=(12, 0))
    ttk.Button(btns, text="Añadir", command=guardar).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")
    e_horas.focus_set()
    return top


def _pedir_concesion(padre, nombre_tipo):
    """Mini-dialogo modal: horas + fecha limite. Devuelve (horas, fecha) o None."""
    dlg = tk.Toplevel(padre)
    dlg.title("Añadir concesión")
    dlg.transient(padre)
    dlg.grab_set()
    frm = ttk.Frame(dlg, padding=14)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text=nombre_tipo, font=("TkDefaultFont", 10, "bold")).grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
    ttk.Label(frm, text="Horas concedidas (H:MM):").grid(row=1, column=0, sticky="w", pady=3)
    e_h = ttk.Entry(frm, width=10)
    e_h.grid(row=1, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="Fecha límite (AAAA-MM-DD):").grid(row=2, column=0, sticky="w", pady=3)
    e_f = ttk.Entry(frm, width=14)
    e_f.grid(row=2, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="Déjala vacía si no caduca.", foreground=COLOR_MUTED).grid(
        row=3, column=1, sticky="w")
    res = {}

    def aceptar():
        res["horas"], res["fecha"] = e_h.get().strip(), e_f.get().strip()
        dlg.destroy()

    e_h.bind("<Return>", lambda _e: aceptar())
    e_f.bind("<Return>", lambda _e: aceptar())
    btns = ttk.Frame(frm)
    btns.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))
    ttk.Button(btns, text="Añadir", command=aceptar).pack(side="right", padx=4)
    ttk.Button(btns, text="Cancelar", command=dlg.destroy).pack(side="right")
    e_h.focus_set()
    padre.wait_window(dlg)
    return (res.get("horas"), res.get("fecha")) if res else None


SIN_ACTIVIDAD = "— solo se marca en el día —"


def _refrescar_usadas_pt(app, despues):
    """Relee en segundo plano las horas de permiso imputadas como actividad en
    ProyectosTic y llama a despues() al terminar. No hace nada (ni red) si
    ningun permiso esta enlazado a una actividad."""
    if not any(core.actividad_de_permiso(t["id"]) for t in core.permisos_tipos()):
        return
    en_hilo(app.root, core.actualizar_usadas_proyectostic,
            lambda _res, _err: despues())


def _actividades_conocidas(app, extra=()):
    """Nombres de actividad para el desplegable del permiso: las de la tarea
    elegida, las asociadas a mano y las de por defecto."""
    nombres = set(app.cbo_act["values"] or ()) | set(core.ACTIVIDADES)
    nombres |= set((core.config_valor("tareas_actividad") or {}).keys())
    nombres |= {n for n in extra if n}
    return sorted(nombres, key=str.lower)


def abrir_permisos(app):
    """Saldo de permisos por horas: cada tipo con sus CONCESIONES.

    Las horas se van concediendo en bolsas (cada año, o por servicios
    extraordinarios), cada una con su fecha limite. Lo que no se usa se ARRASTRA:
    el saldo es todo lo concedido menos todo lo usado desde que se lleva la
    cuenta. Lo usado sale de los permisos marcados en el dia y, si en el servicio
    el permiso se imputa como actividad de una tarea, de ProyectosTic. Se
    teclean a mano: el portal de personal no las expone por API. La caducidad
    solo avisa; nunca descuenta horas sola."""
    top = tk.Toplevel(app.root)
    top.title("Permisos (horas)")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)

    # Pie primero: los botones nunca se quedan sin hueco al encoger.
    btns = ttk.Frame(frm)
    btns.pack(fill="x", side="bottom", pady=(12, 0))

    desde = core.permisos_desde()
    ttk.Label(frm, text="Permisos por horas",
              font=("TkDefaultFont", 10, "bold")).pack(anchor="w", pady=(0, 2))
    ttk.Label(frm, text=f"Saldo desde el {desde.strftime('%d/%m/%Y')}: lo que no usas "
                        "se arrastra y las horas de cada año se suman a lo que te "
                        "queda. Las usadas se calculan solas.",
              foreground=COLOR_MUTED, wraplength=560, justify="left").pack(
        anchor="w", pady=(0, 4))
    lbl_pt = ttk.Label(frm, text="", foreground=COLOR_MUTED)
    lbl_pt.pack(anchor="w", pady=(0, 6))

    cuerpo = ttk.Frame(frm)
    cuerpo.pack(fill="both", expand=True)
    estado = {"leyendo": False}

    def _pintar():
        if not top.winfo_exists():
            return
        for w in cuerpo.winfo_children():
            w.destroy()
        top._filas = core.resumen_permisos()
        for f in top._filas:
            caja = ttk.LabelFrame(cuerpo, text=f["nombre"], padding=8)
            caja.pack(fill="x", pady=(0, 8))
            disp_col = COLOR_DANGER if f["disponibles"] < 0 else COLOR_SUCCESS
            cab = ttk.Frame(caja)
            cab.pack(fill="x")
            ttk.Label(cab, text=f"Concedidas {core.fmt_horas_hhmm(f['cupo'])}").pack(side="left")
            ttk.Label(cab, text=f"   ·   Usadas {core.fmt_horas_hhmm(f['usadas'])}",
                      foreground=COLOR_MUTED).pack(side="left")
            ttk.Label(cab, text=f"   ·   Te quedan {core.fmt_horas_hhmm(f['disponibles'])}",
                      foreground=disp_col).pack(side="left")
            if f["actividad"]:
                pt = "…" if estado["leyendo"] else core.fmt_horas_hhmm(f["usadas_pt"])
                ttk.Label(caja, foreground=COLOR_MUTED,
                          text=f"{core.fmt_horas_hhmm(f['usadas_local'])} marcadas en el "
                               f"día  ·  {pt} imputadas en ProyectosTic como "
                               f"«{f['actividad']}»").pack(anchor="w", pady=(2, 0))

            for i, c in enumerate(f["concesiones"]):
                fila = ttk.Frame(caja)
                fila.pack(fill="x", pady=1)
                ttk.Label(fila, text=core.fmt_horas_hhmm(c["horas"]), width=8,
                          anchor="e").pack(side="left")
                lim = c["fecha_limite"]
                txt = f"caduca {lim}" if lim else "sin caducidad"
                col = COLOR_MUTED
                if c in f["caducadas"]:
                    txt, col = f"⚠ caducada el {lim}", COLOR_DANGER
                elif c in f["por_caducar"]:
                    txt, col = f"⏳ caduca pronto ({lim})", COLOR_WARNING
                ttk.Label(fila, text="  " + txt, foreground=col).pack(side="left")
                ttk.Button(fila, text="Quitar", width=7,
                           command=lambda t=f["id"], i=i: _quitar(t, i)).pack(side="right")

            pie = ttk.Frame(caja)
            pie.pack(fill="x", pady=(6, 0))
            ttk.Button(pie, text="＋ Añadir concesión",
                       command=lambda t=f["id"], n=f["nombre"]: _anadir(t, n)).pack(side="left")
            # Segun el servicio el permiso se marca en el dia (local) o se
            # imputa como actividad de una tarea: aqui se dice cual.
            cbo = ttk.Combobox(pie, width=26,
                               values=[SIN_ACTIVIDAD] + _actividades_conocidas(
                                   app, [f["actividad"]]))
            cbo.set(f["actividad"] or SIN_ACTIVIDAD)
            cbo.pack(side="right")
            ttk.Label(pie, text="Se imputa como actividad:",
                      foreground=COLOR_MUTED).pack(side="right", padx=(0, 6))

            def fijar(_e=None, t=f["id"], c=cbo):
                try:
                    nueva = c.get().strip()
                except tk.TclError:
                    return                       # combo ya destruido al repintar
                nueva = "" if nueva == SIN_ACTIVIDAD else nueva
                # Se compara con lo GUARDADO (no con lo que habia al pintar):
                # tras elegir, el FocusOut posterior no debe volver a guardar.
                if nueva == core.actividad_de_permiso(t):
                    return
                core.fijar_actividad_permiso(t, nueva)
                top.after_idle(_leer_y_pintar)   # no destruir el combo en su evento
            cbo.bind("<<ComboboxSelected>>", fijar)
            cbo.bind("<Return>", fijar)
            cbo.bind("<FocusOut>", fijar)

    def _leer_y_pintar():
        if not any(core.actividad_de_permiso(t["id"]) for t in core.permisos_tipos()):
            lbl_pt.config(text="")
            _pintar()
            return
        estado["leyendo"] = True
        lbl_pt.config(text="Consultando las horas imputadas en ProyectosTic…",
                      foreground=COLOR_MUTED)
        _pintar()

        def al_terminar(_res, err):
            if not top.winfo_exists():
                return
            estado["leyendo"] = False
            if err:
                lbl_pt.config(text=f"No se pudieron leer las horas imputadas en "
                                   f"ProyectosTic ({err}); se muestra la última lectura.",
                              foreground=COLOR_WARNING)
            else:
                lbl_pt.config(text="")
            _pintar()
            app.repintar_local()

        en_hilo(app.root, core.actualizar_usadas_proyectostic, al_terminar)

    def _anadir(tipo_id, nombre):
        pedido = _pedir_concesion(top, nombre)
        if not pedido:
            return
        horas, fecha = pedido
        try:
            core.anadir_concesion(tipo_id, horas, fecha)
        except ValueError as e:
            messagebox.showwarning("No se pudo añadir", str(e), parent=top)
            return
        _pintar()
        app.repintar_local()

    def _quitar(tipo_id, indice):
        if not messagebox.askyesno("Quitar concesión",
                                   "¿Seguro que quieres quitar esta concesión?",
                                   parent=top):
            return
        core.quitar_concesion(tipo_id, indice)
        _pintar()
        app.repintar_local()

    _leer_y_pintar()
    ttk.Button(btns, text="Cerrar", command=top.destroy).pack(side="right")
    ttk.Button(btns, text=f"Añadir los permisos de {dt.date.today().year}…",
               command=lambda: abrir_permisos_nuevo_anio(
                   app, manual=True, al_terminar=_pintar)).pack(side="left")
    top._repintar = _pintar   # para los tests
    return top


def abrir_permisos_nuevo_anio(app, manual=False, al_terminar=None):
    """Al empezar el año (o a mano): añadir las horas de permiso que te
    corresponden. Se SUMAN a lo que te queda, no lo sustituyen.

    Es opcional: 'Más tarde' vuelve a preguntar en el proximo arranque y 'No
    este año' no vuelve a preguntar hasta el siguiente. Las casillas vienen con
    las horas de la ultima concesion de cada tipo y su fecha limite un año mas
    tarde; se corrigen o se dejan en blanco para no añadir ese tipo."""
    anio = dt.date.today().year
    top = tk.Toplevel(app.root)
    top.title(f"Permisos de {anio}")
    top.transient(app.root)
    top.grab_set()
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)

    btns = ttk.Frame(frm)
    btns.pack(fill="x", side="bottom", pady=(12, 0))

    titulo = ("Añadir los permisos de este año" if manual
              else f"Empieza {anio}: ¿añades tus permisos de este año?")
    ttk.Label(frm, text=titulo, font=("TkDefaultFont", 11, "bold")).pack(anchor="w")
    ttk.Label(frm, text="Las horas que añadas se suman a las que te quedan. Deja en "
                        "blanco los permisos que no te correspondan.",
              foreground=COLOR_MUTED, wraplength=520, justify="left").pack(
        anchor="w", pady=(2, 10))

    tabla = ttk.Frame(frm)
    tabla.pack(fill="x")
    for col, txt in enumerate(("Permiso", "Te quedan", "Horas a añadir",
                               "Fecha límite (AAAA-MM-DD)")):
        ttk.Label(tabla, text=txt, foreground=COLOR_MUTED).grid(
            row=0, column=col, sticky="w", padx=(0, 10), pady=(0, 4))
    filas = []
    for n, prop in enumerate(core.propuesta_permisos_del_anio(), start=1):
        ttk.Label(tabla, text=prop["nombre"]).grid(row=n, column=0, sticky="w",
                                                   padx=(0, 10), pady=2)
        ttk.Label(tabla, text=core.fmt_horas_hhmm(core.permiso_disponible(prop["id"]))
                  ).grid(row=n, column=1, sticky="e", padx=(0, 10))
        e_h = ttk.Entry(tabla, width=9)
        if prop["horas"]:
            e_h.insert(0, core.fmt_horas_hhmm(prop["horas"]))
        e_h.grid(row=n, column=2, sticky="w", padx=(0, 10))
        e_f = ttk.Entry(tabla, width=14)
        e_f.insert(0, prop["fecha_limite"])
        e_f.grid(row=n, column=3, sticky="w")
        filas.append((prop, e_h, e_f))

    def terminar():
        top.destroy()
        if al_terminar:
            al_terminar()
        app.repintar_local()

    def anadir():
        pendientes = []
        for prop, e_h, e_f in filas:
            txt_h = e_h.get().strip()
            if not txt_h:
                continue                     # en blanco: ese tipo no se añade
            h = core.parsear_horas(txt_h)
            fecha = e_f.get().strip()
            if not h or h <= 0:
                messagebox.showwarning("Horas no válidas",
                                       f"{prop['nombre']}: escribe las horas como 70:00 "
                                       "o 70, o déjalo en blanco.", parent=top)
                return
            if fecha:
                try:
                    dt.date.fromisoformat(fecha)
                except ValueError:
                    messagebox.showwarning("Fecha no válida",
                                           f"{prop['nombre']}: la fecha límite debe ser "
                                           "AAAA-MM-DD (o vacía si no caduca).", parent=top)
                    return
            pendientes.append((prop, h, fecha))
        # Validado todo antes de guardar nada: o se añade todo o nada.
        for prop, h, fecha in pendientes:
            core.anadir_concesion(prop["id"], h, fecha)
        core.marcar_permisos_anio_revisado(anio)
        app.status.config(text=(f"Permisos de {anio} añadidos ({len(pendientes)})."
                                if pendientes else "No se ha añadido ningún permiso."))
        terminar()

    def no_este_anio():
        core.marcar_permisos_anio_revisado(anio)
        terminar()

    ttk.Button(btns, text="Añadir", command=anadir).pack(side="right", padx=4)
    if manual:
        ttk.Button(btns, text="Cancelar", command=top.destroy).pack(side="right")
    else:
        ttk.Button(btns, text="No este año", command=no_este_anio).pack(side="right")
        ttk.Button(btns, text="Más tarde", command=top.destroy).pack(side="right", padx=4)
    no_encoger(top)
    top._filas = filas           # para los tests
    top._anadir = anadir
    top._no_este_anio = no_este_anio
    return top


# ----------------------- novedades (changelog para usuarios) -----------------------

def abrir_novedades(app):
    """Muestra NOVEDADES.md: qué ha cambiado en cada versión, en lenguaje llano.

    Se lee del fichero que se empaqueta con la app, no de internet: así funciona
    sin conexión y sin mandar al usuario a GitHub, que es mucho más técnico."""
    top = tk.Toplevel(app.root)
    top.title(f"Novedades · FichaCSIRC {core.VERSION}")
    top.transient(app.root)
    top.grab_set()
    top.geometry("660x560")
    frm = ttk.Frame(top, padding=14)
    frm.pack(fill="both", expand=True)

    # El pie primero: así los botones nunca se quedan sin hueco al encoger.
    btns = ttk.Frame(frm)
    btns.pack(fill="x", side="bottom", pady=(10, 0))
    ttk.Button(btns, text="Cerrar", command=top.destroy).pack(side="right")
    if core.GITHUB_REPO:
        ttk.Button(btns, text="Ver todo en GitHub",
                   command=lambda: webbrowser.open(
                       f"https://github.com/{core.GITHUB_REPO}/releases")).pack(side="left")

    ttk.Label(frm, text="Qué hay de nuevo",
              font=("TkDefaultFont", 12, "bold")).pack(anchor="w")
    ttk.Label(frm, text=f"Tienes instalada la versión {core.VERSION}.",
              foreground=COLOR_MUTED).pack(anchor="w", pady=(0, 8))

    caja = ttk.Frame(frm)
    caja.pack(fill="both", expand=True)
    txt = tk.Text(caja, wrap="word", relief="flat", padx=10, pady=8,
                  background="#ffffff", borderwidth=1, highlightthickness=1,
                  highlightbackground="#d7dce2")
    sb = ttk.Scrollbar(caja, orient="vertical", command=txt.yview)
    txt.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    txt.pack(side="left", fill="both", expand=True)

    # Estilos: titulo de version en grande, apartados en negrita, vinetas sangradas
    txt.tag_configure("version", font=("TkDefaultFont", 12, "bold"),
                      foreground="#0b66c3", spacing1=12, spacing3=4)
    txt.tag_configure("apartado", font=("TkDefaultFont", 9, "bold"),
                      spacing1=6, spacing3=2)
    txt.tag_configure("punto", lmargin1=14, lmargin2=28, spacing3=3)
    txt.tag_configure("normal", spacing3=4)

    try:
        with open(app._recurso("NOVEDADES.md"), encoding="utf-8") as f:
            lineas = f.read().splitlines()
    except Exception:
        lineas = ["No se encontró el fichero de novedades.",
                  "Puedes consultarlas en GitHub con el botón de abajo."]

    # El fichero trae las lineas partidas a 80 columnas; hay que volver a
    # juntarlas o cada trozo se pintaria como un parrafo suelto y perderia la
    # sangria de su vineta. Se acumula el bloque y se vuelca al cambiar de tipo.
    estado = {"txt": "", "estilo": "normal"}

    def volcar():
        if estado["txt"].strip():
            txt.insert("end", estado["txt"].strip() + "\n", estado["estilo"])
        estado["txt"], estado["estilo"] = "", "normal"

    def suelta(contenido, estilo):
        volcar()
        txt.insert("end", contenido + "\n", estilo)

    for ln in lineas:
        limpio = ln.strip()
        if limpio in ("---", "# Novedades de FichaCSIRC"):
            continue
        if limpio.startswith("## "):
            suelta("Versión " + limpio[3:], "version")
        elif limpio.startswith("**") and limpio.endswith("**"):
            suelta(_sin_marcas(limpio), "apartado")
        elif limpio.startswith("- "):
            volcar()
            estado["txt"] = "•  " + _sin_marcas(limpio[2:])
            estado["estilo"] = "punto"
        elif limpio:
            estado["txt"] = (estado["txt"] + " " + _sin_marcas(limpio)).strip()
        else:
            volcar()
    volcar()
    txt.configure(state="disabled")
    no_encoger(top)
    top._texto = txt   # para los tests
    return top


def _sin_marcas(t):
    """Quita el marcado de Markdown que no se va a pintar (**negrita**, *cursiva*)."""
    return t.replace("**", "").replace("*", "")
