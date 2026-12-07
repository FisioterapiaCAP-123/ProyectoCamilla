import collections
import json
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import basedatos
import excel
import hardware
import paginas
import reloj

PUERTO_WEB = 8000
IP_RED = "10.42.0.1"  # IP de la Raspberry en su propia red WiFi "Camilla"
# Nombres para escribir en el navegador en vez de la IP: en la red Camilla todo nombre llega a la Raspberry (dnsmasq)
NOMBRES_RED = ("camilla.com", "www.camilla.com", "camilla")
TIEMPO_LIBERAR = 10  # segundos sin noticias de quien tiene el control para liberarlo (la pagina consulta cada 300 ms)
ESPERA_SOLICITUD = 35  # segundos que dura un pedido de control sin respuesta (las paginas cuentan 30)
HOMBRE_MUERTO = 1.0  # segundos sin "mover" para parar un motor continuo (la pagina lo repite mientras se mantiene el boton)
# La altura vuelve sola al centro (paso 0), siempre y con cualquier rol. El NEMA mueve un anillo por un
# tornillo: subiendo, el anillo llega al boton de subir de la camilla y bajando, al de bajar. Quieto
# fuera del centro puede dejar un boton apretado y la camilla seguiria moviendose. La unica excepcion
# es calibrar: un desarrollador con el control deja la altura donde la suelta (salvo con el PARO).
VUELTA_ESPERA = 0.5  # segundos desde que se suelta el ultimo boton (26-11: 5; 27-11: 7 y luego 0.5)
VUELTA_REVISAR = 0.1  # cada cuanto se revisa la vuelta, para que empiece a tiempo (lo demas de vigilar, cada 0.5 s)
VUELTA_CENTRO = 3  # a esta distancia del 0 (en pasos) ya esta en el centro
VUELTA_TRABADA = 2.0  # segundos sin que cambien los pasos: se anota en el registro y sigue intentando
SESION_HORAS = 12  # una sesion que no se usa en este tiempo se borra
IP_CON_SESION = 60 * 60  # el reparto de IP de la red Camilla dura 60 min: antes nadie mas puede tener esa IP
# Como preguntan los celulares si hay internet, y la respuesta que significa "si"
EXITO_APPLE = b"<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"
PRUEBAS_INTERNET = {
    "/generate_204": (204, b""),                     # Android
    "/gen_204": (204, b""),                          # Android
    "/hotspot-detect.html": (200, EXITO_APPLE),      # iPhone, iPad y Mac
    "/library/test/success.html": (200, EXITO_APPLE),
}
SECCIONES = ("altura", "cabeza", "piernas")

# Manuales en PDF (web/manuales/). Se leen en cada descarga: para cambiar uno basta con reemplazar el archivo
CARPETA_MANUALES = Path(__file__).parent / "manuales"
MANUALES = {  # tipo -> (archivo, quien lo puede bajar)
    "usuario": ("manual-usuario.pdf", ("fisio", "admin", "dev")),
    "tecnico": ("manual-tecnico.pdf", ("admin", "dev")),
}

# PIN del equipo recordado: en la tablet, Registros y Usuarios se abren con PIN y se cierran
# solos sin uso. La pagina cierra a los 30 min; el servidor da 1 min mas de margen
REGISTROS_ABIERTO = 31 * 60  # segundos que siguen abiertos desde la ultima actividad
PIN_INTENTOS = 5  # intentos fallidos antes de esperar
PIN_ESPERA = 60  # segundos de espera; se duplica en cada tanda fallida (hasta 1 h)


def duracion(segundos):
    """60 -> '1 minuto', 3600 -> '1 hora', 45 -> '45 segundos': para los avisos."""
    for unidad, nombre in ((3600, "hora"), (60, "minuto")):
        if segundos >= unidad:
            n = round(segundos / unidad)
            return f"{n} {nombre}{'s' if n != 1 else ''}"
    return f"{int(segundos)} segundo{'s' if int(segundos) != 1 else ''}"


def con_pin(sesion):
    """Registros y Usuarios piden PIN en un equipo recordado de un administrador."""
    return bool(sesion["llave"]) and sesion["rol"] in basedatos.ADMINS


# Lo que ve una pagina cuya sesion cerro otro (los motivos son los de Camilla.cerrar)
AVISOS_CIERRE = {
    "entro desde otro dispositivo": "Tu perfil se abrió en otro equipo o pestaña.",
    "perfil desactivado": "Tu perfil fue desactivado. Habla con el administrador.",
    "perfil borrado": "Tu perfil fue borrado.",
}

LARGO_JSON = 4096  # bytes que se aceptan en una peticion
# Boton Apagar: systemctl con sudo sin clave, solo para esta orden (lo permite red/instalar_arranque.sh)
APAGAR = ["sudo", "-n", "/usr/bin/systemctl", "poweroff"]
APAGAR_ESPERA_CENTRO = 20  # segundos que se espera a que la altura llegue al centro antes de apagar
# Perfil Desarrollador: apagar la red Camilla (la Raspberry vuelve a su WiFi) o encenderla de nuevo
RED = {"apagar": ["sudo", "-n", "/usr/bin/systemctl", "stop", "camilla-red"],
       "encender": ["sudo", "-n", "/usr/bin/systemctl", "start", "camilla-red"]}
LARGO_EXCEL = 64 * 1024  # la descarga de Excel manda la lista de registros que se ven (hasta ~9000)
LARGO_PACIENTE = 16 * 1024  # un registro con el diagnostico y las notas llenos pasa de LARGO_JSON
LARGOS = {"/api/pacientes/excel": LARGO_EXCEL, "/api/pacientes/borrar-varios": LARGO_EXCEL,
          "/api/pacientes/guardar": LARGO_PACIENTE, "/api/pacientes/borrador/guardar": LARGO_PACIENTE}

SILENCIO = ("/api/estado", "/api/mover", "/api/depuracion", "/api/pacientes/borrador/guardar", "/vendor/", "/css/", "/js/")  # se piden muy seguido: no se anotan en el registro

candado = threading.Lock()  # una cosa a la vez: todo el estado de la camilla


REGISTRO = collections.deque(maxlen=60)  # los ultimos mensajes, para la depuracion del perfil Desarrollador


def anotar(texto):
    """Mensaje al registro (la terminal, o journalctl -t python3 con la red encendida)."""
    linea = f"{reloj.texto('[%d/%b/%Y %H:%M:%S]')} {texto}"
    REGISTRO.append(linea)
    print(linea, file=sys.stderr, flush=True)


