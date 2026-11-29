/* Dibujo SVG de la camilla: inclinacion, arcos de angulo y elevador. */
import { estaMoviendo, panel } from '../estado.js';
import { conSigno, porId } from '../utilidades.js';

const PIVOTE = { cabeza: { x: 248, y: 240 }, piernas: { x: 392, y: 240 } };
const R_ARCO = 68;
const R_ETIQUETA = 93;

const el = {
  conjunto:     porId('conjunto'),
  piston:       porId('piston'),
  elevador:     porId('elevador'),
  flechaArriba: porId('flechaArriba'),
  flechaAbajo:  porId('flechaAbajo'),
  segmento:     { cabeza: porId('segCabeza'),     piernas: porId('segPiernas') },
  arco:         { cabeza: porId('arcoCabeza'),    piernas: porId('arcoPiernas') },
  etiqueta:     { cabeza: porId('etqArcoCabeza'), piernas: porId('etqArcoPiernas') }
};

function polar(cx, cy, r, grados) {
  const a = grados * Math.PI / 180;
  return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
}

function trazarArco(cx, cy, r, a0, a1) {
  const p0 = polar(cx, cy, r, a0);
  const p1 = polar(cx, cy, r, a1);
  return `M ${p0[0].toFixed(2)} ${p0[1].toFixed(2)} A ${r} ${r} 0 0 ${a1 > a0 ? 1 : 0} ${p1[0].toFixed(2)} ${p1[1].toFixed(2)}`;
}

function pintarArco(seccion, grados, aBase, sentido) {
  const p = PIVOTE[seccion];
  const arco = el.arco[seccion];
  const etiqueta = el.etiqueta[seccion];
  if (grados === 0) {
    arco.setAttribute('d', '');
    etiqueta.textContent = '';
    return;
  }
  arco.setAttribute('d', trazarArco(p.x, p.y, R_ARCO, aBase, aBase + sentido * grados));
  const medio = polar(p.x, p.y, R_ETIQUETA, aBase + sentido * grados / 2);
  etiqueta.setAttribute('x', medio[0].toFixed(1));
  etiqueta.setAttribute('y', medio[1].toFixed(1));
  etiqueta.textContent = conSigno(grados) + '°';
}

/* Elevador: animacion en ciclo mientras se mantiene Subir o Bajar (camilla.css) */
const svg = el.conjunto.ownerSVGElement;
const sinAnimacion = window.matchMedia('(prefers-reduced-motion: reduce)');
let terminarAnimacion = false;

el.conjunto.addEventListener('animationiteration', () => {
  if (!terminarAnimacion) return;
  terminarAnimacion = false;
  svg.classList.remove('subiendo', 'bajando');
});

function pintarElevador() {
  const moviendo = estaMoviendo('altura');
  const { manual } = panel;
  const dir = moviendo && manual && manual.seccion === 'altura' ? manual.dir : 0;

  el.elevador.classList.toggle('activo', moviendo);
  el.flechaArriba.hidden = dir <= 0;
  el.flechaAbajo.hidden  = dir >= 0;

  if (dir !== 0) {
    terminarAnimacion = false;
    svg.classList.toggle('subiendo', dir > 0);
    svg.classList.toggle('bajando', dir < 0);
  } else if (svg.classList.contains('subiendo') || svg.classList.contains('bajando')) {
    if (sinAnimacion.matches) svg.classList.remove('subiendo', 'bajando');
    else terminarAnimacion = true;     // se quita al terminar el ciclo
  }
}

export function pintarDibujo() {
  const { valor } = panel;
  el.segmento.cabeza.setAttribute('transform',  `rotate(${valor.cabeza} ${PIVOTE.cabeza.x} ${PIVOTE.cabeza.y})`);
  el.segmento.piernas.setAttribute('transform', `rotate(${-valor.piernas} ${PIVOTE.piernas.x} ${PIVOTE.piernas.y})`);
  el.segmento.cabeza.classList.toggle('activo',  estaMoviendo('cabeza'));
  el.segmento.piernas.classList.toggle('activo', estaMoviendo('piernas'));

  pintarArco('cabeza',  valor.cabeza,  180,  1);
  pintarArco('piernas', valor.piernas,   0, -1);
  pintarElevador();
}
