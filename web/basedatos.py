#!/usr/bin/env python3
"""Perfiles de usuario y registros de pacientes, en una base SQLite (camilla.db).

Cada persona crea su perfil en la pagina (usuario + contrasena) y entra como
fisioterapeuta. Solo un administrador ve los registros de pacientes y maneja
los perfiles. El primer administrador se nombra desde la terminal.

El perfil Desarrollador es un administrador con la marca `dev`: ademas ve la
depuracion y es el unico que calibra los sensores de angulo. Solo se da desde la
terminal; desde la pagina no se puede dar ni quitar.

camilla.db queda al lado de este archivo y NO se sube a git (esta en
.gitignore): tiene datos de pacientes y el repo es publico.

Uso:
  python3 basedatos.py                  lista los perfiles
  python3 basedatos.py admin USUARIO    le da el rol de administrador (y le quita el de desarrollador)
  python3 basedatos.py desarrollador USUARIO   le da el rol de desarrollador (administrador + depuracion)
  python3 basedatos.py clave USUARIO    le pone una contrasena nueva
"""
import getpass
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

import reloj

ARCHIVO = Path(__file__).parent / "camilla.db"
VUELTAS = 300_000  # PBKDF2: ~0.4 s en la Raspberry, frena a quien intente adivinar
ROLES = {"admin": "Administrador", "fisio": "Fisioterapeuta"}  # los que se pueden dar desde la pagina
NOMBRES_ROL = dict(ROLES, dev="Desarrollador")  # "dev" = admin con la marca dev (solo por terminal)
ADMINS = ("admin", "dev")  # roles que ven Registros y Usuarios
CLAVE_MINIMA = 6
EDAD_MAXIMA = 120  # anos: limita la fecha de nacimiento

# Reglas de los campos del paciente. Iguales en vistas/pacientes.js
TEXTOS = {"nombres": 60, "apellidos": 60, "carne": 20, "lugar_origen": 80, "correo": 100,
          "emergencia_nombre": 80, "fisioterapeuta": 80}  # largo maximo
PARRAFOS = {"diagnostico": 1000, "notas": 2000}  # respetan los saltos de linea
TELEFONOS = ("telefono", "emergencia_telefono")  # 8 numeros de Guatemala
SEXOS = {"F": "Femenino", "M": "Masculino"}
MEDIDAS = {  # (minimo, maximo, decimales, aviso)
    "estatura": (0.3, 2.5, 2, "La estatura va de 0.30 a 2.50 m."),
    "peso": (1, 900, 1, "El peso va de 1 a 900 lb."),
    "dolor": (0, 10, 0, "El dolor es un número entero de 0 a 10."),  # escala de dolor: 0 = sin dolor
}

