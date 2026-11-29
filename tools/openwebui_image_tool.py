"""
title: Generación de Imágenes Agéntica (SDXL-Turbo / Qwen-Image / HiDream)
author: Jose Luis Villaronga (motor stable-diffusion.cpp por leejet & GGML)
author_url: https://github.com/JoseLVillaronga/tech-vllm
git_url: https://github.com/leejet/stable-diffusion.cpp
description: Genera y renderiza imágenes mediante el Gateway de vLLM Suite (stable-diffusion.cpp / Diffusers) con soporte dinámico de resoluciones (1:1, 16:9, 3:2, 9:16, 21:9) y protección anti-OOM. Devuelve URLs públicas en disco para renderizado inline directo en el chat.
required_open_webui_version: 0.3.0
requirements: requests, pydantic
version: 1.2.0
license: MIT
"""

import re
import requests
from typing import Optional
from pydantic import BaseModel, Field


ASPECT_PRESETS = {
    "1:1": "1024x1024",
    "square": "1024x1024",
    "16:9": "1344x768",
    "widescreen": "1344x768",
    "cinema": "1344x768",
    "landscape": "1344x768",
    "9:16": "768x1344",
    "vertical": "768x1344",
    "portrait": "768x1344",
    "3:2": "1248x832",
    "photo": "1248x832",
    "2:3": "832x1248",
    "4:3": "1152x896",
    "3:4": "896x1152",
    "7:6": "1088x960",
    "6:7": "960x1088",
    "21:9": "1536x640",
    "cinemascope": "1536x640",
    "ultrawide": "1536x640",
}


