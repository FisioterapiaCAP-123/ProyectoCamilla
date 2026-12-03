"""Programa del ESP32 de la camilla (MicroPython).

Se guarda en la placa como main.py con Thonny y arranca solo al recibir energia.
Recibe las ordenes de la Raspberry por el cable USB y mueve las piernas con un
puente H BTS7960, la cabeza con otro BTS7960 y la altura con un motor paso a paso
(NEMA 17 con driver DRV8825). Con MODULO = "reles", solo la cabeza, con el
modulo de 4 reles.

Altura, ESP32 -> DRV8825 (placa morada; STEP se llama STP):
    GPIO 25 -> STP
    GPIO 33 -> DIR
    GPIO 26 -> EN        (activo en bajo: 0 = motor con fuerza, 1 = suelto)
    3.3 V   -> RST y SLP (los dos juntos)
    GND     -> GND del driver, comun con el GND de la fuente del motor
    Fuente del motor (12-24 V) -> VMOT y GND, con un capacitor de 100 uF o mas junto
        al driver. La fuente va SOLO al driver: nunca al motor ni al ESP32.
    M0, M1, M2 sin conectar = paso completo (PASOS_* estan en pasos completos)
DRV8825 -> NEMA 17: 1A, 2A -> bobina A; 1B, 2B -> bobina B (en otras placas A1, A2,
    B1, B2). La pareja de una bobina suena en continuidad con el multimetro. Si gira
    al reves no se cambian cables: se cambia SUBIR_CON_DIR.
Corriente del driver = Vref x 2 (Vref entre el potenciometro y GND).
La altura no tiene finales de carrera: se mueve solo mientras se mantiene el boton.
Nunca conectar o desconectar el motor con la fuente encendida: se quema el driver.

Pasos de la altura: el ESP32 cuenta los pasos que da el NEMA (+ hacia arriba, 0 = centro)
y los guarda en calibracion_altura.json cada vez que para, junto con los topes y el modo. Desde la
pagina (perfil Desarrollador): con la altura en el centro, "centro" pone la cuenta en 0;
despues se guarda el tope de arriba y el de abajo donde esta ahora. Con el centro puesto,
la altura frena a ALTURA_LENTO_VELOCIDAD al acercarse a un tope y no pasa de el. Si se corta la luz
en marcha, al volver la cuenta no vale ("sin centro") hasta poner el centro otra vez.
Modo manual: la altura se mueve con el pedal de la camilla. El NEMA queda suelto (EN = 1),
no obedece ordenes y la cuenta deja de valer: al volver a automatico hay que poner el centro.
El NEMA mueve un anillo por un tornillo: subiendo llega al boton de subir de la camilla y
bajando, al de bajar. Quieto fuera del centro puede dejar un boton apretado, por eso la altura
vuelve sola al centro: la manda la Raspberry (M altura 0) y, sin la Raspberry, el propio ESP32.

Pines de la placa propia (25-11 y 26-11): EN de la altura en el 26 y extender piernas
en el 13 (antes 13 y 26); cabeza extender en el 22 y retraer en el 23 (antes 18 y 19).
Con la protoboard vieja hay que cambiar esos cables.

Finales de carrera de piernas: contacto NC del microswitch entre el GPIO y GND
(C y NC; sin resistencia, se usa la interna). GPIO 17 = arriba (al extender),
GPIO 16 = abajo (al retraer). Con un final tocado no se mueve hacia ese lado, si
se puede hacia el otro. Un cable cortado se lee como tocado: tambien para. Si los dos
se leen tocados a la vez (falla de cableado) se ignoran y piernas se mueve igual.

Angulo real de piernas y cabeza: un MPU6050 (modulo GY-521) debajo de cada seccion,
cada uno con su propio I2C: piernas SCL 21 y SDA 19 (J7 de la placa), cabeza SCL 5 y
SDA 18 (J8). Los dos con AD0 a GND (direccion 0x68). Cada bus tiene su frecuencia, y si
un cable falla el otro sensor sigue leyendo. Es SoftI2C: un MPU trabado por ruido da error
en vez de colgar el ESP32, y tras 3 fallas se destraba el bus (pulsos en SCL). Una lectura que no mide ~1 g (bits
perdidos en el cable largo de cabeza) se descarta como falla, y una que salta mas de 5 grados
de golpe se ignora salvo que se repita 3 veces. Se calibra desde la pagina con la seccion quieta: primero "plano"
(0 grados: abajo del todo) y despues "subido" (lo mas alto). Con esas dos lecturas el ESP32
sabe alrededor de que eje gira la seccion, asi que no importa como quedo montado el modulo.
Tabla de correccion de 5 en 5 (con el nivel del celular): desde la pagina o con esp32/calibrar_mpu.py.
La calibracion queda en calibracion_sensores.json, en la memoria del ESP32.

Ordenes que recibe, una por linea, terminadas en *XX (comprobacion en hexadecimal):
    M piernas 1        mover la seccion: 1 extiende, -1 retrae. Se debe repetir cada 200 ms
    M altura 0         la altura va sola al centro (paso 0) y para ahi; con centro y en automatico.
                       Tambien se repite cada 200 ms
    S piernas          detener esa seccion
    X                  detener todo
    Z 1                PARO de la app: detiene todo y no obedece M hasta Z 0 (solo M altura 0,
                       para que el anillo suelte el boton de la camilla). La Raspberry lo repite
                       si la linea E no coincide (por ejemplo, tras un reinicio del ESP32)
    P                  la Raspberry sigue conectada
    C piernas plano    calibrar el MPU de esa seccion (plano o subido), con la seccion quieta:
                       promedia CALIBRAR_MS y avisa con "# piernas plano: ..."
    C piernas punto 30 punto de la tabla de correccion: aqui son 30 grados reales (calibrar_mpu.py)
    C piernas borrar   borra la tabla de correccion (plano y subido tambien la borran)
    T altura centro    pasos de la altura: centro (cuenta en 0), arriba o abajo (tope donde
                       esta ahora) o borrar (sin topes), con la altura quieta y en automatico
    A altura manual    modo de la altura: manual (pedal) o auto

A cada orden valida responde con el estado de todas las secciones:
    E cabeza=detenido piernas=detenido final_piernas=no ang_piernas=12.5 pasos_altura=120
      centro_altura=si topes_altura=-4000:3800 modo_altura=auto*XX   (todo en una linea)
    final_piernas: no, arriba, abajo o falla (los dos tocados: revisar cables)
    ang_piernas: el angulo en grados, o falla (el MPU no responde), sincal (sin
        calibrar), plano (falta "subido") o poco ("subido" quedo muy cerca de "plano")
    rango_piernas: del punto mas bajo al mas alto de la tabla de correccion ("0:89"); solo con tabla
    puntos_piernas: cuantos puntos tiene esa tabla
    topes_altura: abajo:arriba en pasos ("-" si falta uno) o no
    paro: si o no (PARO de la app, orden Z)

Seguridad:
    - Una seccion se detiene sola si pasan LIMITE_SIN_ORDEN_MS sin recibir su M.
    - Si pasan SIN_RASPBERRY_MS sin ninguna linea valida de la Raspberry (cable suelto,
      servidor caido o encendido sin ella), la altura vuelve sola al centro (con centro y
      en automatico) y se queda ahi.
    - Piernas se detiene al tocar su final de carrera (PIERNAS_FINAL_ARRIBA/ABAJO, instalados
      el 01-12). Si los dos se leen tocados (falla) no bloquea. Cabeza no lleva finales.
    - Un MPU que falla no detiene nada: los motores siguen y la linea E dice "falla".
    - Con la primera orden de la Raspberry se activa el watchdog: si el programa
      se cuelga, la placa se reinicia y los reles quedan apagados.
"""
import json
import math
import os
import select
import struct
import sys
import time

