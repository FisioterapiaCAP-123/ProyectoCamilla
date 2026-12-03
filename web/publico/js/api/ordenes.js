/* Salida de datos: lo que el panel le manda al servidor. */
import { MANTENER_MS } from '../config.js';
import { panel } from '../estado.js';
import { enviar, llamar } from './cliente.js';
import { consultar } from './sondeo.js';

let mantenerId = null;
let ultimoNumero = Date.now();

/* El servidor ignora un "mover" que llegue despues de un "detener" mas nuevo */
function numerada(datos) {
  return Object.assign({}, datos, { n: ++ultimoNumero });
}

/* Ordenes de control: despues se pregunta el estado ya, sin esperar al segundo */
function enviarControl(ruta, datos) {
  return enviar(ruta, datos).then((r) => { consultar(); return r; });
}

export const SERVIDOR = {
  // POST /api/login   {usuario, clave}
  //   -> {ok:true, usuario:"usuario1", nombre:"Persona", rol:"admin"|"fisio", sesion:"token",
  //       control:{titular:"Persona"|null, usuario:"usuario1"|null}}
  //   -> {ok:false, mensaje:"..."}
  login(usuario, clave, recordar) {
    return llamar('/api/login', { usuario, clave, recordar: Boolean(recordar), hora: Date.now() }, 8000);
  },
  // hora: la del equipo, en ms. La Raspberry no tiene reloj propio y corrige la suya con ella
  reanudar(llave) {
    return llamar('/api/reanudar', { llave, hora: Date.now() }, 8000);
  },
  // POST /api/registro {usuario, nombre, clave}   perfil nuevo (fisioterapeuta) y entra
  //   -> igual que login, o {ok:false, campo:"usuario"|"nombre"|"clave", mensaje:"..."}
  registro(usuario, nombre, clave) {
    return llamar('/api/registro', { usuario, nombre, clave, hora: Date.now() }, 8000);
  },

  // POST /api/logout          libera el control si lo tenia
  logout() { return enviar('/api/logout'); },

  // POST /api/apagar          apaga la Raspberry (quien tiene el control o un administrador)
  apagar() { return enviar('/api/apagar'); },

  // POST /api/mover {seccion, dir}         arranca el motor
  // Se repite mientras se mantiene el boton: si deja de llegar (WiFi caido,
  // pagina cerrada) el servidor para el motor solo en 1 s.
  mover(seccion, dir) {
    clearInterval(mantenerId);
    enviar('/api/mover', numerada({ seccion, dir }));
    mantenerId = setInterval(() => {
      llamar('/api/mover', numerada({ seccion, dir })).catch(() => {});
    }, MANTENER_MS);
  },
  // POST /api/detener {seccion}
  detener(seccion) {
    clearInterval(mantenerId);
    mantenerId = null;
    enviar('/api/detener', numerada({ seccion }));
  },
  // POST /api/paro {activo}                no requiere tener el control ni haber entrado
  paro(activo) {
    panel.paroPedidoEn = Date.now();
    enviar('/api/paro', { activo });
  },

  // POST /api/control/tomar                solo si no lo tiene nadie
  tomarControl() { return enviarControl('/api/control/tomar'); },
  // POST /api/control/solicitar            el servidor avisa al titular
  solicitarControl() { return enviarControl('/api/control/solicitar'); },
  // POST /api/control/cancelar
  cancelarSolicitud() { return enviarControl('/api/control/cancelar'); },
  // POST /api/control/responder {id, aceptar}
  responderSolicitud(solicitud, aceptar) {
    return enviarControl('/api/control/responder', { id: solicitud ? solicitud.id : null, aceptar: Boolean(aceptar) });
  },
  // POST /api/control/liberar
  liberarControl() { return enviarControl('/api/control/liberar'); },

  // POST /api/calibrar {seccion, posicion:"plano"|"subido"|"punto"|"borrar", angulo (con punto: lo que marca el celular)}
  //   solo perfil Desarrollador, con la seccion quieta -> {ok:true} o {ok:false, mensaje:"..."};
  //   el resultado se ve en hardware.sensores y hardware.calibracion (aviso del ESP32)
  calibrar(seccion, posicion, angulo) {
    return enviarControl('/api/calibrar', angulo === undefined ? { seccion, posicion } : { seccion, posicion, angulo });
  },

  // POST /api/altura {accion:"centro"|"arriba"|"abajo"|"borrar"|"manual"|"auto"}
  //   solo perfil Desarrollador: pasos del motor de la altura (centro y topes) y su modo (manual = pedal).
  //   La vuelta sola al centro no tiene orden: la hace el servidor siempre (servidor.py, atender_vuelta)
  //   -> {ok:true} o {ok:false, mensaje:"..."}; el resultado se ve en hardware.altura
  altura(accion) { return enviarControl('/api/altura', { accion }); }
};
