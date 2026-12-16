"""
WhatsApp Business Calling API - Live Inbound WebRTC Call Handler.

Handles inbound VoIP calls initiated from WhatsApp using WebRTC (aiortc).
Primary engine: OpenAI GA Realtime Speech-to-Speech API (gpt-realtime) over
WebSocket for human-speed (~350-650ms) full-duplex voice conversations with
built-in near-field noise reduction, semantic understanding, and instant barge-in.

Includes automatic fallback to fast STT (gpt-4o-mini-transcribe) + LLM + TTS
if a Realtime WebSocket cannot be established.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import fractions
import io
import json
import os
import time
import urllib.error
import urllib.request
import wave
from typing import Any

import av
import numpy as np
import scipy.signal as signal
import websockets
from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

from whatsapp_agent.config.settings import get_settings
from whatsapp_agent.observability.logging import get_logger

logger = get_logger(__name__)
settings = get_settings()

AUDIO_PTIME = 0.020  # 20ms per audio frame
SAMPLE_RATE = 48000  # WebRTC standard sample rate (Opus)
SAMPLES_PER_FRAME = int(SAMPLE_RATE * AUDIO_PTIME)  # 960 samples
REALTIME_RATE = 24000  # OpenAI Realtime native PCM rate
REALTIME_SAMPLES_PER_FRAME = int(REALTIME_RATE * AUDIO_PTIME)  # 480 samples

# 2nd-order Butterworth bandpass (85 Hz - 11,000 Hz @ 48kHz):
# - Cuts sub-85Hz low-frequency AC/fan/desk rumble & breath pops
# - Prevents aliasing before 48kHz -> 24kHz 2:1 decimation
# - Preserves 100% of male/female fundamental pitch (85-250Hz) and crisp consonants (3.5-8kHz)
_CALLER_48K_BANDPASS_SOS = signal.butter(2, [85, 11000], btype="bandpass", fs=48000, output="sos")

# Persistent OpenAI client for low-latency connection pooling
_openai_client: Any = None


def get_openai_client() -> Any:
    """Return persistent AsyncOpenAI client with active connection pool."""
    global _openai_client
    if _openai_client is None:
        openai_key = os.getenv("OPENAI_API_KEY") or settings.openai_api_key
        if openai_key:
            try:
                from openai import AsyncOpenAI
                _openai_client = AsyncOpenAI(api_key=openai_key)
            except Exception as e:
                logger.warning("failed_to_initialize_persistent_openai_client", error=str(e))
    return _openai_client


class AIAudioTrack(AudioStreamTrack):
    """
    Real-time WebRTC audio track that streams Anand Kumar's voice to the caller.
    Paces output at exactly 20ms intervals (48kHz mono 16-bit PCM).
    Uses stateful linear half-band interpolation (24kHz -> 48kHz) and an 80ms
    jitter pre-buffer for smooth, fluctuation-free human speech.
    """

    kind = "audio"

    def __init__(self, sample_rate: int = SAMPLE_RATE, frame_samples: int = SAMPLES_PER_FRAME) -> None:
        super().__init__()
        self.sample_rate = sample_rate
        self.frame_samples = frame_samples
        self.samples_sent = 0
        self.time_base = fractions.Fraction(1, self.sample_rate)
        self._queue: asyncio.Queue[np.ndarray] = asyncio.Queue()
        self._last_time = time.monotonic()
        self.is_playing = False

        # Continuous streaming buffers for fluctuation-free 24kHz -> 48kHz playback
        self._odd_byte: bytes = b""
        self._last_sample_24k: int = 0
        self._pcm_48k_buf = np.empty(0, dtype=np.int16)
        self._prebuffer_frames: int = 0  # Target 4 frames (80ms) before draining new turn

    def begin_response(self) -> None:
        """Prepare jitter pre-buffer for a newly incoming AI speech turn."""
        self._prebuffer_frames = 4  # 80ms smoothing window prevents packet-arrival stutter

    def clear_queue(self) -> None:
        """Clear all pending audio frames immediately to allow natural caller barge-in."""
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._odd_byte = b""
        self._last_sample_24k = 0
        self._pcm_48k_buf = np.empty(0, dtype=np.int16)
        self._prebuffer_frames = 0
        self.is_playing = False

    def stream_24k_pcm_chunk(self, pcm_bytes: bytes) -> None:
        """
        Incrementally upsample 24kHz mono int16 PCM deltas to 48kHz with zero
        chunk-boundary discontinuities and enqueue exact 20ms frames.
        """
        if not pcm_bytes:
            return

        try:
            data = self._odd_byte + pcm_bytes
            if len(data) % 2 == 1:
                self._odd_byte = data[-1:]
                data = data[:-1]
            else:
                self._odd_byte = b""

            if not data:
                return

            samples_24k = np.frombuffer(data, dtype=np.int16)
            if len(samples_24k) == 0:
                return

            # Continuous half-band linear interpolation across chunk boundaries
            ext = np.empty(len(samples_24k) + 1, dtype=np.int32)
            ext[0] = self._last_sample_24k
            ext[1:] = samples_24k
            self._last_sample_24k = int(samples_24k[-1])

            even = ((ext[:-1] + ext[1:]) // 2).astype(np.int16)
            odd = ext[1:].astype(np.int16)

            upsampled = np.empty(len(samples_24k) * 2, dtype=np.int16)
            upsampled[0::2] = even
            upsampled[1::2] = odd

            if len(self._pcm_48k_buf) > 0:
                combined = np.concatenate((self._pcm_48k_buf, upsampled))
            else:
                combined = upsampled

            offset = 0
            total = len(combined)
            while offset + self.frame_samples <= total:
                self._queue.put_nowait(combined[offset : offset + self.frame_samples])
                offset += self.frame_samples

            self._pcm_48k_buf = combined[offset:]
            if not self._queue.empty():
                self.is_playing = True
        except Exception as e:
            logger.error("error_streaming_24k_pcm", error=str(e))

    def flush_stream(self) -> None:
        """Flush any remaining partial 48kHz samples and release pre-buffer hold."""
        self._prebuffer_frames = 0
        if len(self._pcm_48k_buf) > 0:
            chunk = self._pcm_48k_buf
            if len(chunk) < self.frame_samples:
                chunk = np.pad(chunk, (0, self.frame_samples - len(chunk)), mode="constant")
            else:
                chunk = chunk[: self.frame_samples]
            self._queue.put_nowait(chunk)
            self._pcm_48k_buf = np.empty(0, dtype=np.int16)
            self.is_playing = True

    def queue_pcm_audio(self, pcm_bytes: bytes, in_sample_rate: int = 24000) -> None:
        """
        Convert complete PCM audio into 48kHz mono 20ms chunks using high-fidelity
        polyphase anti-aliasing resampling.
        """
        if not pcm_bytes:
            return

        try:
            audio_data = np.frombuffer(pcm_bytes, dtype=np.int16)
            if len(audio_data) == 0:
                return

            if in_sample_rate == 24000:
                audio_48k = signal.resample_poly(audio_data, 2, 1).astype(np.int16)
            elif in_sample_rate == 16000:
                audio_48k = signal.resample_poly(audio_data, 3, 1).astype(np.int16)
            elif in_sample_rate == self.sample_rate:
                audio_48k = audio_data
            else:
                num_target = int(len(audio_data) * self.sample_rate / in_sample_rate)
                audio_48k = np.interp(
                    np.linspace(0, len(audio_data), num_target, endpoint=False),
                    np.arange(len(audio_data)),
                    audio_data,
                ).astype(np.int16)

            offset = 0
            chunks_added = 0
            while offset < len(audio_48k):
                chunk = audio_48k[offset : offset + self.frame_samples]
                if len(chunk) < self.frame_samples:
                    chunk = np.pad(chunk, (0, self.frame_samples - len(chunk)), mode="constant")
                self._queue.put_nowait(chunk)
                offset += self.frame_samples
                chunks_added += 1

            self._prebuffer_frames = 0
            self.is_playing = True
            logger.info("queued_audio_frames_for_caller", total_chunks=chunks_added, duration_sec=round(chunks_added * 0.02, 2))
        except Exception as e:
            logger.error("error_queueing_pcm_audio", error=str(e))

    async def recv(self) -> av.AudioFrame:
        """Produce the next 20ms audio frame with real-time pacing."""
        now = time.monotonic()
        elapsed = now - self._last_time
        sleep_time = (self.frame_samples / self.sample_rate) - elapsed
        if sleep_time > 0:
            await asyncio.sleep(sleep_time)
        self._last_time = time.monotonic()

        qsize = self._queue.qsize()
        # Hold output briefly only while waiting for the initial 80ms jitter buffer
        if self._prebuffer_frames > 0 and qsize < self._prebuffer_frames:
            chunk = np.zeros(self.frame_samples, dtype=np.int16)
        elif qsize > 0:
            self._prebuffer_frames = 0
            chunk = self._queue.get_nowait()
            self.is_playing = True
        else:
            chunk = np.zeros(self.frame_samples, dtype=np.int16)
            self.is_playing = False

        frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), layout="mono", format="s16")
        frame.sample_rate = self.sample_rate
        frame.pts = self.samples_sent
        frame.time_base = self.time_base
        frame.duration = self.frame_samples

        self.samples_sent += self.frame_samples
        return frame


DEFAULT_GREETING, DEFAULT_VOICE_SYSTEM_PROMPT, DEFAULT_STT_HINT = (
    "Hello! How can I help you today?",
    (
        "You are a helpful business representative speaking live on a WhatsApp phone call. "
        "Respond fast, warmly, naturally, and concisely in 1 to 2 short spoken sentences (under 30 words), "
        "matching the caller's language with no markdown or lists."
    ),
    "Software, mobile apps, web, AI, pricing, appointments, jobs. English or Hindi.",
)


class WhatsAppCallManager:
    """
    Manages active WhatsApp Business Calling API WebRTC peer connections
    and bridges them to OpenAI Realtime speech-to-speech.
    """

    def __init__(self) -> None:
        self.active_calls: dict[str, RTCPeerConnection] = {}
        self.call_tracks: dict[str, AIAudioTrack] = {}
        self.call_history: dict[str, list[dict[str, str]]] = {}
        self.call_contexts: dict[str, tuple[str, str, str]] = {}
        self.call_workspaces: dict[str, str] = {}
        self.call_callers: dict[str, str] = {}
        self.call_phone_numbers: dict[str, str] = {}
        self.call_pending_end: set[str] = set()
        self.call_turn_tasks: dict[str, asyncio.Task[None]] = {}
        self.realtime_sockets: dict[str, Any] = {}
        self._cached_greeting_text: str | None = None
        self._cached_greeting_pcm: bytes | None = None
        self._cached_greeting_rate: int = 24000

    async def get_or_create_greeting_audio(self, greeting_text: str = DEFAULT_GREETING) -> tuple[bytes | None, int]:
        """Get or synthesize the configured persona greeting audio in voice 'ash'."""
        if self._cached_greeting_pcm is not None and self._cached_greeting_text == greeting_text:
            return self._cached_greeting_pcm, self._cached_greeting_rate

        pcm_bytes, rate = await self._generate_pcm_speech(greeting_text)
        if pcm_bytes:
            self._cached_greeting_text = greeting_text
            self._cached_greeting_pcm = pcm_bytes
            self._cached_greeting_rate = rate
        return pcm_bytes, rate

    async def _generate_pcm_speech(self, text: str) -> tuple[bytes | None, int]:
        """Synthesize text into raw linear PCM bytes and sample rate."""
        client = get_openai_client()
        if client:
            try:
                resp = await client.audio.speech.create(
                    model="tts-1",
                    voice="ash",
                    input=text,
                    response_format="pcm",
                )
                pcm_bytes = resp.content
                if pcm_bytes:
                    return pcm_bytes, 24000
            except Exception as e:
                logger.warning("openai_tts_generation_error", error=str(e))

        try:
            from whatsapp_agent.voice.tts.piper_tts import get_tts_provider
            tts = get_tts_provider()
            mulaw_bytes = await tts.generate_twilio_audio(text)
            if mulaw_bytes:
                import audioop
                pcm_8k = audioop.ulaw2lin(mulaw_bytes, 2)
                return pcm_8k, 8000
        except Exception as e:
            logger.warning("piper_tts_generation_error", error=str(e))

        return None, 16000

    async def _open_realtime_session(self, call_id: str) -> Any:
        """
        Open and configure a persistent OpenAI GA Realtime WebSocket session
        for ultra-low-latency speech-to-speech conversation.
        """
        api_key = os.getenv("OPENAI_API_KEY") or settings.openai_api_key
        if not api_key:
            return None

        model = os.getenv("OPENAI_REALTIME_MODEL", "gpt-realtime")
        url = f"wss://api.openai.com/v1/realtime?model={model}"

        try:
            ws = await asyncio.wait_for(
                websockets.connect(
                    url,
                    additional_headers={"Authorization": f"Bearer {api_key}"},
                    max_size=None,
                    ping_interval=20,
                    ping_timeout=20,
                ),
                timeout=6.0,
            )

            # Wait for initial session.created event
            raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
            ev = json.loads(raw)
            if ev.get("type") == "error":
                logger.warning("openai_realtime_init_error", error=ev)
                await ws.close()
                return None

            greeting_text, voice_instructions, _stt_hint = self.call_contexts.get(
                call_id,
                (DEFAULT_GREETING, DEFAULT_VOICE_SYSTEM_PROMPT, DEFAULT_STT_HINT),
            )
            from whatsapp_agent.calling.voice_tools import VOICE_REALTIME_TOOLS

            # Configure Realtime session for natural phone call cadence + CRM/Calendar tools
            await ws.send(json.dumps({
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "instructions": voice_instructions,
                    "tools": VOICE_REALTIME_TOOLS,
                    "tool_choice": "auto",
                    "audio": {
                        "input": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_RATE},
                            "noise_reduction": {"type": "near_field"},
                            "transcription": {"model": "gpt-4o-mini-transcribe"},
                            "turn_detection": {
                                "type": "server_vad",
                                "threshold": 0.55,
                                "prefix_padding_ms": 250,
                                "silence_duration_ms": 320,
                                "create_response": True,
                                "interrupt_response": True,
                            },
                        },
                        "output": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_RATE},
                            "voice": "ash",
                            "speed": 1.05,
                        },
                    },
                },
            }))

            # Drain until session.updated confirmation
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                if msg.get("type") == "session.updated":
                    break
                if msg.get("type") == "error":
                    logger.warning("openai_realtime_session_update_error", error=msg)
                    await ws.close()
                    return None

            # Seed the initial greeting into conversation history so AI knows it already greeted caller
            await ws.send(json.dumps({
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": greeting_text}],
                },
            }))

            self.realtime_sockets[call_id] = ws
            logger.info("openai_realtime_session_ready", call_id=call_id, model=model)
            return ws
        except Exception as e:
            logger.warning("failed_to_open_openai_realtime_session", call_id=call_id, error=str(e))
            return None

    async def handle_inbound_call(
        self,
        call_event: dict[str, Any],
        phone_number_id: str | None,
    ) -> None:
        """Process an inbound call event received from Meta's 'calls' webhook."""
        call_id = call_event.get("id")
        event = call_event.get("event")
        caller = call_event.get("from")
        session = call_event.get("session", {})

        logger.info(
            "call_manager_received_event",
            call_id=call_id,
            call_action=event,
            caller=caller,
            phone_number_id=phone_number_id,
        )

        if not call_id:
            logger.warning("call_event_missing_id", call_event=call_event)
            return

        if event in ("terminate", "rejected", "timed_out", "hungup", "ended"):
            logger.info("call_terminated_remotely", call_id=call_id, reason=event)
            await self._cleanup_call(call_id)
            return

        # Extract SDP offer from all possible payload locations
        sdp_offer = None
        if isinstance(session, dict) and session.get("sdp"):
            sdp_offer = session.get("sdp")
        elif isinstance(call_event.get("sdp"), dict) and call_event.get("sdp", {}).get("sdp"):
            sdp_offer = call_event["sdp"]["sdp"]
        elif isinstance(call_event.get("sdp"), str):
            sdp_offer = call_event["sdp"]
        elif isinstance(call_event.get("connection"), dict):
            webrtc = call_event["connection"].get("webrtc", {})
            sdp_offer = webrtc.get("sdp") if isinstance(webrtc, dict) else None

        event_str = (event or "").lower()
        logger.info(
            "evaluating_call_event",
            call_id=call_id,
            call_action=event_str,
            has_sdp=(sdp_offer is not None),
        )

        if event_str in ("connect", "offer", "ringing", "incoming") or sdp_offer:
            if call_id in self.active_calls:
                logger.info("duplicate_connect_event_ignored", call_id=call_id)
                return
            if not sdp_offer:
                logger.warning(
                    "call_incoming_missing_sdp_offer",
                    call_id=call_id,
                    available_keys=list(call_event.keys()),
                )
                return

            await self._answer_call(call_id, sdp_offer, caller or "Unknown", phone_number_id)

    async def _answer_call(
        self,
        call_id: str,
        sdp_offer: str,
        caller: str,
        phone_number_id: str | None,
    ) -> None:
        """
        Accept an inbound call: establish WebRTC peer connection, connect OpenAI Realtime,
        preload greeting audio, and send 'accept' to Meta Graph API.
        """
        logger.info("answering_whatsapp_call", call_id=call_id, caller=caller)

        pc = RTCPeerConnection()
        self.active_calls[call_id] = pc
        self.call_callers[call_id] = caller
        if phone_number_id:
            self.call_phone_numbers[call_id] = phone_number_id

        ai_track = AIAudioTrack()
        self.call_tracks[call_id] = ai_track
        pc.addTrack(ai_track)

        # Waiter event so on_track starts after Realtime WS setup completes
        ready_event = asyncio.Event()

        @pc.on("track")
        def on_track(track: AudioStreamTrack) -> None:
            if track.kind == "audio":
                logger.info("incoming_caller_audio_track_started", call_id=call_id)
                asyncio.create_task(self._run_audio_bridge(call_id, track, caller, ai_track, ready_event))

        @pc.on("connectionstatechange")
        async def on_state_change() -> None:
            logger.info("call_connection_state_changed", call_id=call_id, state=pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                await self._cleanup_call(call_id)

        try:
            offer = RTCSessionDescription(sdp=sdp_offer, type="offer")
            await pc.setRemoteDescription(offer)

            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)

            from whatsapp_agent.agents.profile_context import (
                build_voice_prompt_and_greeting,
                load_active_business_profile,
                load_voice_knowledge_context,
            )

            profile = await load_active_business_profile(phone_number_id=phone_number_id)
            resolved_ws_id = str(profile.get("workspace_id") or "")
            if resolved_ws_id:
                self.call_workspaces[call_id] = resolved_ws_id
            kb_context = await load_voice_knowledge_context(
                resolved_ws_id,
                query=None,
                top_k=8,
                max_chars=3200,
            )
            greeting_text, voice_instructions, stt_hint = build_voice_prompt_and_greeting(
                profile,
                knowledge_context=kb_context,
                caller_phone=caller,
            )
            self.call_contexts[call_id] = (greeting_text, voice_instructions, stt_hint)

            self.call_history[call_id] = [
                {"role": "assistant", "content": greeting_text}
            ]

            # Prepare cached greeting AND OpenAI Realtime session concurrently before pickup
            greeting_task = asyncio.create_task(self.get_or_create_greeting_audio(greeting_text))
            realtime_task = asyncio.create_task(self._open_realtime_session(call_id))
            (pcm_bytes, rate), _ws = await asyncio.gather(greeting_task, realtime_task)
            ready_event.set()

            if pcm_bytes:
                ai_track.queue_pcm_audio(pcm_bytes, in_sample_rate=rate)
                logger.info("ai_greeting_queued_and_ready", call_id=call_id)
            else:
                await self._synthesize_and_speak(ai_track, greeting_text)

            token = os.getenv("WHATSAPP_ACCESS_TOKEN") or settings.whatsapp_access_token
            p_id = phone_number_id or os.getenv("WHATSAPP_PHONE_NUMBER_ID") or settings.whatsapp_phone_number_id
            version = os.getenv("WHATSAPP_API_VERSION", "v25.0")

            if not token or not p_id:
                logger.error("missing_credentials_for_call_accept")
                return

            accept_payload = {
                "messaging_product": "whatsapp",
                "call_id": call_id,
                "action": "accept",
                "session": {
                    "sdp_type": "answer",
                    "sdp": pc.localDescription.sdp,
                },
            }

            url = f"https://graph.facebook.com/{version}/{p_id}/calls"
            logger.info("sending_meta_call_accept", url=url, call_id=call_id)
            req = urllib.request.Request(
                url,
                data=json.dumps(accept_payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )

            loop = asyncio.get_running_loop()
            res_body = await loop.run_in_executor(None, self._send_meta_request, req)
            logger.info("meta_call_accepted_successfully", call_id=call_id, response=res_body)

        except Exception as e:
            ready_event.set()
            logger.error("failed_to_answer_whatsapp_call", call_id=call_id, error=str(e))
            await self._cleanup_call(call_id)

    def _send_meta_request(self, req: urllib.request.Request) -> str:
        """Helper to send HTTP request to Meta Graph API."""
        try:
            with urllib.request.urlopen(req) as resp:
                data: str = resp.read().decode("utf-8")
                logger.info("meta_call_accept_response", status_code=resp.status, body=data)
                return str(data)
        except urllib.error.HTTPError as e:
            err: str = e.read().decode("utf-8")
            logger.error("meta_call_accept_api_error", code=e.code, body=err)
            return str(err)
        except Exception as e:
            logger.error("meta_call_accept_general_error", error=str(e))
            return str(e)

    def _frame_to_48k_mono(self, frame: Any) -> Any:
        """
        Convert any PyAV AudioFrame (aiortc packed stereo, planar stereo, or mono)
        into a 1D 48kHz mono int16 PCM NumPy array.
        """
        try:
            arr = frame.to_ndarray()
            layout_name = getattr(getattr(frame, "layout", None), "name", "")
            samples = getattr(frame, "samples", 960)
            rate = getattr(frame, "sample_rate", 48000) or 48000

            if np.issubdtype(arr.dtype, np.floating):
                int16_arr = (np.clip(arr, -1.0, 1.0) * 32767.0).astype(np.int16)
            elif arr.dtype == np.int32:
                int16_arr = (arr / 65536.0).astype(np.int16)
            else:
                int16_arr = arr.astype(np.int16)

            if (
                "stereo" in layout_name
                or (int16_arr.ndim == 1 and len(int16_arr) == samples * 2)
                or (int16_arr.ndim == 2 and int16_arr.shape[0] == 1 and int16_arr.shape[1] == samples * 2)
            ):
                flat = int16_arr.reshape(-1)
                mono = ((flat[0::2].astype(np.int32) + flat[1::2].astype(np.int32)) // 2).astype(np.int16)
            elif int16_arr.ndim == 2 and int16_arr.shape[0] == 2:
                mono = ((int16_arr[0].astype(np.int32) + int16_arr[1].astype(np.int32)) // 2).astype(np.int16)
            else:
                mono = int16_arr.reshape(-1)

            if rate != 48000 and rate > 0 and len(mono) > 0:
                target_len = int(len(mono) * 48000 / rate)
                if target_len == 0:
                    return np.empty(0, dtype=np.int16)
                return np.interp(
                    np.linspace(0, len(mono), target_len, endpoint=False),
                    np.arange(len(mono)),
                    mono,
                ).astype(np.int16)
            return mono
        except Exception as e:
            logger.warning("frame_to_48k_mono_error", error=str(e))
            return np.empty(0, dtype=np.int16)

    async def _run_audio_bridge(
        self,
        call_id: str,
        track: AudioStreamTrack,
        caller: str,
        ai_track: AIAudioTrack,
        ready_event: asyncio.Event,
    ) -> None:
        """
        Route caller audio into OpenAI Realtime speech-to-speech when connected,
        with seamless fallback to the STT -> LLM -> TTS pipeline.
        """
        await ready_event.wait()
        ws = self.realtime_sockets.get(call_id)
        if ws is not None:
            await self._bridge_realtime_audio(call_id, track, caller, ai_track, ws)
        else:
            await self._process_caller_audio_fallback(call_id, track, caller, ai_track)

    async def _bridge_realtime_audio(
        self,
        call_id: str,
        track: AudioStreamTrack,
        caller: str,
        ai_track: AIAudioTrack,
        ws: Any,
    ) -> None:
        """
        Full-duplex streaming bridge:
        WebRTC caller audio (48kHz -> filtered 24kHz) <-> OpenAI Realtime WS <-> AIAudioTrack (48kHz).
        """
        logger.info("realtime_audio_bridge_started", call_id=call_id)
        filter_zi = signal.sosfilt_zi(_CALLER_48K_BANDPASS_SOS) * 0.0
        pre_roll: collections.deque[bytes] = collections.deque(maxlen=10)  # 200ms rolling buffer
        barge_in_frames = 0
        silence_frame_bytes = b"\x00" * (REALTIME_SAMPLES_PER_FRAME * 2)
        stop_event = asyncio.Event()

        async def _recv_from_openai() -> None:
            try:
                async for raw_msg in ws:
                    if stop_event.is_set():
                        break
                    ev = json.loads(raw_msg)
                    ev_type = ev.get("type")

                    if ev_type == "response.created":
                        ai_track.begin_response()
                    elif ev_type == "response.output_audio.delta":
                        delta_b64 = ev.get("delta")
                        if delta_b64:
                            ai_track.stream_24k_pcm_chunk(base64.b64decode(delta_b64))
                    elif ev_type in ("response.output_audio.done", "response.done"):
                        ai_track.flush_stream()
                        if call_id in self.call_pending_end:
                            self.call_pending_end.discard(call_id)
                            asyncio.create_task(self.terminate_call_after_audio(call_id, ai_track))
                    elif ev_type == "input_audio_buffer.speech_started":
                        logger.info("realtime_caller_speech_started", call_id=call_id)
                        if ai_track.is_playing:
                            ai_track.clear_queue()
                    elif ev_type == "conversation.item.input_audio_transcription.completed":
                        transcript = (ev.get("transcript") or "").strip()
                        if transcript:
                            logger.info("whatsapp_call_caller_spoke", call_id=call_id, text=transcript)
                            asyncio.create_task(self._refresh_realtime_kb_instructions(call_id, transcript, ws))
                    elif ev_type == "response.function_call_arguments.done":
                        asyncio.create_task(self._handle_realtime_tool_call(call_id, ev, ws))
                    elif ev_type == "response.output_audio_transcript.done":
                        reply_text = (ev.get("transcript") or "").strip()
                        if reply_text:
                            logger.info("realtime_ai_replied", call_id=call_id, ai_reply=reply_text)
                    elif ev_type == "error":
                        logger.warning("openai_realtime_runtime_error", call_id=call_id, error=ev)
            except websockets.ConnectionClosed:
                logger.info("openai_realtime_ws_closed", call_id=call_id)
            except Exception as e:
                logger.warning("openai_realtime_recv_error", call_id=call_id, error=str(e))
            finally:
                stop_event.set()

        recv_task = asyncio.create_task(_recv_from_openai())

        try:
            while not stop_event.is_set() and call_id in self.active_calls:
                try:
                    frame = await track.recv()
                except MediaStreamError:
                    break
                except Exception:
                    break

                mono_48k = self._frame_to_48k_mono(frame)
                if len(mono_48k) == 0:
                    continue

                # Stateful 85Hz - 11kHz bandpass + 2:1 decimation to clean 24kHz PCM
                filtered_48k, filter_zi = signal.sosfilt(_CALLER_48K_BANDPASS_SOS, mono_48k.astype(np.float32), zi=filter_zi)
                pcm_24k = np.clip(filtered_48k[::2], -32768.0, 32767.0).astype(np.int16)
                pcm_bytes = pcm_24k.tobytes()
                pre_roll.append(pcm_bytes)

                rms = float(np.sqrt(np.mean(pcm_24k.astype(np.float32) ** 2)))

                # Echo protection while Anand Kumar is speaking:
                # Suppress quiet speaker echo, but allow instant barge-in when caller speaks firmly
                if ai_track.is_playing:
                    if rms > 950.0:
                        barge_in_frames += 1
                        if barge_in_frames >= 2:  # 40ms of clear caller voice interrupts AI immediately
                            logger.info("caller_interrupted_ai_playback", call_id=call_id, rms=round(rms, 1))
                            ai_track.clear_queue()
                            barge_in_frames = 0
                            try:
                                await ws.send(json.dumps({"type": "response.cancel"}))
                                for pr in pre_roll:
                                    await ws.send(json.dumps({
                                        "type": "input_audio_buffer.append",
                                        "audio": base64.b64encode(pr).decode("ascii"),
                                    }))
                            except Exception:
                                break
                        continue
                    else:
                        barge_in_frames = 0
                        # Feed silence so OpenAI server VAD doesn't self-trigger on acoustic echo
                        payload_bytes = silence_frame_bytes
                else:
                    barge_in_frames = 0
                    payload_bytes = pcm_bytes

                try:
                    await ws.send(json.dumps({
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(payload_bytes).decode("ascii"),
                    }))
                except Exception:
                    break
        finally:
            stop_event.set()
            if not recv_task.done():
                recv_task.cancel()
            logger.info("realtime_audio_bridge_ended", call_id=call_id)

    async def _process_caller_audio_fallback(
        self,
        call_id: str,
        track: AudioStreamTrack,
        caller: str,
        ai_track: AIAudioTrack,
    ) -> None:
        """
        Fallback pipeline if OpenAI Realtime WS is unavailable:
        Reads caller audio, removes sub-85Hz rumble, detects speech via adaptive VAD,
        and streams STT -> LLM -> TTS replies.
        """
        logger.info("caller_audio_fallback_loop_started", call_id=call_id)

        audio_buffer = bytearray()
        pre_roll: collections.deque[bytes] = collections.deque(maxlen=10)
        silence_frames = 0
        speech_frames = 0
        interrupt_frames = 0
        is_speaking = False

        vad_sos = signal.butter(2, [85, 7500], btype="bandpass", fs=16000, output="sos")
        filter_zi = signal.sosfilt_zi(vad_sos) * 0.0
        noise_floor = 120.0

        from whatsapp_agent.voice.stt.faster_whisper import get_stt_provider
        stt = get_stt_provider()

        while call_id in self.active_calls:
            try:
                frame = await track.recv()
            except MediaStreamError:
                break
            except Exception:
                break

            mono_48k = self._frame_to_48k_mono(frame)
            if len(mono_48k) == 0:
                continue

            pcm_16k_raw = mono_48k[::3]
            filtered_float, filter_zi = signal.sosfilt(vad_sos, pcm_16k_raw.astype(np.float32), zi=filter_zi)
            clean_pcm = np.clip(filtered_float, -32768.0, 32767.0).astype(np.int16)

            rms = float(np.sqrt(np.mean(clean_pcm.astype(np.float32) ** 2)))
            raw_bytes = clean_pcm.tobytes()
            pre_roll.append(raw_bytes)

            if not is_speaking and not ai_track.is_playing and rms < 450.0:
                noise_floor = 0.96 * noise_floor + 0.04 * rms

            vad_threshold = max(500.0, noise_floor * 2.6)

            if ai_track.is_playing:
                if rms > 900.0:
                    interrupt_frames += 1
                    if interrupt_frames >= 2:
                        logger.info("caller_interrupted_ai_playback", rms=rms)
                        ai_track.clear_queue()
                        prev_task = self.call_turn_tasks.get(call_id)
                        if prev_task and not prev_task.done():
                            prev_task.cancel()

                        is_speaking = True
                        speech_frames = 2
                        silence_frames = 0
                        interrupt_frames = 0
                        audio_buffer.clear()
                        for chunk in pre_roll:
                            audio_buffer.extend(chunk)
                        continue
                else:
                    interrupt_frames = 0
                continue
            else:
                interrupt_frames = 0

            if rms > vad_threshold:
                speech_frames += 1
                silence_frames = 0
                if not is_speaking and speech_frames >= 2:
                    is_speaking = True
                    audio_buffer.clear()
                    for pr_chunk in pre_roll:
                        audio_buffer.extend(pr_chunk)
                    logger.info("caller_started_speaking", rms=rms, threshold=round(vad_threshold, 1))
            else:
                if is_speaking:
                    silence_frames += 1
                    if silence_frames >= 18:  # 360ms crisp turn endpointing
                        is_speaking = False
                        speech_frames = 0
                        silence_frames = 0
                        segment_bytes = bytes(audio_buffer)
                        audio_buffer.clear()

                        if len(segment_bytes) >= 16000 * 2 * 0.45:
                            prev_task = self.call_turn_tasks.get(call_id)
                            if prev_task and not prev_task.done():
                                prev_task.cancel()

                            task = asyncio.create_task(
                                self._handle_user_turn(call_id, segment_bytes, caller, ai_track, stt)
                            )
                            self.call_turn_tasks[call_id] = task

            if is_speaking:
                audio_buffer.extend(raw_bytes)

        logger.info("caller_audio_fallback_loop_ended", call_id=call_id)

    async def _handle_user_turn(
        self,
        call_id: str,
        pcm_16k_bytes: bytes,
        caller: str,
        ai_track: AIAudioTrack,
        stt: Any,
    ) -> None:
        """Fallback STT -> LLM -> TTS handler when Realtime WS is unavailable."""
        try:
            wav_io = io.BytesIO()
            with wave.open(wav_io, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm_16k_bytes)
            wav_bytes = wav_io.getvalue()

            user_text = ""
            client = get_openai_client()
            greeting_text, voice_instructions, stt_hint = self.call_contexts.get(
                call_id,
                (DEFAULT_GREETING, DEFAULT_VOICE_SYSTEM_PROMPT, DEFAULT_STT_HINT),
            )

            if client:
                try:
                    resp = await client.audio.transcriptions.create(
                        model="gpt-4o-mini-transcribe",
                        file=("audio.wav", wav_bytes, "audio/wav"),
                        prompt=stt_hint,
                        temperature=0.0,
                    )
                    user_text = resp.text.strip()
                    logger.info("whisper_transcription_result", call_id=call_id, recognized_text=user_text)
                except Exception as e:
                    logger.warning("openai_stt_error_trying_fallback", error=str(e))

            if not user_text:
                try:
                    transcription = await stt.transcribe(wav_bytes)
                    user_text = transcription.text.strip() if transcription else ""
                except Exception as e:
                    logger.warning("local_whisper_error", error=str(e))

            if not user_text or len(user_text.strip()) < 2:
                return

            cleaned = user_text.lower().strip(" .,!?:;\n\t\"'")
            noise_phrases = {
                "", "thank you for watching", "thanks for watching", "subtitles by",
                "amara.org", "[silence]", "[applause]", "you",
                "so", "the end", "transcription by", "music", "[music]", "[laughter]",
                "laughter", "cough", "throat clearing", "applause", "hmm", "um", "uh", "ah",
            }
            if cleaned in noise_phrases:
                return

            if call_id not in self.call_history:
                self.call_history[call_id] = [{"role": "assistant", "content": greeting_text}]
            self.call_history[call_id].append({"role": "user", "content": user_text})

            if client:
                await self._stream_response_and_speak(user_text, ai_track, call_id, client)
            else:
                from whatsapp_agent.calling.voice_tools import run_voice_agent_turn, should_end_call
                live_instructions = await self._build_live_voice_instructions(call_id, user_text)
                ws_id = self.call_workspaces.get(call_id)
                caller_phone = self.call_callers.get(call_id) or caller
                history = self.call_history.get(call_id, [])[:-1]
                ai_text, executed_tools = await run_voice_agent_turn(
                    system_prompt=live_instructions,
                    user_text=user_text,
                    conversation_history=history[-8:],
                    workspace_id=ws_id,
                    caller_phone=caller_phone,
                )
                if executed_tools:
                    logger.info("whatsapp_call_voice_tools_executed", call_id=call_id, tools=[t.get("tool") for t in executed_tools])
                if ai_text:
                    self.call_history[call_id].append({"role": "assistant", "content": ai_text})
                    await self._synthesize_and_speak(ai_track, ai_text)
                if should_end_call(executed_tools):
                    await self.terminate_call_after_audio(call_id, ai_track)
        except asyncio.CancelledError:
            logger.info("user_turn_cancelled_due_to_interruption", call_id=call_id)
        except Exception as e:
            logger.error("error_handling_user_turn", call_id=call_id, error=str(e))

    async def _handle_realtime_tool_call(self, call_id: str, ev: dict[str, Any], ws: Any) -> None:
        """Execute CRM/Calendar tool requested by OpenAI Realtime and return result to session."""
        fc_call_id = str(ev.get("call_id") or "")
        fn_name = str(ev.get("name") or "")
        raw_args = ev.get("arguments") or "{}"
        if not fc_call_id or not fn_name:
            return

        try:
            from whatsapp_agent.calling.voice_tools import execute_voice_tool

            result = await execute_voice_tool(
                fn_name,
                raw_args,
                workspace_id=self.call_workspaces.get(call_id),
                caller_phone=self.call_callers.get(call_id),
            )
        except Exception as exc:
            logger.error("realtime_voice_tool_failed", call_id=call_id, tool=fn_name, error=str(exc))
            result = {"error": str(exc)}

        if isinstance(result, dict) and result.get("end_call") is True:
            self.call_pending_end.add(call_id)

        if call_id not in self.active_calls:
            return

        try:
            await ws.send(json.dumps({
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": fc_call_id,
                    "output": json.dumps(result),
                },
            }))
            await ws.send(json.dumps({"type": "response.create"}))
        except Exception as send_exc:
            logger.warning("realtime_tool_response_send_failed", call_id=call_id, error=str(send_exc))

    async def _build_live_voice_instructions(self, call_id: str, query_text: str) -> str:
        """Load fresh workspace profile and query-specific Knowledge Base chunks for a call turn."""
        try:
            from whatsapp_agent.agents.profile_context import (
                build_voice_prompt_and_greeting,
                load_active_business_profile,
                load_voice_knowledge_context,
            )

            ws_id = self.call_workspaces.get(call_id)
            profile = await load_active_business_profile(workspace_id=ws_id)
            resolved_ws = ws_id or str(profile.get("workspace_id") or "")
            kb_context = await load_voice_knowledge_context(
                resolved_ws,
                query=query_text,
                top_k=5,
                max_chars=2800,
            )
            _, instructions, _ = build_voice_prompt_and_greeting(
                profile,
                knowledge_context=kb_context,
                caller_phone=self.call_callers.get(call_id, ""),
            )
            return instructions
        except Exception as exc:
            logger.warning("live_voice_instructions_fallback", call_id=call_id, error=str(exc))
            _, cached_instructions, _ = self.call_contexts.get(
                call_id,
                (DEFAULT_GREETING, DEFAULT_VOICE_SYSTEM_PROMPT, DEFAULT_STT_HINT),
            )
            return cached_instructions

    async def _refresh_realtime_kb_instructions(self, call_id: str, transcript: str, ws: Any) -> None:
        """Refresh OpenAI Realtime instructions with query-matched KB chunks after caller speech."""
        try:
            updated_instructions = await self._build_live_voice_instructions(call_id, transcript)
            if call_id in self.active_calls:
                await ws.send(json.dumps({
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "instructions": updated_instructions,
                    },
                }))
        except Exception:
            pass

    async def _stream_response_and_speak(
        self,
        user_text: str,
        ai_track: AIAudioTrack,
        call_id: str,
        client: Any,
    ) -> None:
        """Execute CRM/Calendar tools when needed or stream LLM sentences with pipelined TTS."""
        voice_instructions = await self._build_live_voice_instructions(call_id, user_text)
        action_cues = (
            "build", "develop", "manufacture", "project", "software", "app", "quote",
            "meeting", "schedule", "appointment", "book", "calendar", "call back",
            "name is", "email", "@", "location", "address", "company", "budget",
            "bye", "goodbye", "thank", "see you", "talk to you", "that's all", "thats all",
            "no further question", "no more question", "nice day",
            "अलविदा", "धन्यवाद", "फिर मिलते", "कल बात", "बस इतना", "शुक्रिया",
            "पुन्हा भेटूया", "उद्या बोलूया", "बस एवढंच", "नंतर बोलूया",
            "alvida", "dhanyawad", "phir milte", "kal baat", "bas itna",
            "punha bhetuya", "udya boluya", "bas evdhach", "nantar boluya",
        )
        text_lower = user_text.lower()
        history = self.call_history.get(call_id, [])
        recent_joined = " ".join(m.get("content", "").lower() for m in history[-4:])
        from whatsapp_agent.calling.voice_tools import (
            is_pure_closing_intent,
            run_voice_agent_turn,
            should_end_call,
        )
        if is_pure_closing_intent(user_text) or any(cue in text_lower or cue in recent_joined for cue in action_cues):
            ai_text, executed_tools = await run_voice_agent_turn(
                system_prompt=voice_instructions,
                user_text=user_text,
                conversation_history=history[-8:-1],
                workspace_id=self.call_workspaces.get(call_id),
                caller_phone=self.call_callers.get(call_id),
            )
            if executed_tools:
                logger.info("whatsapp_call_streaming_tools_executed", call_id=call_id, tools=[t.get("tool") for t in executed_tools])
            if ai_text:
                if call_id in self.call_history:
                    self.call_history[call_id].append({"role": "assistant", "content": ai_text})
                await self._synthesize_and_speak(ai_track, ai_text)
            if should_end_call(executed_tools):
                await self.terminate_call_after_audio(call_id, ai_track)
            return
        history = self.call_history.get(call_id, [])
        recent_history = history[-8:] if len(history) > 8 else list(history)
        messages = [{"role": "system", "content": voice_instructions}] + recent_history

        try:
            stream = await client.chat.completions.create(
                model="gpt-4o-mini",
                messages=messages,
                temperature=0.3,
                max_tokens=80,
                stream=True,
            )

            current_sentence = ""
            delimiters = (".", "!", "?", "\n")
            full_reply: list[str] = []
            tts_tasks: list[asyncio.Task[tuple[bytes | None, int]]] = []

            async for chunk in stream:
                delta = chunk.choices[0].delta.content or ""
                if not delta:
                    continue
                current_sentence += delta
                full_reply.append(delta)

                if any(d in current_sentence for d in delimiters) and len(current_sentence.strip()) >= 12:
                    sentence = current_sentence.strip()
                    current_sentence = ""
                    tts_tasks.append(asyncio.create_task(self._generate_pcm_speech(sentence)))

            if current_sentence.strip():
                tts_tasks.append(asyncio.create_task(self._generate_pcm_speech(current_sentence.strip())))

            # Queue synthesized sentences in order without blocking parallel TTS generation
            for t in tts_tasks:
                pcm_bytes, rate = await t
                if pcm_bytes:
                    ai_track.queue_pcm_audio(pcm_bytes, in_sample_rate=rate)

            complete_ai_text = "".join(full_reply).strip()
            if complete_ai_text and call_id in self.call_history:
                self.call_history[call_id].append({"role": "assistant", "content": complete_ai_text})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("error_in_streaming_turn", call_id=call_id, error=str(e))

    async def _synthesize_and_speak(self, ai_track: AIAudioTrack, text: str) -> None:
        """Synthesize text into speech and queue to the caller's audio track."""
        clean_text = text.strip()
        if not clean_text:
            return

        logger.info("synthesizing_speech_for_call", text=clean_text[:80])
        pcm_bytes, rate = await self._generate_pcm_speech(clean_text)
        if pcm_bytes:
            ai_track.queue_pcm_audio(pcm_bytes, in_sample_rate=rate)
            logger.info("speech_streamed_to_call", bytes_len=len(pcm_bytes))
            return

    async def terminate_call_after_audio(self, call_id: str, ai_track: AIAudioTrack) -> None:
        """Wait for closing audio playback to finish, then terminate the Meta WhatsApp call cleanly."""
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and call_id in self.active_calls:
            if not ai_track.is_playing and ai_track._queue.empty():
                break
            await asyncio.sleep(0.1)

        await asyncio.sleep(0.2)
        p_id = (
            self.call_phone_numbers.get(call_id)
            or os.getenv("WHATSAPP_PHONE_NUMBER_ID")
            or settings.whatsapp_phone_number_id
        )
        token = os.getenv("WHATSAPP_ACCESS_TOKEN") or settings.whatsapp_access_token
        version = os.getenv("WHATSAPP_API_VERSION", "v25.0")

        if token and p_id:
            try:
                terminate_payload = {
                    "messaging_product": "whatsapp",
                    "call_id": call_id,
                    "action": "terminate",
                }
                url = f"https://graph.facebook.com/{version}/{p_id}/calls"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(terminate_payload).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, self._send_meta_request, req)
                logger.info("meta_call_terminated_after_goodbye", call_id=call_id)
            except Exception as exc:
                logger.warning("meta_call_terminate_failed", call_id=call_id, error=str(exc))

        await self._cleanup_call(call_id)

    async def _cleanup_call(self, call_id: str) -> None:
        """Close RTCPeerConnection, Realtime WS, and release call resources."""
        task = self.call_turn_tasks.pop(call_id, None)
        if task and not task.done():
            task.cancel()

        ws = self.realtime_sockets.pop(call_id, None)
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

        pc = self.active_calls.pop(call_id, None)
        self.call_tracks.pop(call_id, None)
        self.call_history.pop(call_id, None)
        self.call_contexts.pop(call_id, None)
        self.call_workspaces.pop(call_id, None)
        self.call_callers.pop(call_id, None)
        self.call_phone_numbers.pop(call_id, None)
        self.call_pending_end.discard(call_id)
        if pc:
            try:
                await pc.close()
            except Exception:
                pass
        logger.info("whatsapp_call_closed_and_cleaned", call_id=call_id)


# Global singleton instance
_call_manager: WhatsAppCallManager | None = None


def get_call_manager() -> WhatsAppCallManager:
    global _call_manager
    if _call_manager is None:
        _call_manager = WhatsAppCallManager()
    return _call_manager
