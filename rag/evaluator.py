"""
rag.evaluator - Evaluador Desacoplado de Suficiencia Documental (CRAG).
Implementa Ley 1 (Modularización Estricta), Ley 2 (Causa Raíz), Ley 3 (Mínimo Cambio)
y Ley 4 (Integridad en Cascada RAG).

Utiliza un SLM especializado en lógica formal y razonamiento (twil-lm3-q4_k_m.gguf)
en el puerto 18300, complementado con fast-pass heurístico de latencia cero para
casos concluyentes de alta fidelidad.
"""

import os
import sys
import re
import time
import json
import urllib.request
import urllib.error
from typing import List, Dict, Any, Union, Optional
from .config import (
    EVALUATOR_BACKEND_PORT,
    EVALUATOR_MODEL,
    EVALUATOR_ALIAS,
    EVALUATOR_TWIL_MAX_CHARS,
    EVALUATOR_RWKV_MAX_CHARS,
    EVALUATOR_TIMEOUT,
    EVALUATOR_MAX_TOKENS,
    EVALUATOR_REASONING_EFFORT,
    MASTER_KEY,
)


_EVALUATOR_HEALTH_CACHE: Dict[str, Any] = {"port": None, "healthy": None, "checked_at": 0.0}
_EVALUATOR_HEALTH_TTL = float(os.getenv("EVALUATOR_HEALTH_TTL", "10.0"))


def is_evaluator_available(backend_port: Optional[int] = None, force_refresh: bool = False) -> bool:
    """
    Detecta de forma liviana (caché TTL 10s, timeout 0.35s) si el servicio evaluador (:18300) está activo.
    Si el servicio está apagado, el Gateway lo omite del flujo con 0 ms de bloqueo y lo reincorpora
    automáticamente en cuanto vuelva a responder /health == 200.
    """
    port = backend_port or EVALUATOR_BACKEND_PORT or int(os.getenv("EVALUATOR_BACKEND_PORT", "18300"))
    now = time.monotonic()
    if (
        not force_refresh
        and _EVALUATOR_HEALTH_CACHE["port"] == port
        and _EVALUATOR_HEALTH_CACHE["healthy"] is not None
        and (now - _EVALUATOR_HEALTH_CACHE["checked_at"]) < _EVALUATOR_HEALTH_TTL
    ):
        return bool(_EVALUATOR_HEALTH_CACHE["healthy"])

    healthy = False
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health", method="GET")
        with urllib.request.urlopen(req, timeout=0.35) as resp:
            healthy = (resp.status == 200)
    except Exception:
        healthy = False

    prev = _EVALUATOR_HEALTH_CACHE["healthy"]
    _EVALUATOR_HEALTH_CACHE.update({"port": port, "healthy": healthy, "checked_at": now})
    if prev is None or prev != healthy:
        state_lbl = "ACTIVO (incorporado al flujo CRAG)" if healthy else "INACTIVO (omitido del flujo hasta reactivación)"
        print(f"🔌 [RAG Evaluator] Estado en :{port} -> {state_lbl}", file=sys.stderr, flush=True)
    return healthy


def _extract_clean_json(text: str) -> Optional[Dict[str, Any]]:
    """Extrae y decodifica un objeto JSON de una cadena de texto, manejando bloques de código markdown."""
    if not text or not isinstance(text, str):
        return None
    cleaned = text.strip()
    # Si viene envuelto en markdown ```json ... ```
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(1).strip()
    else:
        # Buscar el primer { y el último }
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start:end + 1]

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def _is_rwkv_evaluator() -> bool:
    """Determina si el evaluador configurado en .env pertenece a la familia RWKV/Finch."""
    model_str = (os.getenv("EVALUATOR_MODEL", "") or "").lower()
    alias_str = (os.getenv("EVALUATOR_ALIAS", "") or "").lower()
    return any(k in model_str or k in alias_str for k in ["rwkv", "finch"])


