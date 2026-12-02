"""Calibracion fina de los MPU6050 (piernas y cabeza) con el nivel del celular.

Habla directo con el ESP32 por USB: el servidor no debe estar usando el puerto.
Mueve la seccion con el teclado, mide el ruido, guarda plano/subido, arma la tabla
de correccion y verifica contra el celular. Deja un informe CSV en esp32/informes_calibracion.

Uso (Windows): python esp32/calibrar_mpu.py [COM4]             menu con teclado
               python esp32/calibrar_mpu.py COM4 ORDEN ...    una orden suelta (ver "ayuda")
"""
import collections
import csv
import msvcrt
import os
import queue
import statistics
import sys
import threading
import time

import serial

MOVER_S = 0.6           # cada tecla mueve este tiempo; mantenerla = movimiento continuo
CALIBRAR_S = 3          # lo que promedia el ESP32 (CALIBRAR_MS)
ASENTAR_S = 2.0         # espera tras parar: que deje de vibrar y se asiente el suavizado
RUIDO_S = 60
CARPETA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "informes_calibracion")


def comprobacion(texto):
    suma = 0
    for letra in texto.encode():
        suma ^= letra
    return "%02X" % suma


class Esp:
    """Puerto serie: un hilo lee las lineas E y los avisos "#", otro manda P/M/S cada 100 ms."""

    def __init__(self, puerto):
        self.p = serial.Serial()
        self.p.port, self.p.baudrate, self.p.timeout = puerto, 115200, 0.1
        self.p.dtr = self.p.rts = False      # sin reiniciar la placa al abrir
        self.p.open()
        self.ultima = {}
        self.visto = 0.0
        self.historia = collections.deque(maxlen=2000)     # (tiempo, campos)
        self.avisos = queue.Queue()
        self.ordenes = queue.Queue()
        self.mover = None                    # [seccion, "1"|"-1", hasta]
        self.vivo = True
        threading.Thread(target=self._leer, daemon=True).start()
        threading.Thread(target=self._enviar, daemon=True).start()

    def _leer(self):
        resto = b""
        while self.vivo:
            try:
                resto += self.p.read(self.p.in_waiting or 1)
            except serial.SerialException:
                return
            *lineas, resto = resto.split(b"\n")
            for crudo in lineas:
                linea = crudo.decode("utf-8", "replace").strip()
                if linea.startswith("#"):
                    self.avisos.put(linea)
                elif linea.startswith("E ") and "*" in linea:
                    texto, _, suma = linea.rpartition("*")
                    if suma == comprobacion(texto):
                        campos = dict(c.split("=", 1) for c in texto.split()[1:] if "=" in c)
                        ahora = time.monotonic()
                        self.ultima, self.visto = campos, ahora
                        self.historia.append((ahora, campos))

    def _linea(self, texto):
        self.p.write(("%s*%s\n" % (texto, comprobacion(texto))).encode())

    def _enviar(self):
        while self.vivo:
            try:
                while not self.ordenes.empty():
                    self._linea(self.ordenes.get())
                m = self.mover
                if m and time.monotonic() < m[2]:
                    self._linea("M %s %s" % (m[0], m[1]))
                elif m:
                    self.mover = None
                    self._linea("S " + m[0])
                else:
                    self._linea("P")
            except serial.SerialException:
                return
            time.sleep(0.1)

    def orden(self, texto):
        self.ordenes.put(texto)

    def parar(self):
        if self.mover:
            self.mover[2] = 0

    def angulo(self, seccion):
        """Float, o el texto del estado (falla, sincal...)."""
        valor = self.ultima.get("ang_" + seccion, "?")
        try:
            return float(valor)
        except ValueError:
            return valor

    def valores(self, seccion, desde):
        lista = []
        for t, campos in list(self.historia):
            if t >= desde:
                try:
                    lista.append(float(campos.get("ang_" + seccion, "")))
                except ValueError:
                    pass
        return lista

    def esperar_aviso(self, seccion, limite):
        fin = time.monotonic() + limite
        while time.monotonic() < fin:
            try:
                aviso = self.avisos.get(timeout=0.2)
            except queue.Empty:
                continue
            if aviso.startswith("# %s " % seccion):
                return aviso[2:]
        return None

    def cerrar(self):
        self.mover = None
        self.orden("X")
        time.sleep(0.3)
        self.vivo = False
        time.sleep(0.2)
        self.p.close()


