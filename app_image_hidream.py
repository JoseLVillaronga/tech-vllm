"""
Microservicio OpenAI-compatible para HiDream-I1-Full (GGUF) vía Diffusers.

Contrato operativo (ASD-STE100):
- WHEN HIDREAM_GGUF_PATH apunta a un archivo hidream-i1*.gguf válido,
  THEN carga HiDreamImageTransformer2DModel (GGUFQuantizationConfig) +
  Llama-3.1-8B-Instruct (4-bit) + HiDreamImagePipeline (CLIP-L/G, T5-XXL, VAE).
- WHEN llega POST /v1/images/generations en el puerto IMAGE_BACKEND_PORT (18004),
  THEN genera la imagen bajo asyncio.Lock() y devuelve data[].b64_json
  compatible 100% con gateway2/tools/image_gen.py.
"""

import asyncio
import base64
import io
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

import torch
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parent
PORT = int(os.getenv("IMAGE_BACKEND_PORT", "18004"))
SD_DEVICE = os.getenv("SD_DEVICE", "offload").strip().lower()
GGUF_PATH = os.getenv("HIDREAM_GGUF_PATH", "").strip()
BASE_REPO = os.getenv("HIDREAM_BASE_REPO", "HiDream-ai/HiDream-I1-Full").strip()
LLAMA_REPO = os.getenv(
    "HIDREAM_LLAMA_REPO",
    "unsloth/Meta-Llama-3.1-8B-Instruct-bnb-4bit",
).strip()
DEFAULT_STEPS = int(os.getenv("SD_STEPS", "50"))
DEFAULT_CFG = float(os.getenv("SD_CFG_SCALE", "5.0"))
MODEL_DISPLAY_ID = os.getenv("IMAGE_MODEL", "HiDream-ai/HiDream-I1-Full")

generation_lock = asyncio.Lock()
pipeline = None
load_error: Optional[str] = None
active_device_mode = "uninitialized"


def _resolve_device_mode() -> str:
    """Determina el modo de memoria seguro según SD_DEVICE y VRAM disponible."""
    if SD_DEVICE in ("cpu", "ram") or not torch.cuda.is_available():
        return "cpu"

    total_vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
    if SD_DEVICE in ("gpu", "cuda") and total_vram_gb >= 36.0:
        return "gpu"

    # En GPUs de <=24 GB (ej. RTX 3090), HiDream-I1 (17B + 4 encoders) requiere
    # CPU offload de componentes entre pasos para evitar OOM manteniendo cómputo en CUDA.
    return "offload"


def load_hidream_pipeline() -> None:
    """Carga el pipeline HiDream-I1-Full usando el transformer GGUF local."""
    global pipeline, load_error, active_device_mode

    if not GGUF_PATH or not Path(GGUF_PATH).is_file():
        load_error = f"[app_image_hidream] Archivo GGUF no encontrado: '{GGUF_PATH}'"
        print(f"❌ {load_error}", file=sys.stderr, flush=True)
        return

    try:
        from diffusers import (
            GGUFQuantizationConfig,
            HiDreamImagePipeline,
            HiDreamImageTransformer2DModel,
        )
        from transformers import AutoTokenizer, LlamaForCausalLM

        hf_token = os.getenv("HF_TOKEN") or None
        active_device_mode = _resolve_device_mode()
        compute_dtype = torch.bfloat16 if active_device_mode != "cpu" else torch.float32

        print("=" * 60, flush=True)
        print("🎨 Inicializando Microservicio HiDream-I1 (Diffusers + GGUF)", flush=True)
        print(f"📦 GGUF Local:   {GGUF_PATH}", flush=True)
        print(f"🧩 Base Repo:    {BASE_REPO}", flush=True)
        print(f"🧠 Llama Repo:   {LLAMA_REPO}", flush=True)
        print(f"⚡ Dispositivo:  {active_device_mode} (SD_DEVICE={SD_DEVICE})", flush=True)
        print(f"🔢 Defaults:     steps={DEFAULT_STEPS}, cfg={DEFAULT_CFG}", flush=True)
        print(f"🔌 Puerto:       127.0.0.1:{PORT}", flush=True)
        print("=" * 60, flush=True)

        t0 = time.time()

        print("⏳ [1/3] Cargando HiDream Transformer GGUF...", flush=True)
        transformer = HiDreamImageTransformer2DModel.from_single_file(
            GGUF_PATH,
            quantization_config=GGUFQuantizationConfig(compute_dtype=compute_dtype),
            torch_dtype=compute_dtype,
        )

        print("⏳ [2/3] Cargando Text Encoder 4 (Llama-3.1-8B)...", flush=True)
        tokenizer_4 = AutoTokenizer.from_pretrained(LLAMA_REPO, token=hf_token)
        llama_kwargs = {"token": hf_token}
        if active_device_mode == "cpu":
            llama_kwargs["torch_dtype"] = torch.float32
        else:
            llama_kwargs["torch_dtype"] = compute_dtype
        text_encoder_4 = LlamaForCausalLM.from_pretrained(LLAMA_REPO, **llama_kwargs)

        print("⏳ [3/3] Cargando CLIP-L, CLIP-G, T5-XXL, VAE y Scheduler...", flush=True)
        pipe = HiDreamImagePipeline.from_pretrained(
            BASE_REPO,
            transformer=transformer,
            tokenizer_4=tokenizer_4,
            text_encoder_4=text_encoder_4,
            torch_dtype=compute_dtype,
            token=hf_token,
        )

        if active_device_mode == "gpu":
            pipe.to("cuda")
        elif active_device_mode == "offload":
            pipe.enable_model_cpu_offload()
        else:
            pipe.to("cpu")

        pipe.set_progress_bar_config(disable=True)

        pipeline = pipe
        load_error = None
        elapsed = time.time() - t0
        print(
            f"✅ [app_image_hidream] Pipeline cargado en {elapsed:.1f}s "
            f"(modo={active_device_mode}).",
            flush=True,
        )
    except Exception as exc:
        load_error = f"[app_image_hidream] Fallo al cargar pipeline: {exc}"
        print(f"❌ {load_error}", file=sys.stderr, flush=True)
        pipeline = None