class Camilla:
    """Estado compartido por todas las paginas. Cada metodo se llama con `candado` tomado."""

    def __init__(self):
        self.sesiones = {}  # token -> {"id", "usuario", "nombre", "rol", "visto", "llave", "ip"}: el perfil de cada pagina
        # token -> (aviso, momento) de las sesiones que cerro otro: la pagina sabe por que salio
        # y un equipo recordado no vuelve a entrar solo (dos pestanas se sacarian entre si sin parar)
        self.cerradas = {}
        # huella de la llave -> {"fallos", "tandas", "espera"}: va por equipo y no por sesion,
        # asi recargar la pagina no da intentos nuevos
        self.intentos_pin = {}
        self.titular = None  # usuario de quien tiene el control (None = libre)
        self.solicitud = None  # pedido de control pendiente: {"id", "usuario", "nombre", "token", "creada"}
        self.respuestas = {}  # token de quien pidio el control -> {"aceptada", "usuario"}: se entrega una vez
        self.paro = False  # paro de emergencia: lo puede activar o liberar cualquiera
        self.motor = None  # motor continuo en marcha: {"seccion", "dir", "visto"}
        self.ultima_pulsacion = None  # ultimo boton (mover, soltar o ajuste de la altura): desde ahi cuenta VUELTA_ESPERA
        self.movio_altura = None  # usuario que movio la altura por ultima vez con un boton (para saber si calibra)
        self.volviendo = None  # {"desde", "pasos", "inicio", "visto", "avisado"} mientras la altura vuelve sola al centro
        self.hardware = hardware.Simulador()  # al arrancar, servidor.py pone aqui el ESP32
        self.apagando = False  # se toco Apagar: no se mueve nada y la Raspberry se apaga

    # ---------- sesiones ----------
    def entrar(self, perfil, huella_llave=None, con_clave=True, pin=False):
        """Nueva sesion para ese perfil (ya se comprobo su contrasena o la llave del equipo).

        Un perfil tiene una sola sesion: si ya estaba abierto en otro celular o
        pestana, esa se cierra. El control no pasa solo al nuevo dispositivo.
        huella_llave: la del equipo recordado, para anularla si sale con "Salir".
        con_clave: entro con contrasena (no con la llave): Registros empieza abierto y puede crear el PIN.
        pin: el perfil ya tiene PIN."""
        for viejo in [t for t, s in self.sesiones.items() if s["id"] == perfil["id"]]:
            self.cerrar(viejo, "entro desde otro dispositivo")
        token = secrets.token_urlsafe(24)
        ahora = time.monotonic()
        self.sesiones[token] = {"id": perfil["id"], "usuario": perfil["usuario"], "nombre": perfil["nombre"],
                                "rol": perfil["rol"], "visto": ahora, "llave": huella_llave, "ip": None,
                                "con_clave": con_clave, "pin": pin,
                                "abierto_hasta": ahora + REGISTROS_ABIERTO if con_clave else 0.0}
        anotar(f"{perfil['usuario']} inicio sesion")
        return token

    def sesion_de(self, token, ip=None):
        """La sesion (perfil) de ese token, o None. De paso anota que esa pagina sigue viva y desde que IP."""
        sesion = self.sesiones.get(token) if token else None
        if sesion is not None:
            sesion["visto"] = time.monotonic()
            sesion["ip"] = ip
        return sesion

    def tiene_sesion(self, ip):
        """Desde esa IP hay una sesion abierta que se uso hace poco."""
        t = time.monotonic()
        return any(s["ip"] == ip and t - s["visto"] < IP_CON_SESION for s in self.sesiones.values())

    def cerrar(self, token, motivo):
        usuario = self.sesiones[token]["usuario"]
        self.respuestas.pop(token, None)
        if self.solicitud and self.solicitud["token"] == token:
            self.solicitud = None
        anotar(f"{usuario} cerro sesion ({motivo})")
        if motivo in AVISOS_CIERRE:
            self.cerradas[token] = (AVISOS_CIERRE[motivo], time.monotonic())
        if self.titular == usuario:
            self.liberar(f"{usuario} {motivo}")
        del self.sesiones[token]

    def echar(self, id_usuario, motivo):
        """Cierra la sesion de un perfil que se desactivo o se borro."""
        for token in [t for t, s in self.sesiones.items() if s["id"] == id_usuario]:
            self.cerrar(token, motivo)

    def cambiar_rol(self, id_usuario, rol):
        for sesion in self.sesiones.values():
            if sesion["id"] == id_usuario:
                sesion["rol"] = rol

    def nombre_de(self, usuario):
        """Nombre para mostrar de un usuario conectado (si ya no esta, su usuario)."""
        return next((s["nombre"] for s in self.sesiones.values() if s["usuario"] == usuario), usuario)

    def ultimo_contacto(self, usuario):
        return max((s["visto"] for s in self.sesiones.values() if s["usuario"] == usuario), default=0.0)

    # ---------- control: una sola persona mueve la camilla ----------
    def cambiar_titular(self, nuevo, motivo):
        if nuevo == self.titular:
            return
        self.parar_motores("cambio de control")  # quien pierde el control no deja nada en marcha
        anotar(f"control: {self.titular or 'nadie'} -> {nuevo or 'nadie'} ({motivo})")
        self.titular = nuevo
        self.movio_altura = None  # deja de calibrar: si la altura quedo fuera del centro, vuelve sola
        if self.solicitud and self.solicitud["usuario"] == nuevo:
            self.solicitud = None

    def liberar(self, motivo):
        """Deja el control libre; si alguien lo estaba pidiendo, pasa a esa persona."""
        if self.solicitud:
            pedido, self.solicitud = self.solicitud, None
            self.respuestas[pedido["token"]] = {"aceptada": True, "usuario": self.nombre_de(self.titular)}
            self.cambiar_titular(pedido["usuario"], motivo + ", lo habia pedido")
        else:
            self.cambiar_titular(None, motivo)

    def tomar(self, usuario):
        if self.titular not in (None, usuario):
            return False, f"{self.nombre_de(self.titular)} ya tiene el control."
        self.cambiar_titular(usuario, "lo tomo")
        return True, None

    def solicitar(self, usuario, nombre, token):
        if self.titular in (None, usuario):  # libre: el primero que lo pide se lo queda
            return self.tomar(usuario)
        if self.solicitud and self.solicitud["token"] != token:
            return False, f"{self.solicitud['nombre']} ya solicitó el control. Intenta de nuevo en unos segundos."
        self.respuestas.pop(token, None)
        self.solicitud = {"id": secrets.token_hex(4), "usuario": usuario, "nombre": nombre, "token": token,
                          "creada": time.monotonic()}
        anotar(f"{usuario} pide el control a {self.titular}")
        return True, None

    def cancelar(self, token):
        if self.solicitud and self.solicitud["token"] == token:
            anotar(f"{self.solicitud['usuario']} cancelo su pedido de control")
            self.solicitud = None
        return True, None

    def responder(self, usuario, id_pedido, aceptar):
        if self.titular != usuario:
            return False, "No tienes el control."
        if not self.solicitud or self.solicitud["id"] != id_pedido:
            return False, "Esa solicitud ya no está vigente."
        pedido, self.solicitud = self.solicitud, None
        self.respuestas[pedido["token"]] = {"aceptada": aceptar, "usuario": self.nombre_de(usuario)}
        if aceptar:
            self.cambiar_titular(pedido["usuario"], f"{usuario} se lo paso")
        else:
            anotar(f"{usuario} no le paso el control a {pedido['usuario']}")
        return True, None

    def soltar(self, usuario):
        if self.titular == usuario:
            self.liberar(f"{usuario} lo libero")
        return True, None

    # ---------- movimiento ----------
    def puede_mover(self, usuario, seccion):
        return usuario == self.titular and not self.paro and self.hardware.disponible(seccion)

    def parar_motores(self, motivo):
        """Para los motores de los botones. Si la altura estaba volviendo al centro, la vuelta
        arranca otra vez en la siguiente revision (atender_vuelta): tambien con el PARO."""
        if self.motor:
            anotar(f"motor {self.motor['seccion']} parado ({motivo})")
        self.motor = None
        self.volviendo = None
        self.hardware.parar()

    def mover(self, usuario, seccion, direccion):
        """Arranca un motor continuo. La pagina repite la orden mientras se mantiene el boton."""
        if self.apagando or not self.puede_mover(usuario, seccion):
            return False, None  # se descarta en silencio
        if seccion != "altura" and self.altura_debe_volver():
            # El anillo de la altura puede estar apretando un boton de la camilla: primero vuelve al
            # centro (sin esperar) y despues, con las repeticiones del boton, arranca esta seccion
            self.ultima_pulsacion = None
            return False, None
        self.ultima_pulsacion = time.monotonic()
        if seccion == "altura":
            self.movio_altura = usuario
        if self.volviendo:  # el boton manda: la nueva orden reemplaza a "M altura 0"
            anotar(f"la altura dejo de volver al centro ({usuario} toco un boton)")
            self.volviendo = None
        if not self.motor or (self.motor["seccion"], self.motor["dir"]) != (seccion, direccion):
            anotar(f"{usuario}: {seccion} {'sube' if direccion > 0 else 'baja'}" + (" (simulado)" if self.hardware.simulado else ""))
        self.motor = {"seccion": seccion, "dir": direccion, "visto": time.monotonic()}
        self.hardware.mover(seccion, direccion)
        return True, None

    def apagar(self, sesion):
        """Boton Apagar: para los motores, espera a que la altura llegue al centro (para que el anillo
        no deje un boton de la camilla apretado) y apaga la Raspberry con systemctl. systemd cierra
        el servidor y escribe todo en la memoria antes de cortar: no se pierde nada."""
        if sesion["usuario"] != self.titular and sesion["rol"] not in basedatos.ADMINS:
            return False, "Solo quien tiene el control o un administrador puede apagar el sistema."
        if self.apagando:
            return True, None
        if self.hardware.simulado or not en_raspberry():  # PC o simulador: se ve el aviso, pero no se apaga nada
            self.parar_motores(f"{sesion['usuario']} apago la camilla (simulado)")
            anotar(f"{sesion['usuario']} apago la camilla (simulado: no se apaga)")
            return True, "simulador"
        if subprocess.run(["sudo", "-n", "-l"] + APAGAR[2:], capture_output=True).returncode != 0:
            return False, "Falta el permiso para apagar. En la Raspberry: cd red && sudo ./instalar_arranque.sh"
        self.parar_motores(f"{sesion['usuario']} apago la camilla")
        self.apagando = True
        anotar(f"{sesion['usuario']} apago la camilla")
        threading.Thread(target=self.terminar_apagado, daemon=True).start()
        return True, None

    def cambiar_red(self, usuario, accion):
        """Perfil Desarrollador: apaga la red Camilla (la Raspberry vuelve a su WiFi de siempre y la pagina
        sigue en la IP de esa red) o la enciende. Al reiniciar la Raspberry la red vuelve sola."""
        if accion not in RED:
            return False, None
        if self.hardware.simulado or not en_raspberry():
            return False, "La red Camilla solo se apaga o se enciende en la Raspberry."
        if subprocess.run(["sudo", "-n", "-l"] + RED[accion][2:], capture_output=True).returncode != 0:
            return False, "Falta el permiso. En la Raspberry: cd red && sudo ./instalar_arranque.sh"
        anotar(f"{usuario} {'apago' if accion == 'apagar' else 'encendio'} la red Camilla")
        # un momento despues: que la respuesta llegue antes de que se corte la red
        threading.Timer(1.5, subprocess.run, (RED[accion],), {"capture_output": True}).start()
        if accion == "apagar":
            return True, "La red Camilla se apaga en unos segundos y la Raspberry vuelve a su WiFi. Vuelve sola al reiniciar."
        return True, "La red Camilla se enciende en unos segundos: esta conexión se cortará. Conéctate a la red Camilla."

    def terminar_apagado(self):
        limite = time.monotonic() + APAGAR_ESPERA_CENTRO
        while time.monotonic() < limite:
            with candado:
                listo = not self.volviendo and not self.altura_debe_volver()
            if listo:
                break
            time.sleep(0.2)
        else:
            anotar("la altura no llego al centro: se apaga igual")
        time.sleep(1)  # que las paginas alcancen a ver el aviso
        resultado = subprocess.run(APAGAR, capture_output=True, text=True)
        if resultado.returncode != 0:
            anotar(f"no se pudo apagar: {resultado.stderr.strip()[:200]}")
            with candado:
                self.apagando = False

    def detener(self, usuario, seccion):
        if usuario == self.titular and self.motor and self.motor["seccion"] == seccion:
            self.parar_motores(f"{usuario} solto el boton")
            self.ultima_pulsacion = time.monotonic()  # VUELTA_ESPERA cuenta desde que se suelta, no desde la ultima repeticion
        return True, None

    def calibrar(self, usuario, seccion, posicion):
        """Sensor de angulo de la seccion: "plano" o "subido" (posicion actual), "punto 30" (punto de la
        tabla de correccion: el celular marca 30) o "borrar" (la tabla)."""
        sensor = self.hardware.estado().get("sensores", {}).get(seccion)
        if sensor is None:
            return False, "Esta sección no tiene sensor de ángulo conectado."
        if sensor["estado"] == "falla":
            return False, "El sensor no responde: revisa sus cables."
        if posicion.startswith("punto") and sensor["estado"] != "ok":
            return False, "Primero guarda plano y subido."
        if self.motor and self.motor["seccion"] == seccion:
            return False, "Detén la sección antes de calibrar."
        self.hardware.calibrar(seccion, posicion)
        anotar(f"{usuario} calibro el sensor de {seccion}: {posicion}" + (" (simulado)" if self.hardware.simulado else ""))
        return True, None

    def altura(self):
        """Pasos, centro, topes y modo de la altura, o None si el ESP32 no los informa."""
        return self.hardware.estado().get("altura")

    def bloqueo_altura(self, rol):
        """Por que no se puede mover la altura ahora, o None si se puede."""
        a = self.altura()
        if not a:
            return None
        if a["modo"] == "manual":
            return "La altura está en manual: se mueve con el pedal de la camilla."
        hay_topes = a["topes"]["abajo"] is not None or a["topes"]["arriba"] is not None
        if hay_topes and not a["centro"] and rol != "dev":
            return "Falta poner el centro de la altura: lo hace el perfil Desarrollador."
        return None

    def ajustar_altura(self, usuario, accion):
        """centro, arriba, abajo y borrar (pasos del NEMA), manual y auto (modo). Solo con la altura quieta."""
        a = self.altura()
        if a is None:
            return False, "El ESP32 no informa los pasos de la altura (¿main.py viejo o sin el motor?)."
        if accion != "manual" and self.volviendo:
            return False, "Espera a que la altura termine de volver al centro."
        if accion != "manual" and self.motor and self.motor["seccion"] == "altura":
            return False, "Detén la altura antes."
        if accion in ("centro", "arriba", "abajo", "borrar") and a["modo"] == "manual":
            return False, "Primero pasa la altura a automático."
        if accion in ("arriba", "abajo") and not a["centro"]:
            return False, "Primero pon el centro."
        if accion == "arriba" and a["pasos"] < 1:
            return False, "El tope de arriba tiene que quedar arriba del centro."
        if accion == "abajo" and a["pasos"] > -1:
            return False, "El tope de abajo tiene que quedar abajo del centro."
        if accion == "manual" and ((self.motor and self.motor["seccion"] == "altura") or self.volviendo):
            self.parar_motores("la altura pasa a manual")
        self.ultima_pulsacion = time.monotonic()
        self.hardware.ajustar_altura(accion)
        que = {"centro": "puso el centro de la altura", "arriba": f"guardo el tope de arriba en {a['pasos']} pasos",
               "abajo": f"guardo el tope de abajo en {a['pasos']} pasos", "borrar": "borro los topes de la altura",
               "manual": "paso la altura a manual (pedal)", "auto": "paso la altura a automatico"}[accion]
        anotar(f"{usuario} {que}" + (" (simulado)" if self.hardware.simulado else ""))
        return True, None

    # ---------- la altura vuelve sola al centro ----------
    def rol_titular(self):
        return next((s["rol"] for s in self.sesiones.values() if s["usuario"] == self.titular), None)

    def calibrando(self):
        """Un desarrollador tiene el control y fue el ultimo en mover la altura: la deja donde la
        suelta, para poder guardar los topes. Con el PARO no cuenta: vuelve igual."""
        return bool(not self.paro and self.titular and self.movio_altura == self.titular
                    and self.rol_titular() == "dev")

    def altura_debe_volver(self):
        """La altura (en automatico y con centro) esta fuera del centro y nadie la esta calibrando:
        su anillo puede estar apretando un boton de la camilla."""
        a = self.altura()
        return bool(a and a["modo"] == "auto" and a["centro"] and abs(a["pasos"]) > VUELTA_CENTRO
                    and self.hardware.disponible("altura") and not self.calibrando())

    def terminar_vuelta(self, texto):
        self.volviendo = None
        self.hardware.parar()
        anotar(texto)

    def atender_vuelta(self, t):
        """Desde vigilar(), cada VUELTA_REVISAR: VUELTA_ESPERA despues del ultimo boton (sin boton
        reciente, enseguida) empieza la vuelta, y la sigue hasta el centro. Va con cualquier rol, con
        el control libre y con el PARO; no mientras un boton mueve la altura ni mientras se calibra."""
        if not self.volviendo:
            if self.motor and self.motor["seccion"] == "altura":
                return  # la mueve un boton
            if not self.altura_debe_volver():
                return
            if self.ultima_pulsacion is not None and t - self.ultima_pulsacion < VUELTA_ESPERA:
                return
            if self.motor:  # otra seccion no deberia ir (mover() no la deja arrancar), pero por si acaso
                anotar(f"motor {self.motor['seccion']} parado (la altura vuelve al centro)")
                self.motor = None
            pasos = self.altura()["pasos"]
            self.volviendo = {"desde": t, "pasos": pasos, "inicio": pasos, "visto": t, "avisado": False}
            anotar(f"la altura vuelve sola al centro desde {pasos} pasos" + (" (simulado)" if self.hardware.simulado else ""))
            self.hardware.mover("altura", 0)  # el ESP32 elige el sentido y para en el 0
            return
        a = self.altura()
        v = self.volviendo
        if not a or not self.hardware.disponible("altura"):
            # sin la Raspberry, el ESP32 la lleva solo al centro (SIN_RASPBERRY_MS en main.py)
            self.terminar_vuelta("la altura dejo de volver al centro (se perdio la conexion con el ESP32)")
        elif a["modo"] != "auto" or not a["centro"]:
            self.terminar_vuelta("la altura dejo de volver al centro (quedo en manual o sin centro)")
        elif abs(a["pasos"]) <= VUELTA_CENTRO or a["pasos"] * v["inicio"] < 0:
            self.terminar_vuelta(f"la altura llego al centro ({a['pasos']} pasos)")
        elif a["pasos"] != v["pasos"]:
            v.update(pasos=a["pasos"], visto=t)
        elif t - v["visto"] > VUELTA_TRABADA and not v["avisado"]:
            v["avisado"] = True  # no se corta: quieta fuera del centro podria dejar un boton apretado
            anotar("la altura no avanza al volver al centro: sigue intentando (revisa el motor y el anillo)")

    def estado_vuelta(self, t):
        """Para la depuracion: si vuelve ahora, si se esta calibrando y en cuantos segundos empezaria."""
        en = None
        if not self.volviendo and self.altura_debe_volver() and not (self.motor and self.motor["seccion"] == "altura"):
            en = 0.0 if self.ultima_pulsacion is None else round(max(0.0, VUELTA_ESPERA - (t - self.ultima_pulsacion)), 1)
        return {"volviendo": bool(self.volviendo), "calibrando": self.calibrando(), "en": en}

    def cambiar_paro(self, activo, quien):
        if activo != self.paro:
            anotar(f"PARO DE EMERGENCIA {'ACTIVADO' if activo else 'liberado'} por {quien}")
        self.paro = activo
        self.hardware.poner_paro(activo)  # el ESP32 tambien lo guarda (orden Z)
        if activo:
            self.parar_motores("paro de emergencia")
        return True, None

    def depuracion(self):
        """Solo para el perfil Desarrollador: lo que pasa por dentro."""
        t = time.monotonic()
        motor = None
        if self.motor:
            motor = {"seccion": self.motor["seccion"], "dir": self.motor["dir"], "hace_ms": int((t - self.motor["visto"]) * 1000)}
        return {
            "simulacion": self.hardware.simulado,
            "esp32": self.hardware.depuracion(),
            "sensores": self.hardware.estado().get("sensores", {}),
            "altura": self.altura(),
            "vuelta": dict(self.estado_vuelta(t), detalle=dict(self.volviendo) if self.volviendo else None),
            "motor": motor,
            "titular": self.titular,
            "paro": self.paro,
            "sesiones": [{"usuario": s["usuario"], "rol": s["rol"], "ip": s["ip"], "hace_s": round(t - s["visto"], 1)}
                         for s in self.sesiones.values()],
            "registro": list(REGISTRO),
        }

    # ---------- lo que la pagina consulta cada segundo ----------
    def control(self):
        """Quien tiene el control: "titular" es el nombre que se muestra, "usuario" lo identifica."""
        return {"titular": self.nombre_de(self.titular) if self.titular else None, "usuario": self.titular}

    def estado(self, sesion, token):
        usuario = sesion["usuario"] if sesion else None
        equipo = self.hardware.estado()
        return {
            "usuario": usuario,
            "nombre": sesion["nombre"] if sesion else None,
            "rol": sesion["rol"] if sesion else None,
            "control": self.control(),
            "paro": self.paro,
            "apagando": self.apagando,
            "simulacion": self.hardware.simulado,
            "hardware": equipo,
            # el pedido de control solo le llega a quien tiene el control
            "solicitud": ({"id": self.solicitud["id"], "usuario": self.solicitud["nombre"]}
                          if self.solicitud and usuario and usuario == self.titular else None),
            # la respuesta solo le llega a quien pidio, una sola vez
            "respuesta": self.respuestas.pop(token, None) if usuario else None,
            # sesion cerrada por otro (otro equipo, perfil desactivado o borrado): por que
            "cerrada": self.cerradas[token][0] if not usuario and token in self.cerradas else None,
            # equipo recordado de un administrador: Registros y Usuarios van con PIN
            "registros": ({"pin": sesion["pin"], "abierto": time.monotonic() < sesion["abierto_hasta"],
                           "pide_clave": not sesion["con_clave"]}
                          if sesion and con_pin(sesion) else None),
            # angulo real de las secciones con sensor calibrado (MPU6050) y altura real (0 a 100)
            "telemetria": dict({s: v["angulo"] for s, v in equipo.get("sensores", {}).items() if v["angulo"] is not None},
                               **altura_real(equipo.get("altura"))),
        }

    def vigilar(self):
        """Cada medio segundo: hombre muerto, titular desconectado, pedidos vencidos y sesiones viejas."""
        t = time.monotonic()
        if self.motor and t - self.motor["visto"] > HOMBRE_MUERTO:
            self.parar_motores("se dejo de recibir la senal del boton")
        if self.motor and not self.hardware.disponible(self.motor["seccion"]):
            self.parar_motores("se perdio la conexion con el ESP32")
        self.atender_vuelta(t)
        if self.titular and t - self.ultimo_contacto(self.titular) > TIEMPO_LIBERAR:
            self.liberar(f"{self.titular} sin conexion")
        if self.solicitud and t - self.solicitud["creada"] > ESPERA_SOLICITUD:
            anotar(f"el pedido de control de {self.solicitud['usuario']} vencio")
            self.solicitud = None
        for token in [k for k, s in self.sesiones.items() if t - s["visto"] > SESION_HORAS * 3600]:
            del self.sesiones[token]
            self.respuestas.pop(token, None)
        for token in [k for k, (_, cuando) in self.cerradas.items() if t - cuando > SESION_HORAS * 3600]:
            del self.cerradas[token]