import machine
from machine import PWM, Pin, SoftI2C

# ---------- CONFIGURACION ----------
MODULO = "puente"           # "puente": piernas y cabeza, cada una con su BTS7960 | "reles": cabeza con 4 reles
PIN_EXTENDER = 13           # piernas, BTS7960: RPWM (placa J5; antes 26)
PIN_RETRAER = 27            # piernas, BTS7960: LPWM
PIN_HABILITAR = None        # piernas, BTS7960: R_EN+L_EN; None si van a 3.3 V
PIERNAS_FINAL_ARRIBA = 17    # piernas: final al extender (subir); None si no esta (instalados el 01-12)
PIERNAS_FINAL_ABAJO = 16     # piernas: final al retraer (bajar). Sin finales
                             #   conectados los pines leen "los dos tocados" (falla) y se ignoran
FINAL_ACTIVO = 1            # lo que lee el pin con el final TOCADO: 1 = contacto NC a GND (si se corta
                            #   el cable tambien para); 0 = contacto NO a GND
CABEZA_EXTENDER = 23        # cabeza, BTS7960: LPWM (placa J6; 01-12: subia al reves con 22)
CABEZA_RETRAER = 22         # cabeza, BTS7960: RPWM
VELOCIDAD = 100             # puente H: potencia en % (0 a 100)
FRECUENCIA_PWM = 1000       # puente H: Hz
ALTURA_STEPPER = True       # altura con motor paso a paso; False si no esta conectado
ALTURA_STEP = 25            # altura, DRV8825: STP (cada pulso es un paso)
ALTURA_DIR = 33             # altura, DRV8825: DIR
ALTURA_EN = 26              # altura, DRV8825: EN (0 = con fuerza, 1 = suelto; antes 13)
SUBIR_CON_DIR = 1           # altura: si "Subir" baja, cambiar a 0
PASOS_VELOCIDAD = 500       # altura: pasos por segundo a toda velocidad (2.5 vueltas/s en paso completo).
                            #         Hasta el 26-11 era 1000 (5 vueltas/s): iba demasiado rapido
PASOS_INICIO = 250          # altura: a esta velocidad arranca; mas rapido de golpe no arranca con carga
PASOS_ACELERACION = 1500    # altura: cuanto sube la velocidad cada segundo (llega al maximo en 0.5 s)
MANTENER_FUERZA = True      # altura: detenido, el motor sigue sujetando (se calienta)
ALTURA_LENTO_PASOS = 100    # altura: a menos de estos pasos de un tope frena a ALTURA_LENTO_VELOCIDAD
                            #         (de 500 a 50 frena en unos 83 pasos: con menos de 90 llega rapido al tope)
ALTURA_LENTO_VELOCIDAD = 50  # altura: pasos por segundo cerca de un tope (o del centro si vuelve sola),
                            #         y siempre si hay topes pero no centro. 27-11: de 250 a 120 y luego a 50
