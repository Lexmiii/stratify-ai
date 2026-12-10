import os
import re
import asyncio
import traceback

import edge_tts

VOICE = os.getenv("EDGE_TTS_VOICE", "en-IN-NeerjaNeural")


def _clean_text(text: str) -> str:
    # Strip markdown and emojis so the voice doesn't read them out
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[*_`#>~]", "", text)
    text = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf]", "", text)
    return text.strip()[:3000]


async def _synthesize(text: str) -> bytes:
    communicate = edge_tts.Communicate(text, VOICE)
    audio = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


async def text_to_speech(text: str) -> bytes:
    clean = _clean_text(text)
    if not clean:
        raise Exception("Nothing to speak after cleaning text")
    try:
        audio = await asyncio.wait_for(_synthesize(clean), timeout=20)
        if not audio:
            raise Exception("edge-tts returned no audio")
        return audio
    except Exception:
        traceback.print_exc()
        raise