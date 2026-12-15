"""Pruebas unitarias de la lógica de seguridad de panel/server.py.

No arrancan servidores ni ejecutan acciones: prueban las funciones puras
(filtros, retos, bloqueos, firmas). Se ejecutan con:
    /usr/bin/python3 -m unittest discover -s tests -v
"""

import hashlib
import hmac
import importlib.util
import io
import pathlib
import sys
import time
import unittest

RAIZ = pathlib.Path(__file__).resolve().parent.parent


def cargar_servidor():
    sys.stdin = io.StringIO("")  # sin secretos: el módulo arranca sin TLS ni dispositivos
    spec = importlib.util.spec_from_file_location("server", RAIZ / "panel" / "server.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


srv = cargar_servidor()

CLAVE_IPAD = "ABCDE-FGHJK-MNPQR-STUVW"
CLAVE_OTRO = "WXYZ2-34567-89ABC-DEFGH"


def firmar(clave, reto, accion):
    return hmac.new(srv.normalizar(clave), f"{reto}:{accion}".encode(), hashlib.sha256).hexdigest()


class EstadoLimpio(unittest.TestCase):
    def setUp(self):
        with srv.lock:
            srv.retos.clear()
            srv.fallos.clear()
            srv.fallos_total.clear()
            srv.vistos.clear()
        srv.fijar_dispositivos([
            {"id": "ipad", "nombre": "iPad", "clave": CLAVE_IPAD},
            {"id": "otro", "nombre": "Otro", "clave": CLAVE_OTRO},
        ])


class TestSuperficie(unittest.TestCase):
    """Cambios en lo que el servidor expone deben ser deliberados."""

    def test_acciones_permitidas(self):
        self.assertEqual(set(srv.ACTIONS), {"copiar", "pegar", "seleccionar", "enter", "notas",
                                            "musica", "playpausa", "siguiente", "anterior"})

    def test_archivos_publicos(self):
        self.assertEqual(set(srv.STATIC), {"/", "/app.js", "/firma.js", "/apple-touch-icon.png"})

    def test_cabeceras_de_seguridad(self):
        for cabecera in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options",
                         "Referrer-Policy", "Cache-Control"):
            self.assertIn(cabecera, srv.SECURITY_HEADERS)
        self.assertIn("frame-ancestors 'none'", srv.SECURITY_HEADERS["Content-Security-Policy"])


    def test_conexiones_persistentes_solo_en_el_panel(self):
        self.assertEqual(srv.Panel.protocol_version, "HTTP/1.1")
        self.assertEqual(srv.Certificado.protocol_version, "HTTP/1.0")
        self.assertEqual(srv.Admin.protocol_version, "HTTP/1.0")
        self.assertLessEqual(srv.Panel.timeout, 10)


class TestFiltrosDeRed(unittest.TestCase):
    def test_ip_permitida(self):
        for ip in ("192.168.1.10", "10.0.0.5", "172.16.3.4", "127.0.0.1"):
            self.assertTrue(srv.ip_permitida(ip), ip)
        for ip in ("8.8.8.8", "1.1.1.1", "169.254.10.10", "no-es-ip", "100.64.0.1"):
            self.assertFalse(srv.ip_permitida(ip), ip)

    def test_host_permitido(self):
        for host in ("192.168.1.10:8787", "localhost", "mac.local:8787", "127.0.0.1:8787"):
            self.assertTrue(srv.host_permitido(host), host)
        for host in ("", "evil.example.com", "evil.example.com:8787", "8.8.8.8:8787", "mac.local.evil.com"):
            self.assertFalse(srv.host_permitido(host), host)


class TestClaves(EstadoLimpio):
    def test_normalizar(self):
        self.assertEqual(srv.normalizar("abcde-fghjk mnpqr"), b"ABCDEFGHJKMNPQR")

    def test_rechaza_claves_cortas(self):
        srv.fijar_dispositivos([{"id": "x", "nombre": "x", "clave": "CORTA"}])
        self.assertEqual(srv.dispositivos, [])

    def test_firma_identifica_al_dispositivo(self):
        d = srv.verificar_firma("reto:copiar", firmar(CLAVE_OTRO, "reto", "copiar"))
        self.assertEqual(d["id"], "otro")

    def test_firma_con_clave_desconocida(self):
        self.assertIsNone(srv.verificar_firma("reto:copiar", firmar("ZZZZZ-ZZZZZ-ZZZZZ-ZZZZZ", "reto", "copiar")))

    def test_firma_ligada_a_la_accion(self):
        firma_estado = firmar(CLAVE_IPAD, "reto", "estado")
        self.assertIsNone(srv.verificar_firma("reto:copiar", firma_estado))

    def test_revocar_invalida_la_clave(self):
        firma = firmar(CLAVE_IPAD, "reto", "copiar")
        srv.fijar_dispositivos([{"id": "otro", "nombre": "Otro", "clave": CLAVE_OTRO}])
        self.assertIsNone(srv.verificar_firma("reto:copiar", firma))


