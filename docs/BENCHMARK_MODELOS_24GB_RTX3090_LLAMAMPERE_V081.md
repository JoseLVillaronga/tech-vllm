# Benchmark Comparativo en RTX 3090 (24 GB) — `llamAmpere v0.8.1.2`

> **Fecha:** 2026-12-28  
> **Motor compilado:** `llamAmpere v0.8.1.2` (`commit fd96d1014`, SM86, CPU SIMD `-march=native` + `GGML_CPU_REPACK`, FlashAttention K-V quants completos; respaldo `v0.7.5.1` en `$LLAMA_DIR/build-back`)  
> **Hardware:** NVIDIA RTX 3090 (24 GB VRAM) + 64 GB RAM (Ryzen 6c/12t)  
> **Entorno de prueba:** Misma consulta jurídica multi-fuente en LanceDB (~4.7M tokens), `gateway/` con KV Cache Opción B (hora congelada por turno de usuario), `rwkv-embeddings` en GPU (`~2.5 GiB`) y `vllm-evaluator` apagado (auto-detectado `0 ms`).

---

## 1. Matriz Comparativa Consolidada (`128K` de contexto)

| Métrica | `Inkling-2-Mini` (`UD-Q4_K_M`) | `Muse-Glimmer-1.5-30B` (`UD-Q4_K_XL`) | `Qwen4-35B-A3B` (`UD-IQ3_S` + engramas RAM) |
| :--- | :---: | :---: | :---: |
| **Arquitectura** | `inkling2_loop` (MoE 26.4B/3.4B + loop `3×`, 48 capas efectivas) | `muse-glimmer` (30B, `head_dim=128`) | `qwen4exp` (MoE 35B/3B + 20B engramas + 2B MTP) |
| **KV Cache compatible** | **`sjkvarn4 / sjkvarn4`** *(40 SWA en `F16` puro + 8 globales)* | **`turbo4 / turbo4`** *(`sjkvarn4` no aplica: `head_dim=128`)* | **`sjkvarn4 / sjkvarn4`** |
| **VRAM total GPU (con embeddings)** | `22.0 / 24.0 GB` (`~2.0 GB` libres) | **`19.3 / 24.0 GB`** (**`~4.7 GB` libres**) | `22.1 / 24.0 GB` (`~2.0 GB` libres, `+25 GiB` RAM) |
| **Arranque `vllm-llama`** | `14 s` | **`4 s`** | `32 s` |
| **Prefill (~35K–54K ctx)** | **`1,357 – 1,576 tok/s`** | `842 – 1,243 tok/s` | `328 – 347 tok/s` *(cuello RAM/PCIe)* |
| **Decode (~35K–54K ctx)** | `77.7 – 85.0 tok/s` *(sin drafter)* | `33.5 – 37.0 tok/s` | **`97.0 – 125.3 tok/s`** *(MTP nativo)* |
| **KV Cache Hit (`f_keep`)** | **`98.0% – 99.2%`** (`49,152` tok) | **`96.2% – 98.6%`** (`51,079` tok) | **`96.2% – 98.1%`** (`35,840` tok) |
| **Tiempo total de consulta RAG** | **`~1m 48s`** (`12` calls) | `~3m 34s` (`13` calls) | `~2m 30s` (`4` calls, `LLAMA_REASONING=on`) |
| **Español y cero glitches** | **Impecable (0 glitches)** | **Impecable (0 glitches)** | **Falló** (ruso/chino/inglés mezclado incluso a `temp=0.15`) |
| **Grounding y veracidad (MEA)** | **Sobresaliente** (5 fuentes literales, 0 alucinaciones) | **Sobresaliente** (honestidad radical, 0 alucinaciones) | **Falló** (URL ficticia, carátulas corruptas, art. 10 CN erróneo) |
| **Veredicto en 24 GB** | **🥇 Titular de Producción** | **🥈 Alternativa sólida / reserva** | **❌ No apto en 24 GB (`IQ3_S`)** |

---

## 2. Notas Técnicas por Modelo

### 2.1 `Inkling-2-Mini-UD-Q4_K_M` (Titular de Producción)
* **Mejora directa al actualizar `llamAmpere v0.7.5.1` → `v0.8.1.2`:**
  * Prefill a ~54K tokens: `1,161` → **`1,357 – 1,576 tok/s`** (**`+17%`**).
  * Decode a ~54K tokens: `71.6` → **`77.7 tok/s`** (**`+8.5%`**, alcanzando `80.1 tok/s` a 42K y `85.0 tok/s` en contexto corto).
