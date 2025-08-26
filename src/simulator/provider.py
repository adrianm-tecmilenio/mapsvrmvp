import os
from pydantic_ai.providers.azure import AzureProvider

def get_provider():
    endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    key = os.getenv("OPENAI_API_KEY")
    if not endpoint or not key:
        raise RuntimeError("Azure env vars are missing")
    return AzureProvider(
        azure_endpoint=endpoint,
        api_version="2024-12-01-preview",
        api_key=key,
    )