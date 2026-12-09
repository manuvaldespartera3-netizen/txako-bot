"""
Cliente IA usando Groq.
Prueba varios modelos en orden: si uno ya no existe, pasa al siguiente.
Puedes forzar uno con la variable GROQ_MODEL en Railway.
"""
import requests, logging, os

logger = logging.getLogger(__name__)
GROQ_KEY = os.environ.get('GROQ_API_KEY', '')

MODELOS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]

def _modelos():
    extra = os.environ.get('GROQ_MODEL', '').strip()
    return ([extra] if extra else []) + MODELOS

def ask(prompt: str) -> str:
    ultimo_error = "sin respuesta"
    for modelo in _modelos():
        try:
            response = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_KEY}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": modelo,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 1024
                },
                timeout=30
            )
            data = response.json()
            if "choices" in data:
                texto = data["choices"][0]["message"].get("content") or ""
                if texto.strip():
                    return texto
                ultimo_error = f"{modelo}: respuesta vacía"
                continue
            ultimo_error = data.get("error", {}).get("message", str(data))
            logger.error(f"Groq error con {modelo}: {data}")
        except Exception as e:
            ultimo_error = str(e)
            logger.error(f"Error Groq con {modelo}: {e}")
    return f"❌ Error IA: {ultimo_error}"