class TestRetos(EstadoLimpio):
    def test_un_solo_uso(self):
        r = srv.emitir_reto("192.168.1.10")
        self.assertTrue(srv.consumir_reto(r, "192.168.1.10"))
        self.assertFalse(srv.consumir_reto(r, "192.168.1.10"))

    def test_ligado_a_la_ip(self):
        r = srv.emitir_reto("192.168.1.10")
        self.assertFalse(srv.consumir_reto(r, "192.168.1.99"))

    def test_caduca(self):
        r = srv.emitir_reto("192.168.1.10")
        with srv.lock:
            srv.retos[r] = (time.time() - 1, "192.168.1.10")
        self.assertFalse(srv.consumir_reto(r, "192.168.1.10"))

    def test_reto_inventado(self):
        self.assertFalse(srv.consumir_reto("00", "192.168.1.10"))

    def test_limite_por_ip(self):
        for _ in range(srv.RETOS_POR_IP + 5):
            srv.emitir_reto("192.168.1.10")
        mios = [r for r, (_, ip) in srv.retos.items() if ip == "192.168.1.10"]
        self.assertLessEqual(len(mios), srv.RETOS_POR_IP)

    def test_un_equipo_no_desplaza_a_otro(self):
        r = srv.emitir_reto("192.168.1.20")
        for _ in range(srv.RETOS_POR_IP * 3):
            srv.emitir_reto("192.168.1.10")
        self.assertTrue(srv.consumir_reto(r, "192.168.1.20"))

    def test_retos_aleatorios(self):
        self.assertEqual(len({srv.emitir_reto(f"10.0.0.{i}") for i in range(50)}), 50)


class TestBloqueos(EstadoLimpio):
    def test_bloqueo_por_ip(self):
        for _ in range(srv.FALLOS_IP):
            srv.registrar_fallo("192.168.1.66")
        self.assertTrue(srv.bloqueado("192.168.1.66"))
        self.assertFalse(srv.bloqueado("192.168.1.10"))

    def test_bloqueo_expira(self):
        with srv.lock:
            srv.fallos["192.168.1.66"] = [time.time() - srv.BLOQUEO - 1] * srv.FALLOS_IP
        self.assertFalse(srv.bloqueado("192.168.1.66"))

    def test_bloqueo_global(self):
        for i in range(srv.FALLOS_TOTAL):
            srv.registrar_fallo(f"192.168.1.{i}")
        self.assertTrue(srv.bloqueado("192.168.1.250"))

class TestLimiteDeConexiones(unittest.TestCase):
    def setUp(self):
        with srv.lock:
            srv.conexiones.clear()

    def tearDown(self):
        with srv.lock:
            srv.conexiones.clear()

    def test_limite_por_ip(self):
        for _ in range(srv.MAX_CONEXIONES_IP):
            self.assertTrue(srv.admitir_conexion("192.168.1.10"))
        self.assertFalse(srv.admitir_conexion("192.168.1.10"))
        self.assertTrue(srv.admitir_conexion("192.168.1.11"))  # otro equipo no se ve afectado

    def test_liberar_devuelve_el_cupo(self):
        for _ in range(srv.MAX_CONEXIONES_IP):
            srv.admitir_conexion("192.168.1.10")
        srv.liberar_conexion("192.168.1.10")
        self.assertTrue(srv.admitir_conexion("192.168.1.10"))

    def test_limite_total(self):
        for i in range(srv.MAX_CONEXIONES):
            self.assertTrue(srv.admitir_conexion(f"192.168.1.{i // srv.MAX_CONEXIONES_IP + 20}"))
        self.assertFalse(srv.admitir_conexion("192.168.1.250"))

    def test_liberar_no_deja_restos(self):
        srv.admitir_conexion("192.168.1.10")
        srv.liberar_conexion("192.168.1.10")
        srv.liberar_conexion("192.168.1.10")
        self.assertEqual(srv.conexiones, {})


class TestConexionPersistente(EstadoLimpio):
    """Arranca el panel (sin TLS) en un puerto libre de 127.0.0.1 y comprueba que
    varias peticiones viajan por la misma conexión."""

    def setUp(self):
        super().setUp()
        import http.client
        import threading
        self.http = http.client
        self.servidor = srv.ServidorLimitado(("127.0.0.1", 0), srv.Panel)
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.puerto = self.servidor.server_address[1]

    def tearDown(self):
        self.servidor.shutdown()
        self.servidor.server_close()

    def test_varias_peticiones_por_una_conexion(self):
        c = self.http.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        c.request("GET", "/reto")
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        sock = c.sock
        self.assertIsNotNone(sock)
        c.request("GET", "/reto")
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        self.assertIs(c.sock, sock)  # la misma conexión, sin abrir otra
        c.close()

    def test_cuerpo_inesperado_cierra_la_conexion(self):
        c = self.http.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        c.request("POST", "/accion/estado", body=b"x")
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 413)
        self.assertEqual(r.getheader("Connection"), "close")
        c.close()


if __name__ == "__main__":
    unittest.main()
