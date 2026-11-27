#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests del prototipo web (registrar_web.Api): lo que el HTML recibe y lo que
pasa al pulsar. Sin pywebview ni red: el motor va mockeado."""

import datetime as dt
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import test_fichacsirc  # noqa: F401  (fija FICHACSIRC_CONFIG e importa core)
import rellenar_horas as core      # noqa: E402
import registrar_web as web        # noqa: E402

LUNES = dt.date(2026, 10, 26)          # invierno: jornada 7 h en la config de test
L, M, X = (LUNES + dt.timedelta(days=i) for i in range(3))


def apunte(id_, horas, wp="10", act="soporte", com=""):
    return {"id": id_, "wp_id": wp, "horas": horas, "wp_titulo": f"Tarea {wp}",
            "comentario": com, "actividad": act}


class Base(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(core, "NO_LABORABLES", {}),
                  mock.patch.object(core, "PERMISOS", {}),
                  mock.patch.object(core, "GUARDIAS", set()),
                  mock.patch.object(core, "TELETRABAJO", set()),
                  mock.patch.object(web.destinos, "configurado", lambda: False)):
            p.start()
            self.addCleanup(p.stop)
        self.api = web.Api()


class TestEstadoDia(Base):
    def test_estados(self):
        e = web.estado_dia
        self.assertEqual(e(L, [apunte(1, 7)])["estado"], "completo")
        self.assertEqual(e(L, [apunte(1, 3)])["estado"], "parcial")
        self.assertEqual(e(L, [])["estado"], "vacio")
        self.assertEqual(e(L, [apunte(1, 8)])["estado"], "pasado")
        self.assertEqual(e(L, None)["estado"], "error")
        self.assertEqual(e(L, [])["texto"], "0h / 7h")          # sin "7.0h"
        p = e(L, [apunte(1, 3)])
        self.assertEqual((p["reg"], p["falta"], p["frac"]), (3, 4, round(3 / 7, 3)))

    def test_no_laborable_vacaciones_y_permiso(self):
        core.NO_LABORABLES[L.isoformat()] = "festivo"
        core.NO_LABORABLES[M.isoformat()] = core.MOTIVO_VACACIONES
        core.PERMISOS[X.isoformat()] = [{"tipo": "asuntos_particulares", "horas": 7.0}]
        self.assertEqual(web.estado_dia(L, [])["estado"], "nolab")
        self.assertEqual(web.estado_dia(M, [])["estado"], "vacaciones")
        x = web.estado_dia(X, [])
        self.assertEqual((x["estado"], x["permiso"]), ("permiso", "7:00"))

    def test_apuntes_serializables(self):
        a = web.estado_dia(L, [apunte(5, 2.5, com="<b>hola</b>")])["apuntes"][0]
        self.assertEqual((a["id"], a["horas_txt"], a["comentario"]),
                         ("5", "2,5h", "<b>hola</b>"))   # el JS lo pinta como texto


class TestDiaDePermisoImputado(Base):
    """Un dia cubierto por un permiso imputado como ACTIVIDAD (asi se hace en
    ATE) es un dia de permiso completo, no "7h · +0,5h"."""

    def _con_enlace(self):
        tipos = [{"id": "ap", "nombre": "AP", "actividad": "Asuntos propios",
                  "concesiones": [{"horas": 70, "fecha_limite": ""}]}]
        return mock.patch.object(core, "permisos_tipos", lambda: tipos)

    def test_permiso_parcial_imputado_cuenta_jornada_oficial(self):
        """2 h de asuntos propios + 5 h de trabajo = 7 h (la oficial): dia
        completo, no "7h / 6,5h · +0,5h". Sin permiso, 7 h si es pasarse."""
        ap = [apunte(1, 2, wp="99", act="Asuntos propios"), apunte(2, 5)]
        with self._con_enlace(), mock.patch.object(core, "objetivo_de", return_value=6.5), \
             mock.patch.object(core, "desayuno", return_value=0.5), \
             mock.patch.object(core, "horas_dia_permiso", return_value=7.0):
            e = web.estado_dia(L, ap)
            self.assertEqual((e["estado"], e["obj"], e["exceso"]), ("completo", 7.0, 0.0))
            self.assertEqual(web.estado_dia(L, [apunte(2, 7)])["estado"], "pasado")
            # 1 h de permiso + 5 h: faltan 1 h (sobre 7), no 0,5
            e = web.estado_dia(L, [apunte(1, 1, wp="99", act="Asuntos propios"), apunte(2, 5)])
            self.assertEqual((e["estado"], e["falta"]), ("parcial", 1.0))

    def test_dia_completo_de_asuntos_propios(self):
        ap = [apunte(1, 7, wp="99", act="Asuntos propios")]
        with self._con_enlace(), mock.patch.object(core, "horas_dia_permiso", return_value=7.0):
            e = web.estado_dia(L, ap)
        self.assertEqual(e["estado"], "permiso")
        self.assertEqual((e["falta"], e["exceso"]), (0.0, 0.0))
        self.assertIn("Permiso (día completo)", e["texto"])

    def test_un_rato_de_permiso_no_es_dia_completo(self):
        ap = [apunte(1, 2, wp="99", act="asuntos propios "),   # sin distinguir mayusculas
              apunte(2, 3, wp="10")]
        with self._con_enlace(), mock.patch.object(core, "horas_dia_permiso", return_value=7.0):
            self.assertEqual(web.estado_dia(L, ap)["estado"], "parcial")

    def test_dia_completo_de_permiso_en_verano_no_es_exceso(self):
        """En verano se fichan 5 h pero un dia de permiso son 7 (la oficial): el
        objetivo es lo registrado, asi Por completar, las estadisticas y los
        totales no lo cuentan como 2 h de mas (la tarjeta ya decia "Permiso")."""
        julio = dt.date(2026, 7, 15)
        ap = [apunte(1, 7, wp="99", act="Asuntos propios")]
        with self._con_enlace(), mock.patch.object(core, "horas_dia_permiso", return_value=7.0):
            self.assertEqual(core.jornada_de(julio), 5)
            self.assertEqual(web.objetivo_dia(julio, ap), 7.0)
            e = web.estado_dia(julio, ap)
            self.assertEqual((e["estado"], e["obj"], e["exceso"]), ("permiso", 7.0, 0.0))
            mas = ap + [apunte(2, 1)]
            self.assertEqual(web.objetivo_dia(julio, mas), 8.0)
            # un rato de permiso en verano: el objetivo de siempre
            self.assertEqual(web.objetivo_dia(julio, [apunte(1, 2, wp="99", act="Asuntos propios")]), 5)

    def test_sin_enlace_se_compara_como_siempre(self):
        ap = [apunte(1, 8, wp="99", act="Asuntos propios")]
        e = web.estado_dia(L, ap)                 # catalogo por defecto: sin actividad
        self.assertEqual((e["estado"], e["exceso"]), ("pasado", 1.0))
        self.assertIn("+1h", e["texto"])


class TestFranja(Base):
    def test_una_consulta_y_mes_anterior_solo_si_quedo_a_medias(self):
        hoy = dt.date(2026, 10, 2)                  # viernes
        apuntes = [dict(apunte(1, 7), fecha="2026-10-01"),
                   dict(apunte(2, 7), fecha="2026-10-02")]   # octubre al dia; septiembre vacio
        with mock.patch.object(core, "entradas_rango", return_value=apuntes) as m_rango, \
             mock.patch.object(web.dt, "date", wraps=dt.date) as m_date:
            m_date.today.return_value = hoy
            r = self.api.resumen_franja()
        m_rango.assert_called_once_with("2026-09-01", "2026-10-02")
        self.assertEqual([(m["titulo"], m["al_dia"]) for m in r["meses"]],
                         [("Octubre", True), ("Septiembre", False)])
        self.assertTrue(r["meses"][1]["texto"].startswith("faltan"))
        self.assertIn("vacaciones", r)
        nombres = [p["nombre"] for p in r["permisos"]]
        self.assertIn("Asuntos particulares", nombres)        # nombre corto

    def test_tareas_habituales(self):
        def ap(fecha, wp, horas, act):
            return dict(apunte(1, horas, wp=wp, act=act), fecha=fecha)
        apuntes = [ap("2026-10-01", "10", 6.5, "soporte"), ap("2026-10-02", "10", 6.5, "soporte"),
                   ap("2026-10-05", "10", 4, "soporte"), ap("2026-10-05", "20", 2.5, "formacion"),
                   ap("2026-10-06", "20", 2.5, "formacion"),
                   ap("2026-10-07", "10", 3, "formacion"),      # misma tarea, otra actividad
                   ap("2026-10-08", "30", 7, "Asuntos propios")]
        h = web.Api._habituales(apuntes, dt.date(2026, 9, 1))
        self.assertEqual(h["desde"], "desde el 1 de septiembre")
        self.assertEqual(h["total"], "32h")
        primera = h["filas"][0]
        self.assertEqual((primera["wp_id"], primera["actividad"], primera["horas"]),
                         (10, "soporte", 17.0))
        self.assertEqual(primera["tipico"], 6.5)          # lo que mas se repite
        self.assertEqual(primera["pct"], 53)
        claves = [(f["wp_id"], f["actividad"]) for f in h["filas"]]
        self.assertIn((10, "formacion"), claves)            # tarea+actividad por separado
        self.assertEqual(len(h["filas"]), 4)
        self.assertEqual(web.Api._habituales([], dt.date(2026, 9, 1))["filas"], [])

    def test_inari_caido_no_cuenta_como_0h_ni_pregunta_cada_dia(self):
        """Sin VPN: se pregunta a INARI una sola vez y esos dias no cuentan
        (ni horas ni objetivo): la franja dice "INARI sin leer", no "faltan"."""
        hoy = dt.date(2026, 10, 2)                  # viernes
        apuntes = [dict(apunte(1, 7), fecha="2026-10-01")]
        core.TELETRABAJO.update({"2026-10-02", "2026-09-29", "2026-09-30"})
        with mock.patch.object(core, "entradas_rango", return_value=apuntes), \
             mock.patch.object(web.destinos, "configurado", lambda: True), \
             mock.patch.object(web.destinos, "horas_dia", side_effect=RuntimeError("sin VPN")) as m_h, \
             mock.patch.object(web.dt, "date", wraps=dt.date) as m_date:
            m_date.today.return_value = hoy
            r = self.api.resumen_franja()
        self.assertEqual(m_h.call_count, 1)
        self.assertEqual((r["meses"][0]["texto"], r["meses"][0]["al_dia"]), ("INARI sin leer", False))
        self.assertEqual(web.Api._texto_mes(3, 7, True), (False, "faltan 4h (INARI sin leer)"))
        self.assertEqual(web.Api._texto_mes(7, 7, False), (True, "al día ✔"))

    def test_sin_red_sigue_mostrando_permisos(self):
        with mock.patch.object(core, "entradas_rango", side_effect=RuntimeError("red")):
            r = self.api.resumen_franja()
        self.assertEqual(r["meses"], [])
        self.assertTrue(r["permisos"])


class TestSemana(Base):
    def test_semana_y_conexion(self):
        datos = {L.isoformat(): [apunte(1, 7)], M.isoformat(): [apunte(2, 2)]}
        with mock.patch.object(core, "entradas_dia", lambda iso: datos.get(iso, [])):
            s = self.api.semana(L.isoformat())
        self.assertEqual(len(s["dias"]), 5)
        self.assertEqual(s["conexion"], "ok")
        self.assertEqual(s["total"], "9h / 35h")
        self.assertTrue(s["titulo"].startswith("Semana 26/10/2026"))

        def falla_martes(iso):
            if iso == M.isoformat():
                raise RuntimeError("red")
            return []
        with mock.patch.object(core, "entradas_dia", falla_martes):
            s = self.api.semana(L.isoformat())
        self.assertEqual(s["conexion"], "warn")
        self.assertEqual(s["dias"][1]["estado"], "error")
        with mock.patch.object(core, "entradas_dia", side_effect=RuntimeError("red")):
            self.assertEqual(self.api.semana(L.isoformat())["conexion"], "error")


class TestMes(Base):
    def test_cuadricula_de_semanas_completas(self):
        sem = web.Api._semanas_de
        # octubre 2026 empieza en jueves: la 1a semana trae lun 28/9..mie 30/9
        self.assertEqual([l.isoformat() for l in sem(2026, 10)],
                         ["2026-09-28", "2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"])
        # noviembre empieza en domingo: la semana del 26/10 no tiene L-V de noviembre
        self.assertEqual(sem(2026, 11)[0].isoformat(), "2026-11-02")
        self.assertEqual(sem(2026, 11)[-1].isoformat(), "2026-11-30")
        self.assertEqual(len(sem(2026, 2)), 4)
        self.assertEqual(sem(2027, 1)[0].isoformat(), "2026-12-28")   # 1 de enero, viernes

    def test_mes_con_una_consulta_y_cache_para_todo_el_grid(self):
        apuntes = [dict(apunte(1, 7), fecha="2026-10-01"),
                   dict(apunte(2, 3), fecha="2026-10-02"),
                   dict(apunte(3, 5), fecha="2026-09-30")]       # de relleno: no suma
        with mock.patch.object(core, "entradas_rango", return_value=apuntes) as m_rango, \
             mock.patch.object(core, "entradas_dia") as m_dia, \
             mock.patch.object(web.dt, "date", wraps=dt.date) as m_date:
            m_date.today.return_value = dt.date(2026, 10, 2)
            r = self.api.mes(2026, 10)
        m_rango.assert_called_once_with("2026-09-28", "2026-10-30")
        m_dia.assert_not_called()
        self.assertEqual(r["titulo"], "Octubre 2026")
        self.assertEqual(len(r["semanas"]), 5)
        self.assertTrue(all(len(f) == 5 for f in r["semanas"]))
        primera = r["semanas"][0]
        self.assertEqual([(d["dia"], d["del_mes"]) for d in primera],
                         [(28, False), (29, False), (30, False), (1, True), (2, True)])
        self.assertEqual(primera[2]["reg"], 5)          # el de relleno SI se pinta...
        self.assertTrue(r["total"].startswith("10h /"))  # ...pero no suma al mes
        self.assertFalse(r["al_dia"])                    # 1/10 ok, 2/10 a medias
        self.assertEqual(r["estado"], "Te faltan 4h")
        self.assertEqual(r["conexion"], "ok")
        # la cache cubre todo el grid: anadir/avisos funcionan en cualquier celda
        self.assertEqual(len(self.api._cache.get("2026-09-30")), 1)
        self.assertEqual(self.api._cache.get("2026-10-30"), [])
        self.assertTrue(r["semanas"][4][4]["futuro"])

    def test_mes_sin_conexion(self):
        with mock.patch.object(core, "entradas_rango", side_effect=RuntimeError("red")):
            r = self.api.mes(2026, 10)
        self.assertEqual(r["conexion"], "error")
        self.assertEqual(r["semanas"][1][0]["estado"], "error")
        self.assertIsNone(self.api._cache["2026-10-05"])   # anadir avisara "no se pudo leer"

    def test_repintar_mes_no_usa_la_red(self):
        with mock.patch.object(core, "entradas_rango", return_value=[]):
            self.api.mes(2026, 10)
        core.NO_LABORABLES["2026-10-12"] = "festivo"
        with mock.patch.object(core, "entradas_rango") as m_rango:
            r = self.api.repintar_mes(2026, 10)
        m_rango.assert_not_called()
        self.assertEqual(r["semanas"][2][0]["estado"], "nolab")

    def test_vista_se_recuerda(self):
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda c, d=None: guardado.get(c, d)), \
             mock.patch.object(core, "guardar_config_valor",
                               lambda k, v: guardado.update({k: v})):
            self.assertEqual(self.api.vista(), "semana")              # por defecto
            self.assertEqual(self.api.guardar_vista("mes"), {"ok": True})
            self.assertEqual(self.api.vista(), "mes")
            self.assertIn("error", self.api.guardar_vista("año"))
            guardado["vista_inicio"] = "rara"
            self.assertEqual(self.api.vista(), "semana")


class TestAnadir(Base):
    def _semana(self, datos):
        with mock.patch.object(core, "entradas_dia", lambda iso: datos.get(iso, [])):
            self.api.semana(L.isoformat())

    def test_comprobar_valida_horas_y_dias(self):
        self.assertIn("error", self.api.comprobar([L.isoformat()], 10, "abc"))
        self.assertIn("error", self.api.comprobar([L.isoformat()], 10, "0"))
        self.assertIn("error", self.api.comprobar([], 10, "2"))
        self.assertEqual(self.api.comprobar([L.isoformat()], 10, "2,5"), {"avisos": []})

    def test_comprobar_avisos(self):
        self._semana({L.isoformat(): [apunte(1, 6, wp="10")]})
        self.api._cache[M.isoformat()] = None                    # no se pudo leer
        core.NO_LABORABLES[X.isoformat()] = "festivo"
        claves = [a["clave"] for a in self.api.comprobar(
            [L.isoformat(), M.isoformat(), X.isoformat()], 10, "2")["avisos"]]
        self.assertEqual(claves, ["sin_leer", "nolab", "repetir", "exceso"])

    def test_anadir_respeta_no_repetir_y_guardia(self):
        self._semana({L.isoformat(): [apunte(1, 2, wp="10")]})
        core.GUARDIAS.add(M.isoformat())
        creados = []
        with mock.patch.object(core, "crear_entrada",
                               lambda *a: creados.append(a)), \
             mock.patch.object(core, "guardar_config_valores"):
            r = self.api.anadir([L.isoformat(), M.isoformat(), X.isoformat()], "10", "1,5",
                                core.comentario_guardia(), "soporte", False)
        self.assertEqual((r["creados"], r["saltados"]), (2, 1))   # lunes saltado
        por_dia = {c[0]: c[3] for c in creados}
        self.assertEqual(por_dia[M.isoformat()], core.comentario_guardia())
        self.assertEqual(por_dia[X.isoformat()], "")   # el autorrelleno de guardia no
        self.assertEqual(creados[0][2], 1.5)

    def test_error_al_crear_se_cuenta(self):
        with mock.patch.object(core, "crear_entrada", side_effect=RuntimeError("403")):
            r = self.api.anadir([L.isoformat()], "10", "1", "", "soporte")
        self.assertEqual((r["creados"], r["errores"], r["ultimo"]), (0, 1, "403"))


class TestBorrarYMarcas(Base):
    def test_eliminar_y_deshacer(self):
        with mock.patch.object(core, "entradas_dia",
                               lambda iso: [apunte(7, 2, com="c")] if iso == L.isoformat() else []):
            self.api.semana(L.isoformat())
        with mock.patch.object(core, "eliminar_entrada") as m_del:
            r = self.api.eliminar([{"id": "7", "fecha": L.isoformat(), "destino": "op"}])
        m_del.assert_called_once_with("7")
        self.assertEqual((r["eliminados"], r["puede_deshacer"]), (1, True))
        creados = []
        with mock.patch.object(core, "crear_entrada", lambda *a: creados.append(a)):
            self.assertEqual(self.api.deshacer()["restaurados"], 1)
        self.assertEqual(creados, [(L.isoformat(), "10", 2, "c", "soporte")])
        self.assertEqual(self.api.deshacer()["restaurados"], 0)   # solo una vez

    def _dia_cargado(self):
        with mock.patch.object(core, "entradas_dia",
                               lambda iso: [apunte(7, 2, com="c"), apunte(8, 3, wp="20")]
                               if iso == L.isoformat() else []):
            self.api.semana(L.isoformat())

    def test_guardar_dia_y_deshacer(self):
        """Editar dia: cambia horas, borra y anade de una vez; Deshacer lo
        devuelve todo a como estaba (en orden inverso)."""
        self._dia_cargado()
        llamadas = []
        with mock.patch.object(core, "actualizar_entrada",
                               lambda *a: llamadas.append(("editar",) + a)), \
             mock.patch.object(core, "eliminar_entrada",
                               lambda i: llamadas.append(("borrar", i))), \
             mock.patch.object(core, "crear_entrada",
                               lambda *a: llamadas.append(("crear",) + a) or 99), \
             mock.patch.object(core, "guardar_config_valores"):
            r = self.api.guardar_dia(L.isoformat(), {
                "editar": [{"id": "7", "horas": "2,5", "actividad": "soporte"},
                           {"id": "8", "horas": "3", "actividad": "soporte"}],   # sin cambios
                "borrar": [{"id": "8", "destino": "op"}],
                "anadir": [{"wp_id": "30", "horas": "1,5", "actividad": "dev",
                            "comentario": ""}]})
            self.assertEqual((r["hechos"], r["errores"], r["puede_deshacer"]), (3, 0, True))
            self.assertEqual(llamadas, [
                ("editar", 7, 2.5, "c", None, "10"),        # misma actividad: no se manda
                ("borrar", "8"),
                ("crear", L.isoformat(), 30, 1.5, "", "dev")])
            llamadas.clear()
            self.assertEqual(self.api.deshacer()["restaurados"], 3)
        self.assertEqual(llamadas, [
            ("borrar", 99),
            ("crear", L.isoformat(), "20", 3, "", "soporte"),
            ("editar", 7, 2, "c", None, "10")])

    def test_deshacer_en_varios_niveles_y_ids_nuevos(self):
        """Cambiar las horas de un apunte y luego borrarlo: el primer Ctrl+Z lo
        recrea (con OTRO id) y el segundo le devuelve las horas... al id nuevo."""
        self._dia_cargado()
        llamadas = []
        with mock.patch.object(core, "actualizar_entrada",
                               lambda *a: llamadas.append(("editar",) + a)), \
             mock.patch.object(core, "eliminar_entrada", lambda i: llamadas.append(("borrar", i))), \
             mock.patch.object(core, "crear_entrada",
                               lambda *a: llamadas.append(("crear",) + a) or 500):
            self.api.editar(L.isoformat(), "7", "4")
            self.api.eliminar([{"id": "7", "fecha": L.isoformat(), "destino": "op"}])
            self.assertEqual(self.api.deshacer_estado()["quedan"], 2)
            llamadas.clear()
            r1 = self.api.deshacer()
            self.assertIn("borrar", r1["texto"])
            self.assertEqual((r1["quedan"], r1["pendiente"]), (1, False))
            r2 = self.api.deshacer()
            self.assertEqual(r2["quedan"], 0)
        self.assertEqual(llamadas, [("crear", L.isoformat(), "10", 2, "c", "soporte"),
                                    ("editar", "500", 2, "c", None, "10")])

    def test_deshacer_sin_red_queda_pendiente(self):
        self._dia_cargado()
        with mock.patch.object(core, "eliminar_entrada"):
            self.api.eliminar([{"id": "7", "fecha": L.isoformat(), "destino": "op"},
                               {"id": "8", "fecha": L.isoformat(), "destino": "op"}])
        fallos = iter([RuntimeError("sin red"), 101])
        def crear(*_a):
            x = next(fallos)
            if isinstance(x, Exception):
                raise x
            return x
        with mock.patch.object(core, "crear_entrada", side_effect=crear):
            r = self.api.deshacer()                     # uno entra, el otro no
        self.assertEqual((r["restaurados"], r["errores"], r["pendiente"], r["quedan"]), (1, 1, True, 1))
        with mock.patch.object(core, "crear_entrada", return_value=102) as m_cr:
            r = self.api.deshacer()                     # Ctrl+Z otra vez: lo reintenta
        self.assertEqual((r["restaurados"], r["pendiente"], r["quedan"]), (1, False, 0))
        m_cr.assert_called_once()

    def test_deshacer_lo_que_ya_no_existe_no_atasca_la_pila(self):
        """Un apunte borrado desde la web de ProyectosTIC: Deshacer su alta
        (borrarlo) ya esta hecho, y Deshacer una edicion suya se descarta.
        Antes se reapilaban y ninguna accion anterior se podia deshacer."""
        self._dia_cargado()
        with mock.patch.object(core, "actualizar_entrada"), \
             mock.patch.object(core, "crear_entrada", return_value=64077), \
             mock.patch.object(core, "guardar_config_valores"):
            self.api.editar(L.isoformat(), "8", "4")
            self.api.editar(L.isoformat(), "7", "4")
            self.api.anadir([M.isoformat()], "30", "3", "", "dev")
        self.assertEqual(self.api.deshacer_estado()["quedan"], 3)
        no_existe = RuntimeError("Error 404: not found")
        with mock.patch.object(core, "eliminar_entrada", side_effect=no_existe):
            r = self.api.deshacer()
        self.assertEqual((r["restaurados"], r["errores"], r["pendiente"], r["quedan"]), (1, 0, False, 2))
        with mock.patch.object(core, "actualizar_entrada", side_effect=no_existe):
            r = self.api.deshacer()
        self.assertEqual((r["restaurados"], r["errores"], r["pendiente"], r["quedan"]), (0, 1, False, 1))
        self.assertIn("ya no existe", r["ultimo"])
        with mock.patch.object(core, "actualizar_entrada") as m_ed:
            self.assertEqual(self.api.deshacer()["restaurados"], 1)   # la primera, sigue ahi
        m_ed.assert_called_once()
        # un fallo de red si se reintenta
        with mock.patch.object(core, "crear_entrada", return_value=5), \
             mock.patch.object(core, "guardar_config_valores"):
            self.api.anadir([M.isoformat()], "30", "1", "", "dev")
        with mock.patch.object(core, "eliminar_entrada", side_effect=RuntimeError("Error 503: caido")):
            self.assertTrue(self.api.deshacer()["pendiente"])

    def test_deshacer_con_actividad_que_ya_no_existe_no_atasca_la_pila(self):
        """Un apunte antiguo cuya actividad ya no esta en la tarea: al deshacer
        su borrado, recrearlo con ella falla SIEMPRE. Antes ese paso volvia a la
        pila y cada Ctrl+Z repetia el error sin llegar a lo anterior."""
        self._dia_cargado()
        llamadas = []

        def crear(fecha, wp, horas, com, act):
            if act == "soporte":
                raise core.ActividadNoDisponible("«soporte» no está disponible")
            llamadas.append(("crear", fecha, wp, horas, com, act))
            return 600

        with mock.patch.object(core, "actualizar_entrada",
                               lambda *a: llamadas.append(("editar",) + a)), \
             mock.patch.object(core, "eliminar_entrada"), \
             mock.patch.object(core, "crear_entrada", side_effect=crear):
            self.api.editar(L.isoformat(), "7", "4")          # accion anterior
            self.api.eliminar([{"id": "7", "fecha": L.isoformat(), "destino": "op"}])
            llamadas.clear()
            r1 = self.api.deshacer()
            self.assertEqual((r1["restaurados"], r1["errores"], r1["pendiente"], r1["quedan"]),
                             (1, 0, False, 1))
            self.assertIn("«soporte» ya no está disponible", r1["aviso"])
            r2 = self.api.deshacer()                          # la anterior se deshace
            self.assertEqual((r2["restaurados"], r2["quedan"], r2["aviso"]), (1, 0, ""))
        self.assertEqual(llamadas, [("crear", L.isoformat(), "10", 2, "c", None),
                                    ("editar", "600", 2, "c", None, "10")])

    def test_deshacer_edicion_con_actividad_que_ya_no_existe(self):
        self._dia_cargado()
        self.api._apilar("cambiar 1 apunte", [{"tipo": "editar", "id": "7", "horas": 2,
                                               "comentario": "c", "actividad": "vieja", "wp_id": "10"}])
        llamadas = []

        def actualizar(eid, horas, com, act=None, wp=None):
            if act == "vieja":
                raise core.ActividadNoDisponible("«vieja» no está disponible")
            llamadas.append((eid, horas, com, act, wp))

        with mock.patch.object(core, "actualizar_entrada", side_effect=actualizar):
            r = self.api.deshacer()
        self.assertEqual((r["restaurados"], r["pendiente"], r["quedan"]), (1, False, 0))
        self.assertIn("«vieja»", r["aviso"])
        self.assertEqual(llamadas, [("7", 2, "c", None, "10")])

    def test_guardar_dia_valida_antes_de_tocar_nada(self):
        self._dia_cargado()
        with mock.patch.object(core, "actualizar_entrada") as m_ed, \
             mock.patch.object(core, "crear_entrada") as m_cr:
            r = self.api.guardar_dia(L.isoformat(), {
                "editar": [{"id": "7", "horas": "4"}],
                "anadir": [{"wp_id": "30", "horas": "tres"}]})
        self.assertIn("error", r)
        m_ed.assert_not_called()
        m_cr.assert_not_called()

    def test_mover_apunte_y_deshacer(self):
        self._dia_cargado()
        llamadas = []
        with mock.patch.object(core, "crear_entrada",
                               lambda *a: llamadas.append(("crear",) + a) or 55),              mock.patch.object(core, "eliminar_entrada", lambda i: llamadas.append(("borrar", i))):
            r = self.api.mover_apunte(L.isoformat(), "7", M.isoformat())
            self.assertEqual(r, {"ok": True, "puede_deshacer": True, "quedan": 1})
            self.assertEqual(llamadas, [("crear", M.isoformat(), "10", 2, "c", "soporte"),
                                        ("borrar", "7")])
            llamadas.clear()
            self.assertEqual(self.api.deshacer()["restaurados"], 2)
        self.assertEqual(llamadas, [("crear", L.isoformat(), "10", 2, "c", "soporte"),
                                    ("borrar", 55)])

    def test_anadir_y_pegar_se_pueden_deshacer(self):
        self._dia_cargado()
        with mock.patch.object(core, "crear_entrada", return_value=77),              mock.patch.object(core, "guardar_config_valores"):
            r = self.api.anadir([L.isoformat()], "30", "1", "", "dev")
        self.assertTrue(r["puede_deshacer"])
        with mock.patch.object(core, "eliminar_entrada") as m_del:
            self.api.deshacer()
        m_del.assert_called_once_with(77)
        # pegar el lunes en el martes (Ctrl+C / Ctrl+V): copia ESE dia
        with mock.patch.object(core, "entradas_dia", lambda iso: [apunte(7, 2, com="c")]
                               if iso == L.isoformat() else []):
            self.api.semana(L.isoformat())
            p = self.api.preparar_copia_dia([M.isoformat(), L.isoformat()], L.isoformat())
        self.assertEqual((p["n"], p["dias"]), (1, 1))          # sobre si mismo, no
        with mock.patch.object(core, "crear_entrada", return_value=88) as m_cr:
            r = self.api.ejecutar_copia()
        m_cr.assert_called_once_with(M.isoformat(), "10", 2, "c", "soporte")
        self.assertTrue(r["puede_deshacer"])

    def test_dias_ugr_propuestos_y_a_mano(self):
        p = core.propuesta_dias_ugr(2026)
        self.assertEqual(p.get("2026-12-24"), "Cierre de Navidad (UGR)")
        self.assertNotIn("2026-12-25", p)                   # ya es festivo nacional
        self.assertNotIn("2027-01-02", p)                   # Toma de Granada (local)
        self.assertEqual(p.get("2026-05-17"), None)         # 17/5/2026 cae en domingo
        self.assertEqual(p.get("2026-03-30"), "Semana Santa (UGR)")   # lunes santo 2026
        self.assertTrue(all(dt.date.fromisoformat(f).weekday() < 5 for f in p))
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda k, d=None: guardado.get(k, d)),              mock.patch.object(core, "guardar_config_valor",
                               lambda k, v: guardado.__setitem__(k, v)):
            self.assertIn("error", self.api.anadir_dia_ugr("", "x"))
            self.assertEqual(self.api.anadir_dia_ugr("2026-11-02", "Cierre por obras"), {"ok": True})
            self.assertEqual(core.dias_ugr(), {"2026-11-02": "Cierre por obras"})

    def test_semana_anterior_pendiente(self):
        hoy = dt.date.today()
        lunes = hoy - dt.timedelta(days=hoy.weekday() + 7)
        jueves = (lunes + dt.timedelta(days=3)).isoformat()
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda k, d=None: guardado.get(k, d)),              mock.patch.object(core, "guardar_config_valor",
                               lambda k, v: guardado.__setitem__(k, v)),              mock.patch.object(core, "objetivo_de", return_value=7),              mock.patch.object(core, "entradas_rango", return_value=[
                 {"fecha": (lunes + dt.timedelta(days=i)).isoformat(), "horas": 7 if i != 3 else 3,
                  "wp_id": "10", "wp_titulo": "T", "actividad": "", "comentario": "", "id": i}
                 for i in range(5)]):
            r = self.api.semana_anterior_pendiente()
            self.assertEqual(r["dias"], [jueves])
            self.assertIn("4h", r["texto"])
            self.api.aviso_semana_visto(r["lunes"])
            self.assertIsNone(self.api.semana_anterior_pendiente())
            self.assertIn("error", self.api.guardar_zoom(2))
            self.assertEqual(self.api.guardar_zoom(1.25)["zoom"], 1.25)

    def test_tema(self):
        with mock.patch.object(web.ccore, "cargar_previa", return_value={"tema": "oscuro"}):
            self.assertEqual(self.api.tema(), "oscuro")
            self.assertEqual(web._fondo_ventana("#fff"), "#14181d")
        with mock.patch.object(web.ccore, "cargar_previa", return_value={"tema": "rosa"}):
            self.assertEqual(self.api.tema(), "sistema")
        self.assertIn("error", self.api.guardar_tema("rosa"))

    def test_campana_del_aviso_diario(self):
        """Lo que pinta la campana: apagada (y ofreciendolo una sola vez), o
        encendida con su hora, que se queda hasta que se cambie o se quite."""
        import recordatorio
        cfg = {}
        comunes = (mock.patch.object(core, "config_valor", lambda c, d=None: cfg.get(c, d)),
                   mock.patch.object(core, "guardar_config_valor", lambda k, v: cfg.update({k: v})),
                   mock.patch.object(recordatorio, "recordatorios_soportados", return_value=True))
        for p in comunes:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(recordatorio, "recordatorio_activo", return_value=False), \
             mock.patch.object(recordatorio, "activar_recordatorio") as m_act:
            e = self.api.recordatorio_estado()
            self.assertEqual((e["activo"], e["hora"], e["por_defecto"], e["ofrecer"]),
                             (False, "", "14:00", True))
            self.assertIn("error", self.api.recordatorio_activar("a las dos"))
            m_act.assert_not_called()
            self.assertEqual(self.api.recordatorio_activar(" 14:00 "), {"ok": True, "hora": "14:00"})
            m_act.assert_called_once_with("14:00")
            # ya se le ofrecio: aunque luego lo quite, no se le vuelve a preguntar
            self.assertFalse(self.api.recordatorio_estado()["ofrecer"])
        with mock.patch.object(recordatorio, "recordatorio_activo", return_value=True), \
             mock.patch.object(recordatorio, "hora_programada", return_value="13:30"):
            e = self.api.recordatorio_estado()
            self.assertEqual((e["activo"], e["hora"], e["ofrecer"]), (True, "13:30", False))

    def test_decir_que_no_al_aviso_no_vuelve_a_ofrecerlo(self):
        import recordatorio
        cfg = {}
        with mock.patch.object(core, "config_valor", lambda c, d=None: cfg.get(c, d)), \
             mock.patch.object(core, "guardar_config_valor", lambda k, v: cfg.update({k: v})), \
             mock.patch.object(recordatorio, "recordatorios_soportados", return_value=True), \
             mock.patch.object(recordatorio, "recordatorio_activo", return_value=False):
            self.assertTrue(self.api.recordatorio_estado()["ofrecer"])
            self.assertEqual(self.api.recordatorio_ofrecido(), {"ok": True})
            self.assertFalse(self.api.recordatorio_estado()["ofrecer"])

    def test_la_ventanita_del_aviso_crece_con_los_dias(self):
        altos = [web.alto_aviso(n) for n in range(1, 6)]
        self.assertEqual(altos, sorted(set(altos)))            # cada dia, mas alta
        self.assertEqual(web.alto_aviso(9), web.alto_aviso(5))  # la semana tiene cinco
        self.assertEqual(web.alto_aviso(0), web.alto_aviso(1))

    def test_fichar_desde_el_aviso(self):
        hoy = dt.date.today()
        # el laborable anterior: un lunes, "ayer" seria domingo y no cuenta
        # para las habituales (el test fallaba los lunes)
        ayer = hoy - dt.timedelta(days=1)
        while ayer.weekday() >= 5:
            ayer -= dt.timedelta(days=1)
        self.api._pendientes = [(ayer, 5.0, 7.0), (hoy, 0.0, 7.0)]
        with mock.patch.object(core, "entradas_rango", return_value=[
                 {"fecha": ayer.isoformat(), "horas": 5, "wp_id": "10", "wp_titulo": "T",
                  "actividad": "soporte", "comentario": "", "id": 1}]):
            d = self.api.aviso_datos()
        self.assertEqual([x["falta_txt"] for x in d["dias"]], ["2h", "7h"])
        self.assertEqual(d["habituales"][0]["wp_id"], 10)
        with mock.patch.object(core, "crear_entrada") as m_cr, \
             mock.patch.object(core, "entradas_dia", return_value=[{"horas": 7}]), \
             mock.patch.object(core, "entradas_rango", return_value=[]), \
             mock.patch.object(core, "objetivo_de", return_value=7):
            r = self.api.aviso_fichar(ayer.isoformat(), "10", "2", "soporte")
        m_cr.assert_called_once_with(ayer.isoformat(), 10, 2.0, "", "soporte")
        self.assertEqual([x["iso"] for x in r["dias"]], [hoy.isoformat()])   # ayer ya no falta
        self.assertIn("error", self.api.aviso_fichar(hoy.isoformat(), "10", "x", ""))

    def test_tarea_de_ausencias(self):
        """Antes de marcar una baja en local, que tarea de ProyectosTic la
        recogeria: asociada a mano, habituales/favoritas por nombre o, si no,
        una busqueda (sin red, nada)."""
        guardado = {}
        favs = [{"id": 12154, "nombre": "[2026_ATE] Permisos (Asuntos propios y bajas)"}]
        with mock.patch.object(core, "config_valor", lambda k, d=None: guardado.get(k, d)), \
             mock.patch.object(core, "guardar_config_valor", lambda k, v: guardado.__setitem__(k, v)), \
             mock.patch.object(core, "FAVORITOS", favs), \
             mock.patch.object(core, "permisos_tipos", lambda: []), \
             mock.patch.object(core, "buscar_wp", side_effect=AssertionError("no hacía falta buscar")):
            t = self.api.tarea_ausencia("baja")
            self.assertEqual(t["id"], 12154)                     # por nombre, entre favoritas
            self.assertEqual(self.api.tarea_ausencia("vacaciones")["id"], 12154)
            self.assertIsNone(self.api.tarea_ausencia("festivo"))    # festivo: no se busca
            # 3.2.2: guardia y teletrabajo tambien buscan su tarea
            favs.append({"id": 9001, "nombre": "[CSIRC] Guardias de fin de semana"})
            favs.append({"id": 9002, "nombre": "Teletrabajo"})
            self.assertEqual(self.api.tarea_ausencia("guardia")["id"], 9001)
            self.assertEqual(self.api.tarea_ausencia("teletrabajo")["id"], 9002)
            # elegida en Herramientas > Permisos: manda sobre lo que deduce
            self.assertEqual([f["modo"] for f in self.api.tareas_local()], ["auto"] * 5)
            self.api.fijar_tarea_local("baja", "tarea", "#4242", "Bajas SEDE")
            self.assertEqual(self.api.tarea_ausencia("baja")["id"], 4242)
            self.api.fijar_tarea_local("guardia", "ninguna")
            self.assertIsNone(self.api.tarea_ausencia("guardia"))
            self.assertEqual({f["motivo"]: f["modo"] for f in self.api.tareas_local()}["guardia"], "ninguna")
            self.api.fijar_tarea_local("guardia", "auto")
            self.assertEqual(self.api.tarea_ausencia("guardia")["id"], 9001)
            self.assertIn("error", self.api.fijar_tarea_local("festivo", "ninguna"))
            self.assertIn("error", self.api.fijar_tarea_local("baja", "tarea", "abc"))
            self.api.fijar_tarea_local("baja", "auto")
            # asociada a mano gana, aunque el nombre no diga nada
            guardado["tareas_actividad"] = {"Bajas médicas": 777}
            self.assertEqual(self.api.tarea_ausencia("baja")["id"], 777)
            # "No volver a preguntarme"
            self.assertEqual(self.api.no_avisar_local("baja")["avisos_local_no"], ["baja"])
            self.api.volver_a_avisar_local()
            self.assertEqual(self.api.avisos_local_no(), [])
        # sin nada local: busca en ProyectosTic una vez, y sin red no pasa nada
        with mock.patch.object(core, "config_valor", lambda k, d=None: None), \
             mock.patch.object(core, "FAVORITOS", []), \
             mock.patch.object(core, "permisos_tipos", lambda: []), \
             mock.patch.object(core, "buscar_wp", return_value=[
                 {"id": 5, "nombre": "Otra cosa", "proyecto": "", "padre": ""},
                 {"id": 6, "nombre": "[ATE] Permisos", "proyecto": "ATE", "padre": ""}]) as m_b:
            api = web.Api()
            self.assertEqual(api.tarea_ausencia("permiso")["id"], 6)
            api.tarea_ausencia("permiso")
            m_b.assert_called_once()                             # cacheada en la sesion
        with mock.patch.object(core, "config_valor", lambda k, d=None: None), \
             mock.patch.object(core, "FAVORITOS", []), \
             mock.patch.object(core, "permisos_tipos", lambda: []), \
             mock.patch.object(core, "buscar_wp", side_effect=RuntimeError("sin red")):
            self.assertIsNone(web.Api().tarea_ausencia("baja"))

    def test_paneles_se_recuerdan_y_se_validan(self):
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda k, d=None: guardado.get(k, d)),              mock.patch.object(core, "guardar_config_valor",
                               lambda k, v: guardado.__setitem__(k, v)):
            self.assertEqual(set(self.api.paneles().values()), {"abierto"})
            p = self.api.guardar_paneles({"habituales": "min", "apuntes": "oculto",
                                          "franja": "min",      # la franja no se minimiza
                                          "otra": "oculto"})    # caja desconocida
        self.assertEqual((p["habituales"], p["apuntes"], p["franja"]), ("min", "oculto", "abierto"))
        self.assertNotIn("otra", p)

    def test_novedades_solo_la_primera_vez_tras_actualizar(self):
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda k: guardado.get(k)), \
             mock.patch.object(core, "guardar_config_valor",
                               lambda k, v: guardado.__setitem__(k, v)):
            guardado["ultima_version_abierta"] = "3.0.0"
            with mock.patch.object(core, "VERSION", "3.1.0"):
                self.assertEqual(self.api._novedades_tras_actualizar(), {"desde": "3.0.0"})
                self.assertIsNone(self.api._novedades_tras_actualizar())   # una sola vez
            guardado.clear()                                  # se viene de la 3.0 (sin apuntar)
            self.assertEqual(self.api._novedades_tras_actualizar(), {"desde": ""})

    def test_borrar_slot_inari_no_va_a_proyectostic(self):
        with mock.patch.object(web.destinos, "borrar") as m_inari, \
             mock.patch.object(core, "eliminar_entrada") as m_op:
            r = self.api.eliminar([{"id": "100", "fecha": L.isoformat(), "destino": "inari"}])
        m_inari.assert_called_once_with("100")
        m_op.assert_not_called()
        self.assertEqual((r["eliminados"], r["puede_deshacer"]), (1, False))

    def test_slot_inari_cargado_manda_aunque_la_web_diga_op(self):
        # la web pone "op" cuando la fila no trae destino: manda lo cargado
        self.api._cache[L.isoformat()] = [
            {"id": 100, "horas": 2.0, "wp_titulo": "T", "actividad": "INARI · Teletrabajo",
             "comentario": "", "wp_id": None, "destino": "inari"}]
        with mock.patch.object(web.destinos, "borrar") as m_inari, \
             mock.patch.object(core, "eliminar_entrada") as m_op:
            r = self.api.eliminar([{"id": "100", "fecha": L.isoformat(), "destino": "op"}])
        m_inari.assert_called_once_with("100")
        m_op.assert_not_called()
        self.assertEqual((r["eliminados"], r["puede_deshacer"]), (1, False))

    def test_accion_dia(self):
        iso = L.isoformat()
        with mock.patch.object(core, "guardar_config_valor"):
            self.api.accion_dia(iso, "no_laborable", "vacaciones")
            self.assertTrue(core.es_vacaciones(iso))
            self.api.accion_dia(iso, "quitar_no_laborable")
            self.api.accion_dia(iso, "guardia")
            self.api.accion_dia(iso, "teletrabajo")
            self.assertTrue(core.es_guardia(iso) and core.es_teletrabajo(iso))
            self.assertFalse(core.es_no_laborable(iso))
            self.assertIn("error", self.api.accion_dia(iso, "borrar_todo"))


class TestDialogos(Base):
    def _semana(self, datos):
        with mock.patch.object(core, "entradas_dia", lambda iso: datos.get(iso, [])):
            self.api.semana(L.isoformat())

    def test_editar(self):
        self._semana({L.isoformat(): [apunte(7, 2, wp="10")]})
        with mock.patch.object(core, "actualizar_entrada") as m_upd:
            self.assertEqual(self.api.editar(L.isoformat(), "7", "3,5", " c ", "soporte"),
                             {"ok": True, "puede_deshacer": True, "quedan": 1})
        # la misma actividad: ni se manda (si ya no esta en la tarea, las horas
        # se pueden corregir igual)
        m_upd.assert_called_once_with("7", 3.5, "c", None, "10")
        # solo las horas (desde la ficha): comentario y actividad se conservan
        with mock.patch.object(core, "actualizar_entrada") as m_upd:
            self.api.editar(L.isoformat(), "7", "1,5")
        m_upd.assert_called_once_with("7", 1.5, "", None, "10")
        with mock.patch.object(core, "actualizar_entrada") as m_upd:
            self.assertEqual(self.api.deshacer()["restaurados"], 1)
        m_upd.assert_called_once_with(7, 2, "", None, "10")
        # otra actividad: se manda, y Deshacer devuelve la de antes
        with mock.patch.object(core, "actualizar_entrada") as m_upd:
            self.api.editar(L.isoformat(), "7", "2", "", "formacion")
            m_upd.assert_called_once_with("7", 2.0, "", "formacion", "10")
            m_upd.reset_mock()
            self.api.deshacer()
        m_upd.assert_called_once_with(7, 2, "", "soporte", "10")
        # la actividad no existe en la tarea: se dice, no se apila nada
        quedan = self.api.deshacer_estado()["quedan"]
        with mock.patch.object(core, "actualizar_entrada",
                               side_effect=core.ActividadNoDisponible("no está disponible")):
            self.assertEqual(self.api.editar(L.isoformat(), "7", "2", "", "otra"),
                             {"error": "no está disponible"})
        self.assertEqual(self.api.deshacer_estado()["quedan"], quedan)
        self.assertIn("error", self.api.editar(L.isoformat(), "7", "25", "", ""))
        self.assertIn("error", self.api.editar(L.isoformat(), "99", "1", "", ""))

    def test_asociar_en_los_dos_sentidos(self):
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda c, d=None: guardado.get(c, d)), \
             mock.patch.object(core, "guardar_config_valores", guardado.update):
            self.assertEqual(self.api.asociar(13001, "Asuntos propios"), {"Asuntos propios": 13001})
            self.assertEqual(guardado["actividades_tarea"], {"13001": "Asuntos propios"})
            self.assertEqual(self.api.desasociar("Asuntos propios"), {})
            self.assertEqual(guardado["actividades_tarea"], {})

    def test_copia_de_dia_salta_lo_que_no_se_pudo_leer_y_lo_repetido(self):
        self._semana({L.isoformat(): [apunte(1, 2, wp="10")]})
        self.api._cache[M.isoformat()] = None
        origen = [apunte(5, 2, wp="10"), apunte(6, 3, wp="20")]
        anterior = (L - dt.timedelta(days=3)).isoformat()   # viernes de la semana pasada
        with mock.patch.object(core, "entradas_dia",
                               lambda iso: origen if iso == anterior else []):
            prev = self.api.preparar_copia_dia([L.isoformat(), M.isoformat(), X.isoformat()])
        self.assertEqual((prev["n"], prev["dias"]), (2, 3))
        self.assertTrue(prev["origen"].startswith("Viernes"))
        creados = []
        with mock.patch.object(core, "crear_entrada", lambda iso, *a: creados.append((iso, a[0]))):
            r = self.api.ejecutar_copia()
        # lunes: solo la 20 (la 10 ya estaba); martes: saltado; miercoles: las dos
        self.assertEqual(sorted(creados), [(L.isoformat(), "20"), (X.isoformat(), "10"),
                                           (X.isoformat(), "20")])
        self.assertEqual((r["saltados"], r["errores"]), (1, 2))
        self.assertIn("error", self.api.ejecutar_copia())   # solo una vez

    def test_copia_de_dia_no_ofrece_los_de_teletrabajo_con_inari(self):
        """Antes se preguntaba «¿Pegar en N días?» contando los de teletrabajo con
        INARI y luego se saltaban diciendo que «ya existían»."""
        self._semana({})
        origen = [apunte(5, 2, wp="10")]
        anterior = (L - dt.timedelta(days=3)).isoformat()
        with mock.patch.object(core, "entradas_dia", lambda iso: origen if iso == anterior else []), \
             mock.patch.object(web.destinos, "configurado", return_value=True), \
             mock.patch.object(core, "es_teletrabajo", lambda iso: iso == M.isoformat()):
            prev = self.api.preparar_copia_dia([L.isoformat(), M.isoformat()])
            self.assertEqual(prev["dias"], 1)
            self.assertIn("INARI", self.api.preparar_copia_dia([M.isoformat()])["error"])
            prev = self.api.preparar_copia_dia([L.isoformat(), M.isoformat()], origen=anterior)
            self.assertEqual(prev["dias"], 1)

    def test_emparejar_copia(self):
        """Los mismos casos que emparejar_copia_de_varios_dias (Rust)."""
        # noviembre de 2026: el 2 es lunes; el 13 (viernes) es festivo
        lab = lambda d: d.weekday() < 5 and d.isoformat() != "2026-11-13"   # noqa: E731
        n = lambda *dias: [f"2026-11-{d:02d}" for d in dias]                # noqa: E731
        p = lambda *pares: [(f"2026-11-{a:02d}", f"2026-11-{b:02d}") for a, b in pares]   # noqa: E731
        e = web.emparejar_copia
        tres = n(4, 2, 3)
        # por orden de fecha, se marque como se marque
        self.assertEqual(e(tres, n(11, 9, 10), lab), p((2, 9), (3, 10), (4, 11)))
        # mas marcados que copiados: se repite el patron (lo marcado no se salta aunque sea festivo)
        self.assertEqual(e(n(2, 3), n(9, 10, 11, 12, 13), lab),
                         p((2, 9), (3, 10), (2, 11), (3, 12), (2, 13)))
        # menos marcados que copiados: solo los primeros
        self.assertEqual(e(tres, n(10, 9), lab), p((2, 9), (3, 10)))
        # un solo destino: a partir de el, saltando el festivo y el fin de semana
        self.assertEqual(e(tres, n(12), lab), p((2, 12), (3, 16), (4, 17)))
        # nunca sobre si mismo: ese par se salta y los demas siguen en su sitio
        self.assertEqual(e(tres, n(2, 3, 5), lab), p((4, 5)))
        self.assertEqual(e(tres, n(3), lab), p((2, 3), (3, 4), (4, 5)))
        self.assertEqual(e(tres, n(2), lab), [])
        # un solo dia copiado: a todos los marcados, como siempre
        self.assertEqual(e(n(2), n(2, 3, 4), lab), p((2, 3), (2, 4)))
        self.assertEqual(e(tres, [], lab), [])
        # sin ningun laborable por delante no se queda dando vueltas
        self.assertEqual(e(tres, n(12), lambda d: False), p((2, 12)))

    def test_pegar_varios_dias_a_partir_de_uno(self):
        """Lunes y martes copiados, pegados desde el viernes: el lunes siguiente
        es festivo, asi que el martes va al martes siguiente (que no estaba
        cargado: se lee, y lo que ya tiene se salta). Un solo Deshacer."""
        V = L + dt.timedelta(days=4)
        L2, M2 = L + dt.timedelta(days=7), L + dt.timedelta(days=8)
        datos = {L.isoformat(): [apunte(1, 4, wp="10"), apunte(2, 3, wp="20")],
                 M.isoformat(): [apunte(3, 7, wp="10")], X.isoformat(): []}
        core.NO_LABORABLES[L2.isoformat()] = "festivo"
        self._semana(datos)
        rangos = []

        def rango(a, b):
            rangos.append((a, b))
            return [dict(apunte(9, 1, wp="10"), fecha=M2.isoformat())]
        with mock.patch.object(core, "entradas_dia", lambda iso: datos.get(iso, [])),              mock.patch.object(core, "entradas_rango", rango):
            # el miercoles iba copiado pero ya no tiene apuntes: no cuenta
            r = self.api.preparar_copia_dias([M.isoformat(), L.isoformat(), X.isoformat()], [V.isoformat()])
        self.assertEqual(r["pares"], [{"origen": L.isoformat(), "destino": V.isoformat()},
                                      {"origen": M.isoformat(), "destino": M2.isoformat()}])
        self.assertEqual((r["n"], r["dias"]), (3, 2))
        self.assertEqual(r["lineas"], ["Lunes 26/10 → Viernes 30/10: 2 apunte(s), 7h",
                                       "Martes 27/10 → Martes 03/11: 1 apunte(s), 7h"])
        # los destinos se releen siempre, tambien el viernes ya cargado
        self.assertEqual(rangos, [(V.isoformat(), M2.isoformat())])
        creados = []
        ids = iter(range(100, 200))

        def crear(iso, *a):
            creados.append((iso, a[0]))
            return next(ids)
        with mock.patch.object(core, "crear_entrada", crear):
            r = self.api.ejecutar_copia()
        # la 10 ya estaba el martes siguiente: saltada
        self.assertEqual(creados, [(V.isoformat(), "10"), (V.isoformat(), "20")])
        self.assertEqual((r["creados"], r["saltados"], r["errores"], r["quedan"]), (2, 1, 0, 1))
        # pegar otra vez no duplica: lo recordado de los destinos no vale (el
        # pegado anterior no lo apunto), se vuelve a leer lo que tienen ahora
        ya = [dict(apunte(100, 4, wp="10"), fecha=V.isoformat()), dict(apunte(101, 3, wp="20"), fecha=V.isoformat()),
              dict(apunte(9, 1, wp="10"), fecha=M2.isoformat())]
        with mock.patch.object(core, "entradas_dia", lambda iso: datos.get(iso, [])),              mock.patch.object(core, "entradas_rango", lambda a, b: ya):
            self.api.preparar_copia_dias([M.isoformat(), L.isoformat()], [V.isoformat()])
        with mock.patch.object(core, "crear_entrada") as m_crear:
            r2 = self.api.ejecutar_copia()
        m_crear.assert_not_called()
        self.assertEqual((r2["creados"], r2["saltados"]), (0, 3))
        with mock.patch.object(core, "eliminar_entrada") as m_del:
            self.api.deshacer()
        self.assertEqual(sorted(c.args[0] for c in m_del.call_args_list), [100, 101])

    def test_pegar_varios_dias_en_los_marcados(self):
        J, V = L + dt.timedelta(days=3), L + dt.timedelta(days=4)
        datos = {L.isoformat(): [apunte(1, 4, wp="10")], M.isoformat(): [apunte(3, 7, wp="20")]}
        self._semana(datos)
        with mock.patch.object(core, "entradas_dia", lambda iso: datos.get(iso, [])),              mock.patch.object(core, "entradas_rango", lambda a, b: []):       # los destinos se releen siempre
            pega = lambda dias: self.api.preparar_copia_dias([L.isoformat(), M.isoformat()], dias)   # noqa: E731
            # tres marcados y dos copiados: se repite el patron
            r = pega([V.isoformat(), X.isoformat(), J.isoformat()])
            self.assertEqual([(x["origen"], x["destino"]) for x in r["pares"]],
                             [(L.isoformat(), X.isoformat()), (M.isoformat(), J.isoformat()),
                              (L.isoformat(), V.isoformat())])
            # sobre si mismos: nada que pegar, y no queda preparada la de antes
            self.assertIn("error", pega([L.isoformat(), M.isoformat()]))
            self.assertIn("error", self.api.ejecutar_copia())
            self.assertIn("error", pega([]))
            self.assertIn("error", self.api.preparar_copia_dias([], [X.isoformat()]))
        with mock.patch.object(core, "entradas_dia", lambda iso: []):
            self.assertIn("vacio", self.api.preparar_copia_dias([L.isoformat(), M.isoformat()], [X.isoformat()]))

    def test_plantillas(self):
        self._semana({L.isoformat(): [apunte(1, 5, wp="10"), apunte(2, 2, wp="20")]})
        with mock.patch.object(core, "PLANTILLAS", []), \
             mock.patch.object(core, "guardar_config_valor"):
            self.assertEqual(self.api.guardar_plantilla_dia(L.isoformat(), "Tipo"), {"ok": True, "n": 2})
            self.assertEqual(self.api.plantillas(), [{"nombre": "Tipo", "n": 2, "semana": False, "total": "7h"}])
            self.assertIn("error", self.api.guardar_plantilla_dia(M.isoformat(), "Vacio"))
            creados = []
            with mock.patch.object(core, "crear_entrada", lambda iso, *a: creados.append(iso)):
                r = self.api.aplicar_plantilla("Tipo", [M.isoformat()])
            self.assertEqual((r["creados"], creados), (2, [M.isoformat()] * 2))
            # teletrabajo con INARI: ese dia se pinta con INARI; no se escribe en
            # ProyectosTIC (no se veria y se podria duplicar)
            creados.clear()
            self.api._cache[X.isoformat()] = [{"id": "s1", "horas": 7, "wp_id": None, "destino": "inari"}]
            with mock.patch.object(core, "crear_entrada", lambda iso, *a: creados.append(iso)), \
                 mock.patch.object(web.destinos, "configurado", return_value=True), \
                 mock.patch.object(core, "es_teletrabajo", lambda iso: iso == X.isoformat()):
                r = self.api.aplicar_plantilla("Tipo", [M.isoformat(), X.isoformat()])
            # y se cuenta aparte: no es que «ya existieran»
            self.assertEqual((r["creados"], r["saltados"], r["dias_inari"], creados),
                             (2, 0, 1, [M.isoformat()] * 2))
            self.assertEqual(self.api.eliminar_plantilla("Tipo"), [])

    def test_mes_lo_de_dias_futuros_no_deja_al_dia(self):
        # 1/10 completo, 2/10 (hoy) sin nada y vacaciones ya imputadas del 5 al 9
        apuntes = [dict(apunte(1, 7), fecha="2026-10-01")] + [
            dict(apunte(10 + n, 7), fecha=f"2026-10-0{n}") for n in range(5, 10)]
        with mock.patch.object(core, "entradas_rango", return_value=apuntes), \
             mock.patch.object(web.dt, "date", wraps=dt.date) as m_date:
            m_date.today.return_value = dt.date(2026, 10, 2)
            r = self.api.mes(2026, 10)
        self.assertTrue(r["total"].startswith("42h /"))  # el total si las cuenta
        self.assertFalse(r["al_dia"])
        self.assertEqual(r["estado"], "Te faltan 7h")

    def test_exportar_csv_con_coma_decimal(self):
        ruta = os.path.join(tempfile.mkdtemp(prefix="fichacsirc_csv_"), "h.csv")
        apuntes = [dict(apunte(1, 6.5, com="x"), fecha="2026-10-02"),
                   dict(apunte(2, 1, act="formacion"), fecha="2026-10-01")]
        with mock.patch.object(core, "entradas_rango", return_value=apuntes), \
             mock.patch.object(self.api, "_pedir_ruta", return_value=ruta):
            r = self.api.exportar_csv("2026-10-31", "2026-10-01")   # al reves: se ordena
        self.assertEqual((r["n"], r["total"]), (2, "7,5h"))
        with open(ruta, encoding="utf-8-sig") as f:
            lineas = f.read().splitlines()
        self.assertEqual(lineas[1].split(";")[:2], ["2026-10-01", "1"])
        self.assertEqual(lineas[2].split(";")[:2], ["2026-10-02", "6,5"])
        self.assertEqual(lineas[-1], ";7,5;TOTAL")
        with mock.patch.object(core, "entradas_rango", return_value=apuntes), \
             mock.patch.object(self.api, "_pedir_ruta", return_value=None):
            self.assertEqual(self.api.exportar_csv("2026-10-01", "2026-10-31"), {"cancelado": True})
        # el fichero abierto en Excel (no se puede escribir): un aviso, no un fallo
        with mock.patch.object(core, "entradas_rango", return_value=apuntes), \
             mock.patch.object(self.api, "_pedir_ruta", return_value=ruta), \
             mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")):
            r = self.api.exportar_csv("2026-10-01", "2026-10-31")
        self.assertIn("abierto en Excel", r["error"])

    def test_abrir_exportacion_solo_la_ultima(self):
        self.assertIn("error", self.api.abrir_exportacion())     # nada exportado aun

    def test_ajustes_dias_validan(self):
        with mock.patch.object(core, "guardar_config_valores") as m_g:
            self.assertIn("error", self.api.guardar_ajustes_dias("99", "1"))
            self.assertIn("error", self.api.guardar_ajustes_dias("x", "1"))
            m_g.assert_not_called()
            self.assertEqual(self.api.guardar_ajustes_dias("23", "2"), {"ok": True})
        m_g.assert_called_once_with({"cupo_vacaciones": 23, "teletrabajo_por_semana": 2})

    def test_permiso_dia_pide_confirmar_sin_saldo(self):
        with mock.patch.object(core, "permiso_disponible", return_value=1.0), \
             mock.patch.object(core, "anadir_permiso") as m_add:
            r = self.api.anadir_permiso(L.isoformat(), "asuntos_particulares", "3:00")
            self.assertIn("confirmar", r)
            m_add.assert_not_called()
            r = self.api.anadir_permiso(L.isoformat(), "asuntos_particulares", "3:00", True)
        self.assertEqual(r, {"ok": True, "horas": "3:00"})
        m_add.assert_called_once_with(L.isoformat(), "asuntos_particulares", 3.0)
        self.assertIn("error", self.api.anadir_permiso(L.isoformat(), "x", "abc"))

    def test_permiso_en_dia_no_laborable_no_pide_confirmar(self):
        core.NO_LABORABLES[L.isoformat()] = "festivo"
        sabado = (LUNES - dt.timedelta(days=2)).isoformat()
        with mock.patch.object(core, "permiso_disponible", return_value=1.0), \
             mock.patch.object(core, "anadir_permiso") as m_add:
            for iso in (L.isoformat(), sabado):
                r = self.api.anadir_permiso(iso, "asuntos_particulares", "3:00")
                self.assertNotIn("confirmar", r)
                self.assertIn("no es laborable", r["error"])
        m_add.assert_not_called()

    def test_permisos_del_anio_todo_o_nada(self):
        with mock.patch.object(core, "anadir_concesion") as m_add, \
             mock.patch.object(core, "marcar_permisos_anio_revisado") as m_rev:
            r = self.api.anadir_permisos_anio([
                {"id": "ap", "nombre": "AP", "horas": "70:00", "fecha_limite": "2028-01-15"},
                {"id": "sm", "nombre": "SM", "horas": "28", "fecha_limite": "15/01/2028"}])
            self.assertIn("error", r)
            m_add.assert_not_called()                  # la mala fecha no deja guardar nada
            m_rev.assert_not_called()
            r = self.api.anadir_permisos_anio([
                {"id": "ap", "nombre": "AP", "horas": "70:00", "fecha_limite": "2028-01-15"},
                {"id": "sm", "nombre": "SM", "horas": "", "fecha_limite": ""}])
        self.assertEqual(r, {"n": 1})
        m_add.assert_called_once_with("ap", 70.0, "2028-01-15")
        m_rev.assert_called_once()

    def test_inari_el_token_no_vuelve_al_js(self):
        guardado = {"inari_token": "secreto", "inari_usuario": "ana"}
        with mock.patch.object(core, "config_valor", lambda c, d=None: guardado.get(c, d)):
            c = self.api.inari_config()
            self.assertNotIn("secreto", str(c))
            self.assertTrue(c["hay_token"])
            # campo de token vacio -> se usa el guardado
            self.assertEqual(self.api._inari_creds("u", "ana", "")[2], "secreto")
            # "usuario:token" pegado en Usuario se separa
            self.assertEqual(self.api._inari_creds("u", "pepe:otro", ""), ("u", "pepe", "otro"))

    def test_novedades_junta_lineas(self):
        bloques = self.api.novedades()
        # la version que se esta ejecutando tiene su entrada (si no, se ha
        # olvidado la de NOVEDADES.md al subir la version). Por delante solo
        # puede haber versiones posteriores: el fichero es el mismo para la app
        # de Rust (4.x), y la ventana no enseña lo que aun no se tiene.
        versiones = [b["texto"].replace("Versión ", "") for b in bloques if b["estilo"] == "version"]
        self.assertIn(core.VERSION, versiones)
        tupla = lambda v: tuple(int(x) for x in v.split("."))
        for v in versiones[:versiones.index(core.VERSION)]:
            self.assertGreater(tupla(v), tupla(core.VERSION), v)
        self.assertTrue(any(b["estilo"] == "punto" for b in bloques))
        self.assertTrue(all("**" not in b["texto"] for b in bloques))

    def test_tecnologia_y_va_en_cada_empaquetado(self):
        bloques = self.api.tecnologia()
        titulos = [b["texto"] for b in bloques if b["estilo"] == "version"]
        self.assertIn("Versión 4: cómo está hecha", titulos)
        self.assertIn("Versión 3 (histórico): cómo estaba hecha", titulos)      # lo anterior se conserva
        self.assertTrue(all("**" not in b["texto"] for b in bloques))
        # Si falta en un build, en la app saldria "No se encontro..."
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for f in (".github/workflows/experimento.yml",
                  "build_exe.bat", "build_macos.sh"):     # el .spec no se versiona
            with open(os.path.join(raiz, f), encoding="utf-8") as fh:
                texto = fh.read()
            self.assertIn("NOVEDADES.md", texto, f)
            self.assertIn("TECNOLOGIA.md", texto, f)
        # Desde la 4.0 release.yml publica la version Rust, que no los empaqueta
        # aparte: van dentro del ejecutable (include_str!), asi que no pueden faltar.
        with open(os.path.join(raiz, "tauri", "src", "ayuda.rs"), encoding="utf-8") as fh:
            rust = fh.read()
        self.assertIn('include_str!("../../NOVEDADES.md")', rust)
        self.assertIn('include_str!("../../TECNOLOGIA.md")', rust)
        with open(os.path.join(raiz, ".github", "workflows", "release.yml"), encoding="utf-8") as fh:
            self.assertIn("--features produccion", fh.read())

    def test_buscar_por_numero_de_tarea(self):
        w = {"id": 11754, "subject": "[2026_ATE] Mantenimientos",
             "_links": {"project": {"title": "ATE"}, "parent": {"title": "[2026_ATE] Servicio"}}}
        with mock.patch.object(core, "_get", return_value=w) as m_get:
            r = self.api.buscar_tareas("#11754")
        m_get.assert_called_once_with("/api/v3/work_packages/11754")
        self.assertEqual(r["tareas"], [{"id": 11754, "nombre": "[2026_ATE] Mantenimientos",
                                        "proyecto": "ATE", "padre": "[2026_ATE] Servicio",
                                        "favorita": False}])
        # no existe o no es tuya: "nada", no un error
        no = core.requests.HTTPError(response=mock.Mock(status_code=404))
        with mock.patch.object(core, "_get", side_effect=no):
            self.assertEqual(self.api.buscar_tareas("99")["tareas"], [])
        # texto corto y vacio: ya no son error (vacio = todas las abiertas)
        with mock.patch.object(core, "_get", return_value={"_embedded": {"elements": [w]}, "total": 1}) as m_get:
            self.assertEqual(len(self.api.buscar_tareas("ma")["tareas"]), 1)
            todas = self.api.buscar_tareas("")["tareas"]
        self.assertEqual(todas[0]["id"], 11754)
        filtros = m_get.call_args.kwargs["params"]["filters"]
        self.assertIn('"status"', filtros)                        # sin texto: las abiertas

    def test_estrella_marca_y_quita_favorita(self):
        favs = []
        with mock.patch.object(core, "FAVORITOS", favs), \
             mock.patch.object(core, "guardar_config_valor"):
            r = self.api.favorita(11754, "Mantenimientos", True)
            self.assertTrue(next(t for t in r["tareas"] if t["id"] == 11754)["favorita"])
            r = self.api.favorita(11754, "Mantenimientos", False)
            self.assertEqual(favs, [])
            # sigue en el desplegable de la sesion, ya sin estrella
            self.assertFalse(next(t for t in r["tareas"] if t["id"] == 11754)["favorita"])

    def test_ordenar_favoritas(self):
        f = lambda i: {"id": i, "nombre": f"T{i}"}
        favs = [f(1), f(2), f(3), {"id": "4", "nombre": "T4"}]
        ids = lambda vs: [int(v["id"]) for v in vs]
        self.assertEqual(ids(web.ordenar_favoritas(favs, [3, 1, 4, 2])), [3, 1, 4, 2])
        # las que no se nombran, detras y como estaban
        self.assertEqual(ids(web.ordenar_favoritas(favs, [4])), [4, 1, 2, 3])
        # ni se cuela una que no es favorita ni se repite ninguna
        self.assertEqual(ids(web.ordenar_favoritas(favs, [9, "2", 2, 1])), [2, 1, 3, 4])
        self.assertEqual(web.ordenar_favoritas(favs, []), favs)
        self.assertEqual(web.ordenar_favoritas(favs, "no es una lista"), favs)
        self.assertEqual(web.ordenar_favoritas([], [1, 2]), [])
        self.assertEqual(web.ordenar_favoritas(favs, [2])[0]["nombre"], "T2")

    def test_el_orden_de_las_favoritas_se_guarda_y_lo_dicen_las_tareas(self):
        favs = [{"id": 1, "nombre": "Uno"}, {"id": 2, "nombre": "Dos"}, {"id": 3, "nombre": "Tres"}]
        self.api._extras = [{"id": 3, "nombre": "Tres"}, {"id": 9, "nombre": "Buscada"}]
        orden = lambda r: {t["id"]: t["orden"] for t in r}
        with mock.patch.object(core, "FAVORITOS", favs), \
             mock.patch.object(core, "guardar_config_valor") as m_guardar:
            # una favorita que ademas se busco va delante en la lista, pero dice su puesto
            self.assertEqual([t["id"] for t in self.api.tareas()], [3, 9, 1, 2])
            self.assertEqual(orden(self.api.tareas()), {3: 2, 9: None, 1: 0, 2: 1})
            r = self.api.favoritas_ordenar([3, 1, 2])
            self.assertEqual([f["id"] for f in favs], [3, 1, 2])
            m_guardar.assert_called_once_with("favoritos", favs)
            self.assertEqual(orden(r["tareas"]), {3: 0, 9: None, 1: 1, 2: 2})
            self.assertFalse(next(t for t in r["tareas"] if t["id"] == 9)["favorita"])
            # el mismo orden: no se escribe (ni copia de seguridad)
            self.api.favoritas_ordenar(["3", 1, 2])
            m_guardar.assert_called_once()
            # ni añade ni quita
            self.api.favoritas_ordenar([9, 2])
            self.assertEqual([f["id"] for f in favs], [2, 3, 1])

    def test_la_pestana_de_tareas_se_recuerda(self):
        with mock.patch.object(core, "config_valor", return_value="favoritas") as m_leer:
            self.assertEqual(self.api.pestana_tareas(), "favoritas")
        m_leer.assert_called_once_with("pestana_tareas")
        with mock.patch.object(core, "config_valor", return_value="otra"):
            self.assertEqual(self.api.pestana_tareas(), "habituales")
        with mock.patch.object(core, "guardar_config_valor") as m_guardar:
            self.assertEqual(self.api.guardar_pestana_tareas("favoritas"), {"ok": True})
            m_guardar.assert_called_once_with("pestana_tareas", "favoritas")
            self.assertIn("error", self.api.guardar_pestana_tareas("otra"))
            m_guardar.assert_called_once()
        import copias
        self.assertIn("pestana_tareas", copias.VOLATILES)      # no merece una copia de seguridad

    def test_nueva_tarea_solo_donde_proyectostic_deja(self):
        ps = [{"id": 42, "name": "ATE", "_links": {"createWorkPackage": {"href": "/api/v3/projects/42/work_packages/form"}}},
              {"id": 43, "name": "Sistemas", "_links": {"self": {"href": "/api/v3/projects/43"}}}]
        with mock.patch.object(core, "_get_todos", return_value=ps), \
             mock.patch.object(core, "config_valor", return_value=42):
            r = self.api.nueva_tarea_proyectos()
        self.assertEqual(r, {"proyectos": [{"id": 42, "nombre": "ATE"}], "modificar": [], "ultimo": 42, "plantillas": []})

    def test_proyectos_ocultos(self):
        # lo guardado se lee limpio: numeros, sin repetir, y nada raro
        with mock.patch.object(core, "config_valor", return_value=[285, "12", 285, 0, "x", None]) as m_leer:
            self.assertEqual(self.api.proyectos_ocultos(), [285, 12])
        m_leer.assert_called_once_with("proyectos_ocultos")
        with mock.patch.object(core, "config_valor", return_value=None):
            self.assertEqual(self.api.proyectos_ocultos(), [])
        with mock.patch.object(core, "guardar_config_valores") as m_guardar:
            self.assertEqual(self.api.proyectos_ocultos_guardar(["7", 7, 3, -1]), [7, 3])
            m_guardar.assert_called_once_with({"proyectos_ocultos": [7, 3]})
            # volver a verlos todos: lista vacia (no se borra la clave a medias)
            self.assertEqual(self.api.proyectos_ocultos_guardar([]), [])
            self.assertEqual(self.api.proyectos_ocultos_guardar("no es una lista"), [])

    def test_proyectos_desplegados(self):
        # los que se dejaron desplegados en el arbol: se leen limpios y solo se
        # escribe si cambian (desplegar y recoger lo mismo no toca config.json)
        with mock.patch.object(core, "config_valor", return_value=[3, "7", 3, "x"]) as m_leer:
            self.assertEqual(self.api.proyectos_desplegados(), [3, 7])
        m_leer.assert_called_once_with("proyectos_desplegados")
        with mock.patch.object(core, "config_valor", return_value=[3, 7]), \
             mock.patch.object(core, "guardar_config_valores") as m_guardar:
            self.assertEqual(self.api.proyectos_desplegados_guardar([3, "7"]), [3, 7])
            m_guardar.assert_not_called()
            self.assertEqual(self.api.proyectos_desplegados_guardar([7]), [7])
            m_guardar.assert_called_once_with({"proyectos_desplegados": [7]})
            self.assertEqual(self.api.proyectos_desplegados_guardar("no es una lista"), [])
        import copias
        self.assertIn("proyectos_desplegados", copias.VOLATILES)      # no merece una copia de seguridad

    def test_quien_no_puede_crear_quiza_pueda_modificar(self):
        sin_enlace = [{"id": 43, "name": "Sistemas", "_links": {"self": {"href": "/api/v3/projects/43"}}}]
        caps = [{"_links": {"context": {"href": "/api/v3/projects/43", "title": "Sistemas"}}},
                {"_links": {"context": {"href": "/api/v3/capabilities/context/global", "title": "Global"}}}]
        pedidos = []

        def get_todos(ruta, params=None):
            pedidos.append((ruta, params))
            return caps if ruta == "/api/v3/capabilities" else sin_enlace
        with mock.patch.object(core, "_get_todos", side_effect=get_todos), \
             mock.patch.object(core, "_user_id", return_value="567"), \
             mock.patch.object(core, "config_valor", return_value=None):
            r = self.api.nueva_tarea_proyectos()
        self.assertEqual(r["proyectos"], [])
        self.assertEqual(r["modificar"], [{"id": 43, "nombre": "Sistemas"}])
        filtros = json.loads(pedidos[-1][1]["filters"])
        self.assertEqual(filtros, [{"principal": {"operator": "=", "values": ["567"]}},
                                   {"action": {"operator": "=", "values": ["work_packages/update"]}}])
        # si ProyectosTIC no contesta a eso, como si no pudiera: no rompe nada
        with mock.patch.object(core, "proyectos_crear", return_value=[]), \
             mock.patch.object(core, "proyectos_modificar", side_effect=RuntimeError("404")), \
             mock.patch.object(core, "config_valor", return_value=None):
            self.assertEqual(self.api.nueva_tarea_proyectos()["modificar"], [])

    def test_nueva_tarea_opciones_salen_del_formulario(self):
        form = {"_embedded": {
            "payload": {"_links": {"type": {"href": "/api/v3/types/1"}}},
            "schema": {"type": {"_embedded": {"allowedValues": [
                {"id": 1, "name": "Tarea", "color": "#1A67A3", "isMilestone": False},
                {"id": 2, "name": "Hito", "color": "javascript:alert(1)", "isMilestone": True}]}}},
            "validationErrors": {
                "assignee": {"message": "Asignado a no es válido."},
                "customField12": {"_embedded": {"errors": [{"message": "Servicio no puede estar en blanco."}]}}}}}
        with mock.patch.object(core, "_user_id", return_value="5"), \
             mock.patch.object(core, "formulario_tarea", return_value=form) as m_form:
            r = self.api.nueva_tarea_opciones("42", 2)
        # se valida con el usuario de asignado y el tipo pedido; no crea nada
        self.assertEqual(m_form.call_args.args[0]["_links"],
                         {"project": {"href": "/api/v3/projects/42"}, "type": {"href": "/api/v3/types/2"},
                          "assignee": {"href": "/api/v3/users/5"}})
        self.assertEqual(r, {"tipos": [{"id": 1, "nombre": "Tarea", "color": "#1A67A3", "hito": False},
                                       {"id": 2, "nombre": "Hito", "color": "", "hito": True}],
                             "tipo": 1, "asignable": False, "estimable": True,
                             "faltan": ["Servicio no puede estar en blanco."]})
        self.assertFalse(core.opciones_tarea({"_embedded": {"schema": {"estimatedTime": {"writable": False}}}})["estimable"])
        with mock.patch.object(core, "_user_id", return_value="5"), \
             mock.patch.object(core, "formulario_tarea", side_effect=core.TareaRechazada("No te deja.")):
            self.assertEqual(self.api.nueva_tarea_opciones(42), {"error": "No te deja."})

    def test_nueva_tarea_crear(self):
        creada = {"id": 14012, "nombre": "Renovar certificado", "proyecto": "ATE", "padre": "[2026_ATE] Servicio"}
        with mock.patch.object(core, "_user_id", return_value="5"), \
             mock.patch.object(core, "crear_tarea", return_value=creada) as m_crear, \
             mock.patch.object(core, "guardar_config_valores") as m_guardar:
            # sin titulo o sin proyecto: no se llega a ProyectosTIC
            self.assertIn("título", self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "   "})["error"])
            self.assertIn("proyecto", self.api.nueva_tarea_crear({"titulo": "x"})["error"])
            self.assertIn("largo", self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "x" * 256})["error"])
            m_crear.assert_not_called()
            r = self.api.nueva_tarea_crear({"proyecto": "42", "titulo": "  Renovar   certificado ", "tipo": 1,
                                            "padre": 11754, "descripcion": "Caduca el 30.", "asignar": True})
        self.assertEqual(m_crear.call_args.args[0],
                         {"subject": "Renovar certificado", "description": {"format": "markdown", "raw": "Caduca el 30."},
                          "_links": {"project": {"href": "/api/v3/projects/42"}, "type": {"href": "/api/v3/types/1"},
                                     "parent": {"href": "/api/v3/work_packages/11754"},
                                     "assignee": {"href": "/api/v3/users/5"}}})
        self.assertEqual(r["tarea"], creada)
        # queda en el desplegable, y la proxima vez el mismo proyecto
        self.assertEqual(r["tareas"][0]["texto"], "14012 - Renovar certificado")
        m_guardar.assert_called_once_with({"nueva_tarea_proyecto": 42})
        # lo minimo: titulo y proyecto, sin asignar
        with mock.patch.object(core, "crear_tarea", return_value=creada) as m_crear, \
             mock.patch.object(core, "guardar_config_valores"):
            self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Otra"})
        self.assertEqual(m_crear.call_args.args[0],
                         {"subject": "Otra", "_links": {"project": {"href": "/api/v3/projects/42"}}})
        # asignada a otra persona: su numero manda sobre "asignar" y no hace falta saber quien es uno
        with mock.patch.object(core, "_user_id", side_effect=AssertionError("no hace falta")), \
             mock.patch.object(core, "crear_tarea", return_value=creada) as m_crear, \
             mock.patch.object(core, "guardar_config_valores"):
            self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Otra", "asignar": True, "asignado": "9"})
        self.assertEqual(m_crear.call_args.args[0]["_links"]["assignee"], {"href": "/api/v3/users/9"})
        # un "asignado" que no es un numero no cuenta: como si no viniera
        with mock.patch.object(core, "crear_tarea", return_value=creada) as m_crear, \
             mock.patch.object(core, "guardar_config_valores"):
            self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Otra", "asignado": "nadie"})
        self.assertNotIn("assignee", m_crear.call_args.args[0]["_links"])
        # ProyectosTIC la rechaza: su motivo, no una excepcion
        with mock.patch.object(core, "crear_tarea", side_effect=core.TareaRechazada("Tipo no es válido.")):
            self.assertEqual(self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Otra"}),
                             {"error": "Tipo no es válido."})
        # sin respuesta: que no la repita a ciegas
        with mock.patch.object(core, "crear_tarea", side_effect=core.requests.Timeout()):
            self.assertIn("llegó a crearse", self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Otra"})["error"])

    def test_a_quien_se_puede_asignar(self):
        lista = [{"_type": "User", "id": 9, "name": "zoe Ruiz"}, {"_type": "Group", "id": 30, "name": "Area de Sistemas"},
                 {"_type": "User", "id": 5, "name": "Ana Lopez"}, {"_type": "User", "name": "Sin numero"},
                 {"_type": "User", "id": 7}]
        with mock.patch.object(core, "_user_id", return_value="5"), \
             mock.patch.object(core, "_get_todos", return_value=lista) as m_get:
            r = self.api.tarea_asignables("42")
        m_get.assert_called_once_with("/api/v3/projects/42/available_assignees")
        # solo personas (los grupos, fuera), por nombre sin distinguir mayusculas; y quien es uno
        self.assertEqual(r, {"yo": 5, "personas": [{"id": 7, "nombre": "?"}, {"id": 5, "nombre": "Ana Lopez"},
                                                   {"id": 9, "nombre": "zoe Ruiz"}]})
        # si ProyectosTIC no deja ver la lista: vacia, y se dice
        for codigo in (403, 404):
            resp = mock.Mock(status_code=codigo)
            with mock.patch.object(core, "_user_id", return_value="5"), \
                 mock.patch.object(core, "_get_todos", side_effect=core.requests.HTTPError(response=resp)):
                r = self.api.tarea_asignables(42)
            self.assertEqual((r["yo"], r["personas"]), (5, []))
            self.assertIn("no te deja ver", r["error"])
        with mock.patch.object(core, "_user_id", return_value="5"), \
             mock.patch.object(core, "_get_todos", side_effect=core.requests.HTTPError(response=mock.Mock(status_code=500))):
            with self.assertRaises(core.requests.HTTPError):
                self.api.tarea_asignables(42)
        with self.assertRaises(ValueError):
            self.api.tarea_asignables("x")

    def test_nueva_tarea_a_favoritas(self):
        creada = {"id": 14012, "nombre": "Renovar certificado", "proyecto": "ATE", "padre": ""}
        favs = []
        with mock.patch.object(core, "crear_tarea", return_value=creada), \
             mock.patch.object(core, "FAVORITOS", favs), \
             mock.patch.object(core, "guardar_config_valor"), \
             mock.patch.object(core, "guardar_config_valores"):
            r = self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Renovar certificado", "favorita": True})
        self.assertEqual(favs, [{"id": 14012, "nombre": "Renovar certificado"}])
        self.assertTrue(next(t for t in r["tareas"] if t["id"] == 14012)["favorita"])

    def test_creada_la_tarea_un_fallo_local_no_es_un_error(self):
        # config.json bloqueado tras crearla en ProyectosTIC: {ok} con aviso, no
        # un error (el usuario la crearia otra vez), y en el desplegable igual
        creada = {"id": 14012, "nombre": "Renovar certificado", "proyecto": "ATE", "padre": ""}
        favs = [{"id": 5, "nombre": "Fav"}]
        self.api._extras = []
        with mock.patch.object(core, "crear_tarea", return_value=creada), \
             mock.patch.object(core, "FAVORITOS", favs), \
             mock.patch.object(core, "guardar_config_valor", side_effect=OSError("bloqueado")), \
             mock.patch.object(core, "guardar_config_valores", side_effect=OSError("bloqueado")):
            r = self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Renovar certificado", "favorita": True})
            self.assertEqual((r["ok"], r["tarea"]), (True, creada))
            self.assertEqual(r["aviso"], "La tarea se ha creado, pero no se pudo guardar en favoritas.")
            self.assertEqual(favs, [{"id": 5, "nombre": "Fav"}])     # no se queda a medias
            self.assertEqual([(t["id"], t["favorita"]) for t in r["tareas"]], [(14012, False), (5, True)])
            # sin favorita pedida: tampoco error, y sin aviso (recordar el proyecto se calla)
            r = self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Otra"})
            self.assertTrue(r["ok"])
            self.assertNotIn("aviso", r)
            # modificar renombrando una favorita sin poder guardar: {ok} con aviso
            with mock.patch.object(core, "modificar_tarea", return_value={"id": 5, "nombre": "Nuevo"}):
                r = self.api.tarea_modificar({"id": 5, "version": 1, "titulo": "Nuevo"})
            self.assertTrue(r["ok"])
            self.assertEqual(r["aviso"], "El cambio se ha guardado, pero no se pudo poner el nombre nuevo "
                                         "en tus favoritas.")

    def test_por_que_no_se_creo_la_tarea(self):
        uno = '{"_type":"Error","message":"Asunto no puede estar en blanco."}'
        varios = ('{"message":"Multiple field constraints have been violated.","_embedded":{"errors":'
                  '[{"message":"Tipo no es válido."},{"message":"Servicio no puede estar en blanco."}]}}')
        self.assertEqual(core.mensaje_error_tarea(uno, 422), "Asunto no puede estar en blanco.")
        self.assertEqual(core.mensaje_error_tarea(varios, 422), "Tipo no es válido. Servicio no puede estar en blanco.")
        self.assertEqual(core.mensaje_error_tarea("<html>", 422), "ProyectosTIC no ha aceptado la tarea (error 422).")
        self.assertIn("no te deja crear tareas", core.mensaje_error_tarea(uno, 403))
        self.assertIn("no encuentra el proyecto", core.mensaje_error_tarea("", 404))
        # y asi lo dice al crear: 422 con su motivo; 500, error del servidor
        resp = mock.Mock(status_code=422, text=uno)
        with mock.patch.object(core.requests, "post", return_value=resp):
            with self.assertRaises(core.TareaRechazada) as cm:
                core.crear_tarea({"subject": ""})
        self.assertEqual(str(cm.exception), "Asunto no puede estar en blanco.")

    def test_nueva_tarea_con_tiempo_estimado(self):
        creada = {"id": 14012, "nombre": "Incidencia", "proyecto": "ATE", "padre": ""}
        with mock.patch.object(core, "crear_tarea", return_value=creada) as m_crear, \
             mock.patch.object(core, "guardar_config_valores"):
            self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Incidencia", "estimado": "1,5"})
            self.assertEqual(m_crear.call_args.args[0]["estimatedTime"], "PT1H30M")
            self.api.nueva_tarea_crear({"proyecto": 42, "titulo": "Incidencia", "estimado": ""})
            self.assertNotIn("estimatedTime", m_crear.call_args.args[0])
            for malo in ("una hora", 0, -2, 20000, True):
                self.assertIn("estimado", self.api.nueva_tarea_crear(
                    {"proyecto": 42, "titulo": "Incidencia", "estimado": malo})["error"], malo)
        self.assertEqual(m_crear.call_count, 2)

    # ---- plantillas de tarea ----
    def test_plantilla_de_tarea(self):
        p = self.api._plantilla_tarea({
            "nombre": "  Incidencia   de Iris ", "titulo": "Incidencia de Iris con ticket: *", "proyecto": "42",
            "tipo": 3, "padre": {"id": 11754, "nombre": "[2026_ATE] Servicio"}, "estimado": "1",
            "descripcion": "  Abierta por Iris.\n", "asignar": True, "sobra": 1})
        self.assertEqual(p, {"nombre": "Incidencia de Iris", "titulo": "Incidencia de Iris con ticket: *",
                             "proyecto": 42, "tipo": 3, "padre": {"id": 11754, "nombre": "[2026_ATE] Servicio"},
                             "estimado": 1.0, "descripcion": "Abierta por Iris.", "asignar": True, "favorita": False})
        # solo el nombre es obligatorio
        p = self.api._plantilla_tarea({"nombre": "Vacía"})
        self.assertEqual((p["titulo"], p["proyecto"], p["padre"], p["estimado"]), ("", None, None, None))
        for mala, falta in (({"nombre": "  "}, "nombre"), ({"nombre": "x" * 61}, "largo"),
                            ({"nombre": "x", "estimado": "mucho"}, "estimado"), (None, "nombre")):
            with self.assertRaises(ValueError) as cm:
                self.api._plantilla_tarea(mala)
            self.assertIn(falta, str(cm.exception))

    def test_plantillas_de_tarea_guardar_y_borrar(self):
        cfg = {"plantillas_tarea": [{"nombre": "Iris", "titulo": "a"}, {"nombre": "Otra", "titulo": "b"}, {"rota": 1}]}
        with mock.patch.object(core, "config_valor", side_effect=lambda k, d=None: cfg.get(k, d)), \
             mock.patch.object(core, "guardar_config_valores", side_effect=cfg.update) as m_guardar:
            # la del mismo nombre (sin mirar mayusculas) se sustituye; la rota no cuenta
            r = self.api.plantilla_tarea_guardar({"nombre": "iris", "titulo": "c", "estimado": 2})
            self.assertEqual([(p["nombre"], p["titulo"], p["estimado"]) for p in r["plantillas"]],
                             [("iris", "c", 2.0), ("Otra", "b", None)])
            r = self.api.plantilla_tarea_guardar({"nombre": "Nueva"})
            self.assertEqual([p["nombre"] for p in r["plantillas"]], ["iris", "Otra", "Nueva"])
            self.assertEqual(cfg["plantillas_tarea"], r["plantillas"])
            self.assertIn("nombre", self.api.plantilla_tarea_guardar({"titulo": "sin nombre"})["error"])
            r = self.api.plantilla_tarea_borrar(" OTRA ")
            self.assertEqual([p["nombre"] for p in r["plantillas"]], ["iris", "Nueva"])
            self.assertEqual(m_guardar.call_count, 3)
            # con el cupo lleno no se guarda otra, pero si se sustituye una
            cfg["plantillas_tarea"] = [{"nombre": f"P{i}"} for i in range(self.api.MAX_PLANTILLAS_TAREA)]
            self.assertIn("borra alguna", self.api.plantilla_tarea_guardar({"nombre": "Una más"})["error"])
            self.assertEqual(len(self.api.plantilla_tarea_guardar({"nombre": "p3", "titulo": "x"})["plantillas"]),
                             self.api.MAX_PLANTILLAS_TAREA)
        # las plantillas viajan con la lista de proyectos
        with mock.patch.object(core, "_get_todos", return_value=[]), \
             mock.patch.object(core, "config_valor", side_effect=lambda k, d=None: {"plantillas_tarea": [{"nombre": "Iris"}]}.get(k, d)):
            self.assertEqual([p["nombre"] for p in self.api.nueva_tarea_proyectos()["plantillas"]], ["Iris"])

    # ---- modificar una tarea ----
    TAREA_OP = {"id": 7, "subject": "Hija", "lockVersion": 4, "estimatedTime": "PT1H30M",
                "description": {"format": "markdown", "raw": "Lo que hay que hacer."},
                "_links": {"project": {"href": "/api/v3/projects/42", "title": "ATE"},
                           "type": {"href": "/api/v3/types/3", "title": "Fase"},
                           "status": {"href": "/api/v3/statuses/12", "title": "Cerrada"},
                           "priority": {"href": "/api/v3/priorities/8", "title": "Normal"},
                           "assignee": {"href": "/api/v3/users/5", "title": "Otra persona"},
                           "parent": {"href": "/api/v3/work_packages/5", "title": "Madre"},
                           "updateImmediately": {"href": "/api/v3/work_packages/7", "method": "patch"}}}

    def test_tarea_datos_para_modificarla(self):
        form = {"_embedded": {"schema": {"subject": {"writable": True}, "parent": {"writable": False}}}}
        with mock.patch.object(core, "tarea", return_value=self.TAREA_OP), \
             mock.patch.object(core, "formulario_cambio", return_value=form) as m_form:
            r = self.api.tarea_datos("7")
        m_form.assert_called_once_with(7, 4)
        self.assertEqual(r, {
            "id": 7, "titulo": "Hija", "descripcion": "Lo que hay que hacer.", "estimado": 1.5, "version": 4,
            "proyecto": {"id": 42, "nombre": "ATE"}, "tipo": "Fase", "estado": "Cerrada",
            "padre": {"id": 5, "nombre": "Madre"}, "asignado": {"id": 5, "nombre": "Otra persona"}, "editable": True,
            "puede": {"titulo": True, "descripcion": True, "estimado": True, "padre": False, "asignado": True}})
        # sin permiso para modificarla no se pide el formulario; sin padre ni tiempo
        suelta = {"id": 9, "subject": "Suelta", "lockVersion": 0, "estimatedTime": None, "_links": {"parent": {"href": None}}}
        with mock.patch.object(core, "tarea", return_value=suelta), \
             mock.patch.object(core, "formulario_cambio") as m_form:
            r = self.api.tarea_datos(9)
        m_form.assert_not_called()
        self.assertEqual((r["editable"], r["padre"], r["estimado"], r["puede"]["padre"]), (False, None, None, True))
        self.assertIsNone(r["asignado"])
        # el formulario dice si deja cambiar a quien esta asignada
        form = {"_embedded": {"schema": {"assignee": {"writable": False}}}}
        self.assertFalse(core.datos_tarea(self.TAREA_OP, form)["puede"]["asignado"])
        # si el formulario no responde, se da por bueno
        with mock.patch.object(core, "tarea", return_value=self.TAREA_OP), \
             mock.patch.object(core, "formulario_cambio", side_effect=RuntimeError("500")):
            self.assertTrue(self.api.tarea_datos(7)["puede"]["padre"])
        with mock.patch.object(core, "tarea", side_effect=core.TareaRechazada(core.TAREA_NO_ESTA)):
            self.assertIn("no encuentra la tarea", self.api.tarea_datos(7)["error"])
        self.assertIn("Elige", self.api.tarea_datos("x")["error"])
        # la que ProyectosTIC no ensena (403 o 404) se dice asi
        resp = mock.Mock(status_code=404)
        with mock.patch.object(core, "_get", side_effect=core.requests.HTTPError(response=resp)):
            with self.assertRaises(core.TareaRechazada):
                core.tarea(7)

    def test_tarea_modificar_solo_manda_lo_que_cambia(self):
        self.assertEqual(core.cuerpo_cambio(4, {"padre": 12}),
                         {"lockVersion": 4, "_links": {"parent": {"href": "/api/v3/work_packages/12"}}})
        self.assertEqual(core.cuerpo_cambio(4, {"titulo": "Otro", "descripcion": "", "estimado": None, "padre": None}),
                         {"lockVersion": 4, "subject": "Otro", "description": {"format": "markdown", "raw": ""},
                          "estimatedTime": None, "_links": {"parent": {"href": None}}})
        self.assertEqual(core.cuerpo_cambio(4, {"estimado": 0.5}), {"lockVersion": 4, "estimatedTime": "PT30M"})
        # a quien se asigna: sola, con el padre, y a None para dejarla sin asignar
        self.assertEqual(core.cuerpo_cambio(4, {"asignado": 9}),
                         {"lockVersion": 4, "_links": {"assignee": {"href": "/api/v3/users/9"}}})
        self.assertEqual(core.cuerpo_cambio(4, {"padre": 12, "asignado": None}),
                         {"lockVersion": 4, "_links": {"parent": {"href": "/api/v3/work_packages/12"},
                                                       "assignee": {"href": None}}})
        with mock.patch.object(core, "modificar_tarea", return_value={"id": 7, "nombre": "Hija"}) as m_mod:
            self.api.tarea_modificar({"id": 7, "version": 4, "asignado": "9"})
            self.api.tarea_modificar({"id": 7, "version": 4, "asignado": None})
        self.assertEqual([c.args[1] for c in m_mod.call_args_list],
                         [{"lockVersion": 4, "_links": {"assignee": {"href": "/api/v3/users/9"}}},
                          {"lockVersion": 4, "_links": {"assignee": {"href": None}}}])
        hecha = {"id": 7, "nombre": "Otro nombre", "proyecto": "ATE", "padre": "Nueva madre"}
        self.api._extras = [{"id": 7, "nombre": "Hija"}]
        with mock.patch.object(core, "modificar_tarea", return_value=hecha) as m_mod, \
             mock.patch.object(core, "FAVORITOS", [{"id": 7, "nombre": "Hija"}, {"id": 8, "nombre": "Otra"}]), \
             mock.patch.object(core, "guardar_config_valor") as m_guardar:
            r = self.api.tarea_modificar({"id": "7", "version": 4, "titulo": "  Otro   nombre ", "padre": "12"})
            # el nombre nuevo, tambien en el desplegable y en favoritas
            self.assertEqual(core.FAVORITOS, [{"id": 7, "nombre": "Otro nombre"}, {"id": 8, "nombre": "Otra"}])
            m_guardar.assert_called_once_with("favoritos", core.FAVORITOS)
        m_mod.assert_called_once_with(7, {"lockVersion": 4, "subject": "Otro nombre",
                                          "_links": {"parent": {"href": "/api/v3/work_packages/12"}}})
        self.assertEqual((r["ok"], r["tarea"]), (True, hecha))
        self.assertEqual(self.api._extras, [{"id": 7, "nombre": "Otro nombre"}])
        with mock.patch.object(core, "modificar_tarea") as m_mod:
            for d, falta in (({"id": 7, "version": 4}, "nada"), ({"id": 7, "version": 4, "padre": 7}, "sí misma"),
                             ({"id": 7, "version": 4, "titulo": " "}, "título"),
                             ({"id": 7, "version": 4, "estimado": "x"}, "estimado"),
                             ({"id": 7, "titulo": "x"}, "Vuelve a abrir"), ({"version": 4, "titulo": "x"}, "Elige")):
                self.assertIn(falta, self.api.tarea_modificar(d)["error"], d)
        m_mod.assert_not_called()
        with mock.patch.object(core, "modificar_tarea", side_effect=core.requests.Timeout()):
            self.assertIn("llegó a guardarse", self.api.tarea_modificar({"id": 7, "version": 4, "padre": None})["error"])

    def test_por_que_no_se_guardo_el_cambio(self):
        self.assertIn("no te deja modificar", core.mensaje_error_cambio("", 403))
        self.assertIn("no encuentra la tarea", core.mensaje_error_cambio("", 404))
        self.assertIn("mientras tanto", core.mensaje_error_cambio("", 409))
        self.assertEqual(core.mensaje_error_cambio('{"message":"Padre no es válido."}', 422), "Padre no es válido.")
        self.assertEqual(core.mensaje_error_cambio("<html>", 422), "ProyectosTIC no ha aceptado el cambio (error 422).")
        # modificar es un PATCH a la tarea; si alguien la cambio antes (409), se dice
        resp = mock.Mock(status_code=409, text="{}")
        with mock.patch.object(core.requests, "patch", return_value=resp) as m_patch:
            with self.assertRaises(core.TareaRechazada) as cm:
                core.modificar_tarea(7, {"lockVersion": 4, "subject": "x"})
        self.assertIn("mientras tanto", str(cm.exception))
        self.assertTrue(m_patch.call_args.args[0].endswith("/api/v3/work_packages/7"))
        self.assertEqual(m_patch.call_args.kwargs["json"], {"lockVersion": 4, "subject": "x"})

    # ---- duplicar una tarea con su arbol ----
    def test_duplicar_plan_trae_el_arbol_entero(self):
        self.assertEqual(core.nodo_plan(self.TAREA_OP, {12}),
                         {"id": 7, "nombre": "Hija", "padre_id": 5, "tipo": {"id": 3, "nombre": "Fase"},
                          "cerrada": True, "estimado": 1.5})
        n = core.nodo_plan({"id": 5, "subject": "Madre"}, {12})
        self.assertEqual((n["padre_id"], n["cerrada"], n["estimado"]), (None, False, None))
        self.assertEqual(core.filtro_hijas([5, 7]), '[{"parent":{"operator":"=","values":["5","7"]}}]')
        # nivel a nivel: las hijas de la raiz, luego las de esas; las repetidas no cuentan dos veces
        niveles = {"5": [{"id": 6, "subject": "A"}, {"id": 7, "subject": "B"}],
                   "6,7": [{"id": 8, "subject": "C"}, {"id": 6, "subject": "A"}], "8": []}

        def todos(ruta, params=None):
            if ruta == "/api/v3/statuses":
                return [{"id": 12, "isClosed": True}, {"id": 1, "isClosed": False}]
            self.assertEqual(ruta, "/api/v3/work_packages")
            return niveles[",".join(core.json.loads(params["filters"])[0]["parent"]["values"])]

        with mock.patch.object(core, "_get_todos", side_effect=todos):
            self.assertEqual([w["id"] for w in core.descendientes(5, 10)], [6, 7, 8])
            self.assertIsNone(core.descendientes(5, 2))          # mas de las que caben
            self.assertEqual(core.estados_cerrados(), {12})
            raiz = {"id": 5, "subject": "Madre", "_links": {"project": {"href": "/api/v3/projects/42", "title": "ATE"}}}
            with mock.patch.object(core, "tarea", return_value=raiz):
                r = self.api.duplicar_plan("5")
                self.assertEqual((r["raiz"], r["proyecto"]), (5, {"id": 42, "nombre": "ATE"}))
                self.assertEqual([t["id"] for t in r["tareas"]], [5, 6, 7, 8])
                with mock.patch.object(self.api, "MAX_DUPLICAR", 3):
                    self.assertIn("demasiadas", self.api.duplicar_plan(5)["error"])
        with mock.patch.object(core, "tarea", side_effect=core.TareaRechazada(core.TAREA_NO_ESTA)):
            self.assertIn("no encuentra la tarea", self.api.duplicar_plan(5)["error"])
        self.assertIn("Elige", self.api.duplicar_plan(None)["error"])

    def test_un_arbol_demasiado_hondo_no_se_duplica_cortado(self):
        # una cadena: de la tarea n cuelga la n+1, hasta la 'fondo'
        def cadena(fondo):
            def todos(ruta, params=None):
                if ruta == "/api/v3/statuses":
                    return []
                padre = int(core.json.loads(params["filters"])[0]["parent"]["values"][0])
                return [{"id": padre + 1, "subject": "x"}] if padre < fondo else []
            return todos

        # justo MAX_NIVELES niveles bajo la 0: entero, sin error
        with mock.patch.object(core, "_get_todos", side_effect=cadena(core.MAX_NIVELES)):
            self.assertEqual(len(core.descendientes(0, 100)), core.MAX_NIVELES)
        # uno mas: la ultima no se veria, asi que no se da por completo
        with mock.patch.object(core, "_get_todos", side_effect=cadena(core.MAX_NIVELES + 1)):
            with self.assertRaises(core.ArbolDemasiadoHondo):
                core.descendientes(0, 100)
        # y Duplicar lo dice en vez de ofrecer un arbol cortado
        with mock.patch.object(core, "_get_todos", side_effect=cadena(core.MAX_NIVELES + 2)), \
             mock.patch.object(core, "tarea", return_value={"id": 1, "subject": "Raiz"}):
            self.assertIn("niveles", self.api.duplicar_plan(1)["error"])

    def test_duplicar_una_copia_lo_justo(self):
        # descripcion, prioridad y tiempo estimado; ni asignado ni estado
        self.assertEqual(core.cuerpo_copia(self.TAREA_OP, 50, "Hija (copia)", 3, 900, True),
                         {"subject": "Hija (copia)", "estimatedTime": "PT1H30M",
                          "description": {"format": "markdown", "raw": "Lo que hay que hacer."},
                          "_links": {"project": {"href": "/api/v3/projects/50"}, "type": {"href": "/api/v3/types/3"},
                                     "parent": {"href": "/api/v3/work_packages/900"},
                                     "priority": {"href": "/api/v3/priorities/8"}}})
        c = core.cuerpo_copia(self.TAREA_OP, 50, "Hija")
        self.assertNotIn("estimatedTime", c)
        self.assertEqual(set(c["_links"]), {"project", "priority"})
        copia = {"id": 901, "nombre": "Hija (copia)", "proyecto": "Destino", "padre": "Madre (copia)"}
        with mock.patch.object(core, "tarea", return_value=self.TAREA_OP) as m_tarea, \
             mock.patch.object(core, "crear_tarea", return_value=copia) as m_crear:
            r = self.api.duplicar_una({"origen": "7", "proyecto": 50, "padre": 900, "titulo": " Hija  (copia) ",
                                       "tipo": 3, "estimado": True})
            self.assertEqual(r, {"ok": True, "tarea": copia})
            m_tarea.assert_called_once_with(7)
            # sin avisos por correo: serian uno por tarea
            self.assertEqual(m_crear.call_args.kwargs, {"avisar": False})
            self.assertEqual(m_crear.call_args.args[0]["subject"], "Hija (copia)")
            self.assertEqual(m_crear.call_args.args[0]["_links"]["parent"], {"href": "/api/v3/work_packages/900"})
            for d, falta in (({"proyecto": 50, "titulo": "x"}, "origen"), ({"origen": 7, "titulo": "x"}, "destino"),
                             ({"origen": 7, "proyecto": 50, "titulo": " "}, "título")):
                self.assertIn(falta, self.api.duplicar_una(d)["error"], d)
            self.assertEqual(m_crear.call_count, 1)
        with mock.patch.object(core, "tarea", return_value=self.TAREA_OP), \
             mock.patch.object(core, "crear_tarea", side_effect=core.TareaRechazada("Tipo no es válido.")):
            self.assertEqual(self.api.duplicar_una({"origen": 7, "proyecto": 50, "titulo": "x"}), {"error": "Tipo no es válido."})
        with mock.patch.object(core, "tarea", return_value=self.TAREA_OP), \
             mock.patch.object(core, "crear_tarea", side_effect=core.requests.ConnectionError()):
            self.assertIn("llegó a crearse", self.api.duplicar_una({"origen": 7, "proyecto": 50, "titulo": "x"})["error"])
        # al crear sin avisos se pide notify=false
        resp = mock.Mock(status_code=201)
        resp.json.return_value = {"id": 901, "subject": "x"}
        with mock.patch.object(core.requests, "post", return_value=resp) as m_post:
            core.crear_tarea({"subject": "x"}, avisar=False)
            core.crear_tarea({"subject": "x"})
        self.assertEqual([c.args[0].rsplit("/", 1)[1] for c in m_post.call_args_list],
                         ["work_packages?notify=false", "work_packages"])

    def test_abrir_tarea_solo_en_proyectostic(self):
        with mock.patch.object(web.webbrowser, "open") as m_open, \
             mock.patch.object(core, "BASE_URL", "https://proyectostic.ugr.es/"):
            self.api.abrir_tarea("14012")
            self.api.abrir_alta_tarea(42, 1)
            for malo in ("../../otra", "0", None):
                with self.assertRaises(ValueError):
                    self.api.abrir_tarea(malo)
        self.assertEqual([c.args[0] for c in m_open.call_args_list],
                         ["https://proyectostic.ugr.es/work_packages/14012",
                          "https://proyectostic.ugr.es/projects/42/work_packages/new?type=1"])
        with mock.patch.object(web.webbrowser, "open") as m_open, \
             mock.patch.object(core, "BASE_URL", "file:///c:/x"):
            with self.assertRaises(ValueError):
                self.api.abrir_tarea(1)
        m_open.assert_not_called()

    def test_abrir_github_solo_el_repo(self):
        with mock.patch.object(web.webbrowser, "open") as m_open:
            self.api.abrir_github("releases")
            self.api.abrir_github("../../otra-cosa")
        m_open.assert_called_once_with(f"https://github.com/{core.GITHUB_REPO}/releases")


class TestAsistente(unittest.TestCase):
    """Asistente de configuracion web (Api.cfg_*): mismas reglas que configurar_gui."""

    def setUp(self):
        self.api = web.Api()
        self.dir = tempfile.mkdtemp(prefix="fichacsirc_cfg_")
        self.ruta = os.path.join(self.dir, "config.json")
        with open(self.ruta, "w", encoding="utf-8") as f:
            f.write('{"base_url": "https://op.test", "api_key": "guardada", '
                    '"jornada_invierno": 6.5, "desayuno": 0.5, "favoritos": [], '
                    '"no_laborables": {"2026-12-08": "festivo"}}')
        p = mock.patch.object(web.ccore, "CONFIG_PATH", self.ruta)
        p.start()
        self.addCleanup(p.stop)

    def _datos(self, **cambios):
        d = {"url": "https://op.test/", "key": "", "jornada": "7", "desayuno_si": True,
             "desayuno": "0,5", "verano_si": True, "verano": "5", "verano_inicio": "16/06",
             "verano_fin": "15/09", "actividad": "soporte",
             "favoritos": [{"id": 5, "nombre": "Tarea 5"}]}
        d.update(cambios)
        return d

    def test_cargar_no_manda_la_api_key(self):
        c = self.api.cfg_cargar()
        self.assertEqual(c["ruta_config"], self.dir)      # se dice donde se guarda (todo es local)
        self.assertNotIn("guardada", str(c))
        self.assertTrue(c["hay_key"])
        self.assertEqual((c["jornada"], c["desayuno"]), ("7", "0,5"))   # oficial = 6,5 + 0,5

    def test_validar_jornada(self):
        v = self.api.cfg_validar_jornada
        self.assertIn("fichas 6,5 h", v(self._datos())["texto"])
        self.assertIn("error", v(self._datos(jornada="0")))
        self.assertIn("error", v(self._datos(desayuno="7")))
        self.assertIn("error", v(self._datos(verano_inicio="32/13")))
        self.assertNotIn("error", v(self._datos(verano_si=False, verano_inicio="x")))

    def test_guardar_fusiona_conserva_la_key_y_recarga(self):
        with mock.patch.object(web, "_cargar_motor", return_value=True) as m_motor:
            self.assertEqual(self.api.cfg_guardar(self._datos()), {"ok": True})
        m_motor.assert_called_once()
        import json
        with open(self.ruta, encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["api_key"], "guardada")                    # campo vacio
        self.assertEqual(cfg["base_url"], "https://op.test")            # sin barra final
        self.assertEqual((cfg["jornada_invierno"], cfg["desayuno"], cfg["horas_dia_permiso"]),
                         (6.5, 0.5, 7))
        self.assertEqual(cfg["verano_inicio"], [6, 16])
        self.assertEqual(cfg["no_laborables"], {"2026-12-08": "festivo"})   # no se pierde
        self.assertEqual(cfg["favoritos"], [{"id": 5, "nombre": "Tarea 5"}])

    def test_guardar_con_jornada_mala_no_escribe(self):
        with open(self.ruta, encoding="utf-8") as f:
            antes = f.read()
        self.assertIn("error", self.api.cfg_guardar(self._datos(jornada="99")))
        with open(self.ruta, encoding="utf-8") as f:
            self.assertEqual(f.read(), antes)

    def test_probar_usa_la_key_guardada_si_no_se_escribe(self):
        with mock.patch.object(web.ccore, "_api_get", return_value={"name": "Ana"}) as m_get:
            self.assertEqual(self.api.cfg_probar("https://op.test/", ""), {"nombre": "Ana"})
        m_get.assert_called_once_with("https://op.test", "guardada", "/api/v3/users/me")

    def test_la_key_guardada_solo_va_a_su_servidor_y_por_https(self):
        """Como la 4.x: con otra URL la key guardada no se manda, y nunca por http."""
        with mock.patch.object(web.ccore, "_api_get", return_value={"name": "Ana"}) as m_get, \
             mock.patch.object(web.ccore, "_api_get_todos", return_value=[]) as m_todos:
            self.assertIn("cambiado la URL", self.api.cfg_probar("https://malo.example", "")["error"])
            self.assertIn("cambiado la URL", self.api.cfg_proyectos("https://malo.example", "")["error"])
            self.assertIn("cambiado la URL", self.api.cfg_tareas("https://malo.example", "", 3)["error"])
            self.assertIn("https://", self.api.cfg_probar("http://op.test", "")["error"])
            self.assertIn("https://", self.api.cfg_probar("http://op.test", "OTRA")["error"])
            self.assertIn("https://", self.api.cfg_tareas("http://localhost.malo.example", "OTRA", 3)["error"])
            m_get.assert_not_called()
            m_todos.assert_not_called()
            # la key escrita, a la URL escrita; mayusculas y barra final dan igual
            self.assertEqual(self.api.cfg_probar("https://malo.example", "OTRA"), {"nombre": "Ana"})
            m_get.assert_called_with("https://malo.example", "OTRA", "/api/v3/users/me")
            self.api.cfg_proyectos("HTTPS://OP.TEST/", "")
            m_todos.assert_called_with("HTTPS://OP.TEST", "guardada", "/api/v3/projects")
            self.api.cfg_tareas("http://localhost:8080", "LOCAL", 3)
            m_todos.assert_called_with("http://localhost:8080", "LOCAL", "/api/v3/projects/3/work_packages")
        with open(self.ruta, encoding="utf-8") as f:
            antes = f.read()
        self.assertIn("cambiado la URL", self.api.cfg_guardar(self._datos(url="https://malo.example"))["error"])
        self.assertIn("https://", self.api.cfg_guardar(self._datos(url="http://op.test", key="K"))["error"])
        with open(self.ruta, encoding="utf-8") as f:
            self.assertEqual(f.read(), antes)

    def test_motivos_de_conexion(self):
        self.assertIn("401", web._motivo_conexion(RuntimeError("401 Client Error")))
        self.assertIn("red", web._motivo_conexion(RuntimeError("Max retries exceeded")))


class TestPin(unittest.TestCase):
    """PIN de acceso: bloqueo de pantalla con hash, espera tras fallos y
    "lo he olvidado" = configuracion borrada."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fichacsirc_pin_")
        self.ruta = os.path.join(self.dir, "config.json")
        with open(self.ruta, "w", encoding="utf-8") as f:
            f.write('{"base_url": "https://op.test", "api_key": "k"}')
        p = mock.patch.object(web.ccore, "CONFIG_PATH", self.ruta)
        p.start()
        self.addCleanup(p.stop)
        self.api = web.Api()

    def _cfg(self):
        import json
        with open(self.ruta, encoding="utf-8") as f:
            return json.load(f)

    def test_activar_guarda_solo_el_hash_y_bloquea_al_abrir(self):
        e = self.api.pin_estado()
        self.assertEqual((e["activo"], e["desbloqueada"], e["auto_min"]), (False, True, 15))
        self.assertIn("error", self.api.pin_fijar("12a4", "12a4"))
        self.assertIn("error", self.api.pin_fijar("1234", "1235"))
        self.assertEqual(self.api.pin_fijar("1234", "1234"), {"ok": True})
        self.assertNotIn("1234", str(self._cfg()))
        nueva = web.Api()                      # proximo arranque
        e = nueva.pin_estado()
        self.assertEqual((e["activo"], e["desbloqueada"]), (True, False))
        # bloqueo por inactividad: configurable y vuelve a pedirlo
        self.assertIn("error", self.api.pin_auto(7))
        self.assertEqual(self.api.pin_auto(30), {"ok": True})
        self.assertEqual(self.api.pin_estado()["auto_min"], 30)
        self.assertEqual(self.api.pin_bloquear(), {"bloqueada": True})
        with self.assertRaises(PermissionError):
            self.api.inicio()
        with self.assertRaises(PermissionError):
            nueva.inicio()
        with self.assertRaises(PermissionError):
            nueva.cfg_cargar()                 # "FichaCSIRC - Configurar" tampoco entra
        self.assertEqual(nueva.pin_comprobar("1234"), {"ok": True})
        self.assertTrue(nueva.pin_estado()["desbloqueada"])

    def test_config_bloqueada_un_instante_no_quita_el_pin(self):
        """Si config.json no se puede abrir justo entonces (otra escritura, el
        antivirus), cuenta como que HAY PIN: antes la app nacia desbloqueada,
        no se bloqueaba y aceptaba cualquier PIN."""
        self.api.pin_fijar("1234", "1234")
        abrir = open

        def bloqueado(ruta, *a, **k):
            if os.path.abspath(str(ruta)) == os.path.abspath(self.ruta):
                raise PermissionError(13, "en uso")
            return abrir(ruta, *a, **k)
        with mock.patch("builtins.open", bloqueado), mock.patch.object(web.ccore.time, "sleep"):
            nueva = web.Api()
            self.assertFalse(nueva.pin_estado()["desbloqueada"])
            self.assertEqual(self.api.pin_bloquear(), {"bloqueada": True})
            self.assertIn("error", nueva.pin_comprobar("0000"))
            self.assertFalse(nueva.pin_estado()["desbloqueada"])
        self.assertEqual(nueva.pin_comprobar("1234"), {"ok": True})
        # un fichero roto de verdad no deja la app sin poder abrirse
        with open(self.ruta, "w", encoding="utf-8") as f:
            f.write("{roto")
        with mock.patch.object(web.ccore.time, "sleep"):
            self.assertIsNone(web._pin_guardado())

    def test_config_bloqueada_un_instante_no_dice_pin_incorrecto(self):
        """Con config.json ocupado justo al leerlo: cambiar o quitar el PIN no
        responde "PIN incorrecto" (era el bueno) y el asistente no descarta en
        silencio el PIN que se le pide."""
        self.api.pin_fijar("1234", "1234")
        self.api._desbloqueada = True
        d = {"url": "https://op.test", "key": "", "jornada": "7", "desayuno_si": False,
             "verano_si": False, "actividad": "soporte", "favoritos": [],
             "pin_si": True, "pin": "2468", "pin2": "2468"}
        with mock.patch.object(web, "_pin_guardado", return_value=web.PIN_ILEGIBLE):
            for r in (self.api.pin_fijar("5678", "5678", "1234"), self.api.pin_quitar("1234"),
                      self.api.cfg_guardar(d)):
                self.assertIn("No se pudo leer la configuración", r["error"])
                self.assertNotIn("incorrecto", r["error"])
        self.assertEqual(web.Api().pin_comprobar("1234"), {"ok": True})   # sin tocar

    def test_cambiar_y_quitar_piden_el_actual(self):
        self.api.pin_fijar("1234", "1234")
        self.assertIn("error", self.api.pin_fijar("5678", "5678", "0000"))
        self.assertEqual(self.api.pin_fijar("5678", "5678", "1234"), {"ok": True})
        self.assertIn("error", self.api.pin_quitar("1234"))
        self.assertEqual(self.api.pin_quitar("5678"), {"ok": True})
        self.assertNotIn("pin", self._cfg())

    def test_espera_tras_varios_fallos_aunque_se_reinicie(self):
        self.api.pin_fijar("1234", "1234")
        for _ in range(web.PIN_FALLOS_LIBRES):
            self.assertEqual(web.Api().pin_comprobar("0000"), {"error": "PIN incorrecto."})
        r = web.Api().pin_comprobar("0000")
        self.assertEqual(r["espera"], 5)
        r = web.Api().pin_comprobar("1234")    # aun acertando, hay que esperar
        self.assertIn("espera", r)
        self.assertFalse(r.get("ok"))

    def test_sugerir_pin_y_no_mostrar_mas_30_dias(self):
        guardado = {}
        with mock.patch.object(core, "config_valor", lambda k, d=None: guardado.get(k, d)), \
             mock.patch.object(core, "guardar_config_valor",
                               lambda k, v: guardado.__setitem__(k, v)):
            self.assertTrue(self.api._sugerir_pin())
            self.api.pin_no_sugerir()
            self.assertFalse(self.api._sugerir_pin())
            hasta = dt.date.fromisoformat(guardado["pin_sugerencia_hasta"])
            self.assertEqual((hasta - dt.date.today()).days, web.PIN_SUGERENCIA_DIAS)
            guardado["pin_sugerencia_hasta"] = (dt.date.today()).isoformat()
            self.assertTrue(self.api._sugerir_pin())          # pasados los 30 dias, vuelve
            self.api.pin_fijar("1234", "1234")
            self.assertFalse(self.api._sugerir_pin())         # con PIN, nunca

    def test_olvidado_borra_la_configuracion(self):
        self.api.pin_fijar("1234", "1234")
        nueva = web.Api()
        with mock.patch("recordatorio.recordatorios_soportados", return_value=False):
            self.assertEqual(nueva.pin_olvidado(), {"ok": True})
        self.assertFalse(os.path.exists(self.ruta))
        self.assertTrue(nueva.pin_estado()["desbloqueada"])
        self.assertTrue(nueva.cfg_cargar()["primera_vez"])

    def test_asistente_puede_activar_el_pin(self):
        d = {"url": "https://op.test", "key": "", "jornada": "7", "desayuno_si": False,
             "verano_si": False, "actividad": "soporte", "favoritos": [],
             "pin_si": True, "pin": "2468", "pin2": "2460"}
        self.assertIn("error", self.api.cfg_guardar(d))
        d["pin2"] = "2468"
        with mock.patch.object(web, "_cargar_motor", return_value=True):
            self.assertEqual(self.api.cfg_guardar(d), {"ok": True})
        self.assertFalse(web.Api().pin_estado()["desbloqueada"])
        self.assertEqual(web.Api().pin_comprobar("2468"), {"ok": True})


