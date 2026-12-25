"""Проверка мьюта микрофона и звука демонстрации экрана в headless Edge.

Сценарий: хост и гость в комнате (фейковые камера/микрофон). Анализатором
на стороне гостя измеряется RMS входящего звука:

1. микрофон включён — звук слышен (RMS > 0);
2. toggleMic() у хоста — у гостя тишина (RMS ~ 0), и у хоста микрофонный
   сендер без трека;
3. при заглушённом микрофоне включаем демонстрацию экрана и подкладываем
   синтетический системный звук через applyScreenTracks() — у гостя снова
   есть звук, то есть мьют микрофона не глушит звук экрана;
4. снятие мьюта возвращает голос;
5. локальный мьют участника (togglePeerMute) глушит все его <audio>,
   а все <video> (включая сцену) всегда muted — двойного звука нет.

Запуск: python tools/mute_check.py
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
    CAM_ON_JS,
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

OUT = ROOT / "tools" / "mute_check_report.txt"
lines: list[str] = []
failed = 0

SILENCE_RMS = 0.004
LOUD_RMS = 0.01


PROBE_JS = """(() => {
  const g = window.GarnyDS;
  const peer = Array.from(g.state.peers.values())[0];
  if (!peer || !peer.remoteStream) { return 'нет входящего потока'; }
  const tracks = peer.remoteStream.getAudioTracks();
  if (!tracks.length) { return 'нет входящих аудиотреков'; }
  const ctx = new AudioContext();
  const probes = [];
  for (const track of tracks) {
    const source = ctx.createMediaStreamSource(new MediaStream([track]));
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    source.connect(analyser);
    probes.push({ id: track.id, analyser: analyser });
  }
  window.__muteProbe = { ctx: ctx, probes: probes };
  return JSON.stringify({ ok: true, ids: probes.map((item) => item.id) });
})()"""

RMS_JS = """((ms) => {
  const probe = window.__muteProbe;
  if (!probe || !probe.probes.length) { return Promise.resolve({}); }
  const buffer = new Float32Array(2048);
  const until = performance.now() + (ms || 900);
  const peaks = {};
  for (const item of probe.probes) { peaks[item.id] = 0; }
  return new Promise((resolve) => {
    const tick = () => {
      for (const item of probe.probes) {
        item.analyser.getFloatTimeDomainData(buffer);
        let sum = 0;
        for (let i = 0; i < buffer.length; i += 1) { sum += buffer[i] * buffer[i]; }
        const value = Math.sqrt(sum / buffer.length);
        if (value > peaks[item.id]) { peaks[item.id] = value; }
      }
      if (performance.now() < until) {
        requestAnimationFrame(tick);
      } else {
        resolve(peaks);
      }
    };
    tick();
  });
})(900)"""

HOST_STATE_JS = """(() => {
  const g = window.GarnyDS;
  const peer = Array.from(g.state.peers.values())[0];
  return JSON.stringify({
    micOn: g.state.micOn,
    micSenderTrack: peer && peer.micSender
      ? (peer.micSender.track ? peer.micSender.track.kind : 'none')
      : 'no-sender',
    screenOn: g.state.screenOn,
    screenSenderTrack: peer && peer.screenAudioSender && peer.screenAudioSender.track
      ? peer.screenAudioSender.track.id
      : 'none',
    screenAudioId: g.state.screenAudioTrack ? g.state.screenAudioTrack.id : 'none',
  });
})()"""

INJECT_SCREEN_AUDIO_JS = """(async () => {
  const g = window.GarnyDS;
  const screen = g.state.screenStream;
  if (!screen) { return 'нет потока экрана'; }
  const video = screen.getVideoTracks()[0];
  if (!video) { return 'нет видео экрана'; }
  const ctx = new AudioContext();
  const osc = ctx.createOscillator();
  osc.type = 'sine';
  osc.frequency.value = 880;
  const gain = ctx.createGain();
  gain.gain.value = 0.35;
  const dest = ctx.createMediaStreamDestination();
  osc.connect(gain);
  gain.connect(dest);
  osc.start();
  await ctx.resume();
  const tone = dest.stream.getAudioTracks()[0];
  if (!tone) { return 'нет синтетической дорожки'; }
  window.__tone = { ctx: ctx, osc: osc, track: tone };
  g.state.screenAudioTrack = tone;
  await g.applyScreenTracks(video, tone, dest.stream);
  return 'ok';
})()"""

VIDEO_MUTE_JS = """(() => {
  const videos = Array.from(document.querySelectorAll('video'));
  // #cinema-video звучит намеренно (звук фильма), остальные видео беззвучны.
  const silentVideos = videos.filter((item) => item.id !== 'cinema-video');
  const audioEls = Array.from(document.querySelectorAll('audio[data-role="peer-audio-track"]'));
  const g = window.GarnyDS;
  const peer = Array.from(g.state.peers.values())[0];
  return JSON.stringify({
    videos: silentVideos.length,
    videosMuted: silentVideos.length > 0 && silentVideos.every((item) => item.muted),
    cinemaMuted: videos
      .filter((item) => item.id === 'cinema-video')
      .every((item) => item.muted),
    audioEls: audioEls.length,
    audioTracks: peer && peer.remoteStream
      ? peer.remoteStream.getAudioTracks().length
      : 0,
    singleTrackEls: audioEls.every(
      (item) => item.srcObject && item.srcObject.getAudioTracks().length === 1
    ),
  });
})()"""

PEER_MUTE_JS = """(() => {
  const g = window.GarnyDS;
  const peer = g.peers()[0];
  if (!peer) { return 'нет участника'; }
  const audioEls = Array.from(document.querySelectorAll('audio[data-role="peer-audio-track"]'));
  g.togglePeerMute(peer.id);
  const mutedAll = audioEls.length > 0 && audioEls.every((item) => item.muted);
  const flag = g.isPeerMuted(peer.id);
  g.togglePeerMute(peer.id);
  const restored = audioEls.length > 0 && audioEls.every((item) => !item.muted);
  return JSON.stringify({
    count: audioEls.length,
    mutedAll: mutedAll,
    flag: flag,
    restored: restored,
  });
})()"""

STAGE_MUTE_JS = """(() => {
  const g = window.GarnyDS;
  const peer = Array.from(g.state.peers.values())[0];
  if (!peer) { return 'нет участника'; }
  g.openStage(peer);
  const stage = document.getElementById('stage');
  const video = document.getElementById('stage-video');
  const opened = Boolean(stage && stage.classList.contains('is-visible'));
  const muted = Boolean(video && video.muted);
  g.closeStage();
  return JSON.stringify({ opened: opened, muted: muted });
})()"""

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


async def measure(page: Page, label: str) -> dict:
    raw = await page.eval(RMS_JS)
    if not isinstance(raw, dict):
        raw = {}
    values = {}
    for key, value in raw.items():
        try:
            values[str(key)] = float(value)
        except (TypeError, ValueError):
            values[str(key)] = -1.0
    pretty = ", ".join("%s=%.4f" % (key[:8], value) for key, value in values.items())
    report("%s: RMS по трекам [%s]" % (label, pretty or "нет треков"))
    return values


def mic_level(values: dict, mic_id: str) -> float:
    if not mic_id:
        return -1.0
    return float(values.get(mic_id, -1.0))


def other_level(values: dict, mic_id: str) -> float:
    return max(
        [value for key, value in values.items() if key != mic_id] or [-1.0]
    )


def mic_silent(values: dict, mic_id: str) -> bool:
    return mic_id in values and values[mic_id] < SILENCE_RMS


def mic_loud(values: dict, mic_id: str) -> bool:
    return mic_id in values and values[mic_id] > LOUD_RMS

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

        # Камера по умолчанию выключена: без видеотрека mesh не считается
        # установленным (mesh_ok ждёт у участника и звук, и видео).
        report(
            "камера для проверки видео: хост=%s, гость=%s"
            % (await host.eval(CAM_ON_JS), await guest.eval(CAM_ON_JS))
        )
        host_ok, _ = await wait_mesh(host, "хост", 1, timeout=60)
        guest_ok, guest_snapshot = await wait_mesh(guest, "гость", 1, timeout=60)
        report(
            "соединение установлено: хост=%s, гость=%s, участников у гостя %s"
            % (host_ok, guest_ok, len(guest_snapshot.get("peers") or [])),
            host_ok and guest_ok,
        )
        if not (host_ok and guest_ok):
            return False

        probe = parse(await guest.eval(PROBE_JS))
        mic_ids = [str(item) for item in (probe.get("ids") or [])]
        mic_id = mic_ids[0] if mic_ids else ""
        report(
            "гость: анализатор входящего звука -> треков %s" % len(mic_ids),
            bool(probe.get("ok")) and bool(mic_id),
        )
        if not mic_id:
            return False

        base = await measure(guest, "микрофон включён")
        report(
            "голос хоста слышен гостю (микрофон %.4f)" % mic_level(base, mic_id),
            mic_loud(base, mic_id),
        )

        await host.eval("(() => { window.GarnyDS.toggleMic(); return true; })()")
        state_after_mute = parse(await host.eval(HOST_STATE_JS))
        report(
            "хост: micOn=%s, микрофонный сендер=%s"
            % (state_after_mute.get("micOn"), state_after_mute.get("micSenderTrack")),
            state_after_mute.get("micOn") is False
            and state_after_mute.get("micSenderTrack") == "none",
        )

        await asyncio.sleep(0.8)
        muted = await measure(guest, "микрофон заглушён")
        report(
            "мьют микрофона глушит голос у собеседника (%.4f < %.3f)"
            % (mic_level(muted, mic_id), SILENCE_RMS),
            mic_silent(muted, mic_id),
        )

        await host.eval("window.GarnyDS.toggleScreenShare().then(() => true)")
        await asyncio.sleep(1.0)
        injected = await host.eval(INJECT_SCREEN_AUDIO_JS)
        report(
            "хост: системный звук экрана подключён -> %s" % injected,
            injected == "ok",
        )
        if injected != "ok":
            return False

        screen_state = parse(await host.eval(HOST_STATE_JS))
        report(
            "хост: сендер экранного звука=%s, дорожка экрана=%s"
            % (screen_state.get("screenSenderTrack"), screen_state.get("screenAudioId")),
            screen_state.get("screenSenderTrack") == screen_state.get("screenAudioId")
            and screen_state.get("screenSenderTrack") != "none",
        )

        await asyncio.sleep(2.0)
        reprobe = parse(await guest.eval(PROBE_JS))
        probe_ids = [str(item) for item in (reprobe.get("ids") or [])]
        report(
            "гость: анализатор пересобран после звука экрана -> треков %s"
            % len(probe_ids),
            bool(reprobe.get("ok")) and len(probe_ids) >= 2 and mic_id in probe_ids,
        )
        screen = await measure(guest, "микрофон заглушён + звук экрана")
        report(
            "звук экрана слышен при заглушённом микрофоне (микрофон %.4f, экран %.4f)"
            % (mic_level(screen, mic_id), other_level(screen, mic_id)),
            mic_silent(screen, mic_id) and other_level(screen, mic_id) > LOUD_RMS,
        )

        host_after_screen = parse(await host.eval(HOST_STATE_JS))
        report(
            "мьют микрофона не тронул экранный сендер (дорожка=%s)"
            % host_after_screen.get("screenSenderTrack"),
            host_after_screen.get("screenSenderTrack")
            == screen_state.get("screenAudioId")
            and host_after_screen.get("micSenderTrack") == "none",
        )

        await host.eval("(() => { window.GarnyDS.toggleMic(); return true; })()")
        await asyncio.sleep(0.8)
        unmuted = await measure(guest, "микрофон снова включён")
        report(
            "снятие мьюта возвращает голос (%.4f > %.3f)"
            % (mic_level(unmuted, mic_id), LOUD_RMS),
            mic_loud(unmuted, mic_id),
        )

        noise = await host.eval(
            "window.GarnyDS.setNoiseMode('smart').then((mode) => mode)"
        )
        report("хост: шумодав -> %s" % noise)
        await asyncio.sleep(1.5)
        await host.eval("(() => { window.GarnyDS.toggleMic(); return true; })()")
        await asyncio.sleep(1.0)
        denoise_muted = await measure(guest, "микрофон заглушён при шумодаве")
        denoise_state = parse(await host.eval(HOST_STATE_JS))
        report(
            "мьют работает и в режиме шумодава (сендер=%s, микрофон %.4f < %.3f)"
            % (
                denoise_state.get("micSenderTrack"),
                mic_level(denoise_muted, mic_id),
                SILENCE_RMS,
            ),
            denoise_state.get("micSenderTrack") == "none"
            and mic_silent(denoise_muted, mic_id),
        )

        await host.eval("(() => { window.GarnyDS.toggleMic(); return true; })()")
        await asyncio.sleep(1.0)
        denoise_on = await measure(guest, "шумодав + микрофон включён")
        report(
            "после шумодава голос возвращается (%.4f > %.3f)"
            % (mic_level(denoise_on, mic_id), LOUD_RMS),
            mic_loud(denoise_on, mic_id),
        )

        audio_info = parse(await guest.eval(VIDEO_MUTE_JS))
        report(
            "все <video> беззвучны (%s из %s), <audio> по одному треку: %s"
            % (
                audio_info.get("videosMuted"),
                audio_info.get("videos"),
                audio_info.get("singleTrackEls"),
            ),
            bool(audio_info.get("videosMuted"))
            and bool(audio_info.get("singleTrackEls"))
            and int(audio_info.get("audioEls") or 0)
            == int(audio_info.get("audioTracks") or 0)
            and int(audio_info.get("audioTracks") or 0) >= 2,
        )

        peer_mute = parse(await guest.eval(PEER_MUTE_JS))
        report(
            "локальный мьют участника глушит все его <audio>: %s (элементов %s)"
            % (peer_mute.get("mutedAll"), peer_mute.get("count")),
            bool(peer_mute.get("mutedAll"))
            and bool(peer_mute.get("flag"))
            and bool(peer_mute.get("restored")),
        )

        stage = parse(await guest.eval(STAGE_MUTE_JS))
        report(
            "сцена открывается беззвучно: %s, muted=%s"
            % (stage.get("opened"), stage.get("muted")),
            bool(stage.get("opened")) and bool(stage.get("muted")),
        )

        await host.eval("window.GarnyDS.toggleScreenShare().then(() => true)")
        await asyncio.sleep(1.5)
        stopped = parse(await host.eval(HOST_STATE_JS))
        report(
            "остановка демонстрации убрала экранный сендер (screenOn=%s, сендер=%s)"
            % (stopped.get("screenOn"), stopped.get("screenSenderTrack")),
            stopped.get("screenOn") is False
            and stopped.get("screenSenderTrack") == "none",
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

    profile = Path(tempfile.mkdtemp(prefix="garnyds_mute_"))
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

    report("ИТОГ: мьют и звук экрана в порядке" if ok else "ИТОГ: есть проблемы", ok)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

