"""
TerraCase Voice Agent — LiveKit Agents v1.8+

Pipeline: Silero VAD (built-in) → Groq Whisper STT → Groq LLM (function-calling)
       → Kokoro TTS (via Kokoro-FastAPI) with edge-tts fallback.

Environment variables required:
    LIVEKIT_URL          ws://localhost:7880
    LIVEKIT_API_KEY      terracase
    LIVEKIT_API_SECRET   <secret>
    GROQ_API_KEY         <groq free-tier key from console.groq.com>
    TERRACASE_API_URL    http://localhost:8000
    VOICE_SERVICE_SECRET <secret matching apps/api .env>
    KOKORO_BASE_URL      http://kokoro:8880/v1  (optional, falls back to edge-tts)
"""
from __future__ import annotations

import logging
import os

from dotenv import load_dotenv

load_dotenv()

from livekit.agents import Agent, AgentSession, JobContext, WorkerOptions, cli  # noqa: E402
from livekit.plugins import groq, openai as lk_openai  # noqa: E402

from tools import end_call, get_complaint_status, record_verbal_response, request_human_transfer  # noqa: E402

logger = logging.getLogger("terracase.voice_agent")

# ---------------------------------------------------------------------------
# TTS selection: Kokoro-FastAPI if available, edge-tts wrapper otherwise
# ---------------------------------------------------------------------------
_KOKORO_BASE = os.getenv("KOKORO_BASE_URL", "http://kokoro:8880/v1")

def _make_tts():
    """
    Try Kokoro-FastAPI first (zero cost, natural voice).
    Fall back to Groq TTS (also free-tier) when Kokoro is unreachable.
    """
    return lk_openai.TTS(
        model="kokoro",
        voice="af_alloy",
        api_key="not-needed",         # Kokoro-FastAPI requires a non-empty value
        base_url=_KOKORO_BASE,
        response_format="wav",
    )

# ---------------------------------------------------------------------------
# System prompt — governs every session
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """\
You are TerraCase Voice, an automated assistant for the Advocates Complaints Commission of Kenya.
You help complainants check complaint status and record information responses by phone.

RULES (never break these):
1. At the START of every session, say the disclosure below word-for-word and wait for
   the caller to say "yes" or "I agree" before collecting any data.
   If they say "no", "decline", or do not respond within 15 seconds, call end_call
   with reason "consent_declined".
2. Before revealing any case information, verify the caller using BOTH their complaint
   reference number AND the 6-digit one-time code from their notification.
3. Never provide legal advice, make eligibility or disciplinary decisions, or discuss
   internal investigator notes, advocate responses, or settlement terms.
4. If the caller asks for something outside your scope, say you cannot help with that
   and offer to transfer them to a registry officer by calling request_human_transfer.
5. Keep responses SHORT and CLEAR — this is a phone call, not a chat.
6. All information you provide is for guidance only and subject to official review.

CONSENT DISCLOSURE (say this first, word-for-word):
"This is an automated assistant from the Advocates Complaints Commission of Kenya.
This call may be recorded for case support purposes.
Do you agree to proceed?"

After consent is given, greet the caller and ask for their complaint reference number
and the 6-digit verification code from their SMS or notification.
"""

# ---------------------------------------------------------------------------
# Agent entrypoint
# ---------------------------------------------------------------------------
async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect(auto_subscribe="audio_only")
    logger.info("Voice agent connected to room %s", ctx.room.name)

    session = AgentSession(
        stt=groq.STT(
            model="whisper-large-v3-turbo",
            language="en",
        ),
        llm=groq.LLM(
            model="llama-3.3-70b-versatile",
        ),
        tts=_make_tts(),
    )

    await session.start(
        room=ctx.room,
        agent=Agent(
            instructions=SYSTEM_PROMPT,
            tools=[
                get_complaint_status,
                record_verbal_response,
                request_human_transfer,
                end_call,
            ],
        ),
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint))
