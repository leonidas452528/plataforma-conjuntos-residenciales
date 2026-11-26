"""Señales de urgencia en el texto de una PQR.

Reglas simples y auditables (listas de palabras), no IA: una administradora puede leerlas y
discutirlas. Devuelve (nivel, motivo):  2 = urgente, 1 = alta, 0 = sin señales.
Solo cuentan formas que describen un hecho ("robaron", "hurto"), no preguntas hipotéticas
("qué pasa si mi perro agrede...").

    python urgencia.py     # autoverificación
"""
import re
import unicodedata

URGENTE = ["hurto", "hurtaron", "robo", "robaron", "atraco", "atracaron", "asalto", "asaltaron",
           "amenaza", "amenazaron", "extorsión", "golpearon", "agredieron", "agredió", "incendio",
           "fuga de gas", "escape de gas", "inundación", "cortocircuito", "explosión", "herido",
           "herida", "accidente", "emergencia", "atrapado", "atrapada", "peligro"]
ALTA = ["daño", "daños", "dañaron", "riesgo", "filtración", "rotura", "avería"]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _patron(palabras):
    return re.compile(r"\b(" + "|".join(re.escape(_norm(p)) for p in palabras) + r")\b")


_URGENTE, _ALTA = _patron(URGENTE), _patron(ALTA)
_ORIGINAL = {_norm(p): p for p in URGENTE + ALTA}  # para mostrar con tildes


def evaluar(asunto: str | None, descripcion: str | None) -> tuple[int, str | None]:
    texto = _norm(f"{asunto or ''} {descripcion or ''}")
    for nivel, patron in ((2, _URGENTE), (1, _ALTA)):
        hallazgos = dict.fromkeys(_ORIGINAL[m] for m in patron.findall(texto))
        if hallazgos:
            return nivel, ", ".join(hallazgos)
    return 0, None


if __name__ == "__main__":
    assert evaluar("Documento escaneado 21", "Reporte de hurto en el apartamento 3505.") == (2, "hurto")
    assert evaluar("", "Anoche robaron una bicicleta y hubo una amenaza") == (2, "robaron, amenaza")
    assert evaluar("Daño en el ascensor", "") == (1, "daño")
    assert evaluar("", "Hay riesgo de caída en la escalera") == (1, "riesgo")
    # preguntas y consultas normales no deben escalar
    assert evaluar("", "que pasa si mi perro agrede a una persona") == (0, None)
    assert evaluar("", "cuantos perros puedo tener en mi apto") == (0, None)
    assert evaluar("", "¿Cuál es el horario de atención de la administración?") == (0, None)
    assert evaluar("", "El robot de la piscina no funciona") == (0, None)
    print("urgencia.py: autoverificación ok")
