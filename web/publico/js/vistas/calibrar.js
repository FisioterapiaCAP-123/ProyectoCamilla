/* Calibrar los sensores de angulo (MPU6050): solo el perfil Desarrollador.
   El panel va dentro de la tarjeta de la seccion (no en un modal), porque entre
   "Guardar plano" y "Guardar subido" hay que mover la seccion con sus botones.
   Lo que muestra el panel lo pinta ui/pintado.js segun panel.sensores. */
import { SERVIDOR } from '../api/ordenes.js';
import { panel } from '../estado.js';
import { pintar } from '../ui/pintado.js';
import { porId } from '../utilidades.js';
import { SUFIJO } from '../config.js';

function mensaje(seccion, texto) {
  porId('calMensaje' + SUFIJO[seccion]).textContent = texto || '';
}

export function iniciarCalibrar() {
  document.addEventListener('click', (e) => {
    const abrir = e.target.closest('[data-abrir-calibrar]');
    if (abrir) {
      panel.calibrando = abrir.dataset.abrirCalibrar;
      mensaje(panel.calibrando, '');
      pintar();
      return;
    }
    const cerrar = e.target.closest('[data-cerrar-calibrar]');
    if (cerrar) {
      panel.calibrando = null;
      pintar();
      return;
    }
    const boton = e.target.closest('[data-calibrar]');
    if (!boton || boton.disabled) return;
    const seccion = boton.dataset.calibrar;
    const posicion = boton.dataset.posicion;
    mensaje(seccion, '');
    let angulo;
    const campo = porId('calPunto' + SUFIJO[seccion]);
    if (posicion === 'punto') {
      angulo = Number(String(campo.value).replace(',', '.'));
      if (campo.value.trim() === '' || !Number.isFinite(angulo) || angulo < -90 || angulo > 90) {
        mensaje(seccion, 'Escribe el ángulo que marca el celular, entre -90° y 90°.');
        campo.focus();
        return;
      }
    }
    if (posicion === 'borrar' && !confirmarBorrar(boton)) return;
    boton.disabled = true;   // hasta la proxima consulta: un toque, una orden
    SERVIDOR.calibrar(seccion, posicion, angulo).then((r) => {
      if (!r) mensaje(seccion, 'No hubo respuesta del servidor. Intenta de nuevo.');
      else if (!r.ok) mensaje(seccion, r.mensaje || 'No se pudo guardar.');
      else if (posicion === 'punto') campo.value = Math.round(angulo / 5) * 5 + 5;   // el siguiente, de 5 en 5
      pintar();
    });
  });
}

/* "Borrar tabla" se toca dos veces: el primer toque solo pide confirmar (3 s) */
function confirmarBorrar(boton) {
  if (boton.dataset.confirmando) {
    delete boton.dataset.confirmando;
    boton.textContent = 'Borrar tabla';
    return true;
  }
  boton.dataset.confirmando = '1';
  boton.textContent = '¿Seguro? Toca otra vez';
  setTimeout(() => {
    delete boton.dataset.confirmando;
    boton.textContent = 'Borrar tabla';
  }, 3000);
  return false;
}