def altura_real(a):
    """{"altura": 0 a 100} entre el tope de abajo y el de arriba, si la cuenta de pasos vale y
    estan los dos topes; si no, {} (la pagina sigue con su estimacion)."""
    if not a or not a["centro"] or a["modo"] != "auto" or None in a["topes"].values():
        return {}
    abajo, arriba = a["topes"]["abajo"], a["topes"]["arriba"]
    if arriba <= abajo:
        return {}
    return {"altura": round(max(0.0, min(100.0, (a["pasos"] - abajo) * 100 / (arriba - abajo))), 1)}


camilla = Camilla()


def vigilar():
    """Cada VUELTA_REVISAR s atiende la vuelta de la altura; cada 0.5 s, todo lo demas (Camilla.vigilar)."""
    vueltas = 0
    while True:
        time.sleep(VUELTA_REVISAR)
        vueltas += 1
        with candado:
            if vueltas % round(0.5 / VUELTA_REVISAR) == 0:
                camilla.vigilar()
            else:
                camilla.atender_vuelta(time.monotonic())


def seccion_y_direccion(datos, campo):
    seccion, valor = datos.get("seccion"), datos.get(campo)
    if seccion not in SECCIONES or valor not in (1, -1) or isinstance(valor, bool):
        return None
    return seccion, valor


