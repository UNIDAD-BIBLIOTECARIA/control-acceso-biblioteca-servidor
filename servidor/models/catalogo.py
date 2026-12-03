"""Catálogo de facultades (departamentos o extensiones) y sus carreras.

Es la única fuente: el panel y los kioscos lo piden a `GET /estudiantes/catalogo`
(los kioscos lo guardan en su base local y lo vuelven a pedir cada hora). Una
facultad que empieza con "Extensión " es una sede sin departamentos; el
formulario del kiosko las muestra como sedes. Validarlo solo en el kiosko no
alcanzaba: con la API key de una PC se podían mandar valores arbitrarios que
terminaban en las estadísticas del panel.

El cliente trae además una copia embebida (`core/catalogo.py`) que solo usa si
nunca pudo descargar este catálogo. No hace falta mantenerla al día para que
los kioscos vean una carrera nueva, pero conviene actualizarla de vez en
cuando para las instalaciones nuevas sin red."""

FACULTADES: dict[str, tuple[str, ...]] = {
    "Departamento de Ingeniería y Arquitectura": (
        "Arquitectura",
        "Ingeniería Civil",
        "Ingeniería Industrial",
        "Ingeniería Mecánica",
        "Ingeniería Eléctrica",
        "Ingeniería en Sistemas Informáticos",
    ),
    "Departamento de Ciencias Económicas": (
        "Licenciatura en Administración de Empresas",
        "Licenciatura en Contaduría Pública",
        "Licenciatura en Economía",
        "Licenciatura en Mercadeo Internacional",
        "Licenciatura en Logística Comercial Internacional (Modalidad a Distancia)",
    ),
    "Departamento de Ciencias y Humanidades": (
        "Licenciatura en Psicología",
        "Licenciatura en Sociología",
        "Licenciatura en Letras",
        "Licenciatura en Trabajo Social",
        "Licenciatura en Lenguas Modernas Especialidad Francés e Inglés",
        "Licenciatura en Ciencias de la Educación",
        "Licenciatura en Educación Inicial y Parvularia",
        "Profesorado en Educación Inicial y Parvularia",
        "Profesorado en Educación Básica",
        "Profesorado en Ciencias Sociales",
        "Profesorado en Idioma Inglés",
    ),
    "Departamento de Ciencias Naturales y Matemática": (
        "Licenciatura en Biología",
        "Licenciatura en Ciencias Químicas",
        "Licenciatura en Física",
        "Licenciatura en Matemática",
        "Profesorado en Biología",
        "Profesorado en Física",
        "Profesorado en Matemática",
        "Profesorado en Química",
    ),
    "Departamento de Medicina": (
        "Doctorado en Medicina",
        "Licenciatura en Laboratorio Clínico",
        "Licenciatura en Fisioterapia y Terapia Ocupacional",
        "Licenciatura en Anestesiología e Inhaloterapia",
    ),
    "Departamento de Química y Farmacia": (
        "Licenciatura en Química y Farmacia",
    ),
    "Departamento de Ciencias Agronómicas": (
        "Ingeniería Agronómica",
    ),
    "Departamento de Jurisprudencia y Ciencias Sociales": (
        "Licenciatura en Ciencias Jurídicas",
    ),
    "Extensión San Francisco Gotera (Morazán)": (
        "Técnico en Veterinaria y Zootecnia",
        "Técnico en Agricultura Sostenible",
        "Técnico en Turismo Ecológico y Cultural",
        "Técnico en Gestión del Desarrollo Territorial",
    ),
    "Extensión La Unión": (
        "Técnico en Veterinaria y Zootecnia",
    ),
}


def es_combinacion_valida(carrera, facultad) -> bool:
    """Una ficha puede no tener carrera ni facultad (accesos sin registro, datos
    históricos), pero si trae alguna, tienen que ser una combinación del catálogo."""
    if not carrera and not facultad:
        return True
    return carrera in FACULTADES.get(facultad, ())
