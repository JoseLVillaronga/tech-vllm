#!/usr/bin/env bash
# ==============================================================================
# Lanzador Dinámico de llama-server para vLLM Suite
# Cumple con el 5to Invariante MEA (Anti-Hardcoded Paths y Multi-Usuario)
# ==============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 1. Cargar variables desde .env si existe
if [ -f "${PROJECT_DIR}/.env" ]; then
    set -a
    source "${PROJECT_DIR}/.env"
    set +a
fi

# 2. Resolución dinámica del usuario y home real
# Si se ejecuta como root (systemd), localiza el dueño del proyecto (ej: jose)
TARGET_USER="${USER_SYSTEMD:-${SUDO_USER:-$(stat -c '%U' "${PROJECT_DIR}" 2>/dev/null || echo "jose")}}"
if [ "${TARGET_USER}" = "root" ]; then
    TARGET_USER="$(stat -c '%U' "${PROJECT_DIR}" 2>/dev/null || echo "jose")"
fi
USER_HOME=$(eval echo "~${TARGET_USER}")

# 3. Resolver directorio base de llama.cpp evitando rutas /root
if [ -z "${LLAMA_DIR}" ]; then
    RESOLVED_LLAMA_DIR="${USER_HOME}/llama.cpp"
else
    RESOLVED_LLAMA_DIR="${LLAMA_DIR/\$HOME/$USER_HOME}"
    RESOLVED_LLAMA_DIR="${RESOLVED_LLAMA_DIR/#\/root/$USER_HOME}"
fi

# 4. Resolver ruta del modelo GGUF
RAW_MODEL="${LLAMA_MODEL:-${RESOLVED_LLAMA_DIR}/models/Qwen3.6-35B-A3B-Q4_K_M.gguf}"
# Reemplazar variables $LLAMA_DIR o $HOME si venían como texto literal en .env
MODEL_PATH="${RAW_MODEL/\$LLAMA_DIR/$RESOLVED_LLAMA_DIR}"
MODEL_PATH="${MODEL_PATH/\$HOME/$USER_HOME}"

