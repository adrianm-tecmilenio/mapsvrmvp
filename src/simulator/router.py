# router_simulator.py
import os
import json
from uuid import uuid4
from typing import Optional, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from openai import AsyncAzureOpenAI

from .prompt import SIMULATOR_PROMPT

load_dotenv()
router = APIRouter()

# ---------- Azure clients ----------
text_client = AsyncAzureOpenAI(
    azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
    api_key=os.getenv("OPENAI_API_KEY"),
    api_version="2024-12-01-preview",
)


TEXT_DEPLOYMENT = "gpt-4o-AM-test"

audio_client = AsyncAzureOpenAI(
    azure_endpoint=os.getenv("AZURE_AUDIO_OPENAI_ENDPOINT", os.getenv("AZURE_OPENAI_ENDPOINT")),
    api_key=os.getenv("OPENAI_AUDIO_API_KEY", os.getenv("OPENAI_API_KEY")),
    api_version="2025-01-01-preview",
)
AUDIO_DEPLOYMENT = os.getenv("AZURE_AUDIO_DEPLOYMENT")  # set if you want voice

# ---------- Lean in-process memory ----------
class ConvState(BaseModel):
    notes: list[str] = Field(default_factory=list)           # durable facts/themes user said
    turns: list[dict] = Field(default_factory=list)          # last ~12 messages: {"role": "user"|"assistant", "content": str}

_memory: dict[str, ConvState] = {}

def _cid(c: Optional[str]) -> str:
    return c or f"conv-{uuid4().hex[:8]}"

def get_state(cid: str) -> ConvState:
    return _memory.get(cid) or ConvState()

def set_state(cid: str, st: ConvState):
    st.turns = st.turns[-12:]     # cap history
    st.notes = st.notes[-20:]     # cap notes
    _memory[cid] = st

# ---------- Schemas ----------
class Configuration(BaseModel):
    name: str
    age: int
    occupation: str
    marital_status: str
    current_situation: str
    background: str
    motivation: str

class Body(BaseModel):
    message: str
    configuration: Configuration
    conversation_id: Optional[str] = None

class VoiceBody(Body):
    voice: Optional[str] = "alloy"         # None -> text-only fallback
    format: Optional[Literal["wav","mp3","m4a"]] = "wav"

# ---------- Helpers ----------
def _first_turn(state: ConvState) -> bool:
    return not any(t["role"] == "assistant" for t in state.turns)

def _persona_block(cfg: Configuration, is_first: bool) -> str:
    if not is_first:
        return "(continúa el mismo personaje; no te re-presentes.)"
    return SIMULATOR_PROMPT.format(
        name=cfg.name,
        age=cfg.age,
        occupation=cfg.occupation,
        marital_status=cfg.marital_status,
        current_situation=cfg.current_situation,
        background=cfg.background,
        motivation=cfg.motivation,
    )

SYSTEM_MIN = """You are a realistic patient. Use SESSION_MEMORY and RECENT_DIALOGUE to respond naturally.
- Stay consistent with SESSION_MEMORY (facts/themes the user told you).
- Keep flow: continue topics, add nuance, or close gracefully if user says bye.
- Vary wording. Avoid repeating the user's phrasing.
- Output strict JSON only: {"reply": "...", "notes_add": ["..."], "notes_remove": ["..."]}"""

def build_messages(state: ConvState, base_system: str, user_msg: str):
    memory_block = "- " + "\n- ".join(state.notes) if state.notes else "(empty)"
    dialogue = "\n".join(
        [("U: " if t["role"] == "user" else "A: ") + t["content"] for t in state.turns[-12:]]
    )
    sys = (
        f"{SYSTEM_MIN}\n\nSESSION_MEMORY:\n{memory_block}\n\n"
        f"{base_system}\n\nRECENT_DIALOGUE:\n{dialogue}\n"
    )
    return [
        {"role": "system", "content": sys},
        {"role": "user", "content": user_msg},
        {"role": "system", "content": 'Respond with JSON only, no prose.'},
    ]

def _safe_json(s: str) -> dict:
    try:
        return json.loads(s) if s else {}
    except Exception:
        return {}

def apply_memory_update(state: ConvState, add: list[str], remove: list[str]):
    s = {n.strip() for n in state.notes if n.strip()}
    for r in (remove or []):
        if r: s.discard(r.strip())
    for a in (add or []):
        if a: s.add(a.strip())
    state.notes = [n for n in s if n][:20]

