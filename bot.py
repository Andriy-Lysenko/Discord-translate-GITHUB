"""
Discord Auto-Translator Bot
Автоматически переводит все не-английские сообщения на английский.

Перевод идёт через OpenRouter (обычный HTTP API с ключом).
Раньше использовался deep-translator, который скрейпит бесплатную веб-морду
Google Translate. С IP дата-центра (Railway) Google отдаёт страницу ошибки 500,
а библиотека возвращала её текст КАК ПЕРЕВОД — и бот публиковал в канал
"Error 500 (Server Error)!!1 ... That's all we know."
Поэтому здесь: настоящий API + проверка ответа перед отправкой.
"""

import os
import re
import json
import asyncio

import aiohttp
import discord
from discord.ext import commands
from langdetect import detect, LangDetectException

# ──────────────────────────────────────────────
# Конфигурация
# ──────────────────────────────────────────────
TOKEN = os.getenv("DISCORD_BOT_TOKEN", "")

# Ключ OpenRouter — задаётся переменной окружения в Railway, в коде его нет.
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
# Модель можно поменять переменной OPENROUTER_MODEL без правки кода.
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "meta/muse-ember-1.1:free")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Каналы для перевода (пустой список = все каналы)
# Пример: TRANSLATE_CHANNELS = [123456789, 987654321]
TRANSLATE_CHANNELS = []

# Языки, которые НЕ нужно переводить (уже английский)
SKIP_LANGUAGES = {"en"}

# Минимальная длина сообщения для перевода
MIN_LENGTH = 3

# Не отправляем в модель простыни — это и деньги, и мусор в канале
MAX_CHARS = 2000

# Показывать оригинальный язык в ответе
SHOW_SOURCE_LANG = True

# Таймаут одного запроса перевода, секунд
REQUEST_TIMEOUT = 20

SYSTEM_PROMPT = (
    "You are a translation engine for a Discord server. "
    "Translate the user's message into English. "
    "Reply with the translation and NOTHING else: no quotes, no explanations, "
    "no notes, no language labels. "
    "Keep emoji, @mentions, #channels, links, code and numbers exactly as they are. "
    "Keep the tone informal if the original is informal. "
    "If the text is already English, repeat it unchanged."
)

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

# Статистика сессии
stats = {"translated": 0, "errors": 0}

# Одна HTTP-сессия на весь процесс (создаётся лениво, в рабочем event loop)
_session: aiohttp.ClientSession | None = None


async def get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession()
    return _session


def get_lang_display(lang_code: str) -> str:
    """Красивое название языка."""
    return LANG_NAMES.get(lang_code, lang_code)


def looks_broken(translated: str, original: str) -> bool:
    """
    Последний рубеж перед отправкой в рабочий канал.

    Именно этой проверки не было в старой версии: перевод отправлялся как есть,
    поэтому HTML-страница ошибки Google уехала людям в чат. Теперь всё, что
    не похоже на нормальный перевод, просто не публикуется — лучше промолчать,
    чем засорять канал.
    """
    if not translated:
        return True

    low = translated.lower()

    # Признаки страницы ошибки / отбоя вместо перевода
    error_markers = (
        "that's an error",
        "server error",
        "error 500",
        "error 429",
        "too many requests",
        "<html",
        "<!doctype",
        "service unavailable",
    )
    if any(marker in low for marker in error_markers):
        return True

    # Модель начала рассуждать вместо перевода
    refusal_markers = (
        "i cannot translate",
        "i can't translate",
        "as an ai",
        "i'm sorry, but",
    )
    if any(low.startswith(marker) for marker in refusal_markers):
        return True

    # Ответ абсурдно длиннее оригинала — почти наверняка это не перевод,
    # а комментарий модели
    if len(translated) > max(400, len(original) * 6):
        return True

    return False


# Модель, которой нельзя выключить reasoning (узнаём по первому отказу)
_REASONING_MODE = {"model": None}


def _reasoning_setting() -> dict:
    if _REASONING_MODE["model"] == OPENROUTER_MODEL:
        return {"effort": "low", "exclude": True}
    return {"effort": "none", "exclude": True}


