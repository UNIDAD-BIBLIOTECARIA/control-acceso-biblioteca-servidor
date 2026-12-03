"""El `openapi.json` versionado es el contrato contra el que la CI del cliente valida sus
requests (ver exportar_openapi.py): tiene que coincidir con lo que genera la app."""

import exportar_openapi


def test_openapi_versionado_esta_al_dia():
    assert exportar_openapi.RUTA.exists(), "falta openapi.json: correr `python exportar_openapi.py` en servidor/"
    actual = exportar_openapi.RUTA.read_text(encoding="utf-8")
    assert actual == exportar_openapi.generar(), (
        "openapi.json está desactualizado: correr `python exportar_openapi.py` en servidor/ y versionarlo"
    )