# ---------- teclado y pantalla ----------
def vaciar_teclado():
    while msvcrt.kbhit():
        msvcrt.getwch()


def pedir_numero(texto):
    """Numero que escribe el usuario (acepta coma). None si deja vacio."""
    vaciar_teclado()
    while True:
        r = input(texto).strip().replace(",", ".")
        if not r:
            return None
        try:
            return float(r)
        except ValueError:
            print("  Escribe solo el numero, por ejemplo 30 o 29.5")


def si_no(texto):
    vaciar_teclado()
    return input(texto + " (s/n): ").strip().lower().startswith("s")


EN_VIVO = True     # False en modo de ordenes: sin la linea que se reescribe


def mostrar(esp, seccion, extra=""):
    if not EN_VIVO:
        return
    a = esp.angulo(seccion)
    angulo = "%6.1f°" % a if isinstance(a, float) else "%7s" % a
    estado = esp.ultima.get(seccion, "?")
    sys.stdout.write("\r  %s: %s  %-12s %s   " % (seccion, angulo, estado, extra))
    sys.stdout.flush()


def posicionar(esp, seccion):
    """Mueve con el teclado hasta Enter. False si cancela con Esc."""
    print("  [w/flecha arriba] sube  [s/flecha abajo] baja  [espacio] para  [Enter] listo  [Esc] cancelar")
    vaciar_teclado()
    while True:
        mostrar(esp, seccion)
        if not msvcrt.kbhit():
            time.sleep(0.05)
            continue
        tecla = msvcrt.getwch()
        if tecla in ("\x00", "\xe0"):
            tecla = {"H": "w", "P": "s"}.get(msvcrt.getwch(), "")
        tecla = tecla.lower()
        if tecla in ("w", "s"):
            esp.mover = [seccion, "1" if tecla == "w" else "-1", time.monotonic() + MOVER_S]
        elif tecla == " ":
            esp.parar()
        elif tecla in ("\r", "\x1b"):
            esp.parar()
            fin = time.monotonic() + ASENTAR_S
            while time.monotonic() < fin or esp.mover:
                mostrar(esp, seccion, "(quieta...)")
                time.sleep(0.1)
            print()
            return tecla == "\r"


def medir(esp, seccion, segundos, texto="midiendo"):
    desde = time.monotonic()
    while time.monotonic() - desde < segundos:
        mostrar(esp, seccion, "%s %d s" % (texto, segundos - int(time.monotonic() - desde)))
        time.sleep(0.2)
    print()
    return esp.valores(seccion, desde)


def calibrar(esp, seccion, orden):
    """Manda C ... y espera el aviso del ESP32 al terminar de promediar."""
    while not esp.avisos.empty():
        esp.avisos.get()
    esp.orden("C %s %s" % (seccion, orden))
    print("  El ESP32 promedia %d s: no la muevas." % CALIBRAR_S)
    aviso = esp.esperar_aviso(seccion, CALIBRAR_S + 4)
    print("  ESP32:", aviso or "sin respuesta")
    return aviso or ""


class Informe:
    def __init__(self, diario=False):
        os.makedirs(CARPETA, exist_ok=True)
        nombre = "calibracion_mpu_%Y-%m-%d.csv" if diario else "calibracion_mpu_%Y-%m-%d_%H%M.csv"
        self.ruta = os.path.join(CARPETA, time.strftime(nombre))
        nuevo = not os.path.exists(self.ruta)
        self.archivo = open(self.ruta, "a", newline="", encoding="utf-8")
        self.csv = csv.writer(self.archivo)
        if nuevo:
            self.csv.writerow(["hora", "seccion", "prueba", "celular", "sensor", "error", "desviacion", "lecturas", "nota"])

    def fila(self, seccion, prueba, celular="", sensor="", error="", desv="", n="", nota=""):
        redondo = lambda v: round(v, 2) if isinstance(v, float) else v
        self.csv.writerow([time.strftime("%H:%M:%S"), seccion, prueba] + [redondo(v) for v in (celular, sensor, error, desv)] + [n, nota])
        self.archivo.flush()


