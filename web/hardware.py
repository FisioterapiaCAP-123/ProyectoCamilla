"""Puente entre el servidor y los motores.

Simulador: sin placa, no mueve nada (para desarrollar con --simulador). Simula los
    sensores de angulo de cabeza y piernas, que cambian mientras la seccion se mueve.
Esp32Serial: habla con esp32/main.py por USB.

estado()["sensores"]: {"piernas": {"angulo": 12.5 o None, "estado": "ok"|"falla"|"sincal"|"plano"|"poco"}},
solo de las secciones con sensor de angulo (MPU6050).
estado()["sensores"][s]["puntos"]: cuantos puntos tiene su tabla de correccion.
estado()["calibracion"]: {"piernas": {"n": 3, "texto": "punto: punto 29.43 -> 30.0 (4 en la tabla)"}}, el
ultimo aviso del ESP32 al calibrar cada sensor; n sube con cada aviso nuevo.
estado()["rangos"]: {"piernas": [0.0, 89.0]}, rango calibrado de cada sensor (tabla de correccion del
ESP32), guardado tambien en la Raspberry: sigue aunque el ESP32 no este conectado.
estado()["altura"]: {"pasos": 120, "centro": True, "topes": {"abajo": -4000|None, "arriba": 3800|None},
"modo": "auto"|"manual"}, o None si el ESP32 no informa pasos (main.py viejo o sin stepper).

Ningun metodo espera al puerto: mover() y parar() solo dejan la orden lista y un
hilo propio la envia, porque se llaman con `candado` tomado.
"""
import json
import math
import os
import threading
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None

SECCIONES = ("altura", "cabeza", "piernas")
ESTADOS_SENSOR = ("falla", "sincal", "plano", "poco")  # sin angulo: no responde, sin calibrar, falta "subido", subido muy cerca
BAUDIOS = 115200
CADA_ORDEN = 0.2  # segundos entre repeticiones: el ESP32 para si pasan 0.5 s sin recibir una
SILENCIO_MAXIMO = 1.0  # segundos sin respuesta para dar al ESP32 por desconectado
SILENCIO_REABRIR = 3.0  # segundos sin respuesta para cerrar y reabrir el puerto: Linux puede dejarlo mudo sin dar error
ESPERA_ARRANQUE = 6.0  # al abrir el puerto la placa se reinicia: tiempo para su primera respuesta
ESPERA_REINTENTO = 2.0  # segundos entre intentos de abrir el puerto
CHIPS_USB = {0x10C4, 0x1A86, 0x0403}  # conversores de las placas ESP32: CP210x, CH340 y FTDI
ARCHIVO_RANGOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rangos_sensores.json")


