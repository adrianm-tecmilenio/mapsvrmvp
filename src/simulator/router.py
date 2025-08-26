from pathlib import Path
import os
import base64
from fastapi import Response
from typing import Literal
from fastapi import APIRouter, UploadFile, File, HTTPException
from pydantic import BaseModel
from dotenv import load_dotenv
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIModel
from pydantic_ai.providers.azure import AzureProvider
from langchain_openai import AzureOpenAIEmbeddings
from openai import AsyncAzureOpenAI

from fastapi.responses import JSONResponse

# from .prompt_short import SIMULATOR_PROMPT, USER_PROMPT
from .prompt import SIMULATOR_PROMPT, USER_PROMPT

load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env")
# load_dotenv()

router = APIRouter()

class AgentResponse(BaseModel):
    message: str

provider = AzureProvider(
        azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
        api_version='2024-12-01-preview',
        api_key=os.getenv("OPENAI_API_KEY"),
    )

model = OpenAIModel('gpt-4o-AM-test', provider=provider)
simulator_agent = Agent(model, system_prompt=SIMULATOR_PROMPT, output_type=AgentResponse)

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
    

@router.post('/simulator')
async def handle_simulator_message(body: Body):
    prompt = USER_PROMPT.format(message=body.message, name=body.configuration.name, age=body.configuration.age, occupation=body.configuration.occupation, marital_status=body.configuration.marital_status, current_situation=body.configuration.current_situation, background=body.configuration.background, motivation=body.configuration.motivation)
    response = await simulator_agent.run(prompt)
    print(response)
    return response

# --- Cliente Azure OpenAI (usa tu recurso/deployment) ---
audio_client = AsyncAzureOpenAI(
    azure_endpoint=os.getenv("AZURE_AUDIO_OPENAI_ENDPOINT"),
    api_key=os.getenv("OPENAI_AUDIO_API_KEY"),
    api_version="2025-01-01-preview",  # requerido para audio vía Chat Completions
)

# nombre del deployment en Azure (NO el nombre del modelo "crudo")
AUDIO_DEPLOYMENT = os.getenv("AZURE_AUDIO_DEPLOYMENT")

class VoiceBody(BaseModel):
    message: str
    configuration: Configuration
    voice: str | None = "alloy"   # alloy | echo | shimmer (según disponibilidad)
    format: str | None = "wav"    # wav (recomendado). También: mp3, m4a (según región/versión)

@router.post("/simulator/voice")
async def simulator_voice(body: VoiceBody):
    """
    Returns JSON: { audio_base64, media_type, transcript }
    """
    try:
        message = USER_PROMPT.format(
            message=body.message,
            name=body.configuration.name,
            age=body.configuration.age,
            occupation=body.configuration.occupation,
            marital_status=body.configuration.marital_status,
            current_situation=body.configuration.current_situation,
            background=body.configuration.background,
            motivation=body.configuration.motivation,
        )
        messages = [
            {"role": "system", "content": SIMULATOR_PROMPT},
            {"role": "user", "content": message},
        ]

        completion = await audio_client.chat.completions.create(
            model=AUDIO_DEPLOYMENT,
            modalities=["text", "audio"],
            audio={"voice": body.voice, "format": body.format},
            messages=messages,
        )

        choice = completion.choices[0].message
        transcript = getattr(choice.audio, "transcript", "") or ""
        audio_b64 = choice.audio.data  # already base64 from Azure
        media = f"audio/{body.format}"

        return JSONResponse({
            "audio_base64": audio_b64,
            "media_type": media,
            "transcript": transcript,
        })
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))