# ---------- pasos ----------
def paso_ruido(esp, seccion, informe, ruido):
    print("\nRUIDO: deja la seccion quieta (abajo, a la mitad o arriba). Mido %d s." % RUIDO_S)
    if not posicionar(esp, seccion):
        return
    lista = medir(esp, seccion, RUIDO_S)
    if len(lista) < RUIDO_S * 3:
        print("  Pocas lecturas (%d): ¿esta calibrado el sensor?" % len(lista))
        return
    desv = statistics.pstdev(lista)
    rango = max(lista) - min(lista)
    print("  promedio %.2f°  desviacion %.2f°  de %.1f a %.1f (rango %.1f°)  %d lecturas"
          % (statistics.mean(lista), desv, min(lista), max(lista), rango, len(lista)))
    print("  " + ("Bien." if desv < 0.3 else "Mucho ruido: revisar que el sensor no se mueva."))
    ruido[seccion] = max(ruido.get(seccion, 0), desv)
    informe.fila(seccion, "ruido", sensor=statistics.mean(lista), desv=desv, n=len(lista), nota="rango %.1f" % rango)


CERO = {"piernas": "abajo del todo", "cabeza": "plana, alineada con el asiento"}
CELULAR_CERO = {"piernas": "Con la seccion abajo del todo, pon el nivel del celular en cero (boton calibrar o cero de la app).",
                "cabeza": "Pon el celular sobre el asiento y ponlo en cero ahi (boton calibrar o cero de la app); despues pegalo en la cabeza."}
# De 5 en 5, siempre subiendo (la pagina muestra el angulo de 5 en 5)
SUGERIDO = {"piernas": "0, 5, 10, 15... hasta lo mas alto, siempre subiendo",
            "cabeza": "de lo mas bajo a lo mas alto: -20, -15, -10, -5, 0, 5..., siempre subiendo"}


def paso_base(esp, seccion, informe):
    print("\nBASE (borra la tabla de correccion).")
    print("1) Pon la seccion en 0° (%s)." % CERO.get(seccion, "plana"))
    if not posicionar(esp, seccion):
        return
    aviso = calibrar(esp, seccion, "plano")
    informe.fila(seccion, "plano", nota=aviso)
    if "guardado" not in aviso:
        return
    print("2) Subela lo mas alto que llegue.")
    if not posicionar(esp, seccion):
        return
    aviso = calibrar(esp, seccion, "subido")
    informe.fila(seccion, "subido", nota=aviso)
    if "poco" in aviso:
        print("  Quedo muy cerca de plano: sube mas y repite la base.")


def paso_tabla(esp, seccion, informe):
    print("\nTABLA DE CORRECCION")
    print("  Pega el celular en la seccion, siempre en el mismo lugar.")
    print("  " + CELULAR_CERO.get(seccion, CELULAR_CERO["piernas"]))
    print("  Sugerido: %s. Enter vacio en el celular = terminar." % SUGERIDO.get(seccion, SUGERIDO["piernas"]))
    numero = 1
    while True:
        print("\nPunto %d: lleva la seccion a donde quieras medir." % numero)
        if not posicionar(esp, seccion):
            return
        sensor = esp.angulo(seccion)
        real = pedir_numero("  ¿Que marca el celular? ")
        if real is None:
            return
        if isinstance(sensor, float) and abs(sensor - real) > 8 and not si_no("  El sensor dice %.1f° y el celular %.1f°. ¿Seguro?" % (sensor, real)):
            continue
        aviso = calibrar(esp, seccion, "punto %g" % real)
        informe.fila(seccion, "punto", celular=real, sensor=sensor,
                     error=sensor - real if isinstance(sensor, float) else "", nota=aviso)
        numero += 1