ARCHIVO_ALTURA = "calibracion_altura.json"   # centro, topes, pasos y modo de la altura: cargar main.py no lo borra
ARCHIVO_ALTURA_VIEJO = "altura.json"         # su nombre hasta el 29-11: si solo esta ese, se pasa al nuevo
PIERNAS_MPU = 0x68          # piernas: direccion de su MPU6050 (AD0 a GND); None si no esta conectado
PIERNAS_SCL = 21            # piernas: su propio I2C (placa J7)
PIERNAS_SDA = 19
PIERNAS_I2C_HZ = 50000      # piernas: velocidad del I2C; si falla con el cable puesto, 20000
CABEZA_MPU = 0x68           # cabeza: direccion de su MPU6050 (AD0 a GND); None si no esta conectado
CABEZA_SCL = 5              # cabeza: su propio I2C (placa J8)
CABEZA_SDA = 18
CABEZA_I2C_HZ = 20000       # cabeza: cable de unos 2 m, mas lento aguanta mejor el ruido
MPU_ESPERA_US = 1000        # MPU6050: SoftI2C no espera mas que esto a que SCL suba
MPU_CADA_MS = 100           # MPU6050: cada cuanto se lee cada modulo
MPU_SUAVIZADO = 0.3         # MPU6050: cuanto pesa cada lectura nueva (0 a 1; menos = mas suave y mas lento)
MPU_MARGEN_G = 0.1          # MPU6050: lectura que no mide 1 g +-10 % = dato danado en el cable: se descarta
MPU_SALTO_GRADOS = 5        # MPU6050: lectura a mas de esto de la anterior (100 ms) = dato danado...
MPU_SALTO_VECES = 3         # ...salvo que se repita estas veces seguidas (fue un cambio real)
MPU_G2_MIN = int((16384 * (1 - MPU_MARGEN_G)) ** 2)    # 16384 = 1 g (rango +-2 g)
MPU_G2_MAX = int((16384 * (1 + MPU_MARGEN_G)) ** 2)
CALIBRACION_MINIMA = 15     # MPU6050: grados que "subido" tiene que quedar lejos de "plano"
CALIBRAR_MS = 3000          # MPU6050: al calibrar se promedia este tiempo (la seccion quieta)
PUNTOS_MAXIMO = 30          # MPU6050: puntos de la tabla de correccion por sensor (de 5 en 5, hasta 145 grados)
ARCHIVO_CALIBRACION = "calibracion_sensores.json"   # "plano" y "subido" de los MPU6050: cargar main.py no lo borra
ARCHIVO_CALIBRACION_VIEJO = "calibracion.json"      # su nombre hasta el 29-11: si solo esta ese, se pasa al nuevo
ACTIVO_BAJO = True          # reles: True si el modulo se activa con 0
PAUSA_CAMBIO_MS = 300       # pausa entre apagar un motor y volver a arrancarlo
LIMITE_SIN_ORDEN_MS = 500   # sin ordenes durante este tiempo, la seccion se detiene
SIN_RASPBERRY_MS = 1000     # sin ninguna linea valida de la Raspberry (manda una cada 200 ms) durante
                            #   este tiempo, la altura vuelve sola al centro: el anillo no debe quedar
                            #   apretando un boton de la camilla
WATCHDOG_MS = 2000          # si el programa se cuelga este tiempo, la placa se reinicia
LARGO_MAXIMO = 64           # una linea mas larga se descarta
# -----------------------------------

APAGADO = 1 if ACTIVO_BAJO else 0
NOMBRE_ESTADO = {None: "detenido", "a": "extendiendo", "b": "contrayendo"}
DIRECCIONES = {"1": "a", "-1": "b"}
NOMBRE_FINAL = {"": "no", "a": "arriba", "b": "abajo", "ab": "falla"}   # "ab": los dos a la vez = cable suelto

led = Pin(2, Pin.OUT, value=0)
perro = None
ultima_valida = time.ticks_ms()     # cuando llego la ultima linea valida de la Raspberry
paro = False                        # PARO de la app (orden Z): no se obedece ningun M de movimiento


def poner_rele(rele, encendido):
    if ACTIVO_BAJO:
        rele.value(0 if encendido else 1)
    else:
        rele.value(1 if encendido else 0)


class ParReles:
    """Dos reles que mueven un actuador: nunca se encienden al mismo tiempo."""

    def __init__(self, pin_a, pin_b):
        self.a = Pin(pin_a, Pin.OUT, value=APAGADO)
        self.b = Pin(pin_b, Pin.OUT, value=APAGADO)

    def detener(self):
        poner_rele(self.a, False)
        poner_rele(self.b, False)

    def encender(self, cual):
        self.detener()
        poner_rele(self.a if cual == "a" else self.b, True)


def salida_pwm(numero, frecuencia=FRECUENCIA_PWM):
    """Salida PWM que empieza apagada (algunas versiones arrancan el PWM a medias)."""
    pin = Pin(numero, Pin.OUT, value=0)
    try:
        pwm = PWM(pin, freq=frecuencia, duty_u16=0)
    except TypeError:
        pwm = PWM(pin, freq=frecuencia)
    pwm.duty_u16(0)
    return pwm


def escribir_guardado(nombre, datos):
    """Guarda un JSON en la memoria del ESP32 (calibraciones): cargar main.py no lo borra."""
    try:
        with open(nombre, "w") as archivo:
            json.dump(datos, archivo)
    except OSError as error:
        print("# no se pudo guardar %s: %s" % (nombre, error))


def leer_guardado(nombre, viejo):
    """Lee un JSON de la memoria del ESP32, o None si no esta o esta danado. Si solo esta con su
    nombre de antes del 29-11 (viejo), lo guarda con el nombre nuevo y borra el viejo: asi no
    hay que calibrar otra vez al cambiar el nombre."""
    for ruta in (nombre, viejo):
        try:
            with open(ruta) as archivo:
                datos = json.load(archivo)
        except (OSError, ValueError):
            continue
        if ruta == viejo:
            escribir_guardado(nombre, datos)
            try:
                os.remove(viejo)
            except OSError:
                pass
            print("# %s ahora se llama %s" % (viejo, nombre))
        return datos
    return None