async def translate_to_english(text: str) -> str:
    """
    Возвращает перевод или бросает исключение. Никогда не возвращает
    «что-то похожее на ответ» — вызывающий код обязан проверить результат.
    """
    if not OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY is not set")

    payload = {
        "model": OPENROUTER_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        # низкая температура: нужен предсказуемый перевод, а не творчество
        "temperature": 0.2,
        # запас для длинных сообщений (до 4000 символов с Nitro)
        # лимит включает и reasoning-токены, поэтому с запасом
        "max_tokens": 8000,
        # перевод не требует «размышлений»: они тратят лимит и деньги
        # (qwen с effort=low — ~900 скрытых токенов на фразу, без них — ~13).
        # Некоторые модели выключить не дают (muse-ember: "Reasoning is
        # mandatory") — тогда ниже повтор с минимальной глубиной.
        "reasoning": _reasoning_setting(),
    }
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        # OpenRouter просит идентифицировать приложение
        "X-Title": "Physicl Discord Translator",
    }

    session = await get_session()
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)

    async def _post():
        async with session.post(OPENROUTER_URL, json=payload, headers=headers, timeout=timeout) as resp:
            return resp.status, await resp.text()

    status, body = await _post()
    if status == 400 and "mandatory" in body.lower() and _REASONING_MODE["model"] != OPENROUTER_MODEL:
        # модель не умеет без reasoning — запоминаем и повторяем с low
        _REASONING_MODE["model"] = OPENROUTER_MODEL
        print(f"Model {OPENROUTER_MODEL} requires reasoning - switching to effort=low")
        payload["reasoning"] = _reasoning_setting()
        status, body = await _post()
    if status != 200:
        # текст ответа обрезаем — в логи, не в Discord
        raise RuntimeError(f"OpenRouter HTTP {status}: {body[:300]}")
    data = json.loads(body)

    if "error" in data and data["error"]:
        raise RuntimeError(f"OpenRouter error: {str(data['error'])[:300]}")

    try:
        choice = data["choices"][0]
        content = (choice["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected OpenRouter response shape: {str(data)[:300]}") from exc
    if not content:
        # в логи — почему пусто (length = упёрлись в max_tokens)
        raise RuntimeError(
            f"Empty translation: finish_reason={choice.get('finish_reason')}, "
            f"usage={data.get('usage')}, input_chars={len(text)}"
        )
    return content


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
    clean = re.sub(r"https?://\S+", "", text)            # убираем ссылки
    clean = re.sub(r"<a?:\w+:\d+>", "", clean)            # убираем кастом эмодзи
    clean = re.sub(r"[\U0001F000-\U0001FFFF]", "", clean)  # убираем юникод эмодзи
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
    print(f"   Engine: OpenRouter / {OPENROUTER_MODEL}")
    if not OPENROUTER_API_KEY:
        print("   ⚠️  OPENROUTER_API_KEY is NOT set — translation will not work!")
    print("─" * 40)


@bot.event
async def on_message(message: discord.Message):
    # Обрабатываем команды
    await bot.process_commands(message)

    if not should_translate(message):
        return

    text = message.content.strip()
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]

    try:
        # Определяем язык
        lang = detect(text)
    except LangDetectException:
        return

    # Пропускаем английский
    if lang in SKIP_LANGUAGES:
        return

    try:
        translated = await translate_to_english(text)
    except Exception as exc:
        stats["errors"] += 1
        print(f"Translation error: {exc}")
        return

    # Ничего не публикуем, если результат не похож на перевод
    if looks_broken(translated, text):
        stats["errors"] += 1
        print(f"Rejected suspicious translation: {translated[:200]!r}")
        return

    # Модель вернула исходник (текст и так был английским) — молчим
    if translated.strip().lower() == text.strip().lower():
        return

    # Формируем ответ
    if SHOW_SOURCE_LANG:
        lang_display = get_lang_display(lang)
        reply = f"**{lang_display}** → **English**\n> {translated}"
    else:
        reply = f"> {translated}"

    # Discord не принимает сообщения длиннее 2000 символов
    if len(reply) > 1990:
        reply = reply[:1987] + "..."

    try:
        # Отправляем как ответ на оригинальное сообщение
        await message.reply(reply, mention_author=False)
        stats["translated"] += 1
    except discord.HTTPException as exc:
        stats["errors"] += 1
        print(f"Discord send error: {exc}")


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
    embed.add_field(name="Model", value=OPENROUTER_MODEL, inline=False)
    await ctx.send(embed=embed)


@bot.command(name="ping")
async def ping(ctx):
    """Проверка что бот жив."""
    await ctx.send(f"🏓 Pong! Latency: {round(bot.latency * 1000)}ms")


@bot.command(name="try")
async def try_translate(ctx, *, text: str = ""):
    """Ручная проверка переводчика: !ttry привет мир"""
    if not text:
        await ctx.send("Usage: `!ttry <text>`")
        return
    try:
        result = await translate_to_english(text[:MAX_CHARS])
    except Exception as exc:
        await ctx.send(f"❌ Translator error: `{str(exc)[:300]}`")
        return
    if looks_broken(result, text):
        await ctx.send(f"⚠️ Response rejected by the sanity check: `{result[:300]}`")
        return
    await ctx.send(f"> {result}")


# ──────────────────────────────────────────────
# Запуск
# ──────────────────────────────────────────────
if __name__ == "__main__":
    if not TOKEN:
        print("❌ Set DISCORD_BOT_TOKEN environment variable!")
        exit(1)

    if not OPENROUTER_API_KEY:
        # Не падаем: бот поднимется, ответит на !tping, но переводить не будет —
        # так проще диагностировать «бот живой, но молчит».
        print("⚠️  OPENROUTER_API_KEY is not set — the bot will start but cannot translate.")

    bot.run(TOKEN)
