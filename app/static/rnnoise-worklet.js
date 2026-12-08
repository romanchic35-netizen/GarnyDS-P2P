/*
 * GarnyDS — умный шумодав на AudioWorklet + RNNoise (WebAssembly).
 *
 * Процессор "garnyds-denoise" получает байты rnnoise.wasm через
 * processorOptions.wasm (ArrayBuffer) и инстанцирует модуль прямо в
 * AudioWorkletGlobalScope: import(), fetch() и URL там недоступны.
 * Пока wasm не готов, звук идёт без обработки; при ошибке главный поток
 * получает сообщение "error" и переключается на базовый шумодав.
 */
const FRAME_SIZE = 480;
const PCM_SCALE = 32768;
const F32_BYTES = 4;

class GarnyDSDenoiseProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.wasmBytes = opts.wasm || null;
    this.gain = typeof opts.gain === "number" ? opts.gain : 1;
    this.frameSize = FRAME_SIZE;
    this.inBuf = new Float32Array(FRAME_SIZE);
    this.inLen = 0;
    this.queue = [];
    this.readIndex = 0;
    this.exports = null;
    this.heap = null;
    this.statePtr = 0;
    this.inPtr = 0;
    this.outPtr = 0;
    this.ready = false;
    this.alive = true;
    this.started = false;
    this.port.onmessage = (event) => {
      const data = event.data || {};
      if (data.type === "close") {
        this.shutdown();
      } else if (data.type === "gain" && typeof data.value === "number") {
        this.gain = data.value;
      }
    };
  }

  reportError(error) {
    this.port.postMessage({
      type: "error",
      message: String((error && error.message) || error || "RNNoise"),
    });
  }

  instantiate() {
    if (this.started) {
      return;
    }
    this.started = true;
    if (!this.wasmBytes) {
      this.reportError(new Error("Не переданы байты rnnoise.wasm"));
      return;
    }
    const processor = this;
    const imports = {
      env: {
        emscripten_memcpy_big(dest, src, num) {
          const memory = processor.exports ? processor.exports.memory : null;
          if (!memory) {
            return;
          }
          new Uint8Array(memory.buffer).copyWithin(dest, src, src + num);
        },
        emscripten_resize_heap() {
          return false;
        },
        __assert_fail(condition, filename, line) {
          throw new Error(
            "RNNoise assert: " + String(condition) + " (" + String(filename) + ":" + String(line) + ")"
          );
        },
      },
    };
    try {
      WebAssembly.instantiate(this.wasmBytes, imports)
        .then((compiled) => this.setup(compiled.instance))
        .catch((error) => this.reportError(error));
    } catch (error) {
      this.reportError(error);
    }
  }

  refreshHeap() {
    const memory = this.exports.memory;
    if (!this.heap || this.heap.buffer !== memory.buffer) {
      this.heap = new Float32Array(memory.buffer);
    }
    return this.heap;
  }

  setup(instance) {
    try {
      this.exports = instance.exports;
      if (this.exports.__wasm_call_ctors) {
        this.exports.__wasm_call_ctors();
      }
      this.frameSize = this.exports.rnnoise_get_frame_size() || FRAME_SIZE;
      this.statePtr = this.exports.rnnoise_create(0);
      if (!this.statePtr) {
        throw new Error("rnnoise_create вернул 0");
      }
      this.inPtr = this.exports.malloc(this.frameSize * F32_BYTES);
      this.outPtr = this.exports.malloc(this.frameSize * F32_BYTES);
      if (!this.inPtr || !this.outPtr) {
        throw new Error("Не удалось выделить буферы RNNoise");
      }
      this.inBuf = new Float32Array(this.frameSize);
      this.inLen = 0;
      this.refreshHeap();
      this.ready = true;
      this.port.postMessage({ type: "ready", frameSize: this.frameSize });
    } catch (error) {
      this.reportError(error);
      this.shutdown();
    }
  }

  shutdown() {
    this.alive = false;
    this.ready = false;
    this.queue.length = 0;
    if (this.exports) {
      try {
        if (this.statePtr) {
          this.exports.rnnoise_destroy(this.statePtr);
        }
        if (this.inPtr) {
          this.exports.free(this.inPtr);
        }
        if (this.outPtr) {
          this.exports.free(this.outPtr);
        }
      } catch (error) {
        /* память уже освобождена */
      }
    }
    this.statePtr = 0;
    this.inPtr = 0;
    this.outPtr = 0;
    this.exports = null;
    this.heap = null;
  }

  processFrame(frame) {
    try {
      const heap = this.refreshHeap();
      const inputIndex = this.inPtr / F32_BYTES;
      const outputIndex = this.outPtr / F32_BYTES;
      for (let i = 0; i < frame.length; i += 1) {
        frame[i] *= PCM_SCALE;
      }
      heap.set(frame, inputIndex);
      this.exports.rnnoise_process_frame(this.statePtr, this.outPtr, this.inPtr);
      for (let i = 0; i < frame.length; i += 1) {
        frame[i] = heap[outputIndex + i] / PCM_SCALE;
      }
    } catch (error) {
      this.ready = false;
      this.reportError(error);
      this.shutdown();
    }
  }

  fillFromQueue(target) {
    let offset = 0;
    while (offset < target.length && this.queue.length > 0) {
      const chunk = this.queue[0];
      const available = chunk.length - this.readIndex;
      const take = Math.min(available, target.length - offset);
      for (let i = 0; i < take; i += 1) {
        target[offset + i] = chunk[this.readIndex + i] * this.gain;
      }
      offset += take;
      this.readIndex += take;
      if (this.readIndex >= chunk.length) {
        this.queue.shift();
        this.readIndex = 0;
      }
    }
    if (offset < target.length) {
      target.fill(0, offset);
    }
  }

  process(inputs, outputs) {
    if (!this.alive) {
      return false;
    }
    if (!this.ready) {
      this.instantiate();
    }
    const output = outputs[0];
    if (!output || output.length === 0) {
      return true;
    }
    const destination = output[0];
    const input = inputs[0];
    if (!input || input.length === 0 || !input[0]) {
      destination.fill(0);
      return true;
    }
    const source = input[0];

    if (!this.ready || !this.exports) {
      // Пока wasm загружается (или недоступен) звук не рвём — пропускаем как есть.
      for (let i = 0; i < destination.length; i += 1) {
        const sample = i < source.length ? source[i] : 0;
        destination[i] = sample * this.gain;
      }
      return true;
    }

    for (let i = 0; i < source.length; i += 1) {
      this.inBuf[this.inLen] = source[i];
      this.inLen += 1;
      if (this.inLen >= this.frameSize) {
        const frame = this.inBuf.slice(0, this.frameSize);
        this.processFrame(frame);
        if (this.ready) {
          this.queue.push(frame);
        }
        this.inLen = 0;
      }
    }

    this.fillFromQueue(destination);
    return true;
  }
}

registerProcessor("garnyds-denoise", GarnyDSDenoiseProcessor);