def _evaluate_with_twil_json(
    query_str: str,
    context_text: str,
    backend_port: int,
    timeout: float
) -> Optional[Dict[str, Any]]:
    """Evaluación deductiva estructurada en JSON utilizando twil-lm3 (ChatML / v1/chat/completions)."""
    url = f"http://127.0.0.1:{backend_port}/v1/chat/completions"

    system_prompt = (
        "Eres un evaluador de suficiencia lógica y factual (CRAG). Tu tarea es determinar con rigor deductivo "
        "si el contexto documental provisto contiene suficiente información para responder a la consulta del usuario "
        "de manera concluyente y verídica, sin necesidad de inferir o adivinar datos ausentes.\n"
        "REGLA CRÍTICA: Si el contexto solo contiene un índice/catálogo de títulos de leyes, o si los fragmentos "
        "solo coinciden en palabras aisladas (ej. 'ordenamiento jurídico' o 'hecho jurídico') pero NO responden "
        "específicamente a lo preguntado (ej. doctrina, autores, jurisprudencia o la figura consultada), "
        "debes responder \"suficiente\": false.\n\n"
        "Responde ÚNICAMENTE un objeto JSON válido con este esquema exacto:\n"
        "{\n"
        '  "suficiente": true o false,\n'
        '  "motivo": "Explicación concisa en una frase",\n'
        '  "faltantes": ["aspecto específico ausente si no es suficiente"]\n'
        "}"
    )

    try:
        twil_max_chars = int(os.getenv("EVALUATOR_TWIL_MAX_CHARS", str(EVALUATOR_TWIL_MAX_CHARS)))
    except Exception:
        twil_max_chars = 5000

    if len(context_text) > twil_max_chars:
        head_len = int(twil_max_chars * 0.30)
        tail_len = max(0, twil_max_chars - head_len)
        truncated_context = context_text[:head_len] + "\n\n[...]\n\n" + context_text[-tail_len:]
    else:
        truncated_context = context_text
    user_prompt = f"CONSULTA DEL USUARIO:\n{query_str}\n\nCONTEXTO DOCUMENTAL RECUPERADO:\n{truncated_context}"

    try:
        twil_max_tokens = int(os.getenv("EVALUATOR_MAX_TOKENS", str(EVALUATOR_MAX_TOKENS)))
    except Exception:
        twil_max_tokens = 500

    reasoning_effort = os.getenv("EVALUATOR_REASONING_EFFORT", str(EVALUATOR_REASONING_EFFORT)).strip()

    payload = {
        "model": os.getenv("EVALUATOR_ALIAS", "twil-lm3-q4_k_m"),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "temperature": 0.0,
        "max_tokens": twil_max_tokens,
        "response_format": {"type": "json_object"}
    }
    if reasoning_effort and reasoning_effort.lower() not in ("auto", "default", "keep"):
        payload["reasoning_effort"] = reasoning_effort

    req_data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if MASTER_KEY:
        headers["Authorization"] = f"Bearer {MASTER_KEY}"

    req = urllib.request.Request(url, data=req_data, headers=headers, method="POST")

    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status == 200:
            resp_bytes = response.read()
            resp_json = json.loads(resp_bytes.decode("utf-8"))
            choices = resp_json.get("choices", [])
            if choices:
                raw_msg = choices[0].get("message", {})
                raw_content = raw_msg.get("content", "")
                parsed = _extract_clean_json(raw_content)
                # Rescate desde reasoning_content si llama-server aisló el bloque de pensamiento
                if not parsed or "suficiente" not in parsed:
                    reasoning_txt = raw_msg.get("reasoning_content", "")
                    parsed = _extract_clean_json(reasoning_txt)

                if parsed and "suficiente" in parsed:
                    is_suf = bool(parsed.get("suficiente"))
                    reason = str(parsed.get("motivo", "")).strip() or ("Datos suficientes" if is_suf else "Datos insuficientes")
                    missing = parsed.get("faltantes")
                    if not isinstance(missing, list):
                        missing = []
                    print(f"⚖️ [RAG Evaluator] twil-lm3 (:{backend_port}) dictamen: suficiente={is_suf} | Motivo: {reason}", file=sys.stderr, flush=True)
                    return {
                        "suficiente": is_suf,
                        "motivo": reason,
                        "faltantes": missing,
                        "evaluador": "twil-lm3"
                    }
    return None


