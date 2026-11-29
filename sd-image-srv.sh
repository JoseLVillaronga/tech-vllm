#!/usr/bin/env bash
# ==============================================================================
# Lanzador Dinámico de sd-server para Microservicio de Difusión (RAM / GPU)
# Cumple con el 4to Invariante MEA (Anti-Hardcoded Paths y Portabilidad)
# Soporta ejecución en CPU (0 MB VRAM), GPU CUDA o Offload híbrido (RAM -> GPU),
# tanto para modelos monolíticos (-m) como split (--diffusion-model/--vae/--llm).
# ==============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 1. Resolución preliminar del usuario, home y SD_DIR para que $SD_DIR expanda al hacer source .env
TARGET_USER="${USER_SYSTEMD:-${SUDO_USER:-$(stat -c '%U' "${PROJECT_DIR}" 2>/dev/null || echo "jose")}}"
if [ "${TARGET_USER}" = "root" ]; then
    TARGET_USER="$(stat -c '%U' "${PROJECT_DIR}" 2>/dev/null || echo "jose")"
fi
USER_HOME=$(eval echo "~${TARGET_USER}")
export SD_DIR="${SD_DIR:-${USER_HOME}/stable-diffusion.cpp}"

# 2. Cargar variables desde .env si existe
if [ -f "${PROJECT_DIR}/.env" ]; then
    set -a
    source "${PROJECT_DIR}/.env"
    set +a
fi

# Re-resolver usuario si .env definió USER_SYSTEMD
if [ -n "${USER_SYSTEMD}" ] && [ "${USER_SYSTEMD}" != "root" ]; then
    TARGET_USER="${USER_SYSTEMD}"
    USER_HOME=$(eval echo "~${TARGET_USER}")
fi

# 3. Resolver directorio de stable-diffusion.cpp
if [[ -z "${SD_DIR}" || "${SD_DIR}" == /root* || "${SD_DIR}" == *"\$HOME"* ]]; then
    RESOLVED_SD_DIR="${USER_HOME}/stable-diffusion.cpp"
else
    RESOLVED_SD_DIR="${SD_DIR}"
fi
SD_BIN="${RESOLVED_SD_DIR}/build/bin/sd-server"

if [ ! -f "${SD_BIN}" ]; then
    echo "❌ [sd-image-srv] Binario no encontrado: ${SD_BIN}" >&2
    exit 1
fi