class ImageGenerationRequest(BaseModel):
    prompt: str = Field(..., description="Descripción en texto de la imagen a generar")
    model: Optional[str] = Field(default=MODEL_DISPLAY_ID)
    n: Optional[int] = Field(default=1, ge=1, le=4)
    size: Optional[str] = Field(default="1024x1024")
    response_format: Optional[str] = Field(default="b64_json")
    num_inference_steps: Optional[int] = Field(default=None)
    guidance_scale: Optional[float] = Field(default=None)
    negative_prompt: Optional[str] = Field(default=None)
    seed: Optional[int] = Field(default=None)


class ImageObject(BaseModel):
    b64_json: Optional[str] = None
    revised_prompt: Optional[str] = None


class ImageGenerationResponse(BaseModel):
    created: int
    data: List[ImageObject]
    model: str


app = FastAPI(
    title="vLLM HiDream-I1 GGUF Image API",
    description="Microservicio OpenAI-compatible para HiDream-I1 (Diffusers + GGUF).",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup_load() -> None:
    load_hidream_pipeline()


@app.get("/health")
def health_check():
    vram_alloc = (
        round(torch.cuda.memory_allocated(0) / (1024**2), 2)
        if torch.cuda.is_available()
        else 0.0
    )
    return {
        "status": "healthy" if pipeline is not None else "degraded",
        "engine": "diffusers-hidream-gguf",
        "gguf_path": GGUF_PATH,
        "device_mode": active_device_mode,
        "vram_allocated_mb": vram_alloc,
        "error": load_error,
    }


@app.get("/v1/models")
def list_models():
    now = int(time.time())
    return {
        "object": "list",
        "data": [
            {
                "id": MODEL_DISPLAY_ID,
                "object": "model",
                "created": now,
                "owned_by": "local-diffusion-hidream",
            }
        ],
    }


def _parse_size(size_str: Optional[str]) -> tuple[int, int]:
    width, height = 1024, 1024
    if size_str and "x" in size_str.lower():
        parts = size_str.lower().split("x", 1)
        try:
            w, h = int(parts[0]), int(parts[1])
            width = max(256, (w // 16) * 16)
            height = max(256, (h // 16) * 16)
        except ValueError:
            pass
    return width, height


@app.post("/v1/images/generations", response_model=ImageGenerationResponse)
async def generate_images(req: ImageGenerationRequest):
    if pipeline is None:
        raise HTTPException(
            status_code=503,
            detail=load_error or "Pipeline HiDream-I1 no disponible.",
        )

    prompt = req.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="El prompt no puede estar vacío.")

    width, height = _parse_size(req.size)
    steps = req.num_inference_steps or DEFAULT_STEPS
    cfg = req.guidance_scale if req.guidance_scale is not None else DEFAULT_CFG
    num_images = req.n or 1

    async with generation_lock:
        try:
            def _run_inference():
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

                t_step_start = time.time()

                def _on_step_end(_pipe, step_idx, _timestep, callback_kwargs):
                    cur = step_idx + 1
                    if cur == 1 or cur % 5 == 0 or cur == steps:
                        print(
                            f"⏳ [app_image_hidream] Paso {cur}/{steps} "
                            f"({time.time() - t_step_start:.1f}s)",
                            flush=True,
                        )
                    return callback_kwargs

                kwargs = {
                    "prompt": prompt,
                    "height": height,
                    "width": width,
                    "num_inference_steps": steps,
                    "guidance_scale": cfg,
                    "num_images_per_prompt": num_images,
                    "callback_on_step_end": _on_step_end,
                }
                if req.negative_prompt:
                    kwargs["negative_prompt"] = req.negative_prompt
                if req.seed is not None:
                    gen_device = "cuda" if active_device_mode != "cpu" else "cpu"
                    kwargs["generator"] = torch.Generator(gen_device).manual_seed(req.seed)

                print(
                    f"🎨 [app_image_hidream] Iniciando generación {width}x{height} "
                    f"({steps} steps, cfg={cfg})...",
                    flush=True,
                )
                result = pipeline(**kwargs)
                return result.images

            t_start = time.time()
            images = await asyncio.to_thread(_run_inference)
            gen_time = time.time() - t_start

            data_items: List[ImageObject] = []
            for img in images:
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                b64_str = base64.b64encode(buf.getvalue()).decode("utf-8")
                data_items.append(ImageObject(b64_json=b64_str, revised_prompt=prompt))

            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            print(
                f"🎉 [app_image_hidream] Generada(s) {len(images)} imagen(es) "
                f"{width}x{height} ({steps} steps) en {gen_time:.1f}s",
                flush=True,
            )

            return ImageGenerationResponse(
                created=int(time.time()),
                data=data_items,
                model=req.model or MODEL_DISPLAY_ID,
            )
        except Exception as exc:
            print(f"❌ [app_image_hidream] Error en inferencia: {exc}", file=sys.stderr, flush=True)
            raise HTTPException(status_code=500, detail=f"Error en HiDream-I1: {exc}")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
