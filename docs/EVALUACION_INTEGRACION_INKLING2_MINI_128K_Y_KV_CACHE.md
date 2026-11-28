# Evaluación e Integración de Inkling-2-Mini (128K) y Optimización Transversal de KV Cache

> **Fecha:** 2026-11-28  
> **Commits de referencia:** `e522489` (motores `Inkling-2-Mini`, `Olala` modular y evaluador RAM), `042165d` (KV Cache Prefix Hit Opción B + auto-detección `:18300`)  
> **Estándar:** Leyes Universales 1–5 (ASD-STE100) y Marco Ético Adaptativo (MEA v2.1)

---

## 1. Resumen Ejecutivo

Se actualizó el motor `llamAmpere` al tag **`v0.7.5.1`** (`3bebebfc4`) con soporte nativo para la arquitectura **`inkling2_loop`** (*Looped MoE Transformer*) y cuantización rotatoria **`sjkvarn4`**.  
En paralelo, las pruebas de campo con consultas jurídicas multi-herramienta en LanceDB permitieron identificar y corregir dos cuellos de botella estructurales del Gateway con impacto directo en **todos los modelos actuales y futuros**:

1. **Invalidación del KV Cache en cada subturno de tool-calling** (re-prefill redundante desde el token `10,052`).
2. **Bloqueo por timeouts del Evaluador CRAG (`:18300`)** cuando opera en CPU/RAM o cuando el servicio se apaga manualmente.

**Resultado neto medido en la misma consulta jurídica compleja (10 llamadas RAG + síntesis de ~1,688 tokens a ~51K de contexto):**
* Tiempo total: **`6m 35s` → `1m 48s`** (**3.7× más rápido**).
* KV Cache Hit (`f_keep`): **`20%–45%` → `96.2%–98.7%`** (**`326,656` tokens cacheados**, `85.7%`).
* Prefill del turno final (~51K tokens): **`33.04 s` → `4.05 s`** (**8.2× más rápido**).
* Calidad de respuesta: **5 fuentes oficiales integradas** (Creus § 6 y § 7 vía `leer_documento_completo`, Donna, Código Penal arts. 79/80, Zaffaroni Parte III y Fundamentos del CCyC), cero alucinaciones.

---

## 2. Arquitectura del Modelo y Entorno Compilado

### 2.1 `Inkling-2-Mini-UD-Q4_K_M.gguf` (`inkling2_loop`)
* **Parámetros:** ~26.4B totales / ~3.4B activos por pasada (~5.4B efectivos por el bucle).
* **Bucle recurrente fijo en GGUF (`src/models/inkling2-loop.cpp`):**
  * `24` capas físicas (`6` entrada + `12` núcleo `[6..18)` recorridas **`3×`** + `6` salida) = **`48` capas efectivas**.
  * Multiplicador no lineal de profundidad de razonamiento en el espacio en VRAM de solo 24 capas.
  * `40` capas de atención local SWA (`1,024` tokens) + `8` capas de atención global (`128K`).
* **Razonamiento encapsulado:** `--reasoning-format deepseek` aísla `<think>...</think>` en `reasoning_content` (mostrado colapsado como *"Pensando"* en Open WebUI sin contaminar la respuesta final).

### 2.2 Compilación `llamAmpere v0.7.5.1` (RTX 3090 / SM86 + Ryzen)
* **Respaldo de rollback instantáneo:** `build-sm86` previo renombrado a `build-back` (commit anterior `v0.6.1.1` registrado).
* **Flags de compilación:**
  * GPU Ampere: `-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=86 -DGGML_CUDA_FA=ON -DGGML_CUDA_GRAPHS=ON -DGGML_CUDA_COMPRESSION_MODE=size`
  * Cuantizaciones KV Cache: `-DGGML_CUDA_FA_QUANTS="q4_0-q4_0;q8_0-q8_0;f16-f16;bf16-bf16;f16-q8_0;q8_0-f16;bf16-q8_0;q8_0-bf16"` + soporte nativo `sjkvarn4` / `turboquant`.
  * CPU SIMD: `-DGGML_CPU=ON -DGGML_NATIVE=ON -DGGML_CPU_REPACK=ON`.
* **Nota de compilación:** El código fuente con `LLM_ARCH_INKLING2_LOOP` reside en el tag **`v0.7.5.1`** (`3bebebfc4`), no en el HEAD de `main`.

### 2.3 Mapa de VRAM y Velocidad Medida (RTX 3090 — 24 GB)

