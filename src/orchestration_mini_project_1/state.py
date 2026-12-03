import os
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from typing import TypedDict

load_dotenv()

model = init_chat_model(
    model_provider="google-genai",
    model="gemini-3.6-flash"
)

class VoiceMailState(TypedDict):
    