class Tools:
    class Valves(BaseModel):
        GATEWAY_URL: str = Field(
            default="http://127.0.0.1:8000",
            description="URL base del endpoint en el Gateway de vLLM Suite (ej: http://host.docker.internal:8000 o https://tu-dominio.com:19000)."
        )
        API_KEY: str = Field(
            default="TU_API_KEY_AQUI",
            description="Clave API autorizada en vLLM Suite Gateway."
        )
        MODEL: str = Field(
            default="stabilityai/sdxl-turbo",
            description="Identificador del modelo de difusión."
        )
        SIZE: str = Field(
            default="1024x1024",
            description="Resolución sugerida por defecto (ej: 1024x1024). Se usa si el prompt o el modelo no solicitan otro formato."
        )
        MAX_DIMENSION: int = Field(
            default=1536,
            ge=512,
            le=2048,
            description="Límite máximo permitido de ancho o alto en píxeles (protección anti-OOM)."
        )
        TIMEOUT: int = Field(
            default=300,
            ge=30,
            le=900,
            description="Tiempo máximo de espera en segundos por generación (recomendado 300s para HD/16:9)."
        )

    def __init__(self):
        self.valves = self.Valves()

    def _sanitize_size(self, raw_size: Optional[str]) -> Optional[str]:
        """Normaliza alias de relación de aspecto o 'WIDTHxHEIGHT' respetando múltiplos de 16 y MAX_DIMENSION."""
        if not raw_size or str(type(raw_size)).endswith("FieldInfo'>"):
            return None

        cleaned = str(raw_size).strip().lower().replace("×", "x").replace(" ", "")
        if not cleaned:
            return None

        cleaned = ASPECT_PRESETS.get(cleaned, cleaned)
        match = re.fullmatch(r"(\d{3,4})x(\d{3,4})", cleaned)
        if not match:
            return None

        width, height = int(match.group(1)), int(match.group(2))
        max_dim = max(512, int(self.valves.MAX_DIMENSION))

        if width > max_dim or height > max_dim:
            scale = max_dim / max(width, height)
            width = int(width * scale)
            height = int(height * scale)

        width = max(256, (width // 16) * 16)
        height = max(256, (height // 16) * 16)
        return f"{width}x{height}"

    def _resolve_size(self, requested_size: Optional[str]) -> str:
        """Usa el tamaño solicitado por el modelo/prompt si es válido; de lo contrario cae a self.valves.SIZE."""
        resolved = self._sanitize_size(requested_size)
        if resolved:
            return resolved
        return self._sanitize_size(self.valves.SIZE) or "1024x1024"

    def generar_imagen(
        self,
        prompt: str,
        size: Optional[str] = None
    ) -> str:
        """
        Genera, dibuja y renderiza una imagen fotorrealista, artística, conceptual o técnica a partir de una descripción detallada en texto.
        Úsalo CADA VEZ que el usuario solicite explícitamente dibujar, crear, ilustrar, generar o visualizar una imagen, foto, paisaje, objeto, logotipo o diseño.

        INSTRUCCIÓN DE CALIDAD PARA EL MODELO:
        Formula o traduce la descripción (prompt) al idioma INGLÉS con detalles descriptivos de iluminación, composición y estilo para obtener la más alta fidelidad en el modelo de difusión.

        SELECCIÓN DE RESOLUCIÓN (PARÁMETRO `size`):
        - `size` es OPCIONAL. Si no lo envías, se usará la resolución sugerida por defecto configurada en las Valves.
        - Tienes libertad para elegir `size` cuando el usuario pida un formato explícito O cuando la escena/encuadre lo amerite claramente:
          * "1344x768" (o "16:9"): film stills, cine, wide shots, paisajes panorámicos.
          * "1536x640" (o "21:9"): cinemascope / anamórfico ultrapanorámico.
          * "1248x832" (o "3:2"): fotografía clásica 35mm / documental horizontal.
          * "960x1088" (o "6:7") / "1088x960" (o "7:6"): formato medio (Mamiya 7).
          * "768x1344" (o "9:16") / "832x1248" (o "2:3"): retratos verticales o planos de cuerpo entero.
          * "1024x1024" (o "1:1"): composiciones cuadradas, íconos o cuando no haya razón para cambiar el formato por defecto.

        REGLA CRÍTICA DE VISUALIZACIÓN:
        Al recibir el resultado exitoso con la URL de la imagen, DEBES incluir obligatoriamente en tu respuesta final de texto al usuario la sintaxis Markdown `![descripción](URL)` para que Open-WebUI dibuje la imagen directamente en pantalla.

        :param prompt: Descripción visual detallada en inglés de la imagen a generar.
        :param size: Resolución opcional ("WIDTHxHEIGHT" o alias como "16:9", "3:2", "9:16", "21:9", "1:1"). Si se omite, se aplica el valor sugerido en Valves.
        :return: Notificación de generación exitosa con la URL e instrucciones para que el modelo la inserte en su respuesta.
        """
        clean_prompt = str(prompt).strip() if prompt and not str(type(prompt)).endswith("FieldInfo'>") else ""
        if not clean_prompt:
            return "⚠️ No se especificó una descripción (prompt) válida para generar la imagen."

        resolved_size = self._resolve_size(size)

        base_url = str(self.valves.GATEWAY_URL).rstrip("/")
        if base_url.endswith("/images/generations"):
            endpoint_url = base_url
        elif base_url.endswith("/v1"):
            endpoint_url = f"{base_url}/images/generations"
        else:
            endpoint_url = f"{base_url}/v1/images/generations"

        headers = {
            "Authorization": f"Bearer {self.valves.API_KEY.strip()}",
            "Content-Type": "application/json"
        }

        payload = {
            "prompt": clean_prompt,
            "model": self.valves.MODEL,
            "size": resolved_size,
            "response_format": "url"
        }

        try:
            req_timeout = float(self.valves.TIMEOUT)
            resp = requests.post(endpoint_url, headers=headers, json=payload, timeout=req_timeout)

            if resp.status_code == 200:
                data = resp.json()
                data_list = data.get("data", [])
                if data_list and isinstance(data_list, list):
                    first_obj = data_list[0]

                    # Caso 1 (Prioritario): Retornar URL pública para no colapsar la ventana de contexto del LLM
                    img_url = first_obj.get("url")
                    if img_url:
                        if img_url.startswith("/"):
                            clean_base = base_url.replace("/v1/images/generations", "").replace("/images/generations", "").replace("/v1", "").rstrip("/")
                            img_url = f"{clean_base}{img_url}"

                        return (
                            f"STATUS: IMAGEN GENERADA EXITOSAMENTE (Resolución: {resolved_size}).\n\n"
                            f"INSTRUCCIÓN OBLIGATORIA PARA EL ASISTENTE:\n"
                            f"Para que la interfaz Open-WebUI renderice y dibuje la imagen directamente en pantalla para el usuario, DEBES incluir obligatoriamente en tu respuesta final la siguiente línea exacta en formato Markdown (fuera de bloques de código):\n\n"
                            f"![{clean_prompt}]({img_url})\n\n"
                            f"No omitas esta línea Markdown bajo ninguna circunstancia."
                        )

                    # Caso 2 (Fallback): Imagen en base64 si el backend no proporcionó URL
                    b64_data = first_obj.get("b64_json")
                    if b64_data:
                        return (
                            f"STATUS: IMAGEN GENERADA EXITOSAMENTE (BASE64, Resolución: {resolved_size}).\n\n"
                            f"INSTRUCCIÓN OBLIGATORIA PARA EL ASISTENTE:\n"
                            f"Para que la interfaz Open-WebUI renderice y dibuje la imagen directamente en pantalla para el usuario, DEBES incluir obligatoriamente en tu respuesta final la siguiente línea exacta en formato Markdown:\n\n"
                            f"![{clean_prompt}](data:image/png;base64,{b64_data})\n"
                        )

                return "⚠️ La solicitud fue exitosa pero no se recibió ninguna imagen en el formato esperado."

            elif resp.status_code == 401:
                return "❌ Error de autenticación (401): API Key inválida o no configurada en las válvulas de la herramienta."
            elif resp.status_code == 403:
                return "❌ Error de permisos (403): La API Key no tiene permisos autorizados para el servicio de imágenes."
            else:
                return f"❌ Error en el servidor de generación de imágenes (HTTP {resp.status_code}): {resp.text}"

        except requests.exceptions.Timeout:
            return f"⏳ Tiempo de espera agotado al generar la imagen (el servidor tardó más de {int(self.valves.TIMEOUT)} segundos)."
        except requests.exceptions.ConnectionError:
            return f"❌ Error de conexión: No se pudo contactar al Gateway en {endpoint_url}. Verifica que el servicio esté activo."
        except Exception as e:
            return f"❌ Error inesperado al invocar la herramienta de generación de imágenes: {str(e)}"