class Simulador:
    simulado = True
    GRADOS_POR_SEGUNDO = {"cabeza": 3.0, "piernas": 4.0}
    RANGO = {"cabeza": (-30.0, 70.0), "piernas": (0.0, 45.0)}
    CALIBRACION_MINIMA = 15  # grados, igual que en esp32/main.py

    PASOS_POR_SEGUNDO = 450  # altura: un poco menos que los 500 del ESP32, por la rampa
    PASOS_FISICOS = (-5000, 5000)  # donde se trabaria la altura simulada

    def __init__(self):
        self.real = {s: 0.0 for s in self.RANGO}  # angulo "fisico" de cada seccion
        self.cero = {s: 0.0 for s in self.RANGO}  # donde se guardo "plano"
        self.calibrado = {s: "ok" for s in self.RANGO}
        self.tabla = {s: [] for s in self.RANGO}  # grados reales de los puntos guardados
        self.calibracion = {}
        self.marcha = None  # (seccion, direccion, desde)
        # altura con centro y topes ya puestos, como quedaria tras calibrarla
        self.altura = {"pasos": 0.0, "centro": True, "topes": {"abajo": -4000, "arriba": 4000}, "manual": False}

    def iniciar(self):
        pass

    def disponible(self, seccion):
        return True

    def avanzar(self):
        if not self.marcha:
            return
        seccion, direccion, desde = self.marcha
        ahora = time.monotonic()
        if seccion in self.real:
            minimo, maximo = self.RANGO[seccion]
            cambio = direccion * self.GRADOS_POR_SEGUNDO[seccion] * (ahora - desde)
            self.real[seccion] = max(minimo, min(maximo, self.real[seccion] + cambio))
        elif seccion == "altura" and direccion == 0:  # M altura 0: va sola al centro y para ahi
            a = self.altura
            if a["centro"] and not a["manual"]:
                andado = self.PASOS_POR_SEGUNDO * (ahora - desde)
                a["pasos"] = max(0.0, a["pasos"] - andado) if a["pasos"] > 0 else min(0.0, a["pasos"] + andado)
        elif seccion == "altura" and not self.altura["manual"]:
            a = self.altura
            minimo, maximo = self.PASOS_FISICOS
            if a["centro"]:  # como el ESP32: no pasa de los topes
                minimo = a["topes"]["abajo"] if a["topes"]["abajo"] is not None else minimo
                maximo = a["topes"]["arriba"] if a["topes"]["arriba"] is not None else maximo
            a["pasos"] = max(minimo, min(maximo, a["pasos"] + direccion * self.PASOS_POR_SEGUNDO * (ahora - desde)))
        self.marcha = (seccion, direccion, ahora)

    def mover(self, seccion, direccion):
        self.avanzar()
        if not self.marcha or self.marcha[:2] != (seccion, direccion):
            self.marcha = (seccion, direccion, time.monotonic())

    def parar(self):
        self.avanzar()
        self.marcha = None

    def poner_paro(self, activo):
        pass  # el servidor ya bloquea el movimiento

    def calibrar(self, seccion, posicion):
        """plano, subido, borrar o "punto 30", como el ESP32 (sin esperar los 3 s)."""
        self.avanzar()
        if posicion == "plano":
            self.cero[seccion] = self.real[seccion]
            self.calibrado[seccion] = "plano"
            self.tabla[seccion] = []
            texto = "plano: plano guardado"
        elif posicion == "borrar":
            self.tabla[seccion] = []
            texto = "borrar: tabla borrada"
        elif posicion.startswith("punto "):
            if self.calibrado[seccion] != "ok":
                texto = "punto: no se guardo (%s)" % self.calibrado[seccion]
            else:
                real = float(posicion.split()[1])
                self.tabla[seccion] = sorted([r for r in self.tabla[seccion] if abs(r - real) >= 1] + [real])
                texto = "punto: punto %.2f -> %.1f (%d en la tabla)" % (self.real[seccion] - self.cero[seccion], real,
                                                                        len(self.tabla[seccion]))
        elif self.calibrado[seccion] != "sincal":
            lejos = abs(self.real[seccion] - self.cero[seccion]) >= self.CALIBRACION_MINIMA
            self.calibrado[seccion] = "ok" if lejos else "poco"
            self.tabla[seccion] = []
            texto = "subido: subido guardado" if lejos else "subido: no se guardo (poco)"
        else:
            texto = "subido: no se guardo (sincal)"
        n = self.calibracion.get(seccion, {}).get("n", 0) + 1
        self.calibracion[seccion] = {"n": n, "texto": texto}

    def ajustar_altura(self, accion):
        """Igual que ajustar_altura() de esp32/main.py."""
        self.avanzar()
        a = self.altura
        moviendo = bool(self.marcha and self.marcha[0] == "altura")
        if accion == "manual":
            if moviendo:
                self.marcha = None
            a["manual"], a["centro"] = True, False
        elif moviendo:
            return
        elif accion == "auto":
            a["manual"] = False
        elif a["manual"]:
            return
        elif accion == "centro":
            a["pasos"], a["centro"] = 0.0, True
        elif accion == "borrar":
            a["topes"] = {"abajo": None, "arriba": None}
        elif accion == "arriba" and a["centro"] and a["pasos"] >= 1:
            a["topes"]["arriba"] = int(round(a["pasos"]))
        elif accion == "abajo" and a["centro"] and a["pasos"] <= -1:
            a["topes"]["abajo"] = int(round(a["pasos"]))

    def depuracion(self):
        return {"puerto": "simulador", "ultima_orden": str(self.marcha[:2]) if self.marcha else "",
                "ultima_respuesta": "", "hace_ms": 0}

    def estado(self):
        self.avanzar()
        sensores = {s: {"angulo": round(self.real[s] - self.cero[s], 1) if self.calibrado[s] == "ok" else None,
                        "estado": self.calibrado[s], "puntos": len(self.tabla[s])} for s in self.RANGO}
        rangos = {s: ([t[0], t[-1]] if len(t) >= 2 and t[-1] - t[0] >= 5 else list(self.RANGO[s]))
                  for s, t in self.tabla.items()}
        a = self.altura
        altura = {"pasos": int(round(a["pasos"])), "centro": a["centro"], "topes": dict(a["topes"]),
                  "modo": "manual" if a["manual"] else "auto"}
        return {"conectado": True, "secciones": list(SECCIONES), "sensores": sensores,
                "rangos": rangos, "calibracion": {s: dict(v) for s, v in self.calibracion.items()}, "altura": altura}