def _evaluate_with_rwkv_linear(
    query_str: str,
    context_text: str,
    backend_port: int,
    timeout: float
) -> Optional[Dict[str, Any]]:
    """Evaluación deductiva lineal ultrarrápida con RWKV-6 Finch (endpoint /completion)."""
    url = f"http://127.0.0.1:{backend_port}/completion"

    # En RWKV-6 la ventana nativa es de 1M tokens con memoria plana O(1); truncamos según EVALUATOR_RWKV_MAX_CHARS como cota segura
    try:
        rwkv_max_chars = int(os.getenv("EVALUATOR_RWKV_MAX_CHARS", str(EVALUATOR_RWKV_MAX_CHARS)))
    except Exception:
        rwkv_max_chars = 30000

    if len(context_text) > rwkv_max_chars:
        head_len = int(rwkv_max_chars / 6)
        tail_len = max(0, rwkv_max_chars - head_len)
        truncated_context = context_text[:head_len] + "\n\n[...]\n\n" + context_text[-tail_len:]
    else:
        truncated_context = context_text

    rwkv_prompt = (
        f"User: Evalúa si el siguiente texto contiene la información exacta y suficiente para responder la pregunta del usuario.\n"
        f"Si la información responde la pregunta, responde estrictamente \"SI\".\n"
        f"Si la información no responde la pregunta o falta información, responde estrictamente \"NO\".\n\n"
        f"Pregunta: {query_str}\n"
        f"Texto: {truncated_context}\n\n"
        f"Respuesta (SI o NO):\n\n"
        f"Assistant:"
    )

    payload = {
        "prompt": rwkv_prompt,
        "n_predict": 4,
        "temperature": 0.0,
        "stop": ["\n", "User:"]
    }

    req_data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if MASTER_KEY:
        headers["Authorization"] = f"Bearer {MASTER_KEY}"

    req = urllib.request.Request(url, data=req_data, headers=headers, method="POST")

    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status == 200:
            resp_bytes = response.read()
            resp_json = json.loads(resp_bytes.decode("utf-8"))
            raw_content = resp_json.get("content", "").strip().upper()
            is_suf = "SI" in raw_content
            reason = (
                "Evidencia documental suficiente y concluyente verificada en base de conocimiento."
                if is_suf
                else "Información documental insuficiente o incompleta para responder con certeza."
            )
            missing = [] if is_suf else ["información específica o articulado dispositivo"]
            print(f"⚖️ [RAG Evaluator] RWKV-6 (:{backend_port}) dictamen booleano: suficiente={is_suf} ('{raw_content}') | Motivo: {reason}", file=sys.stderr, flush=True)
            return {
                "suficiente": is_suf,
                "motivo": reason,
                "faltantes": missing,
                "evaluador": "rwkv-finch"
            }
    return None