def orden_vigente(sesion, datos):
    """Las peticiones pueden llegar desordenadas: la pagina las numera y una atrasada no vale."""
    numero = datos.get("n")
    if not es_id(numero):
        return True
    if numero <= sesion.get("orden", 0):
        return False
    sesion["orden"] = numero
    return True


def accion_mover(c, d, s, t):
    movimiento = seccion_y_direccion(d, "dir")
    if not movimiento or not orden_vigente(s, d):
        return False, None
    if movimiento[0] == "altura":
        bloqueo = c.bloqueo_altura(s["rol"])
        if bloqueo:
            return False, bloqueo
    return c.mover(s["usuario"], *movimiento)


def accion_altura(c, d, s, t):
    if s["rol"] != "dev":
        return False, "Solo el perfil Desarrollador puede cambiar la altura entre automático y manual o calibrar sus pasos."
    accion = d.get("accion")
    if accion not in ("centro", "arriba", "abajo", "borrar", "manual", "auto"):
        return False, None
    return c.ajustar_altura(s["usuario"], accion)


def accion_calibrar(c, d, s, t):
    if s["rol"] != "dev":
        return False, "Solo el perfil Desarrollador puede calibrar los sensores."
    seccion, posicion = d.get("seccion"), d.get("posicion")
    if seccion not in ("cabeza", "piernas") or posicion not in ("plano", "subido", "punto", "borrar"):
        return False, None
    if posicion == "punto":
        angulo = d.get("angulo")
        if isinstance(angulo, bool) or not isinstance(angulo, (int, float)) or not -90 <= angulo <= 90:
            return False, "Escribe el ángulo que marca el celular, entre -90° y 90°."
        posicion = "punto %g" % round(angulo, 1)
    return c.calibrar(s["usuario"], seccion, posicion)


