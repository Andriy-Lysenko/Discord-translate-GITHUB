"""
Discord Auto-Translator Bot
Автоматически переводит все не-английские сообщения на английский.
Использует Google Translate (бесплатно, через deep-translator).
"""

import os
import discord
from discord.ext import commands
from deep_translator import GoogleTranslator
from langdetect import detect, LangDetectException

# ──────────────────────────────────────────────
# Конфигурация
# ──────────────────────────────────────────────
TOKEN = os.getenv("DISCORD_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")

# Каналы для перевода (пустой список = все каналы)
# Пример: TRANSLATE_CHANNELS = [123456789, 987654321]
TRANSLATE_CHANNELS = []

# Языки, которые НЕ нужно переводить (уже английский)
SKIP_LANGUAGES = {"en"}

# Минимальная длина сообщения для перевода
MIN_LENGTH = 3

# Показывать оригинальный язык в ответе
SHOW_SOURCE_LANG = True

# ──────────────────────────────────────────────
# Названия языков для красивого отображения
# ──────────────────────────────────────────────
LANG_NAMES = {
    "ru": "Russian",
    "uk": "Ukrainian",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "pl": "Polish",
    "ja": "Japanese",
    "ko": "Korean",
    "zh-cn": "Chinese",
    "zh-tw": "Chinese (Traditional)",
    "ar": "Arabic",
    "hi": "Hindi",
    "tr": "Turkish",
    "sv": "Swedish",
    "da": "Danish",
    "fi": "Finnish",
    "no": "Norwegian",
    "cs": "Czech",
    "ro": "Romanian",
    "hu": "Hungarian",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
}

# ──────────────────────────────────────────────
# Бот
# ──────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!t", intents=intents)
translator = GoogleTranslator(source="auto", target="en")

# Статистика сессии
stats = {"translated": 0, "errors": 0}


def get_lang_display(lang_code: str) -> str:
    """Красивое название языка."""
    return LANG_NAMES.get(lang_code, lang_code)


def should_translate(message: discord.Message) -> bool:
    """Проверяет, нужно ли переводить сообщение."""
    # Игнорируем ботов
    if message.author.bot:
        return False

    # Игнорируем команды
    if message.content.startswith("!"):
        return False

    # Игнорируем короткие сообщения
    text = message.content.strip()
    if len(text) < MIN_LENGTH:
        return False

    # Игнорируем сообщения из только ссылок/эмодзи
    import re
    clean = re.sub(r'https?://\S+', '', text)       # убираем ссылки
    clean = re.sub(r'<a?:\w+:\d+>', '', clean)       # убираем кастом эмодзи
    clean = re.sub(r'[\U0001F000-\U0001FFFF]', '', clean)  # убираем юникод эмодзи
    clean = clean.strip()
    if len(clean) < MIN_LENGTH:
        return False

    # Фильтр по каналам (если задан)
    if TRANSLATE_CHANNELS and message.channel.id not in TRANSLATE_CHANNELS:
        return False

    return True


@bot.event
async def on_ready():
    print(f"✅ Translator bot online: {bot.user}")
    print(f"   Servers: {len(bot.guilds)}")
    channels_info = "all channels" if not TRANSLATE_CHANNELS else f"{len(TRANSLATE_CHANNELS)} channels"
    print(f"   Translating: {channels_info} → English")
    print("─" * 40)


@bot.event
async def on_message(message: discord.Message):
    # Обрабатываем команды
    await bot.process_commands(message)

    if not should_translate(message):
        return

    text = message.content.strip()

    try:
        # Определяем язык
        lang = detect(text)
    except LangDetectException:
        return

    # Пропускаем английский
    if lang in SKIP_LANGUAGES:
        return

    try:
        # Переводим
        translated = translator.translate(text)

        if not translated or translated.lower() == text.lower():
            return

        # Формируем ответ
        if SHOW_SOURCE_LANG:
            lang_display = get_lang_display(lang)
            reply = f"**{lang_display}** → **English**\n> {translated}"
        else:
            reply = f"> {translated}"

        # Отправляем как ответ на оригинальное сообщение
        await message.reply(reply, mention_author=False)
        stats["translated"] += 1

    except Exception as e:
        stats["errors"] += 1
        print(f"Translation error: {e}")


# ──────────────────────────────────────────────
# Команды
# ──────────────────────────────────────────────
@bot.command(name="stats")
async def show_stats(ctx):
    """Показать статистику переводов."""
    embed = discord.Embed(
        title="📊 Translation Stats",
        color=0x5865F2,
    )
    embed.add_field(name="Translated", value=str(stats["translated"]), inline=True)
    embed.add_field(name="Errors", value=str(stats["errors"]), inline=True)
    embed.add_field(name="Channels", value="All" if not TRANSLATE_CHANNELS else str(len(TRANSLATE_CHANNELS)), inline=True)
    await ctx.send(embed=embed)


@bot.command(name="ping")
async def ping(ctx):
    """Проверка что бот жив."""
    await ctx.send(f"🏓 Pong! Latency: {round(bot.latency * 1000)}ms")


# ──────────────────────────────────────────────
# Запуск
# ──────────────────────────────────────────────
if __name__ == "__main__":
    if TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("❌ Set DISCORD_BOT_TOKEN environment variable!")
        print("   export DISCORD_BOT_TOKEN='your-token-here'")
        print("   python bot.py")
        exit(1)

    bot.run(TOKEN)
