"""
Integración Google Sheets — notas de tutoría.

Estructura esperada de cada pestaña (1ºA, 1ºB):
  - Fila 1: títulos de las pruebas (A1 puede estar vacía o decir ALUMNOS)
  - Columna A: nombre de cada alumno, desde la fila 2
"""
import json, logging, re, time, unicodedata, difflib
import gspread
from gspread.utils import rowcol_to_a1
from google.oauth2.service_account import Credentials
import config

logger = logging.getLogger(__name__)

SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive.readonly'
]

_client = None


# ─── CONEXIÓN ─────────────────────────────────────────────

def get_sheet_client() -> gspread.Client:
    global _client
    if _client is None:
        raw = config.GOOGLE_CREDENTIALS.strip()
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        raw = raw.replace('\\"', '"').replace('\\\\n', '\\n')
        creds = Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
        _client = gspread.authorize(creds)
    return _client

def get_spreadsheet():
    try:
        return get_sheet_client().open_by_key(config.SHEETS_ID)
    except Exception:
        global _client
        _client = None  # por si hay que reconectar la próxima vez
        raise

def list_tabs() -> list[str]:
    try:
        return [ws.title for ws in get_spreadsheet().worksheets()]
    except Exception as e:
        logger.error(f"Error listando pestañas: {e}")
        return []


# ─── TEXTO: NORMALIZAR Y TROCEAR ──────────────────────────

PARTICULAS = {'de', 'del', 'la', 'las', 'los', 'el', 'y', 'ma'}
MESES = {'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
         'agosto', 'septiembre', 'setiembre', 'octubre', 'noviembre', 'diciembre'}
NUM_PALABRAS = {'cero': '0', 'uno': '1', 'dos': '2', 'tres': '3', 'cuatro': '4',
                'cinco': '5', 'seis': '6', 'siete': '7', 'ocho': '8',
                'nueve': '9', 'diez': '10'}
TOKEN_RE = re.compile(r'\d+(?:[.,]\d+)?|[^\W\d_]+', re.UNICODE)

def norm(s: str) -> str:
    """minúsculas y sin tildes: 'África' -> 'africa'."""
    s = unicodedata.normalize('NFKD', str(s).lower())
    return ''.join(c for c in s if not unicodedata.combining(c))

def quitar_clase(texto: str) -> tuple[str | None, str]:
    """Si el texto empieza por '1A' / '1 B' / 'primero A'..., devuelve (letra, resto)."""
    m = re.match(r'^\s*(?:1\s*[ºo°]?\s*|primero\s+|uno\s+)([abAB])\b[\s,.:;-]*', texto)
    if m:
        return m.group(1).upper(), texto[m.end():]
    return None, texto

def elegir_pestana(letra: str | None, tabs: list[str]) -> str:
    """'A' -> la pestaña 1ºA. Sin letra, o si no la encuentra, la primera."""
    if letra:
        for t in tabs:
            clave = re.sub(r'[^a-z0-9]', '', norm(t))   # '1ºA' -> '1oa'
            clave = re.sub(r'(?<=\d)o', '', clave)       # -> '1a'
            if clave == '1' + letra.lower():
                return t
    return tabs[0]


# ─── LECTURA DE LA HOJA ───────────────────────────────────

def _tokens_alumno(nombre: str) -> set:
    return {t for t in (norm(x) for x in TOKEN_RE.findall(nombre))
            if t and t not in PARTICULAS and not t.isdigit()}

def alumnos_de(all_values: list) -> list[dict]:
    """Alumnos = celdas no vacías de la columna A desde la fila 2."""
    alumnos = []
    for i, row in enumerate(all_values[1:], start=2):  # i = nº de fila real en la hoja
        if row and str(row[0]).strip():
            nombre = str(row[0]).strip()
            alumnos.append({'row': i, 'name': nombre, 'tokens': _tokens_alumno(nombre)})
    return alumnos

def leer_alumnos(tab_name: str) -> tuple[list, list[dict]]:
    ws = get_spreadsheet().worksheet(tab_name)
    all_values = ws.get_all_values()
    headers = all_values[0] if all_values else []
    return headers, alumnos_de(all_values)

