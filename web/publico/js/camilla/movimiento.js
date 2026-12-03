/* Movimiento de la camilla: botones sostenidos y paro. */
import { SERVIDOR } from '../api/ordenes.js';
import { CONFIG, RITMO, SUFIJO } from '../config.js';
import { conSensor, panel, puedeMover } from '../estado.js';
import { anunciar, pintar } from '../ui/pintado.js';
import { registrar } from '../ui/registro.js';
import { porId } from '../utilidades.js';

const DURACION_TOPE_MS = 1800;
const topeId = { cabeza: null, piernas: null };

function darPaso(seccion, dir) {
  const c = CONFIG[seccion];
  if (!c.numerica) return true;          // altura: sin posicion
  if (conSensor(seccion)) return true;   // el angulo lo trae el sensor: no se estima
  const siguiente = Math.max(c.min, Math.min(c.max, panel.valor[seccion] + dir * c.paso));
  if (siguiente === panel.valor[seccion]) {
    if (c.sinTope) return true;   // el numero llego al limite, pero el actuador puede seguir
    marcarTope(seccion);
    return false;
  }
  panel.valor[seccion] = siguiente;
  pintar();
  return true;
}

function marcarTope(seccion) {
  const c = CONFIG[seccion];
  registrar('FINAL DE CARRERA ' + seccion.toUpperCase() +
            (panel.valor[seccion] >= c.max ? ' SUPERIOR' : ' INFERIOR'));
  if (c.numerica) {
    const aviso = porId('tope' + SUFIJO[seccion]);
    aviso.classList.remove('d-none');
    clearTimeout(topeId[seccion]);
    topeId[seccion] = setTimeout(() => aviso.classList.add('d-none'), DURACION_TOPE_MS);
  }
  detenerManual();
  pintar();
}

export function iniciarManual(seccion, dir) {
  if (!puedeMover(seccion)) return;
  if (panel.manual && panel.manual.seccion === seccion && panel.manual.dir === dir) return;
  detenerTodo();

  const c = CONFIG[seccion];
  panel.manual = { seccion, dir, esperaId: null, repeticionId: null };
  if (c.continua) SERVIDOR.mover(seccion, dir);   // el motor arranca y queda corriendo
  pintar();

  if (!darPaso(seccion, dir)) return;

  const intervalo = c.continua ? RITMO.repeticionAltura : RITMO.repeticion;
  const espera    = c.continua ? 0 : RITMO.esperaRepeticion;

  panel.manual.esperaId = setTimeout(() => {
    if (!panel.manual) return;
    panel.manual.repeticionId = setInterval(() => {
      if (!panel.manual || !puedeMover(panel.manual.seccion)) {
        detenerManual();
        return;
      }
      darPaso(panel.manual.seccion, panel.manual.dir);
    }, intervalo);
  }, espera);
}

export function detenerManual() {
  const { manual } = panel;
  if (!manual) return;
  clearTimeout(manual.esperaId);
  clearInterval(manual.repeticionId);
  panel.manual = null;
  SERVIDOR.detener(manual.seccion);
  anunciar();
  pintar();
}

/* Corta lo que este en marcha */
export function detenerTodo() {
  detenerManual();
}

/* remoto = el aviso vino del servidor (otro dispositivo): no hay que reenviarlo */
export function activarParo(remoto) {
  panel.paro = true;
  detenerTodo();
  if (!remoto) SERVIDOR.paro(true);
  pintar();
}

export function liberarParo(remoto) {
  panel.paro = false;
  if (!remoto) SERVIDOR.paro(false);
  pintar();
}

export function alternarParo() {
  if (panel.paro) liberarParo();
  else activarParo();
}
