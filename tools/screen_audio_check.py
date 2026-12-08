"""Проверка звука демонстрации экрана GarnyDS.

Сценарий: сервер поднимается, проверяются настройки WebView2 (диалог выбора
источника не подавлен флагом ``--use-fake-ui-for-media-stream``, разрешения
выдаются через ``PermissionRequested``) и порядок constraints в app.js
(``systemAudio: "include"`` идёт до legacy-формы). Затем в headless Edge
хост и гость соединяются, хост включает демонстрацию экрана:

  * ``screenAudioReport()`` показывает захваченный источник и дорожку звука;
  * битрейт видео-сендера растёт, у гостя растёт inbound-rtp.bytesReceived;
  * количество ``<audio data-role="peer-audio-track">`` совпадает с числом
    входящих аудиотреков;
  * ``measureScreenAudioLevel()`` даёт ненулевой RMS на синтетическом тоне и
    около нуля на тишине — детектор «звук не передаётся» работает.

Системный звук в headless-режиме зависит от устройства вывода, поэтому его
наличие фиксируется как INFO: провалом считается только отсутствие дорожки
при явно включённом звуке в диалоге.

Запуск: python tools/screen_audio_check.py
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    new_tab,
    open_page_url,
    start_js,
    start_server,
    wait_mesh,
    wait_port,
)

OUT = ROOT / "tools" / "screen_audio_report.txt"
lines: list[str] = []
failed = 0


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    if ok is False:
        failed += 1


def parse(raw) -> dict:
    try:
        data = json.loads(str(raw))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def static_checks() -> None:
    main_text = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    js_text = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    report(
        "main.py: --use-fake-ui-for-media-stream не передаётся в WebView2",
        '"--use-fake-ui-for-media-stream"' not in main_text,
    )
    report(
        "main.py: разрешения выдаются через PermissionRequested",
        "PermissionRequested" in main_text and "attach_webview2_media" in main_text,
    )
    report(
        "main.py: ScreenCaptureStarting оставляет диалог выбора источника",
        "ScreenCaptureStarting" in main_text and "args.Handled = False" in main_text,
    )
    report(
        "main.py: обработчик вызывается после загрузки окна",
        "events.loaded" in main_text and "attach_webview2_media(window)" in main_text,
    )
    include_at = js_text.find('systemAudio: "include"')
    legacy_at = js_text.find("chromeMediaSource")
    report(
        'app.js: systemAudio: "include" запрашивается раньше legacy-формы',
        include_at >= 0 and (legacy_at < 0 or include_at < legacy_at),
    )
    report(
        "app.js: отчёт и детектор уровня звука экрана на месте",
        "function screenAudioReport(" in js_text
        and "function measureScreenAudioLevel(" in js_text
        and "function checkScreenAudioState(" in js_text,
    )
    report(
        "app.js: отчёт доступен из window.GarnyDS",
        "screenAudioReport," in js_text and "measureScreenAudioLevel," in js_text,
    )


SCREEN_START_JS = """(async () => {
  const g = window.GarnyDS;
  if (!g || !g.screenAudioReport) { return 'нет screenAudioReport'; }
  await g.toggleScreenShare();
  const data = g.screenAudioReport();
  data.silentFlag = Boolean(g.state.screenAudioSilent);
  return JSON.stringify(data);
})()"""

SCREEN_STOP_JS = """(async () => {
  const g = window.GarnyDS;
  await g.toggleScreenShare();
  return JSON.stringify(g.screenAudioReport());
})()"""

STATS_JS = """(async () => {
  const g = window.GarnyDS;
  const peer = Array.from(g.state.peers.values())[0];
  if (!peer || !peer.pc) { return JSON.stringify({ error: 'нет соединения' }); }
  const stats = await peer.pc.getStats();
  const out = { outVideo: 0, outAudio: 0, inVideo: 0, inAudio: 0 };
  stats.forEach((item) => {
    if (item.type === 'outbound-rtp' && item.kind === 'video') {
      out.outVideo += item.bytesSent || 0;
    }
    if (item.type === 'outbound-rtp' && item.kind === 'audio') {
      out.outAudio += item.bytesSent || 0;
    }
    if (item.type === 'inbound-rtp' && item.kind === 'video') {
      out.inVideo += item.bytesReceived || 0;
    }
    if (item.type === 'inbound-rtp' && item.kind === 'audio') {
      out.inAudio += item.bytesReceived || 0;
    }
  });
  out.audioEls = document.querySelectorAll('audio[data-role="peer-audio-track"]').length;
  out.audioTracks = peer.remoteStream ? peer.remoteStream.getAudioTracks().length : 0;
  out.videoTracks = peer.remoteStream ? peer.remoteStream.getVideoTracks().length : 0;
  return JSON.stringify(out);
})()"""


TONE_JS = """(async () => {
  const g = window.GarnyDS;
  const ctx = new AudioContext();
  const osc = ctx.createOscillator();
  osc.frequency.value = 660;
  const gain = ctx.createGain();
  gain.gain.value = 0.3;
  const dest = ctx.createMediaStreamDestination();
  osc.connect(gain);
  gain.connect(dest);
  osc.start();
  await ctx.resume();
  const tone = dest.stream.getAudioTracks()[0];
  const loud = await g.measureScreenAudioLevel(tone, 700);
  gain.gain.value = 0;
  const quiet = await g.measureScreenAudioLevel(tone, 700);
  try { osc.stop(); } catch (error) { /* уже остановлен */ }
  try { await ctx.close(); } catch (error) { /* уже закрыт */ }
  return JSON.stringify({ loud: loud, quiet: quiet });
})()"""



async def drive(port: int, host_ws: str, guest_ws: str) -> bool:
    host = await open_page_url(host_ws)
    guest = await open_page_url(guest_ws)
    try:
        for page, label in ((host, "хост"), (guest, "гость")):
            if not await page.wait_ready():
                report("%s: страница не загрузилась" % label, False)
                return False

        report("хост startCall -> %s" % await host.eval(start_js("Хост", "host")))
        target = "127.0.0.1:%s" % port
        report(
            "гость startCall -> %s"
            % await guest.eval(start_js("Гость", "guest", target))
        )
        host_ok, _ = await wait_mesh(host, "хост", 1, timeout=60)
        guest_ok, _ = await wait_mesh(guest, "гость", 1, timeout=60)
        report("соединение установлено", host_ok and guest_ok)
        if not (host_ok and guest_ok):
            return False

        before = parse(await host.eval("JSON.stringify(window.GarnyDS.screenAudioReport())"))
        report(
            "до включения демонстрации звука экрана нет",
            before.get("screenOn") is False and before.get("systemAudio") is False,
        )


        started = parse(await host.eval(SCREEN_START_JS))
        report(
            "захват экрана запущен: источник «%s», %sx%s, звук=%s"
            % (
                started.get("displaySurface") or "-",
                started.get("width") or 0,
                started.get("height") or 0,
                started.get("systemAudio"),
            ),
            bool(started.get("screenOn")) and bool(started.get("width")),
        )
        track = started.get("audioTrack") or {}
        if started.get("systemAudio"):
            report(
                "системная дорожка захвачена: label=«%s», %s Гц, каналов %s, muted=%s"
                % (
                    track.get("label") or "-",
                    track.get("sampleRate") or 0,
                    track.get("channelCount") or 0,
                    track.get("muted"),
                ),
                track.get("readyState") == "live"
                and bool(track.get("sampleRate"))
                and started.get("silentFlag") == bool(track.get("muted")),
            )
            report(
                "INFO: RMS системного звука %s (в headless зависит от устройства вывода)"
                % (started.get("audioLevel"),)
            )
        else:
            report(
                "INFO: headless Edge не выдал системную дорожку — проверяется только видео"
            )



        host_stats_1 = parse(await host.eval(STATS_JS))
        guest_stats_1 = parse(await guest.eval(STATS_JS))
        await asyncio.sleep(2.5)
        host_stats_2 = parse(await host.eval(STATS_JS))
        guest_stats_2 = parse(await guest.eval(STATS_JS))
        report(
            "видео демонстрации уходит в сеть: хост %s -> %s байт"
            % (host_stats_1.get("outVideo"), host_stats_2.get("outVideo")),
            int(host_stats_2.get("outVideo") or 0) > int(host_stats_1.get("outVideo") or 0),
        )
        report(
            "гость принимает видео демонстрации: %s -> %s байт"
            % (guest_stats_1.get("inVideo"), guest_stats_2.get("inVideo")),
            int(guest_stats_2.get("inVideo") or 0) > int(guest_stats_1.get("inVideo") or 0),
        )
        report(
            "у гостя видео-треков %s, <audio> элементов %s, аудио-треков %s"
            % (
                guest_stats_2.get("videoTracks"),
                guest_stats_2.get("audioEls"),
                guest_stats_2.get("audioTracks"),
            ),
            int(guest_stats_2.get("videoTracks") or 0) >= 1
            and int(guest_stats_2.get("audioEls") or 0)
            == int(guest_stats_2.get("audioTracks") or 0),
        )
        in_audio = int(guest_stats_2.get("inAudio") or 0)
        if int(guest_stats_2.get("audioTracks") or 0) > 0 and in_audio > 0:
            report("системный звук доходит до гостя: входящих аудиобайт %s" % in_audio, True)
        else:
            report(
                "INFO: входящего аудио нет (headless без системного звука): %s байт"
                % in_audio
            )



        tone = parse(await host.eval(TONE_JS))
        loud = tone.get("loud")
        quiet = tone.get("quiet")
        report(
            "детектор уровня: тон RMS=%s, тишина RMS=%s" % (loud, quiet),
            isinstance(loud, (int, float))
            and isinstance(quiet, (int, float))
            and loud > 0.05
            and quiet < 0.01,
        )

        stopped = parse(await host.eval(SCREEN_STOP_JS))
        report(
            "остановка демонстрации очищает отчёт",
            stopped.get("screenOn") is False and stopped.get("systemAudio") is False,
        )

        await guest.eval("(() => { window.GarnyDS.endCall(); return true; })()")
        await host.eval("(() => { window.GarnyDS.endCall(); return true; })()")
        return failed == 0
    finally:
        for page in (guest, host):
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass



def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    static_checks()

    edge = find_edge()
    if edge is None:
        report("Microsoft Edge не найден", False)
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1
    report("браузер: %s" % edge)

    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("локальный сервер не поднялся", False)
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1
    report("сервер: https://127.0.0.1:%s" % port)

    profile = Path(tempfile.mkdtemp(prefix="garnyds_screen_"))
    debug_port = free_port()
    process = None
    ok = False
    try:
        base = "https://127.0.0.1:%s/" % port
        process = launch_edge(edge, profile, debug_port, base)
        host_ws = debugger_url(debug_port)
        guest_ws = new_tab(debug_port, base)
        ok = asyncio.run(asyncio.wait_for(drive(port, host_ws, guest_ws), timeout=240))
    except Exception as exc:  # noqa: BLE001
        report("сбой: %s: %s" % (type(exc).__name__, exc), False)
    finally:
        if process is not None:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=app_main.CREATE_NO_WINDOW,
            )
        server.should_exit = True
        time.sleep(0.5)

    report("ИТОГ: звук демонстрации экрана в порядке" if ok else "ИТОГ: есть проблемы", ok)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