def comprobacion(texto):
    suma = 0
    for letra in texto.encode():
        suma ^= letra
    return f"{suma:02X}"


def con_comprobacion(texto):
    return f"{texto}*{comprobacion(texto)}\n".encode()


def leer_angulo(valor):
    """"12.5" -> angulo; "sincal", "plano"... -> por que no hay angulo."""
    if valor in ESTADOS_SENSOR:
        return {"angulo": None, "estado": valor}
    try:
        angulo = float(valor)
    except ValueError:
        return {"angulo": None, "estado": "falla"}
    if not math.isfinite(angulo):
        return {"angulo": None, "estado": "falla"}
    return {"angulo": round(angulo, 1), "estado": "ok"}


def leer_topes(valor):
    """ "-4000:3800", "-:3800" o "no" -> {"abajo": -4000|None, "arriba": 3800|None}."""
    abajo, _, arriba = valor.partition(":")
    topes = {}
    for lado, texto in (("abajo", abajo), ("arriba", arriba)):
        try:
            topes[lado] = int(texto)
        except ValueError:
            topes[lado] = None
    return topes


def leer_altura(campos):
    """Los pasos de la altura de la linea E, o None si no vienen (main.py viejo o sin stepper)."""
    try:
        pasos = int(campos["pasos_altura"])
    except (KeyError, ValueError):
        return None
    return {"pasos": pasos, "centro": campos.get("centro_altura") == "si",
            "topes": leer_topes(campos.get("topes_altura", "no")),
            "modo": "manual" if campos.get("modo_altura") == "manual" else "auto"}


def leer_rango(valor):
    """ "0:89" -> [0.0, 89.0], o None si no sirve (al menos 5 grados entre los dos)."""
    minimo, _, maximo = valor.partition(":")
    try:
        rango = [float(minimo), float(maximo)]
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in rango) or rango[1] - rango[0] < 5:
        return None
    return rango


def leer_respuesta(linea):
    """Lo que informa una linea "E cabeza=detenido ang_piernas=12.5 rango_piernas=0:89 pasos_altura=120 ...*XX",
    o None si no es valida: {"secciones": ["cabeza", ...], "sensores": {"piernas": {"angulo": 12.5, "estado": "ok"}},
    "rangos": {"piernas": [0.0, 89.0]}, "altura": {"pasos", "centro", "topes", "modo"} o None}."""
    texto, separador, suma = linea.strip().rpartition("*")
    if not separador or not texto.startswith("E ") or suma != comprobacion(texto):
        return None
    secciones, sensores, rangos, campos = [], {}, {}, {}
    for parte in texto.split(" ")[1:]:
        clave, _, valor = parte.partition("=")
        campos[clave] = valor
        if clave in SECCIONES:
            secciones.append(clave)
        elif clave.startswith("ang_") and clave[4:] in SECCIONES:
            sensores[clave[4:]] = leer_angulo(valor)
        elif clave.startswith("rango_") and clave[6:] in SECCIONES and leer_rango(valor):
            rangos[clave[6:]] = leer_rango(valor)
    for seccion, sensor in sensores.items():
        try:
            sensor["puntos"] = int(campos.get("puntos_" + seccion, 0))
        except ValueError:
            sensor["puntos"] = 0
    paro = {"si": True, "no": False}.get(campos.get("paro"))  # None: main.py viejo, sin orden Z
    return {"secciones": secciones, "sensores": sensores, "rangos": rangos, "altura": leer_altura(campos),
            "paro": paro}