# Si se pasó un nombre simple o ruta que comienza con /root
if [[ "${MODEL_PATH}" == /root* || "${MODEL_PATH}" != /* ]]; then
    MODEL_PATH="${RESOLVED_LLAMA_DIR}/models/$(basename "${MODEL_PATH}")"
fi
if [ ! -f "${MODEL_PATH}" ] && [ -f "${USER_HOME}/llama.cpp/models/$(basename "${MODEL_PATH}")" ]; then
    MODEL_PATH="${USER_HOME}/llama.cpp/models/$(basename "${MODEL_PATH}")"
fi

if [ ! -f "${MODEL_PATH}" ]; then
    echo "❌ Error: No se encontró el archivo del modelo en ${MODEL_PATH}" >&2
    exit 1
fi

# Detección inteligente de Arquitectura / Familia del Modelo
MODEL_LOWER="$(basename "${MODEL_PATH}" | tr '[:upper:]' '[:lower:]')"
IS_FLINT=false
IS_INKLING=false
IS_OLALA=false
IS_QWEN4=false
if [[ "${MODEL_LOWER}" == *flint* ]]; then
    IS_FLINT=true
elif [[ "${MODEL_LOWER}" == *inkling* ]]; then
    IS_INKLING=true
elif [[ "${MODEL_LOWER}" == *olala* ]]; then
    IS_OLALA=true
elif [[ "${MODEL_LOWER}" == *qwen4* ]]; then
    IS_QWEN4=true
fi

# Selección dinámica del binario llama-server (Conmutación automática por familia)
LLAMA_BIN="${RESOLVED_LLAMA_DIR}/build/bin/llama-server"
if [ "${IS_FLINT}" = "true" ]; then
    # Flint requiere soporte PR #30928 (upstream llama.cpp o runtime compilado compatible)
    if [ -f "${USER_HOME}/llama.cpp/build/bin/llama-server" ]; then
        LLAMA_BIN="${USER_HOME}/llama.cpp/build/bin/llama-server"
    elif [ -f "${USER_HOME}/.lmstudio/extensions/backends/llama.cpp-linux-x86_64-nvidia-cuda12-avx2-2.67.0/llama-server" ]; then
        LLAMA_BIN="${USER_HOME}/.lmstudio/extensions/backends/llama.cpp-linux-x86_64-nvidia-cuda12-avx2-2.67.0/llama-server"
    fi
elif [ "${IS_OLALA}" = "true" ]; then
    # Olala utiliza su fork específico si está disponible en llama.cpp-olala
    if [ -f "${USER_HOME}/llama.cpp-olala/build/bin/llama-server" ]; then
        LLAMA_BIN="${USER_HOME}/llama.cpp-olala/build/bin/llama-server"
    fi
fi

# Validar existencia del binario llama-server
if [ ! -f "${LLAMA_BIN}" ]; then
    echo "❌ Error: No se encontró llama-server en ${LLAMA_BIN}" >&2
    exit 1
fi

# 5. Parámetros de Inferencia con Fallbacks Deterministas
PORT="${LLAMA_PORT:-${GEMMA_BACKEND_PORT:-18100}}"
MODEL_ID="${LLAMA_MODEL_ID:-CorpAI-Gen}"
ALIAS="${LLAMA_ALIAS:-${MODEL_ID}}"
if [ -n "${MODEL_ID}" ] && [ "${MODEL_ID}" != "${ALIAS}" ]; then
    FULL_ALIAS="${MODEL_ID},${ALIAS}"
else
    FULL_ALIAS="${ALIAS}"
fi
CTX_SIZE="${LLAMA_CTX_SIZE:-131072}"
BATCH_SIZE="${LLAMA_BATCH_SIZE:-4096}"
UBATCH_SIZE="${LLAMA_UBATCH_SIZE:-1024}"
GPU_LAYERS="${LLAMA_GPU_LAYERS:-256}"
REASONING="${LLAMA_REASONING:-off}"
THREADS="${LLAMA_THREADS:-8}"
LOAD_MODE="${LLAMA_LOAD_MODE:-mlock}"
AUTH_KEY="${API_KEY:-}"
PARALLEL="${LLAMA_PARALLEL:-2}"
SLOT_SAVE_PATH="${LLAMA_SLOT_SAVE_PATH:-${PROJECT_DIR}/scratch/slots}"
mkdir -p "${SLOT_SAVE_PATH}"

# 5.1 Parámetro Opcional Multimodal Projector (Visión Condicional en GPU)
RAW_MMPROJ="${LLAMA_MMPROJ:-${LLAMA_MMPROJ_PATH:-}}"
if [ "${IS_FLINT}" = "true" ]; then
    RAW_MMPROJ=""
fi
MMPROJ_ARGS=()
if [ -n "${RAW_MMPROJ}" ]; then
    # Reemplazar variables $LLAMA_DIR o $HOME si venían como texto literal en .env
    MMPROJ_PATH="${RAW_MMPROJ/\$LLAMA_DIR/$RESOLVED_LLAMA_DIR}"
    MMPROJ_PATH="${MMPROJ_PATH/\$HOME/$USER_HOME}"

    # Si se pasó un nombre simple o ruta que comienza con /root
    if [[ "${MMPROJ_PATH}" == /root* || "${MMPROJ_PATH}" != /* ]]; then
        MMPROJ_PATH="${RESOLVED_LLAMA_DIR}/models/$(basename "${MMPROJ_PATH}")"
    fi
    if [ ! -f "${MMPROJ_PATH}" ] && [ -f "${USER_HOME}/llama.cpp/models/$(basename "${MMPROJ_PATH}")" ]; then
        MMPROJ_PATH="${USER_HOME}/llama.cpp/models/$(basename "${MMPROJ_PATH}")"
    fi

    if [ -f "${MMPROJ_PATH}" ]; then
        MMPROJ_DESC="${MMPROJ_PATH}"
        MMPROJ_ARGS=(--mmproj "${MMPROJ_PATH}")
    else
        echo "⚠️ Advertencia: Archivo mmproj no encontrado en ${MMPROJ_PATH}. Continuando en modo Solo Texto." >&2
        MMPROJ_DESC="Desactivado (Archivo no encontrado)"
    fi
elif [ "${IS_FLINT}" = "true" ]; then
    MMPROJ_DESC="Desactivado (Flint opera en modo Solo Texto)"
else
    MMPROJ_DESC="Desactivado (Solo Texto)"
fi

# 5.2 Parámetros Condicionales por Arquitectura (MoE vs Denso)
IS_MOE="${LLAMA_IS_MOE:-false}"
if [ "${IS_FLINT}" = "true" ] || [ "${IS_INKLING}" = "true" ] || [ "${IS_OLALA}" = "true" ] || [ "${IS_QWEN4}" = "true" ]; then
    IS_MOE="true"
fi
MOE_ARGS=()
if [ "${IS_MOE}" = "true" ]; then
    ARCH_TYPE="MoE (Mixture of Experts)"
    N_CPU_MOE="${LLAMA_N_CPU_MOE:-0}"
    if [ "${N_CPU_MOE}" -gt 0 ] 2>/dev/null; then
        MOE_ARGS=(--n-cpu-moe "${N_CPU_MOE}")
        MOE_DESC="${N_CPU_MOE} capas de expertos en CPU"
    else
        MOE_DESC="100% en GPU (--n-cpu-moe 0)"
    fi
else
    ARCH_TYPE="Denso (Dense Transformer)"
    MOE_DESC="No aplica (desactivado)"
fi

# 5.2.0 Override de Tensores a RAM/CPU (ej. engramas/PLE de Qwen4: per_layer_token_embd.weight=CPU)
OVERRIDE_TENSOR_ARGS=()
RAW_OVERRIDE_TENSOR="${LLAMA_OVERRIDE_TENSOR:-}"
if [ -z "${RAW_OVERRIDE_TENSOR}" ] && [ "${IS_QWEN4}" = "true" ]; then
    RAW_OVERRIDE_TENSOR="per_layer_token_embd.weight=CPU"
fi
if [ -n "${RAW_OVERRIDE_TENSOR}" ] && [ "${RAW_OVERRIDE_TENSOR}" != "off" ] && [ "${RAW_OVERRIDE_TENSOR}" != "none" ]; then
    OVERRIDE_TENSOR_ARGS=(-ot "${RAW_OVERRIDE_TENSOR}")
    OVERRIDE_TENSOR_DESC="-ot ${RAW_OVERRIDE_TENSOR}"
else
    OVERRIDE_TENSOR_DESC="Ninguno (ubicación por defecto)"
fi

# 5.2.1 Soporte de Drafter Especulativo Opcional (ej. Inkling-2-Mini-ATX-Drafter-Q8_0.gguf)
DRAFTER_ARGS=()
RAW_DRAFTER="${LLAMA_DRAFTER:-}"
if [ -z "${RAW_DRAFTER}" ] && [ "${IS_INKLING}" = "true" ]; then
    CAND_DRAFTER="$(dirname "${MODEL_PATH}")/Inkling-2-Mini-ATX-Drafter-Q8_0.gguf"
    if [ -f "${CAND_DRAFTER}" ]; then
        RAW_DRAFTER="${CAND_DRAFTER}"
    fi
fi
if [ -n "${RAW_DRAFTER}" ]; then
    DRAFTER_PATH="${RAW_DRAFTER/\$LLAMA_DIR/$RESOLVED_LLAMA_DIR}"
    DRAFTER_PATH="${DRAFTER_PATH/\$HOME/$USER_HOME}"
    if [ -f "${DRAFTER_PATH}" ]; then
        DRAFTER_ARGS=(-md "${DRAFTER_PATH}")
    fi
fi

# 5.3 Cuantización de KV Cache (Optimización de VRAM para grandes contextos)
CACHE_K="${LLAMA_CACHE_TYPE_K:-}"
CACHE_V="${LLAMA_CACHE_TYPE_V:-}"
CACHE_ARGS=()
if [ -n "${CACHE_K}" ] && [ "${CACHE_K}" != "f16" ]; then
    CACHE_ARGS+=(--cache-type-k "${CACHE_K}")
fi
if [ -n "${CACHE_V}" ] && [ "${CACHE_V}" != "f16" ]; then
    CACHE_ARGS+=(--cache-type-v "${CACHE_V}")
fi
if [[ "${CACHE_K}" == sjkvarn* || "${CACHE_V}" == sjkvarn* ]]; then
    CACHE_ARGS+=(--sjkvarn-body-type "${LLAMA_SJKVARN_BODY_TYPE:-auto}")
fi
KV_CACHE_DESC="K=${CACHE_K:-f16} / V=${CACHE_V:-f16}"

# 5.4 Control de Razonamiento (Thinking) y Preservación de Trazas
REASONING_ARGS=()
if "${LLAMA_BIN}" --help 2>&1 | grep -q -- "--reasoning "; then
    REASONING_ARGS=(--reasoning "${REASONING}")
    if [ "${REASONING}" = "off" ] || [ "${REASONING}" = "false" ] || [ "${REASONING}" = "0" ]; then
        REASONING_ARGS+=(--no-reasoning-preserve)
        REASONING_DESC="${REASONING} (trazas desactivadas: --no-reasoning-preserve)"
    elif [ "${REASONING}" = "on" ] || [ "${REASONING}" = "true" ] || [ "${REASONING}" = "1" ]; then
        REASONING_ARGS+=(--reasoning-preserve)
        REASONING_DESC="${REASONING} (trazas preservadas: --reasoning-preserve)"
    else
        REASONING_DESC="${REASONING}"
    fi
else
    REASONING_DESC="No soportado en binario (omitido)"
fi

if "${LLAMA_BIN}" --help 2>&1 | grep -q -- "--reasoning-format"; then
    REASONING_ARGS+=(--reasoning-format "deepseek")
    REASONING_DESC="${REASONING_DESC} [formato: deepseek]"
fi

# 5.4.1 Modo de Bloqueo de Memoria (mlock)
LOAD_MODE_ARGS=()
if "${LLAMA_BIN}" --help 2>&1 | grep -q -- "--load-mode"; then
    LOAD_MODE_ARGS=(--load-mode "${LOAD_MODE}")
    LOAD_MODE_DESC="--load-mode ${LOAD_MODE}"
elif [ "${LOAD_MODE}" = "mlock" ] && "${LLAMA_BIN}" --help 2>&1 | grep -q -- "--mlock"; then
    LOAD_MODE_ARGS=(--mlock)
    LOAD_MODE_DESC="--mlock"
else
    LOAD_MODE_DESC="Por defecto del sistema"
fi

# 5.5 Chat Template Jinja Opcional (Tool Calling Nativo)
CHAT_TEMPLATE_ARGS=()
CHAT_TEMPLATE_PATH="${LLAMA_CHAT_TEMPLATE:-}"
if [ -z "${CHAT_TEMPLATE_PATH}" ] && [[ "${MODEL_PATH}" =~ [Mm]istral ]]; then
    MISTRAL_DEFAULT_TEMPLATE="${RESOLVED_LLAMA_DIR}/models/templates/Mistral-Small-3.2-24B-Instruct-2506.jinja"
    if [ -f "${MISTRAL_DEFAULT_TEMPLATE}" ]; then
        CHAT_TEMPLATE_PATH="${MISTRAL_DEFAULT_TEMPLATE}"
    fi
fi

if [ -n "${CHAT_TEMPLATE_PATH}" ]; then
    CHAT_TEMPLATE_PATH="${CHAT_TEMPLATE_PATH/\$LLAMA_DIR/$RESOLVED_LLAMA_DIR}"
    CHAT_TEMPLATE_PATH="${CHAT_TEMPLATE_PATH/\$HOME/$USER_HOME}"
    if [ -f "${CHAT_TEMPLATE_PATH}" ]; then
        CHAT_TEMPLATE_ARGS=(--jinja --chat-template-file "${CHAT_TEMPLATE_PATH}")
        CHAT_TEMPLATE_DESC="${CHAT_TEMPLATE_PATH} (--jinja)"
    else
        CHAT_TEMPLATE_DESC="No encontrado en ${CHAT_TEMPLATE_PATH} (Predeterminado GGUF)"
    fi
else
    CHAT_TEMPLATE_DESC="Predeterminado GGUF (Sin template externo)"
fi

echo "============================================================"
echo "🦙 Iniciando llama-server para vLLM Suite"
echo "============================================================"
echo "👤 Usuario Ejecutor: $(whoami) (Directorio Base: ${USER_HOME})"
echo "📍 Binario:          ${LLAMA_BIN}"
echo "📦 Modelo:           ${MODEL_PATH}"
echo "🆔 Model ID:         ${MODEL_ID}"
echo "🏷️ Alias:            ${ALIAS}"
echo "🏗️ Arquitectura:     ${ARCH_TYPE} (MoE: ${MOE_DESC})"
echo "💾 KV Cache:         ${KV_CACHE_DESC}"
echo "👁️ Proyector Visión:  ${MMPROJ_DESC}"
echo "📋 Chat Template:    ${CHAT_TEMPLATE_DESC}"
echo "🔌 Puerto Backend:   ${PORT}"
echo "🧠 Contexto Máximo:  ${CTX_SIZE} tokens"
echo "⚡ Batch Lógico:     ${BATCH_SIZE}"
echo "🚀 Micro-Batch (uB): ${UBATCH_SIZE}"
echo "🎮 GPU Layers:       ${GPU_LAYERS}"
echo "💭 Razonamiento:     ${REASONING_DESC}"
echo "🔒 Modo de Carga:    ${LOAD_MODE_DESC}"
echo "🧩 Override Tensor:  ${OVERRIDE_TENSOR_DESC}"
echo "🧵 Hilos CPU:        ${THREADS}"
echo "👥 Slots Paralelos:  ${PARALLEL}"
echo "💾 Ruta Slots KV:    ${SLOT_SAVE_PATH}"
echo "============================================================"

# 5.6 Warmup Asíncrono de KV-Cache y Kernels CUDA (Cero delay de inferencia para el usuario)
(
    READY=0
    for i in {1..60}; do
        sleep 1
        if curl -s -f "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
            READY=1
            break
        fi
    done

    if [ "${READY}" -eq 1 ]; then
        echo "🔥 [llama-srv] Backend activo en puerto ${PORT}. Ejecutando warmup asíncrono de KV-Cache..."
        AUTH_HEADER=()
        if [ -n "${AUTH_KEY}" ]; then
            AUTH_HEADER=(-H "Authorization: Bearer ${AUTH_KEY}")
        fi

        WARMUP_PAYLOAD='{
            "messages": [
                {"role": "system", "content": "🏛️ [DIRECTIVAS FUNDAMENTALES Y DEBER DE VERACIDAD (INVARIANTES NO NEGOCIABLES)]\n1. PROHIBICIÓN ABSOLUTA DE ENLACES SIMULADOS O FICTICIOS.\n2. FIDELIDAD DOCUMENTAL Y EXHAUSTIVIDAD.\n3. RIGOR TÉCNICO Y HONESTIDAD.\nSistema de Inferencia vLLM Suite inicializado. Invariantes MEA operativos."},
                {"role": "user", "content": "warmup"}
            ],
            "max_tokens": 1,
            "temperature": 0.0
        }'

        curl -s -X POST "http://127.0.0.1:${PORT}/v1/chat/completions" \
             "${AUTH_HEADER[@]}" \
             -H "Content-Type: application/json" \
             -d "${WARMUP_PAYLOAD}" >/dev/null 2>&1
        echo "✅ [llama-srv] Warmup completado con éxito: Kernels CUDA y KV-cache precalentados."
    else
        echo "⚠️ [llama-srv] Timeout esperando disponibilidad para warmup en puerto ${PORT}."
    fi
) &

# Reemplazar la shell por el proceso llama-server para gestión nativa en systemd
exec "${LLAMA_BIN}" \
  --model "${MODEL_PATH}" \
  --alias "${FULL_ALIAS}" \
  "${MMPROJ_ARGS[@]}" \
  "${DRAFTER_ARGS[@]}" \
  "${MOE_ARGS[@]}" \
  "${OVERRIDE_TENSOR_ARGS[@]}" \
  "${CACHE_ARGS[@]}" \
  "${CHAT_TEMPLATE_ARGS[@]}" \
  --ctx-size "${CTX_SIZE}" \
  --parallel "${PARALLEL}" \
  --slot-save-path "${SLOT_SAVE_PATH}" \
  --batch-size "${BATCH_SIZE}" \
  --ubatch-size "${UBATCH_SIZE}" \
  --gpu-layers "${GPU_LAYERS}" \
  "${REASONING_ARGS[@]}" \
  --flash-attn on \
  --threads "${THREADS}" \
  "${LOAD_MODE_ARGS[@]}" \
  --port "${PORT}" \
  --api-key "${AUTH_KEY}" \
  -fit off
