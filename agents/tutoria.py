"""Agente Tutoría: notas por voz o texto → Google Sheets."""
import asyncio, logging, re
import gemini as gemini_module
import integrations.sheets as sheets

logger = logging.getLogger(__name__)

pending_batch: dict[int, dict] = {}
# Se mantienen vacíos por compatibilidad con otros archivos antiguos
pending_grades: dict[int, dict] = {}
pending_new_col: dict[int, dict] = {}

SYSTEM = """Eres el asistente de tutoría de Txako, profesor de primaria con 25 alumnos.
Ayuda con gestión de alumnos, observaciones e informes para familias.
Responde en español, de forma directa y práctica."""

SI = {'si', 'vale', 'ok', 'guarda', 'guardalo', 'confirmo', 'confirmar', 'correcto', 'dale', 'adelante', 'yes'}
NO = {'no', 'cancela', 'cancelar', 'cancel'}


def es_confirmacion(text: str) -> str | None:
    """'si' / 'no' si el mensaje es una respuesta corta de confirmación; si no, None."""
    palabras = [sheets.norm(p) for p in re.findall(r'[^\W\d_]+', text)]
    if not palabras or len(palabras) > 3:
        return None
    if palabras[0] in SI:
        return 'si'
    if palabras[0] in NO:
        return 'no'
    return None


async def handle(text: str, chat_id: int, is_voice: bool = False) -> str:
    accion = es_confirmacion(text)
    if chat_id in pending_batch and accion == 'si':
        return await confirm_batch(chat_id)
    if chat_id in pending_batch and accion == 'no':
        del pending_batch[chat_id]
        return "❌ Cancelado."

    # Notas ya entendidas, pero faltaba el nombre de la prueba: la respuesta es la prueba
    if chat_id in pending_batch and pending_batch[chat_id]['prueba'] is None:
        if len(re.findall(r'\d+(?:[.,]\d+)?', text)) < 3:   # no es una tanda nueva
            palabras = re.findall(r'[^\W_]+', text)
            if 0 < len(palabras) <= 8:
                pending_batch[chat_id]['prueba'] = text.strip(' .,;:-¡!¿?').upper()
                return resumen_pendiente(chat_id)

    low = text.lower()
    if 'informe' in low or 'familia' in low:
        prompt = SYSTEM + f"\n\nGenera un informe de tutoría profesional y cercano para la familia. Máximo 200 palabras.\n\nTxako dice: {text}"
        return gemini_module.ask(prompt)

    respuesta = await asyncio.to_thread(preparar_notas, text, chat_id)
    if respuesta:
        return respuesta

    return gemini_module.ask(SYSTEM + f"\n\nConsulta: {text}")


def preparar_notas(text: str, chat_id: int) -> str | None:
    """Entiende el dictado y deja las notas pendientes de confirmar. None si no son notas."""
    if not re.search(r'\d', text) and not any(w in text.lower() for w in sheets.NUM_PALABRAS):
        return None

    tabs = sheets.list_tabs()
    if not tabs:
        return "❌ No puedo conectar con Google Sheets ahora mismo. Prueba /hoja para ver qué falla."

    letra, resto = sheets.quitar_clase(text)
    tab = sheets.elegir_pestana(letra, tabs)
    try:
        headers, alumnos = sheets.leer_alumnos(tab)
    except Exception as e:
        logger.error(f"Error leyendo {tab}: {e}")
        return f"❌ No puedo leer la pestaña {tab}."
    if not alumnos:
        return f"No veo alumnos en la pestaña {tab}. Los nombres deben estar en la columna A, desde la fila 2."

    res = sheets.parse_notas(resto, alumnos)
    logger.info(f"parse_notas [{tab}] '{resto[:120]}' -> {res}")
    if res is None:
        return None
    if res.get('error'):
        return f"⚠️ {res['error']}"
    notas = res['notas']
    if not notas:
        extra = ""
        if res['no_encontrados']:
            extra = "\n\nNo reconozco: " + ", ".join(res['no_encontrados'])
        return f"No he reconocido ningún alumno de {tab}.{extra}\n\nPrueba otra vez, hablando un poco más despacio."

    avisos = []
    if res['por_orden']:
        avisos.append("ℹ️ No he oído nombres: he asignado las notas por orden de lista. Compruébalo.")
    if res['ambiguos']:
        avisos.append("⚠️ Varios alumnos posibles (no se guardan): " + "; ".join(res['ambiguos']))
    if res['no_encontrados']:
        avisos.append("⚠️ No encontrados (no se guardan): " + ", ".join(res['no_encontrados']))
    if res['raras']:
        avisos.append("⚠️ Nota rara (no se guarda): " + ", ".join(res['raras']))

    pending_batch[chat_id] = {
        'tab': tab, 'headers': headers, 'notas': notas, 'avisos': avisos,
        'prueba': res['prueba'].upper() if res['prueba'] else None,
    }
    return resumen_pendiente(chat_id)


def resumen_pendiente(chat_id: int) -> str:
    """Texto de confirmación de las notas pendientes (o pide la prueba si falta)."""
    p = pending_batch[chat_id]
    notas = p['notas']
    lineas = []
    if p['prueba'] is None:
        lineas.append(f"📋 {p['tab']}\n")
    else:
        lineas.append(f"📋 {p['prueba']} → {p['tab']}\n")
    lineas += [f"• {n['name']}: {n['grade']}" for n in notas]
    for a in p['avisos']:
        lineas.append("\n" + a)
    if p['prueba'] is None:
        lineas.append(f"\n❓ No he oído el nombre de la prueba. Dime solo cuál es y la fecha, "
                      f"por ejemplo: gramática 15 de diciembre.")
    else:
        col_idx, _ = sheets.find_test_col(p['headers'], p['prueba'])
        if col_idx is None:
            lineas.append("\n🆕 La columna es nueva: se creará sola.")
        lineas.append(f"\n{len(notas)} notas. ¿Lo guardo? sí o no")
    return '\n'.join(lineas)


async def confirm_batch(chat_id: int) -> str:
    p = pending_batch.get(chat_id)
    if not p:
        return "No hay notas pendientes."
    if p['prueba'] is None:
        return "Antes dime el nombre de la prueba y la fecha, por ejemplo: gramática 15 de diciembre."
    n = await asyncio.to_thread(sheets.guardar_notas, p['tab'], p['prueba'], p['notas'])
    if n is None:
        return "❌ No he podido guardar en la hoja. Dime «sí» otra vez para reintentar, o «no» para cancelar."
    del pending_batch[chat_id]
    return f"✅ {n} notas guardadas en {p['tab']} → {p['prueba']}"


def cancel_grade(chat_id: int) -> str:
    pending_batch.pop(chat_id, None)
    return "❌ Cancelado."