def leer_aviso(linea):
    """ "# piernas punto: punto 29.43 -> 30.0 (4 en la tabla)" -> ("piernas", "punto: punto 29.43 ..."), o None."""
    partes = linea.strip().split(" ", 2)
    if len(partes) < 3 or partes[0] != "#" or partes[1] not in ("cabeza", "piernas") or ":" not in partes[2]:
        return None
    return partes[1], partes[2][:120]


class Rangos:
    """Rango calibrado de cada sensor, copiado en la Raspberry (rangos_sensores.json): la pagina
    lo tiene aunque el ESP32 no este conectado. Se reemplaza cuando el ESP32 informa uno distinto."""

    def __init__(self, ruta, anotar):
        self.ruta = ruta
        self.anotar = anotar
        self.candado = threading.Lock()  # lo escribe el hilo del puerto y lo leen las peticiones
        try:
            with open(ruta, encoding="utf-8") as archivo:
                datos = json.load(archivo)
            self.rangos = {s: [float(r[0]), float(r[1])] for s, r in datos.items() if s in SECCIONES}
        except (OSError, ValueError, TypeError, IndexError, AttributeError):
            self.rangos = {}

    def recibir(self, nuevos):
        cambios = {s: r for s, r in nuevos.items() if self.rangos.get(s) != r}
        if not cambios:
            return
        with self.candado:
            self.rangos = dict(self.rangos, **cambios)
        for seccion, (minimo, maximo) in cambios.items():
            self.anotar(f"rango calibrado de {seccion}: {minimo:g} a {maximo:g} grados")
        temporal = self.ruta + ".tmp"
        try:
            with open(temporal, "w", encoding="utf-8") as archivo:
                json.dump(self.rangos, archivo)
            os.replace(temporal, self.ruta)
        except OSError as error:
            self.anotar(f"no se pudo guardar {self.ruta}: {error}")

    def copia(self):
        with self.candado:
            return {s: list(r) for s, r in self.rangos.items()}