* **Visión verificada:** `mmproj-BF16.gguf` (`PROJECTOR_TYPE_INKLING2V`) operativo en vivo (`vision: True`, `video: True`). Incluso combinado con `256K` de contexto (`19.03 GiB` solo servidor / `23.6 GiB` total GPU) quedó estable, aunque para margen cómodo con imágenes grandes se recomienda `128K`–`192K`.
* **Fortaleza diferencial:** mejor equilibrio entre velocidad real (`2×` más ágil que Muse-Glimmer), limpieza de salida (sin narración interna visible) y amplitud de síntesis (cruzó 5 fuentes: Donna/Zanardelli, Creus § 6, Zaffaroni I, CSJN *FAL* y Código Penal).

### 2.2 `Muse-Glimmer-1.5-30B-UD-Q4_K_XL` (Alternativa Sólida en 24 GB)
* **Requisito de KV Cache:** sus cabezas son de **`128` canales**, por lo que `sjkvarn4` falla al inicializar (`requires equal 256- or 512-channel K/V heads`). Debe lanzarse con **`LLAMA_CACHE_TYPE_K=turbo4`** y **`LLAMA_CACHE_TYPE_V=turbo4`** (TurboQuant rotatorio de 4 bits, `I8QKPP ENGAGED`).
* **Fortalezas:**
  * Primer modelo probado que compite de verdad con `Inkling-2-Mini` en español jurídico limpio y 0 alucinaciones.
  * Uso ejemplar del embudo completo de herramientas (`obtener_indice_biblioteca` → 4 `buscar_en_base_de_conocimiento` en paralelo → 2 `obtener_estructura_documento` → `leer_documento_completo` § 6 y § 7, incluyendo autocorrección autónoma de un typo propio `"CAPÍPULO I"` → `"CAPÍTULO I"`).
  * Deja **`4.7 GB` de VRAM libres** en la RTX 3090 (permite reactivar `vllm-evaluator` en GPU o visión con amplio margen).
* **Trade-offs frente a `Inkling-2-Mini`:**
  * `2.3×` más lento en decode (`33.5–37.0 tok/s` vs `77.7–85.0 tok/s`), duplicando el tiempo total en razonamientos largos.
  * Emitió 5 frases de narración de progreso intermedia en el mensaje visible del usuario.

### 2.3 `Qwen4-35B-A3B-UD-IQ3_S` (Evaluado y Descartado en 24 GB)
* **Configuración validada (`llama-srv.sh` commit `e0b544d`):**
  * Split GGUF estándar (`00001-of-00002` `18 GiB` + `00002-of-00002` `11 GiB` con el tensor único `per_layer_token_embd.weight`).
  * Requiere `llamAmpere >= v0.8.0` (pre-tokenizer `qwen4`) y `LLAMA_OVERRIDE_TENSOR=per_layer_token_embd.weight=CPU` + `LLAMA_LOAD_MODE=mmap` para alojar los `11 GiB` de engramas en RAM (`0 MiB` VRAM).
* **Por qué no da la talla en una GPU de 24 GB:**
  1. **Cuello de prefill (`328–347 tok/s`):** `4.5×` más lento que `Inkling-2-Mini` por el lookup de engramas en RAM/PCIe.
  2. **Degradación de `IQ3_S` en español:** incluso con `temperature=0.15` y `LLAMA_REASONING=on`, filtró caracteres rusos/chinos/ingleses, corrompió carátulas de CSJN e inventó una URL y una cita constitucional errónea.
* **Cuándo reevaluarlo:** únicamente en hardware con **48–64 GB+ de memoria unificada o multi-GPU** que permita correr **`Q4_K_M` / `Q6_K`** con pesos y engramas a ancho de banda completo.

---

## 3. Regla Rápida de Selección de KV Cache en `llamAmpere v0.8.1.2`

* **`WHEN` el modelo es `Inkling-2` o `Qwen 3.5 / 3.6 / 3.8 / 4` (`head_dim = 256` o `Inkling` iSWA):**
  * **THEN** usar `LLAMA_CACHE_TYPE_K=sjkvarn4` y `LLAMA_CACHE_TYPE_V=sjkvarn4`.
* **`WHEN` el modelo tiene `head_dim = 128` o `512` no-Inkling (`Muse-Glimmer-1.5`, `Gemma 4 26B`, etc.):**
  * **THEN** usar `LLAMA_CACHE_TYPE_K=turbo4` y `LLAMA_CACHE_TYPE_V=turbo4` (o `turbo5` / `q8_0`).
* **`WHEN` el modelo usa engramas/PLE (`Qwen4`):**
  * **THEN** usar `LLAMA_OVERRIDE_TENSOR=per_layer_token_embd.weight=CPU` y `LLAMA_LOAD_MODE=mmap` (vaciar `LLAMA_OVERRIDE_TENSOR=` al cambiar a otros modelos).
