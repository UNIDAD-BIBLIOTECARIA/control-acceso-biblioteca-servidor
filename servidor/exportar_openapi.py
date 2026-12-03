"""Exporta el contrato de la API (`openapi.json`, en la raíz del repo).

El kiosko se despliega por su cuenta y se actualiza solo desde `main`, así que
un cambio en un modelo de `models/` que el cliente no acompañe solo se vería en
producción. La CI del cliente descarga este archivo desde `main` y valida
contra él cada request que arma (`cliente/tests/test_contrato_api.py`).

Después de cambiar una ruta o un modelo:

    cd servidor && python exportar_openapi.py

`tests/test_openapi.py` falla si el archivo versionado no coincide con lo que
genera la app, para que no se olvide.
"""
import json
import os
from pathlib import Path

RUTA = Path(__file__).resolve().parent.parent / "openapi.json"


def generar() -> str:
    # main.py exige estas variables al importarse, pero generar el esquema no abre
    # ninguna conexión ni firma nada: los valores no se usan.
    os.environ.setdefault("SECRET_KEY", "solo-para-generar-openapi")
    os.environ.setdefault("DB_USER", "solo-para-generar-openapi")
    os.environ.setdefault("DB_PASSWORD", "solo-para-generar-openapi")
    import main

    return json.dumps(main.app.openapi(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    RUTA.write_text(generar(), encoding="utf-8")
    print(f"Escrito {RUTA}")