def paso_verificar(esp, seccion, informe, ruido):
    print("\nVERIFICAR: lleva la seccion a puntos entre los de la tabla (12, 37, 62...), subiendo y bajando.")
    print("  Enter vacio en el celular = terminar.")
    filas = []
    while True:
        if not posicionar(esp, seccion):
            break
        lista = medir(esp, seccion, CALIBRAR_S)
        if not lista:
            print("  Sin lecturas del sensor.")
            continue
        sensor = statistics.mean(lista)
        real = pedir_numero("  ¿Que marca el celular? ")
        if real is None:
            break
        error = sensor - real
        filas.append((real, sensor, error))
        print("  celular %.1f°  sensor %.2f°  error %+.2f°" % (real, sensor, error))
        informe.fila(seccion, "verificar", celular=real, sensor=sensor, error=error, desv=statistics.pstdev(lista), n=len(lista))
    if not filas:
        return
    peor = max(abs(e) for _, _, e in filas)
    desv = ruido.get(seccion)
    print("\n  %d puntos. Error maximo %.2f°. Ruido %s." % (len(filas), peor, "sin medir" if desv is None else "%.2f°" % desv))
    if peor <= 2.5 and (desv is None or desv < 0.3):
        veredicto = "bien para 5 en 5 (ANGULO_SENSOR paso 5 en web/publico/js/config.js)"
    elif peor <= 2.5:
        veredicto = "error bien, pero mucho ruido: revisar que el sensor no se mueva"
    else:
        veredicto = "revisar el montaje (sensor flojo, tornillos) y repetir base y tabla"
    print("  Resultado: " + veredicto)
    informe.fila(seccion, "resultado", error=peor, desv=desv if desv is not None else "", n=len(filas), nota=veredicto)


def paso_borrar(esp, seccion, informe):
    if si_no("\n¿Borrar la tabla de correccion de %s?" % seccion):
        while not esp.avisos.empty():
            esp.avisos.get()
        esp.orden("C %s borrar" % seccion)
        aviso = esp.esperar_aviso(seccion, 3)
        print("  ESP32:", aviso or "sin respuesta")
        informe.fila(seccion, "borrar", nota=aviso or "")


def conectar(puerto):
    try:
        esp = Esp(puerto)
    except serial.SerialException as error:
        sys.exit("No se pudo abrir %s: %s\n¿Esta conectado? ¿El servidor lo esta usando?" % (puerto, error))
    for intento in range(2):
        fin = time.monotonic() + 3
        while time.monotonic() < fin and not esp.ultima:
            time.sleep(0.1)
        if esp.ultima:
            return esp
        if intento == 0:
            print("El ESP32 no responde: lo reinicio para que arranque main.py...")
            esp.p.write(b"\r\x02\x04")      # sale del REPL y reinicia (soft reset)
            time.sleep(3)
    esp.cerrar()
    sys.exit("El ESP32 no manda lineas E. Revisa que main.py este cargado.")


AYUDA_ORDENES = """Ordenes sueltas (una por llamada; informe del dia en un solo CSV):
  estado                          angulo y estado de cada sensor
  medir SECCION [SEGUNDOS]        promedio, desviacion y rango (3 s; 60 para el ruido)
  plano SECCION | subido SECCION  base (borra la tabla)
  punto SECCION CELULAR           punto de la tabla: aqui son CELULAR grados
  verificar SECCION CELULAR       mide 3 s y compara con el celular
  borrar SECCION                  borra la tabla
  mover SECCION arriba|abajo SEGUNDOS   (con la placa de motores conectada)"""


def numero(texto):
    return float(texto.replace(",", "."))