def accion_detener(c, d, s, t):
    orden_vigente(s, d)  # detener nunca se descarta, pero deja atras a los "mover" atrasados
    return c.detener(s["usuario"], d.get("seccion"))


# Rutas POST que necesitan haber iniciado sesion: (camilla, datos, sesion, token) -> (ok, mensaje)
ACCIONES = {
    "/api/control/tomar": lambda c, d, s, t: c.tomar(s["usuario"]),
    "/api/control/solicitar": lambda c, d, s, t: c.solicitar(s["usuario"], s["nombre"], t),
    "/api/control/cancelar": lambda c, d, s, t: c.cancelar(t),
    "/api/control/responder": lambda c, d, s, t: c.responder(s["usuario"], d.get("id"), d.get("aceptar") is True),
    "/api/control/liberar": lambda c, d, s, t: c.soltar(s["usuario"]),
    "/api/mover": accion_mover,
    "/api/calibrar": accion_calibrar,
    "/api/altura": accion_altura,
    "/api/detener": accion_detener,
    "/api/apagar": lambda c, d, s, t: c.apagar(s),
}


def estado_red():
    """Para la depuracion: si el servicio de la red Camilla esta activo."""
    if not en_raspberry():
        return "no disponible (no es la Raspberry)"
    r = subprocess.run(["systemctl", "is-active", "camilla-red"], capture_output=True, text=True)
    return {"active": "encendida", "inactive": "apagada", "activating": "encendiendo"}.get(r.stdout.strip(), r.stdout.strip() or "desconocido")


def en_raspberry():
    """El boton Apagar nunca apaga una PC: solo la Raspberry."""
    try:
        return "Raspberry Pi" in Path("/proc/device-tree/model").read_text(errors="ignore")
    except OSError:
        return False


def es_id(valor):
    return isinstance(valor, int) and not isinstance(valor, bool)