# Helper para expandir $SD_DIR y $HOME de forma portable
resolve_sd_path() {
    local raw="$1"
    local resolved="${raw/\$SD_DIR/$RESOLVED_SD_DIR}"
    resolved="${resolved/\$HOME/$USER_HOME}"
    if [[ "${resolved}" == /models/* ]]; then
        resolved="${RESOLVED_SD_DIR}${resolved}"
    elif [[ "${resolved}" == /root* || "${resolved}" != /* ]]; then
        resolved="${RESOLVED_SD_DIR}/models/$(basename "${resolved}")"
    fi
    echo "${resolved}"
}

# 4. Selección de dispositivo de cómputo: cpu (default) | gpu | offload
SD_DEVICE_RAW="${SD_DEVICE:-cpu}"
SD_DEVICE_NORM="${SD_DEVICE_RAW,,}"
DEVICE_ARGS=()

case "${SD_DEVICE_NORM}" in
    cpu|ram)
        export CUDA_VISIBLE_DEVICES=""
        DEVICE_LABEL="100% RAM / CPU (0 MB VRAM)"
        ;;
    gpu|cuda)
        unset CUDA_VISIBLE_DEVICES
        DEVICE_LABEL="GPU CUDA (VRAM)"
        ;;
    offload)
        unset CUDA_VISIBLE_DEVICES
        DEVICE_ARGS+=(--offload-to-cpu)
        DEVICE_LABEL="Híbrido Offload (Pesos en RAM -> Cómputo en GPU CUDA)"
        ;;
    *)
        echo "❌ [sd-image-srv] Valor inválido en SD_DEVICE='${SD_DEVICE_RAW}'. Use: cpu | gpu | offload" >&2
        exit 1
        ;;
esac

# 5. Resolución de modelo: Modo Split (--diffusion-model) o Monolítico (-m)
MODEL_ARGS=()
MODEL_SUMMARY=""
PRIMARY_MODEL_PATH=""

if [ -n "${SD_DIFFUSION_MODEL}" ]; then
    DIFFUSION_PATH="$(resolve_sd_path "${SD_DIFFUSION_MODEL}")"
    if [ ! -f "${DIFFUSION_PATH}" ]; then
        echo "❌ [sd-image-srv] Modelo de difusión no encontrado: ${DIFFUSION_PATH}" >&2
        exit 1
    fi
    PRIMARY_MODEL_PATH="${DIFFUSION_PATH}"
    MODEL_ARGS+=(--diffusion-model "${DIFFUSION_PATH}")
    MODEL_SUMMARY="Split: ${DIFFUSION_PATH}"

    if [ -n "${SD_VAE}" ]; then
        VAE_PATH="$(resolve_sd_path "${SD_VAE}")"
        if [ ! -f "${VAE_PATH}" ]; then
            echo "❌ [sd-image-srv] Archivo VAE no encontrado: ${VAE_PATH}" >&2
            exit 1
        fi
        MODEL_ARGS+=(--vae "${VAE_PATH}")
    fi

    if [ -n "${SD_LLM}" ]; then
        LLM_PATH="$(resolve_sd_path "${SD_LLM}")"
        if [ ! -f "${LLM_PATH}" ]; then
            echo "❌ [sd-image-srv] Archivo LLM/Text Encoder no encontrado: ${LLM_PATH}" >&2
            exit 1
        fi
        MODEL_ARGS+=(--llm "${LLM_PATH}")
    fi
else
    RAW_MODEL="${SD_MODEL:-${RESOLVED_SD_DIR}/models/sd_xl_turbo_1.0.q8_0.gguf}"
    MODEL_PATH="$(resolve_sd_path "${RAW_MODEL}")"
    if [ ! -f "${MODEL_PATH}" ]; then
        echo "❌ [sd-image-srv] Archivo de modelo no encontrado: ${MODEL_PATH}" >&2
        exit 1
    fi
    PRIMARY_MODEL_PATH="${MODEL_PATH}"
    MODEL_ARGS+=(-m "${MODEL_PATH}")
    MODEL_SUMMARY="Monolítico: ${MODEL_PATH}"
fi

# 5b. Despacho condicional: HiDream-I1 GGUF -> Motor Diffusers (app_image_hidream.py)
PRIMARY_MODEL_LOWER="${PRIMARY_MODEL_PATH,,}"
if [[ "${PRIMARY_MODEL_LOWER}" == *"hidream-i1"* || "${PRIMARY_MODEL_LOWER}" == *"hidream_i1"* ]]; then
    VENV_PYTHON="${PROJECT_DIR}/venv/bin/python"
    HIDREAM_APP="${PROJECT_DIR}/app_image_hidream.py"
    if [ ! -f "${VENV_PYTHON}" ] || [ ! -f "${HIDREAM_APP}" ]; then
        echo "❌ [sd-image-srv] Faltan venv/bin/python o app_image_hidream.py para HiDream-I1" >&2
        exit 1
    fi
    export HIDREAM_GGUF_PATH="${PRIMARY_MODEL_PATH}"
    export SD_DEVICE="${SD_DEVICE_NORM}"
    echo "============================================================"
    echo "🔀 [sd-image-srv] Detectado HiDream-I1 GGUF -> Motor Diffusers"
    echo "============================================================"
    exec "${VENV_PYTHON}" "${HIDREAM_APP}"
fi

# 6. Parámetros de inferencia
PORT="${IMAGE_BACKEND_PORT:-18004}"
THREADS="${SD_THREADS:-8}"
STEPS="${SD_STEPS:-1}"
CFG_SCALE="${SD_CFG_SCALE:-1.0}"
SAMPLING_METHOD="${SD_SAMPLING_METHOD:-euler_a}"
EXTRA_ARGS=()

if [[ "${SD_DIFFUSION_FA,,}" == "true" || "${SD_DIFFUSION_FA}" == "1" ]]; then
    EXTRA_ARGS+=(--diffusion-fa)
fi

if [ -n "${SD_FLOW_SHIFT}" ]; then
    EXTRA_ARGS+=(--flow-shift "${SD_FLOW_SHIFT}")
fi

echo "============================================================"
echo "🎨 Iniciando Microservicio de Difusión (stable-diffusion.cpp)"
echo "============================================================"
echo "👤 Usuario Ejecutor: $(whoami) (Directorio Base: ${USER_HOME})"
echo "📍 Binario:          ${SD_BIN}"
echo "📦 Modelo:           ${MODEL_SUMMARY}"
[ -n "${VAE_PATH}" ] && echo "🧩 VAE:              ${VAE_PATH}"
[ -n "${LLM_PATH}" ] && echo "🧠 Text Encoder/LLM: ${LLM_PATH}"
echo "🔌 Puerto Backend:   ${PORT}"
echo "🧵 Hilos CPU:        ${THREADS}"
echo "🔢 Pasos (Steps):    ${STEPS}"
echo "🎛️ CFG Scale:        ${CFG_SCALE}"
echo "🎯 Método Muestreo:  ${SAMPLING_METHOD}"
echo "⚡ Dispositivo:      ${DEVICE_LABEL}"
[ ${#EXTRA_ARGS[@]} -gt 0 ] && echo "🛠️ Flags Extra:      ${EXTRA_ARGS[*]}"
echo "============================================================"

# Ejecutar sd-server reemplazando el proceso actual
exec "${SD_BIN}" \
  "${MODEL_ARGS[@]}" \
  --listen-ip 127.0.0.1 \
  --listen-port "${PORT}" \
  --threads "${THREADS}" \
  --steps "${STEPS}" \
  --cfg-scale "${CFG_SCALE}" \
  --sampling-method "${SAMPLING_METHOD}" \
  "${DEVICE_ARGS[@]}" \
  "${EXTRA_ARGS[@]}"