def _clave_prueba(s: str) -> str:
    toks = [norm(t) for t in TOKEN_RE.findall(str(s))]
    return ''.join(t for t in toks if t != 'de')

def find_test_col(headers: list, test_name: str) -> tuple:
    """Columna (índice desde 0) cuyo título es esa prueba. Nunca la columna A."""
    clave = _clave_prueba(test_name)
    if not clave:
        return None, None
    for i, h in enumerate(headers):
        if i == 0:
            continue
        if _clave_prueba(h) == clave:
            return i, h
    return None, None


# ─── PARSER DE NOTAS DICTADAS ─────────────────────────────

def _buscar_alumno(palabras: list[str], alumnos: list[dict]):
    """Devuelve (alumno, candidatos_si_ambiguo)."""
    ws = {w for w in (norm(p) for p in palabras) if w and w not in PARTICULAS}
    if not ws:
        return None, []
    puntos = []
    for a in alumnos:
        n = len(ws & a['tokens'])
        if n:
            puntos.append((n, a))
    if not puntos:  # nada exacto: probamos parecidos (nombre mal transcrito)
        for a in alumnos:
            n = sum(1 for w in ws if len(w) >= 4 and
                    difflib.get_close_matches(w, list(a['tokens']), n=1, cutoff=0.82))
            if n:
                puntos.append((n, a))
    if not puntos:
        return None, []
    mejor = max(p[0] for p in puntos)
    cands = [a for n, a in puntos if n == mejor]
    return (cands[0], []) if len(cands) == 1 else (None, cands)

def parse_notas(texto: str, alumnos: list[dict]) -> dict | None:
    """
    Convierte 'Gramática 15 de mayo. Martín 7, Marina 10...' en notas por alumno.
    Devuelve None si el texto no parece una tanda de notas.
    """
    toks = [(m.group(), m.start(), m.end()) for m in TOKEN_RE.finditer(texto)]
    if not toks:
        return None
    todos_los_tokens = set().union(*[a['tokens'] for a in alumnos]) if alumnos else set()

    # 1) Dónde acaba el nombre de la prueba: en el mes ("15 de mayo")
    fin = None
    for i, (t, _, _) in enumerate(toks):
        if i >= 1 and norm(t) in MESES:
            fin = i
            break
    if fin is None:  # sin fecha: la prueba acaba antes del primer alumno o número
        for i, (t, _, _) in enumerate(toks):
            if t[0].isdigit() or norm(t) in todos_los_tokens:
                fin = i - 1
                break
    if fin is None:
        return None
    if fin < 0:  # empieza directamente por los alumnos: falta el nombre de la prueba
        prueba = ''
    else:
        prueba = texto[toks[0][1]:toks[fin][2]].strip(' .,;:-¡!¿?')
    resto = toks[fin + 1:]

    # 2) Trozos "palabras... número"
    segmentos, palabras = [], []
    for t, _, _ in resto:
        es_num_palabra = norm(t) in NUM_PALABRAS and norm(t) not in todos_los_tokens
        if t[0].isdigit() or es_num_palabra:
            segmentos.append((palabras, t if t[0].isdigit() else NUM_PALABRAS[norm(t)]))
            palabras = []
        else:
            palabras.append(t)
    if not segmentos:
        return None

    notas, no_encontrados, ambiguos, raras = {}, [], [], []
    por_orden = False

    # 3) Solo números, sin nombres → por orden de lista
    if all(not p for p, _ in segmentos) and len(segmentos) >= 3:
        por_orden = True
        if len(segmentos) > len(alumnos):
            return {'prueba': prueba, 'error': f"He oído {len(segmentos)} notas pero la lista tiene {len(alumnos)} alumnos."}
        for (_, nota), a in zip(segmentos, alumnos):
            _anotar(notas, raras, a, nota)
    else:
        for palabras, nota in segmentos:
            if not palabras:
                no_encontrados.append(f"(sin nombre) {nota}")
                continue
            a, cands = _buscar_alumno(palabras, alumnos)
            if a:
                _anotar(notas, raras, a, nota)
            elif cands:
                ambiguos.append(f"{' '.join(palabras)} → " + " / ".join(c['name'] for c in cands))
            else:
                no_encontrados.append(f"{' '.join(palabras)} ({nota})")

    # ¿parece de verdad una tanda de notas?
    if not notas and not por_orden and len(segmentos) < 2:
        return None
    return {
        'prueba': prueba, 'notas': list(notas.values()), 'por_orden': por_orden,
        'no_encontrados': no_encontrados, 'ambiguos': ambiguos, 'raras': raras,
    }

