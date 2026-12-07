/* Pedidos de administracion: el servidor solo los acepta con rol admin. */
import { descargar, llamar } from './cliente.js';

export const ADMIN = {
  // POST /api/pacientes/lista            -> {ok, pacientes:[{id, ...campos, creado, creado_por}], borrador: true|false}
  //   campos (todos opcionales, null si vacio): nombres, apellidos, sexo, nacimiento, dpi, carne, lugar_origen,
  //   telefono, correo, emergencia_nombre, emergencia_telefono, estatura (m), peso (lb), fisioterapeuta,
  //   diagnostico, dolor (0-10), proxima_cita ("AAAA-MM-DD HH:MM", 24 h), notas
  pacientes() { return llamar('/api/pacientes/lista'); },
  // POST /api/pacientes/guardar {id|null, ...campos}   id null = registro nuevo
  guardarPaciente(paciente) { return llamar('/api/pacientes/guardar', paciente); },
  // POST /api/pacientes/borrar {id}
  borrarPaciente(id) { return llamar('/api/pacientes/borrar', { id }); },
  // POST /api/pacientes/borrar-varios {ids:[...]}  -> {ok, borrados}   el servidor copia antes la base de datos
  borrarPacientes(ids) { return llamar('/api/pacientes/borrar-varios', { ids }, 20000); },
  // Borrador del registro nuevo: uno por perfil, lo escrito tal cual (la cita en cita_fecha, cita_hora, cita_minuto y cita_periodo)
  // POST /api/pacientes/borrador                    -> {ok, borrador: {...}|null, guardado: "AAAA-MM-DD HH:MM"}
  borrador() { return llamar('/api/pacientes/borrador'); },
  // POST /api/pacientes/borrador/guardar {datos}    -> {ok, guardado}   vacio = se borra (guardado: null)
  guardarBorrador(datos, sigue) { return llamar('/api/pacientes/borrador/guardar', { datos }, 5000, sigue); },
  // POST /api/pacientes/borrador/borrar
  borrarBorrador() { return llamar('/api/pacientes/borrador/borrar'); },
  // POST /api/pacientes/excel {ids:[...]}  -> archivo .xlsx con esos registros, en ese orden
  excelPacientes(ids) { return descargar('/api/pacientes/excel', { ids }); },
  // POST /api/usuarios/lista            -> {ok, usuarios:[{id, usuario, nombre, rol, activo, creado}]}
  usuarios() { return llamar('/api/usuarios/lista'); },
  // POST /api/usuarios/{rol|activo|clave|borrar} {id, rol|activo|clave}   nunca el perfil propio
  cambiarUsuario(accion, datos) { return llamar('/api/usuarios/' + accion, datos); }
};
