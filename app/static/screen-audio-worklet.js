/*
 * GarnyDS — очистка системного звука демонстрации экрана.
 *
 * Процессор "garnyds-screen-mix" получает два входа:
 *   0 — захваченный системный звук (Windows loopback: в нём и музыка, и голоса
 *       участников, которые у ведущего играют через <audio> элементы звонка);
 *   1 — копия голосов участников (те же удалённые дорожки, что слышны у ведущего).
 *
 * Выход — системный звук минус голоса. Путь «голос → динамик → loopback» чисто
 * цифровой (задержка + громкость, без реверберации), поэтому вычитатель — короткий
 * NLMS-фильтр, поставленный на найденную задержку. Задержку ищем по максимуму
 * кросс-корреляции; когда она находится впервые или заметно меняется,
 * коэффициенты фильтра сразу выставляются по методу наименьших квадратов, чтобы
 * голос не успел просочиться в трансляцию, пока NLMS сходится. Если голоса в
 * захваченном звуке нет (например, демонстрируется вкладка), корреляция мала и
 * звук проходит без изменений.
 */
const TAPS = 32; // длина NLMS-фильтра после задержки
const MAX_DELAY_SEC = 0.3; // предел задержки «голос → динамик → loopback»
const WINDOW_SEC = 0.04; // окно оценки задержки и подгонки коэффициентов
const MU = 0.35; // шаг NLMS
const MIN_COHERENCE = 0.02; // ниже — копия голоса не объясняет звук, не вычитаем
const DELAY_TOLERANCE = 2; // на сколько сэмплов задержка может «плавать» без сброса

class GarnyDSScreenMixProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.maxDelay = Math.max(64, Math.round(sampleRate * MAX_DELAY_SEC));
    this.window = Math.max(256, Math.round(sampleRate * WINDOW_SEC));
    let size = 1;
    const need = this.maxDelay + this.window + TAPS + 2048;
    while (size < need) {
      size <<= 1;
    }
    this.mask = size - 1;
    this.loopL = new Float32Array(size);
    this.loopR = new Float32Array(size);
    this.refL = new Float32Array(size);
    this.refR = new Float32Array(size);
    this.monoLoop = new Float32Array(size);
    this.monoRef = new Float32Array(size);
    this.tapsL = new Float32Array(TAPS);
    this.tapsR = new Float32Array(TAPS);
    this.index = 0;
    // -1 — задержка ещё не найдена: звук идёт как есть, без вычитания.
    this.delay = typeof opts.delay === "number" ? opts.delay : -1;
    this.coherence = 0;
    this.searches = 0;
    this.searchCountdown = this.window;
    this.statsCountdown = sampleRate;
    this.energyIn = 0;
    this.energyOut = 0;
    this.port.onmessage = (event) => {
      const data = event.data || {};
      if (data.type === "reset") {
        this.delay = -1;
        this.coherence = 0;
        this.tapsL.fill(0);
        this.tapsR.fill(0);
      }
    };
  }

  process(inputs, outputs) {
    const out = outputs[0];
    if (!out || !out[0]) {
      return true;
    }
    const outL = out[0];
    const outR = out[1] || out[0];
    const loopIn = (inputs && inputs[0]) || [];
    const refIn = (inputs && inputs[1]) || [];
    const loopL = loopIn[0] || null;
    const loopR = loopIn[1] || loopL;
    const refL = refIn[0] || null;
    const refR = refIn[1] || refL;
    const frames = outL.length;
    const mask = this.mask;
    const tapsL = this.tapsL;
    const tapsR = this.tapsR;
    for (let i = 0; i < frames; i += 1) {
      const l = loopL ? loopL[i] : 0;
      const r = loopR ? loopR[i] : 0;
      const xl = refL ? refL[i] : 0;
      const xr = refR ? refR[i] : 0;
      const idx = this.index;
      this.loopL[idx] = l;
      this.loopR[idx] = r;
      this.refL[idx] = xl;
      this.refR[idx] = xr;
      this.monoLoop[idx] = (l + r) * 0.5;
      this.monoRef[idx] = (xl + xr) * 0.5;
      let eL = l;
      let eR = r;
      const d = this.delay;
      if (d >= 0) {
        let accL = 0;
        let accR = 0;
        let norm = 0;
        for (let k = 0; k < TAPS; k += 1) {
          const j = (idx - d - k) & mask;
          const a = this.refL[j];
          const b = this.refR[j];
          accL += tapsL[k] * a;
          accR += tapsR[k] * b;
          norm += a * a + b * b;
        }
        eL = l - accL;
        eR = r - accR;
        if (norm > 1e-6) {
          const mu = MU / (norm + 1e-6);
          for (let k = 0; k < TAPS; k += 1) {
            const j = (idx - d - k) & mask;
            tapsL[k] += mu * eL * this.refL[j];
            tapsR[k] += mu * eR * this.refR[j];
          }
        }
      }
      outL[i] = eL;
      outR[i] = eR;
      this.index = (idx + 1) & mask;
      this.energyIn += l * l + r * r;
      this.energyOut += eL * eL + eR * eR;
      this.searchCountdown -= 1;
      if (this.searchCountdown <= 0) {
        this.search();
        this.searches += 1;
        // Первые оценки — часто, чтобы задержка нашлась сразу; дальше редко.
        this.searchCountdown = this.searches < 5 ? this.window : this.window * 8;
      }
      this.statsCountdown -= 1;
      if (this.statsCountdown <= 0) {
        this.statsCountdown = sampleRate;
        const ratio =
          this.energyIn > 1e-9
            ? Math.max(0, Math.min(1, 1 - this.energyOut / this.energyIn))
            : 0;
        this.port.postMessage({
          type: "stats",
          delayMs:
            this.delay >= 0 ? Math.round((this.delay / sampleRate) * 10000) / 10 : -1,
          coherence: Math.round(this.coherence * 1000) / 1000,
          suppressed: Math.round(ratio * 100) / 100,
        });
        this.energyIn = 0;
        this.energyOut = 0;
      }
    }
    return true;
  }

  // Поиск задержки «копия голоса → захваченный звук» по кросс-корреляции.
  // Сначала грубо (шаг 8 сэмплов и каждый 4-й отсчёт окна), потом уточнение
  // вокруг максимума с шагом в один сэмпл.
  search() {
    const mask = this.mask;
    const newest = (this.index - 1) & mask;
    const W = this.window;
    const maxD = this.maxDelay;
    const monoLoop = this.monoLoop;
    const monoRef = this.monoRef;
    let eLoop = 0;
    let eRef = 0;
    for (let m = 0; m < W; m += 1) {
      const a = monoLoop[(newest - m) & mask];
      const b = monoRef[(newest - m) & mask];
      eLoop += a * a;
      eRef += b * b;
    }
    if (eLoop < 1e-6 || eRef < 1e-8) {
      this.coherence = 0;
      return;
    }
    const coarse = 8;
    const skip = 4;
    let best = 0;
    let bestScore = -1;
    for (let d = 0; d <= maxD; d += coarse) {
      let sum = 0;
      for (let m = 0; m < W; m += skip) {
        sum += monoLoop[(newest - m) & mask] * monoRef[(newest - m - d) & mask];
      }
      const score = sum * sum;
      if (score > bestScore) {
        bestScore = score;
        best = d;
      }
    }
    const from = Math.max(0, best - coarse);
    const to = Math.min(maxD, best + coarse);
    let fine = best;
    bestScore = -1;
    for (let d = from; d <= to; d += 1) {
      let sum = 0;
      for (let m = 0; m < W; m += skip) {
        sum += monoLoop[(newest - m) & mask] * monoRef[(newest - m - d) & mask];
      }
      const score = sum * sum;
      if (score > bestScore) {
        bestScore = score;
        fine = d;
      }
    }
    // Когерентность в точке максимума: какую долю энергии захваченного звука
    // объясняет копия голосов.
    let sum = 0;
    let eLoopWin = 0;
    let eRefWin = 0;
    for (let m = 0; m < W; m += 1) {
      const a = monoLoop[(newest - m) & mask];
      const b = monoRef[(newest - m - fine) & mask];
      sum += a * b;
      eLoopWin += a * a;
      eRefWin += b * b;
    }
    const coherence =
      eLoopWin > 1e-9 && eRefWin > 1e-9 ? (sum * sum) / (eLoopWin * eRefWin) : 0;
    this.coherence = coherence;
    if (coherence < MIN_COHERENCE) {
      return;
    }
    if (this.delay < 0 || Math.abs(fine - this.delay) > DELAY_TOLERANCE) {
      this.delay = fine;
      this.fitDelay(fine);
    }
  }

  // Подгонка коэффициентов по МНК в найденной задержке: один ненулевой отсчёт
  // сразу даёт почти полное подавление, дальше его уточняет NLMS.
  fitDelay(d) {
    const mask = this.mask;
    const newest = (this.index - 1) & mask;
    const W = this.window;
    let numL = 0;
    let numR = 0;
    let denL = 0;
    let denR = 0;
    for (let m = 0; m < W; m += 1) {
      const j = (newest - m) & mask;
      const k = (newest - m - d) & mask;
      const a = this.refL[k];
      const b = this.refR[k];
      numL += this.loopL[j] * a;
      denL += a * a;
      numR += this.loopR[j] * b;
      denR += b * b;
    }
    this.tapsL.fill(0);
    this.tapsR.fill(0);
    if (denL > 1e-8) {
      this.tapsL[0] = Math.max(-2, Math.min(2, numL / denL));
    }
    if (denR > 1e-8) {
      this.tapsR[0] = Math.max(-2, Math.min(2, numR / denR));
    }
  }
}

registerProcessor("garnyds-screen-mix", GarnyDSScreenMixProcessor);