def _anotar(notas: dict, raras: list, alumno: dict, nota: str):
    nota = nota.replace('.', ',')
    try:
        valor = float(nota.replace(',', '.'))
    except ValueError:
        raras.append(f"{alumno['name']} ({nota})")
        return
    if valor < 0 or valor > 10:
        raras.append(f"{alumno['name']} ({nota})")
        return
    notas[alumno['row']] = {'row': alumno['row'], 'name': alumno['name'], 'grade': nota}


# ─── ESCRITURA ────────────────────────────────────────────

def _valor_celda(nota: str):
    try:
        return float(str(nota).replace(',', '.'))  # número real, sirve con cualquier idioma de la hoja
    except ValueError:
        return nota

def crear_columna(ws, headers: list, titulo: str) -> int:
    """Crea la columna al final de los títulos. Devuelve su número (desde 1)."""
    ultimo = max([i + 1 for i, h in enumerate(headers) if str(h).strip()] or [1])
    col = max(ultimo + 1, 2)  # nunca la columna A
    if col > ws.col_count:
        ws.add_cols(col - ws.col_count + 5)
    ws.update_cell(1, col, titulo)
    logger.info(f"Columna creada: '{titulo}' en col {col} de {ws.title}")
    return col

def guardar_notas(tab_name: str, prueba: str, notas: list[dict]) -> int | None:
    """Escribe todas las notas de una vez. Devuelve cuántas guardó, o None si falló."""
    try:
        ws = get_spreadsheet().worksheet(tab_name)
        headers = ws.row_values(1)
        idx, _ = find_test_col(headers, prueba)
        col = idx + 1 if idx is not None else crear_columna(ws, headers, prueba)
        data = [{'range': rowcol_to_a1(n['row'], col), 'values': [[_valor_celda(n['grade'])]]}
                for n in notas]
        ws.batch_update(data)
        return len(data)
    except Exception as e:
        logger.error(f"Error guardando notas: {e}")
        return None


# ─── AYUDAS ───────────────────────────────────────────────

def get_names_hint(max_chars: int = 450) -> str:
    """Nombres de los alumnos, para ayudar a Whisper a escucharlos bien (se guarda 10 min)."""
    ahora = time.time()
    if _hint_cache.get('t', 0) > ahora - 600:
        return _hint_cache['v']
    try:
        nombres = []
        for ws in get_spreadsheet().worksheets():
            for fila in ws.col_values(1)[1:]:
                n = fila.strip()
                if n:
                    nombres.append(n)
        texto = ', '.join(nombres)[:max_chars]
    except Exception as e:
        logger.warning(f"No pude leer nombres para Whisper: {e}")
        texto = ''
    _hint_cache.update(t=ahora, v=texto)
    return texto

_hint_cache: dict = {}

def resumen_hoja() -> str:
    """Para el comando /hoja: comprueba la conexión y qué ve el bot."""
    try:
        sh = get_spreadsheet()
        out = [f"✅ Conectado a: {sh.title}"]
        for ws in sh.worksheets():
            vals = ws.get_all_values()
            headers = vals[0] if vals else []
            alumnos = alumnos_de(vals)
            pruebas = [h for h in headers[1:] if str(h).strip()]
            out.append(f"\n🗂 {ws.title}: {len(alumnos)} alumnos")
            if alumnos:
                out.append(f"   primero: {alumnos[0]['name']} · último: {alumnos[-1]['name']}")
            out.append(f"   pruebas: {len(pruebas)}" + (f" (última: {pruebas[-1]})" if pruebas else ""))
        return '\n'.join(out)
    except Exception as e:
        return (f"❌ No puedo abrir la hoja: {type(e).__name__} {e}\n"
                "Revisa que la hoja esté compartida con la cuenta de servicio como Editor "
                "y que GOOGLE_SHEET_ID sea correcto.")
