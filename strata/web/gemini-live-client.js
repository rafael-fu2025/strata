/* Strata Gemini Live Audio Client
 * Streams 16kHz Int16 PCM microphone audio to /ws/gemini-live (v1beta BidiGenerateContent)
 * and plays back 24kHz PCM audio with instant barge-in cancellation.
 */

(function () {
  "use strict";

  const TARGET_INPUT_RATE = 16000;
  const OUTPUT_SAMPLE_RATE = 24000;
  const POST_PLAYBACK_TAIL_MS = 750;
  const BARGE_IN_RMS_THRESHOLD = 0.14;
  const BARGE_IN_CONSECUTIVE_FRAMES = 2;

  let ws = null;
  let mediaStream = null;
  let inputCtx = null;
  let outputCtx = null;
  let silentGain = null;
  let processor = null;
  let sourceNode = null;
  let active = false;
  let ready = false;
  let nextPlayTime = 0;
  let scheduledSources = [];
  let lastLevelTs = 0;
  let modelTurnActive = false;
  let suppressedTurn = false;
  let proactiveScreenWatch = true;
  let lastPlaybackEndTs = 0;
  let loudBargeInFrames = 0;

  const listeners = new Set();

  function emit(ev) {
    listeners.forEach((fn) => {
      try {
        fn(ev);
      } catch (_) {}
    });
    window.dispatchEvent(new CustomEvent("strata:live-voice", { detail: ev }));
  }

  function downsampleFloat32ToInt16(float32, inputRate, targetRate) {
    if (inputRate === targetRate) {
      const out = new Int16Array(float32.length);
      for (let i = 0; i < float32.length; i++) {
        const s = Math.max(-1, Math.min(1, float32[i]));
        out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      return out;
    }
    const ratio = inputRate / targetRate;
    const outLen = Math.floor(float32.length / ratio);
    const out = new Int16Array(outLen);
    let offsetResult = 0;
    let offsetBuffer = 0;
    while (offsetResult < outLen) {
      const nextOffset = Math.round((offsetResult + 1) * ratio);
      let accum = 0;
      let count = 0;
      for (let i = offsetBuffer; i < nextOffset && i < float32.length; i++) {
        accum += float32[i];
        count++;
      }
      const sample = count > 0 ? Math.max(-1, Math.min(1, accum / count)) : 0;
      out[offsetResult] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      offsetResult++;
      offsetBuffer = nextOffset;
    }
    return out;
  }

  function int16ToBase64(int16) {
    const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  function base64ToInt16(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Int16Array(bytes.buffer);
  }

  function clearPlaybackQueue() {
    scheduledSources.forEach((src) => {
      try {
        src.stop();
      } catch (_) {}
    });
    scheduledSources = [];
    if (outputCtx) {
      nextPlayTime = outputCtx.currentTime;
    }
  }

  function enqueuePcm24k(b64) {
    if (!outputCtx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      outputCtx = new AudioCtx({ sampleRate: OUTPUT_SAMPLE_RATE });
      nextPlayTime = outputCtx.currentTime;
    }
    if (outputCtx.state === "suspended") {
      outputCtx.resume().catch(() => {});
    }
    const int16 = base64ToInt16(b64);
    if (!int16.length) return;
    const buffer = outputCtx.createBuffer(1, int16.length, OUTPUT_SAMPLE_RATE);
    const ch = buffer.getChannelData(0);
    for (let i = 0; i < int16.length; i++) {
      ch[i] = int16[i] / 0x8000;
    }
    const src = outputCtx.createBufferSource();
    src.buffer = buffer;
    src.connect(outputCtx.destination);
    const now = outputCtx.currentTime;
    const startAt = Math.max(now + 0.015, nextPlayTime);
    nextPlayTime = startAt + buffer.duration;
    src.onended = () => {
      scheduledSources = scheduledSources.filter((s) => s !== src);
      lastPlaybackEndTs = performance.now();
    };
    scheduledSources.push(src);
    src.start(startAt);
  }

  async function start() {
    if (active) return true;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      emit({ type: "error", message: "Microphone API unavailable in this browser." });
      return false;
    }
    active = true;
    ready = false;
    suppressedTurn = false;
    emit({ type: "connecting", listening: true });

    // Create & unlock AudioContexts synchronously inside the click user gesture
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    try {
      if (!inputCtx) inputCtx = new AudioCtx();
      if (inputCtx.state === "suspended") await inputCtx.resume();
      if (!outputCtx) {
        outputCtx = new AudioCtx({ sampleRate: OUTPUT_SAMPLE_RATE });
        nextPlayTime = outputCtx.currentTime;
      }
      if (outputCtx.state === "suspended") await outputCtx.resume();
    } catch (_) {}

    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
    } catch (err) {
      active = false;
      emit({ type: "error", message: `Microphone permission denied: ${err.message || err}` });
      emit({ type: "stopped", listening: false });
      return false;
    }

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(`${proto}//${location.host}/ws/gemini-live`);
    ws = socket;

    socket.onopen = async () => {
      try {
        if (!inputCtx) inputCtx = new AudioCtx();
        if (inputCtx.state === "suspended") await inputCtx.resume();
        sourceNode = inputCtx.createMediaStreamSource(mediaStream);
        processor = inputCtx.createScriptProcessor(2048, 1, 1);
        silentGain = inputCtx.createGain();
        silentGain.gain.value = 0;
        processor.onaudioprocess = (ev) => {
          if (!active || !ready || !ws || ws.readyState !== WebSocket.OPEN) return;
          const samples = ev.inputBuffer.getChannelData(0);
          let sum = 0;
          for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
          const rawRms = Math.sqrt(sum / samples.length);
          const now = performance.now();
          if (now - lastLevelTs > 70) {
            lastLevelTs = now;
            emit({ type: "level", level: Math.min(1, rawRms * 5), listening: true });
          }
          // Acoustic echo gate: mute mic while Strata is speaking, mid-turn, or within
          // the post-playback room-reverb tail (750ms), while still allowing deliberate
          // user voice barge-in (2 consecutive loud frames >= BARGE_IN_RMS_THRESHOLD).
          const isAudioPlaying =
            scheduledSources.length > 0 ||
            (outputCtx !== null && outputCtx.currentTime < nextPlayTime + 0.02);
          if (isAudioPlaying) {
            lastPlaybackEndTs = now;
          }
          const inTailCooldown = lastPlaybackEndTs > 0 && now - lastPlaybackEndTs < POST_PLAYBACK_TAIL_MS;
          const inEchoWindow = isAudioPlaying || modelTurnActive || inTailCooldown;
          if (inEchoWindow) {
            if (rawRms >= BARGE_IN_RMS_THRESHOLD) {
              loudBargeInFrames += 1;
              if (loudBargeInFrames < BARGE_IN_CONSECUTIVE_FRAMES) {
                return;
              }
              // Immediately stop local speaker playback on deliberate barge-in
              clearPlaybackQueue();
              modelTurnActive = false;
              suppressedTurn = false;
              lastPlaybackEndTs = 0;
            } else {
              loudBargeInFrames = 0;
              return;
            }
          } else {
            loudBargeInFrames = 0;
          }
          const pcm = downsampleFloat32ToInt16(samples, inputCtx.sampleRate, TARGET_INPUT_RATE);
          if (!pcm.length) return;
          ws.send(
            JSON.stringify({
              type: "audio",
              mimeType: "audio/pcm;rate=16000",
              data: int16ToBase64(pcm),
            })
          );
        };
        sourceNode.connect(processor);
        processor.connect(silentGain);
        silentGain.connect(inputCtx.destination);
      } catch (err) {
        emit({ type: "error", message: `Audio capture error: ${err.message || err}` });
        stop();
      }
    };

    socket.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "ready") {
          ready = true;
          suppressedTurn = false;
          if (typeof msg.proactive_screen_watch === "boolean") {
            proactiveScreenWatch = msg.proactive_screen_watch;
          }
          emit({
            type: "ready",
            listening: true,
            model: msg.model,
            voice: msg.voice,
            vision: Boolean(msg.vision),
            proactive_screen_watch: proactiveScreenWatch,
          });
        } else if (msg.type === "audio" && msg.data) {
          if (suppressedTurn) return;
          modelTurnActive = true;
          enqueuePcm24k(msg.data);
        } else if (msg.type === "flush_audio" || msg.type === "suppress_turn") {
          modelTurnActive = false;
          if (msg.type === "suppress_turn") {
            suppressedTurn = true;
          }
          loudBargeInFrames = 0;
          clearPlaybackQueue();
          lastPlaybackEndTs = performance.now();
          emit({ type: msg.type, listening: true, reason: msg.reason || "" });
        } else if (msg.type === "turn_complete") {
          modelTurnActive = false;
          suppressedTurn = false;
          if (scheduledSources.length === 0) {
            lastPlaybackEndTs = performance.now();
          }
          emit({ type: "turn_complete", listening: true });
        } else if (msg.type === "interrupted") {
          modelTurnActive = false;
          suppressedTurn = false;
          lastPlaybackEndTs = 0;
          loudBargeInFrames = 0;
          clearPlaybackQueue();
          emit({ type: "interrupted", listening: true });
        } else if (msg.type === "config_sync") {
          if (typeof msg.proactive_screen_watch === "boolean") {
            proactiveScreenWatch = msg.proactive_screen_watch;
          }
          emit({
            type: "config_sync",
            listening: true,
            proactive_screen_watch: proactiveScreenWatch,
          });
        } else if (msg.type === "transcript") {
          emit({ type: "transcript", role: msg.role, text: msg.text });
        } else if (msg.type === "tool_result") {
          emit({
            type: "tool_result",
            command: msg.command,
            reply: msg.reply,
            route: msg.route,
          });
        } else if (msg.type === "error") {
          emit({ type: "error", message: msg.message || "Gemini Live error" });
        }
      } catch (_) {}
    };

    socket.onerror = () => {
      emit({ type: "error", message: "Gemini Live WebSocket connection failed." });
    };

    socket.onclose = () => {
      if (active) stop();
    };

    return true;
  }

  function stop() {
    active = false;
    ready = false;
    modelTurnActive = false;
    suppressedTurn = false;
    lastPlaybackEndTs = 0;
    loudBargeInFrames = 0;
    clearPlaybackQueue();
    if (silentGain) {
      try {
        silentGain.disconnect();
      } catch (_) {}
      silentGain = null;
    }
    if (processor) {
      try {
        processor.disconnect();
      } catch (_) {}
      processor = null;
    }
    if (sourceNode) {
      try {
        sourceNode.disconnect();
      } catch (_) {}
      sourceNode = null;
    }
    if (inputCtx) {
      try {
        inputCtx.close();
      } catch (_) {}
      inputCtx = null;
    }
    if (mediaStream) {
      try {
        mediaStream.getTracks().forEach((t) => t.stop());
      } catch (_) {}
      mediaStream = null;
    }
    if (ws) {
      try {
        ws.close();
      } catch (_) {}
      ws = null;
    }
    emit({ type: "stopped", listening: false });
  }

  async function toggle() {
    if (active) {
      stop();
      return false;
    }
    return start();
  }

  function sendText(text) {
    const clean = String(text || "").trim();
    if (!clean || !ws || ws.readyState !== WebSocket.OPEN) return false;
    try {
      ws.send(JSON.stringify({ type: "text", text: clean }));
      return true;
    } catch (_) {
      return false;
    }
  }

  function setProactiveScreenWatch(enabled) {
    proactiveScreenWatch = Boolean(enabled);
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: "config", proactive_screen_watch: proactiveScreenWatch }));
      } catch (_) {}
    }
    return proactiveScreenWatch;
  }

  window.StrataLiveVoice = {
    start,
    stop,
    toggle,
    sendText,
    setProactiveScreenWatch,
    getProactiveScreenWatch: () => proactiveScreenWatch,
    isActive: () => active,
    isReady: () => ready,
    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
})();
