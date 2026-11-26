/* Formularios de registro: grupos repetibles y firma en canvas. Sin dependencias. */
(function () {
  // --- grupos repetibles: <div data-grupo><div class="filas">…</div><template>…__I__…</template><button data-agregar>
  document.querySelectorAll("[data-grupo]").forEach(function (g) {
    var filas = g.querySelector(".filas");
    var plantilla = g.querySelector("template");
    var siguiente = filas.children.length;
    var max = parseInt(g.getAttribute("data-max") || "10", 10);
    function actualizar() {
      var boton = g.querySelector("[data-agregar]");
      if (boton) boton.disabled = filas.children.length >= max;
    }
    g.addEventListener("click", function (e) {
      if (e.target.matches("[data-agregar]")) {
        var div = document.createElement("div");
        div.innerHTML = plantilla.innerHTML.split("__I__").join(String(siguiente++));
        filas.appendChild(div.firstElementChild);
        actualizar();
      } else if (e.target.matches("[data-quitar]")) {
        if (filas.children.length > (g.hasAttribute("data-minimo") ? 1 : 0)) {
          e.target.closest(".fila").remove();
          actualizar();
        }
      }
    });
    actualizar();
  });

  // --- firma
  var canvas = document.getElementById("lienzo-firma");
  if (!canvas) return;
  var ctx = canvas.getContext("2d");
  var dibuja = false, tinta = 0;
  function ajustar() {
    var ancho = canvas.parentElement.clientWidth;
    var datos = canvas.toDataURL();
    canvas.width = ancho; canvas.height = Math.round(ancho * 0.32);
    ctx.lineWidth = 2.4; ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.strokeStyle = "#111";
  }
  ajustar();
  function punto(e) {
    var r = canvas.getBoundingClientRect();
    return { x: (e.clientX - r.left) * canvas.width / r.width, y: (e.clientY - r.top) * canvas.height / r.height };
  }
  canvas.addEventListener("pointerdown", function (e) {
    dibuja = true; canvas.setPointerCapture(e.pointerId);
    var p = punto(e); ctx.beginPath(); ctx.moveTo(p.x, p.y); e.preventDefault();
  });
  canvas.addEventListener("pointermove", function (e) {
    if (!dibuja) return;
    var p = punto(e); ctx.lineTo(p.x, p.y); ctx.stroke(); tinta++; e.preventDefault();
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach(function (ev) {
    canvas.addEventListener(ev, function () { dibuja = false; });
  });
  document.getElementById("borrar-firma").addEventListener("click", function () {
    ctx.clearRect(0, 0, canvas.width, canvas.height); tinta = 0;
  });
  var form = canvas.closest("form");
  form.addEventListener("submit", function (e) {
    if (tinta < 8) {
      e.preventDefault();
      alert("Falta la firma: dibújala con el dedo o el mouse en el recuadro.");
      return;
    }
    document.getElementById("firma-data").value = canvas.toDataURL("image/png");
    var boton = form.querySelector("[type=submit]");
    if (boton) boton.disabled = true; // evita enviar dos veces
  });
})();