class Stepper:
    """Motor paso a paso con DRV8825. El PWM en STEP da los pulsos solo (uno por paso):
    su frecuencia es la velocidad. "a" sube y "b" baja. Arranca despacio, acelera y frena.

    Cuenta los pasos (velocidad x tiempo; + hacia arriba, 0 = centro) y los guarda en
    ARCHIVO_ALTURA cada vez que para, con los topes y el modo. Con el centro puesto va
    despacio cerca de un tope y no pasa de el. En manual (pedal) queda suelto y no se mueve."""

    def __init__(self, pin_step, pin_dir, pin_en):
        self.pasos = 0.0        # posicion contada
        self.centro = False     # la cuenta vale: se puso el centro y nada la movio por fuera
        self.topes = {"abajo": None, "arriba": None}    # en pasos; None = sin ese tope
        self.manual = False     # se mueve con el pedal: suelto y sin ordenes
        self.objetivo = None    # paso al que va sola (M altura 0: el centro); None = la mueve el boton
        self.vuelta = None      # "a" o "b": hacia donde va mientras vuelve sola al centro
        self.cargar()
        self.step = salida_pwm(pin_step, PASOS_INICIO)
        self.dir = Pin(pin_dir, Pin.OUT, value=0)
        self.en = Pin(pin_en, Pin.OUT, value=0 if MANTENER_FUERZA and not self.manual else 1)
        self.velocidad = 0
        self.sentido = 0        # 1 sube, -1 baja
        self.marca = time.ticks_us()    # hasta aqui ya estan contados los pasos
        self.cambio = time.ticks_ms()   # ultimo cambio de velocidad, para la rampa

    def cargar(self):
        datos = leer_guardado(ARCHIVO_ALTURA, ARCHIVO_ALTURA_VIEJO)
        if datos is None:
            return  # sin archivo (la primera vez) o danado: sin centro ni topes
        try:
            self.pasos = float(datos.get("pasos", 0))
            self.manual = bool(datos.get("manual", False))
            # si se apago o reinicio en marcha, la ultima cuenta guardada ya no vale
            self.centro = bool(datos.get("centro")) and not datos.get("moviendo") and not self.manual
            for lado in ("abajo", "arriba"):
                valor = datos.get("topes", {}).get(lado)
                self.topes[lado] = None if valor is None else int(valor)
        except (ValueError, TypeError, AttributeError):
            pass    # danado: sin centro ni topes

    def guardar(self, moviendo=False):
        datos = {"pasos": int(round(self.pasos)), "centro": self.centro, "topes": self.topes,
                 "manual": self.manual, "moviendo": moviendo}
        escribir_guardado(ARCHIVO_ALTURA, datos)

    def contar(self):
        ahora = time.ticks_us()
        if self.velocidad:
            self.pasos += self.sentido * self.velocidad * time.ticks_diff(ahora, self.marca) / 1000000
        self.marca = ahora

    def poner_velocidad(self, pasos):
        self.contar()       # lo andado a la velocidad anterior
        if pasos == FRECUENCIA_PWM:
            pasos += 1      # con la misma frecuencia compartiria reloj con los puentes H
        self.velocidad = pasos
        self.step.freq(pasos)
        self.step.duty_u16(32768)
        self.cambio = time.ticks_ms()

    def detener(self):
        movia = self.velocidad > 0
        self.contar()
        self.step.duty_u16(0)
        self.velocidad = 0
        if self.manual or not MANTENER_FUERZA:
            self.en.value(1)
        if movia:
            self.guardar()

    def encender(self, cual):
        self.detener()
        self.sentido = 1 if cual == "a" else -1
        self.dir.value(SUBIR_CON_DIR if cual == "a" else 1 - SUBIR_CON_DIR)
        self.en.value(0)
        if self.centro:
            self.guardar(moviendo=True)     # si se corta la luz en marcha, al volver no vale
        time.sleep_ms(1)    # el driver necesita un momento tras cambiar DIR o EN
        inicio = min(PASOS_INICIO, PASOS_VELOCIDAD)
        self.poner_velocidad(min(inicio, ALTURA_LENTO_VELOCIDAD) if self.lento() else inicio)

    def lento(self):
        """Va a la velocidad de arranque cerca del tope hacia donde va (o del centro, si vuelve
        sola), o si hay topes pero la cuenta no vale (sin centro)."""
        if not self.centro:
            return self.topes["abajo"] is not None or self.topes["arriba"] is not None
        tope = self.topes["arriba"] if self.sentido > 0 else self.topes["abajo"]
        return any(limite is not None and abs(limite - self.pasos) < ALTURA_LENTO_PASOS
                   for limite in (tope, self.objetivo))

    def en_tope(self, cual):
        """No puede ir hacia "a" (arriba) o "b" (abajo): en manual, con el tope alcanzado
        o, si vuelve sola, al llegar al centro."""
        if self.manual:
            return True
        if not self.centro:
            return False
        self.contar()
        if self.objetivo is not None and (self.pasos >= self.objetivo if cual == "a" else self.pasos <= self.objetivo):
            return True
        if cual == "a":
            return self.topes["arriba"] is not None and self.pasos >= self.topes["arriba"]
        return self.topes["abajo"] is not None and self.pasos <= self.topes["abajo"]

    def actualizar(self, ahora):
        """Rampa: acelera hasta PASOS_VELOCIDAD y frena a ALTURA_LENTO_VELOCIDAD cerca de un tope."""
        self.contar()
        if self.velocidad == 0:
            return
        objetivo = min(ALTURA_LENTO_VELOCIDAD, PASOS_VELOCIDAD) if self.lento() else PASOS_VELOCIDAD
        if objetivo == FRECUENCIA_PWM:
            objetivo += 1
        if self.velocidad == objetivo:
            self.cambio = ahora     # a velocidad pareja la rampa no acumula tiempo: si no, al frenar caeria de golpe
            return
        cambio = PASOS_ACELERACION * time.ticks_diff(ahora, self.cambio) / 1000
        if self.velocidad < objetivo:
            nueva = min(objetivo, int(self.velocidad + cambio))
        else:
            nueva = max(objetivo, int(self.velocidad - cambio))
        if nueva != self.velocidad and (abs(nueva - self.velocidad) >= 25 or nueva == objetivo):
            self.poner_velocidad(nueva)


class PuenteH:
    """Un canal de L298N o un BTS7960: "a" extiende y "b" retrae, nunca los dos a la vez."""

    def __init__(self, pin_a, pin_b, pin_habilitar=None):
        self.a = salida_pwm(pin_a)
        self.b = salida_pwm(pin_b)
        self.habilitar = None if pin_habilitar is None else Pin(pin_habilitar, Pin.OUT, value=0)

    def detener(self):
        self.a.duty_u16(0)
        self.b.duty_u16(0)
        if self.habilitar is not None:
            self.habilitar.value(0)

    def encender(self, cual):
        self.detener()
        if self.habilitar is not None:
            self.habilitar.value(1)
        potencia = max(0, min(100, VELOCIDAD)) * 65535 // 100
        (self.a if cual == "a" else self.b).duty_u16(potencia)


