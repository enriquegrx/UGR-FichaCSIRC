#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""El panel de estadisticas (semana, mes, año): horas, jornada cumplida,
media, horas de mas, tareas y actividades mas hechas, el año mes a mes y
los detalles (racha, teletrabajo, guardias, incompletos, permisos)."""

import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import test_fichacsirc  # noqa: F401  (fija FICHACSIRC_CONFIG e importa core)
import rellenar_horas as core      # noqa: E402
import registrar_web as web        # noqa: E402

HOY = dt.date(2026, 11, 12)        # jueves


def ap(fecha, wp, nombre, horas, actividad="Actuaciones técnicas"):
    return {"id": 1, "fecha": fecha, "wp_id": wp, "wp_titulo": nombre, "horas": horas,
            "actividad": actividad, "comentario": ""}


APUNTES = [
    ap("2026-11-02", "10", "Mantenimientos", 7),
    ap("2026-11-03", "10", "Mantenimientos", 5), ap("2026-11-03", "20", "Proxmox", 3, "Formación"),
    ap("2026-11-04", "20", "Proxmox", 7, "Formación"),
    ap("2026-11-05", "10", "Mantenimientos", 4),                     # incompleto: faltan 3
    ap("2026-11-06", "30", "Permisos", 7, "Asuntos propios"),
    ap("2026-11-09", "10", "Mantenimientos", 7),
    ap("2026-11-10", "10", "Mantenimientos", 7),
    ap("2026-11-11", "10", "Mantenimientos", 7),
    ap("2026-11-20", "10", "Mantenimientos", 2),                      # futuro: cuenta en tareas
]


def rango(desde, hasta):
    return [a for a in APUNTES if desde <= a["fecha"] <= hasta]


class TestEstadisticas(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(core, "entradas_rango", side_effect=rango),
                  mock.patch.object(web, "objetivo_dia", lambda d, ap, acts=None: 7.0),
                  mock.patch.object(web, "actividades_de_permiso", return_value={"asuntos propios"}),
                  mock.patch.object(web.destinos, "configurado", return_value=False),
                  mock.patch.object(core, "es_no_laborable", lambda iso: False),
                  mock.patch.object(core, "es_teletrabajo", lambda iso: iso == "2026-11-10"),
                  mock.patch.object(core, "es_guardia", lambda iso: iso in ("2026-11-03", "2026-11-04")),
                  mock.patch.object(core, "horas_permiso", lambda iso: 2.0 if iso == "2026-11-12" else 0.0)):
            p.start()
            self.addCleanup(p.stop)
        self.api = web.Api()

    def test_mes(self):
        r = self.api.estadisticas("mes", "2026-11-12", hoy=HOY)
        self.assertEqual(r["titulo"], "Noviembre 2026")
        self.assertEqual(r["total"], "56h")                     # todo el mes, tambien el 20
        # hasta hoy: 9 laborables x 7 = 63 de objetivo; 54 fichadas
        self.assertEqual(r["cumplida"], round(100 * 54 / 63))
        self.assertEqual(r["media"], "6h")                       # 54 / 9
        self.assertEqual(r["exceso"], "1h")                      # el 3: 8 de 7
        d = r["detalles"]
        self.assertEqual((d["incompletos"], d["faltan"]), (2, "10h"))   # el 5 (3) y hoy (7)
        self.assertEqual(d["racha"], 0)                          # hoy aun sin fichar
        self.assertEqual((d["teletrabajo"], d["guardias"]), (1, 2))
        self.assertEqual(d["permisos"], "9h")                    # 2 marcadas + 7 imputadas
        self.assertEqual([t["nombre"] for t in r["tareas"]], ["Mantenimientos", "Proxmox", "Permisos"])
        self.assertEqual(r["tareas"][0]["horas_txt"], "39h")
        self.assertEqual(sum(t["pct"] for t in r["tareas"]), 100)
        self.assertEqual(r["actividades"][0]["nombre"], "Actuaciones técnicas")
        self.assertEqual(r["meses"], [])
        # "como va" (lo que era el Resumen del mes)
        c = r["como_va"]
        self.assertFalse(c["al_dia"])
        self.assertEqual((c["objetivo_hoy"], c["objetivo_periodo"]), ("63h", "147h"))   # 21 laborables x 7
        # 63 - 54: las 2 h del 20 (futuro) no tapan los huecos de hasta hoy
        self.assertEqual(c["estado"], "Te faltan 9h para estar al día")

    def test_lo_imputado_en_dias_futuros_no_deja_al_dia(self):
        # vacaciones ya imputadas la semana que viene (35 h) con huecos hasta hoy
        futuras = [ap(f"2026-11-{n}", "30", "Vacaciones", 7, "Vacaciones") for n in range(16, 21)]
        with mock.patch.object(core, "entradas_rango",
                               side_effect=lambda d, h: [a for a in APUNTES + futuras if d <= a["fecha"] <= h]):
            c = self.api.estadisticas("mes", "2026-11-12", hoy=HOY)["como_va"]
        self.assertFalse(c["al_dia"])
        self.assertEqual(c["estado"], "Te faltan 9h para estar al día")
        self.assertEqual([x["iso"] for x in c["incompletos"]], ["2026-11-05", "2026-11-12"])
        self.assertEqual(c["incompletos"][0], {"iso": "2026-11-05", "dia": "Jueves 05/11", "horas": "4h / 7h"})

    def test_horas_de_fin_de_semana_ya_pasado_cuentan_para_al_dia(self):
        # el sabado 7 se pusieron 3 h para compensar; el sabado 14 aun no ha llegado
        finde = [ap("2026-11-07", "10", "Mantenimientos", 3), ap("2026-11-14", "10", "Mantenimientos", 5)]
        with mock.patch.object(core, "entradas_rango",
                               side_effect=lambda d, h: [a for a in APUNTES + finde if d <= a["fecha"] <= h]):
            c = self.api.estadisticas("mes", "2026-11-12", hoy=HOY)["como_va"]
        self.assertEqual(c["estado"], "Te faltan 6h para estar al día")   # 63 - (54 + 3)
        finde.append(ap("2026-11-08", "10", "Mantenimientos", 6))
        with mock.patch.object(core, "entradas_rango",
                               side_effect=lambda d, h: [a for a in APUNTES + finde if d <= a["fecha"] <= h]):
            c = self.api.estadisticas("mes", "2026-11-12", hoy=HOY)["como_va"]
        self.assertTrue(c["al_dia"])
        self.assertEqual(c["estado"], "Al día ✔")

    def test_racha_hasta_ayer(self):
        r = self.api.estadisticas("mes", "2026-11-12", hoy=dt.date(2026, 11, 11))
        self.assertEqual(r["detalles"]["racha"], 4)              # 6, 9, 10 y 11 completos

    def test_semana(self):
        r = self.api.estadisticas("semana", "2026-11-04", hoy=HOY)
        self.assertEqual(r["titulo"], "Semana del 02/11 al 06/11/2026")
        self.assertEqual(r["total"], "33h")
        self.assertEqual(r["cumplida"], round(100 * 33 / 35))

    def test_anio_mes_a_mes(self):
        r = self.api.estadisticas("anio", "2026-11-12", hoy=HOY)
        self.assertEqual(r["titulo"], "2026")
        self.assertEqual(len(r["meses"]), 12)
        self.assertEqual(r["meses"][10]["estado"], "parcial")   # noviembre
        self.assertEqual(r["meses"][11]["estado"], "futuro")
        self.assertEqual(r["meses"][0]["estado"], "parcial")    # enero sin fichar nada

    def test_sin_red(self):
        with mock.patch.object(core, "entradas_rango", side_effect=core.requests.ConnectionError("x")), \
             mock.patch.object(web, "_hay_internet", return_value=True):
            self.assertIn("error", self.api.estadisticas("mes", "2026-11-12", hoy=HOY))


if __name__ == "__main__":
    unittest.main()