class TestArranque(unittest.TestCase):
    """main() de verdad, con pywebview simulado: lo que pasa al abrir la app.
    La 3.1.0 se cerraba en una instalacion nueva (sin config.json) antes de
    abrir el asistente porque importaba la bandeja, que importa el motor."""

    def _main(self, argv, con_motor):
        webview = mock.MagicMock()
        argv_antes = sys.argv
        sys.argv = ["FichaCSIRC.exe"] + argv
        try:
            with mock.patch.dict(sys.modules, {"webview": webview}), \
                 mock.patch.object(web, "core", core if con_motor else None), \
                 mock.patch.object(web, "EXPERIMENTO", False), \
                 mock.patch("recordatorio.reparar_recordatorio"), \
                 mock.patch("instancia.avisar_a_la_abierta", return_value=False), \
                 mock.patch("instancia.escuchar") as escuchar:
                web.main()
            self.escuchar = escuchar
        finally:
            sys.argv = argv_antes
        return webview

    def test_ya_abierta_no_arranca_otra(self):
        """Con una abierta (p. ej. escondida en la bandeja), el acceso del
        escritorio le pide que se muestre y no arranca otra copia."""
        webview = mock.MagicMock()
        argv_antes = sys.argv
        sys.argv = ["FichaCSIRC.exe"]
        try:
            with mock.patch.dict(sys.modules, {"webview": webview}), \
                 mock.patch.object(web, "core", core), \
                 mock.patch.object(web, "EXPERIMENTO", False), \
                 mock.patch("recordatorio.reparar_recordatorio"), \
                 mock.patch("instancia.avisar_a_la_abierta", return_value=True) as avisar:
                web.main()
        finally:
            sys.argv = argv_antes
        avisar.assert_called_once()
        webview.create_window.assert_not_called()

    def test_sin_motor_tambien_avisa_a_la_abierta(self):
        """Si el motor no carga (config.json ocupado un instante...), con otra
        abierta no se arranca un asistente que escuche y pise instancia.json."""
        webview = mock.MagicMock()
        argv_antes = sys.argv
        sys.argv = ["FichaCSIRC.exe"]
        try:
            with mock.patch.dict(sys.modules, {"webview": webview}), \
                 mock.patch.object(web, "core", None), \
                 mock.patch.object(web, "EXPERIMENTO", False), \
                 mock.patch("instancia.avisar_a_la_abierta", return_value=True) as avisar, \
                 mock.patch("instancia.escuchar") as escuchar:
                web.main()
        finally:
            sys.argv = argv_antes
        avisar.assert_called_once()
        webview.create_window.assert_not_called()
        escuchar.assert_not_called()

    def test_la_abierta_se_muestra(self):
        api = web.Api()
        api._ventana = mock.MagicMock()
        api._bandeja = mock.MagicMock()
        api._otra_copia(["--por-completar"])
        api._bandeja.mostrar.assert_called_once()
        # solo si la pagina es la app (en el asistente no existe: ReferenceError)
        api._ventana.evaluate_js.assert_called_once_with(web.JS_POR_COMPLETAR)
        self.assertIn('typeof entrarPendientes === "function"', web.JS_POR_COMPLETAR)

    def test_configurar_con_una_abierta_lo_abre_en_ella(self):
        """El acceso "FichaCSIRC - Configurar" con la app ya abierta: no arranca
        una segunda copia (la vieja seguia con la configuracion de antes y
        pisaba favoritas y festivos); la abierta abre el asistente."""
        webview = mock.MagicMock()
        argv_antes = sys.argv
        sys.argv = ["FichaCSIRC.exe", "--configurar"]
        try:
            with mock.patch.dict(sys.modules, {"webview": webview}), \
                 mock.patch.object(web, "core", core), \
                 mock.patch.object(web, "EXPERIMENTO", False), \
                 mock.patch("recordatorio.reparar_recordatorio"), \
                 mock.patch("instancia.avisar_a_la_abierta", return_value=True) as avisar:
                web.main()
        finally:
            sys.argv = argv_antes
        self.assertIn("--configurar", avisar.call_args[0][1])
        webview.create_window.assert_not_called()
        api = web.Api()
        api._ventana = mock.MagicMock()
        api._otra_copia(["--configurar"])
        api._ventana.show.assert_called_once()
        # no navega a ciegas: la app pregunta si hay algo a medias, y en el
        # asistente (sin esa funcion) no se recarga lo ya escrito
        api._ventana.evaluate_js.assert_called_once_with(web.JS_ABRIR_CONFIGURAR)
        self.assertNotIn("location.href", web.JS_ABRIR_CONFIGURAR)
        self.assertIn('typeof abrirConfigurarDesdeFuera === "function"', web.JS_ABRIR_CONFIGURAR)
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, "web", "app.js"), encoding="utf-8") as f:
            self.assertIn("async function abrirConfigurarDesdeFuera(", f.read())
        with open(os.path.join(raiz, "web", "configurar.js"), encoding="utf-8") as f:
            self.assertNotIn("function abrirConfigurarDesdeFuera(", f.read())

    def test_configurar_sin_otra_abierta_escucha(self):
        # la del asistente pasa a ser la app al guardar: tambien escucha
        webview = self._main(["--configurar"], con_motor=True)
        args, _kwargs = webview.create_window.call_args
        self.assertTrue(args[1].endswith("configurar.html"), args)
        self.escuchar.assert_called_once()

    def test_instalacion_nueva_abre_el_asistente(self):
        # Como en un equipo recien instalado: importar bandeja (que importa el
        # motor) acaba en sys.exit porque no hay config.json.
        class SinConfig:
            intentos = 0

            def find_spec(self, nombre, *_a, **_k):
                if nombre == "bandeja":
                    SinConfig.intentos += 1
                    raise SystemExit("No encuentro 'config.json'")
                return None
        trampa = SinConfig()
        guardado = sys.modules.pop("bandeja", None)
        sys.meta_path.insert(0, trampa)
        try:
            webview = self._main([], con_motor=False)
        finally:
            sys.meta_path.remove(trampa)
            if guardado is not None:
                sys.modules["bandeja"] = guardado
        args, kwargs = webview.create_window.call_args
        self.assertTrue(args[1].endswith("configurar.html"), args)
        self.assertFalse(kwargs["hidden"])
        webview.start.assert_called_once()
        self.assertEqual(SinConfig.intentos, 0)   # ni siquiera intenta la bandeja

    def test_con_configuracion_abre_la_app(self):
        with mock.patch("bandeja.activa", return_value=False):
            webview = self._main([], con_motor=True)
        args, _kwargs = webview.create_window.call_args
        self.assertTrue(args[1].endswith("index.html"), args)
        webview.start.assert_called_once()
        self.escuchar.assert_called_once()           # pasa a ser la que escucha

    def test_bandeja_rota_no_tumba_la_app(self):
        with mock.patch("bandeja.activa", side_effect=SystemExit("pystray")):
            webview = self._main(["--minimizado"], con_motor=True)
        _args, kwargs = webview.create_window.call_args
        self.assertFalse(kwargs["hidden"])     # sin bandeja, nunca escondida
        webview.start.assert_called_once()


