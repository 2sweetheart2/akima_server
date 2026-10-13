import asyncio
import logging
import time

import discord
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage, AIMessage
from langchain_openai import ChatOpenAI

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("DiscordAkimaFilter")


class DiscordAkimaFilter(discord.Client):
    def __init__(self, token: str, target_channel_id: int, akima_callback):
        """
        Модуль фильтрации сообщений из Discord для Акимы.

        :param token: Токен вашего Дискорд-бота.
        :param target_channel_id: ID текстового канала, который нужно слушать.
        :param glm_api_key: API ключ для доступа к GLM-4.7-Flash.
        :param akima_callback: Асинхронная функция, куда передаются сообщения, если фильтр сказал 'yes'.
                               Принимает (list_of_messages_texts).
        """
        # Настраиваем интенты (права) для бота. Ему обязательно нужно право на чтение сообщений.
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)

        self.token = token
        self.target_channel_id = target_channel_id
        self.akima_callback = akima_callback

        # Инициализируем асинхронный клиент для GLM.
        # Базовый URL меняем на эндпоинт ZhipuAI (BigModel)
        self.glm_client = ChatOpenAI(

        )
        self.glm_agent = create_agent(
            model=self.glm_client,
            system_prompt=
            "You are a strict binary trigger. Analyze the chat history and decide if the AI assistant 'Akima' (Акима) should respond.\n"
            "Criteria for 'yes': Someone directly calls Akima, asks her a question, or needs her help.\n"
            "Otherwise, respond with 'no'.\n\n"
            "CRITICAL RULES:\n"
            "1. Output ONLY the word 'yes' or 'no'.\n"
            "2. DO NOT think. DO NOT reason. DO NOT explain.\n"
            "3. Your entire response MUST be exactly 3 letters maximum. No spaces, no punctuation."
        )
        print('Start up...')
        result = self.glm_agent.invoke({
            "messages": [
                {"role": "user", "content": "Запуск системы. Ответь одним словом 'yes', если ты готова к работе."}
            ],
        })

        print("Startup result object:", result["messages"][-1].content_blocks)
        # print("Чистый вердикт без мыслей:", structured_data.decision)

    async def on_ready(self):
        logger.info(f"Дискорд-фильтр успешно запущен под именем: {self.user}")

    async def send_response_to_channel(self, channel_id: int, text: str):
        """Асинковская функция отправки ответа Акимы в конкретный текстовый канал."""
        try:
            channel = self.get_channel(channel_id)
            if channel is None:
                # Если канал не закеширован, пробуем получить его по сети
                channel = await self.fetch_channel(channel_id)

            if channel:
                async with channel.typing():  # Добавляем красивый эффект 'печатает...'
                    await asyncio.sleep(0.5)  # Небольшая имитация живого ответа
                    await channel.send(text)
                logger.info(f"[DISCORD] Ответ Акимы успешно отправлен в канал {channel_id}")
            else:
                logger.error(f"[DISCORD] Не удалось найти канал с ID {channel_id}")
        except Exception as e:
            logger.error(f"[DISCORD] Ошибка при отправке сообщения: {e}")

    async def on_message(self, message: discord.Message):
        # Игнорируем сообщения от самой Акимы/ботов
        if message.author == self.user or message.author.bot:
            return

        # Слушаем только конкретный указанный чат
        if message.channel.id != self.target_channel_id:
            return

        logger.info(f"[DISCORD] Получено новое сообщение в целевом канале от {message.author}: '{message.content}'")

        try:
            # --- ПРОВЕРКА НА ПРЯМОЙ ОТВЕТ (REPLY) АКИМЕ ---
            is_reply_to_akima = False
            if message.reference and message.reference.message_id:
                try:
                    # Пытаемся достать сообщение из кеша или запросить по сети
                    ref_msg = message.reference.cached_message
                    if ref_msg is None:
                        ref_msg = await message.channel.fetch_message(message.reference.message_id)

                    # Если оригинальное сообщение было отправлено этим же ботом
                    if ref_msg and ref_msg.author == self.user:
                        is_reply_to_akima = True
                        logger.info("[DISCORD] Обнаружен прямой ответ (Reply) на сообщение Акимы. Пропускаю судью.")
                except Exception as ref_err:
                    logger.warning(f"[DISCORD] Не удалось зафетчить сообщение из референса: {ref_err}")
            # -----------------------------------------------

            # 1. Собираем последние 10 сообщений из Дискорда (от новых к старым)
            raw_history = []
            async for msg in message.channel.history(limit=10, oldest_first=False):
                raw_history.append(msg)

            # --- МАГИЯ ОБРЕЗАНИЯ ИСТОРИИ ---
            last_bot_index = None
            for idx, msg in enumerate(raw_history):
                if msg.author.bot or msg.author == self.user:
                    last_bot_index = idx
                    break

            if last_bot_index is not None:
                raw_history = raw_history[:last_bot_index + 1]

            raw_history.reverse()
            # --------------------------------

            langchain_messages = []
            structured_context = []

            for msg in raw_history:
                is_bot = msg.author.bot or msg.author == self.user
                role = "assistant" if is_bot else "user"

                user_info = f"[User ID: {msg.author.id} | Name: {msg.author.name}]"
                content = []
                attachments_data = []

                # --- 1. ПАРСИНГ ПРЯМЫХ ССЫЛОК НА МЕДИА ИЗ ТЕКСТА ---
                has_image_link = False
                detected_url = None

                if msg.content:
                    # Проверяем, содержит ли текст ссылку на картинку или гифку (Discord CDN или обычный веб)
                    lowered_content = msg.content.lower()
                    image_extensions = (".png", ".jpg", ".jpeg", ".gif", ".webp")

                    if "http://" in lowered_content or "https://" in lowered_content:
                        # Разбиваем сообщение по пробелам на случай, если там текст + ссылка
                        words = msg.content.split()
                        for word in words:
                            if word.startswith(("http://", "https://")):
                                # Если ссылка оканчивается на картинку или это внутренний CDN Дискорда
                                if any(ext in word.lower() for ext in
                                       image_extensions) or "cdn.discordapp.com" in word or "media.discordapp.net" in word:
                                    has_image_link = True
                                    detected_url = word
                                    break  # Берем первую найденную картинку
                # --------------------------------------------------

                # Формируем текстовую часть контента
                if msg.content:
                    content.append({"type": "text", "text": f"{user_info}: {msg.content}"})
                elif not msg.attachments and not has_image_link:
                    continue

                # --- 2. ОБРАБОТКА ФИЗИЧЕСКИХ ВЛОЖЕНИЙ (ФАЙЛОВ) ---
                has_physical_image = False
                for attachment in msg.attachments:
                    is_img = attachment.content_type and attachment.content_type.startswith("image")
                    if is_img:
                        has_physical_image = True
                        content.append({
                            "type": "image_url",
                            "image_url": {"url": attachment.url}
                        })
                        attachments_data.append({
                            "kind": "image",
                            "url": attachment.url,
                            "file_name": attachment.filename
                        })
                    else:
                        attachments_data.append({
                            "kind": "document",
                            "url": attachment.url,
                            "file_name": attachment.filename
                        })

                # --- 3. ИНЪЕКЦИЯ ССЫЛКИ КАК КАРТИНКИ (ЕСЛИ ВЛОЖЕНИЙ НЕ БЫЛО) ---
                if has_image_link and not has_physical_image:
                    content.append({
                        "type": "image_url",
                        "image_url": {"url": detected_url}
                    })
                    attachments_data.append({
                        "kind": "image",
                        "url": detected_url,
                        "file_name": "embedded_image.gif" if ".gif" in detected_url.lower() else "embedded_image.png"
                    })

                # На случай если текста не было (только картинка ссылкой)
                if not msg.content and (has_physical_image or has_image_link):
                    content.insert(0, {"type": "text", "text": f"{user_info}: sent an image."})

                if is_bot:
                    langchain_messages.append(AIMessage(content=content))
                else:
                    langchain_messages.append(HumanMessage(content=content))

                structured_context.append({
                    "author_id": msg.author.id,
                    "author_name": msg.author.name,
                    "content": msg.content,
                    "is_bot": is_bot,
                    "files": attachments_data if attachments_data else None
                })

            # Если это был подтвержденный реплика к Акиме, сразу шлем в коллбек
            if is_reply_to_akima:
                logger.info("[DISCORD] Гарантированная передача контекста Акиме по триггеру Reply.")
                await self.akima_callback(structured_context, message.channel.id)
                return

            # Если это обычное сообщение — спрашиваем у судьи
            st = time.time()
            result = await self.glm_agent.ainvoke({"messages": langchain_messages})
            print('Судейство заняло: ', time.time() - st)

            verdict = result["messages"][-1].content_blocks[-1]['text'].strip().lower()

            if "yes" in verdict:
                logger.info(f"[DISCORD] Фильтр вернул 'yes' ({verdict}). Передаю данные Акиме.")
                await self.akima_callback(structured_context, message.channel.id)
            else:
                logger.info(f"[DISCORD] Фильтр вернул 'no' ({verdict}). Акима молчит.")

        except Exception as e:
            logger.error(f"[DISCORD] Ошибка фильтрации: {e}", exc_info=True)

    def start_bot(self):
        """Запускает бота в блокирующем режиме."""
        self.run(self.token)

    def start_bot_async(self) -> asyncio.Task:
        """Неблокирующий запуск Дискорд-бота на заднем плане."""
        # Создаем фоновую задачу в текущем loop
        self._async_task = asyncio.ensure_future(
            self.start(self.token)
        )
        return self._async_task


async def pass_to_akima_brain(chat_history: list):
    print("\n[МОЗГ АКИМЫ]: Получен сигнал к действию! Контекст чата:")
    for msg in chat_history:
        print(f" -> {msg}")


if __name__ == "__main__":
    CHANNEL_ID = 933836901222350862  # ID вашего текстового канала в Discord

    # Создаем экземпляр фильтра
    bot_filter = DiscordAkimaFilter(
        token="",
        target_channel_id=CHANNEL_ID,
        akima_callback=pass_to_akima_brain
    )

    # Запускаем бота
    print("Запуск Дискорд-слушателя...")
    bot_filter.start_bot()