| Componente | Configuración | VRAM medida | Velocidad medida |
| :--- | :--- | :---: | :--- |
| `vllm-llama.service` | `Inkling-2-Mini-UD-Q4_K_M`, `128K`, `K=sjkvarn4 / V=sjkvarn4`, 100% GPU | **`17,774 MiB`** (`17.36 GiB`) | Prefill: **`1,520–1,740 tok/s`** · Decode: **`71.6–85.9 tok/s`** |
| `rwkv-embeddings.service` | `EmbeddingRWKV-0.4B` en GPU | **`2,530 MiB`** | Búsqueda RAG: **`205–270 ms`** |
| `vllm-evaluator.service` | Configurado en GPU (`EVALUATOR_GPU_LAYERS=99`), actualmente apagado | **`0 MiB`** *(inactivo)* | Omitido automáticamente por el Gateway (`0 ms`) |
| Escritorio / IDE / Navegadores | Sesión local | **`~1,731 MiB`** | — |
| **Total GPU** | **Suite completa activa** | **`22,035 / 24,576 MiB`** | **Margen libre: `2,090 MiB` (~2.04 GB)** |

---

## 3. Decisiones Arquitectónicas y Fundamentos

### Decisión 1: Preservación del KV Cache mediante Hora Congelada por Turno de Usuario (Opción B)
* **Causa raíz detectada:** `get_current_time_str()` inyectaba `%H:%M:%S` dentro del `system prompt` en cada subturno de tool-calling. Como Open WebUI reenvía el `system prompt` original en cada ronda, el reloj cambiaba en cada llamada e invalidaba el **100% del KV Cache desde el token `10,052`** (~211 s de prefill redundante).
* **Alternativas descartadas:**
  * *Eliminar la hora por completo:* efectivo para caché, pero se perdía precisión horaria para consultas temporales reales.
  * *Congelar la hora dentro del `system prompt`:* resolvía subturnos de herramientas, pero al iniciar el siguiente turno del usuario invalidaba los ~10K tokens iniciales (`tools + system`).
* **Decisión adoptada (`gateway/core/alignment_engine.py` y `gateway2/core/alignment_engine.py`):**
  1. `system prompt`: mantiene únicamente la **fecha del día** (`invariante` todo el día → ~10K tokens de `tools + system` siempre cacheados).
  2. Encabezado del turno activo del usuario: `[CONSULTA ACTUAL DEL USUARIO | HH:MM:SS]:` respaldado por caché LRU en memoria (`get_frozen_turn_time_str`, 256 entradas) indexado por huella del turno del usuario.
  3. Durante todos los subturnos de herramientas de ese mismo turno, la hora permanece congelada (**KV Cache Hit `96.2%–98.7%`**); al llegar un nuevo mensaje del usuario, se actualiza automáticamente.
  4. **Impacto transversal:** al vivir en el Gateway, esta optimización beneficia automáticamente a **todos los modelos locales presentes y futuros** que utilicen `llama-server`.

### Decisión 2: Auto-detección Dinámica del Evaluador (`:18300`) y Retorno a Modo GPU
* **Evidencia medida:** En CPU Ryzen (`6` núcleos físicos), el evaluador (`qwen2.5-coder-3b`) recibía `20,000` caracteres (`6,215` tokens) y tardaba **`71–74 s`** por evaluación, generando `5/5` timeouts incluso con `EVALUATOR_TIMEOUT=45.0` (**225 s perdidos**). Pese a esos 5 timeouts, `Inkling-2-Mini` entregó respuestas de máxima precisión por sí solo.
* **Decisión adoptada (`rag/evaluator.py`, `gateway/core/tool_governor.py`, `gateway2/core/tool_governor.py`):**
  1. Restaurar `.env` del evaluador a modo GPU (`EVALUATOR_GPU_LAYERS=99`, `EVALUATOR_THREADS=8`, `EVALUATOR_TIMEOUT=10.0`) para cuando se utilicen modelos principales con mayor margen de VRAM.
  2. Incorporar `is_evaluator_available()` con caché TTL de `10 s` y timeout de `0.35 s` sobre `/health`.
  3. **Comportamiento operativo:** `WHEN` `vllm-evaluator.service` está apagado `THEN` el Gateway lo omite del flujo con `0 ms` de latencia y sin fallback heurístico; `WHEN` el servicio vuelve a encenderse `THEN` se reincorpora automáticamente en ≤10 s sin reiniciar `vllm-gateway.service`.

### Decisión 3: Preservar la Autonomía de Exploración del LLM (No Recortar Llamadas a Herramientas)
* **Análisis:** En la corrida final el modelo ejecutó 10 llamadas a herramientas. Se evaluó reducir el límite para acelerar aún más, pero se **descartó por principio epistémico y técnico**:
  1. Antes de ejecutar una búsqueda adicional, el modelo no puede saber a priori si existe una fuente más precisa. En la prueba verificada, fue en la **llamada #8** cuando invocó `leer_documento_completo` sobre `§ 7. Protección de la vida humana` (Creus) y en las rondas finales cuando incorporó el matiz de los *Fundamentos del CCyC*.
  2. Con el KV Cache operando al `98.5%`, cada ronda adicional cuesta solo **~3–4 s** de prefill — un precio muy bajo a cambio de exhaustividad y autonomía.
  3. Los *circuit breakers* existentes (`50,000` tokens y corte de bucles idénticos) siguen protegiendo contra loops reales.

