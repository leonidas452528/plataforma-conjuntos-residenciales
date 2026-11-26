"""Formatos de presentación compartidos por la web y las cartas."""
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


def cop(v):
    v = int(v or 0)
    s = f"{abs(v):,}".replace(",", ".")
    return f"−$ {s}" if v < 0 else f"$ {s}"


def mes(d):
    return f"{MESES[d.month - 1]} {d.year}"


def nombre(s):
    return " ".join((s or "").split()).title()