TABLAS = """
CREATE TABLE IF NOT EXISTS usuarios (
    id      INTEGER PRIMARY KEY,
    usuario TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nombre  TEXT NOT NULL,
    rol     TEXT NOT NULL DEFAULT 'fisio' CHECK (rol IN ('admin', 'fisio')),
    activo  INTEGER NOT NULL DEFAULT 1,
    dev     INTEGER NOT NULL DEFAULT 0,
    pin     TEXT,              -- PIN de 4 numeros para abrir Registros y Usuarios en un equipo recordado (cifrado)
    pin_sal TEXT,
    sal     TEXT NOT NULL,
    clave   TEXT NOT NULL,
    creado  TEXT NOT NULL
);
"""
# Todos los campos del paciente son opcionales (vacio = NULL)
TABLA_PACIENTES = """
CREATE TABLE IF NOT EXISTS pacientes (
    id                  INTEGER PRIMARY KEY,
    nombres             TEXT,
    apellidos           TEXT,
    sexo                TEXT,     -- F o M
    nacimiento          TEXT,     -- AAAA-MM-DD
    dpi                 TEXT,     -- 13 numeros
    carne               TEXT,
    lugar_origen        TEXT,
    telefono            TEXT,     -- 8 numeros
    correo              TEXT,
    emergencia_nombre   TEXT,
    emergencia_telefono TEXT,
    estatura            REAL,     -- metros
    peso                REAL,     -- libras
    fisioterapeuta      TEXT,
    diagnostico         TEXT,
    dolor               INTEGER,  -- 0 a 10
    proxima_cita        TEXT,     -- AAAA-MM-DD HH:MM (24 h)
    notas               TEXT,
    creado              TEXT NOT NULL,
    creado_por          TEXT NOT NULL
)"""
TABLAS += TABLA_PACIENTES + ";"
# "Recordar este equipo" (la tablet de control): el equipo guarda una llave y aqui solo
# queda su huella (sha256). Un perfil tiene a lo mas una: entrar en otro equipo la anula
TABLAS += """
CREATE TABLE IF NOT EXISTS llaves (
    huella     TEXT PRIMARY KEY,
    id_usuario INTEGER NOT NULL,
    creada     TEXT NOT NULL,
    usada      TEXT NOT NULL,     -- AAAA-MM-DD HH:MM: vence LLAVE_DIAS despues del ultimo uso
    pin        TEXT,              -- ya no se usa: desde el 06-12 el PIN va en usuarios
    pin_sal    TEXT
);"""
LLAVE_DIAS = 30
# El registro nuevo que un perfil dejo a medias: se guarda solo mientras escribe (vistas/pacientes.js)
TABLAS += """
CREATE TABLE IF NOT EXISTS borradores (
    id_usuario INTEGER PRIMARY KEY,   -- uno por perfil
    datos      TEXT NOT NULL,         -- JSON con lo escrito en el formulario, tal cual (sin revisar)
    guardado   TEXT NOT NULL
);"""
# Columnas que llena el formulario. Nombres fijos: nunca vienen del usuario
CAMPOS_PACIENTE = ("nombres", "apellidos", "sexo", "nacimiento", "dpi", "carne", "lugar_origen",
                   "telefono", "correo", "emergencia_nombre", "emergencia_telefono", "estatura", "peso",
                   "fisioterapeuta", "diagnostico", "dolor", "proxima_cita", "notas")
# Lo que guarda un borrador: los mismos campos, con la cita en sus cuatro controles
CAMPOS_BORRADOR = tuple(c for c in CAMPOS_PACIENTE if c != "proxima_cita") + (
    "cita_fecha", "cita_hora", "cita_minuto", "cita_periodo")


