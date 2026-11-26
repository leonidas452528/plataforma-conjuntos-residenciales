/* Ejecución de rutinas con cola local: sirve sin señal y sincroniza al volver. Sin dependencias. */
(function () {
  var datos = JSON.parse(document.getElementById("datos-rutina").textContent);
  var CLAVE = "cola-rutinas:" + datos.slug;
  var estado = document.getElementById("estado-red");
  var contador = document.getElementById("pendientes");
  var enviando = false;

  function leerCola() { try { return JSON.parse(localStorage.getItem(CLAVE) || "[]"); } catch (e) { return []; } }
  function guardarCola(c) {
    try { localStorage.setItem(CLAVE, JSON.stringify(c)); return true; }
    catch (e) { alert("El teléfono se quedó sin espacio para guardar. Conéctate a internet para sincronizar."); return false; }
  }
  function pintar() {
    var n = leerCola().length;
    contador.textContent = n ? n + (n === 1 ? " registro por enviar" : " registros por enviar") : "Todo sincronizado";
    contador.className = n ? "pend" : "ok";
    estado.textContent = navigator.onLine ? "Con conexión" : "Sin conexión: se guarda en este teléfono";
    estado.className = navigator.onLine ? "ok" : "pend";
  }
  function sincronizar() {
    var cola = leerCola();
    if (enviando || !cola.length || !navigator.onLine) return pintar();
    enviando = true;
    fetch("/c/" + datos.slug + "/rutinas/sync", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: cola.slice(0, 50) })
    }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (res) {
      var listos = {};
      res.guardados.concat(res.rechazados).forEach(function (u) { listos[u] = true; }); // un rechazo no se reintenta
      guardarCola(leerCola().filter(function (i) { return !listos[i.uuid]; }));
    }).catch(function () { /* queda en la cola; se reintenta solo */ })
      .then(function () { enviando = false; pintar(); if (leerCola().length && navigator.onLine) setTimeout(sincronizar, 2000); });
  }

  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "u" + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }
  // reduce la foto antes de guardarla: cabe en la cola y en el plan de datos
  function reducir(archivo, listo) {
    if (!archivo) return listo(null);
    var img = new Image(), url = URL.createObjectURL(archivo);
    img.onload = function () {
      var k = Math.min(1, 900 / Math.max(img.width, img.height));
      var c = document.createElement("canvas");
      c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      listo(c.toDataURL("image/jpeg", 0.6));
    };
    img.onerror = function () { listo(null); };
    img.src = url;
  }

  document.querySelectorAll("[data-punto]").forEach(function (fila) {
    var punto = fila.getAttribute("data-punto");
    if (datos.hechos.indexOf(punto) >= 0) fila.classList.add("hecho");
    fila.querySelectorAll("[data-resultado]").forEach(function (b) {
      b.addEventListener("click", function () {
        var cumplido = b.getAttribute("data-resultado") === "si";
        var obs = fila.querySelector("textarea").value;
        var archivo = fila.querySelector("input[type=file]").files[0];
        var ts = new Date().toISOString(); // el momento real, aunque se envíe horas después
        b.disabled = true;
        reducir(archivo, function (foto) {
          var cola = leerCola();
          cola.push({ uuid: uuid(), rutina: datos.rutina, punto: punto, cumplido: cumplido,
                      observaciones: obs, ts_local: ts, foto: foto });
          if (guardarCola(cola)) {
            fila.classList.add(cumplido ? "hecho" : "fallo");
            fila.querySelector(".resultado").textContent = (cumplido ? "Cumplido" : "No cumplido") + " a las " +
              new Date(ts).toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit" });
          }
          b.disabled = false;
          pintar(); sincronizar();
        });
      });
    });
  });
  window.addEventListener("online", sincronizar);
  window.addEventListener("offline", pintar);
  setInterval(sincronizar, 20000);
  pintar(); sincronizar();
})();
