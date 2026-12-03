/* Sistema: solo el perfil Desarrollador (el servidor tambien lo revisa).
   Apagar o encender la red Camilla y borrar la base de datos (todo menos el propio perfil,
   con copia previa del archivo). Mientras el panel esta abierto pregunta el estado de la red. */
import { llamar } from '../api/cliente.js';
import { sesion } from '../estado.js';
import { confirmar } from '../ui/modales.js';
import { registrar } from '../ui/registro.js';
import { porId } from '../utilidades.js';

const CADA_MS = 3000;
const detalles = porId('detallesSistema');
const mensaje = porId('sisMensaje');
const campo = porId('sisConfirmar');
const boton = porId('btnBorrarTodo');

function decir(r, siFalla) {
  mensaje.textContent = (r && r.mensaje) || siFalla;
  mensaje.classList.toggle('text-danger', !(r && r.ok));
  if (r && r.mensaje) registrar('← ' + r.mensaje);
}

function red(accion) {
  const apagar = accion === 'apagar';
  confirmar(apagar ? '¿Apagar la red Camilla?' : '¿Encender la red Camilla?',
    apagar ? 'Los equipos conectados a la red Camilla perderán la conexión. La Raspberry vuelve a su WiFi de siempre.'
      : 'La Raspberry deja su WiFi de siempre y esta conexión se cortará. Después conéctate a la red Camilla.',
    apagar ? 'Apagar red' : 'Encender red', apagar, () => {
      llamar('/api/dev/red', { accion }, 8000).then((r) => decir(r, 'No se pudo.'), () => decir(null, 'Sin respuesta del servidor.'));
    });
}

function borrarTodo(e) {
  e.preventDefault();
  if (campo.value !== 'BORRAR') return;
  confirmar('¿Borrar toda la base de datos?',
    'Se borran todos los registros de pacientes y todos los perfiles, menos el tuyo. Antes se guarda una copia del archivo.',
    'Borrar todo', true, () => {
      boton.disabled = true;
      llamar('/api/dev/borrar', { confirmar: campo.value }, 15000).then((r) => {
        decir(r, 'No se pudo borrar.');
        if (r && r.ok) campo.value = '';
        boton.disabled = campo.value !== 'BORRAR';
      }, () => { decir(null, 'Sin respuesta del servidor.'); boton.disabled = campo.value !== 'BORRAR'; });
    });
}

let reloj = null;

function consultarRed() {
  if (!detalles.open || sesion.rol !== 'dev') {
    clearInterval(reloj);
    reloj = null;
    return;
  }
  llamar('/api/depuracion', {}, 2500).then((d) => {
    porId('sisRed').textContent = (d && d.ok && d.red) || 'sin respuesta';
  }, () => { porId('sisRed').textContent = 'sin respuesta'; });
}

export function iniciarSistema() {
  porId('btnRedApagar').addEventListener('click', () => red('apagar'));
  porId('btnRedEncender').addEventListener('click', () => red('encender'));
  campo.addEventListener('input', () => { boton.disabled = campo.value !== 'BORRAR'; });
  porId('formBorrarTodo').addEventListener('submit', borrarTodo);
  detalles.addEventListener('toggle', () => {
    clearInterval(reloj);
    reloj = null;
    if (detalles.open) {
      consultarRed();
      reloj = setInterval(consultarRed, CADA_MS);
    }
  });
}