class TestInstalador(unittest.TestCase):
    def test_instalador_sale_enseguida(self):
        """InitializeSetup no espera ni cierra la app antes de ensenar su
        ventana (5-8 s de pantalla vacia al actualizar hasta la 3.1.2); la app
        se cierra en PrepareToInstall, al pulsar Instalar."""
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, "instalador.iss"), encoding="utf-8") as f:
            iss = f.read()
        ini = iss.split("function InitializeSetup", 1)[1].split("\nend;", 1)[0]
        sin_comentarios = re.sub(r"\{[^}]*\}", "", ini)
        self.assertNotIn("Sleep", sin_comentarios)
        self.assertNotIn("CerrarProcesos", sin_comentarios)
        prep = iss.split("function PrepareToInstall", 1)[1].split("\nend;", 1)[0]
        self.assertIn("CerrarProcesos", prep)

    def test_windows_la_app_no_se_cierra_sola_al_actualizar(self):
        api = web.Api()
        api._actualizacion = ("9.9.9", "https://github.com/x/y/releases", "https://x/inst.exe")
        with mock.patch.object(core, "descargar_archivo", side_effect=lambda u, r: r), \
             mock.patch.object(web.subprocess, "Popen") as m_popen, \
             mock.patch.object(web.threading, "Timer") as m_timer, \
             mock.patch.object(web.sys, "platform", "win32"), \
             mock.patch.object(web, "EXPERIMENTO", False):
            r = api.instalar_actualizacion()
        self.assertEqual(r, {"ok": True, "mac": False})
        m_popen.assert_called_once()
        m_timer.assert_not_called()                  # la cierra el instalador, no ella

    def test_instalador_no_mata_su_arbol(self):
        """Cuando la app lanza el instalador (Actualizar), el instalador es su
        hijo: un taskkill /T sobre FichaCSIRC.exe lo mataba a el tambien y la
        actualizacion no aparecia nunca (3.0.0 a 3.1.1)."""
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, "instalador.iss"), encoding="utf-8") as f:
            codigo = [ln for ln in f if "taskkill" in ln.lower() and not ln.strip().startswith("{")]
        self.assertTrue(codigo, "el instalador ya no cierra la app con taskkill?")
        for ln in codigo:
            self.assertNotRegex(ln, r"/T\b", ln)