# ---------- /simulator ----------
@router.post("/simulator")
async def handle_simulator_message(body: Body):
    try:
        cid = _cid(body.conversation_id)
        state = get_state(cid)

        # append user turn
        state.turns.append({"role": "user", "content": body.message})

        # system prompt with persona (only on first turn)
        base_system = _persona_block(body.configuration, _first_turn(state))
        messages = build_messages(state, base_system, body.message)

        comp = await text_client.chat.completions.create(
            model=TEXT_DEPLOYMENT,
            response_format={"type": "json_object"},
            messages=messages,
            temperature=0.6, top_p=0.9,
            frequency_penalty=0.6, presence_penalty=0.3,
        )
        payload = _safe_json((comp.choices[0].message.content or "").strip())
        reply = (payload.get("reply") or "").strip()
        notes_add = payload.get("notes_add") or []
        notes_remove = payload.get("notes_remove") or []

        if not reply:
            reply = "..."  # keep it minimal if model failed JSON

        # update memory and append assistant turn
        apply_memory_update(state, notes_add, notes_remove)
        state.turns.append({"role": "assistant", "content": reply})
        set_state(cid, state)

        return JSONResponse({
            "reply": reply,
            "conversation_id": cid,
            "session_memory": state.notes,   # expose for debugging; remove if not needed
        })
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ---------- /simulator/voice ----------
@router.post("/simulator/voice")
async def simulator_voice(body: VoiceBody):
    """
    Returns JSON:
    {
      "transcript": "<assistant text>",
      "audio_base64": "<base64 audio or null>",
      "media_type": "audio/wav|mp3|m4a or null",
      "voice": "<voice or null>",
      "format": "<fmt or null>",
      "conversation_id": "<id>",
      "session_memory": [...]
    }
    """
    try:
        cid = _cid(body.conversation_id)
        state = get_state(cid)

        # append user turn
        state.turns.append({"role": "user", "content": body.message})

        # system prompt with persona (only on first turn)
        base_system = _persona_block(body.configuration, _first_turn(state))
        messages = build_messages(state, base_system, body.message)

        # first get text (JSON)
        comp = await text_client.chat.completions.create(
            model=TEXT_DEPLOYMENT,
            response_format={"type": "json_object"},
            messages=messages,
            temperature=0.6, top_p=0.9,
            frequency_penalty=0.6, presence_penalty=0.3,
        )
        payload = _safe_json((comp.choices[0].message.content or "").strip())
        transcript = (payload.get("reply") or "").strip()
        if not transcript:
            transcript = "..."

        notes_add = payload.get("notes_add") or []
        notes_remove = payload.get("notes_remove") or []
        apply_memory_update(state, notes_add, notes_remove)

        # synth audio only if voice is provided AND you have a deployment
        audio_b64 = None
        media = None
        voice = body.voice or None
        fmt = body.format or "wav"

        if voice and AUDIO_DEPLOYMENT:
            # completion = await audio_client.chat.completions.create(
            #     model=AUDIO_DEPLOYMENT,
            #     modalities=["text", "audio"],
            #     audio={"voice": voice, "format": fmt},
            #     messages=[
            #         {"role": "system", "content": "Speak the assistant message as natural speech."},
            #         {"role": "assistant", "content": transcript},
            #     ],
            # )

            completion = await audio_client.chat.completions.create(
                model=AUDIO_DEPLOYMENT,
                modalities=["text", "audio"],
                audio={"voice": voice, "format": fmt},
                temperature=0, top_p=1,
                messages=[
                    {"role": "system", "content": "Read the user message EXACTLY as audio. Do not paraphrase."},
                    {"role": "user", "content": transcript},   # the text you want spoken
                ],
            )


            choice = completion.choices[0].message
            audio_b64 = getattr(choice.audio, "data", None)
            media = f"audio/{fmt}" if audio_b64 else None

        # append assistant turn and persist
        state.turns.append({"role": "assistant", "content": transcript})
        set_state(cid, state)

        return JSONResponse({
            "transcript": transcript,
            "audio_base64": audio_b64,
            "media_type": media,
            "voice": voice if audio_b64 else None,
            "format": fmt if audio_b64 else None,
            "conversation_id": cid,
            "session_memory": state.notes,
        })
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