def ordenes(esp, args, secciones):
    """Modo de ordenes sueltas: para guiar la calibracion paso a paso desde otra terminal."""
    global EN_VIVO
    EN_VIVO = False
    orden, resto = args[0].lower(), args[1:]
    informe = Informe(diario=True)
    if orden == "estado":
        for s in secciones:
            a = esp.angulo(s)
            print("%s: %s (%s)" % (s, "%.1f°" % a if isinstance(a, float) else a, esp.ultima.get(s, "?")))
        return
    if not resto or resto[0] not in secciones:
        sys.exit("Falta la seccion (%s).\n%s" % (", ".join(secciones), AYUDA_ORDENES))
    seccion = resto[0]
    if orden in ("medir", "verificar"):
        segundos = numero(resto[1]) if orden == "medir" and len(resto) > 1 else CALIBRAR_S
        medir(esp, seccion, ASENTAR_S)      # recien parada: que se asiente el suavizado
        lista = medir(esp, seccion, segundos)
        if not lista:
            sys.exit("%s: sin lecturas (%s)" % (seccion, esp.angulo(seccion)))
        prom, desv = statistics.mean(lista), statistics.pstdev(lista)
        print("%s: promedio %.2f°  desviacion %.2f°  de %.1f a %.1f  (%d lecturas en %g s)"
              % (seccion, prom, desv, min(lista), max(lista), len(lista), segundos))
        if orden == "verificar":
            real = numero(resto[1])
            print("celular %.1f°  sensor %.2f°  error %+.2f°" % (real, prom, prom - real))
            informe.fila(seccion, "verificar", celular=real, sensor=prom, error=prom - real, desv=desv, n=len(lista))
        else:
            informe.fila(seccion, "ruido" if segundos >= 30 else "medir", sensor=prom, desv=desv, n=len(lista),
                         nota="rango %.1f" % (max(lista) - min(lista)))
    elif orden in ("plano", "subido", "borrar"):
        aviso = calibrar(esp, seccion, orden)
        informe.fila(seccion, orden, nota=aviso)
    elif orden == "punto":
        real = numero(resto[1])
        medir(esp, seccion, ASENTAR_S)
        sensor = esp.angulo(seccion)
        print("sensor antes: %s" % sensor)
        aviso = calibrar(esp, seccion, "punto %g" % real)
        informe.fila(seccion, "punto", celular=real, sensor=sensor,
                     error=sensor - real if isinstance(sensor, float) else "", nota=aviso)
    elif orden == "mover":
        direccion = {"arriba": "1", "abajo": "-1"}[resto[1]]
        esp.mover = [seccion, direccion, time.monotonic() + numero(resto[2])]
        while esp.mover:
            mostrar(esp, seccion, "moviendo")
            time.sleep(0.1)
        medir(esp, seccion, ASENTAR_S, "quieta")
    else:
        sys.exit(AYUDA_ORDENES)
    print("informe:", informe.ruta)


def main():
    puerto = sys.argv[1] if len(sys.argv) > 1 else "COM4"
    if puerto in ("-h", "--help", "ayuda"):
        sys.exit(__doc__ + "\n" + AYUDA_ORDENES)
    esp = conectar(puerto)
    secciones = sorted(c[4:] for c in esp.ultima if c.startswith("ang_"))
    if not secciones:
        esp.cerrar()
        sys.exit("El ESP32 no tiene ningun MPU configurado (PIERNAS_MPU / CABEZA_MPU).")
    if len(sys.argv) > 2:
        try:
            ordenes(esp, sys.argv[2:], secciones)
        except (IndexError, KeyError, ValueError):
            print(AYUDA_ORDENES)
        finally:
            esp.cerrar()
        return
    seccion = "piernas" if "piernas" in secciones else secciones[0]
    informe = Informe()
    ruido = {}
    print("Conectado a %s. Sensores: %s. Informe: %s" % (puerto, ", ".join(secciones), informe.ruta))
    pasos = {"1": lambda: posicionar(esp, seccion),
             "2": lambda: paso_ruido(esp, seccion, informe, ruido),
             "3": lambda: paso_base(esp, seccion, informe),
             "4": lambda: paso_tabla(esp, seccion, informe),
             "5": lambda: paso_verificar(esp, seccion, informe, ruido),
             "6": lambda: paso_borrar(esp, seccion, informe)}
    try:
        while True:
            print("\n=== Seccion: %s (ahora %s) ===" % (seccion.upper(), esp.angulo(seccion)))
            print(" 1 Ver y mover    2 Ruido (%d s)    3 Base: plano y subido" % RUIDO_S)
            print(" 4 Tabla de correccion    5 Verificar con el celular    6 Borrar tabla")
            print(" c Cambiar seccion    0 Salir")
            vaciar_teclado()
            opcion = input("> ").strip().lower()
            if time.monotonic() - esp.visto > 2:
                print("¡El ESP32 dejo de responder! Revisa el cable.")
            if opcion == "0":
                break
            if opcion == "c":
                seccion = secciones[(secciones.index(seccion) + 1) % len(secciones)]
            elif opcion in pasos:
                pasos[opcion]()
    except KeyboardInterrupt:
        print()
    finally:
        esp.cerrar()
        print("Listo. Informe en", informe.ruta)


if __name__ == "__main__":
    main()