def abrir():
    con = sqlite3.connect(ARCHIVO, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def iniciar():
    """Crea la base si no existe, solo legible por el dueno (tiene datos de pacientes)."""
    ARCHIVO.touch(mode=0o600, exist_ok=True)
    with closing(abrir()) as con, con:
        con.executescript(TABLAS)
    with closing(abrir()) as con:
        migrar_pacientes(con)
    with closing(abrir()) as con, con:  # pacientes de antes del lugar de origen (06-12)
        if "lugar_origen" not in {c["name"] for c in con.execute("PRAGMA table_info(pacientes)")}:
            con.execute("ALTER TABLE pacientes ADD COLUMN lugar_origen TEXT")
    with closing(abrir()) as con, con:  # llaves de antes del PIN (23-11)
        columnas = {c["name"] for c in con.execute("PRAGMA table_info(llaves)")}
        for columna in ("pin", "pin_sal"):
            if columna not in columnas:
                con.execute(f"ALTER TABLE llaves ADD COLUMN {columna} TEXT")
    with closing(abrir()) as con, con:  # perfiles de antes del rol Desarrollador (26-11)
        if "dev" not in {c["name"] for c in con.execute("PRAGMA table_info(usuarios)")}:
            con.execute("ALTER TABLE usuarios ADD COLUMN dev INTEGER NOT NULL DEFAULT 0")
    with closing(abrir()) as con, con:  # el PIN pasa de la llave del equipo al perfil (06-12): no se pierde al salir
        if "pin" not in {c["name"] for c in con.execute("PRAGMA table_info(usuarios)")}:
            con.execute("ALTER TABLE usuarios ADD COLUMN pin TEXT")
            con.execute("ALTER TABLE usuarios ADD COLUMN pin_sal TEXT")
            for f in con.execute("SELECT id_usuario, pin, pin_sal FROM llaves WHERE pin IS NOT NULL").fetchall():
                con.execute("UPDATE usuarios SET pin = ?, pin_sal = ? WHERE id = ?", (f["pin"], f["pin_sal"], f["id_usuario"]))


def migrar_pacientes(con):
    """Bases de antes del 12-11: pacientes tenia solo nombre y edad, obligatorios.
    Se rehace la tabla con los campos nuevos: el nombre se parte en nombres y apellidos
    (se corrige al editar) y la edad pasa a las notas para no perderla."""
    if "edad" not in {c["name"] for c in con.execute("PRAGMA table_info(pacientes)")}:
        return
    viejos = con.execute("SELECT * FROM pacientes").fetchall()
    con.execute("BEGIN")  # todo o nada
    con.execute(TABLA_PACIENTES.replace("IF NOT EXISTS pacientes", "pacientes_nueva"))
    for f in viejos:
        con.execute("INSERT INTO pacientes_nueva (id, nombres, apellidos, notas, creado, creado_por) VALUES (?, ?, ?, ?, ?, ?)",
                    (f["id"], *partir_nombre(f["nombre"]), f"Edad al registrarlo: {f['edad']} años",
                     f["creado"], f["creado_por"]))
    con.execute("DROP TABLE pacientes")
    con.execute("ALTER TABLE pacientes_nueva RENAME TO pacientes")
    con.commit()


def partir_nombre(completo):
    """'Maria Jose Lopez Garcia' -> ('Maria Jose', 'Lopez Garcia'). Con 2 o 3 palabras solo la primera es nombre."""
    palabras = limpiar(completo, 120).split()
    corte = 2 if len(palabras) >= 4 else 1
    return " ".join(palabras[:corte]) or None, " ".join(palabras[corte:]) or None


def ahora():
    return reloj.texto("%Y-%m-%d %H:%M")  # hora corregida: la Raspberry no tiene reloj propio


def cifrar(clave, sal):
    return hashlib.pbkdf2_hmac("sha256", clave.encode(), bytes.fromhex(sal), VUELTAS).hex()


def limpiar(texto, largo):
    """Sin espacios de mas y con un largo maximo."""
    return " ".join(str(texto or "").split())[:largo]


def limpiar_parrafos(texto, largo):
    """Como limpiar, pero respeta los saltos de linea (a lo mas una linea en blanco seguida)."""
    lineas = (" ".join(linea.split()) for linea in str(texto or "").splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip()[:largo]


def leer_fecha(texto, formato):
    try:
        return datetime.strptime(texto, formato)
    except ValueError:
        return None


def publico(fila):
    """Lo que se puede mostrar de un perfil (sin la contrasena). rol: "admin", "fisio" o "dev"."""
    rol = "dev" if fila["rol"] == "admin" and fila["dev"] else fila["rol"]
    return {"id": fila["id"], "usuario": fila["usuario"], "nombre": fila["nombre"],
            "rol": rol, "activo": bool(fila["activo"]), "creado": fila["creado"]}


# ---------- perfiles ----------
def revisar_clave(clave):
    if not re.fullmatch(r"[A-Za-z0-9]*", clave):  # sin tildes, ñ, simbolos ni espacios (igual en index.html)
        return "La contraseña solo puede tener letras y números, sin tildes, símbolos ni espacios."
    if len(clave) < CLAVE_MINIMA:
        return f"La contraseña debe tener al menos {CLAVE_MINIMA} caracteres."
    if len(clave) > 100:
        return "La contraseña es demasiado larga."
    return None


def crear_usuario(usuario, nombre, clave):
    """Perfil nuevo como fisioterapeuta. Devuelve (perfil, None) o (None, (campo, mensaje))."""
    usuario = str(usuario or "").strip().lower()
    nombre = str(nombre or "").strip()
    clave = str(clave or "")
    if not nombre:
        return None, ("nombre", "Escribe tu nombre.")
    if not re.fullmatch(r"[A-Za-z]{2,40}", nombre):  # solo letras: sin numeros, tildes, ñ, simbolos ni espacios (igual en index.html)
        return None, ("nombre", "El nombre debe tener de 2 a 40 letras, sin números, tildes, símbolos ni espacios.")
    if not re.fullmatch(r"[a-z0-9]{3,20}", usuario):  # sin tildes, ñ, simbolos ni espacios (igual en index.html)
        return None, ("usuario", "El usuario debe tener de 3 a 20 caracteres: solo letras y números, sin tildes, símbolos ni espacios.")
    if error := revisar_clave(clave):
        return None, ("clave", error)
    sal = secrets.token_hex(16)
    try:
        with closing(abrir()) as con, con:
            cursor = con.execute(
                "INSERT INTO usuarios (usuario, nombre, sal, clave, creado) VALUES (?, ?, ?, ?, ?)",
                (usuario, nombre, sal, cifrar(clave, sal), ahora()))
            fila = con.execute("SELECT * FROM usuarios WHERE id = ?", (cursor.lastrowid,)).fetchone()
    except sqlite3.IntegrityError:
        return None, ("usuario", "Ese usuario ya existe. Elige otro.")
    return publico(fila), None


def comprobar(usuario, clave):
    """El perfil si el usuario existe y la contrasena es correcta, si no None."""
    with closing(abrir()) as con:
        fila = con.execute("SELECT * FROM usuarios WHERE usuario = ?", (str(usuario or "").strip(),)).fetchone()
    if fila is None:
        cifrar(str(clave), secrets.token_hex(16))  # tarda lo mismo: no se nota si el usuario existe
        return None
    if not hmac.compare_digest(cifrar(str(clave), fila["sal"]), fila["clave"]):
        return None
    return publico(fila)


def usuarios():
    with closing(abrir()) as con:
        return [publico(f) for f in con.execute("SELECT * FROM usuarios ORDER BY nombre COLLATE NOCASE")]


def buscar_usuario(id_usuario):
    with closing(abrir()) as con:
        fila = con.execute("SELECT * FROM usuarios WHERE id = ?", (id_usuario,)).fetchone()
    return publico(fila) if fila else None


def hay_admin():
    with closing(abrir()) as con:
        return con.execute("SELECT 1 FROM usuarios WHERE rol = 'admin' AND activo = 1").fetchone() is not None


def cambiar_usuario(id_usuario, **campos):
    """Cambia rol, activo o clave de un perfil. Devuelve True si existia."""
    if "clave" in campos:
        campos["sal"] = secrets.token_hex(16)
        campos["clave"] = cifrar(campos["clave"], campos["sal"])
    if "clave" in campos or campos.get("activo") == 0:  # tambien pierde su PIN: lo crea de nuevo al entrar
        campos.update(pin=None, pin_sal=None)
    columnas = ", ".join(f"{c} = ?" for c in campos)  # nombres fijos: los pone el servidor, no el usuario
    with closing(abrir()) as con, con:
        if "clave" in campos or campos.get("activo") == 0:  # contrasena nueva o perfil desactivado: ningun equipo entra solo
            con.execute("DELETE FROM llaves WHERE id_usuario = ?", (id_usuario,))
        return con.execute(f"UPDATE usuarios SET {columnas} WHERE id = ?",
                           (*campos.values(), id_usuario)).rowcount == 1


def borrar_todo_menos(id_usuario):
    """Boton del perfil Desarrollador: borra todos los pacientes y todos los perfiles menos el suyo.
    Antes copia el archivo entero (respaldar).
    Devuelve (nombre del respaldo, pacientes borrados, ids de los perfiles borrados)."""
    respaldo = respaldar()
    with closing(abrir()) as con, con:
        otros = [f["id"] for f in con.execute("SELECT id FROM usuarios WHERE id != ?", (id_usuario,))]
        pacientes = con.execute("DELETE FROM pacientes").rowcount
        con.execute("DELETE FROM borradores")  # tambien son datos de pacientes
        con.execute("DELETE FROM llaves WHERE id_usuario != ?", (id_usuario,))
        con.execute("DELETE FROM usuarios WHERE id != ?", (id_usuario,))
    return respaldo, pacientes, otros


def respaldar():
    """Copia el archivo entero a camilla.db.respaldo-AAAA-MM-DD_HHMMSS (al lado, fuera de git). Devuelve su nombre."""
    respaldo = ARCHIVO.with_name(f"{ARCHIVO.name}.respaldo-{datetime.now():%Y-%m-%d_%H%M%S}")
    with closing(abrir()) as con, closing(sqlite3.connect(respaldo)) as copia:
        con.backup(copia)  # copia consistente aunque otra peticion este escribiendo
    respaldo.chmod(0o600)  # tiene datos de pacientes, igual que camilla.db
    return respaldo.name


def borrar_usuario(id_usuario):
    with closing(abrir()) as con, con:
        con.execute("DELETE FROM llaves WHERE id_usuario = ?", (id_usuario,))
        con.execute("DELETE FROM borradores WHERE id_usuario = ?", (id_usuario,))
        return con.execute("DELETE FROM usuarios WHERE id = ?", (id_usuario,)).rowcount == 1


# ---------- equipos recordados ----------
def huella(llave):
    return hashlib.sha256(str(llave).encode()).hexdigest()


def crear_llave(id_usuario):
    """Llave nueva para el equipo donde se entro. Anula las de otros equipos del mismo perfil."""
    llave = secrets.token_urlsafe(32)
    with closing(abrir()) as con, con:
        con.execute("DELETE FROM llaves WHERE id_usuario = ?", (id_usuario,))
        con.execute("INSERT INTO llaves (huella, id_usuario, creada, usada) VALUES (?, ?, ?, ?)",
                    (huella(llave), id_usuario, ahora(), ahora()))
    return llave


def usar_llave(llave):
    """El perfil de esa llave si sigue vigente y el perfil activo, si no None. Renueva el vencimiento."""
    if not isinstance(llave, str) or not llave:
        return None
    with closing(abrir()) as con, con:
        fila = con.execute("SELECT * FROM llaves WHERE huella = ?", (huella(llave),)).fetchone()
        if fila is None:
            return None
        usada = leer_fecha(fila["usada"], "%Y-%m-%d %H:%M")
        perfil = con.execute("SELECT * FROM usuarios WHERE id = ?", (fila["id_usuario"],)).fetchone()
        if usada is None or (reloj.ahora() - usada).days >= LLAVE_DIAS or perfil is None or not perfil["activo"]:
            con.execute("DELETE FROM llaves WHERE huella = ?", (fila["huella"],))
            return None
        con.execute("UPDATE llaves SET usada = ? WHERE huella = ?", (ahora(), fila["huella"]))
    return publico(perfil)


def borrar_llaves(id_usuario, excepto=None):
    """Anula los equipos recordados de un perfil (menos la huella `excepto`)."""
    with closing(abrir()) as con, con:
        con.execute("DELETE FROM llaves WHERE id_usuario = ? AND huella IS NOT ?", (id_usuario, excepto))


# El PIN es del perfil, no del equipo: sigue ahi despues de "Salir" o de entrar de nuevo con contrasena
def tiene_pin(id_usuario):
    with closing(abrir()) as con:
        fila = con.execute("SELECT pin FROM usuarios WHERE id = ?", (id_usuario,)).fetchone()
    return bool(fila and fila["pin"])


def guardar_pin(id_usuario, pin):
    """PIN nuevo para ese perfil. Devuelve False si el perfil ya no existe."""
    sal = secrets.token_hex(16)
    with closing(abrir()) as con, con:
        return con.execute("UPDATE usuarios SET pin = ?, pin_sal = ? WHERE id = ?",
                           (cifrar(pin, sal), sal, id_usuario)).rowcount == 1


def comprobar_pin(id_usuario, pin):
    with closing(abrir()) as con:
        fila = con.execute("SELECT pin, pin_sal FROM usuarios WHERE id = ?", (id_usuario,)).fetchone()
    if not fila or not fila["pin"]:
        return False
    return hmac.compare_digest(cifrar(str(pin), fila["pin_sal"]), fila["pin"])


def borrar_llave(huella_llave):
    with closing(abrir()) as con, con:
        con.execute("DELETE FROM llaves WHERE huella = ?", (huella_llave,))


# ---------- registros de pacientes ----------
def pacientes():
    with closing(abrir()) as con:
        return [dict(f) for f in con.execute("SELECT * FROM pacientes ORDER BY id DESC")]


def revisar_paciente(datos):
    """Los campos del paciente ya limpios. Todos son opcionales: lo vacio queda None.
    Devuelve (campos, None) o (None, (campo, mensaje)). Reglas iguales en vistas/pacientes.js."""
    campos = {c: limpiar(datos.get(c), largo) for c, largo in TEXTOS.items()}
    campos.update({c: limpiar_parrafos(datos.get(c), largo) for c, largo in PARRAFOS.items()})
    campos["sexo"] = str(datos.get("sexo") or "")
    campos["dpi"] = re.sub(r"[\s-]", "", str(datos.get("dpi") or ""))
    campos["nacimiento"] = str(datos.get("nacimiento") or "").strip()
    campos["proxima_cita"] = str(datos.get("proxima_cita") or "").strip().replace("T", " ")
    campos["correo"] = campos["correo"].lower()

    if campos["sexo"] and campos["sexo"] not in SEXOS:
        return None, ("sexo", "Elige femenino o masculino.")
    if campos["dpi"] and not re.fullmatch(r"\d{13}", campos["dpi"]):
        return None, ("dpi", "El DPI debe tener 13 dígitos.")
    for campo in TELEFONOS:
        numero = re.sub(r"[\s-]", "", str(datos.get(campo) or ""))  # la pagina lo manda como 5555 1234
        if numero and not re.fullmatch(r"\d{8}", numero):
            return None, (campo, "El teléfono debe tener 8 dígitos.")
        campos[campo] = numero
    if campos["correo"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", campos["correo"]):
        return None, ("correo", "El correo no es válido.")
    if campos["nacimiento"]:
        nacio = leer_fecha(campos["nacimiento"], "%Y-%m-%d")
        hoy = reloj.hoy()
        if nacio is None:
            return None, ("nacimiento", "La fecha no es válida.")
        if nacio.date() > hoy:
            return None, ("nacimiento", "La fecha de nacimiento no puede ser futura.")
        if nacio.year < hoy.year - EDAD_MAXIMA:
            return None, ("nacimiento", f"La fecha de nacimiento es de hace más de {EDAD_MAXIMA} años.")
        campos["nacimiento"] = nacio.strftime("%Y-%m-%d")
    if campos["proxima_cita"]:
        cita = leer_fecha(campos["proxima_cita"], "%Y-%m-%d %H:%M")
        if cita is None:
            return None, ("proxima_cita", "La fecha y la hora no son válidas.")
        campos["proxima_cita"] = cita.strftime("%Y-%m-%d %H:%M")
    for campo, (minimo, maximo, decimales, aviso) in MEDIDAS.items():
        valor = datos.get(campo)
        if valor is None or valor == "":
            campos[campo] = None
            continue
        if (isinstance(valor, bool) or not isinstance(valor, (int, float)) or not minimo <= valor <= maximo
                or (decimales == 0 and valor != int(valor))):
            return None, (campo, aviso)
        campos[campo] = round(valor, decimales) if decimales else int(valor)
    campos = {c: (v if v != "" else None) for c, v in campos.items()}
    if all(v is None for v in campos.values()):
        return None, (None, "Completa al menos un campo.")
    return campos, None


def guardar_paciente(id_paciente, datos, quien):
    """Nuevo (id None) o editado. Devuelve (id, None) o (None, (campo, mensaje))."""
    campos, error = revisar_paciente(datos)
    if error:
        return None, error
    valores = [campos[c] for c in CAMPOS_PACIENTE]
    with closing(abrir()) as con, con:
        if id_paciente is None:
            columnas = ", ".join((*CAMPOS_PACIENTE, "creado", "creado_por"))
            marcas = ", ".join("?" * (len(CAMPOS_PACIENTE) + 2))
            return con.execute(f"INSERT INTO pacientes ({columnas}) VALUES ({marcas})",
                               (*valores, ahora(), quien)).lastrowid, None
        cambios = ", ".join(f"{c} = ?" for c in CAMPOS_PACIENTE)
        if con.execute(f"UPDATE pacientes SET {cambios} WHERE id = ?", (*valores, id_paciente)).rowcount == 1:
            return id_paciente, None
    return None, (None, "Ese registro ya no existe.")


def borrar_paciente(id_paciente):
    with closing(abrir()) as con, con:
        return con.execute("DELETE FROM pacientes WHERE id = ?", (id_paciente,)).rowcount == 1


def borrar_pacientes(ids):
    """Varios registros a la vez, con copia previa del archivo. Devuelve (nombre del respaldo, borrados);
    (None, 0) si ninguno existe."""
    with closing(abrir()) as con:
        existen = {f["id"] for f in con.execute("SELECT id FROM pacientes")}
    ids = [i for i in dict.fromkeys(ids) if i in existen]
    if not ids:
        return None, 0
    respaldo = respaldar()
    with closing(abrir()) as con, con:
        con.executemany("DELETE FROM pacientes WHERE id = ?", [(i,) for i in ids])
    return respaldo, len(ids)


# ---------- borrador del registro nuevo ----------
def guardar_borrador(id_usuario, datos):
    """Lo escrito en "Nuevo registro", tal cual (puede estar a medias). Vacio borra el borrador.
    Devuelve cuando se guardo, o None si quedo vacio."""
    limpio = {}
    for campo in CAMPOS_BORRADOR:
        valor = datos.get(campo)
        if isinstance(valor, str) and valor:
            limpio[campo] = valor[:PARRAFOS.get(campo) or TEXTOS.get(campo) or 40]
    if not any(v.strip() for c, v in limpio.items() if c != "cita_minuto"):  # el minuto siempre trae "00"
        borrar_borrador(id_usuario)
        return None
    guardado = ahora()
    with closing(abrir()) as con, con:
        con.execute("INSERT OR REPLACE INTO borradores (id_usuario, datos, guardado) VALUES (?, ?, ?)",
                    (id_usuario, json.dumps(limpio, ensure_ascii=False), guardado))
    return guardado


def borrador(id_usuario):
    """(datos, guardado) del borrador de ese perfil, o (None, None)."""
    with closing(abrir()) as con:
        fila = con.execute("SELECT datos, guardado FROM borradores WHERE id_usuario = ?", (id_usuario,)).fetchone()
    return (json.loads(fila["datos"]), fila["guardado"]) if fila else (None, None)


def borrar_borrador(id_usuario):
    with closing(abrir()) as con, con:
        con.execute("DELETE FROM borradores WHERE id_usuario = ?", (id_usuario,))


# ---------- desde la terminal ----------
def buscar_por_usuario(usuario):
    with closing(abrir()) as con:
        return con.execute("SELECT * FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()


if __name__ == "__main__":
    iniciar()
    orden = sys.argv[1:]
    if not orden:
        for u in usuarios():
            print(f"  {u['usuario']:<20} {NOMBRES_ROL[u['rol']]:<15} {'activo' if u['activo'] else 'desactivado':<12} {u['nombre']}")
        if not hay_admin():
            print("No hay administrador. Crea tu perfil en la pagina y luego:  python3 web/basedatos.py admin TU_USUARIO")
    elif orden[0] == "revisar":  # lo usa encender_red.sh: solo avisa si falta el administrador
        if not hay_admin():
            print("Aviso: no hay administrador. Crea tu perfil en la pagina y luego:  python3 web/basedatos.py admin TU_USUARIO")
    elif len(orden) == 2 and orden[0] in ("admin", "desarrollador", "clave"):
        fila = buscar_por_usuario(orden[1])
        if fila is None:
            sys.exit(f"No existe el usuario {orden[1]!r}. Primero se crea el perfil en la pagina.")
        if orden[0] in ("admin", "desarrollador"):
            dev = int(orden[0] == "desarrollador")
            cambiar_usuario(fila["id"], rol="admin", dev=dev, activo=1)
            print(f"{fila['usuario']} ahora es {'desarrollador' if dev else 'administrador'}. "
                  "Si tenia la pagina abierta, que salga y vuelva a entrar.")
        else:
            clave = getpass.getpass("Contraseña nueva: ")
            if error := revisar_clave(clave):
                sys.exit(error)
            if clave != getpass.getpass("Repítela: "):
                sys.exit("No coinciden. No se cambio nada.")
            cambiar_usuario(fila["id"], clave=clave)
            print("Listo: contraseña cambiada.")
    else:
        sys.exit(__doc__)