class TestExperimento(unittest.TestCase):
    """Con EXPERIMENTO = True no se toca nada de la app de produccion."""

    def setUp(self):
        self.api = web.Api()

    def test_no_instala_actualizaciones(self):
        self.api._actualizacion = ("9.9", "https://github.com/x/y/releases", "https://x/inst.exe")
        with mock.patch.object(web, "EXPERIMENTO", True), \
             mock.patch.object(core, "descargar_archivo") as m_bajar:
            self.assertIn("error", self.api.instalar_actualizacion())
        m_bajar.assert_not_called()

    def test_comprobar_si_dice_que_hay_version_pero_no_deja_instalar(self):
        with mock.patch.object(web, "EXPERIMENTO", True), \
             mock.patch.object(core, "buscar_actualizacion",
                               return_value=("9.9", "https://github.com/x/y", "https://x/i.exe")):
            r = self.api.comprobar_actualizacion(True)
        self.assertEqual((r["version"], r["puede_instalar"]), ("9.9", False))
        with mock.patch.object(core, "buscar_actualizacion",
                               side_effect=core.ComprobacionFallida("límite de GitHub")):
            self.assertEqual(self.api.comprobar_actualizacion(True), {"error": "límite de GitHub"})
        with mock.patch.object(core, "buscar_actualizacion", return_value=None):
            self.assertTrue(self.api.comprobar_actualizacion(False)["al_dia"])

    def test_no_programa_el_aviso_ni_avisa_de_aplicaciones(self):
        import recordatorio
        with mock.patch.object(web, "EXPERIMENTO", True), \
             mock.patch.object(recordatorio, "activar_recordatorio") as m_act, \
             mock.patch.object(recordatorio, "desactivar_recordatorio") as m_des, \
             mock.patch.object(core, "fuera_de_aplicaciones", return_value="otra"):
            self.assertIn("error", self.api.recordatorio_activar("16:00"))
            self.assertIn("error", self.api.recordatorio_desactivar())
            self.assertEqual(self.api.aviso_aplicaciones(), "")
        m_act.assert_not_called()
        m_des.assert_not_called()

    def test_en_produccion_si(self):
        import recordatorio
        with mock.patch.object(web, "EXPERIMENTO", False), \
             mock.patch.object(recordatorio, "activar_recordatorio") as m_act:
            self.assertIn("error", self.api.recordatorio_activar("25:99"))
            self.assertEqual(self.api.recordatorio_activar("16:30"), {"ok": True, "hora": "16:30"})
        m_act.assert_called_once_with("16:30")

    def test_pagina_de_actualizacion_solo_github(self):
        with mock.patch.object(web.webbrowser, "open") as m_open:
            self.api._actualizacion = ("9.9", "https://malo.example/x", "")
            self.api.abrir_pagina_actualizacion()
            m_open.assert_not_called()
            self.api._actualizacion = ("9.9", "https://github.com/x/y/releases/tag/v9.9", "")
            self.api.abrir_pagina_actualizacion()
        m_open.assert_called_once()