def entrada_final(numero):
    """Final de carrera entre el GPIO y GND, con la resistencia interna. None si no hay."""
    return None if numero is None else Pin(numero, Pin.IN, Pin.PULL_UP)


def cruz(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def punto(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def grados_entre(a, b):
    """Angulo entre dos direcciones, de 0 a 180 grados."""
    c = cruz(a, b)
    return math.atan2(math.sqrt(punto(c, c)), punto(a, b)) * 57.29578


class Inclinometro:
    """MPU6050 (GY-521): mide hacia donde esta la gravedad. Con dos lecturas guardadas,
    la seccion en plano y la seccion subida, sabe alrededor de que eje gira la seccion:
    no importa como quedo montado el modulo. El angulo es positivo hacia "subido"."""

    def __init__(self, nombre, pines, direccion, guardado):
        self.nombre = nombre
        self.pines = pines      # (scl, sda, hz): para rehacer el bus al destrabarlo
        self.bus = self.abrir_bus()
        self.trabado = False    # ya se aviso que el bus estaba trabado
        self.direccion = direccion
        self.gravedad = None    # lectura suavizada [x, y, z]; None si el modulo no responde
        self.fallos = 0         # lecturas fallidas seguidas
        self.saltos = 0         # lecturas seguidas descartadas por salto
        self.reintento = 0      # sin respuesta, se vuelve a probar desde este momento
        self.plano = guardado.get("plano")
        self.subido = guardado.get("subido")
        self.puntos = guardado.get("puntos") or []   # tabla de correccion: [[medido, real], ...]
        self.poco = False       # el ultimo "subido" quedo demasiado cerca de "plano"
        self.medicion = None    # calibrando: promedio en curso
        self.eje = None         # eje de la bisagra (unitario), calculado con plano y subido
        self.preparar()
        self.despertar()

    def abrir_bus(self):
        scl, sda, hz = self.pines
        return SoftI2C(scl=Pin(scl), sda=Pin(sda), freq=hz, timeout=MPU_ESPERA_US)

    def destrabar(self):
        """Ruido a media lectura: el MPU puede quedar sosteniendo SDA en 0. Pulsos en SCL hasta
        que la suelte, un STOP y el bus de nuevo. True si estaba trabado."""
        scl_n, sda_n, _ = self.pines
        sda = Pin(sda_n, Pin.IN, Pin.PULL_UP)
        trabado = sda.value() == 0
        if trabado:
            scl = Pin(scl_n, Pin.OPEN_DRAIN, value=1)
            for _ in range(9):
                scl.value(0)
                time.sleep_us(10)
                scl.value(1)
                time.sleep_us(10)
                if sda.value():
                    break
            sda = Pin(sda_n, Pin.OPEN_DRAIN, value=0)   # STOP: SDA sube con SCL arriba
            time.sleep_us(10)
            sda.value(1)
        self.bus = self.abrir_bus()
        return trabado

    def despertar(self):
        try:
            self.bus.writeto_mem(self.direccion, 0x6B, b"\x00")    # arranca dormido
            self.bus.writeto_mem(self.direccion, 0x1A, b"\x06")    # filtro de 5 Hz contra la vibracion
            return True
        except OSError:
            return False

    def preparar(self):
        self.eje = None
        if self.plano and self.subido:
            eje = cruz(self.plano, self.subido)
            largo = math.sqrt(punto(eje, eje))
            if largo > 0:
                self.eje = [c / largo for c in eje]

    def leer(self, ahora):
        if self.fallos >= 3 and time.ticks_diff(ahora, self.reintento) < 0:
            return      # no responde: se espera antes de volver a probar
        try:
            if self.fallos >= 3:
                if self.destrabar() and not self.trabado:
                    self.trabado = True
                    print("# %s bus: destrabado (SDA estaba pegado)" % self.nombre)
                if not self.despertar():
                    raise OSError("sin respuesta")
            x, y, z = struct.unpack(">hhh", self.bus.readfrom_mem(self.direccion, 0x3B, 6))
            if not MPU_G2_MIN < x * x + y * y + z * z < MPU_G2_MAX:
                raise OSError("dato danado")    # ruido en el cable, o dormido tras reiniciarse (0 0 0)
        except OSError:
            self.fallos += 1
            if self.fallos >= 3:
                self.gravedad = None
                self.reintento = time.ticks_add(ahora, 1000)
            return
        self.fallos = 0
        self.trabado = False
        if self.gravedad is not None and grados_entre(self.gravedad, (x, y, z)) > MPU_SALTO_GRADOS:
            self.saltos += 1
            if self.saltos < MPU_SALTO_VECES:
                return      # salto suelto: dato danado que paso el filtro de 1 g
        self.saltos = 0
        if self.medicion is not None:
            m = self.medicion["suma"]
            m[0], m[1], m[2] = m[0] + x, m[1] + y, m[2] + z
            self.medicion["n"] += 1
        if self.gravedad is None:
            self.gravedad = [x, y, z]
        else:
            self.gravedad = [g + (n - g) * MPU_SUAVIZADO for g, n in zip(self.gravedad, (x, y, z))]

    def medido(self, g):
        """Angulo sin corregir, con plano y subido."""
        return math.atan2(punto(self.eje, cruz(self.plano, g)), punto(self.plano, g)) * 57.29578

    def corregir(self, a):
        """Tabla de correccion: interpola entre puntos; fuera de ella, suma lo del punto de la orilla."""
        p = self.puntos
        if not p:
            return a
        if a <= p[0][0]:
            return a + p[0][1] - p[0][0]
        for (m0, r0), (m1, r1) in zip(p, p[1:]):
            if a <= m1:
                return r0 + (a - m0) * (r1 - r0) / (m1 - m0)
        return a + p[-1][1] - p[-1][0]

    def angulo(self):
        if self.gravedad is None or self.eje is None:
            return None
        return self.corregir(self.medido(self.gravedad))

    def estado(self):
        """Para la linea E: el angulo con un decimal, o por que no lo hay."""
        if self.gravedad is None:
            return "falla"
        if not self.plano:
            return "sincal"
        if self.eje is None:
            return "poco" if self.poco else "plano"
        return "%.1f" % self.angulo()

    def rango(self):
        """Del punto real mas bajo al mas alto de la tabla ("0:89"); None sin tabla."""
        if self.eje is None or len(self.puntos) < 2:
            return None
        reales = [r for _, r in self.puntos]
        corto = lambda v: "%d" % v if v == int(v) else "%.1f" % v
        return corto(min(reales)) + ":" + corto(max(reales))

    def guardar(self, posicion, actual, real=None):
        """actual (promedio) pasa a ser "plano", "subido" o un punto de la tabla.
        Devuelve el texto del aviso; None si no cambio nada."""
        if posicion == "punto":
            if self.eje is None:
                return None
            medido = round(self.medido(actual), 2)
            puntos = [q for q in self.puntos if abs(q[0] - medido) >= 1]    # reemplaza uno muy cercano
            if len(puntos) >= PUNTOS_MAXIMO:
                return None
            self.puntos = sorted(puntos + [[medido, real]])
            return "punto %.2f -> %.1f (%d en la tabla)" % (medido, real, len(self.puntos))
        if posicion == "plano":
            self.plano, self.subido, self.poco = actual, None, False
        elif not self.plano:
            return None
        elif grados_entre(self.plano, actual) < CALIBRACION_MINIMA:
            self.poco = True
            return None
        else:
            self.subido, self.poco = actual, False
        self.puntos = []        # la tabla depende de plano y subido
        self.preparar()
        return posicion + " guardado"


def leer_calibracion():
    return leer_guardado(ARCHIVO_CALIBRACION, ARCHIVO_CALIBRACION_VIEJO) or {}


class Seccion:
    """Actuadores que se mueven juntos, en la misma direccion (pares de reles o puentes H).
    finales: {"a": pin, "b": pin}, el final de carrera de cada direccion ("a" extiende o sube).
    Con su final tocado, la seccion no arranca hacia ese lado y, si iba, se detiene."""

    def __init__(self, pares, finales=None):
        self.pares = pares
        self.finales = {cual: pin for cual, pin in (finales or {}).items() if pin is not None}
        self.marcha = None      # direccion en la que estan encendidos los reles
        self.pedido = None      # direccion que pide la Raspberry
        self.visto = 0          # cuando llego la ultima orden de mover
        self.libre_desde = None  # antes de este momento no se puede arrancar

    def tocado(self, cual):
        pin = self.finales.get(cual)
        return pin is not None and pin.value() == FINAL_ACTIVO

    def en_final(self, cual):
        """Final de carrera tocado, o tope de pasos del stepper (o la altura en manual).
        Los dos finales tocados a la vez es falla de cableado: no bloquea."""
        if self.tocado(cual) and not (len(self.finales) == 2 and self.topes() == "ab"):
            return True
        return any(par.en_tope(cual) for par in self.pares if hasattr(par, "en_tope"))

    def topes(self):
        """Los finales tocados, para la linea E: "a", "b", "ab" o ""."""
        return "".join(cual for cual in "ab" if self.tocado(cual))

    def apagar_reles(self):
        for par in self.pares:
            par.detener()
        if self.marcha is not None:
            self.marcha = None
            self.libre_desde = time.ticks_add(time.ticks_ms(), PAUSA_CAMBIO_MS)

    def detener(self):
        self.pedido = None
        self.apagar_reles()
        for par in self.pares:      # la altura deja de volver sola al centro
            if hasattr(par, "objetivo"):
                par.objetivo = None

    def mover(self, cual, ahora):
        self.visto = ahora
        self.pedido = cual
        if self.marcha is not None and self.marcha != cual:
            self.apagar_reles()     # no se invierte el motor sin hacer la pausa

    def atender(self, ahora):
        if self.libre_desde is not None and time.ticks_diff(ahora, self.libre_desde) >= 0:
            self.libre_desde = None
        if self.pedido is None:
            return
        if time.ticks_diff(ahora, self.visto) > LIMITE_SIN_ORDEN_MS:
            self.detener()
            return
        if self.en_final(self.pedido):
            # Llego al final (o ya estaba): se apaga y no arranca hacia ese lado. El pedido
            # sigue: si fue ruido y el final se suelta, arranca otra vez tras la pausa
            if self.marcha is not None:
                self.apagar_reles()
            return
        if self.marcha is None and self.libre_desde is None:
            for par in self.pares:      # arrancan juntos
                par.encender(self.pedido)
            self.marcha = self.pedido
        elif self.marcha is not None:
            for par in self.pares:      # el stepper acelera mientras sigue en marcha
                if hasattr(par, "actualizar"):
                    par.actualizar(ahora)


# Una entrada por seccion. Los nombres deben ser los de la pagina: altura, cabeza, piernas.
# Con puente H, los dos actuadores de cada seccion van en paralelo en su BTS7960
# (piernas y cabeza; la cabeza paso del L298N a su BTS7960 el 26-11).
if MODULO == "reles":
    SECCIONES = {
        "cabeza": Seccion([ParReles(26, 27), ParReles(25, 33)]),
    }
else:
    SECCIONES = {
        "piernas": Seccion([PuenteH(PIN_EXTENDER, PIN_RETRAER, PIN_HABILITAR)],
                           {"a": entrada_final(PIERNAS_FINAL_ARRIBA), "b": entrada_final(PIERNAS_FINAL_ABAJO)}),
        "cabeza": Seccion([PuenteH(CABEZA_EXTENDER, CABEZA_RETRAER)]),
    }
    if ALTURA_STEPPER:
        try:
            SECCIONES["altura"] = Seccion([Stepper(ALTURA_STEP, ALTURA_DIR, ALTURA_EN)])
        except Exception as error:      # sin altura, cabeza y piernas siguen funcionando
            print("# altura desactivada:", error)
ALTURA = SECCIONES["altura"].pares[0] if "altura" in SECCIONES else None   # el Stepper, para sus pasos

# Un MPU6050 por seccion, cada uno en su propio I2C (SoftI2C) y con su velocidad.
# Si uno falla, el otro sensor y los motores siguen igual.
SENSORES = {}
_mpu = [m for m in (("piernas", PIERNAS_MPU, PIERNAS_SCL, PIERNAS_SDA, PIERNAS_I2C_HZ),
                    ("cabeza", CABEZA_MPU, CABEZA_SCL, CABEZA_SDA, CABEZA_I2C_HZ))
        if m[1] is not None and m[0] in SECCIONES]
_guardada = leer_calibracion() if _mpu else {}
for _nombre, _direccion, _scl, _sda, _hz in _mpu:
    try:
        SENSORES[_nombre] = Inclinometro(_nombre, (_scl, _sda, _hz), _direccion, _guardada.get(_nombre, {}))
    except Exception as error:
        print("# sensor de %s desactivado: %s" % (_nombre, error))


def guardar_calibracion():
    datos = leer_calibracion()      # conserva la de un MPU que hoy no este conectado
    for nombre, sensor in SENSORES.items():
        datos[nombre] = {"plano": sensor.plano, "subido": sensor.subido, "puntos": sensor.puntos}
    escribir_guardado(ARCHIVO_CALIBRACION, datos)


def calibrar(nombre, posicion, real, ahora):
    """Empieza a promediar CALIBRAR_MS; lo termina atender_calibraciones(). "borrar" quita la tabla."""
    sensor = SENSORES[nombre]
    if posicion == "borrar":
        sensor.puntos = []
        guardar_calibracion()
        print("# %s borrar: tabla borrada" % nombre)
        return
    if SECCIONES[nombre].marcha is not None or sensor.gravedad is None:
        return      # en marcha la lectura se mueve: solo con la seccion quieta
    sensor.medicion = {"posicion": posicion, "real": real, "suma": [0, 0, 0], "n": 0,
                       "hasta": time.ticks_add(ahora, CALIBRAR_MS)}


def atender_calibraciones(ahora):
    for nombre, sensor in SENSORES.items():
        m = sensor.medicion
        if m is None:
            continue
        if SECCIONES[nombre].marcha is not None:
            sensor.medicion = None
            print("# %s %s: cancelado, se movio" % (nombre, m["posicion"]))
        elif time.ticks_diff(ahora, m["hasta"]) >= 0:
            sensor.medicion = None
            if m["n"] < CALIBRAR_MS // MPU_CADA_MS // 2:
                print("# %s %s: fallo, pocas lecturas" % (nombre, m["posicion"]))
                continue
            promedio = [round(c / m["n"], 1) for c in m["suma"]]
            texto = sensor.guardar(m["posicion"], promedio, m["real"])
            if texto:
                guardar_calibracion()
            print("# %s %s: %s" % (nombre, m["posicion"], texto or "no se guardo (" + sensor.estado() + ")"))


def ajustar_altura(accion):
    """Ordenes T y A de la altura. Todas, salvo pasar a manual, solo con la altura quieta."""
    if ALTURA is None:
        return
    seccion = SECCIONES["altura"]
    if accion == "manual":
        seccion.detener()
        ALTURA.manual, ALTURA.centro = True, False      # el pedal la mueve por fuera
        ALTURA.en.value(1)
    elif seccion.marcha is not None:
        return
    elif accion == "auto":
        ALTURA.manual = False
        ALTURA.en.value(0 if MANTENER_FUERZA else 1)
    elif ALTURA.manual:
        return      # con el pedal la cuenta no vale: primero volver a automatico
    elif accion == "centro":
        ALTURA.pasos, ALTURA.centro = 0.0, True
    elif accion == "borrar":
        ALTURA.topes = {"abajo": None, "arriba": None}
    elif accion == "arriba" and ALTURA.centro and ALTURA.pasos >= 1:
        ALTURA.topes["arriba"] = int(round(ALTURA.pasos))
    elif accion == "abajo" and ALTURA.centro and ALTURA.pasos <= -1:
        ALTURA.topes["abajo"] = int(round(ALTURA.pasos))
    else:
        return
    ALTURA.guardar()


def volver_al_centro(ahora):
    """M altura 0: va sola hacia el paso 0 y se detiene ahi, como en un tope. Solo con centro y
    en automatico. La Raspberry la repite cada 200 ms; si la Raspberry se pierde, la llama
    sin_raspberry() en cada vuelta del bucle."""
    if ALTURA is None or ALTURA.manual or not ALTURA.centro:
        return
    ALTURA.contar()
    if ALTURA.objetivo is None:     # primera orden de esta vuelta: el sentido queda fijo
        if abs(ALTURA.pasos) < 1:
            return                  # ya esta en el centro
        ALTURA.objetivo = 0
        ALTURA.vuelta = "b" if ALTURA.pasos > 0 else "a"
    SECCIONES["altura"].mover(ALTURA.vuelta, ahora)


def sin_raspberry(ahora):
    """Sin lineas validas de la Raspberry durante SIN_RASPBERRY_MS, la altura vuelve sola al centro,
    como con M altura 0 pero sin que nadie la repita, y se queda ahi. Cabeza y piernas ya se
    detuvieron solas (LIMITE_SIN_ORDEN_MS). Cuando la Raspberry vuelve, manda ella."""
    if ALTURA is not None and time.ticks_diff(ahora, ultima_valida) > SIN_RASPBERRY_MS:
        volver_al_centro(ahora)


def texto_altura():
    """Las partes de la linea E con los pasos de la altura."""
    ALTURA.contar()
    abajo, arriba = ALTURA.topes["abajo"], ALTURA.topes["arriba"]
    topes = "no" if abajo is None and arriba is None else "%s:%s" % (
        "-" if abajo is None else abajo, "-" if arriba is None else arriba)
    return ["pasos_altura=%d" % int(round(ALTURA.pasos)), "centro_altura=" + ("si" if ALTURA.centro else "no"),
            "topes_altura=" + topes, "modo_altura=" + ("manual" if ALTURA.manual else "auto")]


def detener_todo():
    for seccion in SECCIONES.values():
        seccion.detener()
    led.value(0)


def comprobacion(texto):
    suma = 0
    for letra in texto:
        suma ^= ord(letra)
    return "%02X" % suma


def responder():
    partes = ["%s=%s" % (nombre, NOMBRE_ESTADO[SECCIONES[nombre].marcha]) for nombre in sorted(SECCIONES)]
    partes += ["final_%s=%s" % (nombre, NOMBRE_FINAL[SECCIONES[nombre].topes()])
               for nombre in sorted(SECCIONES) if SECCIONES[nombre].finales]
    partes += ["ang_%s=%s" % (nombre, SENSORES[nombre].estado()) for nombre in sorted(SENSORES)]
    partes += ["rango_%s=%s" % (nombre, SENSORES[nombre].rango())
               for nombre in sorted(SENSORES) if SENSORES[nombre].rango()]
    partes += ["puntos_%s=%d" % (nombre, len(SENSORES[nombre].puntos)) for nombre in sorted(SENSORES)]
    if ALTURA is not None:
        partes += texto_altura()
    partes.append("paro=" + ("si" if paro else "no"))
    texto = "E " + " ".join(partes)
    print(texto + "*" + comprobacion(texto))


def mover_seccion(nombre, direccion, ahora):
    if nombre == "altura" and ALTURA is not None:
        ALTURA.objetivo = None      # el boton manda: deja de volver sola al centro
    SECCIONES[nombre].mover(DIRECCIONES[direccion], ahora)


def procesar(linea, ahora):
    global perro, ultima_valida, paro
    separador = linea.rfind("*")
    if separador < 0:
        return
    texto = linea[:separador]
    if linea[separador + 1:].strip() != comprobacion(texto):
        return      # linea danada: se ignora y, si era un mover, la seccion se detiene sola

    ultima_valida = ahora
    if perro is None:
        perro = machine.WDT(timeout=WATCHDOG_MS)

    partes = texto.split(" ")
    orden = partes[0]
    if orden == "M" and len(partes) == 3 and partes[1] in SECCIONES and partes[2] in DIRECCIONES:
        if paro:
            pass    # con el PARO no se mueve nada (la altura al centro si: M altura 0)
        else:
            mover_seccion(partes[1], partes[2], ahora)
    elif orden == "M" and len(partes) == 3 and partes[1] == "altura" and partes[2] == "0":
        volver_al_centro(ahora)
    elif orden == "S" and len(partes) == 2 and partes[1] in SECCIONES:
        SECCIONES[partes[1]].detener()
    elif orden == "X" and len(partes) == 1:
        detener_todo()
    elif orden == "Z" and len(partes) == 2 and partes[1] in ("0", "1"):
        paro = partes[1] == "1"
        if paro:
            detener_todo()
    elif orden == "C" and len(partes) == 3 and partes[1] in SENSORES and partes[2] in ("plano", "subido", "borrar"):
        calibrar(partes[1], partes[2], None, ahora)
    elif orden == "C" and len(partes) == 4 and partes[1] in SENSORES and partes[2] == "punto":
        try:
            real = float(partes[3])
        except ValueError:
            real = None
        if real is not None and -90 <= real <= 90:
            calibrar(partes[1], "punto", real, ahora)
    elif orden == "T" and len(partes) == 3 and partes[1] == "altura" and partes[2] in ("centro", "arriba", "abajo", "borrar"):
        ajustar_altura(partes[2])
    elif orden == "A" and len(partes) == 3 and partes[1] == "altura" and partes[2] in ("manual", "auto"):
        ajustar_altura(partes[2])
    responder()


def bucle():
    entrada = select.poll()
    entrada.register(sys.stdin, select.POLLIN)
    lector = getattr(sys.stdin, "buffer", sys.stdin)
    linea = ""
    proxima_lectura = time.ticks_ms()
    while True:
        ahora = time.ticks_ms()
        if perro is not None:
            perro.feed()

        if SENSORES and time.ticks_diff(ahora, proxima_lectura) >= 0:
            proxima_lectura = time.ticks_add(ahora, MPU_CADA_MS)
            for sensor in SENSORES.values():
                sensor.leer(ahora)
            atender_calibraciones(ahora)

        for _ in range(LARGO_MAXIMO):
            if not entrada.poll(0):
                break
            dato = lector.read(1)
            if not dato:
                break
            codigo = dato[0] if isinstance(dato, bytes) else ord(dato)
            if codigo == 10:        # fin de linea
                procesar(linea, ahora)
                linea = ""
            elif codigo != 13:
                linea = linea + chr(codigo) if len(linea) < LARGO_MAXIMO else ""

        sin_raspberry(ahora)
        activo = False
        for seccion in SECCIONES.values():
            seccion.atender(ahora)
            activo = activo or seccion.marcha is not None
        led.value(1 if activo else 0)
        time.sleep_ms(5)


def arrancar():
    detener_todo()
    for nombre in sorted(SECCIONES):
        if SECCIONES[nombre].finales:
            print("# finales de %s: %s" % (nombre, NOMBRE_FINAL[SECCIONES[nombre].topes()]))
    for nombre in sorted(SENSORES):
        SENSORES[nombre].leer(time.ticks_ms())
        print("# sensor de %s: %s" % (nombre, SENSORES[nombre].estado()))
    if ALTURA is not None:
        print("# altura: " + " ".join(texto_altura()))
    print("# camilla lista")
    try:
        bucle()
    except KeyboardInterrupt:
        detener_todo()
        if perro is not None:   # el watchdog no se puede apagar: se reinicia para dejar entrar a Thonny
            machine.reset()
    except Exception as error:
        detener_todo()
        print("# error:", error)
        time.sleep_ms(200)
        machine.reset()


if __name__ == "__main__":
    arrancar()