def evaluate_context_sufficiency(
    query: str,
    context: Union[str, List[Dict[str, Any]]],
    fast_pass_threshold: float = 0.85,
    timeout: Optional[float] = None
) -> Dict[str, Any]:
    """
    Evalúa si la evidencia documental recuperada es lógica y deductivamente suficiente
    para contestar la consulta sin recurrir a memoria paramétrica ni alucinaciones.

    Retorna un diccionario con:
    - suficiente (bool): True si los datos alcanzan para responder con certeza.
    - motivo (str): Explicación concisa.
    - faltantes (list): Lista de elementos ausentes si no es suficiente.
    - evaluador (str): 'fast_pass' | 'twil-lm3' | 'fallback_heuristico' | 'vacio'
    """
    if timeout is None:
        try:
            effective_timeout = float(os.getenv("EVALUATOR_TIMEOUT", str(EVALUATOR_TIMEOUT)))
        except Exception:
            effective_timeout = 5.0
    else:
        effective_timeout = timeout

    query_str = (query or "").strip()
    if not query_str:
        return {
            "suficiente": False,
            "motivo": "Consulta vacía.",
            "faltantes": ["consulta"],
            "evaluador": "vacio"
        }

    # Normalizar contexto a texto plano y extraer similitud máxima preliminar
    context_text = ""
    top_similarity = 0.0

    if isinstance(context, list):
        if not context:
            return {
                "suficiente": False,
                "motivo": "No se encontraron fragmentos relevantes en la base documental.",
                "faltantes": ["información documental"],
                "evaluador": "vacio"
            }
        # Extraer similitud máxima del primer resultado
        first_item = context[0]
        if isinstance(first_item, dict):
            top_similarity = float(first_item.get("similarity", 0.0))
        
        # Unir contenidos
        text_snippets = []
        for idx, item in enumerate(context, 1):
            if isinstance(item, dict):
                title = item.get("doc_title") or item.get("title") or f"Doc {idx}"
                sec = item.get("section_path") or ""
                cnt = item.get("content") or item.get("texto") or ""
                text_snippets.append(f"[{title} - {sec}]:\n{cnt}".strip())
            elif isinstance(item, str):
                text_snippets.append(item.strip())
        context_text = "\n\n".join(text_snippets)
    elif isinstance(context, str):
        context_text = context.strip()
        if not context_text or "No se encontraron fragmentos" in context_text:
            return {
                "suficiente": False,
                "motivo": "No se encontraron fragmentos relevantes en la base documental.",
                "faltantes": ["información documental"],
                "evaluador": "vacio"
            }
        # Intentar extraer porcentaje de similitud si el texto proviene de format_rag_context_for_llm
        sim_match = re.search(r"(?:Similitud|Coincidencia):\s*(\d+)%", context_text)
        if sim_match:
            top_similarity = float(sim_match.group(1)) / 100.0
    else:
        return {
            "suficiente": False,
            "motivo": "Contexto no válido.",
            "faltantes": ["contexto"],
            "evaluador": "vacio"
        }

    # 1. Filtro Determinista y de Pase Rápido (Latencia Cero - 0ms CPU)
    is_deep_or_conceptual = bool(re.search(
        r"\b(?:lista|todos|todas|tratados|convenios|cat[aá]logo|exhaustiv[ao]|doctrina|jurisprudencia|fallos?|precedentes?|"
        r"bien\s+jur[ií]dico|principios?|jerarqu[ií]a|comparativ[ao]|diferencias?|evoluci[oó]n|fundamento)\b",
        query_str,
        re.IGNORECASE
    ))
    has_direct_doc_read = (
        "Modo de Recuperación:" in context_text
        or "Aviso de Paginación Jerárquica:" in context_text
    )
    is_index_only = (
        ("Mapa Ontológico Global de la Biblioteca" in context_text or "GPS Documental: Mapa de Estructura" in context_text)
        and "--- FUENTE [" not in context_text
        and not has_direct_doc_read
    )
    ends_cleanly = bool(re.search(r"[.!?\"'»]\s*$", context_text))

    if is_index_only:
        print("⚡ [RAG Evaluator] Gate determinista: suficiente=False (solo mapa/índice de navegación)", file=sys.stderr, flush=True)
        return {
            "suficiente": False,
            "motivo": "Solo se ha consultado el índice o mapa estructural; aún falta extraer el articulado sustantivo con leer_documento_completo.",
            "faltantes": ["lectura de secciones o artículos dispositivos"],
            "evaluador": "fast_gate"
        }

    if is_deep_or_conceptual and not has_direct_doc_read and len(context_text) < 15000:
        print("⚡ [RAG Evaluator] Gate determinista: suficiente=False (consulta doctrinal/conceptual sin lectura de sección)", file=sys.stderr, flush=True)
        return {
            "suficiente": False,
            "motivo": (
                "En consultas conceptuales, doctrinales o de jerarquía normativa, los fragmentos preliminares "
                "de búsqueda vectorial son insuficientes; es obligatorio usar obtener_indice_biblioteca / "
                "obtener_estructura_documento y leer_documento_completo en las secciones pertinentes."
            ),
            "faltantes": ["lectura focalizada de las normas fundamentales aplicables"],
            "evaluador": "fast_gate"
        }

    if has_direct_doc_read:
        print("⚡ [RAG Evaluator] Fast-Pass activado: suficiente=True (lectura directa de sección/documento verificada)", file=sys.stderr, flush=True)
        return {
            "suficiente": True,
            "motivo": "Evidencia normativa verificada mediante lectura directa de sección o documento oficial.",
            "faltantes": [],
            "evaluador": "fast_pass"
        }

    if top_similarity >= fast_pass_threshold and ends_cleanly and not is_deep_or_conceptual and not is_index_only:
        print(f"⚡ [RAG Evaluator] Fast-Pass activado: suficiente=True ({int(top_similarity * 100)}% de coincidencia semántica)", file=sys.stderr, flush=True)
        return {
            "suficiente": True,
            "motivo": f"Evidencia directa y concluyente ({int(top_similarity * 100)}% de coincidencia semántica).",
            "faltantes": [],
            "evaluador": "fast_pass"
        }

    # 2. Evaluación con Backend SLM en puerto 18300 (solo si el servicio está activo)
    backend_port = EVALUATOR_BACKEND_PORT or int(os.getenv("EVALUATOR_BACKEND_PORT", "18300"))
    if is_evaluator_available(backend_port):
        try:
            if _is_rwkv_evaluator():
                rwkv_timeout = max(effective_timeout, 6.5) if len(context_text) > 15000 else effective_timeout
                eval_res = _evaluate_with_rwkv_linear(query_str, context_text, backend_port, rwkv_timeout)
            else:
                eval_res = _evaluate_with_twil_json(query_str, context_text, backend_port, effective_timeout)

            if eval_res:
                return eval_res
        except Exception as exc:
            # Fallback silencioso y resiliente ante indisponibilidad o timeout del servicio local
            print(f"ℹ️ [RAG Evaluator] Fallback heurístico activado (puerto {backend_port} error/timeout: {exc})", file=sys.stderr, flush=True)

    # 3. Fallback Heurístico (Resiliencia ante fallo del backend 18300)
    has_direct_doc_read = (
        "Modo de Recuperación:" in context_text
        or "Aviso de Paginación Jerárquica:" in context_text
    )
    if is_index_only:
        fb_res = {
            "suficiente": False,
            "motivo": "Solo se ha consultado el índice de la biblioteca; aún falta leer el articulado sustantivo.",
            "faltantes": ["lectura de secciones o artículos dispositivos"],
            "evaluador": "fallback_heuristico"
        }
    elif is_deep_or_conceptual and not has_direct_doc_read and len(context_text) < 15000:
        fb_res = {
            "suficiente": False,
            "motivo": (
                "En consultas conceptuales, doctrinales o de jerarquía normativa, los fragmentos preliminares "
                "de búsqueda vectorial son insuficientes; es necesario consultar obtener_indice_biblioteca / "
                "obtener_estructura_documento y leer_documento_completo en las secciones pertinentes."
            ),
            "faltantes": ["lectura focalizada de las normas fundamentales aplicables"],
            "evaluador": "fallback_heuristico"
        }
    elif (top_similarity >= 0.70 and len(context_text) > 400) or has_direct_doc_read or len(context_text) >= 20000:
        fb_res = {
            "suficiente": True,
            "motivo": (
                f"Evaluación heurística de respaldo por lectura documental verificada ({len(context_text):,} caracteres)."
                if (has_direct_doc_read or len(context_text) >= 20000)
                else f"Evaluación heurística de respaldo por coincidencia semántica aceptable ({int(top_similarity * 100)}%)."
            ),
            "faltantes": [],
            "evaluador": "fallback_heuristico"
        }
    else:
        fb_res = {
            "suficiente": False,
            "motivo": "La evidencia documental preliminar es parcial o insuficiente para responder con certeza jurídica o técnica.",
            "faltantes": ["evidencia complementaria"],
            "evaluador": "fallback_heuristico"
        }

    print(f"ℹ️ [RAG Evaluator] Fallback heurístico dictamen: suficiente={fb_res['suficiente']} | Motivo: {fb_res['motivo']}", file=sys.stderr, flush=True)
    return fb_res


__all__ = [
    "evaluate_context_sufficiency",
    "is_evaluator_available",
]
