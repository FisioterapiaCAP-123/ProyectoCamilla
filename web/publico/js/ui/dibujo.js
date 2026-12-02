/* Dibujo SVG de la camilla: inclinacion, arcos de angulo y elevador. */
import { estaMoviendo, panel } from '../estado.js';
import { conSigno, porId } from '../utilidades.js';

const PIVOTE = { cabeza: { x: 248, y: 240 }, piernas: { x: 392, y: 240 } };
const R_ARCO = 68;
const R_ETIQUETA = 93;
const ETIQUETA_AFUERA = 45;   // grados: por debajo, el numero va del otro lado de la linea de referencia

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
el.conjunto.append(el.etiqueta.cabeza, el.etiqueta.piernas);   // los numeros encima de las secciones

function polar(cx, cy, r, grados) {
  const a = grados * Math.PI / 180;
  return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
}

function trazarArco(cx, cy, r, a0, a1) {
  const p0 = polar(cx, cy, r, a0);
  const p1 = polar(cx, cy, r, a1);
  return `M ${p0[0].toFixed(2)} ${p0[1].toFixed(2)} A ${r} ${r} 0 0 ${a1 > a0 ? 1 : 0} ${p1[0].toFixed(2)} ${p1[1].toFixed(2)}`;
}

/* grados: lo dibujado (puede ir a mitad de camino); texto: el numero de la tarjeta */
function pintarArco(seccion, grados, texto, aBase, sentido) {
  const p = PIVOTE[seccion];
  const arco = el.arco[seccion];
  const etiqueta = el.etiqueta[seccion];
  if (Math.abs(grados) < 0.5) {
    arco.setAttribute('d', '');
    etiqueta.textContent = '';
    return;
  }
  arco.setAttribute('d', trazarArco(p.x, p.y, R_ARCO, aBase, aBase + sentido * grados));
  // Angulo chico: el numero no cabe entre la linea y la seccion; va del otro lado de la linea
  const lado = Math.abs(grados) < ETIQUETA_AFUERA
    ? aBase - sentido * Math.sign(grados) * 16
    : aBase + sentido * grados / 2;
  const medio = polar(p.x, p.y, R_ETIQUETA, lado);
  etiqueta.setAttribute('x', medio[0].toFixed(1));
  etiqueta.setAttribute('y', medio[1].toFixed(1));
  etiqueta.textContent = conSigno(texto) + '°';
}

/* Cabeza y piernas: el dibujo va suave hasta el numero de la tarjeta (con sensor cambia de 5 en 5) */
const ANIMAR_MS = 600;
const dibujado = { cabeza: null, piernas: null };
const tramo = { cabeza: null, piernas: null };   // {desde, hasta, inicio}
let cuadro = 0;

function seguirAngulos() {
  const ahora = performance.now();
  ['cabeza', 'piernas'].forEach((s) => {
    const objetivo = panel.valor[s];
    const t = tramo[s];
    if (dibujado[s] === null || sinAnimacion.matches || Math.abs(objetivo - dibujado[s]) < 2) {
      dibujado[s] = objetivo;        // primer dibujo o paso chico (estimacion de 1 en 1)
      tramo[s] = null;
    } else if (!t || t.hasta !== objetivo) {
      tramo[s] = { desde: dibujado[s], hasta: objetivo, inicio: ahora };
    }
    if (tramo[s]) {
      const k = Math.min(1, (ahora - tramo[s].inicio) / ANIMAR_MS);
      const suave = k * (2 - k);     // frena al llegar
      dibujado[s] = tramo[s].desde + (tramo[s].hasta - tramo[s].desde) * suave;
      if (k === 1) tramo[s] = null;
    }
  });
  el.segmento.cabeza.setAttribute('transform',  `rotate(${dibujado.cabeza} ${PIVOTE.cabeza.x} ${PIVOTE.cabeza.y})`);
  el.segmento.piernas.setAttribute('transform', `rotate(${-dibujado.piernas} ${PIVOTE.piernas.x} ${PIVOTE.piernas.y})`);
  pintarArco('cabeza',  dibujado.cabeza,  panel.valor.cabeza,  180,  1);
  pintarArco('piernas', dibujado.piernas, panel.valor.piernas,   0, -1);
  cuadro = (tramo.cabeza || tramo.piernas) ? requestAnimationFrame(seguirAngulos) : 0;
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
  el.segmento.cabeza.classList.toggle('activo',  estaMoviendo('cabeza'));
  el.segmento.piernas.classList.toggle('activo', estaMoviendo('piernas'));
  if (!cuadro) seguirAngulos();     // si ya anima, el cuadro siguiente toma el numero nuevo
  pintarElevador();
}