class Esp32Serial:
    simulado = False

    def __init__(self, anotar):
        self.anotar = anotar
        self.bloqueo = threading.Lock()
        self.despertar = threading.Event()
        self.orden = None  # (seccion, direccion) mientras un motor deba seguir en marcha
        self.pendiente_parar = False
        self.calibraciones = []  # [(seccion, "plano"|"subido")] por mandar, una por vez
        self.ajustes = []  # ordenes de la altura ("T altura centro", "A altura manual"...) por mandar
        self.secciones = []
        self.sensores = {}  # lo ultimo que dijo el ESP32 de cada sensor de angulo
        self.rangos = Rangos(ARCHIVO_RANGOS, anotar)
        self.calibracion = {}  # ultimo aviso del ESP32 al calibrar cada sensor: {"n", "texto"}
        self.paro = False  # PARO de la app: el ESP32 tambien lo guarda (orden Z) y no obedece M
        self.paro_esp = None  # lo que dice la linea E (None: aun no se sabe o main.py viejo)
        self.avisado_sensor = {}  # ultimo estado de cada sensor anotado en el registro
        self.altura = None  # pasos, centro, topes y modo de la altura, si el ESP32 los informa
        self.avisado_altura = None  # lo ultimo anotado de la altura (sin los pasos, que cambian todo el tiempo)
        self.puerto = None  # para la depuracion: puerto abierto, ultima linea enviada y ultima respuesta
        self.ultima_orden = ""
        self.ultima_respuesta = ""
        self.visto = None  # cuando llego la ultima respuesta valida
        self.avisado = None  # ultimo estado anotado en el registro

    def iniciar(self):
        if serial is None:
            self.anotar("falta pyserial: sudo apt install python3-serial")
            return
        threading.Thread(target=self.trabajar, daemon=True).start()

    # ---------- lo que usa el servidor ----------
    def vivo(self):
        return self.visto is not None and time.monotonic() - self.visto < SILENCIO_MAXIMO

    def disponible(self, seccion):
        return self.vivo() and seccion in self.secciones

    def mover(self, seccion, direccion):
        """direccion 1 o -1; ("altura", 0) = vuelve sola al centro (M altura 0)."""
        with self.bloqueo:
            cambio = self.orden != (seccion, direccion)
            self.orden = (seccion, direccion)
        if cambio:
            self.despertar.set()

    def parar(self):
        with self.bloqueo:
            self.orden = None
            self.pendiente_parar = True
        self.despertar.set()

    def depuracion(self):
        visto = self.visto
        return {"puerto": self.puerto, "paro_esp32": self.paro_esp,
                "ultima_orden": self.ultima_orden, "ultima_respuesta": self.ultima_respuesta,
                "hace_ms": None if visto is None else int((time.monotonic() - visto) * 1000)}

    def poner_paro(self, activo):
        """El PARO de la app tambien queda en el ESP32: con el no obedece ningun M (salvo M altura 0)."""
        with self.bloqueo:
            self.paro = activo
        self.despertar.set()

    def calibrar(self, seccion, posicion):
        with self.bloqueo:
            self.calibraciones.append((seccion, posicion))
        self.despertar.set()

    def ajustar_altura(self, accion):
        """centro, arriba, abajo, borrar (orden T) o manual, auto (orden A)."""
        letra = "A" if accion in ("manual", "auto") else "T"
        with self.bloqueo:
            self.ajustes.append(f"{letra} altura {accion}")
        self.despertar.set()

    def estado(self):
        vivo = self.vivo()
        return {"conectado": vivo, "secciones": list(self.secciones) if vivo else [],
                "sensores": dict(self.sensores) if vivo else {}, "rangos": self.rangos.copia(),
                "calibracion": dict(self.calibracion),
                "altura": self.altura if vivo else None}

    # ---------- hilo del puerto ----------
    def buscar_puerto(self):
        elegido = os.environ.get("CAMILLA_PUERTO")
        if elegido:
            return elegido
        return next((p.device for p in list_ports.comports() if p.vid in CHIPS_USB), None)

    def abrir(self):
        while True:
            ruta = self.buscar_puerto()
            if ruta:
                puerto = serial.Serial()
                puerto.port = ruta
                puerto.baudrate = BAUDIOS
                puerto.timeout = 0
                puerto.write_timeout = 0.5
                puerto.exclusive = True  # si Thonny lo tiene abierto, no se comparte
                puerto.dtr = False  # con estas dos lineas en alto la placa se queda reiniciando
                puerto.rts = False
                try:
                    puerto.open()
                    return puerto
                except OSError as error:
                    self.avisar(f"no se pudo abrir el puerto del ESP32 ({ruta}): {error}")
            else:
                self.avisar("no se encontro el ESP32 en ningun puerto USB")
            time.sleep(ESPERA_REINTENTO)

    def anotar_sensores(self):
        """Deja en el registro cuando un sensor de angulo cambia de estado (no cada lectura)."""
        for seccion, sensor in self.sensores.items():
            if self.avisado_sensor.get(seccion) != sensor["estado"]:
                self.avisado_sensor[seccion] = sensor["estado"]
                self.anotar(f"sensor de angulo de {seccion}: {sensor['estado']}")

    def anotar_altura(self):
        """Deja en el registro cuando cambia el modo, el centro o los topes de la altura."""
        if self.altura is None:
            return
        resumen = (self.altura["modo"], self.altura["centro"], tuple(self.altura["topes"].values()))
        if resumen != self.avisado_altura:
            self.avisado_altura = resumen
            topes = self.altura["topes"]
            self.anotar(f"altura: {self.altura['modo']}, {'con' if self.altura['centro'] else 'sin'} centro, "
                        f"topes {topes['abajo']} / {topes['arriba']}, en {self.altura['pasos']} pasos")

    def avisar(self, texto):
        if texto != self.avisado:
            self.avisado = texto
            self.anotar(texto)

    def siguiente_linea(self):
        with self.bloqueo:
            if self.pendiente_parar:
                self.pendiente_parar = False
                return con_comprobacion("X")
            if self.paro_esp is not None and self.paro_esp != self.paro:  # tambien tras reiniciarse el ESP32
                return con_comprobacion("Z 1" if self.paro else "Z 0")
            if self.calibraciones:
                seccion, posicion = self.calibraciones.pop(0)
                return con_comprobacion(f"C {seccion} {posicion}")
            if self.ajustes:
                return con_comprobacion(self.ajustes.pop(0))
            if self.orden:
                return con_comprobacion(f"M {self.orden[0]} {self.orden[1]}")
        return con_comprobacion("P")

    def atender(self, puerto):
        self.puerto = puerto.port
        recibido = b""
        proxima = 0.0
        limite = time.monotonic() + ESPERA_ARRANQUE  # sin respuesta valida hasta aqui, se reabre el puerto
        while True:
            cambio = self.despertar.wait(0.02)
            self.despertar.clear()
            ahora = time.monotonic()
            if cambio or ahora >= proxima:
                linea = self.siguiente_linea()
                puerto.write(linea)
                self.ultima_orden = linea.decode("ascii", "replace").strip()
                proxima = ahora + CADA_ORDEN
            if puerto.in_waiting:
                recibido += puerto.read(puerto.in_waiting)
            *lineas, recibido = recibido.split(b"\n")
            recibido = recibido[-256:]  # ruido sin fin de linea: no se acumula
            for linea in lineas:
                aviso = leer_aviso(linea.decode("ascii", "ignore"))
                if aviso is not None:
                    seccion, texto = aviso
                    n = self.calibracion.get(seccion, {}).get("n", 0) + 1
                    self.calibracion = dict(self.calibracion, **{seccion: {"n": n, "texto": texto}})
                    self.anotar(f"sensor de {seccion}: {texto}")
                    continue
                respuesta = leer_respuesta(linea.decode("ascii", "ignore"))
                if respuesta is not None:
                    self.secciones = respuesta["secciones"]
                    self.sensores = respuesta["sensores"]
                    self.altura = respuesta["altura"]
                    self.rangos.recibir(respuesta["rangos"])
                    self.paro_esp = respuesta["paro"]
                    self.ultima_respuesta = linea.decode("ascii", "replace").strip()
                    self.visto = time.monotonic()
                    limite = self.visto + SILENCIO_REABRIR
                    self.avisar(f"ESP32 conectado en {puerto.port}: {', '.join(self.secciones)}")
                    self.anotar_sensores()
                    self.anotar_altura()
            if self.visto is not None and not self.vivo():
                self.avisar("el ESP32 dejo de responder")
            if ahora >= limite:
                raise OSError("dejo de responder" if self.visto is not None
                              else "no respondio al abrir el puerto (revisa que tenga cargado esp32/main.py)")

    def trabajar(self):
        while True:
            puerto = self.abrir()
            try:
                self.atender(puerto)
            except Exception as error:  # el cable se desconecto o el puerto fallo: se vuelve a intentar
                self.visto = None
                self.puerto = None
                self.avisar(f"se perdio la conexion con el ESP32: {error}")
            finally:
                try:
                    puerto.close()
                except OSError:
                    pass
            time.sleep(ESPERA_REINTENTO)
