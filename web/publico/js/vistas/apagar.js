/* Boton Apagar: apaga la Raspberry de forma segura. El servidor para los motores, deja la
   altura en el centro y llama a systemctl poweroff (ver Camilla.apagar en servidor.py). */
import { SERVIDOR } from '../api/ordenes.js';
import { detenerTodo } from '../camilla/movimiento.js';
import { panel } from '../estado.js';
import { mostrarAviso, revisar } from '../ui/avisos.js';
import { abrirModal, cerrarModal, confirmar } from '../ui/modales.js';
import { registrar } from '../ui/registro.js';
import { porId } from '../utilidades.js';

const SIMULADO_MS = 5000;   // en el simulador el aviso se ve este tiempo y la pagina sigue
let simulado = false;

function terminarSimulado() {
  simulado = false;
  panel.apagando = 0;
  if (panel.modalActivo === 'modalApagando') cerrarModal();
}

/* Tambien lo llama recepcion.js si otro equipo apago la camilla */
export function mostrarApagando() {
  if (panel.apagando) return;
  panel.apagando = Date.now();
  detenerTodo();
  registrar('LA CAMILLA SE ESTÁ APAGANDO');
  abrirModal('modalApagando');
}

/* El servidor dice que ya no se esta apagando (fallo systemctl). Unos segundos de gracia: una
   consulta que salio antes de tocar Apagar todavia puede traer apagando=false */
export function cancelarApagando() {
  if (!panel.apagando || simulado || Date.now() - panel.apagando < 3000) return;
  panel.apagando = 0;
  if (panel.modalActivo === 'modalApagando') cerrarModal();
  mostrarAviso('No se pudo apagar el sistema. Intenta de nuevo.', 'error');
}

export function iniciarApagar() {
  porId('btnApagar').addEventListener('click', () => {
    confirmar('¿Apagar el sistema?', 'La camilla se detendrá y el sistema se apagará. La información queda guardada.',
      'Apagar', true, () => {
        SERVIDOR.apagar().then((r) => {
          if (!revisar(r)) return;
          simulado = r.mensaje === 'simulador';   // en la PC no se apaga nada
          mostrarApagando();
          if (simulado) setTimeout(terminarSimulado, SIMULADO_MS);
        });
      });
  });
}