### Decisión 4: Cuantización Simétrica `sjkvarn4 / sjkvarn4`
* **Fundamento:** A diferencia de `q4_0` lineal (donde los *outliers* en `K` amplifican el error tras `softmax` de forma análoga a la primera etapa en la fórmula de ruido de Friis), `sjkvarn4` aplica rotación previa a 4 bits y conserva la cola reciente en zona caliente (*hot window*) antes de sellar el cuerpo frío.
* **Beneficio:** Fidelidad práctica equivalente a `q8_0` tanto en `K` como en `V` con ~33% menos VRAM que la asimétrica clásica `K=q8_0 / V=q4_0`, habilitando **128K completos en solo ~1.1 GB extra** sobre los pesos.

### Decisión 5: Lección Operativa `gateway/` vs. `gateway2/`
* **Hallazgo:** `app_gateway.py` despacha a **`gateway/`** cuando `GATEWAY_DISPATCHER_MODE=direct` y a **`gateway2/`** únicamente cuando `GATEWAY_DISPATCHER_MODE=pre_rag`.
* **Regla operativa:** Toda optimización transversal (KV Cache, gobernanza de herramientas, seguridad, alineación) debe aplicarse y probarse en **ambos árboles** (`gateway/` y `gateway2/`) o en módulos compartidos (`rag/`).

---

## 4. Evolución Verificada en Pruebas de Campo

Consulta de referencia: *"¿Cuál es el bien jurídico que, según la doctrina, se protege con más fuerza en el ordenamiento jurídico argentino?"*

| Métrica | Prueba 1 (Evaluador RAM 20s + sin fix KV) | Prueba 2 (Evaluador RAM 45s + fix solo `gateway2/`) | **Prueba 3 (Producción final: Opción B en `gateway/` + auto-detect `:18300`)** |
| :--- | :---: | :---: | :---: |
| **KV Cache Hit (`f_keep`)** | `20%–45%` (`pos_next=10,052`) | `20%–44%` (`pos_next=10,052`) | **`96.2%–98.7%`** (`10K → 46.7K`) |
| **Tokens cacheados acumulados** | `91,136` (`21%`) | `60,416` (`25%`) | **`326,656` (`85.7%`)** |
| **Prefill turno final (~51K)** | `33.04 s` (`49,576 tok`) | `27.62 s` (`42,093 tok`) | **`4.05 s`** (`4,698 tok` nuevos) |
| **Timeouts Evaluador** | `5/5` (`100 s`) | `5/5` (`225 s`) | **`0` (`0 ms`)** |
| **Tiempo total** | **~6m 35s (`395 s`)** | **~6m 40s (`400 s`)** | **~1m 48s (`108 s`)** |
| **Fuentes integradas** | 2 (Donna, Zaffaroni) | 3 (Creus, Donna, CSJN Arriola) | **5 (Creus §6/§7, Donna, CP arts. 79/80, Zaffaroni III, Fundamentos CCyC)** |

---

## 5. Runbook Operativo (Checklist 3 AM)

* **WHEN** necesites verificar que el KV Cache está reutilizando prefijo:
  * **THEN** inspecciona `journalctl -u vllm-llama.service -n 40 --no-pager | grep -E 'f_keep|pos_next|prompt eval time'`. En subturnos del mismo turno de usuario, `f_keep` debe mantenerse **`> 0.95`**.
* **WHEN** enciendas o apagues `vllm-evaluator.service`:
  * **THEN** no requiere reiniciar `vllm-gateway.service`. En ≤10 s aparecerá en `journalctl -u vllm-gateway.service`:
    `🔌 [RAG Evaluator] Estado en :18300 -> ACTIVO` o `INACTIVO`.
* **WHEN** necesites volver al binario `llamAmpere v0.6.1.1` anterior (rollback instantáneo):
  * **THEN** apunta el symlink `$LLAMA_DIR/build` hacia `$LLAMA_DIR/build-back` y reinicia `vllm-llama.service`.
* **WHEN** desees acelerar la generación de `Inkling-2-Mini` de `~75–86 tok/s` a `~140–185 tok/s`:
  * **THEN** descarga `Inkling-2-Mini-ATX-Drafter-Q8_0.gguf` (~500 MB) en `$LLAMA_DIR/models/`; `llama-srv.sh` lo detectará y activará automáticamente con `-md`.
