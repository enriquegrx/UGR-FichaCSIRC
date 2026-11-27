#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lo que no debe perderse en los workflows de GitHub (.github/workflows):
limites de tiempo, permisos minimos y que las ramas rust/** pasen tambien los
tests de Python. Se leen como texto: PyYAML no esta entre las dependencias."""

import os
import re
import unittest

CARPETA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       ".github", "workflows")


def leer(nombre):
    with open(os.path.join(CARPETA, nombre), encoding="utf-8") as f:
        return f.read()


def jobs(texto):
    """{job: su texto} de la seccion jobs: (los jobs van a 2 espacios)."""
    cuerpo = texto[texto.index("\njobs:\n"):]
    marcas = list(re.finditer(r"^  ([\w-]+):[ \t]*$", cuerpo, re.M))
    return {m.group(1): cuerpo[m.end():marcas[k + 1].start() if k + 1 < len(marcas) else len(cuerpo)]
            for k, m in enumerate(marcas)}


def limite_del_job(texto):
    """timeout-minutes del propio job (a 4 espacios), o None. No vale el de un
    paso (8 o mas espacios) ni una mencion en un comentario."""
    m = re.search(r"^    timeout-minutes:[ \t]*(\d+)", texto, re.M)
    return int(m.group(1)) if m else None


def permisos_generales(texto):
    """El bloque permissions: de primer nivel (sin sangria), o None."""
    m = re.search(r"^permissions:[ \t]*\n((?:[ \t]+.*\n)+)", texto, re.M)
    return m.group(1) if m else None


class TestWorkflows(unittest.TestCase):
    def test_todos_los_jobs_tienen_limite_de_tiempo(self):
        # sin limite, un cuelgue deja el run abierto 6 horas (paso en la 2.9)
        for nombre in sorted(os.listdir(CARPETA)):
            if not nombre.endswith(".yml"):
                continue
            js = jobs(leer(nombre))
            self.assertTrue(js, nombre)
            for job, texto in js.items():
                self.assertIsNotNone(limite_del_job(texto), f"{nombre}: {job}")

    def test_el_limite_de_un_paso_no_cuenta_como_el_del_job(self):
        sin_limite = ("\njobs:\n  compilar:\n    runs-on: windows-latest\n"
                      "    # timeout-minutes: 90\n    steps:\n      - name: Compilar\n"
                      "        timeout-minutes: 50\n        run: cargo build\n")
        self.assertIsNone(limite_del_job(jobs(sin_limite)["compilar"]))
        con_limite = sin_limite.replace("    # timeout-minutes: 90\n", "    timeout-minutes: 90\n")
        self.assertEqual(limite_del_job(jobs(con_limite)["compilar"]), 90)

    def test_todos_declaran_permisos_y_solo_publicar_escribe(self):
        for nombre in sorted(os.listdir(CARPETA)):
            if not nombre.endswith(".yml"):
                continue
            texto = leer(nombre)
            generales = permisos_generales(texto)
            self.assertIsNotNone(generales, nombre)
            self.assertIn("contents: read", generales, nombre)
            self.assertNotIn("write", generales, nombre)
        # en release.yml, escribir solo en el job que crea la release
        js = jobs(leer("release.yml"))
        con_escritura = sorted(j for j, t in js.items() if "contents: write" in t)
        self.assertEqual(con_escritura, ["publicar"])
        self.assertIn("softprops/action-gh-release", js["publicar"])

    def test_las_ramas_rust_pasan_los_tests_de_python_y_el_humo(self):
        texto = leer("rust.yml")
        self.assertIn('"rust/**"', texto)
        self.assertTrue(any("unittest discover -s tests -t ." in t for t in jobs(texto).values()))

    def test_tests_yml_instala_lo_mismo_que_release(self):
        self.assertIn("pip install -r requirements-web.txt", leer("tests.yml"))
        self.assertIn("pip install -r requirements-web.txt", leer("release.yml"))

    def test_la_release_no_guarda_cache_que_nadie_puede_leer(self):
        publicar = jobs(leer("release.yml"))["publicar"]
        m = re.search(r"Swatinem/rust-cache@\S+\n((?: {8,}.*\n)+)", publicar)
        self.assertIsNotNone(m)
        self.assertIn("save-if: false", m.group(1))


if __name__ == "__main__":
    unittest.main()