class TestConfigExperimento(unittest.TestCase):
    def test_copia_la_real_una_vez_y_no_la_pisa(self):
        tmp = tempfile.mkdtemp(prefix="fichacsirc_web_")
        real = os.path.join(tmp, "FichaCSIRC")
        os.makedirs(real)
        with open(os.path.join(real, "config.json"), "w", encoding="utf-8") as f:
            f.write('{"api_key": "real"}')
        carpetas = lambda nombre: os.path.join(tmp, nombre)
        entorno = {k: v for k, v in os.environ.items() if k != "FICHACSIRC_CONFIG"}
        with mock.patch.dict(os.environ, entorno, clear=True), \
             mock.patch.object(web, "_carpeta_config", carpetas):
            ruta = web.preparar_config_experimento()
            self.assertEqual(ruta, os.path.join(tmp, "FichaCSIRC-experimento", "config.json"))
            self.assertEqual(os.environ["FICHACSIRC_CONFIG"], ruta)
            with open(ruta, encoding="utf-8") as f:
                self.assertIn("real", f.read())
            # lo tocado en el experimento no se pisa al volver a arrancar
            with open(ruta, "w", encoding="utf-8") as f:
                f.write('{"api_key": "experimento"}')
            del os.environ["FICHACSIRC_CONFIG"]
            web.preparar_config_experimento()
            with open(ruta, encoding="utf-8") as f:
                self.assertIn("experimento", f.read())
        # y la real sigue intacta
        with open(os.path.join(real, "config.json"), encoding="utf-8") as f:
            self.assertIn("real", f.read())


