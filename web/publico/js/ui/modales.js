/* Modales de Bootstrap: solo uno abierto a la vez, y la cuenta regresiva. */
import { panel } from '../estado.js';
import { porId } from '../utilidades.js';
import { pintarParoFlotante } from './pintado.js';

const MODALES = {};
const abriendo = new Set();   // modales a media animacion de abrir: Bootstrap ignora hide() hasta que terminan
let cuentaId = null;
let alConfirmar = null;

/* Si aun se esta abriendo, se cierra al terminar de abrirse (salvo que lo hayan vuelto a pedir) */
function ocultar(id) {
  if (!abriendo.has(id)) return MODALES[id].hide();
  porId(id).addEventListener('shown.bs.modal', () => {
    if (panel.modalActivo !== id) MODALES[id].hide();
  }, { once: true });
}

export function abrirModal(id) {
  if (panel.modalActivo && panel.modalActivo !== id) ocultar(panel.modalActivo);
  panel.modalActivo = id;
  MODALES[id].show();
  pintarParoFlotante();
}

export function cerrarModal() {
  if (!panel.modalActivo) return;
  const id = panel.modalActivo;
  panel.modalActivo = null;
  ocultar(id);
  detenerCuenta();
  pintarParoFlotante();
}

/* Registros o Usuarios se cerraron (bloqueo por PIN, rol quitado): si el modal abierto es uno de
   esos se cierra, y un "Confirmar" pendiente ya no se ejecuta */
export function cerrarSiEs(...ids) {
  if (!ids.includes(panel.modalActivo)) return;
  alConfirmar = null;
  cerrarModal();
}

export function iniciarCuenta(total, nodoSegundos, nodoBarra, alTerminar) {
  detenerCuenta();
  let restan = total;
  function dibujar() {
    nodoSegundos.textContent = restan + ' s';
    nodoBarra.style.width = (restan / total * 100) + '%';
    nodoBarra.parentElement.setAttribute('aria-valuenow', restan);
  }
  dibujar();
  cuentaId = setInterval(() => {
    restan--;
    dibujar();
    if (restan <= 0) {
      detenerCuenta();
      alTerminar();
    }
  }, 1000);
}

export function detenerCuenta() {
  clearInterval(cuentaId);
  cuentaId = null;
}

/* Los textos van con textContent: pueden traer nombres de personas */
export function confirmar(titulo, texto, boton, peligro, accion) {
  porId('tConfirmar').textContent = titulo;
  porId('confirmarTexto').textContent = texto;
  const si = porId('btnConfirmarSi');
  si.textContent = boton;
  si.classList.toggle('btn-danger', peligro);
  si.classList.toggle('btn-primary', !peligro);
  const caja = porId('confirmarCaja');
  caja.classList.toggle('tope-peligro', peligro);
  caja.classList.toggle('tope-altura', !peligro);
  alConfirmar = accion;
  abrirModal('modalConfirmar');
}

/* backdrop estatico y sin ESC: una cesion de control es una decision,
   no se cierra por accidente. Cualquier .modal del HTML queda registrado. */
export function iniciarModales() {
  document.querySelectorAll('.modal').forEach((nodo) => {
    MODALES[nodo.id] = new bootstrap.Modal(nodo, { backdrop: 'static', keyboard: false });
    nodo.addEventListener('show.bs.modal', () => abriendo.add(nodo.id));
    nodo.addEventListener('shown.bs.modal', () => abriendo.delete(nodo.id));
    nodo.addEventListener('hidden.bs.modal', () => {
      abriendo.delete(nodo.id);
      if (panel.modalActivo === nodo.id) {
        panel.modalActivo = null;
        detenerCuenta();
      }
      pintarParoFlotante();
    });
  });

  porId('btnConfirmarSi').addEventListener('click', () => {
    const accion = alConfirmar;
    alConfirmar = null;
    cerrarModal();
    if (accion) accion();
  });
  porId('btnConfirmarNo').addEventListener('click', () => {
    alConfirmar = null;
    cerrarModal();
  });
}