def administrar(ruta, datos, admin):
    """Rutas de /api/pacientes y /api/usuarios: solo llegan aqui los administradores.
    Devuelve la respuesta, o None si la ruta no existe. Se llama sin `candado` (usa la base de datos)."""
    if ruta == "/api/pacientes/lista":
        return {"ok": True, "pacientes": basedatos.pacientes(), "borrador": basedatos.borrador(admin["id"])[0] is not None}
    if ruta == "/api/pacientes/guardar":
        id_paciente = datos.get("id")
        if id_paciente is not None and not es_id(id_paciente):
            return {"ok": False, "mensaje": "Petición inválida."}
        guardado, error = basedatos.guardar_paciente(id_paciente, datos, admin["usuario"])
        if error:
            return {"ok": False, "campo": error[0], "mensaje": error[1]}
        # en el registro del sistema no van datos del paciente, solo el numero
        if id_paciente is None:
            basedatos.borrar_borrador(admin["id"])  # el registro nuevo ya quedo guardado
        anotar(f"{admin['usuario']} {'edito' if id_paciente else 'agrego'} el registro de paciente #{guardado}")
        return {"ok": True, "id": guardado}
    if ruta == "/api/pacientes/borrar":
        if not (es_id(datos.get("id")) and basedatos.borrar_paciente(datos["id"])):
            return {"ok": False, "mensaje": "Ese registro ya no existe."}
        anotar(f"{admin['usuario']} borro el registro de paciente #{datos['id']}")
        return {"ok": True}
    if ruta == "/api/pacientes/borrar-varios":
        ids = datos.get("ids")
        if not (isinstance(ids, list) and ids and all(es_id(i) for i in ids)):
            return {"ok": False, "mensaje": "Elige al menos un registro."}
        respaldo, borrados = basedatos.borrar_pacientes(ids)
        if not borrados:
            return {"ok": False, "mensaje": "Esos registros ya no existen."}
        anotar(f"{admin['usuario']} borro {borrados} registros de pacientes de una vez (copia previa en web/{respaldo})")
        return {"ok": True, "borrados": borrados}
    # Borrador del registro nuevo: uno por perfil, se guarda solo mientras escribe. No se anota: es muy seguido
    if ruta == "/api/pacientes/borrador":
        datos_borrador, guardado = basedatos.borrador(admin["id"])
        return {"ok": True, "borrador": datos_borrador, "guardado": guardado}
    if ruta == "/api/pacientes/borrador/guardar":
        if not isinstance(datos.get("datos"), dict):
            return {"ok": False, "mensaje": "Petición inválida."}
        return {"ok": True, "guardado": basedatos.guardar_borrador(admin["id"], datos["datos"])}
    if ruta == "/api/pacientes/borrador/borrar":
        basedatos.borrar_borrador(admin["id"])
        return {"ok": True}
    if ruta == "/api/usuarios/lista":
        return {"ok": True, "usuarios": basedatos.usuarios()}
    if ruta not in ("/api/usuarios/rol", "/api/usuarios/activo", "/api/usuarios/clave", "/api/usuarios/borrar"):
        return None

    perfil = basedatos.buscar_usuario(datos["id"]) if es_id(datos.get("id")) else None
    if perfil is None:
        return {"ok": False, "mensaje": "Ese perfil ya no existe."}
    # El propio perfil no se toca desde aqui: asi siempre queda al menos un administrador
    if perfil["id"] == admin["id"]:
        return {"ok": False, "mensaje": "Tu propio perfil no se puede cambiar desde aquí."}
    if ruta == "/api/usuarios/rol":
        if datos.get("rol") not in basedatos.ROLES:
            return {"ok": False, "mensaje": "Ese rol no existe."}
        if perfil["rol"] == "dev" and admin["rol"] != "dev":
            return {"ok": False, "mensaje": "El rol Desarrollador solo lo puede quitar otro Desarrollador."}
        basedatos.cambiar_usuario(perfil["id"], rol=datos["rol"], dev=0)  # dev=0: al cambiar de rol deja de ser Desarrollador
        with candado:
            camilla.cambiar_rol(perfil["id"], datos["rol"])
        anotar(f"{admin['usuario']} cambio el rol de {perfil['usuario']} a {datos['rol']}")
    elif ruta == "/api/usuarios/activo":
        activo = datos.get("activo") is True
        basedatos.cambiar_usuario(perfil["id"], activo=int(activo))
        if not activo:
            with candado:
                camilla.echar(perfil["id"], "perfil desactivado")
        anotar(f"{admin['usuario']} {'activo' if activo else 'desactivo'} el perfil de {perfil['usuario']}")
    elif ruta == "/api/usuarios/clave":
        clave = str(datos.get("clave", ""))
        if error := basedatos.revisar_clave(clave):
            return {"ok": False, "campo": "clave", "mensaje": error}
        basedatos.cambiar_usuario(perfil["id"], clave=clave)
        anotar(f"{admin['usuario']} cambio la contrasena de {perfil['usuario']}")
    else:
        basedatos.borrar_usuario(perfil["id"])
        with candado:
            camilla.echar(perfil["id"], "perfil borrado")
        anotar(f"{admin['usuario']} borro el perfil de {perfil['usuario']}")
    return {"ok": True}