class TestFicherosWeb(unittest.TestCase):
    RAIZ = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

    def test_cada_pagina_carga_comun_antes_que_su_js(self):
        for pagina, propio in (("index.html", "app.js"), ("configurar.html", "configurar.js"),
                               ("aviso.html", "aviso.js")):
            with open(os.path.join(self.RAIZ, pagina), encoding="utf-8") as f:
                html = f.read()
            self.assertLess(html.index("comun.js"), html.index(propio), pagina)
            self.assertNotIn("http", html.replace("http-equiv", ""), pagina)  # sin CDN

    def test_existen_y_estan_enlazados(self):
        with open(os.path.join(self.RAIZ, "index.html"), encoding="utf-8") as f:
            html = f.read()
        for fichero in ("app.css", "app.js", "demo.js"):
            self.assertIn(fichero, html)
            self.assertTrue(os.path.exists(os.path.join(self.RAIZ, fichero)), fichero)
        self.assertNotIn("http", html.replace("http-equiv", ""))   # sin CDN: va sin red

    def test_el_js_no_usa_innerhtml(self):
        # Todo el texto de los datos se pinta con textContent: un comentario con
        # "<" no debe poder inyectar HTML en la ventana.
        for fichero in ("comun.js", "app.js", "dialogos.js", "configurar.js", "aviso.js", "demo.js"):
            with open(os.path.join(self.RAIZ, fichero), encoding="utf-8") as f:
                codigo = "\n".join(l for l in f.read().splitlines()
                                   if not l.strip().startswith(("*", "/*", "//")))
            self.assertNotIn("innerHTML", codigo, fichero)
            self.assertNotIn("insertAdjacentHTML", codigo, fichero)

    def _metodos_js(self):
        """Los metodos de la Api que llama la interfaz (llamar("x") y api().x()."""
        usados = set()
        for fichero in ("comun.js", "app.js", "dialogos.js", "configurar.js", "aviso.js"):
            with open(os.path.join(self.RAIZ, fichero), encoding="utf-8") as f:
                codigo = f.read()
            usados |= set(re.findall(r'llamar\("(\w+)"', codigo))
            usados |= set(re.findall(r'api\(\)\.(\w+)\(', codigo))
        self.assertGreater(len(usados), 30)
        return usados

    def test_la_api_expone_lo_que_usa_el_js(self):
        # Un nombre mal escrito en el JS solo fallaria al pulsar ese boton.
        for metodo in self._metodos_js():
            self.assertTrue(callable(getattr(web.Api, metodo, None)), metodo)
            self.assertFalse(metodo.startswith("_"), metodo)

    @staticmethod
    def _ramas_api_rs():
        """{metodo: llama a exigir_desbloqueo} del match del comando `api` de
        tauri/src/api.rs (las ramas van a 8 espacios: `"x" => ...` o `"x" | "y" =>`)."""
        ruta = os.path.join(os.path.dirname(TestFicherosWeb.RAIZ), "tauri", "src", "api.rs")
        with open(ruta, encoding="utf-8") as f:
            codigo = f.read()
        ini = codigo.index("match metodo.as_str() {", codigo.index("pub async fn api("))
        cuerpo = codigo[ini:codigo.index("otro => Err(", ini)]
        marcas = list(re.finditer(r'^ {8}("\w+"(?: \| "\w+")*) =>', cuerpo, re.M))
        ramas = {}
        for k, m in enumerate(marcas):
            fin = marcas[k + 1].start() if k + 1 < len(marcas) else len(cuerpo)
            for nombre in re.findall(r'"(\w+)"', m.group(1)):
                ramas[nombre] = "exigir_desbloqueo" in cuerpo[m.end():fin]
        return ramas

    def test_api_rs_atiende_lo_que_usa_el_js(self):
        # La 4.0 responde con el match de api.rs: un metodo que falte ahi solo da
        # «Funcion desconocida» al pulsar el boton (la demo y Python no lo ven).
        ramas = self._ramas_api_rs()
        self.assertGreater(len(ramas), 100)
        faltan = sorted(self._metodos_js() - set(ramas))
        self.assertEqual(faltan, [], "faltan en el match de tauri/src/api.rs")

    # Las ramas de api.rs que hoy responden SIN pedir el PIN (exigir_desbloqueo).
    # Si una rama nueva no lo pide, este test obliga a decidirlo y anotarla aqui.
    SIN_PIN_RUST = {
        "abrir_aplicaciones", "abrir_exportacion", "abrir_github", "abrir_pagina_actualizacion",
        "actividades", "ajustes_dias", "aviso_aplicaciones", "aviso_datos", "aviso_mes_visto",
        "aviso_responder", "aviso_semana_visto", "avisos_local_no", "bandeja_estado",
        "bandeja_habituales", "bandeja_pendientes", "cerrar", "cfg_probar", "cfg_proyectos",
        "cfg_tareas", "cfg_validar_jornada", "comprobar_actualizacion", "deshacer_estado",
        "duracion", "guardar_paneles", "guardar_pestana_tareas", "guardar_tema", "guardar_vista",
        "guardar_zoom", "inari_config", "instalar_actualizacion", "no_avisar_local", "novedades",
        "paneles", "permisos_anio_no", "pestana_tareas", "pin_auto", "pin_bloquear",
        "pin_comprobar", "pin_estado", "pin_no_sugerir", "pin_olvidado", "plantillas",
        "propuesta_permisos_anio", "proyectos_desplegados", "proyectos_ocultos",
        "recordatorio_estado", "recordatorio_ofrecido", "tareas", "tareas_local", "tecnologia",
        "teletrabajo_lleno", "tema", "usuario", "vista", "volver_a_avisar_local", "zoom",
    }

    def test_api_rs_las_ramas_sin_pin_son_las_de_la_lista(self):
        ramas = self._ramas_api_rs()
        sin_pin = {n for n, pide in ramas.items() if not pide}
        self.assertEqual(sorted(sin_pin - self.SIN_PIN_RUST), [],
                         "ramas nuevas de api.rs sin exigir_desbloqueo: pedir el PIN o anotarlas")
        self.assertEqual(sorted(self.SIN_PIN_RUST - sin_pin), [],
                         "ya piden el PIN (o no existen): quitarlas de SIN_PIN_RUST")
        # lo que sin PIN daria los datos de la persona
        for metodo in ("inicio", "semana", "mes", "cfg_cargar", "cfg_guardar", "anadir",
                       "eliminar", "exportar_csv", "exportar_config", "diagnostico"):
            self.assertTrue(ramas[metodo], metodo)

    @staticmethod
    def _claves_objeto(codigo, inicio):
        """Las claves de primer nivel del objeto literal de JS que empieza justo
        despues de `inicio` (salta cadenas, plantillas y comentarios //)."""
        i = codigo.index(inicio) + len(inicio)
        prof, claves, n, esperando = 1, set(), len(codigo), True
        while i < n and prof > 0:
            c = codigo[i]
            if c in "\"'`":
                i, sub = i + 1, 0
                while i < n:
                    if codigo[i] == "\\":
                        i += 2
                        continue
                    if c == "`" and codigo.startswith("${", i):
                        sub, i = sub + 1, i + 2
                        continue
                    if c == "`" and sub and codigo[i] == "}":
                        sub, i = sub - 1, i + 1
                        continue
                    if codigo[i] == c and not sub:
                        break
                    i += 1
                i, esperando = i + 1, False
                continue
            if codigo.startswith("//", i):
                i = codigo.index("\n", i)
                continue
            if c in "{([":
                prof += 1
            elif c in "})]":
                prof -= 1
            elif c == "," and prof == 1:
                esperando = True
            elif prof == 1 and esperando and not c.isspace():
                m = re.match(r"(\w+)\s*:", codigo[i:])
                if m:
                    claves.add(m.group(1))
                    i += m.end()
                    esperando = False
                    continue
                esperando = False
            i += 1
        return claves

    def test_la_demo_imita_toda_la_api_que_usa_el_js(self):
        # Solo cuentan las claves del objeto de la api (window.pywebview.api y su
        # Object.assign), no una clave de datos que se llame igual que un metodo.
        with open(os.path.join(self.RAIZ, "demo.js"), encoding="utf-8") as f:
            demo = f.read()
        api = (self._claves_objeto(demo, "window.pywebview = { api: {")
               | self._claves_objeto(demo, "Object.assign(window.pywebview.api, {"))
        self.assertGreater(len(api), 100)
        self.assertNotIn("nombre", api)      # clave de datos, no de la api
        faltan = sorted(self._metodos_js() - api)
        self.assertEqual(faltan, [], "faltan en la api de demo.js")


if __name__ == "__main__":
    unittest.main()
