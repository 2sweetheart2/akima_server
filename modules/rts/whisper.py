import asyncio
import io
import subprocess
import wave

import aiohttp


class WhisperAudioProcessor:
    def __init__(
            self,
            server_url="http://127.0.0.1:8080/inference",
            lang="ru",
    ):
        self.server_url = server_url
        self.lang = lang

    async def transcribe_telegram_voice(self, ogg_bytes: bytes) -> str:
        """
        Telegram OGG/Opus -> PCM 16 kHz mono -> Whisper.
        Никаких временных файлов.
        """

        def decode():
            process = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel", "error",

                    "-f", "ogg",
                    "-i", "pipe:0",

                    "-f", "s16le",
                    "-ar", "16000",
                    "-ac", "1",
                    "pipe:1",
                ],
                input=ogg_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            if process.returncode != 0:
                raise RuntimeError(
                    "FFmpeg decode error:\n"
                    + process.stderr.decode(
                        "utf-8",
                        errors="replace",
                    )
                )

            return process.stdout

        pcm_data = await asyncio.to_thread(decode)

        if not pcm_data:
            raise RuntimeError("FFmpeg вернул пустой PCM")

        return await self.transcribe_pcm(
            pcm_data,
            sample_rate=16000,
            channels=1,
        )

    async def transcribe_pcm(
            self,
            pcm_data: bytes,
            sample_rate: int = 16000,
            channels: int = 1,
    ) -> str:
        """
        PCM -> WAV в памяти -> Whisper server.
        Файлы на диск не создаются.
        """

        wav_io = io.BytesIO()

        with wave.open(wav_io, "wb") as wav:
            wav.setnchannels(channels)
            wav.setsampwidth(2)  # PCM S16LE
            wav.setframerate(sample_rate)
            wav.writeframes(pcm_data)

        wav_bytes = wav_io.getvalue()

        form = aiohttp.FormData()

        form.add_field(
            "file",
            wav_bytes,
            filename="voice.wav",
            content_type="audio/wav",
        )

        form.add_field(
            "language",
            self.lang,
        )

        form.add_field(
            "temperature",
            "0.0",
        )

        form.add_field(
            "response_format",
            "json",
        )

        async with aiohttp.ClientSession() as session:
            async with session.post(
                    self.server_url,
                    data=form,
            ) as response:
                if response.status != 200:
                    error_text = await response.text()

                    raise RuntimeError(
                        f"Whisper HTTP {response.status}: "
                        f"{error_text}"
                    )

                result = await response.json()

        return result.get("text", "").strip()