class Manejador(BaseHTTPRequestHandler):
    def do_GET(self):
        # Portal tipo "WiFi de hotel": en la red Camilla los celulares preguntan a
        # sitios como captive.apple.com si hay internet. Se les redirige a la pagina
        # y el celular la abre solo.
        # Ya con sesion iniciada se le dice que si hay internet: asi se queda en la red Camilla y
        # no salta a otra red guardada o a sus datos. Mientras tanto ese equipo no tiene internet
        # (todo lo manda por aqui); al cerrar sesion o tras 60 min sin usarla vuelve a ser portal.
        # Con la IP o con camilla.com (NOMBRES_RED) se entrega la pagina tal cual, sin redirigir.
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        ruta = urlsplit(self.path).path
        if self.connection.getsockname()[0] == IP_RED and host not in (IP_RED, *NOMBRES_RED):
            if ruta in PRUEBAS_INTERNET:
                with candado:
                    con_sesion = camilla.tiene_sesion(self.client_address[0])
                if con_sesion:
                    codigo, cuerpo = PRUEBAS_INTERNET[ruta]
                    return self.responder(codigo, cuerpo, "text/html")
            self.send_response(302)
            self.send_header("Location", f"http://{IP_RED}:{PUERTO_WEB}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if ruta == "/api/estado":
            token = self.headers.get("X-Sesion", "")
            with candado:
                datos = camilla.estado(camilla.sesion_de(token, self.client_address[0]), token)
            self.json(200, datos)
        elif ruta == "/":
            self.responder(200, *paginas.pagina())
        elif archivo := paginas.archivo_publico(ruta):
            self.responder(200, *archivo)
        else:
            self.responder(404, b"No encontrado", "text/plain")

    def do_POST(self):
        ruta = urlsplit(self.path).path
        datos = self.leer_json(LARGOS.get(ruta, LARGO_JSON))
        if datos is None:
            return self.json(400, {"ok": False, "mensaje": "Petición inválida."})
        if ruta == "/api/login":
            return self.login(datos)
        if ruta == "/api/registro":
            return self.registro(datos)
        if ruta == "/api/reanudar":
            return self.reanudar(datos)

        token = self.headers.get("X-Sesion", "")
        llave_salida = None
        with candado:
            sesion = camilla.sesion_de(token, self.client_address[0])
            perfil = dict(sesion) if sesion else None  # copia: la base de datos se usa sin el candado
            if ruta == "/api/paro":  # el paro lo puede mandar cualquiera, aunque no haya iniciado sesion
                ok, mensaje = camilla.cambiar_paro(datos.get("activo") is True,
                                                   sesion["usuario"] if sesion else f"alguien en {self.client_address[0]}")
            elif sesion is None:
                return self.json(401, {"ok": False, "mensaje": "Tu sesión terminó. Vuelve a iniciar sesión."})
            elif ruta == "/api/logout":
                ok, mensaje = True, None
                llave_salida = sesion["llave"]  # salir a proposito: el equipo deja de entrar solo
                camilla.cerrar(token, "salio")
            elif ruta in ACCIONES:
                ok, mensaje = ACCIONES[ruta](camilla, datos, sesion, token)
            elif ruta == "/api/depuracion":
                if perfil["rol"] != "dev":
                    return self.json(403, {"ok": False, "mensaje": "Solo el perfil Desarrollador."})
                ok, depuracion = None, camilla.depuracion()
            elif ruta in ("/api/dev/red", "/api/dev/borrar"):
                if perfil["rol"] != "dev":
                    return self.json(403, {"ok": False, "mensaje": "Solo el perfil Desarrollador."})
                if ruta == "/api/dev/red":
                    ok, mensaje = camilla.cambiar_red(perfil["usuario"], datos.get("accion"))
                else:
                    ok = None  # la base de datos se borra fuera del candado
            elif ruta in ("/api/manual", "/api/pin/abrir", "/api/pin/crear", "/api/pin/cerrar", "/api/pin/seguir"):
                ok = None  # el archivo y el PIN se leen fuera del candado
            elif not ruta.startswith(("/api/pacientes/", "/api/usuarios/")):
                return self.responder(404, b"No encontrado", "text/plain")
            elif perfil["rol"] not in basedatos.ADMINS:
                return self.json(403, {"ok": False, "mensaje": "Solo un administrador puede entrar aquí."})
            elif con_pin(sesion) and time.monotonic() >= sesion["abierto_hasta"]:
                return self.json(200, {"ok": False, "bloqueado": True, "mensaje": "Registros está bloqueado. Ingresa tu PIN."})
            else:
                ok = None
                if con_pin(sesion):  # se usa: sigue abierto
                    sesion["abierto_hasta"] = time.monotonic() + REGISTROS_ABIERTO
        if ok is None:
            if ruta == "/api/depuracion":
                return self.json(200, dict(depuracion, ok=True, red=estado_red()))
            if ruta == "/api/dev/borrar":
                return self.borrar_todo(datos, perfil)
            if ruta == "/api/manual":
                return self.manual(datos, perfil)
            if ruta.startswith("/api/pin/"):
                return self.pin(ruta, datos, sesion)
            if ruta == "/api/pacientes/excel":
                return self.excel(datos, perfil)
            respuesta = administrar(ruta, datos, perfil)
            if respuesta is None:
                return self.responder(404, b"No encontrado", "text/plain")
            return self.json(200, respuesta)
        if llave_salida:
            basedatos.borrar_llave(llave_salida)
        self.json(200, {"ok": ok, "mensaje": mensaje})

    def login(self, datos):
        usuario, clave = str(datos.get("usuario", "")).strip(), str(datos.get("clave", ""))
        if not usuario or not clave:
            return self.json(200, {"ok": False, "mensaje": "Escribe tu usuario y tu contraseña."})
        perfil = basedatos.comprobar(usuario, clave)  # lento a proposito: fuera del candado
        if perfil is None:
            time.sleep(1)  # frena a quien intente adivinarla
            anotar(f"contrasena incorrecta (usuario {usuario[:30]!r})")
            return self.json(200, {"ok": False, "mensaje": "Usuario o contraseña incorrectos."})
        if not perfil["activo"]:
            return self.json(200, {"ok": False, "mensaje": "Tu perfil está desactivado. Habla con el administrador."})
        self.ajustar_hora(datos, perfil)
        # "Recordar este equipo": llave nueva. Sin marcarlo se anulan las de otros equipos:
        # el perfil paso a este, y la tablet no debe volver a entrar sola y sacarlo
        if datos.get("recordar") is True:
            llave = basedatos.crear_llave(perfil["id"])
            self.abrir_sesion(perfil, llave)
        else:
            basedatos.borrar_llaves(perfil["id"])
            self.abrir_sesion(perfil)

    def reanudar(self, datos):
        """Equipo recordado (la tablet de control): vuelve a entrar con su llave, sin contrasena.
        Pasa si Android cerro la pestana o si se reinicio la Raspberry."""
        llave = datos.get("llave")
        perfil = basedatos.usar_llave(llave)
        if perfil is None:
            return self.json(200, {"ok": False, "mensaje": "Este equipo ya no está recordado. Inicia sesión."})
        self.ajustar_hora(datos, perfil)  # despues de un reinicio de la Raspberry, el primero en llegar suele ser la tablet
        anotar(f"{perfil['usuario']} volvio a entrar (equipo recordado)")
        self.abrir_sesion(perfil, llave, nueva=False)

    def registro(self, datos):
        # Cualquiera puede crear su perfil: entra como fisioterapeuta
        perfil, error = basedatos.crear_usuario(datos.get("usuario"), datos.get("nombre"), datos.get("clave"))
        if error:
            return self.json(200, {"ok": False, "campo": error[0], "mensaje": error[1]})
        self.ajustar_hora(datos, perfil)
        anotar(f"{perfil['usuario']} creo su perfil")
        self.abrir_sesion(perfil)

    def ajustar_hora(self, datos, perfil):
        """La Raspberry no tiene reloj propio: toma la hora del equipo que entra (ver reloj.py)."""
        corregido = reloj.ajustar(datos.get("hora"))
        if corregido is not None:
            anotar(f"hora de la camilla corregida {corregido:+.0f} s con el equipo de {perfil['usuario']}")

    def abrir_sesion(self, perfil, llave=None, nueva=True):
        """llave: la del equipo recordado. Si es nueva se le entrega a la pagina para que la guarde.
        nueva=False: entro con la llave (sin contrasena), y Registros empieza cerrado."""
        huella = basedatos.huella(llave) if llave else None
        pin = basedatos.tiene_pin(perfil["id"]) if huella else False  # el PIN es del perfil: sigue tras "Salir"
        with candado:
            token = camilla.entrar(perfil, huella, con_clave=nueva, pin=pin)
            control = camilla.control()
        respuesta = {"ok": True, "sesion": token, "usuario": perfil["usuario"], "nombre": perfil["nombre"],
                     "rol": perfil["rol"], "control": control}
        if llave and nueva:
            respuesta["llave"] = llave
        self.json(200, respuesta)

    def borrar_todo(self, datos, dev):
        """Perfil Desarrollador: borra pacientes y perfiles, menos el suyo, con copia previa del archivo."""
        if datos.get("confirmar") != "BORRAR":
            return self.json(200, {"ok": False, "mensaje": "Escribe BORRAR para confirmar."})
        respaldo, pacientes, otros = basedatos.borrar_todo_menos(dev["id"])
        with candado:
            for id_usuario in otros:
                camilla.echar(id_usuario, "perfil borrado")
        anotar(f"{dev['usuario']} borro la base de datos: {pacientes} pacientes y {len(otros)} perfiles (copia en web/{respaldo})")
        return self.json(200, {"ok": True, "mensaje": f"Se borraron {pacientes} registros de pacientes y {len(otros)} "
                                                  f"perfiles. Copia previa: web/{respaldo}"})

    def excel(self, datos, admin):
        """Los registros pedidos (los que se ven en la tabla, en ese orden) como archivo .xlsx."""
        ids = datos.get("ids")
        if not (isinstance(ids, list) and ids and all(es_id(i) for i in ids)):
            return self.json(200, {"ok": False, "mensaje": "No hay registros para descargar."})
        por_id = {p["id"]: p for p in basedatos.pacientes()}
        elegidos = [por_id[i] for i in dict.fromkeys(ids) if i in por_id]
        if not elegidos:
            return self.json(200, {"ok": False, "mensaje": "Esos registros ya no existen."})
        anotar(f"{admin['usuario']} descargo {len(elegidos)} registros de pacientes en Excel")
        nombre = f"registros-{reloj.texto('%Y-%m-%d')}.xlsx"
        self.responder(200, excel.crear(elegidos), excel.TIPO,
                       {"Content-Disposition": f'attachment; filename="{nombre}"', "Cache-Control": "no-store"})

    def pin(self, ruta, datos, sesion):
        """PIN del perfil, que se pide en un equipo recordado. `sesion` es la de la camilla (se cambia con el candado tomado).
        abrir {pin}: abre Registros y Usuarios. crear {pin, clave?}: PIN nuevo; pide la contrasena
        si la sesion no entro con ella. cerrar: los cierra ya. seguir: hubo actividad, siguen abiertos."""
        if not con_pin(sesion):
            return self.json(200, {"ok": False, "mensaje": "Este equipo no usa PIN."})
        ahora = time.monotonic()
        if ruta == "/api/pin/cerrar":
            with candado:
                sesion["abierto_hasta"] = 0.0
            return self.json(200, {"ok": True})
        if ruta == "/api/pin/seguir":
            with candado:
                abierto = ahora < sesion["abierto_hasta"]
                if abierto:
                    sesion["abierto_hasta"] = ahora + REGISTROS_ABIERTO
            return self.json(200, {"ok": abierto})
        if ruta not in ("/api/pin/abrir", "/api/pin/crear"):
            return self.responder(404, b"No encontrado", "text/plain")

        pin = str(datos.get("pin", ""))
        if not re.fullmatch(r"\d{4}", pin):
            return self.json(200, {"ok": False, "campo": "pin", "mensaje": "El PIN debe tener 4 dígitos."})
        huella = sesion["llave"]

        if ruta == "/api/pin/crear":
            if not sesion["con_clave"] and basedatos.comprobar(sesion["usuario"], str(datos.get("clave", ""))) is None:
                time.sleep(1)  # frena a quien intente adivinarla
                return self.json(200, {"ok": False, "campo": "clave", "mensaje": "Contraseña incorrecta."})
            if not basedatos.guardar_pin(sesion["id"], pin):
                return self.json(200, {"ok": False, "mensaje": "Tu perfil ya no existe. Vuelve a iniciar sesión."})
            with candado:
                sesion.update(pin=True, abierto_hasta=time.monotonic() + REGISTROS_ABIERTO)
                camilla.intentos_pin.pop(huella, None)
            anotar(f"{sesion['usuario']} creo su PIN de Registros")
            return self.json(200, {"ok": True})

        with candado:
            intentos = camilla.intentos_pin.setdefault(huella, {"fallos": 0, "tandas": 0, "espera": 0.0})
            if ahora < intentos["espera"]:
                faltan = int(intentos["espera"] - ahora) + 1
                return self.json(200, {"ok": False, "mensaje": f"Demasiados intentos. Intenta de nuevo en {duracion(faltan)}."})
        if not sesion["pin"]:
            return self.json(200, {"ok": False, "sin_pin": True, "mensaje": "Todavía no tienes PIN."})
        bueno = basedatos.comprobar_pin(sesion["id"], pin)  # lento a proposito: fuera del candado
        with candado:
            if bueno:
                camilla.intentos_pin.pop(huella, None)
                sesion["abierto_hasta"] = time.monotonic() + REGISTROS_ABIERTO
                return self.json(200, {"ok": True})
            intentos["fallos"] += 1
            if intentos["fallos"] >= PIN_INTENTOS:
                espera = min(PIN_ESPERA * 2 ** intentos["tandas"], 3600)
                intentos.update(fallos=0, tandas=intentos["tandas"] + 1, espera=time.monotonic() + espera)
                anotar(f"PIN equivocado {PIN_INTENTOS} veces en el equipo de {sesion['usuario']}: espera {espera} s")
                return self.json(200, {"ok": False, "campo": "pin",
                                       "mensaje": f"PIN incorrecto. Demasiados intentos: intenta de nuevo en {duracion(espera)}."})
        return self.json(200, {"ok": False, "campo": "pin", "mensaje": "PIN incorrecto."})

    def manual(self, datos, perfil):
        """Manual en PDF. El de usuario lo baja cualquiera con sesion; el tecnico, solo un administrador."""
        archivo, roles = MANUALES.get(str(datos.get("tipo")), (None, ()))
        if archivo is None:
            return self.json(200, {"ok": False, "mensaje": "Ese manual no existe."})
        if perfil["rol"] not in roles:
            return self.json(403, {"ok": False, "mensaje": "Solo un administrador puede descargar este manual."})
        try:
            contenido = (CARPETA_MANUALES / archivo).read_bytes()
        except OSError:
            return self.json(200, {"ok": False, "mensaje": "Ese manual todavía no está disponible."})
        anotar(f"{perfil['usuario']} descargo el manual {datos['tipo']}")
        self.responder(200, contenido, "application/pdf",
                       {"Content-Disposition": f'attachment; filename="{archivo}"', "Cache-Control": "no-store"})

    def leer_json(self, limite):
        try:
            largo = int(self.headers.get("Content-Length") or 0)
            if largo > limite:
                return None
            datos = json.loads(self.rfile.read(largo) or b"{}")
        except ValueError:
            return None
        return datos if isinstance(datos, dict) else None

    def log_request(self, code="-", size="-"):
        # una peticion ilegible (por ejemplo HTTPS a este puerto) todavia no tiene self.path
        if not urlsplit(getattr(self, "path", "")).path.startswith(SILENCIO):  # la pagina consulta /api/estado cada segundo
            super().log_request(code, size)

    def json(self, codigo, datos):
        self.responder(codigo, json.dumps(datos, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def responder(self, codigo, cuerpo, tipo, cabeceras=None):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        if tipo.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        for nombre, valor in (cabeceras or {}).items():
            self.send_header(nombre, valor)
        self.end_headers()
        self.wfile.write(cuerpo)


if __name__ == "__main__":
    paginas.pagina()  # si falta un parcial, que falle aqui y no con la primera visita
    basedatos.iniciar()
    if not basedatos.hay_admin():
        print("Aviso: no hay administrador. Crea tu perfil en la pagina y luego:  python3 web/basedatos.py admin TU_USUARIO")
    camilla.hardware = hardware.Simulador() if "--simulador" in sys.argv else hardware.Esp32Serial(anotar)
    camilla.hardware.iniciar()
    threading.Thread(target=vigilar, daemon=True).start()
    print(f"Pagina en http://localhost:{PUERTO_WEB}" + (" (simulador: no mueve motores)" if camilla.hardware.simulado else ""))
    ThreadingHTTPServer(("0.0.0.0", PUERTO_WEB), Manejador).serve_forever()
