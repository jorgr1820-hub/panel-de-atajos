// ES5 a propósito: el iPad Air 1 se queda en iOS 12.
// Cada toque pide un reto de un solo uso y lo firma con la clave (HMAC-SHA256);
// la clave se guarda en el iPad y nunca se envía por la red.
(function () {
  var estado = document.getElementById('estado');
  var pantalla = document.getElementById('clavePantalla');
  var input = document.getElementById('claveInput');

  function normalizar(c) { return (c || '').replace(/[\s-]/g, '').toUpperCase(); }
  function leerClave() { try { return localStorage.getItem('clave') || ''; } catch (e) { return window._clave || ''; } }
  function guardarClave(c) { window._clave = c; try { localStorage.setItem('clave', c); } catch (e) {} }

  function mostrar(texto, aviso) {
    estado.textContent = texto;
    estado.className = aviso ? 'aviso' : '';
  }

  function pedirClave() { input.value = ''; pantalla.style.display = 'flex'; input.focus(); }

  function pedir(metodo, url, cabeceras, listo) {
    var xhr = new XMLHttpRequest();
    xhr.open(metodo, url);
    for (var k in cabeceras) if (cabeceras.hasOwnProperty(k)) xhr.setRequestHeader(k, cabeceras[k]);
    xhr.timeout = 15000;
    xhr.onload = function () {
      var datos = {};
      try { datos = JSON.parse(xhr.responseText); } catch (e) {}
      listo(xhr.status, datos);
    };
    xhr.onerror = xhr.ontimeout = function () { listo(0, {}); };
    xhr.send();
  }

  // Reto anticipado: se pide un reto antes de que haga falta, así un toque solo
  // necesita una petición. Sigue siendo de un solo uso, ligado a la IP y con
  // caducidad de 30 s en el servidor; aquí se descarta a los 25 s por margen.
  var VIGENCIA_RETO = 25000;
  var retoListo = null;   // { reto, hora }
  var pidiendoReto = false;

  function anticiparReto() {
    if (pidiendoReto || !leerClave()) return;
    pidiendoReto = true;
    pedir('GET', '/reto', {}, function (status, datos) {
      pidiendoReto = false;
      if (status === 200 && datos.reto) retoListo = { reto: datos.reto, hora: Date.now() };
    });
  }

  function tomarReto() {
    var r = retoListo;
    retoListo = null;
    return r && Date.now() - r.hora < VIGENCIA_RETO ? r.reto : null;
  }

  function enviar(accion, reto, listo) {
    var firma = Firma.hmac(leerClave(), reto + ':' + accion);
    pedir('POST', '/accion/' + accion, { 'X-Reto': reto, 'X-Firma': firma }, listo);
  }

  function firmarConRetoNuevo(accion, listo) {
    pedir('GET', '/reto', {}, function (status, datos) {
      if (status !== 200) return listo(status, datos);
      enviar(accion, datos.reto, listo);
    });
  }

  function firmar(accion, listo) {
    var terminar = function (status, datos) { listo(status, datos); anticiparReto(); };
    var reto = tomarReto();
    if (!reto) return firmarConRetoNuevo(accion, terminar);
    enviar(accion, reto, function (status, datos) {
      // Si el servidor se reinició (p. ej. al renovar el certificado), el reto
      // anticipado ya no existe: se reintenta una vez con uno nuevo.
      if (status === 401) return firmarConRetoNuevo(accion, terminar);
      terminar(status, datos);
    });
  }

  function comprobarEstado() {
    if (!leerClave()) return pedirClave();
    firmar('estado', function (status, datos) {
      if (status === 401) { mostrar('Clave incorrecta', true); return pedirClave(); }
      if (status === 0) return mostrar('Sin conexión con la Mac', true);
      if (status !== 200) return mostrar(datos.error || 'Error', true);
      if (datos.accesibilidad) mostrar('Listo · ' + (datos.nombre || ''));
      else mostrar('⚠️ Falta permiso de Accesibilidad en la Mac', true);
    });
  }

  function quitarClase(el, c) { el.className = el.className.replace(' ' + c, ''); }

  function ejecutar(boton) {
    var accion = boton.getAttribute('data-accion');
    boton.className += ' pulsado';
    firmar(accion, function (status, datos) {
      quitarClase(boton, 'pulsado');
      if (status === 200) return mostrar('✓ ' + boton.textContent.replace(/^\S+\s*/, ''));
      mostrar(status === 0 ? 'Sin conexión con la Mac' : (datos.error || 'Error'), true);
      boton.className += ' error';
      setTimeout(function () { quitarClase(boton, 'error'); }, 600);
      if (status === 401) pedirClave();
    });
  }

  document.getElementById('claveGuardar').onclick = function () {
    guardarClave(normalizar(input.value));
    pantalla.style.display = 'none';
    comprobarEstado();
  };
  document.getElementById('cambiarClave').onclick = pedirClave;

  var botones = document.querySelectorAll('.btn');
  for (var i = 0; i < botones.length; i++) {
    botones[i].onclick = function () { ejecutar(this); };
  }

  // Emparejar con el código QR de la app de la Mac: la clave llega en el
  // fragmento (#clave=...), que el navegador nunca envía al servidor.
  var m = /[#&]clave=([A-Za-z0-9-]+)/.exec(location.hash);
  if (m) {
    guardarClave(normalizar(m[1]));
    try { history.replaceState(null, '', location.pathname); } catch (e) { location.hash = ''; }
  }

  // En Safari de iOS (no desde el ícono) se sugiere añadir el panel a la pantalla
  // de inicio: así se abre con un toque y no depende de la pestaña.
  // navigator.standalone solo existe en iOS: false = Safari, true = ícono.
  var consejo = document.getElementById('consejo');
  function consejoVisto() { try { return !!localStorage.getItem('consejoVisto'); } catch (e) { return false; } }
  if (window.navigator.standalone === false && !consejoVisto()) consejo.style.display = 'block';
  document.getElementById('consejoCerrar').onclick = function () {
    consejo.style.display = 'none';
    try { localStorage.setItem('consejoVisto', '1'); } catch (e) {}
  };

  // Al volver a la app desde otra (o encender la pantalla), el reto guardado
  // puede haber caducado: se pide uno nuevo para que el primer toque sea rápido.
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) anticiparReto();
  });

  comprobarEstado();
  // Latido: la app de la Mac muestra el dispositivo como conectado mientras llegue.
  setInterval(function () { if (leerClave() && pantalla.style.display !== 'flex') comprobarEstado(); }, 20000);
})();
